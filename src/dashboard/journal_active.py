"""The paper journal start page: only the methods TIM is testing right now (Uzi 16.12.2026: "die aktiven Methoden
zeigen, da sind teilweise noch alte"). Old rule journals move to an archive at the bottom.

Read-only view of plain files that other processes write (Lagebild, both KI-Gehirn tracks, a copy of the Sniper
journal from the PS5, the coin follow-up). A missing or broken file only hides its own part. Paper only, no orders.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.dashboard import ai_trades, journal_more
from src.dashboard.helpers import _safe

MAX_FILE_BYTES = 5_000_000
STALE_S = 2 * 3600  # a method that wrote nothing for two hours is shown as "no new data"
SNIPER_OPEN_S = 24 * 3600  # a Sniper signal without a result counts as waiting/running for a day at most
SNIPER_VARIANT = "HAUPT"  # the counted variant of the Sniper live test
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
    ".ja-tests td{vertical-align:top;white-space:normal}.ja-tests td:first-child{min-width:180px}.ja-tests small{display:block;color:var(--muted)}"
    ".ja-bar{display:block;width:120px;height:8px;margin-top:5px;border:0;border-radius:999px;background:var(--surface-soft);"
    "-webkit-appearance:none;appearance:none;overflow:hidden}.ja-bar::-webkit-progress-bar{background:var(--surface-soft)}"
    ".ja-bar::-webkit-progress-value{background:var(--green)}.ja-bar::-moz-progress-bar{background:var(--green)}"
    ".ja-bt{margin:6px 0 0;padding:0;list-style:none}.ja-bt li{padding:7px 0;border-top:1px solid var(--line);font-size:14px;"
    "color:var(--text-soft);line-height:1.45}.ja-bt b{display:inline-block;min-width:68px;font:700 13px var(--font-mono);color:var(--text)}"
    ".ja-bt small{color:var(--muted);margin-left:6px}"
    ".ja-open{align-self:flex-start;margin-top:4px;font-weight:650}.ja-one{grid-template-columns:minmax(0,520px)}"
    ".ja-switch{margin-bottom:22px}"
    ".ai-card details{margin-top:6px}.ai-card summary{cursor:pointer;color:var(--muted);font-size:12px}"
    "@media(max-width:640px){.ja-grid{grid-template-columns:1fr}.ja-num strong{font-size:19px}"
    ".ja-tests table{min-width:0}.ja-tests thead{display:none}.ja-tests tr{display:block;padding:10px 0;border-bottom:1px solid var(--line)}"
    ".ja-tests td{display:block;border:0;padding:3px 14px}.ja-tests td:first-child{min-width:0}}"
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
        except (ValueError, RecursionError):  # broken or absurdly nested line: skip it
            continue
        if not isinstance(row, dict) or row.get("variant") != SNIPER_VARIANT:
            continue
        at = _number(row.get("at_ms"), MAX_MS)
        if at is not None:
            last_ms = max(last_ms or at, at)
        if row.get("kind") == "signal" and isinstance(row.get("hash"), str) and at is not None:
            pending[row["hash"]] = at / 1000
        elif row.get("kind") == "ergebnis":
            pending.pop(str(row.get("signal_hash")), None)
            trade = row.get("trade")
            if isinstance(trade, dict) and _number(trade.get("net_r")) is not None:
                legs = trade.get("legs") if isinstance(trade.get("legs"), list) else []
                reason = legs[-1][0] if legs and isinstance(legs[-1], list) and legs[-1] else None
                trades.append({"setup": str(row.get("setup") or "")[:12], "dir": trade.get("dir"), "entry_ms": _number(trade.get("entry_ms"), MAX_MS),
                               "exit_ms": _number(trade.get("exit_ms"), MAX_MS),
                               "net_r": _number(trade["net_r"]), "reason": reason})
    return {"trades": trades, "pending": sorted(pending.values()), "last_s": last_ms / 1000 if last_ms else None, "_seen": seen}


def sniper_rule(trades: Any) -> list[dict[str, Any]]:
    """The live test's own abort rule, counted per setup as its plan says (S47_LIVE_PAPIER_PLAN: from 75 trades, mean
    below -0.2 R and upper 95 % bound below 0). The page used to print the rule as a sentence beside one summed number of
    all setups (review 26.12.2026); here a program checks it. ``stopped_at`` is the first count at which it held."""
    from src.research_lab.studies.s47_live import ABORT_MEAN, ABORT_N, TARGET_N

    by_setup: dict[str, list[tuple[float, float]]] = {}
    for trade in trades or []:
        value = _number(trade.get("net_r")) if isinstance(trade, Mapping) else None
        if value is not None:
            by_setup.setdefault(str(trade.get("setup") or ""), []).append((_number(trade.get("exit_ms"), MAX_MS) or 0.0, value))
    out = []
    for setup in sorted(by_setup):
        net = [v for _, v in sorted(by_setup[setup], key=lambda item: item[0])]
        stopped_at, total, squares = None, 0.0, 0.0
        for n, value in enumerate(net, 1):
            total += value
            squares += value * value
            if n >= ABORT_N and stopped_at is None:
                mean = total / n
                sd = math.sqrt(max(squares - n * mean * mean, 0.0) / (n - 1))
                if mean < ABORT_MEAN and mean + 1.96 * sd / math.sqrt(n) < 0:
                    stopped_at = n
        out.append({"setup": setup, "n": len(net), "mean": total / len(net), "sum": total, "stopped_at": stopped_at,
                    "abort_n": ABORT_N, "abort_mean": ABORT_MEAN, "target": TARGET_N})
    return out


def _rule_text(rule: list[dict[str, Any]]) -> str:
    """One plain line per setup: how many trades count and where the abort rule stands."""
    parts = []
    for row in rule:
        name = f"Setup {row['setup']}" if row["setup"] else "Setup not named"
        state = (f"stopped by its rule at {row['stopped_at']} trades" if row["stopped_at"] else
                 f"rule checks from {row['abort_n']}" if row["n"] < row["abort_n"] else "rule checked, not met")
        parts.append(f"{name}: {row['n']} trade{'s' if row['n'] != 1 else ''}, {_r(row['mean'])} each, {state}")
    return "; ".join(parts)


def _since(paused: Any) -> str:
    stamp = _epoch(paused) if paused is not None and paused is not True else None
    return f"Paused since {_when(stamp)}" if stamp is not None else "Paused"


# --- helpers --------------------------------------------------------------------------

MAX_R, MAX_MS = 1e6, 1e13  # anything beyond is a broken value, not a trade (1e13 ms is the year 2286)


def _number(value: Any, limit: float = MAX_R) -> float | None:
    """A real, finite number within +-limit (no bool, no absurdly large value), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and abs(number) <= limit else None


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


