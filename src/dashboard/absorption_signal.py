"""Absorption und nPOC als Einstiegs-Signal (Uzi 09.12.2026: "du kannst die Trades besser sehen, wenn du die Absorption
besser siehst und auch einen nPOC als Signal nutzt"). Papier-Schatten, kein Echtgeld, ändert keinen anderen Trade.

Anlass 09.12.: BTC stieg von ~47.000 auf über 50.800. Uzi sah zweimal Absorption früher als TIM: 15:17 Ortszeit wurden
große Verkäufe bei ~49.380 aufgesaugt (491 BTC große Orders, davon 278 BTC Verkäufe), danach stieg der Kurs; später
955 BTC bei ~50.500, der Kurs fiel kurz darunter und wurde zurückgeholt. Das Zonen-Urteil sah beides nicht: es zählt
Orderflow nur genau in TIMs Zonen, die Großorders lagen daneben. Die Chart-Anzeige ``absorb-zone/1`` (PR #493,
``tapeVerdict`` in ``tim_chart.js``) sieht den ersten Fall, aber nur als Bild und ohne den Fall "zurückgeholt".

Regel ``absorption-signal/1`` (vorab festgelegt; Schwellen sind Startwerte, an den zwei Fällen vom 09.12. gewählt, also
kein Beleg; nichts wird vor 30 geschlossenen Trades nachgestellt):

- Daten: große Taker-Orders vom Binance-Perp (``perp_flow``, ab 100.000 USD) und geschlossene Perp-1m-Kerzen.
  Beides vom selben Markt, damit Orderpreis und Kerzenschluss zusammenpassen.
- Großorder-Zone: Orders der letzten ``FENSTER`` (90 Min), gruppiert in Preisstufen von ``STUFE_PCT`` (0,05 %, bei BTC
  25 USD). Eine Zone braucht mindestens ``MIN_ORDERS`` Orders; die aufgesaugte Seite (Verkäufe für LONG, Käufe für SHORT)
  braucht mindestens ``MIN_BTC`` BTC und mindestens ``MIN_ANTEIL`` der großen Orders der Zone.
- Verkäufer aufgesaugt (LONG; Käufer aufgesaugt = SHORT spiegelbildlich): ab der Kerze der letzten großen Verkaufsorder
  dieser Zone schließt keine fertige Kerze mehr als eine Stufe unter der Zone ("gehalten"). Neu gegenüber der Anzeige:
  ``zurueckgeholt`` = Schlüsse darunter sind erlaubt, wenn sie höchstens ``RUECK_PCT`` (0,3 %) unter der Zone bleiben
  und der Kurs binnen ``RUECK_KERZEN`` (10) Kerzen wieder auf oder über der Zone schließt. Bestätigt, sobald eine
  fertige Kerze mindestens ``WEG_STUFEN`` (5) Stufen über der Zone schließt, höchstens ``BINNEN`` (30) Kerzen nach der
  letzten großen Verkaufsorder.
- Einstieg nur, wenn die Bestätigungskerze die jüngste geschlossene Kerze ist (höchstens 3 Minuten alt): kein Einstieg
  rückwirkend. Einstieg = ihr Schluss (Taker). Stop unter dem tiefsten Tief seit der ersten großen Verkaufsorder der
  Zone minus 0,1 %, mindestens 0,25 % vom Einstieg. Ziel 1 bei 1,5 R (halbe Position, Stop auf Einstieg), Ziel 2 bei
  3 R, höchstens 24 Stunden, Kosten wie im Zonen-Urteil. Höchstens ein offener Trade je Richtung; jede Zone nur einmal.
- nPOC (unberührter Tages-POC aus der Level-Übersicht): vermerkt wird, ob ein nPOC in der Zone liegt (``an_npoc``,
  Abstand höchstens ``NPOC_NAH_PCT``) und welcher nPOC als nächster in Trade-Richtung liegt (``npoc_ziel``), und ob
  der Kurs ihn vor Ende erreicht. Das verändert keinen Einstieg; es wird nur getrennt gezählt.
- Ebenso vermerkt: ob eine Zone der Level-Übersicht an der Großorder-Zone liegt (``an_tim_zone``, gleicher Abstand).
- Urteil über die Regel erst ab 30 geschlossenen Trades; Gruppen ``gehalten`` / ``zurueckgeholt`` / ``an_npoc`` /
  ``an_tim_zone`` / ``mit_tagestrend`` sind Mehrfachtests einer Regel, also nur Hinweise, kein Beleg.
- Kontrolle am 09.12. (Nachspiel mit denselben Daten, aus denen die Schwellen stammen, also kein Beleg): die Regel löst
  oft aus (16 geschlossene Papier-Trades an einem Tag, Summe −2,85 R); Uzis Fall 49.380 wird als ``zurueckgeholt`` LONG
  erkannt (+2,07 R), der Fall 50.500 ebenfalls, dort lief aber schon ein LONG (übersprungen).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.dashboard import zonen_urteil as zu

RULESET = "absorption-signal/1"
SCHEMA = "tim_absorption_signal/1"
DEFAULT_PATH = Path("data/journal/tim_absorption_signal.json")
FENSTER = timedelta(minutes=90)
STUFE_PCT = 0.0005
MIN_ORDERS = 3
MIN_BTC = 150.0
MIN_ANTEIL = 0.4
TOL_STUFEN = 1
WEG_STUFEN = 5
BINNEN = 30
RUECK_PCT = 0.003
RUECK_KERZEN = 10
NPOC_NAH_PCT = 0.003
MAX_TRADES = 1000
MAX_ZONEN = 2000
Kerze = tuple[datetime, float, float, float]  # Beginn, Hoch, Tief, Schluss (geschlossene 1m-Kerze)


def stufe(preis: float) -> float:
    """Runde Stufengröße nahe ``STUFE_PCT`` vom Preis (1, 2, 2,5, 5 × 10^n), bei BTC um 50.000 also 25 USD.
    Die nächstliegende runde Zahl, damit die Stufe an einer Zehnerpotenz-Grenze nicht plötzlich doppelt so groß wird."""
    roh = max(1e-9, preis * STUFE_PCT)
    potenz = 10 ** math.floor(math.log10(roh))
    return min((s * potenz for s in (1, 2, 2.5, 5, 10)), key=lambda c: abs(math.log(c / roh)))


def kerzen(rows: Sequence[Mapping[str, Any]] | None) -> list[Kerze]:
    """Nur geschlossene Kerzen (``closed`` nicht False), sortiert; Kaputtes wird übersprungen."""
    out = []
    for k in rows or []:
        if k.get("closed") is False:
            continue
        try:
            out.append((zu._zeit(k["open_time"]), float(k["high"]), float(k["low"]), float(k["close"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda k: k[0])


def grosse_orders(store: Mapping[str, Any] | None, von: datetime, bis: datetime) -> list[tuple[datetime, float, float, int]]:
    """(Zeit, Preis, Menge, Seite) der großen Taker-Orders im Fenster; Seite +1 Kauf, -1 Verkauf."""
    out = []
    tage = {(von + timedelta(days=i)).date().isoformat() for i in range((bis - von).days + 2)}
    for tag in tage:
        for row in ((store or {}).get("bubbles") or {}).get(tag) or []:
            try:
                zeit = datetime.fromtimestamp(float(row[0]) / 1000, timezone.utc)
                preis, menge, seite = float(row[1]), float(row[2]), int(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if von <= zeit <= bis and seite in (1, -1):
                out.append((zeit, preis, menge, seite))
    return sorted(out)


def zonen(orders: Sequence[tuple[datetime, float, float, int]], schritt: float) -> list[dict[str, Any]]:
    """Großorder-Zonen je Preisstufe (wie die Chart-Ebene "tape"), mit Kauf/Verkauf und erster/letzter Order je Seite."""
    je: dict[int, dict[str, Any]] = {}
    for zeit, preis, menge, seite in orders:
        z = je.setdefault(round(preis / schritt), {"n": 0, "kauf": 0.0, "verkauf": 0.0, "summe": 0.0, "menge": 0.0,
                                                    "erste": {}, "letzte": {}})
        z["n"] += 1
        z["kauf" if seite > 0 else "verkauf"] += menge
        z["summe"] += preis * menge
        z["menge"] += menge
        z["erste"].setdefault(seite, zeit)
        z["letzte"][seite] = zeit
    return [{**z, "preis": z["summe"] / z["menge"]} for z in je.values() if z["n"] >= MIN_ORDERS and z["menge"] > 0]


def urteil(zone: Mapping[str, Any], liste: Sequence[Kerze], schritt: float, seite: int) -> dict[str, Any] | None:
    """Wurde ``seite`` (-1 = Verkäufer, +1 = Käufer) an der Zone aufgesaugt? Nur fertige Kerzen; None = nein/noch nicht."""
    menge = zone["verkauf"] if seite < 0 else zone["kauf"]
    if seite not in zone["letzte"] or menge < MIN_BTC or menge < MIN_ANTEIL * (zone["kauf"] + zone["verkauf"]):
        return None
    preis = zone["preis"]
    letzte = zone["letzte"][seite]
    start = next((i for i, k in enumerate(liste) if k[0] + zu.MINUTE > letzte), None)  # Kerze der letzten Order
    if start is None:
        return None
    hoch = seite < 0  # Verkäufer aufgesaugt: der Kurs soll hoch
    unter_seit: int | None = None
    zurueck = False
    for i in range(start, min(len(liste), start + BINNEN + 1)):
        schluss = liste[i][3]
        jenseits = schluss < preis - TOL_STUFEN * schritt if hoch else schluss > preis + TOL_STUFEN * schritt
        if jenseits:
            zu_weit = schluss < preis * (1 - RUECK_PCT) if hoch else schluss > preis * (1 + RUECK_PCT)
            unter_seit = i if unter_seit is None else unter_seit
            if zu_weit or i - unter_seit >= RUECK_KERZEN:
                return None  # die Angreifer kamen durch
            continue
        if unter_seit is not None:
            if (schluss >= preis) if hoch else (schluss <= preis):
                unter_seit, zurueck = None, True  # zurückgeholt
            elif i - unter_seit >= RUECK_KERZEN:
                return None
            else:
                continue
        if (schluss >= preis + WEG_STUFEN * schritt) if hoch else (schluss <= preis - WEG_STUFEN * schritt):
            return {"seite": seite, "bestaetigt": liste[i][0] + zu.MINUTE, "index": i,
                    "art": "zurueckgeholt" if zurueck else "gehalten"}
    return None


def _npoc_zonen(view: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    out = []
    for zone in (view or {}).get("all") or []:
        labels = [str(x) for x in zone.get("labels") or []]
        npoc = [x for x in labels if "nPOC" in x]
        if npoc:
            try:
                out.append({"low": float(zone["low"]), "high": float(zone["high"]), "labels": npoc})
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _nah(z: Mapping[str, Any], preis: float) -> bool:
    return z["low"] * (1 - NPOC_NAH_PCT) <= preis <= z["high"] * (1 + NPOC_NAH_PCT)


def zonen_vermerk(preis: float, view: Mapping[str, Any] | None) -> dict[str, Any]:
    """Liegt eine Zone der Level-Übersicht an der Großorder-Zone? Nur Vermerk (Uzis Stil: Zone vom Tag + Orderflow)."""
    labels: set[str] = set()
    for zone in (view or {}).get("all") or []:
        try:
            if _nah({"low": float(zone["low"]), "high": float(zone["high"])}, preis):
                labels.update(str(x) for x in zone.get("labels") or [])
        except (KeyError, TypeError, ValueError):
            continue
    return {"an_tim_zone": bool(labels), "tim_zone_labels": sorted(labels)}


def npoc_vermerk(preis: float, einstieg: float, long: bool, view: Mapping[str, Any] | None) -> dict[str, Any]:
    """nPOC an der Zone und nächster nPOC in Trade-Richtung (nur Vermerk, ändert den Trade nicht)."""
    alle = _npoc_zonen(view)
    nah = [z for z in alle if _nah(z, preis)]
    vorne = [z for z in alle if (z["low"] > einstieg if long else z["high"] < einstieg)]
    ziel = min(vorne, key=lambda z: abs((z["low"] if long else z["high"]) - einstieg)) if vorne else None
    return {"an_npoc": bool(nah), "npoc_labels": sorted({x for z in nah for x in z["labels"]}),
            "npoc_ziel": round(ziel["low"] if long else ziel["high"], 2) if ziel else None,
            "npoc_ziel_labels": ziel["labels"] if ziel else [], "npoc_erreicht": None}


def signal(zone: Mapping[str, Any], v: Mapping[str, Any], liste: Sequence[Kerze], schritt: float,
           view: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Papier-Trade aus einem bestätigten Urteil ``v`` (Einstieg am Schluss der Bestätigungskerze)."""
    long = v["seite"] < 0
    einstieg = liste[v["index"]][3]
    erste = zone["erste"][v["seite"]]
    seit = [k for k in liste[: v["index"] + 1] if k[0] + zu.MINUTE > erste]
    extrem = min(k[2] for k in seit) if long else max(k[1] for k in seit)
    stop = extrem * (1 - zu.STOP_PUFFER) if long else extrem * (1 + zu.STOP_PUFFER)
    abstand = max(abs(einstieg - stop), einstieg * zu.MIN_STOP)
    stop = einstieg - abstand if long else einstieg + abstand
    vor = 1 if long else -1
    kennung = f"{round(zone['preis'] / schritt)}|{v['seite']}|{zu._iso(erste)}"
    return {
        "id": hashlib.sha256(kennung.encode()).hexdigest()[:12], "ruleset": RULESET, "zone_kennung": kennung,
        "richtung": "LONG" if long else "SHORT", "art": v["art"], "eroeffnet": zu._iso(v["bestaetigt"]),
        "einstieg": round(einstieg, 2), "stop": round(stop, 2), "risiko": round(abstand, 2),
        "ziele": [round(einstieg + vor * zu.ZIEL_1_R * abstand, 2), round(einstieg + vor * zu.ZIEL_2_R * abstand, 2)],
        "zone": {"preis": round(zone["preis"], 2), "stufe": schritt, "orders": zone["n"], "kauf_btc": round(zone["kauf"], 1),
                 "verkauf_btc": round(zone["verkauf"], 1), "aufgesaugt": "Verkäufer" if long else "Käufer",
                 "erste_order": zu._iso(erste), "letzte_order": zu._iso(zone["letzte"][v["seite"]])},
        **zonen_vermerk(zone["preis"], view), **npoc_vermerk(zone["preis"], einstieg, long, view),
        "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2), "geprueft_bis": zu._iso(v["bestaetigt"]),
    }


