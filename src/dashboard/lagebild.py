"""Lagebild (Uzi 14.12.2026): ein Urteil aus Trend, Zone und Orderflow, und Gewinner bis zur nächsten großen Zone laufen
lassen. Nur Papier, kein Echtgeld, ändert keinen anderen Trade.

Anlass: Uzis Long 11.12. bei 45.729 (Setup-Pfad 30m/1h) wurde bei Ziel 3 (+2 R) ganz geschlossen, der Kurs lief danach bis
47.743 und weiter Richtung 48,7k. Danach folgten viele kleine Trades in beide Richtungen. TIMs Schatten urteilen jeder für
sich und schließen immer bei festen R-Vielfachen (1,5 / 2 / 3 R, höchstens 24-48 h). Ein gemeinsames Urteil, das sagt
"heute Long, solange die Lage hält, Ziel nächste große Zone", gibt es nicht.

Regel ``lagebild/1`` (vorab festgelegt, vor jedem Blick auf Ergebnisse; nichts wird vor 30 geschlossenen Trades
nachgestellt; der Rückblick vor dem Start ist kein Beleg):

- Lage (jeder Schritt, nur geschlossene Kerzen): Tag (EMA20) und 4h (EMA50) aus ``signal_akte.trend`` beide ``AUF`` = LONG,
  beide ``AB`` = SHORT, sonst NEUTRAL. Dazu die Zone am Kurs und die nächste große Zone (mittel oder stark) je Richtung
  aus der Level-Übersicht. Höchstens alle 30 Minuten ein Eintrag in ``bilder`` (ein Satz).
- Einstieg: ein Zonenbesuch endet ``abgelehnt`` in Richtung der Lage (LONG: von oben gekommen, nach oben verlassen;
  SHORT gespiegelt). Gegen die Lage oder bei NEUTRAL kein Trade, nur gezählt (``gegen_lage`` / ``ohne_lage``).
- Note aus drei festen Punkten ohne Gewichte: Tages-/Wochen-/Monatslinie in der Zone, Zone ``stark``, gescheiterte
  Gegenseite (``zonen_urteil.urteil`` == ``gescheitert``, große Orders der drückenden Seite mindestens doppelt so groß).
  A = 2-3 Punkte, B = 1, C = 0. Nur A und B handeln; C wird gezählt.
- Einstiegskurs wie Pullback-Schatten: Schluss der letzten geschlossenen 1-Minuten-Kerze (höchstens 3 Minuten alt), der
  frische Kurs muss das Ende des Besuchs bestätigen, kein veralteter Kurs; sonst ``UEBERSPRUNGEN``. Einstiegszeit ist der
  Schritt selbst (nicht die Kerzenzeit davor), verfolgt wird ab den Minuten, die danach beginnen (Codex-Prüfung 14.12.).
  Docht des Besuchs und Session-Spanne nur aus Minuten, die beim Schritt fertig sind.
- Session-Stop: hinter dem weitesten Punkt des Besuchs (mit Dochten) plus 0,1 %; mindestens 0,25 % vom Einstieg und
  mindestens die mittlere Spanne der letzten 16 geschlossenen 15-Minuten-Blöcke (aus 1-Minuten-Kerzen, also etwa die
  letzten 4 Stunden: ruhige Asien-Session = enger Stop, laute US-Session = weiter Stop). Ein Block zählt nur mit mindestens
  10 Minuten-Kerzen; weniger als 4 solche Blöcke: nur 0,25 %.
- Zwei Ausstiege auf demselben Einstieg, damit nur der Ausstieg verglichen wird:
  ``FEST``: halbe Position bei 1,5 R, Stop auf Einstieg, Rest bei 3 R, höchstens 24 h (wie Zonen-Urteil).
  ``LAEUFER``: ein Drittel bei 1,5 R, Stop auf Einstand nach Kosten; der Rest läuft bis zum nahen Rand der nächsten großen
  Zone in Richtung, die mindestens 3 R entfernt ist (beim Einstieg festgehalten; keine solche Zone = kein festes Ziel),
  oder bis die Lage kippt (Tag und 4h nicht mehr beide in Richtung, Schluss zum Kurs des Schritts), oder höchstens 72 h.
- Setzt Ziel 1 den Stop nach und schließt dieselbe Minute schon jenseits davon, endet das Bein dort (``EINSTAND``). Nach
  Ablauf der Frist zählt keine Kerze mehr; fehlen Kerzen, schließt das Bein zum letzten Kurs bis zur Frist (``ZEIT``) oder,
  ohne jeden Kurs, zum Einstieg (``ZEIT_OHNE_KURS``). "Lage kippt" schließt zur Zeit des Schritts.
- Höchstens ein laufender Trade je Richtung (gemessen am Läufer). These-Prüfung (1.1, Uzi 15.12.: "nicht einfach
  auslassen, sondern weiter analysieren, ob die These noch stimmt"): ein neues Signal, solange ein Trade läuft, wird am
  laufenden Trade unter ``these`` vermerkt: ein gültiges Signal in seine Richtung, das sonst als "schon ein laufender
  Trade" übersprungen würde, als ``bestaetigt``; jedes abgelehnte Signal in die Gegenrichtung (egal welche Lage) an jedem
  offenen Trade als ``gegensignal`` (mit Zeit, Kurs, Note, Gründen, Zone). Nur Erklärung: Einstieg, Stop, Ziele, Ausstieg,
  Zähler und die gespeicherte Trade-Liste (auch der übersprungene Eintrag) bleiben genau wie vorher (Codex-Prüfung 15.12.). Kosten wie Zonen-Urteil (0,05 % + 0,02 % je Seite).
- Urteil ab 30 geschlossenen Läufer-Trades: bestanden nur, wenn der Läufer nach Kosten mehr bringt als FEST und die
  Summe über 0 R liegt. Bekannte Grenze: Ziel-Zone und Lage werden zum Laufzeit-Schritt gemessen (bis zu einige Minuten
  nach dem Besuchsende); der Läufer sieht die Lage nur zu Schritten, nicht jede Minute.

Zusatz-Schatten ``nachziehen/1`` (Uzi 17.12.2026 "go nachziehen ja unberührt lassen"; Anlass: der Short vom 14.12. stand am
16.12. bei rund 6 R, der Läufer hatte keine Ziel-Zone und keinen nachziehenden Stop und fiel auf rund 2 R zurück): ein
drittes Bein ``nachziehen`` auf demselben Einstieg, nur für neue Trades. Wie ``LAEUFER`` (ein Drittel bei 1,5 R, Stop auf
Einstand nach Kosten, Rest bis Ziel-Zone, Lage kippt oder 72 h), dazu: sobald der beste Kurs seit dem Einstieg
``NACHZIEH_AB_R`` (3 R) erreicht, steht der Stop ``NACHZIEH_ABSTAND_R`` (1,5 R) hinter dem besten Kurs und geht nur in
Gewinnrichtung (Ausstieg ``NACHGEZOGEN``). Je Minute zuerst der alte Stop, dann Ziele, dann neuer bester Kurs; schließt
dieselbe Minute schon jenseits des neuen Stops, endet das Bein dort. lagebild/1 bleibt unberührt: Status des Trades,
"ein laufender je Richtung", Urteil und Vergleich hängen weiter nur an FEST und LAEUFER. Eigener Vergleich nachziehen
gegen Läufer ab 30 Trades mit beiden Beinen geschlossen, nichts vorher nachstellen.
"""
from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.dashboard import zonen_urteil as zu