def _status(open_count: int, seen: Any, now: float, waiting: str = "Watching, no trade open", paused: Any = None) -> str:
    if paused:  # Uzi's pause (22.12.2026): nothing runs, so nothing may read "running" or "waiting"
        left = f" · {open_count} trade{'s' if open_count != 1 else ''} left open, outcome not tracked" if open_count else ""
        return _pill("none", _since(paused) + left)
    seen_s = _epoch(seen) if seen is not None else None
    if seen_s is not None and now - seen_s > STALE_S:
        return _pill("stale", f"No new data since {_when(seen_s)}")
    if open_count:
        return _pill("run", f"{open_count} trade{'s' if open_count != 1 else ''} open")
    return _pill("wait", waiting)


def _card(title: str, what: str, status: str, numbers: str, foot: str = "") -> str:
    key = next((k for k, t, _ in METHODS if t == title), None)
    link = f"<a class='ja-open' href='{method_href(key)}'>Open journal →</a>" if key else ""
    return (f"<article class='ja-m'><h3>{_safe(title)}</h3>{status}<p>{_safe(what)}</p>"
            + (f"<small>{foot}</small>" if foot else "") + numbers + link + "</article>")


# --- one journal per strategy (Uzi 16.12.2026: "die Strategien haben alle eigene Journale ... bitte alles einmal
# sortieren") -----------------------------------------------------------------------------------------------------