def folgen(trade: dict[str, Any], liste: Sequence[Kerze], at: datetime) -> None:
    """Minute für Minute mit den geschlossenen Kerzen nach dem letzten Prüfstand; nPOC-Ziel nur vermerken."""
    if trade["status"] not in zu.LAEUFT:
        return
    ab = zu._zeit(trade["geprueft_bis"])
    fenster = [k for k in liste if k[0] >= ab and k[0] + zu.MINUTE <= at]
    long = trade["richtung"] == "LONG"
    for beginn, hoch, tief, schluss in fenster:
        ziel = trade.get("npoc_ziel")
        if ziel and not trade.get("npoc_erreicht") and ((hoch >= ziel) if long else (tief <= ziel)):
            trade["npoc_erreicht"] = zu._iso(beginn + zu.MINUTE)
        zu.folgen(trade, hoch, tief, schluss, beginn + zu.MINUTE)
        if trade["status"] not in zu.LAEUFT:
            break
    if fenster:
        trade["geprueft_bis"] = zu._iso(fenster[-1][0] + zu.MINUTE)


def _trend_lage(trend: Mapping[str, Any] | None, richtung: str) -> str:
    try:
        from src.dashboard.signal_akte import _mit_trend
        return _mit_trend((trend or {}).get("tag"), richtung)
    except Exception:  # noqa: BLE001
        return "unbekannt"


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "zonen": []}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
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


