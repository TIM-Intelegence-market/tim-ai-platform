"""S61: Gamma-Wände mit Kaufmauer und mit Tagesmarken (Regeln: S61_GAMMA_KAUFWAND_TAGESMARKE_PRAEREGISTRIERUNG.md).

Reine Beobachtung: liest TIMs Aufzeichnungen, schreibt nur ``--out``. Kein Signal, kein Trade. S60 (Verkaufsseite) bleibt
unverändert; seine Regeln werden hier nur mitbenutzt.

    python -m src.research_lab.studies.s61 digest --book DATEI.jsonl.gz ... --out ORDNER     # Orderbuch-Tage -> Minutenstand, Kaufseite
    python -m src.research_lab.studies.s61 count  --digest ORDNER --gamma gamma_levels.jsonl --flow perp_flow --out count.json  # ergebnisblind
    python -m src.research_lab.studies.s61 h1     --digest ORDNER --gamma gamma_levels.jsonl --flow perp_flow --out h1.json
    python -m src.research_lab.studies.s61 h2     ... --s60 s60_result.json --out h2.json   # erst, wenn S60 ausgewertet ist

Fälle unter dem Kurs werden gespiegelt (Preis x wird MIRROR / x). Danach gilt für beide Seiten: der Kurs läuft von unten an
die Zone, und ein negativer Wert heißt, dass sie ihn abgewiesen hat.
"""
from __future__ import annotations

import argparse
import gzip
import json
import random
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean, median

from src.research_lab.orderbook.book import Book
from src.research_lab.orderbook.walls import CHUNK, MIN_BUCKETS, Tail, buckets
from src.research_lab.studies import s60
from src.research_lab.studies.s60 import BUCKET, MIN, Gamma, Minutes, Row

MIRROR = 1e10
DAY = 24 * 60 * MIN
DAYS_BACK = 7          # Tagesmarken: Hoch und Tief der letzten sieben abgeschlossenen UTC-Tage
FULL_DAY = 280         # von 288 Fünf-Minuten-Blöcken; ein Tag mit weniger Handel in der Aufnahme gilt als unbekannt
SHIFTS = (0.976, 0.98, 0.984, 0.988, 1.012, 1.016, 1.02, 1.024)  # Gegenprobe: dieselben Marken, daneben gelegt
START = datetime(2026, 12, 28, tzinfo=timezone.utc)  # erst ab hier zählt ein Fall
DEADLINE = datetime(2027, 6, 30, tzinfo=timezone.utc)
TARGET = {"h1": ("G04", 40), "h2": ("mit", 80)}   # Fälle mit Vierstundenwert, dann wird die Frage einmal ausgewertet
MIN_OTHER, MIN_CELL = 40, 10  # so viele Vergleichsfälle braucht ein Urteil, insgesamt und je Gruppe und Seite
EFFECT, LEVEL = -30.0, 0.025  # mindestens 0,30 % Unterschied; zwei Fragen, deshalb je 2,5 % statt 5 %
CHECK_LEVEL = 0.05     # Gegenprobe H2
SUFFIX = ".bids.min.gz"  # eigene Endung: Minutenstände der Verkaufsseite (S60) dürfen hier nie hineingeraten
SIDES = {"h1": (-1,), "h2": (1, -1)}  # 1 = Call-Marken von unten, -1 = Put-Marken und Kaufmauern von oben
PAIR = {"h1": ("G04", "G03"), "h2": ("mit", "ohne")}
KEYS = {1: (("call_wall", "main_call_wall"), "calls"), -1: (("put_wall", "main_put_wall"), "puts")}
Finder = Callable[[Minutes, Gamma, int], list[Row]]
Extremes = Mapping[int, tuple[float, float]]


