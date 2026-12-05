"""S45 - Durchbruch und Weiterlaufen: 40 vorab feste Regeln, Einstieg vor allem mit Limit an der durchbrochenen Zone.

Rules: ``docs/research_lab/studien/S45_DURCHBRUCH_WEITERLAUFEN_PRAEREGISTRIERUNG.md``. Fortsetzung der Suche nach Uzis Auftrag
vom 05.12.2026 ("forsche solange bis du ein belegten forschungsmuster hast"). Idee aus S44-Training (Annahme besser als
Grab) - daher zaehlt Holm ueber alle 80 Versuche (S44 + S45), und 2024 ist die erste unabhaengige Pruefung.

Grid: 4 zone groups x 5 entries x trend filter on/off = 40. Same data, stops, targets, hold, costs as S44 except entry.
Phases: ``train`` (2020-2023) and ``check2024`` (only configurations that passed training, once). Pure Python.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
from datetime import date
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s36 import holm_adjusted
from src.research_lab.studies.s42 import B30_MS, DAY_MS, ENTRY_COST, EXIT_COST, M1_MS, MAKER, TRAIN, VALID, Market, _ms
from src.research_lab.studies.s44 import (HOLD_MIN, STOP_ADR, STOP_BUFFER_ATR, TARGET_MAX_R, TARGET_MIN_R, ZONE_GROUPS, adr,
                                          daily_closes, summary, trend)

VERSION = "S45/1.0"
ENTRIES = ("LIMIT_ZONE", "LIMIT_HALB", "STARK_LIMIT", "ZWEI_LIMIT", "STARK_MARKT")
FILTERS = ("ALLE", "TREND")
CONFIGS = [f"{z}|{e}|{f}" for z in ZONE_GROUPS for e in ENTRIES for f in FILTERS]

PIERCE_ATR = 0.10
RV_MIN, DS_MIN = 1.5, 0.10            # acceptance as S44 ANNAHME
RV_STRONG, DS_STRONG = 2.0, 0.20      # strong acceptance
LIMIT_BARS = 8                        # limit order valid 8 x 30 m = 4 h after the signal close
ENTRY_LIMIT_COST = MAKER              # maker fill, no slippage
TOTAL_TRIES = 80                      # S44 (40) + S45 (40)
HOLM_ALPHA = 0.05
MIN_N, MIN_NET_R = 100, 0.15
CTRL_SEED, CTRL_DRAWS = 45, 5000
CHECK_MIN_N, CHECK_MIN_NET = 30, 0.0  # 2024: n >= 30, mean net R > 0 and > 0 with doubled costs


def _accepts(b: dict[str, Any], z: float, d: int, strong: bool) -> bool:
    rv, ds = (RV_STRONG, DS_STRONG) if strong else (RV_MIN, DS_MIN)
    tol = PIERCE_ATR * b["atr"]
    beyond = (b["o"] <= z and b["c"] > z + tol) if d == 1 else (b["o"] >= z and b["c"] < z - tol)
    return beyond and b["rv"] >= rv and (b["ds"] >= ds if d == 1 else b["ds"] <= -ds)


def signal(m: Market, k: int, zones: tuple[str, ...], entry: str) -> dict[str, Any] | None:
    """Acceptance through a zone on the closed bar k; returns direction, zone, order type and limit price."""
    b = m.bars[k]
    if b["atr"] is None or b["rv"] is None:
        return None
    zv = m.zones(b["day"])
    strong = entry.startswith("STARK")
    for name in zones:
        z = zv.get(name)
        if z is None:
            continue
        for d in (1, -1):
            if entry == "ZWEI_LIMIT":
                if k < 1:
                    continue
                a = m.bars[k - 1]
                if a["atr"] is None or a["rv"] is None or b["t"] - a["t"] != B30_MS or not _accepts(a, z, d, False):
                    continue
                if not ((b["c"] > z + PIERCE_ATR * b["atr"]) if d == 1 else (b["c"] < z - PIERCE_ATR * b["atr"])):
                    continue
            elif not _accepts(b, z, d, strong):
                continue
            limit = None if entry == "STARK_MARKT" else (z if entry != "LIMIT_HALB" else (z + b["c"]) / 2)
            return {"dir": d, "zone": name, "z": z, "limit": limit,
                    "struct_stop": z - d * STOP_BUFFER_ATR * b["atr"]}
    return None


def simulate(m: Market, k: int, s: dict[str, Any], day_range: float) -> dict[str, Any] | None:
    """Fill (market at the next minute open, or limit traded through within LIMIT_BARS), then exits as S44."""
    d, n = s["dir"], len(m.mvalid)
    i0 = m.minute(m.ends[k])
    if i0 >= n:
        return None
    if s["limit"] is None:
        if not m.mvalid[i0]:
            return None
        i, e, kind = i0, m.mo[i0], "MARKT"
    else:
        i, e, kind = None, s["limit"], "LIMIT"
        for q in range(i0, min(n, i0 + LIMIT_BARS * 30)):
            if m.mvalid[q] and ((m.ml[q] < e) if d == 1 else (m.mh[q] > e)):
                i = q
                break
        if i is None:
            return {"unfilled_or_short": True, "block_until_ms": m.ends[k] + LIMIT_BARS * B30_MS}  # no trade, no cost
    stop = s["struct_stop"]
    if d * (e - stop) < STOP_ADR * day_range:
        stop = e - d * STOP_ADR * day_range
    risk = d * (e - stop)
    if risk <= 0:
        return None
    end = i + HOLD_MIN - 1
    if end > n - 1:
        return {"unfilled_or_short": True, "block_until_ms": m.t0 + (n - 1) * M1_MS}
    zv = m.zones(m.bars[k]["day"])
    cands = [d * (z - e) for z in zv.values() if d * (z - e) >= TARGET_MIN_R * risk]
    target = e + d * min(cands + [TARGET_MAX_R * risk])
    how, x, q = "ZEIT", None, end
    for q in range(i, end + 1):
        if not m.mvalid[q]:
            continue
        if (m.ml[q] <= stop) if d == 1 else (m.mh[q] >= stop):
            gap = (q > i or kind == "LIMIT") and ((m.mo[q] < stop) if d == 1 else (m.mo[q] > stop))
            how, x = "STOP", (m.mo[q] if gap else stop)
            break
        if q > i or kind == "MARKT":  # a limit fill minute cannot also count as a target hit (order unknown)
            if (m.mh[q] > target) if d == 1 else (m.ml[q] < target):
                how, x = "ZIEL", target
                break
    if x is None:
        q = end
        while q > i and not m.mvalid[q]:
            q -= 1
        x = m.mc[q]
    return {"dir": d, "zone": s["zone"], "kind": kind, "entry": e, "stop": stop, "target": target,
            "entry_ms": m.t0 + i * M1_MS, "exit_ms": m.t0 + q * M1_MS + M1_MS, "how": how, "gross_r": d * (x - e) / risk,
            "risk_frac": risk / e, "target_frac": abs(target - e) / e, "signal_k": k, "wait_min": i - i0}


def entry_cost(kind: str) -> float:
    return ENTRY_LIMIT_COST if kind == "LIMIT" else ENTRY_COST["MARKT"]


def costs(t: dict[str, Any], funding: Funding) -> dict[str, Any]:
    c = (entry_cost(t["kind"]) + EXIT_COST[t["how"]]) / t["risk_frac"]
    f = funding.cost(t["dir"], t["entry_ms"], t["exit_ms"]) / t["risk_frac"]
    return {**t, "cost_r": c, "fund_r": f, "net_r": t["gross_r"] - c - f, "net_r_2x_kosten": t["gross_r"] - 2 * c - f}


def run(m: Market, cfg: str, window: tuple[date, date], closes: dict[date, float]) -> list[dict[str, Any]]:
    zg, entry, flt = cfg.split("|")
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    out: list[dict[str, Any]] = []
    busy = 0
    for k, b in enumerate(m.bars):
        if not lo <= b["t"] < hi or m.ends[k] < busy:
            continue
        s = signal(m, k, ZONE_GROUPS[zg], entry)
        if s is None:
            continue
        if flt == "TREND" and trend(m, b["day"], closes) != s["dir"]:
            continue
        dr = adr(m, b["day"])
        if dr is None:
            continue
        t = simulate(m, k, s, dr)
        if t is None:
            continue
        if t.get("unfilled_or_short"):
            busy = t["block_until_ms"]  # open order (or position without full data) blocks new signals
            continue
        if t["exit_ms"] > hi:
            continue
        out.append(t)
        busy = t["exit_ms"]
    return out


def random_control(m: Market, trades: list[dict[str, Any]], window: tuple[date, date], funding: Funding) -> dict[str, Any]:
    """Same count, direction, stop/target fractions and entry cost as the real trades; entry at a random 30m close;
    exits on 30m bars for real and random trades alike (stop first, target only traded through, 72 h).
    p = share of draws with mean >= real."""
    import bisect
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    idx = [k for k, b in enumerate(m.bars) if lo <= b["t"] < hi and k + 1 < len(m.bars)]

    def net(k0: int, t: dict[str, Any], e: float) -> float:
        d = t["dir"]
        stop, target = e * (1 - d * t["risk_frac"]), e * (1 + d * t["target_frac"])
        t_end = m.ends[k0] + HOLD_MIN * M1_MS
        how, g, j = "ZEIT", None, k0
        for kk in range(k0 + 1, len(m.bars)):
            if m.ends[kk] > t_end:
                break
            j = kk
            b = m.bars[kk]
            if (b["l"] <= stop) if d == 1 else (b["h"] >= stop):
                how, g = "STOP", -1.0
                break
            if (b["h"] > target) if d == 1 else (b["l"] < target):
                how, g = "ZIEL", t["target_frac"] / t["risk_frac"]
                break
        if g is None:
            g = d * (m.bars[j]["c"] - e) / (t["risk_frac"] * e)
        f = funding.cost(d, m.ends[k0], m.ends[j]) / t["risk_frac"]
        return g - (entry_cost(t["kind"]) + EXIT_COST[how]) / t["risk_frac"] - f

    def k_of(t: dict[str, Any]) -> int:
        return bisect.bisect_right(m.ends, t["entry_ms"]) - 1

    real = statistics.fmean(net(k_of(t), t, t["entry"]) for t in trades)
    rng = random.Random(CTRL_SEED)
    means = []
    for _ in range(CTRL_DRAWS):
        ks = [idx[rng.randrange(len(idx))] for _ in trades]
        means.append(statistics.fmean(net(k0, t, m.bars[k0]["c"]) for k0, t in zip(ks, trades)))
    return {"real_mean_net_r_30m": real, "random_mean": statistics.fmean(means),
            "p": (1 + sum(1 for x in means if x >= real)) / (CTRL_DRAWS + 1), "draws": CTRL_DRAWS}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("train", "check2024"))
    ap.add_argument("--daten", required=True)
    ap.add_argument("--funding", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--train-result")
    a = ap.parse_args(argv)
    last = TRAIN[1] if a.phase == "train" else VALID[1]
    m = Market(a.daten, TRAIN[0], last)
    funding = Funding(a.funding, "BTCUSDT", TRAIN[0], last)
    closes = daily_closes(m)
    res: dict[str, Any] = {"studie": "S45", "version": VERSION, "phase": a.phase, "versuche_gesamt_s44_s45": TOTAL_TRIES,
                           "fehlende_tage": m.missing_days, "configs": {}}
    if a.phase == "train":
        trades = {c: [costs(t, funding) for t in run(m, c, TRAIN, closes)] for c in CONFIGS}
        pv = {}
        for c in CONFIGS:
            v = summary(trades[c])
            if trades[c]:
                v["fill_wait_median_min"] = statistics.median(t["wait_min"] for t in trades[c])
            res["configs"][c] = v
            if v["n"] >= MIN_N and v["net_mean_r"] > MIN_NET_R and v["bootstrap_untergrenze_90"] > 0 \
                    and v["net_mean_r_2x_kosten"] > 0 and v["leave_one_year_out"]["ok"]:
                v["zufallskontrolle"] = random_control(m, trades[c], TRAIN, funding)
                pv[c] = v["zufallskontrolle"]["p"]
        adj = holm_adjusted(pv, TOTAL_TRIES) if pv else {}
        for c in CONFIGS:
            res["configs"][c]["holm_adjustiert"] = adj.get(c)
            res["configs"][c]["training_passed"] = bool(c in adj and adj[c] <= HOLM_ALPHA)
    else:
        tr = json.loads(Path(a.train_result).read_text())
        if tr.get("version") != VERSION:
            print("Trainingsdatei passt nicht zur Version", VERSION)
            return 2
        allowed = [c for c, v in tr["configs"].items() if v.get("training_passed")]
        if not allowed:
            print("Pruefung 2024 gesperrt: keine Konfiguration hat das Training bestanden.")
            return 2
        trades = {c: [costs(t, funding) for t in run(m, c, VALID, closes)] for c in allowed}
        for c in allowed:
            v = summary(trades[c])
            v["check2024_passed"] = bool(v["n"] >= CHECK_MIN_N and v.get("net_mean_r", -1) > CHECK_MIN_NET
                                         and v.get("net_mean_r_2x_kosten", -1) > 0)
            res["configs"][c] = v
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    Path(a.out).with_suffix(".trades.json").write_text(json.dumps(trades, default=str))
    for c, v in sorted(res["configs"].items(), key=lambda kv: -(kv[1].get("net_mean_r") or -9)):
        print(c, {k: (round(v[k], 3) if isinstance(v.get(k), float) else v.get(k)) for k in
                  ("n", "gross_mean_r", "net_mean_r", "net_mean_r_2x_kosten", "bootstrap_untergrenze_90", "holm_adjustiert",
                   "training_passed", "check2024_passed")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
