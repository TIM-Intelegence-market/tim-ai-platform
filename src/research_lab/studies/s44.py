"""S44 - Suche mit Strichliste: 40 vorab feste Zonen-Regeln im Stil Uzis (Tageszonen, Halten Stunden bis Tage, weite Stops).

Rules: ``docs/research_lab/studien/S44_SUCHE_MIT_STRICHLISTE_PRAEREGISTRIERUNG.md``. Uzi 05.12.2026: "forsche solange bis
du ein belegten forschungsmuster hast"; Schlusspruefung: einmal 2025 (Uzis Karte 05.12. "erst 2025, dann live", nur fuer Regeln
mit bestandenem Training und 2024; eigene Phase, erst nach einem Gewinner gebaut), danach live auf Papier.

Grid: 4 zone groups x 5 triggers x trend filter on/off = 40 configurations, all counted. BTCUSDT-Perp, 30m bars with
footprint (S42 data), exits on minutes. Phases: ``train`` (2020-2023, all 40) and ``check2024`` (only configurations that
passed training, once). Pure Python.
"""
from __future__ import annotations

import argparse
import bisect
import json
import random
import statistics
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s36 import cluster_bootstrap_lower, holm_adjusted, leave_one_year_out_ok
from src.research_lab.studies.s42 import B30_MS, DAY_MS, ENTRY_COST, EXIT_COST, M1_MS, TRAIN, VALID, Market, _ms

VERSION = "S44/1.0"
ZONE_GROUPS = {"VORTAG_HL": ("PDH", "PDL"), "VORTAG_VA": ("PDVAH", "PDVAL"), "WOCHE_HL": ("PWH", "PWL"), "VORTAG_POC": ("PDPOC",)}
TRIGGERS = ("GRAB", "GRAB_RV", "GRAB_ABS", "ANNAHME", "RETEST")
FILTERS = ("ALLE", "TREND")
CONFIGS = [f"{z}|{t}|{f}" for z in ZONE_GROUPS for t in TRIGGERS for f in FILTERS]

PIERCE_ATR = 0.10       # grab: wick at least 0.1 ATR(30m) beyond the zone, close back on the other side
RV_MIN = 1.5            # relative volume (same half hour, last 20 days)
DS_MIN = 0.10           # delta share
RETEST_BARS = 4
ADR_DAYS = 14
STOP_ADR = 0.50         # stop at least half the average daily range from entry (daily-scale stop)
STOP_BUFFER_ATR = 0.10
TARGET_MIN_R, TARGET_MAX_R = 1.5, 3.0
HOLD_MIN = 72 * 60      # 72 hours
TREND_DAYS = 20

MIN_N = 100
MIN_NET_R = 0.15
HOLM_ALPHA = 0.05       # family-wise over all 40
CTRL_SEED, CTRL_DRAWS = 44, 5000
CHECK_MIN_N, CHECK_MIN_NET = 20, 0.0   # 2024 interim check: n >= 20 and mean net R > 0 (direction confirmed)


def adr(m: Market, d: date) -> float | None:
    rows = [m.day_lv.get(d - timedelta(days=i)) for i in range(1, ADR_DAYS + 1)]
    rows = [r for r in rows if r]
    return statistics.fmean(r["H"] - r["L"] for r in rows) if len(rows) >= 10 else None


def trend(m: Market, d: date, closes: dict[date, float]) -> int:
    """+1 / -1: previous day's close above / below the mean close of the 20 days before it; 0 if unknown."""
    prev = d - timedelta(days=1)
    hist = [closes.get(prev - timedelta(days=i)) for i in range(1, TREND_DAYS + 1)]
    if closes.get(prev) is None or any(h is None for h in hist):
        return 0
    return 1 if closes[prev] > statistics.fmean(hist) else -1


