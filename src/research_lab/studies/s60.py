"""S60: Verkaufswand, Gamma, beides oder normale Zone (Regeln: S60_GAMMA_WAND_PRAEREGISTRIERUNG.md).

Reine Beobachtung: liest TIMs Aufzeichnungen, schreibt nur ``--out``. Kein Signal, kein Trade.

    python -m src.research_lab.studies.s60 digest --book DATEI.jsonl.gz --out ORDNER        # Orderbuch-Tag -> Minutenstand
    python -m src.research_lab.studies.s60 count  --digest ORDNER --gamma gamma_levels.jsonl --out count.json   # ergebnisblind
    python -m src.research_lab.studies.s60 result --digest ORDNER --gamma gamma_levels.jsonl --flow perp_flow --out result.json
"""
from __future__ import annotations

import argparse
import gzip
import json
import random
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean, median, pstdev
from typing import Any

from src.research_lab.orderbook.book import Book
from src.research_lab.orderbook.walls import (
    BUCKET_USD,
    CHUNK,
    MIN_BUCKETS,
    STAND_SECONDS,
    Tail,
    buckets,
)

GROUPS = {"G04": "Wand mit Call-Marke", "G03": "Wand allein", "G02": "Call-Marke allein", "G01": "normale Zone"}
RANK = ("G04", "G02", "G03", "G01")  # treffen mehrere Zonen in derselben Minute ein, zählt die erste davon
SPAN = 0.003      # Uzis Spanne: eine Zone reicht 0,3 % nach oben und unten
CLEAR = 0.006     # erst ab diesem Abstand berühren sich zwei Spannen nicht mehr: "ohne" heißt nichts innerhalb
BUCKET = BUCKET_USD["BTCUSDT"]
ARM = 0.008       # der Kurs muss von mindestens 0,8 % unter der Marke kommen
GRID = 500.0      # normale Zonen: runde Marken
MIN = 60_000
LOOKBACK, LOCK, HORIZON = 24 * 60 * MIN, 240 * MIN, 240 * MIN
AFTERGLOW = 120 * MIN   # eine Gamma-Marke wirkt nach dem Umspringen so lange nach
GAMMA_STALE = 15 * MIN
GAP = 15 * MIN    # größere Lücken: keine Annäherung und kein Ergebnis darüber hinweg
LATE = 5 * MIN
STEP = 3 * MIN    # so alt darf der Stand vor dem Kontakt höchstens sein; längere Pausen setzen auch die Wand-Regel zurück
BOOT, SEED = 10_000, 60
CALL_GAMMA = ("call_wall", "main_call_wall")
MARKS = (*CALL_GAMMA, "put_wall", "gamma_flip", "main_put_wall")
START = datetime(2026, 12, 25, tzinfo=timezone.utc)  # erst ab hier zählt ein Fall
TARGET = 40       # so viele Fälle "Wand mit Call-Marke" mit Vierstundenwert, dann wird einmal ausgewertet ...
DEADLINE = datetime(2027, 6, 30, tzinfo=timezone.utc)  # ... spätestens hier, dann ohne Urteil
Row = dict[str, Any]


@dataclass
class Minutes:
    """Minutenstände des Perp-Orderbuchs: Zeit, Mitte, stehende Verkaufswände [untere Kante, seit, Menge, Vielfaches],
    und seit wann das Buch ohne Unterbrechung beobachtet ist (vorher ist "keine Wand" nicht bekannt)."""
    t: list[int] = field(default_factory=list)
    mid: list[float] = field(default_factory=list)
    walls: list[list[list[float]]] = field(default_factory=list)
    since: list[int] = field(default_factory=list)


@dataclass
class Gamma:
    """Options-Stände in Perp-Preisen: Zeit, Call-Gamma-Marken, große Call-Bestände (Open Interest), alle Marken."""
    t: list[int] = field(default_factory=list)
    gamma: list[list[float]] = field(default_factory=list)
    calls_oi: list[list[float]] = field(default_factory=list)
    every: list[list[float]] = field(default_factory=list)


def digest(paths: Sequence[Path], out: Path) -> None:
    """Liest Orderbuch-Tage in Reihenfolge mit der unveränderten Wand-Regel und schreibt je Tag die Minutenstände."""
    out.mkdir(parents=True, exist_ok=True)
    tail = Tail(paths[0].parent.parent, paths[0].parent.name)
    scan, rows, observed = tail.tracker.scan, [], [0]

    def record(t_ms: int, book: Book) -> None:
        before = tail.tracker.last_scan_ms
        if before is None or t_ms - before > STEP or len(buckets(book, BUCKET)[1]) < MIN_BUCKETS:
            observed[0] = t_ms
        scan(t_ms, book)
        if tail.tracker.mid is not None:
            rows.append([t_ms, tail.tracker.mid, [[w["low"], w["since_ms"], w["qty"], w["ratio"]]
                                                 for w in tail.tracker.standing(None) if w["side"] == "ask"], observed[0]])

    tail.tracker.scan = record  # type: ignore[method-assign]
    for path in sorted(paths, key=lambda p: (p.name.split(".")[0], int(p.name.split(".")[1]))):
        rows.clear()
        tail._open(path)
        with path.open("rb") as fh:
            while data := fh.read(CHUNK):
                tail._feed(data)
        part = out / f"{path.name.removesuffix('.jsonl.gz')}.min.gz.part"
        with gzip.open(part, "wt") as f:
            f.writelines(json.dumps(r) + "\n" for r in rows)
        part.rename(part.with_suffix(""))


