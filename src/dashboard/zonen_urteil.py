"""Zonen-Urteil (Uzi 07.12.2026): Zonen lesen und daraus eine Papier-Entscheidung treffen. Nur Papier, kein Echtgeld.

Uzis Beispiel vom 07.12.: Der Kurs lief zweimal von unten an 48.000 (Tageshoch, viele große Käufe), kam nicht durch
und schloss zurück darunter. Die Käufer waren gescheitert, darauf folgte ein Short bis 47.300.

Regel ``zonen-urteil/1`` (vorab festgelegt, nicht nachstellen):

- Am Ende jedes Zonenbesuchs (Besuchs-Protokoll der Level-Übersicht) gibt es ein Urteil:
  ``gescheitert`` = die Seite, die in die Zone drückte, kam mit großen Orders (mindestens doppelt so viel wie die
  Gegenseite) und die Zone hielt trotzdem; ``gehalten`` = die Zone hielt ohne diesen Druck; ``durchbrochen`` = der Kurs
  ging durch.
- Nur ``gescheitert`` eröffnet einen Papier-Trade gegen die gescheiterte Seite: von unten gescheitert = SHORT,
  von oben gescheitert = LONG. Einstieg zum Kurs beim Verlassen der Zone (Taker), Stop hinter dem weitesten Punkt
  des Besuchs plus 0,1 % (mindestens 0,25 % vom Einstieg), Ziel 1 bei 1,5 R (halbe Position, danach Stop auf
  Einstieg), Ziel 2 bei 3 R, höchstens 24 Stunden. Kosten 0,05 % je Seite plus 0,02 % Schlupf je Seite.
- Höchstens ein offener Trade je Richtung. Mitgeschrieben werden die Linien der Zone (z. B. 1D High) und ob eine
  Tages-, Wochen- oder Monatslinie darin liegt; ausgewertet wird das erst mit genug Trades.
- Urteil über die Regel erst nach 30 geschlossenen Trades; nichts wird vorher verändert.
- Ohne Orderflow-Daten am Besuch heißt das Urteil ``ohne_daten`` (kein Trade). Gezählt werden nur Besuche, die nach dem
  Start der Datei endeten; jeder Besuch genau einmal (Kennung in ``verarbeitet``), auch wenn ein Schritt ausfiel.
- Einstieg (1.1, Hinweis Zeitprüfung 07.12.): Schlusskurs der letzten geschlossenen 1-Minuten-Kerze beim Schritt, der den
  Besuch beendet (höchstens 3 Minuten alt), Einstiegszeit = Schluss dieser Kerze. Nicht der Schluss der 30m-Kerze, der
  bis zu 30 Minuten alt sein kann. Ohne frische 1-Minuten-Kerze kein Trade (``UEBERSPRUNGEN``).
- Hoch/Tief für Stop und Ziele kommen nur aus geschlossenen 1-Minuten-Kerzen, die nach dem Einstieg begannen (kein Blick
  zurück vor den Einstieg); der weiteste Punkt des Besuchs nimmt die Dochte der Kerzen während des Besuchs mit.
- Datenschutz (1.2, Uzi 08.12., Issue #482 P0): Ein Besuch, dessen Ende nur auf einem veralteten Kurs beruht, ergibt keinen
  Trade. Der frische 1-Minuten-Kurs muss das Ende bestätigen (jenseits von Zone plus Puffer auf der Ausgangsseite), und die
  Level-Übersicht darf ihren Kurs nicht als veraltet melden. Sonst ``UEBERSPRUNGEN`` mit Grund. Einstieg, Stop, Ziele und
  Urteil sind unverändert; Trades aus 1.1 behalten ihre Kennung, die Bilanz weist sie je Version aus.
- Nur Beobachtung (1.3, Uzi/Co-Leitung 08.12., Issue #482): Ein Urteil mit spätem Einstieg (Einstieg mehr als 0,5 R
  oder 0,3 % jenseits der Zone) oder dünnem Volumen (große Orders der drückenden Seite unter 300 BTC) wird kein Trade,
  sondern ``BEOBACHTUNG``: gleiche Preise, gleich weiterverfolgt (Schatten), am Ende ``BEOBACHTET`` mit R, getrennt
  gezählt, nie in der Bilanz der Trades. So zeigt sich später, ob der Filter Verluste spart oder Gewinner kostet.
  Die Schwellen sind NICHT vorab festgelegt: Startwerte, an einem echten Fall gewählt (LONG 08.12. 00:32, −1,1 R; Prüfung
  P41). Je Richtung läuft höchstens eine Beobachtung (wie bei Trades), damit dieselbe Bewegung im Schatten nicht
  mehrfach zählt; jeder Grund steht als Kennung in ``schwaechen`` (``SPAETER_EINSTIEG``, ``DUENNES_VOLUMEN``).
- Band (1.4, Uzi 10.12. "go band"): Gezählt werden die Orders nicht mehr nur genau in der Zone, sondern in einem Band von
  0,25 % des Kurses um die Zone (``orderflow_band`` der Level-Übersicht 1.3). Anlass: 51.100 am 09.12. (nPOC-Short nur
  beobachtet, 73 BTC in der Zone, im Band viel mehr) und Linien-Zonen ohne Breite, die fast immer ``ohne_daten`` waren.
  Besuche ohne Band-Zählung (ältere Protokolle) werden wie bisher gewertet. Schwellen (2:1, 300 BTC) unverändert, also
  am Band nicht neu geeicht; die Bilanz weist 1.4 getrennt aus (``je_version``).
  Dazu nur als Vermerk (Uzi 10.12. "go perp zonen"): große Orders vom Binance-Perp in Zone und Band (``perp_btc``),
  weil TIMs Footprint vom Spot kommt und am Perp ein Vielfaches lief. Entscheidet nichts.
- Signal-Akte (``signal_akte.py``): jeder Trade bekommt die gemessene Begründung und einen Verlauf (These wackelt / ungültig,
  Ziel, Ende). Die Akte beschreibt nur, sie ändert keinen Trade.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

RULESET = "zonen-urteil/1.4"
SCHEMA = "tim_zonen_urteil/1"
DEFAULT_PATH = Path("data/journal/tim_zonen_urteil.json")
UEBERGEWICHT = 2.0
STOP_PUFFER = 0.001
MIN_STOP = 0.0025
ZIEL_1_R, ZIEL_2_R = 1.5, 3.0
MAX_STUNDEN = 24
KOSTEN_JE_SEITE = 0.0005 + 0.0002
URTEIL_AB = 30
SPAET_R, SPAET_PCT = 0.5, 0.003
DUENN_BTC = 300.0
LAEUFT = ("OFFEN", "BEOBACHTUNG")
MAX_TRADES = 1000
MAX_VERARBEITET = 5000
MINUTE = timedelta(minutes=1)
MAX_KURS_ALTER = timedelta(minutes=3)
HTF = ("1D", "1W", "1M", "Daily", "Weekly", "Monthly", "Vortag", "Woche", "Monat")


def _zeit(wert: Any) -> datetime:
    moment = wert if isinstance(wert, datetime) else datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def urteil(besuch: Mapping[str, Any]) -> str | None:
    """gescheitert / gehalten / durchbrochen aus Ausgang und den großen Orders des ganzen Besuchs."""
    ausgang = besuch.get("outcome")
    if ausgang == "akzeptiert":
        return "durchbrochen"
    if ausgang != "abgelehnt" or besuch.get("geprueft") is False:  # nicht belegte Ablehnung: kein Urteil
        return None
    flow = besuch.get("orderflow")
    if not isinstance(flow, Mapping) or besuch.get("from") not in ("oben", "unten"):
        return "ohne_daten"
    oben = besuch.get("from") == "oben"  # von oben drücken Verkäufer, von unten Käufer
    eigen = float(flow.get("verkaeufe_gross_btc" if oben else "kaeufe_gross_btc") or 0)
    gegen = float(flow.get("kaeufe_gross_btc" if oben else "verkaeufe_gross_btc") or 0)
    return "gescheitert" if eigen > 0 and eigen >= UEBERGEWICHT * gegen else "gehalten"


def mit_band(besuch: Mapping[str, Any]) -> Mapping[str, Any]:
    """1.4: Besuch mit der Band-Zählung als ``orderflow``, wenn die Level-Übersicht sie mitgeschrieben hat (Schlüssel da)."""
    if "orderflow_band" not in besuch:
        return besuch
    out = {**besuch, "orderflow": besuch.get("orderflow_band"), "orderflow_eng": besuch.get("orderflow")}
    if out["orderflow"] is None:
        out.pop("orderflow")
    return out


def kennung(besuch: Mapping[str, Any]) -> str:
    return f"{besuch.get('opened_at')}|{besuch.get('closed_at')}|{besuch.get('low')}|{besuch.get('high')}"


def _kerzen(kerzen: Sequence[Mapping[str, Any]] | None) -> list[tuple[datetime, float, float, float]]:
    """(Beginn, Hoch, Tief, Schluss) je 1-Minuten-Kerze, nach Zeit sortiert; Kaputtes wird übersprungen."""
    out = []
    for k in kerzen or []:
        try:
            out.append((_zeit(k["open_time"]), float(k["high"]), float(k["low"]), float(k["close"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda k: k[0])


def letzter_kurs(kerzen: Sequence[tuple[datetime, float, float, float]], at: datetime) -> tuple[datetime, float] | None:
    """(Schlusszeit, Schluss) der letzten geschlossenen 1-Minuten-Kerze bis ``at``, wenn sie frisch genug ist."""
    fertig = [(b + MINUTE, c) for b, _, _, c in kerzen if b + MINUTE <= at]
    if not fertig or at - fertig[-1][0] > MAX_KURS_ALTER:
        return None
    return fertig[-1]


def mit_dochten(besuch: Mapping[str, Any], kerzen: Sequence[tuple[datetime, float, float]]) -> dict[str, Any]:
    """Weitester Punkt des Besuchs inklusive der Dochte aller Kerzen, die in den Besuch fallen."""
    out = dict(besuch)
    try:
        auf, zu = _zeit(besuch["opened_at"]), _zeit(besuch["closed_at"])
    except (KeyError, TypeError, ValueError):
        return out
    drin = [(h, t) for beginn, h, t, _ in kerzen if beginn + MINUTE > auf and beginn < zu]
    if drin:
        if "hoch" in out:
            out["hoch"] = max([float(out["hoch"])] + [h for h, _ in drin])
        if "tief" in out:
            out["tief"] = min([float(out["tief"])] + [t for _, t in drin])
    return out


def eroeffnen(besuch: Mapping[str, Any]) -> dict[str, Any] | None:
    """Papier-Trade aus einem gescheiterten Besuch, oder None."""
    if urteil(besuch) != "gescheitert":
        return None
    try:
        einstieg = float(besuch["exit_price"])
        short = besuch.get("from") == "unten"
        extrem = float(besuch.get("hoch" if short else "tief", besuch["high" if short else "low"]))
    except (KeyError, TypeError, ValueError):
        return None
    stop = extrem * (1 + STOP_PUFFER) if short else extrem * (1 - STOP_PUFFER)
    abstand = max(abs(stop - einstieg), einstieg * MIN_STOP)
    stop = einstieg + abstand if short else einstieg - abstand
    richtung = -1 if short else 1
    labels = [str(x) for x in besuch.get("labels") or []]
    flow = besuch.get("orderflow") or {}
    return {
        "id": hashlib.sha256(kennung(besuch).encode()).hexdigest()[:12], "ruleset": RULESET,
        "richtung": "SHORT" if short else "LONG", "eroeffnet": besuch.get("closed_at"),
        "einstieg": round(einstieg, 2), "stop": round(stop, 2), "risiko": round(abstand, 2),
        "ziele": [round(einstieg + richtung * ZIEL_1_R * abstand, 2), round(einstieg + richtung * ZIEL_2_R * abstand, 2)],
        "zone": {"low": besuch.get("low"), "high": besuch.get("high"), "labels": labels, "staerke": besuch.get("strength"),
                 "gewicht": besuch.get("weight"), "htf": any(any(t in label for t in HTF) for label in labels)},
        "gescheitert": "Käufer" if short else "Verkäufer",
        "grosse_orders_btc": {"kaeufe": flow.get("kaeufe_gross_btc"), "verkaeufe": flow.get("verkaeufe_gross_btc")},
        "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2), "geprueft_bis": besuch.get("closed_at"),
        **({"band": besuch.get("band")} if "orderflow_eng" in besuch else {}),
        **({"perp_btc": perp_vermerk(besuch)} if "orderflow_perp" in besuch else {}),
    }


def perp_vermerk(besuch: Mapping[str, Any]) -> dict[str, Any]:
    """Große Perp-Orders (Käufe/Verkäufe in BTC) schmal und im Band; nur Vermerk."""
    out = {}
    for name, key in (("zone", "orderflow_perp"), ("band", "orderflow_perp_band")):
        flow = besuch.get(key) or {}
        out[name] = {"kaeufe": flow.get("kaeufe_gross_btc"), "verkaeufe": flow.get("verkaeufe_gross_btc")}
    return out


def _r(trade: Mapping[str, Any], preis: float) -> float:
    richtung = 1 if trade["richtung"] == "LONG" else -1
    return richtung * (preis - trade["einstieg"]) / trade["risiko"]


def _kosten_r(trade: Mapping[str, Any]) -> float:
    return 2 * KOSTEN_JE_SEITE * trade["einstieg"] / trade["risiko"]


def _schliessen(trade: dict[str, Any], preis: float, grund: str, at: datetime) -> None:
    rest = _r(trade, preis)
    brutto = 0.5 * ZIEL_1_R + 0.5 * rest if trade.get("ziel_1") else rest
    trade.update(status="GESCHLOSSEN" if trade["status"] == "OFFEN" else "BEOBACHTET", geschlossen=_iso(at), ausstieg=round(preis, 2), grund=grund,
                 brutto_r=round(brutto, 3), netto_r=round(brutto - _kosten_r(trade), 3))


def folgen(trade: dict[str, Any], hoch: float, tief: float, schluss: float, at: datetime) -> None:
    """Ein Schritt mit dem Hoch/Tief seit dem letzten Schritt. Stop vor Ziel, wenn beides im selben Schritt liegt."""
    if trade["status"] not in LAEUFT:
        return
    long = trade["richtung"] == "LONG"
    stop = trade["stop_aktiv"]
    if (tief <= stop) if long else (hoch >= stop):
        _schliessen(trade, stop, "STOP" if not trade.get("ziel_1") else "EINSTAND", at)
        return
    erreicht = (lambda z: hoch >= z) if long else (lambda z: tief <= z)
    if not trade.get("ziel_1") and erreicht(trade["ziele"][0]):
        trade["ziel_1"] = _iso(at)
        trade["stop_aktiv"] = trade["einstieg"]
    if trade.get("ziel_1") and erreicht(trade["ziele"][1]):
        _schliessen(trade, trade["ziele"][1], "ZIEL_2", at)
        return
    if at - _zeit(trade["eroeffnet"]) >= timedelta(hours=MAX_STUNDEN):
        _schliessen(trade, schluss, "ZEIT", at)


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "urteile": {}, "verarbeitet": []}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    """Stand laden; eine kaputte Datei wird nach .bak verschoben statt still überschrieben."""
    ziel = Path(path)
    if not ziel.is_file():
        return _leer()
    try:
        stand = json.loads(ziel.read_text(encoding="utf-8"))
    except ValueError:
        stand = None
    if not isinstance(stand, dict):
        try:
            os.replace(ziel, ziel.with_suffix(ziel.suffix + f".{os.getpid()}.bak"))
        except OSError:
            pass
        return _leer()
    for key, wert in _leer().items():
        stand.setdefault(key, wert)
    return stand


def _speichern(stand: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(stand, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def neue_besuche(stand: Mapping[str, Any], besuche: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Besuche, die nach dem Start endeten und noch nicht verarbeitet sind (holt ausgefallene Schritte nach)."""
    seit = stand.get("seit")
    fertig = set(stand.get("verarbeitet") or [])
    out = []
    for besuch in besuche:
        try:
            if seit and _zeit(besuch["closed_at"]) < _zeit(seit):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if kennung(besuch) not in fertig:
            out.append(besuch)
    return out


