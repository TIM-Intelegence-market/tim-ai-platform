"""SNIPE-1 engine: day card, liquidity grab, setup card, paper account (see the package docstring).

One pass (``run``) every few minutes on the 15m perp chart model (``/api/chart/live``, the same model the chart draws):

1. ``settle``: every setup without a result is played on the closed candles after it (``play``). A final result is
   appended as its own record; nothing earlier is changed.
2. Once per local day the day card is written (``day_card``), so the weekly sheet can show what TIM looked at.
3. ``find``: the newest closed candle made a grab at a card zone, no paper trade is open, this candle and this zone
   (today) were not used yet. A grab that does not make a valid setup (note C, no target, target too near, stop too
   wide) is written as ``skip`` with the reason, so "gesehen, nicht genommen" stays visible.

All numbers below are fixed before the first result (Uzi 05.12.2026 "bauen"); they are a starting judgement written
down from the Bootcamp/library comparison, not an optimum. They are not tuned while the run counts.
"""
from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.research_lab.ki_entry import zones
from src.research_lab.ki_filter.decide import append_log, read_log
from src.research_lab.snipe import RULE, SCHEMA

UTC = timezone.utc
LOCAL = ZoneInfo("Europe/Berlin")
BAR_S = 900               # 15m candles
DAY_BARS = 96             # one day of 15m candles
STALE_S = 7 * 60          # look only at a candle this soon after it closed (runs every 5 min)
CARD_MAX = 5              # zones on the day card
MIN_REASONS = 2           # a card zone needs this many independent reasons
PIERCE_PCT = 0.02         # the wick must reach at least this far (% of price) beyond the zone edge
VOL_MULT = 1.5            # grab candle volume >= this x median volume of the day before
BIG_BTC = 50.0            # one market order this large counts as a big order
MAX_REJECTIONS = 4        # a zone rejected this often in the last day is worn out (3rd-4th test tends to break)
NOISE_MULT = 1.0          # stop buffer = this x mean 15m true range of the last day ("Tagesrauschen")
STOP_MIN_PCT, STOP_MAX_PCT = 0.30, 3.0
MIN_RR = 1.5              # target 1 at least this many times the stop distance
FILL_BARS = 8             # the limit has two hours to fill
HOLD_BARS = 3 * DAY_BARS  # at most three days
TIME_STOP_BARS, TIME_STOP_R = 5, 0.5   # after 5 candles less than 0.5 R in our favour (before target 1): out
COST_PCT = 0.10           # fees, spread, slippage for the whole position, in % of the entry (Bitunix maker in, taker out)
ACCOUNT_USDT, RISK_PCT, MAX_LEVERAGE = 1000.0, 1.0, 10.0
GIVE_UP_S = (FILL_BARS + HOLD_BARS + 8) * BAR_S
# Gegenprüfung (Uzi 05.12.2026 "go review"): written next to every setup and skip, never changes what SNIPE-1 does.
# Fixed before its first result; judged with the SNIPE-1 verdict after 30 setups (plan analysen/review-umsetzen-2026-12-05/).
CHECK_REJECT_AT = 2       # this many counter points (or one data problem) = "würde ablehnen"
GAMMA_STALE_S = 30 * 60   # the gamma snapshot is fetched every 5 min; older than this counts as stale
HURDLE_STRENGTH = zones.STRONG / 2   # a weaker zone between entry and target 1 with at least this strength is in the way
CHECK_MIN_REJECTED, CHECK_MIN_GAP_R = 8, 0.30    # counter check helps: >= 8 trades in "würde ablehnen" and in "ok", >= 0.30 R worse
GAMMA_MIN_PER_GROUP, GAMMA_MIN_GAP_R = 10, 0.15  # option zones help: >= 10 trades per group, >= 0.15 R better
NO_TRADE = ("nicht gefüllt", "weggelaufen", "Daten fehlen")
RULES = (f"15m perp, card zone >= {MIN_REASONS} reasons, top {CARD_MAX}", f"wick >= {PIERCE_PCT} % beyond the zone, close back",
         f"volume >= {VOL_MULT} x median of last {DAY_BARS}", f"big order >= {BIG_BTC} BTC or counter delta in the grab candle",
         f"zone worn out after {MAX_REJECTIONS} rejections", "zone broken for the day after a close beyond and no return",
         f"stop = grab extreme +- {NOISE_MULT} x mean range of {DAY_BARS}, {STOP_MIN_PCT}-{STOP_MAX_PCT} %",
         f"target 1 next zone, target 2 next strong zone (>= {zones.STRONG}), target 1 >= {MIN_RR} x stop",
         "note A >= 3 reasons with the day bias, C = 2 reasons against it (not taken)",
         f"limit fill within {FILL_BARS} bars, missed when target 1 comes first", f"half at target 1, rest to target 2, hold <= {HOLD_BARS} bars",
         f"time stop {TIME_STOP_BARS} bars < {TIME_STOP_R} R", f"costs {COST_PCT} %, funding counted", "stop first when both",
         f"paper {ACCOUNT_USDT:.0f} USDT, {RISK_PCT} % risk, leverage <= {MAX_LEVERAGE:.0f}x", "one paper trade at a time")

