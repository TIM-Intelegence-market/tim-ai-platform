"""S42 - Auktions-Muster als Handelsregel nach Kosten (BTCUSDT-Perp, 30m, echter Footprint je Preisstufe).

Rules: ``docs/research_lab/studien/S42_AUKTIONS_MUSTER_PRAEREGISTRIERUNG.md``. Uzi 04.12.2026: "go auktion".
Three patterns at important zones, volume always relative (same half hour of the last 20 days), judged as a trade rule
after Bitunix costs, not as a forecast signal:

- M1 Absorption an der Zone, M2 Fehlausbruch, M3 Erschoepfung am Extrem (details in the preregistration, section 4).

Phases: ``count`` (results-blind: only trade counts per pattern and year), ``train`` (2020-2023) and ``valid`` (2024,
only patterns that passed training). Data: ``s42_daten`` footprint files; funding: S40 funding folder. 2025 is never read.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import random
import statistics
from array import array
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s36 import cluster_bootstrap_lower, holm_adjusted, leave_one_year_out_ok
from src.research_lab.studies.s42_daten import read_day

VERSION = "S42/1.0"
TRAIN = (date(2020, 1, 1), date(2023, 12, 31))
VALID = (date(2024, 1, 1), date(2024, 12, 31))
PATTERNS = ("M1", "M2", "M3")
M1_MS, B30_MS, DAY_MS = 60_000, 30 * 60_000, 86_400_000

# --- fixed rule parameters (preregistration section 4; set before any result, never tuned) ---------------------------
RV_DAYS = 20            # relative volume: median of the same half hour over the previous 20 days
RV_MIN_DAYS = 10
ATR_N = 14
TOL_ATR = 0.10          # zone touch tolerance
M1_RV, M1_DS, M1_MAX_PIERCE_ATR = 2.0, 0.15, 0.50
M2_RV, M2_DS, M2_RECLAIM_BARS = 1.5, 0.10, 2
M3_RUN_BARS, M3_RUN_ATR, M3_THIN, M3_TRIGGER_BARS, M3_ZONE_ATR, M3_MIN_DAY_BARS = 16, 3.0, 0.25, 2, 0.50, 4
STOP_BUFFER_ATR = 0.10
MIN_STOP_FRAC = 0.006   # stop at least 0.6 % from entry (costs <= ~0.2 R)
MIN_TARGET_R, MAX_TARGET_R = 1.0, 2.0
HOLD_MS = 24 * 3_600_000
VA_SHARE = 0.70

# --- costs (Bitunix futures, as S34-S36) ------------------------------------------------------------------------------
TAKER, MAKER = 0.0006, 0.0002
ENTRY_COST = {"MARKT": TAKER + 0.0003, "STOPORDER": TAKER + 0.0005}
EXIT_COST = {"ZIEL": MAKER, "STOP": TAKER + 0.0005, "ZEIT": TAKER + 0.0003}

# --- pass criteria (section 6) ---------------------------------------------------------------------------------------
MIN_N = {"train": 100, "valid": 30}
MIN_NET_R = 0.15
HOLM_P = 0.01
CTRL_SEED, CTRL_DRAWS = 42, 1000


def _day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def _ms(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)


def value_area(vol: dict[int, float], w: float) -> dict[str, float] | None:
    """POC and the 70 % value area of one day's volume by footprint bin (classic two-sided expansion from the POC)."""
    if not vol:
        return None
    total = sum(vol.values())
    poc = max(vol, key=lambda b: (vol[b], -b))
    lo = hi = poc
    acc = vol[poc]
    while acc < VA_SHARE * total:
        up, dn = vol.get(hi + 1, 0.0), vol.get(lo - 1, 0.0)
        if hi + 1 > max(vol) and lo - 1 < min(vol):
            break
        if up >= dn:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += dn
    return {"POC": (poc + 0.5) * w, "VAH": (hi + 1) * w, "VAL": lo * w}