def load_minutes(folder: Path) -> Minutes:
    rows: dict[int, Any] = {}
    for p in sorted(folder.glob("*.min.gz")):
        with gzip.open(p, "rt") as f:
            rows.update((r[0], r) for r in map(json.loads, f))
    out = Minutes()
    for t in sorted(rows):
        out.t.append(t)
        out.mid.append(rows[t][1])
        out.walls.append(rows[t][2])
        out.since.append(rows[t][3])
    return out


def _scaled(prices: Iterable[Any], scale: float) -> list[float]:
    return [float(x) * scale for x in prices if x]


def load_gamma(path: Path, m: Minutes) -> Gamma:
    """Options-Marken gelten in Index-Preisen; umgerechnet mit Perp-Mitte / Index zur Zeit des Standes."""
    out = Gamma()
    rows = []
    with path.open() as f:
        for line in f:
            try:
                r = json.loads(line)
                rows.append((int(datetime.fromisoformat(r["as_of"]).timestamp() * 1000), float(r["spot"]), r))
            except (ValueError, KeyError, TypeError):
                continue
    for t, index, r in sorted(rows, key=lambda x: x[0]):
        i = bisect_right(m.t, t) - 1
        if i < 0 or t - m.t[i] > LATE or r.get("symbol", "BTCUSDT") != "BTCUSDT":
            continue
        scale = m.mid[i] / index
        walls = r.get("oi_walls") or {}
        strikes = {side: [w[0] for w in walls.get(side) or []] for side in ("calls", "puts")}
        out.t.append(t)
        out.gamma.append(_scaled([r.get(k) for k in CALL_GAMMA], scale))
        out.calls_oi.append(_scaled(strikes["calls"], scale))
        out.every.append(_scaled([r.get(k) for k in MARKS] + strikes["calls"] + strikes["puts"], scale))
    return out


def approach(m: Minutes, i: int, center: float) -> bool:
    """Minute ``i`` ist der erste Eintritt in die Spanne nach einem Stand mindestens 0,8 % darunter."""
    edge = center * (1 - SPAN)
    if m.mid[i] < edge:
        return False
    for j in range(i - 1, -1, -1):
        if m.t[j + 1] - m.t[j] > GAP or m.t[i] - m.t[j] > LOOKBACK or m.mid[j] >= edge:
            return False
        if m.mid[j] <= center * (1 - ARM):
            return True
    return False


def _near(center: float, marks: Iterable[float], distance: float) -> bool:
    return any(abs(x / center - 1) <= distance for x in marks)


def zones(m: Minutes, g: Gamma, i: int) -> list[Row]:
    """Alle klaren Zonen über dem Kurs, nur aus dem Stand der Minute vor ``i``. Unklare Lagen entfallen.

    ``strict``: eine Call-Gamma-Marke liegt in der Spanne, nicht nur ein großer Call-Bestand."""
    price = m.mid[i - 1]
    last = bisect_right(g.t, m.t[i - 1]) - 1
    if last < 0 or m.t[i - 1] - g.t[last] > GAMMA_STALE or m.t[i - 1] - m.since[i - 1] < STAND_SECONDS * 1000:
        return []
    recent = range(bisect_left(g.t, m.t[i] - AFTERGLOW), last + 1)
    if any(not g.gamma[k] for k in recent):  # Call-Gamma nicht bestimmbar: weder "mit" noch "ohne"
        return []
    gamma = {x for k in recent for x in g.gamma[k] if x > price}
    calls = gamma | {x for k in recent for x in g.calls_oi[k] if x > price}
    marks = {x for k in recent for x in g.every[k]}
    walls = [(w[0] + BUCKET / 2, w) for w in m.walls[i - 1] if w[0] > price]
    levels = [c for c, _ in walls]
    out: list[Row] = []
    for c, w in walls:
        if _near(c, calls, SPAN):
            out.append({"group": "G04", "center": c, "wall": w, "strict": _near(c, gamma, SPAN)})
        elif not _near(c, marks, CLEAR):
            out.append({"group": "G03", "center": c, "wall": w, "strict": None})
    out += [{"group": "G02", "center": c, "wall": None, "strict": _near(c, gamma, SPAN)}
            for c in sorted(calls) if not _near(c, levels, CLEAR)]
    base = price // GRID * GRID
    return out + [{"group": "G01", "center": c, "wall": None, "strict": None} for c in (base + GRID, base + 2 * GRID)
                  if not _near(c, levels, CLEAR) and not _near(c, marks, CLEAR)]