def digest(paths: Sequence[Path], out: Path) -> None:
    """Wie S60, aber mit den stehenden Kaufwänden: gleiche Wand-Regel, gleiches Dateiformat."""
    out.mkdir(parents=True, exist_ok=True)
    only_bids(out)
    tail = Tail(paths[0].parent.parent, paths[0].parent.name)
    scan, rows, observed = tail.tracker.scan, [], [0]

    def record(t_ms: int, book: Book) -> None:
        before = tail.tracker.last_scan_ms
        if before is None or t_ms - before > s60.STEP or len(buckets(book, BUCKET)[0]) < MIN_BUCKETS:
            observed[0] = t_ms
        scan(t_ms, book)
        if tail.tracker.mid is not None:
            rows.append([t_ms, tail.tracker.mid, [[w["low"], w["since_ms"], w["qty"], w["ratio"]]
                                                 for w in tail.tracker.standing(None) if w["side"] == "bid"], observed[0]])

    tail.tracker.scan = record  # type: ignore[method-assign]
    for path in sorted(paths, key=lambda p: (p.name.split(".")[0], int(p.name.split(".")[1]))):
        rows.clear()
        tail._open(path)
        with path.open("rb") as fh:
            while data := fh.read(CHUNK):
                tail._feed(data)
        part = out / f"{path.name.removesuffix('.jsonl.gz')}{SUFFIX}.part"
        with gzip.open(part, "wt") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
        part.rename(part.with_suffix(""))


def only_bids(folder: Path) -> None:
    if foreign := [p.name for p in folder.glob("*.min.gz") if not p.name.endswith(SUFFIX)]:
        raise SystemExit(f"Im Ordner liegen Minutenstände einer anderen Studie: {foreign[0]}")


def mirrored(m: Minutes) -> Minutes:
    """Derselbe Verlauf auf dem Kopf; die Wand behält ihre Mitte (untere Kante + halbe Stufe)."""
    half = BUCKET / 2
    return Minutes(m.t, [MIRROR / x for x in m.mid], [[[MIRROR / (w[0] + half) - half, *w[1:]] for w in ws] for ws in m.walls], m.since)


def load_gamma(path: Path, m: Minutes, side: int) -> Gamma:
    """Options-Marken einer Seite (1 = Calls, -1 = Puts, gespiegelt) auf Perp-Preisen von ``m`` (ungespiegelt)."""
    keys, strikes = KEYS[side]
    flip = (lambda xs: [MIRROR / x for x in xs]) if side < 0 else list
    rows = []
    with path.open() as f:
        for line in f:
            try:
                r = json.loads(line)
                rows.append((int(datetime.fromisoformat(r["as_of"]).timestamp() * 1000), float(r["spot"]), r))
            except (ValueError, KeyError, TypeError):
                continue
    out = Gamma()
    for t, index, r in sorted(rows, key=lambda x: x[0]):
        i = bisect_right(m.t, t) - 1
        if i < 0 or t - m.t[i] > s60.LATE or r.get("symbol", "BTCUSDT") != "BTCUSDT":
            continue
        scale, walls = m.mid[i] / index, r.get("oi_walls") or {}
        oi = {s: [w[0] for w in walls.get(s) or []] for s in ("calls", "puts")}
        out.t.append(t)
        out.gamma.append(flip(s60._scaled([r.get(k) for k in keys], scale)))
        out.calls_oi.append(flip(s60._scaled(oi[strikes], scale)))
        out.every.append(flip(s60._scaled([r.get(k) for k in s60.MARKS] + oi["calls"] + oi["puts"], scale)))
    return out


def extremes(flow: Mapping[int, Sequence[Sequence[float]]]) -> dict[int, tuple[float, float]]:
    """UTC-Tag (Nummer) -> Hoch und Tief aus dem Perp-Handel; nur vollständig aufgenommene Tage."""
    blocks: Counter[int] = Counter()
    high: dict[int, float] = {}
    low: dict[int, float] = {}
    for t, rows in flow.items():
        if rows:
            d = t // DAY
            blocks[d] += 1
            high[d] = max(high.get(d, 0.0), *(r[0] for r in rows))
            low[d] = min(low.get(d, MIRROR), *(r[0] for r in rows))
    return {d: (high[d], low[d]) for d, n in blocks.items() if n >= FULL_DAY}


