"""Orderbuch-Belege für Zonen-Urteile (Uzi 08.12.2026, Issue #482 FOCUS-03/04, Regel ``zonen-liquiditaet/1``).

Frage aus dem Referenzfall 08.12. 00:33 (LONG "Verkäufer gescheitert"): Wurde die Bid-Liquidität in der Zone
*ausgeführt*, *entfernt* oder *wieder aufgefüllt*? Nur lesen, nur Papier, kein Einfluss auf einen Trade.

Quelle ist das eigene Orderbuch-Archiv (Binance USD-M Perp, :mod:`.binance`, Buch nach :mod:`.book` mit Update-ID-Kette;
ein Kettenbruch heißt "nicht synchron", nichts wird geraten). Die verteidigende Seite ist bei LONG die Bid-Seite
(Verkäufer drücken von oben in Kauf-Orders), bei SHORT die Ask-Seite.

Je 5-Minuten-Fenster im Besuch und je Preisstufe im Band der Zone:
- ``abnahme`` = Summe aller Rückgänge der ruhenden Menge, ``zunahme`` = Summe aller Zunahmen (je 100-ms-Meldung, netto
  je Stufe; was innerhalb einer Meldung kommt und geht, sieht man nicht).
- ``ausgefuehrt`` = aggressive Gegen-Orders im Band laut Footprint der Signal-Akte (bei LONG die Taker-Verkäufe). Fehlt
  der Footprint, bleibt es offen.
- ``entfernt`` = Abnahme minus Ausgeführtes (nicht unter 0): weggezogene Orders. ``nachgelegt`` = Zunahme.
Footprint und Buch kommen von verschiedenen Märkten (Chart/Footprint vs. Perp-Buch); deshalb wird das Band um den
gemessenen Versatz Perp-Mitte minus Einstiegskurs zum Einstiegszeitpunkt verschoben (nur wenn er unter 0,2 % liegt).

Wort (vorab festgelegt, Startwerte): ``nachgelegt`` (Absorption gestützt) wenn Zunahme ≥ 0,8 × Abnahme und etwas
ausgeführt wurde; ``weggezogen`` wenn mehr entfernt als ausgeführt und am Ende weniger als die Hälfte der Start-Menge
steht; ``aufgezehrt`` wenn Ausgeführtes ≥ Entferntes und Zunahme < 0,5 × Abnahme; sonst ``gemischt``. Ist das Buch in
weniger als 80 % der Besuchszeit synchron, heißt es ``LUECKENHAFT`` ohne Wort.

    python -m src.research_lab.orderbook zonen --root ~/Documents/TIM/orderbook/binance --journal data/journal
"""
from __future__ import annotations

import gzip
import json
import os
import zlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.orderbook.book import Book
from src.research_lab.orderbook.walls import _recv_ms, segments

RULESET = "zonen-liquiditaet/1"
FENSTER_S = 300
VORLAUF_S = 660          # Snapshots kommen alle 600 s: so früh lesen, dass zum Besuchsbeginn ein Buch steht
MAX_VERSATZ = 0.002
NACHGELEGT = 0.8
AUFGEZEHRT = 0.5
SYNC_MIN = 0.8
SIDECAR = "tim_zonen_orderbuch.json"
WARTEN = timedelta(minutes=10)      # so lange nach dem Einstieg warten, bis das Archiv den Zeitraum sicher enthält
NEU_VERSUCH = timedelta(hours=2)    # eine lückenhafte Messung wird bis dahin nicht festgeschrieben
MAX_JE_LAUF = 5                     # höchstens so viele Messungen je Werkstatt-Lauf


def _ms(wert: Any) -> int:
    moment = datetime.fromisoformat(str(wert).replace("Z", "+00:00"))
    moment = moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def zeilen(root: Path, symbol: str, von_ms: int, bis_ms: int) -> Iterator[dict]:
    """Rekorder-Zeilen zwischen ``von_ms`` (minus Vorlauf) und ``bis_ms``; vorher wird nicht geparst."""
    start = von_ms - VORLAUF_S * 1000
    erster = datetime.fromtimestamp(start / 1000, timezone.utc).date()
    letzter = datetime.fromtimestamp(bis_ms / 1000, timezone.utc).date()
    tage = {(erster + timedelta(days=i)).isoformat() for i in range((letzter - erster).days + 1)}
    for pfad in segments(root, symbol):
        if pfad.name.split(".")[0] not in tage:
            continue
        try:
            with gzip.open(pfad, "rb") as fh:
                for line in fh:
                    t = _recv_ms(line)
                    if t < start:
                        continue
                    if t != 1 << 62 and t > bis_ms:
                        break
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        except (EOFError, zlib.error, OSError):
            # das laufende Tagessegment hat noch kein gzip-Ende; was bis hierher lesbar war, zählt
            continue


