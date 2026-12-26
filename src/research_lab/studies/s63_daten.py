"""S63, Daten: öffentliche Archive 2020-2024 laden, prüfen und für ``s63.py`` lesen.

Plan: ``docs/research_lab/studien/S63_ACHT_QUELLEN_PRAEREGISTRIERUNG.md`` Abschnitt 4. Schreibt nur unter ``--data``,
liest keine laufenden Aufnahmen. Alles ab 2025-01-01 wird vor jeder Anfrage und beim Lesen abgewiesen.

Die aggTrades-ZIPs werden nur im Speicher verarbeitet und nie abgelegt; gespeichert werden nur Marktorders ab
``ORDER_MIN_USD``. ``laden`` ist fortsetzbar und bricht ab, wenn auf der Platte weniger als ``MIN_FREE_GB`` frei sind.

    python -m src.research_lab.studies.s63_daten laden --data DIR [--teil klines|funding|oi|orders|usdt|makro]
    python -m src.research_lab.studies.s63_daten datenreife --data DIR --out datenreife.json
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import shutil
import sys
import urllib.request
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.research_lab.data.archive import INTERVAL_MS, ArchiveRef, Dataset, Market
from src.research_lab.data.metrics import FIRST_DAY as OI_FIRST_DAY
from src.research_lab.data.metrics import MetricsRef, OpenInterest
from src.research_lab.data.parse import FundingRate, Kline, check_completeness
from src.research_lab.data.store import MANIFEST, ArchiveStore, months
from src.research_lab.influence import dominance
from src.research_lab.protocol import HOLDOUT_START_MS
from src.research_lab.studies.s40_daten import (
    AGG_BASE,
    DAY_MS,
    Fetcher,
    HoldoutRefused,
    _day_ms,
    _retry,
    check_day,
    days,
    iter_aggtrades,
)
from src.v2_readiness.backfill import parse_official_checksum

SYMBOL = "BTCUSDT"
FIRST_MONTH, LAST_MONTH = (2020, 1), (2024, 12)
LAST_DAY = date(2024, 12, 31)
PERP_INTERVALS = ("1m", "15m", "1h", "4h", "1d")
ORDER_FIRST_DAY = date(2020, 9, 28)
ORDER_MIN_USD = 100_000.0
MIN_FREE_GB = 100.0

YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&period1=1577836800&period2=1735603200"
MAKRO = {"dxy": "DX-Y.NYB", "qqq": "QQQ", "spy": "SPY"}
NEW_YORK = ZoneInfo("America/New_York")
MAX_STEP_DAYS = 5  # eine Änderung zählt nur gegen einen höchstens so alten vorigen Tageswert

SECTIONS = {"training": (date(2020, 10, 1), date(2024, 1, 1)), "validierung": (date(2024, 1, 1), date(2025, 1, 1))}
MAX_MISSING_CANDLES = 0.01
MAX_MISSING_DAYS = 0.02
MIN_SNAPSHOTS = 260  # ein OI-Tag zählt ab 90 % von 288 Schnappschüssen
MIN_DAILY_VALUES = 240


class DataUnavailable(RuntimeError):
    """Eine Quelle fehlt dauerhaft; es gibt keine Ersatzquelle (Plan Abschnitt 4)."""


def http_fetch(url: str, timeout: float = 600.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; research)"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes) -> None:
    """Erst vollständig schreiben, dann umbenennen: ein Abbruch hinterlässt keine halbe Datei."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".teil")
    part.write_bytes(data)
    part.replace(path)


# ---------------------------------------------------------------- Laden
def kline_refs(market: Market, interval: str) -> list[ArchiveRef]:
    return [ArchiveRef(market, Dataset.KLINES, y, m, interval, SYMBOL) for y, m in months(FIRST_MONTH, LAST_MONTH)]


def funding_refs() -> list[ArchiveRef]:
    return [ArchiveRef(Market.USDM, Dataset.FUNDING, y, m, None, SYMBOL) for y, m in months(FIRST_MONTH, LAST_MONTH)]


def oi_refs() -> list[MetricsRef]:
    return [MetricsRef(d, SYMBOL) for d in days(OI_FIRST_DAY, LAST_DAY)]


