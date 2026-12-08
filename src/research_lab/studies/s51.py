"""S51: Zonen-Abpraller mit Tagestrend auf BTC 2020-2024 (Regeln: S51_ZONEN_ABPRALLER_TREND_PRAEREGISTRIERUNG.md).

Spielt TIMs Live-Level-Übersicht (``level_overview.build`` + ``track``, unverändert) alle 5 Minuten auf den S40-
5m-Bars nach, macht aus jedem abgelehnten Besuch einen Kandidaten und wertet H1/H2 nach Protokoll-Kosten aus.
Liest nur ``--bars`` (YYYY-MM-DD.csv.gz), schreibt nur unter ``--out``. Holdout 2025 wird nie geladen.

    python -m src.research_lab.studies.s51 besuche --bars ~/Documents/TIM/s40-data/bars/BTCUSDT --out DIR [--jobs 8]
    python -m src.research_lab.studies.s51 zaehlen --bars ... --out DIR      # ergebnisblind
    python -m src.research_lab.studies.s51 training --bars ... --out DIR
    python -m src.research_lab.studies.s51 validierung --bars ... --out DIR  # nur nach bestandenem Training
"""
from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import io
import json
import random
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BAR_MS = 300_000
HOLDOUT_START = datetime(2025, 1, 1, tzinfo=timezone.utc)
VALID_START = datetime(2023, 1, 1, tzinfo=timezone.utc)
FENSTER = 500  # Kerzen je Zeitebene wie in der Laufzeit (CHART_CANDLE_LIMIT)
STOP_PUFFER = 0.001
ZIEL_1_R, ZIEL_2_R = 1.5, 3.0
MAX_STUNDEN = 24
FEE, SLIP, STOP_SLIP = 0.0005, 0.0003, 0.0005  # protocol.BASE_COSTS
EMA_TAGE = 20
HYPOTHESEN = {"H1": 0.0025, "H2": 0.006}
MIN_TRAIN, MIN_VALID = 50, 30
BOOT, SEED = 10_000, 51

Bar = tuple[int, float, float, float, float]  # open_ms, open, high, low, close


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


def lade_bars(ordner: Path | str) -> list[Bar]:
    out: list[Bar] = []
    for p in sorted(Path(ordner).expanduser().glob("*.csv.gz")):
        m = re.match(r"(\d{4})-\d{2}-\d{2}", p.name)
        if not m or int(m.group(1)) >= 2025:
            continue  # Holdout-Sperre: Dateien ab 2025 werden nicht geöffnet
        for r in csv.DictReader(io.StringIO(gzip.decompress(p.read_bytes()).decode())):
            t = int(r["open_ms"])
            if _dt(t) >= HOLDOUT_START:
                raise ValueError("Holdout-Bar in den Daten")
            out.append((t, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])))
    out.sort()
    return out


