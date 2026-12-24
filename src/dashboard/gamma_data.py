"""Options gamma for the Control Center: Deribit's public options book, read-only.

The runtime (main.py) calls ``refresh`` every few minutes. It reads two public
Deribit endpoints (no key, no account): the options book summary and the index
price, computes the snapshot with ``src.options_gamma.snapshot`` and stores it
in ``DashboardState.gamma``. Consumers:

- ``/api/gamma`` (full snapshot plus age and freshness),
- ``/api/prep`` (``gamma`` block: regime, levels, analysis input),
- the interactive chart (group "gamma": flip, gamma walls, open-interest walls, max pain, expected move;
  each line starts when the level reached its current price, never earlier),
- a level log (``append_level_log``, one JSON line per snapshot) so a later study can
  ask how price reacted at the walls (reel DfTgoOTx6Qs, Uzi 04.11.2026). Deribit keeps
  no history of these levels, so the log only grows from the day it was switched on.
- the chart's past levels (``history_drawings``, Uzi 11.12.2026 "abgelaufene Indikatoren wie Gamma-Zonen werden
  nicht nachträglich gezeigt"): every earlier position of a level, read back from that log, as a finished segment
  at the price where it stood, from when to when it stood there.

Display and analysis context only: nothing here trades, writes a plan or
changes a score. A failed read keeps the last snapshot, which then turns stale.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from src.options_gamma import levels as level_register
from src.options_gamma.gex import NEG_TO_POS, sign_at
from src.options_gamma.snapshot import build_gamma_snapshot, flip_note

DERIBIT_PUBLIC = "https://www.deribit.com/api/v2/public"
CURRENCY_BY_SYMBOL = {"BTCUSDT": "BTC", "ETHUSDT": "ETH"}
REFRESH_SECONDS = 300
STALE_AFTER = timedelta(minutes=20)  # four missed refreshes
RECENT_KEPT = timedelta(hours=7)   # move analysis records moves up to six hours later and needs the snapshot of their time
SAME_LEVEL = 0.0025  # a level within 0.25 % of its anchor counts as unchanged (strikes lie further apart)
LOG_TAIL_BYTES = 200_000  # roughly the last day of the level log
TIMEOUT_SECONDS = 15
MAX_BYTES = 8_000_000

# Colour and line style per level key in the chart.
LEVEL_STYLE = {
    "flip": ("#ffb020", "solid"),
    "call_wall": ("#4ea8ff", "solid"),   # calls blue, puts orange: green/red would read as long/short
    "put_wall": ("#ff9f43", "solid"),
    "max_pain": ("#c0c6d4", "dashed"),
    "em_high": ("#8a94a6", "dotted"),
    "em_low": ("#8a94a6", "dotted"),
    "oi_call": ("#4ea8ff", "dashed"),
    "oi_put": ("#ff9f43", "dashed"),
}

Fetch = Callable[[str, Mapping[str, str]], Any]


def _fetch_json(method: str, params: Mapping[str, str]) -> Any:
    url = f"{DERIBIT_PUBLIC}/{method}?{urlencode(params)}"
    request = Request(url, headers={"User-Agent": "TIM-ControlCenter/1 (read-only)"})
    with urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("deribit response too large")
    return json.loads(body)


def _result(payload: Any, label: str) -> Any:
    if not isinstance(payload, Mapping) or "result" not in payload:
        raise ValueError(f"deribit {label}: no result")
    return payload["result"]


def fetch_snapshot(currency: str = "BTC", fetch: Fetch | None = None, now: datetime | None = None,
                   perp: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Read the public book summary and index price, return the computed snapshot."""
    fetch = fetch or _fetch_json
    rows = _result(fetch("get_book_summary_by_currency", {"currency": currency, "kind": "option"}), "book summary")
    if not isinstance(rows, list):
        raise ValueError("deribit book summary: result is not a list")
    index = _result(fetch("get_index_price", {"index_name": f"{currency.lower()}_usd"}), "index price")
    spot = index.get("index_price") if isinstance(index, Mapping) else None
    if not isinstance(spot, (int, float)) or isinstance(spot, bool):
        raise ValueError("deribit index price missing")
    instruments = _result(fetch("get_instruments", {"currency": currency, "kind": "option", "expired": "false"}), "instruments")
    if not isinstance(instruments, list) or not instruments:
        raise ValueError("deribit instruments: contract specification unknown")
    specs = {str(item.get("instrument_name")): item for item in instruments if isinstance(item, Mapping)}
    received = now or datetime.now(timezone.utc)
    snapshot = build_gamma_snapshot(rows, float(spot), received, currency=currency, specs=specs, perp=perp)
    times = source_times(rows, received)
    # the analyses that look back read ``analysis_input`` alone, so it carries the source times as well
    return {**snapshot, **times, "analysis_input": {**snapshot["analysis_input"], "source_as_of": times["source_as_of"],
                                                    "source_as_of_newest": times["source_as_of_newest"]}}


