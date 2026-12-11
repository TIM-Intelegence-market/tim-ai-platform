"""Setup-Schatten (Uzi 11.12.2026 "go schatten"): Fehlausbruch am Vortagesrand (FAV) und Ausbruch mit Annahme und
Rücktest (AAR) als Papier-Mitschrift mit Perp-Footprint. Nur Papier, kein Echtgeld, ändert keinen anderen Trade.

Anlass: Studie S55/S56 (``docs/research_lab/studien/S55_S56_BERICHT.md``). Beide Regeln verlieren auf 2020-2024 nach
Kosten (FAV −0,27 R, AAR −0,60 R je Trade auf 15m); FAV liegt brutto aber etwa 2 Standardabweichungen über dem Zufall.
Alte Kerzen kennen nur das Kerzen-Delta, nicht den Footprint je Preisstufe. Dieser Schatten prüft vorwärts, ob der
Footprint ("Gegenspieler sichtbar", Axia Footprint-Kurs Unit 08) den Unterschied macht.

Regel ``setup-schatten/1`` (vorab festgelegt, gleich den S55-Regeln auf 15m; nichts wird nachgestellt):

- Daten, alles vom Binance-Perp BTCUSDT: geschlossene 15m-, 4h- und 1d-Kerzen (Kerzen-Cache des Charts) und TIMs
  Perp-Mitschrift (``perp_flow``: Käufe/Verkäufe je 5-Minuten-Topf und 5-$-Stufe, große Orders).
- Käuferanteil einer 15m-Kerze = Taker-Käufe / Volumen aus der Mitschrift. Fehlt die Mitschrift: kein Signal (gezählt).
- **FAV Short:** eine Kerze sticht über das Vortageshoch (Schluss davor nicht darüber) mit Käuferanteil ≥ 0,55; binnen
  der nächsten 3 Kerzen desselben UTC-Tages schließt die erste Kerze wieder unter dem Vortageshoch → Signal. Stop =
  höchstes Hoch seit dem Stich + 0,25 ATR(96 × 15m). Long spiegelbildlich am Vortagestief (Käuferanteil ≤ 0,45).
  Je Rand und Tag höchstens ein Signal.
- **AAR Long:** ein 4h-Block schließt über dem höheren der beiden letzten Tageshochs, mit mehr Taker-Käufen als
  -Verkäufen im Block. Danach die erste 15m-Kerze binnen 16 Kerzen, deren Tief die Decke (+0,1 %) berührt: schließt sie
  darüber → Signal, Stop = ihr Tief − 0,25 ATR. Short spiegelbildlich am 2-Tage-Boden. Je Block höchstens ein Signal.
- Einstieg = Schluss der Signalkerze, nur wenn sie die jüngste geschlossene Kerze ist (höchstens 3 Minuten alt). Die
  Studie nimmt die Eröffnung der nächsten Kerze; am Perp liegt sie fast immer am selben Kurs, kleine Abweichung bekannt.
  Ohne Mitschrift für die Stich-Kerze bzw. den 4h-Block: kein Signal, einmal je Kennung als ``kein_footprint`` gezählt.
  Lücke in den letzten 15m-Kerzen: kein Signal (``luecke``).
  Stop mindestens 0,1 % entfernt. Ziel 2 R, höchstens 48 Stunden, Stop zuerst, wenn beides in einer Kerze liegt.
  Höchstens ein offener Trade je Familie.
- Kosten wie Protokoll 1.3 (``src/research_lab/protocol.py``): je Seite 0,05 % Gebühr + 0,03 % Schlupf, +0,05 % bei
  Stop-Ausgang, Funding 0,01 % je 8 h gegen die Position.
- **Gegenspieler** (der eigentliche Test, Vermerk am Signal): FAV Short = Taker-Käufe über dem Vortageshoch in den
  Stich-Kerzen ≥ ``GEGEN_BTC`` (150 BTC, Startwert wie ``absorption_signal.MIN_BTC``): Käufer wurden aufgesaugt.
  AAR Long = Taker-Verkäufe auf oder unter der Decke (+0,1 %) in der Rücktest-Kerze ≥ ``GEGEN_BTC``. Spiegelbildlich.
- Auswertung je Familie, getrennt "mit Gegenspieler" / "ohne" / "unbekannt" (Mitschrift deckt das Vermerk-Fenster nicht). Urteil erst ab ``URTEIL_AB`` (40) geschlossenen Trades
  "mit Gegenspieler" je Familie: liegt der Schnitt netto dann nicht über 0, wird die Familie beendet (``beendet``),
  neue Signale werden nur noch gezählt. Alles andere sind Hinweise, kein Beleg.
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

RULESET = "setup-schatten/1"
SCHEMA = "tim_setup_schatten/1"
DEFAULT_PATH = Path("data/journal/tim_setup_schatten.json")
FAMILIEN = ("FAV", "AAR")
M15 = timedelta(minutes=15)
H4 = timedelta(hours=4)
MAX_KURS_ALTER = timedelta(minutes=3)
BR_KAUF, BR_VERKAUF = 0.55, 0.45
ATR_N = 96
ATR_TEIL = 0.25
FAV_BINNEN = 3
AAR_BINNEN = 16
AAR_TOL = 0.001
MIN_STOP = 0.001
ZIEL_R = 2.0
MAX_STUNDEN = 48
GEBUEHR, SCHLUPF, STOP_SCHLUPF, FUNDING_8H = 0.0005, 0.0003, 0.0005, 0.0001
GEGEN_BTC = 150.0
URTEIL_AB = 40
MAX_TRADES = 1000
MAX_GENUTZT = 500

Kerze = dict[str, Any]  # t (Beginn, datetime), o, h, l, c


def _zeit(wert: Any) -> datetime:
    moment = wert if isinstance(wert, datetime) else datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def kerzen(rows: Sequence[Mapping[str, Any]] | None, dauer: timedelta, at: datetime) -> list[Kerze]:
    """Nur geschlossene Kerzen (Ende ≤ at), sortiert, ohne Doppelte; Kaputtes wird übersprungen."""
    out: dict[datetime, Kerze] = {}
    for r in rows or []:
        try:
            t = _zeit(r["open_time"])
            k = {"t": t, "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]), "c": float(r["close"])}
        except (KeyError, TypeError, ValueError):
            continue
        if t + dauer <= at and r.get("closed") is not False:
            out[t] = k
    return [out[t] for t in sorted(out)]


# ---------------------------------------------------------------- Footprint aus der Perp-Mitschrift
def topf_zeilen(store: Mapping[str, Any] | None, von: datetime, bis: datetime) -> list[tuple[float, float, float]]:
    """(Stufe, Verkauf, Kauf) aller 5-Minuten-Töpfe mit von ≤ Beginn < bis."""
    out = []
    a, b = von.timestamp(), bis.timestamp()
    tag = von.date()
    while tag <= bis.date():
        for row in ((store or {}).get("days") or {}).get(tag.isoformat()) or []:
            try:
                if a <= float(row[0]) < b:
                    out.append((float(row[1]), float(row[2]), float(row[3])))
            except (TypeError, ValueError, IndexError):
                continue
        tag += timedelta(days=1)
    return out


def abgedeckt(store: Mapping[str, Any] | None, von: datetime, bis: datetime) -> bool:
    """Die Mitschrift reicht bis ``bis`` (Stand ``updated_at``) und hat in jedem 5-Minuten-Topf Handel."""
    try:
        if _zeit((store or {})["updated_at"]) < bis:
            return False
    except (KeyError, TypeError, ValueError):
        return False
    toepfe = set()
    tag = von.date()
    while tag <= bis.date():
        for row in ((store or {}).get("days") or {}).get(tag.isoformat()) or []:
            try:
                if von.timestamp() <= float(row[0]) < bis.timestamp():
                    toepfe.add(int(row[0]))
            except (TypeError, ValueError, IndexError):
                continue
        tag += timedelta(days=1)
    return len(toepfe) >= int((bis - von).total_seconds() // 300)


def kaeuferanteil(store: Mapping[str, Any] | None, von: datetime, bis: datetime) -> float | None:
    zeilen = topf_zeilen(store, von, bis)
    verkauf = sum(z[1] for z in zeilen); kauf = sum(z[2] for z in zeilen)
    return kauf / (kauf + verkauf) if kauf + verkauf > 0 else None


def delta(store: Mapping[str, Any] | None, von: datetime, bis: datetime) -> float:
    return sum(z[2] - z[1] for z in topf_zeilen(store, von, bis))


def volumen_jenseits(store: Mapping[str, Any] | None, von: datetime, bis: datetime, grenze: float, ueber: bool,
                     kauf: bool) -> float:
    """Taker-Käufe (``kauf``) oder -Verkäufe auf Stufen über (``ueber``) bzw. auf/unter ``grenze``, in BTC."""
    return sum(z[2] if kauf else z[1] for z in topf_zeilen(store, von, bis) if (z[0] > grenze) == ueber)


def atr(liste: Sequence[Kerze], i: int) -> float | None:
    if i < ATR_N:
        return None
    trs = [max(liste[k]["h"] - liste[k]["l"], abs(liste[k]["h"] - liste[k - 1]["c"]), abs(liste[k]["l"] - liste[k - 1]["c"]))
           for k in range(i - ATR_N + 1, i + 1)]
    return sum(trs) / ATR_N


def _tag(t: datetime) -> datetime:
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


# ---------------------------------------------------------------- Signale an der jüngsten Kerze
def fav_signal(m15: Sequence[Kerze], tage: Sequence[Kerze], store: Mapping[str, Any] | None,
               genutzt: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    """(Signal, Zählgrund). Signal nur, wenn die jüngste Kerze die erste Rückkehr unter/über den Vortagesrand ist."""
    j = len(m15) - 1
    if j < ATR_N + FAV_BINNEN:
        return None, None
    tag = _tag(m15[j]["t"])
    vortag = next((d for d in tage if d["t"] == tag - timedelta(days=1)), None)
    if vortag is None:
        return None, None
    a = atr(m15, j)
    for seite, rand, key in ((-1, vortag["h"], "H"), (1, vortag["l"], "L")):
        kennung = f"FAV-{key}-{tag.date().isoformat()}"
        if kennung in genutzt or a is None:
            continue
        zurueck = (lambda c, r=rand, s=seite: c < r if s < 0 else c > r)
        if not zurueck(m15[j]["c"]):
            continue
        for i in range(j - 1, max(j - 1 - FAV_BINNEN, 0), -1):
            if _tag(m15[i]["t"]) != tag:
                break
            stich = m15[i]["h"] > rand if seite < 0 else m15[i]["l"] < rand
            davor = m15[i - 1]["c"] <= rand if seite < 0 else m15[i - 1]["c"] >= rand
            erste = not any(zurueck(m15[k]["c"]) for k in range(i + 1, j))
            if not (stich and davor and erste):
                continue
            von, bis = m15[i]["t"], m15[i]["t"] + M15
            if not abgedeckt(store, von, bis):
                genutzt.add(kennung)  # einmal zählen, dann nicht mehr prüfen
                return None, "kein_footprint"
            br = kaeuferanteil(store, von, bis)
            if br is None or (br < BR_KAUF if seite < 0 else br > BR_VERKAUF):
                continue
            extrem = max(m15[k]["h"] for k in range(i, j + 1)) if seite < 0 else min(m15[k]["l"] for k in range(i, j + 1))
            stop = extrem + a * ATR_TEIL if seite < 0 else extrem - a * ATR_TEIL
            gegen = (volumen_jenseits(store, von, m15[j]["t"], rand, ueber=seite < 0, kauf=seite < 0)
                     if abgedeckt(store, von, m15[j]["t"]) else None)
            return {"familie": "FAV", "kennung": kennung, "seite": seite, "stop": stop, "rand": round(rand, 2),
                    "kaeuferanteil": round(br, 3), "gegen_btc": None if gegen is None else round(gegen, 1)}, None
    return None, None


def aar_signal(m15: Sequence[Kerze], h4: Sequence[Kerze], tage: Sequence[Kerze], store: Mapping[str, Any] | None,
               genutzt: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    j = len(m15) - 1
    if j < ATR_N:
        return None, None
    a = atr(m15, j)
    jetzt = m15[j]["t"]
    for block in reversed(h4):
        ende = block["t"] + H4
        if ende > jetzt:
            continue
        if jetzt - ende >= AAR_BINNEN * M15:
            break
        kennung = f"AAR-{_iso(block['t'])}"
        if kennung in genutzt or a is None:
            continue
        tag = _tag(block["t"] + H4 - M15)
        zwei = [d for d in tage if tag - timedelta(days=2) <= d["t"] < tag]
        if len(zwei) < 2:
            continue
        decke, boden = max(d["h"] for d in zwei), min(d["l"] for d in zwei)
        nach = [k for k in m15 if ende <= k["t"] <= jetzt]
        for seite, linie in ((1, decke), (-1, boden)):
            if (block["c"] > linie) if seite > 0 else (block["c"] < linie):
                beruehrt = (lambda k, s=seite, x=linie: k["l"] <= x * (1 + AAR_TOL) if s > 0 else k["h"] >= x * (1 - AAR_TOL))
                if any(beruehrt(k) for k in nach[:-1]) or not beruehrt(m15[j]):
                    break  # nur der erste Rücktest zählt, und der ist jetzt
                if not abgedeckt(store, block["t"], ende):
                    genutzt.add(kennung)
                    return None, "kein_footprint"
                d4 = delta(store, block["t"], ende)
                if (d4 <= 0) if seite > 0 else (d4 >= 0):
                    break
                if not ((m15[j]["c"] > linie) if seite > 0 else (m15[j]["c"] < linie)):
                    genutzt.add(kennung)  # Rücktest gescheitert: dieser Block erzeugt keinen Trade mehr
                    break
                stop = m15[j]["l"] - a * ATR_TEIL if seite > 0 else m15[j]["h"] + a * ATR_TEIL
                grenze = linie * (1 + AAR_TOL) if seite > 0 else linie * (1 - AAR_TOL)
                gegen = (volumen_jenseits(store, jetzt, jetzt + M15, grenze, ueber=seite < 0, kauf=seite < 0)
                         if abgedeckt(store, jetzt, jetzt + M15) else None)
                return {"familie": "AAR", "kennung": kennung, "seite": seite, "stop": stop, "rand": round(linie, 2),
                        "block_delta": round(d4, 1), "gegen_btc": None if gegen is None else round(gegen, 1)}, None
            # Block hat diese Linie nicht angenommen: andere Seite prüfen
    return None, None


# ---------------------------------------------------------------- Trades
def eroeffnen(sig: Mapping[str, Any], einstieg: float, at: datetime) -> dict[str, Any] | None:
    seite = sig["seite"]
    einstieg, stop = round(einstieg, 2), round(sig["stop"], 2)
    risiko = round((einstieg - stop) * seite, 2)
    if risiko < einstieg * MIN_STOP:
        return None
    return {"id": hashlib.sha256(sig["kennung"].encode()).hexdigest()[:12], "ruleset": RULESET,
            "familie": sig["familie"], "kennung": sig["kennung"], "richtung": "LONG" if seite > 0 else "SHORT",
            "einstieg": einstieg, "stop": stop, "risiko": risiko,
            "ziel": round(einstieg + seite * ZIEL_R * risiko, 2), "rand": sig["rand"],
            "gegenspieler": None if sig["gegen_btc"] is None else sig["gegen_btc"] >= GEGEN_BTC,
            "gegen_btc": sig["gegen_btc"],
            **{k: sig[k] for k in ("kaeuferanteil", "block_delta") if k in sig},
            "eroeffnet": _iso(at), "geprueft_bis": _iso(at), "status": "OFFEN"}


def _schliessen(trade: dict[str, Any], preis: float, grund: str, at: datetime) -> None:
    seite = 1 if trade["richtung"] == "LONG" else -1
    brutto = seite * (preis - trade["einstieg"]) / trade["risiko"]
    stunden = (at - _zeit(trade["eroeffnet"])).total_seconds() / 3600
    kosten = trade["einstieg"] * (2 * (GEBUEHR + SCHLUPF) + (STOP_SCHLUPF if grund == "STOP" else 0)
                                  + FUNDING_8H * stunden / 8)
    trade.update(status="GESCHLOSSEN", geschlossen=_iso(at), ausstieg=round(preis, 2), grund=grund,
                 brutto_r=round(brutto, 3), netto_r=round(brutto - kosten / trade["risiko"], 3))


def folgen(trade: dict[str, Any], m15: Sequence[Kerze], at: datetime) -> None:
    if trade["status"] != "OFFEN":
        return
    long = trade["richtung"] == "LONG"
    ab = _zeit(trade["geprueft_bis"])
    for k in m15:
        if k["t"] < ab or k["t"] + M15 > at:
            continue
        ende = k["t"] + M15
        if (k["l"] <= trade["stop"]) if long else (k["h"] >= trade["stop"]):
            _schliessen(trade, trade["stop"], "STOP", ende); return
        if (k["h"] >= trade["ziel"]) if long else (k["l"] <= trade["ziel"]):
            _schliessen(trade, trade["ziel"], "ZIEL", ende); return
        trade["geprueft_bis"] = _iso(ende)
        if ende - _zeit(trade["eroeffnet"]) >= timedelta(hours=MAX_STUNDEN):
            _schliessen(trade, k["c"], "ZEIT", ende); return


def _gruppe(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    netto = [float(t["netto_r"]) for t in ts]
    return {"n": len(netto), "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
            "gewinner": sum(1 for x in netto if x > 0)}


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    zu = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]
    out: dict[str, Any] = {"ruleset": RULESET, "urteil_ab": URTEIL_AB, "zaehler": dict((stand or {}).get("zaehler") or {}),
                           "beendet": list((stand or {}).get("beendet") or [])}
    for f in FAMILIEN:
        ts = [t for t in zu if t["familie"] == f]
        out[f] = {"alle": _gruppe(ts), "mit_gegenspieler": _gruppe([t for t in ts if t.get("gegenspieler") is True]),
                  "ohne_gegenspieler": _gruppe([t for t in ts if t.get("gegenspieler") is False]),
                  "gegenspieler_unbekannt": _gruppe([t for t in ts if t.get("gegenspieler") is None]),
                  "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN" and t["familie"] == f)}
    return out


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "genutzt": [], "zaehler": {}, "beendet": []}


def laden(path: Path | str = DEFAULT_PATH) -> dict[str, Any]:
    ziel = Path(path)
    if not ziel.is_file():
        return _leer()
    try:
        stand = json.loads(ziel.read_text(encoding="utf-8"))
    except ValueError:
        stand = None
    if not isinstance(stand, dict) or stand.get("schema") != SCHEMA:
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


def schritt(stand: dict[str, Any], rows15: Sequence[Mapping[str, Any]] | None, rows4h: Sequence[Mapping[str, Any]] | None,
            rows1d: Sequence[Mapping[str, Any]] | None, store: Mapping[str, Any] | None, at: datetime) -> dict[str, Any]:
    """Rein: offene Trades weiterführen, dann die jüngste geschlossene 15m-Kerze auf neue Signale prüfen."""
    m15 = kerzen(rows15, M15, at)
    h4 = kerzen(rows4h, H4, at)
    tage = kerzen(rows1d, timedelta(days=1), at)
    for trade in stand["trades"]:
        folgen(trade, m15, at)
    for f in FAMILIEN:  # Abbruchregel: nach URTEIL_AB Trades "mit Gegenspieler" Schnitt nicht über 0 → beendet
        mit = [t for t in stand["trades"] if t["familie"] == f and t.get("gegenspieler") is True and t["status"] == "GESCHLOSSEN"]
        if len(mit) >= URTEIL_AB and f not in stand["beendet"] and sum(float(t["netto_r"]) for t in mit) <= 0:
            stand["beendet"].append(f)
    stand["updated_at"] = _iso(at)
    if not m15 or at - (m15[-1]["t"] + M15) > MAX_KURS_ALTER:
        return stand  # keine frische Kerze: kein Einstieg auf altem Kurs
    fenster = m15[-(ATR_N + AAR_BINNEN + 2):]
    if any(b["t"] - a["t"] != M15 for a, b in zip(fenster, fenster[1:])):
        stand["zaehler"]["luecke"] = stand["zaehler"].get("luecke", 0) + 1
        return stand  # Lücke in den 15m-Kerzen: ATR und "binnen n Kerzen" wären falsch
    genutzt = set(stand["genutzt"])
    vorher = set(genutzt)
    zaehler = stand["zaehler"]
    for sig, grund in (fav_signal(m15, tage, store, genutzt), aar_signal(m15, h4, tage, store, genutzt)):
        if grund:
            zaehler[grund] = zaehler.get(grund, 0) + 1
        if not sig:
            continue
        genutzt.add(sig["kennung"])
        f = sig["familie"]
        zaehler[f] = zaehler.get(f, 0) + 1
        neu = eroeffnen(sig, m15[-1]["c"], m15[-1]["t"] + M15)
        if neu is None:
            zaehler[f + "_stop_zu_eng"] = zaehler.get(f + "_stop_zu_eng", 0) + 1
            continue
        if f in stand["beendet"]:
            neu.update(status="NUR_GEZAEHLT", grund="Familie nach Abbruchregel beendet")
        elif any(t["status"] == "OFFEN" and t["familie"] == f for t in stand["trades"]):
            neu.update(status="UEBERSPRUNGEN", grund="schon ein offener Trade dieser Familie")
        stand["trades"].append(neu)
    stand["genutzt"] = (list(stand["genutzt"]) + sorted(genutzt - vorher))[-MAX_GENUTZT:]  # Reihenfolge = Zeit
    stand["trades"] = stand["trades"][-MAX_TRADES:]
    return stand


def update(path: Path | str, store: Mapping[str, Any] | None, now: datetime | None = None,
           holen: Any = None) -> dict[str, Any] | None:
    """Laufzeit-Haken: Perp-Kerzen aus dem Chart-Cache holen, eigene Datei schreiben, sonst nichts."""
    if not store:
        return None
    holen = holen or _perp
    rows15, rows4h, rows1d = holen("15m", 300), holen("4h", 30), holen("1d", 10)
    if not rows15:
        return None
    at = now or datetime.now(timezone.utc)
    stand = laden(path)
    stand.setdefault("seit", _iso(at))
    stand = schritt(stand, rows15, rows4h, rows1d, store, at)
    _speichern(stand, Path(path))
    return stand


def _perp(interval: str, limit: int) -> list[dict[str, Any]]:
    try:
        from src.dashboard.chart_live import PERP_CACHE
        rows, _ = PERP_CACHE.get("BTCUSDT", interval, limit)
        return rows
    except Exception:  # noqa: BLE001 - ohne Kerzen entscheidet der Schatten nichts
        logging.getLogger(__name__).warning("setup shadow: perp candles failed", exc_info=True)
        return []
