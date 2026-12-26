"""One stand per market (Uzi 26.12.2026, package 2 of the self-learning plan).

The reviews of 26.12.2026 found six places that each said something else about BTC, with no word on which timeframe
leads and when the statement was made. This module writes one line from the market read (``market_desk.verdict``, rules
unchanged) and every page shows the same line: status of the open idea, the leading timeframe, what the other voices
say as context, and the time of the read. A page's own statement stays, named as context of its own timeframe.
No new rule and no vote of its own: the lean is the one the market read already computes.
"""
from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from src.dashboard import market_desk as md

BERLIN = ZoneInfo("Europe/Berlin")
STATUS = {"wait": ("Beobachten", "Watching"), "at_level": ("An der Marke", "At the level"),
          "target_done": ("Ziel erreicht, Idee erledigt", "Target reached, idea done"), None: ("Keine offene Idee", "No open idea")}
SIDE = {-1: ("runter", "down"), 1: ("hoch", "up"), 0: ("ohne Richtung", "no direction")}
LEAN = {"short": ("Short-Neigung", "short lean"), "long": ("Long-Neigung", "long lean"), "neutral": ("keine Neigung", "no lean")}
STRENGTH = {"strong": (" (klar)", " (clear)"), "weak": (" (schwach)", " (weak)"), "none": ("", "")}
CONTEXT = {"value": ("fairer Preis", "fair price"), "flow": ("Orderflow", "order flow"), "usd": ("Dollar-Seite", "dollar side")}


def build(desk: Mapping[str, Any] | None, now: float | None = None) -> dict[str, Any] | None:
    """The stand of the market the desk was computed for; None while there is no read."""
    verdict = md.verdict(desk)
    if not desk or not verdict:
        return None
    votes, trade = verdict["votes"], verdict["trade"]
    try:
        made = datetime.fromisoformat(str(desk["generated_at"])).timestamp()
    except (TypeError, ValueError):
        made = None
    return {"market": str(desk.get("symbol") or "BTCUSDT").removesuffix("USDT"), "status": verdict["status"],
            "lean": verdict["lean"], "strength": verdict["strength"],
            "lead": {"tf": desk["price_read"]["tf"], "side": votes["structure"]},
            "context": {key: votes[key] for key in CONTEXT},
            "idea": {"side": trade["side"], "level": trade["level"], "target": trade.get("target")} if trade else None,
            "made": made, "old_since": md.stale_since(desk, now)}


def text(stand: Mapping[str, Any], lang: str = "en") -> str:
    """The one line, the same words on every page."""
    n = 0 if lang == "de" else 1
    lead, context = stand["lead"], stand["context"]
    voices = ", ".join(f"{CONTEXT[key][n]} {SIDE[vote][n]}" for key, vote in context.items())
    idea = stand["idea"]
    plan = ""
    if idea:
        side = "Short" if idea["side"] == "short" else "Long"
        target = f", {'Ziel' if n == 0 else 'target'} {md._k(idea['target'])}" if idea.get("target") else ""
        plan = f" · {'Idee' if n == 0 else 'idea'}: {side} {'an' if n == 0 else 'at'} {md._k(idea['level'])}{target}"
    when = datetime.fromtimestamp(stand["made"], BERLIN).strftime("%d.%m. %H:%M") if stand["made"] else "?"
    old = (" · ALT, Daten kommen nicht mehr an" if n == 0 else " · OLD, data has stopped arriving") if stand["old_since"] is not None else ""
    return (f"{stand['market']} · {STATUS[stand['status']][n]}{plan} · {LEAN[stand['lean']][n]}{STRENGTH[stand['strength']][n]} · "
            f"{'es führt' if n == 0 else 'leading'}: {lead['tf']} {SIDE[lead['side']][n]} · "
            f"{'Kontext' if n == 0 else 'context'}: {voices} · {'Stand' if n == 0 else 'read of'} {when} Berlin{old}")


def line(desk: Mapping[str, Any] | None, lang: str = "en", now: float | None = None, note: str = "") -> str:
    """The stand as one paragraph for a page; empty while there is no read. ``note`` names what else the page shows."""
    stand = build(desk, now)
    if not stand:
        return ""
    return (f"<p class='ms-line'>{escape(text(stand, lang))}"
            + (f"<small>{escape(note)}</small>" if note else "") + "</p>")