def ende_bestaetigt(besuch: Mapping[str, Any], kurs: float) -> bool:
    """Steht der frische Kurs dort, wo der Besuch endete (jenseits von Zone plus Puffer auf der Ausgangsseite)?

    Ohne Puffer oder Ausgangsseite im Besuch (ältere Protokolle) gilt das Ende als bestätigt."""
    try:
        pad, low, high = float(besuch["pad"]), float(besuch["low"]), float(besuch["high"])
    except (KeyError, TypeError, ValueError):
        return True
    seite = besuch.get("left") or besuch.get("from")
    if seite == "oben":
        return kurs > high + pad
    if seite == "unten":
        return kurs < low - pad
    return True


SCHWAECHE_KENNUNG = {"später Einstieg": "SPAETER_EINSTIEG", "dünnes Volumen": "DUENNES_VOLUMEN"}


def schwaechen(besuch: Mapping[str, Any], trade: Mapping[str, Any]) -> list[str]:
    """Gründe, ein Urteil nur zu beobachten (1.3): später Einstieg, dünnes Volumen (Text; Kennung über SCHWAECHE_KENNUNG)."""
    out = []
    long = trade["richtung"] == "LONG"
    try:
        rand = float(besuch["high"] if long else besuch["low"])
        abstand = (trade["einstieg"] - rand) if long else (rand - trade["einstieg"])
        if abstand > SPAET_R * trade["risiko"] or abstand > SPAET_PCT * trade["einstieg"]:
            out.append(f"später Einstieg ({abstand / trade['risiko']:.2f} R neben der Zone)")
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    flow = besuch.get("orderflow") or {}
    druck = float(flow.get("verkaeufe_gross_btc" if long else "kaeufe_gross_btc") or 0)
    if druck < DUENN_BTC:
        out.append(f"dünnes Volumen ({druck:.0f} BTC große Orders)")
    return out


