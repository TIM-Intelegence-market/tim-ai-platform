"""How well the estimated liquidation heatmap meets real liquidations (Uzi 07.12.2026: "unbedingt verbessern und
kalibrieren"). Read-only measurement, never trades or changes a model by itself.

Every ``every`` seconds a model is built from the closed 4h candles and open interest known at that moment (as the
chart does), then compared with the real Binance liquidations (S12 record, forceOrder) of the next ``horizon``:

- only price rows the price actually reached in that window count (a band nobody visited cannot be hit or missed);
- ``hit``: share of the real liquidation dollars that fell into bright rows (at least ``BRIGHT`` of the strongest);
- ``area``: share of the visited rows that were bright, i.e. what blind luck would hit;
- ``lift`` = hit / area: 1 is luck, 2 means the bright rows caught twice their share;
- ``per_row``: average real dollars per visited row by brightness, the calibration curve.

Limits: Binance sends at most one liquidation per symbol and second (forceOrder snapshot), so the dollars are a lower
bound; windows overlap (24 h every 6 h), so neighbouring windows are not independent.
"""
from __future__ import annotations

import glob
import json
import os
import statistics
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from src.liquidation_map import heatmap as hm

BRIGHT = 0.2
BUCKETS = ((0.0, "aus"), (1e-12, "unter 5 %"), (0.05, "5–20 %"), (0.2, "20–50 %"), (0.5, "über 50 %"))
PERIOD = 14_400
RECORD = os.path.expanduser("~/Library/Application Support/TIM/research-lab/liquidations/raw/binance")


def model_rows(candles: Sequence[hm.Candle], oi: Mapping[int, float], t: int, mix: Sequence[tuple[int, float]],
               mm: float) -> tuple[float, float, dict[tuple[str, float], float]] | None:
    """(row height, last close, open cells by (side, row)) of the model as known at ``t``; None with too little history."""
    closed = [c for c in candles if c.time + PERIOD <= t]
    if len(closed) < 40:
        return None
    heat = hm.build_heatmap(closed, {k: v for k, v in oi.items() if k <= t}, datetime.fromtimestamp(t, timezone.utc),
                            period_seconds=PERIOD, leverage_mix=mix, min_share=0, max_cells=10**7, maintenance_margin=mm)
    cells: dict[tuple[str, float], float] = {}
    for cell in heat["cells"]:
        if cell["end"] is None:
            cells[(cell["side"], cell["price"])] = cells.get((cell["side"], cell["price"]), 0.0) + cell["usd"]
    return heat["step"], heat["last"], cells


def window(cells: Mapping[tuple[str, float], float], step: float, last: float, high: float, low: float,
           real: Iterable[tuple[str, float, float]]) -> dict[str, Any] | None:
    """One window: estimated and real dollars on every row the price reached (longs below the start, shorts above)."""
    start = hm._row(last, step)
    rows = [("long", round(start - k * step, 10)) for k in range(int(round((start - hm._row(low, step)) / step)) + 1)]
    rows += [("short", round(start + k * step, 10)) for k in range(int(round((hm._row(high, step) - start) / step)) + 1)]
    got: dict[tuple[str, float], float] = {}
    for side, price, usd in real:
        key = (side, hm._row(price, step))
        got[key] = got.get(key, 0.0) + usd
    est, hit = [cells.get(r, 0.0) for r in rows], [got.get(r, 0.0) for r in rows]
    total = sum(hit)
    if not rows or total <= 0:
        return None
    strongest = max(cells.values(), default=0.0) or 1.0
    bright = [e >= BRIGHT * strongest for e in est]
    return {"hit": sum(h for h, b in zip(hit, bright) if b) / total, "area": sum(bright) / len(rows),
            "rows": [(e / strongest, h) for e, h in zip(est, hit)]}


