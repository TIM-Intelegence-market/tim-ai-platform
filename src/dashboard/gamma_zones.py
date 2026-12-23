"""Gamma levels with an order-book wall nearby: display and shadow log, no signal, no order.

Uzi 21.11.2026: "die besonderen Gamma-Preiszonen einzeichnen mithilfe des Orderbuches". The options levels of
:mod:`src.dashboard.gamma_data` (Deribit) alone were hardly reliable as price levels (review of 17.11.2026). The
order book shows where large resting orders really stand right now. A gamma level is drawn as a zone when a
standing wall of our own Binance perpetual recording (:mod:`src.research_lab.orderbook.walls`, at least
30 minutes old) lies within ``TOLERANCE_PCT`` of it. That says a wall stands near the level, not that a gamma
effect is confirmed.

Both sources must be fresh and plausible before any zone is shown (1.2, 24.11.2026): the order book (``walls_as_of``)
and the gamma snapshot (``gamma_as_of``). Every view carries both times, so the UI and the API can show them.

Three parts:

* ``refresh`` follows the recorder's archive and stores walls and zones in ``state.gamma_zones``.
* ``chart_drawings`` draws each zone as a band (group "gamma_ob").
* ``record_history`` / ``history_drawings`` keep every zone that was shown (one line per change, at least every
  ``HISTORY_HEARTBEAT``) and draw the earlier ones as finished bands where and when they stood (Uzi 11.12.2026:
  expired zones must stay visible afterwards). Starts with the day it was switched on; older zones are not known.
* ``track`` / ``update`` keep a shadow log of every visit to a zone: gehalten (price left on the side
  it came from) or gebrochen (price went through), and whether the wall was pulled during the visit.

The rule is frozen (``RULESET``) before any outcome was seen. Order-flow rules cannot be backtested here (no
order book history), so the shadow log is the only test: a verdict is due from ``VERDICT_FROM`` closed visits.
Only BTC (the only recorded book). Options from Deribit, book from Binance: two venues, said in the legend.
"""
from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.dashboard import gamma_data
from src.research_lab.orderbook import walls as wall_rules

# 1.1 (22.11.2026): every standing wall counts, not only the 5 largest per side.
# 1.2 (24.11.2026): zones only when the gamma snapshot is fresh too (no old, missing or future ``as_of``) and the book
# time is not in the future. Point in time: a source time after now (even by a second) is not yet available, so no
# zone; a skew beyond ``FUTURE_SKEW`` is flagged apart as a probable clock error (diagnosis only, not a gate).
# Rollback-safe: 1.2 writes its own file (``log_path``), the 1.1 log stays byte for byte as it was, so a revert to 1.1
# sees only 1.1 visits and a return to 1.2 continues its own file. Visits beyond ``MAX_VISITS`` go to an archive
# file next to it (append only), never lost.
# 1.3 (23.12.2026, Gamma V2): a zone takes only a wall on the level's own side of the mid (asks above, bids below);
# "wall pulled" is read from the standing walls, not from the zone list (a zone also ends when the gamma level moves);
# walls rule 1.2 ends every standing time at an unobserved stretch. Open visits of 1.2 end as censored.
# 1.4 (23.12.2026): levels are moved from the Deribit index to the perpetual's scale before they are compared with
# the walls (``confirm``). "wall pulled" only says the wall is no longer standing: pulled or filled, the log cannot
# tell which.
RULESET = "gamma-orderbuch/1.4"
SCHEMA = "tim_gamma_zone_watch/1"
LEVEL_KEYS = ("flip", "call_wall", "put_wall", "oi_call", "oi_put")  # expected move and max pain are no gamma levels
TOLERANCE_PCT = 0.003   # wall within 0.3 % of the gamma level
PAD_PCT = 0.001         # a visit ends when the price is 0.1 % outside the zone
STALE_AFTER = timedelta(minutes=10)  # walls older than this are not drawn (recorder or reader stands still)
GAMMA_STALE_AFTER = gamma_data.STALE_AFTER  # gamma snapshot older than this: no zones (same limit as the gamma lines)
FUTURE_SKEW = timedelta(seconds=60)  # diagnosis: a source time more than this ahead of now is a clock error
# Statuses with a fresh book: the price is known, so the runtime may advance the shadow log (open visits close by
# price). Only "OK" ever opens a visit (``track``).
WATCH_STATUSES = ("OK", "NO_GAMMA", "STALE_GAMMA", "FUTURE_GAMMA", "UNKNOWN_GAMMA_TIME")
VERDICT_FROM = 30       # closed visits (gehalten + gebrochen, censored ones not) before the first verdict
CENSORED = "zensiert"   # visit interrupted by a gap or a version switch: no outcome observed
MAX_VISITS = 500
DEFAULT_PATH = Path("data/journal/tim_gamma_zone_watch.json")
ROOT_ENV = "TIM_ORDERBOOK_ROOT"
DEFAULT_ROOT = Path("~/Documents/TIM/orderbook/binance")
COLOR = "#ffd24a"
SIDE_DE = {"bid": "Kaufmauer", "ask": "Verkaufsmauer"}

