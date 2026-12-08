"""Orderbuch-Belege für Zonen-Urteile (Uzi 08.12.2026, Issue #482 FOCUS-03/04, Regel ``zonen-liquiditaet/2``).

Frage aus dem Referenzfall 08.12. 00:33 (LONG "Verkäufer gescheitert"): Wurde die Bid-Liquidität in der Zone
*ausgeführt*, *entfernt* oder *wieder aufgefüllt*? Nur lesen, nur Papier, kein Einfluss auf einen Trade.

Quelle ist das eigene Orderbuch-Archiv (Binance USD-M Perp, :mod:`.binance`, Buch nach :mod:`.book` mit Update-ID-Kette;
ein Kettenbruch heißt "nicht synchron", nichts wird geraten). Die verteidigende Seite ist bei LONG die Bid-Seite
(Verkäufer drücken von oben in Kauf-Orders), bei SHORT die Ask-Seite.

Je 5-Minuten-Fenster im Besuch und je Preisstufe im Band der Zone:
- ``abnahme`` = Summe aller Rückgänge der ruhenden Menge, ``zunahme`` = Summe aller Zunahmen (je 100-ms-Meldung, netto
  je Stufe; was innerhalb einer Meldung kommt und geht, sieht man nicht).
- ``ausgefuehrt`` = aggressive Gegen-Orders im Band aus dem eigenen Perp-Handelsspeicher (``data/perp_flow``, Binance
  USD-M aggTrades, bei LONG die Taker-Verkäufe): derselbe Markt wie das Buch (Prüfung P41: der Spot-Footprint der Akte
  ist ein anderer Markt und ließ zu viel als "entfernt" erscheinen). Fehlt der Perp-Speicher für ein Fenster, bleibt
  Ausgeführtes offen und es gibt kein Wort. Das Band ist die Zone ohne Verschiebung (Buch und Handel vom selben Markt).
- ``entfernt`` = Abnahme minus Ausgeführtes (nicht unter 0): weggezogene Orders. ``nachgelegt`` = Zunahme.
Offen (Prüfung P41-R2): Die Zone stammt aus dem BTC-Spot-Chart, das Band liegt am Perp also um den Abstand Spot/Perp
daneben (ungemessen; bei schmalen Zonen kann das zählen). Die Schwelle "dünn" der Akte (Footprint im Band) und die von
Zonen-Urteil 1.3 (Orderflow des Besuchs) sind zwei verschiedene Messgrößen.
Nur ganze 5-Minuten-Fenster im Besuch zählen, und nur solche ohne Buch-Lücke; Start- und Endmenge gelten für dieselben
Fenster. Ohne ganzes Fenster heißt es ``ZU_KURZ`` ohne Wort.

Wort (Startwerte, noch an keinem Datensatz geprüft): ``nachgelegt`` (Absorption gestützt) wenn Zunahme ≥ 0,8 × Abnahme und etwas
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
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.research_lab.orderbook.book import Book
from src.research_lab.orderbook.walls import _recv_ms, segments

RULESET = "zonen-liquiditaet/2"
FENSTER_S = 300
VORLAUF_S = 660          # Snapshots kommen alle 600 s: so früh lesen, dass zum Besuchsbeginn ein Buch steht
NACHLAUF_MS = 120_000   # Empfangszeit kann der Börsenzeit nachhinken (Mac bis 43 s) und ist nach P39 nicht sortiert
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
                    if t != 1 << 62 and t > bis_ms + NACHLAUF_MS:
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
           ausgefuehrt: Mapping[int, float] | None = None) -> dict[str, Any]:
    """Ruhende Liquidität der verteidigenden Seite (``bids``/``asks``) im Band, zerlegt je ganzem 5-Minuten-Fenster.

    ``ausgefuehrt``: Taker-Menge im Band je Fenster (Schlüssel = Fensterbeginn in s). Fehlt ein Fenster darin, ist
    Ausgeführtes für die ganze Messung offen."""
    book = Book()
    band = (low, high)
    fenster: dict[int, dict[str, float]] = {}
    gestoert: set[int] = set()
    start_menge = end_menge = None
    synchron_ms, letzte_t, zuletzt_gesehen, bruch_ab = 0, None, None, None
    vorher_bruch = False  # Buch vor dem Besuch gerissen und noch nicht wieder synchron
    laufend: float | None = None  # ruhende Menge im Band, mitgeführt; None = nach Reset neu zählen

    def fenster_von(t_ms: int) -> int:
        return (t_ms // 1000) // FENSTER_S * FENSTER_S

    def ganz(schluessel: int) -> bool:
        return schluessel * 1000 >= von_ms and (schluessel + FENSTER_S) * 1000 <= bis_ms

    def menge() -> float:
        stufen = book.bids if seite == "bids" else book.asks
        return float(sum(q for p, q in stufen.items() if band[0] <= float(p) <= band[1]))

    def bruch() -> None:
        nonlocal letzte_t, laufend, bruch_ab, vorher_bruch
        if zuletzt_gesehen is None:
            vorher_bruch = True  # eine Lücke vor dem Besuch zählt nur, wenn das Buch bei Besuchsbeginn noch nicht steht
        elif bruch_ab is None:
            bruch_ab = zuletzt_gesehen
        letzte_t = laufend = None

    for row in rows:
        kind = row.get("kind")
        if kind == "gap":
            book.reset()
            bruch()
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
        alt = {p: (book.bids if seite == "bids" else book.asks).get(p) for p, _ in (msg.get("b" if seite == "bids" else "a") or [])}
        if book.apply(msg) != "applied":
            if t <= bis_ms:
                bruch()
            continue
        if t < von_ms:
            vorher_bruch = False  # vor dem Besuch wieder synchron
            continue
        if t > bis_ms:
            continue  # nach P39 nicht sortiert: nach dem Besuch kann noch Besuchszeit folgen
        if vorher_bruch and zuletzt_gesehen is None:
            bruch_ab, vorher_bruch = von_ms, False
        if bruch_ab is not None:
            # alle Fenster zwischen letzter guter Meldung und Wiederaufnahme zählen nicht (Loch im Buch)
            k = fenster_von(max(bruch_ab, von_ms))
            while k <= fenster_von(t):
                gestoert.add(k)
                k += FENSTER_S
            bruch_ab = None
        zuletzt_gesehen = t
        if laufend is None:
            laufend = menge()
            alt = {}  # frisch gezählt: diese Meldung ist schon drin
        if letzte_t is not None:
            synchron_ms += t - letzte_t
        letzte_t = t
        schluessel = fenster_von(t)
        im_fenster = ganz(schluessel)
        if im_fenster and start_menge is None:
            start_menge = laufend
        f = fenster.setdefault(schluessel, {"abnahme": 0.0, "zunahme": 0.0}) if im_fenster else {"abnahme": 0.0, "zunahme": 0.0}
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
        if im_fenster:
            end_menge = laufend
    if bruch_ab is not None:
        k = fenster_von(max(bruch_ab, von_ms))
        while k * 1000 < bis_ms:
            gestoert.add(k)
            k += FENSTER_S
    dauer = max(1, bis_ms - von_ms)
    sync = round(min(1.0, synchron_ms / dauer), 2)
    gut = {k: v for k, v in fenster.items() if k not in gestoert}
    out: dict[str, Any] = {"ruleset": RULESET, "seite": seite, "band": [round(low, 2), round(high, 2)],
                           "synchron_anteil": sync, "fenster": len(gut), "fenster_mit_luecke": len(gestoert & set(fenster))}
    erstes = fenster_von(von_ms) + (0 if fenster_von(von_ms) * 1000 >= von_ms else FENSTER_S)
    if (erstes + FENSTER_S) * 1000 > bis_ms:
        out.update(status="ZU_KURZ", grund="Besuch enthält kein ganzes 5-Minuten-Fenster")
        return out
    if start_menge is None or sync < SYNC_MIN or not gut:
        grund = (f"Buch nur {int(sync * 100)} % der Besuchszeit synchron" if sync < SYNC_MIN or start_menge is None
                 else "jedes ganze Fenster hat eine Buch-Lücke")
        out.update(status="LUECKENHAFT", grund=grund)
        return out
    abnahme = sum(f["abnahme"] for f in gut.values())
    zunahme = sum(f["zunahme"] for f in gut.values())
    aus = None
    if ausgefuehrt is not None and all(k in ausgefuehrt for k in gut):
        aus = sum(float(ausgefuehrt[k]) for k in gut)
    entfernt = max(0.0, abnahme - aus) if aus is not None else None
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


def perp_ausgefuehrt(perp_dir: Path | None, low: float, high: float, long: bool, von_ms: int, bis_ms: int) -> dict[int, float] | None:
    """Taker-Menge im Band je 5-Minuten-Fenster aus dem eigenen Perp-Handelsspeicher (``perp-<Tag>.json.gz``, Zeilen
    ``[bucket, level, bid, ask]``, bid = Taker-Verkäufe). Ein Fenster ohne irgendeine Zeile gilt als nicht erfasst."""
    if perp_dir is None:
        return None
    erster = datetime.fromtimestamp(von_ms / 1000, timezone.utc).date()
    letzter = datetime.fromtimestamp(bis_ms / 1000, timezone.utc).date()
    out: dict[int, float] = {}
    erfasst: set[int] = set()
    for i in range((letzter - erster).days + 1):
        tag = (erster + timedelta(days=i)).isoformat()
        pfad = next((p for p in (Path(perp_dir) / f"perp-{tag}.json.gz", Path(perp_dir) / "archive" / f"perp-{tag}.json.gz")
                     if p.is_file()), None)
        if pfad is None:
            continue
        try:
            daten = json.loads(gzip.decompress(pfad.read_bytes()))
        except (OSError, ValueError, EOFError, zlib.error):
            continue
        for bucket, level, bid, ask in daten.get("rows") or []:
            b = int(bucket)
            if not von_ms <= b * 1000 < bis_ms:
                continue
            erfasst.add(b)
            if low <= float(level) <= high:
                out[b] = out.get(b, 0.0) + float(bid if long else ask)
    return {b: out.get(b, 0.0) for b in erfasst}


def fuer_trade(root: Path, trade: Mapping[str, Any], besuch: Mapping[str, Any] | None, symbol: str = "BTCUSDT",
               perp_dir: Path | None = None) -> dict[str, Any]:
    """Messung für einen Zonen-Urteil-Trade; Band und Zeitraum aus Akte oder Besuch, Ausgeführtes aus dem Perp-Speicher."""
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
    aus = perp_ausgefuehrt(perp_dir, low, high, long, von, bis)
    out = messen(zeilen(root, symbol, von, bis), low, high, "bids" if long else "asks", von, bis, aus)
    if out.get("wort") == "offen":
        out["hinweis"] = "Perp-Handelsspeicher deckt den Besuch nicht ab: Ausgeführtes und Entferntes bleiben offen"
    return out


def _ende(trade: Mapping[str, Any]) -> datetime | None:
    akte = trade.get("akte") if isinstance(trade.get("akte"), Mapping) else {}
    wert = trade.get("eroeffnet") or (akte.get("zeit") or {}).get("urteil") or trade.get("signal_zeit")
    if not wert:
        return None
    return datetime.fromtimestamp(_ms(wert) / 1000, timezone.utc)


def nachtragen(journal_dir: Path, root: Path, symbol: str = "BTCUSDT", now: datetime | None = None,
               perp_dir: Path | None = None) -> dict[str, Any]:
    """Für jeden Trade ohne Orderbuch-Beleg einmal messen; Ergebnis in eine eigene Datei (kein Schreiben ins Tagebuch).

    ``perp_dir``: Perp-Handelsspeicher, Standard ``<data>/perp_flow`` neben dem Tagebuch-Ordner."""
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
            messung = fuer_trade(root, trade, besuch, symbol, perp_dir or journal_dir.parent / "perp_flow")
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