def known_at(snapshot: Mapping[str, Any], moment: datetime, fresh: timedelta) -> datetime | None:
    """When TIM received ``snapshot``, if it may be used for a statement about ``moment``; otherwise None.

    Usable means: received at or before ``moment`` (a later one would be look-ahead) and its data no older than
    ``fresh`` then. The age counts from the oldest source time when the snapshot names one (a book received a minute
    ago can be hours old); a source time that is missing, unreadable, after the receipt or out of order makes it
    unusable. Only a stored book without that field (replay) is judged by its receipt."""
    inp = snapshot.get("analysis_input") or {}

    try:
        received = datetime.fromisoformat(str(inp.get("as_of") or snapshot["as_of"]))
        if received.tzinfo is None:  # stored books name their receipt in UTC without saying so
            received = received.replace(tzinfo=timezone.utc)
        if received > moment:
            return None
        named = lambda item: "source_as_of" in item or "source_as_of_newest" in item  # noqa: E731 - half a pair is named too, and fails below
        holder = inp if named(inp) else snapshot if named(snapshot) else None
        if holder is None:
            return received if moment - received <= fresh else None
        oldest, newest = source_span(holder)
    except (KeyError, TypeError, ValueError):
        return None
    return received if newest <= received and moment - oldest <= fresh else None


def source_span(holder: Mapping[str, Any]) -> tuple[datetime, datetime]:
    """Oldest and newest source time of a snapshot that names ``source_as_of``; ValueError when they cannot be trusted.

    One rule for every reader (chart, zones, look-back): both times must be readable and carry a zone, the oldest
    cannot be after the newest. Where the field of the newest is absent it is the oldest; present but empty is an error."""
    oldest = datetime.fromisoformat(str(holder["source_as_of"]))
    newest = datetime.fromisoformat(str(holder["source_as_of_newest"])) if "source_as_of_newest" in holder else oldest
    if oldest.tzinfo is None or newest.tzinfo is None or oldest > newest:
        raise ValueError("source times unusable")
    return oldest, newest


def source_times(rows: Sequence[Any], received: datetime) -> dict[str, Any]:
    """Source time of the book summary (Mission 07, #372): the oldest ``creation_timestamp`` (ms) of the rows.

    ``as_of`` stays the moment TIM received the data (availability). Freshness is judged from the source time, never
    from the HTTP receipt; when a row has no readable ``creation_timestamp`` the source time is UNKNOWN (None)."""
    stamps = []
    for row in rows:
        value = row.get("creation_timestamp") if isinstance(row, Mapping) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            return {"source_as_of": None, "source_as_of_newest": None, "received_at": received.isoformat()}
        stamps.append(float(value) / 1000.0)
    if not stamps:
        return {"source_as_of": None, "source_as_of_newest": None, "received_at": received.isoformat()}
    return {"source_as_of": datetime.fromtimestamp(min(stamps), timezone.utc).isoformat(),
            "source_as_of_newest": datetime.fromtimestamp(max(stamps), timezone.utc).isoformat(),
            "received_at": received.isoformat()}


PERP_FRESH = timedelta(minutes=2)


def _perp_price(state: Any, symbol: str, now: datetime) -> dict[str, Any] | None:
    """Mid of TIM's own Binance perp order book, when the zone reader saw a fresh book within the last two minutes."""
    from src.dashboard.gamma_zones import WATCH_STATUSES

    with state.lock:
        view = (getattr(state, "gamma_zones", None) or {}).get(symbol) or {}
    try:  # the time of the book itself (its last event), not the moment the view was built from it
        seen = datetime.fromisoformat(str(view.get("walls_as_of")))
        fresh = timedelta(0) <= now - seen <= PERP_FRESH
    except (TypeError, ValueError):
        return None
    mid = view.get("mid")
    try:  # the mid is from the last scan of the book, which can be older than the book's last event
        seen = datetime.fromisoformat(str(view["mid_as_of"]))
        fresh = fresh and timedelta(0) <= now - seen <= PERP_FRESH
    except (KeyError, TypeError, ValueError):
        return None
    if not fresh or view.get("status") not in WATCH_STATUSES or not isinstance(mid, (int, float)) or mid <= 0:
        return None
    return {"price": float(mid), "as_of": seen.isoformat(), "source": "Binance USD-M Perp, Mitte des eigenen Orderbuchs"}