LOCAL = ZoneInfo("Europe/Berlin")

_TAILS: dict[tuple[str, str], wall_rules.Tail] = {}
HISTORY_PATH = Path("data/journal/tim_gamma_zone_history.jsonl")
HISTORY_HEARTBEAT = timedelta(minutes=15)  # a line at least this often, so a gap in the log means the runtime was off
MAX_HISTORY = 60
_HISTORY_LAST: dict[tuple[str, str], tuple[Any, datetime]] = {}
_HISTORY_CACHE: dict[str, dict[str, Any]] = {}


def archive_root() -> Path:
    return Path(os.environ.get(ROOT_ENV) or DEFAULT_ROOT).expanduser()


def confirm(levels: Sequence[Mapping[str, Any]], walls: Sequence[Mapping[str, Any]],
            mid: float | None = None, perp_ratio: float = 1.0) -> list[dict[str, Any]]:
    """Gamma levels with a standing wall close by. One zone per level, with the largest wall in tolerance on the
    level's own side of ``mid`` (sell orders at a level above the price, buy orders at one below).

    A gamma level is a price of the Deribit index, walls and ``mid`` are prices of the Binance perpetual. With
    ``perp_ratio`` (perpetual / index when the snapshot was taken) the level is moved to the perpetual's scale for
    the comparison (1.4); the zone keeps the level's own price."""
    zones = []
    for level in levels:
        if level.get("key") not in LEVEL_KEYS:
            continue
        price = float(level["price"])
        on_perp = price * perp_ratio
        tolerance = on_perp * TOLERANCE_PCT
        near = [w for w in walls if w["low"] - tolerance <= on_perp <= w["high"] + tolerance
                and (mid is None or w["side"] == ("ask" if on_perp >= mid else "bid"))]
        if not near:
            continue
        wall = max(near, key=lambda w: w["qty"])
        # the band lies on the chart's own scale (the perpetual), from the moved level to the wall
        zones.append({"key": level["key"], "name": level["name"], "level": price, "level_on_perp": on_perp, "side": wall["side"],
                      "low": min(on_perp, wall["low"]), "high": max(on_perp, wall["high"]),
                      "wall_low": wall["low"], "wall_high": wall["high"], "wall_qty": wall["qty"],
                      "wall_usd": wall["notional_usd"], "wall_ratio": wall["ratio"], "wall_since_ms": wall["since_ms"]})
    merged: list[dict[str, Any]] = []
    for zone in sorted(zones, key=lambda z: (z["low"], z["level"])):   # two levels on the same wall are one zone
        last = merged[-1] if merged else None
        if last and zone["low"] <= last["high"] and zone["wall_low"] == last["wall_low"] and zone["side"] == last["side"]:
            last["high"] = max(last["high"], zone["high"])
            last["name"] = f"{last['name']} + {zone['name']}"
            last["key"] = f"{last['key']}+{zone['key']}"
        else:
            merged.append(dict(zone))
    return merged


