"""Pullback-Schatten (Uzi 10.12.2026 "go pullback-schatten"): Einstieg beim Rücksetzer mit dem Trend. Nur Papier, kein
Echtgeld, ändert keinen anderen Trade.

Anlass: BTC stieg vom 05.12. (~41.000) bis 09.12. (51.100). TIM fand am 05.12. einen kurzen Long, danach vier Tage keinen:
der Setup-Pfad baut nur Umkehr- und Ablehnungs-Setups (meist Shorts gegen den Anstieg), das Zonen-Urteil handelt nur
gescheiterten Druck. Eine Regel "im Aufwärtstrend beim Rücksetzer an einer Zone kaufen" fehlte.

Regel ``pullback-schatten/1`` (vorab festgelegt, vor jedem Blick auf Ergebnisse; nichts wird vor 30 geschlossenen Trades
nachgestellt):

- Quelle: Besuchs-Protokoll der Level-Übersicht (``tim_level_watch.json``), jeder Besuch genau einmal (Kennung wie im
  Zonen-Urteil), nur Besuche, die nach dem Start der Datei endeten.
- Rücksetzer: ein Besuch, in den der Kurs von oben kam und der ``abgelehnt`` endete (Kurs verließ die Zone wieder nach
  oben). Spiegelbild für den Abwärtstrend: von unten gekommen, nach unten abgelehnt.
- Trend (``signal_akte.trend``, nur geschlossene Kerzen bis jetzt): Tag (Schluss über EMA20 der Tagesschlüsse) und 4h
  (Schluss über EMA50) beide ``AUF`` = LONG nach Rücksetzer; beide ``AB`` = SHORT nach Erholung. Sonst kein Trade, nur
  gezählt (``ohne_trend``).
- Einstieg: Schluss der letzten geschlossenen 1-Minuten-Kerze (höchstens 3 Minuten alt), der frische Kurs muss das Ende
  des Besuchs bestätigen, die Level-Übersicht darf keinen veralteten Kurs melden; sonst ``UEBERSPRUNGEN``.
- Stop hinter dem weitesten Punkt des Besuchs (mit Dochten) plus 0,1 %, mindestens 0,25 % vom Einstieg. Ziel 1 bei 1,5 R
  (halbe Position, Stop auf Einstieg), Ziel 2 bei 3 R, höchstens 24 Stunden, Kosten wie im Zonen-Urteil (gleiche Funktionen).
- Höchstens ein offener Trade je Richtung. Kein Filter für späten Einstieg oder Volumen; Abstand zur Zone, Zonenstärke
  und die Orderflow-Zählung des Besuchs (Spot, dazu Perp als ``perp_btc``) werden nur vermerkt.
- Urteil über die Regel erst ab 30 geschlossenen Trades. LONG und SHORT werden getrennt ausgewiesen; Gruppen sind Hinweise,
  kein Beleg. Bekannte Grenze: der Trend wird beim Laufzeit-Schritt gemessen, der den Besuch auswertet (holt die Laufzeit
  einen ausgefallenen Schritt nach, ist er etwas später als das Besuchsende).
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.dashboard import zonen_urteil as zu

RULESET = "pullback-schatten/1"
SCHEMA = "tim_pullback_schatten/1"
DEFAULT_PATH = Path("data/journal/tim_pullback_schatten.json")


def richtung(besuch: Mapping[str, Any], trend: Mapping[str, Any] | None) -> str | None:
    """LONG / SHORT, wenn der Besuch ein Rücksetzer mit dem Trend ist; sonst None."""
    if besuch.get("outcome") != "abgelehnt":
        return None
    tag = ((trend or {}).get("tag") or {}).get("richtung")
    h4 = ((trend or {}).get("h4") or {}).get("richtung")
    if besuch.get("from") == "oben" and tag == h4 == "AUF":
        return "LONG"
    if besuch.get("from") == "unten" and tag == h4 == "AB":
        return "SHORT"
    return None


def eroeffnen(besuch: Mapping[str, Any], seite: str, kurs: float) -> dict[str, Any] | None:
    long = seite == "LONG"
    try:
        extrem = float(besuch.get("tief" if long else "hoch", besuch["low" if long else "high"]))
        rand = float(besuch["high" if long else "low"])
    except (KeyError, TypeError, ValueError):
        return None
    stop = extrem * (1 - zu.STOP_PUFFER) if long else extrem * (1 + zu.STOP_PUFFER)
    abstand = max(abs(kurs - stop), kurs * zu.MIN_STOP)
    stop = kurs - abstand if long else kurs + abstand
    vor = 1 if long else -1
    flow = besuch.get("orderflow_band", besuch.get("orderflow")) or {}
    return {
        "id": hashlib.sha256(zu.kennung(besuch).encode()).hexdigest()[:12], "ruleset": RULESET, "richtung": seite,
        "einstieg": round(kurs, 2), "stop": round(stop, 2), "risiko": round(abstand, 2),
        "ziele": [round(kurs + vor * zu.ZIEL_1_R * abstand, 2), round(kurs + vor * zu.ZIEL_2_R * abstand, 2)],
        "zone": {"low": besuch.get("low"), "high": besuch.get("high"), "labels": list(besuch.get("labels") or []),
                 "staerke": besuch.get("strength"), "gewicht": besuch.get("weight")},
        "abstand_zone_r": round(vor * (kurs - rand) / abstand, 2),
        "grosse_orders_btc": {"kaeufe": flow.get("kaeufe_gross_btc"), "verkaeufe": flow.get("verkaeufe_gross_btc")},
        **({"perp_btc": zu.perp_vermerk(besuch)} if "orderflow_perp" in besuch else {}),
        "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2),
    }


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "zaehler": {}, "verarbeitet": []}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    stand = zu.laden(path)  # gleiche Behandlung kaputter Dateien (nach .bak, nicht still überschreiben)
    if stand.get("schema") != SCHEMA:
        stand = {**_leer(), **{k: v for k, v in stand.items() if k in ("seit",)}}
    for key, wert in _leer().items():
        stand.setdefault(key, wert)
    return stand


def schritt(stand: dict[str, Any], besuche: Sequence[Mapping[str, Any]], kerzen: Sequence[Mapping[str, Any]] | None,
            at: datetime, trend: Mapping[str, Any] | None = None, kurs_veraltet: bool = False) -> dict[str, Any]:
    """Rein: laufende Trades Minute für Minute weiterführen, dann neue Besuche werten."""
    liste = zu._kerzen(kerzen)
    for trade in stand["trades"]:
        if trade["status"] != "OFFEN":
            continue
        ab = zu._zeit(trade.get("geprueft_bis") or trade["eroeffnet"])
        fenster = [k for k in liste if k[0] >= ab and k[0] + zu.MINUTE <= at]
        for beginn, hoch, tief, schluss in fenster:
            zu.folgen(trade, hoch, tief, schluss, beginn + zu.MINUTE)
        if fenster:
            trade["geprueft_bis"] = zu._iso(fenster[-1][0] + zu.MINUTE)
        elif at - zu._zeit(trade["eroeffnet"]) >= timedelta(hours=zu.MAX_STUNDEN + 1) and liste:
            zu.folgen(trade, liste[-1][3], liste[-1][3], liste[-1][3], at)
    fertig = list(stand.get("verarbeitet") or [])
    zaehler = stand.setdefault("zaehler", {})
    for besuch in zu.neue_besuche(stand, besuche):
        fertig.append(zu.kennung(besuch))
        if besuch.get("outcome") != "abgelehnt":
            continue
        seite = richtung(besuch, trend)
        if not seite:
            zaehler["ohne_trend"] = zaehler.get("ohne_trend", 0) + 1
            continue
        zaehler[seite] = zaehler.get(seite, 0) + 1
        voll = zu.mit_dochten(besuch, liste)
        kurs = zu.letzter_kurs(liste, at)
        neu = eroeffnen(voll, seite, kurs[1] if kurs else float(besuch.get("exit_price") or 0))
        if not neu:
            continue
        neu.update(eroeffnet=zu._iso(kurs[0]) if kurs else besuch.get("closed_at"), signal_zeit=besuch.get("closed_at"),
                   trend={k: ((trend or {}).get(k) or {}).get("richtung") for k in ("tag", "h4", "m5")})
        neu["geprueft_bis"] = neu["eroeffnet"]
        if kurs is None:
            neu.update(status="UEBERSPRUNGEN", grund="kein frischer 1-Minuten-Kurs zum Einstieg")
        elif kurs_veraltet:
            neu.update(status="UEBERSPRUNGEN", grund="Level-Übersicht meldet veralteten Kurs")
        elif not zu.ende_bestaetigt(besuch, kurs[1]):
            neu.update(status="UEBERSPRUNGEN", grund="frischer Kurs bestätigt das Ende des Besuchs nicht")
        elif any(t["status"] == "OFFEN" and t["richtung"] == seite for t in stand["trades"]):
            neu.update(status="UEBERSPRUNGEN", grund="schon ein offener Pullback-Trade in dieser Richtung")
        stand["trades"].append(neu)
    stand["verarbeitet"] = fertig[-zu.MAX_VERARBEITET:]
    stand["trades"] = stand["trades"][-zu.MAX_TRADES:]
    stand["updated_at"] = zu._iso(at)
    return stand


def update(path: Path | str, besuche: Sequence[Mapping[str, Any]], view: Mapping[str, Any],
           kerzen: Sequence[Mapping[str, Any]] | None, trend: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Laufzeit-Haken aus der Level-Übersicht: eigene Datei, ändert sonst nichts."""
    if not view.get("as_of"):
        return None
    at = zu._zeit(view["as_of"])
    stand = laden(path)
    if not stand.get("seit"):  # erster Lauf: nur Besuche ab jetzt
        stand["seit"] = zu._iso(at)
        stand["verarbeitet"] = [zu.kennung(b) for b in besuche][-zu.MAX_VERARBEITET:]
    elif not zu.neue_besuche(stand, besuche) and not any(t["status"] == "OFFEN" for t in stand["trades"]):
        return stand  # nichts zu tun, keine Schreibarbeit
    stand = schritt(stand, besuche, kerzen, at, trend, bool(view.get("price_stale")))
    zu._speichern(stand, Path(path))
    return stand


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    zu_ende = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]

    def gruppe(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        netto = [float(t["netto_r"]) for t in ts]
        return {"n": len(netto), "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
                "gewinner": sum(1 for x in netto if x > 0)}

    return {"ruleset": RULESET, "alle": gruppe(zu_ende), "long": gruppe([t for t in zu_ende if t["richtung"] == "LONG"]),
            "short": gruppe([t for t in zu_ende if t["richtung"] == "SHORT"]),
            "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN"),
            "zaehler": dict((stand or {}).get("zaehler") or {}), "urteil_ab": zu.URTEIL_AB}


def render(b: Mapping[str, Any]) -> list[str]:
    alle = b.get("alle") or {}
    if not alle.get("n") and not b.get("offen"):
        return []
    summe = f"{alle.get('summe_r') or 0:+.2f}".replace(".", ",")
    out = [(f"Rücksetzer mit dem Trend (Papier-Schatten): {alle.get('n', 0)} geschlossen, {alle.get('gewinner', 0)} im Plus, "
            f"Summe {summe} R nach Kosten (offen {b.get('offen', 0)}); Long {(b.get('long') or {}).get('n', 0)}, "
            f"Short {(b.get('short') or {}).get('n', 0)}.")]
    if (alle.get("n") or 0) < b.get("urteil_ab", 30):
        out.append(f"- Ein Urteil gibt es erst ab {b.get('urteil_ab', 30)} Trades; an anderen Trades ändert der Schatten nichts.")
    return out
