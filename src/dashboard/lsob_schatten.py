"""LSOB-Schatten (Uzi 15.12.2026, "go lsob"): Liquidity Sweep + Order Block nach Claudius Vertesi, nur Papier, kein
Echtgeld, ändert keinen anderen Trade.

Anlass: Uzi fragte nach dem TradingView-Indikator "LSOB V2.1 [Claudius Vertesi]" (Code geschützt, nur auf Einladung).
Die Regeln stammen aus seinem Video "7 Tage VIP Bootcamp | Tag 7" (youtube FmcljcvbeHw), so wie sie der Kanal "Trading
Strategie Analyse" (youtube Pxdsd84-9zM, 02.11.2026) Regel für Regel nachgetestet hat: 100 Trades ETH 3m mit Gebühren,
Profitfaktor 1,79 nach Gebühren, Gebühren fraßen fast 40 % des Gewinns. Ein einziger fremder Test ist kein Beleg; TIM
zählt deshalb selbst vorwärts auf BTC mit (2025 ist verbraucht, kein Rückblick als Beleg).

Regel ``lsob/1`` (vorab festgelegt, vor jedem Blick auf Ergebnisse; nichts wird vor ``URTEIL_AB`` Trades nachgestellt).
Beschrieben für Long, Short gilt gespiegelt (Hoch statt Tief):

- Kerzen: 3-Minuten-Kerzen aus geschlossenen 1-Minuten-Kerzen der Level-Übersicht (Grenzen auf volle 3 Minuten UTC, nur
  vollständige Kerzen mit allen drei Minuten).
- Swing-Tief: Kerze, deren Tief tiefer ist als die je ``PIVOT`` Kerzen links und rechts (erst nach den rechten Kerzen
  bekannt). Das letzte Swing-Tief vor einer Kerze ist das jüngste bestätigte, das seitdem nicht unterschritten wurde.
- 1. Sweep: ein Docht sticht unter das letzte Swing-Tief.
- 2. Reaktion: die Sweep-Kerze oder eine der zwei Kerzen danach schließt bullisch (Schluss über Eröffnung).
- 3. Orderblock: die Kerze mit dem tiefsten Tief von der Sweep-Kerze bis zur Reaktion; Box vom Tief bis zum Hoch.
- 4. Ausbruch: eine spätere Kerze schließt über der Box, höchstens ``MAX_AUSBRUCH`` Kerzen nach dem Sweep. Schließt
  vorher eine Kerze unter der Box, ist das Setup ungültig.
- 5. Rücktest: danach kommt der Kurs zur Box zurück (Tief <= Box-Hoch), höchstens ``MAX_RUECKTEST`` Kerzen nach dem
  Ausbruch. Schließt eine Kerze mehr als 10 % der Boxhöhe in die Box, ist der Orderblock ungültig (Claudius im Live).
- 6. Ablehnung: die Rücktest-Kerze schließt bullisch, mit Docht nach unten, nicht mehr als 10 % in der Box. Sonst wird auf
  die nächste Berührung gewartet. Ein Signal je Orderblock.
- Lücken: fehlt zwischen Swing-Tief und Rücktest eine 3-Minuten-Kerze, gibt es kein Signal.
- Einstieg: Schluss der letzten geschlossenen 1-Minuten-Kerze (höchstens 3 Minuten alt) beim Laufzeit-Schritt, höchstens
  ``MAX_VERSPAETUNG`` nach dem Ende der Rücktest-Kerze; sonst ``UEBERSPRUNGEN``. Stop unter dem Docht der
  Ablehnungskerze, Ziel fest 2 R, ganze Position. Bei 1 R Stop auf den Einstieg. Höchstens ``MAX_STUNDEN`` Stunden.
- Filter aus dem Test: das Ziel muss mindestens 0,5 % entfernt sein (Stop also mindestens 0,25 %); kleiner wird nicht
  gehandelt, nur gezählt (``stop_zu_klein``). Der zweite Filter ("keine Wand bis zum Ziel": Linien, Trendlinien, Fibonacci,
  EMAs) ist Ermessen und fehlt hier; das ist die bekannteste Grenze dieses Nachbaus.
- Höchstens ein offener Trade je Richtung. Kosten wie im Zonen-Urteil (0,05 % + 0,02 % je Seite, strenger als die
  0,035 % des Tests). Fällt in einer Minute 1 R und zugleich der Einstieg, endet der Trade beim Einstieg (vorsichtig).
- Urteil ab ``URTEIL_AB`` geschlossenen Trades: bestanden nur, wenn die Summe nach Kosten über 0 R liegt. Long und Short
  getrennt ausgewiesen, Gruppen sind Hinweise, kein Beleg.

Feste TIM-Annahmen, die Claudius nicht genau nennt: ``PIVOT`` = 3, ``MAX_AUSBRUCH`` = 10 Kerzen (30 min),
``MAX_RUECKTEST`` = 40 Kerzen (2 h), BTC statt seiner Altcoins, alle Uhrzeiten (der Test nahm nur 9-23 Uhr).
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.dashboard import zonen_urteil as zu

RULESET = "lsob/1"
SCHEMA = "tim_lsob_schatten/1"
DEFAULT_PATH = Path("data/journal/tim_lsob_schatten.json")
BALKEN = timedelta(minutes=3)
PIVOT = 3
MAX_AUSBRUCH = 10
MAX_RUECKTEST = 40
MAX_IN_BOX = 0.10
ZIEL_R = 2.0
EINSTAND_R = 1.0
MIN_STOP = 0.0025
MAX_STUNDEN = 24
MAX_VERSPAETUNG = timedelta(minutes=6)
URTEIL_AB = 50

Balken = tuple[datetime, float, float, float, float]   # (Beginn, Eröffnung, Hoch, Tief, Schluss)


def _minuten(kerzen: Sequence[Mapping[str, Any]] | None) -> list[Balken]:
    out: dict[datetime, Balken] = {}
    for k in kerzen or []:
        try:
            beginn = zu._zeit(k["open_time"])
            out[beginn] = (beginn, float(k["open"]), float(k["high"]), float(k["low"]), float(k["close"]))
        except (KeyError, TypeError, ValueError):
            continue
    return [out[b] for b in sorted(out)]


def balken_3m(kerzen: Sequence[Mapping[str, Any]] | None, at: datetime) -> list[Balken]:
    """Vollständige 3-Minuten-Kerzen aus 1-Minuten-Kerzen, die bis ``at`` geschlossen sind."""
    gruppen: dict[datetime, list[Balken]] = {}
    for m in _minuten(kerzen):
        if m[0] + zu.MINUTE > at:
            continue
        sek = int(m[0].timestamp())
        start = m[0] - timedelta(seconds=sek % int(BALKEN.total_seconds()))
        gruppen.setdefault(start, []).append(m)
    out = []
    for start in sorted(gruppen):
        g = gruppen[start]
        if len(g) != 3:
            continue
        out.append((start, g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4]))
    return out


def _spiegel(b: Balken) -> Balken:
    return (b[0], -b[1], -b[3], -b[2], -b[4])


def _swing_tiefs(bars: Sequence[Balken]) -> list[int]:
    out = []
    for j in range(PIVOT, len(bars) - PIVOT):
        nachbarn = bars[j - PIVOT:j] + bars[j + 1:j + 1 + PIVOT]
        if all(bars[j][3] < n[3] for n in nachbarn):
            out.append(j)
    return out


def _long_setups(bars: Sequence[Balken]) -> list[dict[str, Any]]:
    """Alle LSOB-Long-Signale in ``bars`` (Indizes), je Orderblock höchstens eins."""
    swings = _swing_tiefs(bars)
    gesehen: set[int] = set()
    out = []
    for s in range(len(bars)):
        # jüngstes bestätigtes Swing-Tief, das bis vor dieser Kerze nicht unterschritten wurde
        j = next((j for j in reversed(swings) if j + PIVOT < s and all(b[3] >= bars[j][3] for b in bars[j + 1:s])), None)
        if j is None or bars[s][3] >= bars[j][3]:
            continue   # kein offenes Swing-Tief oder hier kein Sweep
        r = next((i for i in range(s, min(s + 3, len(bars))) if bars[i][4] > bars[i][1]), None)
        if r is None:
            continue
        ob = min(range(s, r + 1), key=lambda i: (bars[i][3], -i))
        if ob in gesehen:
            continue
        gesehen.add(ob)
        box_tief, box_hoch = bars[ob][3], bars[ob][2]
        grenze = box_hoch - MAX_IN_BOX * (box_hoch - box_tief)
        ausbruch = None
        for k in range(ob + 1, min(s + MAX_AUSBRUCH + 1, len(bars))):
            if bars[k][4] < box_tief:
                break
            if bars[k][4] > box_hoch:
                ausbruch = k
                break
        if ausbruch is None:
            continue
        for t in range(ausbruch + 1, min(ausbruch + MAX_RUECKTEST + 1, len(bars))):
            if bars[t][0] - bars[j][0] != (t - j) * BALKEN:
                break   # Lücke in den Kerzen zwischen Swing und hier: Fenster nicht mehr verlässlich
            _, o, _h, lo, c = bars[t]
            if c < grenze:
                break   # zu tief in die Box geschlossen: Orderblock ungültig
            if lo > box_hoch:
                continue
            if c > o and lo < min(o, c):
                out.append({"sweep": s, "swing": j, "ob": ob, "ausbruch": ausbruch, "ruecktest": t,
                            "box": (box_tief, box_hoch), "stop": lo})
                break
    return out


def setups(bars: Sequence[Balken]) -> list[dict[str, Any]]:
    """Long- und Short-Signale (Short über gespiegelte Kerzen), nach Rücktest-Zeit sortiert."""
    out = []
    for seite, reihe in (("LONG", list(bars)), ("SHORT", [_spiegel(b) for b in bars])):
        vor = 1 if seite == "LONG" else -1
        for x in _long_setups(reihe):
            box = sorted((vor * x["box"][0], vor * x["box"][1]))
            out.append({"richtung": seite, "ob_zeit": zu._iso(bars[x["ob"]][0]), "sweep_zeit": zu._iso(bars[x["sweep"]][0]),
                        "swing": round(vor * reihe[x["swing"]][3], 2), "box": [round(box[0], 2), round(box[1], 2)],
                        "ruecktest_ende": bars[x["ruecktest"]][0] + BALKEN, "stop": vor * x["stop"]})
    return sorted(out, key=lambda x: x["ruecktest_ende"])


def _kennung(setup: Mapping[str, Any]) -> str:
    return hashlib.sha256(f"{RULESET}|{setup['richtung']}|{setup['ob_zeit']}".encode()).hexdigest()[:12]


def eroeffnen(setup: Mapping[str, Any], kurs: float) -> dict[str, Any]:
    long = setup["richtung"] == "LONG"
    vor = 1 if long else -1
    stop = float(setup["stop"])
    risiko = vor * (kurs - stop)
    t = {"id": _kennung(setup), "ruleset": RULESET, "richtung": setup["richtung"], "ob_zeit": setup["ob_zeit"],
         "sweep_zeit": setup["sweep_zeit"], "swing": setup["swing"], "box": list(setup["box"]),
         "signal_zeit": zu._iso(setup["ruecktest_ende"]), "einstieg": round(kurs, 2), "stop": round(stop, 2),
         "risiko": round(risiko, 2), "status": "OFFEN", "einstand": None}
    if risiko > 0:
        t.update(stop_aktiv=round(stop, 2), ziel=round(kurs + vor * ZIEL_R * risiko, 2),
                 einstand_bei=round(kurs + vor * EINSTAND_R * risiko, 2))
    return t


def _schliessen(trade: dict[str, Any], preis: float, grund: str, at: datetime) -> None:
    vor = 1 if trade["richtung"] == "LONG" else -1
    brutto = vor * (preis - trade["einstieg"]) / trade["risiko"]
    kosten = 2 * zu.KOSTEN_JE_SEITE * trade["einstieg"] / trade["risiko"]
    trade.update(status="GESCHLOSSEN", geschlossen=zu._iso(at), ausstieg=round(preis, 2), grund=grund,
                 brutto_r=round(brutto, 3), kosten_r=round(kosten, 3), netto_r=round(brutto - kosten, 3))


def folgen(trade: dict[str, Any], hoch: float, tief: float, schluss: float, at: datetime) -> None:
    """Eine Minute. Stop vor Ziel; 1 R und Rückfall auf den Einstieg in derselben Minute endet beim Einstieg."""
    if trade["status"] != "OFFEN":
        return
    long = trade["richtung"] == "LONG"
    erreicht = (lambda z: hoch >= z) if long else (lambda z: tief <= z)
    gefallen = (lambda z: tief <= z) if long else (lambda z: hoch >= z)
    if gefallen(trade["stop_aktiv"]):
        _schliessen(trade, trade["stop_aktiv"], "EINSTAND" if trade.get("einstand") else "STOP", at)
        return
    if not trade.get("einstand") and erreicht(trade["einstand_bei"]):
        trade["einstand"] = zu._iso(at)
        trade["stop_aktiv"] = trade["einstieg"]
        if gefallen(trade["einstieg"]):
            _schliessen(trade, trade["einstieg"], "EINSTAND", at)
            return
    if erreicht(trade["ziel"]):
        _schliessen(trade, trade["ziel"], "ZIEL", at)
        return
    if at - zu._zeit(trade["eroeffnet"]) >= timedelta(hours=MAX_STUNDEN):
        _schliessen(trade, schluss, "ZEIT", at)


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "zaehler": {}, "bis": None}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    stand = zu.laden(path)  # gleiche Behandlung kaputter Dateien (nach .bak, nicht still überschreiben)
    if stand.get("schema") != SCHEMA:
        stand = {**_leer(), **{k: v for k, v in stand.items() if k in ("seit",)}}
    for key, wert in _leer().items():
        stand.setdefault(key, wert)
    return stand


def schritt(stand: dict[str, Any], kerzen: Sequence[Mapping[str, Any]] | None, at: datetime,
            kurs_veraltet: bool = False) -> dict[str, Any]:
    """Rein: offene Trades Minute für Minute weiterführen, dann neue Signale aus Kerzen nach ``bis`` werten."""
    minuten = zu._kerzen(kerzen)
    for trade in stand["trades"]:
        if trade["status"] != "OFFEN":
            continue
        ab = zu._zeit(trade.get("geprueft_bis") or trade["eroeffnet"])
        fenster = [k for k in minuten if k[0] >= ab and k[0] + zu.MINUTE <= at]
        for beginn, hoch, tief, schluss in fenster:
            folgen(trade, hoch, tief, schluss, beginn + zu.MINUTE)
        if fenster:
            trade["geprueft_bis"] = zu._iso(fenster[-1][0] + zu.MINUTE)
        elif at - zu._zeit(trade["eroeffnet"]) >= timedelta(hours=MAX_STUNDEN + 1) and minuten:
            folgen(trade, minuten[-1][3], minuten[-1][3], minuten[-1][3], at)
    bars = balken_3m(kerzen, at)
    if not bars:
        stand["updated_at"] = zu._iso(at)
        return stand
    bis = zu._zeit(stand["bis"]) if stand.get("bis") else None
    seit = zu._zeit(stand["seit"]) if stand.get("seit") else None
    zaehler = stand.setdefault("zaehler", {})
    bekannt = {t["id"] for t in stand["trades"]}
    for setup in setups(bars):
        ende = setup["ruecktest_ende"]
        if (bis and ende <= bis) or (seit and ende <= seit) or _kennung(setup) in bekannt:
            continue
        zaehler[setup["richtung"]] = zaehler.get(setup["richtung"], 0) + 1
        kurs = zu.letzter_kurs(minuten, at)
        neu = eroeffnen(setup, kurs[1] if kurs else float(bars[-1][4]))
        neu["eroeffnet"] = zu._iso(kurs[0]) if kurs else zu._iso(at)
        neu["geprueft_bis"] = neu["eroeffnet"]
        grund = None
        if 0 < neu["risiko"] < MIN_STOP * neu["einstieg"]:
            zaehler["stop_zu_klein"] = zaehler.get("stop_zu_klein", 0) + 1
        if kurs is None:
            grund = "kein frischer 1-Minuten-Kurs zum Einstieg"
        elif kurs_veraltet:
            grund = "Level-Übersicht meldet veralteten Kurs"
        elif at - ende > MAX_VERSPAETUNG:
            grund = "Signal zu spät gesehen"
        elif neu["risiko"] <= 0:
            grund = "Kurs schon jenseits des Stops"
        elif neu["risiko"] < MIN_STOP * neu["einstieg"]:
            grund = "Stop zu klein (Ziel unter 0,5 %)"
        elif any(t["status"] == "OFFEN" and t["richtung"] == setup["richtung"] for t in stand["trades"]):
            grund = "schon ein offener LSOB-Trade in dieser Richtung"
        if grund:
            neu.update(status="UEBERSPRUNGEN", grund=grund)
        stand["trades"].append(neu)
        bekannt.add(neu["id"])
    stand["bis"] = zu._iso(bars[-1][0] + BALKEN)
    stand["trades"] = stand["trades"][-zu.MAX_TRADES:]
    stand["updated_at"] = zu._iso(at)
    return stand


def update(path: Path | str, view: Mapping[str, Any], kerzen: Sequence[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    """Laufzeit-Haken aus der Level-Übersicht: eigene Datei, ändert sonst nichts."""
    if not view.get("as_of"):
        return None
    at = zu._zeit(view["as_of"])
    stand = laden(path)
    if not stand.get("seit"):  # erster Lauf: nur Signale ab jetzt
        stand["seit"] = zu._iso(at)
    stand = schritt(stand, kerzen, at, bool(view.get("price_stale")))
    zu._speichern(stand, Path(path))
    return stand


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    trades = (stand or {}).get("trades") or []
    zu_ende = [t for t in trades if t.get("status") == "GESCHLOSSEN"]

    def gruppe(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        netto = [float(t["netto_r"]) for t in ts]
        return {"n": len(netto), "summe_r": round(sum(netto), 2),
                "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
                "gewinner": sum(1 for x in netto if x > 0)}

    alle = gruppe(zu_ende)
    return {"ruleset": RULESET, "alle": alle, "long": gruppe([t for t in zu_ende if t["richtung"] == "LONG"]),
            "short": gruppe([t for t in zu_ende if t["richtung"] == "SHORT"]),
            "offen": sum(1 for t in trades if t.get("status") == "OFFEN"),
            "uebersprungen": sum(1 for t in trades if t.get("status") == "UEBERSPRUNGEN"),
            "zaehler": dict((stand or {}).get("zaehler") or {}), "urteil_ab": URTEIL_AB,
            "bestanden": (alle["summe_r"] > 0) if alle["n"] >= URTEIL_AB else None}