RULESET = "lagebild/1"
SCHEMA = "tim_lagebild/1"
DEFAULT_PATH = Path("data/journal/tim_lagebild.json")
URTEIL_AB = 30
FEST_Z1_R, FEST_Z2_R, FEST_STUNDEN = 1.5, 3.0, 24
LAEUFER_Z1_R, LAEUFER_MIN_ZIEL_R, LAEUFER_STUNDEN = 1.5, 3.0, 72
DRITTEL = 1.0 / 3.0
NACHZIEH_AB_R, NACHZIEH_ABSTAND_R = 3.0, 1.5
BLOCK = timedelta(minutes=15)
BLOECKE, MIN_BLOECKE = 16, 4
MIN_MINUTEN_JE_BLOCK = 10  # Block zählt nur mit so vielen 1-Minuten-Kerzen
BILD_ABSTAND = timedelta(minutes=30)
MAX_BILDER = 500
MAX_THESE = 50
GROSS = ("mittel", "stark")


def lage(trend: Mapping[str, Any] | None) -> str:
    tag = ((trend or {}).get("tag") or {}).get("richtung")
    h4 = ((trend or {}).get("h4") or {}).get("richtung")
    if tag == h4 == "AUF":
        return "LONG"
    if tag == h4 == "AB":
        return "SHORT"
    return "NEUTRAL"


def bekannt(trend: Mapping[str, Any] | None) -> bool:
    """Beide Trends gerechnet? Fehlen Kerzen (Neustart, Aufnahmelücke), ist die Lage unbekannt, nicht gekippt."""
    return all(((trend or {}).get(k) or {}).get("richtung") in ("AUF", "AB") for k in ("tag", "h4"))