METHODS = (  # journal key, title (as on its card), the state it reads
    ("trend", "Market picture", "lagebild"),
    ("ai-first", "AI brain · first cards", "gehirn"),
    ("ai-new", "AI brain · new cards", "gehirn_v2"),
    ("sniper", "Sniper", "sniper"),
    ("coins", "Coin follow-up", "coins"),
)
METHOD_KEYS = tuple(key for key, _, _ in METHODS)
ALL_SHOWN = 300  # finished trades listed on one strategy's journal


def method_href(key: str) -> str:
    return f"/journal?rule={key}"


def _switcher(shown: str | None) -> str:
    links = "".join(f"<a href='{method_href(key)}' class='pj-tab{' pj-tab--active' if key == shown else ''}'"
                    + (" aria-current='page'" if key == shown else "") + f"><b>{_safe(title)}</b></a>" for key, title, _ in METHODS)
    first = "<a href='/journal' class='pj-tab'><b>← All strategies</b></a>" if shown else ""
    return f"<p class='pj-label'>Open one journal</p><nav class='pj-tabs pj-tabs--small ja-switch' aria-label='Strategy'>{first}{links}</nav>"


def _finished(rows: list[tuple[datetime | None, str]], note: str) -> str:
    floor = datetime.min.replace(tzinfo=timezone.utc)
    rows = sorted(rows, key=lambda r: r[0] or floor, reverse=True)
    shown = rows[:ALL_SHOWN]
    table = ("<div class='table-wrap pj-table'><table><thead><tr><th>Opened</th><th>Strategy</th><th>Side</th><th>Result</th>"
             "<th>Why it ended</th></tr></thead><tbody>" + "".join(r for _, r in shown) + "</tbody></table></div>"
             if shown else "<p class='pj-empty'>No finished trade yet.</p>")
    more = f" Latest {ALL_SHOWN} of {len(rows)}." if len(rows) > ALL_SHOWN else ""
    return ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Journal</p>"
            f"<h2>All finished trades ({len(rows)})</h2><p class='cc-section__note'>{_safe(note)} Newest first, Central "
            f"European time.{_safe(more)}</p></div></div>{table}</section>")


def _rows(render: Any, items: Any, *args: Any) -> list[tuple[datetime | None, str]]:
    out = []
    for item in items if isinstance(items, list) else []:
        try:
            row = render(item, *args) if isinstance(item, Mapping) else None
        except Exception:  # noqa: BLE001 - one broken record hides only itself
            row = None
        if row:
            out.append(row)
    return out


def _open_section(title: str, cards: list[str], empty: str) -> str:
    cards = [c for c in cards if c]
    inner = f"<div class='ai-grid'>{''.join(cards)}</div>" if cards else f"<p class='pj-empty'>{_safe(empty)}</p>"
    return ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Right now</p>"
            f"<h2>{_safe(title)}</h2></div></div>{inner}</section>")


def _method_parts(key: str, state: Mapping[str, Any] | None) -> str:
    state = state or {}
    if key == "trend":
        trades = [t for t in state.get("trades") or [] if isinstance(t, Mapping)]
        now = ai_trades._now(state)
        cards = [ai_trades._guard(ai_trades._lagebild_card, t, trades, now) for t in reversed(trades) if t.get("status") == "OFFEN"]
        return (_open_section("Open trades, explained", cards, "No trade open right now.")
                + _finished(_rows(ai_trades._lagebild_row, trades),
                            "Every trade has two exits side by side: fixed (half at 1.5 R, rest at 3 R) and runner (a third at "
                            "1.5 R, the rest runs with the trend). The runner result is the one that counts."))
    if key in ("ai-first", "ai-new"):
        label = "AI brain · first cards" if key == "ai-first" else "AI brain · new cards"
        trades = [t for t in state.get("trades") or [] if isinstance(t, Mapping)]
        cards = [ai_trades._guard(ai_trades._gehirn_card, t, label) for t in reversed(trades)
                 if isinstance(ai_trades._ai_leg(t), Mapping) and ai_trades._ai_leg(t).get("status") == "OFFEN"]
        cards.append(ai_trades._guard(ai_trades._latest_view, state, "Latest AI view"))
        return (_open_section("Open trades and the AI's latest view", cards, "No trade open right now.")
                + _finished(_rows(_ai_row, trades, label),
                            "Only the AI's own trades; the coin-flip twin is counted on the card above, not here."))
    if key == "sniper":
        return _finished(_rows_sniper(state), "Only the counted version of the Sniper live test.")
    return ai_trades._guard(_coins_table, state) or "<p class='pj-empty'>No coin followed right now.</p>"