def messen(rows: Iterable[dict], low: float, high: float, seite: str, von_ms: int, bis_ms: int,
           ausgefuehrt: Mapping[int, float] | None = None, versatz_bei_ms: int | None = None,
           einstieg: float | None = None) -> dict[str, Any]:
    """Ruhende Liquidität der verteidigenden Seite (``bids``/``asks``) im Band, zerlegt je 5-Minuten-Fenster."""
    book = Book()
    band = (low, high)
    fenster: dict[int, dict[str, float]] = {}
    start_menge = end_menge = None
    synchron_ms, letzte_t, versatz = 0, None, None
    laufend: float | None = None  # ruhende Menge im Band, mitgeführt; None = nach Reset neu zählen

    def menge() -> float:
        stufen = book.bids if seite == "bids" else book.asks
        return float(sum(q for p, q in stufen.items() if band[0] <= float(p) <= band[1]))

    for row in rows:
        kind = row.get("kind")
        if kind == "gap":
            book.reset()
            letzte_t = laufend = None
            continue
        if kind == "snapshot":
            if not book.synced:
                book.load_snapshot(row["msg"])
                laufend = None
            continue
        if kind != "depth":
            continue
        msg = row["msg"]
        t = int(msg.get("E", row.get("recv_ms", 0)))
        if t > bis_ms:
            break
        alt = {p: (book.bids if seite == "bids" else book.asks).get(p) for p, _ in (msg.get("b" if seite == "bids" else "a") or [])}
        if book.apply(msg) != "applied":
            letzte_t = laufend = None
            continue
        if versatz is None and versatz_bei_ms is not None and einstieg and t >= versatz_bei_ms and book.bids and book.asks:
            mitte = (max(float(p) for p in book.bids) + min(float(p) for p in book.asks)) / 2
            if abs(mitte - einstieg) / einstieg < MAX_VERSATZ:
                versatz = mitte - einstieg
        if t < von_ms:
            continue
        if laufend is None:
            laufend = menge()
            alt = {}  # frisch gezählt: diese Meldung ist schon drin
        if start_menge is None:
            start_menge = laufend
        if letzte_t is not None:
            synchron_ms += t - letzte_t
        letzte_t = t
        schluessel = (t // 1000) // FENSTER_S * FENSTER_S
        ganz = schluessel * 1000 >= von_ms and (schluessel + FENSTER_S) * 1000 <= bis_ms
        # nur ganze Fenster: der Footprint (Ausgeführtes) zählt auch nur ganze Fenster im Besuch
        f = fenster.setdefault(schluessel, {"abnahme": 0.0, "zunahme": 0.0}) if ganz else {"abnahme": 0.0, "zunahme": 0.0}
        stufen = book.bids if seite == "bids" else book.asks
        for p, _ in msg.get("b" if seite == "bids" else "a") or []:
            if not band[0] <= float(p) <= band[1]:
                continue
            if p not in alt:
                continue
            vorher = float(alt.get(p) or 0)
            jetzt = float(stufen.get(p) or 0)
            laufend += jetzt - vorher
            if jetzt < vorher:
                f["abnahme"] += vorher - jetzt
            else:
                f["zunahme"] += jetzt - vorher
        end_menge = laufend
    dauer = max(1, bis_ms - von_ms)
    sync = round(min(1.0, synchron_ms / dauer), 2)
    out: dict[str, Any] = {"ruleset": RULESET, "seite": seite, "band": [round(low, 2), round(high, 2)],
                           "synchron_anteil": sync, "fenster": len(fenster)}
    if versatz is not None:
        out["versatz"] = round(versatz, 2)
    if start_menge is None or sync < SYNC_MIN:
        out.update(status="LUECKENHAFT", grund=f"Buch nur {int(sync * 100)} % der Besuchszeit synchron")
        return out
    abnahme = sum(f["abnahme"] for f in fenster.values())
    zunahme = sum(f["zunahme"] for f in fenster.values())
    aus = None
    if ausgefuehrt is not None:
        aus = sum(float(ausgefuehrt.get(k, 0)) for k in fenster)
    entfernt = max(0.0, abnahme - (aus or 0.0)) if aus is not None else None
    if aus is None:
        wort = "offen"
    elif abnahme > 0 and zunahme >= NACHGELEGT * abnahme and aus > 0:
        wort = "nachgelegt"
    elif entfernt is not None and entfernt > aus and (end_menge or 0) < 0.5 * start_menge:
        wort = "weggezogen"
    elif entfernt is not None and aus >= entfernt and zunahme < AUFGEZEHRT * abnahme:
        wort = "aufgezehrt"
    else:
        wort = "gemischt"
    out.update(status="GEMESSEN", wort=wort, start_btc=round(start_menge, 2), ende_btc=round(end_menge or 0.0, 2),
               abnahme_btc=round(abnahme, 2), zunahme_btc=round(zunahme, 2),
               ausgefuehrt_btc=round(aus, 2) if aus is not None else None,
               entfernt_btc=round(entfernt, 2) if entfernt is not None else None, nachgelegt_btc=round(zunahme, 2))
    return out


def fuer_trade(root: Path, trade: Mapping[str, Any], besuch: Mapping[str, Any] | None, symbol: str = "BTCUSDT") -> dict[str, Any]:
    """Messung für einen Zonen-Urteil-Trade; Band, Zeitraum und Ausgeführtes aus Akte oder Besuch."""
    akte = trade.get("akte") if isinstance(trade.get("akte"), Mapping) else {}
    zone = akte.get("zone") or trade.get("zone") or {}
    low, high = float(zone["low"]), float(zone["high"])
    extrem = (akte.get("reaktion") or {}).get("extrem")
    if isinstance(extrem, (int, float)):
        low, high = min(low, float(extrem)), max(high, float(extrem))
    zeit = akte.get("zeit") or {}
    auf = zeit.get("zone_betreten") or (besuch or {}).get("opened_at")
    zu = zeit.get("urteil") or trade.get("signal_zeit") or (besuch or {}).get("closed_at")
    if not auf or not zu:
        return {"ruleset": RULESET, "status": "KEIN_BESUCH"}
    von, bis = _ms(auf), _ms(zu)
    long = trade.get("richtung") == "LONG"
    seite = "bids" if long else "asks"
    aus = None
    zeilen_fp = akte.get("fenster_zone")
    if isinstance(zeilen_fp, Sequence) and zeilen_fp:  # leer = kein Footprint: Ausgeführtes bleibt offen
        aus = {int(z[0]): float(z[1] if long else z[2]) for z in zeilen_fp}
    einstieg_ms = _ms(trade["eroeffnet"]) if trade.get("eroeffnet") else None
    # erster Lauf nur, um den Versatz zu messen; dann das Band verschieben und richtig messen
    probe = messen(zeilen(root, symbol, einstieg_ms or bis, (einstieg_ms or bis) + 60_000), low, high, seite,
                   einstieg_ms or bis, (einstieg_ms or bis) + 60_000, None, einstieg_ms, float(trade.get("einstieg") or 0))
    versatz = float(probe.get("versatz") or 0.0)
    out = messen(zeilen(root, symbol, von, bis), low + versatz, high + versatz, seite, von, bis, aus)
    out["versatz"] = round(versatz, 2) if probe.get("versatz") is not None else None
    if aus is None:
        out["hinweis"] = "ohne Footprint je Fenster: Ausgeführtes und Entferntes bleiben offen"
    return out


def _ende(trade: Mapping[str, Any]) -> datetime | None:
    akte = trade.get("akte") if isinstance(trade.get("akte"), Mapping) else {}
    wert = trade.get("eroeffnet") or (akte.get("zeit") or {}).get("urteil") or trade.get("signal_zeit")
    if not wert:
        return None
    return datetime.fromtimestamp(_ms(wert) / 1000, timezone.utc)


def nachtragen(journal_dir: Path, root: Path, symbol: str = "BTCUSDT", now: datetime | None = None) -> dict[str, Any]:
    """Für jeden Trade ohne Orderbuch-Beleg einmal messen; Ergebnis in eine eigene Datei (kein Schreiben ins Tagebuch)."""
    from src.dashboard.zonen_urteil import DEFAULT_PATH, laden
    stand = laden(journal_dir / DEFAULT_PATH.name)
    besuche = []
    watch = journal_dir / "tim_level_watch.json"
    if watch.is_file():
        try:
            besuche = json.loads(watch.read_text(encoding="utf-8")).get("visits") or []
        except ValueError:
            besuche = []
    ziel = journal_dir / SIDECAR
    try:
        fertig = json.loads(ziel.read_text(encoding="utf-8")) if ziel.is_file() else {}
    except ValueError:
        fertig = {}
    now = now or datetime.now(timezone.utc)
    neu = versucht = 0
    for trade in stand.get("trades") or []:
        tid = trade.get("id")
        ende = _ende(trade)
        if not tid or tid in fertig or ende is None or now < ende + WARTEN:
            continue
        if versucht >= MAX_JE_LAUF:
            break
        versucht += 1
        besuch = next((b for b in besuche if b.get("closed_at") == trade.get("signal_zeit")), None)
        try:
            messung = fuer_trade(root, trade, besuch, symbol)
        except (KeyError, TypeError, ValueError, IndexError, OSError, EOFError, zlib.error) as fehler:
            messung = {"ruleset": RULESET, "status": "FEHLER", "grund": type(fehler).__name__}
        if messung.get("status") in ("LUECKENHAFT", "FEHLER") and now < ende + NEU_VERSUCH:
            continue  # das Archiv kann noch nachkommen: später erneut messen
        fertig[tid] = messung
        neu += 1
    if neu:
        tmp = ziel.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(fertig, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, ziel)
    return {"neu": neu, "gesamt": len(fertig), "datei": str(ziel)}