def book_zones(m: Minutes, g: Gamma, i: int) -> list[Row]:
    """H1: Mauer mit Marke, Mauer allein, Marke allein nach den Regeln von S60 (die runden Marken entfallen)."""
    return [z for z in s60.zones(m, g, i) if z["group"] != "G01"]


def day_zones(days: Extremes, side: int, shifts: Sequence[float] = (1.0,)) -> Finder:
    """H2: Options-Marken, getrennt nach Tagesmarke in der Spanne ("mit"), keiner in der Nähe ("ohne") oder unklar.

    ``shifts`` legt die Marken für die Gegenprobe daneben; dort darf keine echte Options-Marke in der Nähe liegen."""
    def find(m: Minutes, g: Gamma, i: int) -> list[Row]:
        price, today = m.mid[i - 1], m.t[i - 1] // DAY  # Stand vor dem Kontakt, auch um Mitternacht
        last = bisect_right(g.t, m.t[i - 1]) - 1
        if last < 0 or m.t[i - 1] - g.t[last] > s60.GAMMA_STALE or any(d not in days for d in range(today - DAYS_BACK, today)):
            return []
        recent = range(bisect_left(g.t, m.t[i] - s60.AFTERGLOW), last + 1)
        if any(not g.gamma[k] for k in recent):
            return []
        levels = [x if side > 0 else MIRROR / x for d in range(today - DAYS_BACK, today) for x in days[d]]
        real = {x for k in recent for x in g.every[k]}
        out = []
        for c in {x * f for f in shifts for k in recent for x in (*g.gamma[k], *g.calls_oi[k])}:
            if c <= price or (shifts != (1.0,) and s60._near(c, real, s60.CLEAR)):
                continue
            group = "mit" if s60._near(c, levels, s60.SPAN) else "unklar" if s60._near(c, levels, s60.CLEAR) else "ohne"
            out.append({"group": group, "center": c, "wall": None, "strict": None})
        return out
    return find


def episodes(m: Minutes, g: Gamma, find: Finder, rank: Sequence[str], start_ms: int, end_ms: int) -> list[Row]:
    """Ein Fall je Kursbewegung und Seite: nach jedem Fall vier Stunden Pause. Ohne ``rank`` zählt die nächste Marke."""
    out: list[Row] = []
    locked = 0
    for i in range(max(1, bisect_left(m.t, start_ms)), bisect_left(m.t, end_ms)):
        if m.t[i] < locked or m.mid[i] <= m.mid[i - 1] or m.t[i] - m.t[i - 1] > s60.STEP:
            continue
        hits = [z for z in find(m, g, i) if m.mid[i] >= z["center"] * (1 - s60.SPAN) and s60.approach(m, i, z["center"])]
        if not hits:
            continue
        best = min(hits, key=lambda z: (rank.index(z["group"]) if rank else 0, -z["wall"][2] if z["wall"] else z["center"]))
        out.append({"i": i, "t": m.t[i], **best})
        locked = m.t[i] + s60.LOCK
    return out


def collect(part: str, m: Minutes, gammas: Mapping[int, Gamma], days: Extremes, start: int, end: int,
            shifts: Sequence[float] = (1.0,)) -> list[tuple[Minutes, int, Row]]:
    """Alle Fälle einer Frage, zeitlich geordnet, je mit dem Verlauf ihrer Seite. H1 kennt nur die Kaufseite."""
    out = []
    for side in SIDES[part]:
        view = m if side > 0 else mirrored(m)
        find = book_zones if part == "h1" else day_zones(days, side, shifts)
        out += [(view, side, e) for e in episodes(view, gammas[side], find, ("G04", "G02", "G03") if part == "h1" else (), start, end)]
    return sorted(out, key=lambda x: x[2]["t"])


