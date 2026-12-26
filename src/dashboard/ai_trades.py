"""TIM AI trades for the paper journal page: the Lagebild trades and the KI-Gehirn trades, each explained in plain
English (why TIM entered, the plan, what happened since, and whether new signals still back the idea).

Read-only view of two plain JSON files (``src.dashboard.lagebild`` and ``src.research_lab.gehirn.papier``); a missing
or broken file only hides its part. Paper only, no orders.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.dashboard import paper_pause
from src.dashboard.helpers import _safe

LOCAL = ZoneInfo("Europe/Berlin")
MAX_FILE_BYTES = 5_000_000
CLOSED_SHOWN = 10
CHECKS_SHOWN = 6
SKIPPED_RUNNING = "schon ein laufender Lagebild-Trade in dieser Richtung"  # older files: a repeat signal stored as skipped

GRADE_EN = {"Tages-/Wochenlinie in der Zone": "a daily or weekly line sits in the zone",
            "starke Zone": "it is a strong zone",
            "Gegenseite mit großen Orders gescheitert": "the other side pushed with big orders there and failed"}
EXIT_EN = {"STOP": "stop hit", "EINSTAND": "stopped at break-even", "ZIEL_2": "target 2 reached", "ZIEL_ZONE": "target zone reached",
           "LAGE_KIPPT": "closed because the trend turned", "ZEIT": "time limit reached", "ZEIT_OHNE_KURS": "time limit (no price)",
           "ZIEL": "target reached", "LUECKE": "data gap, not counted"}
TREND_EN = {"AUF": "up", "AB": "down"}
CSS = (
    ".ai-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:10px}"
    ".ai-card{padding:14px 16px;border:1px solid var(--line);border-left:3px solid var(--blue);border-radius:10px;background:var(--surface)}"
    ".ai-card--short{border-left-color:var(--red)}.ai-card--long{border-left-color:var(--green)}"
    ".ai-card header{display:flex;justify-content:space-between;gap:8px;align-items:center;margin-bottom:8px}"
    ".ai-card h3{margin:12px 0 4px;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}"
    ".ai-card p{margin:0 0 6px;font-size:13px;color:var(--text-soft)}.ai-card ul{margin:0 0 6px;padding-left:18px;font-size:13px}"
    ".ai-card dl{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;margin:0;font-size:13px}.ai-card dt{color:var(--muted)}"
    ".ai-card dd{margin:0;font-family:var(--font-mono)}"
    ".ai-ok{color:var(--green)}.ai-warn{color:var(--red)}.ai-closed{margin-top:16px}"
)


def load(path: Any) -> dict[str, Any] | None:
    """A plain JSON state file, or None when missing, too big or broken."""
    try:
        file = Path(path)
        if file.stat().st_size > MAX_FILE_BYTES:
            return None
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _time(value: Any) -> datetime | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _when(value: Any) -> str:
    moment = _time(value) if value not in (None, "") else None
    return moment.astimezone(LOCAL).strftime("%d %b %H:%M") if moment else "–"


def _price(value: Any) -> str:
    return f"{value:,.2f}" if isinstance(value, (int, float)) else "–"


def _r(value: Any) -> str:
    return f"{value:+.2f} R" if isinstance(value, (int, float)) else "–"


def _tone(value: Any) -> str:
    return "" if not isinstance(value, (int, float)) else "pj-pos" if value > 0.005 else "pj-neg" if value < -0.005 else "pj-flat"


def _side(direction: Any) -> str:
    text = str(direction or "–")
    return f"<span class='pj-dir pj-dir--{_safe(text.lower())}'>{_safe(text)}</span>"


def _zone(zone: Mapping[str, Any] | None) -> str:
    zone = zone or {}
    span = f"{_price(zone.get('low'))} to {_price(zone.get('high'))}"
    labels = ", ".join(str(x) for x in (zone.get("labels") or [])[:3])
    return span + (f" ({labels})" if labels else "")


# --- Lagebild ---------------------------------------------------------------------

def checks(trade: Mapping[str, Any], trades: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Thesis checks of one trade in processing order: older same-side repeat signals first (stored as skipped before the
    thesis check existed, i.e. skip records without a ``these`` field), then its ``these`` list. A skip belongs to the
    latest real trade of its side stored before it, if that trade's runner was still open then."""
    found: list[dict[str, Any]] = []
    owner: Mapping[str, Any] | None = None
    for other in trades:
        if not isinstance(other, Mapping):
            continue
        if other.get("status") != "UEBERSPRUNGEN":
            if (other.get("status") in ("OFFEN", "GESCHLOSSEN") and other.get("richtung") == trade.get("richtung")
                    and _time(other.get("eroeffnet")) and isinstance(other.get("laeufer"), Mapping)
                    and isinstance(other.get("einstieg"), (int, float))):
                owner = other  # only real, readable trades own later skips
            continue
        if owner is not trade or "these" in other or other.get("grund") != SKIPPED_RUNNING or other.get("richtung") != trade.get("richtung"):
            continue
        at, end = _time(other.get("eroeffnet")), _time((trade.get("laeufer") or {}).get("geschlossen"))
        if not at or (end and at > end):
            continue
        found.append({"zeit": other.get("eroeffnet"), "art": "bestaetigt", "richtung": other.get("richtung"),
                      "kurs": other.get("einstieg"), "note": other.get("note"), "gruende": other.get("gruende"), "zone": other.get("zone")})
    own = trade.get("these")
    return found + ([dict(c) for c in own if isinstance(c, Mapping)] if isinstance(own, list) else [])