def refresh(state: Any, symbol: str, fetch: Fetch | None = None, now: datetime | None = None) -> dict[str, Any] | None:
    """Store a new snapshot for ``symbol`` in ``state.gamma``; None for symbols without options data."""
    currency = CURRENCY_BY_SYMBOL.get(symbol)
    if currency is None:
        return None
    snapshot = fetch_snapshot(currency, fetch=fetch, now=now, perp=_perp_price(state, symbol, now or datetime.now(timezone.utc)))
    log_path = getattr(state, "gamma_log_path", None)
    with state.lock:
        previous = state.gamma.get(symbol)
    if previous is None and log_path is not None:
        previous = {"level_since": since_from_log(snapshot, symbol, Path(log_path))}
    # A snapshot whose data was already old or of unknown age on arrival is not shown; its levels were not observed,
    # so no start is carried through it: the next fresh snapshot begins every line anew.
    arrived_stale = with_age(snapshot, datetime.fromisoformat(snapshot["as_of"]))["stale"]
    snapshot["level_since"] = {} if arrived_stale else level_since(snapshot, previous)
    kept = {"as_of": snapshot["as_of"], "analysis_input": snapshot["analysis_input"]}
    with state.lock:
        state.gamma = {**state.gamma, symbol: snapshot}
        recent = [item for item in getattr(state, "gamma_recent", {}).get(symbol, ())
                  if datetime.fromisoformat(snapshot["as_of"]) - datetime.fromisoformat(item["as_of"]) <= RECENT_KEPT]
        state.gamma_recent = {**getattr(state, "gamma_recent", {}), symbol: [*recent, kept]}
    # The level log is what the chart later draws as "stood here". Data that was already old or of unknown age when
    # it arrived was never shown as current, so it is not logged as observed either.
    if log_path is not None and not arrived_stale:
        append_level_log(snapshot, symbol, Path(log_path))
    elif log_path is not None:
        note_unobserved(snapshot, symbol, Path(log_path))
    return snapshot


def _same_level(a: Any, b: Any) -> bool:
    return isinstance(a, (int, float)) and isinstance(b, (int, float)) and b > 0 and abs(a / b - 1) <= SAME_LEVEL


