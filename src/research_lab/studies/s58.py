"""S58: Fibonacci-Rücksetzer nach großen Schwüngen (Regeln: S58_FIBONACCI_PRAEREGISTRIERUNG.md).

Liest nur Binance-Monatsarchive (Kerzen, Funding), schreibt nur ``--out``. Ab 2025 wird keine Datei geöffnet;
2023-2024 öffnet nur ``check`` nach bestandenem Training.

    python -m src.research_lab.studies.s58 count --klines DIR --funding DIR --out count.json     # ergebnisblind
    python -m src.research_lab.studies.s58 train --klines DIR --funding DIR --out train.json
    python -m src.research_lab.studies.s58 check --klines DIR --funding DIR --train train.json --out check.json
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import random
import re
import zipfile
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
FRAMES = {"4h": 4 * 3_600_000, "1d": 24 * 3_600_000}
FIB = (0.618, 0.786)
OFFSET = 0.066  # Vergleichsmarken: Fib-Marke minus und plus dieser Abstand
TURN, LEG = 3.0, 6.0  # Wende bestätigt ab 3 ATR gegen das Extrem; Schwung mindestens 6 ATR groß
MAX_PULLBACK = 0.5  # bei Bestätigung höchstens so tief zurückgelaufen, alle Marken liegen noch vor dem Kurs
ATR_N = 14
SIDE, STOP_EXTRA = 0.0008, 0.0002  # Protokoll 4.4: 0,05 % Gebühr + 0,03 % Schlupf je Seite; Stop-Ausgang 0,05 % statt 0,03 %
TRAIN_END = int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
HOLDOUT = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
MIN_TRAIN, MIN_CHECK = 40, 20
BOOT, SEED = 10_000, 58


class Bar(NamedTuple):
    t: int
    o: float
    h: float
    l: float
    c: float


class Swing(NamedTuple):
    known: int  # ab hier (Kerzenschluss) ist der Schwung bekannt
    start: float
    end: float


class Trade(NamedTuple):
    entry_t: int
    exit_t: int
    gross: float  # R
    cost: float  # R, Gebühr und Schlupf
    funding: float  # R, positiv = bezahlt


def month_rows(folder: Path, end: int) -> Iterator[list[str]]:
    for p in sorted(folder.glob("*.zip")):
        m = re.search(r"(\d{4})-(\d{2})\.zip$", p.name)
        if not m or datetime(int(m[1]), int(m[2]), 1, tzinfo=timezone.utc).timestamp() * 1000 >= min(end, HOLDOUT):
            continue
        with zipfile.ZipFile(p) as z, z.open(z.namelist()[0]) as f:
            yield from (r for r in csv.reader(io.TextIOWrapper(f, "utf-8")) if r and r[0].isdigit())


def load_bars(folder: Path, end: int) -> list[Bar]:
    return [Bar(int(r[0]), *map(float, r[1:5])) for r in month_rows(folder, end)]


def load_funding(folder: Path, end: int) -> list[tuple[int, float]]:
    return [(round(int(r[0]) / 60_000) * 60_000, float(r[2])) for r in month_rows(folder, end)]


def check_data(hours: Sequence[Bar], funding: Sequence[tuple[int, float]]) -> int:
    """Zahl fehlender Stunden; bricht ab, wenn über 1 % der Stunden oder Funding-Zeitpunkte fehlen."""
    span = (hours[-1].t - hours[0].t) // 3_600_000 + 1
    due = {t for t in range(hours[0].t, hours[-1].t + 1, 3_600_000) if t % (8 * 3_600_000) == 0}
    gaps = span - len({b.t for b in hours})
    if gaps > 0.01 * span or len(due - {t for t, _ in funding}) > 0.01 * len(due):
        raise SystemExit("Kerzen oder Funding unvollständig")
    return gaps


def swings(bars: Sequence[Bar], step: int) -> list[Swing]:
    """Große Schwünge aus abgeschlossenen Kerzen; die Wende gilt erst mit dem Schluss der bestätigenden Kerze."""
    out: list[Swing] = []
    up: bool | None = None  # Richtung des laufenden Schwungs
    pivot: float | None = None  # sein Startpunkt, sofern bestätigt
    hi = back_hi = bars[0].h
    lo = back_lo = bars[0].l  # back_*: Gegenbewegung seit dem Extrem
    atr = bars[0].h - bars[0].l
    for i in range(1, len(bars)):
        b, prev = bars[i], bars[i - 1]
        ready = i > ATR_N
        new_hi, new_lo = b.h > hi, b.l < lo
        if up is not False:
            if new_hi:
                hi, back_lo = b.h, b.c
            else:
                back_lo = min(back_lo, b.l)
        if up is not True:
            if new_lo:
                lo, back_hi = b.l, b.c
            else:
                back_hi = max(back_hi, b.h)
        turn_down = up is not False and not new_hi and hi - back_lo >= TURN * atr
        turn_up = up is not True and not new_lo and back_hi - lo >= TURN * atr
        if ready and (turn_down != turn_up):
            start, end, back = (pivot, hi, back_lo) if turn_down else (pivot, lo, back_hi)
            if up is not None and start is not None:
                size = abs(end - start)
                if size >= LEG * atr and abs(end - back) < MAX_PULLBACK * size:
                    out.append(Swing(b.t + step, start, end))
            pivot, up = end, turn_up
            if turn_down:
                lo, back_hi = back_lo, b.c
            else:
                hi, back_lo = back_hi, b.c
        atr += (max(b.h, prev.c) - min(b.l, prev.c) - atr) / ATR_N  # erst nach der Entscheidung
    return out


def trade(s: Swing, ratio: float, hours: Sequence[Bar], times: Sequence[int], funding: Sequence[tuple[int, float]],
          stress: bool = False) -> Trade | str:
    """Limit an der Marke, Stop am Start des Schwungs, Ziel am Ende. ``missed`` = Ziel zuerst, ``open`` = am Datenende offen."""
    sign = 1 if s.end > s.start else -1
    entry = s.end - ratio * (s.end - s.start)
    risk = abs(entry - s.start)
    entry_t = None
    for b in hours[bisect_left(times, s.known):]:
        worst, best = (b.l, b.h) if sign > 0 else (b.h, b.l)
        hit_target = (best - s.end) * sign >= 0
        fresh = entry_t is None
        if fresh:
            if (worst - entry) * sign <= 0:
                entry_t = b.t
            elif hit_target:
                return "missed"
            else:
                continue
        assert entry_t is not None
        if (worst - s.start) * sign <= 0:  # Stop vor Ziel; Lücke zum Eröffnungskurs
            price = b.o if not fresh and (b.o - s.start) * sign < 0 else s.start
            stopped = True
        elif hit_target and not fresh:  # in der Einstiegskerze ist die Reihenfolge unbekannt
            price, stopped = s.end, False
        else:
            continue
        paid = [r * sign for t, r in funding[bisect_right(funding, (entry_t, 9.0)):bisect_right(funding, (b.t, 9.0))]]
        fund = sum(max(r, 0.0) for r in paid) if stress else sum(paid)
        rate = 2 * SIDE + (STOP_EXTRA if stopped else 0.0)
        return Trade(entry_t, b.t, (price - entry) * sign / risk, rate * (2 if stress else 1) * entry / risk, fund * entry / risk)
    return "open"


def p_value(rows: Sequence[tuple[int, float]]) -> float:
    """Einseitig: Anteil der Monats-Bootstrap-Mittel <= 0 (alle Coins eines Monats zusammen gezogen)."""
    months: dict[tuple[int, int], float] = defaultdict(float)
    for t, r in rows:
        d = datetime.fromtimestamp(t / 1000, tz=timezone.utc)
        months[d.year, d.month] += r
    blocks = list(months.values())
    rng = random.Random(SEED)
    return (sum(sum(rng.choices(blocks, k=len(blocks))) <= 0 for _ in range(BOOT)) + 1) / (BOOT + 1)


def mean(x: Sequence[float]) -> float | None:
    return sum(x) / len(x) if x else None


def evaluate(data: Mapping[str, Any], frame: str, fib: float, first: int, end: int) -> dict[str, Any]:
    trades, stress, diffs, skipped = [], [], [], 0
    for sym in data:
        hours, times, funding = data[sym]["1h"], data[sym]["times"], data[sym]["funding"]
        for s in data[sym][frame]:
            if not first <= s.known < end:
                continue
            got = [trade(s, r, hours, times, funding) for r in (fib, fib - OFFSET, fib + OFFSET)]
            if isinstance(got[0], Trade):
                trades.append((sym, got[0]))
                hard = trade(s, fib, hours, times, funding, stress=True)
                assert isinstance(hard, Trade)
                stress.append(hard.gross - hard.cost - hard.funding)
            if "open" in got:
                skipped += 1  # Abschnittsregel 3.2: Ausstieg muss im Abschnitt feststehen
                continue
            r = [g.gross if isinstance(g, Trade) else 0.0 for g in got]
            diffs.append((s.known, r[0] - (r[1] + r[2]) / 2))
    net = [(t.entry_t, t.gross - t.cost - t.funding) for _, t in trades]
    years = [datetime.fromtimestamp(t / 1000, tz=timezone.utc).year for t, _ in net]
    return {"n": len(net), "gross": mean([t.gross for _, t in trades]), "net": mean([r for _, r in net]),
            "stress": mean(stress), "hit": mean([float(t.gross > 0) for _, t in trades]), "p": p_value(net) if net else 1.0,
            "vs_other_marks": mean([d for _, d in diffs]), "p_vs_other_marks": p_value(diffs) if diffs else 1.0,
            "swings": len(diffs), "unfinished": skipped,
            "by_year": {y: [sum(k == y for k in years), mean([r for k, (_, r) in zip(years, net) if k == y])] for y in sorted(set(years))},
            "by_symbol": {q: [sum(s == q for s, _ in trades), mean([r for (s, _), (_, r) in zip(trades, net) if s == q])] for q in data}}


def judge_train(res: dict[str, dict[str, Any]]) -> None:
    for s in res.values():
        s["testable"] = s["n"] >= MIN_TRAIN  # sonst KEIN URTEIL, nicht "verworfen"
    alpha_ok = True
    for i, k in enumerate(sorted(res, key=lambda k: res[k]["p"] if res[k]["testable"] else 1.0)):
        s = res[k]
        alpha_ok = alpha_ok and s["testable"] and s["p"] <= 0.05 / (len(res) - i)  # Holm, m bleibt 4
        s["passed"] = bool(alpha_ok and s["testable"] and s["net"] > 0 and s["vs_other_marks"] > 0)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("count", "train", "check"))
    ap.add_argument("--klines", type=Path, required=True)
    ap.add_argument("--funding", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--train", type=Path)
    a = ap.parse_args(argv)
    keys = [(f, r) for f in FRAMES for r in FIB]
    if a.phase == "check":
        done = json.loads(a.train.read_text())["results"]
        keys = [(f, r) for f, r in keys if done[f"{f} {r}"]["passed"]]
        if not keys:
            raise SystemExit("Training nicht bestanden: 2023-2024 bleibt zu")
    first, end = (TRAIN_END, HOLDOUT) if a.phase == "check" else (0, TRAIN_END)
    data: dict[str, Any] = {}
    gaps: dict[str, int] = {}
    for sym in SYMBOLS:
        hours = load_bars(a.klines / sym / "1h", end)
        data[sym] = {"1h": hours, "times": [b.t for b in hours], "funding": load_funding(a.funding / sym, end)}
        gaps[sym] = check_data(hours, data[sym]["funding"])
        data[sym] |= {f: swings(load_bars(a.klines / sym / f, end), step) for f, step in FRAMES.items()}
    res = {f"{f} {r}": evaluate(data, f, r, first, end) for f, r in keys}
    if a.phase == "count":
        res = {k: {"n": s["n"], "swings": s["swings"] + s["unfinished"]} for k, s in res.items()}
    elif a.phase == "train":
        judge_train(res)
    else:
        for s in res.values():
            s["testable"] = s["n"] >= MIN_CHECK
            s["passed"] = bool(s["testable"] and s["net"] > 0 and s["vs_other_marks"] > 0)
    out: dict[str, Any] = {"study": "S58/1.0", "phase": a.phase, "missing_hours": gaps, "results": res}
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