def _rows_sniper(state: Mapping[str, Any]) -> list[tuple[datetime | None, str]]:
    return _sniper_rows(state)  # every row guards itself


def _ai_row(trade: Mapping[str, Any], label: str) -> tuple[datetime | None, str] | None:
    """Only finished AI trades with a result: exactly what the card counts."""
    leg = ai_trades._ai_leg(trade)
    value = (leg or {}).get("netto_r")
    if not leg or leg.get("status") == "OFFEN" or _number(value) is None:
        return None
    return ai_trades._gehirn_row(trade, label)


def method_body(key: str, active: Mapping[str, Any], now: float | None = None) -> str:
    """One strategy's own journal: its card (status and result), its open trades and all its finished trades."""
    now = time.time() if now is None else now
    data_key = next(d for k, _, d in METHODS if k == key)
    paused = active.get("paused")
    card = {"trend": lambda: _lagebild_card(active.get("lagebild"), now, paused),
            "ai-first": lambda: _gehirn_card(active.get("gehirn"), now, *_AI_TEXT["ai-first"], paused=paused),
            "ai-new": lambda: _gehirn_card(active.get("gehirn_v2"), now, *_AI_TEXT["ai-new"], paused=paused),
            "sniper": lambda: _sniper_card(active.get("sniper"), now, paused),
            "coins": lambda: _coins_card(active.get("coins"), now, paused)}[key]
    body = _switcher(key) + f"<div class='ja-grid ja-one'>{ai_trades._guard(card)}</div>"
    body += ai_trades._guard(_method_parts, key, active.get(data_key)) or ""
    return body.encode("utf-8", "replace").decode("utf-8")  # a broken character in a file must not break the page


def _missing(title: str, what: str) -> str:
    return _card(title, what, _pill("none", "No data on this computer"), _numbers(0, None))


# --- the five active methods ---------------------------------------------------------

def _lagebild_card(state: Mapping[str, Any] | None, now: float, paused: Any = None) -> str:
    title, what = ("Market picture", "Only trades in the direction of the daily and 4-hour trend, at a strong price zone. "
                   "Takes some profit early and lets the rest run. On the chart: tick \"Market picture trades\".")
    if not state:
        return _missing(title, what)
    trades = [t for t in state.get("trades") or [] if isinstance(t, Mapping)]
    running = sum(t.get("status") == "OFFEN" for t in trades)
    closed = [t for t in trades if t.get("status") == "GESCHLOSSEN"]
    values = [(t.get("laeufer") or {}).get("netto_r") for t in closed]
    total = sum(v for v in values if isinstance(v, (int, float)))
    picture = ai_trades._now(state)
    foot = f"TIM's trend picture right now: <b>{_safe(picture)}</b>." if picture and not paused else ""
    return _card(title, what, _status(running, state.get("updated_at") or state.get("_seen"), now, paused=paused), _numbers(len(closed), total), foot)


def _gehirn_card(state: Mapping[str, Any] | None, now: float, title: str, what: str, paused: Any = None) -> str:
    if not state:
        return _missing(title, what)
    legs = [ai_trades._ai_leg(t) for t in state.get("trades") or [] if isinstance(t, Mapping)]
    legs = [leg for leg in legs if isinstance(leg, Mapping)]
    running = sum(leg.get("status") == "OFFEN" for leg in legs)
    closed = [leg.get("netto_r") for leg in legs if leg.get("status") != "OFFEN" and _number(leg.get("netto_r")) is not None]
    asked = [q for q in state.get("fragen") or [] if isinstance(q, Mapping)]
    twin = [b.get("netto_r") for t in state.get("trades") or [] if isinstance(t, Mapping) and isinstance(t.get("beine"), list)
            for b in t["beine"] if isinstance(b, Mapping) and b.get("gruppe") == "ZUFALL" and _number(b.get("netto_r")) is not None]
    foot = f"Asked at {len(asked)} zone{'s' if len(asked) != 1 else ''} so far."
    if twin:
        foot += f" A coin-flip twin trading the same moments: {_safe(_r(sum(twin)))}."
    return _card(title, what, _status(running, state.get("_seen"), now, "Watching, mostly waits", paused=paused), _numbers(len(closed), sum(closed)), foot)