def richtung(besuch: Mapping[str, Any]) -> str | None:
    if besuch.get("outcome") != "abgelehnt":
        return None
    return {"oben": "LONG", "unten": "SHORT"}.get(str(besuch.get("from")))


def note(besuch: Mapping[str, Any]) -> tuple[str, list[str]]:
    gruende = []
    labels = [str(x) for x in besuch.get("labels") or []]
    if any(any(t in label for t in zu.HTF) for label in labels):
        gruende.append("Tages-/Wochenlinie in der Zone")
    if besuch.get("strength") == "stark":
        gruende.append("starke Zone")
    if zu.urteil(zu.mit_band(besuch)) == "gescheitert":
        gruende.append("Gegenseite mit großen Orders gescheitert")
    return ("A" if len(gruende) >= 2 else "B" if gruende else "C"), gruende


def session_spanne(kerzen: Sequence[tuple[datetime, float, float, float]], at: datetime) -> float | None:
    """Mittlere Spanne (Hoch - Tief) der letzten geschlossenen 15-Minuten-Blöcke vor ``at``, aus 1-Minuten-Kerzen."""
    bloecke: dict[datetime, list[float]] = {}
    for beginn, hoch, tief, _ in kerzen:
        start = beginn - timedelta(minutes=beginn.minute % 15, seconds=beginn.second, microseconds=beginn.microsecond)
        if start + BLOCK > at:
            continue
        b = bloecke.setdefault(start, [hoch, tief, set()])
        b[0], b[1] = max(b[0], hoch), min(b[1], tief)
        b[2].add(beginn.replace(second=0, microsecond=0))  # verschiedene Minuten zählen, Doppelte nicht
    voll = {k: v for k, v in bloecke.items() if len(v[2]) >= MIN_MINUTEN_JE_BLOCK}
    letzte = [voll[k][:2] for k in sorted(voll)][-BLOECKE:]
    if len(letzte) < MIN_BLOECKE:
        return None
    return sum(h - t for h, t in letzte) / len(letzte)


def ziel_zone(zonen: Sequence[Mapping[str, Any]] | None, seite: str, kurs: float, risiko: float) -> dict[str, Any] | None:
    """Naher Rand der nächsten großen Zone in Richtung, mindestens ``LAEUFER_MIN_ZIEL_R`` entfernt."""
    long = seite == "LONG"
    kandidaten = []
    for z in zonen or []:
        try:
            rand = float(z["low"] if long else z["high"])
        except (KeyError, TypeError, ValueError):
            continue
        weg = (rand - kurs) if long else (kurs - rand)
        if z.get("strength") in GROSS and weg >= LAEUFER_MIN_ZIEL_R * risiko:
            kandidaten.append((weg, rand, z))
    if not kandidaten:
        return None
    weg, rand, z = min(kandidaten, key=lambda k: k[0])
    return {"preis": round(rand, 2), "r": round(weg / risiko, 2), "labels": list(z.get("labels") or [])[:4],
            "staerke": z.get("strength")}