def _parse_time(value: Any) -> datetime | None:
    """ISO time with a zone, else None (a naive or unparsable time cannot be compared with now)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def gamma_check(gamma: Mapping[str, Any] | None, now: datetime) -> tuple[str, str | None, dict[str, Any]]:
    """Status of the gamma snapshot for the zones: OK, NO_GAMMA, STALE_GAMMA, FUTURE_GAMMA or UNKNOWN_GAMMA_TIME.

    Two times (Mission 07): ``as_of`` is when TIM received the snapshot (availability, must be <= now) and
    ``source_as_of`` the oldest source time of the rows (freshness). Freshness is never inferred from the receipt:
    without a source time the status is UNKNOWN_GAMMA_TIME and no zone is shown."""
    times: dict[str, Any] = {"gamma_as_of": None, "gamma_age_seconds": None, "gamma_source_as_of": None,
                             "gamma_clock_skew_suspect": False}
    if not gamma or not gamma.get("levels"):
        return "NO_GAMMA", "kein Gamma-Stand", times
    moment = _parse_time(gamma.get("as_of"))
    if moment is None:
        return "NO_GAMMA", "Gamma-Stand ohne gültige Zeit, Zonen ausgeblendet", times
    source = _parse_time(gamma.get("source_as_of"))
    newest = _parse_time(gamma.get("source_as_of_newest")) if "source_as_of_newest" in gamma else source  # gamma_data.source_span
    age = now - (source or moment)
    times = {"gamma_as_of": moment.isoformat(), "gamma_age_seconds": int(age.total_seconds()) if source else None,
             "gamma_source_as_of": source.isoformat() if source else None,
             "gamma_clock_skew_suspect": now - moment < -FUTURE_SKEW or age < -FUTURE_SKEW}
    if source is not None and (newest is None or newest < source):
        return "UNKNOWN_GAMMA_TIME", "Gamma-Quellzeit widersprüchlich, Zonen ausgeblendet", times
    if now - moment < timedelta(0) or (source is not None and (source > moment or newest > moment)) or age < timedelta(0):
        return "FUTURE_GAMMA", "Gamma-Stand liegt in der Zukunft, Zonen ausgeblendet", times
    if source is None:
        return "UNKNOWN_GAMMA_TIME", "Gamma-Quellzeit unbekannt (nur Empfangszeit), Zonen ausgeblendet", times
    if age > GAMMA_STALE_AFTER:
        return "STALE_GAMMA", "Gamma-Stand ist alt, Zonen ausgeblendet", times
    return "OK", None, times


# One note per cause (Gamma V2, G-1): different technical failures never share a message. public_en.py translates each.
BOOK_NOTES = {
    "MISSING": "der Orderbuch-Leser hat noch nichts gemeldet",
    "NO_ARCHIVE_FOLDER": "Ordner der Orderbuch-Aufzeichnung nicht gefunden",
    "ARCHIVE_UNREADABLE": "Orderbuch-Aufzeichnung ist nicht lesbar (Rechte oder Dateifehler)",
    "ARCHIVE_EMPTY": "Ordner der Orderbuch-Aufzeichnung enthält keine Datei",
    "CATCHING_UP": "Orderbuch-Archiv wird noch eingelesen",
    "ARCHIVE_DAMAGED": "Orderbuch-Aufzeichnung ist beschädigt und lässt sich nicht entpacken",
    "NO_BOOK_EVENT": "Orderbuch-Archiv gelesen, aber ohne verwertbare Buchänderung",
    "FUTURE_BOOK": "Orderbuch-Zeit liegt in der Zukunft",
    "STALE": "Orderbuch-Stand ist alt, die Aufzeichnung liefert nichts Neues",
    "UNSYNCED": "Orderbuch ohne Anschluss (Lücke in der Aufzeichnung, warte auf neuen Gesamtstand)",
}
READER_STOPPED_NOTE = "Zonen-Stand ist veraltet, der Zonen-Leser läuft nicht"


def archive_status(root: Path, symbol: str, _retry: bool = True) -> str | None:
    """Why the recording of ``symbol`` cannot be read at all, or None when there is something to read."""
    folder = Path(root) / symbol
    try:
        if not folder.is_dir():
            folder.stat()  # raises PermissionError when a parent may not be entered
            return "NO_ARCHIVE_FOLDER"
        list(folder.iterdir())  # glob() would silently give nothing for a folder we may not list
        files = wall_rules.segments(root, symbol)
        if not files:
            return "ARCHIVE_EMPTY"
        with files[-1].open("rb"):
            pass
    except FileNotFoundError:
        # a segment rotated away between listing and opening: judge the folder as it is now
        if _retry:
            return archive_status(root, symbol, False)
        try:
            return None if folder.is_dir() else "NO_ARCHIVE_FOLDER"
        except OSError:
            return "ARCHIVE_UNREADABLE"
    except OSError:
        return "ARCHIVE_UNREADABLE"
    return None


def build(gamma: Mapping[str, Any] | None, walls_view: Mapping[str, Any] | None, now: datetime | None = None) -> dict[str, Any]:
    """View for state, API and chart from a gamma snapshot and the walls view of :class:`walls.Tail`.

    Only status OK carries zones. Every view carries ``gamma_as_of``, ``gamma_age_seconds`` and ``walls_as_of``
    (None when unknown). Book checks come first (without a fresh book nothing is known), then the gamma checks.
    """
    now = now or datetime.now(timezone.utc)
    gamma_status, gamma_note, gamma_times = gamma_check(gamma, now)
    out: dict[str, Any] = {"ruleset": RULESET, "walls_ruleset": wall_rules.RULESET, "as_of": now.isoformat(),
                           "status": "OK", "note": None, "walls": [], "zones": [], "mid": None,
                           "walls_as_of": None, "walls_clock_skew_suspect": False, **gamma_times}
    def blocked(status: str) -> dict[str, Any]:
        return {**out, "status": status, "note": BOOK_NOTES[status]}

    if not walls_view:
        return blocked("MISSING")
    if walls_view.get("archive_status"):
        return blocked(walls_view["archive_status"])
    if walls_view.get("last_event_ms") is None:
        # The reader works through the day file in small steps; before the first applied row there is no time yet.
        return blocked("NO_BOOK_EVENT" if walls_view.get("caught_up") else "CATCHING_UP")
    out["mid"] = walls_view.get("mid")
    mid_ms = walls_view.get("mid_ms")
    out["mid_as_of"] = datetime.fromtimestamp(mid_ms / 1000, timezone.utc).isoformat() if isinstance(mid_ms, (int, float)) else None
    walls_at = datetime.fromtimestamp(walls_view["last_event_ms"] / 1000, timezone.utc)
    out["walls_as_of"] = walls_at.isoformat()
    out["walls_clock_skew_suspect"] = walls_at - now > FUTURE_SKEW
    if walls_at > now:
        return blocked("FUTURE_BOOK")
    if not walls_view.get("caught_up"):
        return blocked("CATCHING_UP")
    if now - walls_at > STALE_AFTER:
        return blocked("STALE")
    if not walls_view.get("synced"):
        return blocked("UNSYNCED")
    out["walls"] = [dict(w) for w in walls_view.get("walls") or []]   # the largest per side, for the display
    standing = walls_view.get("walls_all")
    out["wall_keys"] = [[w["side"], w["low"]] for w in (standing if standing is not None else out["walls"])]
    if gamma_status != "OK":
        return {**out, "status": gamma_status, "note": gamma_note}
    # Offline check 22.11.2026 (5 h real book): with only the 5 largest walls per side a smaller wall right at the
    # put wall dropped out, zones were missing in 130 of 319 minutes and flickered. Zones look at every standing wall.
    every = walls_view.get("walls_all")
    basis = gamma.get("perp_basis") or {}
    known = basis.get("status") == "OK" and isinstance(basis.get("perp"), (int, float)) and isinstance(basis.get("index"), (int, float)) and basis["index"] > 0
    out["perp_basis_pct"] = basis.get("basis_pct") if known else None  # None: levels compared on the index scale
    out["perp_basis_known"] = bool(known)
    out["zones"] = confirm(gamma["levels"], [dict(w) for w in (every if every is not None else out["walls"])], out["mid"],
                           basis["perp"] / basis["index"] if known else 1.0)
    return out


def refresh(state: Any, symbol: str, root: Path | None = None, now: datetime | None = None) -> dict[str, Any] | None:
    """Advance the archive reader and store the view in ``state.gamma_zones``; None for symbols without a book."""
    if symbol not in wall_rules.BUCKET_USD:
        return None
    root = Path(root) if root is not None else archive_root()
    key = (str(root), symbol)
    unreadable = archive_status(root, symbol)
    walls_view: Mapping[str, Any] = {"archive_status": unreadable}
    if unreadable is None:
        tail = _TAILS.get(key)
        if tail is None:
            moment = now or datetime.now(timezone.utc)
            tail = _TAILS[key] = wall_rules.Tail(root, symbol, int(moment.timestamp() * 1000) - wall_rules.LOOKBACK_SECONDS * 1000)
        try:
            tail.advance()
            walls_view = tail.view()
        except OSError:
            walls_view = {"archive_status": "ARCHIVE_UNREADABLE"}
    with state.lock:
        gamma = state.gamma.get(symbol)
    view = build(gamma, walls_view, now)
    with state.lock:
        state.gamma_zones = {**getattr(state, "gamma_zones", {}), symbol: view}
    history = getattr(state, "gamma_zone_history_path", None)
    if history is not None:
        try:
            record_history(Path(history), symbol, view, now)
        except OSError:
            pass  # the history is for the chart only; a full disk must not stop the zones
    return view


# --- zone history for the chart -----------------------------------------------------------------------------------

def _zone_id(zone: Mapping[str, Any]) -> tuple[Any, ...]:
    return (zone.get("key"), zone.get("side"), zone.get("low"), zone.get("high"))


def record_history(path: Path, symbol: str, view: Mapping[str, Any], now: datetime | None = None) -> bool:
    """Append the shown zones when they changed (or the view turned valid/invalid), else every ``HISTORY_HEARTBEAT``.

    Only ``ok`` views know the zones; any other status is written as ``ok: false`` (zones unknown, not gone)."""
    now = now or datetime.now(timezone.utc)
    ok = view.get("status") == "OK"
    zones = [{k: z.get(k) for k in ("key", "name", "level", "level_on_perp", "low", "high", "side", "wall_qty")} for z in view.get("zones") or []] if ok else []
    signature = (ok, sorted(_zone_id(z) for z in zones))
    key = (str(path), symbol)
    last = _HISTORY_LAST.get(key)
    if last is not None and last[0] == signature and now - last[1] < HISTORY_HEARTBEAT:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"symbol": symbol, "as_of": now.isoformat(), "ok": ok, "zones": zones,
                                 "ruleset": RULESET}, sort_keys=True) + "\n")
    _HISTORY_LAST[key] = (signature, now)
    return True


def _read_history(path: Path) -> dict[str, list[dict[str, Any]]]:
    """The zone history per symbol, parsed once and then only the appended bytes (like gamma_data._read_log)."""
    try:
        size = path.stat().st_size
    except OSError:
        return {}
    cache = _HISTORY_CACHE.get(str(path))
    if cache is None or size < cache["offset"]:
        cache = _HISTORY_CACHE[str(path)] = {"offset": 0, "records": {}}
    if size > cache["offset"]:
        try:
            with path.open("rb") as handle:
                handle.seek(cache["offset"])
                data = handle.read(size - cache["offset"])
        except OSError:
            return cache["records"]
        end = data.rfind(b"\n") + 1
        for raw in data[:end].splitlines():
            try:
                record = json.loads(raw.decode("utf-8"))
                if isinstance(record, dict):
                    record["_t"] = datetime.fromisoformat(str(record["as_of"])).timestamp()
                    cache["records"].setdefault(str(record.get("symbol")), []).append(record)
            except (ValueError, KeyError, TypeError):
                continue
        cache["offset"] += end
    return cache["records"]


def history_drawings(path: Path | None, symbol: str, window_start: float, now: datetime | None = None) -> list[dict[str, Any]]:
    """Earlier zones as finished bands (group "gamma_ob" with ``band`` and ``end``), oldest first.

    A zone runs from the first line that shows it to the first line without it (or with an invalid view). After a
    gap longer than ``HISTORY_HEARTBEAT`` + ``STALE_AFTER`` (runtime off) it ends at the last line before the gap.
    Zones still shown at the newest line are left to ``chart_drawings`` while that line is recent."""
    if path is None:
        return []
    finished = _runs(Path(path), symbol, now or datetime.now(timezone.utc))[0]
    out = []
    for run in finished:
        if run["end"] <= window_start or run["end"] <= run["start"]:
            continue
        zone = run["zone"]
        until = datetime.fromtimestamp(run["end"], timezone.utc)
        out.append({"group": "gamma_ob", "tf": "Opt", "name": f"Zone {zone['name']}", "label": f"Gamma-Zone {zone['name']}",
                    # on the perpetual's scale like its band; history lines from before that field keep the index level
                    "price": float(zone.get("level_on_perp") or zone["level"]), "index_level": float(zone["level"]),
                    "band": [float(zone["low"]), float(zone["high"])], "past": True,
                    "start": datetime.fromtimestamp(run["start"], timezone.utc).isoformat(), "end": until.isoformat(),
                    "note": f"Früherer Stand bis {until.astimezone(LOCAL).strftime('%d.%m. %H:%M')} Uhr "
                            f"({SIDE_DE.get(zone.get('side'), 'Mauer')} im Orderbuch, TIMs Aufzeichnung)",
                    "color": COLOR, "style": "dashed"})
    out.sort(key=lambda item: item["end"])
    return out[-MAX_HISTORY:]


def _runs(path: Path, symbol: str, now: datetime) -> tuple[list[dict[str, Any]], dict[tuple[Any, ...], dict[str, Any]]]:
    """(finished runs, runs still shown) of the zone history."""
    records = sorted((r for r in _read_history(Path(path)).get(symbol) or [] if r["_t"] <= now.timestamp()), key=lambda r: r["_t"])  # nothing from after ``now``
    if not records:
        return [], {}
    gap = (HISTORY_HEARTBEAT + STALE_AFTER).total_seconds()
    finished: list[dict[str, Any]] = []
    active: dict[tuple[Any, ...], dict[str, Any]] = {}
    previous = None
    for record in records:
        moment = record["_t"]
        if previous is not None and moment - previous > gap:
            finished += [{**run, "end": previous} for run in active.values()]
            active = {}
        shown = {_zone_id(z): z for z in record.get("zones") or []} if record.get("ok") else {}
        for ident in [i for i in active if i not in shown]:
            finished.append({**active.pop(ident), "end": moment})
        for ident, zone in shown.items():
            active.setdefault(ident, {"zone": zone, "start": moment})
        previous = moment
    if now.timestamp() - previous > gap:
        finished += [{**run, "end": previous} for run in active.values()]
        active = {}
    return finished, active


def _de(value: float, digits: int = 0) -> str:
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _usd(value: float) -> str:
    return f"{value / 1e6:.1f} Mio $".replace(".", ",")


def chart_drawings(view: Mapping[str, Any] | None, watch: Mapping[str, Any] | None = None,
                   now: datetime | None = None, history: Path | None = None, symbol: str = "BTCUSDT") -> tuple[list[dict[str, Any]], list[str]]:
    """Chart drawings (group "gamma_ob": a line at the level with ``band`` [low, high]) and notes.

    With ``history`` a zone starts when TIM first showed it: the wall can be older than the gamma level."""
    if not view:
        return [], []
    now = now or datetime.now(timezone.utc)
    age = now - datetime.fromisoformat(str(view["as_of"]))
    if age < timedelta(0):  # a view from after ``now`` could not be known yet
        return [], []
    if age > STALE_AFTER:
        return [], [f"Gamma-Zonen: {READER_STOPPED_NOTE}."]
    if view.get("status") == "OK":  # the book itself can have grown old since the view was built from it
        try:
            if not timedelta(0) <= now - datetime.fromisoformat(str(view["walls_as_of"])) <= STALE_AFTER:
                return [], [f"Gamma-Zonen: {BOOK_NOTES['STALE']}."]
        except (KeyError, TypeError, ValueError):
            return [], []
    if view.get("status") == "OK":
        # P21-2-01: a gamma snapshot that expires between build and draw draws nothing; the age counts from the
        # source time (1.2), not from the receipt. Views that are not OK carry no zones, only their note.
        try:
            gamma_at = view.get("gamma_source_as_of") or view["gamma_as_of"]
            if now - datetime.fromisoformat(str(gamma_at)) > GAMMA_STALE_AFTER:
                return [], []
        except (KeyError, TypeError, ValueError, OverflowError):
            return [], []
    drawings = []
    shown = _runs(Path(history), symbol, now)[1] if history else {}
    for zone in view.get("zones") or []:
        since = datetime.fromtimestamp(zone["wall_since_ms"] / 1000, timezone.utc)
        known = since + timedelta(seconds=wall_rules.STAND_SECONDS)  # nobody could know the zone before the wall had stood this long
        if history:
            run = shown.get(_zone_id(zone))  # not in the history yet: first shown with this view
            known = max(known, datetime.fromtimestamp(run["start"], timezone.utc) if run else datetime.fromisoformat(str(view["as_of"])))
        on_perp = float(zone.get("level_on_perp", zone["level"]))  # the line lies inside its band, on the chart's scale
        note = (f"Gamma-Level {zone['name']} bei {_de(zone['level'])} mit {SIDE_DE[zone['side']]} im Orderbuch: "
                f"{_de(zone['wall_qty'])} BTC ({_usd(zone['wall_usd'])}), {_de(zone['wall_ratio'], 1)}-fach über üblich, "
                f"steht seit {since.astimezone(LOCAL).strftime('%d.%m. %H:%M')} Uhr. Aufträge können jederzeit zurückgezogen werden.")
        drawings.append({"group": "gamma_ob", "tf": "Opt", "name": f"Zone {zone['name']}", "label": f"Gamma-Zone {zone['name']}",
                         "price": on_perp, "index_level": float(zone["level"]), "band": [float(zone["low"]), float(zone["high"])],
                         "start": known.isoformat(), "note": note, "color": COLOR, "style": "solid"})
    notes = []
    counts = summary(watch) if watch else None
    if view.get("status") == "OK":
        text = f"Gamma-Level mit Orderbuch-Mauer: {len(drawings)}"
        if counts and counts["closed"]:
            text += (f", Berührungen {counts['closed']} ({counts['held']} gehalten, {counts['broken']} gebrochen), Urteil ab {VERDICT_FROM}"
                     "; Zählung ohne Vergleichsgruppe, kein Beleg für Halt")
            if counts.get("censored"):
                text += f", {counts['censored']} wegen Beobachtungslücke ohne Ergebnis"
        notes.append(text + ".")
        if drawings and view.get("perp_basis_known") is False:
            # the book is the perpetual's, the levels are index prices: without their distance "at the level" is uncertain
            notes.append("Gamma-Zonen ohne bekannten Abstand zwischen Perp und Deribit-Index verglichen: Zuordnung unsicher.")
            for item in drawings:
                item["perp_basis_known"] = False
    elif view.get("note"):
        notes.append(f"Gamma-Zonen: {view['note']}.")
    return drawings, notes


# --- shadow log ---------------------------------------------------------------------------------------------------

def log_path(path: Path = DEFAULT_PATH) -> Path:
    """The file of the current ruleset next to ``path`` (``path`` itself holds the 1.1 log and is never written)."""
    path = Path(path)
    return path.with_name(f"{path.stem}.{RULESET.replace('/', '-')}{path.suffix}")


def archive_path(path: Path = DEFAULT_PATH) -> Path:
    target = log_path(path)
    return target.with_name(target.stem + ".archive.jsonl")


def load(path: Path = DEFAULT_PATH) -> dict[str, Any] | None:
    """The shadow log of the current ruleset (see :func:`log_path`)."""
    target = log_path(path)
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _save(state: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)


def summary(state: Mapping[str, Any] | None) -> dict[str, int]:
    """Counts of the current ``RULESET`` only. Visits of an earlier ruleset (1.1 visits carry no ``ruleset``) are
    never counted in; should a log hold some, they show in ``earlier_open`` / ``earlier_closed``."""
    every = (state or {}).get("visits") or []
    every_open = (state or {}).get("open") or []
    visits = [v for v in every if v.get("ruleset") == RULESET]
    opened = [v for v in every_open if v.get("ruleset") == RULESET]
    censored = [v for v in visits if v.get("outcome") == CENSORED]
    observed = [v for v in visits if v.get("outcome") != CENSORED]
    return {"open": len(opened), "closed": len(observed), "censored": len(censored),
            "held": sum(1 for v in visits if v["outcome"] == "gehalten"),
            "broken": sum(1 for v in visits if v["outcome"] == "gebrochen"),
            "pulled": sum(1 for v in visits if v.get("wall_pulled")),
            "earlier_open": len(every_open) - len(opened), "earlier_closed": len(every) - len(visits)}


def _gap_reason(previous: Mapping[str, Any], at: str) -> str | None:
    """Why the watch was interrupted before ``at``: a pause longer than ``STALE_AFTER`` (runtime down, book stale,
    restart), time going back, or an unreadable last time. None when the step follows the last one closely."""
    if not previous.get("updated_at"):
        return None
    last, now = _parse_time(str(previous["updated_at"])), _parse_time(at)
    if last is None or now is None:
        return "Zeit unlesbar"
    if now < last:
        return "Zeit rückwärts"
    if now - last > STALE_AFTER:
        return "Beobachtungslücke"
    return None


def track(state: Mapping[str, Any] | None, view: Mapping[str, Any], price: float, at: str) -> dict[str, Any]:
    """One step of the shadow log, pure.

    A visit opens when the price stands in a confirmed zone and the price of the step before lay outside it (so
    the side it came from is known). The zone is frozen at that moment. The visit closes when the price is more
    than the pad outside: on the side it came from = gehalten, on the other side = gebrochen. If the zone is no
    longer shown while the visit runs, ``wall_pulled`` is set; the visit still ends by price.

    Invalid states (any status but OK: book missing, old or in the future, gamma missing, old or in the future)
    never open a visit. Open visits go on: they still close by price, and ``wall_pulled`` is not set, because the
    zones are unknown then (not gone).

    Censoring (Mission 07, Codex #372): the gap check comes before any outcome. After a pause longer than
    ``STALE_AFTER`` (or time going back), and for open visits of another ruleset, the open visits end as ``zensiert``
    with the reason and the last watched moment, never as gehalten or gebrochen: the price may have gone anywhere in
    between. ``summary`` counts them apart; the verdict denominator is gehalten + gebrochen only. New visits carry ``ruleset``; visits of earlier rulesets are kept as they are.
    """
    previous = state or {}
    out = {"schema": SCHEMA, "ruleset": RULESET, "started_at": previous.get("started_at") or at, "open": [],
           "archived": int(previous.get("archived") or 0),
           "visits": list(previous.get("visits") or []), "last_price": price, "updated_at": at}
    zones = (view.get("zones") or []) if view.get("status") == "OK" else None   # None: nothing known about the book now
    gap = _gap_reason(previous, at)
    for visit in previous.get("open") or []:
        reason = gap or ("Versionswechsel" if visit.get("ruleset") != RULESET else None)
        if reason:      # censored (Mission 07): the path in between was not watched, so no outcome is claimed
            out["visits"].append({**visit, "closed_at": at, "outcome": CENSORED, "censor_reason": reason,
                                  "observed_until": previous.get("updated_at")})
            continue
        pad = visit["pad"]
        standing = view.get("wall_keys")  # None: nothing known about the book now
        if standing is not None and [visit["side"], visit["wall_low"]] not in [list(key) for key in standing]:
            visit = {**visit, "wall_pulled": True}
        if price < visit["low"] - pad or price > visit["high"] + pad:
            left = "unten" if price < visit["low"] else "oben"
            out["visits"].append({**visit, "closed_at": at, "exit_price": price, "left": left,
                                  "outcome": "gehalten" if left == visit["from"] else "gebrochen"})
        else:
            out["open"].append(visit)
    last = previous.get("last_price")
    if gap:
        last = None   # after a pause the side the price came from is not known
    for zone in zones or []:
        if not zone["low"] <= price <= zone["high"] or last is None or zone["low"] <= last <= zone["high"]:
            continue
        if any(v["low"] <= zone["high"] and zone["low"] <= v["high"] for v in out["open"]):
            continue
        out["open"].append({"opened_at": at, "key": zone["key"], "name": zone["name"], "level": zone["level"],
                            "low": zone["low"], "high": zone["high"], "side": zone["side"], "wall_low": zone["wall_low"],
                            "wall_qty": zone["wall_qty"], "wall_usd": zone["wall_usd"], "wall_ratio": zone["wall_ratio"],
                            "pad": price * PAD_PCT, "entry_price": price, "from": "unten" if last < zone["low"] else "oben",
                            "wall_pulled": False, "ruleset": RULESET})
    return out


def update(path: Path, view: Mapping[str, Any] | None, price: float | None, now: datetime | None = None) -> dict[str, Any] | None:
    """Runtime hook: advance the shadow log with the current price and save it. Writes only its own file."""
    if not view or price is None:
        return None
    at = (now or datetime.now(timezone.utc)).isoformat()
    state = track(load(path), view, float(price), at)
    overflow = state["visits"][:-MAX_VISITS]
    if overflow:                                   # retention: keep the newest in the log, the rest archived, not lost
        total = _archive(archive_path(path), overflow)
        state = {**state, "visits": state["visits"][-MAX_VISITS:], "archived": total}
    _save(state, log_path(path))
    return state


def _visit_id(visit: Mapping[str, Any]) -> str:
    return f"{visit.get('opened_at')}|{visit.get('key')}|{visit.get('wall_low')}|{visit.get('closed_at')}"


def read_archive(path: Path) -> list[dict[str, Any]]:
    """Archived visits; a line cut by a crash is skipped, never fatal."""
    out = []
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                out.append(row)
    return out


def _archive(path: Path, visits: Sequence[Mapping[str, Any]]) -> int:
    """Append visits not yet in the archive, then fsync; the log is saved only after this. Returns the archive size.

    Crash-safe and idempotent: a crash after the append and before the log is saved leaves the overflow in the log, the
    next step offers the same visits again and they are skipped by id; a half-written last line is cut off by a newline
    before the next append and skipped when read."""
    path.parent.mkdir(parents=True, exist_ok=True)
    known = {_visit_id(v) for v in read_archive(path)}
    new = [v for v in visits if _visit_id(v) not in known]
    if not new:
        return len(known)
    with path.open("ab") as fh:
        if fh.tell() and path.read_bytes()[-1:] != b"\n":
            fh.write(b"\n")
        for visit in new:
            fh.write((json.dumps(visit, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
        fh.flush()
        os.fsync(fh.fileno())
    return len(known) + len(new)
