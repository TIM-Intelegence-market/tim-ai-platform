"""S63, Präregistrierung §§ 5–10. UTC, Millisekunden bis zur Übergabe an das Chartmodell."""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import subprocess
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from itertools import accumulate, pairwise
from pathlib import Path
from statistics import fmean

from src.dashboard import (
    bubble_sum,
    chart_live,
    footprint_data,
    market_desk,
    session_map,
)
from src.research_lab import protocol
from src.research_lab.backtest.indicators import atr
from src.research_lab.studies import s63_daten as data

ROOT = Path(__file__).resolve().parents[3]
PLAN = ROOT / "docs/research_lab/studien/S63_ACHT_QUELLEN_PRAEREGISTRIERUNG.md"
CODE = Path(__file__).resolve()
LOADER = Path(data.__file__).resolve()
SECTIONS = {name: (data._day_ms(a), data._day_ms(b)) for name, (a, b) in data.SECTIONS.items()}
GATE = {"training": 60, "validierung": 30}
MIN_TRADES = {"training": 50, "validierung": 25}
SEEDS = {"training": (6301, 6303, 6305), "validierung": (6302, 6304, 6306)}
CI_SEED, CI_LEVEL = 6307, 0.90
RUNS, FAMILY_SIZE = 10_000, 2
MIN_PF = 1.1
MIN_YEAR_TRADES, POSITIVE_YEARS = 5, 0.60
MS = 1000
MINUTE, HOUR, DAY = data.INTERVAL_MS["1m"], data.INTERVAL_MS["1h"], data.DAY_MS
QUARTER, HALF = data.INTERVAL_MS["15m"], 30 * MINUTE
WINDOW, ATR_PERIOD, TIME_STOP = 500, 14, 96
PAIR_SLACK = 100  # so viele 30m-Paare dürfen wegen Lücken fehlen, ohne dass das Fenster schrumpft
PROFILE_DAYS, COMPLETE, TICK, BINS = 14, 1426, 5, 40
VALUE_HOURS, POC_DISTANCE = 4, 0.15
ZONE, ATR_PAD, REWARD = 0.005, 0.25, 2
WIN_COST, LOSS_COST = 0.0016, 0.0018
CVD_HOURS, ORDER_HOURS, ORDER_LIMIT, ORDER_DELAY = 72, 48, 2000, 2 * MS
ORDER_RATIO = 2
OI_DELAY, OI_AGE, OI_CHANGE, OI_STALE = 5 * MINUTE, 15 * MINUTE, 0.01, 2 * HOUR
FUND_HIGH, FUND_LOW = 0.0003, -0.0001
MACRO = {"usdt": -0.8, "dxy": -0.2, "qqq": 0.5, "spy": 0.5}
SOURCE_MARGIN, VERDICT_MARGIN = 2, 3
SIDES = {1: "long", -1: "short"}
SOURCES = {
    "Struktur": range(1, 8), "Auktion": range(8, 14), "Orderflow": range(14, 20),
    "Orderbuch": range(20, 23), "Positionierung": range(23, 27), "Optionen": range(27, 32),
    "Makro": range(32, 36), "Gruppe": range(36, 39),
}
MISSING = {20, 21, 22, 27, 28, 29, 30, 31, 36, 37, 38}
REJECTIONS = ("keine_balance", "zone", "2r", "doppelkerze", "unvollstaendiger_tag",
              "luecke_15", "ziel")


@dataclass(frozen=True)
class Setup:
    index: int
    time: int
    side: int
    close: float
    stop: float
    target: float
    val: float
    vah: float
    votes: dict[int, int | None]
    sources: dict[str, int]
    margin: int
    market_side: str | None
    gap: bool

    @property
    def risk(self):
        return abs(self.close - self.stop)

    @property
    def target_r(self):
        return abs(self.target - self.close) / self.risk

    def selected(self, arm):
        if arm == "A":
            return self.margin * self.side >= VERDICT_MARGIN
        if arm == "B":
            return self.market_side == SIDES[self.side]
        return arm == "Rahmen"


def _sign(x):
    return int(x > 0) - int(x < 0)


def _votes(values):
    sources = {}
    for name, numbers in SOURCES.items():
        total = sum(values[n] or 0 for n in numbers)
        sources[name] = _sign(total) if abs(total) >= SOURCE_MARGIN else 0
    return sources, sum(sources.values())