def large_orders(trades: Iterable[tuple[int, float, float, int]], day: date) -> tuple[list[tuple[int, float, float, int]], int]:
    """Marktorders ab ``ORDER_MIN_USD``: aufeinanderfolgende Trades gleicher Millisekunde und Seite sind eine Order."""
    start, end = _day_ms(day), _day_ms(day) + DAY_MS
    out: list[tuple[int, float, float, int]] = []
    seen, ts0, side0, qty, usd = 0, -1, 0, 0.0, 0.0

    def flush() -> None:
        if usd >= ORDER_MIN_USD:
            out.append((ts0, round(usd / qty, 8), round(qty, 8), side0))

    for ts, price, quantity, side in trades:
        if ts >= HOLDOUT_START_MS:
            raise HoldoutRefused("trade ab 2025 in einem älteren Archiv")
        if not start <= ts < end:
            continue
        seen += 1
        if ts == ts0 and side == side0:
            qty += quantity
            usd += price * quantity
            continue
        flush()
        ts0, side0, qty, usd = ts, side, quantity, price * quantity
    flush()
    return out, seen


def _order_paths(root: Path, day: date) -> tuple[Path, Path]:
    return root / "orders" / f"{day.isoformat()}.csv.gz", root / "orders_status" / f"{day.isoformat()}.json"


def load_orders_day(root: Path, day: date, fetch: Fetcher = http_fetch) -> dict[str, Any]:
    check_day(day)
    target, status_path = _order_paths(root, day)
    if status_path.exists() and target.exists():
        return json.loads(status_path.read_text())
    name = f"{SYMBOL}-aggTrades-{day.isoformat()}.zip"
    url = f"{AGG_BASE}/{SYMBOL}/{name}"
    expected = parse_official_checksum(_retry(fetch, url + ".CHECKSUM").decode(), expected_filename=name)
    archive = _retry(fetch, url)
    if _sha(archive) != expected:
        raise ValueError(f"{name}: Prüfsumme stimmt nicht")
    rows, seen = large_orders(iter_aggtrades(archive), day)
    if not seen:
        raise ValueError(f"{name}: keine Trades des Tages")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ts_ms", "preis", "menge", "seite"])
    writer.writerows(rows)
    packed = gzip.compress(buf.getvalue().encode(), mtime=0)
    _write(target, packed)
    status = {"day": day.isoformat(), "archive_sha256": expected, "sha256": _sha(packed), "trades": seen, "orders": len(rows)}
    _write(status_path, (json.dumps(status, sort_keys=True) + "\n").encode())
    return status


def fetch_makro(root: Path, fetch: Fetcher = http_fetch) -> None:
    hashes = {}
    for key, symbol in MAKRO.items():
        body = _retry(fetch, YAHOO.format(symbol=symbol))
        if len(parse_yahoo(body)) < MIN_DAILY_VALUES:
            raise DataUnavailable(f"{symbol}: zu wenige Tageswerte")
        _write(root / "makro" / f"{key}.json", body)
        hashes[key] = _sha(body)
    _write(root / "makro" / "meta.json", (json.dumps({"sha256": hashes}, sort_keys=True) + "\n").encode())


def _check_space(root: Path, min_free_gb: float) -> None:
    free = shutil.disk_usage(root).free / 1e9
    if free < min_free_gb:
        raise SystemExit(f"Abbruch: nur {free:.0f} GB frei, mindestens {min_free_gb:.0f} GB verlangt")


def laden(root: Path, parts: Sequence[str], fetch: Fetcher = http_fetch, min_free_gb: float = MIN_FREE_GB) -> list[str]:
    """Lädt die Teile der Reihe nach. Rückgabe: nicht geladene Dateien (ein neuer Aufruf versucht sie erneut)."""
    root.mkdir(parents=True, exist_ok=True)
    store = ArchiveStore(root, lambda url: _retry(fetch, url))
    refs: list[ArchiveRef | MetricsRef] = []
    if "klines" in parts:
        refs += [r for interval in PERP_INTERVALS for r in kline_refs(Market.USDM, interval)] + kline_refs(Market.SPOT, "1h")
    if "funding" in parts:
        refs += funding_refs()
    if "oi" in parts:
        refs += oi_refs()
    failed: list[str] = []
    for i, ref in enumerate(refs):
        if i % 50 == 0:
            _check_space(root, min_free_gb)
            print(f"archiv {i}/{len(refs)}", flush=True)
        try:
            store.fetch(ref)
        except Exception as exc:  # noqa: BLE001 - eine fehlende Datei ist ein Befund; datenreife entscheidet
            failed.append(f"{ref.filename}: {type(exc).__name__}: {exc}"[:200])
    if "usdt" in parts and not (root / "roh" / "dominanz" / "meta.json").exists():
        dominance.fetch_history(root, dominance.http_fetcher())
    if "makro" in parts and not (root / "makro" / "meta.json").exists():
        fetch_makro(root, fetch)
    if "orders" in parts:
        for i, day in enumerate(days(ORDER_FIRST_DAY, LAST_DAY)):
            if i % 10 == 0:
                _check_space(root, min_free_gb)
                print(f"orders {day.isoformat()}", flush=True)
            try:
                load_orders_day(root, day, fetch)
            except Exception as exc:  # noqa: BLE001
                failed.append(f"orders {day.isoformat()}: {type(exc).__name__}: {exc}"[:200])
    return failed