def eroeffnen(besuch: Mapping[str, Any], seite: str, kurs: float, spanne: float | None,
              zonen: Sequence[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    long = seite == "LONG"
    try:
        extrem = float(besuch.get("tief" if long else "hoch", besuch["low" if long else "high"]))
    except (KeyError, TypeError, ValueError):
        return None
    stop = extrem * (1 - zu.STOP_PUFFER) if long else extrem * (1 + zu.STOP_PUFFER)
    abstand = max(abs(kurs - stop), kurs * zu.MIN_STOP, spanne or 0.0)
    if abstand <= 0:
        return None
    stop = kurs - abstand if long else kurs + abstand
    vor = 1 if long else -1
    kosten_preis = 2 * zu.KOSTEN_JE_SEITE * kurs
    stufe, gruende = note(besuch)
    ziel = ziel_zone(zonen, seite, kurs, abstand)
    basis = {"richtung": seite, "einstieg": round(kurs, 2), "risiko": round(abstand, 2)}
    return {
        "id": hashlib.sha256(zu.kennung(besuch).encode()).hexdigest()[:12], "ruleset": RULESET, **basis,
        "stop": round(stop, 2), "session_spanne": None if spanne is None else round(spanne, 2), "note": stufe, "gruende": gruende,
        "zone": {"low": besuch.get("low"), "high": besuch.get("high"), "labels": list(besuch.get("labels") or []),
                 "staerke": besuch.get("strength")},
        "ziel_zone": ziel, "status": "OFFEN",
        "fest": {**basis, "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2),
                 "ziele": [round(kurs + vor * FEST_Z1_R * abstand, 2), round(kurs + vor * FEST_Z2_R * abstand, 2)]},
        "laeufer": {**basis, "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2),
                    "ziel_1_preis": round(kurs + vor * LAEUFER_Z1_R * abstand, 2),
                    "einstand_kosten": round(kurs + vor * kosten_preis, 2),
                    "ziel_rest": None if ziel is None else ziel["preis"]},
        "nachziehen": {**basis, "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2), "bestes_r": 0.0,
                       "ziel_1_preis": round(kurs + vor * LAEUFER_Z1_R * abstand, 2),
                       "einstand_kosten": round(kurs + vor * kosten_preis, 2),
                       "ziel_rest": None if ziel is None else ziel["preis"]},
    }


def _r(bein: Mapping[str, Any], preis: float) -> float:
    return (1 if bein["richtung"] == "LONG" else -1) * (preis - bein["einstieg"]) / bein["risiko"]


def _zu(bein: dict[str, Any], brutto: float, preis: float, grund: str, at: datetime) -> None:
    bein.update(status="GESCHLOSSEN", geschlossen=zu._iso(at), ausstieg=round(preis, 2), grund=grund,
                brutto_r=round(brutto, 3), netto_r=round(brutto - zu._kosten_r(bein), 3))


def folgen_fest(bein: dict[str, Any], hoch: float, tief: float, schluss: float, at: datetime, start: datetime) -> None:
    if bein["status"] != "OFFEN" or at - start > timedelta(hours=FEST_STUNDEN):  # nach der Frist zählt keine Kerze mehr
        return
    bein["letzter_schluss"] = schluss  # nur Kerzen nach dem Einstieg und bis zur Frist
    long = bein["richtung"] == "LONG"
    teil = 0.5 * FEST_Z1_R if bein.get("ziel_1") else 0.0
    rest = 0.5 if bein.get("ziel_1") else 1.0
    if (tief <= bein["stop_aktiv"]) if long else (hoch >= bein["stop_aktiv"]):
        _zu(bein, teil + rest * _r(bein, bein["stop_aktiv"]), bein["stop_aktiv"], "EINSTAND" if bein.get("ziel_1") else "STOP", at)
        return
    erreicht = (lambda z: hoch >= z) if long else (lambda z: tief <= z)
    if not bein.get("ziel_1") and erreicht(bein["ziele"][0]):
        bein.update(ziel_1=zu._iso(at), stop_aktiv=bein["einstieg"])
        if (schluss <= bein["stop_aktiv"]) if long else (schluss >= bein["stop_aktiv"]):  # neuer Stop in derselben Minute
            _zu(bein, 0.5 * FEST_Z1_R + 0.5 * _r(bein, bein["stop_aktiv"]), bein["stop_aktiv"], "EINSTAND", at)
            return
    if bein.get("ziel_1") and erreicht(bein["ziele"][1]):
        _zu(bein, 0.5 * FEST_Z1_R + 0.5 * FEST_Z2_R, bein["ziele"][1], "ZIEL_2", at)
        return
    if at - start >= timedelta(hours=FEST_STUNDEN):
        _zu(bein, (0.5 * FEST_Z1_R if bein.get("ziel_1") else 0.0) + (0.5 if bein.get("ziel_1") else 1.0) * _r(bein, schluss),
            schluss, "ZEIT", at)


def _fest_brutto(bein: Mapping[str, Any], preis: float) -> float:
    return 0.5 * FEST_Z1_R + 0.5 * _r(bein, preis) if bein.get("ziel_1") else _r(bein, preis)


def _laeufer_brutto(bein: Mapping[str, Any], preis: float) -> float:
    if bein.get("ziel_1"):
        return DRITTEL * LAEUFER_Z1_R + (1 - DRITTEL) * _r(bein, preis)
    return _r(bein, preis)


def folgen_laeufer(bein: dict[str, Any], hoch: float, tief: float, schluss: float, at: datetime, start: datetime) -> None:
    if bein["status"] != "OFFEN" or at - start > timedelta(hours=LAEUFER_STUNDEN):  # nach der Frist zählt keine Kerze mehr
        return
    bein["letzter_schluss"] = schluss  # nur Kerzen nach dem Einstieg und bis zur Frist
    long = bein["richtung"] == "LONG"
    stop = bein["stop_aktiv"]
    if (tief <= stop) if long else (hoch >= stop):
        _zu(bein, _laeufer_brutto(bein, stop), stop, "EINSTAND" if bein.get("ziel_1") else "STOP", at)
        return
    erreicht = (lambda z: hoch >= z) if long else (lambda z: tief <= z)
    if not bein.get("ziel_1") and erreicht(bein["ziel_1_preis"]):
        bein.update(ziel_1=zu._iso(at), stop_aktiv=bein["einstand_kosten"])
        if (schluss <= bein["stop_aktiv"]) if long else (schluss >= bein["stop_aktiv"]):  # neuer Stop in derselben Minute
            _zu(bein, _laeufer_brutto(bein, bein["stop_aktiv"]), bein["stop_aktiv"], "EINSTAND", at)
            return
    if bein.get("ziel_1") and bein.get("ziel_rest") is not None and erreicht(bein["ziel_rest"]):
        _zu(bein, _laeufer_brutto(bein, bein["ziel_rest"]), bein["ziel_rest"], "ZIEL_ZONE", at)
        return
    if at - start >= timedelta(hours=LAEUFER_STUNDEN):
        _zu(bein, _laeufer_brutto(bein, schluss), schluss, "ZEIT", at)


def folgen_nachziehen(bein: dict[str, Any], hoch: float, tief: float, schluss: float, at: datetime, start: datetime) -> None:
    """Wie ``folgen_laeufer``; zusätzlich zieht der Stop ab ``NACHZIEH_AB_R`` mit ``NACHZIEH_ABSTAND_R`` hinter dem besten Kurs nach."""
    if bein["status"] != "OFFEN" or at - start > timedelta(hours=LAEUFER_STUNDEN):
        return
    vorher = bein["stop_aktiv"]
    folgen_laeufer(bein, hoch, tief, schluss, at, start)
    if bein["status"] != "OFFEN":
        if bein.get("grund") == "EINSTAND" and vorher != bein.get("einstand_kosten"):
            bein["grund"] = "NACHGEZOGEN"  # alter, schon nachgezogener Stop getroffen
        return
    long = bein["richtung"] == "LONG"
    bestes = max(float(bein.get("bestes_r") or 0.0), _r(bein, hoch if long else tief))
    bein["bestes_r"] = round(bestes, 3)
    if bestes < NACHZIEH_AB_R:
        return
    neu = bein["einstieg"] + (1 if long else -1) * (bestes - NACHZIEH_ABSTAND_R) * bein["risiko"]
    if (neu > bein["stop_aktiv"]) if long else (neu < bein["stop_aktiv"]):
        bein["stop_aktiv"] = round(neu, 2)
        if (schluss <= neu) if long else (schluss >= neu):  # neuer Stop in derselben Minute schon unterschritten
            _zu(bein, _laeufer_brutto(bein, bein["stop_aktiv"]), bein["stop_aktiv"], "NACHGEZOGEN", at)


def lage_kippt(bein: dict[str, Any], jetzt: str, kurs: tuple[datetime, float] | None, at: datetime) -> None:
    """Läufer schließen, wenn die Lage nicht mehr in seine Richtung zeigt: frischer Kurs, Zeit des Schritts (nicht früher)."""
    if bein["status"] != "OFFEN" or jetzt == bein["richtung"] or kurs is None:
        return
    _zu(bein, _laeufer_brutto(bein, kurs[1]), kurs[1], "LAGE_KIPPT", at)


def frist(bein: dict[str, Any], start: datetime, stunden: int, at: datetime, brutto: Any) -> None:
    """Frist abgelaufen ohne passende Kerze: Schluss zum letzten verarbeiteten Kurs nach dem Einstieg und bis zur Frist
    (im Bein gespeichert, unabhängig vom Kerzenfenster); ohne jeden solchen Kurs zum Einstieg, als Grund vermerkt."""
    ende = start + timedelta(hours=stunden)
    if bein["status"] != "OFFEN" or at < ende:
        return
    letzter = bein.get("letzter_schluss")
    preis, grund = (float(letzter), "ZEIT") if letzter is not None else (bein["einstieg"], "ZEIT_OHNE_KURS")
    _zu(bein, brutto(bein, preis), preis, grund, ende)


def _these(trade: dict[str, Any], art: str, besuch: Mapping[str, Any], seite: str, kurs: tuple[datetime, float] | None,
           at: datetime) -> None:
    """Neues Signal am laufenden Trade vermerken (nur Erklärung, keine Handlung; ein kaputter Besuch darf den Schritt
    nie abbrechen, Codex-Prüfung 15.12. Runde 2)."""
    try:
        stufe, gruende = note(besuch)
        eintrag = {"zeit": zu._iso(at), "art": art, "richtung": seite, "kurs": None if kurs is None else round(kurs[1], 2),
                   "note": stufe, "gruende": gruende, "zone": {"low": besuch.get("low"), "high": besuch.get("high"),
                                                              "labels": list(besuch.get("labels") or [])[:4]}}
    except Exception:  # noqa: BLE001 - nur Erklärung
        return
    if not isinstance(trade.get("these"), list):  # fehlend oder kaputt gespeichert
        trade["these"] = []
    trade["these"].append(eintrag)
    del trade["these"][:-MAX_THESE]




def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "bilder": [], "zaehler": {}, "verarbeitet": []}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    stand = zu.laden(path)  # gleiche Behandlung kaputter Dateien (nach .bak, nicht still überschreiben)
    if stand.get("schema") != SCHEMA:
        stand = {**_leer(), **{k: v for k, v in stand.items() if k in ("seit",)}}
    for key, wert in _leer().items():
        stand.setdefault(key, wert)
        if not isinstance(stand[key], type(wert)):
            _sichern(Path(path))
            return _leer()
    return stand


def _sichern(ziel: Path) -> None:
    """Strukturell kaputte Datei (z. B. trades null) nach .bak, nicht still überschreiben."""
    try:
        os.replace(ziel, ziel.with_suffix(ziel.suffix + f".{os.getpid()}.bak"))
    except OSError:
        pass


def satz(jetzt: str, view: Mapping[str, Any] | None) -> str:
    view = view or {}
    hier = view.get("here")
    teile = [f"Lage {jetzt}"]
    if hier:
        teile.append(f"am Kurs Zone {hier.get('low')}–{hier.get('high')} ({hier.get('strength')})")
    zonen = view.get("all") or []
    kurs = view.get("price")
    if hier:  # die Zone am Kurs ist nicht zugleich die nächste
        zonen = [z for z in zonen if (z.get("low"), z.get("high")) != (hier.get("low"), hier.get("high"))]
    if kurs is not None:
        oben = [z for z in zonen if z.get("strength") in GROSS and float(z.get("low", 0)) > kurs]
        unten = [z for z in zonen if z.get("strength") in GROSS and float(z.get("high", 0)) < kurs]
        if oben:
            teile.append(f"nächste große Zone oben ab {min(float(z['low']) for z in oben):.0f}")
        if unten:
            teile.append(f"unten ab {max(float(z['high']) for z in unten):.0f}")
    return ", ".join(teile) + "."


def _bild(stand: dict[str, Any], jetzt: str, view: Mapping[str, Any] | None, at: datetime) -> None:
    bilder = stand.setdefault("bilder", [])
    if bilder and bilder[-1]["lage"] == jetzt and at - zu._zeit(bilder[-1]["zeit"]) < BILD_ABSTAND:
        return
    bilder.append({"zeit": zu._iso(at), "lage": jetzt, "satz": satz(jetzt, view)})
    del bilder[:-MAX_BILDER]


def schritt(stand: dict[str, Any], besuche: Sequence[Mapping[str, Any]], kerzen: Sequence[Mapping[str, Any]] | None,
            at: datetime, trend: Mapping[str, Any] | None = None, view: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Rein: laufende Trades Minute für Minute weiterführen, Lage prüfen, dann neue Besuche werten."""
    liste = zu._kerzen(kerzen)
    # gespeicherte Zeiten haben ganze Sekunden: aufrunden, damit nichts vor dem Schritt liegt (Codex-Prüfung 2)
    schritt_zeit = at + timedelta(microseconds=(1_000_000 - at.microsecond) % 1_000_000)
    geschlossen = [k for k in liste if k[0] + zu.MINUTE <= at]  # nur fertige Minuten für Docht und Session-Spanne
    jetzt = lage(trend)
    kurs = zu.letzter_kurs(liste, at)
    sicher = bekannt(trend)
    stand["lage_unbekannt"] = not sicher  # das letzte Bild ist dann alt, nicht der Stand von jetzt
    if sicher:
        _bild(stand, jetzt, view, at)
    for trade in stand["trades"]:
        nach = trade.get("nachziehen")
        nach_offen = isinstance(nach, dict) and nach.get("status") == "OFFEN"
        if trade["status"] != "OFFEN" and not nach_offen:
            continue
        start = zu._zeit(trade["eroeffnet"])
        ab = zu._zeit(trade.get("geprueft_bis") or trade["eroeffnet"])
        fenster = [k for k in liste if k[0] >= ab and k[0] + zu.MINUTE <= at]
        for beginn, hoch, tief, schluss in fenster:
            folgen_fest(trade["fest"], hoch, tief, schluss, beginn + zu.MINUTE, start)
            folgen_laeufer(trade["laeufer"], hoch, tief, schluss, beginn + zu.MINUTE, start)
            if nach_offen:
                folgen_nachziehen(nach, hoch, tief, schluss, beginn + zu.MINUTE, start)
        if fenster:
            trade["geprueft_bis"] = zu._iso(fenster[-1][0] + zu.MINUTE)
        frist(trade["fest"], start, FEST_STUNDEN, at, _fest_brutto)
        frist(trade["laeufer"], start, LAEUFER_STUNDEN, at, _laeufer_brutto)
        if sicher:
            lage_kippt(trade["laeufer"], jetzt, kurs, schritt_zeit)
        if nach_offen:
            frist(nach, start, LAEUFER_STUNDEN, at, _laeufer_brutto)
            if sicher:
                lage_kippt(nach, jetzt, kurs, schritt_zeit)
        if trade["fest"]["status"] != "OFFEN" and trade["laeufer"]["status"] != "OFFEN":
            trade["status"] = "GESCHLOSSEN"
    fertig = list(stand.get("verarbeitet") or [])
    zaehler = stand.setdefault("zaehler", {})
    zonen = (view or {}).get("all") or []
    for besuch in zu.neue_besuche(stand, besuche):
        fertig.append(zu.kennung(besuch))
        seite = richtung(besuch)
        if not seite:
            continue
        for offen in stand["trades"]:  # Gegensignal an jedem offenen Trade der anderen Richtung (nur Erklärung)
            if offen.get("status") == "OFFEN" and offen.get("richtung") != seite:
                _these(offen, "gegensignal", besuch, seite, kurs, schritt_zeit)
        if jetzt == "NEUTRAL":
            zaehler["ohne_lage"] = zaehler.get("ohne_lage", 0) + 1
            continue
        if seite != jetzt:
            zaehler["gegen_lage"] = zaehler.get("gegen_lage", 0) + 1
            continue
        stufe, _ = note(besuch)
        if stufe == "C":
            zaehler["note_c"] = zaehler.get("note_c", 0) + 1
            continue
        zaehler[seite] = zaehler.get(seite, 0) + 1
        voll = zu.mit_dochten(besuch, geschlossen)
        neu = eroeffnen(voll, seite, kurs[1] if kurs else float(besuch.get("exit_price") or 0),
                        session_spanne(geschlossen, at), zonen)
        if not neu:
            continue
        # Einstieg zur Zeit des Schritts, der Besuchsende, Lage und Ziel-Zone kennt; Kurs = letzter fertiger 1m-Schluss
        neu.update(eroeffnet=zu._iso(schritt_zeit), kurs_zeit=zu._iso(kurs[0]) if kurs else None,
                   signal_zeit=besuch.get("closed_at"), lage=jetzt, these=[],
                   trend={k: {"richtung": ((trend or {}).get(k) or {}).get("richtung"), "ema": ((trend or {}).get(k) or {}).get("ema")}
                          for k in ("tag", "h4")}, besuch={"von": besuch.get("from"), "hoch": voll.get("hoch"), "tief": voll.get("tief")})
        neu["geprueft_bis"] = neu["eroeffnet"]
        grund = None
        if kurs is None:
            grund = "kein frischer 1-Minuten-Kurs zum Einstieg"
        elif (view or {}).get("price_stale"):
            grund = "Level-Übersicht meldet veralteten Kurs"
        elif not zu.ende_bestaetigt(besuch, kurs[1]):
            grund = "frischer Kurs bestätigt das Ende des Besuchs nicht"
        else:
            laufend = [t for t in stand["trades"] if t["status"] == "OFFEN" and t["richtung"] == seite and t["laeufer"]["status"] == "OFFEN"]
            if laufend:
                grund = "schon ein laufender Lagebild-Trade in dieser Richtung"
                _these(laufend[-1], "bestaetigt", besuch, seite, kurs, schritt_zeit)  # These prüfen, Eintrag bleibt wie bisher
        if grund:
            neu.update(status="UEBERSPRUNGEN", grund=grund)
            neu["fest"]["status"] = neu["laeufer"]["status"] = neu["nachziehen"]["status"] = "UEBERSPRUNGEN"
        stand["trades"].append(neu)
    stand["verarbeitet"] = fertig[-zu.MAX_VERARBEITET:]
    stand["trades"] = stand["trades"][-zu.MAX_TRADES:]
    stand["updated_at"] = zu._iso(schritt_zeit)
    return stand


def _fingerabdruck(stand: Mapping[str, Any]) -> str:
    teil = {k: v for k, v in stand.items() if k != "updated_at"}
    return hashlib.sha256(json.dumps(teil, sort_keys=True, default=str).encode()).hexdigest()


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
    vorher = _fingerabdruck(stand)
    stand = schritt(stand, besuche, kerzen, at, trend, view)
    if _fingerabdruck(stand) != vorher or not Path(path).exists():  # nur schreiben, wenn sich etwas geändert hat
        zu._speichern(stand, Path(path))
    return stand


def nur_bild(path: Path | str, view: Mapping[str, Any], trend: Mapping[str, Any] | None = None) -> bool:
    """Papier-Pause: nur das Lagebild fortschreiben (Analyse), kein Trade wird eröffnet, verfolgt oder geschlossen."""
    if not view.get("as_of"):
        return False
    stand = laden(path)
    sicher = bekannt(trend) and not view.get("price_stale")  # steht der Kursfeed, ist die Lage alt, nicht der Stand von jetzt
    vorher = len(stand["bilder"]), stand["bilder"][-1:], bool(stand.get("lage_unbekannt"))
    stand["lage_unbekannt"] = not sicher  # das letzte Bild ist dann alt, nicht der Stand von jetzt
    if sicher:
        _bild(stand, lage(trend), view, zu._zeit(view["as_of"]))
    if (len(stand["bilder"]), stand["bilder"][-1:], bool(stand["lage_unbekannt"])) == vorher:
        return False
    zu._speichern(stand, Path(path))
    return True


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    zu_ende = [t for t in (stand or {}).get("trades") or [] if t.get("laeufer", {}).get("status") == "GESCHLOSSEN"]

    def gruppe(ts: Sequence[Mapping[str, Any]], art: str) -> dict[str, Any]:
        netto = [float(t[art]["netto_r"]) for t in ts if t[art].get("netto_r") is not None]
        return {"n": len(netto), "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
                "gewinner": sum(1 for x in netto if x > 0)}

    beide = [t for t in zu_ende if t.get("fest", {}).get("status") == "GESCHLOSSEN"]
    laeufer, fest = gruppe(beide, "laeufer"), gruppe(beide, "fest")
    alle = gruppe(zu_ende, "laeufer")
    bestanden = None
    if len(beide) >= URTEIL_AB:
        bestanden = laeufer["summe_r"] > fest["summe_r"] and laeufer["summe_r"] > 0
    paare = [t for t in (stand or {}).get("trades") or [] if t.get("laeufer", {}).get("status") == "GESCHLOSSEN"
             and (t.get("nachziehen") or {}).get("status") == "GESCHLOSSEN"]
    nachziehen = {"n": len(paare), "nachziehen": gruppe(paare, "nachziehen"), "laeufer": gruppe(paare, "laeufer"),
                  "offen": sum(1 for t in (stand or {}).get("trades") or [] if (t.get("nachziehen") or {}).get("status") == "OFFEN")}
    letztes = ((stand or {}).get("bilder") or [None])[-1]
    return {"ruleset": RULESET, "alle": alle, "vergleich": {"n": len(beide), "laeufer": laeufer, "fest": fest},
            "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN"),
            "zaehler": dict((stand or {}).get("zaehler") or {}), "urteil_ab": URTEIL_AB, "bestanden": bestanden,
            "lagebild": letztes, "nachziehen": nachziehen}


def render(b: Mapping[str, Any]) -> list[str]:
    out = []

    def z(x: Any) -> str:
        return f"{x or 0:+.2f}".replace(".", ",")

    if b.get("lagebild"):
        out.append(f"Lagebild: {b['lagebild']['satz']}")
    v = b.get("vergleich") or {}
    if v.get("n") or b.get("offen"):
        out.append(f"Lagebild-Trades (Papier-Schatten): {v.get('n', 0)} geschlossen (offen {b.get('offen', 0)}); "
                   f"Läufer bis Zone {z((v.get('laeufer') or {}).get('summe_r'))} R, fest 1,5/3 R "
                   f"{z((v.get('fest') or {}).get('summe_r'))} R nach Kosten.")
        if (v.get("n") or 0) < b.get("urteil_ab", URTEIL_AB):
            out.append(f"- Ein Urteil gibt es erst ab {b.get('urteil_ab', URTEIL_AB)} Trades; an anderen Trades ändert der Schatten nichts.")
    n = b.get("nachziehen") or {}
    if n.get("n") or n.get("offen"):
        out.append(f"- Nachziehender Stop (ab 3 R, 1,5 R Abstand): {n.get('n', 0)} geschlossen (offen {n.get('offen', 0)}); "
                   f"nachgezogen {z((n.get('nachziehen') or {}).get('summe_r'))} R, Läufer {z((n.get('laeufer') or {}).get('summe_r'))} R.")
    return out
