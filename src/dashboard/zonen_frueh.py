"""Früher Einstieg bei Erschöpfung am Zonenrand (S49, Uzi 08.12.2026: "TIM muss bessere Entrys finden").

Papier-Schatten neben dem Zonen-Urteil: Das Zonen-Urteil steigt erst nach dem Verlassen der Zone ein. Dieser Schatten
steigt noch in der Zone ein, sobald die drückende Seite erschöpft ist. Er ändert am Zonen-Urteil nichts (eigene
Datei), kein Echtgeld. Regeln vorab festgelegt in
``docs/research_lab/studien/S49_ERSCHOEPFUNG_FRUEH_PRAEREGISTRIERUNG.md`` (``zonen-frueh/1``):

- Prüfpunkte: volle 5-Minuten-Grenzen ``t`` eines offenen Besuchs, entschieden bei ``t + ENTSCHEID``.
- Druck da: große Orders der drückenden Seite im Zonenpreis seit Besuchsbeginn > 0 und >= 2x Gegenseite.
- Erschöpfung: ``signal_kontext.erschoepfung`` bei ``t`` = ``ja``.
- Noch am Rand: frischer 1-Minuten-Schluss innerhalb Zone ± Puffer.
- Einstieg, Stop, Ziele, Kosten wie ``zonen_urteil`` (nur der Einstieg ist anders). Ein Trade je Besuch, je Richtung
  höchstens ein offener. Urteil erst ab 30 geschlossenen Trades, nichts vorher nachstellen.

``signal`` und ``folgen`` sind rein und werden vom Rückblick (``research_lab.zonen_frueh_rueckblick``) genauso benutzt.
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

from src.dashboard import zonen_urteil as zu

RULESET = "zonen-frueh/1"
SCHEMA = "tim_zonen_frueh/1"
DEFAULT_PATH = Path("data/journal/tim_zonen_frueh.json")
RASTER = timedelta(minutes=5)
ENTSCHEID = timedelta(minutes=3)
SPAET = timedelta(minutes=2)  # live: höchstens so lange nach t + ENTSCHEID wird noch entschieden
MAX_TRADES = 1000
MAX_BESUCHE = 500


def _zeit(wert: Any) -> datetime:
    return zu._zeit(wert)


def _iso(moment: datetime) -> str:
    return zu._iso(moment)


def besuch_kennung(besuch: Mapping[str, Any]) -> str:
    """Kennung eines Besuchs, die schon gilt, solange er offen ist (ohne Ende)."""
    return f"{besuch.get('opened_at')}|{besuch.get('low')}|{besuch.get('high')}"


def pruefpunkte(opened_at: Any, bis: datetime) -> list[datetime]:
    """Volle 5-Minuten-Grenzen nach Besuchsbeginn, deren Entscheidzeit (``t + ENTSCHEID``) bis ``bis`` liegt."""
    start = _zeit(opened_at)
    sek = int(RASTER.total_seconds())
    t = datetime.fromtimestamp((int(start.timestamp()) // sek + 1) * sek, timezone.utc)
    out = []
    while t + ENTSCHEID <= bis:
        out.append(t)
        t += RASTER
    return out


def _druck(trades: Mapping[str, Any] | None, besuch: Mapping[str, Any], t: datetime) -> tuple[float, float] | None:
    from src.dashboard.level_overview import reaction

    flow = reaction(trades, float(besuch["low"]), float(besuch["high"]), besuch["opened_at"], t)
    if not flow:
        return None
    unten = besuch.get("from") == "unten"  # von unten drücken Käufer
    eigen = float(flow["kaeufe_gross_btc" if unten else "verkaeufe_gross_btc"] or 0)
    gegen = float(flow["verkaeufe_gross_btc" if unten else "kaeufe_gross_btc"] or 0)
    return eigen, gegen


def signal(besuch: Mapping[str, Any], t: datetime, kerzen: Sequence[tuple[datetime, float, float, float]],
           trades: Mapping[str, Any] | None, entscheid: datetime | None = None) -> dict[str, Any] | None:
    """Papier-Trade, wenn am Prüfpunkt ``t`` alle drei Bedingungen gelten; sonst None.

    Orderflow nur bis ``t``; Kurs (Einstieg, Rand, Stop) zur Entscheidzeit ``entscheid`` (Rückblick: ``t + ENTSCHEID``,
    live: der Laufzeit-Schritt, also ein Kurs, der wirklich noch zu haben war).
    ``kerzen``: (Beginn, Hoch, Tief, Schluss) je 1-Minuten-Kerze, sortiert (``zonen_urteil._kerzen``)."""
    from src.dashboard import signal_kontext

    if besuch.get("from") not in ("oben", "unten"):
        return None
    short = besuch.get("from") == "unten"
    richtung = "SHORT" if short else "LONG"
    druck = _druck(trades, besuch, t)
    if not druck or druck[0] <= 0 or druck[0] < zu.UEBERGEWICHT * druck[1]:
        return None
    ersch = signal_kontext.erschoepfung(richtung, t, trades)
    if ersch.get("lage") != "ja":
        return None
    entscheid = entscheid or t + ENTSCHEID
    kurs = zu.letzter_kurs(kerzen, entscheid)
    if kurs is None:
        return None
    low, high = float(besuch["low"]), float(besuch["high"])
    pad = float(besuch.get("pad") or 0)
    einstieg = kurs[1]
    if not low - pad <= einstieg <= high + pad:
        return None
    auf = _zeit(besuch["opened_at"])
    im_besuch = [k for k in kerzen if k[0] + zu.MINUTE > auf and k[0] + zu.MINUTE <= kurs[0]]
    extrem = max([einstieg] + [k[1] for k in im_besuch]) if short else min([einstieg] + [k[2] for k in im_besuch])
    stop = extrem * (1 + zu.STOP_PUFFER) if short else extrem * (1 - zu.STOP_PUFFER)
    abstand = max(abs(stop - einstieg), einstieg * zu.MIN_STOP)
    stop = einstieg + abstand if short else einstieg - abstand
    vor = -1 if short else 1
    return {
        "id": hashlib.sha256(f"{besuch_kennung(besuch)}|{_iso(t)}".encode()).hexdigest()[:12], "ruleset": RULESET,
        "richtung": richtung, "besuch": besuch_kennung(besuch), "pruefpunkt": _iso(t), "eroeffnet": _iso(kurs[0]),
        "einstieg": round(einstieg, 2), "stop": round(stop, 2), "risiko": round(abstand, 2),
        "ziele": [round(einstieg + vor * zu.ZIEL_1_R * abstand, 2), round(einstieg + vor * zu.ZIEL_2_R * abstand, 2)],
        "zone": {"low": low, "high": high, "labels": [str(x) for x in besuch.get("labels") or []], "von": besuch.get("from")},
        "druck_btc": {"eigen": round(druck[0], 1), "gegen": round(druck[1], 1)}, "erschoepfung": ersch,
        "status": "OFFEN", "ziel_1": None, "stop_aktiv": round(stop, 2), "geprueft_bis": _iso(kurs[0]),
    }


def folgen(trade: dict[str, Any], kerzen: Sequence[tuple[datetime, float, float, float]], at: datetime) -> None:
    """Minute für Minute mit den geschlossenen Kerzen nach dem letzten Prüfstand (wie im Zonen-Urteil)."""
    if trade["status"] not in zu.LAEUFT:
        return
    ab = _zeit(trade["geprueft_bis"])
    fenster = [k for k in kerzen if k[0] >= ab and k[0] + zu.MINUTE <= at]
    for beginn, hoch, tief, schluss in fenster:
        zu.folgen(trade, hoch, tief, schluss, beginn + zu.MINUTE)
        if trade["status"] not in zu.LAEUFT:
            break
    if fenster:
        trade["geprueft_bis"] = _iso(fenster[-1][0] + zu.MINUTE)


def trend_lage(trend: Mapping[str, Any] | None, richtung: str) -> str:
    try:
        from src.dashboard.signal_akte import _mit_trend
        return _mit_trend((trend or {}).get("tag"), richtung)
    except Exception:  # noqa: BLE001
        return "unbekannt"


def _leer() -> dict[str, Any]:
    return {"schema": SCHEMA, "ruleset": RULESET, "trades": [], "geprueft": {}}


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


def schritt(stand: dict[str, Any], offen: Sequence[Mapping[str, Any]], kerzen: Sequence[Mapping[str, Any]] | None,
            at: datetime, trades: Mapping[str, Any] | None = None, trend: Mapping[str, Any] | None = None,
            kurs_veraltet: bool = False) -> dict[str, Any]:
    """Rein: laufende Früh-Trades weiterführen, dann offene Besuche an neuen Prüfpunkten werten."""
    liste = zu._kerzen(kerzen)
    for trade in stand["trades"]:
        folgen(trade, liste, at)
    geprueft: dict[str, str] = dict(stand.get("geprueft") or {})
    for besuch in offen:
        schluessel = besuch_kennung(besuch)
        if schluessel in geprueft and geprueft[schluessel] == "TRADE":
            continue
        try:
            punkte = pruefpunkte(besuch["opened_at"], at)
        except (KeyError, TypeError, ValueError):
            continue
        schon = geprueft.get(schluessel)
        punkte = [t for t in punkte if not schon or t > _zeit(schon)]
        # nur der jüngste Prüfpunkt: ältere wären nachträglich (Kurs bei ihrer Entscheidzeit ist vorbei)
        if not punkte or kurs_veraltet or not trades:
            if punkte:
                geprueft[schluessel] = _iso(punkte[-1])
            continue
        t = punkte[-1]
        geprueft[schluessel] = _iso(t)
        if at - (t + ENTSCHEID) > SPAET:  # Laufzeit hing: Entscheidung wäre zu spät, nicht nachholen
            continue
        try:
            neu = signal(besuch, t, liste, trades, at)  # Einstieg zum Kurs bei der Entscheidung, nicht rückwirkend
        except Exception:  # noqa: BLE001 - eine kaputte Messung darf den Schatten nicht stoppen
            logging.getLogger(__name__).warning("zonen frueh signal failed", exc_info=True)
            neu = None
        if not neu:
            continue
        geprueft[schluessel] = "TRADE"
        neu["trend_tag"] = trend_lage(trend, neu["richtung"])
        if any(x["status"] == "OFFEN" and x["richtung"] == neu["richtung"] for x in stand["trades"]):
            neu.update(status="UEBERSPRUNGEN", grund="schon ein offener Früh-Trade in dieser Richtung")
        else:
            folgen(neu, liste, at)
        stand["trades"].append(neu)
    offen_keys = {besuch_kennung(b) for b in offen}
    # erledigte Besuche vergessen (offen hält die Liste klein), nur die jüngsten behalten
    stand["geprueft"] = {k: v for k, v in list(geprueft.items())[-MAX_BESUCHE:] if k in offen_keys or v == "TRADE"}
    stand["trades"] = stand["trades"][-MAX_TRADES:]
    stand["updated_at"] = _iso(at)
    return stand


def update(path: Path | str, offen: Sequence[Mapping[str, Any]], view: Mapping[str, Any],
           kerzen: Sequence[Mapping[str, Any]] | None, trades: Mapping[str, Any] | None = None,
           trend: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Laufzeit-Haken aus der Level-Übersicht: offene Besuche rein, eigene Datei raus. Ändert sonst nichts."""
    if not view.get("as_of"):
        return None
    stand = laden(path)
    at = _zeit(view["as_of"])
    if not stand.get("seit"):
        stand["seit"] = _iso(at)
    if not offen and not any(t["status"] in zu.LAEUFT for t in stand["trades"]) and not stand.get("geprueft"):
        return stand  # nichts zu tun: keine Schreibarbeit, die Datei entsteht mit dem ersten offenen Besuch
    stand = schritt(stand, offen, kerzen, at, trades, trend, bool(view.get("price_stale")))
    _speichern(stand, Path(path))
    return stand


