"""Orderflow-Lage for the Control Center (tile) and the chart page (section), read-only.

Both read ``DashboardState.orderflow_live`` (src/orderflow/live_state.py). Nothing here computes or trades.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from src.dashboard.cockpit.tiles import Tile, age_seconds, make_tile
from src.dashboard.helpers import _safe
from src.orderflow.live_state import DELAYED_SECONDS

MAX_AGE_SECONDS = 60
LIVE_SECONDS = 2  # TIM's goal from the exchange to the screen; anything older is said, never called live
HREF = "/chart?symbol=BTCUSDT&tf=15m"


def headline(state: Mapping[str, Any] | None) -> str:
    if not state or state.get("stale") or state.get("price") is None:
        return "keine frischen Trades"
    wave = state.get("wave") or {}
    if wave.get("direction") == "keine":
        return "keine klare Welle"
    word = "Käuferwelle" if wave.get("direction") == "auf" else "Verkäuferwelle"
    tail = ", Exhaustion" if wave.get("exhaustion") else ""
    return f"{word} {wave.get('strength', 0)}/3, {wave.get('phase', '')}{tail}"


def freshness(state: Mapping[str, Any], now: datetime) -> str:
    """How old the state is and how old its newest trade is, both at ``now``: the two are different faults."""
    computed, traded = age_seconds(state.get("as_of"), now), age_seconds(state.get("last_trade_at"), now)
    if computed is None or traded is None:
        return "Alter unbekannt"
    goal = "" if max(computed, traded) <= LIVE_SECONDS else f" (Ziel {LIVE_SECONDS} s nicht erreicht)"
    return f"Berechnet vor {computed:.0f} s, letzter Trade vor {traded:.0f} s{goal}"


def tile(state: Mapping[str, Any] | None, now: datetime | None = None) -> Tile:
    now = now or datetime.now(timezone.utc)
    if not state:
        return make_tile("orderflow", "Orderflow", "—", state="unknown", reason="Orderflow-Lage noch nicht geschrieben",
                         source="src/orderflow/live_state.py", href=HREF, now=now)
    quality = state.get("quality") or {}
    traded = age_seconds(state.get("last_trade_at"), now)
    late = traded is None or traded > 2 * DELAYED_SECONDS  # the state itself may be one step old
    status = "WARN" if state.get("stale") or late or quality.get("status", "OK") != "OK" else "PASS"
    reason = str(quality.get("note") or "") or ("letzter Trade nicht mehr frisch" if late else "")
    return make_tile("orderflow", "Orderflow", headline(state), status, reason=reason if status == "WARN" else "", source="Spot-aggTrades live, Perp-Store",
                     as_of=state.get("as_of"), max_age_seconds=MAX_AGE_SECONDS, detail=" ".join(filter(None, (str(state.get("text") or ""), freshness(state, now) + "."))),
                     href=HREF, now=now, extra={"kind": "info", "wave": state.get("wave"), "tempo": state.get("tempo")})


def section(state: Mapping[str, Any] | None, now: datetime | None = None) -> str:
    """Chart page: one short section with the German text and the near levels."""
    if not state:
        return "<section class='cc-section tc-orderflow'><p class='cc-note'>Orderflow-Lage: noch keine Daten.</p></section>"
    rows = "".join(
        f"<tr><td>{_safe(level['name'])}</td><td>{level['price']:.0f}</td><td>{level['distance_pct']:+.2f} %</td>"
        f"<td>{level['bid']:.2f} × {level['ask']:.2f}</td><td>{_safe(level.get('imbalance') or '')}"
        f"{' Absorption' if level.get('absorption') else ''}</td></tr>"
        for level in (state.get("levels") or [])[:5])
    table = (f"<table class='cc-table'><thead><tr><th>Level</th><th>Preis</th><th>Abstand</th><th>Bid × Ask 15m</th><th>Hinweis</th></tr></thead>"
             f"<tbody>{rows}</tbody></table>") if rows else ""
    note = (state.get("quality") or {}).get("note")
    warning = f"<p class='sev sev--warn'>Achtung: {_safe(note)}.</p>" if note else ""
    age = _safe(freshness(state, now or datetime.now(timezone.utc)))
    return (f"<section class='cc-section tc-orderflow'><h2>Orderflow-Lage</h2>{warning}<p>{_safe(state.get('text') or '')}</p>{table}"
            f"<p class='cc-note'>{age}.</p>"
            f"<p class='cc-note'>Live aus den Spot-Trades, alle 10 s; Schwellen sind Startwerte (OF2-Kalibrierung offen). Nur Beschreibung, kein Plan.</p></section>")