def _why(trade: Mapping[str, Any]) -> str:
    side = trade.get("richtung")
    word = "down" if side == "SHORT" else "up"
    trend = trade.get("trend") or {}
    parts = []
    for key, name, line in (("tag", "daily", "EMA 20"), ("h4", "4h", "EMA 50")):
        item = trend.get(key) or {}
        if item.get("richtung"):
            ema = f" ({line} at {_price(item.get('ema'))})" if item.get("ema") is not None else ""
            parts.append(f"{name} trend {TREND_EN.get(item['richtung'], str(item['richtung']).lower())}{ema}")
    text = ("Both trends point " + word + ": " + " and ".join(parts) + ".") if parts else f"Daily and 4h trend both point {word}."
    came = (trade.get("besuch") or {}).get("von")
    visit = ("Price came up into the zone " if came == "unten" or (not came and side == "SHORT") else "Price came down into the zone ")
    text += " " + visit + _zone(trade.get("zone")) + (" and was pushed back down." if side == "SHORT" else " and bounced back up.")
    reasons = [GRADE_EN.get(str(g), str(g)) for g in trade.get("gruende") or []]
    if reasons:
        text += f" Grade {trade.get('note') or '–'}: " + " and ".join(reasons) + "."
    return text


def _plan(trade: Mapping[str, Any]) -> str:
    fixed, runner = trade.get("fest") or {}, trade.get("laeufer") or {}
    rest = runner.get("ziel_rest")
    rest_text = (f"lets the rest run to the next big zone at {_price(rest)} or" if rest is not None
                 else "lets the rest run (no big zone far enough away)")
    return (f"<dl><dt>Entry</dt><dd>{_safe(_price(trade.get('einstieg')))}</dd><dt>Stop</dt><dd>{_safe(_price(trade.get('stop')))}</dd>"
            f"<dt>Risk</dt><dd>{_safe(_price(trade.get('risiko')))} = 1 R</dd></dl>"
            "<p>The stop sits beyond the zone's wick (plus 0.1 %), at least 0.25 % away and at least one normal 15-minute swing "
            "of this session, whichever is widest. "
            f"TIM follows two versions side by side: <b>fixed</b> takes half at {_safe(_price((fixed.get('ziele') or [None])[0]))} "
            f"and the rest at {_safe(_price((fixed.get('ziele') or [None, None])[1]))} (max 24 h); "
            f"<b>runner</b> takes a third at {_safe(_price(runner.get('ziel_1_preis')))}, then moves the stop to break-even and "
            f"{_safe(rest_text)} until the trend turns (max 72 h).</p>")