def level_since(snapshot: Mapping[str, Any], previous: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Since when each level stands where it is now: ``{key: {"since": iso, "price": anchor}}``.

    A level keeps its start while it stays within ``SAME_LEVEL`` of the price it had at that start (the anchor,
    so slow drift cannot stretch a line for ever); otherwise it starts anew with this snapshot. The chart draws
    a level only from its start. A line reaching further back would lie over candles that traded while the
    level was somewhere else, and look like a reaction that never happened.
    """
    known = (previous or {}).get("level_since") or {}
    try:  # nobody looked in between: a line must not bridge that time, every level starts anew
        if datetime.fromisoformat(str(snapshot["as_of"])) - datetime.fromisoformat(str((previous or {})["as_of"])) > STALE_AFTER:
            known = {}
    except (KeyError, TypeError, ValueError):
        pass  # starts read back from the log carry no time of their own; since_from_log already stops at a gap
    expiry = (snapshot.get("main_expiry") or {}).get("expiry")
    out = {}
    for item in snapshot["levels"]:
        old = known.get(item["key"])
        keep = isinstance(old, Mapping) and _same_level(item["price"], old.get("price"))
        if keep and item["key"] == "max_pain" and old.get("expiry") != expiry:
            keep = False  # max pain of another expiry is another level, also at the same price
        out[item["key"]] = dict(old) if keep else {"since": snapshot["as_of"], "price": item["price"]}
        if item["key"] == "max_pain":
            out[item["key"]]["expiry"] = expiry
        entry = out[item["key"]]  # the start survives a small drift; since when the level has this very price is kept too
        if entry.get("current") != item["price"]:
            entry["current"], entry["current_since"] = item["price"], snapshot["as_of"]
    return out


def _logged_levels(record: Mapping[str, Any]) -> dict[str, Any]:
    walls = record.get("oi_walls") or {}
    return {"flip": record.get("gamma_flip"), "call_wall": record.get("call_wall"), "put_wall": record.get("put_wall"),
            "max_pain": record.get("max_pain"),
            "oi_call": (walls.get("calls") or [[None]])[0][0], "oi_put": (walls.get("puts") or [[None]])[0][0]}


def since_from_log(snapshot: Mapping[str, Any], symbol: str, path: Path) -> dict[str, dict[str, Any]]:
    """After a restart: read the starts back from the tail of the level log (about the last day)."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            offset = max(0, handle.tell() - LOG_TAIL_BYTES)
            handle.seek(offset)
            lines = handle.read().decode("utf-8", "replace").splitlines()[1 if offset else 0:]  # a cut first line is dropped
    except OSError:
        return {}
    records = []
    for line in lines:
        try:
            record = json.loads(line)
            if not isinstance(record, dict):  # P21-2-04: a valid JSON non-object line is skipped like a broken one
                continue
            if record.get("symbol") == symbol and datetime.fromisoformat(str(record["as_of"])) < datetime.fromisoformat(str(snapshot["as_of"])):
                records.append(record)
        except (ValueError, KeyError, TypeError):
            continue
    expiry = (snapshot.get("main_expiry") or {}).get("expiry")
    breaks = _unobserved(path, symbol)
    out = {}
    for item in snapshot["levels"]:
        since = None
        for newer, record in zip([snapshot] + records[::-1], records[::-1]):
            later, earlier = datetime.fromisoformat(str(newer["as_of"])), datetime.fromisoformat(str(record["as_of"]))
            if later - earlier > STALE_AFTER or not _same_level(_logged_levels(record).get(item["key"]), item["price"]):
                break
            if item["key"] == "max_pain" and record.get("main_expiry") != expiry:
                break
            if any(earlier.timestamp() < moment < later.timestamp() for moment in breaks):
                break  # in between a snapshot arrived that was not shown: nobody saw the level then
            since = record["as_of"]
        if since is not None:
            out[item["key"]] = {"since": since, "price": item["price"]}
            if item["key"] == "max_pain":
                out[item["key"]]["expiry"] = expiry
    return out


def _unobserved_path(path: Path) -> Path:
    return path.with_name(path.stem + "_unobserved.jsonl")


def note_unobserved(snapshot: Mapping[str, Any], symbol: str, path: Path) -> None:
    """Beside the level log: the moment a snapshot arrived that was not shown (its data already old or of unknown
    age). The level log itself keeps its format and holds observed levels only; this file lets the history end a line
    there instead of bridging a time nobody saw the level."""
    side = _unobserved_path(path)
    side.parent.mkdir(parents=True, exist_ok=True)
    with side.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"symbol": symbol, "as_of": snapshot["as_of"]}, sort_keys=True) + "\n")


def _unobserved(path: Path, symbol: str) -> list[float]:
    try:
        lines = _unobserved_path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            record = json.loads(line)
            if record.get("symbol") == symbol:
                out.append(datetime.fromisoformat(str(record["as_of"])).timestamp())
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return out


# --- past levels for the chart (history_drawings) ------------------------------------------------------------------

HISTORY_NAMES = {"flip": "Gamma Flip", "call_wall": "Call Gamma Wall", "put_wall": "Put Gamma Wall",
                 "oi_call": "Call-OI-Wand", "oi_put": "Put-OI-Wand"}   # max pain carries its expiry: "Max Pain dd.mm."
MIN_HOLD = timedelta(minutes=15)  # a level must stand this long at a new price before the old segment ends
MAX_HISTORY = 120  # newest finished segments per chart; older ones lie far left of any shown window anyway
_LOG_CACHE: dict[str, dict[str, Any]] = {}


def _read_log(path: Path) -> dict[str, list[tuple[float, dict[str, Any], str | None]]]:
    """The whole level log as ``{symbol: [(epoch, levels, main_expiry), ...]}`` in file order.

    The chart asks every few seconds; the log grows by one line per symbol every five minutes. So the parse is
    cached and only the bytes appended since the last read are parsed (a shorter file = rotated: read anew)."""
    key = str(path)
    try:
        size = path.stat().st_size
    except OSError:
        return {}
    cache = _LOG_CACHE.get(key)
    if cache is None or size < cache["offset"]:
        cache = _LOG_CACHE[key] = {"offset": 0, "records": {}}
    if size > cache["offset"]:
        try:
            with path.open("rb") as handle:
                handle.seek(cache["offset"])
                data = handle.read(size - cache["offset"])
        except OSError:
            return cache["records"]
        end = data.rfind(b"\n") + 1   # a line still being written waits for the next read
        for raw in data[:end].splitlines():
            try:
                record = json.loads(raw.decode("utf-8"))
                if not isinstance(record, dict):
                    continue
                moment = datetime.fromisoformat(str(record["as_of"])).timestamp()
                cache["records"].setdefault(str(record.get("symbol")), []).append(
                    (moment, _logged_levels(record), record.get("main_expiry")))
            except (ValueError, KeyError, TypeError, IndexError):
                continue
        cache["offset"] += end
    return cache["records"]