def schritt(stand: dict[str, Any], store: Mapping[str, Any] | None, rows: Sequence[Mapping[str, Any]] | None,
            at: datetime, view: Mapping[str, Any] | None = None, trend: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Rein: laufende Trades weiterführen, dann neue Bestätigungen werten (nur an der jüngsten geschlossenen Kerze)."""
    liste = [k for k in kerzen(rows) if k[0] + zu.MINUTE <= at]
    for trade in stand["trades"]:
        folgen(trade, liste, at)
    if not liste or at - (liste[-1][0] + zu.MINUTE) > zu.MAX_KURS_ALTER:
        stand["updated_at"] = zu._iso(at)
        return stand  # ohne frische Kerze keine Entscheidung (kein Einstieg auf altem Kurs)
    schritt_usd = stufe(liste[-1][3])
    gesehen = set(stand["zonen"])
    for zone in zonen(grosse_orders(store, at - FENSTER, at), schritt_usd):
        for seite in (-1, 1):
            v = urteil(zone, liste, schritt_usd, seite)
            if not v or v["index"] != len(liste) - 1:
                continue  # nur eine Bestätigung, die gerade jetzt passiert ist
            neu = signal(zone, v, liste, schritt_usd, view)
            if neu["zone_kennung"] in gesehen:
                continue
            gesehen.add(neu["zone_kennung"])
            stand["zonen"].append(neu["zone_kennung"])
            neu["trend_tag"] = _trend_lage(trend, neu["richtung"])
            if any(x["status"] == "OFFEN" and x["richtung"] == neu["richtung"] for x in stand["trades"]):
                neu.update(status="UEBERSPRUNGEN", grund="schon ein offener Absorptions-Trade in dieser Richtung")
            stand["trades"].append(neu)
    stand["zonen"] = stand["zonen"][-MAX_ZONEN:]
    stand["trades"] = stand["trades"][-MAX_TRADES:]
    stand["updated_at"] = zu._iso(at)
    return stand


def update(path: Path | str, store: Mapping[str, Any] | None, rows: Sequence[Mapping[str, Any]] | None,
           view: Mapping[str, Any] | None = None, trend: Mapping[str, Any] | None = None,
           now: datetime | None = None) -> dict[str, Any] | None:
    """Laufzeit-Haken aus der Level-Übersicht: eigene Datei, ändert sonst nichts. Ohne Perp-Daten nichts zu tun."""
    if not store or not rows:
        return None
    at = now or (zu._zeit(view["as_of"]) if view and view.get("as_of") else datetime.now(timezone.utc))
    stand = laden(path)
    stand.setdefault("seit", zu._iso(at))
    stand = schritt(stand, store, rows, at, view, trend)
    _speichern(stand, Path(path))
    return stand


def perp_kerzen(symbol: str = "BTCUSDT", limit: int = 240) -> list[dict[str, Any]]:
    """Perp-1m-Kerzen aus dem Kerzen-Cache des Charts (gleicher Markt wie die Großorders); Fehler = leer."""
    try:
        from src.dashboard.chart_live import PERP_CACHE
        rows, _ = PERP_CACHE.get(symbol, "1m", limit)
        return rows
    except Exception:  # noqa: BLE001 - ohne Kerzen entscheidet der Schatten nichts
        logging.getLogger(__name__).warning("absorption signal: perp candles failed", exc_info=True)
        return []


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    zu_ende = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]

    def gruppe(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        netto = [float(t["netto_r"]) for t in ts]
        return {"n": len(netto), "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
                "gewinner": sum(1 for x in netto if x > 0)}

    return {"ruleset": RULESET, "alle": gruppe(zu_ende),
            "gehalten": gruppe([t for t in zu_ende if t.get("art") == "gehalten"]),
            "zurueckgeholt": gruppe([t for t in zu_ende if t.get("art") == "zurueckgeholt"]),
            "an_npoc": gruppe([t for t in zu_ende if t.get("an_npoc")]),
            "an_tim_zone": gruppe([t for t in zu_ende if t.get("an_tim_zone")]),
            "mit_tagestrend": gruppe([t for t in zu_ende if t.get("trend_tag") == "mit"]),
            "npoc_ziel_erreicht": sum(1 for t in zu_ende if t.get("npoc_erreicht")),
            "npoc_ziel_da": sum(1 for t in zu_ende if t.get("npoc_ziel")),
            "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN"),
            "urteil_ab": zu.URTEIL_AB}


def render(b: Mapping[str, Any]) -> list[str]:
    alle = b.get("alle") or {}
    if not alle.get("n") and not b.get("offen"):
        return []
    summe = f"{alle.get('summe_r') or 0:+.2f}".replace(".", ",")
    out = [f"Absorption als Einstieg (Papier-Schatten): {alle.get('n', 0)} geschlossen, {alle.get('gewinner', 0)} im Plus, "
           f"Summe {summe} R nach Kosten (offen {b.get('offen', 0)}); davon zurückgeholt {(b.get('zurueckgeholt') or {}).get('n', 0)}, "
           f"am nPOC {(b.get('an_npoc') or {}).get('n', 0)}."]
    if (alle.get("n") or 0) < b.get("urteil_ab", 30):
        out.append(f"- Ein Urteil gibt es erst ab {b.get('urteil_ab', 30)} Trades; an anderen Trades ändert der Schatten nichts.")
    return out