def _leg_line(name: str, leg: Mapping[str, Any], frozen: bool = False) -> str:
    if leg.get("status") == "GESCHLOSSEN":
        return (f"<li>{name}: {_safe(EXIT_EN.get(str(leg.get('grund')), str(leg.get('grund') or '').lower()))} at "
                f"{_safe(_price(leg.get('ausstieg')))}, {_safe(_when(leg.get('geschlossen')))}, "
                f"<b class='{_tone(leg.get('netto_r'))}'>{_safe(_r(leg.get('netto_r')))}</b> after costs</li>")
    if leg.get("ziel_1"):
        return _leg_line_open(name, leg, "half" if name == "Fixed" else "a third", frozen)
    if frozen:
        return f"<li>{name}: open when the pause began, stop {_safe(_price(leg.get('stop_aktiv')))}. Not settled yet, so no result.</li>"
    return f"<li>{name}: running, stop {_safe(_price(leg.get('stop_aktiv')))}</li>"


def _leg_line_open(name: str, leg: Mapping[str, Any], part: str, frozen: bool = False) -> str:
    return (f"<li>{name}: {part} taken {_safe(_when(leg.get('ziel_1')))}; the stop for the rest moved to "
            f"{_safe(_price(leg.get('stop_aktiv')))} (entry{' plus costs' if name == 'Runner' else ''}), {'open when the pause began, not settled yet' if frozen else 'still running'}. "
            "A paper stop is a plan, not a guarantee: a fast move can fill worse.</li>")


def _thesis(trade: Mapping[str, Any], found: list[dict[str, Any]], now: str | None, frozen: bool = False) -> str:
    side = trade.get("richtung")
    same = [c for c in found if c.get("art") == "bestaetigt"]
    against = [c for c in found if c.get("art") == "gegensignal"]
    if frozen:
        verdict = "<p>No verdict during the pause: nobody checks this trade right now.</p>"
    elif not now:
        verdict = "<p>Current trend picture unknown, so no verdict.</p>"
    elif now != side:
        verdict = f"<p class='ai-warn'>Warning: the trend picture is now {_safe(now)}, not {_safe(side)} any more.</p>"
    elif found and found[-1].get("art") == "gegensignal":  # stored in processing order: the last one is the newest
        verdict = (f"<p class='ai-warn'>Careful: the latest signal points against the trade "
                   f"({_safe(_when(found[-1].get('zeit')))}).</p>")
    else:
        verdict = "<p class='ai-ok'>The idea still holds: the trend still points the same way.</p>"
    capped = " (latest checks kept)" if "these" in trade and len(found) >= 50 else ""
    count = (f"<p>Since entry{capped}: {len(same)} new signal(s) in the same direction, {len(against)} against. "
             "A new signal in the same direction is not a second trade; it is a check that the idea still holds."
             + ("" if "trend" in trade else " Signals against this trade were only recorded from 15 Dec on.") + "</p>")
    rows = "".join(
        f"<li>{_safe(_when(c.get('zeit')))}: {'confirms' if c.get('art') == 'bestaetigt' else 'against'}, "
        f"zone {_safe(_zone(c.get('zone')))}, price {_safe(_price(c.get('kurs')))}</li>" for c in found[-CHECKS_SHOWN:])
    shown = min(len(found), CHECKS_SHOWN)
    return verdict + count + (f"<details><summary>Show the latest {shown} check(s)</summary><ul>{rows}</ul></details>" if rows else "")


