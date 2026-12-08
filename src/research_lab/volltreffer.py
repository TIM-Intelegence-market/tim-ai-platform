"""Volltreffer-Akte: Papier-Trades, die alle drei Ziele erreicht haben, als Research (Uzi 07.12.2026).

Ein Volltreffer ist ein geschlossener Papier-Trade mit drei Zieltreffern (``tp_hits``). Wer nur die Gewinner
ansieht, findet Muster, die es bei den Verlierern genauso gibt. Darum legt dieses Modul jeden Volltreffer neben
die Trades mit nur Teilziel und die ohne Ziel und meldet ein Merkmal nur, wenn es bei Volltreffern deutlich
häufiger ist:

- nur Merkmale, die beim Einstieg schon feststehen (keine Werte aus dem Trade-Verlauf),
- Vergleich "Volltreffer-Quote mit Merkmal" gegen "Quote ohne Merkmal",
- Unsicherheit über ganze Handelstage (mehrere Journale handeln dieselben Momente, Trades eines Tages hängen
  zusammen), Band nach Bonferroni über alle gezeigten Vergleiche verbreitert.

Es ändert keine Regel und entscheidet nichts. Ein "deutlich" aus Altdaten ist eine Hypothese; bestätigt ist sie erst,
wenn sie auf Trades nach ``FRISCH_AB`` wieder auftaucht (vorab festgelegt in ``HYPOTHESEN``).
"""
from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

ZIELE = 3
MIN_GRUPPE = 20  # darunter wird eine Gruppe nicht verglichen
MIN_TAGE = 5  # Volltreffer an weniger Tagen sind ein Tagesereignis, kein Muster
ZUEGE = 4000  # Mindestzahl; bei vielen Vergleichen mehr, damit am Bandrand mind. RAND_MIN Züge liegen
RAND_MIN = 20
SEED = 707
ORT = ZoneInfo("Europe/Berlin")

# Hypothesen aus dem Rückblick 07.12.2026 (389 Trades 24.10.-07.12.). Geprüft wird nur auf Trades, die ab FRISCH_AB
# eröffnet wurden; die Altdaten zählen dafür nicht mehr. Nicht nachträglich ändern.
FRISCH_AB = "2026-12-08T00:00:00Z"
HYPOTHESEN: tuple[tuple[str, str, str], ...] = (
    ("sitzung", "USA 15-22", "weniger"),
)
MIN_FRISCH_TAGE = 20


def _zeit(wert: Any) -> datetime | None:
    if not wert:
        return None
    try:
        moment = datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)  # ohne Zone: UTC wie im Journal


def _zahl(wert: Any) -> bool:
    return isinstance(wert, (int, float)) and not isinstance(wert, bool) and math.isfinite(wert)


def klasse(trade: Mapping[str, Any]) -> str:
    """VOLL (alle Ziele), TEIL (ein oder zwei Ziele) oder NULL (kein Ziel)."""
    treffer = len(trade.get("tp_hits") or [])
    return "VOLL" if treffer >= ZIELE else ("TEIL" if treffer > 0 else "NULL")


def sitzung(stunde: int) -> str:
    if 1 <= stunde < 9:
        return "Asien 01-09"
    if 9 <= stunde < 15:
        return "Europa 09-15"
    if 15 <= stunde < 22:
        return "USA 15-22"
    return "Nacht 22-01"


