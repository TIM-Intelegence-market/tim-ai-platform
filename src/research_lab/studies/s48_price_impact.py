"""Study S48 (docs/research_lab/studien/S48_PREIS_WIRKUNG_ABSORPTION_PRAEREGISTRIERUNG.md): price impact and absorption.

Exploration on a training sample, not a signal. A minute with heavy aggression in one direction but little price
displacement (low price impact efficiency) is an "absorption" minute; the same aggression with large displacement is
an "impulse" minute. The study compares what the price does afterwards, against the direction of the aggression.

Every threshold of minute m is taken from the 240 minutes before m of the same day, so nothing looks ahead. Inputs are
the per-minute ``agg/`` and ``px/`` files of ``src/research_lab/data/aggtrades.py``.
"""
from __future__ import annotations

import bisect
import csv
import math
import random
from dataclasses import dataclass
from pathlib import Path
from statistics import mean, median
from typing import Iterable, Sequence

NAN = math.nan

STUDY = "S48"
RULE_VERSION = "1.0"
LOOKBACK = 240
HIGH_AGGRESSION_Q = 0.95
LOW_EFFICIENCY_Q = 0.25
HIGH_EFFICIENCY_Q = 0.75
CONFIRM_MINUTES = 5
HORIZONS = (15, 30, 60)
DEDUP_MINUTES = 30
BOOTSTRAP_DRAWS = 10_000
SEED = 20261207
COST_BPS = 16.0  # protocol BASE_COSTS round trip: 2 x (0.05 % fee + 0.03 % slippage)
MIN_CASES = 100
KINDS = ("SELL_ABSORPTION", "SELL_IMPULSE", "BUY_ABSORPTION", "BUY_IMPULSE")


@dataclass(frozen=True, slots=True)
class DayMinutes:
    """One full UTC day, 1 440 minutes; prices are NaN for minutes without trades."""

    day: str
    buy: Sequence[float]
    sell: Sequence[float]
    first: Sequence[float]
    last: Sequence[float]
    high: Sequence[float]
    low: Sequence[float]

    @property
    def efficiency(self) -> list[float]:
        """Displacement in bps per aggressive BTC; NaN for a minute without trades."""
        out = []
        for buy, sell, first, last in zip(self.buy, self.sell, self.first, self.last):
            volume = buy + sell
            out.append(abs(last - first) / first * 10_000 / volume if volume > 0 and not math.isnan(first) else NAN)
        return out


def load_day(agg_path: Path, px_path: Path) -> DayMinutes:
    with agg_path.open(newline="") as handle:
        agg = list(csv.DictReader(handle))
    with px_path.open(newline="") as handle:
        prices = {int(row["window_start_ms"]): row for row in csv.DictReader(handle)}
    n = len(agg)
    out = {key: [NAN] * n for key in ("first", "last", "high", "low")}
    for i, row in enumerate(agg):
        px = prices.get(int(row["window_start_ms"]))
        if px and px["first_price"]:
            for key in out:
                out[key][i] = float(px[f"{key}_price"])
    buy = [int(row["buy_sats"]) / 1e8 for row in agg]
    sell = [int(row["sell_sats"]) / 1e8 for row in agg]
    return DayMinutes(agg_path.stem.split("-", 1)[1], buy, sell, out["first"], out["last"], out["high"], out["low"])