def signal(m: Market, k: int, zones: tuple[str, ...], trig: str) -> dict[str, Any] | None:
    b = m.bars[k]
    if b["atr"] is None or b["rv"] is None:
        return None
    zv = m.zones(b["day"])
    tol = PIERCE_ATR * b["atr"]
    for name in zones:
        z = zv.get(name)
        if z is None:
            continue
        if trig.startswith("GRAB"):
            for d in (1, -1):  # d=+1: grab below the zone, long
                ok = (b["o"] > z and b["l"] < z - tol and b["c"] > z) if d == 1 else (b["o"] < z and b["h"] > z + tol and b["c"] < z)
                if not ok:
                    continue
                if trig == "GRAB_RV" and b["rv"] < RV_MIN:
                    continue
                if trig == "GRAB_ABS" and not (b["ds"] <= -DS_MIN if d == 1 else b["ds"] >= DS_MIN):
                    continue
                return {"dir": d, "zone": name, "stop": (b["l"] if d == 1 else b["h"]) - d * STOP_BUFFER_ATR * b["atr"]}
        elif trig == "ANNAHME":
            for d in (1, -1):
                ok = (b["o"] <= z and b["c"] > z + tol) if d == 1 else (b["o"] >= z and b["c"] < z - tol)
                if ok and b["rv"] >= RV_MIN and (b["ds"] >= DS_MIN if d == 1 else b["ds"] <= -DS_MIN):
                    return {"dir": d, "zone": name, "stop": z - d * STOP_BUFFER_ATR * b["atr"]}
        elif trig == "RETEST":
            for d in (1, -1):
                for j in range(max(0, k - RETEST_BARS), k):
                    a = m.bars[j]
                    if a["rv"] is None or b["t"] - a["t"] != (k - j) * B30_MS:
                        continue
                    acc = (a["o"] <= z and a["c"] > z + tol and a["rv"] >= RV_MIN and a["ds"] >= DS_MIN) if d == 1 else \
                          (a["o"] >= z and a["c"] < z - tol and a["rv"] >= RV_MIN and a["ds"] <= -DS_MIN)
                    if not acc:
                        continue
                    between = m.bars[j + 1:k]
                    held = all((x["c"] > z) if d == 1 else (x["c"] < z) for x in between)
                    touch = (b["l"] <= z + tol and b["c"] > z) if d == 1 else (b["h"] >= z - tol and b["c"] < z)
                    if held and touch:
                        return {"dir": d, "zone": name, "stop": (b["l"] if d == 1 else b["h"]) - d * STOP_BUFFER_ATR * b["atr"]}
    return None


def simulate(m: Market, k: int, s: dict[str, Any], day_range: float) -> dict[str, Any] | None:
    d = s["dir"]
    i = m.minute(m.ends[k])
    n = len(m.mvalid)
    if i >= n or not m.mvalid[i]:
        return None
    e = m.mo[i]
    if d * (e - s["stop"]) <= 0:
        return None
    stop = s["stop"]
    if d * (e - stop) < STOP_ADR * day_range:
        stop = e - d * STOP_ADR * day_range
    risk = d * (e - stop)
    zv = m.zones(m.bars[k]["day"])
    cands = [d * (z - e) for z in zv.values() if d * (z - e) >= TARGET_MIN_R * risk]
    target = e + d * min(cands + [TARGET_MAX_R * risk])
    end = i + HOLD_MIN - 1
    if end > n - 1:
        return None  # not enough data for the full 72 h hold
    how, x, q = "ZEIT", None, end
    for q in range(i, end + 1):
        if not m.mvalid[q]:
            continue
        if (m.ml[q] <= stop) if d == 1 else (m.mh[q] >= stop):
            gap = q > i and ((m.mo[q] < stop) if d == 1 else (m.mo[q] > stop))
            how, x = "STOP", (m.mo[q] if gap else stop)
            break
        if (m.mh[q] > target) if d == 1 else (m.ml[q] < target):
            how, x = "ZIEL", target
            break
    if x is None:
        q = end
        while q > i and not m.mvalid[q]:
            q -= 1
        x = m.mc[q]
    return {"dir": d, "zone": s["zone"], "entry": e, "stop": stop, "target": target, "entry_ms": m.t0 + i * M1_MS,
            "exit_ms": m.t0 + q * M1_MS + M1_MS, "how": how, "gross_r": d * (x - e) / risk, "risk_frac": risk / e,
            "target_frac": abs(target - e) / e, "signal_k": k}


def costs(t: dict[str, Any], funding: Funding) -> dict[str, Any]:
    c = (ENTRY_COST["MARKT"] + EXIT_COST[t["how"]]) / t["risk_frac"]
    f = funding.cost(t["dir"], t["entry_ms"], t["exit_ms"]) / t["risk_frac"]
    return {**t, "cost_r": c, "fund_r": f, "net_r": t["gross_r"] - c - f, "net_r_2x_kosten": t["gross_r"] - 2 * c - f}


def run(m: Market, cfg: str, window: tuple[date, date], closes: dict[date, float]) -> list[dict[str, Any]]:
    zg, trig, flt = cfg.split("|")
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    out: list[dict[str, Any]] = []
    busy = 0
    for k, b in enumerate(m.bars):
        if not lo <= b["t"] < hi or m.ends[k] < busy:
            continue
        s = signal(m, k, ZONE_GROUPS[zg], trig)
        if s is None:
            continue
        if flt == "TREND" and trend(m, b["day"], closes) != s["dir"]:
            continue
        dr = adr(m, b["day"])
        if dr is None:
            continue
        t = simulate(m, k, s, dr)
        if t is None or t["exit_ms"] > hi:
            continue
        out.append(t)
        busy = t["exit_ms"]
    return out