def _level_runs(records: Sequence[tuple[float, Mapping[str, Any], str | None]], key: str) -> list[dict[str, Any]]:
    """Stretches where the level stood at the same price (``SAME_LEVEL`` of the stretch's first price).

    A new price (or the level vanishing) only counts once it held for ``MIN_HOLD`` (max pain and the walls flip
    back and forth between two strikes for minutes; without this the chart showed dozens of five-minute pieces).
    The stretch then ends where the new price began. Nothing is hidden by that: every shorter change is kept in the
    stretch's ``brief`` list (price, start, last) and the chart note counts them. After a gap longer than ``STALE_AFTER`` (runtime off) it ends
    one refresh after its last snapshot, so a line never bridges a time nobody looked."""
    gap = STALE_AFTER.total_seconds()
    hold = MIN_HOLD.total_seconds()
    runs: list[dict[str, Any]] = []
    run: dict[str, Any] | None = None
    candidate: dict[str, Any] | None = None   # a different price (None = level gone) not yet held long enough
    previous = None
    for moment, levels, expiry in sorted(records, key=lambda item: item[0]):
        if levels.get("_unobserved"):  # a snapshot that was not shown: the line ends, the next one starts anew
            if run is not None:
                if candidate is not None:
                    run["brief"].append({"price": candidate["price"], "start": candidate["start"], "last": candidate["last"]})
                runs.append({**run, "end": min(run["last"] + REFRESH_SECONDS, moment), "open": False})
            run = candidate = None
            previous = moment
            continue
        price = levels.get(key)
        price = float(price) if isinstance(price, (int, float)) and not isinstance(price, bool) and price > 0 else None
        if previous is not None and moment - previous > gap:
            if run is not None:
                if candidate is not None:  # a price shown just before the gap is not lost: it is in the brief list
                    run["brief"].append({"price": candidate["price"], "start": candidate["start"], "last": candidate["last"]})
                runs.append({**run, "end": run["last"] + REFRESH_SECONDS, "open": False})
            run = candidate = None
        previous = moment
        if run is None:
            if price is not None:
                run = {"start": moment, "last": moment, "price": price, "expiry": expiry, "brief": []}
            continue
        if key == "max_pain" and price is not None and expiry != run["expiry"]:
            # another expiry is another level at once: never smoothed away as a brief change
            if candidate is not None:
                run["brief"].append({"price": candidate["price"], "start": candidate["start"], "last": candidate["last"]})
            runs.append({**run, "end": moment, "open": False})
            run, candidate = {"start": moment, "last": moment, "price": price, "expiry": expiry, "brief": []}, None
            continue
        if price is not None and _same_level(price, run["price"]) and (key != "max_pain" or expiry == run["expiry"]):
            if candidate is not None:
                run["brief"].append({"price": candidate["price"], "start": candidate["start"], "last": candidate["last"]})
            run["last"], candidate = moment, None
            continue
        same = candidate is not None and ((price is None and candidate["price"] is None) or
                                         (price is not None and candidate["price"] is not None and _same_level(price, candidate["price"])
                                          and (key != "max_pain" or expiry == candidate["expiry"])))
        if not same:
            if candidate is not None:
                run["brief"].append({"price": candidate["price"], "start": candidate["start"], "last": candidate["last"]})
            candidate = {"start": moment, "last": moment, "price": price, "expiry": expiry}
        else:
            candidate["last"] = moment
        if candidate["last"] - candidate["start"] >= hold:
            runs.append({**run, "end": candidate["start"], "open": False})
            run = {**candidate, "brief": []} if candidate["price"] is not None else None
            candidate = None
    if run is not None and candidate is not None:
        # The newest snapshots show another price that has not held for MIN_HOLD yet. It is what the chart draws now,
        # so the stretch before it ends where it began; should the old price come back, the next reading joins them.
        runs.append({**run, "end": candidate["start"], "open": False})
        run = {**candidate, "brief": []} if candidate["price"] is not None else None
    if run is not None:
        runs.append({**run, "end": run["last"] + REFRESH_SECONDS, "open": True})
    return runs