def measured(cases: Sequence[tuple[Minutes, int, Row]]) -> list[Row]:
    out = []
    for view, side, e in cases:
        r = s60.measure(view, e, {})
        center = e["center"] if side > 0 else MIRROR / e["center"]
        r["side"] = side
        r["center"], r["entry"] = center, r["entry"] if side > 0 else MIRROR / r["entry"]  # echte Preise
        r["to_round_1000"] = 1e4 * abs(center / (round(center / 1000) * 1000) - 1)
        r["held"] = None if r["r240"] is None else float(r["break_depth"] <= 1e4 * s60.SPAN)  # nie über die Spanne hinaus
        out.append(r)
    return out


def cut(rows: Sequence[Row], part: str) -> tuple[list[Row], bool]:
    """Fester Schnitt beim letzten benötigten Fall, höchstens bis zum Stichtag."""
    group, target = TARGET[part]
    rows = [r for r in rows if r["t"] < DEADLINE.timestamp() * 1000]
    valid = [k for k, r in enumerate(rows) if r["group"] == group and r["r240"] is not None]
    return (rows[:valid[target - 1] + 1], True) if len(valid) >= target else (rows, False)


def table(rows: Sequence[Row]) -> Row:
    out: Row = {}
    for g in sorted({r["group"] for r in rows}):
        part = [r for r in rows if r["group"] == g]
        out[g] = {"n": len(part), **{k: {"n": len(v), "mean": fmean(v), "median": median(v)}
                                     for k in ("held", "r15", "r60", "r240", "max_drop", "break_depth", "trend_24h", "vol_24h", "to_round_1000")
                                     if (v := [float(r[k]) for r in part if r.get(k) is not None])}}
    return out


def contrast(rows: Sequence[Row], a: str, b: str, sides: Sequence[int]) -> Row:
    """Mittel(a) - Mittel(b) der Vierstundenwerte, je Seite gerechnet und dann zu gleichen Teilen gemittelt.

    Sonst sähe eine verschiedene Mischung von Kauf- und Verkaufsseite im Trend wie ein Effekt aus. Tages-Bootstrap wie S60."""
    use = [r for r in rows if r["r240"] is not None and r["group"] in (a, b)]

    def diff(rs: Sequence[Row]) -> float | None:
        cells: dict[tuple[int, str], list[float]] = defaultdict(list)
        for r in rs:
            cells[r["side"], r["group"]].append(r["r240"])
        if any(not cells[s, g] for s in sides for g in (a, b)):
            return None
        return fmean(fmean(cells[s, a]) - fmean(cells[s, b]) for s in sides)

    n = [sum(r["group"] == g for r in use) for g in (a, b)]
    cell = min(sum(r["side"] == s and r["group"] == g for r in use) for s in sides for g in (a, b))
    out: Row = {"diff": diff(use), "n": n, "smallest_cell": cell, "p": None}
    if out["diff"] is None:
        return out
    days: dict[int, list[Row]] = defaultdict(list)
    for r in use:
        days[r["day"]].append(r)
    blocks, rng = list(days.values()), random.Random(s60.SEED)
    draws = sorted(d for _ in range(s60.BOOT) if (d := diff([r for x in rng.choices(blocks, k=len(blocks)) for r in x])) is not None)
    return out | {"ci90": [draws[int(0.05 * len(draws))], draws[int(0.95 * len(draws)) - 1]],
                  "p": (sum(d >= 0 for d in draws) + 1) / (len(draws) + 1)}


def enough(c: Row) -> bool:
    return c["diff"] is not None and c["n"][1] >= MIN_OTHER and c["smallest_cell"] >= MIN_CELL