def episodes(m: Minutes, g: Gamma, start_ms: int, end_ms: int, shared_lock: bool = True) -> list[Row]:
    """Ein Fall je Kursbewegung: nach jedem Fall vier Stunden Pause (``shared_lock``: über alle Gruppen)."""
    out: list[Row] = []
    locked: dict[str, int] = {}
    for i in range(max(1, bisect_left(m.t, start_ms)), bisect_left(m.t, end_ms)):
        if m.mid[i] <= m.mid[i - 1] or m.t[i] - m.t[i - 1] > STEP:
            continue
        hits = [z for z in zones(m, g, i) if m.mid[i] >= z["center"] * (1 - SPAN) and approach(m, i, z["center"])]
        for name in RANK:
            found = [z for z in hits if z["group"] == name]
            key = "" if shared_lock else name
            if not found or m.t[i] < locked.get(key, 0):
                continue
            best = max(found, key=lambda z: z["wall"][2] if z["wall"] else -z["center"])  # größte Wand, sonst nächste Marke
            out.append({"i": i, "t": m.t[i], **best})
            locked[key] = m.t[i] + LOCK
    return out


def _at(m: Minutes, t: int) -> int | None:
    k = bisect_left(m.t, t)
    return k if k < len(m.t) and m.t[k] - t <= LATE else None


def load_flow(folder: Path) -> dict[int, list[list[float]]]:
    """5-Minuten-Beginn (ms) -> [Preisstufe, Käufe, Verkäufe] aus TIMs Perp-Handelsspeicher, auch aus dem Archiv."""
    out: dict[int, list[list[float]]] = defaultdict(list)
    for p in sorted([*folder.glob("perp-*.json.gz"), *folder.glob("archive/perp-*.json.gz")]):  # Unterordner sind andere Coins
        with gzip.open(p, "rt") as f:
            for t, price, sell, buy in json.load(f)["rows"]:
                out[int(t) * 1000].append([price, buy, sell])
    return out


def measure(m: Minutes, e: Row, flow: Mapping[int, list[list[float]]]) -> Row:
    """Alle Messgrößen eines Falls; ``r240`` ist die Hauptmessung, der Rest ist Forschung. Lücken ergeben None."""
    i, t, entry, center = e["i"], e["t"], m.mid[e["i"]], e["center"]
    ends = {k: _at(m, t + k * MIN) for k in (15, 60, 240)}
    unbroken = lambda k: k is not None and all(b - a <= GAP for a, b in zip(m.t[i:k], m.t[i + 1:k + 1]))
    out: Row = {"group": e["group"], "strict": e["strict"], "t": t, "day": t // 86_400_000, "center": center, "entry": entry,
                **{f"r{n}": 1e4 * (m.mid[k] / entry - 1) if k is not None and unbroken(k) else None for n, k in ends.items()}}
    last = ends[240]
    if last is not None and out["r240"] is not None:
        path = m.mid[i:last + 1]
        out |= {"max_drop": 1e4 * (min(path) / entry - 1), "break_depth": 1e4 * max(0.0, max(path) / center - 1),
                "share_in_span": fmean(float(abs(x / center - 1) <= SPAN) for x in path)}
    if e["wall"]:
        low, since, qty, ratio = e["wall"]
        end = next((k for k in range(i, len(m.t)) if low not in {w[0] for w in m.walls[k]}), None)
        gone = m.t[end] if end is not None and m.since[end] == m.since[i] else None  # nach einer Lücke unbekannt
        out |= {"wall_age_min": (m.t[i - 1] - since) / MIN, "wall_btc": qty, "wall_ratio": ratio,
                "wall_left_min": (gone - t) / MIN if gone is not None else None}
    # Orderflow: die drei 5-Minuten-Blöcke ab dem Kontakt, nur Handel innerhalb der Spanne
    start = t // (5 * MIN) * 5 * MIN
    blocks = [flow.get(start + k * 5 * MIN) for k in range(3)]
    if all(blocks):  # fehlt ein Block, bleibt der Orderflow unbekannt
        band = [r for b in blocks for r in b or [] if abs(r[0] / center - 1) <= SPAN]
        buy, sell = sum(r[1] for r in band), sum(r[2] for r in band)
        out |= {"buy_btc": buy, "sell_btc": sell, "absorbed": None if out["r15"] is None else buy > sell and out["r15"] <= 0}
    out["to_round_1000"] = 1e4 * abs(center / (round(center / 1000) * 1000) - 1)
    back = bisect_left(m.t, t - 24 * 60 * MIN)
    steps = [1e4 * (b / a - 1) for a, b in zip(m.mid[back:i:5], m.mid[back + 5:i:5])]
    out |= {"trend_24h": 1e4 * (entry / m.mid[back] - 1), "vol_24h": pstdev(steps) if len(steps) > 1 else None}
    return out


