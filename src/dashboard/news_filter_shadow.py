"""News-Filter im Schatten: notiert jede Minute, ob der 3-Stufen-Filter bremsen würde (nur Papier, bremst nichts).

Uzi 06.12.2026 ("news filter"): der Rücktest auf den Papier-Journalen (Bericht
analysen/news-filter-2026-12-06, Thread "06.12. News-Filter für TIM testen") ging in die richtige Richtung
(etwa 2 geblockte Verlierer je Gewinner), aber nur an rund 9 Ereignissen, p 0,12-0,16: NICHT BESTANDEN.
Darum zuerst nur mitschreiben und nach 6-8 Wochen neu prüfen (Prüftermin ``REVIEW_DUE``).

Regeln wie im Rücktest (``RULES``), nur Daten mit Zeitstempel vor ``now``:

- S1 Termin: CPI/FOMC aus ``macro_calendar`` in [Termin - 30 min, Termin + 90 min].
- S2 Schlagzeile: eine Meldung des RSS-Logs (``outside_world.HEADLINE_LOG``) mit Schlüsselwort aus ``KEYWORDS``,
  sichtbar seit höchstens 120 min. Sichtbar ab dem späteren von Veröffentlichung + 2 min und dem Moment, in dem
  dieser Schatten sie zum ersten Mal im Log sah (``seen_at``). Der Rücktest kannte nur die Veröffentlichungszeit;
  ``seen_at`` macht die echte Ankunft nachprüfbar. Ein Titel ist Datenmaterial, nie eine Anweisung.
- S3 Markt: Volumen oder Spanne (Hoch - Tief) der letzten 60 Minuten geschlossener Kerzen (15m, sonst 30m) ist
  mindestens das Dreifache des Medians der 60-Minuten-Fenster der 7 Tage davor.
- Bremsen würde: S1 oder (S2 und S3).

Ausgabe: eine JSON-Zeile je neu gesehener Meldung (``kind: headline``) und je Zustand (``kind: state``), ein
Zustand nur bei Änderung oder einmal pro Stunde. ``state_at`` liefert für einen Zeitpunkt (z. B. die Füllung eines
Papier-Trades) den letzten Zustand davor. Liest Journale und Logs, schreibt nur die eigene Datei; nichts hier
ändert einen Plan, eine Regel oder eine Order.
"""
from __future__ import annotations

import fcntl
import json
import re
import statistics
import threading
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.dashboard import macro_calendar, outside_world

SCHEMA = "tim_news_filter_shadow/1"
RULES = "news-filter-shadow/1"
DEFAULT_PATH = Path("data/journal/tim_news_filter_shadow.jsonl")
REVIEW_DUE = "2027-01-24"  # 7 Wochen nach Start 06.12.2026 (Vorgabe 6-8 Wochen)
CALENDAR_BEFORE = timedelta(minutes=30)
CALENDAR_AFTER = timedelta(minutes=90)
HEADLINE_WINDOW = timedelta(minutes=120)
HEADLINE_DELAY = timedelta(minutes=2)
MARKET_WINDOW = timedelta(minutes=60)
MARKET_BASE = timedelta(days=7)
MARKET_FACTOR = 3.0
MARKET_MIN_BASE = 24  # mindestens so viele vollständige Vergleichsfenster, sonst "unbekannt"
MARKET_STALE = timedelta(minutes=5)  # jüngste Kerze älter als ein Schritt plus das: Markt "unbekannt"
HEARTBEAT = timedelta(hours=1)
LOCK_WAIT = timedelta(seconds=5)  # länger belegte Sperre: Minute auslassen
KEEP_IDS = timedelta(days=2)  # Ids im Speicher; das Log liefert nur Meldungen des letzten Tages
KEYWORDS = ("hack", "hacked", "exploit", "drained", "stolen", "breach", "bankrupt", "insolven", "halt", "suspend",
            "freeze", "frozen", "outage", "delist", "lawsuit", "charged", "sec sues", "ban", "emergency", "collapse",
            "crash", "plunge", "liquidat", "depeg", "war", "missile", "attack", "default")
