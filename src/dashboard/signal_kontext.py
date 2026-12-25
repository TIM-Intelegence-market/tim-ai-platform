"""Signal-Kontext (Uzi 08.12.2026, BTC-Lage 15:46: "auch wenn er sie nicht anwenden kann, bring es ihm bei").

TIM sieht mehr, als seine Zonen-Signale nutzen. Dieser Vermerk schreibt zu jedem neuen Zonen-Urteil auf, was die
übrigen TIM-Quellen zum Einstieg sagten. Nur Papier, nur beschreibend: Einstieg, Stop und Ziele bleiben, wie
``zonen-urteil`` sie setzt. ``signal_akte.auswertung`` zählt die Lagen getrennt; ein Urteil über einen Lernpunkt erst
ab 30 unabhängigen Fällen je Gruppe, mit Mehrfachtest-Schwelle, an neuen Fällen geprüft.

Regel ``signal-kontext/1`` (vorab festgelegt, bevor ein Ergebnis gesehen wurde; Schwellen sind Startwerte):

1. ``wand`` (Orderbuch, eigene Binance-Perp-Aufnahme, stehende Wände aus ``gamma_zones``): eine Wand der Gegenseite
   (SHORT: Kaufwand, LONG: Verkaufswand) zwischen Einstieg und Ziel 1 = ``vor_ziel``; sonst eine Wand der eigenen Seite
   zwischen Stop und Einstieg = ``schuetzt_stop``; sonst ``frei``. Stand von nach dem Einstieg oder mehr als
   ``WAND_ALT`` davor = keine Messung (ein späterer Stand wäre ein Blick nach vorn).
2. ``gamma`` (Deribit): Ziel 1 jenseits der Put-Wand (SHORT) bzw. Call-Wand (LONG) = ``ziel_hinter_wand``; Ziel 1
   außerhalb der erwarteten Spanne bis zum Hauptverfall = ``ziel_ausserhalb_spanne``; sonst ``frei``. Stand älter
   als ``GAMMA_ALT`` = keine Messung.
3. ``termin`` (Makro-Kalender CPI/FOMC): Termin in den ``TERMIN_VOR`` Stunden nach dem Einstieg = ``vor_termin``, in
   den ``TERMIN_NACH`` Stunden davor = ``nach_termin``, sonst ``ruhig``.
4. ``delta`` (Spot-Footprint, letzte ``DELTA_STUNDE``): Netto-Delta in Trade-Richtung (SHORT: Verkäufer vorn) = ``mit``,
   dagegen = ``gegen``, unter ``DELTA_ANTEIL`` des Volumens = ``neutral``. Weniger als ``ABDECKUNG`` der
   5-Minuten-Fenster = keine Messung.
5. ``hebel`` (Open Interest Binance, Funding): OI-Änderung der letzten ``OI_STUNDEN`` Stunden >= ``OI_AUF`` % =
   ``neue_hebel``, <= ``OI_AB`` % = ``abbau``, sonst ``flach``. Funding nur als Zahl dabei.
6. ``erschoepfung`` (aus der Short-Nachanalyse 08.12.): die drückende Seite (SHORT: Käufer) hat in den letzten
   ``ERSCH_FENSTER`` vor dem Einstieg höchstens halb so viel in großen Orders gehandelt wie in den
   ``ERSCH_FENSTER`` davor, und das Delta der letzten ``ERSCH_FENSTER`` steht gegen sie = ``ja``, sonst ``nein``.

Jeder Punkt hat ``status`` GEMESSEN oder FEHLT; ``lage`` ist das Wort, nach dem gezählt wird (``unbekannt`` bei FEHLT).
Nur Daten bis zum Einstieg; ein Fehler in einem Punkt lässt nur diesen Punkt fehlen.
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from src.dashboard.gamma_data import known_at

RULESET = "signal-kontext/1"
PUNKTE = ("wand", "gamma", "termin", "delta", "hebel", "erschoepfung")
WAND_ALT = timedelta(minutes=10)
GAMMA_ALT = timedelta(minutes=30)
TERMIN_VOR = timedelta(hours=6)
TERMIN_NACH = timedelta(hours=2)
DELTA_STUNDE = timedelta(hours=1)
DELTA_ANTEIL = 0.03
ABDECKUNG = 0.8
OI_STUNDEN = 4
OI_AUF = 1.0
OI_AB = -1.0
ERSCH_FENSTER = timedelta(minutes=15)
FEHLT = {"status": "FEHLT", "lage": "unbekannt"}


def _zeit(wert: Any) -> datetime:
    if isinstance(wert, datetime):
        moment = wert
    elif isinstance(wert, (int, float)) and not isinstance(wert, bool):
        moment = datetime.fromtimestamp(float(wert) / (1000 if wert > 1e11 else 1), timezone.utc)
    else:
        moment = datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _fehlt(grund: str) -> dict[str, Any]:
    return {**FEHLT, "grund": grund}


def wand(richtung: str, einstieg: float, stop: float, ziel_1: float, at: datetime,
         zonen: Mapping[str, Any] | None) -> dict[str, Any]:
    if not zonen or not zonen.get("walls_as_of"):
        return _fehlt("kein Orderbuch-Stand")
    abstand = at - _zeit(zonen["walls_as_of"])  # a book stand from after the entry could not be known then
    if abstand < timedelta(0):
        return _fehlt("Orderbuch-Stand von nach dem Einstieg")
    if abstand > WAND_ALT or zonen.get("status") in ("STALE", "MISSING", "CATCHING_UP"):
        return _fehlt("Orderbuch-Stand alt oder ohne Anschluss")
    waende = [w for w in (zonen.get("walls_all") or zonen.get("walls") or []) if isinstance(w, Mapping)]
    short = richtung == "SHORT"
    gegen, eigen = ("bid", "ask") if short else ("ask", "bid")

    def zwischen(w: Mapping[str, Any], a: float, b: float) -> bool:
        lo, hi = min(a, b), max(a, b)
        return float(w["high"]) >= lo and float(w["low"]) <= hi

    vor = [w for w in waende if w.get("side") == gegen and zwischen(w, einstieg, ziel_1)]
    schutz = [w for w in waende if w.get("side") == eigen and zwischen(w, stop, einstieg)]
    if vor:
        groesste = max(vor, key=lambda w: float(w["qty"]))
        return {"status": "GEMESSEN", "lage": "vor_ziel", "preis": round(float(groesste["low"]), 1),
                "btc": round(float(groesste["qty"]), 1), "anzahl": len(vor)}
    if schutz:
        groesste = max(schutz, key=lambda w: float(w["qty"]))
        return {"status": "GEMESSEN", "lage": "schuetzt_stop", "preis": round(float(groesste["low"]), 1),
                "btc": round(float(groesste["qty"]), 1), "anzahl": len(schutz)}
    return {"status": "GEMESSEN", "lage": "frei", "waende": len(waende)}


def gamma(richtung: str, ziel_1: float, at: datetime, snapshot: Mapping[str, Any] | None, markt: str = "spot") -> dict[str, Any]:
    inp = (snapshot or {}).get("analysis_input") or {}
    if not inp.get("as_of") and not (snapshot or {}).get("as_of"):
        return _fehlt("kein Gamma-Stand")
    # received before the entry (a later one would be look-ahead) and its source data not older than GAMMA_ALT then
    if known_at(snapshot or {}, at, GAMMA_ALT) is None:
        return _fehlt("Gamma-Stand nicht aus der Zeit des Einstiegs")
    short = richtung == "SHORT"
    wand_preis = inp.get("put_wall" if short else "call_wall")
    spanne = inp.get("expected_move_low" if short else "expected_move_high")
    def preis(v: Any) -> float | None:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None

    wand_preis, spanne = preis(wand_preis), preis(spanne)
    if wand_preis is None and spanne is None:
        return _fehlt("Gamma-Stand ohne Wand und ohne erwartete Spanne")  # nothing to measure the target against
    # Wall and range are prices of the Deribit index. A target on the perpetual is moved to the index scale with the
    # ratio the snapshot saw; without one it is compared as it is and that is said. TIM's plans are spot prices
    # (``markt`` "spot", the default): those are not moved, the distance between spot and index is not measured.
    ratio = inp.get("perp_ratio")
    bekannt = (isinstance(ratio, (int, float)) and not isinstance(ratio, bool) and 0.5 < ratio < 2.0) if markt == "perp" else None
    ziel_1 = ziel_1 / ratio if bekannt else ziel_1
    out = {"status": "GEMESSEN", "wand": wand_preis, "spanne_rand": spanne, "perp_abstand_bekannt": bekannt, "markt": markt}
    if wand_preis is not None and (ziel_1 < wand_preis if short else ziel_1 > wand_preis):
        return {**out, "lage": "ziel_hinter_wand"}
    if spanne is not None and (ziel_1 < spanne if short else ziel_1 > spanne):
        return {**out, "lage": "ziel_ausserhalb_spanne"}
    return {**out, "lage": "frei"}


def termin(at: datetime, kalender: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    if kalender is None:
        return _fehlt("kein Makro-Kalender")
    kommend, vorbei = [], []
    for e in kalender:
        try:
            moment = _zeit(e["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if at <= moment <= at + TERMIN_VOR:
            kommend.append((moment, e))
        elif at - TERMIN_NACH <= moment < at:
            vorbei.append((moment, e))
    if kommend:
        moment, e = min(kommend, key=lambda x: x[0])
        return {"status": "GEMESSEN", "lage": "vor_termin", "termin": e.get("label") or e.get("kind"),
                "stunden": round((moment - at).total_seconds() / 3600, 1)}
    if vorbei:
        moment, e = max(vorbei, key=lambda x: x[0])
        return {"status": "GEMESSEN", "lage": "nach_termin", "termin": e.get("label") or e.get("kind"),
                "stunden": round((at - moment).total_seconds() / 3600, 1)}
    return {"status": "GEMESSEN", "lage": "ruhig"}


def _footprint_summe(trades: Mapping[str, Any] | None, t0: datetime, t1: datetime) -> tuple[float, float, int, int]:
    """Verkäufe, Käufe, belegte und erwartete 5-Minuten-Fenster ganz im Zeitraum."""
    if not trades:
        return 0.0, 0.0, 0, 1
    breite = float(trades.get("bucket_seconds") or 300)
    a, b = t0.timestamp(), t1.timestamp()
    tage = {(t0.astimezone(timezone.utc) + timedelta(days=i)).date().isoformat() for i in range(int((b - a) // 86400) + 2)}
    verkauf = kauf = 0.0
    fenster: set[float] = set()
    for tag in tage:
        for row in (trades.get("days") or {}).get(tag) or []:
            try:
                start, v, k = float(row[0]), float(row[2]), float(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if a <= start and start + breite <= b:
                verkauf += v
                kauf += k
                fenster.add(start)
    return verkauf, kauf, len(fenster), max(1, int((b - a) // breite))


def delta(richtung: str, at: datetime, trades: Mapping[str, Any] | None) -> dict[str, Any]:
    verkauf, kauf, ist, soll = _footprint_summe(trades, at - DELTA_STUNDE, at)
    if ist < ABDECKUNG * soll or verkauf + kauf <= 0:
        return _fehlt(f"Footprint lückenhaft ({ist}/{soll} Fenster)")
    netto = kauf - verkauf
    anteil = netto / (kauf + verkauf)
    if abs(anteil) < DELTA_ANTEIL:
        lage = "neutral"
    else:
        lage = "mit" if (netto < 0) == (richtung == "SHORT") else "gegen"
    return {"status": "GEMESSEN", "lage": lage, "delta_btc": round(netto, 1), "anteil": round(anteil, 3)}


def hebel(at: datetime, oi: Mapping[str, Any] | None, funding: Mapping[str, Any] | None) -> dict[str, Any]:
    punkte = sorted(((float(p[0]), float(p[1])) for p in (oi or {}).get("points") or [] if len(p) >= 2), key=lambda p: p[0])
    jetzt = at.timestamp()
    bis = [p for p in punkte if p[0] <= jetzt]
    if not bis or jetzt - bis[-1][0] > 2 * 3600:
        return _fehlt("kein frisches Open Interest")
    vorher = [p for p in bis if p[0] <= bis[-1][0] - OI_STUNDEN * 3600]
    if not vorher or vorher[-1][1] <= 0 or bis[-1][0] - vorher[-1][0] > (OI_STUNDEN + 2) * 3600:
        return _fehlt("Open Interest ohne Vergleichswert")
    aenderung = (bis[-1][1] / vorher[-1][1] - 1) * 100
    lage = "neue_hebel" if aenderung >= OI_AUF else "abbau" if aenderung <= OI_AB else "flach"
    out = {"status": "GEMESSEN", "lage": lage, "oi_aenderung_pct": round(aenderung, 2)}
    f = [p for p in (funding or {}).get("points") or [] if len(p) >= 2 and float(p[0]) <= jetzt]
    if f:
        out["funding"] = float(f[-1][1])
    return out


def _grosse(trades: Mapping[str, Any] | None, t0: datetime, t1: datetime, seite: int) -> float | None:
    if not trades or not trades.get("bubbles"):
        return None
    a, b = t0.timestamp(), t1.timestamp()
    summe = 0.0
    for tag in {t0.astimezone(timezone.utc).date().isoformat(), t1.astimezone(timezone.utc).date().isoformat()}:
        for row in (trades.get("bubbles") or {}).get(tag) or []:
            try:
                ms, menge, s = float(row[0]), float(row[2]), int(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if a <= ms / 1000 < b and (s > 0) == (seite > 0):
                summe += menge
    return summe


def erschoepfung(richtung: str, at: datetime, trades: Mapping[str, Any] | None) -> dict[str, Any]:
    druck = 1 if richtung == "SHORT" else -1  # SHORT: Käufer drückten und sollen gescheitert sein
    jetzt = _grosse(trades, at - ERSCH_FENSTER, at, druck)
    davor = _grosse(trades, at - 2 * ERSCH_FENSTER, at - ERSCH_FENSTER, druck)
    verkauf, kauf, ist, soll = _footprint_summe(trades, at - ERSCH_FENSTER, at)
    if jetzt is None or davor is None or ist < ABDECKUNG * soll:
        return _fehlt("große Orders oder Footprint fehlen")
    gegen_druck = (kauf - verkauf) * druck < 0
    versiegt = davor > 0 and jetzt <= davor / 2
    return {"status": "GEMESSEN", "lage": "ja" if versiegt and gegen_druck else "nein",
            "gross_btc_jetzt": round(jetzt, 1), "gross_btc_davor": round(davor, 1), "delta_btc": round(kauf - verkauf, 1)}


def vermerk(trade: Mapping[str, Any], at: Any, quellen: Mapping[str, Any] | None,
            trades: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Alle sechs Punkte für einen neuen Trade (oder eine Beobachtung); ``at`` = Einstieg."""
    q = quellen or {}
    out: dict[str, Any] = {"ruleset": RULESET}
    try:
        moment = _zeit(at)
        richtung = str(trade["richtung"])
        einstieg, stop = float(trade["einstieg"]), float(trade["stop"])
        ziel_1 = float((trade.get("ziele") or [einstieg])[0])
    except (KeyError, TypeError, ValueError, IndexError):
        return {**out, **{p: _fehlt("Trade unlesbar") for p in PUNKTE}}
    schritte = {"wand": lambda: wand(richtung, einstieg, stop, ziel_1, moment, q.get("gamma_zones")),
                "gamma": lambda: gamma(richtung, ziel_1, moment, q.get("gamma"), str(trade.get("market") or "spot")),
                "termin": lambda: termin(moment, q.get("calendar")),
                "delta": lambda: delta(richtung, moment, trades),
                "hebel": lambda: hebel(moment, q.get("open_interest"), q.get("funding")),
                "erschoepfung": lambda: erschoepfung(richtung, moment, trades)}
    for name, schritt in schritte.items():
        try:
            out[name] = schritt()
        except Exception:  # noqa: BLE001 - ein Lernpunkt darf nie den Trade stoppen
            out[name] = _fehlt("Fehler bei der Messung")
    return out


