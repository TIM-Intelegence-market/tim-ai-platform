"""BTC market read for /desk (Uzi 16.12.2026): price, auction and flow on one page, with a live paper reading.

Uzi 16.12.2026: "eine richtige Oberfläche ... wo dann wirklich alles gezeigt wird und am Ende des Tages eine
Live-Interpretation von diesem Dashboard aus". The page follows an experienced trader's read in three steps:

1. Auction: does each day's fair price (volume POC) migrate higher or lower, or do the value areas overlap? Overlapping
   days are read as ONE range (profiles added up, 70 % value area). Thin areas (little traded) are gaps price often
   fills later.
2. Flow: the last big move measured with open interest, net aggression (CVD) and liquidations: new positions opening
   or positions closing out.
3. Price: structure (lower highs / higher lows) and two simple IF-THEN scenarios, one with the trend, one against it.

Everything is computed from the chart model TIM already builds (no new data source) by the server in the background
every few minutes, never per click. The rules are first estimates, untested: a map, not a signal, no orders.
"""

from __future__ import annotations

import html
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
OVERLAP = 0.5     # value areas of two days overlap from this share on (measured on the narrower one)
THIN = 0.30       # thin: under 30 % of the smaller of the two thick spots left and right
THIN_MIN_USD = 150
THIN_NEAR = 0.06  # thin areas within 6 % of the price
SWING_SIDE = 12    # an old high or low needs 12 h on both sides without a higher high or lower low
SWING = 0.010     # 1h turning point from a 1.0 % counter move
BIG_MOVE = 0.025  # "big move": own swing run with 2.5 %
OI_STEP = 1.0     # open interest change in % that decides new positions vs closing
MIN_TARGET = 0.008
CANDLES_KEPT = 84  # 1h candles (three and a half days) kept for the pictures on /bitcoin
SERIES_HOURS = 72  # CVD, OI and funding panels: the last three days


def _ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def _k(value: float | None) -> str:
    return "–" if value is None else f"{value:,.0f}"


# ---------------- auction ----------------
def _rebin(days: Sequence[Mapping[str, Any]]) -> tuple[float, dict[float, float]]:
    step = max(float(d["step"]) for d in days)
    vol: dict[float, float] = {}
    for day in days:
        own = float(day["step"])
        parts = max(1, int(round(own / 10)))
        for row in day.get("rows") or []:
            for j in range(parts):
                bucket = math.floor((float(row["price"]) + (j + 0.5) * own / parts) / step) * step
                vol[bucket] = vol.get(bucket, 0.0) + float(row["volume"]) / parts
    return step, dict(sorted(vol.items()))


def _value_area(step: float, vol: Mapping[float, float], share: float = 0.70) -> dict[str, float] | None:
    prices, sizes = list(vol), list(vol.values())
    if not sizes or sum(sizes) <= 0:
        return None
    i = max(range(len(sizes)), key=lambda j: sizes[j])
    lo = hi = i
    got, total = sizes[i], sum(sizes)
    while got < share * total and (lo > 0 or hi < len(sizes) - 1):
        up = sizes[hi + 1] if hi < len(sizes) - 1 else -1
        down = sizes[lo - 1] if lo > 0 else -1
        if up >= down:
            hi += 1
            got += up
        else:
            lo -= 1
            got += down
    return {"poc": prices[i], "val": prices[lo], "vah": prices[hi] + step}


def _overlap(a: Mapping[str, Any], b: Mapping[str, Any]) -> float:
    inter = min(a["vah"], b["vah"]) - max(a["val"], b["val"])
    return max(0.0, inter) / max(1e-9, min(a["vah"] - a["val"], b["vah"] - b["val"]))


def _group_back(days: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, float]]:
    """From yesterday backwards: add days while their value area covers the combined one by OVERLAP or more.
    One single outlier day is allowed when the day before it overlaps again (Uzi 16.12.2026 "probe")."""
    group = [days[-1]]
    comp = _value_area(*_rebin(group)) or {"poc": days[-1]["poc"], "val": days[-1]["val"], "vah": days[-1]["vah"]}
    rest = days[:-1]
    i, skipped = len(rest) - 1, False
    while i >= 0 and len(group) < 10:
        if _overlap(comp, rest[i]) >= OVERLAP:
            group.insert(0, rest[i])
        elif not skipped and len(group) > 1 and i > 0 and _overlap(comp, rest[i - 1]) >= OVERLAP:
            skipped = True
            group[:0] = [rest[i - 1], rest[i]]
            i -= 1
        else:
            break
        comp = _value_area(*_rebin(group)) or comp
        i -= 1
    return group, comp


