"""Real liquidations for the chart, read from the S12 collector's raw record (display only).

The S12 collector (``src/research_lab/liquidations``) writes every public liquidation message of
Binance USD-M (``forceOrder``) and Bybit linear (``allLiquidation``) unchanged as one JSON line per
record under ``<root>/raw/<venue>/<day>.jsonl`` on the Mac. This module turns the lines of the
shown window into chart items: time, price, side of the liquidated position, size in USD, venue.
It writes nothing, changes no record and never touches the study's evaluation (``gate.py``,
``snapshots.py``); the heatmap (``liquidation_data.py``) stays the model it is.

Reading is incremental: per day file the parsed events and the byte offset are cached, so a chart
request parses only the lines appended since the last request. A line still being written (no
newline yet) waits for the next request.

Issue #162 (Master-Analyse 09.11.2026): "echte Liquidationen statt Modell" as its own layer.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from src.research_lab.liquidations import events as liq_events
from src.research_lab.liquidations.store import data_root, raw_path

VENUES = (liq_events.BINANCE, liq_events.BYBIT)
VENUE_NAMES = {liq_events.BINANCE: "Binance", liq_events.BYBIT: "Bybit"}
SYMBOL = "BTCUSDT"  # the collector records BTC only (S12)
MAX_ITEMS = 300  # largest liquidations of the window carried to the browser
MIN_USD = 5_000.0  # smaller ones are counted, not drawn
SOURCE = "Binance forceOrder + Bybit allLiquidation (öffentlich, S12-Sammler, nur Anzeige)"

_FINGERPRINT = 4096  # bytes before the parsed offset that must stay the same, else the file is read from the start
_MAX_FILES = 256
# Per day file: offset, events, latest event time (ms), file identity (device, inode, hash of the last parsed bytes,
# mtime_ns), generation. Assumption (Codex PR525): the S12 collector only appends (O_APPEND, store.py); a change deep
# inside the already parsed part of a file that also grows is not seen until the file is replaced or the runtime
# restarts. Same length with a new mtime, a new inode, a cut or a changed last 4 KB are all seen.
# The generation changes whenever the entry changes, so a stored chart part can tell it is still current.
_cache: dict[Path, tuple[int, list[liq_events.LiquidationEvent], int, tuple[int, int, str, int], int]] = {}
_generation = itertools.count(1)
_lock = threading.RLock()  # parallel HTTP threads and the move context share both caches (Codex PR525)
# Finished chart parts per (root, first candle): the runtime's stack sampler (15.12.2026, "go rust") showed the public
# chart rebuilding this part on every request, ~0.12 of a core. A part is reused only when no day file changed and every
# event in the files was already before the "now" of the stored part, so a later "now" cannot add an event: the
# answer is the same as a fresh build.
_parts: dict[tuple[str, int], tuple[tuple[tuple[str, int], ...], int, int, dict[str, Any]]] = {}



def default_root() -> Path:
    return data_root()


def _parse_lines(venue: str, text: str) -> list[liq_events.LiquidationEvent]:
    parse = liq_events.PARSERS[venue]
    found: list[liq_events.LiquidationEvent] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("kind") != "message" or not isinstance(record.get("payload"), str):
            continue
        try:
            message = json.loads(record["payload"])
        except ValueError:
            continue
        if not isinstance(message, Mapping):
            continue
        try:
            found.extend(e for e in parse(message) if e.counts and e.symbol == SYMBOL)
        except liq_events.EventFormatError:
            continue
    return found


def _tail_hash(handle: Any, offset: int) -> str:
    handle.seek(max(0, offset - _FINGERPRINT))
    return hashlib.sha256(handle.read(min(offset, _FINGERPRINT))).hexdigest()


def events_of(path: Path, venue: str) -> list[liq_events.LiquidationEvent]:
    """Events of one day file; only the bytes appended since the last call are parsed.

    The file is read from the start again when it is a different file (device, inode), shorter than what was parsed,
    or when the last parsed bytes changed (rewritten in place); the collector only appends, so this is rare."""
    with _lock:
        try:
            with path.open("rb") as handle:
                st = os.fstat(handle.fileno())   # the opened file itself, not whatever the path names a moment later
                size = st.st_size
                offset, found, latest, ident, gen = _cache.get(path, (0, [], -1, (0, 0, "", 0, -1), 0))
                # same length as last seen (a partial last line included) but written again: an in-place edit
                rewritten = size == ident[4] and st.st_mtime_ns != ident[3]
                if size < offset or rewritten or ident[:2] != (st.st_dev, st.st_ino) or \
                        (offset and _tail_hash(handle, offset) != ident[2]):
                    offset, found, latest, gen = 0, [], -1, 0
                if size > offset:
                    handle.seek(offset)
                    chunk = handle.read(size - offset)
                    complete = chunk.rfind(b"\n") + 1  # a partial last line waits for the next request
                    if complete:
                        new = _parse_lines(venue, chunk[:complete].decode("utf-8", "replace"))
                        if new:   # lines without an event (heartbeat, unknown kind) keep the generation
                            found = found + new
                            latest = max([latest, *(e.time_ms for e in new)])
                            gen = 0
                        offset += complete
                if gen == 0:
                    if len(_cache) >= _MAX_FILES and path not in _cache:
                        _cache.clear()
                    gen = next(_generation)
                    ident = (st.st_dev, st.st_ino, _tail_hash(handle, offset), st.st_mtime_ns, size)
                elif offset != _cache[path][0]:   # parsed further without a new event: same events, new position
                    ident = (st.st_dev, st.st_ino, _tail_hash(handle, offset), st.st_mtime_ns, size)
                elif ident[3:] != (st.st_mtime_ns, size):   # only a partial line grew: remember what was seen, same events
                    ident = (*ident[:3], st.st_mtime_ns, size)
                _cache[path] = (offset, found, latest, ident, gen)
                return found
        except OSError:
            _cache.pop(path, None)
            return []


def _files_state(root: Path, start: datetime, end: datetime) -> tuple[tuple[tuple[str, int], ...], int]:
    """Read every day file of the window up to date; (path, generation) per file and the latest event time."""
    state, latest = [], -1
    for venue in VENUES:
        for day in _days(start, end):
            path = raw_path(root, venue, day)
            events_of(path, venue)
            entry = _cache.get(path)
            if entry is not None:
                state.append((str(path), entry[4]))
                latest = max(latest, entry[2])
    return tuple(state), latest


def _days(start: datetime, end: datetime) -> list[date]:
    first, last = start.date() - timedelta(days=1), end.date()  # the day file is named by receive time (UTC)
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def window_events(root: Path, start: datetime, end: datetime) -> dict[str, list[liq_events.LiquidationEvent]]:
    """Events per venue with ``start <= time < end``, duplicates removed."""
    start_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    result = {}
    with _lock:
        for venue in VENUES:
            found = []
            for day in _days(start, end):
                path = raw_path(root, venue, day)
                found.extend(e for e in events_of(path, venue) if start_ms <= e.time_ms < end_ms)
            result[venue] = liq_events.dedupe(found)
    return result


def chart_items(root: Path | None, symbol: str, first_time: int, now: datetime | None = None) -> dict[str, Any]:
    """Chart part ``liquidations``: the largest real liquidations between the first candle and now.

    ``items``: ``time`` (epoch seconds, ms precision), ``price``, ``side`` ("long" = long position
    liquidated, a forced sell), ``usd``, ``quantity``, ``venue``. ``counts`` has every event per venue
    in the window, ``usd`` per venue the summed size. ``note`` says what is missing.
    """
    empty = {"items": [], "counts": {}, "usd": {}, "min_usd": None, "max_usd": None, "source": SOURCE, "note": None}
    if symbol != SYMBOL:
        return empty
    root = root or default_root()
    now = now or datetime.now(timezone.utc)
    if not any((root / "raw" / venue).is_dir() for venue in VENUES):
        return {**empty, "note": "Liquidationen: kein Mitschnitt des S12-Sammlers gefunden, Ebene leer."}
    start = datetime.fromtimestamp(first_time, tz=timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    with _lock:   # one consistent view: file state, stored part and build under the same lock
        return _part(root, first_time, start, now, now_ms)


def _part(root: Path, first_time: int, start: datetime, now: datetime, now_ms: int) -> dict[str, Any]:
    files, latest = _files_state(root, start, now)
    files += tuple((f"dir:{v}", int((root / "raw" / v).is_dir())) for v in VENUES)  # the "fehlt" note
    key = (str(root), int(first_time))
    stored = _parts.get(key)
    if stored is not None and stored[0] == files and stored[2] < stored[1] <= now_ms:
        return _copy(stored[3])
    part = _build(root, start, now)
    if len(_parts) > 64:
        _parts.clear()
    _parts[key] = (files, now_ms, latest, part)
    return _copy(part)


def _copy(part: dict[str, Any]) -> dict[str, Any]:
    """A fresh outer dict, lists and item dicts per caller, so nobody changes the stored part."""
    return {**part, "items": [dict(i) for i in part["items"]], "counts": dict(part["counts"]), "usd": dict(part["usd"])}


def _build(root: Path, start: datetime, now: datetime) -> dict[str, Any]:
    per_venue = window_events(root, start, now)
    missing = [VENUE_NAMES[v] for v in VENUES if not (root / "raw" / v).is_dir()]
    rows = []
    for venue, found in per_venue.items():
        for event in found:
            usd = float(event.notional)
            rows.append((usd, event.time_ms / 1000.0, float(event.price), event.side, float(event.quantity), venue))
    rows.sort(reverse=True)
    drawn = [r for r in rows if r[0] >= MIN_USD][:MAX_ITEMS]
    drawn.sort(key=lambda r: r[1])
    items = [{"time": round(t, 3), "price": price, "side": side, "usd": round(usd, 0), "quantity": quantity, "venue": venue}
             for usd, t, price, side, quantity, venue in drawn]
    note = None
    if missing:
        note = f"Liquidationen: nur {', '.join(VENUE_NAMES[v] for v in VENUES if VENUE_NAMES[v] not in missing)} im Mitschnitt, {', '.join(missing)} fehlt."
    elif not rows:
        note = "Liquidationen: keine Ereignisse im gezeigten Fenster."
    return {"items": items, "counts": {v: len(found) for v, found in per_venue.items()},
            "usd": {v: round(sum(float(e.notional) for e in found), 0) for v, found in per_venue.items()},
            "min_usd": items[0]["usd"] if items else None, "max_usd": max((i["usd"] for i in items), default=None),
            "source": SOURCE, "note": note}
