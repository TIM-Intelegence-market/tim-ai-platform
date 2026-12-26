"""More paper systems on the journal page, each with its own journal (Uzi 17.12.2026: "so viele Paper Trades ...
die möchte ich alle vernünftig sortiert, alle da haben"; "go rest").

Four systems that wrote paper trades but were not on the page: the first sniper test (SNIPE-1, stopped 14.12.), the
zone verdict, the coin shorts at zones and the group calls. Every loader reads one file or folder on the Mac and
returns the same small shape, so one card and one table serve all of them. Read only; a missing or broken file hides
only its own system. The group calls are shown to the owner login only and never with a name or a message text.
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.dashboard import ai_trades, paper_pause
from src.dashboard.helpers import _safe

MAX_FILE_BYTES = 5_000_000
MAX_FILES = 300  # coin files read from one folder
MAX_R = 1e6  # anything beyond is a broken value, not a trade
SHOWN = 300  # finished trades listed on one journal

SYSTEMS = (  # journal key, title, what it does, owner login only
    ("snipe1", "Snipe 1 (first sniper test)", ("TIM's first order-flow entry at a zone of the day, with a stop behind the wick. "
                                               "Stopped on 14 Dec after its first trade; the Sniper live test took over."), False),
    ("zones", "Zone verdict", ("At a strong price zone TIM checks which side failed there and writes down a trade or only "
                               "a note. Most visits are notes, not trades."), False),
    ("coin-shorts", "Coin shorts at zones", ("Paper shorts on coins the group talks about, each time price reaches a strong "
                                             "zone from below."), False),
    ("group-calls", "Group calls", "Short calls from the group, followed on paper from the price at the moment of the call.", True),
)
KEYS = tuple(key for key, _, _, _ in SYSTEMS)
OWNER_ONLY = frozenset(key for key, _, _, owner in SYSTEMS if owner)
WHY_EN = {"ZIEL": "target reached", "ZIEL_1": "target 1 reached", "ZIEL_2": "target 2 reached", "STOP": "stop hit",
          "ZEIT": "time limit reached", "ZEITSTOPP": "time limit reached", "EINSTAND": "stopped at entry",
          "STOP_NACH_ZIEL_1": "stopped after target 1"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and abs(number) <= MAX_R else None


def _read(path: Any) -> str | None:
    try:
        file = Path(path)
        if file.stat().st_size > MAX_FILE_BYTES:
            return None
        return file.read_text(encoding="utf-8", errors="replace")
    except (OSError, TypeError, ValueError):
        return None


def _json(path: Any) -> Any:
    text = _read(path)
    try:
        return json.loads(text) if text is not None else None
    except (ValueError, RecursionError):
        return None


def _word(value: Any) -> str:
    """A short plain label (coin, side, exit reason); anything else, such as nested data or a long text, is dropped."""
    return value if isinstance(value, str) and len(value) <= 24 and value.replace("_", "").replace("-", "").isalnum() else ""


def _row(opened: Any, what: Any, side: Any, r: Any, why: Any) -> dict[str, Any] | None:
    value = _number(r)
    if value is None:
        return None
    return {"opened": opened, "what": _word(what), "side": _word(side) or "–", "r": value,
            "why": WHY_EN.get(why.strip().upper().replace(" ", "_"), "") if isinstance(why, str) else ""}  # known reasons only


def _state(rows: list[dict[str, Any] | None], open_count: int = 0, note: str = "") -> dict[str, Any]:
    return {"rows": [r for r in rows if r], "open": open_count, "note": note}


def load_snipe1(path: Any) -> dict[str, Any] | None:
    text = _read(path)
    if text is None:
        return None
    decisions: dict[str, Mapping[str, Any]] = {}
    rows = []
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(item, dict):
            continue
        if item.get("kind") == "decision" and isinstance(item.get("id"), str):
            decisions[item["id"]] = item
        elif item.get("kind") == "result" and str(item.get("outcome")).lower() != "weggelaufen":  # never filled: no trade
            decision = decisions.pop(str(item.get("decision_id")), {})
            rows.append(_row(decision.get("candle_epoch"), "BTC", item.get("action") or decision.get("action"),
                             item.get("r"), item.get("outcome")))
    return _state(rows, 0, "Stopped on 14 Dec.")


def load_zones(path: Any) -> dict[str, Any] | None:
    data = _json(path)
    trades = data.get("trades") if isinstance(data, dict) else None
    if not isinstance(trades, list):
        return None
    trades = [t for t in trades if isinstance(t, dict)]
    rows = [_row(t.get("eroeffnet"), "BTC", t.get("richtung"), t.get("netto_r"), t.get("grund"))
            for t in trades if t.get("status") == "GESCHLOSSEN"]
    watched = sum(t.get("status") == "BEOBACHTET" for t in trades)
    return _state(rows, sum(t.get("status") == "OFFEN" for t in trades),
                  f"{watched} zone visit{'s' if watched != 1 else ''} only watched, not traded." if watched else "")


def load_coin_shorts(folder: Any) -> dict[str, Any] | None:
    try:
        files = sorted(Path(folder).glob("*_trades.json"))[:MAX_FILES]
    except (OSError, TypeError, ValueError):
        return None
    if not files:
        return None
    rows, open_count = [], 0
    for file in files:
        data = _json(file)
        trades = data.get("trades") if isinstance(data, dict) else None
        coin = file.name[:-len("_trades.json")].upper()
        for trade in trades if isinstance(trades, list) else []:
            if not isinstance(trade, dict):
                continue
            if trade.get("status") == "OFFEN":
                open_count += 1
            else:
                rows.append(_row(trade.get("zeit"), coin, "SHORT", trade.get("r"), trade.get("status")))
    return _state(rows, open_count)


def load_group_calls(folder: Any) -> dict[str, Any] | None:
    """Coin, time and result only: never who called it or what was written."""
    try:
        base = Path(folder)
    except TypeError:
        return None
    data = _json(base / "shorts.json")
    trades = data.get("trades") if isinstance(data, dict) else None
    if not isinstance(trades, list):
        return None
    trades = [t for t in trades if isinstance(t, dict)]
    # the coin counts only when it matches the trading pair next to it: nothing else from the call is ever shown
    rows = [_row(t.get("t"), t.get("coin") if isinstance(t.get("coin"), str) and t.get("pair") == t["coin"] + "USDT" else "",
                 "SHORT", t.get("r"), t.get("status")) for t in trades if t.get("status") != "OFFEN"]
    return _state(rows, sum(t.get("status") == "OFFEN" for t in trades))


LOADERS = {"snipe1": load_snipe1, "zones": load_zones, "coin-shorts": load_coin_shorts, "group-calls": load_group_calls}


def load_all(paths: Mapping[str, Any], owner: bool) -> dict[str, Any]:
    """Key -> state (or None). Owner-only systems are not even read for anyone else."""
    found: dict[str, Any] = {}
    for key in KEYS:
        if key in OWNER_ONLY and not owner:
            continue
        try:
            found[key] = LOADERS[key](paths[key]) if paths.get(key) is not None else None
        except Exception:  # noqa: BLE001 - a broken file only hides its own system
            found[key] = None
    return found


# --- rendering ------------------------------------------------------------------------

def href(key: str) -> str:
    return f"/journal?rule={key}"


def _r(value: float) -> str:
    return f"{value:+.2f} R"


def _card(key: str, title: str, what: str, state: Mapping[str, Any] | None, link: bool = True) -> str:
    state = state if isinstance(state, Mapping) else None
    rows = (state or {}).get("rows") or []
    open_count = int((state or {}).get("open") or 0)
    if state is None:
        pill = "<span class='ja-pill ja-pill--none'>No data on this computer</span>"
    elif open_count and paper_pause.since() is not None:
        pill = f"<span class='ja-pill ja-pill--stale'>Paused, {open_count} trade{'s' if open_count != 1 else ''} left open</span>"
    elif open_count:
        pill = f"<span class='ja-pill ja-pill--run'>{open_count} trade{'s' if open_count != 1 else ''} open</span>"
    else:
        pill = "<span class='ja-pill ja-pill--wait'>No trade open</span>"
    total = sum(r["r"] for r in rows)
    number = (f"<div class='ja-num'><strong class='{ai_trades._tone(total) if rows else ''}'>{_safe(_r(total)) if rows else '–'}</strong>"
              f"<span>{len(rows)} finished trade{'s' if len(rows) != 1 else ''}</span></div>")
    note = (state or {}).get("note")
    return (f"<article class='ja-m'><h3>{_safe(title)}</h3>{pill}<p>{_safe(what)}</p>"
            + (f"<small>{_safe(note)}</small>" if note else "") + number
            + (f"<a class='ja-open' href='{href(key)}'>Open journal →</a>" if link else "") + "</article>")


def visible(owner: bool) -> tuple[tuple[str, str, str, bool], ...]:
    return tuple(s for s in SYSTEMS if owner or not s[3])


def section(more: Mapping[str, Any] | None, owner: bool) -> str:
    """Cards of the further paper systems for the journal start page."""
    more = more if isinstance(more, Mapping) else {}
    cards = "".join(ai_trades._guard(_card, key, title, what, (more or {}).get(key)) for key, title, what, _ in visible(owner))
    return ("<section class='cc-section' id='more'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>2 · More</p>"
            "<h2>More paper trading</h2><p class='cc-section__note'>Further systems that write paper trades, running on the side "
            "or already stopped. Each has its own journal: tap <b>Open journal</b>.</p></div></div>"
            f"<div class='ja-grid'>{cards}</div></section>")


def _table_row(row: Mapping[str, Any]) -> tuple[Any, str]:
    try:
        moment, when = ai_trades._time(row.get("opened")), ai_trades._when(row.get("opened"))
    except (OverflowError, OSError, ValueError):  # a date the calendar cannot show: keep the trade, drop the date
        moment, when = None, "–"
    why = row["why"] or "–"
    html = (f"<tr><td>{_safe(when)}</td><td>{_safe(row['what'] or '–')}</td>"
            f"<td>{ai_trades._side(row['side'])}</td><td><b class='{ai_trades._tone(row['r'])}'>{_safe(_r(row['r']))}</b></td>"
            f"<td>{_safe(why)}</td></tr>")
    return moment, html


def body(key: str, more: Mapping[str, Any] | None) -> str:
    """One system's own journal: its card and all its finished trades, newest first."""
    _, title, what, _ = next(s for s in SYSTEMS if s[0] == key)
    state = more.get(key) if isinstance(more, Mapping) else None
    state = state if isinstance(state, Mapping) else None
    out = ("<p class='ja-banner'><a href='/journal'>← All strategies and tests</a></p>"
           f"<div class='ja-grid ja-one'>{ai_trades._guard(_card, key, title, what, state, False)}</div>")
    rows = [r for r in (ai_trades._guard(_table_row, row) for row in (state or {}).get("rows") or []) if isinstance(r, tuple)]
    rows.sort(key=lambda r: r[0].timestamp() if r[0] else 0.0, reverse=True)
    table = ("<div class='table-wrap pj-table'><table><thead><tr><th>Opened</th><th>Market</th><th>Side</th><th>Result</th>"
             "<th>Why it ended</th></tr></thead><tbody>" + "".join(r for _, r in rows[:SHOWN]) + "</tbody></table></div>"
             if rows else "<p class='pj-empty'>No finished trade yet.</p>")
    more_note = f" Latest {SHOWN} of {len(rows)}." if len(rows) > SHOWN else ""
    out += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Journal</p>"
            f"<h2>All finished trades ({len(rows)})</h2><p class='cc-section__note'>Paper only, costs taken off. Newest first, "
            f"Central European time.{_safe(more_note)}</p></div></div>{table}</section>")
    return out.encode("utf-8", "replace").decode("utf-8")