def _akte(trade: dict[str, Any], besuch: Mapping[str, Any], kerzen: Sequence[Mapping[str, Any]] | None,
          trades: Mapping[str, Any] | None, stand: Mapping[str, Any], kurs_alter_s: float | None,
          trend: Mapping[str, Any] | None = None, kontext: Mapping[str, Any] | None = None) -> None:
    try:  # die Akte beschreibt nur; ein Fehler darin darf keinen Trade verhindern
        from src.dashboard import signal_akte
        trade["akte"] = signal_akte.anlegen(besuch, trade, kerzen, trades, stand, kurs_alter_s, trend)
    except Exception:  # noqa: BLE001
        trade["akte"] = None
    if kontext is not None and isinstance(trade.get("akte"), dict):
        try:  # Signal-Kontext (08.12.2026): sechs Lernpunkte, nur Vermerk, ändert keinen Trade
            from src.dashboard import signal_kontext
            trade["akte"]["kontext"] = signal_kontext.vermerk(trade, trade.get("eroeffnet"), kontext, trades)
        except Exception:
            logging.getLogger(__name__).warning("signal kontext failed", exc_info=True)


def _verfolgen(trade: dict[str, Any], kerzen: Sequence[Mapping[str, Any]] | None, trades: Mapping[str, Any] | None,
               at: datetime) -> None:
    if not isinstance(trade.get("akte"), dict):
        return
    try:
        from src.dashboard import signal_akte
        signal_akte.verfolgen(trade["akte"], trade, kerzen, trades, at)
    except Exception:
        logging.getLogger(__name__).warning("signal akte follow-up failed", exc_info=True)