def _macro(changes, t):
    day = datetime.fromtimestamp(t / MS, UTC).date() - timedelta(days=1)
    daily = {k: changes[k].get(day) for k in MACRO}
    if day.weekday() >= 5:
        daily.update(dxy=None, qqq=None, spy=None)
    votes = {}
    for key, threshold in MACRO.items():
        value = daily[key]
        votes[key] = None if value is None else (
            _sign(value) * _sign(threshold) if abs(value) >= abs(threshold) else 0
        )
    stocks = [daily[k] for k in ("qqq", "spy") if daily[k] is not None]
    avg = fmean(stocks) if stocks else 0
    equity = _sign(avg) if abs(avg) >= MACRO["qqq"] else 0
    usdt = votes["usdt"] or 0
    total = usdt + (votes["dxy"] or 0) + equity
    vote = _sign(total) if abs(total) >= 2 else usdt if total == usdt else 0
    return votes, {"status": "OK", "rows": [], "vote": vote}


def _oi(snapshots, x):
    cutoff = x - OI_DELAY
    i = bisect_right(snapshots, cutoff, key=lambda snap: snap.time) - 1
    if i >= 0 and snapshots[i].time >= cutoff - OI_AGE:
        return snapshots[i].contracts
    return None


def _orders(by_day, t):
    first = t - ORDER_HOURS * HOUR
    orders = []
    for day in range(first // DAY, (t - ORDER_DELAY) // DAY + 1):
        rows = by_day.get(day)
        if rows is None:
            return None
        known = (r for r in rows if r[0] + ORDER_DELAY <= t)
        largest = sorted(known, key=lambda r: r[1] * r[2], reverse=True)[:ORDER_LIMIT]
        orders.extend((stamp / MS, price, qty, side) for stamp, price, qty, side in largest if stamp >= first)
    clusters = bubble_sum.clusters(orders)
    buys = sum(c["quantity"] for c in clusters if c["side"] == 1)
    sells = sum(c["quantity"] for c in clusters if c["side"] == -1)
    return int(buys > ORDER_RATIO * sells) - int(sells > ORDER_RATIO * buys)


def _profile(minutes, day, end):
    rows = []
    for bar in minutes:
        low, high = math.floor(bar.low / TICK), math.floor(bar.high / TICK)
        levels = high - low + 1
        bid = (bar.volume - bar.taker_buy_volume) / levels
        ask = bar.taker_buy_volume / levels
        rows.extend((bar.open_time // MS, level * TICK, bid, ask) for level in range(low, high + 1))
    profile = footprint_data.profile_from_rows(rows, tick=float(TICK), bins=BINS)
    if profile is not None:
        running = end is not None
        profile.update(label=datetime.fromtimestamp(day / MS, UTC).strftime("%d.%m."),
                       start=day // MS, end=(end if running else day + DAY) // MS,
                       running=running, complete=not running and len(minutes) >= COMPLETE)
    return profile


def _chart(bars):
    return [{"open_time": datetime.fromtimestamp(b.open_time / MS, UTC), "open": b.open,
             "high": b.high, "low": b.low, "close": b.close, "complete": True} for b in bars]


def _frames(quarters, hours, four, daily, t):
    frames = {}
    for tf, bars, step in (("15m", quarters, QUARTER), ("1h", hours, HOUR),
                           ("4h", four, 4 * HOUR), ("1D", daily, DAY)):
        n = bisect_right(bars, t - step, key=lambda b: b.open_time)
        frames[tf] = _chart(bars[0 if tf == "1D" else max(0, n - WINDOW):n])
    n15 = bisect_right(quarters, t - QUARTER, key=lambda b: b.open_time)
    pairs = []
    for a, b in pairwise(quarters[max(0, n15 - 2 * WINDOW - 2 * PAIR_SLACK):n15]):
        if a.open_time % HALF == 0 and b.open_time == a.open_time + QUARTER:
            pairs.append({"open_time": datetime.fromtimestamp(a.open_time / MS, UTC), "open": a.open,
                          "high": max(a.high, b.high), "low": min(a.low, b.low), "close": b.close})
    frames["30m"] = pairs[-WINDOW:]
    return frames


def _desk(hours, spot, oi, profiles, four, usd, t):
    candles = [{"time": b.open_time // MS, "open": b.open, "high": b.high, "low": b.low,
                "close": b.close, "volume": b.volume, "closed": True} for b in hours]
    cvd = {}
    for key, bars in (("perp", hours), ("spot", spot)):
        cvd[key] = [[b.open_time // MS, total] for b, total in zip(bars, accumulate(b.delta for b in bars))]
    points = [[x // MS, value] for x in range(t - (WINDOW - 1) * HOUR, t + HOUR, HOUR)
              if (value := _oi(oi, x)) is not None]
    model = {
        "symbol": data.SYMBOL, "last": hours[-1].close, "candles": candles, "volume_profile": profiles,
        "oi": {"points": points, "stale": not points or t - points[-1][0] * MS > OI_STALE},
        "cvd": cvd, "footprint": {"step": None, "bars": [
            {"time": b.open_time // MS, "delta": b.delta, "total": b.volume, "levels": [], "stacked": []} for b in hours
        ]},
    }
    htf = session_map.structure(four)["state"]
    return market_desk.build(model, htf, gamma=None, mood=None, now=datetime.fromtimestamp(t / MS - 1, UTC), usd=usd)


def _trigger(hours, day, limits, used, rejected):
    current, previous, prior = hours[-1], hours[-2], hours[-3]
    close = current.close
    candidates = []
    for side, edge in ((1, limits["val"]), (-1, limits["vah"])):
        if side * (close - edge) <= 0:
            continue
        extreme = current.low if side == 1 else current.high
        first = previous.low if side == 1 else previous.high
        if (previous.open_time >= day and side * (previous.close - edge) <= 0
                and side * (prior.close - edge) >= 0 and side * (first - edge) < 0):
            candidates.append((side, min(first, extreme) if side == 1 else max(first, extreme)))
        elif side * (previous.close - edge) >= 0 and side * (extreme - edge) < 0:
            candidates.append((side, extreme))
    if len(candidates) > 1:
        rejected["doppelkerze"] += 1
        return None
    if not candidates:
        return None
    side, extreme = candidates[0]
    if side in used:
        return None
    edge = limits["val" if side == 1 else "vah"]
    if side * close > side * edge * (1 + side * ZONE):
        rejected["zone"] += 1
        return None
    return side, extreme


def _risk(hours, side, extreme, desk, rejected):
    close = hours[-1].close
    stop = extreme - side * ATR_PAD * atr(hours, ATR_PERIOD)
    kind = "fail_down" if side == 1 else "fail_up"
    target = next((p["target"] for p in desk["plans"] if p["kind"] == kind), None)
    if target is None or side * (target - close) <= 0:
        rejected["ziel"] += 1
        return None
    if abs(target - close) - WIN_COST * close < REWARD * (abs(close - stop) + LOSS_COST * close):
        rejected["2r"] += 1
        return None
    return stop, target


def _auction(close, limits, profiles, minutes, day, t):
    votes = {8: int(close <= limits["val"] * (1 + ZONE)) - int(close >= limits["vah"] * (1 - ZONE)),
             9: 0, 10: 0, 11: 0}
    today = [b for b in minutes if b.open_time >= day]
    if len(today) != (t - day) // MINUTE:
        votes[9] = None
    elif t - day >= VALUE_HOURS * HOUR:
        current, previous = profiles[-1], profiles[-2]
        moves = [_sign(current[k] - previous[k]) for k in ("val", "vah")]
        votes[9] = moves[0] if moves[0] == moves[1] else 0
    open_pocs = []
    for profile in profiles:
        if not profile["complete"] or profile["end"] * MS >= day:
            continue
        low, middle = profile["poc"], profile["poc_mid"]
        if abs(middle - close) > POC_DISTANCE * close:
            continue
        since = minutes[bisect_left(minutes, profile["end"] * MS, key=lambda b: b.open_time):]
        if not any(b.low < low + profile["step"] and b.high >= low for b in since):
            open_pocs.append(middle)
    if open_pocs:
        distance = min(abs(p - close) for p in open_pocs)
        signs = {_sign(p - close) for p in open_pocs if abs(p - close) == distance}
        votes[11] = signs.pop() if len(signs) == 1 else 0
    monday = day - datetime.fromtimestamp(day / MS, UTC).weekday() * DAY
    for number, start in ((12, day), (13, monday)):
        window = [b for b in minutes if b.open_time >= start]
        volume = sum(b.volume for b in window)
        if len(window) != (t - start) // MINUTE or not volume:
            votes[number] = None
        else:
            vwap = sum((b.high + b.low + b.close) / 3 * b.volume for b in window) / volume
            votes[number] = _sign(close - vwap)
    return votes


def _values(frames, hours, spot, oi, funding, orders, profiles, minutes, desk, macro, day, t):
    close = hours[-1].close
    votes = {n: None if n in MISSING else 0 for n in range(1, 39)}
    for number, tf in enumerate(("15m", "30m", "1h", "4h", "1D"), 1):
        trend = chart_live.market_structure(frames[tf], tf)["trend"]
        votes[number] = {"UP": 1, "DOWN": -1}.get(trend, 0) if frames[tf] else None
    read = desk["price_read"]
    other = {"up": 1, "down": -1}.get(read["structure"], 0) if read["tf"] == "1h" else 0
    if other and votes[3] == -other:
        votes[3] = 0
    for number, tf in ((6, "1h"), (7, "4h")):
        ema = market_desk._ema([b["close"] for b in frames[tf]])
        votes[number] = None if ema is None else _sign(close - ema)
    votes.update(_auction(close, desk["auction"]["range"], profiles, minutes, day, t))
    votes[14] = _orders(orders, t)
    for number, bars in ((16, hours), (17, spot)):
        window = [b for b in bars if b.open_time >= t - CVD_HOURS * HOUR]
        votes[number] = _sign(sum(b.delta for b in window)) if len(window) == CVD_HOURS else None
    flow = desk["flow"]
    if flow:
        delta = flow["cvd_btc"]
        votes[18] = None if delta is None else (
            _sign(delta) if _sign(delta) == _sign(flow["move_pct"]) else 0
        )
    if desk["absorptions"]:
        votes[19] = {"selling": 1, "buying": -1}[desk["absorptions"][-1]["kind"]]
    past, now = _oi(oi, t - DAY), _oi(oi, t)
    old_close = next((b.close for b in hours if b.open_time == t - DAY - HOUR), None)
    if not past or now is None or old_close is None:
        votes[23] = None
    elif abs(now - past) >= OI_CHANGE * past:
        votes[23] = _sign(close - old_close)
    n = bisect_right(funding, t, key=lambda f: f.time)
    if n:
        rate = funding[n - 1].rate
        votes[24] = int(rate <= FUND_LOW) - int(rate >= FUND_HIGH)
    else:
        votes[24] = None
    for number, key in enumerate(MACRO, 32):
        votes[number] = macro[key]
    return votes


class _OrderDays:
    """Große Orders je UTC-Tag, erst beim Zugriff gelesen: alle Tage zugleich wären mehrere GB."""

    def __init__(self, root, end):
        self.first, self.end = data._day_ms(data.ORDER_FIRST_DAY) // DAY, end // DAY
        self.read = lru_cache(maxsize=4)(lambda day: data.read_orders(root, date(1970, 1, 1) + timedelta(days=day)))

    def get(self, day):
        rows = self.read(day) if self.first <= day < self.end else None
        _check_orders(day, rows)
        return rows


def _check_orders(day, rows):
    if day * DAY >= protocol.HOLDOUT_START_MS or any(r[0] >= protocol.HOLDOUT_START_MS for r in rows or ()):
        raise data.HoldoutRefused("Order ab 2025")
    if any(r[0] // DAY != day for r in rows or ()):
        raise ValueError("Order am falschen UTC-Tag")


@dataclass
class Inputs:
    bars: dict[str, list[data.Kline]]
    oi: list[data.OpenInterest]
    funding: list[data.FundingRate]
    orders: dict[int, list | None] | _OrderDays
    changes: dict[str, dict[date, float]]

    def __post_init__(self):
        for tf, bars in self.bars.items():
            step = HOUR if tf == "spot" else data.INTERVAL_MS[tf]
            if any(b.open_time >= protocol.HOLDOUT_START_MS for b in bars):
                raise data.HoldoutRefused("Kerze ab 2025")
            if any(b.open_time % step for b in bars) or any(a.open_time >= b.open_time for a, b in pairwise(bars)):
                raise ValueError(f"{tf}: Zeitraster oder Reihenfolge")
        for series in (self.oi, self.funding):
            if any(x.time >= protocol.HOLDOUT_START_MS for x in series):
                raise data.HoldoutRefused("Zeitstempel ab 2025")
            if any(a.time >= b.time for a, b in pairwise(series)):
                raise ValueError("Zeitstempel doppelt oder unsortiert")
        if any(d > data.LAST_DAY for series in self.changes.values() for d in series):
            raise data.HoldoutRefused("Tageswert ab 2025")
        if isinstance(self.orders, dict):
            for day, rows in self.orders.items():
                _check_orders(day, rows)


def _load(root, end):
    if end > protocol.HOLDOUT_START_MS:
        raise data.HoldoutRefused("Abschnitt ab 2025")
    bars = {}
    for tf in (*data.PERP_INTERVALS, "spot"):
        market = data.Market.SPOT if tf == "spot" else data.Market.USDM
        bars[tf] = data.read_klines(root, market, "1h" if tf == "spot" else tf)
    changes = {"usdt": data.usdt_changes(root), **data.makro_changes(root)}
    inputs = Inputs(bars, data.read_oi(root), data.read_funding(root), _OrderDays(root, end), changes)
    for series in bars.values():
        del series[bisect_left(series, end, key=lambda b: b.open_time):]
    for series in (inputs.oi, inputs.funding):
        del series[bisect_left(series, end, key=lambda x: x.time):]
    inputs.changes = {k: {d: x for d, x in series.items() if data._day_ms(d) < end}
                      for k, series in changes.items()}
    return inputs


def setups(inputs, start, end, rejected):
    if end > protocol.HOLDOUT_START_MS:
        raise data.HoldoutRefused("Abschnitt ab 2025")
    bars = inputs.bars
    hours, minutes = bars["1h"], bars["1m"]
    first = bisect_left(hours, start, key=lambda b: b.open_time)
    last = bisect_left(hours, end, key=lambda b: b.open_time)

    def minute_window(begin, stop):
        lo = bisect_left(minutes, begin, key=lambda b: b.open_time)
        hi = bisect_left(minutes, stop, key=lambda b: b.open_time)
        return minutes[lo:hi]

    @lru_cache(maxsize=PROFILE_DAYS)
    def finished(day):
        return _profile(minute_window(day, day + DAY), day, None)

    day, limits = None, None
    used = set()
    for i in range(first, last):
        bar = hours[i]
        t = bar.open_time + HOUR
        today = bar.open_time // DAY * DAY
        if today != day:
            day, limits = today, None
            used.clear()
            done = [finished(d) for d in range(day - PROFILE_DAYS * DAY, day, DAY)]
            complete = all(p and p["complete"] for p in done[-2:])
            past = [p for p in done if p]
            checked = False
            rejected["unvollstaendiger_tag"] += not complete
        if not complete:
            continue
        history = hours[max(0, i + 1 - WINDOW):i + 1]
        if len(history) <= ATR_PERIOD or history[-1 - ATR_PERIOD].open_time != bar.open_time - ATR_PERIOD * HOUR:
            rejected["luecke_15"] += 1
            continue
        if checked and not limits:
            continue
        trigger = _trigger(history, day, limits, used, rejected) if limits else None
        if checked and not trigger:
            continue
        running = _profile(minute_window(day, t), day, t)
        profiles = past + ([running] if running else [])
        frames = _frames(bars["15m"], history, bars["4h"], bars["1d"], t)
        spot = bars["spot"]
        lo = bisect_left(spot, t - WINDOW * HOUR, key=lambda b: b.open_time)
        hi = bisect_right(spot, bar.open_time, key=lambda b: b.open_time)
        spot_window = spot[lo:hi]
        macro, usd = _macro(inputs.changes, t)
        desk = _desk(history, spot_window, inputs.oi, profiles, frames["4h"], usd, t)
        if not checked:
            checked = True
            auction = desk.get("auction", {})
            if auction.get("state") != "balance":
                rejected["keine_balance"] += 1
                continue
            limits = auction["range"]
            trigger = _trigger(history, day, limits, used, rejected)
        if not trigger:
            continue
        side, extreme = trigger
        risk = _risk(history, side, extreme, desk, rejected)
        if not risk:
            continue
        used.add(side)
        values = _values(frames, history, spot_window, inputs.oi, inputs.funding, inputs.orders,
                         profiles, minute_window(day - PROFILE_DAYS * DAY, t), desk, macro, day, t)
        sources, margin = _votes(values)
        trade = market_desk.verdict(desk)["trade"]
        gap = history[0].open_time != t - len(history) * HOUR
        yield Setup(i, bar.open_time, side, bar.close, *risk, limits["val"], limits["vah"],
                    values, sources, margin, trade["side"] if trade else None, gap)


ARMS = ("A", "B", "Rahmen")
BUCKETS = {1: "+1", 0: "0", -1: "-1", None: "fehlt"}


def _counts(cases, rejected, name):
    def tally(rows):
        return {arm: sum(s.selected(arm) for s in rows) for arm in ARMS} | {
            f"Vorsprung_{n}": sum(s.side * s.margin >= n for s in rows) for n in range(1, VERDICT_MARGIN + 1)
        }

    years = {}
    first, end = data.SECTIONS[name]
    for year in range(first.year, end.year):
        rows = [s for s in cases if datetime.fromtimestamp(s.time / MS, UTC).year == year]
        years[str(year)] = {label: tally([s for s in rows if s.side == side]) for side, label in SIDES.items()}
    votes = {}
    for field, keys in (("votes", range(1, 39)), ("sources", SOURCES)):
        votes[field] = {}
        for key in keys:
            counts = Counter(getattr(s, field)[key] for s in cases)
            votes[field][str(key)] = {label: counts[v] for v, label in BUCKETS.items()}
    return {"gesamt": tally(cases), "jahre": years, "ablehnungen": {k: rejected[k] for k in REJECTIONS},
            "luecke_500": sum(s.gap for s in cases), **votes}


def _hashes(root):
    files = data.data_files(root)
    if any(int(year) >= data.SECTIONS["validierung"][1].year
           for name in files for year in re.findall(r"(?<!\d)\d{4}(?!\d)", name)):
        raise data.HoldoutRefused("Dateiname ab 2025")
    return {"s63.py": data._sha(CODE.read_bytes()), "s63_daten.py": data._sha(LOADER.read_bytes()),
            "dateien": files, "daten_sha256": data.data_hash(root)}


def _gate(sections):
    return all(type(sections[name]["gesamt"][arm]) is int and sections[name]["gesamt"][arm] >= limit
               for name, limit in GATE.items() for arm in ("A", "B"))


def count(root):
    hashes = _hashes(root)
    if not data.datenreife(root)["ok"]:
        raise ValueError("Datenreife verfehlt")
    sections = {}
    for name, (start, end) in SECTIONS.items():
        rejected = Counter()
        cases = list(setups(_load(root, end), start, end, rejected))
        sections[name] = _counts(cases, rejected, name)
    if hashes != _hashes(root):
        raise ValueError("Daten oder Code während der Zählung geändert")
    return {"hashes": hashes, "abschnitte": sections, "gate": int(_gate(sections))}


def _frozen():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)

    commit = git("rev-parse", "HEAD").decode().strip()
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("Arbeitskopie enthält Änderungen ohne Commit")
    for path in (CODE, LOADER, PLAN):
        if git("show", f"{commit}:{path.relative_to(ROOT)}") != path.read_bytes():
            raise ValueError(f"{path.name} weicht vom Commit ab")
    if not re.search(r"^\|\s*Stand\s*\|[^|]*\bVersion\s+1\.0\b", PLAN.read_text(), re.MULTILINE):
        raise ValueError("Präregistrierung braucht Version 1.0")
    return commit


def _z2(bars, cases, funding, seed):
    from src.research_lab.stats.random_entry import simulate_trade_detail

    times = [f.time for f in funding]
    groups = {side: [] for side in SIDES}
    for s in sorted(cases, key=lambda x: x.time):
        result = simulate_trade_detail(bars, s.index, s.side, s.risk, s.target_r, TIME_STOP,
                                       HOUR, protocol.BASE_COSTS, funding, times)
        if result is not None and result[1] != "end":
            groups[s.side].append((result[0], s.selected("A")))
    # Die Zahl der gewählten Fälle bleibt bei jeder Rotation konstant.
    sums = []
    for group in groups.values():
        n = len(group)
        chosen = [i for i, (_, take) in enumerate(group) if take]
        sums.append([math.fsum(group[(i + shift) % n][0] for i in chosen) for shift in range(n)])
    if not any(take for group in groups.values() for _, take in group):
        return 1.0
    observed = sum(row[0] for row in sums if row)
    rng = random.Random(seed)
    hits = 0
    for _ in range(RUNS):
        hits += sum(row[rng.randrange(len(row))] for row in sums if row) >= observed
    return (1 + hits) / (1 + RUNS)


def _h2(a, b, name, seed):
    first, end = data.SECTIONS[name]
    months = data.months((first.year, first.month), (end.year - 1, 12))
    blocks = {month: [0.0, 0, 0.0, 0] for month in months}
    for offset, trades in ((0, a), (2, b)):
        for trade in trades:
            stamp = datetime.fromtimestamp(trade.signal_time / MS, UTC)
            block = blocks[stamp.year, stamp.month]
            block[offset] += trade.r
            block[offset + 1] += 1
    rng = random.Random(seed)
    hits = 0
    rows = list(blocks.values())
    for _ in range(RUNS):
        sa, na, sb, nb = map(sum, zip(*(rng.choice(rows) for _ in months)))
        hits += not na or not nb or sa / na <= sb / nb
    return (1 + hits) / (1 + RUNS)


def _backtests(bars, cases, funding, start, end):
    from src.research_lab.backtest import engine, metrics
    from src.research_lab.stats import inference, random_entry

    results, trades = {}, {}
    for arm in ARMS:
        signals = {s.time: engine.Signal(s.side, s.stop, s.target_r, TIME_STOP)
                   for s in cases if s.selected(arm)}
        summaries = {}
        for label, costs in (("netto", protocol.BASE_COSTS), ("brutto", protocol.CostModel(0, 0, 0)),
                             ("stress", protocol.STRESS_COSTS)):
            run = engine.run_backtest(
                bars, lambda history, signals=signals: signals.get(history[-1].open_time), HOUR,
                costs=costs, funding=() if label == "brutto" else funding, start_ms=start, end_ms=end,
                atr_at_signal=random_entry.atr_at_signal, gap_entry_as_loss=True,
            )
            kept = inference.section_trades(run.trades, start, end)
            summary = asdict(metrics.summarize(kept))
            if math.isinf(summary["profit_factor"]):
                summary["profit_factor"] = "inf"
            summaries[label] = summary | {"summe_r": sum(t.r for t in kept),
                                          "offen": inference.open_at_section_end(run.trades, start, end)}
            if label == "netto":
                trades[arm] = kept
                summaries["ausstiege"] = dict(Counter(t.reason for t in kept))
                summaries["ignoriert"] = run.ignored_signals
                summaries["ungueltig"] = run.invalid_signals
                summaries["richtungen"] = {
                    name: asdict(metrics.summarize([t for t in kept if t.side == side]))
                    for side, name in SIDES.items()
                }
                for row in summaries["richtungen"].values():
                    if math.isinf(row["profit_factor"]):
                        row["profit_factor"] = "inf"
        results[arm] = summaries
    return results, trades


def _evaluate(inputs, cases, name, carry_h2):
    from src.research_lab.stats import inference, random_entry

    start, end = SECTIONS[name]
    bars = [b for b in inputs.bars["1h"] if b.open_time < end]
    funding = [f for f in inputs.funding if f.time < end]
    arms, trades = _backtests(bars, cases, funding, start, end)
    a, b = trades["A"], trades["B"]
    z1_seed, z2_seed, h2_seed = SEEDS[name]
    z1 = random_entry.random_entry_pvalue(bars, a, HOUR, runs=RUNS, seed=z1_seed, costs=protocol.BASE_COSTS,
                                          funding=funding, start_ms=start, end_ms=end)
    z2 = _z2(bars, cases, funding, z2_seed)
    p = {"H1": max(z1, z2), "H2": _h2(a, b, name, h2_seed) if carry_h2 else 1.0}
    holm = inference.holm(p, FAMILY_SIZE, alpha=protocol.FAMILY_ALPHA)
    net = arms["A"]["netto"]
    diff = net["expectancy_r"] - arms["B"]["netto"]["expectancy_r"] if a and b else None
    ci = inference.month_block_bootstrap_ci(a, draws=RUNS, level=CI_LEVEL, seed=CI_SEED) if a else None
    stable = inference.year_stability(net["expectancy_by_year"], min_trades=MIN_YEAR_TRADES, share=POSITIVE_YEARS)
    enough = len(a) >= MIN_TRADES[name]
    h1 = (enough and net["expectancy_r"] > 0 and float(net["profit_factor"]) > MIN_PF
          and arms["A"]["stress"]["expectancy_r"] > 0 and "H1" in holm
          and net["max_drawdown_pct"] <= protocol.MAX_DRAWDOWN_LIMIT
          and (name != "training" or (ci[0] > 0 and stable)))
    h2 = carry_h2 and enough and len(b) >= MIN_TRADES[name] and diff > 0 and "H2" in holm
    verdict = "KEIN URTEIL" if not enough else "VERWORFEN" if not h1 else "WEITER"
    if h1 and name == "validierung":
        verdict = "KANDIDAT" if h2 else "besser als Zufall, nicht nachweisbar besser als Market read"
    return {"arme": arms, "p": {**p, "Z1": z1, "Z2": z2}, "holm": sorted(holm),
            "intervall_90": ci, "jahresstabilitaet": stable, "differenz_r": diff,
            "H1": "BESTANDEN" if h1 else "NICHT BESTANDEN" if enough else "KEIN URTEIL",
            "H2": ("NICHT MITGENOMMEN" if not carry_h2 else "KEIN URTEIL" if not enough or len(b) < MIN_TRADES[name]
                   else "BESTANDEN" if h2 else "NICHT BESTANDEN"),
            "urteil": verdict, "seeds": [*SEEDS[name], CI_SEED], "ziehungen": RUNS}, trades


def evaluate(root, name, counted, out, training=None):
    if name not in SECTIONS:
        raise ValueError("Unzulässiger Abschnitt")
    lock = root / f"evaluate_{name}.lock"
    if lock.exists() or out.exists():
        raise FileExistsError("Sperre oder Ausgabe existiert bereits")
    if not out.parent.is_dir():
        raise FileNotFoundError("Ordner für die Ausgabe fehlt")
    if counted["gate"] != 1 or not _gate(counted["abschnitte"]):
        raise ValueError("Gate verfehlt")
    hashes = _hashes(root)
    if counted["hashes"] != hashes:
        raise ValueError("Hashabweichung")
    commit = _frozen()
    carry_h2 = True
    if name == "validierung":
        if (not training or training["abschnitt"] != "training" or training["H1"] != "BESTANDEN"
                or training["hashes"] != hashes or training["commit"] != commit):
            raise ValueError("Training fehlt, weicht ab oder H1 verfehlt")
        carry_h2 = training["H2"] == "BESTANDEN"
    start, end = SECTIONS[name]
    inputs = _load(root, end)
    rejected = Counter()
    cases = list(setups(inputs, start, end, rejected))
    if _counts(cases, rejected, name) != counted["abschnitte"][name] or _hashes(root) != hashes:
        raise ValueError("Zählung oder Hashes weichen ab")
    # Bis hier ist nichts gerechnet, was ein Ergebnis zeigt. Ab der Sperre ist der Lauf verbraucht.
    with lock.open("x") as handle:
        json.dump({"commit": commit, "zeit": datetime.now(UTC).isoformat()}, handle)
    result, trades = _evaluate(inputs, cases, name, carry_h2)
    (root / f"trades_{name}.json").write_text(json.dumps({arm: [asdict(t) for t in rows] for arm, rows in trades.items()}))
    result.update(studie="S63", abschnitt=name, commit=commit, hashes=hashes,
                  protokoll=protocol.PROTOCOL_VERSION, UNIVERSE_LIMITATION=protocol.UNIVERSE_LIMITATION,
                  kosten=asdict(protocol.BASE_COSTS), stresskosten=asdict(protocol.STRESS_COSTS))
    with out.open("x") as handle:
        json.dump(result, handle, indent=2, ensure_ascii=False, allow_nan=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description="S63, Holdout ab 2025 gesperrt")
    commands = parser.add_subparsers(dest="cmd", required=True)
    for cmd in ("count", "evaluate"):
        command = commands.add_parser(cmd)
        command.add_argument("--data", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
    command.add_argument("--abschnitt", choices=SECTIONS, required=True)
    command.add_argument("--count", type=Path, required=True)
    command.add_argument("--training", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "count":
            report = count(args.data)
            with args.out.open("x") as handle:
                json.dump(report, handle, indent=2, ensure_ascii=False)
        else:
            if (args.abschnitt == "validierung") != bool(args.training):
                parser.error("--training wird nur für die Validierung verlangt")
            training = json.loads(args.training.read_text()) if args.training else None
            evaluate(args.data, args.abschnitt, json.loads(args.count.read_text()), args.out, training)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"S63: {exc}\n")


if __name__ == "__main__":
    main()