def bilanz(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    zu_ende = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]

    def gruppe(ts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        netto = [float(t["netto_r"]) for t in ts]
        return {"n": len(netto), "summe_r": round(sum(netto), 2), "mittel_r": round(sum(netto) / len(netto), 3) if netto else None,
                "gewinner": sum(1 for x in netto if x > 0)}

    return {"ruleset": RULESET, "alle": gruppe(zu_ende),
            "mit_tagestrend": gruppe([t for t in zu_ende if t.get("trend_tag") == "mit"]),
            "offen": sum(1 for t in (stand or {}).get("trades") or [] if t.get("status") == "OFFEN"),
            "urteil_ab": zu.URTEIL_AB}


def render(b: Mapping[str, Any]) -> list[str]:
    alle = b.get("alle") or {}
    if not alle.get("n") and not b.get("offen"):
        return []
    summe = f"{alle.get('summe_r') or 0:+.2f}".replace(".", ",")
    out = [f"Früh-Einstieg bei Erschöpfung (Papier-Schatten S49): {alle.get('n', 0)} geschlossen, "
           f"{alle.get('gewinner', 0)} im Plus, Summe {summe} R nach Kosten (offen {b.get('offen', 0)})."]
    if (alle.get("n") or 0) < b.get("urteil_ab", 30):
        out.append(f"- Ein Urteil gibt es erst ab {b.get('urteil_ab', 30)} Trades; am Zonen-Urteil ändert der Schatten nichts.")
    return out