def verdict(part: str, judgeable: bool, primary: Row, check: Row) -> str:
    """Das vorab festgelegte Urteil; ``check`` ist die Gegenprobe (H1: nur Put-Gamma-Marken, H2: verschobene Marken)."""
    if not judgeable or not enough(primary):
        return "KEIN_URTEIL"
    if primary["diff"] > EFFECT or primary["p"] > LEVEL:
        return "NICHT_BELEGT"
    if part == "h1":
        return "BELEGT_GAMMA" if check["diff"] is not None and check["diff"] < 0 and check["n"][0] >= MIN_CELL else "BELEGT_NUR_OPTIONSMARKE"
    # Schneiden verschobene Marken an einer Tagesmarke ähnlich ab (oder gibt es zu wenige), bleibt der Beitrag der Options-Marke offen
    return "BELEGT" if enough(check) and check["diff"] <= EFFECT and check["p"] <= CHECK_LEVEL else "BELEGT_OPTIONSMARKE_OFFEN"


def evaluate(part: str, m: Minutes, gammas: Mapping[int, Gamma], days: Extremes) -> Row:
    start = int(START.timestamp() * 1000)
    rows, judgeable = cut(measured(collect(part, m, gammas, days, start, m.t[-1])), part)
    if not judgeable and m.t[-1] < DEADLINE.timestamp() * 1000 + s60.HORIZON:
        raise SystemExit("Noch nicht auswerten: zu wenige Fälle")
    a, b = PAIR[part]
    out: Row = {"judgeable": judgeable, "primary": contrast(rows, a, b, SIDES[part]), "table": table(rows), "cases": rows}
    if part == "h1":
        check = contrast([r for r in rows if r["group"] != "G04" or r["strict"]], a, b, SIDES[part])
    else:
        end = rows[-1]["t"] + 1 if judgeable else int(DEADLINE.timestamp() * 1000)
        moved = measured(collect(part, m, gammas, days, start, end, SHIFTS))
        check = contrast([r for r in rows if r["group"] == "mit"] + [{**r, "group": "verschoben"} for r in moved if r["group"] == "mit"], "mit", "verschoben", SIDES[part])
        out["shifted_table"] = table(moved)
    return out | {"check": check, "verdict": verdict(part, judgeable, out["primary"], check)}


def _date(day: int) -> str:
    return datetime.fromtimestamp(day * DAY / 1000, timezone.utc).date().isoformat()


def thin_days(m: Minutes, start: int) -> list[str]:
    """Tage ab ``start`` mit unter 23 Stunden Orderbuch: hier können Fälle fehlen."""
    n = Counter(t // DAY for t in m.t)
    return [_date(d) for d in range(start // DAY, m.t[-1] // DAY) if n[d] < 23 * 60]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("phase", choices=("digest", "count", "h1", "h2"))
    ap.add_argument("--book", type=Path, nargs="+")
    ap.add_argument("--digest", type=Path)
    ap.add_argument("--gamma", type=Path)
    ap.add_argument("--flow", type=Path)
    ap.add_argument("--s60", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.phase == "digest":
        digest(a.book, a.out)
        return 0
    if a.out.exists():
        raise SystemExit("Die Ausgabedatei gibt es schon: ausgewertet wird nur einmal")
    if a.phase == "h2" and not (a.s60 and a.s60.is_file() and json.loads(a.s60.read_text()).items() >= {"study": "S60", "phase": "result"}.items()):
        raise SystemExit("H2 enthält Fälle der Verkaufsseite: erst S60 auswerten")
    only_bids(a.digest)
    m = s60.load_minutes(a.digest)
    gammas = {side: load_gamma(a.gamma, m, side) for side in (1, -1)}
    days = extremes(s60.load_flow(a.flow))
    start = int(START.timestamp() * 1000)
    out: Row = {"study": "S61", "phase": a.phase, "minutes": len(m.t), "from": m.t[0], "to": m.t[-1], "thin_days": thin_days(m, start),
                "days_without_marks": [_date(d) for d in range(start // DAY - DAYS_BACK, m.t[-1] // DAY) if d not in days]}
    if a.phase == "count":
        for part in TARGET:
            out[part] = {name: Counter(e["group"] for _, _, e in collect(part, m, gammas, days, since, m.t[-1]))
                         for name, since in (("all", 0), ("forward", start))}
    else:
        out |= evaluate(a.phase, m, gammas, days)
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "cases"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
