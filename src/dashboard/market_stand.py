"""One stand per market (Uzi 26.12.2026, package 2 of the self-learning plan).

The reviews of 26.12.2026 found six places that each said something else about BTC, with no word on what the
statement rests on and when it was made. This module writes one line from the market read (``market_desk.verdict``,
rules unchanged) and every page shows the same line: the lean, the if-then idea with its condition and its status, the
four voices the lean is the sum of, and the time of the read. A page's own statement stays, named as context.
No new rule and no vote of its own: the lean is the one the market read already computes.
"""
from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from src.dashboard import market_desk as md

BERLIN = ZoneInfo("Europe/Berlin")
STATUS = {"wait": ("Beobachten", "watching"), "at_level": ("Kurs ist an der Marke", "price is at the level"),
          "target_done": ("Kurs schon hinter dem Ziel, nicht hinterherlaufen", "price already past the target, do not chase"),
          None: ("kein Wenn-Dann in dieser Richtung", "no if-then in this direction")}
LEAN = {"short": ("Short-Neigung", "short lean"), "long": ("Long-Neigung", "long lean"), "neutral": ("keine Neigung", "no lean")}
STRENGTH = {"strong": (" (klar)", " (clear)"), "weak": (" (schwach)", " (weak)"), "none": ("", "")}
VOICE = {("structure", -1): ("fällt", "falling"), ("structure", 1): ("steigt", "rising"), ("structure", 0): ("ohne Richtung", "no direction"),
         ("value", -1): ("fairer Preis wandert runter", "fair price moving lower"),
         ("value", 1): ("fairer Preis wandert hoch", "fair price moving higher"),
         ("value", 0): ("fairer Preis wandert nicht", "fair price not moving"),
         ("flow", -1): ("Verkäufer führten die letzte Bewegung", "sellers led the last move"),
         ("flow", 1): ("Käufer führten die letzte Bewegung", "buyers led the last move"),
         ("flow", 0): ("Orderflow ohne Richtung", "order flow without direction"),
         ("flow", None): ("Orderflow: unklar oder keine Daten", "order flow: unclear or no data"),
         ("usd", -1): ("Dollar-Seite drückt", "dollar side weighs"), ("usd", 1): ("Dollar-Seite hilft", "dollar side helps"),
         ("usd", 0): ("Dollar-Seite neutral", "dollar side neutral"), ("usd", None): ("Dollar-Seite: keine Daten", "dollar side: no data")}


def condition(trade: Mapping[str, Any], lang: str = "en") -> str:
    """What has to happen before the if-then idea counts (the words of the market read, one place for all pages)."""
    t = (lambda d, e: d) if lang == "de" else (lambda d, e: e)
    k, short, kind = md._k(trade["level"]), trade["side"] == "short", trade["kind"]
    if kind == "with_trend":
        return t(f"ein Rücklauf an {k} abgewiesen wird", f"a bounce into {k} is rejected") if short else t(f"ein Rücksetzer an {k} hält", f"a dip into {k} holds")
    if kind == "against_trend":
        return (t(f"1h unter {k} schließt und Open Interest steigt", f"1h closes below {k} and open interest rises") if short
                else t(f"1h über {k} schließt und Open Interest steigt", f"1h closes above {k} and open interest rises"))
    if kind == "trap":
        return (t(f"1h wieder unter {k} schließt (Bruch war eine Falle)", f"1h closes back under {k} (the break was a trap)") if short
                else t(f"1h wieder über {k} schließt (Bruch war eine Falle)", f"1h closes back above {k} (the break was a trap)"))
    if kind == "broken":
        return t(f"1h unter {k} bleibt", f"1h closes stay under {k}") if short else t(f"1h über {k} bleibt", f"1h closes stay above {k}")
    return t(f"ein Ausbruch über {k} scheitert", f"a break above {k} fails") if short else t(f"ein Ausbruch unter {k} scheitert", f"a break below {k} fails")


READ_HOURS = 168  # closed 1h candles market_desk.build reads structure and levels from