class Market:
    """30m bars with footprint features, minute grid, daily/weekly levels. Built once per run from the S42 data."""

    def __init__(self, root: str | Path, first: date, last: date) -> None:
        if last >= date(2025, 1, 1):
            raise ValueError("S42 never reads 2025 (holdout)")
        self.t0 = _ms(first)
        n = ((last - first).days + 1) * 1440
        self.mo, self.mh, self.ml, self.mc = (array("d", [0.0]) * n for _ in range(4))
        self.mvalid = bytearray(n)
        self.bars: list[dict[str, Any]] = []
        self.day_lv: dict[date, dict[str, float]] = {}
        week_hl: dict[date, list[float]] = {}
        self.missing_days: list[str] = []
        d = first
        while d <= last:
            fp = read_day(Path(root), d)
            if fp is None:
                self.missing_days.append(d.isoformat())
                d += timedelta(days=1)
                continue
            w = fp["w"]
            for t, o, h, lo, c, _b, _s in fp["m1"]:
                i = (t - self.t0) // M1_MS
                if 0 <= i < n:
                    self.mo[i], self.mh[i], self.ml[i], self.mc[i], self.mvalid[i] = o, h, lo, c, 1
            dayvol: dict[int, float] = {}
            for t, o, h, lo, c, buy, sell, cells in fp["b30"]:
                bins = {int(k): v[0] + v[1] for k, v in cells.items()}
                for b, v in bins.items():
                    dayvol[b] = dayvol.get(b, 0.0) + v
                vol = buy + sell
                top, bot = int(h // w), int(lo // w)
                maxbin = max(bins, key=lambda b: (bins[b], -b)) if bins else bot
                self.bars.append({"t": t, "o": o, "h": h, "l": lo, "c": c, "v": vol, "buy": buy, "sell": sell,
                                  "ds": (buy - sell) / vol if vol > 0 else 0.0, "w": w, "maxbin_px": (maxbin + 0.5) * w,
                                  "top_v": bins.get(top, 0.0), "bot_v": bins.get(bot, 0.0),
                                  "mean_bin_v": vol / max(1, len(bins)), "day": d})
            if fp["b30"]:
                va = value_area(dayvol, w) or {}
                self.day_lv[d] = {"H": max(b[2] for b in fp["b30"]), "L": min(b[3] for b in fp["b30"]), **va}
                monday = d - timedelta(days=d.weekday())
                hl = week_hl.setdefault(monday, [float("-inf"), float("inf")])
                hl[0], hl[1] = max(hl[0], self.day_lv[d]["H"]), min(hl[1], self.day_lv[d]["L"])
            d += timedelta(days=1)
        self.week_hl = week_hl
        self.ends = [b["t"] + B30_MS for b in self.bars]
        self._features()

    def _features(self) -> None:
        by_slot: dict[int, list[tuple[int, float]]] = {}
        for k, b in enumerate(self.bars):
            prev_c = self.bars[k - 1]["c"] if k > 0 and self.bars[k - 1]["t"] == b["t"] - B30_MS else b["o"]
            b["tr"] = max(b["h"] - b["l"], abs(b["h"] - prev_c), abs(b["l"] - prev_c))
            b["atr"] = statistics.fmean(x["tr"] for x in self.bars[max(0, k - ATR_N + 1):k + 1]) if k >= ATR_N - 1 else None
            slot = (b["t"] % DAY_MS) // B30_MS
            hist = by_slot.setdefault(slot, [])
            recent = [v for t, v in hist if b["t"] - t <= RV_DAYS * DAY_MS]
            b["rv"] = b["v"] / statistics.median(recent) if len(recent) >= RV_MIN_DAYS and statistics.median(recent) > 0 else None
            hist.append((b["t"], b["v"]))
            if len(hist) > RV_DAYS + 5:
                del hist[0]

    def zones(self, d: date) -> dict[str, float]:
        """Trigger zones known before day d starts: previous day H/L/VAH/VAL, previous ISO week H/L (POC only as target)."""
        z: dict[str, float] = {}
        pd = self.day_lv.get(d - timedelta(days=1))
        if pd:
            z.update({"PDH": pd["H"], "PDL": pd["L"]})
            if "VAH" in pd:
                z.update({"PDVAH": pd["VAH"], "PDVAL": pd["VAL"], "PDPOC": pd["POC"]})
        pw = self.week_hl.get(d - timedelta(days=d.weekday() + 7))
        if pw:
            z.update({"PWH": pw[0], "PWL": pw[1]})
        return z

    def minute(self, ms: int) -> int:
        return (ms - self.t0) // M1_MS


TRIGGER_ZONES = ("PDH", "PDL", "PDVAH", "PDVAL", "PWH", "PWL")


def _plan(entry: float, direction: int, stop: float, zones: dict[str, float]) -> tuple[float, float]:
    """Stop widened to at least 0.6 %; target = nearest zone in trade direction at >= 1 R, at most 2 R."""
    if direction * (entry - stop) < MIN_STOP_FRAC * entry:
        stop = entry - direction * MIN_STOP_FRAC * entry
    risk = direction * (entry - stop)
    cands = [direction * (z - entry) for z in zones.values() if direction * (z - entry) >= MIN_TARGET_R * risk]
    dist = min(cands + [MAX_TARGET_R * risk])
    return stop, entry + direction * dist


def detect(m: Market, pattern: str, k: int) -> dict[str, Any] | None:
    """Signal known at the close of bar k (M1, M3 setup) or of the reclaim bar (M2). Returns the raw setup or None."""
    b = m.bars[k]
    if b["atr"] is None:
        return None
    zones = m.zones(b["day"])
    tol = TOL_ATR * b["atr"]
    if pattern == "M1":
        if b["rv"] is None or b["rv"] < M1_RV:
            return None
        third = (b["h"] - b["l"]) / 3
        for name in TRIGGER_ZONES:
            z = zones.get(name)
            if z is None:
                continue
            if (b["o"] > z and b["l"] <= z + tol and b["ds"] <= -M1_DS and b["c"] >= z
                    and b["l"] >= z - M1_MAX_PIERCE_ATR * b["atr"] and b["maxbin_px"] <= b["l"] + third):
                return {"dir": 1, "zone": name, "signal_k": k, "stop": b["l"] - STOP_BUFFER_ATR * b["atr"], "entry": "MARKT"}
            if (b["o"] < z and b["h"] >= z - tol and b["ds"] >= M1_DS and b["c"] <= z
                    and b["h"] <= z + M1_MAX_PIERCE_ATR * b["atr"] and b["maxbin_px"] >= b["h"] - third):
                return {"dir": -1, "zone": name, "signal_k": k, "stop": b["h"] + STOP_BUFFER_ATR * b["atr"], "entry": "MARKT"}
        return None
    if pattern == "M2":
        if b["rv"] is None or b["rv"] < M2_RV:
            return None
        for name in TRIGGER_ZONES:
            z = zones.get(name)
            if z is None:
                continue
            for d in (1, -1):  # d = trade direction; a long follows a failed break down
                broke = (b["o"] >= z and b["c"] < z - tol and b["ds"] <= -M2_DS) if d == 1 else \
                        (b["o"] <= z and b["c"] > z + tol and b["ds"] >= M2_DS)
                if not broke:
                    continue
                for j in range(k + 1, min(k + 1 + M2_RECLAIM_BARS, len(m.bars))):
                    if m.bars[j]["t"] - b["t"] != (j - k) * B30_MS:
                        break  # data gap
                    if (m.bars[j]["c"] >= z) if d == 1 else (m.bars[j]["c"] <= z):
                        ext = min(x["l"] for x in m.bars[k:j + 1]) if d == 1 else max(x["h"] for x in m.bars[k:j + 1])
                        return {"dir": d, "zone": name, "signal_k": j, "entry": "MARKT",
                                "stop": ext - d * STOP_BUFFER_ATR * b["atr"]}
        return None
    if pattern == "M3":
        if k < M3_RUN_BARS:
            return None
        day_bars = [x for x in m.bars[max(0, k - 48):k] if x["day"] == b["day"]]
        if len(day_bars) < M3_MIN_DAY_BARS:
            return None
        window = m.bars[k - M3_RUN_BARS:k + 1]
        for d in (-1, 1):  # d = trade direction; a short follows exhaustion at a high
            if d == -1:
                ok = (b["h"] - min(x["l"] for x in window) >= M3_RUN_ATR * b["atr"] and b["h"] > max(x["h"] for x in day_bars)
                      and b["top_v"] <= M3_THIN * b["mean_bin_v"] and b["ds"] <= 0
                      and any(abs(b["h"] - zones[n]) <= M3_ZONE_ATR * b["atr"] or b["o"] <= zones[n] <= b["h"]
                              for n in TRIGGER_ZONES if n in zones))
                trig, stop = b["l"] - b["w"], b["h"] + STOP_BUFFER_ATR * b["atr"]
            else:
                ok = (max(x["h"] for x in window) - b["l"] >= M3_RUN_ATR * b["atr"] and b["l"] < min(x["l"] for x in day_bars)
                      and b["bot_v"] <= M3_THIN * b["mean_bin_v"] and b["ds"] >= 0
                      and any(abs(b["l"] - zones[n]) <= M3_ZONE_ATR * b["atr"] or b["l"] <= zones[n] <= b["o"]
                              for n in TRIGGER_ZONES if n in zones))
                trig, stop = b["h"] + b["w"], b["l"] - STOP_BUFFER_ATR * b["atr"]
            if ok:
                return {"dir": d, "zone": "extrem", "signal_k": k, "entry": "STOPORDER", "trigger": trig, "stop": stop}
        return None
    raise ValueError(pattern)


def simulate(m: Market, setup: dict[str, Any]) -> dict[str, Any] | None:
    """Entry and exit on the minute grid. Same minute stop and target: stop. Fill minute of a stop order: stop counts if
    that minute also reached the stop (conservative)."""
    d = setup["dir"]
    k = setup["signal_k"]
    start = m.ends[k]
    i = m.minute(start)
    n = len(m.mvalid)
    if setup["entry"] == "MARKT":
        if i >= n or not m.mvalid[i]:
            return None  # no trade without the first minute of the next bar (no silent shift of the entry)
        entry, fill_i = m.mo[i], i
        if d * (entry - setup["stop"]) <= 0:
            return None  # opened beyond the stop: the setup is void
    else:
        last_i = m.minute(start + M3_TRIGGER_BARS * B30_MS)
        fill_i = None
        while i < min(n, last_i):
            if m.mvalid[i] and ((m.ml[i] <= setup["trigger"]) if d == -1 else (m.mh[i] >= setup["trigger"])):
                fill_i = i
                break
            i += 1
        if fill_i is None:
            return None
        entry = min(m.mo[fill_i], setup["trigger"]) if d == -1 else max(m.mo[fill_i], setup["trigger"])
    zones = {n_: z for n_, z in m.zones(_day(m.t0 + fill_i * M1_MS)).items()}
    if d * (entry - setup["stop"]) <= 0:
        return None
    stop, target = _plan(entry, d, setup["stop"], zones)
    end_i = min(n - 1, fill_i + HOLD_MS // M1_MS - 1)
    how, x, j = "ZEIT", None, end_i
    first = fill_i if setup["entry"] == "STOPORDER" else fill_i
    for q in range(first, end_i + 1):
        if not m.mvalid[q]:
            continue
        if (m.ml[q] <= stop) if d == 1 else (m.mh[q] >= stop):
            gap = q > fill_i and ((m.mo[q] < stop) if d == 1 else (m.mo[q] > stop))
            how, x, j = "STOP", (m.mo[q] if gap else stop), q  # a gap through the stop fills at the open
            break
        if q > fill_i or setup["entry"] == "MARKT":
            if (m.mh[q] > target) if d == 1 else (m.ml[q] < target):  # maker target needs a trade through
                how, x, j = "ZIEL", target, q
                break
    if x is None:
        q = end_i
        while q > fill_i and not m.mvalid[q]:
            q -= 1
        x, j = m.mc[q], q
    risk = d * (entry - stop)
    return {"dir": d, "zone": setup["zone"], "entry_kind": setup["entry"], "entry": entry, "stop": stop, "target": target,
            "entry_ms": m.t0 + fill_i * M1_MS, "exit_ms": m.t0 + j * M1_MS + M1_MS, "how": how, "exit": x,
            "gross_r": d * (x - entry) / risk, "risk_frac": risk / entry, "target_frac": abs(target - entry) / entry,
            "signal_k": k}


def with_costs(t: dict[str, Any], funding: Funding | None) -> dict[str, Any]:
    cost_r = (ENTRY_COST[t["entry_kind"]] + EXIT_COST[t["how"]]) / t["risk_frac"]
    fund_r = funding.cost(t["dir"], t["entry_ms"], t["exit_ms"]) / t["risk_frac"] if funding else 0.0
    return {**t, "cost_r": cost_r, "fund_r": fund_r, "net_r": t["gross_r"] - cost_r - fund_r,
            "net_r_2x_kosten": t["gross_r"] - 2 * cost_r - fund_r}


def run_pattern(m: Market, pattern: str, window: tuple[date, date]) -> list[dict[str, Any]]:
    """All trades of one pattern in the window, one position at a time (a signal while a trade is open is skipped)."""
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    out: list[dict[str, Any]] = []
    busy_until = 0
    for k, b in enumerate(m.bars):
        if not lo <= b["t"] < hi or b["t"] + B30_MS <= busy_until:
            continue
        s = detect(m, pattern, k)
        if s is None or m.ends[s["signal_k"]] < busy_until:
            continue
        t = simulate(m, s)
        if t is None or t["entry_ms"] >= hi:
            continue
        out.append(t)
        busy_until = t["exit_ms"]
    return out


def _bar_sim(m: Market, k0: int, d: int, stop_frac: float, target_frac: float) -> tuple[str, float, int]:
    """Exit on 30m bars (control only): entry at the close of bar k0, stop first, 48 bars hold."""
    e = m.bars[k0]["c"]
    stop, target = e * (1 - d * stop_frac), e * (1 + d * target_frac)
    last = min(len(m.bars) - 1, k0 + 48)
    for k in range(k0 + 1, last + 1):
        b = m.bars[k]
        if (b["l"] <= stop) if d == 1 else (b["h"] >= stop):
            return "STOP", -1.0, k
        if (b["h"] >= target) if d == 1 else (b["l"] <= target):
            return "ZIEL", target_frac / stop_frac, k
    return "ZEIT", d * (m.bars[last]["c"] - e) / (stop_frac * e), last


def random_control(m: Market, trades: list[dict[str, Any]], window: tuple[date, date], funding: Funding | None) -> dict[str, Any]:
    """Same count, direction, stop and target fractions; entry at the close of a random 30m bar in the window. Real trades
    are re-simulated with the same 30m-bar exits, so both sides use one method. p = share of draws with mean >= real."""
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    idx = [k for k, b in enumerate(m.bars) if lo <= b["t"] < hi and k + 1 < len(m.bars)]

    def net(k0: int, t: dict[str, Any]) -> float:
        how, g, j = _bar_sim(m, k0, t["dir"], t["risk_frac"], t["target_frac"])
        kind = "MARKT" if t["entry_kind"] == "MARKT" else "STOPORDER"
        f = funding.cost(t["dir"], m.ends[k0], m.ends[j]) / t["risk_frac"] if funding else 0.0
        return g - (ENTRY_COST[kind] + EXIT_COST[how]) / t["risk_frac"] - f

    real = statistics.fmean(net(bisect.bisect_right(m.ends, t["entry_ms"]) - 1, t) for t in trades)
    rng = random.Random(CTRL_SEED)
    means = sorted(statistics.fmean(net(idx[rng.randrange(len(idx))], t) for t in trades) for _ in range(CTRL_DRAWS))
    return {"real_mean_net_r_30m": real, "random_mean": statistics.fmean(means), "random_p95": means[int(0.95 * CTRL_DRAWS)],
            "p": (1 + sum(1 for x in means if x >= real)) / (CTRL_DRAWS + 1), "draws": CTRL_DRAWS}


def summary(ts: list[dict[str, Any]]) -> dict[str, Any]:
    v: dict[str, Any] = {"n": len(ts)}
    if ts:
        v.update(net_mean_r=statistics.fmean(t["net_r"] for t in ts), gross_mean_r=statistics.fmean(t["gross_r"] for t in ts),
                 cost_mean_r=statistics.fmean(t["cost_r"] for t in ts), funding_mean_r=statistics.fmean(t["fund_r"] for t in ts),
                 stop_share=sum(t["how"] == "STOP" for t in ts) / len(ts), target_share=sum(t["how"] == "ZIEL" for t in ts) / len(ts),
                 net_mean_r_2x_kosten=statistics.fmean(t["net_r_2x_kosten"] for t in ts) if "net_r_2x_kosten" in ts[0] else None,
                 long_n=sum(t["dir"] == 1 for t in ts), median_risk_pct=100 * statistics.median(t["risk_frac"] for t in ts),
                 bootstrap_untergrenze_90=cluster_bootstrap_lower(ts), leave_one_year_out=leave_one_year_out_ok(ts),
                 je_zone={z: sum(t["zone"] == z for t in ts) for z in sorted({t["zone"] for t in ts})})
    return v


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("count", "train", "valid"))
    ap.add_argument("--daten", required=True, help="S42 data root (fp/, status/)")
    ap.add_argument("--funding", required=True, help="folder with BTCUSDT/BTCUSDT-fundingRate-YYYY-MM.zip")
    ap.add_argument("--out", required=True)
    ap.add_argument("--train-result")
    a = ap.parse_args(argv)
    last = TRAIN[1] if a.phase in ("count", "train") else VALID[1]
    m = Market(a.daten, TRAIN[0], last)
    res: dict[str, Any] = {"studie": "S42", "version": VERSION, "phase": a.phase, "fehlende_tage": m.missing_days, "muster": {}}
    if a.phase == "count":
        for p in PATTERNS:
            tr = run_pattern(m, p, TRAIN)  # training only: 2024 stays unseen until the validation run
            years: dict[int, int] = {}
            for t in tr:
                y = _day(t["entry_ms"]).year
                years[y] = years.get(y, 0) + 1
            res["muster"][p] = {"training": len(tr), "je_jahr": years,
                                "pruefbar": len(tr) >= MIN_N["train"]}
        Path(a.out).write_text(json.dumps(res, indent=1, default=str))
        print(json.dumps(res["muster"]))
        return 0
    funding = Funding(a.funding, "BTCUSDT", TRAIN[0], last)
    window = TRAIN if a.phase == "train" else VALID
    allowed = list(PATTERNS)
    if a.phase == "valid":
        tr = json.loads(Path(a.train_result).read_text())
        allowed = [p for p, v in tr["muster"].items() if v.get("training_passed")]
        if not allowed:
            print("Validierung gesperrt: kein Muster hat das Training bestanden.")
            return 2
    trades = {p: [with_costs(t, funding) for t in run_pattern(m, p, window)] for p in allowed}
    pv: dict[str, float] = {}
    for p in allowed:
        v = summary(trades[p])
        res["muster"][p] = v
        if a.phase == "train" and v["n"] >= MIN_N["train"] and v["net_mean_r"] > MIN_NET_R and v["bootstrap_untergrenze_90"] > 0:
            v["zufallskontrolle"] = random_control(m, trades[p], window, funding)
            pv[p] = v["zufallskontrolle"]["p"]
    if a.phase == "train":
        adj = holm_adjusted(pv, len(PATTERNS)) if pv else {}
        for p in allowed:
            v = res["muster"][p]
            v["holm_adjustiert"] = adj.get(p)
            v["training_passed"] = bool(p in adj and adj[p] <= HOLM_P and v["leave_one_year_out"]["ok"]
                                        and v["net_mean_r_2x_kosten"] > 0)
    else:
        for p in allowed:
            v = res["muster"][p]
            v["validation_passed"] = bool(v["n"] >= MIN_N["valid"] and v.get("net_mean_r", -1) > MIN_NET_R
                                          and v.get("bootstrap_untergrenze_90", -1) > 0 and v.get("net_mean_r_2x_kosten", -1) > 0)
        res["training_ergebnis_sha256"] = hashlib.sha256(Path(a.train_result).read_bytes()).hexdigest()
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    Path(a.out).with_suffix(".trades.json").write_text(json.dumps(trades, default=str))
    for p, v in res["muster"].items():
        print(p, {k: v.get(k) for k in ("n", "net_mean_r", "gross_mean_r", "cost_mean_r", "bootstrap_untergrenze_90",
                                         "holm_adjustiert", "training_passed", "validation_passed")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
