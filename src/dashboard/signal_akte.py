"""Signal-Akte (Uzi 08.12.2026, Issue #482 FOCUS-03/04/05): jedes Zonen-Urteil mit Evidenz begründen und weiter beobachten.

Nur Papier, nur beschreibend. Die Akte ändert keinen Trade der Regel ``zonen-urteil``: Einstieg, Stop und Ziele bleiben,
wie die Regel sie setzt. Sie schreibt nur auf, *warum* das Urteil fiel, wie gut die Daten dafür waren und wie sich die
These danach entwickelt hat.

Referenzfall (Uzi): LONG "Verkäufer gescheitert" vom 08.12.2026 00:33 Uhr (23:32 UTC). Zone 47.300–47.575, Einstieg
47.946 (371 Punkte über der Zone), Stop 47.273, nach 50 Minuten ausgestoppt (−1,1 R netto). Im Besuch: große Verkäufe
129 BTC gegen 43 BTC, gesamt Delta −137 BTC; Orderbuch und Footprint flossen nicht ein.

Regel ``signal-akte/1`` (vorab festgelegt; Schwellen sind Startwerte, ausgewertet erst mit genug Fällen):

Begründung beim Urteil (nur Daten bis zum Einstieg):
- Aggressives Volumen in der Zone: alle Taker-Käufe/-Verkäufe der Footprint-Zeilen in der Zone, große Orders, Delta.
- Preisreaktion: wie tief die drückende Seite in die Zone kam (Anteil der Zonenbreite), Punkte Preisbewegung je 100 BTC
  ihres Volumens in der Zone gegen dieselbe Größe im ganzen Markt im selben Zeitraum (``wirkung_verhaeltnis`` < 1: ihr
  Volumen bewegte den Preis in der Zone weniger als sonst, ein Zeichen für Absorption; kein Beweis).
- Footprint-Imbalances: diagonal (Käufe auf Stufe i gegen Verkäufe auf Stufe i−1 und umgekehrt), mindestens 3-fach, beide
  Seiten > 0, im letzten Drittel der 5-Minuten-Fenster mit Handel im Band der Zone (1.2; bis 1.1 letztes Zeitdrittel
  des Besuchs, dort lag der Kurs meist schon außerhalb und es hieß fälschlich "keine Daten"). Mehr Imbalances der Gegenseite = bestätigt, mehr der drückenden Seite mit
  mindestens einer Treppe (3 Stufen) = widerlegt, sonst gemischt.
- Orderbuch (Bid/Ask-Liquidität ausgeführt, entfernt, aufgefüllt): beim Urteil NICHT_GEMESSEN; die Werkstatt misst es
  frühestens 10 Minuten nach dem Einstieg aus dem Orderbuch-Archiv (``zonen-liquiditaet/2``) und trägt es nach.
  ``nachtrag_en`` liefert dann die Folgezeilen für den Discord-Wecker.
- Zeitpunkte: Zone betreten, äußerster Punkt, Urteil, Einstieg; Verzug vom äußersten Punkt bis zum Einstieg und Abstand
  des Einstiegs zur Zone in Prozent und in R.
- Warnungen: später Einstieg (Abstand > 0,3 % oder > 0,5 R), weiter Stop (> 1 %), dünnes Volumen (große Orders der
  drückenden Seite < 300 BTC), alter Kurs (> 3 Min) oder lückenhafter Orderflow (< 80 % der 5-Minuten-Fenster).
- Historie: geschlossene Trades derselben Regel (n, im Plus, mittleres R); unter 30 heißt es ausdrücklich "zu wenig Fälle".

Verlauf nach dem Einstieg (Minute für Minute, geschlossene 1-Minuten-Kerzen):
- ``ZURUECK_IN_ZONE``: Schluss wieder in der Zone. Hat die drückende Seite in den 15 Minuten davor wieder mit großen Orders
  (mindestens doppelt so viel wie die Gegenseite) und Delta in ihrer Richtung gedrückt, wird die These ``WACKELT``.
- ``WIEDER_GEHALTEN``: Schluss verlässt die Zone wieder in Trade-Richtung, aus ``WACKELT`` zurück zu ``AKTIV``.
- ``UNGUELTIG`` (endgültig): Schluss jenseits des äußersten Punkts des Besuchs (die gescheiterte Seite kam doch weiter)
  oder, während die These wackelt, Schluss auf der anderen Seite der Zone. Notiert wird, was ein Ausstieg dort in R
  gebracht hätte (``schatten_r``, nur zum Vergleich für FOCUS-05, kein Trade).
- Ziel 1 und das Ende des Trades (Stop, Einstand, Ziel 2, Zeit) kommen aus dem Trade selbst.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from typing import Any

RULESET = "signal-akte/1.2"
TREND_EMA = {"tag": ("1d", 20), "h4": ("4h", 50),  # vorab festgelegt (Trendfilter-Rechnung 08.12.: T1, T2)
             # 5m-EMA200 (Uzi 08.12. "USDT.D 5m 200 EMA"; nachgerechnet: USDT.D und BTC zeigen in 97 % dasselbe).
             # Die Laufzeit hält nur 500 1m-Kerzen, daher gleiche Zeitspanne (1000 Minuten) auf 15m: EMA67.
             "m5": ("15m", 67)}
IMBALANCE = 3.0
TREPPE = 3
UEBERGEWICHT = 2.0
SPAET_PCT = 0.3
SPAET_R = 0.5
WEIT_STOP_PCT = 1.0
DUENN_BTC = 300.0
KURS_ALTER_MAX = timedelta(minutes=3)
ABDECKUNG_MIN = 0.8
DELTA_FENSTER = timedelta(minutes=15)
URTEIL_AB = 30
MINUTE = timedelta(minutes=1)
MAX_VERLAUF = 60
KONTEXT_PUNKTE = ("wand", "gamma", "termin", "delta", "hebel", "erschoepfung")  # wie signal_kontext.PUNKTE


def _zeit(wert: Any) -> datetime:
    moment = wert if isinstance(wert, datetime) else datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _kerzen(kerzen: Sequence[Mapping[str, Any]] | None) -> list[tuple[datetime, float, float, float]]:
    out = []
    for k in kerzen or []:
        try:
            out.append((_zeit(k["open_time"]), float(k["high"]), float(k["low"]), float(k["close"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out, key=lambda k: k[0])


def _zeilen(trades: Mapping[str, Any] | None, t0: datetime, t1: datetime, low: float, high: float) -> list[tuple[float, float, float, float]]:
    """Footprint-Zeilen (Fenster-Beginn s, Preisstufe, Verkäufe, Käufe) ganz im Zeitraum und im Preisband."""
    if not trades:
        return []
    breite = float(trades.get("bucket_seconds") or 300)
    a, b = t0.timestamp(), t1.timestamp()
    erster = t0.astimezone(timezone.utc)
    tage = {(erster + timedelta(days=i)).date().isoformat() for i in range(int((b - a) // 86400) + 2)}
    out = []
    for tag in tage:
        for row in (trades.get("days") or {}).get(tag) or []:
            try:
                fenster, stufe, verkauf, kauf = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if a <= fenster and fenster + breite <= b and low <= stufe <= high:
                out.append((fenster, stufe, verkauf, kauf))
    return out


def _fluss(trades: Mapping[str, Any] | None, t0: datetime, t1: datetime, low: float = 0.0, high: float = float("inf")) -> dict[str, Any] | None:
    try:
        from src.dashboard.level_overview import reaction
        return reaction(trades, low, high, t0, t1)
    except Exception:  # noqa: BLE001 - die Akte darf nie den Trade stoppen
        return None


def imbalances(zeilen: Sequence[tuple[float, float, float, float]], ratio: float = IMBALANCE) -> dict[str, int]:
    """Diagonale Imbalances und Treppen je Seite über alle Fenster; Nachbarn nur bei lückenlosen Preisstufen."""
    je_fenster: dict[float, dict[float, tuple[float, float]]] = {}
    for fenster, stufe, verkauf, kauf in zeilen:
        alt = je_fenster.setdefault(fenster, {}).get(stufe, (0.0, 0.0))
        je_fenster[fenster][stufe] = (alt[0] + verkauf, alt[1] + kauf)
    stufen = sorted({z[1] for z in zeilen})
    schritt = min((b - a for a, b in pairwise(stufen) if b > a), default=0.0)
    out = {"kauf": 0, "verkauf": 0, "kauf_treppen": 0, "verkauf_treppen": 0}
    for reihe in je_fenster.values():
        preise = sorted(reihe)
        kauf_bins, verkauf_bins = [], []
        for i, p in enumerate(preise):
            verkauf, kauf = reihe[p]
            if i > 0 and p - preise[i - 1] <= 1.5 * schritt:
                unten_verkauf = reihe[preise[i - 1]][0]
                if kauf > 0 and unten_verkauf > 0 and kauf >= ratio * unten_verkauf:
                    kauf_bins.append(i)
            if i + 1 < len(preise) and preise[i + 1] - p <= 1.5 * schritt:
                oben_kauf = reihe[preise[i + 1]][1]
                if verkauf > 0 and oben_kauf > 0 and verkauf >= ratio * oben_kauf:
                    verkauf_bins.append(i)
        out["kauf"] += len(kauf_bins)
        out["verkauf"] += len(verkauf_bins)
        out["kauf_treppen"] += _treppen(kauf_bins)
        out["verkauf_treppen"] += _treppen(verkauf_bins)
    return out


def _treppen(bins: Sequence[int]) -> int:
    zahl, lauf, vorher = 0, 0, None
    for b in bins:
        lauf = lauf + 1 if vorher is not None and b == vorher + 1 else 1
        if lauf == TREPPE:
            zahl += 1
        vorher = b
    return zahl


def _footprint(trades: Mapping[str, Any] | None, auf: datetime, zu: datetime, low: float, high: float, long: bool) -> dict[str, Any]:
    """Imbalances im Band der Zone; "hinten" ist das letzte Drittel der Fenster *mit Handel im Band* (1.2).

    Bis 1.1 war es das letzte Drittel der Besuchszeit. Der Besuch endet aber erst, wenn der Kurs die Zone samt Puffer
    verlassen hat; im letzten Zeitdrittel lag der Kurs meist schon über (LONG) oder unter (SHORT) dem Band, im Band
    gab es dort keinen Handel, und die Akte meldete "keine Daten", obwohl die Zone Footprint hatte (09.12.2026,
    beide Meldungen des Tages)."""
    zeilen = _zeilen(trades, auf, zu, low, high)
    if not zeilen:
        return {"status": "KEINE_DATEN", "grund": "kein ganzes Footprint-Fenster mit Handel im Band der Zone"}
    fenster = sorted({z[0] for z in zeilen})
    hinten_ab = fenster[-max(1, -(-len(fenster) // 3))]
    spaet = [z for z in zeilen if z[0] >= hinten_ab]
    ganz, hinten = imbalances(zeilen), imbalances(spaet)
    druck, gegen = ("verkauf", "kauf") if long else ("kauf", "verkauf")
    if hinten[gegen] > hinten[druck]:
        wort = "bestaetigt"
    elif hinten[druck] > hinten[gegen] and hinten[druck + "_treppen"] >= 1:
        wort = "widerlegt"
    else:
        wort = "gemischt"
    return {"status": "GEMESSEN", "urteil": wort, "ganzer_besuch": ganz, "letztes_drittel": hinten,
            "fenster": len(fenster), "fenster_hinten": len({z[0] for z in spaet})}


def trend(serien: Mapping[str, Sequence[Mapping[str, Any]]] | None) -> dict[str, Any]:
    """Trend-Vermerk (1.1, Trend-Schatten 08.12.2026): Schluss der letzten geschlossenen Kerze über/unter ihrem EMA.

    ``serien`` sind geschlossene Kerzen bis zum Einstieg (``chart_model.analytical_series``), kein Blick nach vorn.
    Tag: EMA20 der Tagesschlüsse, 4h: EMA50 der 4h-Schlüsse, m5: Näherung der 5m-EMA200 (15m-EMA67). Weniger Kerzen
    als die EMA-Länge: ``UNBEKANNT``."""
    out: dict[str, Any] = {}
    for name, (tf, laenge) in TREND_EMA.items():
        schluesse = []
        for k in (serien or {}).get(tf) or []:
            try:
                schluesse.append(float(k["close"]))
            except (KeyError, TypeError, ValueError):
                continue
        if len(schluesse) < laenge:
            out[name] = {"richtung": "UNBEKANNT", "kerzen": len(schluesse)}
            continue
        alpha, ema = 2 / (laenge + 1), sum(schluesse[:laenge]) / laenge
        for x in schluesse[laenge:]:
            ema += alpha * (x - ema)
        out[name] = {"richtung": "AUF" if schluesse[-1] > ema else "AB", "schluss": round(schluesse[-1], 2),
                     "ema": round(ema, 2), "kerzen": len(schluesse)}
    return out


def _mit_trend(info: Mapping[str, Any] | None, richtung: Any) -> str:
    r = (info or {}).get("richtung")
    if r not in ("AUF", "AB"):
        return "unbekannt"
    return "mit" if (r == "AUF") == (richtung == "LONG") else "gegen"


def anlegen(besuch: Mapping[str, Any], trade: Mapping[str, Any], kerzen: Sequence[Mapping[str, Any]] | None,
            trades: Mapping[str, Any] | None, stand: Mapping[str, Any] | None, kurs_alter_s: float | None = None,
            trend_info: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Begründung eines Zonen-Urteils aus den Daten bis zum Einstieg."""
    long = trade.get("richtung") == "LONG"
    low, high = float(besuch["low"]), float(besuch["high"])
    auf, zu = _zeit(besuch["opened_at"]), _zeit(besuch["closed_at"])
    einstieg, risiko = float(trade["einstieg"]), float(trade["risiko"])
    eingestiegen = _zeit(trade.get("eroeffnet") or besuch["closed_at"])
    liste = [k for k in _kerzen(kerzen) if k[0] + MINUTE <= eingestiegen]
    im_besuch = [k for k in liste if k[0] + MINUTE > auf and k[0] < zu]
    flow = besuch.get("orderflow") if isinstance(besuch.get("orderflow"), Mapping) else None

    # aggressives Volumen
    druck_seite = "Verkäufer" if long else "Käufer"
    aggressiv: dict[str, Any] = {"druckseite": druck_seite, "status": "KEINE_DATEN"}
    if flow:
        druck_gross = float(flow.get("verkaeufe_gross_btc" if long else "kaeufe_gross_btc") or 0)
        gegen_gross = float(flow.get("kaeufe_gross_btc" if long else "verkaeufe_gross_btc") or 0)
        aggressiv.update(status="GEMESSEN", druck_gross_btc=round(druck_gross, 1), gegen_gross_btc=round(gegen_gross, 1),
                         verhaeltnis=round(druck_gross / gegen_gross, 2) if gegen_gross else None,
                         druck_gesamt_btc=round(float(flow.get("verkaeufe_btc" if long else "kaeufe_btc") or 0), 1),
                         gegen_gesamt_btc=round(float(flow.get("kaeufe_btc" if long else "verkaeufe_btc") or 0), 1),
                         delta_btc=flow.get("delta_btc"))

    # Preisreaktion: wie weit kam die drückende Seite, und wie viel Bewegung brachte ihr Volumen
    werte, extrem_zeit = [], None
    if im_besuch:
        kerze = min(im_besuch, key=lambda k: k[2]) if long else max(im_besuch, key=lambda k: k[1])
        werte.append(kerze[2] if long else kerze[1])
        extrem_zeit = kerze[0]
    gemerkt = besuch.get("tief" if long else "hoch")  # mit Dochten, daraus setzt die Regel den Stop
    if isinstance(gemerkt, (int, float)):
        werte.append(float(gemerkt))
    extrem = (min(werte) if long else max(werte)) if werte else (low if long else high)
    breite = max(high - low, 1e-9)
    eindringen = ((high - extrem) if long else (extrem - low)) / breite
    reaktion: dict[str, Any] = {"extrem": round(extrem, 2), "eindringtiefe_zone": round(max(0.0, eindringen), 2),
                                "durch_die_zone": bool(eindringen > 1)}
    druck_btc = aggressiv.get("druck_gesamt_btc")
    if druck_btc:
        start = float(besuch.get("entry_price") or (high if long else low))
        weg = abs(start - extrem)
        reaktion["punkte_je_100_btc_zone"] = round(weg / druck_btc * 100, 1)
        markt = _fluss(trades, auf, zu)
        if markt and im_besuch:
            spanne = max(k[1] for k in im_besuch) - min(k[2] for k in im_besuch)
            gesamt = float(markt.get("kaeufe_btc", 0)) + float(markt.get("verkaeufe_btc", 0))
            if gesamt > 0:
                reaktion["punkte_je_100_btc_markt"] = round(spanne / gesamt * 100, 1)
                if reaktion["punkte_je_100_btc_markt"] > 0:
                    reaktion["wirkung_verhaeltnis"] = round(reaktion["punkte_je_100_btc_zone"] / reaktion["punkte_je_100_btc_markt"], 2)

    # Zeitpunkte und Einstieg
    rand = high if long else low
    abstand = (einstieg - rand) if long else (rand - einstieg)
    zeit = {"zone_betreten": _iso(auf), "extrem": _iso(extrem_zeit) if extrem_zeit else None, "urteil": _iso(zu),
            "einstieg": _iso(eingestiegen), "besuch_min": round((zu - auf).total_seconds() / 60),
            "verzug_extrem_bis_einstieg_min": round((eingestiegen - extrem_zeit - MINUTE).total_seconds() / 60) if extrem_zeit else None,
            "verzug_urteil_bis_einstieg_s": round((eingestiegen - zu).total_seconds())}
    einstieg_info = {"abstand_zone_punkte": round(abstand, 1), "abstand_zone_pct": round(abstand / einstieg * 100, 2),
                     "abstand_zone_r": round(abstand / risiko, 2) if risiko else None,
                     "stop_pct": round(risiko / einstieg * 100, 2)}

    # Daten
    fenster_soll = max(1, int((zu - auf).total_seconds() // float((trades or {}).get("bucket_seconds") or 300)))
    zeilen = _zeilen(trades, auf, zu, low, high)
    fp = _footprint(trades, auf, zu, min(low, extrem), max(high, extrem), long)
    je_fenster: dict[float, list[float]] = {}
    for fenster, _, verkauf, kauf in _zeilen(trades, auf, zu, min(low, extrem), max(high, extrem)):
        summe = je_fenster.setdefault(fenster, [0.0, 0.0])
        summe[0] += verkauf
        summe[1] += kauf
    fenster_ist = len({z[0] for z in _zeilen(trades, auf, zu, 0.0, float("inf"))}) if trades else 0
    abdeckung = round(min(1.0, fenster_ist / fenster_soll), 2) if trades else 0.0
    fehlend = []
    if not flow:
        fehlend.append("Orderflow in der Zone")
    if abdeckung < ABDECKUNG_MIN:
        fehlend.append(f"Orderflow-Abdeckung {int(abdeckung * 100)} %")
    if fp["status"] != "GEMESSEN":
        fehlend.append("Footprint")
    if kurs_alter_s is None or kurs_alter_s > KURS_ALTER_MAX.total_seconds():
        fehlend.append("frischer Kurs")
    fehlend.append("Orderbuch")
    daten = {"status": "TEILWEISE" if len(fehlend) == 1 else "LUECKENHAFT", "fehlend": fehlend,
             "orderflow_abdeckung": abdeckung, "kurs_alter_s": kurs_alter_s, "footprint_zeilen": len(zeilen)}

    # Historie derselben Regel
    fertig = [t for t in (stand or {}).get("trades") or [] if t.get("status") == "GESCHLOSSEN"]
    netto = [float(t["netto_r"]) for t in fertig if isinstance(t.get("netto_r"), (int, float))]
    historie = {"n": len(netto), "im_plus": sum(1 for x in netto if x > 0),
                "mittel_r": round(sum(netto) / len(netto), 2) if netto else None,
                "aussage": "zu wenig Fälle" if len(netto) < URTEIL_AB else "auswertbar", "urteil_ab": URTEIL_AB}

    warnungen = []
    if einstieg_info["abstand_zone_pct"] > SPAET_PCT or (einstieg_info["abstand_zone_r"] or 0) > SPAET_R:
        warnungen.append("SPAETER_EINSTIEG")
    if einstieg_info["stop_pct"] > WEIT_STOP_PCT:
        warnungen.append("WEITER_STOP")
    if aggressiv.get("status") == "GEMESSEN" and aggressiv["druck_gross_btc"] < DUENN_BTC:
        warnungen.append("DUENNES_VOLUMEN")
    if "frischer Kurs" in fehlend:
        warnungen.append("ALTER_KURS")
    if abdeckung < ABDECKUNG_MIN:
        warnungen.append("LUECKE_ORDERFLOW")
    if fp.get("urteil") == "widerlegt":
        warnungen.append("FOOTPRINT_WIDERSPRICHT")

    return {"ruleset": RULESET, "these": f"{druck_seite} gescheitert", "richtung": trade.get("richtung"),
            "zone": {"low": low, "high": high, "labels": list(besuch.get("labels") or [])},
            "aggressiv": aggressiv, "reaktion": reaktion, "footprint": fp,
            "orderbuch": {"status": "NICHT_GEMESSEN", "grund": "wird nachträglich aus dem Orderbuch-Archiv gemessen (zonen-liquiditaet/2)"},
            "fenster_zone": [[int(k), round(v[0], 3), round(v[1], 3)] for k, v in sorted(je_fenster.items())],
            "zeit": zeit, "einstieg": einstieg_info, "daten": daten, "historie": historie, "warnungen": warnungen,
            "trend": {**{k: dict(v) for k, v in (trend_info or {}).items()},
                      **{f"{k}_lage": _mit_trend((trend_info or {}).get(k), trade.get("richtung")) for k in TREND_EMA}},
            "zustand": "AKTIV", "in_zone": False, "geprueft_bis": _iso(eingestiegen),
            "verlauf": [{"zeit": _iso(zu), "ereignis": "URTEIL", "kurs": besuch.get("exit_price")},
                        {"zeit": _iso(eingestiegen), "ereignis": "EINSTIEG", "kurs": einstieg}]}


def _ereignis(akte: dict[str, Any], zeit: datetime, ereignis: str, kurs: float, **mehr: Any) -> None:
    akte["verlauf"].append({"zeit": _iso(zeit), "ereignis": ereignis, "kurs": round(kurs, 2), **mehr})
    akte["verlauf"].sort(key=lambda e: e["zeit"])  # Ziel 1 kommt aus dem Trade und kann älter sein
    if len(akte["verlauf"]) > MAX_VERLAUF:
        akte["verlauf"] = akte["verlauf"][:2] + akte["verlauf"][-(MAX_VERLAUF - 2):]


def verfolgen(akte: dict[str, Any], trade: Mapping[str, Any], kerzen: Sequence[Mapping[str, Any]] | None,
              trades: Mapping[str, Any] | None, at: datetime) -> dict[str, Any]:
    """These Minute für Minute neu bewerten; der Trade selbst bleibt unberührt."""
    long = trade.get("richtung") == "LONG"
    low, high = float(akte["zone"]["low"]), float(akte["zone"]["high"])
    extrem = float(akte["reaktion"]["extrem"])
    einstieg, risiko = float(trade["einstieg"]), float(trade["risiko"])
    ab = _zeit(akte.get("geprueft_bis") or trade["eroeffnet"])
    ende = _zeit(trade["geschlossen"]) if trade.get("geschlossen") else at
    for beginn, _, _, schluss in _kerzen(kerzen):
        zu = beginn + MINUTE
        if beginn < ab or zu > at or zu > ende or akte["zustand"] == "UNGUELTIG":
            continue
        drin = low <= schluss <= high
        if (schluss < extrem) if long else (schluss > extrem):
            akte["zustand"] = "UNGUELTIG"
            _ereignis(akte, zu, "UNGUELTIG", schluss, grund=f"{akte['aggressiv']['druckseite']} kamen über den äußersten Punkt",
                      schatten_r=round((1 if long else -1) * (schluss - einstieg) / risiko, 2))
        elif akte["zustand"] == "WACKELT" and ((schluss < low) if long else (schluss > high)):
            akte["zustand"] = "UNGUELTIG"
            _ereignis(akte, zu, "UNGUELTIG", schluss, grund="nach erneutem Druck auf der anderen Seite der Zone",
                      schatten_r=round((1 if long else -1) * (schluss - einstieg) / risiko, 2))
        elif drin and not akte.get("in_zone"):
            flow = _fluss(trades, zu - DELTA_FENSTER, zu)
            druck = gegen = delta = None
            if flow:
                druck = float(flow.get("verkaeufe_gross_btc" if long else "kaeufe_gross_btc") or 0)
                gegen = float(flow.get("kaeufe_gross_btc" if long else "verkaeufe_gross_btc") or 0)
                delta = flow.get("delta_btc")
            erneut = bool(flow and druck and druck >= UEBERGEWICHT * gegen and delta is not None and (delta < 0 if long else delta > 0))
            if erneut:
                akte["zustand"] = "WACKELT"
            _ereignis(akte, zu, "ZURUECK_IN_ZONE", schluss, delta_15min_btc=delta, druck_gross_btc=druck,
                      gegen_gross_btc=gegen, erneuter_druck=erneut if flow else None)
        elif not drin and akte.get("in_zone") and ((schluss > high) if long else (schluss < low)) and akte["zustand"] == "WACKELT":
            akte["zustand"] = "AKTIV"
            _ereignis(akte, zu, "WIEDER_GEHALTEN", schluss)
        akte["in_zone"] = drin
        akte["geprueft_bis"] = _iso(zu)
    if trade.get("ziel_1") and not akte.get("ziel_1_gemeldet"):
        akte["ziel_1_gemeldet"] = True
        _ereignis(akte, _zeit(trade["ziel_1"]), "ZIEL_1", float(trade["ziele"][0]))
    if trade.get("status") == "GESCHLOSSEN" and not akte.get("ergebnis"):
        _ereignis(akte, _zeit(trade["geschlossen"]), "ENDE", float(trade["ausstieg"]), grund=trade.get("grund"),
                  netto_r=trade.get("netto_r"))
        akte["ergebnis"] = {"grund": trade.get("grund"), "netto_r": trade.get("netto_r")}
    return akte


def _de(wert: float, stellen: int = 0) -> str:
    return f"{wert:,.{stellen}f}".replace(",", "X").replace(".", ",").replace("X", ".")


WARNUNG_EN = {"SPAETER_EINSTIEG": "late entry", "WEITER_STOP": "wide stop", "DUENNES_VOLUMEN": "thin volume",
              "ALTER_KURS": "stale price", "LUECKE_ORDERFLOW": "orderflow gaps", "FOOTPRINT_WIDERSPRICHT": "footprint disagrees",
              "ORDERBUCH_WEGGEZOGEN": "defending orders were pulled"}


def text_en(akte: Mapping[str, Any]) -> list[str]:
    """Short English lines for the Discord alarm (the Wecker writes English since 08.12.2026)."""
    a, r, fp, e, d, h = (akte.get(k) or {} for k in ("aggressiv", "reaktion", "footprint", "einstieg", "daten", "historie"))
    seite = "sellers" if akte.get("richtung") == "LONG" else "buyers"
    out = []
    if a.get("status") == "GEMESSEN":
        out.append(f"Aggressive {seite} in zone: {a['druck_gesamt_btc']} BTC (large {a['druck_gross_btc']} vs {a['gegen_gross_btc']}), delta {a.get('delta_btc')} BTC.")
    else:
        out.append("No orderflow measured in the zone.")
    zeile = f"Price reaction: {seite} reached {int(r.get('eindringtiefe_zone', 0) * 100)} % into the zone"
    if r.get("wirkung_verhaeltnis") is not None:
        zeile += f", their volume moved price {r['wirkung_verhaeltnis']}x as much as the market average"
    out.append(zeile + ".")
    if fp.get("status") == "GEMESSEN":
        hinten = fp["letztes_drittel"]
        out.append(f"Footprint (last third): buy imbalances {hinten['kauf']}, sell imbalances {hinten['verkauf']} → {fp['urteil']}.")
    else:
        out.append("Footprint: no data.")
    out.append(_orderbuch_en(akte))
    out.append(f"Entry {e.get('abstand_zone_pct')} % ({e.get('abstand_zone_r')} R) from the zone, stop {e.get('stop_pct')} %.")
    out.append(f"Track record of this rule: {h.get('n', 0)} closed, {h.get('im_plus', 0)} winners"
               + (" (too few to judge)." if h.get("aussage") == "zu wenig Fälle" else "."))
    out.append(f"Data: {d.get('status')}; missing: {', '.join(d.get('fehlend') or []) or 'nothing'}.")
    if akte.get("warnungen"):
        out.append("⚠️ " + ", ".join(WARNUNG_EN.get(w, w) for w in akte["warnungen"]))
    t = akte.get("trend") or {}
    if t.get("tag_lage") in ("mit", "gegen"):
        wort = {"mit": "with", "gegen": "against"}
        out.append(f"Trend (shadow only): daily {'with' if t['tag_lage'] == 'mit' else 'AGAINST'} trend, "
                   f"4h {wort.get(t.get('h4_lage'), 'unknown')}, 5m EMA200 {wort.get(t.get('m5_lage'), 'unknown')}.")
    return out


ORDERBUCH_WORT_EN = {"nachgelegt": "refilled (absorption supported)", "weggezogen": "pulled (defence gone)",
                     "aufgezehrt": "eaten up", "gemischt": "mixed"}


def _orderbuch_en(akte: Mapping[str, Any]) -> str:
    ob = akte.get("orderbuch") or {}
    status = ob.get("status", "NICHT_GEMESSEN")
    if status == "GEMESSEN":
        seite = "bids" if akte.get("richtung") == "LONG" else "asks"
        return (f"Order book ({seite} in zone): executed {ob.get('ausgefuehrt_btc')} BTC, pulled {ob.get('entfernt_btc')} BTC, "
                f"added {ob.get('nachgelegt_btc')} BTC → {ORDERBUCH_WORT_EN.get(ob.get('wort'), ob.get('wort'))}.")
    if status == "NICHT_GEMESSEN":  # die Werkstatt misst erst ~10 Min nach dem Einstieg aus dem Archiv
        return "Order book: measured from the archive about 10-25 min after entry, follow-up message then."
    wort = {"LUECKENHAFT": "not usable, the recorded book had gaps during the visit",
            "ZU_KURZ": "not usable, the visit was shorter than one 5-minute window"}
    return f"Order book: {wort.get(status, str(status).lower().replace('_', ' '))}."


def nachtrag_en(akte: Mapping[str, Any]) -> list[str]:
    """Folgemeldung für den Discord-Wecker, sobald die Orderbuch-Messung in der Akte steht (``mit_orderbuch``).

    Leer, solange das Orderbuch noch NICHT_GEMESSEN ist; der Wecker sendet sie einmal je Trade."""
    if (akte.get("orderbuch") or {}).get("status", "NICHT_GEMESSEN") == "NICHT_GEMESSEN":
        return []
    d = akte.get("daten") or {}
    out = [_orderbuch_en(akte), f"Data now: {d.get('status')}; missing: {', '.join(d.get('fehlend') or []) or 'nothing'}."]
    if "ORDERBUCH_WEGGEZOGEN" in (akte.get("warnungen") or []):
        out.append("⚠️ " + WARNUNG_EN["ORDERBUCH_WEGGEZOGEN"])
    return out


def text_de(akte: Mapping[str, Any]) -> list[str]:
    """Kurzfassung für Bericht und Tagebuch, mit Verlauf."""
    a, e, d = (akte.get(k) or {} for k in ("aggressiv", "einstieg", "daten"))
    out = [f"These: {akte.get('these')} ({akte.get('richtung')}), Zustand {akte.get('zustand')}."]
    if a.get("status") == "GEMESSEN":
        out.append(f"- Druck in der Zone: {_de(a['druck_gesamt_btc'])} BTC, große Orders {_de(a['druck_gross_btc'])} gegen {_de(a['gegen_gross_btc'])} BTC.")
    out.append(f"- Einstieg {_de(e.get('abstand_zone_pct', 0), 2)} % neben der Zone, Stop {_de(e.get('stop_pct', 0), 2)} %.")
    out.append(f"- Daten {d.get('status')}, fehlt: {', '.join(d.get('fehlend') or []) or 'nichts'}.")
    t = akte.get("trend") or {}
    if t.get("tag_lage"):
        out.append(f"- Trend (nur Vermerk): Tag {t['tag_lage']}, 4h {t.get('h4_lage', 'unbekannt')}, 5m-EMA200 {t.get('m5_lage', 'unbekannt')}.")
    if isinstance(akte.get("kontext"), Mapping):
        from src.dashboard.signal_kontext import text_de as kontext_text
        out += [f"- {z}" for z in kontext_text(akte["kontext"])]
    for schritt in akte.get("verlauf") or []:
        if schritt["ereignis"] not in ("URTEIL", "EINSTIEG"):
            out.append(f"- {schritt['zeit']}: {schritt['ereignis']} bei {_de(float(schritt['kurs']))}")
    return out


def auswertung(stand: Mapping[str, Any] | None) -> dict[str, Any]:
    """FOCUS-05-Vorlage: abgeschlossene Trades und Beobachtungen mit Akte nach Merkmal gruppiert, nur zählen.

    Nur Merkmale, die zum Einstieg feststehen (Warnungen, Footprint, bei Beobachtungen der Grund); der Zustand nach dem
    Einstieg ist Teil des Ergebnisses und wird nicht als Merkmal gezählt (Prüfung P41). Kein Test: Mittelwert,
    Streuung, Abstand zu "alle"; ``auswertbar`` heißt nur "mindestens 30". Für einen späteren Test gilt eine
    Mehrfachtest-Schwelle 0,05 / Anzahl Gruppen, Besuche derselben Zone am selben Tag zählen als eine Gruppe
    (``unabhaengig``), und Schwellen, die an diesen Daten gewählt wurden, brauchen neue Fälle zum Prüfen.
    ``schatten`` vergleicht das echte Ergebnis mit dem Ausstieg bei "These ungültig" (beschreibend, nachträglich)."""
    def fertig_mit(status: str) -> list[Mapping[str, Any]]:
        return [t for t in (stand or {}).get("trades") or []
                if t.get("status") == status and isinstance(t.get("akte"), Mapping) and isinstance(t.get("netto_r"), (int, float))]

    fertig, beob = fertig_mit("GESCHLOSSEN"), fertig_mit("BEOBACHTET")

    def gruppe(trades: Sequence[Mapping[str, Any]], basis: float | None = None) -> dict[str, Any]:
        netto = [float(t["netto_r"]) for t in trades]
        mittel = sum(netto) / len(netto) if netto else None
        streu = (sum((x - mittel) ** 2 for x in netto) / (len(netto) - 1)) ** 0.5 if len(netto) > 1 else None
        unabh = len({(str(t.get("eroeffnet", ""))[:10], json.dumps(t.get("zone"), sort_keys=True)) for t in trades})
        out = {"n": len(netto), "unabhaengig": unabh, "im_plus": sum(1 for x in netto if x > 0),
               "mittel_r": round(mittel, 2) if mittel is not None else None,
               "streuung_r": round(streu, 2) if streu is not None else None, "auswertbar": unabh >= URTEIL_AB}
        if basis is not None and mittel is not None:
            out["abstand_zu_alle_r"] = round(mittel - basis, 2)
        return out

    alle = gruppe(fertig)
    merkmale: dict[str, list[Mapping[str, Any]]] = {}
    for t in fertig:
        akte = t["akte"]
        for w in akte.get("warnungen") or ["OHNE_WARNUNG"]:
            merkmale.setdefault(f"warnung:{w}", []).append(t)
        merkmale.setdefault(f"footprint:{(akte.get('footprint') or {}).get('urteil', 'keine_daten')}", []).append(t)
        for k in TREND_EMA:  # Trend-Schatten: steht beim Einstieg fest
            merkmale.setdefault(f"trend_{k}:{(akte.get('trend') or {}).get(f'{k}_lage', 'unbekannt')}", []).append(t)
        kontext = akte.get("kontext")
        if isinstance(kontext, Mapping):  # Signal-Kontext (08.12.2026): steht beim Einstieg fest
            for punkt in KONTEXT_PUNKTE:
                merkmale.setdefault(f"kontext_{punkt}:{(kontext.get(punkt) or {}).get('lage', 'unbekannt')}", []).append(t)
    for t in beob:
        for k in t.get("schwaechen") or ["OHNE_GRUND"]:
            merkmale.setdefault(f"beobachtet:{k}", []).append(t)
        merkmale.setdefault(f"beobachtet_trend_tag:{(t['akte'].get('trend') or {}).get('tag_lage', 'unbekannt')}", []).append(t)
    schatten = [(float(t["netto_r"]), next(e["schatten_r"] for e in t["akte"]["verlauf"] if e["ereignis"] == "UNGUELTIG"))
                for t in fertig if any(e.get("ereignis") == "UNGUELTIG" for e in t["akte"].get("verlauf") or [])]
    gruppen = {k: gruppe(v, alle["mittel_r"]) for k, v in sorted(merkmale.items())}
    return {"ruleset": RULESET, "alle": alle, "beobachtet": gruppe(beob, alle["mittel_r"]), "gruppen": gruppen,
            "mehrfachtest_schwelle": round(0.05 / max(1, len(gruppen)), 4),
            "schatten": {"n": len(schatten), "echt_r": round(sum(a for a, _ in schatten), 2),
                         "bei_ungueltig_r": round(sum(b for _, b in schatten), 2)},
            "hinweis": f"Nur gezählt; ein Urteil über ein Merkmal erst ab {URTEIL_AB} unabhängigen Fällen je Gruppe, "
                       "mit Mehrfachtest-Schwelle und an neuen Fällen geprüft."}


def mit_orderbuch(akte: dict[str, Any], messung: Mapping[str, Any] | None) -> dict[str, Any]:
    """Orderbuch-Messung (``zonen-liquiditaet/2``, eigene Datei) in die Akte übernehmen; Daten-Status nachziehen."""
    if not isinstance(messung, Mapping):
        return akte
    akte["orderbuch"] = dict(messung)
    daten = akte.setdefault("daten", {})
    fehlend = [f for f in daten.get("fehlend") or [] if f != "Orderbuch"]
    if messung.get("status") != "GEMESSEN":
        fehlend.append("Orderbuch")
    daten["fehlend"] = fehlend
    daten["status"] = "VOLLSTAENDIG" if not fehlend else "TEILWEISE" if len(fehlend) == 1 else "LUECKENHAFT"
    if messung.get("wort") == "weggezogen" and "ORDERBUCH_WEGGEZOGEN" not in akte.setdefault("warnungen", []):
        akte["warnungen"].append("ORDERBUCH_WEGGEZOGEN")
    return akte