# ---------------------------------------------------------------- Lesen (für s63.py)
def read_klines(root: Path, market: Market, interval: str) -> list[Kline]:
    return ArchiveStore(root).load_klines(kline_refs(market, interval))


def read_funding(root: Path) -> list[FundingRate]:
    return ArchiveStore(root).load_funding(funding_refs())


def read_oi(root: Path) -> list[OpenInterest]:
    """Schnappschüsse der vorhandenen Tage; fehlende Dateien meldet ``datenreife``."""
    store = ArchiveStore(root)
    known = store._manifest()
    return store.load_open_interest([r for r in oi_refs() if r.local_path in known])


def read_orders(root: Path, day: date) -> list[tuple[int, float, float, int]] | None:
    """(ts_ms, Preis, Menge, Seite) aller gespeicherten Orders eines Tages; ``None``, wenn der Tag fehlt."""
    check_day(day)
    target, status_path = _order_paths(root, day)
    if not (target.exists() and status_path.exists()):
        return None
    packed = target.read_bytes()
    if _sha(packed) != json.loads(status_path.read_text())["sha256"]:
        raise ValueError(f"{target.name} wurde seit dem Laden verändert")
    rows = csv.reader(io.StringIO(gzip.decompress(packed).decode()))
    next(rows)
    return [(int(t), float(p), float(q), int(s)) for t, p, q, s in rows]


def parse_yahoo(body: bytes) -> list[tuple[date, float]]:
    """(Handelstag in New Yorker Zeit, Schlusskurs); Zeilen ohne Schluss fallen weg, ab 2025 wird abgewiesen."""
    result = json.loads(body)["chart"]["result"][0]
    out: dict[date, float] = {}
    for stamp, close in zip(result["timestamp"], result["indicators"]["quote"][0]["close"], strict=True):
        if stamp * 1000 >= HOLDOUT_START_MS:
            raise HoldoutRefused("Tageswert ab 2025 in der Antwort")
        if close is not None:
            out[datetime.fromtimestamp(stamp, NEW_YORK).date()] = float(close)
    return sorted(out.items())


def _changes(values: Sequence[tuple[date, float]]) -> dict[date, float]:
    """Änderung in % gegen den vorigen vorhandenen Wert, höchstens ``MAX_STEP_DAYS`` Tage davor."""
    return {d: (v / v0 - 1) * 100 for (d0, v0), (d, v) in pairwise(values) if v0 and (d - d0).days <= MAX_STEP_DAYS}


def read_makro(root: Path) -> dict[str, list[tuple[date, float]]]:
    meta = json.loads((root / "makro" / "meta.json").read_text())["sha256"]
    out = {}
    for key in MAKRO:
        body = (root / "makro" / f"{key}.json").read_bytes()
        if _sha(body) != meta[key]:
            raise ValueError(f"makro/{key}.json wurde seit dem Laden verändert")
        out[key] = parse_yahoo(body)
    return out


def makro_changes(root: Path) -> dict[str, dict[date, float]]:
    """``dxy``, ``qqq``, ``spy``: Tagesänderung in %. Bekannt ab Folgetag 00:00 UTC (prüft der Aufrufer)."""
    return {key: _changes(values) for key, values in read_makro(root).items()}


def share_changes(caps: Mapping[date, Mapping[str, float]], allowed: Iterable[str], coin: str = "usdt") -> dict[date, float]:
    """Änderung des Coin-Anteils in %, an beiden Tagen über dieselben Coins gerechnet (sonst springt der Korb)."""
    keep = set(allowed)
    rows = {d: {a: v for a, v in caps[d].items() if a in keep} for d in sorted(caps)}
    listed = [d for d in rows if rows[d].get(coin)]
    out = {}
    for d0, d in pairwise(listed):
        if (d - d0).days > MAX_STEP_DAYS:
            continue
        both = rows[d0].keys() & rows[d].keys()
        before = rows[d0][coin] / sum(rows[d0][a] for a in both)
        out[d] = (rows[d][coin] / sum(rows[d][a] for a in both) / before - 1) * 100
    return out


def _usdt_caps(root: Path) -> tuple[dict[date, dict[str, float]], list[str]]:
    src = root / "roh" / "dominanz"
    meta = json.loads((src / "meta.json").read_text())
    pages = []
    for name, digest in sorted(meta["sha256"].items()):
        body = (src / name).read_bytes()
        if _sha(body) != digest:
            raise ValueError(f"dominanz/{name} wurde seit dem Laden verändert")
        if name.startswith("seite_"):
            pages.append(body)
    caps = dominance.parse_caps(pages)
    if any(d > LAST_DAY for d in caps):
        raise HoldoutRefused("Coin-Metrics-Wert ab 2025 in der Antwort")
    return caps, meta["korb"]