def summary(windows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not windows:
        return {"windows": 0}
    hit = statistics.mean(w["hit"] for w in windows)
    area = statistics.mean(w["area"] for w in windows)
    per: dict[str, list[float]] = {}
    for w in windows:
        for share, usd in w["rows"]:
            name = [n for floor, n in BUCKETS if share >= floor][-1]
            per.setdefault(name, []).append(usd)
    return {"windows": len(windows), "hit": round(hit, 3), "area": round(area, 3),
            "lift": round(hit / area, 2) if area else None,
            "per_row": {n: {"rows": len(per[n]), "usd": round(statistics.mean(per[n]))} for _, n in BUCKETS if n in per}}


def evaluate(candles: Sequence[hm.Candle], oi: Mapping[int, float], fine: Sequence[tuple[int, float, float]],
             liquidations: Sequence[tuple[int, str, float, float]], mix: Sequence[tuple[int, float]], mm: float,
             horizon: int = 86_400, every: int = 21_600) -> dict[str, Any]:
    """``fine``: (open time, high, low) of short candles for the reached range; ``liquidations``: (time, side, price,
    dollars), side "long" = a long was liquidated. Returns the summary of the first half, the second half and all."""
    if not oi or not liquidations:
        return {"all": {"windows": 0}}
    first = max(min(oi) + 40 * PERIOD, liquidations[0][0])
    done = []
    for t in range(first - first % every, max(oi) - horizon + 1, every):
        if t < first:
            continue
        built = model_rows(candles, oi, t, mix, mm)
        if built is None:
            continue
        step, last, cells = built
        seen = [(h, l) for ft, h, l in fine if t <= ft < t + horizon]
        if not seen:
            continue
        real = [(side, price, usd) for lt, side, price, usd in liquidations if t <= lt < t + horizon]
        one = window(cells, step, last, max(h for h, _ in seen), min(l for _, l in seen), real)
        if one:
            done.append(one)
    half = len(done) // 2
    return {"first_half": summary(done[:half]), "second_half": summary(done[half:]), "all": summary(done)}


def read_record(folder: str = RECORD, symbol: str = "BTCUSDT") -> list[tuple[int, str, float, float]]:
    """Real Binance liquidations from the S12 record: (time s, "long"/"short", average price, dollars)."""
    out = []
    for name in sorted(glob.glob(os.path.join(folder, "*.jsonl"))):
        with open(name, encoding="utf-8") as handle:
            for line in handle:
                if "forceOrder" not in line:
                    continue
                try:
                    order = json.loads(json.loads(line)["payload"])["o"]
                    if order.get("s") != symbol:
                        continue
                    price, qty = float(order.get("ap") or order["p"]), float(order.get("z") or order["q"])
                except (KeyError, TypeError, ValueError):
                    continue
                out.append((int(order["T"]) // 1000, "long" if order["S"] == "SELL" else "short", price, price * qty))
    return sorted(out)


def main() -> None:  # pragma: no cover - network and the Mac record
    from urllib.parse import urlencode
    from urllib.request import urlopen

    def get(path: str, **query: Any) -> Any:
        with urlopen(f"https://fapi.binance.com{path}?{urlencode(query)}", timeout=20) as response:
            return json.loads(response.read())

    oi = {int(r["timestamp"]) // 1000: float(r["sumOpenInterest"])
          for r in get("/futures/data/openInterestHist", symbol="BTCUSDT", period="4h", limit=500)}
    candles = [hm.Candle(int(k[0]) // 1000, float(k[2]), float(k[3]), float(k[4]))
               for k in get("/fapi/v1/klines", symbol="BTCUSDT", interval="4h", limit=500)]
    fine, end = [], None
    for _ in range(3):
        query = {"symbol": "BTCUSDT", "interval": "15m", "limit": 1500, **({"endTime": end} if end else {})}
        part = get("/fapi/v1/klines", **query)
        fine = [(int(k[0]) // 1000, float(k[2]), float(k[3])) for k in part] + fine
        end = int(part[0][0]) - 1
    record = read_record()
    for name, mix, mm in (("bisher", hm.LEVERAGE_MIX, 0.0), ("geeicht", hm.DISPLAY_LEVERAGE_MIX, hm.DISPLAY_MAINTENANCE_MARGIN)):
        print(json.dumps({"variant": name, "liquidations": len(record),
                          **evaluate(candles, oi, sorted(set(fine)), record, mix, mm)}, ensure_ascii=False))


if __name__ == "__main__":  # pragma: no cover
    main()
