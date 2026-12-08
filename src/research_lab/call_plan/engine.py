"""CALLPLAN-1 engine: zones, plan, verdict, paper settlement (pure functions on a market dict).

Market dict (built by ``fetch.market`` from OpenMarket, or by tests)::

    {"symbol": "NEARUSDT", "now": <epoch s>,
     "c4h": [{"t", "o", "h", "l", "c", "v"}, ...],   # closed 4h candles, oldest first (about 6 days)
     "c1h": [...],                                    # closed 1h candles, oldest first (about 120 h)
     "flow1h": [{"t", "buy", "sell"}, ...],           # buy/sell volume per closed hour (OpenMarket TRADE_AGG)
     "oi1h": [{"t", "c"}, ...],                       # open interest at each closed hour
     "profile": {"poc", "vah", "val"} | None,         # volume profile of the 1h window
     "funding": <fraction per funding interval> | None,
     "notes": [...]}

Fixed numbers (CALLPLAN-1, 07.12.2026, before the first result):

* Entry: nearest zone on the trade side within 1.5 ATR(4h, 14) of the price; none → entry at market (note C).
* Stop: behind the nearest swing on the trade side of the entry plus 0.25 ATR, at least 1 ATR, at most 3 ATR away (Uzi: safety stop on a daily scale).
* Target: nearest opposite zone at least 1.5 R away; none → no plan (``kein_ziel``).
* Verdict points: 4h trend (close vs EMA 20), orderflow 24 h (buy share of volume beyond ±5 %), open interest with
  price 24 h, funding crowding (beyond ±0.05 % per interval against the trade), location (chasing beyond the value
  area). Sum ≥ 2 → ``traegt``, 0..1 → ``gemischt``, < 0 → ``traegt_nicht``.
* Paper: entry valid 24 h, hold at most 72 h, costs 0.1 % of the entry price round trip, stop wins a tie.

TRADE_AGG buy/sell on REST is not documented as aggressor side by OpenMarket (``docs/providers/openmarket_v1.md``);
the planner uses it only as one point among five and says so in the notes.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import pairwise
from typing import Any

from src.research_lab.call_plan import RULE, SCHEMA

ATR_LEN = 14
EMA_LEN = 20
ENTRY_ATR = 1.5
STOP_PAD_ATR = 0.25
STOP_MIN_ATR = 1.0
STOP_MAX_ATR = 3.0
MIN_R = 1.5
FLOW_EDGE = 0.05
FUNDING_CROWDED = 0.0005
OI_EDGE = 0.01
ENTRY_VALID_S = 24 * 3600
HOLD_MAX_S = 72 * 3600
COST_FRACTION = 0.001
SWING_SIDE = 2

SIDES = ("LONG", "SHORT")


def atr(candles: Sequence[Mapping[str, float]], length: int = ATR_LEN) -> float | None:
    if len(candles) < 2:
        return None
    ranges = []
    for prev, cur in pairwise(candles):
        ranges.append(max(cur["h"] - cur["l"], abs(cur["h"] - prev["c"]), abs(cur["l"] - prev["c"])))
    window = ranges[-length:]
    return sum(window) / len(window) if window else None


def ema(values: Sequence[float], length: int = EMA_LEN) -> float | None:
    if len(values) < length:
        return None
    k = 2 / (length + 1)
    value = sum(values[:length]) / length
    for v in values[length:]:
        value = v * k + value * (1 - k)
    return value


def swings(candles: Sequence[Mapping[str, float]], side: int = SWING_SIDE) -> tuple[list[float], list[float]]:
    """Fractal swing highs and lows: a high (low) above (below) ``side`` candles on both sides."""
    highs, lows = [], []
    for i in range(side, len(candles) - side):
        around = candles[i - side:i] + candles[i + 1:i + 1 + side]
        if all(candles[i]["h"] > c["h"] for c in around):
            highs.append(candles[i]["h"])
        if all(candles[i]["l"] < c["l"] for c in around):
            lows.append(candles[i]["l"])
    return highs, lows


def zones(market: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Named price zones: volume profile POC/VAH/VAL, 4h swings, high and low of the 4h window (about 6 days)."""
    out: list[dict[str, Any]] = []
    profile = market.get("profile") or {}
    for key, name in (("val", "Wertbereich unten"), ("poc", "meistgehandelter Preis"), ("vah", "Wertbereich oben")):
        if profile.get(key) is not None:
            out.append({"price": float(profile[key]), "name": name})
    c4h = list(market.get("c4h") or [])
    highs, lows = swings(c4h)
    out += [{"price": p, "name": "Hoch (4h)"} for p in highs]
    out += [{"price": p, "name": "Tief (4h)"} for p in lows]
    week = c4h
    if week:
        out.append({"price": max(c["h"] for c in week), "name": "Hoch der letzten Tage"})
        out.append({"price": min(c["l"] for c in week), "name": "Tief der letzten Tage"})
    return sorted(out, key=lambda z: z["price"])