def usdt_changes(root: Path) -> dict[date, float]:
    return share_changes(*_usdt_caps(root))


def data_files(root: Path) -> dict[str, str]:
    """SHA-256 aller Datendateien, wie beim Laden festgehalten; gemeinsamer Hash über ``data_hash``."""
    files = {path: row["sha256"] for path, row in json.loads((root / MANIFEST).read_text()).items()}
    for path in sorted((root / "orders_status").glob("*.json")):
        files[f"orders/{path.stem}"] = json.loads(path.read_text())["sha256"]
    files |= {f"dominanz/{n}": h for n, h in json.loads((root / "roh" / "dominanz" / "meta.json").read_text())["sha256"].items()}
    files |= {f"makro/{n}": h for n, h in json.loads((root / "makro" / "meta.json").read_text())["sha256"].items()}
    return files


def data_hash(root: Path) -> str:
    return _sha(json.dumps(data_files(root), sort_keys=True).encode())


# ---------------------------------------------------------------- Datenreife
def _candle_check(bars: list[Kline], interval: str, first: date, end: date) -> dict[str, Any]:
    start_ms, end_ms = _day_ms(first), _day_ms(end)
    part = [b for b in bars if start_ms <= b.open_time < end_ms]
    report = check_completeness(part, INTERVAL_MS[interval], start_ms, end_ms)
    share = report.missing / report.expected
    return {"erwartet": report.expected, "fehlen": report.missing, "anteil": share, "doppelt": report.duplicates,
            "ok": share <= MAX_MISSING_CANDLES and not report.duplicates and not report.out_of_order}


def _span(first: date, end: date) -> Iterator[date]:
    while first < end:
        yield first
        first += timedelta(days=1)


def _day_check(present: set[date], first: date, end: date) -> dict[str, Any]:
    wanted = list(_span(first, end))
    missing = [d.isoformat() for d in wanted if d not in present]
    return {"erwartet": len(wanted), "fehlen": len(missing), "tage": missing, "ok": len(missing) / len(wanted) <= MAX_MISSING_DAYS}


def datenreife(root: Path) -> dict[str, Any]:
    candles = {"perp_1m": (read_klines(root, Market.USDM, "1m"), "1m"), "perp_1h": (read_klines(root, Market.USDM, "1h"), "1h"),
               "spot_1h": (read_klines(root, Market.SPOT, "1h"), "1h")}
    counts: dict[date, int] = {}
    for snap in read_oi(root):
        d = datetime.fromtimestamp(snap.time / 1000, timezone.utc).date()
        counts[d] = counts.get(d, 0) + 1
    oi_days = {d for d, n in counts.items() if n >= MIN_SNAPSHOTS}
    order_days = {d for d in days(ORDER_FIRST_DAY, LAST_DAY) if read_orders(root, d) is not None}
    sections = {}
    for name, (first, end) in SECTIONS.items():
        checks = {key: _candle_check(bars, interval, first, end) for key, (bars, interval) in candles.items()}
        checks["open_interest"] = _day_check(oi_days, first, end)
        checks["orders"] = _day_check(order_days, first, end)
        sections[name] = checks
    caps, _ = _usdt_caps(root)
    series = {"usdt": [d for d in caps if caps[d].get("usdt")], **{k: [d for d, _ in v] for k, v in read_makro(root).items()}}
    per_year = {k: {str(y): sum(d.year == y for d in v) for y in range(2020, 2025)} for k, v in series.items()}
    ok = all(c["ok"] for s in sections.values() for c in s.values()) and all(n >= MIN_DAILY_VALUES for y in per_year.values() for n in y.values())
    return {"studie": "S63", "ok": ok, "abschnitte": sections, "tageswerte_je_jahr": per_year, "daten_sha256": data_hash(root)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="S63 Daten (2025 gesperrt)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    parts = ("klines", "funding", "usdt", "makro", "oi", "orders")
    a = sub.add_parser("laden")
    a.add_argument("--data", type=Path, required=True)
    a.add_argument("--teil", choices=parts, action="append")
    b = sub.add_parser("datenreife")
    b.add_argument("--data", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.cmd == "laden":
        failed = laden(args.data, args.teil or parts)
        print(f"fertig, nicht geladen: {len(failed)}", *failed, sep="\n", flush=True)
        return 1 if failed else 0
    report = datenreife(args.data)
    _write(args.out, (json.dumps(report, indent=1, ensure_ascii=False) + "\n").encode())
    print("Datenreife:", "OK" if report["ok"] else "NICHT ERREICHT")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
