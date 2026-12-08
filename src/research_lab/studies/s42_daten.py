"""S42 data: Binance USD-M BTCUSDT aggTrades (2020-2024) -> per UTC day a footprint file for the auction-pattern study.

Plan: ``docs/research_lab/studien/S42_AUKTIONS_MUSTER_PRAEREGISTRIERUNG.md`` section 3. Uzi 04.12.2026: "go auktion".

Per day one ``fp/<SYMBOL>/<day>.json.gz`` with
- ``w``: footprint bin width in USDT, 0.02 % of the first trade price of the day (relative, fixed for the day),
- ``m1``: minute rows ``[open_ms, open, high, low, close, buy, sell]`` (base units, aggressive buy / sell),
- ``b30``: 30-minute rows ``[open_ms, open, high, low, close, buy, sell, {bin: [buy, sell]}]``, bin = floor(price / w).

Download, checksum and holdout lock come from the S40 loader (``s40_daten``): a day from 2025-01-01 is refused before any
request and every trade time passes the holdout check again. The raw zip is not kept. Resumable: finished days are skipped.

    python -m src.research_lab.studies.s42_daten laden --ziel ~/tim-research/data/s42 [--von 2020-01-01 --bis 2024-12-31 --jobs 6]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import subprocess
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from src.research_lab.fusion.historisch import MAX_PLAUSIBLE_MS, MIN_PLAUSIBLE_MS
from src.research_lab.protocol import HOLDOUT_START_MS
from src.research_lab.studies.s40_daten import (AGG_BASE, FIRST_DAY, LAST_DAY, Fetcher, HoldoutRefused, _day_ms, _retry,
                                                check_day, http_fetch, iter_aggtrades)
from src.v2_readiness.backfill import parse_official_checksum

SYMBOL = "BTCUSDT"
BIN_FRACTION = 0.0002   # footprint bin = 0.02 % of the day's first price (about 2-14 USDT for BTC 2020-2024)
M1_MS = 60_000
B30_MS = 30 * 60_000
DAY_MS = 86_400_000
VERSION = "s42-fp/1.0"


def footprint_day(trades: Iterable[tuple[int, float, float, int]], d: date) -> dict[str, Any]:
    """Minute and 30-minute bars with per-bin aggressive volume for one UTC day. side +1 = aggressive buy."""
    start, end = _day_ms(d), _day_ms(d) + DAY_MS
    w = 0.0
    m1: dict[int, list[Any]] = {}
    b30: dict[int, list[Any]] = {}
    n = outside = 0
    for ts, p, q, side in trades:
        if ts >= HOLDOUT_START_MS:
            raise HoldoutRefused("holdout trade inside a pre-2025 archive")
        if not start <= ts < end:
            outside += 1
            continue
        n += 1
        if w == 0.0:
            w = p * BIN_FRACTION
        for book, width in ((m1, M1_MS), (b30, B30_MS)):
            k = ts - ts % width
            b = book.get(k)
            if b is None:
                b = [k, p, p, p, p, 0.0, 0.0] + ([{}] if width == B30_MS else [])
                book[k] = b
            else:
                b[2], b[3], b[4] = max(b[2], p), min(b[3], p), p
            b[5 if side == 1 else 6] += q
            if width == B30_MS:
                cell = b[7].setdefault(int(math.floor(p / w)), [0.0, 0.0])
                cell[0 if side == 1 else 1] += q
    rows30 = []
    for k in sorted(b30):
        r = b30[k]
        r[7] = {str(i): [round(v[0], 6), round(v[1], 6)] for i, v in sorted(r[7].items())}
        rows30.append(r)
    return {"version": VERSION, "day": d.isoformat(), "symbol": SYMBOL, "w": w, "trades": n, "outside_day": outside,
            "m1": [m1[k] for k in sorted(m1)], "b30": rows30}


RUST_ENV = "TIM_FPDAY"
RUST_DEFAULT = Path(__file__).resolve().parents[3] / "tools" / "rust" / "aggreduce" / "target" / "release" / "fpday"


def rust_binary() -> Path | None:
    """The compiled Rust footprint reducer (tools/rust/aggreduce, binary ``fpday``), or None when not built.

    ``TIM_FPDAY`` points at another build; an empty value switches the Rust path off.
    """
    override = os.environ.get(RUST_ENV)
    if override is not None:
        return Path(override) if override and Path(override).is_file() else None
    return RUST_DEFAULT if RUST_DEFAULT.is_file() else None


def footprint_archive(archive: bytes, d: date) -> tuple[dict[str, Any], str]:
    """``footprint_day(iter_aggtrades(archive), d)``, by the Rust reducer when it is built.

    Rust repeats the same float operations in the same order, so sums are the identical
    doubles; rounding and JSON stay in Python. Whatever Rust refuses (exit code 2) is
    computed by the Python code, which returns or raises as before. The second value
    says who computed it: "rust" or "python".
    """
    binary = rust_binary()
    if binary is not None:
        start = _day_ms(d)
        done = subprocess.run([str(binary), str(start), str(HOLDOUT_START_MS), str(MIN_PLAUSIBLE_MS), str(MAX_PLAUSIBLE_MS)],
                              input=archive, capture_output=True, check=False)
        if done.returncode == 0:
            return _from_rust(done.stdout.decode("utf-8"), d), "rust"
        if done.returncode != 2:
            raise RuntimeError(f"Rust footprint reducer failed with exit code {done.returncode}: "
                               f"{done.stderr.decode('utf-8', 'replace')[:200]}")
    return footprint_day(iter_aggtrades(archive), d), "python"


def _from_rust(text: str, d: date) -> dict[str, Any]:
    head: list[str] | None = None
    m1: list[list[Any]] = []
    b30: dict[int, list[Any]] = {}
    for line in text.splitlines():
        kind, _, rest = line.partition(",")
        f = rest.split(",")
        if kind == "N":
            head = f
        elif kind == "M":
            m1.append([int(f[0])] + [float(x) for x in f[1:7]])
        elif kind == "B":
            b30[int(f[0])] = [int(f[0])] + [float(x) for x in f[1:7]] + [{}]
        elif kind == "C":
            b30[int(f[0])][7][str(int(f[1]))] = [round(float(f[2]), 6), round(float(f[3]), 6)]
        else:
            raise RuntimeError(f"unexpected Rust footprint line {line[:40]!r}")
    if head is None:
        raise RuntimeError("Rust footprint output incomplete")
    return {"version": VERSION, "day": d.isoformat(), "symbol": SYMBOL, "w": float(head[2]), "trades": int(head[0]),
            "outside_day": int(head[1]), "m1": m1, "b30": [b30[k] for k in sorted(b30)]}


def load_day(root: Path, d: date, fetch: Fetcher = http_fetch) -> dict[str, Any]:
    check_day(d)
    out = root / "fp" / SYMBOL / f"{d.isoformat()}.json.gz"
    status = root / "status" / SYMBOL / f"{d.isoformat()}.json"
    if status.exists():
        return json.loads(status.read_text())
    name = f"{SYMBOL}-aggTrades-{d.isoformat()}.zip"
    url = f"{AGG_BASE}/{SYMBOL}/{name}"
    status.parent.mkdir(parents=True, exist_ok=True)
    try:
        expected = parse_official_checksum(_retry(fetch, url + ".CHECKSUM").decode(), expected_filename=name)
        archive = _retry(fetch, url)
    except Exception as exc:  # noqa: BLE001 - a missing day is a finding, not a crash
        st = {"day": d.isoformat(), "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        status.with_suffix(".failed.json").write_text(json.dumps(st) + "\n")
        return st
    sha = hashlib.sha256(archive).hexdigest()
    if sha != expected:
        st = {"day": d.isoformat(), "ok": False, "error": "checksum mismatch"}
        status.with_suffix(".failed.json").write_text(json.dumps(st) + "\n")
        return st
    fp, reducer = footprint_archive(archive, d)
    data = json.dumps(fp, separators=(",", ":")).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(gzip.compress(data, mtime=0))
    st = {"day": d.isoformat(), "ok": True, "archive_sha256": sha, "fp_sha256": hashlib.sha256(data).hexdigest(),
          "trades": fp["trades"], "minutes": len(fp["m1"]), "bars30": len(fp["b30"]), "reducer": reducer}
    status.write_text(json.dumps(st, sort_keys=True) + "\n")
    status.with_suffix(".failed.json").unlink(missing_ok=True)
    return st


def read_day(root: Path, d: date) -> dict[str, Any] | None:
    check_day(d)
    f = Path(root) / "fp" / SYMBOL / f"{d.isoformat()}.json.gz"
    return json.loads(gzip.decompress(f.read_bytes())) if f.exists() else None


def _job(args: tuple[str, str]) -> dict[str, Any]:
    return load_day(Path(args[0]), date.fromisoformat(args[1]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="S42 footprint loader (BTCUSDT perp, 2020-2024 only)")
    ap.add_argument("phase", choices=["laden", "bericht"])
    ap.add_argument("--ziel", type=Path, required=True)
    ap.add_argument("--von", type=date.fromisoformat, default=FIRST_DAY)
    ap.add_argument("--bis", type=date.fromisoformat, default=LAST_DAY)
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args(argv)
    last = min(a.bis, LAST_DAY)
    all_days = [a.von + timedelta(days=i) for i in range((last - a.von).days + 1)]
    for d in all_days:
        check_day(d)
    if a.phase == "laden":
        with ProcessPoolExecutor(max_workers=a.jobs) as pool:
            for st in pool.map(_job, [(str(a.ziel), d.isoformat()) for d in all_days]):
                print(json.dumps(st), flush=True)
    ok = [d for d in all_days if (a.ziel / "status" / SYMBOL / f"{d.isoformat()}.json").exists()]
    missing = [d.isoformat() for d in all_days if d not in set(ok)]
    rep = {"version": VERSION, "von": a.von.isoformat(), "bis": last.isoformat(), "tage": len(all_days), "ok": len(ok),
           "fehlend": missing}
    (a.ziel / "datenbericht.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: (v if k != "fehlend" else v[:20]) for k, v in rep.items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