def _lagebild_card(trade: Mapping[str, Any], trades: list[Mapping[str, Any]], now: str | None) -> str:
    side = str(trade.get("richtung") or "")
    running = trade.get("status") == "OFFEN"
    found = checks(trade, trades)
    since = paper_pause.since()  # nobody follows an open trade during the pause: say so and give no fresh verdict on it
    frozen = running and since is not None
    state = f"paused, not followed since {_when(since)}" if frozen else "running" if running else "closed"
    return (f"<article class='ai-card ai-card--{_safe(side.lower())}'><header>{_side(side)}"
            f"<span class='cc-note'>Market picture · {state} · since {_safe(_when(trade.get('eroeffnet')))}</span></header>"
            f"<h3>Why TIM entered</h3><p>{_safe(_why(trade))}</p>"
            f"<h3>The plan</h3>{_plan(trade)}"
            f"<h3>What happened since</h3><ul>{_leg_line('Fixed', trade.get('fest') or {}, frozen)}{_leg_line('Runner', trade.get('laeufer') or {}, frozen)}</ul>"
            f"<h3>Does the idea still hold?</h3>{_thesis(trade, found, now if running else None, frozen)}</article>")


def _now(state: Mapping[str, Any]) -> str | None:
    if state.get("lage_unbekannt"):  # trend not computable right now: the last picture is old, not current
        return None
    pictures = state.get("bilder") or []
    return pictures[-1].get("lage") if pictures and isinstance(pictures[-1], Mapping) else None


# --- KI-Gehirn --------------------------------------------------------------------

def _ai_leg(trade: Mapping[str, Any]) -> Mapping[str, Any] | None:
    legs = trade.get("beine")
    return next((b for b in legs if isinstance(b, Mapping) and b.get("gruppe") == "KI"), None) if isinstance(legs, list) else None


def _list(items: Any) -> str:
    rows = "".join(f"<li>{_safe(str(x))}</li>" for x in (items or [])[:6])
    return f"<ul>{rows}</ul>" if rows else "<p>–</p>"


def _gehirn_card(trade: Mapping[str, Any], label: str = "AI brain") -> str:
    leg = _ai_leg(trade) or {}
    side = str(leg.get("richtung") or "")
    if leg.get("status") == "OFFEN":
        since = paper_pause.since()
        result = "running" if since is None else f"paused, not followed since {_when(since)}"
    else:
        result = (f"{EXIT_EN.get(str(leg.get('grund')), str(leg.get('grund') or '').lower())} at {_price(leg.get('ende_preis'))}, "
                  f"{_r(leg.get('netto_r'))} after costs")
    sure_text = _sure(trade.get("sicherheit"))
    return (f"<article class='ai-card ai-card--{_safe(side.lower())}'><header>{_side(side)}"
            f"<span class='cc-note'>{_safe(label)} · since {_safe(_when(trade.get('zeit_s')))}{_safe(sure_text)}</span></header>"
            f"<h3>In one sentence (the AI's own words, German)</h3><p>{_safe(str(trade.get('satz') or '–'))}</p>"
            f"<h3>For the trade</h3>{_list(trade.get('dafuer'))}<h3>Against the trade</h3>{_list(trade.get('dagegen'))}"
            f"<h3>The plan</h3><dl><dt>Entry</dt><dd>{_safe(_price(leg.get('einstieg')))}</dd>"
            f"<dt>Stop</dt><dd>{_safe(_price(leg.get('stop')))}</dd><dt>Target</dt><dd>{_safe(_price(leg.get('ziel')))}</dd>"
            f"<dt>Status</dt><dd>{_safe(result)}</dd></dl></article>")


