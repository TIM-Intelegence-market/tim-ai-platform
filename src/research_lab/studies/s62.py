"""S62: Sagt das Gamma-Vorzeichen, ob BTC ruhig oder wild wird? (Regeln: S62_GAMMA_RUHIG_WILD_PRAEREGISTRIERUNG_ENTWURF.md)

Reine Beobachtung: liest TIMs Aufzeichnungen, schreibt nur ``--out``. Kein Signal, kein Trade. **Noch nicht eingefroren:** solange
``START``, ``CRITICAL`` oder ``CODE`` leer sind, verweigert ``result`` die Arbeit. ``count`` öffnet keine Kursdaten.

    python -m src.research_lab.studies.s62 count  --gamma gamma_levels.jsonl --out count.json                  # nur Vorzeichen
    python -m src.research_lab.studies.s62 power  --count count.json --start 2027-01-25 --out power.json       # nur erfundene Daten
    python -m src.research_lab.studies.s62 result --gamma gamma_levels.jsonl --dvol BTCOPTDVOL --klines 5m/*.zip --out result.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np

from src.research_lab import vol_4h
from src.research_lab.bitunix.recorder import read_segment
from src.research_lab.data.parse import parse_klines, read_single_csv

MIN = 60_000
BAR, SLOT, DAY = 5 * MIN, 240 * MIN, 1440 * MIN
WEEK = 7 * DAY
MONDAY = 4 * DAY                 # der 05.01.1970 war ein Montag
V2_START = datetime(2026, 12, 24, 0, 56, tzinfo=timezone.utc)
HISTORY = datetime(2026, 12, 8, tzinfo=timezone.utc)  # ab hier läuft die Prognose an
DEADLINE = datetime(2027, 6, 30, tzinfo=timezone.utc)
# Diese drei Werte werden erst mit Version 1.0 gesetzt (Uzis Wort). Leer heißt: es zählt nichts.
START: datetime | None = None    # ein Montag, 00:00 UTC, nach dem Einfrieren
CRITICAL: float | None = None    # Grenze für t aus ``power`` mit den echten Phasenlängen
CODE: dict[str, str] | None = None  # Prüfsummen der Dateien in SOURCES
SOURCES = ("src/options_gamma/gex.py", "src/options_gamma/greeks.py", "src/options_gamma/levels.py", "src/options_gamma/snapshot.py",
           "src/dashboard/gamma_data.py", "src/research_lab/vol_4h.py")
SCHEMA = "tim_gamma_levels/2"

GAMMA_STALE, DVOL_STALE = 15 * MIN, 120 * MIN
WARMUP = 180                     # so viele 4-Stunden-Perioden braucht die Prognose vorher
EFFECT, LEVEL = 0.20, 0.05 / 8   # einer von acht Tests der Familie S33
SPREAD = 0.7                     # angenommene Streuung der ln-Varianz eines Falls um ihr träges Niveau
COUNTED, ROUNDS = 126, 1000      # Zähllauf mindestens drei Wochen, mindestens so viele erfundene Datensätze je Welt
MIN_POWER = 0.60                 # so oft muss ein Unterschied von 0,4 gefunden werden, sonst wird S62 nicht begonnen
BOOT, SEED = 10_000, 62
MIN_CRITICAL = NormalDist().inv_cdf(1 - LEVEL)
WEEKS, MIXED_WEEKS, MIXED_CASES = 20, 8, 5
CASES, PHASES, PHASE_CASES, MAX_UNKNOWN = 100, 6, 6, 0.20
SIGNS = {"POSITIVE_GAMMA": 0, "NEGATIVE_GAMMA": 1}
Row = dict[str, Any]
Periods = Mapping[int, tuple[float, float]]  # Start -> (Rendite in %, gemessene Varianz in %²)


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


# --- Einlesen -------------------------------------------------------------------------------------------------------------


def load_signs(path: Path) -> list[tuple[int, int | None]]:
    """(Zeit, Vorzeichen) je V2-Zeile: 1 negativ, 0 positiv, None unbekannt."""
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                r = json.loads(line)
                if r["schema"] == SCHEMA and r["symbol"] == "BTCUSDT":
                    out.append((_ms(datetime.fromisoformat(r["as_of"])), SIGNS.get(r["regime"])))
            except (ValueError, KeyError, TypeError):
                continue
    return sorted(out, key=lambda x: x[0])


def load_dvol(folder: Path) -> list[tuple[int, float]]:
    """(Empfangszeit, letzter DVOL-Wert); jede Antwort zählt ab dem Moment, in dem TIM sie hatte. Alte Kerzen zählen nicht."""
    out = []
    for path in sorted(folder.glob("*.jsonl.gz")):
        for r in read_segment(path)[0]:
            try:
                candle = max(r["result"]["data"])
                value = float(candle[4])
                if r["kind"] == "dvol" and r["recv_ms"] - candle[0] <= DVOL_STALE and value > 0 and math.isfinite(value):
                    out.append((int(r["recv_ms"]), value))
            except (ValueError, KeyError, TypeError, IndexError):
                continue
    return sorted(out)


def load_bars(paths: Iterable[Path]) -> dict[int, tuple[float, float]]:
    """5-Minuten-Kerzen aus Binance-Archiven: Start -> (Eröffnung, Schluss), nur ab HISTORY."""
    first = _ms(HISTORY)
    return {k.open_time: (k.open, k.close) for p in paths for k in parse_klines(read_single_csv(p.read_bytes())) if k.open_time >= first}


def periods(bars: Mapping[int, tuple[float, float]]) -> dict[int, tuple[float, float]]:
    """Vollständige 4-Stunden-Perioden. Erste Rendite Schluss gegen Eröffnung, danach Schluss gegen Schluss."""
    out = {}
    for t in {b // SLOT * SLOT for b in bars}:
        rows = [bars.get(t + i * BAR) for i in range(SLOT // BAR)]
        if any(r is None for r in rows):
            continue
        prices = [rows[0][0], *(r[1] for r in rows if r)]  # type: ignore[index]
        steps = [100 * math.log(b / a) for a, b in pairwise(prices)]
        out[t] = (sum(steps), sum(s * s for s in steps))
    return out


# --- Fälle ----------------------------------------------------------------------------------------------------------------


def _last(times: Sequence[int], t: int, stale: int) -> int | None:
    """Letzter Eintrag VOR t, höchstens ``stale`` alt."""
    i = bisect_right(times, t - 1) - 1
    return i if i >= 0 and t - times[i] <= stale else None


def sign_grid(signs: Sequence[tuple[int, int | None]], start: int, end: int) -> list[tuple[int, int | None, bool]]:
    """Je Startzeit (Zeit, Vorzeichen, gab es eine frische Zeile?)."""
    times = [t for t, _ in signs]
    out = []
    for t in range(-(-start // SLOT) * SLOT, end, SLOT):
        i = _last(times, t, GAMMA_STALE)
        out.append((t, None if i is None else signs[i][1], i is not None))
    return out


def forecasts(p: Periods) -> dict[int, float]:
    """S15-Prognose h je Periodenstart, nur aus früheren Perioden. Eine fehlende Periode geht mit ihrem Erwartungswert ein;
    ``features`` lässt Fälle mit einer Lücke in den sieben Tagen davor ohnehin aus."""
    omega, alpha, beta = vol_4h.PARAMS["BTCUSDT"]
    if not p:
        return {}
    first = min(p)
    seed = [p[t][0] ** 2 for t in sorted(p)[:vol_4h.WARMUP]]
    h, out = sum(seed) / len(seed), {}
    for t in range(first, max(p) + 2 * SLOT, SLOT):
        if (t - first) // SLOT >= WARMUP:
            out[t] = h
        h = omega + (alpha * p[t][0] ** 2 + beta * h if t in p else (alpha + beta) * h)
    return out


def features(t: int, p: Periods, h: Mapping[int, float], dvol: float) -> tuple[float, list[float]] | None:
    """Zielgröße und Kontrollen eines Falls oder None, wenn etwas fehlt."""
    past = [p.get(t - k * SLOT) for k in range(1, 43)]  # sieben Tage, jüngste zuerst
    now = p.get(t)
    if now is None or t not in h or any(x is None for x in past):
        return None
    rv = [sum(x[1] for x in past[:k] if x) for k in (1, 6, 42)]
    if min(now[1], *rv, h[t], dvol) <= 0:
        return None
    moves = [sum(x[0] for x in past[:k] if x) for k in (6, 18)]
    hour = t % DAY // SLOT
    weekend = (t - MONDAY) % WEEK >= 5 * DAY
    return math.log(now[1] / h[t]), [1.0, math.log(h[t]), math.log(dvol), *(math.log(x) for x in rv),
                                     *(f(m) for m in moves for f in (lambda x: max(x, 0.0), lambda x: max(-x, 0.0))),
                                     *(float(hour == k) for k in range(1, 6)), float(weekend)]


def cases(grid: Sequence[tuple[int, int | None, bool]], p: Periods, dvol: Sequence[tuple[int, float]]) -> list[Row]:
    """Alle Startzeiten mit vollständigen Eingangsgrößen; das Vorzeichen darf hier noch fehlen (die Verschiebung braucht den Platz)."""
    times, h, out = [t for t, _ in dvol], forecasts(p), []
    for t, sign, _ in grid:
        i = _last(times, t, DVOL_STALE)
        if i is not None and (f := features(t, p, h, dvol[i][1])) is not None:
            out.append({"t": t, "sign": sign, "y": f[0], "x": f[1]})
    return out


# --- Messung --------------------------------------------------------------------------------------------------------------


def _design(rows: Sequence[Row], signs: Sequence[int | None]) -> tuple[Any, Any, Any]:
    use = [(r, s) for r, s in zip(rows, signs) if s is not None]
    return (np.array([[float(s), *r["x"]] for r, s in use]), np.array([r["y"] for r, _ in use]),
            np.array([(r["t"] - MONDAY) // WEEK for r, _ in use]))


def _scaled(x: Any) -> Any:
    size = np.abs(x).max(axis=0)
    size[0] = 1.0
    return x / np.where(size > 0, size, 1.0)


def coefficient(rows: Sequence[Row], signs: Sequence[int | None]) -> float | None:
    """Unterschied negativ minus positiv in ln-Varianz, bereinigt um die Kontrollen."""
    x, y, _ = _design(rows, signs)
    if len(y) <= 20 or not 0 < x[:, 0].sum() < len(y):
        return None
    return float(np.linalg.lstsq(_scaled(x), y, rcond=None)[0][0])


def bootstrap_sd(rows: Sequence[Row], draws: int = BOOT) -> float:
    """Streuung des Unterschieds beim Ziehen ganzer Wochen; Ziehungen ohne eines der Vorzeichen zählen als null."""
    x, y, week = _design(rows, [r["sign"] for r in rows])
    x = _scaled(x)
    blocks = [np.flatnonzero(week == w) for w in np.unique(week)]
    xx = np.stack([x[b].T @ x[b] for b in blocks])
    xy = np.stack([x[b].T @ y[b] for b in blocks])
    n = np.array([[x[b, 0].sum(), len(b)] for b in blocks])
    pick = np.random.default_rng(SEED).multinomial(len(blocks), np.full(len(blocks), 1 / len(blocks)), draws).astype(float)
    count = pick @ n
    ok = (count[:, 0] > 0) & (count[:, 0] < count[:, 1])
    out = np.zeros(draws)
    k = x.shape[1]
    inverse = np.linalg.pinv((pick[ok] @ xx.reshape(len(blocks), -1)).reshape(-1, k, k), rcond=1e-10, hermitian=True)
    out[ok] = np.einsum("ij,ij->i", inverse[:, 0, :], pick[ok] @ xy)
    return float(out.std())


def shifted(rows: Sequence[Row], grid: Sequence[tuple[int, int | None, bool]]) -> list[float]:
    """Derselbe Unterschied, wenn die Vorzeichen-Reihe im Kreis um ganze Wochen verschoben wird."""
    signs = [s for _, s, _ in grid]
    place = {t: i for i, (t, _, _) in enumerate(grid)}
    step = WEEK // SLOT
    moved = (coefficient(rows, [signs[(place[r["t"]] - k) % len(signs)] for r in rows]) for k in range(step, len(signs), step))
    return [m for m in moved if m is not None]


def runs(grid: Iterable[tuple[int, int | None, bool]]) -> list[tuple[int, int, int]]:
    """Phasen als (Vorzeichen, bekannte Fälle, Dauer in Startzeiten). Eine Lücke
    trennt eine Phase nicht: Ausfälle dürfen die Zahl der Phasen nicht erhöhen."""
    out: list[tuple[int, int, int]] = []
    first = 0
    for t, s, _ in grid:
        if s is None:
            continue
        if out and out[-1][0] == s:
            out[-1] = (s, out[-1][1] + 1, (t - first) // SLOT + 1)
        else:
            out.append((s, 1, 1))
            first = t
    return out


def shortfalls(grid: Sequence[tuple[int, int | None, bool]], rows: Sequence[Row]) -> list[str]:
    """Welche Mindestzahlen fehlen. ``rows`` sind die Fälle mit allen Eingangsgrößen."""
    known = [r for r in rows if r["sign"] is not None]
    per_week: dict[int, Counter[int]] = defaultdict(Counter)
    for r in known:
        per_week[(r["t"] - MONDAY) // WEEK][r["sign"]] += 1
    total = Counter(r["sign"] for r in known)
    long = [s for s, n, _ in runs((r["t"], r["sign"], True) for r in rows) if n >= PHASE_CASES]
    turns = Counter(s for s, before in zip(long, [None, *long]) if s != before)  # kurze Gegenphasen teilen eine lange nicht
    checks = {
        f"unter {WEEKS} volle Wochen": len(grid) * SLOT < WEEKS * WEEK,
        f"unter {MIXED_WEEKS} Wochen mit beiden Vorzeichen": sum(min(c[0], c[1]) >= MIXED_CASES for c in per_week.values()) < MIXED_WEEKS,
        f"unter {CASES} Fälle je Vorzeichen": min(total[0], total[1]) < CASES,
        f"unter {PHASES} Phasen je Vorzeichen": min(turns[0], turns[1]) < PHASES,
        f"über {MAX_UNKNOWN:.0%} unbekannt oder fehlend": not grid or 1 - len(known) / len(grid) > MAX_UNKNOWN,
    }
    return [name for name, missing in checks.items() if missing]


def measure(rows: Sequence[Row], grid: Sequence[tuple[int, int | None, bool]], draws: int = BOOT) -> Row:
    diff = coefficient(rows, [r["sign"] for r in rows])
    if diff is None:
        return {"diff": None, "sd": None, "t": None, "shifted": []}
    sd = bootstrap_sd(rows, draws)
    return {"diff": diff, "sd": sd, "t": diff / sd if sd > 0 else None, "shifted": shifted(rows, grid)}


def verdict(m: Row, missing: Sequence[str], critical: float) -> str:
    if missing or m["t"] is None or not m["shifted"]:
        return "KEIN_URTEIL"
    return "BELEGT" if m["diff"] >= EFFECT and m["t"] >= critical and m["diff"] > max(m["shifted"]) else "NICHT_BELEGT"


# --- Abläufe --------------------------------------------------------------------------------------------------------------


def full_weeks(start: int, end: int) -> tuple[int, int]:
    """Erster und letzter Montag 00:00 UTC innerhalb [start, end]."""
    return MONDAY - (MONDAY - start) // WEEK * WEEK, MONDAY + (end - MONDAY) // WEEK * WEEK


def code_sums() -> dict[str, str]:
    root = Path(__file__).resolve().parents[3]
    return {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in SOURCES}


def count(signs: Sequence[tuple[int, int | None]], start: int, end: int) -> Row:
    """Nur Vorzeichen: Anteile, Phasen, Ausfälle je Startzeit und Woche. Keine Kurse."""
    grid = sign_grid(signs, start, end)

    def tally(part: Sequence[tuple[int, int | None, bool]]) -> Row:
        return {"negativ": sum(s == 1 for _, s, _ in part), "positiv": sum(s == 0 for _, s, _ in part),
                "unbekannt": sum(s is None and row for _, s, row in part), "fehlt": sum(not row for _, _, row in part)}

    weeks = sorted({(t - MONDAY) // WEEK for t, _, _ in grid})
    found = runs(grid)
    return {"from": start, "slots": len(grid), "all": tally(grid),
            "phases": {name: [n for sign, _, n in found if sign == s] for s, name in enumerate(("positiv", "negativ"))},
            "by_hour": {f"{k * 4:02d}": tally([g for g in grid if g[0] % DAY // SLOT == k]) for k in range(6)},
            "by_week": {datetime.fromtimestamp((MONDAY + w * WEEK) / 1000, timezone.utc).date().isoformat():
                        tally([g for g in grid if (g[0] - MONDAY) // WEEK == w]) for w in weeks},
            "code": code_sums()}


def invented(rng: Any, lengths: Mapping[str, Sequence[int]], follow: bool, effect: float, weeks: int, memory: float = 10,
             gone: float = 0.0) -> tuple[list[Row], list[tuple[int, int | None, bool]]]:
    """Ein erfundener Datensatz: träge Schwankung mit ``memory`` Tagen Gedächtnis, wilder nach Rückgängen, Vorzeichen in Phasen der
    gegebenen Längen. DVOL sieht die träge Schwankung nur grob und verspätet.

    ``follow``: Eine Phase endet erst, wenn auch die 72-Stunden-Rendite zum anderen Vorzeichen passt; sonst hat das Vorzeichen mit dem
    Kurs nichts zu tun. ``gone``: Anteil der Tage ohne Vorzeichen."""
    before = WARMUP + 60
    n = before + weeks * WEEK // SLOT
    first = MONDAY + 2900 * WEEK - before * SLOT
    share = sum(lengths["negativ"]) / (sum(lengths["negativ"]) + sum(lengths["positiv"]))
    slow = math.exp(-1 / (6 * memory))
    level, s, left = float(rng.normal(0, 0.35)), int(rng.random() < share), 0
    shock, turn = rng.standard_t(5, n) / math.sqrt(5 / 3), rng.normal(size=(n, 2))
    ret, rv, state, signs = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n, dtype=int)
    left = int(rng.choice(lengths["negativ" if s else "positiv"]))
    for i in range(n):
        if left <= 0 and not (follow and (ret[max(0, i - 18):i].sum() < 0) == bool(s)):
            s = 1 - s
            left = int(rng.choice(lengths["negativ" if s else "positiv"]))
        left -= 1
        signs[i] = s
        fall = max(-turn[i - 1, 1], 0.0) - 1 / math.sqrt(2 * math.pi) if i else 0.0  # im Mittel null: das Niveau driftet nicht
        level = slow * level + math.sqrt(1 - slow * slow) * 0.35 * turn[i, 0] + 0.05 * fall
        state[i] = level
        rv[i] = math.exp(2 * level + SPREAD * min(shock[i], 6.0) + effect * s * (i >= before))
        ret[i] = math.sqrt(rv[i]) * turn[i, 1]
    p = {first + i * SLOT: (float(ret[i]), float(rv[i])) for i in range(n)}
    seen = np.convolve(state, np.ones(30) / 30)[:n] + 0.1 * rng.normal(size=n)
    dvol = [(first + (i + 1) * SLOT - MIN, 50 * math.exp(seen[i])) for i in range(n)]
    lost = np.repeat(rng.random(weeks * 7) < gone, 6)
    grid: list[tuple[int, int | None, bool]] = [(first + i * SLOT, None if lost[i - before] else int(signs[i]), True) for i in range(before, n)]
    return cases(grid, p, dvol), grid


def power(lengths: Mapping[str, Sequence[int]], gone: float, weeks: int, rounds: int, draws: int = 400) -> Row:
    """Grenze für t und Trennschärfe, nur mit erfundenen Daten.

    Die Grenze ist die strengste aus zwölf Welten ohne Zusammenhang: Vorzeichen frei oder dem Kurs folgend, Schwankung mit einem Gedächtnis
    von 2, 10 oder 40 Tagen, Phasen so lang wie gezählt oder doppelt so lang (der Zähllauf schneidet Phasen ab). Nie unter dem Wert der
    Normalverteilung. Die Trennschärfe gilt für die gezählten Längen, entscheidend ist die schwächste Welt."""
    if not lengths["positiv"] or not lengths["negativ"]:
        raise SystemExit("Nur ein Vorzeichen gesehen: kein Vergleich möglich, S62 nicht beginnen")
    rng = np.random.default_rng(SEED)
    double = {name: [2 * n for n in v] for name, v in lengths.items()}
    worlds = {f"{name}_{memory}_x{k}": (used, follow, memory) for k, used in ((1, lengths), (2, double))
              for name, follow in (("frei", False), ("kurs", True)) for memory in (2, 10, 40)}

    def sample(name: str, effect: float, times: int) -> list[tuple[Row, list[str]]]:
        used, follow, memory = worlds[name]
        made = (invented(rng, used, follow, effect, weeks, memory, gone) for _ in range(times))
        return [(measure(rows, grid, draws), shortfalls(grid, rows)) for rows, grid in made]

    def share(sampled: Sequence[tuple[Row, list[str]]], wanted: str) -> float:
        return sum(verdict(m, miss, critical) == wanted for m, miss in sampled) / len(sampled)

    null = {name: sample(name, 0.0, rounds) for name in worlds}
    limits = {name: float(np.quantile([m["t"] if m["t"] is not None else 0.0 for m, _ in s], 1 - LEVEL)) for name, s in null.items()}
    critical = max(MIN_CRITICAL, *limits.values())
    found = {str(e): {name: share(sample(name, e, -(-rounds // 4)), "BELEGT") for name in worlds if name.endswith("x1")} for e in (0.2, 0.3, 0.4)}
    return {"weeks": weeks, "rounds": rounds, "gone": gone, "limits": limits, "critical": critical,
            "false_alarm": {name: share(s, "BELEGT") for name, s in null.items()},
            "no_verdict": {name: share(s, "KEIN_URTEIL") for name, s in null.items()},
            "found": found, "begin": min(found["0.4"].values()) >= MIN_POWER}


def evaluate(signs: Sequence[tuple[int, int | None]], dvol: Sequence[tuple[int, float]], p: Periods, start: int, critical: float) -> Row:
    first, last = full_weeks(start, _ms(DEADLINE))
    grid = sign_grid(signs, first, last)
    rows = cases(grid, p, dvol)
    missing, m = shortfalls(grid, rows), measure(rows, grid)
    return {"from": first, "to": last, "slots": len(grid), "cases": len(rows), "signs": dict(Counter(str(r["sign"]) for r in rows)),
            "phases": runs(grid), "missing": missing, "critical": critical, "measure": m, "verdict": verdict(m, missing, critical)}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("phase", choices=("count", "power", "result"))
    ap.add_argument("--gamma", type=Path)
    ap.add_argument("--dvol", type=Path)
    ap.add_argument("--klines", type=Path, nargs="+")
    ap.add_argument("--count", type=Path)
    ap.add_argument("--start", type=lambda v: datetime.fromisoformat(v).replace(tzinfo=timezone.utc), help="geplanter Beginn, ein Montag")
    ap.add_argument("--rounds", type=int, default=2000)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.out.exists():
        raise SystemExit("Die Ausgabedatei gibt es schon")
    out: Row = {"study": "S62", "phase": a.phase}
    needed = {"count": ("gamma",), "power": ("count", "start"), "result": ("gamma", "dvol", "klines")}[a.phase]
    if missing := [f"--{name}" for name in needed if getattr(a, name) is None]:
        ap.error(f"es fehlt: {', '.join(missing)}")
    if a.phase == "count":
        out |= count(load_signs(a.gamma), _ms(START or V2_START), _ms(datetime.now(timezone.utc)))
    elif a.phase == "power":
        seen = json.loads(a.count.read_text())
        if seen["slots"] < COUNTED or a.rounds < ROUNDS or seen["code"] != code_sums():
            raise SystemExit(f"Gebraucht: {COUNTED} gezählte Startzeiten, {ROUNDS} Runden und ein Zähllauf mit der jetzigen Gamma-Rechnung")
        first, last = full_weeks(_ms(a.start), _ms(DEADLINE))
        if first != _ms(a.start) or last - first < WEEKS * WEEK:
            raise SystemExit("Der Beginn muss ein Montag sein und bis zum 30.06.2027 mindestens 20 Wochen lassen")
        out |= {"start": a.start.date().isoformat(), "count": seen}
        out |= power(seen["phases"], (seen["all"]["unbekannt"] + seen["all"]["fehlt"]) / seen["slots"], (last - first) // WEEK, a.rounds)
    else:
        if START is None or CRITICAL is None or CODE is None:
            raise SystemExit("S62 ist nicht eingefroren: es gibt nichts auszuwerten")
        if datetime.now(timezone.utc) < DEADLINE:
            raise SystemExit("Ausgewertet wird einmal, ab dem 30.06.2027")
        if CODE != code_sums():
            raise SystemExit("Die Gamma-Rechnung hat sich seit dem Einfrieren geändert: erst klären, ab wann")
        if CRITICAL < MIN_CRITICAL or not all(p.name.startswith("BTCUSDT-5m-") and "futures/um" in p.resolve().as_posix() for p in a.klines):
            raise SystemExit("Grenze zu niedrig oder falsche Kursdateien (gebraucht: BTCUSDT-5m-… unter futures/um)")
        signs, dvol, p = load_signs(a.gamma), load_dvol(a.dvol), periods(load_bars(a.klines))
        if not (signs and dvol and p):
            raise SystemExit(f"Eingabe leer: {len(signs)} Gamma-Zeilen, {len(dvol)} DVOL-Stände, {len(p)} Kursperioden")
        out |= evaluate(signs, dvol, p, _ms(START), CRITICAL)
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