def schritt(stand: dict[str, Any], geschlossen: Sequence[Mapping[str, Any]], preis: float,
            kerzen: Sequence[Mapping[str, Any]] | None, at: datetime, trades: Mapping[str, Any] | None = None,
            kurs_veraltet: bool = False, trend: Mapping[str, Any] | None = None,
            kontext: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Rein: offene Trades mit den Kerzen seit dem letzten Prüfpunkt weiterführen, dann neue Besuche werten."""
    liste = _kerzen(kerzen)
    for trade in stand["trades"]:
        if trade["status"] not in LAEUFT:
            continue
        ab = _zeit(trade.get("geprueft_bis") or trade["eroeffnet"])
        fenster = [k for k in liste if k[0] >= ab and k[0] + MINUTE <= at]  # nur geschlossene, nach dem Einstieg
        if fenster:
            for beginn, hoch, tief, schluss in fenster:  # Minute für Minute, damit Ziel 1 vor einem späteren Stop zählt
                folgen(trade, hoch, tief, schluss, beginn + MINUTE)
            trade["geprueft_bis"] = _iso(fenster[-1][0] + MINUTE)
        elif at - _zeit(trade["eroeffnet"]) >= timedelta(hours=MAX_STUNDEN + 1):
            # keine 1-Minuten-Kerzen mehr: nach der Frist zum letzten bekannten Kurs schließen
            folgen(trade, preis, preis, preis, at)
        _verfolgen(trade, kerzen, trades, at)
    fertig = list(stand.get("verarbeitet") or [])
    for besuch in geschlossen:
        schluessel = kennung(besuch)
        if schluessel in fertig:
            continue
        fertig.append(schluessel)
        besuch = mit_band(besuch)
        wort = urteil(besuch)
        if wort:
            stand["urteile"][wort] = stand["urteile"].get(wort, 0) + 1
        if wort != "gescheitert":
            continue
        kurs = letzter_kurs(liste, at)
        if kurs is None:
            neu = eroeffnen(mit_dochten(besuch, liste))
            if neu:
                neu.update(status="UEBERSPRUNGEN", grund="kein frischer 1-Minuten-Kurs zum Einstieg")
                stand["trades"].append(neu)
            continue
        neu = eroeffnen({**mit_dochten(besuch, liste), "exit_price": kurs[1]})
        if not neu:
            continue
        neu.update(eroeffnet=_iso(kurs[0]), geprueft_bis=_iso(kurs[0]), signal_zeit=besuch.get("closed_at"),
                   signal_kurs=besuch.get("exit_price"))
        try:
            neu["einstieg_verzug_s"] = round((kurs[0] - _zeit(besuch["closed_at"])).total_seconds())
        except (KeyError, TypeError, ValueError):
            pass
        if kurs_veraltet:
            neu.update(status="UEBERSPRUNGEN", grund="Level-Übersicht meldet veralteten Kurs")
        elif not ende_bestaetigt(besuch, kurs[1]):
            neu.update(status="UEBERSPRUNGEN", grund="frischer Kurs bestätigt das Ende des Besuchs nicht (alter Kurs?)")
        elif any(t["status"] == "OFFEN" and t["richtung"] == neu["richtung"] for t in stand["trades"]):
            neu.update(status="UEBERSPRUNGEN", grund="schon ein offener Trade in dieser Richtung")
        elif schwach := schwaechen(besuch, neu):
            codes = [SCHWAECHE_KENNUNG[k] for k in SCHWAECHE_KENNUNG if any(x.startswith(k) for x in schwach)]
            neu["schwaechen"] = codes
            if any(t["status"] == "BEOBACHTUNG" and t["richtung"] == neu["richtung"] for t in stand["trades"]):
                # wie bei Trades: je Richtung nur eine laufende Beobachtung, sonst zählt dieselbe Bewegung mehrfach
                neu.update(status="UEBERSPRUNGEN", grund="schon eine laufende Beobachtung in dieser Richtung")
            else:
                neu.update(status="BEOBACHTUNG", grund="nur Beobachtung: " + ", ".join(schwach))
        _akte(neu, mit_dochten(besuch, liste), kerzen, trades, stand, (at - kurs[0]).total_seconds(), trend, kontext)
        stand["trades"].append(neu)
    stand["verarbeitet"] = fertig[-MAX_VERARBEITET:]
    stand["trades"] = stand["trades"][-MAX_TRADES:]
    stand["updated_at"] = _iso(at)
    return stand


def _orderbuch_uebernehmen(stand: Mapping[str, Any], ordner: Path) -> int:
    """Orderbuch-Messungen (eigene Datei der Werkstatt, ``zonen-liquiditaet/2``) in offene Akten übernehmen."""
    datei = ordner / "tim_zonen_orderbuch.json"
    if not datei.is_file():
        return 0
    try:
        messungen = json.loads(datei.read_text(encoding="utf-8"))
        from src.dashboard import signal_akte
    except (ValueError, OSError, ImportError):
        return 0
    if not isinstance(messungen, dict):
        return 0
    zahl = 0
    for trade in stand.get("trades") or []:
        akte = trade.get("akte")
        if isinstance(akte, dict) and (akte.get("orderbuch") or {}).get("status") == "NICHT_GEMESSEN" and trade.get("id") in messungen:
            signal_akte.mit_orderbuch(akte, messungen[trade["id"]])
            zahl += 1
    return zahl


def update(path: Path | str, besuche: Sequence[Mapping[str, Any]], view: Mapping[str, Any],
           kerzen: Sequence[Mapping[str, Any]] | None, trades: Mapping[str, Any] | None = None,
           trend: Mapping[str, Any] | None = None, kontext: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Laufzeit-Haken: alle Besuche des Protokolls rein, hier wird ausgesucht, was neu ist.

    ``trend``: Trend-Vermerk für neue Akten (``signal_akte.trend``), nur beschreibend, ändert keinen Trade.
    ``kontext``: Quellen für den Signal-Kontext (``signal_kontext.quellen_aus_state``), ebenfalls nur Vermerk."""
    preis = view.get("price")
    if not isinstance(preis, (int, float)) or isinstance(preis, bool):
        return None
    stand = laden(path)
    at = _zeit(view["as_of"])
    if not stand.get("seit"):  # erster Lauf: alte Besuche zählen nicht, nur ab jetzt
        stand["seit"] = _iso(at)
        stand = schritt(stand, [], float(preis), kerzen, at)
        _speichern(stand, Path(path))
        return stand
    geaendert = _orderbuch_uebernehmen(stand, Path(path).parent)
    neu = neue_besuche(stand, besuche)
    if not neu and not any(t["status"] in LAEUFT for t in stand["trades"]):
        if geaendert:
            _speichern(stand, Path(path))
        return stand  # nichts zu tun, keine Schreibarbeit
    stand = schritt(stand, neu, float(preis), kerzen, at, trades, bool(view.get("price_stale")), trend, kontext)
    _speichern(stand, Path(path))
    return stand


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    trades = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]
    netto = [float(t["netto_r"]) for t in trades]
    beob = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "BEOBACHTET"]
    je_grund = {k: round(sum(float(t.get("netto_r") or 0) for t in beob if k in (t.get("schwaechen") or [])), 2)
                for k in SCHWAECHE_KENNUNG.values()}
    return {"beobachtet": len(beob), "beobachtet_summe_r": round(sum(float(t.get("netto_r") or 0) for t in beob), 2),
            "beobachtet_je_grund_r": je_grund,
            "geschlossen": len(trades), "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN"),
            "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
            "gewinner": sum(1 for x in netto if x > 0), "urteile": dict((stand or {}).get("urteile") or {}),
            "urteil_ab": URTEIL_AB, "je_version": _je_version(trades)}