def quellen_aus_state(state: Any, symbol: str = "BTCUSDT") -> dict[str, Any]:
    """Eingaben aus dem Laufzeit-Zustand; was fehlt, bleibt weg (der Punkt heißt dann FEHLT). Nur lesen."""
    out: dict[str, Any] = {}
    with state.lock:
        out["gamma"] = (getattr(state, "gamma", None) or {}).get(symbol)
        out["gamma_zones"] = (getattr(state, "gamma_zones", None) or {}).get(symbol)
        interests = getattr(state, "open_interests", None) or {}
        out["open_interest"] = interests.get(symbol) or getattr(state, "open_interest", None) or None
        # Perp-Großorders für den Absorptions-Schatten (absorption_signal, 09.12.2026); der Vermerk selbst liest sie nicht
        out["perp_flow"] = (getattr(state, "perp_flows", None) or {}).get(symbol) or getattr(state, "perp_flow", None) or None
    try:
        import os

        if os.environ.get("TIM_RUNTIME_ENV") != "test":
            from src.dashboard.market_context import CACHE

            out["funding"] = CACHE.snapshot(symbol).get("funding")
    except Exception:  # noqa: BLE001 - ohne Funding fehlt nur die Zahl
        out["funding"] = None
    try:
        from src.dashboard import macro_calendar

        pfad = macro_calendar.calendar_path()
        out["calendar"] = macro_calendar.load_calendar(pfad) if pfad.exists() else None
    except Exception:  # noqa: BLE001
        out["calendar"] = None
    return out


