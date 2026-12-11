"""S55/S56: vier Setup-Familien auf BTC-Perp 2020-2024 (Regeln: S55_/S56_..._PRAEREGISTRIERUNG.md).

H1 Trend-Rücksetzer mit Käufer-Rückkehr, H2 erster Test eines nackten Tages-POC, H3 Fehlausbruch am Vortagesrand,
H4 Ausbruch mit Annahme und Rücktest. Nur Standardbibliothek (läuft auch ohne numpy/pandas). Liest nur ``--klines``
(Binance-Archive ``BTCUSDT-15m-YYYY-MM.zip`` oder ``.csv``), schreibt nur ``--out``. Dateien ab 2025 werden nie
geöffnet (Holdout verbraucht, HOLDOUT_LOCK.json).

    python -m src.research_lab.studies.s55 lauf --klines DIR --stufe 15m --out ergebnis_s55.json
    python -m src.research_lab.studies.s55 lauf --klines DIR --stufe 1h  --out ergebnis_s56.json
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import re
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DAY_MS = 86_400_000
H4_MS = 14_400_000
FEE_RT = 0.0016  # Protokoll 1.3 Taker: je Seite 0,05 % Gebühr + 0,03 % Schlupf (protocol.BASE_COSTS)
STOP_EXTRA = 0.0005  # zusätzlicher Schlupf bei Stop-Ausgang
FUND_8H = 0.0001  # Funding je 8 h, immer gegen die Position
TRAIN_END_YEAR = 2023
VALID_YEAR = 2024
STUFEN = {"15m": {"ms": 900_000, "b8": 32, "max_bars": 192, "min_stop": 0.0},
          "1h": {"ms": 3_600_000, "b8": 8, "max_bars": 96, "min_stop": 0.01}}

Bar = dict[str, float]


# ---------------------------------------------------------------- Daten
def load_klines(folder: Path) -> list[Bar]:
    """15m-Kerzen aus Binance-Monatsarchiven; Holdout-Sperre: nichts ab 2025."""
    rows: dict[int, Bar] = {}
    for f in sorted(Path(folder).iterdir()):
        m = re.search(r"-(\d{4})-(\d{2})\.(zip|csv)$", f.name)
        if not m or int(m.group(1)) >= 2025:
            continue
        if f.suffix == ".zip":
            with zipfile.ZipFile(f) as z:
                text = z.read(z.namelist()[0]).decode()
        else:
            text = f.read_text()
        for r in csv.reader(io.StringIO(text)):
            if not r or not r[0].isdigit():
                continue
            t = int(r[0])
            if t >= int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000):
                continue
            v, tbv = float(r[5]), float(r[9])
            rows[t] = {"t": t, "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]), "v": v,
                       "delta": 2 * tbv - v, "tbv": tbv}
    bars = [rows[k] for k in sorted(rows)]
    for b in bars:
        b["br"] = b["tbv"] / b["v"] if b["v"] > 0 else math.nan
    return bars


def resample(bars: list[Bar], ms: int) -> list[Bar]:
    out: list[Bar] = []
    for b in bars:
        k = b["t"] - b["t"] % ms
        if out and out[-1]["t"] == k:
            x = out[-1]
            x["h"] = max(x["h"], b["h"]); x["l"] = min(x["l"], b["l"]); x["c"] = b["c"]
            x["v"] += b["v"]; x["tbv"] += b["tbv"]; x["delta"] += b["delta"]
        else:
            out.append({"t": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"], "tbv": b["tbv"],
                        "delta": b["delta"]})
    for x in out:
        x["br"] = x["tbv"] / x["v"] if x["v"] > 0 else math.nan
    return out


def _ema(values: list[float], span: int) -> list[float]:
    a = 2 / (span + 1)
    out: list[float] = []
    for v in values:
        out.append(v if not out else a * v + (1 - a) * out[-1])
    return out


def daily_profile(bars15: list[Bar]) -> dict[int, dict[str, float]]:
    """Je UTC-Tag OHLC, POC/VAH/VAL (Volumen gleichmäßig über die Kerzenspanne, Stufe 0,05 % der Eröffnung), EMA20."""
    by_day: dict[int, list[Bar]] = defaultdict(list)
    for b in bars15:
        by_day[b["t"] - b["t"] % DAY_MS].append(b)
    days = sorted(by_day)
    D: dict[int, dict[str, float]] = {}
    for day in days:
        g = by_day[day]
        o = g[0]["o"]; w = o * 0.0005
        lo = min(b["l"] for b in g); hi = max(b["h"] for b in g)
        nb = max(1, math.ceil((hi + w - lo) / w))
        vol = [0.0] * nb
        for b in g:
            a = min(nb - 1, int((b["l"] - lo) // w)); z = min(nb - 1, int((b["h"] - lo) // w))
            share = b["v"] / (z - a + 1)
            for k in range(a, z + 1):
                vol[k] += share
        p = max(range(nb), key=lambda k: (vol[k], -k))
        tot = sum(vol); acc = vol[p]; a = z = p
        while acc < 0.7 * tot:
            va = vol[a - 1] if a > 0 else -1.0
            vb = vol[z + 1] if z < nb - 1 else -1.0
            if vb >= va:
                z += 1; acc += vb
            else:
                a -= 1; acc += va
        D[day] = {"o": o, "h": hi, "l": lo, "c": g[-1]["c"], "poc": lo + (p + 0.5) * w, "vah": lo + (z + 1) * w,
                  "val": lo + a * w}
    ema = _ema([D[d]["c"] for d in days], 20)
    for d, e in zip(days, ema):
        D[d]["ema20"] = e
    return D


def add_context(bars: list[Bar], D: dict[int, dict[str, float]]) -> None:
    """Nur Abgeschlossenes: Vortag, Tagestrend, letzter fertiger 4h-Block, EMA200 und ATR(96) der Stufe."""
    days = sorted(D)
    idx = {d: k for k, d in enumerate(days)}
    # 4h-Blöcke: Schluss und EMA50 je Block, gültig ab dem nächsten Block
    blocks: dict[int, float] = {}
    for b in bars:
        blocks[b["t"] - b["t"] % H4_MS] = b["c"]
    bk = sorted(blocks)
    e50 = _ema([blocks[k] for k in bk], 50)
    known = {bk[i + 1]: (blocks[bk[i]], e50[i]) for i in range(len(bk) - 1)}
    e200 = _ema([b["c"] for b in bars], 200)
    trs: list[float] = []
    for i, b in enumerate(bars):
        day = b["t"] - b["t"] % DAY_MS
        k = idx.get(day, -1)
        P = D[days[k - 1]] if k >= 1 else None
        P2 = D[days[k - 2]] if k >= 2 else None
        b["day"] = day
        for col in ("h", "l", "c", "poc", "ema20"):
            b["pd_" + col] = P[col] if P else math.nan
        b["d_up"] = bool(P and P2 and P["c"] > P["ema20"] and P["ema20"] > P2["ema20"])
        b["d_dn"] = bool(P and P2 and P["c"] < P["ema20"] and P["ema20"] < P2["ema20"])
        h4c, h4e = known.get(b["t"] - b["t"] % H4_MS, (math.nan, math.nan))
        b["h4_c"], b["h4_ema50"] = h4c, h4e
        b["ema200"] = e200[i]
        prev_c = bars[i - 1]["c"] if i else None
        tr = b["h"] - b["l"] if prev_c is None else max(b["h"] - b["l"], abs(b["h"] - prev_c), abs(b["l"] - prev_c))
        trs.append(tr)
        b["atr"] = sum(trs[-96:]) / 96 if len(trs) >= 96 else math.nan


# ---------------------------------------------------------------- Signale (i, Richtung, Stop)
def h1_trk(B: list[Bar], need_of: bool = True) -> list[tuple[int, int, float]]:
    S = []
    for i in range(300, len(B) - 1):
        b = B[i]
        if math.isnan(b["atr"]):
            continue
        up = b["d_up"] and b["h4_c"] > b["h4_ema50"]
        dn = b["d_dn"] and b["h4_c"] < b["h4_ema50"]
        if up and b["l"] <= b["ema200"] < b["c"] and all(B[k]["c"] > B[k]["ema200"] for k in range(i - 8, i)):
            if not need_of or (b["delta"] > 0 and b["br"] >= 0.55):
                S.append((i, 1, min(B[k]["l"] for k in range(i - 3, i + 1)) - 0.25 * b["atr"]))
        if dn and b["h"] >= b["ema200"] > b["c"] and all(B[k]["c"] < B[k]["ema200"] for k in range(i - 8, i)):
            if not need_of or (b["delta"] < 0 and b["br"] <= 0.45):
                S.append((i, -1, max(B[k]["h"] for k in range(i - 3, i + 1)) + 0.25 * b["atr"]))
    return S


def h2_npoc(B: list[Bar], D: dict[int, dict[str, float]], need_of: bool = True) -> list[tuple[int, int, float]]:
    days = sorted(D); idx = {d: k for k, d in enumerate(days)}
    S: list[tuple[int, int, float]] = []
    naked: list[tuple[float, int]] = []
    cur = None
    for i in range(len(B) - 1):
        b = B[i]; k = idx[b["day"]]
        if k != cur:
            if k > 0:
                naked.append((D[days[k - 1]]["poc"], k - 1))
            naked = [x for x in naked if x[1] >= k - 20]
            cur = k
        if math.isnan(b["atr"]) or i < 200:
            naked = [x for x in naked if not (b["l"] <= x[0] <= b["h"])]
            continue
        keep = []
        for p, kk in naked:
            if b["l"] <= p <= b["h"]:
                prev = B[i - 1]["c"]
                if prev < p and b["c"] < p and (not need_of or b["br"] <= 0.45):
                    S.append((i, -1, max(b["h"], p) + 0.5 * b["atr"]))
                elif prev > p and b["c"] > p and (not need_of or b["br"] >= 0.55):
                    S.append((i, 1, min(b["l"], p) - 0.5 * b["atr"]))
            else:
                keep.append((p, kk))
        naked = keep
    return S


def h3_fav(B: list[Bar], need_of: bool = True) -> list[tuple[int, int, float]]:
    S: list[tuple[int, int, float]] = []
    done: set[tuple[str, int]] = set()
    for i in range(200, len(B) - 4):
        b = B[i]
        if math.isnan(b["atr"]) or math.isnan(b["pd_h"]):
            continue
        pdh, pdl = b["pd_h"], b["pd_l"]
        if b["h"] > pdh and B[i - 1]["c"] <= pdh and ("H", b["day"]) not in done and (not need_of or b["br"] >= 0.55):
            for j in range(i + 1, min(i + 4, len(B) - 1)):
                if B[j]["day"] != b["day"]:
                    break
                if B[j]["c"] < pdh:
                    S.append((j, -1, max(B[k]["h"] for k in range(i, j + 1)) + 0.25 * B[j]["atr"]))
                    done.add(("H", b["day"])); break
        if b["l"] < pdl and B[i - 1]["c"] >= pdl and ("L", b["day"]) not in done and (not need_of or b["br"] <= 0.45):
            for j in range(i + 1, min(i + 4, len(B) - 1)):
                if B[j]["day"] != b["day"]:
                    break
                if B[j]["c"] > pdl:
                    S.append((j, 1, min(B[k]["l"] for k in range(i, j + 1)) - 0.25 * B[j]["atr"]))
                    done.add(("L", b["day"])); break
    return S


def h4_aar(B: list[Bar], D: dict[int, dict[str, float]], need_of: bool = True) -> list[tuple[int, int, float]]:
    days = sorted(D); idx = {d: k for k, d in enumerate(days)}
    last: dict[int, int] = {}
    agg: dict[int, list[float]] = {}
    for i, b in enumerate(B):
        k = b["t"] - b["t"] % H4_MS
        last[k] = i
        a = agg.setdefault(k, [0.0, 0.0]); a[0] = b["c"]; a[1] += b["delta"]
    S: list[tuple[int, int, float]] = []
    for k in sorted(last):
        i = last[k]; b = B[i]; di = idx[b["day"]]
        if i + 17 >= len(B) or math.isnan(b["atr"]) or di < 2:
            continue
        ceil_ = max(D[days[di - 1]]["h"], D[days[di - 2]]["h"]); floor_ = min(D[days[di - 1]]["l"], D[days[di - 2]]["l"])
        c4, de4 = agg[k]
        if c4 > ceil_ and (not need_of or de4 > 0):
            for j in range(i + 1, i + 17):
                if B[j]["l"] <= ceil_ * 1.001:
                    if B[j]["c"] > ceil_:
                        S.append((j, 1, B[j]["l"] - 0.25 * B[j]["atr"]))
                    break
        elif c4 < floor_ and (not need_of or de4 < 0):
            for j in range(i + 1, i + 17):
                if B[j]["h"] >= floor_ * 0.999:
                    if B[j]["c"] < floor_:
                        S.append((j, -1, B[j]["h"] + 0.25 * B[j]["atr"]))
                    break
    return S


# ---------------------------------------------------------------- Simulation und Kennzahlen
def simulate(B: list[Bar], sigs: list[tuple[int, int, float]], R: float, stufe: str,
             cost_mult: float = 1.0) -> list[dict[str, Any]]:
    """Einstieg Eröffnung der nächsten Kerze, ein Trade zugleich, Stop vor Ziel in derselben Kerze."""
    cfg = STUFEN[stufe]; out: list[dict[str, Any]] = []; busy = -1
    for i, dr, st in sorted(sigs):
        e = i + 1
        if e <= busy or e >= len(B):
            continue
        if cfg["min_stop"] and (B[i]["c"] - st) * dr < B[i]["c"] * cfg["min_stop"]:
            st = B[i]["c"] - dr * B[i]["c"] * cfg["min_stop"]
        ep = B[e]["o"]; risk = (ep - st) * dr
        if risk <= ep * 0.001:
            continue
        tg = ep + dr * R * risk
        res = None
        for j in range(e, min(e + cfg["max_bars"], len(B))):
            x = B[j]
            if (dr == 1 and x["l"] <= st) or (dr == -1 and x["h"] >= st):
                res = (j, st, "stop"); break
            if (dr == 1 and x["h"] >= tg) or (dr == -1 and x["l"] <= tg):
                res = (j, tg, "ziel"); break
        if res is None:
            j = min(e + cfg["max_bars"], len(B)) - 1; res = (j, B[j]["c"], "zeit")
        j, xp, why = res
        cost = ep * (FEE_RT + (STOP_EXTRA if why == "stop" else 0)) * cost_mult + ep * FUND_8H * ((j - e + 1) / cfg["b8"])
        gross = (xp - ep) * dr
        out.append({"t": B[e]["t"], "dir": dr, "ep": ep, "stop": st, "ziel": tg, "exit": xp, "grund": why,
                    "R_brutto": gross / risk, "R": (gross - cost) / risk, "stop_pct": risk / ep})
        busy = j
    return out


def year(t_ms: int) -> int:
    return datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).year


def stats(ts: list[dict[str, Any]], seed: int = 55, draws: int = 10_000) -> dict[str, Any]:
    if not ts:
        return {"n": 0}
    r = [t["R"] for t in ts]; n = len(r); m = sum(r) / n
    pos = sum(x for x in r if x > 0); neg = -sum(x for x in r if x < 0)
    eq = peak = dd = 0.0
    for x in r:
        eq += x; peak = max(peak, eq); dd = max(dd, peak - eq)
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) if n > 2 else math.nan
    # Wochen-Bootstrap: einseitige 5-%-Untergrenze des Mittels
    weeks: dict[int, list[float]] = defaultdict(list)
    for t in ts:
        weeks[t["t"] // (7 * DAY_MS)].append(t["R"])
    wl = list(weeks.values()); rng = random.Random(seed); means = []
    for _ in range(draws if n >= 10 else 0):
        pick = [wl[rng.randrange(len(wl))] for _ in wl]
        s = sum(sum(w) for w in pick); c = sum(len(w) for w in pick)
        means.append(s / c)
    means.sort()
    return {"n": n, "treffer": round(sum(1 for x in r if x > 0) / n, 3), "mittel_R": round(m, 3),
            "summe_R": round(sum(r), 1), "PF": round(pos / neg, 2) if neg else None, "max_DD_R": round(dd, 1),
            "t": round(m / (sd / math.sqrt(n)), 2) if n > 2 and sd > 0 else None,
            "brutto_R": round(sum(t["R_brutto"] for t in ts) / n, 3),
            "untergrenze_5pct": round(means[int(0.05 * len(means))], 3) if means else None}


def split(ts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"training_2020_2023": stats([t for t in ts if year(t["t"]) <= TRAIN_END_YEAR]),
            "validierung_2024": stats([t for t in ts if year(t["t"]) == VALID_YEAR])}


def run(klines: Path, stufe: str) -> dict[str, Any]:
    b15 = load_klines(klines)
    D = daily_profile(b15)
    B = b15 if stufe == "15m" else resample(b15, STUFEN[stufe]["ms"])
    add_context(B, D)
    fams = {"H1_TRK": lambda of: h1_trk(B, of), "H2_nPOC": lambda of: h2_npoc(B, D, of),
            "H3_FAV": lambda of: h3_fav(B, of), "H4_AAR": lambda of: h4_aar(B, D, of)}
    out: dict[str, Any] = {"stufe": stufe, "kerzen": len(B), "von": B[0]["t"], "bis": B[-1]["t"]}
    for name, f in fams.items():
        S = f(True); S0 = f(False)
        main = simulate(B, S, 2.0, stufe)
        out[name] = {"haupt_2R": split(main), "stress": split(simulate(B, S, 2.0, stufe, 2.0)),
                     "ziel_1_5R": split(simulate(B, S, 1.5, stufe)), "ziel_3R": split(simulate(B, S, 3.0, stufe)),
                     "ohne_orderflow": split(simulate(B, S0, 2.0, stufe)),
                     "long": split([t for t in main if t["dir"] == 1]),
                     "short": split([t for t in main if t["dir"] == -1]),
                     "jahre": {str(y): stats([t for t in main if year(t["t"]) == y], draws=0) for y in range(2020, 2025)}}
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="S55/S56 (nur lesen, Holdout 2025 gesperrt)")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("lauf")
    a.add_argument("--klines", type=Path, required=True)
    a.add_argument("--stufe", choices=sorted(STUFEN), default="15m")
    a.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    res = run(args.klines, args.stufe)
    args.out.write_text(json.dumps(res, indent=1, ensure_ascii=False))
    for k in ("H1_TRK", "H2_nPOC", "H3_FAV", "H4_AAR"):
        print(k, json.dumps(res[k]["haupt_2R"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
