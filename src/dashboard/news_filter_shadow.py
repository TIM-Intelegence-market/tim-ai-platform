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

import json
import re
import statistics
from collections.abc import Mapping, Sequence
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
MARKET_MIN_BASE = 24  # mindestens so viele Vergleichsfenster, sonst "unbekannt"
HEARTBEAT = timedelta(hours=1)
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


def _append(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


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


def _closed_candles(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime) -> tuple[str | None, list[dict[str, Any]]]:
    for tf in ("15m", "30m"):
        rows = []
        for c in series.get(tf) or []:
            close = _when(c.get("close_time"))
            try:
                high, low, volume = float(c["high"]), float(c["low"]), float(c.get("volume") or 0.0)
            except (KeyError, TypeError, ValueError):
                continue
            if close is not None and close <= now:
                rows.append({"close": close, "high": high, "low": low, "volume": volume})
        if rows:
            rows.sort(key=lambda r: r["close"])
            return tf, rows
    return None, []


def _window(rows: Sequence[Mapping[str, Any]], end: datetime) -> tuple[float, float] | None:
    inside = [r for r in rows if end - MARKET_WINDOW < r["close"] <= end]
    if not inside:
        return None
    return max(r["high"] for r in inside) - min(r["low"] for r in inside), sum(r["volume"] for r in inside)


def market_stage(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime) -> dict[str, Any]:
    tf, rows = _closed_candles(series, now)
    if not rows:
        return {"hit": None, "status": "no_candles"}
    step = timedelta(minutes=15 if tf == "15m" else 30)
    last = rows[-1]["close"]
    current = _window(rows, last)
    expected = round(MARKET_WINDOW / step)
    if current is None or len([r for r in rows if last - MARKET_WINDOW < r["close"] <= last]) < expected:
        return {"hit": None, "status": "window_incomplete", "timeframe": tf}
    ranges, volumes = [], []
    end = last - MARKET_WINDOW
    while end > last - MARKET_WINDOW - MARKET_BASE:
        values = _window(rows, end)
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


# --- Lauf ----------------------------------------------------------------------------------------------------------


def update(path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime | None = None,
           headline_log: Path | None = None, calendar: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any] | None:
    """Einmal pro Minute: neue Meldungen mit ``seen_at`` notieren, Zustand bei Änderung oder stündlich anhängen."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    rows = load(path)
    seen = {r["id"]: r for r in rows if r.get("kind") == "headline" and isinstance(r.get("id"), str)}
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
    last = next((r for r in reversed(rows) if r.get("kind") == "state"), None)
    key = lambda r: (r["block"], r["calendar"]["hit"], r["headline"]["hit"], r["market"].get("hit"))  # noqa: E731
    changed = last is None or key(last) != key(state)
    stale = last is None or (_when(last.get("at")) or now) + HEARTBEAT <= now
    _append(path, new + ([state] if changed or stale else []))
    return state if changed or stale else None


def state_at(rows: Sequence[Mapping[str, Any]], moment: datetime, max_age: timedelta = timedelta(minutes=5)) -> dict[str, Any] | None:
    """Der Zustand, den der Schatten zum Zeitpunkt ``moment`` hatte (letzte Zustandszeile davor).

    Zustandszeilen gibt es nur bei Änderung oder stündlich, darum gilt eine Zeile bis zur nächsten. ``None``, wenn
    der Schatten davor länger als eine Stunde plus ``max_age`` nichts schrieb (Lücke: nicht werten).
    """
    best = None
    for row in rows:
        at = _when(row.get("at")) if row.get("kind") == "state" else None
        if at is not None and at <= moment and (best is None or at >= _when(best["at"])):
            best = row
    if best is None or moment - _when(best["at"]) > HEARTBEAT + max_age:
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
