"""Elliott wave count for the chart (Uzi 27.12.2026: "elliott wave auf 4H und 1H und daily").

One possible count of the last 160 closed candles: turning points, the three fixed rules (wave 2 never beyond the start,
wave 3 never the shortest, wave 4 never into wave 1), and among the valid counts the one nearest to the usual
proportions. A count is found in most random price series too (299 of 400 tried), so it proves nothing: a drawing aid,
untested, no signal. Nothing reads it.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

TIMEFRAMES = ("1h", "4h", "1d")
WINDOW = 160   # candles looked at
MIN_BARS = 60
SWINGS = (3, 4, 5.5, 7.5)  # a turn counts from this many average candle ranges
WAVES = "12345ABC"
# waves counted so far -> index of the turning point whose price ends the count
END_AT = {3: 2, 4: 1, 5: 4, 6: 0, 7: 5, 8: 0}

Point = tuple[int, float]


def turning_points(bars: Sequence[Mapping[str, Any]], size: float) -> list[Point]:
    """(index, price) of every turn of at least ``size`` average candle ranges; the last one is still running."""
    need = size * sum(b["high"] - b["low"] for b in bars) / len(bars)
    out: list[Point] = []
    high, low, up = (0, bars[0]["high"]), (0, bars[0]["low"]), None
    for i, bar in enumerate(bars):
        if up is None:
            high = max(high, (i, bar["high"]), key=lambda p: p[1])
            low = min(low, (i, bar["low"]), key=lambda p: p[1])
            if high[1] - low[1] > need:
                up = high[0] > low[0]
                out.append(low if up else high)
        elif up:
            if bar["high"] >= high[1]:
                high = (i, bar["high"])
            elif high[1] - bar["low"] > need:
                out.append(high)
                up, low = False, (i, bar["low"])
        elif bar["low"] <= low[1]:
            low = (i, bar["low"])
        elif bar["high"] - low[1] > need:
            out.append(low)
            up, high = True, (i, bar["high"])
    return out + ([high if up else low] if up is not None else [])


def valid(v: Sequence[float]) -> bool:
    """``v`` = prices from the start of an upward count (a downward one is mirrored first); the last wave may still run."""
    n = len(v) - 1
    if any((v[i + 1] - v[i]) * (1 if i % 2 == 0 else -1) <= 0 for i in range(n)):
        return False
    if n >= 2 and v[2] <= v[0]:                                  # wave 2 beyond the start
        return False
    if n >= 4 and (v[3] <= v[1] or v[4] <= v[1]):                # wave 4 into wave 1
        return False
    if n >= 6 and v[5] <= v[3]:
        return False
    if n >= 5 and v[3] - v[2] < min(v[1] - v[0], v[5] - v[4]):   # wave 3 the shortest
        return False
    # after five waves: A and C stay above the start, B below the top of wave 5
    return not ((n >= 6 and min(v[6:]) <= v[0]) or (n >= 7 and v[7] >= v[5]))


def fit(v: Sequence[float]) -> float:
    """0 to 1: how near the proportions are to the usual Elliott ones."""
    def near(x: float, low: float, high: float) -> float:
        return 1.0 if low <= x <= high else max(0.0, 1 - 2 * min(abs(x - low), abs(x - high)))

    n, first, marks = len(v) - 1, v[1] - v[0], []
    if n > 2:
        marks.append(near((v[1] - v[2]) / first, .382, .786))
    if n > 3:
        marks += [near((v[3] - v[2]) / first, 1.0, 2.7)] * 2
    if n > 4:
        marks.append(near((v[3] - v[4]) / (v[3] - v[2]), .236, .5))
    if n > 5:
        marks.append(near((v[5] - v[4]) / first, .618, 1.7))
    return sum(marks) / len(marks) if marks else 0.0


def count(candles: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The best valid count of the closed chart candles, None without one or once a close went beyond its end."""
    bars = [c for c in candles if c.get("closed", True)][-WINDOW:]
    if len(bars) < MIN_BARS:
        return None
    span = max(b["high"] for b in bars) - min(b["low"] for b in bars)
    best: dict[str, Any] | None = None
    for size in SWINGS:
        turns = turning_points(bars, size)
        for n in range(3, 9):
            if len(turns) < n + 1:
                break
            points = turns[-n - 1:]
            sign = 1 if points[1][1] > points[0][1] else -1
            v = [price * sign for _, price in points]
            if not valid(v):
                continue
            # small waves in a large picture count less, a longer count a little more
            score = fit(v) + (max(v) - min(v)) / span + .06 * min(n, 5)
            if best is None or score > best["score"]:
                best = {"score": score, "wave": WAVES[n - 1], "up": sign > 0, "end": v[END_AT[n]] * sign,
                        "end_below": (sign > 0) != (n == 7),  # an upward count ends below its mark, in wave B above it
                        "points": [{"time": bars[i]["time"], "price": price, "wave": WAVES[k - 1] if k else ""}
                                   for k, (i, price) in enumerate(points)]}
    if best is None or (bars[-1]["close"] < best["end"]) == best["end_below"]:
        return None
    return best