def _sniper_card(state: Mapping[str, Any] | None, now: float, paused: Any = None) -> str:
    title, what = ("Sniper", "Waits with a limit order at the edge of yesterday's price range and buys or sells only "
                   "if price comes back there. Runs on the second computer.")
    if not state:
        return _missing(title, what)
    trades = state.get("trades") or []
    pending = [p for p in state.get("pending") or [] if now - p < SNIPER_OPEN_S]
    foot = f"Last signal {_safe(_when(state.get('last_s')))}." if state.get("last_s") else ""
    rule = sniper_rule(trades)
    if rule:
        foot += f" Counted per setup. {_safe(_rule_text(rule))}."
    stopped = [row for row in rule if row["stopped_at"]]
    status = _pill("stale", "Stopped by its own rule" + ("" if len(stopped) == len(rule) else f" in {len(stopped)} of {len(rule)} setups")) if stopped else \
        _status(len(pending), None, now, paused=paused) if paused else \
        _status(0, state.get("_seen"), now, "Waiting for price") if not pending else (
        _status(0, state.get("_seen"), now) if state.get("_seen") and now - state["_seen"] > STALE_S
        else _pill("run", f"{len(pending)} order{'s' if len(pending) != 1 else ''} waiting or running"))
    return _card(title, what, status, _numbers(len(trades), sum(t["net_r"] for t in trades)), foot)


def _coins_card(coins: Mapping[str, Any] | None, now: float, paused: Any = None) -> str:
    title, what = ("Coin follow-up", "Every coin TIM analysed for the group is watched further: TIM reports when a floor "
                   "or ceiling breaks and says if there is an entry or not.")
    if not coins:
        return _missing(title, what)
    items = {k: v for k, v in coins.items() if isinstance(v, Mapping) and not str(k).startswith("_")}
    papers = sum(bool(v.get("paper")) for v in items.values())
    latest = max((v.get("ts") for v in items.values() if isinstance(v.get("ts"), (int, float))), default=None)
    status = _status(papers, None, now, paused=paused) if paused else _pill("run", f"{papers} paper short{'s' if papers != 1 else ''} open") if papers else _pill("wait", f"Following {len(items)} coin{'s' if len(items) != 1 else ''}, no entry")
    numbers = (f"<div class='ja-num'><strong>{len(items)}</strong><span>coin{'s' if len(items) != 1 else ''} followed"
               f"{' · last update ' + _safe(_when(latest)) if latest else ''}</span></div>")
    return _card(title, what, status, numbers)


_AI_TEXT = {
    "ai-first": ("AI brain · first cards", ("An AI looks at all of TIM's indicators at a strong zone and decides: long, "
                                            "short or wait. Uses the first 9 strategy cards. On the chart: tick \"AI brain trades\".")),
    "ai-new": ("AI brain · new cards", ("Same AI, but with 20 new strategy cards from the course material (since 15 "
                                        "Dec, 23:28). Counted on its own, so both can be compared. On the chart: tick \"AI brain trades\".")),
}