def _price(market: Mapping[str, Any]) -> float | None:
    for key in ("c1h", "c4h"):
        candles = market.get(key) or []
        if candles:
            return float(candles[-1]["c"])
    return None


def build_plan(market: Mapping[str, Any], side: str) -> dict[str, Any]:
    """TIM's own plan for ``side`` on this market, or a reason why there is none."""
    if side not in SIDES:
        raise ValueError(f"side must be LONG or SHORT, got {side!r}")
    price = _price(market)
    a = atr(market.get("c4h") or [])
    if price is None or not a:
        return {"status": "keine_daten", "reason": "zu wenig Kerzen"}
    sign = 1 if side == "LONG" else -1
    zs = zones(market)
    # entry: nearest zone on the trade side (below for long, above for short) within ENTRY_ATR
    near = [z for z in zs if sign * (price - z["price"]) >= 0 and abs(price - z["price"]) <= ENTRY_ATR * a]
    if near:
        entry_zone = min(near, key=lambda z: abs(price - z["price"]))
        entry, entry_name, note_entry = entry_zone["price"], entry_zone["name"], True
    else:
        entry, entry_name, note_entry = price, "Marktpreis (keine Zone in der Nähe)", False
    # stop: behind the nearest swing beyond the entry, padded
    _, lows = swings(market.get("c4h") or [])
    highs, _ = swings(market.get("c4h") or [])
    beyond = [p for p in (lows if sign > 0 else highs) if sign * (entry - p) > 0]
    if beyond:
        swing = max(beyond) if sign > 0 else min(beyond)
        stop = swing - sign * STOP_PAD_ATR * a
    else:
        stop = entry - sign * STOP_MIN_ATR * a
    if abs(entry - stop) < STOP_MIN_ATR * a:
        stop = entry - sign * STOP_MIN_ATR * a
    risk = abs(entry - stop)
    if risk > STOP_MAX_ATR * a:
        return {"status": "stop_zu_weit", "reason": f"Stop wäre {risk / a:.1f} ATR weg (höchstens {STOP_MAX_ATR})",
                "price": price, "entry": entry}
    targets = [z for z in zs if sign * (z["price"] - entry) >= MIN_R * risk]
    if not targets:
        return {"status": "kein_ziel", "reason": f"keine Zone mindestens {MIN_R} R entfernt", "price": price,
                "entry": entry, "stop": stop}
    target_zone = min(targets, key=lambda z: abs(z["price"] - entry))
    target = target_zone["price"]
    return {
        "status": "plan",
        "side": side,
        "price": price,
        "entry": entry,
        "entry_name": entry_name,
        "stop": stop,
        "target": target,
        "target_name": target_zone["name"],
        "r_multiple": round(abs(target - entry) / risk, 2),
        "atr4h": a,
        "at_zone": note_entry,
    }


def _flow_share(flow: Sequence[Mapping[str, float]], hours: int = 24) -> float | None:
    window = list(flow)[-hours:]
    buy = sum(f["buy"] for f in window)
    sell = sum(f["sell"] for f in window)
    return (buy - sell) / (buy + sell) if buy + sell > 0 else None


def _change(series: Sequence[Mapping[str, float]], key: str, hours: int = 24) -> float | None:
    window = list(series)[-(hours + 1):]
    if len(window) < 2 or not window[0][key]:
        return None
    return window[-1][key] / window[0][key] - 1