def buendeln(bars: Sequence[Bar], minuten: int) -> list[Bar]:
    """Nur vollständige, lückenlose Gruppen (wie analytical_series)."""
    n = minuten * 60_000 // BAR_MS
    gruppen: dict[int, list[Bar]] = defaultdict(list)
    for b in bars:
        gruppen[b[0] // (minuten * 60_000) * (minuten * 60_000)].append(b)
    out = []
    for start, rows in sorted(gruppen.items()):
        if len(rows) == n and all(rows[i][0] == start + i * BAR_MS for i in range(n)):
            out.append((start, rows[0][1], max(r[2] for r in rows), min(r[3] for r in rows), rows[-1][4]))
    return out


def _kerze(b: Bar, minuten: int, tf: str) -> dict[str, Any]:
    return {"timeframe": tf, "open_time": _dt(b[0]), "close_time": _dt(b[0] + minuten * 60_000), "open": b[1],
            "high": b[2], "low": b[3], "close": b[4], "volume": 1.0, "closed": True}


def besuche(bars: Sequence[Bar], b15: Sequence[Bar], b60: Sequence[Bar], von: datetime, bis: datetime,
            vorlauf: timedelta = timedelta(days=1), nachlauf: timedelta = timedelta(days=3)) -> list[dict[str, Any]]:
    """Abgeschlossene Besuche, die in [von, bis) begannen; Level-Übersicht alle 5 Minuten wie live."""
    from src.dashboard import level_overview as lo

    k5 = [_kerze(b, 5, "5m") for b in bars]
    k15 = [_kerze(b, 15, "15m") for b in b15]
    k60 = [_kerze(b, 60, "1h") for b in b60]
    ende15 = [b[0] + 15 * 60_000 for b in b15]
    ende60 = [b[0] + 60 * 60_000 for b in b60]
    starts = [b[0] for b in bars]
    a = bisect.bisect_left(starts, int((von - vorlauf).timestamp() * 1000))
    stand: dict[str, Any] | None = None
    fertig: list[dict[str, Any]] = []
    for i in range(max(a, FENSTER - 1), len(bars)):
        jetzt_ms = bars[i][0] + BAR_MS
        jetzt = _dt(jetzt_ms)
        if jetzt >= bis + nachlauf or (jetzt >= bis and stand and not any(
                _zeit(v["opened_at"]) < bis for v in stand.get("open") or [])):
            break
        j15, j60 = bisect.bisect_right(ende15, jetzt_ms), bisect.bisect_right(ende60, jetzt_ms)
        minute = {"timeframe": "1m", "open_time": _dt(jetzt_ms - 60_000), "close_time": jetzt, "open": bars[i][4],
                  "high": bars[i][4], "low": bars[i][4], "close": bars[i][4], "volume": 1.0, "closed": True}
        reihe = {"1m": [minute], "5m": k5[i - FENSTER + 1:i + 1], "15m": k15[max(0, j15 - FENSTER):j15],
                 "1h": k60[max(0, j60 - FENSTER):j60]}
        view = lo.build(reihe, jetzt)
        if not view:
            continue
        stand = lo.track(stand, view)
        fertig.extend(stand["visits"])
        stand["visits"] = []
    return [v for v in fertig if von <= _zeit(v["opened_at"]) < bis]


def _zeit(wert: Any) -> datetime:
    t = wert if isinstance(wert, datetime) else datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def tagestrend(bars: Sequence[Bar]) -> dict[str, str]:
    """UTC-Tag -> AUF/AB: Schluss über/unter EMA20 der Tagesschlüsse, nur vollständige Tage."""
    tage = buendeln(bars, 1440)
    out, ema = {}, None
    schluesse = []
    for b in tage:
        schluesse.append(b[4])
        if len(schluesse) == EMA_TAGE:
            ema = sum(schluesse) / EMA_TAGE
        elif ema is not None:
            ema += 2 / (EMA_TAGE + 1) * (b[4] - ema)
        if ema is not None:
            out[_dt(b[0]).date().isoformat()] = "AUF" if b[4] > ema else "AB"
    return out


def trend_bei(trend: Mapping[str, str], at: datetime, richtung: str) -> str:
    """Lage zum Tagestrend des letzten abgeschlossenen Tages vor ``at``."""
    r = trend.get((at - timedelta(days=1)).date().isoformat())
    if r is None:
        return "unbekannt"
    return "mit" if (r == "AUF") == (richtung == "LONG") else "gegen"


def kandidaten(vs: Sequence[Mapping[str, Any]], bars: Sequence[Bar], trend: Mapping[str, str]) -> list[dict[str, Any]]:
    starts = [b[0] for b in bars]
    out = []
    for v in vs:
        if v.get("outcome") != "abgelehnt" or v.get("from") not in ("oben", "unten"):
            continue
        auf, zu = _zeit(v["opened_at"]), _zeit(v["closed_at"])
        a = bisect.bisect_left(starts, int(auf.timestamp() * 1000) - BAR_MS)
        e = bisect.bisect_left(starts, int(zu.timestamp() * 1000))  # Bars, die bis zum Ende geschlossen waren
        drin = [b for b in bars[a:e] if b[0] + BAR_MS > auf.timestamp() * 1000]
        if not drin:
            continue
        short = v["from"] == "unten"
        richtung = "SHORT" if short else "LONG"
        out.append({"richtung": richtung, "eroeffnet": zu, "einstieg": float(v["exit_price"]),
                    "extrem": max(b[2] for b in drin) if short else min(b[3] for b in drin), "naechster": e,
                    "trend": trend_bei(trend, zu, richtung), "zone": [v["low"], v["high"]]})
    return sorted(out, key=lambda k: k["eroeffnet"])


def handeln(k: Mapping[str, Any], bars: Sequence[Bar], min_stop: float) -> dict[str, Any]:
    short = k["richtung"] == "SHORT"
    e = k["einstieg"]
    stop = k["extrem"] * (1 + STOP_PUFFER) if short else k["extrem"] * (1 - STOP_PUFFER)
    risiko = max(abs(stop - e), e * min_stop)
    stop = e + risiko if short else e - risiko
    vor = -1 if short else 1
    z1, z2 = e + vor * ZIEL_1_R * risiko, e + vor * ZIEL_2_R * risiko
    aktiv, ziel1, grund, aus, ende_ms = stop, False, None, None, None
    frist = k["eroeffnet"].timestamp() * 1000 + MAX_STUNDEN * 3_600_000
    for b in bars[k["naechster"]:]:
        hoch, tief = b[2], b[3]
        if (hoch >= aktiv) if short else (tief <= aktiv):
            grund, aus = ("EINSTAND" if ziel1 else "STOP"), aktiv
        else:
            if not ziel1 and ((tief <= z1) if short else (hoch >= z1)):
                ziel1, aktiv = True, e
                if (hoch >= e) if short else (tief <= e):  # Reihenfolge im Bar unbekannt: Einstand zählt zuerst
                    grund, aus = "EINSTAND", e
            if grund is None and ziel1 and ((tief <= z2) if short else (hoch >= z2)):
                grund, aus = "ZIEL_2", z2
        if grund is None and b[0] + BAR_MS >= frist:
            grund, aus = "ZEIT", b[4]
        if grund:
            ende_ms = b[0] + BAR_MS
            break
    if grund is None:
        return {**k, "status": "OFFEN"}
    rest = vor * (aus - e) / risiko
    brutto = 0.5 * ZIEL_1_R + 0.5 * rest if ziel1 else rest
    kosten = 2 * (FEE + SLIP)
    if grund in ("STOP", "EINSTAND"):
        kosten += STOP_SLIP * (0.5 if ziel1 else 1.0)
    kosten_r = kosten * e / risiko
    return {**k, "status": "GESCHLOSSEN", "risiko": risiko, "grund": grund, "geschlossen": _dt(ende_ms),
            "brutto_r": brutto, "netto_r": brutto - kosten_r, "stress_r": brutto - 2 * kosten_r, "kosten_r": kosten_r}


def simulieren(ks: Sequence[Mapping[str, Any]], bars: Sequence[Bar], min_stop: float, nur: str | None) -> list[dict[str, Any]]:
    """Ein offener Trade je Richtung, nach Einstiegszeit."""
    out: list[dict[str, Any]] = []
    frei_ab = {"LONG": datetime.min.replace(tzinfo=timezone.utc), "SHORT": datetime.min.replace(tzinfo=timezone.utc)}
    for k in ks:
        if nur and k["trend"] != nur:
            continue
        if k["eroeffnet"] < frei_ab[k["richtung"]]:
            continue
        t = handeln(k, bars, min_stop)
        if t["status"] != "GESCHLOSSEN":
            continue
        frei_ab[k["richtung"]] = t["geschlossen"]
        out.append(t)
    return out


def _woche(t: Mapping[str, Any]) -> str:
    j, w, _ = t["eroeffnet"].isocalendar()
    return f"{j}-{w:02d}"


def untergrenze(ts: Sequence[Mapping[str, Any]], alpha: float, feld: str = "netto_r") -> float | None:
    je: dict[str, list[float]] = defaultdict(list)
    for t in ts:
        je[_woche(t)].append(float(t[feld]))
    wochen = list(je.values())
    if len(wochen) < 2:
        return None
    rng = random.Random(SEED)
    mittel = []
    for _ in range(BOOT):
        zug = [x for _ in wochen for x in rng.choice(wochen)]
        mittel.append(sum(zug) / len(zug))
    mittel.sort()
    return mittel[int(alpha * BOOT)]


def kennzahlen(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(ts)
    if not n:
        return {"n": 0}
    netto = [t["netto_r"] for t in ts]
    return {"n": n, "mittel_netto_r": round(sum(netto) / n, 4), "summe_netto_r": round(sum(netto), 2),
            "mittel_brutto_r": round(sum(t["brutto_r"] for t in ts) / n, 4),
            "mittel_stress_r": round(sum(t["stress_r"] for t in ts) / n, 4),
            "kosten_r": round(sum(t["kosten_r"] for t in ts) / n, 3), "treffer": round(sum(1 for x in netto if x > 0) / n, 3),
            "short": sum(1 for t in ts if t["richtung"] == "SHORT"),
            "gruende": {g: sum(1 for t in ts if t["grund"] == g) for g in sorted({t["grund"] for t in ts})},
            "je_jahr": {j: round(sum(t["netto_r"] for t in ts if t["eroeffnet"].year == j), 2)
                        for j in sorted({t["eroeffnet"].year for t in ts})}}


def _teil(ts: Sequence[Mapping[str, Any]], teil: str) -> list[Mapping[str, Any]]:
    return [t for t in ts if (t["eroeffnet"] < VALID_START) == (teil == "training") and t["eroeffnet"] < HOLDOUT_START]


def auswerten(ks: Sequence[Mapping[str, Any]], bars: Sequence[Bar], teil: str, nur_hyp: Sequence[str] | None = None) -> dict[str, Any]:
    ergebnisse: dict[str, Any] = {}
    roh = {}
    for name, m in HYPOTHESEN.items():
        if nur_hyp is not None and name not in nur_hyp:
            continue
        ts = _teil(simulieren(ks, bars, m, "mit"), teil)
        roh[name] = ts
        ergebnisse[name] = kennzahlen(ts)
    # Holm: bessere Hypothese gegen alpha/m, die nächste gegen alpha/(m-1)
    alpha = 0.05
    reihenfolge = sorted(roh, key=lambda h: -(ergebnisse[h].get("mittel_netto_r") or -9))
    weiter = True
    for i, name in enumerate(reihenfolge):
        stufe = alpha / (len(reihenfolge) - i)
        g = untergrenze(roh[name], stufe) if roh[name] else None
        e = ergebnisse[name]
        mindest = MIN_TRAIN if teil == "training" else MIN_VALID
        ok = bool(weiter and e["n"] >= mindest and g is not None and g > 0 and e["mittel_netto_r"] > 0
                  and (teil == "training" or e["mittel_stress_r"] > 0))
        e.update(holm_stufe=stufe, untergrenze=None if g is None else round(g, 4), bestanden=ok)
        weiter = weiter and ok
    # nur berichtet: ohne Filter und gegen Trend
    for name, m in HYPOTHESEN.items():
        ergebnisse[f"{name}_alle"] = kennzahlen(_teil(simulieren(ks, bars, m, None), teil))
        ergebnisse[f"{name}_gegen"] = kennzahlen(_teil(simulieren(ks, bars, m, "gegen"), teil))
    return ergebnisse


def _monate(von: datetime, bis: datetime) -> list[tuple[datetime, datetime]]:
    out, t = [], von
    while t < bis:
        n = t.replace(year=t.year + 1, month=1) if t.month == 12 else t.replace(month=t.month + 1)
        out.append((t, min(n, bis)))
        t = n
    return out


_DATEN: dict[str, Any] = {}


def _arbeit(spanne: tuple[datetime, datetime]) -> list[dict[str, Any]]:
    d = _DATEN
    vs = besuche(d["bars"], d["b15"], d["b60"], *spanne)
    return [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in x.items()} for x in vs]


def besuche_alle(bars: Sequence[Bar], jobs: int) -> list[dict[str, Any]]:
    from multiprocessing import get_context

    _DATEN.update(bars=bars, b15=buendeln(bars, 15), b60=buendeln(bars, 60))
    spannen = _monate(_dt(bars[0][0]) + timedelta(days=25), _dt(bars[-1][0] + BAR_MS))
    if jobs <= 1:
        teile = [_arbeit(s) for s in spannen]
    else:
        with get_context("fork").Pool(jobs) as pool:
            teile = pool.map(_arbeit, spannen)
    return [v for t in teile for v in t]


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="S51 (nur lesen, Holdout 2025 gesperrt)")
    p.add_argument("schritt", choices=["besuche", "zaehlen", "training", "validierung"])
    p.add_argument("--bars", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args(argv)
    out = Path(a.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    bars = lade_bars(a.bars)
    datei = out / "s51_besuche.json.gz"
    if a.schritt == "besuche":
        vs = besuche_alle(bars, a.jobs)
        datei.write_bytes(gzip.compress(json.dumps(vs).encode()))
        print(json.dumps({"besuche": len(vs), "abgelehnt": sum(1 for v in vs if v.get("outcome") == "abgelehnt")}))
        return 0
    vs = json.loads(gzip.decompress(datei.read_bytes()))
    ks = kandidaten(vs, bars, tagestrend(bars))
    if a.schritt == "zaehlen":  # ergebnisblind: nur Zahlen
        z = {}
        for name, m in HYPOTHESEN.items():
            ts = simulieren(ks, bars, m, "mit")
            z[name] = {str(j): sum(1 for t in ts if t["eroeffnet"].year == j) for j in range(2020, 2025)}
        z["kandidaten_je_trend"] = {w: sum(1 for k in ks if k["trend"] == w) for w in ("mit", "gegen", "unbekannt")}
        z["gate_training"] = all(sum(v[str(j)] for j in (2020, 2021, 2022)) >= MIN_TRAIN for k, v in z.items() if k in HYPOTHESEN)
        (out / "s51_zaehlen.json").write_text(json.dumps(z, indent=1))
        print(json.dumps(z, indent=1))
        return 0
    if a.schritt == "training":
        e = auswerten(ks, bars, "training")
        (out / "s51_training.json").write_text(json.dumps(e, indent=1, default=str))
        print(json.dumps(e, indent=1, default=str))
        return 0
    training = json.loads((out / "s51_training.json").read_text())
    bestanden = [h for h in HYPOTHESEN if training.get(h, {}).get("bestanden")]
    if not bestanden:
        print(json.dumps({"validierung": "nicht geöffnet, keine Hypothese hat das Training bestanden"}))
        return 0
    e = auswerten(ks, bars, "validierung", bestanden)
    (out / "s51_validierung.json").write_text(json.dumps(e, indent=1, default=str))
    print(json.dumps(e, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