def _quantile(ordered: list[float], q: float) -> float:
    """Linear interpolation between order statistics (numpy's default method)."""
    if not ordered:
        return NAN
    pos = (len(ordered) - 1) * q
    low = math.floor(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _trailing_quantile(values: Sequence[float], q: float) -> list[float]:
    """Quantile of the non-NaN values among the LOOKBACK minutes strictly before each minute; NaN for the warm-up."""
    out = [NAN] * len(values)
    window: list[float] = []
    for m, value in enumerate(values):
        if m >= LOOKBACK:
            out[m] = _quantile(window, q)
            leaving = values[m - LOOKBACK]
            if not math.isnan(leaving):
                del window[bisect.bisect_left(window, leaving)]
        if not math.isnan(value):
            bisect.insort(window, value)
    return out


def events(day: DayMinutes) -> dict[str, list[int]]:
    """Event minutes per kind, before dedup."""
    eff = day.efficiency
    last_ok = len(day.buy) - (max(HORIZONS) + CONFIRM_MINUTES + 1)
    found: dict[str, list[int]] = {kind: [] for kind in KINDS}
    eff_low = _trailing_quantile(eff, LOW_EFFICIENCY_Q)
    eff_high = _trailing_quantile(eff, HIGH_EFFICIENCY_Q)
    for side, agg, other in (("SELL", day.sell, day.buy), ("BUY", day.buy, day.sell)):
        heavy = _trailing_quantile(agg, HIGH_AGGRESSION_Q)
        for m in range(LOOKBACK, last_ok + 1):
            if not (agg[m] > other[m] and agg[m] >= heavy[m]) or math.isnan(eff[m]):
                continue
            moved_with = day.last[m] <= day.first[m] if side == "SELL" else day.last[m] >= day.first[m]
            if not moved_with:
                continue
            if eff[m] <= eff_low[m]:
                found[f"{side}_ABSORPTION"].append(m)
            elif eff[m] >= eff_high[m]:
                found[f"{side}_IMPULSE"].append(m)
    return found


def dedup(minutes: Sequence[int]) -> list[int]:
    kept: list[int] = []
    for m in sorted(minutes):
        if not kept or m - kept[-1] >= DEDUP_MINUTES:
            kept.append(m)
    return kept


def confirmation(day: DayMinutes, m: int, side: str) -> int | None:
    """Entry B: first minute k in m+1..m+CONFIRM_MINUTES with no new extreme, reclaim and opposite aggression."""
    for k in range(m + 1, m + CONFIRM_MINUTES + 1):
        if math.isnan(day.last[k]):
            continue
        if side == "SELL":
            if min((x for x in day.low[m + 1:k + 1] if not math.isnan(x)), default=math.inf) < day.low[m]:
                return None
            if day.last[k] > day.first[m] and day.buy[k] > day.sell[k]:
                return k
        else:
            if max((x for x in day.high[m + 1:k + 1] if not math.isnan(x)), default=-math.inf) > day.high[m]:
                return None
            if day.last[k] < day.first[m] and day.sell[k] > day.buy[k]:
                return k
    return None


def _forward_price(day: DayMinutes, minute: int) -> float:
    """Last known close at or before ``minute`` (minutes without trades carry the previous close)."""
    for j in range(minute, -1, -1):
        if not math.isnan(day.last[j]):
            return float(day.last[j])
    return math.nan


def outcomes(day: DayMinutes, entry: int, side: str) -> dict[int, float]:
    """Reversal-signed return in bps: long after SELL kinds, short after BUY kinds."""
    start = _forward_price(day, entry)
    sign = 1.0 if side == "SELL" else -1.0
    return {h: sign * (_forward_price(day, entry + h) / start - 1) * 10_000 for h in HORIZONS}


def summarize(values: Iterable[float], rng: random.Random) -> dict:
    data = [v for v in values if not math.isnan(v)]
    if not data:
        return {"n": 0}
    n = len(data)
    means = sorted(sum(rng.choices(data, k=n)) / n for _ in range(BOOTSTRAP_DRAWS))
    return {
        "n": n, "mean_bps": round(mean(data), 2), "median_bps": round(median(data), 2),
        "hit_rate": round(sum(v > 0 for v in data) / n, 3),
        "ci95_bps": [round(_quantile(means, 0.025), 2), round(_quantile(means, 0.975), 2)],
    }


def run(days: Sequence[DayMinutes]) -> dict:
    cases: dict[str, dict[str, dict[int, list[float]]]] = {
        entry: {kind: {h: [] for h in HORIZONS} for kind in KINDS} for entry in ("A_sofort", "B_bestaetigt")}
    for day in days:
        for kind, minutes in events(day).items():
            side = kind.split("_")[0]
            for m in dedup(minutes):
                for h, value in outcomes(day, m, side).items():
                    cases["A_sofort"][kind][h].append(value)
                k = confirmation(day, m, side)
                if k is not None:
                    for h, value in outcomes(day, k, side).items():
                        cases["B_bestaetigt"][kind][h].append(value)
    rng = random.Random(SEED)
    table = {entry: {kind: {str(h): summarize(vals, rng) for h, vals in per_h.items()} for kind, per_h in kinds.items()}
             for entry, kinds in cases.items()}
    return {"study": STUDY, "rule_version": RULE_VERSION, "days": len(days), "cost_bps": COST_BPS,
            "results": table, "verdict": verdict(table)}


def verdict(table: dict) -> dict:
    """Section 'Urteil': entry B, absorption better than impulse of the same side, >= MIN_CASES, CI above 0."""
    passed = []
    for side in ("SELL", "BUY"):
        for h in map(str, HORIZONS):
            absorption = table["B_bestaetigt"][f"{side}_ABSORPTION"][h]
            impulse = table["B_bestaetigt"][f"{side}_IMPULSE"][h]
            if absorption.get("n", 0) < MIN_CASES:
                continue
            if impulse.get("n", 0) == 0:
                continue  # no comparison group of the same side: not evaluable, never a pass
            if absorption["mean_bps"] > impulse["mean_bps"] and absorption["ci95_bps"][0] > 0:
                passed.append({"side": side, "horizon_min": int(h), "mean_bps": absorption["mean_bps"],
                               "after_costs": absorption["mean_bps"] > COST_BPS})
    return {"weiter_pruefen": bool(passed), "passed": passed}