def _migration(days: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Days in a row the fair price moved the same way without overlapping."""
    count, sign = 0, 0
    for a, b in zip(reversed(days[:-1]), reversed(days)):
        step = (b["poc"] > a["poc"]) - (b["poc"] < a["poc"])
        if not step or _overlap(a, b) >= OVERLAP or (sign and step != sign):
            break
        sign, count = step, count + 1
    return count, sign


def _thin_areas(step: float, vol: Mapping[float, float]) -> list[tuple[float, float]]:
    prices, sizes = list(vol), list(vol.values())
    out, run = [], None
    for i in range(1, len(sizes) - 1):
        ref = min(max(sizes[:i]), max(sizes[i + 1:]))
        if sizes[i] < THIN * ref:
            run = [i, i] if run is None else [run[0], i]
        elif run:
            out.append(run)
            run = None
    if run:
        out.append(run)
    return [(prices[a], prices[b] + step) for a, b in out if (b - a + 1) * step >= THIN_MIN_USD]


# ---------------- volume nodes ----------------
NODE_NEAR = 0.12   # nodes within 12 % of the price
HVN_MIN = 1.25     # high-volume node: smoothed volume above 1.25 x the average and the highest within its neighbourhood
LVN_MAX = 0.60     # low-volume node: smoothed volume under 0.6 x the average and the lowest within its neighbourhood
NODE_MAX = 3       # per kind, nearest first


def _nodes(step: float, vol: Mapping[float, float], price: float) -> dict[str, list[dict[str, float]]]:
    """HVN / LVN from the added-up day profiles: where price stalls (thick) and where it runs through (thin)."""
    prices = list(vol)
    n = len(prices)
    if n < 9:
        return {"hvn": [], "lvn": []}
    half = max(1, round(price * 0.0027 / step))
    reach = max(2, round(price * 0.005 / step))
    raw = [vol[p] for p in prices]
    sm = [sum(raw[max(0, i - half):i + half + 1]) / len(raw[max(0, i - half):i + half + 1]) for i in range(n)]
    mean = sum(sm) / n
    found: dict[str, list[dict[str, float]]] = {"hvn": [], "lvn": []}
    for i in range(reach, n - reach):
        win = sm[i - reach:i + reach + 1]
        for kind, ok, edge in (("hvn", sm[i] == max(win) and sm[i] > HVN_MIN * mean, lambda v, r: v >= 0.8 * r),
                               ("lvn", sm[i] == min(win) and sm[i] < LVN_MAX * mean, lambda v, r: v <= 1.25 * r)):
            if not ok:
                continue
            a = b = i
            while a > 0 and edge(sm[a - 1], sm[i]) and i - a < reach:
                a -= 1
            while b < n - 1 and edge(sm[b + 1], sm[i]) and b - i < reach:
                b += 1
            mid = prices[i] + step / 2
            if abs(mid / price - 1) <= NODE_NEAR and not any(abs(z["mid"] - mid) < reach * step for z in found[kind]):
                found[kind].append({"mid": mid, "low": prices[a], "high": prices[b] + step})
    for kind in found:
        found[kind] = sorted(found[kind], key=lambda z: abs(z["mid"] - price))[:NODE_MAX]
    return found


# ---------------- swings ----------------
def _zigzag(candles: Sequence[Mapping[str, Any]], threshold: float) -> list[tuple]:
    if not candles:
        return []
    pivots: list[tuple] = []
    direction = 0
    hi, lo, hi_i, lo_i = candles[0]["high"], candles[0]["low"], 0, 0
    for i, c in enumerate(candles):
        if direction >= 0 and c["high"] > hi:
            hi, hi_i = c["high"], i
        if direction <= 0 and c["low"] < lo:
            lo, lo_i = c["low"], i
        if direction != -1 and i > hi_i and (hi - c["low"]) / hi >= threshold:
            pivots.append(("H", hi_i, hi))
            direction, lo, lo_i = -1, c["low"], i
        elif direction != 1 and i > lo_i and (c["high"] - lo) / lo >= threshold:
            pivots.append(("L", lo_i, lo))
            direction, hi, hi_i = 1, c["high"], i
    pivots.append(("H", hi_i, hi, "open") if direction == 1 else ("L", lo_i, lo, "open"))
    return pivots


def _at(series: Sequence[Sequence[float]], moment: float) -> float | None:
    best = None
    for point in series:
        if point[0] <= moment:
            best = point[1]
        else:
            break
    return best


# ---------------- the read ----------------
def _flow(candles: list[dict[str, Any]], model: Mapping[str, Any]) -> dict[str, Any] | None:
    big = _zigzag(candles, BIG_MOVE)
    if len(big) >= 2 and abs(big[-1][2] - big[-2][2]) / big[-2][2] >= BIG_MOVE:
        a, b = big[-2], big[-1]
    elif len(big) >= 3:
        a, b = big[-3], big[-2]
    else:
        return None
    t0, t1 = candles[a[1]]["time"], candles[b[1]]["time"] + 3600
    oi = model.get("oi") or {}
    points = oi.get("points") or []
    cvd = (model.get("cvd") or {}).get("perp") or []
    o0, o1 = _at(points, t0), _at(points, t1)
    # a CVD point carries its candle's open time but already holds that candle's flow: one candle back is the value at t.
    # A missing hour is missing flow: without every hour of the move there is no sum.
    held = [p[1] for p in cvd if t0 - 3600 <= p[0] <= t1 - 3600]
    c0, c1 = (held[0], held[-1]) if len(held) == (t1 - t0) // 3600 + 1 else (None, None)
    move = (b[2] - a[2]) / a[2] * 100
    d_oi = (o1 - o0) / o0 * 100 if o0 and o1 and not oi.get("stale") else None
    d_cvd = c1 - c0 if c0 is not None and c1 is not None else None
    items = [x for x in (model.get("liquidations") or {}).get("items") or [] if t0 <= x.get("time", 0) <= t1]
    longs = sum(x.get("usd", 0) for x in items if x.get("side") == "long")
    shorts = sum(x.get("usd", 0) for x in items if x.get("side") == "short")
    if d_oi is None:
        kind = "unclear"
    elif move < 0 and d_oi <= -OI_STEP:
        kind = "longs_closing"
    elif move < 0 and d_oi >= OI_STEP:
        kind = "shorts_opening"
    elif move > 0 and d_oi >= OI_STEP:
        kind = "longs_opening"
    elif move > 0 and d_oi <= -OI_STEP:
        kind = "shorts_covering"
    else:
        kind = "mixed"
    absorbed = "buying" if d_cvd is not None and move < 0 < d_cvd else "selling" if d_cvd is not None and move > 0 > d_cvd else None
    return {"from": a[2], "to": b[2], "t0": t0, "t1": t1, "move_pct": move, "oi_pct": d_oi, "cvd_btc": d_cvd,
            "liq_long_usd": longs, "liq_short_usd": shorts, "kind": kind, "absorbed": absorbed}


def _tpo_sessions(model: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Each day's TPO with poor high / poor low (two or more periods at the extreme: the auction did not finish there)."""
    out = []
    for day in (model.get("tpo") or [])[-4:]:
        rows = sorted(day.get("rows") or [], key=lambda r: r["price"])
        if not rows:
            continue
        out.append({"label": day.get("label"), "running": bool(day.get("running")), "poc": day.get("poc"),
                    "vah": day.get("vah"), "val": day.get("val"), "high": day.get("high"), "low": day.get("low"),
                    "poor_high": rows[-1].get("count", 0) >= 2, "poor_low": rows[0].get("count", 0) >= 2})
    return out


def _naked(model: Mapping[str, Any], price: float) -> list[dict[str, Any]]:
    seen, out = set(), []
    for item in model.get("drawings") or []:
        if item.get("group") == "naked" and isinstance(item.get("price"), (int, float)):
            key = round(float(item["price"]))
            if key not in seen and abs(item["price"] - price) / price < 0.15:
                seen.add(key)
                out.append({"label": str(item.get("name") or ""), "price": float(item["price"])})
    return sorted(out, key=lambda x: abs(x["price"] - price))[:4]


def _gamma(block: Mapping[str, Any] | None, price: float) -> dict[str, Any] | None:
    if not block or block.get("status") not in ("OK", "STALE"):
        return None
    levels = [{"key": str(x.get("key") or ""), "label": str(x.get("label") or x.get("key") or ""), "price": float(x["price"])}
              for x in block.get("levels") or [] if isinstance(x.get("price"), (int, float))]
    levels = sorted([x for x in levels if abs(x["price"] - price) / price < 0.2], key=lambda x: -x["price"])[:8]
    return {"status": block["status"], "regime": block.get("regime"), "price_vs_flip": block.get("price_vs_flip"),
            "levels": levels, "as_of": block.get("as_of")}


def _liq_clusters(model: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"label": str(x.get("name") or ""), "price": float(x["price"])} for x in model.get("drawings") or []
            if x.get("group") == "liq" and isinstance(x.get("price"), (int, float))][:4]


def _series(points: Sequence[Sequence[float]], since: float, col: int = 1) -> list[list[float]]:
    return [[float(p[0]), float(p[col])] for p in points if p and len(p) > col and p[0] >= since and p[col] is not None]


# ---------------- week, imbalances, absorption, sessions (Uzi 16.12.2026 20:55 "go alles") ----------------
# An experienced trader reads the week from the weekend (Saturday + Sunday as ONE quiet range, "Sat/Sun comp") and
# Monday's high and low; inside a candle he looks for stacked imbalances and for absorption (aggressive side, price
# against it); within a day for one profile per session (Asia, London, New York). All from data TIM already holds.
DAY = 86400
WEEK_EDGE = 0.004      # Monday within 0.4 % of a weekend edge counts as a test of that edge
IMB_HOURS = 72         # stacked imbalances of the last 3 days
IMB_NEAR = 0.05        # ... within 5 % of the price
ABSORB_SHARE = 0.06    # absorption: |delta| at least 6 % of the candle's volume ...
ABSORB_MOVE = 0.002    # ... and the candle closed at least 0.2 % against it
SESSION_NAMES = {"asia": "Asia", "london": "London", "ny": "New York"}
SESSIONS = (("asia", 0, 8), ("london", 8, 13), ("ny", 13, 24))  # UTC hours; New York runs to the daily close


def _week(candles: Sequence[Mapping[str, Any]], price: float, now: datetime) -> dict[str, Any] | None:
    """The last finished weekend as one range, this week's Monday, and what Monday and the week did with it."""
    monday0 = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    wk = [c for c in candles if monday0 - 2 * DAY <= c["time"] < monday0]
    if len(wk) < 48:  # a missing hour could hold the high or the low
        return None
    hi, lo = max(c["high"] for c in wk), min(c["low"] for c in wk)
    weekdays = [c for c in candles if monday0 - 7 * DAY <= c["time"] < monday0 - 2 * DAY]
    ratio = (sum(c.get("volume") or 0 for c in wk) / len(wk)) / (sum(c.get("volume") or 0 for c in weekdays) / len(weekdays)) \
        if weekdays and sum(c.get("volume") or 0 for c in weekdays) > 0 else None
    mon = [c for c in candles if monday0 <= c["time"] < monday0 + DAY]
    after = [c for c in candles if c["time"] >= monday0 and c.get("closed", True)]
    events: list[str] = []
    monday = None
    if mon:
        m_hi, m_lo, m_close = max(c["high"] for c in mon), min(c["low"] for c in mon), mon[-1]["close"]
        monday = {"high": m_hi, "low": m_lo, "done": now.timestamp() >= monday0 + DAY}
        if m_hi <= hi and m_lo >= lo:
            events.append("monday_inside")          # Monday stayed in the weekend range
        elif m_hi >= hi * (1 - WEEK_EDGE) and m_close < hi:
            events.append("monday_weekend_high")    # Monday tested the weekend high and closed back under it
        elif m_lo <= lo * (1 + WEEK_EDGE) and m_close > lo:
            events.append("monday_weekend_low")
        later = [c for c in after if c["time"] >= monday0 + DAY]
        # "keeps rejecting monday high": a later candle reaches Monday's high and closes back under it
        if any(c["high"] >= m_hi * (1 - WEEK_EDGE) and c["close"] < m_hi for c in later) and not any(c["close"] > m_hi for c in later):
            events.append("monday_high_rejected")
        if any(c["low"] <= m_lo * (1 + WEEK_EDGE) and c["close"] > m_lo for c in later) and not any(c["close"] < m_lo for c in later):
            events.append("monday_low_rejected")
        if any(c["close"] > m_hi for c in later):
            events.append("monday_high_broken")
        if any(c["close"] < m_lo for c in later):
            events.append("monday_low_broken")
    broke = next((("broke_down" if c["close"] < lo else "broke_up", c["time"]) for c in after if c["close"] < lo or c["close"] > hi), None)
    if broke:
        events.append(broke[0])
    where = "above" if price > hi else "below" if price < lo else "inside"
    return {"weekend": {"high": hi, "low": lo, "volume_ratio": round(ratio, 2) if ratio else None},
            "monday": monday, "events": events, "broke_at": broke[1] if broke else None, "where": where,
            "vs_monday": None if not monday else "above" if price > monday["high"] else "below" if price < monday["low"] else "inside"}


