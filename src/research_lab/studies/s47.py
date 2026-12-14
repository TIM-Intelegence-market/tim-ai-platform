"""S47 - Sniper-Einstiege an Range-Raendern (BTCUSDT-Perp, 5m-Kerzen, Footprint je Preisstufe), Rueckblick nach Kosten.

Rules: ``docs/research_lab/studien/S47_SNIPER_RANGE_PRAEREGISTRIERUNG.md``. Uzi 07.12.2026: "go sniper" on his plan
"Bauplan Live-Test Sniper-Entries Range (Orderflow)". This module is the trade-based part (Weg H, Uzi 23.11.2026:
Binance-Perp aggTrades may be tested historically, training 2020-2022, validation 2023-2024, 2025 never read).

Range = 70 % value area of the last 24 h (rolling, footprint volume of the closed 30m bars). Three setups, each judged
on its own and against a baseline (every first touch of the edge zone, same exits):

- A Sweep + Reclaim, B Absorption am Rand (without refill/iceberg: that needs the full order book, forward only),
- C Delta-Divergenz + Stack (stacked imbalances read from the 30m footprint, the finest footprint in the S42 data).

Every signal is played twice: taker (market at the next minute, judged) and maker (limit, filled only if price trades
through it in the first minute after the signal, documented, never a gate). Data: S42 footprint days (``s42_daten``),
funding: S40 funding folder. Phases: ``count`` (results-blind), ``train`` (2020-2022), ``valid`` (2023-2024, only
setups that passed training).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import statistics
from array import array
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s36 import (
    cluster_bootstrap_lower,
    holm_adjusted,
    leave_one_year_out_ok,
)
from src.research_lab.studies.s42_daten import read_day

VERSION = "S47/1.0"
# S47b (Uzi 07.12.2026 Karte "nochmal"): the only change is the end of a range break. S47 paused 24 h; S47b ends the
# pause at the first 15m close back inside the value area. Same years, so Holm counts both studies (3 + 3 setups).
VARIANTS = {"a": {"studie": "S47", "version": "S47/1.0", "pause": "24h", "holm_m": 3},
            "b": {"studie": "S47b", "version": "S47b/1.0", "pause": "zurueck", "holm_m": 6}}
FOREVER = 2 ** 62
HOLDOUT = (date(2025, 1, 1), date(2025, 12, 31))
LIVE_FIRST = date(2026, 12, 1)   # forward paper run (S47 live) reads only its own recordings from here on
TRAIN = (date(2020, 1, 1), date(2022, 12, 31))
VALID = (date(2023, 1, 1), date(2024, 12, 31))
SETUPS = ("A", "B", "C")
ALL = SETUPS + ("BASE",)
M1_MS, M5_MS, M15_MS, M30_MS, H1_MS, DAY_MS = 60_000, 300_000, 900_000, 1_800_000, 3_600_000, 86_400_000

# --- fixed rule parameters (preregistration section 3/4; set before any result, never tuned) --------------------------
LOG_BIN = math.log1p(0.0002)   # common profile grid: 0.02 % per bin (same relative width as the S42 footprint)
VA_SHARE = 0.70
PROFILE_BARS, PROFILE_MIN_BARS = 48, 44   # 24 h of closed 30m bars, at least 44 present
ROUNDTRIP_TAKER = 2 * (0.0006 + 0.0003)   # taker fee + slippage, both sides
MIN_WIDTH_COSTS, MIN_WIDTH_ATR1H = 3.0, 1.5
EDGE_SHARE = 0.15
BREAK_CLOSES, BREAK_PAUSE_MS = 2, DAY_MS
Z_BARS, Z_MIN_BARS, Z_MIN = 288, 200, 2.0
ATR_N = 14
TICK = 0.1
A_PIERCE = 0.0002              # sweep: low at least 0.02 % below VAL (high above VAH)
B_PROGRESS_ATR = 0.10          # absorption: body against the edge at most 0.1 x ATR(5m)
B_STOP_ATR = 0.10
C_LOOKBACK_BARS = 12           # new low/high versus the previous hour of 5m bars
C_STACK, C_RATIO, C_WAIT_MS = 3, 3.0, H1_MS
MIN_STOP_FRAC = 0.002          # stop at least 0.2 % from entry (deviation from the plan, see preregistration 4.5)
HOLD_MINUTES = 240             # time stop 4 h
MAKER_WAIT_MINUTES = 1         # limit lives 60 s

# --- costs (Bitunix futures, as S42) -----------------------------------------------------------------------------------
TAKER, MAKER = 0.0006, 0.0002
ENTRY_COST = {"TAKER": TAKER + 0.0003, "MAKER": MAKER}
EXIT_COST = {"ZIEL": MAKER, "STOP": TAKER + 0.0005, "EINSTAND": TAKER + 0.0005, "ZEIT": TAKER + 0.0003}

# --- pass criteria (section 6) -----------------------------------------------------------------------------------------
MIN_N = {"train": 100, "valid": 30}
MIN_NET_R, MIN_PF, MAX_MAE_R = 0.15, 1.3, 0.40
HOLM_P = 0.05
PERM_SEED, PERM_DRAWS = 47, 10_000


def _ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def _day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def lbin(price: float) -> int:
    return math.floor(math.log(price) / LOG_BIN)


def lprice(b: float) -> float:
    return math.exp(b * LOG_BIN)


def spread_cell(prof: dict[int, float], lo: float, hi: float, vol: float) -> None:
    """Add the volume of one linear footprint cell [lo, hi) to the log grid, shared by overlap (no grid shift)."""
    k = lbin(lo)
    while True:
        a, b = max(lo, lprice(k)), min(hi, lprice(k + 1))
        if b > a:
            prof[k] = prof.get(k, 0.0) + vol * (b - a) / (hi - lo)
        if lprice(k + 1) >= hi:
            break
        k += 1


def value_area(vol: dict[int, float]) -> dict[str, float] | None:
    """POC and the 70 % value area on the common log grid (two-sided expansion from the POC, as S42)."""
    if not vol:
        return None
    total = sum(vol.values())
    top, bottom = max(vol), min(vol)
    poc = max(vol, key=lambda b: (vol[b], -b))
    lo = hi = poc
    acc = vol[poc]
    while acc < VA_SHARE * total and (hi < top or lo > bottom):
        up, dn = vol.get(hi + 1, 0.0), vol.get(lo - 1, 0.0)
        if (up >= dn and hi < top) or lo <= bottom:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += dn
    return {"POC": lprice(poc + 0.5), "VAH": lprice(hi + 1), "VAL": lprice(lo)}


def stacked(cells: dict[int, tuple[float, float]], direction: int, n: int = C_STACK, ratio: float = C_RATIO) -> bool:
    """At least n consecutive diagonal imbalances in one 30m footprint bar.

    Buy imbalance at bin p: aggressive buy(p) >= ratio x aggressive sell(p-1). Sell imbalance at bin p: sell(p) >=
    ratio x buy(p+1). A zero on the other side counts only if the volume is at least the mean cell volume of the bar.
    """
    if not cells:
        return False
    mean_cell = sum(b + s for b, s in cells.values()) / len(cells)
    run = 0
    for p in range(min(cells), max(cells) + 1):
        b, s = cells.get(p, (0.0, 0.0))
        if direction == 1:
            mine, other = b, cells.get(p - 1, (0.0, 0.0))[1]
        else:
            mine, other = s, cells.get(p + 1, (0.0, 0.0))[0]
        hit = mine > 0 and (mine >= ratio * other if other > 0 else mine >= mean_cell)
        run = run + 1 if hit else 0
        if run >= n:
            return True
    return False


class _Rolling:
    """Mean and standard deviation of the last ``size`` values (values before the current one)."""

    def __init__(self, size: int) -> None:
        self.q: deque[float] = deque()
        self.size, self.s, self.s2 = size, 0.0, 0.0

    def z(self, x: float) -> float | None:
        n = len(self.q)
        if n < Z_MIN_BARS:
            return None
        mean = self.s / n
        var = max(0.0, self.s2 / n - mean * mean)
        return (x - mean) / math.sqrt(var) if var > 0 else None

    def push(self, x: float) -> None:
        self.q.append(x)
        self.s += x
        self.s2 += x * x
        if len(self.q) > self.size:
            y = self.q.popleft()
            self.s -= y
            self.s2 -= y * y


class Market:
    """Minute grid, 5m bars with range state, 30m footprint flags. Built once per run from the S42 data."""

    def __init__(self, root: str | Path, first: date, last: date, pause: str = "24h", reader: Any = None) -> None:
        if first <= HOLDOUT[1] and last >= HOLDOUT[0]:
            raise ValueError("S47 never reads 2025 (holdout)")
        if last > HOLDOUT[1] and (reader is None or first < LIVE_FIRST):
            raise ValueError("after 2025 only the live reader (forward paper run) may be used")
        read = reader or read_day
        if pause not in ("24h", "zurueck"):
            raise ValueError(pause)
        self.pause = pause
        self.t0 = _ms(first)
        n = ((last - first).days + 1) * 1440
        self.mo, self.mh, self.ml, self.mc, self.mb, self.ms = (array("d", [0.0]) * n for _ in range(6))
        self.mvalid = bytearray(n)
        self.b30: list[dict[str, Any]] = []
        self.missing_days: list[str] = []
        d = first
        while d <= last:
            fp = read(Path(root), d)
            if fp is None:
                self.missing_days.append(d.isoformat())
                d += timedelta(days=1)
                continue
            for t, o, h, lo, c, buy, sell in fp["m1"]:
                i = (t - self.t0) // M1_MS
                if 0 <= i < n:
                    self.mo[i], self.mh[i], self.ml[i], self.mc[i], self.mb[i], self.ms[i] = o, h, lo, c, buy, sell
                    self.mvalid[i] = 1
            w = fp["w"]
            for row in fp["b30"]:
                cells = {int(k): (v[0], v[1]) for k, v in row[7].items()}
                prof: dict[int, float] = {}
                for b, (bv, sv) in cells.items():
                    spread_cell(prof, b * w, (b + 1) * w, bv + sv)
                self.b30.append({"t": row[0], "end": row[0] + M30_MS, "prof": prof,
                                 "stack_up": stacked(cells, 1), "stack_dn": stacked(cells, -1)})
            d += timedelta(days=1)
        self.n = n
        self.valid_minute_share = sum(self.mvalid) / n if n else 0.0
        self._bars()
        self._state()

    def minute(self, ms: int) -> int:
        return (ms - self.t0) // M1_MS

    def _bars(self) -> None:
        """5m and 1h bars from the minute grid; a bar counts only when all its minutes are present."""
        def build(width: int) -> list[dict[str, Any]]:
            out = []
            per = width // M1_MS
            for s in range(0, self.n - per + 1, per):
                if not all(self.mvalid[s:s + per]):
                    continue
                out.append({"t": self.t0 + s * M1_MS, "end": self.t0 + (s + per) * M1_MS, "o": self.mo[s],
                            "h": max(self.mh[s:s + per]), "l": min(self.ml[s:s + per]), "c": self.mc[s + per - 1],
                            "buy": sum(self.mb[s:s + per]), "sell": sum(self.ms[s:s + per])})
            return out
        self.bars = build(M5_MS)
        self.hours = build(H1_MS)

    def _state(self) -> None:
        """Everything a detector may know at the close of 5m bar k (only data that ended at or before that close)."""
        prof: dict[int, float] = {}
        window: deque[dict[str, Any]] = deque()
        j30 = jh = 0
        va: dict[str, float] | None = None
        hour_tr: deque[float] = deque()
        prev_hc: float | None = None
        atr1h: float | None = None
        tr5: deque[float] = deque()
        prev_c: float | None = None
        prev_end = 0
        zd, zb, zs = _Rolling(Z_BARS), _Rolling(Z_BARS), _Rolling(Z_BARS)
        cvd = 0.0
        closes15: deque[tuple[int, float]] = deque(maxlen=BREAK_CLOSES)   # (side, delta) of the last 15m closes
        acc15_delta = 0.0
        broken_until = 0
        for b in self.bars:
            end = b["end"]
            # 30m profile: add every 30m bar that ended by now, drop those older than 24 h
            changed = False
            while j30 < len(self.b30) and self.b30[j30]["end"] <= end:
                x = self.b30[j30]
                window.append(x)
                for k, v in x["prof"].items():
                    prof[k] = prof.get(k, 0.0) + v
                j30 += 1
                changed = True
            while window and window[0]["end"] <= end - DAY_MS:
                x = window.popleft()
                for k, v in x["prof"].items():
                    left = prof[k] - v
                    if left <= 1e-12:
                        del prof[k]
                    else:
                        prof[k] = left
                changed = True
            if changed:
                va = value_area(prof) if len(window) >= PROFILE_MIN_BARS else None
            while jh < len(self.hours) and self.hours[jh]["end"] <= end:
                h = self.hours[jh]
                tr = h["h"] - h["l"] if prev_hc is None else max(h["h"] - h["l"], abs(h["h"] - prev_hc), abs(h["l"] - prev_hc))
                hour_tr.append(tr)
                if len(hour_tr) > ATR_N:
                    hour_tr.popleft()
                atr1h = statistics.fmean(hour_tr) if len(hour_tr) == ATR_N else None
                prev_hc = h["c"]
                jh += 1
            contiguous = prev_end == b["t"]
            tr = b["h"] - b["l"] if prev_c is None or not contiguous else max(b["h"] - b["l"], abs(b["h"] - prev_c), abs(b["l"] - prev_c))
            if not contiguous:
                tr5.clear()
            tr5.append(tr)
            if len(tr5) > ATR_N:
                tr5.popleft()
            b["atr5"] = statistics.fmean(tr5) if len(tr5) == ATR_N else None
            prev_c, prev_end = b["c"], end
            delta = b["buy"] - b["sell"]
            b["delta"] = delta
            b["z_delta"], b["z_buy"], b["z_sell"] = zd.z(delta), zb.z(b["buy"]), zs.z(b["sell"])
            zd.push(delta)
            zb.push(b["buy"])
            zs.push(b["sell"])
            cvd += delta
            b["cvd"] = cvd
            b["va"] = dict(va) if va else None
            b["atr1h"] = atr1h
            # range break on 15m closes (two in a row outside, delta of those closes in the break direction)
            acc15_delta += delta
            if end % M15_MS == 0:
                side = 0
                if va:  # outside = beyond the outer edge of the edge zone (a sweep inside the zone is no break)
                    w = va["VAH"] - va["VAL"]
                    side = 1 if b["c"] > va["VAH"] + EDGE_SHARE * w else -1 if b["c"] < va["VAL"] - EDGE_SHARE * w else 0
                if self.pause == "zurueck" and end < broken_until and va and va["VAL"] <= b["c"] <= va["VAH"]:
                    broken_until = end   # S47b: back inside the value area ends the break
                closes15.append((side, acc15_delta))
                acc15_delta = 0.0
                sides = {x[0] for x in closes15}
                if len(closes15) == BREAK_CLOSES and len(sides) == 1 and side != 0 and side * sum(x[1] for x in closes15) > 0:
                    broken_until = end + BREAK_PAUSE_MS if self.pause == "24h" else FOREVER
                    closes15.clear()
            b["range_ok"] = False
            if va and atr1h and end >= broken_until:
                width = va["VAH"] - va["VAL"]
                b["range_ok"] = width >= MIN_WIDTH_COSTS * ROUNDTRIP_TAKER * b["c"] and width >= MIN_WIDTH_ATR1H * atr1h
            b["broken"] = end < broken_until
        self.ends = [b["end"] for b in self.bars]

    def b30_after(self, ms: int) -> int:
        """Index of the first 30m bar that ends after ``ms``."""
        lo, hi = 0, len(self.b30)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.b30[mid]["end"] <= ms:
                lo = mid + 1
            else:
                hi = mid
        return lo


def _zone(va: dict[str, float], direction: int) -> tuple[float, float, float]:
    """(edge, zone low, zone high) of the lower edge (long) or the upper edge (short)."""
    w = va["VAH"] - va["VAL"]
    edge = va["VAL"] if direction == 1 else va["VAH"]
    return edge, edge - EDGE_SHARE * w, edge + EDGE_SHARE * w


def detect(m: Market, setup: str, k: int) -> dict[str, Any] | None:
    """Signal known at the close of bar ``k`` (A: the reclaim bar, C: the stack bar). None when there is none."""
    b = m.bars[k]
    va = b["va"]
    if not b["range_ok"] or va is None:
        return None
    contiguous = k > 0 and m.bars[k - 1]["end"] == b["t"]
    for d in (1, -1):
        edge, zlo, zhi = _zone(va, d)
        if setup == "BASE":
            if not contiguous:
                continue
            p = m.bars[k - 1]
            first_touch = (b["l"] <= zhi < p["l"]) if d == 1 else (b["h"] >= zlo > p["h"])
            if first_touch:
                ext = b["l"] if d == 1 else b["h"]
                return {"setup": setup, "dir": d, "end": b["end"], "stop": ext - d * 2 * TICK, "limit": edge, "va": va}
        elif setup == "A":
            # k is the reclaim bar; the sweep bar is k (sweep and reclaim in one bar) or k-1
            for s in (k, k - 1):
                if s < 0 or (s == k - 1 and not contiguous):
                    continue
                sb = m.bars[s]
                sva = sb["va"]
                if sva is None or not sb["range_ok"]:
                    continue
                sedge = sva["VAL"] if d == 1 else sva["VAH"]
                pierced = (sb["l"] <= sedge * (1 - A_PIERCE)) if d == 1 else (sb["h"] >= sedge * (1 + A_PIERCE))
                spike = sb["z_sell"] if d == 1 else sb["z_buy"]
                back = (b["c"] >= sedge) if d == 1 else (b["c"] <= sedge)
                turned = d * b["delta"] > 0
                if pierced and spike is not None and spike >= Z_MIN and back and turned:
                    if s == k - 1 and ((sb["c"] >= sedge) if d == 1 else (sb["c"] <= sedge)) and d * sb["delta"] > 0:
                        continue  # the sweep bar was already a full signal: it belonged to bar s
                    ext = min(sb["l"], b["l"]) if d == 1 else max(sb["h"], b["h"])
                    return {"setup": setup, "dir": d, "end": b["end"], "stop": ext - d * 2 * TICK, "limit": sedge,
                            "va": sva}
        elif setup == "B":
            if b["z_delta"] is None or b["atr5"] is None:
                continue
            ext = b["l"] if d == 1 else b["h"]
            in_zone = zlo <= ext <= zhi
            against = (-d) * b["z_delta"] >= Z_MIN
            progress = d * (b["o"] - b["c"])   # how far price went the way the aggressors pushed
            if in_zone and against and progress <= B_PROGRESS_ATR * b["atr5"]:
                return {"setup": setup, "dir": d, "end": b["end"], "stop": ext - d * B_STOP_ATR * b["atr5"],
                        "limit": ext + d * TICK, "va": va}
        elif setup == "C":
            if k < C_LOOKBACK_BARS:
                continue
            prev = m.bars[k - C_LOOKBACK_BARS:k]
            if prev[0]["t"] != b["t"] - C_LOOKBACK_BARS * M5_MS:
                continue  # data gap inside the look-back hour
            ext = b["l"] if d == 1 else b["h"]
            if not zlo <= ext <= zhi:
                continue
            j = min(range(len(prev)), key=lambda i: prev[i]["l"]) if d == 1 else max(range(len(prev)), key=lambda i: prev[i]["h"])
            pext = prev[j]["l"] if d == 1 else prev[j]["h"]
            new_ext = ext < pext if d == 1 else ext > pext
            diverges = b["cvd"] > prev[j]["cvd"] if d == 1 else b["cvd"] < prev[j]["cvd"]
            if not (new_ext and diverges):
                continue
            q = m.b30_after(b["end"])       # 30m bars that start after the divergence bar closed ("danach")
            for x in m.b30[q:q + 2]:
                if x["t"] < b["end"]:
                    continue
                if x["end"] - b["end"] > C_WAIT_MS:
                    break
                if x["stack_up"] if d == 1 else x["stack_dn"]:
                    kk = _bar_at_end(m, x["end"])
                    if kk is None or not m.bars[kk]["range_ok"]:
                        break
                    lo_hi = m.bars[k:kk + 1]
                    xt = min(y["l"] for y in lo_hi) if d == 1 else max(y["h"] for y in lo_hi)
                    return {"setup": setup, "dir": d, "end": x["end"], "stop": xt - d * 2 * TICK,
                            "limit": m.bars[kk]["c"], "va": va}
    return None


def _bar_at_end(m: Market, end: int) -> int | None:
    lo, hi = 0, len(m.ends)
    while lo < hi:
        mid = (lo + hi) // 2
        if m.ends[mid] < end:
            lo = mid + 1
        else:
            hi = mid
    return lo if lo < len(m.ends) and m.ends[lo] == end else None


def simulate(m: Market, sig: dict[str, Any], model: str, min_stop: float = MIN_STOP_FRAC,
             maker_wait: int = MAKER_WAIT_MINUTES) -> dict[str, Any]:
    """Play one signal on the minute grid. Returns a trade or a ``skip`` record with the reason.

    ``maker_wait``: minutes a limit order lives (the frozen studies use 1; the live variant V1_NAH more)."""
    d = sig["dir"]
    i = m.minute(sig["end"])
    if i >= m.n or not m.mvalid[i]:
        return {"skip": "keine_minute"}
    if model == "TAKER":
        entry = m.mo[i]
    else:
        limit = sig["limit"]
        if limit != limit:
            return {"skip": "keine_minute"}   # no price to place the limit at (NaN)
        fill = None
        for q in range(i, min(m.n, i + max(1, maker_wait))):
            if not m.mvalid[q]:
                break
            if (m.ml[q] < limit) if d == 1 else (m.mh[q] > limit):
                fill = q
                break
        if fill is None:
            return {"skip": "maker_verpasst"}
        if (m.mo[i] <= limit) if d == 1 else (m.mo[i] >= limit):
            return {"skip": "maker_sofort_ausfuehrbar"}   # price already at or through the limit: no maker fill
        i = fill
        entry = limit
    stop = sig["stop"]
    if d * (entry - stop) <= 0:
        return {"skip": "jenseits_stop"}
    widened = d * (entry - stop) < min_stop * entry
    if widened:
        stop = entry - d * min_stop * entry
    t1 = sig["va"]["POC"]
    t2 = sig["va"]["VAH"] if d == 1 else sig["va"]["VAL"]
    if d * (t1 - entry) <= 0:
        return {"skip": "ziel_hinter_einstieg"}
    if d * (t2 - t1) < 0:
        t2 = t1
    risk = d * (entry - stop)
    legs: list[tuple[str, float] | None] = [None, None]
    cur_stop, worst = stop, entry
    end_i = min(m.n - 1, i + HOLD_MINUTES - 1)
    last_q = i
    for q in range(i, end_i + 1):
        if not m.mvalid[q]:
            continue
        last_q = q
        worst = min(worst, m.ml[q]) if d == 1 else max(worst, m.mh[q])
        hit_stop = (m.ml[q] <= cur_stop) if d == 1 else (m.mh[q] >= cur_stop)
        if hit_stop:
            gap = q > i and ((m.mo[q] < cur_stop) if d == 1 else (m.mo[q] > cur_stop))
            px = m.mo[q] if gap else cur_stop
            how = "EINSTAND" if legs[0] is not None else "STOP"
            legs = [lg if lg is not None else (how, px) for lg in legs]
            break
        if model == "MAKER" and q == i:
            continue  # fill minute of a limit: no target in the same minute (order inside the minute unknown)
        if legs[0] is None and ((m.mh[q] > t1) if d == 1 else (m.ml[q] < t1)):
            legs[0] = ("ZIEL", t1)
            cur_stop = entry
        if legs[0] is not None and ((m.mh[q] > t2) if d == 1 else (m.ml[q] < t2)):
            legs[1] = ("ZIEL", t2)
            break
    legs = [lg if lg is not None else ("ZEIT", m.mc[last_q]) for lg in legs]
    gross = sum(0.5 * d * (px - entry) / risk for _how, px in legs)
    cost_frac = ENTRY_COST[model] + sum(0.5 * EXIT_COST[how] for how, _px in legs)
    return {"setup": sig["setup"], "model": model, "dir": d, "entry_ms": m.t0 + i * M1_MS,
            "exit_ms": m.t0 + last_q * M1_MS + M1_MS, "entry": entry, "stop": stop, "t1": t1, "t2": t2,
            "legs": legs, "gross_r": gross, "risk_frac": risk / entry, "cost_frac": cost_frac,
            "mae_r": max(0.0, d * (entry - worst) / risk), "stop_verbreitert": widened}


def with_costs(t: dict[str, Any], funding: Funding | None) -> dict[str, Any]:
    cost_r = t["cost_frac"] / t["risk_frac"]
    fund_r = funding.cost(t["dir"], t["entry_ms"], t["exit_ms"]) / t["risk_frac"] if funding else 0.0
    return {**t, "cost_r": cost_r, "fund_r": fund_r, "net_r": t["gross_r"] - cost_r - fund_r,
            "net_r_2x_kosten": t["gross_r"] - 2 * cost_r - fund_r}


def run_setup(m: Market, setup: str, model: str, window: tuple[date, date]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """All trades of one setup and fill model in the window, one position at a time. Skips are counted by reason."""
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    out: list[dict[str, Any]] = []
    skips: dict[str, int] = {}
    busy_until = 0
    for k, b in enumerate(m.bars):
        if not lo <= b["end"] < hi or b["end"] <= busy_until:
            continue
        sig = detect(m, setup, k)
        if sig is None or sig["end"] < busy_until or sig["end"] >= hi:
            continue
        t = simulate(m, sig, model)
        if "skip" in t:
            skips[t["skip"]] = skips.get(t["skip"], 0) + 1
            continue
        out.append(t)
        busy_until = t["exit_ms"]
    return out, skips


def profit_factor(xs: list[float]) -> float | None:
    win, loss = sum(x for x in xs if x > 0), -sum(x for x in xs if x < 0)
    return win / loss if loss > 0 else None


def max_drawdown(xs: list[float]) -> float:
    peak = cum = dd = 0.0
    for x in xs:
        cum += x
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return dd


def permutation_p(a: list[float], base: list[float], draws: int = PERM_DRAWS, seed: int = PERM_SEED) -> float:
    """One-sided: share of label permutations whose mean difference (a - base) is at least the observed one."""
    if not a or not base:
        return 1.0
    obs = statistics.fmean(a) - statistics.fmean(base)
    pool = a + base
    na = len(a)
    total = sum(pool)
    rng = random.Random(seed)
    hits = 0
    for _ in range(draws):
        pick = rng.sample(range(len(pool)), na)
        sa = sum(pool[i] for i in pick)
        if sa / na - (total - sa) / (len(pool) - na) >= obs:
            hits += 1
    return (1 + hits) / (draws + 1)


def summary(ts: list[dict[str, Any]]) -> dict[str, Any]:
    v: dict[str, Any] = {"n": len(ts)}
    if not ts:
        return v
    net = [t["net_r"] for t in ts]
    years: dict[int, list[float]] = {}
    for t in ts:
        years.setdefault(_day(t["entry_ms"]).year, []).append(t["net_r"])
    v.update(net_mean_r=statistics.fmean(net), gross_mean_r=statistics.fmean(t["gross_r"] for t in ts),
             cost_mean_r=statistics.fmean(t["cost_r"] for t in ts), funding_mean_r=statistics.fmean(t["fund_r"] for t in ts),
             net_mean_r_2x_kosten=statistics.fmean(t["net_r_2x_kosten"] for t in ts),
             profit_faktor=profit_factor(net), max_drawdown_r=max_drawdown(net),
             median_mae_r=statistics.median(t["mae_r"] for t in ts),
             t1_quote=sum(t["legs"][0][0] == "ZIEL" for t in ts) / len(ts),
             stop_quote=sum(t["legs"][0][0] == "STOP" for t in ts) / len(ts),
             long_n=sum(t["dir"] == 1 for t in ts), stop_verbreitert_anteil=sum(t["stop_verbreitert"] for t in ts) / len(ts), median_risk_pct=100 * statistics.median(t["risk_frac"] for t in ts),
             bootstrap_untergrenze_95=cluster_bootstrap_lower(ts, level=0.95),
             leave_one_year_out=leave_one_year_out_ok(ts),
             je_jahr={y: {"n": len(x), "net_mean_r": statistics.fmean(x)} for y, x in sorted(years.items())})
    return v


def _years_positive(v: dict[str, Any]) -> bool:
    rows = v.get("je_jahr", {})
    pos = sum(r["net_mean_r"] > 0 for r in rows.values())
    return len(rows) >= 2 and pos >= 2 and pos >= len(rows) - 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("count", "train", "valid"))
    ap.add_argument("--daten", required=True, help="S42 data root (fp/, status/)")
    ap.add_argument("--funding", required=True, help="folder with BTCUSDT/BTCUSDT-fundingRate-YYYY-MM.zip")
    ap.add_argument("--out", required=True)
    ap.add_argument("--train-result")
    ap.add_argument("--variante", choices=sorted(VARIANTS), default="a", help="a = S47 (24 h Pause), b = S47b")
    a = ap.parse_args(argv)
    window = TRAIN if a.phase in ("count", "train") else VALID
    warm = max(window[0] - timedelta(days=2), date(2020, 1, 1))   # warm-up for profile, ATR and z (data start 2020)
    var = VARIANTS[a.variante]
    m = Market(a.daten, warm, window[1], pause=var["pause"])
    res: dict[str, Any] = {"studie": var["studie"], "version": var["version"], "phase": a.phase, "fenster": [str(window[0]), str(window[1])],
                           "fehlende_tage": m.missing_days, "minuten_vorhanden": m.valid_minute_share,
                           "range_aktiv_anteil": sum(b["range_ok"] for b in m.bars) / max(1, len(m.bars)),
                           "stack_anteil_30m": {"kauf": sum(x["stack_up"] for x in m.b30) / max(1, len(m.b30)),
                                                "verkauf": sum(x["stack_dn"] for x in m.b30) / max(1, len(m.b30))},
                           "setups": {}}
    if m.valid_minute_share < 0.99:
        res["ungueltig"] = "Datenluecken ueber 1 %"
    if a.phase == "count":
        for s in ALL:
            tr, skips = run_setup(m, s, "TAKER", window)
            years: dict[int, int] = {}
            for t in tr:
                years[_day(t["entry_ms"]).year] = years.get(_day(t["entry_ms"]).year, 0) + 1
            res["setups"][s] = {"training": len(tr), "je_jahr": years, "auslassungen": skips,
                                "pruefbar": len(tr) >= MIN_N["train"]}
        Path(a.out).write_text(json.dumps(res, indent=1, default=str))
        print(json.dumps(res["setups"]))
        return 0
    funding = Funding(a.funding, "BTCUSDT", warm, window[1])
    allowed = list(SETUPS)
    if a.phase == "valid":
        tr = json.loads(Path(a.train_result).read_text())
        if tr.get("studie") != var["studie"] or tr.get("phase") != "train":
            raise SystemExit("Trainingsergebnis passt nicht zu dieser Variante")
        allowed = [s for s in SETUPS if tr["setups"].get(s, {}).get("training_passed")]
        if not allowed:
            print("Validierung gesperrt: kein Setup hat das Training bestanden.")
            return 2
        res["training_ergebnis_sha256"] = hashlib.sha256(Path(a.train_result).read_bytes()).hexdigest()
    trades: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for s in ["BASE"] + allowed:
        trades[s] = {}
        res["setups"][s] = {}
        for model in ("TAKER", "MAKER"):
            tr, skips = run_setup(m, s, model, window)
            trades[s][model] = [with_costs(t, funding) for t in tr]
            res["setups"][s][model] = {**summary(trades[s][model]), "auslassungen": skips}
        signals = res["setups"][s]["TAKER"]["n"] + sum(res["setups"][s]["TAKER"]["auslassungen"].values())
        res["setups"][s]["maker_fuellquote"] = res["setups"][s]["MAKER"]["n"] / signals if signals else None
    base = [t["net_r"] for t in trades["BASE"]["TAKER"]]
    pv: dict[str, float] = {}
    for s in allowed:
        v = res["setups"][s]["TAKER"]
        mine = [t["net_r"] for t in trades[s]["TAKER"]]
        v["vorteil_gegen_basis_r"] = (statistics.fmean(mine) - statistics.fmean(base)) if mine and base else None
        pv[s] = permutation_p(mine, base)
        v["permutation_p"] = pv[s]
    adj = holm_adjusted(pv, var["holm_m"]) if pv else {}
    for s in allowed:
        v = res["setups"][s]["TAKER"]
        v["holm_adjustiert"] = adj.get(s)
        ok_common = (v.get("net_mean_r", -1) >= MIN_NET_R and v.get("bootstrap_untergrenze_95", -1) > 0
                     and (v.get("vorteil_gegen_basis_r") or -1) > 0 and v.get("net_mean_r_2x_kosten", -1) > 0)
        if a.phase == "train":
            res["setups"][s]["training_passed"] = bool(
                ok_common and v["n"] >= MIN_N["train"] and adj.get(s, 1.0) < HOLM_P and (v.get("profit_faktor") or 0) >= MIN_PF
                and v.get("median_mae_r", 9) < MAX_MAE_R and v["leave_one_year_out"]["ok"] and _years_positive(v)
                and "ungueltig" not in res)
        else:
            res["setups"][s]["validation_passed"] = bool(ok_common and v["n"] >= MIN_N["valid"] and "ungueltig" not in res)
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    Path(a.out).with_suffix(".trades.json").write_text(json.dumps(trades, default=str))
    for s, v in res["setups"].items():
        t = v["TAKER"]
        print(s, {k: t.get(k) for k in ("n", "net_mean_r", "gross_mean_r", "cost_mean_r", "profit_faktor",
                                         "bootstrap_untergrenze_95", "vorteil_gegen_basis_r", "holm_adjustiert")},
              "maker", {k: v["MAKER"].get(k) for k in ("n", "net_mean_r")}, v.get("training_passed", v.get("validation_passed")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