def verdict(market: Mapping[str, Any], side: str, plan: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Five points for or against ``side``; each point has a plain German reason."""
    sign = 1 if side == "LONG" else -1
    points: list[dict[str, Any]] = []

    closes = [c["c"] for c in market.get("c4h") or []]
    trend = ema(closes)
    if trend is not None:
        up = closes[-1] > trend
        points.append({"name": "Trend 4h", "score": sign if up else -sign,
                       "why": "Kurs über dem 4h-Durchschnitt (aufwärts)" if up else "Kurs unter dem 4h-Durchschnitt (abwärts)"})

    share = _flow_share(market.get("flow1h") or [])
    if share is not None:
        score = 0 if abs(share) <= FLOW_EDGE else (sign if share > 0 else -sign)
        who = "Käufer" if share > 0 else "Verkäufer"
        points.append({"name": "Orderflow 24h", "score": score,
                       "why": f"{who} vorn ({share * 100:+.0f} %)" if score else f"ausgeglichen ({share * 100:+.0f} %)"})

    oi = _change(market.get("oi1h") or [], "c")
    px = _change(market.get("c1h") or [], "c")
    if oi is not None and px is not None:
        if oi > OI_EDGE:
            score = sign if px > 0 else -sign
            why = "neue Long-Positionen (Kurs und offene Positionen steigen)" if px > 0 else \
                "neue Short-Positionen (Kurs fällt, offene Positionen steigen)"
        else:
            score, why = 0, "offene Positionen nehmen nicht zu"
        points.append({"name": "Offene Positionen 24h", "score": score, "why": why})

    funding = market.get("funding")
    if funding is not None:
        crowded = sign * funding > FUNDING_CROWDED
        points.append({"name": "Funding", "score": -1 if crowded else 0,
                       "why": "viele stehen schon auf dieser Seite (teures Funding)" if crowded else "Funding unauffällig"})

    profile = market.get("profile") or {}
    price = _price(market)
    if price is not None and profile.get("vah") is not None and profile.get("val") is not None:
        chasing = price > float(profile["vah"]) if sign > 0 else price < float(profile["val"])
        cheap = price <= float(profile["poc"]) if sign > 0 else price >= float(profile["poc"])
        score = -1 if chasing else (1 if cheap else 0)
        why = "Kurs schon außerhalb des Wertbereichs (hinterherlaufen)" if chasing else \
            ("Kurs auf der günstigen Seite des Wertbereichs" if cheap else "Kurs mitten im Wertbereich")
        points.append({"name": "Lage", "score": score, "why": why})

    total = sum(p["score"] for p in points)
    word = "traegt" if total >= 2 else ("gemischt" if total >= 0 else "traegt_nicht")
    if plan is not None and plan.get("status") != "plan" and word == "traegt":
        word = "gemischt"
    return {"word": word, "score": total, "points": points}


def grade(plan: Mapping[str, Any], v: Mapping[str, Any]) -> str:
    if plan.get("status") != "plan":
        return "C"
    if v["word"] == "traegt" and plan.get("at_zone") and plan["r_multiple"] >= 2:
        return "A"
    if v["word"] != "traegt_nicht" and plan.get("at_zone"):
        return "B"
    return "C"


def compare_author(plan: Mapping[str, Any], call: Mapping[str, Any]) -> str | None:
    """One sentence comparing the author's numbers with TIM's plan (None if the author gave none)."""
    stop, entry, target = call.get("stop"), call.get("entry"), call.get("target")
    if stop is None and entry is None and target is None:
        return None
    parts = []
    ref = entry if entry is not None else plan.get("price")
    if stop is not None and ref is not None and target is not None and ref != stop:
        parts.append(f"Autor-Plan hat {abs(target - ref) / abs(ref - stop):.1f} R".replace(".", ","))
    if stop is not None and plan.get("status") == "plan":
        sign = 1 if plan["side"] == "LONG" else -1
        tighter = sign * (stop - plan["stop"]) > 0
        parts.append("Autor-Stop enger als TIMs" if tighter else "Autor-Stop weiter als TIMs")
    return "; ".join(parts) or None


def make_record(call: Mapping[str, Any], market: Mapping[str, Any]) -> dict[str, Any]:
    side = call["side"]
    plan = build_plan(market, side)
    v = verdict(market, side, plan)
    return {
        "schema": SCHEMA,
        "rule": RULE,
        "kind": "plan",
        "id": f"{market['symbol']}-{side}-{int(market['now'])}",
        "created": int(market["now"]),
        "symbol": market["symbol"],
        "side": side,
        "source": call.get("source"),
        "call": {k: call.get(k) for k in ("entry", "stop", "target", "posted_at")},
        "plan": plan,
        "verdict": v,
        "grade": grade(plan, v),
        "author_check": compare_author(plan, call),
        "notes": list(market.get("notes") or []),
    }


def play(record: Mapping[str, Any], c1h: Sequence[Mapping[str, float]]) -> dict[str, Any] | None:
    """Paper result of a plan on the closed 1h candles after it; None while still open."""
    plan = record["plan"]
    if plan.get("status") != "plan":
        return {"result": "kein_plan"}
    sign = 1 if plan["side"] == "LONG" else -1
    entry, stop, target = plan["entry"], plan["stop"], plan["target"]
    risk = abs(entry - stop)
    start = record["created"]
    after = [c for c in c1h if c["t"] >= start]
    filled_at = None
    fill = None
    for c in after:
        if filled_at is None:
            if c["t"] >= start + ENTRY_VALID_S:
                return {"result": "nicht_ausgeloest"}
            touched = c["l"] <= entry if sign > 0 else c["h"] >= entry
            if not touched:
                continue
            filled_at = c["t"]
            fill = min(c["o"], entry) if sign > 0 else max(c["o"], entry)
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                return _closed("stop", fill, stop, sign, risk, filled_at, c["t"])
            continue
        if c["t"] >= filled_at + HOLD_MAX_S:
            return _closed("zeit", fill, c["o"], sign, risk, filled_at, c["t"])
        hit_stop = c["l"] <= stop if sign > 0 else c["h"] >= stop
        hit_target = c["h"] >= target if sign > 0 else c["l"] <= target
        if hit_stop:
            return _closed("stop", fill, stop, sign, risk, filled_at, c["t"])
        if hit_target:
            return _closed("ziel", fill, target, sign, risk, filled_at, c["t"])
    return None


def _closed(result: str, fill: float, exit_price: float, sign: int, risk: float, filled_at: int, at: int) -> dict[str, Any]:
    r = (sign * (exit_price - fill) - COST_FRACTION * fill) / risk
    return {"result": result, "fill": fill, "exit": exit_price, "r": round(r, 3), "filled_at": filled_at, "closed_at": at}


def report(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    plans = {r["id"]: r for r in records if r.get("kind") == "plan"}
    results = {r["id"]: r for r in records if r.get("kind") == "result"}
    rows = []
    for pid, p in plans.items():
        res = results.get(pid, {}).get("outcome")
        rows.append({"id": pid, "symbol": p["symbol"], "side": p["side"], "word": p["verdict"]["word"],
                     "grade": p["grade"], "result": (res or {}).get("result", "offen"), "r": (res or {}).get("r")})
    by_word: dict[str, list[float]] = {}
    for row in rows:
        if row["r"] is not None:
            by_word.setdefault(row["word"], []).append(row["r"])
    summary = {w: {"n": len(rs), "sum_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3)} for w, rs in by_word.items()}
    return {"plans": len(plans), "settled": sum(1 for r in rows if r["r"] is not None), "by_verdict": summary, "rows": rows}


WORDS = {"traegt": "trägt eher", "gemischt": "gemischt", "traegt_nicht": "trägt eher nicht"}


def _fmt(value: float) -> str:
    digits = 2 if value >= 100 else (4 if value >= 1 else 6)
    return f"{value:,.{digits}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def card(record: Mapping[str, Any]) -> str:
    """Short German card for Uzi (plain words, no jargon beyond Einstieg/Stop/Ziel)."""
    plan, v = record["plan"], record["verdict"]
    coin = record["symbol"].removesuffix("USDT")
    head = f"**{coin} {record['side']}** – TIM: {WORDS[v['word']]} (Note {record['grade']})"
    lines = [head]
    if plan.get("status") == "plan":
        lines.append(f"Einstieg {_fmt(plan['entry'])} ({plan['entry_name']}), Stop {_fmt(plan['stop'])}, "
                     f"Ziel {_fmt(plan['target'])} ({plan['target_name']}), {str(round(plan['r_multiple'], 1)).replace('.', ',')} R. Kurs jetzt {_fmt(plan['price'])}.")
    else:
        lines.append(f"Kein eigener Plan: {plan.get('reason')}.")
    for p in v["points"]:
        mark = "+" if p["score"] > 0 else ("−" if p["score"] < 0 else "·")
        lines.append(f"{mark} {p['name']}: {p['why']}")
    if record.get("author_check"):
        lines.append(f"Vergleich: {record['author_check']}.")
    lines.append("Nur Papier, keine Order.")
    return "\n".join(lines)