def random_control(m: Market, trades: list[dict[str, Any]], window: tuple[date, date], funding: Funding) -> dict[str, Any]:
    """Same count, direction, stop and target fractions; entry at a random 30m close; exits on 30m bars (144 = 72 h) for
    both the real and the random trades, so one method is compared with itself. p = share of draws with mean >= real."""
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    idx = [k for k, b in enumerate(m.bars) if lo <= b["t"] < hi and k + 1 < len(m.bars)]

    def net(k0: int, t: dict[str, Any]) -> float:
        d, e = t["dir"], m.bars[k0]["c"]
        stop, target = e * (1 - d * t["risk_frac"]), e * (1 + d * t["target_frac"])
        last = min(len(m.bars) - 1, k0 + 144)
        how, g, j = "ZEIT", d * (m.bars[last]["c"] - e) / (t["risk_frac"] * e), last
        for kk in range(k0 + 1, last + 1):
            b = m.bars[kk]
            if (b["l"] <= stop) if d == 1 else (b["h"] >= stop):
                how, g, j = "STOP", -1.0, kk
                break
            if (b["h"] > target) if d == 1 else (b["l"] < target):
                how, g, j = "ZIEL", t["target_frac"] / t["risk_frac"], kk
                break
        f = funding.cost(d, m.ends[k0], m.ends[j]) / t["risk_frac"]
        return g - (ENTRY_COST["MARKT"] + EXIT_COST[how]) / t["risk_frac"] - f

    real = statistics.fmean(net(bisect.bisect_right(m.ends, t["entry_ms"]) - 1, t) for t in trades)
    rng = random.Random(CTRL_SEED)
    means = sorted(statistics.fmean(net(idx[rng.randrange(len(idx))], t) for t in trades) for _ in range(CTRL_DRAWS))
    return {"real_mean_net_r_30m": real, "random_mean": statistics.fmean(means),
            "p": (1 + sum(1 for x in means if x >= real)) / (CTRL_DRAWS + 1), "draws": CTRL_DRAWS}


def summary(ts: list[dict[str, Any]]) -> dict[str, Any]:
    v: dict[str, Any] = {"n": len(ts)}
    if ts:
        v.update(net_mean_r=statistics.fmean(t["net_r"] for t in ts), gross_mean_r=statistics.fmean(t["gross_r"] for t in ts),
                 cost_mean_r=statistics.fmean(t["cost_r"] for t in ts), net_mean_r_2x_kosten=statistics.fmean(t["net_r_2x_kosten"] for t in ts),
                 target_share=sum(t["how"] == "ZIEL" for t in ts) / len(ts), long_n=sum(t["dir"] == 1 for t in ts),
                 median_risk_pct=100 * statistics.median(t["risk_frac"] for t in ts),
                 median_hold_h=statistics.median((t["exit_ms"] - t["entry_ms"]) / 3.6e6 for t in ts),
                 bootstrap_untergrenze_90=cluster_bootstrap_lower(ts), leave_one_year_out=leave_one_year_out_ok(ts))
    return v


def daily_closes(m: Market) -> dict[date, float]:
    out: dict[date, float] = {}
    for b in m.bars:
        out[b["day"]] = b["c"]  # last 30m close of the day
    return out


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
    res: dict[str, Any] = {"studie": "S44", "version": VERSION, "phase": a.phase, "versuche_gesamt": len(CONFIGS),
                           "fehlende_tage": m.missing_days, "configs": {}}
    if a.phase == "train":
        trades = {c: [costs(t, funding) for t in run(m, c, TRAIN, closes)] for c in CONFIGS}
        pv = {}
        for c in CONFIGS:
            v = summary(trades[c])
            res["configs"][c] = v
            if v["n"] >= MIN_N and v["net_mean_r"] > MIN_NET_R and v["bootstrap_untergrenze_90"] > 0 \
                    and v["net_mean_r_2x_kosten"] > 0 and v["leave_one_year_out"]["ok"]:
                v["zufallskontrolle"] = random_control(m, trades[c], TRAIN, funding)
                pv[c] = v["zufallskontrolle"]["p"]
        adj = holm_adjusted(pv, len(CONFIGS)) if pv else {}
        for c in CONFIGS:
            res["configs"][c]["holm_adjustiert"] = adj.get(c)
            res["configs"][c]["training_passed"] = bool(c in adj and adj[c] <= HOLM_ALPHA)
    else:
        tr = json.loads(Path(a.train_result).read_text())
        allowed = [c for c, v in tr["configs"].items() if v.get("training_passed")]
        if not allowed:
            print("Pruefung 2024 gesperrt: keine Konfiguration hat das Training bestanden.")
            return 2
        trades = {c: [costs(t, funding) for t in run(m, c, VALID, closes)] for c in allowed}
        for c in allowed:
            v = summary(trades[c])
            v["check2024_passed"] = bool(v["n"] >= CHECK_MIN_N and v.get("net_mean_r", -1) > CHECK_MIN_NET)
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
