"""S43 - KI lernt Rueckblick-Trades (BTCUSDT-Perp, 30m, echte Daten). Uzi 04.12.2026.

Idea (Uzi): mark in real history, with hindsight, the moves where a trade would have worked, and let a model learn to
recognise the situation before them from orders and volume. Rules: ``docs/research_lab/studien/S43_RUECKBLICK_TRADES_
PRAEREGISTRIERUNG.md``.

- Marking (hindsight label, fixed rule): at every 30m close, a long (short) "would have worked" when, entering at the next
  minute open, +2 R is reached before -1 R within 24 h; R = max(0.6 % of entry, 1 ATR).
- Features: only what is known at the bar close (relative volume, delta, footprint shape, zone distances, recent flow).
- Model: plain logistic regression per side (explainable weights), learned on 2020-2023 only, judged once on 2024.
Pure Python (the PS5 has no numpy). Uses the S42 market data and cost table; S42's frozen rules are not touched.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from datetime import date
from pathlib import Path
from typing import Any

from src.research_lab.studies.minute_sim import Funding
from src.research_lab.studies.s36 import cluster_bootstrap_lower, leave_one_year_out_ok
from src.research_lab.studies.s42 import (B30_MS, DAY_MS, ENTRY_COST, EXIT_COST, M1_MS, MIN_STOP_FRAC, TRAIN, VALID, Market,
                                          _ms)

VERSION = "S43/1.0"
TARGET_R, HOLD_MIN = 2.0, 1440
ZONES = ("PDH", "PDL", "PDVAH", "PDVAL", "PDPOC", "PWH", "PWL")
TOP_SHARE = 0.01          # trade only the top 1 % of training scores per side
EPOCHS, LR, L2, SEED = 5, 0.01, 1e-4, 43
MIN_N_VALID, MIN_NET_R, MAX_P = 30, 0.15, 0.01
FEATURES = (["log_rv", "ds", "ds4", "cd16", "ret4", "ret16", "atr_pct", "range_atr", "close_pos", "maxbin_pos", "top_thin",
             "bot_thin", "tod_sin", "tod_cos"] + [f"z_{z}" for z in ZONES])


def features(m: Market, k: int) -> list[float] | None:
    b = m.bars[k]
    if k < 16 or b["atr"] is None or b["rv"] is None or b["atr"] <= 0:
        return None
    if m.bars[k - 16]["t"] != b["t"] - 16 * B30_MS:
        return None  # gap in the last 8 hours
    rng = b["h"] - b["l"]
    w4, w16 = m.bars[k - 3:k + 1], m.bars[k - 15:k + 1]
    v16 = sum(x["v"] for x in w16)
    zones = m.zones(b["day"])
    tod = 2 * math.pi * ((b["t"] % DAY_MS) / DAY_MS)
    f = [math.log(max(b["rv"], 1e-6)), b["ds"], statistics.fmean(x["ds"] for x in w4),
         sum(x["buy"] - x["sell"] for x in w16) / v16 if v16 > 0 else 0.0,
         (b["c"] - m.bars[k - 4]["c"]) / b["atr"], (b["c"] - m.bars[k - 16]["c"]) / b["atr"], b["atr"] / b["c"] * 100,
         rng / b["atr"], (b["c"] - b["l"]) / rng if rng > 0 else 0.5, (b["maxbin_px"] - b["l"]) / rng if rng > 0 else 0.5,
         min(5.0, b["top_v"] / b["mean_bin_v"]) if b["mean_bin_v"] > 0 else 0.0,
         min(5.0, b["bot_v"] / b["mean_bin_v"]) if b["mean_bin_v"] > 0 else 0.0, math.sin(tod), math.cos(tod)]
    for z in ZONES:
        f.append(max(-5.0, min(5.0, (b["c"] - zones[z]) / b["atr"])) if z in zones else 0.0)
    return f


def outcome(m: Market, k: int, d: int) -> dict[str, Any] | None:
    """Trade from the next minute open after bar k: stop 1 R, target 2 R, 24 h; stop first; gap through the stop fills at
    the open; the maker target needs a trade through."""
    i = m.minute(m.ends[k])
    n = len(m.mvalid)
    if i >= n or not m.mvalid[i]:
        return None
    e = m.mo[i]
    risk = max(MIN_STOP_FRAC * e, m.bars[k]["atr"])
    stop, target = e - d * risk, e + d * TARGET_R * risk
    end = min(n - 1, i + HOLD_MIN - 1)
    for q in range(i, end + 1):
        if not m.mvalid[q]:
            continue
        if (m.ml[q] <= stop) if d == 1 else (m.mh[q] >= stop):
            gap = q > i and ((m.mo[q] < stop) if d == 1 else (m.mo[q] > stop))
            x, how = (m.mo[q] if gap else stop), "STOP"
            break
        if (m.mh[q] > target) if d == 1 else (m.ml[q] < target):
            x, how = target, "ZIEL"
            break
    else:
        q = end
        while q > i and not m.mvalid[q]:
            q -= 1
        x, how = m.mc[q], "ZEIT"
    return {"dir": d, "entry": e, "entry_ms": m.t0 + i * M1_MS, "exit_ms": m.t0 + q * M1_MS + M1_MS, "how": how,
            "gross_r": d * (x - e) / risk, "risk_frac": risk / e, "entry_kind": "MARKT", "label": how == "ZIEL"}


def dataset(m: Market, window: tuple[date, date]) -> list[dict[str, Any]]:
    lo, hi = _ms(window[0]), _ms(window[1]) + DAY_MS
    rows = []
    for k, b in enumerate(m.bars):
        if not lo <= b["t"] + B30_MS < hi:
            continue
        f = features(m, k)
        if f is None:
            continue
        lo_, sh_ = outcome(m, k, 1), outcome(m, k, -1)
        if lo_ is None or sh_ is None or lo_["exit_ms"] > hi:  # labels never reach past the window end
            continue
        rows.append({"k": k, "x": f, "long": lo_, "short": sh_})
    return rows


def standardise(rows: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
    cols = list(zip(*(r["x"] for r in rows)))
    mu = [statistics.fmean(c) for c in cols]
    sd = [statistics.pstdev(c) or 1.0 for c in cols]
    return mu, sd


def fit(xs: list[list[float]], ys: list[int]) -> list[float]:
    """Logistic regression by averaged SGD (fixed epochs, rate, L2, seed). Returns bias + weights."""
    rng = random.Random(SEED)
    w = [0.0] * (len(xs[0]) + 1)
    avg = [0.0] * len(w)
    order = list(range(len(xs)))
    steps = 0
    for _ in range(EPOCHS):
        rng.shuffle(order)
        for i in order:
            x = xs[i]
            z = w[0] + sum(a * b for a, b in zip(w[1:], x))
            p = 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))
            g = p - ys[i]
            w[0] -= LR * g
            for j, xj in enumerate(x, 1):
                w[j] -= LR * (g * xj + L2 * w[j])
            steps += 1
            for j in range(len(w)):
                avg[j] += (w[j] - avg[j]) / steps
    return avg


def score(w: list[float], x: list[float]) -> float:
    z = w[0] + sum(a * b for a, b in zip(w[1:], x))
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def pick(rows: list[dict[str, Any]], scores: dict[str, list[float]], thr: dict[str, float]) -> list[dict[str, Any]]:
    """Trades where exactly one side is at or above its threshold; one position at a time."""
    out, busy = [], 0
    for r, sl, ss in zip(rows, scores["long"], scores["short"]):
        lo, sh = sl >= thr["long"], ss >= thr["short"]
        if lo == sh:
            continue
        t = r["long"] if lo else r["short"]
        if t["entry_ms"] < busy:
            continue
        out.append(t)
        busy = t["exit_ms"]
    return out


def costs(t: dict[str, Any], funding: Funding) -> dict[str, Any]:
    c = (ENTRY_COST["MARKT"] + EXIT_COST[t["how"]]) / t["risk_frac"]
    f = funding.cost(t["dir"], t["entry_ms"], t["exit_ms"]) / t["risk_frac"]
    return {**t, "cost_r": c, "fund_r": f, "net_r": t["gross_r"] - c - f, "net_r_2x_kosten": t["gross_r"] - 2 * c - f}


def binom_p_upper(k: int, n: int, p0: float) -> float:
    """One-sided P(X >= k) for X ~ Bin(n, p0)."""
    return sum(math.comb(n, i) * p0 ** i * (1 - p0) ** (n - i) for i in range(k, n + 1)) if n else 1.0


def report(ts: list[dict[str, Any]], base: float) -> dict[str, Any]:
    v: dict[str, Any] = {"n": len(ts), "basisrate": base}
    if ts:
        hits = sum(t["label"] for t in ts)
        v.update(treffer=hits, trefferquote=hits / len(ts), p_besser_als_basis=binom_p_upper(hits, len(ts), base),
                 net_mean_r=statistics.fmean(t["net_r"] for t in ts), gross_mean_r=statistics.fmean(t["gross_r"] for t in ts),
                 net_mean_r_2x_kosten=statistics.fmean(t["net_r_2x_kosten"] for t in ts), long_n=sum(t["dir"] == 1 for t in ts),
                 bootstrap_untergrenze_90=cluster_bootstrap_lower(ts), leave_one_year_out=leave_one_year_out_ok(ts))
    return v


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=("train", "valid"))
    ap.add_argument("--daten", required=True)
    ap.add_argument("--funding", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--modell", help="model file from the train phase (valid only)")
    a = ap.parse_args(argv)
    last = TRAIN[1] if a.phase == "train" else VALID[1]
    m = Market(a.daten, TRAIN[0], last)
    funding = Funding(a.funding, "BTCUSDT", TRAIN[0], last)
    res: dict[str, Any] = {"studie": "S43", "version": VERSION, "phase": a.phase, "fehlende_tage": m.missing_days}
    if a.phase == "train":
        rows = dataset(m, TRAIN)
        mu, sd = standardise(rows)
        xs = [[(v - a_) / b_ for v, a_, b_ in zip(r["x"], mu, sd)] for r in rows]
        model: dict[str, Any] = {"version": VERSION, "features": FEATURES, "mu": mu, "sd": sd, "w": {}, "thr": {}, "basis": {}}
        scores = {}
        for side in ("long", "short"):
            ys = [int(r[side]["label"]) for r in rows]
            w = fit(xs, ys)
            s = [score(w, x) for x in xs]
            model["w"][side], model["basis"][side] = w, statistics.fmean(ys)
            model["thr"][side] = sorted(s)[int((1 - TOP_SHARE) * len(s))]
            scores[side] = s
        Path(a.modell or Path(a.out).with_suffix(".modell.json")).write_text(json.dumps(model, indent=1))
        ts = [costs(t, funding) for t in pick(rows, scores, model["thr"])]
        base = statistics.fmean([model["basis"]["long"], model["basis"]["short"]])
        res.update(n_kerzen=len(rows), basis=model["basis"], im_training_nur_beschreibend=report(ts, base),
                   gewichte={side: dict(zip(["bias"] + FEATURES, model["w"][side])) for side in ("long", "short")})
    else:
        model = json.loads(Path(a.modell).read_text())
        rows = dataset(m, VALID)
        xs = [[(v - a_) / b_ for v, a_, b_ in zip(r["x"], model["mu"], model["sd"])] for r in rows]
        scores = {side: [score(model["w"][side], x) for x in xs] for side in ("long", "short")}
        ts = [costs(t, funding) for t in pick(rows, scores, model["thr"])]
        base = statistics.fmean([statistics.fmean(int(r["long"]["label"]) for r in rows),
                                 statistics.fmean(int(r["short"]["label"]) for r in rows)])
        v = report(ts, base)
        v["bestanden"] = bool(v["n"] >= MIN_N_VALID and v.get("p_besser_als_basis", 1) <= MAX_P
                              and v.get("net_mean_r", -1) > MIN_NET_R and v.get("bootstrap_untergrenze_90", -1) > 0
                              and v.get("net_mean_r_2x_kosten", -1) > 0)
        res.update(n_kerzen=len(rows), validierung_2024=v)
        Path(a.out).with_suffix(".trades.json").write_text(json.dumps(ts, default=str))
    Path(a.out).write_text(json.dumps(res, indent=1, default=str))
    print(json.dumps({k: v for k, v in res.items() if k != "fehlende_tage"}, default=str)[:3000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
