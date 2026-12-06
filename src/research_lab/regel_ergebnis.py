"""Ergebnis je Regel-Baustein (Plan "TIM bessert seine Regeln selbst nach", R1).

Die Begründung je Plan (``begruendung.py``) nennt Aussagen, die bei fast jedem Plan gleich sind. Was einen Plan
wirklich von einem anderen unterscheidet, steht schon am Journaleintrag: Art des Szenarios, Einstiegsmodell,
Richtung, Zeitfenster. Dieses Modul zählt nur: geschlossene Papier-Trades je Baustein, Summe und Mittel nach Kosten.

Es ändert keine Regel und entscheidet nichts. Der Hinweis auf die schwächste Gruppe ist eine Beschreibung, kein
Urteil: wer viele Gruppen vergleicht, findet immer eine schlechteste. Ein Urteil gibt es erst über eine vorab
festgelegte Variante im Vorwärtstest (R3/R4).
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

MIN_PLAENE = 20  # darunter wird eine Gruppe nicht einzeln gezeigt
HINWEIS_MIN_PLAENE = 30  # darunter kein Hinweis auf die schwächste Gruppe

# Schlüssel im Bericht -> (Wort für den Bericht, Feld am Journaleintrag)
MERKMALE: tuple[tuple[str, str, str], ...] = (
    ("szenario", "Szenario", "scenario_type"),
    ("einstieg", "Einstieg", "entry_model"),
    ("richtung", "Richtung", "direction"),
    ("zeitfenster", "Zeitfenster", "timeframe"),
)


def _zahl(wert: Any) -> bool:
    return isinstance(wert, (int, float)) and not isinstance(wert, bool) and math.isfinite(wert)


def _gruppe(werte: Sequence[float]) -> dict[str, Any]:
    return {"plaene": len(werte), "summe_r": round(sum(werte), 3), "mittel_r": round(sum(werte) / len(werte), 3),
            "gewinner": sum(1 for w in werte if w > 0)}


def tabelle(plaene: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{"plaene", "ohne_angabe", "merkmale": {schluessel: [zeilen]}, "hinweis"}`` über geschlossene Pläne.

    Ein Plan ohne Angabe zu einem Merkmal zählt dort als unbekannt, nie zu einer Gruppe."""
    geschlossen = [p for p in plaene if _zahl(p.get("net_r"))]
    merkmale: dict[str, list[dict[str, Any]]] = {}
    ohne: dict[str, int] = {}
    kandidaten: list[tuple[float, str, str, dict[str, Any]]] = []
    gezeigt = 0  # alle einzeln gezeigten Gruppen: so viele Vergleiche sieht der Leser
    for schluessel, _wort, feld in MERKMALE:
        gruppen: dict[str, list[float]] = {}
        fehlt = 0
        for plan in geschlossen:
            wert = plan.get(feld)
            if wert is None or wert == "":
                fehlt += 1
                continue
            gruppen.setdefault(str(wert), []).append(float(plan["net_r"]))
        zeilen = [{"wert": wert, **_gruppe(werte)} for wert, werte in gruppen.items() if len(werte) >= MIN_PLAENE]
        zeilen.sort(key=lambda z: (z["mittel_r"], z["wert"]))
        klein = [w for werte in gruppen.values() if len(werte) < MIN_PLAENE for w in werte]
        if klein:
            zeilen.append({"wert": "übrige", **_gruppe(klein), "sammel": True})
        merkmale[schluessel] = zeilen
        ohne[schluessel] = fehlt
        echte = [z for z in zeilen if not z.get("sammel")]
        gezeigt += len(echte)
        if len(echte) >= 2:  # ein Vergleich braucht mindestens zwei Gruppen
            for z in echte:
                if z["plaene"] >= HINWEIS_MIN_PLAENE:
                    kandidaten.append((z["mittel_r"], schluessel, z["wert"], z))
    hinweis = None
    if kandidaten:
        mittel, schluessel, wert, zeile = min(kandidaten, key=lambda k: (k[0], k[1], k[2]))
        if mittel < 0:
            hinweis = {"merkmal": schluessel, "wert": wert, "plaene": zeile["plaene"], "mittel_r": mittel,
                       "gruppen_verglichen": gezeigt}
    return {"plaene": len(geschlossen), "ohne_angabe": ohne, "merkmale": merkmale, "hinweis": hinweis,
            "min_plaene": MIN_PLAENE}


def _r(wert: float) -> str:
    return f"{wert:+.2f}".replace(".", ",")


def render(ergebnis: Mapping[str, Any]) -> list[str]:
    if not ergebnis.get("plaene"):
        return []
    worte = {schluessel: wort for schluessel, wort, _feld in MERKMALE}
    out = [f"Ergebnis je Regel-Baustein ({ergebnis['plaene']} Pläne, Gruppen überschneiden sich, nicht addieren; "
           "mehrere Journale handeln dieselben Momente, die Pläne sind also nicht unabhängig):"]
    for schluessel, zeilen in ergebnis["merkmale"].items():
        if not zeilen:
            continue
        teile = [f"{z['wert']} {z['plaene']} Pläne, Mittel {_r(z['mittel_r'])} R" for z in zeilen]
        fehlt = ergebnis["ohne_angabe"].get(schluessel) or 0
        if fehlt:
            teile.append(f"ohne Angabe {fehlt}")
        out.append(f"- {worte.get(schluessel, schluessel)}: " + "; ".join(teile))
    hinweis = ergebnis.get("hinweis")
    if hinweis:
        out.append(f"- Schwächste Gruppe: {worte.get(hinweis['merkmal'], hinweis['merkmal'])} {hinweis['wert']} "
                   f"({hinweis['plaene']} Pläne, Mittel {_r(hinweis['mittel_r'])} R). Nur Hinweis, kein Urteil: "
                   f"bei {hinweis['gruppen_verglichen']} verglichenen Gruppen ist immer eine die schwächste.")
    return out if len(out) > 1 else []