def methods(active: Mapping[str, Any], now: float) -> str:
    paused = active.get("paused")
    parts = [
        (_lagebild_card, (active.get("lagebild"), now, paused)),
        (_gehirn_card, (active.get("gehirn"), now, *_AI_TEXT["ai-first"], paused)),
        (_gehirn_card, (active.get("gehirn_v2"), now, *_AI_TEXT["ai-new"], paused)),
        (_sniper_card, (active.get("sniper"), now, paused)),
        (_coins_card, (active.get("coins"), now, paused)),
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
    return _rows(_sniper_row, (sniper or {}).get("trades"))


def _sniper_row(trade: Mapping[str, Any]) -> tuple[datetime | None, str]:
    side = "LONG" if trade.get("dir") == 1 else "SHORT" if trade.get("dir") == -1 else "–"
    end, start = _number(trade.get("exit_ms"), MAX_MS), _number(trade.get("entry_ms"), MAX_MS)
    moment = ai_trades._time(end / 1000) if end is not None else None
    reason = SNIPER_EXIT_EN.get(str(trade.get("reason")), str(trade.get("reason") or "–").lower())
    return (moment, (f"<tr><td>{_safe(_when(start / 1000 if start is not None else None))}</td><td>Sniper</td>"
                     f"<td>{ai_trades._side(side)}</td><td><b class='{ai_trades._tone(trade.get('net_r'))}'>"
                     f"{_safe(_r(trade.get('net_r')))}</b></td><td>{_safe(reason)}</td></tr>"))


def _contents(more: str, archive: str, tests: str, backtests: str, paused: Any = None) -> str:
    """Table of contents (Uzi 17.12.2026: paper trades, studies, live tests and shadows, all sorted in one place).
    Only parts that are really on the page get a link."""
    items = [("running", "1 · Strategies paused" if paused else "1 · Strategies running now",
              f"{len(METHODS)} strategies, each with its own journal of paper trades")]
    if "id='more'" in more:
        items.append(("more", "2 · More paper trading", "Further paper systems, running on the side or stopped, each with its own journal"))
    if "id='earlier'" in archive:
        items.append(("earlier", "3 · Earlier strategies", "TIM's first rule plans, each with its own journal of paper trades"))
    if "id='tests'" in tests:
        items.append(("tests", "4 · Live and shadow tests", "Tests collecting trades until their verdict"))
    if "id='backtests'" in backtests:
        items.append(("backtests", "5 · Finished studies", "Every idea tested on past prices, one line each"))
    links = "".join(f"<a href='#{anchor}' class='pj-tab'><b>{_safe(title)}</b><small>{_safe(text)}</small></a>" for anchor, title, text in items)
    return f"<p class='pj-label'>Everything TIM tests or has tested, sorted</p><nav class='pj-tabs ja-switch' aria-label='Contents'>{links}</nav>"


def page_body(active: Mapping[str, Any], archive: str, now: float | None = None) -> str:
    """Everything below the page title: active methods, running trades, coins, finished trades, archive."""
    now = time.time() if now is None else now
    body = ("<p class='ja-lead'>What TIM is testing right now, on paper. No real money, no orders. Each method is "
            "judged only after enough finished trades (about 30); a few trades say little.</p>"
            "<p class='ja-r'><b>How to read the numbers:</b> R = the amount risked on one trade. "
            "+2 R means it won twice what it risked, −1 R means it lost what it risked. Costs are already taken off, so a "
            "stopped trade ends below −1 R: its loss plus fees and slippage.</p>")
    tests = ai_trades._guard(_running_tests, active) or ""
    backtests = ai_trades._guard(_backtests, active.get("logbook")) or ""
    more = ai_trades._guard(journal_more.section, active.get("more"), bool(active.get("owner"))) or ""
    paused = active.get("paused")
    body += _contents(more, archive, tests, backtests, paused)
    if paused:  # review 26.12.2026: paused strategies stood under "running now"
        body += (f"<p class='ja-banner'><b>Paper trading is paused.</b> {_safe(_since(paused))} no strategy on this page opens, "
                 "follows or closes a trade. The numbers show the state at the pause. Trades that were open then are not "
                 "tracked: their outcome is unknown until they are replayed.</p>")
    body += ("<section class='cc-section' id='running'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>"
             + ("1 · Paused" if paused else "1 · Active") + "</p><h2>"
             + ("Strategies paused" if paused else "Strategies running now") + "</h2><p class='cc-section__note'>Each strategy keeps its own journal with all its "
             "trades: tap <b>Open journal</b> on its card. The names are the same as the tick boxes on the chart.</p></div></div>"
             + _switcher(None) + methods(active, now) + "</section>")
    body += ai_trades.section(active.get("lagebild"), active.get("gehirn"), active.get("gehirn_v2"), with_closed=False, paused=bool(paused))
    body += more + archive + tests + backtests
    return body.encode("utf-8", "replace").decode("utf-8")  # broken characters never break the page



# --- studies: tests running now and backtests done (Uzi 16.12.2026: "aktuelle Live-Studien, Schatten und alle gemachten
# Backtests") -------------------------------------------------------------------------------------------------------

REPO = Path(__file__).resolve().parents[2]  # TIM-live on the Mac: data/journal and the logbook live here
LOGBOOK = Path("docs/research_lab/LOGBUCH.json")
SNIPER_TARGET = 150  # S47 live plan: verdict after 150 trades
GEHIRN_TARGET = 30  # src/research_lab/gehirn/papier.py URTEIL_AB
NEWS_SHADOW_CHECK = "24 Jan 2027"
SHADOW_EN = {
    "ausstieg_laeufer": ("Runner instead of fixed target", "Lets the last part of a 1-hour plan run instead of selling at target 3."),
    "stop_15m": ("Tighter / wider stop", "Same 15-minute plans, once with a tighter and once with a wider stop."),
    "einstieg_frueh": ("Early entry", "Enters when a move runs out of steam at a zone, before TIM's usual zone check."),
    "pullback": ("Pullback with the trend", "Buys dips in an uptrend and sells bounces in a downtrend."),
    "lagebild": ("Market picture runner", "The market picture trade's last part runs to the next big zone instead of a fixed 1.5 / 3 R."),
    "lsob": ("Liquidity sweep + order block", "A popular indicator idea: price grabs stops, then returns to a big order area."),
    "setup_fav": ("False breakout at yesterday's edge", "Price breaks yesterday's high or low, fails and comes back."),
    "setup_aar": ("Breakout with retest", "Price breaks a level, comes back to test it and goes on."),
}
STATUS_EN = {"SAMMELT": ("wait", "Collecting"), "URTEIL_FAELLIG": ("run", "Verdict due, being checked"),
             "URTEIL_DA": ("run", "Verdict in"), "BEENDET": ("none", "Stopped early"), "FEHLER": ("stale", "File unreadable")}
STOP_RESULT_EN = {"BESSER": "better", "SCHLECHTER": "worse", "GLEICH": "no difference"}
BACKTEST_GROUPS = (
    ("confirmed", "Confirmed", "True, but they describe the market. Neither is a trade rule.", True),
    ("failed", "Failed", "Tested on old data and lost money after costs, or did not beat chance.", False),
    ("not_testable", "Could not be tested", "Too few cases in the old data to judge.", False),
    ("aborted", "Stopped", "Ended before a result.", False),
)


def load_logbook(path: Any) -> list[dict[str, Any]] | None:
    data = load_json(path)
    entries = (data or {}).get("entries")
    return [e for e in entries if isinstance(e, Mapping)] if isinstance(entries, list) else None


def load_shadows(root: Any) -> list[dict[str, Any]] | None:
    from src.research_lab.workshop import lernschleife
    return lernschleife.collect(Path(root))


def _pairs(state: Mapping[str, Any] | None) -> int | None:
    """Finished AI trades of a KI-Gehirn track (each with its coin-flip twin)."""
    if not state:
        return None
    legs = [ai_trades._ai_leg(t) for t in state.get("trades") or [] if isinstance(t, Mapping)]
    return sum(1 for leg in legs if isinstance(leg, Mapping) and leg.get("status") != "OFFEN")


def _progress(n: int, target: int) -> str:
    return (f"<span class='mono'>{n} / {target}</span>"
            f"<progress class='ja-bar' max='{target}' value='{min(n, target)}'>{n} / {target}</progress>")


def _test_row(name: str, what: str, progress: str, status: str, note: str = "") -> str:
    return (f"<tr><td><b>{_safe(name)}</b>{f'<small>{_safe(what)}</small>' if what else ''}</td><td>{progress}</td><td>{status}"
            + (f"<small>{_safe(note)}</small>" if note else "") + "</td></tr>")


def _shadow_row(fam: Mapping[str, Any], paused: Any = None) -> str:
    key = str(fam.get("key") or "")
    name, what = SHADOW_EN.get(key, (key.replace("_", " ").capitalize() or "Shadow test", ""))
    kind, label = STATUS_EN.get(str(fam.get("status")), ("none", str(fam.get("status") or "–")))
    note = ""
    numbers = fam.get("numbers") if fam.get("status") == "URTEIL_DA" else None
    if key == "stop_15m" and isinstance(numbers, Mapping):
        parts = [f"{'tighter' if n == 'STOP_ENG' else 'wider'} stop {STOP_RESULT_EN.get(str(v.get('ergebnis')), str(v.get('ergebnis')).lower())}"
                 for n, v in numbers.items() if isinstance(v, Mapping)]
        note = ", ".join(parts)
    target = fam.get("target")
    progress = _progress(int(fam.get("n") or 0), int(target)) if isinstance(target, int) and target > 0 else "–"
    if paused and fam.get("status") == "SAMMELT":
        kind, label = "none", _since(paused)
    return _test_row(name, what, progress, _pill(kind, label), note)


def _running_tests(active: Mapping[str, Any]) -> str:
    rows = []
    sniper, paused = active.get("sniper"), active.get("paused")
    if sniper:
        rule = sniper_rule(sniper.get("trades"))
        most = max((row["n"] for row in rule), default=0)  # the verdict is per setup, so the bar shows the furthest one
        stopped = any(row["stopped_at"] for row in rule)
        pill = _pill("stale", "Stopped by its own rule") if stopped else _pill("none", _since(paused)) if paused else _pill("wait", "Collecting")
        rows.append(_test_row("Sniper live test", "Range-edge entries on live prices (second computer).",
                              _progress(most, SNIPER_TARGET), pill,
                              "A setup stops early if it loses more than 0.2 R per trade after 75 of its own trades. "
                              + (_rule_text(rule) + "." if rule else "")))
    for key, name in (("gehirn", "AI brain · first cards"), ("gehirn_v2", "AI brain · new cards")):
        n = _pairs(active.get(key))
        if n is not None:
            due = n >= GEHIRN_TARGET
            rows.append(_test_row(name, "Each AI trade against a coin-flip twin at the same moment.",
                                  _progress(n, GEHIRN_TARGET), _pill("run", "Verdict due") if due else
                                  _pill("none", _since(paused)) if paused else _pill("wait", "Collecting")))
    for fam in active.get("shadows") or []:
        if isinstance(fam, Mapping):
            rows.append(ai_trades._guard(_shadow_row, fam, paused) or "")
    rows.append(_test_row("News pause", "Would TIM do better by not trading around big news? Written down only, slows nothing.",
                          "–", _pill("none", _since(paused)) if paused else _pill("wait", f"Check planned for {NEWS_SHADOW_CHECK}")))
    return ("<section class='cc-section' id='tests'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>4 · Tests</p>"
            f"<h2>Live and shadow tests {'paused' if paused else 'running now'}</h2><p class='cc-section__note'>A shadow test runs a changed rule next to "
            "the real one, on the same moments, on paper. Results are shown only once a test reaches its target number: "
            "looking at half-finished numbers every day tricks you into trusting luck.</p></div></div>"
            "<div class='table-wrap pj-table ja-tests'><table><thead><tr><th>Test</th><th>Progress</th><th>Status</th></tr>"
            "</thead><tbody>" + "".join(rows) + "</tbody></table></div></section>")


def _month(value: Any) -> str:
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").strftime("%b %Y")
    except ValueError:
        return ""


def _backtests(logbook: list[Mapping[str, Any]] | None) -> str:
    if not logbook:
        return ""
    groups = []
    total = 0
    for status, title, note, open_ in BACKTEST_GROUPS:
        items = [e for e in logbook if e.get("status") == status]
        if not items:
            continue
        total += len(items)
        lines = "".join(f"<li><b>{_safe(str(e.get('id') or ''))}</b>{_safe(str(e.get('verdict_en') or e.get('title') or ''))}"
                        f"<small>{_safe(_month(e.get('started')))}</small></li>" for e in items)
        groups.append(f"<details class='pj-more'{' open' if open_ else ''}><summary>{_safe(title)} <small>({len(items)})</small>"
                      f"</summary><div class='pj-more__body'><p>{_safe(note)}</p><ul class='ja-bt'>{lines}</ul></div></details>")
    failed = sum(1 for e in logbook if e.get("status") == "failed")
    return ("<section class='cc-section' id='backtests'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>5 · Finished studies</p>"
            f"<h2>All backtests done ({total})</h2><p class='cc-section__note'>Every idea TIM tested on past prices, one line "
            f"each, newest first. {failed} failed. <b>So far no trade rule has a proven edge</b>; new ideas are only "
            "tested forward, on paper.</p></div></div>" + "".join(groups) + "</section>")
