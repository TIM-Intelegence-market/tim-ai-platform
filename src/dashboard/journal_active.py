"""The paper journal start page: only the methods TIM is testing right now (Uzi 16.12.2026: "die aktiven Methoden
zeigen, da sind teilweise noch alte"). Old rule journals move to an archive at the bottom.

Read-only view of plain files that other processes write (Lagebild, both KI-Gehirn tracks, a copy of the Sniper
journal from the PS5, the coin follow-up). A missing or broken file only hides its own part. Paper only, no orders.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.dashboard import ai_trades
from src.dashboard.helpers import _safe

MAX_FILE_BYTES = 5_000_000
STALE_S = 2 * 3600  # a method that wrote nothing for two hours is shown as "no new data"
SNIPER_OPEN_S = 24 * 3600  # a Sniper signal without a result counts as waiting/running for a day at most
SNIPER_VARIANT = "HAUPT"  # the counted variant of the Sniper live test
CLOSED_SHOWN = 15
LEAN_EN = {"down": "leans down", "up": "leans up", "flat": "sideways", "side": "sideways"}
SNIPER_EXIT_EN = {"STOP": "stop hit", "ZEIT": "time limit reached", "T1": "target 1 reached", "T2": "target 2 reached",
                  "EINSTAND": "stopped at break-even", "BE": "stopped at break-even"}

CSS = (
    ".ja-lead{max-width:820px;color:var(--text-soft);font-size:15px;line-height:1.55;margin:0 0 18px}"
    ".ja-r{display:inline-block;margin:0 0 18px;padding:8px 12px;border:1px solid var(--line);border-radius:8px;"
    "background:var(--surface);color:var(--muted);font-size:13px}.ja-r b{color:var(--text)}"
    ".ja-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px;margin:0 0 26px}"
    ".ja-m{display:flex;flex-direction:column;gap:8px;padding:16px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}"
    ".ja-m h3{margin:0;font-size:16px;color:var(--text)}.ja-m p{margin:0;font-size:13px;color:var(--text-soft);line-height:1.45}"
    ".ja-pill{align-self:flex-start;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:700}"
    ".ja-pill--run{background:var(--green-soft);color:var(--green)}.ja-pill--wait{background:#14233a;color:#8fb8ff}"
    ".ja-pill--stale{background:var(--red-soft);color:var(--red)}.ja-pill--none{background:var(--surface-soft);color:var(--muted)}"
    ".ja-num{display:flex;gap:16px;align-items:baseline;margin-top:auto;padding-top:8px;border-top:1px solid var(--line)}"
    ".ja-num strong{font:700 22px var(--font-mono);white-space:nowrap}.ja-num span{color:var(--muted);font-size:12px}"
    ".ja-m small{color:var(--muted);font-size:12px}"
    ".ja-coins td{white-space:nowrap}"
    ".ja-archive{margin-top:26px}.ja-archive .pj-tabs{margin:10px 0 4px}"
    ".ja-banner{margin:0 0 18px;padding:12px 16px;border:1px solid var(--line-strong);border-radius:10px;background:#1a1520;color:var(--text-soft)}"
    ".ai-card details{margin-top:6px}.ai-card summary{cursor:pointer;color:var(--muted);font-size:12px}"
    "@media(max-width:640px){.ja-grid{grid-template-columns:1fr}.ja-num strong{font-size:19px}}"
)


# --- loading ------------------------------------------------------------------------

def load_json(path: Any) -> dict[str, Any] | None:
    """A JSON state file plus ``_seen`` (its change time), or None when missing, too big or broken."""
    data = ai_trades.load(path)
    if data is not None:
        try:
            data["_seen"] = Path(path).stat().st_mtime
        except OSError:
            pass
    return data


def load_sniper(path: Any) -> dict[str, Any] | None:
    """Summary of the Sniper live journal (JSON lines, copied from the PS5); only the counted variant."""
    try:
        file = Path(path)
        if file.stat().st_size > MAX_FILE_BYTES:
            return None
        text = file.read_text(encoding="utf-8", errors="replace")
        seen = file.stat().st_mtime
    except (OSError, TypeError):
        return None
    return sniper_summary(text, seen)


def sniper_summary(text: str, seen: float | None = None) -> dict[str, Any]:
    trades: list[dict[str, Any]] = []
    pending: dict[str, float] = {}
    last_ms = None
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("variant") != SNIPER_VARIANT:
            continue
        at = row.get("at_ms")
        if isinstance(at, (int, float)):
            last_ms = max(last_ms or at, at)
        if row.get("kind") == "signal" and isinstance(row.get("hash"), str) and isinstance(at, (int, float)):
            pending[row["hash"]] = at / 1000
        elif row.get("kind") == "ergebnis":
            pending.pop(str(row.get("signal_hash")), None)
            trade = row.get("trade")
            if isinstance(trade, dict) and isinstance(trade.get("net_r"), (int, float)) and not isinstance(trade.get("net_r"), bool):
                legs = trade.get("legs") if isinstance(trade.get("legs"), list) else []
                reason = legs[-1][0] if legs and isinstance(legs[-1], list) and legs[-1] else None
                trades.append({"dir": trade.get("dir"), "entry_ms": trade.get("entry_ms"), "exit_ms": trade.get("exit_ms"),
                               "net_r": float(trade["net_r"]), "reason": reason})
    return {"trades": trades, "pending": sorted(pending.values()), "last_s": last_ms / 1000 if last_ms else None, "_seen": seen}


# --- helpers --------------------------------------------------------------------------

def _epoch(value: Any) -> float | None:
    moment = ai_trades._time(value)
    return moment.timestamp() if moment else None


def _when(value: Any) -> str:
    return ai_trades._when(value)


def _r(value: Any) -> str:
    return ai_trades._r(value)


def _pill(kind: str, text: str) -> str:
    return f"<span class='ja-pill ja-pill--{kind}'>{_safe(text)}</span>"


def _numbers(closed: int, total: float | None, extra: str = "") -> str:
    tone = ai_trades._tone(total if closed else None)
    value = _r(total) if closed else "–"
    return (f"<div class='ja-num'><strong class='{tone}'>{_safe(value)}</strong>"
            f"<span>{closed} finished trade{'s' if closed != 1 else ''}{_safe(extra) if extra else ''}</span></div>")


def _status(open_count: int, seen: Any, now: float, waiting: str = "Watching, no trade open") -> str:
    seen_s = _epoch(seen) if seen is not None else None
    if seen_s is not None and now - seen_s > STALE_S:
        return _pill("stale", f"No new data since {_when(seen_s)}")
    if open_count:
        return _pill("run", f"{open_count} trade{'s' if open_count != 1 else ''} open")
    return _pill("wait", waiting)


def _card(title: str, what: str, status: str, numbers: str, foot: str = "") -> str:
    return (f"<article class='ja-m'><h3>{_safe(title)}</h3>{status}<p>{_safe(what)}</p>"
            + (f"<small>{foot}</small>" if foot else "") + numbers + "</article>")


def _missing(title: str, what: str) -> str:
    return _card(title, what, _pill("none", "No data on this computer"), _numbers(0, None))


# --- the five active methods ---------------------------------------------------------

def _lagebild_card(state: Mapping[str, Any] | None, now: float) -> str:
    title, what = ("Trend trade", "Only trades in the direction of the daily and 4-hour trend, at a strong price zone. "
                   "Takes some profit early and lets the rest run.")
    if not state:
        return _missing(title, what)
    trades = [t for t in state.get("trades") or [] if isinstance(t, Mapping)]
    running = sum(t.get("status") == "OFFEN" for t in trades)
    closed = [t for t in trades if t.get("status") == "GESCHLOSSEN"]
    values = [(t.get("laeufer") or {}).get("netto_r") for t in closed]
    total = sum(v for v in values if isinstance(v, (int, float)))
    picture = ai_trades._now(state)
    foot = f"TIM's trend picture right now: <b>{_safe(picture)}</b>." if picture else ""
    return _card(title, what, _status(running, state.get("updated_at") or state.get("_seen"), now), _numbers(len(closed), total), foot)


def _gehirn_card(state: Mapping[str, Any] | None, now: float, title: str, what: str) -> str:
    if not state:
        return _missing(title, what)
    legs = [ai_trades._ai_leg(t) for t in state.get("trades") or [] if isinstance(t, Mapping)]
    legs = [leg for leg in legs if isinstance(leg, Mapping)]
    running = sum(leg.get("status") == "OFFEN" for leg in legs)
    closed = [leg.get("netto_r") for leg in legs if leg.get("status") != "OFFEN" and isinstance(leg.get("netto_r"), (int, float))]
    asked = [q for q in state.get("fragen") or [] if isinstance(q, Mapping)]
    twin = [b.get("netto_r") for t in state.get("trades") or [] if isinstance(t, Mapping) and isinstance(t.get("beine"), list)
            for b in t["beine"] if isinstance(b, Mapping) and b.get("gruppe") == "ZUFALL" and isinstance(b.get("netto_r"), (int, float))]
    foot = f"Asked at {len(asked)} zone{'s' if len(asked) != 1 else ''} so far."
    if twin:
        foot += f" A coin-flip twin trading the same moments: {_safe(_r(sum(twin)))}."
    return _card(title, what, _status(running, state.get("_seen"), now, "Watching, mostly waits"), _numbers(len(closed), sum(closed)), foot)


def _sniper_card(state: Mapping[str, Any] | None, now: float) -> str:
    title, what = ("Sniper", "Waits with a limit order at the edge of yesterday's price range and buys or sells only "
                   "if price comes back there. Runs on the second computer.")
    if not state:
        return _missing(title, what)
    trades = state.get("trades") or []
    pending = [p for p in state.get("pending") or [] if now - p < SNIPER_OPEN_S]
    foot = f"Last signal {_safe(_when(state.get('last_s')))}." if state.get("last_s") else ""
    status = _status(0, state.get("_seen"), now, "Waiting for price") if not pending else (
        _status(0, state.get("_seen"), now) if state.get("_seen") and now - state["_seen"] > STALE_S
        else _pill("run", f"{len(pending)} order{'s' if len(pending) != 1 else ''} waiting or running"))
    return _card(title, what, status, _numbers(len(trades), sum(t["net_r"] for t in trades)), foot)


def _coins_card(coins: Mapping[str, Any] | None, now: float) -> str:
    title, what = ("Coin follow-up", "Every coin TIM analysed for the group is watched further: TIM reports when a floor "
                   "or ceiling breaks and says if there is an entry or not.")
    if not coins:
        return _missing(title, what)
    items = {k: v for k, v in coins.items() if isinstance(v, Mapping) and not str(k).startswith("_")}
    papers = sum(bool(v.get("paper")) for v in items.values())
    latest = max((v.get("ts") for v in items.values() if isinstance(v.get("ts"), (int, float))), default=None)
    status = _pill("run", f"{papers} paper short{'s' if papers != 1 else ''} open") if papers else _pill("wait", f"Following {len(items)} coin{'s' if len(items) != 1 else ''}, no entry")
    numbers = (f"<div class='ja-num'><strong>{len(items)}</strong><span>coin{'s' if len(items) != 1 else ''} followed"
               f"{' · last update ' + _safe(_when(latest)) if latest else ''}</span></div>")
    return _card(title, what, status, numbers)


def methods(active: Mapping[str, Any], now: float) -> str:
    parts = [
        (_lagebild_card, (active.get("lagebild"), now)),
        (_gehirn_card, (active.get("gehirn"), now, "AI judge · first cards",
                     "An AI looks at all of TIM's indicators at a strong zone and decides: long, short or wait. "
                     "Uses the first 9 strategy cards.")),
        (_gehirn_card, (active.get("gehirn_v2"), now, "AI judge · new cards",
                     "Same AI judge, but with 20 new strategy cards from the course material (since 15 Dec, 23:28). "
                     "Counted on its own, so both can be compared.")),
        (_sniper_card, (active.get("sniper"), now)),
        (_coins_card, (active.get("coins"), now)),
    ]
    return f"<div class='ja-grid'>{''.join(ai_trades._guard(fn, *args) for fn, args in parts)}</div>"


# --- running trades, coins, closed trades ----------------------------------------------

def _coins_table(coins: Mapping[str, Any] | None) -> str:
    items = {k: v for k, v in (coins or {}).items() if isinstance(v, Mapping) and not str(k).startswith("_")}
    if not items:
        return ""
    rows = []
    for name, item in sorted(items.items(), key=lambda kv: -(kv[1].get("ts") or 0) if isinstance(kv[1].get("ts"), (int, float)) else 0):
        paper = item.get("paper")
        entry = "paper short open" if paper else "no entry"
        rows.append(f"<tr><td><b>{_safe(str(name))}</b></td><td class='mono'>{_safe(_num(item.get('price')))}</td>"
                    f"<td class='mono'>{_safe(_num(item.get('floor')))}</td><td class='mono'>{_safe(_num(item.get('ceil')))}</td>"
                    f"<td>{_safe(LEAN_EN.get(str(item.get('lean')), str(item.get('lean') or '–')))}</td><td>{_safe(entry)}</td>"
                    f"<td>{_safe(_when(item.get('ts')))}</td></tr>")
    return ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Coin follow-up</p>"
            "<h2>Coins TIM is following</h2><p class='cc-section__note'>Floor = where buyers held last time, ceiling = where "
            "sellers held. If one breaks, TIM posts an update in the TIM channel.</p></div></div>"
            "<div class='table-wrap pj-table ja-coins'><table><thead><tr><th>Coin</th><th>Last price</th><th>Floor</th>"
            "<th>Ceiling</th><th>TIM's view</th><th>Entry</th><th>Updated</th></tr></thead><tbody>"
            + "".join(rows) + "</tbody></table></div></section>")


def _num(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "–"
    return f"{value:,.2f}" if abs(value) >= 100 else f"{value:.4g}"


def _sniper_rows(sniper: Mapping[str, Any] | None) -> list[tuple[datetime | None, str]]:
    rows = []
    for trade in (sniper or {}).get("trades") or []:
        side = "LONG" if trade.get("dir") == 1 else "SHORT" if trade.get("dir") == -1 else "–"
        end = trade.get("exit_ms")
        moment = datetime.fromtimestamp(end / 1000, tz=timezone.utc) if isinstance(end, (int, float)) else None
        start = trade.get("entry_ms")
        reason = SNIPER_EXIT_EN.get(str(trade.get("reason")), str(trade.get("reason") or "–").lower())
        rows.append((moment, f"<tr><td>{_safe(_when(start / 1000 if isinstance(start, (int, float)) else None))}</td><td>Sniper</td>"
                             f"<td>{ai_trades._side(side)}</td><td><b class='{ai_trades._tone(trade.get('net_r'))}'>"
                             f"{_safe(_r(trade.get('net_r')))}</b></td><td>{_safe(reason)}</td></tr>"))
    return rows


def _closed(active: Mapping[str, Any]) -> str:
    rows = ai_trades.closed_rows(active.get("lagebild"), active.get("gehirn"), active.get("gehirn_v2"))
    try:
        rows += _sniper_rows(active.get("sniper"))
    except Exception:  # noqa: BLE001 - a broken Sniper copy only hides its rows
        pass
    floor = datetime.min.replace(tzinfo=timezone.utc)
    rows = sorted(rows, key=lambda r: r[0] or floor, reverse=True)[:CLOSED_SHOWN]
    table = ("<div class='table-wrap pj-table'><table><thead><tr><th>Opened</th><th>Method</th><th>Side</th><th>Result</th>"
             "<th>Why it ended</th></tr></thead><tbody>" + "".join(r for _, r in rows) + "</tbody></table></div>"
             if rows else "<p class='pj-empty'>No finished trade yet.</p>")
    return ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Finished</p>"
            f"<h2>Latest finished trades</h2><p class='cc-section__note'>All active methods together, newest first "
            f"(latest {CLOSED_SHOWN}). For the trend trade the runner result counts.</p></div></div>{table}</section>")


def page_body(active: Mapping[str, Any], archive: str, now: float | None = None) -> str:
    """Everything below the page title: active methods, running trades, coins, finished trades, archive."""
    now = time.time() if now is None else now
    body = ("<p class='ja-lead'>What TIM is testing right now, on paper. No real money, no orders. Each method is "
            "judged only after enough finished trades (about 30); a few trades say little.</p>"
            "<p class='ja-r'><b>How to read the numbers:</b> R = the amount risked on one trade. "
            "+2 R means it won twice what it risked, −1 R means it lost what it risked. Costs are already taken off.</p>")
    body += ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Active</p>"
             "<h2>Methods running now</h2></div></div>" + methods(active, now) + "</section>")
    body += ai_trades.section(active.get("lagebild"), active.get("gehirn"), active.get("gehirn_v2"), with_closed=False)
    body += ai_trades._guard(_coins_table, active.get("coins")) or ""
    body += ai_trades._guard(_closed, active) or ""
    return body + archive