_KEYWORD_RES = tuple((word, re.compile(r"\b" + re.escape(word), re.IGNORECASE)) for word in KEYWORDS)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _when(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return moment.astimezone(timezone.utc) if moment.tzinfo else None


def keywords(title: str) -> list[str]:
    """Schlüsselwörter (Wortanfang, Groß/Klein egal), die im Titel vorkommen."""
    return [word for word, pattern in _KEYWORD_RES if pattern.search(title or "")]


# --- Datei ---------------------------------------------------------------------------------------------------------


def load(path: Path = DEFAULT_PATH) -> list[dict[str, Any]]:
    """Alle lesbaren Zeilen; eine kaputte Zeile wird übersprungen, eine fehlende Datei ist leer."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("schema") == SCHEMA:
            rows.append(row)
    return rows


def _append(path: Path, rows: Sequence[Mapping[str, Any]]) -> int:
    """Hängt die Zeilen an und gibt die geschriebenen Bytes zurück."""
    if not rows:
        return 0
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as handle:
        handle.write(data)
    return len(data)


# --- Stufen --------------------------------------------------------------------------------------------------------


def calendar_stage(events: Sequence[Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    hits = [e for e in events if e["time"] - CALENDAR_BEFORE <= now <= e["time"] + CALENDAR_AFTER]
    return {"hit": bool(hits), "events": [{"kind": e["kind"], "time": _iso(e["time"])} for e in hits]}


def headline_stage(seen: Mapping[str, Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    """Gefährliche Meldungen, die seit höchstens ``HEADLINE_WINDOW`` sichtbar sind (nie eine aus der Zukunft)."""
    found = []
    for row in seen.values():
        if not row.get("keywords"):
            continue
        published, first_seen = _when(row.get("time")), _when(row.get("seen_at"))
        if published is None or first_seen is None:
            continue
        visible = max(published + HEADLINE_DELAY, first_seen)
        if now - HEADLINE_WINDOW <= visible <= now:
            found.append({"id": row["id"], "visible_at": _iso(visible), "keywords": row["keywords"]})
    found.sort(key=lambda r: r["visible_at"])
    return {"hit": bool(found), "headlines": found}


def _closed_candles(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime) -> tuple[str | None, dict[datetime, dict[str, float]]]:
    """Geschlossene Kerzen (15m, sonst 30m) nach Schlusszeit, je Zeit genau eine (Duplikate füllen keine Lücke)."""
    for tf in ("15m", "30m"):
        rows: dict[datetime, dict[str, float]] = {}
        for c in series.get(tf) or []:
            close = _when(c.get("close_time"))
            try:
                high, low, volume = float(c["high"]), float(c["low"]), float(c.get("volume") or 0.0)
            except (KeyError, TypeError, ValueError):
                continue
            if close is not None and close <= now:
                rows[close.replace(second=0, microsecond=0)] = {"high": high, "low": low, "volume": volume}
        if rows:
            return tf, rows
    return None, {}


def _window(rows: Mapping[datetime, Mapping[str, float]], end: datetime, step: timedelta) -> tuple[float, float] | None:
    """Spanne und Volumen eines 60-Minuten-Fensters, nur wenn jede Kerze des Zeitrasters da ist."""
    count = round(MARKET_WINDOW / step)
    inside = [rows.get(end - step * i) for i in range(count)]
    if any(r is None for r in inside):
        return None
    return max(r["high"] for r in inside) - min(r["low"] for r in inside), sum(r["volume"] for r in inside)


def market_stage(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime) -> dict[str, Any]:
    tf, rows = _closed_candles(series, now)
    if not rows:
        return {"hit": None, "status": "no_candles"}
    step = timedelta(minutes=15 if tf == "15m" else 30)
    last = max(rows)
    if now - last > step + MARKET_STALE:
        return {"hit": None, "status": "stale", "timeframe": tf, "window_end": _iso(last)}
    current = _window(rows, last, step)
    if current is None:
        return {"hit": None, "status": "window_incomplete", "timeframe": tf}
    ranges, volumes = [], []
    end = last - MARKET_WINDOW
    while end > last - MARKET_WINDOW - MARKET_BASE:
        values = _window(rows, end, step)  # nur vollständige Basisfenster zählen
        if values:
            ranges.append(values[0])
            volumes.append(values[1])
        end -= MARKET_WINDOW
    if len(ranges) < MARKET_MIN_BASE:
        return {"hit": None, "status": "base_short", "timeframe": tf, "base_windows": len(ranges)}
    med_range, med_volume = statistics.median(ranges), statistics.median(volumes)
    range_ratio = current[0] / med_range if med_range > 0 else None
    volume_ratio = current[1] / med_volume if med_volume > 0 else None
    hit = any(r is not None and r >= MARKET_FACTOR for r in (range_ratio, volume_ratio))
    return {"hit": hit, "status": "ok", "timeframe": tf, "window_end": _iso(last), "base_windows": len(ranges),
            "range_ratio": None if range_ratio is None else round(range_ratio, 2),
            "volume_ratio": None if volume_ratio is None else round(volume_ratio, 2)}


# --- Gedächtnis: die Datei nur neu lesen, wenn jemand anderes sie geändert hat --------------------------------------

_MEMORY: dict[Path, tuple[tuple[int, int], dict[str, dict[str, Any]], dict[str, Any] | None]] = {}
_MEMORY_LOCK = threading.Lock()


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _memory(path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None, int | None]:
    """Gesehene Meldungen (nur letzte ``HEADLINE_WINDOW`` zählen, Ids für 2 Tage) und letzter Zustand."""
    key = _stat(path)
    with _MEMORY_LOCK:
        cached = _MEMORY.get(Path(path))
        if cached and key is not None and cached[0] == key:
            return dict(cached[1]), cached[2], key[0]
    rows = load(path)
    after = _stat(path)
    seen = {r["id"]: r for r in rows if r.get("kind") == "headline" and isinstance(r.get("id"), str)}
    last = next((r for r in reversed(rows) if r.get("kind") == "state"), None)
    if key != after:
        return seen, last, None  # während des Lesens geändert: nicht merken
    return seen, last, 0 if key is None else key[0]


def _remember(path: Path, seen: Mapping[str, dict[str, Any]], last: dict[str, Any] | None, now: datetime,
              before: int | None, written: int) -> None:
    """Merkt den Stand nur, wenn die Datei genau um die eigenen Bytes gewachsen ist (sonst schrieb jemand dazwischen)."""
    key = _stat(path)
    if key is None or before is None or not isinstance(written, int) or key[0] != before + written:
        with _MEMORY_LOCK:
            _MEMORY.pop(Path(path), None)  # nächster Lauf liest die Datei neu
        return
    keep = {k: v for k, v in seen.items() if (_when(v.get("seen_at")) or now) >= now - KEEP_IDS}
    with _MEMORY_LOCK:
        _MEMORY[Path(path)] = (key, keep, last)


# --- Lauf ----------------------------------------------------------------------------------------------------------


_UPDATE_LOCK = threading.Lock()


class _Busy(Exception):
    """Sperre nach ``LOCK_WAIT`` noch belegt (nur dieser Fall lässt die Minute aus)."""


@contextmanager
def _exclusive(path: Path):
    """Ein Schreiber zur Zeit: Thread-Sperre im Prozess plus Dateisperre (``<datei>.lock``) zwischen Prozessen."""
    if not _UPDATE_LOCK.acquire(timeout=LOCK_WAIT.total_seconds()):
        raise _Busy("news filter shadow busy")
    try:
        lock = Path(path).with_name(Path(path).name + ".lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        with lock.open("a") as handle:
            deadline = time.monotonic() + LOCK_WAIT.total_seconds()
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise _Busy("news filter shadow locked") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        _UPDATE_LOCK.release()


def update(path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime | None = None,
           headline_log: Path | None = None, calendar: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    """Einmal pro Minute: neue Meldungen mit ``seen_at`` notieren, Zustand bei Änderung oder stündlich anhängen.

    Lesen, Abgleichen und Anhängen laufen unter einer Sperre, damit zwei gleichzeitige Aufrufe keine Meldung doppelt
    schreiben (Codex P26, dritte Runde). Ist die Sperre nach ``LOCK_WAIT`` noch belegt, fällt diese Minute aus
    (``None``), damit die Minutenschleife der Laufzeit nie hängt.
    """
    try:
        with _exclusive(path):
            return _update(path, series, now, headline_log, calendar)
    except _Busy:
        return None


def _update(path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime | None,
            headline_log: Path | None, calendar: Sequence[Mapping[str, Any]] | None) -> dict[str, Any] | None:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    seen, last, before = _memory(path)
    new = []
    for item in outside_world.read_log(headline_log or outside_world.HEADLINE_LOG, days=1, now=now):
        if item["id"] in seen or _when(item["time"]) is None or _when(item["time"]) > now:
            continue
        row = {"schema": SCHEMA, "kind": "headline", "id": item["id"], "feed": str(item.get("feed") or "")[:40],
               "title": str(item.get("title") or "")[:200], "time": item["time"], "seen_at": _iso(now),
               "keywords": keywords(str(item.get("title") or ""))}
        seen[item["id"]] = row
        new.append(row)
    events = macro_calendar.load_calendar() if calendar is None else calendar
    s1, s2, s3 = calendar_stage(events, now), headline_stage(seen, now), market_stage(series, now)
    block = bool(s1["hit"] or (s2["hit"] and s3["hit"]))
    state = {"schema": SCHEMA, "kind": "state", "rules": RULES, "at": _iso(now), "block": block,
             "calendar": s1, "headline": s2, "market": s3}
    key = lambda r: (r["block"], r["calendar"]["hit"], r["headline"]["hit"], r["market"].get("hit"))
    changed = last is None or key(last) != key(state)
    stale = last is None or (_when(last.get("at")) or now) + HEARTBEAT <= now
    written = new + ([state] if changed or stale else [])
    size = _append(path, written)
    _remember(path, seen, state if changed or stale else last, now, before, size)
    return state if changed or stale else None


def state_at(rows: Sequence[Mapping[str, Any]], moment: datetime) -> dict[str, Any] | None:
    """Der Zustand, den der Schatten zum Zeitpunkt ``moment`` hatte (letzte Zustandszeile davor).

    Zustandszeilen gibt es nur bei Änderung oder stündlich, darum gilt eine Zeile bis zur nächsten. ``None``, wenn
    der letzte Zustand älter als eine Stunde ist (Lücke: nicht werten). Eine Füllung kurz nach der vollen Stunde,
    bevor der stündliche Zustand geschrieben ist, zählt dadurch als ``no_shadow``: lieber auslassen als alt werten.
    """
    best = None
    for row in rows:
        at = _when(row.get("at")) if row.get("kind") == "state" else None
        if at is not None and at <= moment and (best is None or at >= _when(best["at"])):
            best = row
    if best is None or moment - _when(best["at"]) > HEARTBEAT:
        return None
    return dict(best)


def evaluate(path: Path, journals: Mapping[str, Path]) -> dict[str, Any]:
    """Prüfung zum ``REVIEW_DUE``: je Buch die gefüllten, geschlossenen Papier-Trades mit dem Schatten zur Füllzeit."""
    rows = load(path)
    out: dict[str, Any] = {"rules": RULES, "review_due": REVIEW_DUE, "books": {}}
    for book, journal in journals.items():
        try:
            entries = json.loads(Path(journal).read_text()).get("entries") or []
        except (OSError, ValueError, AttributeError):
            entries = []
        counted = {"trades": 0, "no_shadow": 0, "net_r": 0.0, "blocked": 0, "blocked_losers": 0, "blocked_winners": 0,
                   "blocked_r": 0.0}
        for entry in entries:
            filled = _when(entry.get("filled_at"))
            if entry.get("status") != "CLOSED" or filled is None or not isinstance(entry.get("net_r"), (int, float)):
                continue
            state = state_at(rows, filled)
            if state is None:
                counted["no_shadow"] += 1
                continue
            counted["trades"] += 1
            counted["net_r"] += entry["net_r"]
            if state["block"]:
                counted["blocked"] += 1
                counted["blocked_r"] += entry["net_r"]
                counted["blocked_losers" if entry["net_r"] < 0 else "blocked_winners"] += 1
        counted["net_r"], counted["blocked_r"] = round(counted["net_r"], 4), round(counted["blocked_r"], 4)
        out["books"][book] = counted
    return out
