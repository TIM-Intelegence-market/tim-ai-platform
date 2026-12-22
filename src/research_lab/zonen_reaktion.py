"""Reaktionen an Preiszonen mit dem Orderflow zusammenfügen (Uzi 07.12.2026). Nur lesen und zählen.

Quelle ist das Besuchs-Protokoll der Level-Übersicht (``tim_level_watch.json``): jeder Besuch einer Zone mit
Herkunft (von oben / von unten) und Ausgang (abgelehnt = Zone hielt, akzeptiert = durchbrochen). Seit 07.12. steht
an jedem Besuch, was die großen Orders in der Zone getan haben; die ersten Minuten (``orderflow_start``) liegen
vor dem Ausgang und dürfen deshalb mit ihm verglichen werden.

Die Frage ist die von Uzi: Hält eine Zone öfter, wenn die Seite, die hineindrückt, mit großen Orders kommt und
trotzdem nicht durchkommt (aufgefangen)? Verglichen wird immer mit den Besuchen ohne dieses Merkmal, Unsicherheit
über ganze Tage (viele Besuche eines Tages hängen zusammen). "Hält" heißt nicht "bringt nach Kosten Geld".
"""
from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

MIN_GRUPPE = 15
ZUEGE = 4000
SEED = 1207
MIN_TAGE = 5  # an weniger Tagen ist ein Unterschied ein Tagesereignis, kein Muster
UEBERGEWICHT = 2.0  # große Orders der drückenden Seite mindestens doppelt so viel wie die der Gegenseite


def _tag(besuch: Mapping[str, Any]) -> str:
    try:
        moment = datetime.fromisoformat(str(besuch.get("opened_at")).replace("Z", "+00:00"))
    except ValueError:
        return "?"
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).date().isoformat()


def druck(besuch: Mapping[str, Any]) -> str | None:
    """Was die großen Orders der ersten Minuten taten, aus Sicht der Seite, die in die Zone drückt.

    Von oben drücken Verkäufer, von unten Käufer. None ohne Messung der ersten Minuten."""
    flow = besuch.get("orderflow_start")
    if not isinstance(flow, Mapping):
        return None
    oben = besuch.get("from") == "oben"
    eigen = float(flow.get("verkaeufe_gross_btc" if oben else "kaeufe_gross_btc") or 0)
    gegen = float(flow.get("kaeufe_gross_btc" if oben else "verkaeufe_gross_btc") or 0)
    if eigen <= 0 and gegen <= 0:
        return "keine großen Orders"
    if eigen >= UEBERGEWICHT * gegen:
        return "Druckseite drückt"
    if gegen >= UEBERGEWICHT * eigen:
        return "Gegenseite hält dagegen"
    return "gemischt"


def _band(tage: dict[str, list[int]], seed: int, stufe: float = 0.95) -> tuple[float, float] | None:
    schluessel = sorted(tage)
    if len(schluessel) < 2:
        return None
    zufall = random.Random(seed)
    werte = []
    for _ in range(ZUEGE):
        s = [0, 0, 0, 0]
        for _ in schluessel:
            z = tage[schluessel[zufall.randrange(len(schluessel))]]
            for i in range(4):
                s[i] += z[i]
        if s[0] and s[2]:
            werte.append(s[1] / s[0] - s[3] / s[2])
    if len(werte) < ZUEGE // 2:
        return None
    werte.sort()
    rand = (1 - stufe) / 2
    return round(werte[int(rand * len(werte))], 4), round(werte[int((1 - rand) * len(werte)) - 1], 4)


def auswerten(besuche: Sequence[Mapping[str, Any]], *, seed: int = SEED) -> dict[str, Any]:
    """Haltequote je Druck-Gruppe gegen alle übrigen gemessenen Besuche, plus das alte Absorptions-Zeichen."""
    # Vor Regelstand 1.4 (22.12.2026) hieß auch ein nie berührter Besuch "abgelehnt": nur geprüfte Besuche zählen.
    fertig = [b for b in besuche if b.get("outcome") in {"abgelehnt", "akzeptiert"} and b.get("geprueft")]
    gemessen = [b for b in fertig if druck(b) is not None]
    gruppen: list[tuple[str, str, Any]] = [("druck", g, None) for g in sorted({druck(b) for b in gemessen})]
    gruppen.append(("absorption", "Absorption beim Betreten", True))
    stufe = 1 - 0.05 / len(gruppen)  # Bonferroni über alle gezeigten Gruppen
    zeilen = []
    for i, (art, name, _wert) in enumerate(gruppen):
        basis = gemessen if art == "druck" else fertig
        mit = [b for b in basis if (druck(b) == name if art == "druck" else bool(b.get("absorption")))]
        ohne = [b for b in basis if b not in mit]
        if len(mit) < MIN_GRUPPE or len(ohne) < MIN_GRUPPE:
            zeilen.append({"gruppe": name, "besuche": len(mit), "zu_wenig": True})
            continue
        tage: dict[str, list[int]] = {}
        for b in mit:
            z = tage.setdefault(_tag(b), [0, 0, 0, 0])
            z[0] += 1
            z[1] += b["outcome"] == "abgelehnt"
        for b in ohne:
            z = tage.setdefault(_tag(b), [0, 0, 0, 0])
            z[2] += 1
            z[3] += b["outcome"] == "abgelehnt"
        quote = sum(b["outcome"] == "abgelehnt" for b in mit) / len(mit)
        rest = sum(b["outcome"] == "abgelehnt" for b in ohne) / len(ohne)
        n_tage = len({_tag(b) for b in mit})
        band = _band(tage, seed + i, stufe) if n_tage >= MIN_TAGE else None
        zeilen.append({"gruppe": name, "besuche": len(mit), "tage": n_tage,
                       "haelt": round(quote, 4), "haelt_rest": round(rest, 4), "band": list(band) if band else None,
                       "deutlich": ("öfter" if band and band[0] > 0 else ("seltener" if band and band[1] < 0 else None))})
    return {"besuche": len(fertig), "gemessen": len(gemessen), "haelt": round(
        sum(b["outcome"] == "abgelehnt" for b in fertig) / len(fertig), 4) if fertig else None, "zeilen": zeilen}


def _prozent(wert: float) -> str:
    return f"{wert * 100:.0f} %"


def render(ergebnis: Mapping[str, Any]) -> list[str]:
    if not ergebnis.get("besuche"):
        return []
    out = [(f"Zonen und Orderflow: {ergebnis['besuche']} Zonenbesuche, Zone hielt {_prozent(ergebnis['haelt'])}; "
            f"Orderflow der ersten 15 Minuten gemessen bei {ergebnis['gemessen']} (nur Besuche, die länger dauerten).")]
    for z in ergebnis["zeilen"]:
        if z.get("zu_wenig"):
            out.append(f"- {z['gruppe']}: {z['besuche']} Besuche, noch zu wenige.")
            continue
        wort = {"öfter": "hält deutlich öfter", "seltener": "hält deutlich seltener"}.get(z["deutlich"] or "",
                                                                                         "kein klarer Unterschied")
        out.append(f"- {z['gruppe']}: hielt {_prozent(z['haelt'])} statt {_prozent(z['haelt_rest'])} "
                   f"({z['besuche']} Besuche an {z['tage']} Tagen), {wort}.")
    out.append("- Halten heißt noch nicht Gewinn nach Kosten.")
    return out