def _je_version(trades: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for t in trades:
        zeile = out.setdefault(str(t.get("ruleset")), {"geschlossen": 0, "summe_r": 0.0})
        zeile["geschlossen"] += 1
        zeile["summe_r"] = round(zeile["summe_r"] + float(t.get("netto_r") or 0), 3)
    return out


def render(b: Mapping[str, Any]) -> list[str]:
    if not b.get("geschlossen") and not b.get("offen") and not b.get("urteile"):
        return []
    u = b.get("urteile") or {}
    out = [(f"Zonen-Urteil (Papier): Zonen gescheitert {u.get('gescheitert', 0)}, gehalten {u.get('gehalten', 0)}, "
            f"durchbrochen {u.get('durchbrochen', 0)}, ohne Orderflow-Daten {u.get('ohne_daten', 0)}.")]
    if b["geschlossen"]:
        summe = f"{b['summe_r']:+.2f}".replace(".", ",")
        out.append(f"- Papier-Trades: {b['geschlossen']} geschlossen, {b['gewinner']} im Plus, Summe {summe} R "
                   f"nach Kosten (offen {b['offen']}).")
    elif b.get("offen"):
        out.append(f"- Papier-Trades: {b['offen']} offen, noch keiner geschlossen.")
    if b.get("beobachtet"):
        summe = f"{b['beobachtet_summe_r']:+.2f}".replace(".", ",")
        out.append(f"- Nur beobachtet (später Einstieg oder dünnes Volumen): {b['beobachtet']}, zusammen {summe} R im Schatten.")
    if b["geschlossen"] < b["urteil_ab"]:
        out.append(f"- Ein Urteil über die Regel gibt es erst ab {b['urteil_ab']} Trades.")
    return out