def merkmale(trade: Mapping[str, Any]) -> dict[str, str]:
    """Nur was beim Einstieg feststeht. Fehlt eine Angabe, fehlt das Merkmal (zählt nie zu einer Gruppe)."""
    out: dict[str, str] = {}
    for schluessel, feld in (("richtung", "direction"), ("szenario", "scenario_type"), ("einstieg", "entry_model"),
                             ("zeitfenster", "timeframe"), ("marktlage", "market_state")):
        if trade.get(feld):
            out[schluessel] = str(trade[feld])
    einstieg = _zeit(trade.get("filled_at"))
    if einstieg:
        lokal = einstieg.astimezone(ORT)
        out["sitzung"] = sitzung(lokal.hour)
        out["wochentag"] = "Wochenende" if lokal.weekday() >= 5 else "Werktag"
    sigma = (trade.get("vol_4h") or {}).get("stop_sigma") if isinstance(trade.get("vol_4h"), Mapping) else None
    if _zahl(sigma):
        out["stopweite"] = "unter 0,5 Sigma" if sigma < 0.5 else ("0,5-1 Sigma" if sigma < 1 else "ab 1 Sigma")
    parts = (trade.get("score_schatten") or {}).get("parts") if isinstance(trade.get("score_schatten"), Mapping) else None
    aggressor = (parts or {}).get("aggressor") if isinstance(parts, Mapping) else None
    if _zahl(aggressor):  # Orderflow der letzten Stunden beim Planen, aus Sicht des Plans
        out["orderflow"] = "dafür" if aggressor > 0 else ("dagegen" if aggressor < 0 else "neutral")
    kontext = trade.get("einstieg_kontext") if isinstance(trade.get("einstieg_kontext"), Mapping) else {}
    if kontext.get("vortag_lage"):
        out["vortag"] = {"ueber_vortageshoch": "über Vortageshoch", "unter_vortagestief": "unter Vortagestief",
                         "im_vortag": "in der Vortagesspanne"}.get(kontext["vortag_lage"], str(kontext["vortag_lage"]))
    marke = kontext.get("naechste_tagesmarke_pct")
    if _zahl(marke):
        out["tagesmarke"] = "nah (unter 0,3 %)" if marke < 0.3 else "weiter weg"
    gamma = kontext.get("gamma") if isinstance(kontext.get("gamma"), Mapping) else {}
    if gamma.get("usable"):
        out["optionen"] = "Optionen-Wand nah" if gamma.get("wall_at_level") else "keine Wand nah"
    if trade.get("_journal"):
        name = str(trade["_journal"])
        out["markt"] = "Perp" if "perp" in name else ("Monero" if "xmr" in name else "Spot")
    return out


def _tag(trade: Mapping[str, Any]) -> str:
    moment = _zeit(trade.get("filled_at")) or _zeit(trade.get("created_at"))
    return moment.astimezone(ORT).date().isoformat() if moment else "?"