def _local(moment: float) -> str:
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(moment, ZoneInfo("Europe/Berlin")).strftime("%d.%m. %H:%M")


def history_drawings(path: Path | None, symbol: str, window_start: float, now: datetime | None = None
                     ) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Earlier positions of the gamma levels from the level log: finished segments (group "gamma") and the
    start of each level's current run (``{key: {"since": iso, "price": price, "brief": n}}``).

    A segment stands at the price where the level stood, from the first to the last snapshot that saw it there,
    and carries its own ``end``; segments that ended before ``window_start`` (epoch) are left out. The run still
    going at the newest snapshot is the line ``chart_drawings`` draws; for it only the start is returned
    (``{key: iso}``), because after a restart ``since_from_log`` reads back about a day only. Display only."""
    if path is None:
        return [], {}
    now = now or datetime.now(timezone.utc)
    records = [item for item in _read_log(Path(path)).get(symbol) or [] if item[0] <= now.timestamp()]  # nothing from after ``now``
    if not records:
        return [], {}
    records = records + [(moment, {"_unobserved": True}, None) for moment in _unobserved(Path(path), symbol) if moment <= now.timestamp()]
    fresh = now.timestamp() - max(item[0] for item in records if not item[1].get("_unobserved")) <= STALE_AFTER.total_seconds()
    drawings: list[dict[str, Any]] = []
    open_since: dict[str, str] = {}
    for key in ("flip", "call_wall", "put_wall", "max_pain", "oi_call", "oi_put"):
        color, style = LEVEL_STYLE[key]
        for run in _level_runs(records, key):
            if run["open"] and fresh:
                open_since[key] = {"since": datetime.fromtimestamp(run["start"], timezone.utc).isoformat(),
                                   "price": run["price"], "brief": len(run["brief"]), "expiry": run["expiry"]}
                continue
            if run["end"] <= window_start:
                continue
            if key == "max_pain":
                try:
                    name = "Max Pain " + datetime.fromisoformat(str(run["expiry"])).strftime("%d.%m.")
                except (TypeError, ValueError):
                    name = "Max Pain"
            else:
                name = HISTORY_NAMES[key]
            drawings.append({"group": "gamma", "tf": "Opt", "name": name, "label": f"Opt {name}", "key": key,
                             "price": run["price"], "start": datetime.fromtimestamp(run["start"], timezone.utc).isoformat(),
                             "end": datetime.fromtimestamp(run["end"], timezone.utc).isoformat(), "past": True,
                             "note": f"Früherer Stand bis {_local(run['end'])} Uhr (TIMs Deribit-Aufzeichnung)" + (
                                 f"; geglättet: {len(run['brief'])} kürzere Wechsel unter 15 Min nicht gezeichnet" if run["brief"] else ""),
                             "color": color, "style": style})
    drawings.sort(key=lambda item: item["end"])
    return drawings[-MAX_HISTORY:], open_since


def level_record(snapshot: Mapping[str, Any], symbol: str) -> dict[str, Any]:
    """The compact line of the level log: walls, flip, max pain and regime of one snapshot."""
    overall, main = snapshot["all_expiries"], snapshot["main_expiry"]
    return {
        "schema": level_register.LOG_SCHEMA,
        "definitions": {key: level_register.LEVEL_IDS[key] for key in ("call_wall", "put_wall", "max_pain")},
        "symbol": symbol, "as_of": snapshot["as_of"], "spot": snapshot["spot"], "strike_window": snapshot.get("strike_window"),
        "call_wall": overall["call_wall"], "put_wall": overall["put_wall"], "gamma_flip": overall["gamma_flip"],
        "regime": overall["regime"], "price_vs_flip": overall["price_vs_flip"],
        "net_gex_usd_per_1pct": overall["net_gex_usd_per_1pct"],
        "main_expiry": main.get("expiry"), "main_call_wall": main["call_wall"], "main_put_wall": main["put_wall"],
        "max_pain": main["max_pain"], "oi_walls": overall["oi_walls"],
    }


LEVEL_TAIL_START = 4096        # first tail read for the duplicate check; doubled while the last line is longer
LEVEL_TAIL_LIMIT = 1 << 20     # never read more than this from the end of the level log


def _last_level_record(path: Path) -> tuple[dict[str, Any] | None, bool]:
    """The last line of the level log that is a JSON object, and whether the file ends with a line end.

    P31-K2: a cut last line (crash during a write) or a line that is not an object is passed over; a last line longer
    than the first tail read is read whole (the tail grows up to ``LEVEL_TAIL_LIMIT``). An empty file ends cleanly.
    """
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        if size == 0:
            return None, True
        want = LEVEL_TAIL_START
        while True:
            offset = max(0, size - want)
            handle.seek(offset)
            data = handle.read()
            lines = data.split(b"\n")
            if offset:
                lines = lines[1:]  # the first piece may be the end of a longer line
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    value = json.loads(raw.decode("utf-8"))
                except ValueError:
                    continue
                if isinstance(value, dict):
                    return value, data.endswith(b"\n")
            if offset == 0 or want >= LEVEL_TAIL_LIMIT:
                return None, data.endswith(b"\n")
            want *= 2


def append_level_log(snapshot: Mapping[str, Any], symbol: str, path: Path) -> bool:
    """Append one line per new snapshot; the same ``as_of`` twice is written once. Returns whether it wrote.

    A file whose last line has no line end (an interrupted write) first gets one, so the new record stands on its own
    line instead of being glued to the broken one (P31-K2).
    """
    record = level_record(snapshot, symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean_end = True
    try:
        last, clean_end = _last_level_record(path)
        # P21-2-04: a last line that is valid JSON but no object (null, array, number) is passed over, not fatal.
        if last is not None and last.get("as_of") == record["as_of"] and last.get("symbol") == symbol:
            return False
    except OSError:
        pass
    with path.open("a", encoding="utf-8") as handle:
        handle.write(("" if clean_end else "\n") + json.dumps(record, sort_keys=True) + "\n")
    return True


def with_age(snapshot: Mapping[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """Snapshot plus ``age_seconds``, ``future`` and ``stale``; None when there is none.

    A snapshot from after ``now`` is not yet available (point in time): ``future`` and ``stale`` are both True."""
    if not snapshot:
        return None
    now = now or datetime.now(timezone.utc)
    age = now - datetime.fromisoformat(str(snapshot["as_of"]))
    future = age < timedelta(0)
    # A live snapshot names its source time. Unknown, unreadable, without zone, ahead of now or old: not fresh.
    # A replay of a stored book has no such field and is judged by ``as_of`` alone.
    source_problem = None
    if "source_as_of" in snapshot or "source_as_of_newest" in snapshot:  # half a pair is named too, and is unusable
        try:
            source, newest = source_span(snapshot)
            source_age = now - source
            # no row may be newer than the receipt or than now
            impossible = source_age < timedelta(0) or newest > min(now, datetime.fromisoformat(str(snapshot["as_of"])))
        except (KeyError, TypeError, ValueError):
            source_problem = "unknown"
        else:  # the same rule as gamma_zones.gamma_check: a source time after the receipt or after now cannot be
            source_problem = "unknown" if impossible else "old" if source_age > STALE_AFTER else None
    return {**snapshot, "age_seconds": int(age.total_seconds()), "future": future, "source_problem": source_problem,
            "stale": future or age > STALE_AFTER or source_problem is not None}


def prep_block(snapshot: Mapping[str, Any] | None, now: datetime | None = None) -> dict[str, Any]:
    """Compact gamma block for /api/prep and the analyses."""
    current = with_age(snapshot, now)
    if current is None:
        return {"status": "MISSING", "note": "noch kein Deribit-Schnappschuss"}
    overall = current["all_expiries"]
    return {
        "status": "STALE" if current["stale"] else "OK",
        "as_of": current["as_of"],
        "age_seconds": current["age_seconds"],
        "source": current["source"],
        "convention": current["convention"],
        "spot": current["spot"],
        "regime": overall["regime"],
        "price_vs_flip": overall["price_vs_flip"],
        "net_gex_usd_per_1pct": overall["net_gex_usd_per_1pct"],
        "main_expiry": current["main_expiry"]["expiry"],
        "main_expiry_share": current["main_expiry"]["share_of_open_interest"],
        "main_expiry_regime": current["main_expiry"]["regime"],
        "expected_move": current["expected_move"],
        "oi_walls": overall["oi_walls"],
        "levels": [dict(item) for item in current["levels"]],
        "analysis_input": dict(current["analysis_input"]),
    }


STATE_TEXT = {
    "NEGATIVE": "Modell-GEX am Indexpreis NEGATIV (Händler-Absicherung könnte Bewegungen verstärken)",
    "POSITIVE": "Modell-GEX am Indexpreis POSITIV (Händler-Absicherung könnte Bewegungen dämpfen)",
}


def state_note(snapshot: Mapping[str, Any]) -> str | None:
    """One line for the chart: the sign of model GEX at the price and every sign change nearby. Never a signal."""
    overall = snapshot["all_expiries"]
    if not overall.get("flip_search"):  # a snapshot without the search result says nothing about the sign
        return None
    low, high = overall["flip_search"]
    sign = sign_at(float(snapshot["spot"]), overall["flips"], overall.get("net_gex_exact", overall.get("net_gex_usd_per_1pct")), low, high,
                   overall.get("flip_unsettled") or (), overall.get("flip_sign_low"))
    if sign is None:
        return None
    flips = ", ".join(f"{item['price']:,.0f} ({'− → +' if item['direction'] == NEG_TO_POS else '+ → −'})"
                      for item in overall["flips"]) or "keine"
    unsettled = overall.get("flip_unsettled") or []
    if unsettled:  # a stretch narrower than a cent or so in which the curve touches or crosses zero
        flips += f"; {len(unsettled)} sehr schmale Stelle(n) mit unbekanntem Vorzeichen bei " + ", ".join(f"{low:,.2f}" for low, _ in unsettled[:3])
    gross = overall.get("gross_gex_usd_per_1pct")
    spread = "" if not gross else f" Je nach Annahme läge das Modell-GEX zwischen −{gross / 1e6:,.1f} und +{gross / 1e6:,.1f} Mio. USD je 1 %."
    basis = snapshot.get("perp_basis") or {}
    perp = "" if basis.get("status") != "OK" else (f" Level gelten für den Deribit-Index ({basis['index']:,.0f}); "
                                                   f"Binance-Perp {basis['perp']:,.0f}, Abstand {basis['basis_usd']:+,.0f} USD.")
    return (f"Gamma-Zustand: {STATE_TEXT[sign]}. Vorzeichenwechsel bei steigendem Preis (±15 %): {flips}. "
            f"Schätzung, Annahme: Händler long Calls, short Puts; Open Interest 8 h alt.{spread}{perp}")


def _flip_note(snapshot: Mapping[str, Any], item: Mapping[str, Any]) -> str:
    """Always built from the sign changes themselves, so no older wording can reach the chart."""
    try:
        return flip_note(snapshot["all_expiries"]["flips"], item["price"])
    except (KeyError, TypeError, StopIteration):
        return "Modell-GEX wechselt hier das Vorzeichen (Richtung unbekannt; Annahme, keine Messung)"


def chart_drawings(snapshot: Mapping[str, Any] | None, now: datetime | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Chart drawings (group "gamma") and notes. Stale snapshots draw nothing."""
    current = with_age(snapshot, now)
    if current is None:
        return [], []
    if current["stale"]:
        if current["source_problem"] == "unknown":
            return [], ["Gamma: Quellzeit von Deribit unbekannt oder ungültig, Level ausgeblendet."]
        age = current["age_seconds"]
        if current["source_problem"] == "old":
            age = int(((now or datetime.now(timezone.utc)) - datetime.fromisoformat(str(current["source_as_of"]))).total_seconds())
        return [], [f"Gamma: Deribit-Stand ist {age // 60} min alt, Level ausgeblendet."]
    since = current.get("level_since") or {}
    drawings = []
    notes = [note for note in (state_note(current),) if note]
    for item in current["levels"]:
        color, style = LEVEL_STYLE.get(item["key"], ("#ffb020", "dashed"))
        drawings.append({"group": "gamma", "tf": "Opt", "name": item["name"], "label": f"Opt {item['name']}", "key": item["key"],
                         "price": float(item["price"]), "start": (since.get(item["key"]) or {}).get("since", current["as_of"]),
                         "price_since": (since.get(item["key"]) or {}).get("current_since", current["as_of"]),
                         "note": _flip_note(current, item) if item["key"] == "flip" else item["note"],
                         "color": color, "style": style, **({"direction": item["direction"]} if "direction" in item else {}),
                         # every sign change and the searched window, so a reader can tell the sign at any price
                         **({"flips": current["all_expiries"].get("flips"), "flip_search": current["all_expiries"].get("flip_search"),
                             "flip_unsettled": current["all_expiries"].get("flip_unsettled") or [],
                             "flip_sign_low": current["all_expiries"].get("flip_sign_low"),
                             "perp_ratio": (current.get("analysis_input") or {}).get("perp_ratio")}
                            if item["key"] == "flip" else {})})
    return drawings, notes
