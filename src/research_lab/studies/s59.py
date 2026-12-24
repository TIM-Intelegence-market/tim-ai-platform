"""S59: Schwankung verkaufen, wenn Optionen teuer sind (Regeln: S59_SCHWANKUNG_PREIS_PRAEREGISTRIERUNG.md).

Liest nur Archivdaten der S40 (Deribit-Optionstrades, Binance-Perp-5m-Bars), schreibt nur ``--out``.
Ab 2025 wird keine Datei geöffnet; 2023-2024 öffnet nur ``check`` nach bestandenem Training.

    python -m src.research_lab.studies.s59 count --root S40-DATEN --out count.json       # ergebnisblind
    python -m src.research_lab.studies.s59 train --root S40-DATEN --out train.json
    python -m src.research_lab.studies.s59 check --root S40-DATEN --train train.json --out check.json
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import random
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path
from statistics import NormalDist, fmean, median
from typing import Any

from src.research_lab.studies.s15 import Garch, Horizon, Period, forecasts
from src.research_lab.studies.s57 import (
    HOLDOUT,
    MINUTE,
    MONTHS,
    START,
    TRAIN_END,
    _days,
    _ms,
    load_opens,
)

ATM = 0.015  # Strike höchstens so weit vom Indexkurs des Trades
MIN_TRADES = 3  # Verkäufe zum Geldkurs zwischen 08:00 und 09:00 UTC
LATENCY_MS = 2_000
YEARS = 23 / 8760  # 09:00 bis Verfall 08:00 am Folgetag
FEE, FEE_CAP, DELIVERY = 0.0003, 0.125, 0.00015  # Deribit je Option, in BTC je Kontrakt
STRESS_IV = 2.0  # Stress: so viele Punkte weniger IV, dazu doppelte Gebühr
MIN_HISTORY, HISTORY = 90, 365  # Tage für den üblichen Preis
MIN_ALL, MIN_HIGH = 200, 100
BOOT, SEED = 10_000, 59
FOUR_H = Horizon("S59-4h", 240)
Row = dict[str, Any]


def sell_iv(rows: Iterable[Mapping[str, Any]], d: date) -> float | None:
    """Median der IV, zu der im Fenster sofort verkauft werden konnte (Verfall Folgetag, am Geld)."""
    ivs = [float(r["iv"]) for r in rows
           if r["direction"] == "sell" and _ms(d, 480) <= int(r["timestamp"]) < _ms(d, 540) - LATENCY_MS
           and not (r.get("block_trade_id") or r.get("combo_id") or r.get("combo_trade_id") or r.get("liquidation")) and float(r["iv"] or 0) > 0
           and abs(float(r["instrument_name"].split("-")[2]) / float(r["index_price"]) - 1) <= ATM]
    return median(ivs) if len(ivs) >= MIN_TRADES else None


def load_ivs(root: Path, end: date) -> dict[date, float]:
    names, out = {v: k for k, v in MONTHS.items()}, {}
    for d in _days(START, end):
        p, e = root / "deribit" / f"{d}.jsonl.gz", d + timedelta(days=1)
        tag = f"BTC-{e.day}{names[e.month]}{e:%y}-"
        if p.exists():
            with gzip.open(p, "rt") as f:
                iv = sell_iv((json.loads(line) for line in f if tag in line), d)
            if iv is not None:
                out[d] = iv
    return out


def price_at(opens: Mapping[int, float], t: int) -> float | None:
    """Kurs um ``t``; bei einer Kerzenlücke der letzte davor (höchstens 24 Stunden alt), nie ein späterer."""
    return next((opens[k] for k in range(t, t - 24 * 60 * MINUTE, -5 * MINUTE) if k in opens), None)


def day_ahead_vol(model: Garch, h: float) -> float:
    """Jahres-Schwankung in Prozent aus der 4h-Prognose, fortgeschrieben auf sechs Perioden."""
    total = 0.0
    for _ in range(6):
        total += h
        h = model.omega + model.persistence * h
    return math.sqrt(total * 365)


def day_forecasts(opens: Mapping[int, float], end: date) -> dict[date, tuple[float, float]]:
    """Je Tag um 08:00 UTC: (GARCH-Prognose, 14-Tage-Schwankung), nur aus Kerzen bis 08:00."""
    step, series = FOUR_H.period_ms, []
    for t in range(_ms(START), _ms(end), step):
        # Die am Entscheidungszeitpunkt laufende Periode geht nicht in ihre eigene Prognose ein; rv wird nicht gebraucht
        a, b = price_at(opens, t), price_at(opens, t + step)
        if a and b:
            series.append(Period(t, 100 * math.log(b / a), 0.0))
    refits: list[tuple[int, Garch]] = []
    rows = forecasts(series, FOUR_H, _ms(START), _ms(end), refits)
    starts, out = [t for t, _ in refits], {}
    by_start = {f.start: f for f in rows}
    for d in _days(START, end):
        f = by_start.get(_ms(d, 480))
        if f:
            model = refits[bisect_right(starts, f.start) - 1][1]
            out[d] = (day_ahead_vol(model, f.garch), math.sqrt(f.rolling * 6 * 365))
    return out


def straddle(iv: float, move: float, stress: bool = False) -> tuple[float, float]:
    """(brutto, netto) in BTC je verkauftem Call und Put am Geld; ``move`` = Verfallskurs / Einstieg - 1."""
    leg = 2 * NormalDist().cdf((iv - STRESS_IV * stress) / 100 * math.sqrt(YEARS) / 2) - 1
    pay = abs(move) / (1 + move)
    fees = 2 * min(FEE, FEE_CAP * leg) + min(DELIVERY, FEE_CAP * pay)
    return 2 * leg - pay, 2 * leg - pay - fees * (1 + stress)


def expensive(ratios: Sequence[tuple[date, float]]) -> dict[date, bool]:
    """Teuer = Preis/Prognose über dem Median der höchstens 365 Tage davor (nur Vergangenheit)."""
    out = {}
    for i, (d, q) in enumerate(ratios):
        past = [r for e, r in ratios[:i] if (d - e).days <= HISTORY]
        if len(past) >= MIN_HISTORY:
            out[d] = q > median(past)
    return out


def cases(ivs: Mapping[date, float], opens: Mapping[int, float], end: date) -> list[Row]:
    fc, out = day_forecasts(opens, end), []
    flags = [expensive([(d, ivs[d] / fc[d][k]) for d in sorted(ivs) if d in fc]) for k in (0, 1)]
    for d in sorted(ivs):
        entry = price_at(opens, _ms(d, 540))
        settle = [price_at(opens, _ms(d + timedelta(days=1), m)) for m in range(450, 480, 5)]  # Mittel 07:30-08:00
        known = [x for x in settle if x is not None]
        if d + timedelta(days=1) >= end or entry is None or not known:  # Verfall erst im nächsten Abschnitt
            continue
        move = fmean(known) / entry - 1
        gross, net = straddle(ivs[d], move)
        out.append({"day": d, "iv": ivs[d], "vol": fc[d][0] if d in fc else None, "high": flags[0].get(d),
                    "high_simple": flags[1].get(d), "move": move, "gross": gross, "net": net,
                    "stress": straddle(ivs[d], move, True)[1]})
    return out


def p_value(rows: Sequence[Row], stat: Callable[[list[Row]], float]) -> float:
    """Einseitig: Anteil der Wochen-Bootstrap-Stichproben mit Kennzahl <= 0."""
    weeks: dict[tuple[int, int], list[Row]] = defaultdict(list)
    for r in rows:
        weeks[r["day"].isocalendar()[:2]].append(r)
    blocks, rng = list(weeks.values()), random.Random(SEED)
    return (sum(stat([r for b in rng.choices(blocks, k=len(blocks)) for r in b]) <= 0 for _ in range(BOOT)) + 1) / (BOOT + 1)


def mean_of(rows: Sequence[Row], key: str = "net") -> float:
    return fmean(r[key] for r in rows) if rows else 0.0


def spread(rows: Sequence[Row], flag: str = "high") -> float:
    return mean_of([r for r in rows if r[flag]]) - mean_of([r for r in rows if not r[flag]])


def summary(rows: Sequence[Row]) -> Row:
    net = [r["net"] for r in rows]
    total = peak = drop = 0.0
    for x in net:
        total += x
        peak = max(peak, total)
        drop = max(drop, peak - total)
    return {"n": len(rows), **{k: mean_of(rows, k) for k in ("gross", "net", "stress")},
            "hit_net": fmean(float(x > 0) for x in net), "worst_day": min(net), "sum_net": total, "max_drawdown": drop,
            "by_year": {y: {"n": len(v), "net": mean_of(v)} for y in sorted({r["day"].year for r in rows})
                        for v in [[r for r in rows if r["day"].year == y]]}}


def results(cs: Sequence[Row]) -> dict[str, Row]:
    """H1: jeden Tag verkaufen. H2: nur an teuren Tagen; muss im Plus und besser als an den übrigen Tagen sein."""
    rated = [r for r in cs if r["high"] is not None]
    high, rest = [r for r in rated if r["high"]], [r for r in rated if not r["high"]]
    h1 = {**summary(cs), "p": p_value(cs, mean_of), "min_n": MIN_ALL}
    h2 = {**summary(high), "rest": summary(rest), "spread": spread(rated), "p_net": p_value(high, mean_of),
          "p_spread": p_value(rated, spread), "min_n": MIN_HIGH}
    h2["p"] = max(h2["p_net"], h2["p_spread"])
    return {"H1": h1, "H2": h2}


def judge(res: Mapping[str, Row]) -> None:
    ok = True
    for i, h in enumerate(sorted(res, key=lambda k: res[k]["p"])):
        s = res[h]
        ok = ok and s["p"] <= 0.05 / (len(res) - i)  # Holm
        s["testable"] = s["n"] >= s["min_n"]
        s["passed"] = bool(ok and s["testable"] and s["net"] > 0 and s["stress"] > 0 and all(y["net"] > 0 for y in s["by_year"].values()))


def describe(cs: Sequence[Row]) -> Row:
    """Beschreibend, kein Test: sagt die Prognose Stärke oder Richtung voraus? Und: einfache Schwankung statt GARCH."""
    rows = [r for r in cs if r["vol"] is not None]
    cut = median(r["vol"] for r in rows)
    part = {n: [r["move"] for r in rows if (r["vol"] > cut) == b] for n, b in (("vol_high", True), ("vol_low", False))}
    simple = [r for r in cs if r["high_simple"] is not None]
    return {**{n: {"n": len(v), "abs_move": fmean(map(abs, v)), "mean_move": fmean(v), "up_share": fmean(float(x > 0) for x in v)}
               for n, v in part.items()},
            "simple_high": mean_of([r for r in simple if r["high_simple"]]), "simple_spread": spread(simple, "high_simple"),
            "iv_mean": mean_of(rows, "iv"), "forecast_mean": mean_of(rows, "vol")}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("count", "train", "check"))
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--train", type=Path)
    a = ap.parse_args(argv)
    passed = []
    if a.phase == "check":
        passed = [h for h, s in json.loads(a.train.read_text())["results"].items() if s["passed"]]
        if not passed:
            raise SystemExit("Training nicht bestanden: 2023-2024 bleibt zu")
    end = HOLDOUT if a.phase == "check" else TRAIN_END
    opens = load_opens(a.root, end)
    cs = cases(load_ivs(a.root, end), opens, end)
    out: Row = {"study": "S59/1.0", "phase": a.phase, "first": str(cs[0]["day"]), "last": str(cs[-1]["day"])}
    if a.phase == "count":
        out["calendar_days"] = (end - START).days
        out["n"] = {"H1": len(cs), "H2_high": sum(r["high"] is True for r in cs), "H2_rest": sum(r["high"] is False for r in cs)}
        out["days_per_month"] = {m: sum(f"{r['day']:%Y-%m}" == m for r in cs) for m in sorted({f"{r['day']:%Y-%m}" for r in cs})}
        out["no_file"] = [str(d) for d in _days(START, end) if not (a.root / "deribit" / f"{d}.jsonl.gz").exists()]
        out["bars_missing"] = sum(_ms(d, m) not in opens for d in _days(START, end) for m in range(0, 1440, 5))
        out["by_year"] = {y: sum(r["day"].year == y for r in cs) for y in sorted({r["day"].year for r in cs})}
    else:
        if a.phase == "check":
            cs = [r for r in cs if r["day"] >= TRAIN_END]
        res = results(cs)
        out["results"] = {h: s for h, s in res.items() if a.phase == "train" or h in passed}
        judge(out["results"])
        out["describe"] = describe(cs)
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