# independent reasons: marks of one family count once (Put Wall + Put-OI wall + gamma zone = "Optionen")
FAMILY = {"gamma": "Optionen", "gamma_ob": "Optionen", "day": "Vortag", "week": "Woche", "month": "Monat+", "quarter": "Monat+",
          "year": "Monat+", "naked": "nackter POC", "session": "Sitzung", "ib": "Sitzung", "absorb": "Orderflow", "fp": "Orderflow",
          "liq": "Liquidationen", "vwap": "VWAP", "structure": "Struktur", "running": "laufendes Profil"}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z")


def _local(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).astimezone(LOCAL).strftime("%d.%m. %H:%M")


def _day(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).astimezone(LOCAL).strftime("%Y-%m-%d")


def _side(value: Any) -> int:
    try:
        return 1 if float(value) > 0 else -1
    except (TypeError, ValueError):
        return 1 if str(value).lower() in ("buy", "kauf") else -1


def closed_candles(model: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [c for c in model.get("candles") or [] if c.get("closed") is True]


def reasons(zone: Mapping[str, Any]) -> list[str]:
    return sorted({FAMILY.get(g, g) for g in zone.get("groups") or []})


def noise(candles: Sequence[Mapping[str, Any]]) -> float:
    """Mean true range of the last day of candles (the "Tagesrauschen" a stop must survive)."""
    tail = list(candles[-(DAY_BARS + 1):])
    ranges = [max(float(c["high"]), float(p["close"])) - min(float(c["low"]), float(p["close"])) for p, c in pairwise(tail)]
    return sum(ranges) / len(ranges) if ranges else 0.0


def day_bias(candles: Sequence[Mapping[str, Any]]) -> str:
    """LONG/SHORT when price is above/below the middle of yesterday's range (UTC day) and the last 4 h agree, else NEUTRAL."""
    if len(candles) < 2:
        return "NEUTRAL"
    last = candles[-1]
    today = float(last["time"]) - float(last["time"]) % 86400
    yesterday = [c for c in candles if today - 86400 <= float(c["time"]) < today]
    if not yesterday or len(candles) <= 16:
        return "NEUTRAL"
    mid = (max(float(c["high"]) for c in yesterday) + min(float(c["low"]) for c in yesterday)) / 2
    price, four_h = float(last["close"]), float(candles[-17]["close"])
    if price > mid and price > four_h:
        return "LONG"
    if price < mid and price < four_h:
        return "SHORT"
    return "NEUTRAL"


def all_zones(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Zones around the newest close (``zones.build``), each with its independent reasons."""
    price = float(candles[-1]["close"])
    # option levels that began after the judged candle closed are not part of its picture
    return [{**z, "reasons": reasons(z)} for z in zones.build(model, price, candles[:-1], float(candles[-1]["time"]) + BAR_S)]


def day_card(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    found = [z for z in all_zones(model, candles) if len(z["reasons"]) >= MIN_REASONS]
    return {"bias": day_bias(candles), "price": float(candles[-1]["close"]),
            "zones": [{k: z[k] for k in ("low", "high", "strength", "sources", "reasons", "rejections")} for z in found[:CARD_MAX]]}


def broken(zone: Mapping[str, Any], candles: Sequence[Mapping[str, Any]]) -> str | None:
    """'unten'/'oben' when today (UTC) price crossed the zone: a candle closed beyond it coming from the other side
    (or from inside) and the next candle did not come back."""
    last = candles[-1]
    today = float(last["time"]) - float(last["time"]) % 86400
    start = max(today, float(zone.get("since") or 0))   # a zone of option levels did not exist before its newest level
    seq = list(candles)
    for i in range(1, len(seq) - 1):
        prev, a, b = seq[i - 1], seq[i], seq[i + 1]
        if float(a["time"]) < start:
            continue
        if float(prev["close"]) >= zone["low"] and float(a["close"]) < zone["low"] and float(b["close"]) < zone["low"]:
            return "unten"
        if float(prev["close"]) <= zone["high"] and float(a["close"]) > zone["high"] and float(b["close"]) > zone["high"]:
            return "oben"
    return None


def _big(model: Mapping[str, Any], candle: Mapping[str, Any], side: int) -> float:
    start = float(candle["time"])
    total = 0.0
    for b in (model.get("bubbles") or {}).get("items") or []:
        try:   # chart bubbles carry epoch seconds (checked on the live model 05.12.2026); anything else is left out
            t, qty = float(b.get("time")), float(b.get("quantity") or 0)
        except (TypeError, ValueError):
            continue
        if qty >= BIG_BTC and start <= t < start + BAR_S and _side(b.get("side")) == side:
            total += qty
    return round(total, 1)


def _delta(model: Mapping[str, Any], candle: Mapping[str, Any]) -> float | None:
    for bar in (model.get("footprint") or {}).get("bars") or []:
        if int(bar.get("time") or 0) == int(candle["time"]):
            return float(bar.get("delta") or 0.0)
    return None


def grab(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]], zone: Mapping[str, Any]) -> dict[str, Any] | None:
    """The newest closed candle grabbed the liquidity behind ``zone`` and closed back, with orderflow evidence; else None."""
    if len(candles) < DAY_BARS // 2:
        return None
    last, before = candles[-1], candles[-2]
    price = float(last["close"])
    pierce = price * PIERCE_PCT / 100
    low, high, close = float(last["low"]), float(last["high"]), float(last["close"])
    if low < zone["low"] - pierce and close >= zone["low"] and float(before["close"]) >= zone["low"]:
        direction, extreme = "LONG", low
    elif high > zone["high"] + pierce and close <= zone["high"] and float(before["close"]) <= zone["high"]:
        direction, extreme = "SHORT", high
    else:
        return None
    volumes = [float(c.get("volume") or 0) for c in candles[-(DAY_BARS + 1):-1]]
    median = statistics.median(volumes) if volumes else 0.0
    ratio = float(last.get("volume") or 0) / median if median > 0 else 0.0
    counter = -1 if direction == "LONG" else 1          # long grab: sellers were absorbed; short grab: buyers
    big = _big(model, last, counter)
    delta = _delta(model, last)
    counter_delta = delta is not None and delta * counter > 0
    evidence = {"volumen_x": round(ratio, 2), "grosse_gegen_orders_btc": big, "delta_btc": None if delta is None else round(delta, 1),
                "gegen_delta": counter_delta}
    if ratio < VOL_MULT or not (big >= BIG_BTC or counter_delta):
        return {"direction": direction, "extreme": extreme, "evidence": evidence, "weak": True}
    return {"direction": direction, "extreme": extreme, "evidence": evidence, "weak": False}


def note(n_reasons: int, direction: str, bias: str) -> str:
    against = bias not in ("NEUTRAL", direction)
    if n_reasons >= 3:
        return "B" if against or bias == "NEUTRAL" else "A"
    return "C" if against else "B"


def setup(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]], zone: Mapping[str, Any], hit: Mapping[str, Any],
          zone_list: Sequence[Mapping[str, Any]], bias: str) -> tuple[dict[str, Any] | None, str | None]:
    """(plan, problem). ``problem`` set: the grab is written as skip with that reason."""
    long = hit["direction"] == "LONG"
    close = float(candles[-1]["close"])
    entry = min(close, float(zone["high"])) if long else max(close, float(zone["low"]))
    buffer = noise(candles) * NOISE_MULT
    stop = hit["extreme"] - buffer if long else hit["extreme"] + buffer
    min_dist = entry * STOP_MIN_PCT / 100
    if abs(entry - stop) < min_dist:          # safety stop: never tighter than the minimum
        stop = entry - min_dist if long else entry + min_dist
    risk_pct = abs(entry - stop) / entry * 100
    grade = note(len(zone["reasons"]), hit["direction"], bias)
    plan: dict[str, Any] = {"entry": round(entry, 1), "stop": round(stop, 1), "risk_pct": round(risk_pct, 3), "note": grade}
    if risk_pct > STOP_MAX_PCT:
        return plan, f"Stop {risk_pct:.2f} % zu weit"
    others = [z for z in zone_list if not (z["low"] <= zone["high"] and z["high"] >= zone["low"])
              and (len(z["reasons"]) >= MIN_REASONS or z["strength"] >= zones.STRONG)]
    ahead = sorted([z for z in others if z["low"] > entry], key=lambda z: z["low"]) if long else \
        sorted([z for z in others if z["high"] < entry], key=lambda z: -z["high"])
    if not ahead:
        return plan, "kein Ziel"
    first = ahead[0]
    t1 = float(first["low"] if long else first["high"])       # front edge: take profit before the zone
    big = [z for z in ahead[1:] if z["strength"] >= zones.STRONG]
    t2 = float(big[0]["low"] if long else big[0]["high"]) if big else None
    plan.update({"target1": round(t1, 1), "target2": None if t2 is None else round(t2, 1),
                 "target1_zone": first["sources"][:4], "target2_zone": big[0]["sources"][:4] if big else None})
    rr = abs(t1 - entry) / abs(entry - stop)
    plan["rr1"] = round(rr, 2)
    if rr < MIN_RR:
        return plan, f"Ziel 1 nur {rr:.2f} x Stop"
    if grade == "C":
        return plan, "Note C (zwei Gründe gegen die Tagesrichtung)"
    qty = ACCOUNT_USDT * RISK_PCT / 100 / abs(entry - stop)
    leverage = qty * entry / ACCOUNT_USDT
    if leverage > MAX_LEVERAGE:
        qty = MAX_LEVERAGE * ACCOUNT_USDT / entry
    plan.update({"qty_btc": round(qty, 5), "leverage": round(qty * entry / ACCOUNT_USDT, 2),
                 "risk_usdt": round(qty * abs(entry - stop), 2)})
    return plan, None


def sentence(direction: str, zone: Mapping[str, Any], hit: Mapping[str, Any], plan: Mapping[str, Any]) -> str:
    ev = hit["evidence"]
    where = "unter" if direction == "LONG" else "über"
    parts = [f"{ev['volumen_x']:.1f}x Volumen"]
    if ev["grosse_gegen_orders_btc"] >= BIG_BTC:
        parts.append(f"{ev['grosse_gegen_orders_btc']:.0f} BTC große {'Verkäufe' if direction == 'LONG' else 'Käufe'} ohne Folge")
    if ev["gegen_delta"]:
        parts.append(f"Delta {ev['delta_btc']:+.0f} BTC gegen die Bewegung")
    target = ", ".join(plan.get("target1_zone") or [])
    return (f"{'Long' if direction == 'LONG' else 'Short'} an {', '.join(zone['sources'][:3])}: Liquidität {where} der Zone geholt "
            f"(Docht bis {hit['extreme']:.0f}), {', '.join(parts)}, Schluss zurück in der Zone; Ziel 1 {target}.")


def open_trade(records: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    settled = {r.get("decision_id") for r in records if r.get("kind") == "result"}
    return next((r for r in records if r.get("kind") == "decision" and r["id"] not in settled), None)


def find(model: Mapping[str, Any], records: Sequence[Mapping[str, Any]], now: float) -> dict[str, Any]:
    """What the newest closed candle gives: {'why': ...} or {'zone', 'hit', 'plan', 'problem', ...}."""
    candles = closed_candles(model)
    if len(candles) < DAY_BARS + 2:
        return {"why": "zu wenige Kerzen"}
    last = candles[-1]
    if now - (float(last["time"]) + BAR_S) > STALE_S:
        return {"why": "Kerzen veraltet"}
    if open_trade(records):
        return {"why": "Papier-Trade offen"}
    if any(r.get("kind") in ("decision", "skip") and r.get("candle") == last["time"] for r in records):
        return {"why": "Kerze schon geprüft"}
    zone_list = all_zones(model, candles)
    card = [z for z in zone_list if len(z["reasons"]) >= MIN_REASONS][:CARD_MAX]
    bias = day_bias(candles)
    today = _day(float(last["time"]) + BAR_S)
    weak = None
    for zone in card:
        hit = grab(model, candles, zone)
        if hit is None:
            continue
        if zone.get("rejections", 0) >= MAX_REJECTIONS:
            weak = weak or {"why": "Zone abgenutzt"}
            continue
        if broken(zone, candles):
            weak = weak or {"why": "Zone heute gebrochen"}
            continue
        if any(r.get("kind") == "decision" and _day(float(r["candle_epoch"])) == today and isinstance(r.get("zone"), Mapping)
               and r["zone"]["low"] <= zone["high"] and r["zone"]["high"] >= zone["low"] for r in records):
            weak = weak or {"why": "Zone heute schon gehandelt"}
            continue
        if hit["weak"]:
            weak = {"zone": zone, "hit": hit, "bias": bias, "plan": None, "problem": "Grab ohne Orderflow-Beweis"}
            continue
        plan, problem = setup(model, candles, zone, hit, zone_list, bias)
        return {"zone": zone, "hit": hit, "bias": bias, "plan": plan, "problem": problem}
    return weak or {"why": "kein Grab an einer Kartenzone"}


def _zone_record(zone: Mapping[str, Any]) -> dict[str, Any]:
    return {**{k: zone[k] for k in ("low", "high", "strength", "sources", "reasons", "rejections")},
            "groups": sorted(zone.get("groups") or [])}


def _age_s(stamp: Any, now: float) -> float | None:
    """Seconds since an ISO time or epoch seconds; None when unknown."""
    if stamp is None:
        return None
    try:
        if isinstance(stamp, (int, float)):
            when = float(stamp) / (1000 if float(stamp) > 1e11 else 1)     # epoch milliseconds or seconds
        else:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
            when = (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()   # no zone given: UTC
    except (TypeError, ValueError, OverflowError):
        return None
    return now - when


def counter_check(model: Mapping[str, Any], candles: Sequence[Mapping[str, Any]], zone: Mapping[str, Any],
                  hit: Mapping[str, Any], plan: Mapping[str, Any] | None, zone_list: Sequence[Mapping[str, Any]],
                  bias: str, now: float) -> dict[str, Any]:
    """Gegenprüfung: what speaks against this setup, only from what is known when the grab candle closed.

    Data problems: grab candle without footprint delta, a gap in the last day of candles, an option zone while the gamma
    snapshot is missing or old. Counter points: the orderflow proof has only one of its two signs, a weaker zone stands
    between entry and target 1, the trade goes against the day bias. "ABLEHNEN" with one data problem or
    ``CHECK_REJECT_AT`` counter points. Only a record field: SNIPE-1 decides exactly as before.
    """
    data: list[str] = []
    against: list[str] = []
    long = hit["direction"] == "LONG"
    ev = hit.get("evidence") or {}
    if ev.get("delta_btc") is None:
        data.append("Orderflow-Daten der Grab-Kerze fehlen")
    tail = list(candles[-(DAY_BARS + 1):])
    if any(float(b["time"]) - float(a["time"]) != BAR_S for a, b in pairwise(tail)):
        data.append("Kerzenlücke im letzten Tag")
    if "Optionen" in (zone.get("reasons") or []):
        age = _age_s(model.get("gamma_as_of"), now)
        if age is None:
            data.append("Optionen-Zone ohne Gamma-Zeitstempel")
        elif age > GAMMA_STALE_S:
            data.append(f"Gamma-Stand {age / 60:.0f} min alt")
    big = float(ev.get("grosse_gegen_orders_btc") or 0) >= BIG_BTC
    if big != bool(ev.get("gegen_delta")):
        against.append("Orderflow-Beweis nur halb (" + ("nur große Orders" if big else "nur Gegen-Delta") + ")")
    if bias not in ("NEUTRAL", hit["direction"]):
        against.append("gegen die Tagesrichtung")
    t1 = None if not plan else plan.get("target1")
    entry = None if not plan else plan.get("entry")
    if t1 is not None and entry is not None:
        lo, hi = (float(entry), float(t1)) if long else (float(t1), float(entry))
        in_way = [z for z in zone_list if not (z["low"] <= zone["high"] and z["high"] >= zone["low"])
                  and lo < float(z["low"]) and float(z["high"]) < hi and float(z["strength"]) >= HURDLE_STRENGTH]
        if in_way:
            against.append("Hindernis vor Ziel 1 (" + ", ".join(in_way[0]["sources"][:2]) + ")")
    verdict = "ABLEHNEN" if data or len(against) >= CHECK_REJECT_AT else "OK"
    return {"version": "gegen/1", "daten": data, "gegen": against, "anzahl": len(data) + len(against), "urteil": verdict}


def check_sentence(check: Mapping[str, Any]) -> str:
    if check.get("urteil") == "FEHLER":
        return "Gegenprüfung: Fehler, nicht bewertet."
    points = list(check["daten"]) + list(check["gegen"])
    if not points:
        return "Gegenprüfung: nichts dagegen."
    return f"Gegenprüfung {'würde ablehnen' if check['urteil'] == 'ABLEHNEN' else 'ok'}: {'; '.join(points)}."


def play(decision: Mapping[str, Any], candles: Sequence[Mapping[str, Any]],
         funding: Sequence[Sequence[float]] = ()) -> dict[str, Any] | None:
    """Paper result, or None while still running. Candles after the decision only (the first one starting at or after ``written_at``); stop first when a candle
    touches stop and a target; a candle that opens beyond the stop exits at its open (gap)."""
    plan = decision["plan"]
    entry, stop, t1 = float(plan["entry"]), float(plan["stop"]), float(plan["target1"])
    t2 = None if plan.get("target2") is None else float(plan["target2"])
    long = decision["action"] == "LONG"
    sign = 1 if long else -1
    first = float(decision["candle"]) + BAR_S
    try:   # decided later than the candle's close: the candle that was already running then is not played (its low may lie before)
        decided = datetime.fromisoformat(str(decision["written_at"]).replace("Z", "+00:00")).timestamp()
        if decided > first:
            first += -(-(decided - first) // BAR_S) * BAR_S
    except (KeyError, ValueError):
        pass
    after = [c for c in candles if float(c["time"]) >= first]
    if after and (float(after[0]["time"]) != first
                  or any(float(b["time"]) - float(a["time"]) != BAR_S for a, b in pairwise(after))):
        return {"outcome": "Daten fehlen", "r": None}   # first candle out of the window or a gap: never guessed
    window = after[:FILL_BARS]
    fill_at = fill = None
    for i, c in enumerate(window):
        if (float(c["low"]) <= entry) if long else (float(c["high"]) >= entry):
            fill_at, fill = i, (min(entry, float(c["open"])) if long else max(entry, float(c["open"])))
            break
        if (float(c["high"]) >= t1) if long else (float(c["low"]) <= t1):
            return {"outcome": "weggelaufen", "r": 0.0}
    if fill_at is None:
        return {"outcome": "nicht gefüllt", "r": 0.0} if len(window) == FILL_BARS else None
    risk = abs(entry - stop)
    held = after[fill_at:]
    fill_time = float(held[0]["time"])
    exits: list[tuple[float, float, float]] = []     # (fraction, price, time)
    left, outcome, best = 1.0, None, 0.0
    for j, c in enumerate(held):
        if j >= HOLD_BARS:
            prev = held[j - 1]
            exits.append((left, float(prev["close"]), float(prev["time"]) + BAR_S))
            left, outcome = 0.0, "Zeit"
            break
        high, low, opened, t = float(c["high"]), float(c["low"]), float(c["open"]), float(c["time"])
        if (low <= stop or (j > 0 and opened <= stop)) if long else (high >= stop or (j > 0 and opened >= stop)):
            base = fill if j == 0 else opened
            exits.append((left, min(stop, base) if long else max(stop, base), t + BAR_S))
            left, outcome = 0.0, ("Stop nach Ziel 1" if exits[:-1] else "Stop")
            break
        took_t1 = False
        if j > 0 and left == 1.0 and ((high >= t1) if long else (low <= t1)):
            if t2 is None:
                exits.append((1.0, t1, t + BAR_S))
                left, outcome = 0.0, "Ziel 1"
                break
            exits.append((0.5, t1, t + BAR_S))
            left, took_t1 = 0.5, True
        if j > 0 and not took_t1 and left < 1.0 and t2 is not None and ((high >= t2) if long else (low <= t2)):
            exits.append((left, t2, t + BAR_S))
            left, outcome = 0.0, "Ziel 2"
            break
        far = float(c["close"]) if j == 0 else (high if long else low)   # fill candle: its extreme may lie before the fill
        best = max(best, (far - fill) * sign / risk)
        if left == 1.0 and j == TIME_STOP_BARS - 1 and best < TIME_STOP_R:
            exits.append((1.0, float(c["close"]), t + BAR_S))
            left, outcome = 0.0, "Zeitstopp"
            break
    if outcome is None:
        return None
    gross = sum(frac * (price - fill) * sign for frac, price, _ in exits) / risk
    cost_r = fill * COST_PCT / 100 / risk
    end = max(t for _, _, t in exits)
    funding_r = 0.0
    for point in funding:
        ft, rate = float(point[0]), float(point[1])
        if fill_time < ft <= end:
            open_part = 1.0 - sum(frac for frac, _, t in exits if t <= ft)
            funding_r += open_part * rate / 100 * fill / risk * sign     # longs pay a positive rate, shorts receive it
    net = gross - cost_r - funding_r
    usdt = net * float(plan.get("risk_usdt") or 0)
    return {"outcome": outcome, "fill": round(fill, 1), "exits": [[round(f, 2), round(p, 1)] for f, p, _ in exits],
            "r_gross": round(gross, 3), "cost_r": round(cost_r, 3), "funding_r": round(funding_r, 4), "r": round(net, 3),
            "usdt": round(usdt, 2), "bars": int((end - fill_time) // BAR_S)}


def settle(records: list[dict[str, Any]], model: Mapping[str, Any], log_path: Path, now: float) -> list[dict[str, Any]]:
    candles = closed_candles(model)
    funding = [p for p in (model.get("funding") or {}).get("points") or [] if len(p) >= 2]
    out = []
    settled = {r.get("decision_id") for r in records if r.get("kind") == "result"}
    for r in list(records):
        if r.get("kind") != "decision" or r["id"] in settled:
            continue
        result = play(r, candles, funding)
        if result is None:
            if now - float(r["candle_epoch"]) < GIVE_UP_S:
                continue
            result = {"outcome": "Daten fehlen", "r": None}   # never finished on the candles we have: not counted
        out.append(append_log(log_path, {"schema": SCHEMA, "rule": RULE, "kind": "result", "decision_id": r["id"],
                                         "action": r["action"], **result, "written_at": _iso(now)}, records))
    return out


def run(model: Mapping[str, Any], log_path: Path, now: float | None = None) -> dict[str, Any]:
    now = now if now is not None else datetime.now(UTC).timestamp()
    records = read_log(log_path)
    candles = closed_candles(model)
    summary: dict[str, Any] = {"rule": RULE, "results": [], "setup": None}
    for r in settle(records, model, log_path, now):
        summary["results"].append({k: r.get(k) for k in ("decision_id", "action", "outcome", "r", "usdt")})
    if len(candles) >= DAY_BARS + 2 and now - (float(candles[-1]["time"]) + BAR_S) <= STALE_S:
        today = _day(now)
        if not any(r.get("kind") == "card" and r.get("day") == today for r in records):
            card = day_card(model, candles)
            append_log(log_path, {"schema": SCHEMA, "rule": RULE, "kind": "card", "day": today, **card, "written_at": _iso(now)}, records)
            summary["card"] = card
    hit = find(model, records, now)
    if "zone" not in hit:
        summary["waiting"] = hit.get("why")
    else:
        last = candles[-1]
        zone, grab_hit, plan, problem = hit["zone"], hit["hit"], hit["plan"], hit["problem"]
        try:   # the check must never stop or change a SNIPE-1 record
            check = counter_check(model, candles, zone, grab_hit, plan, all_zones(model, candles), hit["bias"], now)
        except Exception as exc:  # noqa: BLE001
            check = {"version": "gegen/1", "daten": [], "gegen": [], "anzahl": 0, "urteil": "FEHLER", "fehler": repr(exc)[:200]}
        base = {"schema": SCHEMA, "rule": RULE, "candle": last["time"], "candle_epoch": float(last["time"]) + BAR_S,
                "price": float(last["close"]), "bias": hit["bias"], "zone": _zone_record(zone), "direction": grab_hit["direction"],
                "extreme": grab_hit["extreme"], "evidence": grab_hit["evidence"], "plan": plan, "rules": list(RULES),
                "gegenpruefung": check, "written_at": _iso(now)}
        if problem:
            record = append_log(log_path, {**base, "kind": "skip", "id": f"skip-{int(last['time'])}", "problem": problem}, records)
            summary["skip"] = {k: record[k] for k in ("direction", "problem", "price", "gegenpruefung")}
        else:
            record = append_log(log_path, {**base, "kind": "decision", "id": f"snipe-{int(last['time'])}", "action": grab_hit["direction"],
                                           "reason": sentence(grab_hit["direction"], zone, grab_hit, plan) + " " + check_sentence(check)},
                                    records)
            summary["setup"] = {k: record[k] for k in ("id", "action", "price", "plan", "reason", "gegenpruefung")}
    if records:
        summary["head"] = {"count": len(records), "hash": records[-1]["hash"]}
    return summary


def option_kind(decision: Mapping[str, Any]) -> str:
    """Which option evidence the setup zone had. The gamma estimate (Deribit) and an observed order book wall stay apart:
    "gamma_ob" = gamma level confirmed by a standing wall, "gamma" alone = estimate only."""
    zone = decision.get("zone") or {}
    groups = zone.get("groups")
    if groups is None:   # records written before the counter check (05.12.2026) kept only the merged reasons
        return "Optionen, Art unbekannt" if "Optionen" in (zone.get("reasons") or []) else "ohne Optionen"
    if "gamma_ob" in groups:
        return "Gamma mit Orderbuch-Mauer"
    return "nur Gamma-Schätzung" if "gamma" in groups else "ohne Optionen"


def _stats(rs: Sequence[float], setups: int) -> dict[str, Any]:
    return {"setups": setups, "trades": len(rs), "sum_r": round(sum(rs), 3), "mean_r": round(sum(rs) / len(rs), 3) if rs else None}


def _split(decisions: Sequence[Mapping[str, Any]], results: Mapping[str, Mapping[str, Any]], key: Any) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for d in decisions:
        groups.setdefault(key(d), []).append(d)
    return {name: _stats([float(results[d["id"]]["r"]) for d in ds if d["id"] in results
                          and results[d["id"]]["outcome"] not in NO_TRADE], len(ds)) for name, ds in sorted(groups.items())}


def _check_state(d: Mapping[str, Any]) -> str:
    check = d.get("gegenpruefung")
    if not isinstance(check, Mapping) or check.get("urteil") not in ("OK", "ABLEHNEN"):
        return "ohne Prüfung"
    return "würde ablehnen" if check["urteil"] == "ABLEHNEN" else "ok"


def side_verdicts(setups: int, by_check: Mapping[str, Mapping[str, Any]], by_option: Mapping[str, Mapping[str, Any]]) -> dict[str, str]:
    """The two extra verdicts, with the limits fixed in the plan; nothing before the SNIPE-1 verdict at 30 setups."""
    if setups < 30:
        return {"gegenpruefung": "noch kein Urteil (vor 30 Setups)", "optionen": "noch kein Urteil (vor 30 Setups)"}
    out = {}
    rej, ok = by_check.get("würde ablehnen") or {}, by_check.get("ok") or {}
    if (rej.get("trades") or 0) < CHECK_MIN_REJECTED or (ok.get("trades") or 0) < CHECK_MIN_REJECTED:
        out["gegenpruefung"] = "zu wenig Daten"
    elif round(ok["mean_r"] - rej["mean_r"], 3) >= CHECK_MIN_GAP_R:
        out["gegenpruefung"] = "hilft: Vorschlag SNIPE-2 mit Gegenprüfung als Regel, neue Zählung"
    else:
        out["gegenpruefung"] = "hilft nicht: bleibt nur Anzeige"
    plain = by_option.get("ohne Optionen") or {}
    opt = [v for k, v in by_option.items() if k.startswith(("Gamma", "nur Gamma"))]
    rs_n = sum(v["trades"] for v in opt)
    if (plain.get("trades") or 0) < GAMMA_MIN_PER_GROUP or rs_n < GAMMA_MIN_PER_GROUP:
        out["optionen"] = "zu wenig Daten"
    else:
        mean_opt = sum(v["sum_r"] for v in opt) / rs_n
        out["optionen"] = ("Optionen-Zonen helfen" if round(mean_opt - plain["mean_r"], 3) >= GAMMA_MIN_GAP_R
                           else "kein Vorteil: Optionen künftig kein eigener Grund, nur Anzeige")
    return out


def level_option_split(watch: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Level shadow (``data/journal/tim_level_watch.json``) split by option evidence, same visit rule for every zone:
    a zone with a "Gamma-Zone" label (gamma level + order book wall), one with only "Opt ..." labels (gamma estimate),
    one without either. "abgelehnt" = the price went back the way it came."""
    out: dict[str, dict[str, Any]] = {}
    for visit in (watch or {}).get("visits") or []:
        if visit.get("outcome") == "nicht erreicht" or not visit.get("geprueft"):
            continue  # the zone was never touched, or nobody checked it (before ruleset 1.4)
        labels = [str(x) for x in visit.get("labels") or []]
        kind = ("Gamma mit Orderbuch-Mauer" if any(x.startswith("Gamma-Zone") for x in labels)
                else "nur Gamma-Schätzung" if any(x.startswith("Opt ") for x in labels) else "ohne Optionen")
        row = out.setdefault(kind, {"besuche": 0, "abgelehnt": 0})
        row["besuche"] += 1
        row["abgelehnt"] += visit.get("outcome") == "abgelehnt"
    for row in out.values():
        row["quote"] = round(row["abgelehnt"] / row["besuche"], 3) if row["besuche"] else None
    return dict(sorted(out.items()))


def report(records: Sequence[Mapping[str, Any]], since: float | None = None) -> dict[str, Any]:
    """Counts over the whole log (or decisions after ``since``), newest setups in plain words."""
    decisions = [r for r in records if r.get("kind") == "decision" and (since is None or float(r["candle_epoch"]) >= since)]
    skips = [r for r in records if r.get("kind") == "skip" and (since is None or float(r["candle_epoch"]) >= since)]
    results = {r["decision_id"]: r for r in records if r.get("kind") == "result"}
    done = [results[d["id"]] for d in decisions if d["id"] in results and results[d["id"]]["outcome"] not in NO_TRADE]
    rs = [float(r["r"]) for r in done]
    by_note = {n: sum(1 for d in decisions if d["plan"].get("note") == n) for n in ("A", "B")}
    by_check = _split(decisions, results, _check_state)
    by_option = _split(decisions, results, option_kind)
    reasons_skip: dict[str, int] = {}
    for s in skips:
        key = str(s.get("problem")).split(" ")[0] if str(s.get("problem")).startswith("Stop") else str(s.get("problem"))
        reasons_skip[key] = reasons_skip.get(key, 0) + 1
    return {"rule": RULE, "setups": len(decisions), "by_note": by_note, "trades": len(rs),
            "open": sum(1 for d in decisions if d["id"] not in results),
            "not_filled": sum(1 for d in decisions if results.get(d["id"], {}).get("outcome") in ("nicht gefüllt", "weggelaufen")),
            "sum_r": round(sum(rs), 3), "mean_r": round(sum(rs) / len(rs), 3) if rs else None, "wins": sum(1 for r in rs if r > 0),
            "sum_usdt": round(sum(float(r.get("usdt") or 0) for r in done), 2), "skips": reasons_skip,
            "verdict_at": 30,
            "gegenpruefung": by_check, "optionen": by_option,
            "zusatz_urteile": side_verdicts(len(decisions), by_check, by_option) if since is None
            else {"gegenpruefung": "nur im Gesamtbericht (ohne --days)", "optionen": "nur im Gesamtbericht (ohne --days)"},
            "last": [{"zeit": _local(float(d["candle_epoch"])), "aktion": d["action"], "note": d["plan"].get("note"),
                      "einstieg": d["plan"]["entry"], "stop": d["plan"]["stop"], "ziel1": d["plan"].get("target1"),
                      "ziel2": d["plan"].get("target2"), "grund": d.get("reason"),
                      "gegenpruefung": _check_state(d), "optionen": option_kind(d),
                      "ergebnis": results.get(d["id"], {}).get("outcome"), "r": results.get(d["id"], {}).get("r")}
                     for d in decisions[-10:]]}