def _geschlossen(trades: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [t for t in trades if _zahl(t.get("net_r")) and t.get("filled_at")]


def _band(tage: dict[str, list[int]], stufe: float, seed: int) -> tuple[float, float] | None:
    """Tages-Bootstrap für Quote(mit) - Quote(ohne). ``tage``: Tag -> [n_mit, voll_mit, n_ohne, voll_ohne]."""
    schluessel = sorted(tage)
    zufall = random.Random(seed)
    rand = (1 - stufe) / 2
    zuege = max(ZUEGE, math.ceil(RAND_MIN / rand))
    werte = []
    for _ in range(zuege):
        s = [0, 0, 0, 0]
        for _ in schluessel:
            z = tage[schluessel[zufall.randrange(len(schluessel))]]
            for i in range(4):
                s[i] += z[i]
        if s[0] and s[2]:
            werte.append(s[1] / s[0] - s[3] / s[2])
    if len(werte) < zuege // 2:
        return None
    werte.sort()
    unten = werte[max(0, int(rand * len(werte)))]
    oben = werte[min(len(werte) - 1, int((1 - rand) * len(werte)) - 1)]
    return round(unten, 4), round(oben, 4)


def vergleich(trades: Sequence[Mapping[str, Any]], *, seed: int = SEED,
              nur: Sequence[tuple[str, str]] | None = None) -> dict[str, Any]:
    """Volltreffer gegen den Rest je Merkmal. ``deutlich`` nur, wenn das ganze (verbreiterte) Band über 0 liegt."""
    zeilen_t = [(t, merkmale(t), klasse(t), _tag(t)) for t in _geschlossen(trades)]
    anzahl = {k: sum(1 for _, _, c, _ in zeilen_t if c == k) for k in ("VOLL", "TEIL", "NULL")}
    gruppen: dict[tuple[str, str], int] = {}
    for _, m, _, _ in zeilen_t:
        for schluessel, wert in m.items():
            gruppen[(schluessel, wert)] = gruppen.get((schluessel, wert), 0) + 1
    paare = sorted(nur) if nur is not None else sorted(gruppen)
    pruefen = []
    for schluessel, wert in paare:
        mit = [z for z in zeilen_t if z[1].get(schluessel) == wert]
        ohne = [z for z in zeilen_t if schluessel in z[1] and z[1][schluessel] != wert]
        if len(mit) >= MIN_GRUPPE and len(ohne) >= MIN_GRUPPE:
            pruefen.append((schluessel, wert, mit, ohne))
    stufe = 1 - 0.05 / max(1, len(pruefen))
    zeilen = []
    for i, (schluessel, wert, mit, ohne) in enumerate(pruefen):
        tage: dict[str, list[int]] = {}
        for z in mit:
            tage.setdefault(z[3], [0, 0, 0, 0])
            tage[z[3]][0] += 1
            tage[z[3]][1] += z[2] == "VOLL"
        for z in ohne:
            tage.setdefault(z[3], [0, 0, 0, 0])
            tage[z[3]][2] += 1
            tage[z[3]][3] += z[2] == "VOLL"
        voll_mit = sum(1 for z in mit if z[2] == "VOLL")
        voll_ohne = sum(1 for z in ohne if z[2] == "VOLL")
        quote_mit, quote_ohne = voll_mit / len(mit), voll_ohne / len(ohne)
        band = _band(tage, stufe, seed + i) if len({z[3] for z in mit}) >= MIN_TAGE else None
        zeilen.append({
            "merkmal": schluessel, "wert": wert, "trades": len(mit), "volltreffer": voll_mit,
            "tage_mit_volltreffer": len({z[3] for z in mit if z[2] == "VOLL"}),
            "quote": round(quote_mit, 4), "quote_rest": round(quote_ohne, 4),
            "mittel_r": round(sum(float(z[0]["net_r"]) for z in mit) / len(mit), 3),
            "band": list(band) if band else None,
            "richtung": ("mehr" if band and band[0] > 0 else ("weniger" if band and band[1] < 0 else None)),
        })
    zeilen.sort(key=lambda z: (z["richtung"] is None, -abs(z["quote"] - z["quote_rest"]), z["merkmal"], z["wert"]))
    return {"trades": len(zeilen_t), "anzahl": anzahl, "tage": len({z[3] for z in zeilen_t}),
            "vergleiche": len(pruefen), "stufe": round(stufe, 5), "zeilen": zeilen}


def akte(trades: Sequence[Mapping[str, Any]], *, seit: datetime | None = None) -> list[dict[str, Any]]:
    """Jeder Volltreffer mit seinen Einstiegs-Merkmalen, neueste zuerst; ``seit`` grenzt nach Schlusszeit ein."""
    out = []
    for t in _geschlossen(trades):
        if klasse(t) != "VOLL":
            continue
        schluss = _zeit(t.get("closed_at"))
        if seit and (schluss is None or schluss < seit):
            continue
        out.append({"id": t.get("id"), "journal": t.get("_journal"), "eingestiegen": t.get("filled_at"),
                    "geschlossen": t.get("closed_at"), "net_r": round(float(t["net_r"]), 3), "merkmale": merkmale(t)})
    out.sort(key=lambda z: str(z["geschlossen"] or ""), reverse=True)
    return out


def hypothesen(trades: Sequence[Mapping[str, Any]], *, seed: int = SEED) -> list[dict[str, Any]]:
    """Vorab festgelegte Hypothesen nur auf frischen Trades (eröffnet ab FRISCH_AB)."""
    ab = _zeit(FRISCH_AB)
    frisch = [t for t in trades if (start := _zeit(t.get("created_at"))) is not None and start >= ab]
    tage = len({_tag(t) for t in _geschlossen(frisch)})
    ergebnis = vergleich(frisch, seed=seed, nur=[(m, w) for m, w, _ in HYPOTHESEN]) if frisch else {"zeilen": []}
    out = []
    for merkmal, wert, erwartet in HYPOTHESEN:
        zeile = next((z for z in ergebnis["zeilen"] if z["merkmal"] == merkmal and z["wert"] == wert), None)
        if tage < MIN_FRISCH_TAGE:
            stand = "SAMMELT"
        elif zeile is None:
            stand = "ZU_WENIG_TRADES"  # genug Tage, aber eine Seite des Vergleichs unter MIN_GRUPPE
        elif zeile["richtung"] == erwartet:
            stand = "BESTAETIGT"
        else:
            stand = "NICHT_BESTAETIGT"
        out.append({"merkmal": merkmal, "wert": wert, "erwartet": erwartet, "frische_tage": tage,
                    "min_tage": MIN_FRISCH_TAGE, "stand": stand, "zeile": zeile})
    return out


def bericht(trades: Sequence[Mapping[str, Any]], *, seit: datetime | None = None) -> dict[str, Any]:
    return {"vergleich": vergleich(trades), "akte": akte(trades, seit=seit), "hypothesen": hypothesen(trades)}


WORTE = {"richtung": "Richtung", "szenario": "Szenario", "einstieg": "Einstieg", "zeitfenster": "Zeitfenster",
         "marktlage": "Marktlage", "sitzung": "Sitzung", "wochentag": "Tag", "stopweite": "Stopweite", "markt": "Markt",
         "orderflow": "Orderflow", "vortag": "Lage", "tagesmarke": "Tagesmarke", "optionen": "Optionen"}


def _prozent(wert: float) -> str:
    return f"{wert * 100:.0f} %"


def render(ergebnis: Mapping[str, Any]) -> list[str]:
    v = ergebnis.get("vergleich") or {}
    if not v.get("trades"):
        return []
    a = v["anzahl"]
    out = [(f"Volltreffer (alle drei Ziele): {a['VOLL']} von {v['trades']} Trades, Teilziel {a['TEIL']}, "
            f"kein Ziel {a['NULL']} (an {v['tage']} Tagen).")]
    deutlich = [z for z in v["zeilen"] if z["richtung"]]
    if deutlich:
        for z in deutlich[:3]:
            out.append(f"- {WORTE.get(z['merkmal'], z['merkmal'])} {z['wert']}: {z['richtung']} Volltreffer ({_prozent(z['quote'])} statt "
                       f"{_prozent(z['quote_rest'])}, {z['trades']} Trades).")
        out.append(f"- Das ist ein Hinweis aus {v['vergleiche']} Vergleichen, kein Urteil.")
    else:
        out.append(f"- Kein Merkmal bei Volltreffern deutlich häufiger als bei den übrigen Trades "
                   f"({v['vergleiche']} Vergleiche).")
    neu = ergebnis.get("akte") or []
    if neu:
        out.append(f"- Neue Volltreffer diese Woche: {len(neu)}.")
    for h in ergebnis.get("hypothesen") or []:
        name = f"- Prüfung '{h['wert']} (Ortszeit) = {h['erwartet']} Volltreffer'"
        if h["stand"] == "SAMMELT":
            out.append(f"{name}: sammelt ({h['frische_tage']} von {h['min_tage']} neuen Tagen).")
        elif h["stand"] == "ZU_WENIG_TRADES":
            out.append(f"{name}: genug Tage, aber noch zu wenige Trades in einer Gruppe.")
        elif h["stand"] == "BESTAETIGT":
            out.append(f"{name}: auf neuen Trades sichtbar (Stand dieser Woche, kann sich noch ändern).")
        else:
            out.append(f"{name}: auf neuen Trades nicht klar sichtbar (heißt nicht widerlegt).")
    return out