def _imbalances(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]], price: float, now: datetime) -> list[dict[str, Any]]:
    """Stacked imbalances (at least 3 neighbouring prices with one side 4x the other) the price has not come back to."""
    fp = model.get("footprint") or {}
    step = float(fp.get("step") or 0)
    out = []
    for bar in fp.get("bars") or []:
        if bar.get("time", 0) < now.timestamp() - IMB_HOURS * 3600:
            continue
        for low, high, side in bar.get("stacked") or []:
            top = high + step
            later = [c for c in candles if c["time"] > bar["time"]]
            buy = side == "ask"
            tested = any(c["low"] <= top for c in later) if buy else any(c["high"] >= low for c in later)
            if not tested and min(abs(low - price), abs(top - price)) / price < IMB_NEAR:
                out.append({"side": "buy" if buy else "sell", "low": low, "high": top, "time": bar["time"]})
    return sorted(out, key=lambda z: min(abs(z["low"] - price), abs(z["high"] - price)))[:4]


def _absorptions(model: Mapping[str, Any], closed: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Candles of the last 4 days where one side was clearly aggressive and the price still closed against it."""
    bars = {b["time"]: b for b in (model.get("footprint") or {}).get("bars") or []}
    out = []
    for c in closed[-96:]:
        b = bars.get(c["time"])
        if not b or not b.get("total") or not c.get("open"):
            continue
        share, move = b["delta"] / b["total"], (c["close"] - c["open"]) / c["open"]
        if share >= ABSORB_SHARE and move <= -ABSORB_MOVE:
            out.append({"kind": "buying", "time": c["time"], "price": c["high"], "delta": round(b["delta"])})
        elif share <= -ABSORB_SHARE and move >= ABSORB_MOVE:
            out.append({"kind": "selling", "time": c["time"], "price": c["low"], "delta": round(b["delta"])})
    return out[-3:]


def _sessions(model: Mapping[str, Any], now: datetime) -> list[dict[str, Any]]:
    """One volume profile per session (Asia, London, New York) for yesterday and today, from the footprint."""
    fp = model.get("footprint") or {}
    step = float(fp.get("step") or 0)
    if not step:
        return []
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    out = []
    for start in (day0 - DAY, day0):
        for name, h0, h1 in SESSIONS:
            t0, t1 = start + h0 * 3600, start + h1 * 3600
            vol: dict[float, float] = {}
            for bar in fp.get("bars") or []:
                if t0 <= bar.get("time", 0) < t1:
                    for p, bid, ask in bar["levels"]:
                        vol[p] = vol.get(p, 0.0) + bid + ask
            if not vol:
                continue
            prices = sorted(vol)
            full = {round(prices[0] + i * step, 8): 0.0 for i in range(int(round((prices[-1] - prices[0]) / step)) + 1)}
            for p, v in vol.items():
                full[round(p, 8)] = full.get(round(p, 8), 0.0) + v
            va = _value_area(step, dict(sorted(full.items())))
            if va:
                out.append({"name": name, "day": datetime.fromtimestamp(start, timezone.utc).strftime("%d.%m."),
                            "running": now.timestamp() < t1, **va})
    return out


# ---------------- reference marks traders often use: pdh/pdl, 200 ema, OTE, monthly open ----------------
EMA_LEN = 200
OTE_FIB = (0.618, 0.786)   # retracement of the last big leg: the "optimal trade entry" band


def _ema(values: Sequence[float], length: int = EMA_LEN) -> float | None:
    """Exponential average, seeded with the plain average of the first `length` values; None when too short."""
    if len(values) < length:
        return None
    k, e = 2 / (length + 1), sum(values[:length]) / length
    for v in values[length:]:
        e = v * k + e * (1 - k)
    return e


def _marks(candles: Sequence[Mapping[str, Any]], pivots: Sequence[tuple], price: float, now: datetime) -> dict[str, Any]:
    """Previous UTC day high/low, EMA 200 on 1h and 4h (4h built from finished 1h candles), month open, OTE band."""
    out: dict[str, Any] = {}
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    prev = [c for c in candles if day0 - DAY <= c["time"] < day0]
    if len(prev) >= 20:
        out["pdh"], out["pdl"] = max(c["high"] for c in prev), min(c["low"] for c in prev)
    closed = [c for c in candles if c.get("closed", True)]
    out["ema_1h"] = _ema([c["close"] for c in closed])
    buckets: dict[int, list[Mapping[str, Any]]] = {}
    for c in closed:
        buckets.setdefault(int(c["time"] // 14400), []).append(c)
    four = [b[-1]["close"] for _, b in sorted(buckets.items()) if len(b) == 4]
    out["ema_4h"] = _ema(four)
    m0 = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    first = next((c for c in candles if c["time"] >= m0), None)
    out["month_open"] = first["open"] if first and first["time"] < m0 + 3600 else None
    out["ote"] = None
    for a, b in zip(reversed(pivots[:-1]), reversed(pivots)):   # newest leg first
        if abs(b[2] / a[2] - 1) < BIG_MOVE:
            continue
        size = b[2] - a[2]
        z1, z2 = b[2] - size * OTE_FIB[0], b[2] - size * OTE_FIB[1]
        side = "long" if size > 0 else "short"   # up leg: buy the pullback; down leg: sell the bounce
        lo, hi = min(z1, z2), max(z1, z2)
        gone = price < a[2] if side == "long" else price > a[2]   # the whole leg is undone
        out["ote"] = {"side": side, "low": lo, "high": hi, "leg_from": a[2], "leg_to": b[2],
                      "where": "broken" if gone else "inside" if lo <= price <= hi else "above" if price > hi else "below"}
        break
    return out


def _old_extremes(candles: Sequence[Mapping[str, Any]], price: float, now: datetime) -> dict[str, Any]:
    """Last week's high and low (UTC weeks) and the older 1h turning points the price has not taken since, nearest first."""
    monday0 = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    week = [c for c in candles if monday0 - 7 * DAY <= c["time"] < monday0]
    out: dict[str, Any] = {"pwh": max(c["high"] for c in week), "pwl": min(c["low"] for c in week)} if len(week) >= 5 * 24 else {"pwh": None, "pwl": None}
    highs, lows = [], []
    top, floor = -math.inf, math.inf   # walking back: a high counts only when nothing after it was higher
    for i in range(len(candles) - 1, -1, -1):
        c = candles[i]
        inside = SWING_SIDE <= i < len(candles) - SWING_SIDE
        around = candles[i - SWING_SIDE:i + SWING_SIDE + 1] if inside else []
        if c["high"] > top:
            top = c["high"]
            if inside and top > price and top >= max(x["high"] for x in around):
                highs.append(top)
        if c["low"] < floor:
            floor = c["low"]
            if inside and floor < price and floor <= min(x["low"] for x in around):
                lows.append(floor)
    return {**out, "open_highs": highs[:2], "open_lows": lows[:2]}


def _break(closed: Sequence[Mapping[str, Any]], oi: Mapping[str, Any], level: float, side: str) -> dict[str, Any]:
    """How the price holds beyond a broken level: finished 1h closes in a row, open interest since the first of them."""
    beyond = (lambda c: c["close"] > level) if side == "up" else (lambda c: c["close"] < level)
    n = 0
    for c in reversed(closed):
        if not beyond(c):
            break
        n += 1
    points = [] if oi.get("stale") else [p for p in oi.get("points") or [] if p and p[1]]
    change = None
    if n and points:
        start = _at(points, closed[-n]["time"])
        change = (points[-1][1] / start - 1) * 100 if start else None
    state = "confirmed" if n >= 2 and change is not None and change >= OI_STEP else "holding" if n else "open"
    return {"level": level, "side": side, "closes": n, "oi_pct": change, "state": state}


def stale_since(desk: Mapping[str, Any], now: float | None = None) -> float | None:
    """Since when the read is out of date (epoch seconds): not recomputed for 20 minutes, or built on a last 1h candle
    that ended more than 15 minutes ago. None while it is fresh."""
    now = time.time() if now is None else now
    try:
        made = datetime.fromisoformat(str(desk["generated_at"])).timestamp()
    except (KeyError, ValueError):
        return None
    if now - made > 1200:
        return made
    candles = desk.get("candles") or []
    end = float(candles[-1][0]) + 3600 if candles else None
    return end if end is not None and now - end > 900 else None


def build(model: Mapping[str, Any], htf_4h: str | None = None, gamma: Mapping[str, Any] | None = None,
          mood: str | None = None, now: datetime | None = None, usd: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The whole read from one 1h perp chart model (English labels). Pure: same input, same answer."""
    now = now or datetime.now(timezone.utc)
    candles_all = [c for c in model.get("candles") or [] if c.get("high") is not None]
    if not candles_all or not model.get("last"):
        return {"status": "EMPTY", "generated_at": now.isoformat()}
    price = float(model["last"])
    profiles = [dict(d) for d in model.get("volume_profile") or [] if d.get("rows")]
    done = [d for d in profiles if d.get("complete")]
    today = next((d for d in profiles if d.get("running")), None)
    if len(done) < 2:
        return {"status": "EMPTY", "generated_at": now.isoformat()}
    for day in profiles:
        day["t0"], day["t1"] = _ts(day["start"]), _ts(day["end"])
    group, comp = _group_back(done)
    balance = len(group) > 1
    mig_n, mig_s = _migration(done)
    yesterday = done[-1]
    ref = comp if balance else yesterday
    today_vs = None
    if today:
        today_vs = "inside" if _overlap(ref, today) >= OVERLAP else "below" if today["poc"] < ref["poc"] else "above"
    ref_days = (group if balance else done[-3:]) + ([today] if today else [])
    r_step, r_vol = _rebin(ref_days)
    thin = sorted((z for z in _thin_areas(r_step, r_vol) if min(abs(z[0] - price), abs(z[1] - price)) / price < THIN_NEAR),
                  key=lambda z: min(abs(z[0] - price), abs(z[1] - price)))[:2]

    closed = [c for c in candles_all if c.get("closed", True)][-168:]
    if len(closed) < 2:
        return {"status": "EMPTY", "generated_at": now.isoformat()}
    pivots = _zigzag(closed, SWING)
    highs = [x for x in pivots if x[0] == "H"]
    lows = [x for x in pivots if x[0] == "L"]
    if len(highs) >= 2 and len(lows) >= 2:
        (h0, h1), (l0, l1) = (x[2] for x in highs[-2:]), (x[2] for x in lows[-2:])
        struct = "up" if h1 > h0 and l1 > l0 else "down" if h1 < h0 and l1 < l0 else "mixed"
    else:
        struct = "mixed"
    struct_tf = "1h"
    if struct == "mixed" and htf_4h in ("UP", "DOWN"):
        struct, struct_tf = htf_4h.lower(), "4h"
    flow = _flow(closed, model)

    # IF-THEN: one with the trend, one against it (Uzi 16.12.2026: never two longs while sellers lead)
    last_high = next((x[2] for x in reversed(highs) if len(x) == 3), None)
    last_low = next((x[2] for x in reversed(lows) if len(x) == 3), None)
    low_edge = min(c["low"] for c in closed[-36:])
    high_edge = max(c["high"] for c in closed[-36:])

    old = _old_extremes(candles_all, price, now)

    def above(frm: float) -> float | None:
        c = sorted(x for x in [today and today["poc"], yesterday["val"], yesterday["poc"], ref["poc"], ref["vah"]] + [z[0] for z in thin]
                   if x and x > frm * (1 + MIN_TARGET))
        # beyond all recent value: the next old high is the target, not "nothing"
        c = c or sorted(x for x in [old["pwh"], *old["open_highs"]] if x and x > frm * (1 + MIN_TARGET))
        return c[0] if c else None

    def below(frm: float) -> float | None:
        c = sorted((x for x in [today and today["poc"], yesterday["vah"], yesterday["poc"], ref["poc"], ref["val"]] + [z[1] for z in thin]
                    if x and x < frm * (1 - MIN_TARGET)), reverse=True)
        c = c or sorted((x for x in [old["pwl"], *old["open_lows"]] if x and x < frm * (1 - MIN_TARGET)), reverse=True)
        return c[0] if c else None

    plans: list[dict[str, Any]] = []
    broke = None
    if balance:
        val, vah = ref["val"], ref["vah"]  # the middle, or the far edge when the middle is too close to the entry
        plans = [{"side": "long", "kind": "fail_down", "level": val,
                  "target": next((x for x in (ref["poc"], vah) if x > val * (1 + MIN_TARGET)), None)},
                 {"side": "short", "kind": "fail_up", "level": vah,
                  "target": next((x for x in (ref["poc"], val) if x < vah * (1 - MIN_TARGET)), None)}]
    elif struct == "down" or (struct == "mixed" and mig_s < 0):
        res = last_high if last_high and last_high > price * 1.002 else \
            next((x for x in sorted([yesterday["val"], yesterday["poc"]]) if x > price * 1.002), None)
        if res:
            plans = [{"side": "short", "kind": "with_trend", "level": res,
                      "target": low_edge if low_edge < res * (1 - MIN_TARGET) else below(res)},
                     {"side": "long", "kind": "against_trend", "level": res, "target": above(res)}]
        else:
            # price is already above the last lower high: that broken level decides (trap or real break), not a far low
            brk = last_high or max(yesterday["val"], yesterday["poc"])
            plans = [{"side": "short", "kind": "trap", "level": brk,
                      "target": low_edge if low_edge < brk * (1 - MIN_TARGET) else below(brk)},
                     {"side": "long", "kind": "broken", "level": brk, "target": above(price)}]
            broke = _break(closed, model.get("oi") or {}, brk, "up")
    else:
        sup = last_low if last_low and last_low < price * 0.998 else \
            next((x for x in sorted([yesterday["vah"], yesterday["poc"]], reverse=True) if x < price * 0.998), None)
        if sup:
            plans = [{"side": "long", "kind": "with_trend", "level": sup,
                      "target": high_edge if high_edge > sup * (1 + MIN_TARGET) else above(sup)},
                     {"side": "short", "kind": "against_trend", "level": sup, "target": below(sup)}]
        else:
            brk = last_low or min(yesterday["vah"], yesterday["poc"])
            plans = [{"side": "long", "kind": "trap", "level": brk,
                      "target": high_edge if high_edge > brk * (1 + MIN_TARGET) else above(brk)},
                     {"side": "short", "kind": "broken", "level": brk, "target": below(price)}]
            broke = _break(closed, model.get("oi") or {}, brk, "down")
    if broke and broke["state"] == "confirmed":
        plans.reverse()  # the plan whose condition is met comes first

    ref_days_all = done + ([today] if today else [])
    n_step, n_vol = _rebin(ref_days_all)
    since = now.timestamp() - SERIES_HOURS * 3600
    days = [{"label": d.get("label"), "poc": d["poc"], "val": d["val"], "vah": d["vah"], "delta": d.get("delta"),
             "running": bool(d.get("running")), "in_range": balance and d in group} for d in (done[-6:] + ([today] if today else []))]
    oi = model.get("oi") or {}
    return {
        "status": "OK", "schema": "desk/1", "symbol": model.get("symbol") or "BTCUSDT", "generated_at": now.isoformat(),
        "price": price,
        "auction": {"state": "balance" if balance else "migrating" if mig_n else "unchanged",
                    "range": {"val": comp["val"], "poc": comp["poc"], "vah": comp["vah"], "days": len(group),
                              "since": group[0].get("label")} if balance else None,
                    "migration": {"days": mig_n, "direction": "up" if mig_s > 0 else "down" if mig_s < 0 else None,
                                  "pocs": [d["poc"] for d in done[-(mig_n + 1):]] if mig_n else []},
                    "today": today_vs, "today_poc": today["poc"] if today else None,
                    "yesterday": {"poc": yesterday["poc"], "val": yesterday["val"], "vah": yesterday["vah"]},
                    # the last complete profile is an older day when yesterday's data has a hole
                    "older_day": yesterday.get("label") if now.timestamp() - yesterday["t1"] >= 86400 else None,
                    "days": days, "thin": [list(z) for z in thin], "tpo": _tpo_sessions(model),
                    "naked": _naked(model, price),
                    "nodes": {"days": len(ref_days_all), **_nodes(n_step, n_vol, price)},
                    "profile": {"step": r_step, "rows": [[p, v] for p, v in r_vol.items() if abs(p - price) / price < 0.08]}},
        "flow": flow,
        "week": _week(candles_all, price, now),
        "imbalances": _imbalances(model, closed, price, now),
        "absorptions": _absorptions(model, closed),
        "sessions": _sessions(model, now),
        "marks": {**_marks(candles_all, pivots, price, now), **old},
        "price_read": {"structure": struct, "tf": struct_tf, "last_high": last_high, "last_low": last_low,
                       "low_edge": low_edge, "high_edge": high_edge, "break": broke},
        "plans": plans[:2],
        "positioning": {"gamma": _gamma(gamma, price), "liq": _liq_clusters(model),
                        "funding": (model.get("funding") or {}).get("current_8h"),
                        "oi_last_usd": oi.get("last_usd"), "oi_stale": bool(oi.get("stale"))},
        "group_mood": mood if mood in ("up", "down", "mixed") else None,
        "usd": dict(usd) if usd and usd.get("status") == "OK" else None,  # USDT.D, DXY, US stocks (usd_context)
        "series": {"cvd_perp": _series((model.get("cvd") or {}).get("perp") or [], since),
                   "cvd_spot": _series((model.get("cvd") or {}).get("spot") or [], since),
                   "oi": _series(oi.get("points") or [], since),
                   "funding": _series((model.get("funding") or {}).get("points") or [], since, col=2),
                   "price": [[c["time"], c["close"]] for c in candles_all if c["time"] >= since]},
        "candles": [[c["time"], c["open"], c["high"], c["low"], c["close"]] for c in candles_all[-CANDLES_KEPT:]],  # drawn on /bitcoin
    }


# ---------------- words ----------------
TEXT = {
    "en": {
        "balance": "Balance for {n} days: value overlaps since {since}. Read it as ONE range {val}–{vah}, mid {poc}. Trade the edges, not the middle.",
        "migrating": "Value moving {dir}: fair price shifted {n} day(s) in a row ({chain}). No overlap, so no combined range.",
        "unchanged": "Value unchanged: yesterday {val}–{vah}, fair price {poc}.",
        "today_inside": " Today builds inside it so far.", "today_out": " Today builds {where} it so far (fair price {poc}).",
        "higher": "higher", "lower": "lower", "below": "below", "above": "above",
        "kinds": {"longs_closing": "longs closing out: no new shorts came in, little fuel for a fast bounce",
                  "shorts_opening": "new shorts opening: fresh shorts sit above, fuel for a squeeze if price reclaims the last lower high",
                  "longs_opening": "new longs opening: buyers add positions",
                  "shorts_covering": "shorts covering: no new longs came in, the move can fade",
                  "mixed": "mixed positioning: open interest barely changed", "unclear": "unclear: open interest data is stale"},
        "flow": "Last big move {mv:+.1f}% ({a} → {b}): {oi}{cvd}{liq}. Read: {kind}.",
        "oi": "open interest {v:+.1f}%, ", "cvd": "net {side} {v:,.0f} BTC", "buying": "buying", "selling": "selling",
        "liq": ", big liquidations longs ${l:.0f}M / shorts ${s:.0f}M",
        "absorbed_buying": " Buyers were net aggressive but price fell: buying got absorbed.",
        "absorbed_selling": " Sellers were net aggressive but price rose: selling got absorbed.",
        "quiet": "No move above 2.5% in the last week: nothing to read from positioning.",
        "struct": {"down": "lower highs and lower lows: sellers lead", "up": "higher highs and higher lows: buyers lead", "mixed": "no clean structure"},
        "price": "{tf} structure: {s}.", "thin": " Thin area(s), little traded, price moves fast and often fills them later: {z}.",
        "plan": {"with_trend_short": "WITH THE TREND: IF a bounce into {lv} is rejected (1h closes back under it, no new longs) THEN short{t}.",
                 "against_trend_long": "AGAINST THE TREND: IF 1h closes above {lv} AND open interest rises (new longs) THEN the lower-high pattern is broken: long{t}.",
                 "with_trend_long": "WITH THE TREND: IF a dip into {lv} is bought (1h closes back above it, no new shorts) THEN long{t}.",
                 "against_trend_short": "AGAINST THE TREND: IF 1h closes under {lv} AND open interest rises (new shorts) THEN the higher-low pattern is broken: short{t}.",
                 "fail_down_long": "IF a break under {lv} fails (back inside within 2 candles, sellers absorbed) THEN long{t}.",
                 "fail_up_short": "IF a break above {lv} fails (back inside within 2 candles, buyers absorbed) THEN short{t}.",
                 "trap_short": "PRICE IS ABOVE {lv}: IF 1h closes back under it THEN the break was a trap: short{t}.",
                 "trap_long": "PRICE IS UNDER {lv}: IF 1h closes back above it THEN the break was a trap: long{t}.",
                 "broken_long": "IF 1h closes stay above {lv} AND open interest rises (new longs) THEN the lower-high pattern is broken: long{t}.",
                 "broken_short": "IF 1h closes stay under {lv} AND open interest rises (new shorts) THEN the higher-low pattern is broken: short{t}."},
        "to": " to {t}",
    },
    "de": {
        "balance": "Seit {n} Tagen Balance: der Wert überlappt seit {since}. Als EINE Spanne lesen: {val}–{vah}, Mitte {poc}. Ränder handeln, nicht die Mitte.",
        "migrating": "Wert wandert {dir}: der faire Preis hat sich {n} Tag(e) in Folge verschoben ({chain}). Keine Überlappung, also keine gemeinsame Spanne.",
        "unchanged": "Wert unverändert: gestern {val}–{vah}, fairer Preis {poc}.",
        "today_inside": " Heute bisher innerhalb.", "today_out": " Heute bisher {where} (fairer Preis {poc}).",
        "higher": "höher", "lower": "tiefer", "below": "darunter", "above": "darüber",
        "kinds": {"longs_closing": "Longs steigen aus: keine neuen Shorts, wenig Treibstoff für einen schnellen Rücksprung",
                  "shorts_opening": "neue Shorts gehen auf: frische Shorts liegen darüber, Treibstoff für einen Squeeze, wenn der Preis das letzte tiefere Hoch zurückholt",
                  "longs_opening": "neue Longs gehen auf: Käufer bauen Positionen auf",
                  "shorts_covering": "Shorts schließen: keine neuen Longs, die Bewegung kann auslaufen",
                  "mixed": "gemischt: Open Interest kaum verändert", "unclear": "unklar: Open-Interest-Daten sind alt"},
        "flow": "Letzte große Bewegung {mv:+.1f} % ({a} → {b}): {oi}{cvd}{liq}. Lesart: {kind}.",
        "oi": "Open Interest {v:+.1f} %, ", "cvd": "netto {side} {v:,.0f} BTC", "buying": "gekauft", "selling": "verkauft",
        "liq": ", große Liquidationen Longs {l:.0f} Mio. $ / Shorts {s:.0f} Mio. $",
        "absorbed_buying": " Käufer waren netto aggressiv, aber der Preis fiel: Kaufdruck wurde aufgefangen.",
        "absorbed_selling": " Verkäufer waren netto aggressiv, aber der Preis stieg: Verkaufsdruck wurde aufgefangen.",
        "quiet": "Keine Bewegung über 2,5 % in der letzten Woche: aus der Positionierung ist nichts zu lesen.",
        "struct": {"down": "tiefere Hochs und tiefere Tiefs: Verkäufer führen", "up": "höhere Hochs und höhere Tiefs: Käufer führen", "mixed": "keine klare Struktur"},
        "price": "Struktur {tf}: {s}.", "thin": " Dünne Stelle(n), wenig gehandelt, dort läuft der Preis schnell und füllt sie oft später: {z}.",
        "plan": {"with_trend_short": "MIT DEM TREND: WENN ein Rücklauf an {lv} abgewiesen wird (1h schließt wieder darunter, keine neuen Longs) DANN Short{t}.",
                 "against_trend_long": "GEGEN DEN TREND: WENN 1h über {lv} schließt UND Open Interest steigt (neue Longs) DANN ist das Muster tieferer Hochs gebrochen: Long{t}.",
                 "with_trend_long": "MIT DEM TREND: WENN ein Rücksetzer an {lv} gekauft wird (1h schließt wieder darüber, keine neuen Shorts) DANN Long{t}.",
                 "against_trend_short": "GEGEN DEN TREND: WENN 1h unter {lv} schließt UND Open Interest steigt (neue Shorts) DANN ist das Muster höherer Tiefs gebrochen: Short{t}.",
                 "fail_down_long": "WENN ein Bruch unter {lv} scheitert (binnen 2 Kerzen zurück, Verkäufer aufgefangen) DANN Long{t}.",
                 "fail_up_short": "WENN ein Bruch über {lv} scheitert (binnen 2 Kerzen zurück, Käufer aufgefangen) DANN Short{t}.",
                 "trap_short": "KURS IST ÜBER {lv}: WENN 1h wieder darunter schließt, DANN war der Bruch eine Falle: Short{t}.",
                 "trap_long": "KURS IST UNTER {lv}: WENN 1h wieder darüber schließt, DANN war der Bruch eine Falle: Long{t}.",
                 "broken_long": "WENN 1h über {lv} bleibt UND Open Interest steigt (neue Longs), DANN ist das Muster tieferer Hochs gebrochen: Long{t}.",
                 "broken_short": "WENN 1h unter {lv} bleibt UND Open Interest steigt (neue Shorts), DANN ist das Muster höherer Tiefs gebrochen: Short{t}."},
        "to": " bis {t}",
    },
}


def _dated(text: str, auction: Mapping[str, Any]) -> str:
    """"yesterday" only when it is yesterday, otherwise the date of the profile used."""
    older = auction.get("older_day")
    return text.replace("yesterday", older).replace("gestern", older) if older else text


def reading(desk: Mapping[str, Any], lang: str = "en") -> dict[str, Any]:
    """The live interpretation as plain sentences: auction, flow, price, IF-THEN."""
    w = TEXT["de" if lang == "de" else "en"]
    a = desk["auction"]
    if a["state"] == "balance":
        r = a["range"]
        auction = w["balance"].format(n=r["days"], since=r["since"], val=_k(r["val"]), vah=_k(r["vah"]), poc=_k(r["poc"]))
    elif a["state"] == "migrating":
        m = a["migration"]
        auction = w["migrating"].format(dir=w["higher" if m["direction"] == "up" else "lower"], n=m["days"],
                                        chain=" › ".join(_k(x) for x in m["pocs"]))
    else:
        y = a["yesterday"]
        auction = _dated(w["unchanged"], a).format(val=_k(y["val"]), vah=_k(y["vah"]), poc=_k(y["poc"]))
    if a.get("today") == "inside":
        auction += w["today_inside"]
    elif a.get("today"):
        auction += w["today_out"].format(where=w[a["today"]], poc=_k(a["today_poc"]))
    f = desk.get("flow")
    if f:
        flow = w["flow"].format(
            mv=f["move_pct"], a=_k(f["from"]), b=_k(f["to"]),
            oi=w["oi"].format(v=f["oi_pct"]) if f["oi_pct"] is not None else "",
            cvd=w["cvd"].format(side=w["buying" if f["cvd_btc"] > 0 else "selling"], v=abs(f["cvd_btc"])) if f["cvd_btc"] is not None else "",
            liq=w["liq"].format(l=f["liq_long_usd"] / 1e6, s=f["liq_short_usd"] / 1e6) if f["liq_long_usd"] + f["liq_short_usd"] > 0 else "",
            kind=w["kinds"][f["kind"]])
        if f.get("absorbed"):
            flow += w["absorbed_" + f["absorbed"]]
    else:
        flow = w["quiet"]
    p = desk["price_read"]
    price = w["price"].format(tf=p["tf"], s=w["struct"][p["structure"]])
    if a["thin"]:
        price += w["thin"].format(z=", ".join(f"{_k(x)}–{_k(y)}" for x, y in a["thin"]))
    plans = []
    for plan in desk.get("plans") or []:
        key = f"{plan['kind']}_{plan['side']}"
        text = w["plan"].get(key)
        if text:
            plans.append({"side": plan["side"], "text": text.format(lv=_k(plan["level"]),
                                                                       t=w["to"].format(t=_k(plan["target"])) if plan.get("target") else "")})
    return {"auction": auction, "flow": flow, "price": price, "plans": plans}


# ---------------- small pictures ----------------
WEEK_TEXT = {
    "en": {"weekend": "Weekend range {lo}–{hi}", "vol": " (volume {r} % of a weekday)", "monday": ", Monday {lo}–{hi}",
           "monday_inside": "Monday stayed inside the weekend.", "monday_weekend_high": "Monday was rejected at the weekend high.",
           "monday_weekend_low": "Monday held at the weekend low.", "monday_high_rejected": "Later in the week the price was rejected at Monday's high.",
           "monday_low_rejected": "Later in the week Monday's low held.", "monday_high_broken": "Monday's high has been broken (close above).",
           "monday_low_broken": "Monday's low has been broken (close below).", "broke_down": "The week left the weekend range downwards.",
           "broke_up": "The week left the weekend range upwards.",
           "where": {"above": "Price above the weekend", "below": "Price below the weekend", "inside": "Price inside the weekend"},
           "vs_monday": {"above": " and above Monday's high.", "below": " and below Monday's low.", "inside": ", inside Monday's range."}},
    "de": {"weekend": "Wochenende {lo}–{hi}", "vol": " (Volumen {r} % eines Werktags)", "monday": ", Montag {lo}–{hi}",
           "monday_inside": "Montag blieb in der Wochenend-Spanne.", "monday_weekend_high": "Montag wurde am Wochenend-Hoch abgewiesen.",
           "monday_weekend_low": "Montag hielt am Wochenend-Tief.", "monday_high_rejected": "Später in der Woche wurde der Kurs am Montag-Hoch abgewiesen.",
           "monday_low_rejected": "Später in der Woche hielt das Montag-Tief.", "monday_high_broken": "Montag-Hoch ist gebrochen (Schluss darüber).",
           "monday_low_broken": "Montag-Tief ist gebrochen (Schluss darunter).", "broke_down": "Die Woche hat das Wochenende nach unten verlassen.",
           "broke_up": "Die Woche hat das Wochenende nach oben verlassen.",
           "where": {"above": "Kurs über dem Wochenende", "below": "Kurs unter dem Wochenende", "inside": "Kurs im Wochenende"},
           "vs_monday": {"above": " und über dem Montag-Hoch.", "below": " und unter dem Montag-Tief.", "inside": ", in der Montag-Spanne."}},
}


def week_text(desk: Mapping[str, Any] | None, lang: str = "en") -> str:
    """The week in plain words: weekend range, Monday, what the week did with them, where the price is now."""
    week = (desk or {}).get("week")
    if not week:
        return ""
    w = WEEK_TEXT["de" if lang == "de" else "en"]
    wk, mon = week["weekend"], week.get("monday")
    head = w["weekend"].format(lo=_k(wk["low"]), hi=_k(wk["high"]))
    if wk.get("volume_ratio"):
        head += w["vol"].format(r=round(wk["volume_ratio"] * 100))
    if mon:
        head += w["monday"].format(lo=_k(mon["low"]), hi=_k(mon["high"]))
    parts = [head + "."] + [w[e] for e in week["events"] if e in w]
    now = w["where"][week["where"]] + (w["vs_monday"][week["vs_monday"]] if week.get("vs_monday") else ".")
    return " ".join(parts + [now])


# Named lines on the /desk chart (Uzi 16.12.2026 17:32: "da steht nicht mal richtig drauf, was für eine Sache das
# ist"): only the levels the read above talks about, each with its name beside the price axis, nearest first wins
# when two lie closer than LINE_MERGE (their names are joined). Far away levels (gamma walls, liquidation clusters
# beyond LINE_NEAR) stay off the chart; the columns below still list them.
LINE_MERGE = 0.0015
LINE_NEAR = 0.08
# Shown wherever the rules give a direction, a plan or a target (Uzi 22.12.2026: "dann musst du das auch kennzeichnen").
UNTESTED = {"en": "Untested: these rules are first estimates, not checked on past data. Not a signal.",
            "de": "Ungetestet: Die Regeln sind erste Schätzwerte, nicht an alten Daten geprüft. Kein Signal."}

# Directional marks say which read, market and timeframe they belong to (B2). Levels stay plain names.
READ_PREFIX = {"en": "Market read (1h, BTC): ", "de": "Markt-Read (1h, BTC): "}
DIRECTION_KEYS = ("trigger", "t_short", "t_long", "imb_buy", "imb_sell", "abs_buying", "abs_selling", "ote")

LINE_NAMES = {
    "en": {"trigger": "If-then level (untested)", "t_short": "Target short (untested)", "t_long": "Target long (untested)", "poc_y": "POC yesterday",
           "vah_y": "Value high yesterday", "val_y": "Value low yesterday", "r_high": "Range high", "r_low": "Range low",
           "r_poc": "Range POC", "call_wall": "Call wall", "put_wall": "Put wall", "liq": "Liquidation cluster (model)",
           "mon_hi": "Monday high", "mon_lo": "Monday low", "wk_hi": "Weekend high", "wk_lo": "Weekend low",
           "imb_buy": "Buy imbalance", "imb_sell": "Sell imbalance", "abs_buying": "Absorption (buying absorbed)",
           "abs_selling": "Absorption (selling absorbed)", "sess": "POC {s}", "pdh": "Previous day high (PDH)",
           "pdl": "Previous day low (PDL)", "ema_1h": "EMA 200 (1h)", "ema_4h": "EMA 200 (4h)", "month_open": "Monthly open",
           "ote": "OTE {side} {f}", "pwh": "Last week high", "pwl": "Last week low",
           "old_hi": "Old high", "old_lo": "Old low", "hvn": "High-volume node (HVN)", "lvn": "Low-volume node (LVN)"},
    "de": {"trigger": "Wenn-Dann-Marke (ungetestet)", "t_short": "Ziel Short (ungetestet)", "t_long": "Ziel Long (ungetestet)", "poc_y": "POC gestern",
           "vah_y": "Wert oben gestern", "val_y": "Wert unten gestern", "r_high": "Spanne oben", "r_low": "Spanne unten",
           "r_poc": "Spanne POC", "call_wall": "Call-Wand", "put_wall": "Put-Wand", "liq": "Liquidations-Cluster (Modell)",
           "mon_hi": "Montag-Hoch", "mon_lo": "Montag-Tief", "wk_hi": "Wochenende oben", "wk_lo": "Wochenende unten",
           "imb_buy": "Kauf-Imbalance", "imb_sell": "Verkaufs-Imbalance", "abs_buying": "Absorption (Käufe geschluckt)",
           "abs_selling": "Absorption (Verkäufe geschluckt)", "sess": "POC {s}", "pdh": "Vortag-Hoch (PDH)",
           "pdl": "Vortag-Tief (PDL)", "ema_1h": "EMA 200 (1h)", "ema_4h": "EMA 200 (4h)", "month_open": "Monatsanfang",
           "ote": "OTE {side} {f}", "pwh": "Vorwochen-Hoch", "pwl": "Vorwochen-Tief",
           "old_hi": "Altes Hoch", "old_lo": "Altes Tief", "hvn": "Volumen-Hoch (HVN)", "lvn": "Volumen-Loch (LVN)"},
}


def chart_lines(desk: Mapping[str, Any] | None, lang: str = "en") -> list[dict[str, Any]]:
    """Price lines for the chart: [{price, title, color, dashed, width}], in order of importance."""
    if not desk or desk.get("status") != "OK":
        return []
    names = LINE_NAMES["de" if lang == "de" else "en"]
    prefix = READ_PREFIX["de" if lang == "de" else "en"]

    def name(key: str, **fmt: Any) -> str:
        title = names[key].format(**fmt) if fmt else names[key]
        return prefix + title if key in DIRECTION_KEYS else title

    price = desk["price"]
    wanted: list[tuple[float | None, str, str, bool | str, int]] = []
    for plan in desk.get("plans") or []:
        wanted.append((plan.get("level"), name("trigger"), "#e8ecf3", False, 2))
        side = "t_short" if plan["side"] == "short" else "t_long"
        wanted.append((plan.get("target"), name(side), "#ef5350" if side == "t_short" else "#26a69a", True, 1))
    a = desk["auction"]
    if a.get("range"):
        r = a["range"]
        wanted += [(r["vah"], names["r_high"], "#ff9f43", False, 1), (r["poc"], names["r_poc"], "#ff9f43", True, 1),
                   (r["val"], names["r_low"], "#ff9f43", False, 1)]
    elif a.get("yesterday"):
        y = a["yesterday"]
        wanted += [(y.get("poc"), _dated(names["poc_y"], desk["auction"]), "#f5c542", False, 1), (y.get("vah"), _dated(names["vah_y"], desk["auction"]), "#4c8dff", True, 1),
                   (y.get("val"), _dated(names["val_y"], desk["auction"]), "#4c8dff", True, 1)]
    week = desk.get("week") or {}
    if week.get("monday"):
        wanted += [(week["monday"]["high"], names["mon_hi"], "#3ddc97", False, 1), (week["monday"]["low"], names["mon_lo"], "#ff6b6b", False, 1)]
    if week.get("weekend"):
        wanted += [(week["weekend"]["high"], names["wk_hi"], "#9aa4b2", True, 1), (week["weekend"]["low"], names["wk_lo"], "#9aa4b2", True, 1)]
    mk = desk.get("marks") or {}
    wanted += [(mk.get("pdh"), names["pdh"], "#56c8f5", False, 1), (mk.get("pdl"), names["pdl"], "#56c8f5", False, 1),
               (mk.get("ema_4h"), names["ema_4h"], "#c792ea", False, 2), (mk.get("ema_1h"), names["ema_1h"], "#c792ea", True, 1),
               (mk.get("month_open"), names["month_open"], "#a3be8c", True, 1),
               (mk.get("pwh"), names["pwh"], "#4c8dff", False, 1), (mk.get("pwl"), names["pwl"], "#4c8dff", False, 1)]
    wanted += [(x, names["old_hi"], "#9aa4b2", False, 1) for x in mk.get("open_highs") or []]
    wanted += [(x, names["old_lo"], "#9aa4b2", False, 1) for x in mk.get("open_lows") or []]
    ote = mk.get("ote")
    if ote and ote["where"] != "broken":
        side = "Long" if ote["side"] == "long" else "Short"
        near, far = (ote["high"], ote["low"]) if ote["side"] == "long" else (ote["low"], ote["high"])
        wanted += [(near, name("ote", side=side, f="0.618"), "#ffb86b", "dotted", 1),
                   (far, name("ote", side=side, f="0.786"), "#ffb86b", "dotted", 1)]
    for z in (desk.get("imbalances") or [])[:2]:
        wanted.append(((z["low"] + z["high"]) / 2, name("imb_" + z["side"]), "#26a69a" if z["side"] == "buy" else "#ef5350", "dotted", 1))
    nodes = a.get("nodes") or {}
    wanted += [(z["mid"], names["hvn"], "#7db4ff", False, 2) for z in nodes.get("hvn") or []]
    wanted += [(z["mid"], names["lvn"], "#f59e0b", "dotted", 1) for z in nodes.get("lvn") or []]
    for a_ in (desk.get("absorptions") or [])[-1:]:
        wanted.append((a_["price"], name("abs_" + a_["kind"]), "#e8ecf3", True, 1))
    done_s = [x for x in desk.get("sessions") or [] if not x["running"]]
    if done_s:
        wanted.append((done_s[-1]["poc"], names["sess"].format(s=SESSION_NAMES[done_s[-1]["name"]]), "#f5c542", True, 1))
    pos = desk.get("positioning") or {}
    for lv in (pos.get("gamma") or {}).get("levels") or []:
        if lv.get("key") in ("call_wall", "put_wall"):
            wanted.append((lv.get("price"), names[lv["key"]], "#3ddc97" if lv["key"] == "call_wall" else "#ff6b6b", True, 1))
    for lv in pos.get("liq") or []:
        wanted.append((lv.get("price"), names["liq"], "#b07cff", True, 1))
    out: list[dict[str, Any]] = []
    for value, title, color, dashed, width in wanted:
        if not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value / price - 1) > LINE_NEAR:
            continue
        twin = next((o for o in out if abs(o["price"] / value - 1) <= LINE_MERGE), None)
        if twin:
            add = title[len(prefix):] if title.startswith(prefix) and twin["title"].startswith(prefix) else title
            if add not in twin["title"]:
                twin["title"] += " · " + add
            continue
        out.append({"price": round(float(value), 1), "title": title, "color": color, "dashed": dashed is True,
                    "dotted": dashed == "dotted", "width": width})
    return out


# The short answer on top of /desk (Uzi 16.12.2026 17:41: "TIM ist so gestimmt, das ist der Trade. Fertig. Nächste
# Zone, wie sieht's aktuell aus?"). Rules only, no AI call, so a recompute costs nothing: the lean is four votes
# (structure, value migration, the last move's flow, the dollar side: USDT.D / DXY / US stocks), the trade is if-then 1, the status says where the price is.
AT_LEVEL = 0.003   # within 0.3 % of the if-then level: "at the level now"
CROSS_GAP = 60.0   # seconds: a level crossed again within a minute does not start another recompute

_FLOW_VOTE = {"shorts_opening": -1, "longs_closing": -1, "longs_opening": 1, "shorts_covering": 1}


def break_text(desk: Mapping[str, Any], lang: str = "en") -> str:
    """One sentence on a level the price has just broken; empty without one."""
    b = desk["price_read"].get("break")
    if not b:
        return ""
    t = (lambda d, e: d) if lang == "de" else (lambda d, e: e)
    lv, up, n = _k(b["level"]), b["side"] == "up", b["closes"]
    where = t("über", "above") if up else t("unter", "under")
    if not n:
        return t(f"Kurs ist {where} {lv}, aber noch keine Stunde hat dort geschlossen.", f"Price is {where} {lv}, but no hour has closed there yet.")
    out = t(f"{n} Stundenschluss {where} {lv}" if n == 1 else f"{n} Stundenschlüsse in Folge {where} {lv}",
            f"{n} hourly close {where} {lv}" if n == 1 else f"{n} hourly closes in a row {where} {lv}")
    if b["oi_pct"] is not None:
        out += t(f", Open Interest seitdem {b['oi_pct']:+.1f} %", f", open interest since then {b['oi_pct']:+.1f}%")
    return out + (t(": Der Bruch ist bestätigt.", ": the break is confirmed.") if b["state"] == "confirmed" else t(": Der Bruch ist noch nicht bestätigt.", ": the break is not confirmed yet."))


def verdict(desk: Mapping[str, Any] | None, lang: str = "en") -> dict[str, Any] | None:
    """Lean, the trade, where the price is now and the next named zone above and below."""
    if not desk or desk.get("status") != "OK":
        return None
    a, p, f = desk["auction"], desk["price_read"], desk.get("flow") or {}
    structure = {"down": -1, "up": 1}.get(p.get("structure"), 0)
    broke = p.get("break") or {}
    if broke.get("state") == "holding":      # an hourly close beyond the level: the old pattern no longer counts
        structure = 0
    elif broke.get("state") == "confirmed":  # TIM's own condition (closes stay, open interest rises) is met
        structure = 1 if broke["side"] == "up" else -1
    votes = {"structure": structure,
             "value": {"down": -1, "up": 1}.get((a.get("migration") or {}).get("direction"), 0) if a.get("state") == "migrating" else 0,
             "flow": _FLOW_VOTE.get(f.get("kind"), 0),
             "usd": int((desk.get("usd") or {}).get("vote") or 0)}  # Uzi 17.12.2026: the dollar side as a fourth voice
    score = sum(votes.values())
    lean = "short" if score < 0 else "long" if score > 0 else "neutral"
    price = desk["price"]
    plans = desk.get("plans") or []
    if lean == "neutral" and plans:  # a range: the edge nearest the price
        trade = min(plans, key=lambda x: abs(x["level"] - price))
    else:
        trade = next((x for x in plans if x["side"] == lean), None)  # never a trade against the lean
    status, dist = None, None
    if trade:
        dist = (trade["level"] - price) / price * 100
        target = trade.get("target")
        if target and ((trade["side"] == "short" and price <= target) or (trade["side"] == "long" and price >= target)):
            status = "target_done"
        elif abs(dist) <= AT_LEVEL * 100:
            status = "at_level"
        else:
            status = "wait"
    lines = chart_lines(desk, lang)
    above = min((x for x in lines if x["price"] > price), key=lambda x: x["price"], default=None)
    below = max((x for x in lines if x["price"] < price), key=lambda x: x["price"], default=None)
    return {"lean": lean, "strength": "strong" if abs(score) >= 2 else "weak" if score else "none", "votes": votes,
            "trade": trade, "status": status, "distance_pct": dist, "above": above, "below": below}


def crossed(before: float | None, now: float | None, desk: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The named line (if-then level, target, value edge, wall) the price passed between two looks, else None."""
    if not before or not now or before == now:
        return None
    lo, hi = sorted((before, now))
    passed = [x for x in chart_lines(desk) if lo < x["price"] <= hi or lo <= x["price"] < hi]
    return min(passed, key=lambda x: abs(x["price"] - now)) if passed else None


def spark(points: Sequence[Sequence[float]], color: str, height: int = 70, width: int = 320, zero: bool = False,
          label: Callable[[float], str] | None = None) -> str:
    """A small line of a series (SVG, no script): first and last value written at the ends."""
    pts = [p for p in points if p and p[1] is not None]
    if len(pts) < 2:
        return "<p class='dk-none'>–</p>"
    t0, t1 = pts[0][0], pts[-1][0]
    lo, hi = min(p[1] for p in pts), max(p[1] for p in pts)
    if zero:
        lo, hi = min(lo, 0), max(hi, 0)
    span = (hi - lo) or 1
    x = lambda t: 4 + (t - t0) / max(1, t1 - t0) * (width - 8)
    y = lambda v: 6 + (hi - v) / span * (height - 12)
    line = " ".join(f"{x(t):.1f},{y(v):.1f}" for t, v in pts)
    base = f"<line x1='0' x2='{width}' y1='{y(0):.1f}' y2='{y(0):.1f}' class='dk-zero'/>" if zero and lo < 0 < hi else ""
    fmt = label or (lambda v: f"{v:,.0f}")
    return (f"<svg class='dk-spark' viewBox='0 0 {width} {height}' preserveAspectRatio='none' role='img' aria-label='line'>{base}"
            f"<polyline points='{line}' fill='none' stroke='{color}' stroke-width='1.8' vector-effect='non-scaling-stroke'/></svg>"
            f"<div class='dk-ends'><span>{html.escape(fmt(pts[0][1]))}</span><span>{html.escape(fmt(pts[-1][1]))}</span></div>")


def value_ladder(desk: Mapping[str, Any], de: bool = False) -> str:
    """Each day's value area as a box with its fair price, side by side: a staircase = value migrates, boxes on top of
    each other = overlap; the combined range in orange; the volume of the reference days on the right."""
    a = desk["auction"]
    days = a["days"]
    if not days:
        return ""
    price = desk["price"]
    prof = a["profile"]["rows"]
    lo = min([d["val"] for d in days] + [price] + [p for p, _ in prof[:1]])
    hi = max([d["vah"] for d in days] + [price])
    for z in a["thin"]:
        lo, hi = min(lo, z[0]), max(hi, z[1])
    pad = (hi - lo) * 0.06 or 50
    lo, hi = lo - pad, hi + pad
    W, H, left, right = 640, 300, 58, 520
    y = lambda v: 10 + (hi - v) / (hi - lo) * (H - 34)
    out = [f"<svg class='dk-ladder' viewBox='0 0 {W} {H}' role='img' aria-label='{'Wert je Tag' if de else 'Value per day'}'>"]
    raw = (hi - lo) / 5
    mag = 10 ** math.floor(math.log10(raw))
    step = min(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    g = math.ceil(lo / step) * step
    while g < hi:
        out.append(f"<line x1='{left}' x2='{W}' y1='{y(g):.1f}' y2='{y(g):.1f}' class='dk-grid'/>"
                   f"<text x='{left - 6}' y='{y(g) + 4:.1f}' class='dk-ax' text-anchor='end'>{g:,.0f}</text>")
        g += step
    for z0, z1 in a["thin"]:
        out.append(f"<rect x='{left}' y='{y(z1):.1f}' width='{W - left}' height='{y(z0) - y(z1):.1f}' class='dk-thin'/>")
    rng = a.get("range")
    if rng:
        out.append(f"<rect x='{left}' y='{y(rng['vah']):.1f}' width='{right - left}' height='{y(rng['val']) - y(rng['vah']):.1f}' class='dk-range'/>"
                   f"<line x1='{left}' x2='{right}' y1='{y(rng['poc']):.1f}' y2='{y(rng['poc']):.1f}' class='dk-rangemid'/>")
    col = (right - left) / len(days)
    for i, d in enumerate(days):
        x0 = left + i * col + col * 0.14
        w = col * 0.72
        cls = "dk-day dk-day--range" if d["in_range"] else "dk-day dk-day--now" if d["running"] else "dk-day"
        out.append(f"<rect x='{x0:.1f}' y='{y(d['vah']):.1f}' width='{w:.1f}' height='{max(2, y(d['val']) - y(d['vah'])):.1f}' class='{cls}'/>"
                   f"<line x1='{x0:.1f}' x2='{x0 + w:.1f}' y1='{y(d['poc']):.1f}' y2='{y(d['poc']):.1f}' class='dk-poc'/>"
                   f"<text x='{x0 + w / 2:.1f}' y='{H - 6}' class='dk-ax' text-anchor='middle'>{html.escape(('heute' if de else 'today') if d['running'] else str(d['label'] or ''))}</text>")
        if i:
            p0 = days[i - 1]
            out.append(f"<line x1='{x0 - col * 0.28:.1f}' x2='{x0:.1f}' y1='{y(p0['poc']):.1f}' y2='{y(d['poc']):.1f}' class='dk-link'/>")
    if prof:
        mx = max(v for _, v in prof) or 1
        st = a["profile"]["step"]
        for p, v in prof:
            if lo < p < hi:
                thin = any(z0 <= p < z1 for z0, z1 in a["thin"])
                out.append(f"<rect x='{right + 6}' y='{y(p + st):.1f}' width='{v / mx * (W - right - 10):.1f}' height='{max(1, y(p) - y(p + st) - 0.5):.1f}' class='{'dk-vol dk-vol--thin' if thin else 'dk-vol'}'/>")
    out.append(f"<line x1='{left}' x2='{W}' y1='{y(price):.1f}' y2='{y(price):.1f}' class='dk-price'/>"
               f"<text x='{left + 4}' y='{y(price) - 4:.1f}' class='dk-pricetext'>{price:,.0f}</text></svg>")
    return "".join(out)