def holes(times: Iterable[float]) -> int:
    """Full hours with no candle within half an hour, between the first and the last one: a doubled candle or one
    shifted by up to half an hour, either way, is no hole."""
    hours = {int(h) for t in times for h in ((t + 1800) // 3600, -((1800 - t) // 3600))}
    return max(hours) - min(hours) + 1 - len(hours) if hours else 0


def model_holes(model: Mapping[str, Any]) -> int:
    """The holes in all candles the read was built on; the desk itself keeps only the last half of them."""
    candles = [c for c in model.get("candles") or [] if c.get("high") is not None]
    closed = [c for c in candles if c.get("closed", True)][-READ_HOURS:]
    return holes(float(c["time"]) for c in candles if closed and c["time"] >= closed[0]["time"])


def missing_hours(desk: Mapping[str, Any]) -> int:
    known = desk.get("missing_hours")  # set by the server from the full model
    return holes(float(c[0]) for c in desk.get("candles") or []) if known is None else int(known)


def build(desk: Mapping[str, Any] | None, now: float | None = None) -> dict[str, Any] | None:
    """The stand of the market the desk was computed for; None while there is no read."""
    verdict = md.verdict(desk)
    if not desk or not verdict:
        return None
    votes, trade, read = dict(verdict["votes"]), verdict["trade"], desk["price_read"]
    if (desk.get("flow") or {}).get("kind") in (None, "unclear"):  # a voice without data is no "no direction" (the vote itself stays 0 in the read)
        votes["flow"] = None
    if not desk.get("usd"):
        votes["usd"] = None
    try:
        made = datetime.fromisoformat(str(desk["generated_at"])).timestamp()
    except (TypeError, ValueError):
        made = None
    return {"market": str(desk.get("symbol") or "BTCUSDT").removesuffix("USDT"), "status": verdict["status"],
            "lean": verdict["lean"], "strength": verdict["strength"], "votes": votes,
            # the pattern as the price card names it; a break of its level is told beside it, not folded into it
            "structure": {"tf": read["tf"], "side": {"down": -1, "up": 1}.get(read.get("structure"), 0), "broke": bool(read.get("break"))},
            "idea": dict(trade) if trade else None, "made": made, "old_since": md.stale_since(desk, now),
            "missing_hours": missing_hours(desk)}


def text(stand: Mapping[str, Any], lang: str = "en", desk: Mapping[str, Any] | None = None) -> str:
    """The one line, the same words on every page."""
    n = 0 if lang == "de" else 1
    de = n == 0
    structure, votes, idea = stand["structure"], stand["votes"], stand["idea"]
    voices = [f"{'Struktur' if de else 'structure'} {structure['tf']} {VOICE[('structure', structure['side'])][n]}"]
    if structure["broke"] and desk:
        voices[0] += f" ({md.break_text(desk, lang).rstrip('.')})"
    voices += [VOICE[(key, votes[key])][n] for key in ("value", "flow", "usd")]
    if idea:
        target = f"{'Ziel' if de else 'target'} {md._k(idea['target'])}" if idea.get("target") else ("Ziel offen" if de else "target open")
        plan = f"{'Wenn-Dann' if de else 'if-then'}: {'Short' if idea['side'] == 'short' else 'Long'}, {'wenn' if de else 'if'} {condition(idea, lang)}, {target}"
    else:
        plan = "Wenn-Dann: keins" if de else "if-then: none"
    stamp = lambda ts: datetime.fromtimestamp(ts, BERLIN).strftime("%d.%m. %H:%M")  # noqa: E731
    when = stamp(stand["made"]) if stand["made"] else "?"
    old = (f" · ALT, Daten fehlen seit {stamp(stand['old_since'])}" if de else f" · OLD, no data since {stamp(stand['old_since'])}") if stand["old_since"] is not None else ""
    if stand["missing_hours"]:
        old += f" · UNVOLLSTÄNDIG, {stand['missing_hours']} Stunden fehlen in den Kerzen" if de else f" · INCOMPLETE, {stand['missing_hours']} hours are missing in the candles"
    return (f"{stand['market']} · {LEAN[stand['lean']][n]}{STRENGTH[stand['strength']][n]} · {plan} · "
            f"{'jetzt' if de else 'now'}: {STATUS[stand['status']][n]} · "
            f"{'die vier Stimmen dahinter' if de else 'the four voices behind it'}: {', '.join(voices)} · "
            f"{'ungetestet, kein Signal' if de else 'untested, not a signal'} · {'Stand' if de else 'read of'} {when} Berlin{old}")


def line(desk: Mapping[str, Any] | None, lang: str = "en", now: float | None = None, note: str = "") -> str:
    """The stand as one paragraph for a page; empty while there is no read. ``note`` names what else the page shows."""
    stand = build(desk, now)
    if not stand:
        return ""
    return (f"<p class='ms-line'>{escape(text(stand, lang, desk))}"
            + (f"<small>{escape(note)}</small>" if note else "") + "</p>")