TEXT_DE = {"wand": {"vor_ziel": "Orderbuch-Wand vor Ziel 1", "schuetzt_stop": "Wand schützt den Stop", "frei": "keine Wand im Weg"},
           "gamma": {"ziel_hinter_wand": "Ziel 1 hinter der Options-Wand", "ziel_ausserhalb_spanne": "Ziel 1 außerhalb der erwarteten Spanne",
                     "frei": "Options-Wände nicht im Weg"},
           "termin": {"vor_termin": "Termin kommt bald", "nach_termin": "kurz nach einem Termin", "ruhig": "kein Termin nah"},
           "delta": {"mit": "Delta der letzten Stunde mit dem Trade", "gegen": "Delta der letzten Stunde gegen den Trade", "neutral": "Delta neutral"},
           "hebel": {"neue_hebel": "neue Hebelwetten", "abbau": "Hebel werden abgebaut", "flach": "Hebel unverändert"},
           "erschoepfung": {"ja": "drückende Seite erschöpft", "nein": "keine Erschöpfung"}}


def text_de(k: Mapping[str, Any] | None) -> list[str]:
    if not isinstance(k, Mapping):
        return []
    teile = [TEXT_DE[p].get((k.get(p) or {}).get("lage"), "") for p in PUNKTE]
    if (k.get("gamma") or {}).get("perp_abstand_bekannt") is False and teile[PUNKTE.index("gamma")]:
        teile[PUNKTE.index("gamma")] += " (Abstand Perp/Deribit-Index unbekannt, ohne Umrechnung)"
    teile = [t for t in teile if t]
    return [f"Kontext (nur Vermerk): {', '.join(teile)}"] if teile else []