def contrast(rows: Sequence[Row], a: str, b: str, key: str = "r240") -> Row:
    """Mittel(a) - Mittel(b) mit Tages-Bootstrap; negativ heißt: nach ``a`` fällt der Kurs stärker."""
    use = [r for r in rows if r[key] is not None and r["group"] in (a, b)]
    pick = lambda rs, g: [r[key] for r in rs if r["group"] == g]
    if not pick(use, a) or not pick(use, b):
        return {"diff": None}
    days: dict[int, list[Row]] = defaultdict(list)
    for r in use:
        days[r["day"]].append(r)
    blocks, rng, draws = list(days.values()), random.Random(SEED), []
    for _ in range(BOOT):
        s = [r for d in rng.choices(blocks, k=len(blocks)) for r in d]
        x, y = pick(s, a), pick(s, b)
        if x and y:
            draws.append(fmean(x) - fmean(y))
    draws.sort()
    return {"diff": fmean(pick(use, a)) - fmean(pick(use, b)), "n": [len(pick(use, a)), len(pick(use, b))],
            "ci90": [draws[int(0.05 * len(draws))], draws[int(0.95 * len(draws)) - 1]],
            "p": (sum(d >= 0 for d in draws) + 1) / (len(draws) + 1)}


def table(rows: Sequence[Row]) -> Row:
    keys = ("r15", "r60", "r240", "max_drop", "break_depth", "share_in_span", "wall_age_min", "wall_left_min", "wall_btc", "trend_24h", "vol_24h", "buy_btc", "sell_btc", "absorbed", "to_round_1000")
    out = {}
    for g in GROUPS:
        part = [r for r in rows if r["group"] == g]
        out[g] = {"n": len(part), **{k: {"n": len(v), "mean": fmean(v), "median": median(v)}
                                     for k in keys if (v := [float(r[k]) for r in part if r.get(k) is not None])}}
    return out


def cut(rows: Sequence[Row]) -> tuple[list[Row], bool]:
    """Fester Schnitt: alle Fälle bis zum 40. G04 mit Vierstundenwert, höchstens bis zum Stichtag."""
    rows = [r for r in rows if r["t"] < DEADLINE.timestamp() * 1000]
    valid = [k for k, r in enumerate(rows) if r["group"] == "G04" and r["r240"] is not None]
    return (rows[:valid[TARGET - 1] + 1], True) if len(valid) >= TARGET else (rows, False)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("phase", choices=("digest", "count", "result"))
    ap.add_argument("--book", type=Path, nargs="+")
    ap.add_argument("--digest", type=Path)
    ap.add_argument("--gamma", type=Path)
    ap.add_argument("--flow", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    if a.phase == "digest":
        digest(a.book, a.out)
        return 0
    if a.phase == "result" and a.out.exists():
        raise SystemExit("Es gibt schon ein Ergebnis: ausgewertet wird nur einmal")
    m = load_minutes(a.digest)
    g = load_gamma(a.gamma, m)
    start = int(START.timestamp() * 1000)
    out: Row = {"study": "S60", "phase": a.phase, "minutes": len(m.t), "from": m.t[0], "to": m.t[-1]}
    if a.phase == "count":
        for name, lock in (("one_per_move", True), ("one_per_group", False)):
            new = episodes(m, g, start, m.t[-1], lock)
            out[name] = {"all": Counter(e["group"] for e in episodes(m, g, 0, m.t[-1], lock)), "forward": Counter(e["group"] for e in new),
                         "forward_strict": sum(e["group"] == "G04" and e["strict"] for e in new)}
    else:
        flow = load_flow(a.flow)
        rows, judgeable = cut([measure(m, e, flow) for e in episodes(m, g, start, m.t[-1])])
        if not judgeable and m.t[-1] < DEADLINE.timestamp() * 1000 + HORIZON:
            raise SystemExit("Noch nicht auswerten: zu wenige Fälle")
        strict = [r for r in rows if r["group"] != "G04" or r["strict"]]
        out |= {"judgeable": judgeable, "strict_G04_G03": contrast(strict, "G04", "G03"), "table": table(rows), "primary_G04_G03": contrast(rows, "G04", "G03"),
                "research": {f"{x}_{y}": contrast(rows, x, y) for x, y in (("G04", "G02"), ("G03", "G01"), ("G02", "G01"))}, "cases": rows}
    a.out.write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "cases"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
