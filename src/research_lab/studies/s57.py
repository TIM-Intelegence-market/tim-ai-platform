"""S57: Kursbewegung rund um den Deribit-Verfall (Regeln: S57_OPTIONS_VERFALL_PRAEREGISTRIERUNG.md).

Liest nur Archivdaten der S40 (Deribit-Optionstrades, Binance-Perp-5m-Bars), schreibt nur ``--out``.
Ab 2025 wird keine Datei geöffnet; 2023-2024 öffnet nur ``check`` nach bestandenem Training.

    python -m src.research_lab.studies.s57 count --root S40-DATEN --out count.json       # ergebnisblind
    python -m src.research_lab.studies.s57 train --root S40-DATEN --out train.json
    python -m src.research_lab.studies.s57 check --root S40-DATEN --train train.json --out check.json
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import random
import re
import zipfile
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

START, TRAIN_END, HOLDOUT = date(2020, 1, 1), date(2023, 1, 1), date(2025, 1, 1)
MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
NAME = re.compile(r"BTC-(\d{1,2})([A-Z]{3})(\d{2})-(\d+)-[CP]$")
LOOKBACK_DAYS = 30  # Trades so vieler Tage vor dem Verfallstag bilden die Größe
ATM = 0.03  # Strike höchstens so weit vom Kurs um 07:00 UTC
LATENCY_MS = 2_000  # wie historisch.LATENCY_MS
QUANTILE, HISTORY, MIN_HISTORY = 0.90, 365, 180
COST, STRESS = 0.0016, 0.0032  # Protokoll 1.3: (0,05 % Gebühr + 0,03 % Schlupf) je Seite
MIN_TRAIN, MIN_CHECK = 40, 20
BOOT, SEED = 10_000, 57
MINUTE = 60_000
Totals = dict[tuple[date, int], float]  # (Verfallstag, Strike) -> gehandelte Kontrakte


def _ms(d: date, minutes: int = 0) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000) + minutes * MINUTE


def _days(first: date, end: date) -> list[date]:
    if end > HOLDOUT:
        raise ValueError("Holdout ab 2025 ist gesperrt")
    return [first + timedelta(days=i) for i in range((end - first).days)]


def parse_name(name: str) -> tuple[date, int] | None:
    m = NAME.match(name)
    return (date(2000 + int(m[3]), MONTHS[m[2]], int(m[1])), int(m[4])) if m else None


def day_totals(rows: Iterable[Mapping[str, Any]], d: date) -> tuple[Totals, Totals]:
    """Kontrakte des Tages je (Verfall, Strike): alle, und die bis 07:00 UTC bekannten."""
    cut = _ms(d, 7 * 60) - LATENCY_MS
    full: Totals = defaultdict(float)
    early: Totals = defaultdict(float)
    for r in rows:
        key = parse_name(r["instrument_name"])
        if key is None or key[0] < d or (key[0] - d).days > LOOKBACK_DAYS:
            continue
        full[key] += float(r["amount"])
        if int(r["timestamp"]) < cut:
            early[key] += float(r["amount"])
    return dict(full), dict(early)


def load_totals(root: Path, end: date) -> dict[date, tuple[Totals, Totals]]:
    out = {}
    for d in _days(START, end):
        p = root / "deribit" / f"{d}.jsonl.gz"
        if p.exists():
            with gzip.open(p, "rt") as f:
                out[d] = day_totals(map(json.loads, f), d)
    return out


def load_opens(root: Path, end: date) -> dict[int, float]:
    out: dict[int, float] = {}
    for d in _days(START, end):
        p = root / "bars" / "BTCUSDT" / f"{d}.csv.gz"
        if p.exists():
            with gzip.open(p, "rt") as f:
                out.update((int(r["open_ms"]), float(r["open"])) for r in csv.DictReader(f))
    return out


def load_funding(root: Path, end: date) -> dict[date, float]:
    """Funding-Rate der 08:00-Abrechnung je Tag."""
    out = {}
    for p in sorted((root / "funding" / "BTCUSDT").glob("*")):
        m = re.search(r"(\d{4})-(\d{2})\.zip$", p.name)
        if not m or date(int(m[1]), int(m[2]), 1) >= end:
            continue
        with zipfile.ZipFile(p) as z, z.open(z.namelist()[0]) as f:
            for r in csv.DictReader(io.TextIOWrapper(f, "utf-8")):
                t = datetime.fromtimestamp(int(r["calc_time"]) / 1000, tz=timezone.utc)
                if t.hour == 8:
                    out[t.date()] = float(r["last_funding_rate"])
    return out


def expiry_size(totals: Mapping[date, tuple[Totals, Totals]], d: date, price: float) -> float | None:
    """Am Geld gehandelte Kontrakte mit Verfall ``d``; None, wenn ein Tag des Fensters fehlt."""
    size = 0.0
    for back in range(LOOKBACK_DAYS + 1):
        day = totals.get(d - timedelta(days=back))
        if day is None:
            return None
        size += sum(v for (exp, strike), v in day[1 if back == 0 else 0].items()
                    if exp == d and abs(strike / price - 1) <= ATM)
    return size


def big_days(sizes: Sequence[tuple[date, float]]) -> dict[date, bool]:
    """Groß = über dem 90-%-Rang der höchstens 365 Tage davor (nur Vergangenheit)."""
    out = {}
    for i, (d, size) in enumerate(sizes):
        past = sorted(s for e, s in sizes[:i] if (d - e).days <= HISTORY)
        if len(past) >= MIN_HISTORY:
            out[d] = bisect_left(past, size) / len(past) >= QUANTILE
    return out


def cases(totals: Mapping[date, tuple[Totals, Totals]], opens: Mapping[int, float], funding: Mapping[date, float],
          end: date) -> list[dict[str, Any]]:
    sizes, prices = [], {}
    for d in _days(START, end):
        # 06:55-Eröffnung: letzter Kurs, der vor dem Einstieg um 07:00 sicher bekannt ist
        px = [opens.get(_ms(d, m)) for m in (6 * 60 + 55, 7 * 60, 7 * 60 + 55, 8 * 60, 9 * 60 + 30)]
        if None in px or d not in funding:
            continue
        size = expiry_size(totals, d, px[0])  # type: ignore[arg-type]
        if size is not None:
            sizes.append((d, size))
            prices[d] = px[1:]
    return [{"day": d, "big": big, "p7": prices[d][0], "p755": prices[d][1], "p8": prices[d][2],
             "p930": prices[d][3], "fund": funding[d]}
            for d, big in big_days(sizes).items()]


def trades(cs: Iterable[Mapping[str, Any]], hyp: str) -> list[tuple[date, bool, float]]:
    """(Tag, groß, Bruttoergebnis). H1 Short 07:00-08:00; H2 Long 08:00-09:30, wenn der Kurs bis 07:55 fiel.

    Funding um 08:00 wird nur als Kosten gebucht, nie als Gewinn."""
    if hyp == "H1":
        return [(c["day"], c["big"], 1 - c["p8"] / c["p7"] - max(0.0, -c["fund"])) for c in cs]
    return [(c["day"], c["big"], c["p930"] / c["p8"] - 1 - max(0.0, c["fund"])) for c in cs if c["p755"] < c["p7"]]


def p_value(ts: Sequence[tuple[date, float]]) -> float:
    """Einseitig: Anteil der Wochen-Bootstrap-Mittel <= 0."""
    weeks: dict[tuple[int, int], list[float]] = defaultdict(list)
    for d, r in ts:
        weeks[d.isocalendar()[:2]].append(r)
    blocks = [sum(v) for v in weeks.values()]  # nur das Vorzeichen des Mittels zählt
    rng = random.Random(SEED)
    return (sum(sum(rng.choices(blocks, k=len(blocks))) <= 0 for _ in range(BOOT)) + 1) / (BOOT + 1)


def summary(ts: Sequence[tuple[date, bool, float]]) -> dict[str, Any]:
    big = [(d, r) for d, b, r in ts if b]
    rest = [r for _, b, r in ts if not b]
    gross = [r for _, r in big]
    net = [(d, r - COST) for d, r in big]
    mean = lambda x: sum(x) / len(x) if x else None
    return {"n": len(big), "gross": mean(gross), "net": mean([r for _, r in net]),
            "stress": mean([r - STRESS for r in gross]), "hit_net": mean([float(r > 0) for _, r in net]),
            "worst": min(gross, default=None), "rest_n": len(rest), "rest_gross": mean(rest),
            "p": p_value(net) if big else 1.0,
            "by_year": {y: {"n": len(v), "gross": mean(v)} for y in sorted({d.year for d, _ in big})
                        for v in [[r for d, r in big if d.year == y]]}}


def judge_train(res: dict[str, dict[str, Any]]) -> None:
    alpha_ok = True
    for i, h in enumerate(sorted(res, key=lambda k: res[k]["p"])):
        s = res[h]
        alpha_ok = alpha_ok and s["p"] <= 0.05 / (len(res) - i)  # Holm
        s["testable"] = s["n"] >= MIN_TRAIN  # sonst KEIN URTEIL, nicht "verworfen"
        s["passed"] = bool(alpha_ok and s["n"] >= MIN_TRAIN and s["net"] > 0 and s["gross"] > (s["rest_gross"] or 0))


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("count", "train", "check"))
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--train", type=Path)
    a = ap.parse_args(argv)
    passed = []
    if a.phase == "check":
        done = json.loads(a.train.read_text())
        passed = [h for h, s in done["results"].items() if s["passed"]]
        if not passed:
            raise SystemExit("Training nicht bestanden: 2023-2024 bleibt zu")
    end = HOLDOUT if a.phase == "check" else TRAIN_END
    cs = cases(load_totals(a.root, end), load_opens(a.root, end), load_funding(a.root, end), end)
    out: dict[str, Any] = {"study": "S57/1.0", "phase": a.phase, "first": str(cs[0]["day"]), "last": str(cs[-1]["day"])}
    if a.phase == "count":
        out["days"] = len(cs)
        out["calendar_days"] = (end - cs[0]["day"]).days
        out["n"] = {h: sum(b for _, b, _ in trades(cs, h)) for h in ("H1", "H2")}
    elif a.phase == "train":
        out["results"] = {h: summary(trades(cs, h)) for h in ("H1", "H2")}
        judge_train(out["results"])
    else:
        out["results"] = {h: summary(trades([c for c in cs if c["day"] >= TRAIN_END], h)) for h in passed}
        for s in out["results"].values():
            s["testable"] = s["n"] >= MIN_CHECK
            s["passed"] = s["testable"] and s["net"] > 0
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