def _sure(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return ""
    return f" · confidence {value * 100:.0f} %" if 0 <= value <= 1 else f" · confidence {value}"


def _latest_view(gehirn: Mapping[str, Any], label: str = "Latest AI view") -> str:
    """The AI's latest judgement at a zone, also when it decided to wait (most of the time)."""
    asked = [q for q in gehirn.get("fragen") or [] if isinstance(q, Mapping) and isinstance(q.get("urteil"), Mapping)
             and (q["urteil"].get("satz") or "").strip()]
    if not asked:
        return ""
    latest = asked[-1]
    view = latest["urteil"]
    decision = {"WARTEN": "wait, no trade"}.get(str(view.get("richtung")), str(view.get("richtung") or "–"))
    zone = latest.get("zone") or []
    where = f"zone {_price(zone[0])} to {_price(zone[1])}" if len(zone) == 2 else "a zone"
    return (f"<article class='ai-card'><header><b>{_safe(label)}</b><span class='cc-note'>{_safe(_when(latest.get('zeit_s')))}"
            f"{_safe(_sure(view.get('sicherheit')))}</span></header>"
            f"<p>At {_safe(where)}, price {_safe(_price(latest.get('kurs')))}. Decision: <b>{_safe(decision)}</b>.</p>"
            f"<h3>In one sentence (the AI's own words, German)</h3><p>{_safe(str(view['satz']))}</p>"
            f"<h3>For</h3>{_list(view.get('dafuer'))}<h3>Against</h3>{_list(view.get('dagegen'))}"
            f"<p class='cc-note'>{len(asked)} zone check(s) so far, {len(gehirn.get('trades') or [])} trade(s).</p></article>")


# --- section ----------------------------------------------------------------------

def _lagebild_row(trade: Mapping[str, Any]) -> tuple[datetime | None, str] | None:
    if trade.get("status") != "GESCHLOSSEN":
        return None
    fixed, runner = trade.get("fest") or {}, trade.get("laeufer") or {}
    return (_time(runner.get("geschlossen") or fixed.get("geschlossen")),
            (f"<tr><td>{_safe(_when(trade.get('eroeffnet')))}</td><td>Market picture</td><td>{_side(trade.get('richtung'))}</td>"
            f"<td>fixed <b class='{_tone(fixed.get('netto_r'))}'>{_safe(_r(fixed.get('netto_r')))}</b> · runner "
            f"<b class='{_tone(runner.get('netto_r'))}'>{_safe(_r(runner.get('netto_r')))}</b></td>"
            f"<td>{_safe(EXIT_EN.get(str(runner.get('grund')), str(runner.get('grund') or '').lower()))}</td></tr>"))


def _gehirn_row(trade: Mapping[str, Any], label: str = "AI brain") -> tuple[datetime | None, str] | None:
    leg = _ai_leg(trade)
    if not leg or leg.get("status") == "OFFEN":
        return None
    return (_time(leg.get("ende_s")),
            (f"<tr><td>{_safe(_when(trade.get('zeit_s')))}</td><td>{_safe(label)}</td><td>{_side(leg.get('richtung'))}</td>"
            f"<td><b class='{_tone(leg.get('netto_r'))}'>{_safe(_r(leg.get('netto_r')))}</b></td>"
            f"<td>{_safe(EXIT_EN.get(str(leg.get('grund')), str(leg.get('grund') or '').lower()))}</td></tr>"))


def _closed_rows(lagebild: Mapping[str, Any], gehirn: Mapping[str, Any],
                 gehirn_v2: Mapping[str, Any] | None = None) -> list[tuple[datetime | None, str]]:
    rows = []
    v2_label = "AI brain · new cards"
    for render, items, label in ((_lagebild_row, lagebild.get("trades"), None),
                                 (_gehirn_row, gehirn.get("trades"), "AI brain" if gehirn_v2 is None else "AI brain · first cards"),
                                 (_gehirn_row, (gehirn_v2 or {}).get("trades"), v2_label)):
        for trade in items if isinstance(items, list) else []:
            try:
                row = (render(trade) if label is None else render(trade, label)) if isinstance(trade, Mapping) else None
            except Exception:  # noqa: BLE001 - one broken record hides only itself
                row = None
            if row:
                rows.append(row)
    floor = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(rows, key=lambda r: r[0] or floor, reverse=True)


def _guard(render: Any, *args: Any) -> Any:
    """One broken record only hides itself, never the whole journal page."""
    try:
        return render(*args)
    except Exception:  # noqa: BLE001 - files come from other processes; a bad field must not break /journal
        return "<p class='pj-empty'>One entry could not be shown (unreadable data).</p>" if render is not _closed_rows else None


def closed_rows(lagebild: Mapping[str, Any] | None, gehirn: Mapping[str, Any] | None,
                gehirn_v2: Mapping[str, Any] | None = None) -> list[tuple[datetime | None, str]]:
    """Finished trades of the market picture and both AI brain tracks as (end time, table row); never raises."""
    try:
        return _closed_rows(lagebild or {}, gehirn or {}, gehirn_v2)
    except Exception:  # noqa: BLE001 - files come from other processes
        return []


def section(lagebild: Mapping[str, Any] | None, gehirn: Mapping[str, Any] | None,
            gehirn_v2: Mapping[str, Any] | None = None, with_closed: bool = True) -> str:
    """The "TIM AI trades" section: running trades explained as cards, then the latest closed ones."""
    try:
        return _section(lagebild, gehirn, gehirn_v2, with_closed)
    except Exception:  # noqa: BLE001 - files come from other processes; never break /journal
        return ("<section class='cc-section'><h2>TIM AI trades</h2>"
                "<p class='pj-empty'>The TIM AI trades could not be read right now.</p></section>")


def _section(lagebild: Mapping[str, Any] | None, gehirn: Mapping[str, Any] | None,
             gehirn_v2: Mapping[str, Any] | None = None, with_closed: bool = True) -> str:
    lagebild, gehirn = lagebild or {}, gehirn or {}
    trades = [t for t in lagebild.get("trades") or [] if isinstance(t, Mapping)]
    now = _now(lagebild)
    cards = [_guard(_lagebild_card, t, trades, now) for t in reversed(trades) if t.get("status") == "OFFEN"]
    tracks = [(gehirn, "AI brain", "Latest AI view")] if gehirn_v2 is None else [
        (gehirn, "AI brain · first cards", "Latest AI view · first cards"), (gehirn_v2, "AI brain · new cards", "Latest AI view · new cards")]
    for state, label, _ in tracks:
        cards += [_guard(_gehirn_card, t, label) for t in reversed(state.get("trades") or [])
                  if isinstance(t, Mapping) and isinstance(_ai_leg(t), Mapping) and _ai_leg(t).get("status") == "OFFEN"]
    for state, _, view in tracks:
        cards.append(_guard(_latest_view, state, view))
    cards = [c for c in cards if c]
    picture = f" Current trend picture: <b>{_safe(now)}</b>." if now and paper_pause.since() is None else ""
    if not with_closed:  # the journal start page (Uzi 16.12.2026): short, plain heading; the methods are explained above
        head = ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>Right now</p>"
                "<h2>Open trades and the AI's latest view</h2><p class='cc-section__note'>Every open trade explained: why TIM "
                "went in, the plan, and whether the idea still holds. Times in Central European time.</p></div></div>")
        body = head + (f"<div class='ai-grid'>{''.join(cards)}</div>" if cards else "<p class='pj-empty'>No trade open right now.</p>")
        return body + "</section>"
    body = ("<section class='cc-section'><div class='cc-section__head'><div><p class='cc-section__eyebrow'>TIM AI</p>"
            "<h2>TIM AI trades</h2><p class='cc-section__note'>The trades TIM's own judgement takes: the <b>market picture</b> "
            "combines daily trend, 4h trend, zones and order flow into one view and lets winners run; the <b>AI brain</b> "
            "weighs every indicator at strong zones. Paper only, no orders. Fill: market picture = last finished 1-minute close, "
            "AI brain = last price when it was asked; costs 0.07 % per side. Times in Central European time."
            f"{picture}</p></div></div>")
    body += f"<div class='ai-grid'>{''.join(cards)}</div>" if cards else "<p class='pj-empty'>No TIM AI trade running right now.</p>"
    closed = (_guard(_closed_rows, lagebild, gehirn, gehirn_v2) or [])[:CLOSED_SHOWN] if with_closed else []
    if closed:
        body += ("<h3 class='pj-label ai-closed'>Latest closed</h3><div class='table-wrap pj-table'><table><thead><tr>"
                 "<th>Opened</th><th>Kind</th><th>Side</th><th>Result</th><th>Why it ended</th></tr></thead><tbody>"
                 + "".join(row for _, row in closed) + "</tbody></table></div>")
    return body + "</section>"
