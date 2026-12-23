"""Level-Übersicht: every level on the chart compressed into a few zones, for the trader to read at a glance.

Uzi 12.11.2026: "alle Level aufm Chart zu einer Analyse", "komprimieren und übersichtlich darstellen". The chart
draws dozens of lines (day/week/month/quarter/year value, highs and lows, naked POCs, anchored VWAPs with the
weekly ±2σ band, sessions, Initial Balance, 1h/4h trend lines, Strong High/Low and BOS targets). This module puts
all of them on one price axis, merges lines that lie close together into zones, weighs each zone with a fixed
table (higher timeframe = more weight) and names, for the current price: the zones above and below, the structure,
and for each side where a reaction would start, where it would be wrong and where it would aim.

Uzi, same day: TIM should decide which zones to watch, track the price decisions there and read the range as the
trade (edge to edge), spotting where volume decides and decides again. So the overview picks a watch zone on each
side (the nearest one of at least medium weight), calls the space between them the range, marks zones where the
Live-Orderflow-Lage shows absorption, and ``update`` keeps a shadow log of every visit to a watch zone with its
outcome: abgelehnt (price left on the side it came from) or akzeptiert (price went through).

Display and shadow log only. It places no order and changes no plan. The weights are fixed by hand
(``RULESET``), not learned: the studies S22 to S30 found no proven edge in level reactions on BTC after costs, and
the section says so. It does not touch the frozen Chart-Urteil (src/dashboard/chart_verdict.py).

Only values known at ``at`` are used (closed candles with close_time <= at), as in ``chart_verdict.chart_lage``.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

RULESET = "level-uebersicht/1.4"  # 1.2: the watch follows the fresh 1-minute price, never a stale one
# 1.3 (Uzi 10.12.2026 "go band"): a closed visit also counts the orderflow in a band of BAND_PCT around the zone
# (``orderflow_band``). Exactly in the zone missed most orders: line zones (low = high) were almost always empty
# (31 of 43 visits on 09.12. with 0 BTC, hundreds of BTC within ±0.25 %). ``orderflow`` keeps the narrow count.
# Also 1.3 (Uzi 10.12. "go perp zonen"): the same two counts from the Binance perp store (``orderflow_perp``,
# ``orderflow_perp_band``), as a note only. At 51.100 on 09.12. the perp showed ~679 BTC large orders in the zone,
# the spot store 73. Nothing decides on the perp counts yet.
# 1.4 (22.12.2026): a visit opens near a zone already. If neither price nor wick reached the zone and the price left
# again, the outcome is ``nicht erreicht`` instead of ``abgelehnt`` (333 of 444 visits since 09.12. never touched it).
ATR_PERIOD = 14
ZONE_ATR = 0.5  # lines closer than this share of the 1h ATR(14) form one zone ...
ZONE_PCT = 0.0025  # ... and never closer than 0.25 % of the price (1.0 used 0.25 ATR: 49 lines stayed 30 zones)
ZONE_MAX = 3  # a zone is never wider than this many widths, so a chain of lines cannot swallow the chart
REACH_PCT = 0.05  # zones within 5 % of the price count as "in Reichweite"; a watch zone is looked for there first
# Costs of one round trip as a share of the price: study E0 (12.11.2026) measured 0.14 R at a 2.0 % stop with
# Bitunix fees, slippage and funding (S27), so about 0.28 %. A reading is given no stop tighter than MIN_STOP_PCT.
COST_PCT = 0.0028
MIN_STOP_PCT = 0.02
MIN_RR = 2.0  # net reward per risk below which a reading is called "lohnt nicht"
STOP_ATR = 0.5  # "wrong beyond the zone": zone edge plus this share of the ATR
STRUCTURE_TFS = ("1h", "4h")
TREND_TFS = ("1h", "4h")
SHOWN = 3  # zones listed per side
LABELS_SHOWN = 5  # line names listed per zone
STRONG, MEDIUM = 6, 3  # zone weight from which it is called stark / mittel
# Fixed weights per timeframe of a line. Higher timeframe = more weight; set by hand before any look at results.
TF_WEIGHT = {"1Y": 5, "1Q": 4, "1M": 4, "1W": 3, "1D": 2, "4h": 2, "1h": 1}
GROUP_WEIGHT = {"session": 1, "ib": 1, "running": 1}
SKIPPED_GROUPS = ("fib",)
DEFAULT_PATH = Path("data/journal/tim_level_watch.json")
SCHEMA = "tim_level_watch/1"
START_MINUTES = 15  # orderflow of the first minutes of a visit, before its outcome
START_MARGIN_MINUTES = 5
MAX_PRICE_AGE = timedelta(minutes=6)  # older than this the price is stale: the watch waits instead of guessing
MAX_VISITS = 500  # closed visits kept in the shadow log
BAND_PCT = 0.0025  # band around a zone for ``orderflow_band``, same share as ZONE_PCT (fixed before any look at results)
MISSING = ("Single Prints der Woche", "Liquidations-Heatmap", "Footprint je Preisstufe")  # on the chart, not in this overview


def _time(value: Any) -> datetime:
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _p(value: float | None) -> str:
    return "–" if value is None else f"{value:,.0f}".replace(",", ".")


def atr(candles: Sequence[Mapping[str, Any]], period: int = ATR_PERIOD) -> float | None:
    """Mean true range of the last ``period`` closed candles."""
    if len(candles) < period + 1:
        return None
    ranges = []
    for previous, candle in zip(candles[-period - 1:-1], candles[-period:]):
        ranges.append(max(candle["high"] - candle["low"], abs(candle["high"] - previous["close"]), abs(candle["low"] - previous["close"])))
    return sum(ranges) / period


def _last_minute(rows: Sequence[Mapping[str, Any]] | None, at: datetime) -> tuple[datetime, float] | None:
    """(close time, close) of the newest 1-minute candle that closed by ``at``; broken rows are skipped."""
    best: tuple[datetime, float] | None = None
    for row in rows or []:
        try:
            closed, close = _time(row["open_time"]) + timedelta(minutes=1), float(row["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if closed <= at and close > 0 and (best is None or closed > best[0]):
            best = (closed, close)
    return best


def collect(series: Mapping[str, Sequence[Mapping[str, Any]]], at: datetime, trades: Mapping[str, Any] | None = None,
            lage: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Every line of the chart as ``{"label", "price", "weight", "group"}`` plus price, ATR and structure at ``at``."""
    from src.dashboard.chart_live import level_drawings, market_structure, trend_drawings
    from src.dashboard.chart_model import analytical_series
    from src.dashboard.chart_verdict import orderflow_view
    from src.dashboard.htf_levels import build_htf_levels

    at = _time(at)
    clean = analytical_series(series, at)  # closed candles with close_time <= at only
    base = clean.get("30m") or clean.get("15m") or clean.get("1h") or []
    if not base:
        return None
    price, price_as_of, price_tf = float(base[-1]["close"]), base[-1]["close_time"], "30m" if clean.get("30m") else "15m" if clean.get("15m") else "1h"
    minute = _last_minute(series.get("1m"), at)
    if minute and minute[0] > price_as_of:  # the newest closed 1-minute candle: the 30m close can be half an hour old
        price_as_of, price, price_tf = minute[0], minute[1], "1m"
    lines: list[dict[str, Any]] = []

    def add(label: str, value: Any, weight: int, group: str) -> None:
        if value is None or float(value) <= 0:
            return
        lines.append({"label": label, "price": round(float(value), 2), "weight": weight, "group": group})

    for drawing in level_drawings(clean, at, trades):
        if drawing["group"] in SKIPPED_GROUPS:
            continue
        weight = TF_WEIGHT.get(drawing.get("tf") or "", GROUP_WEIGHT.get(drawing["group"], 1))
        add(drawing["label"].split(" · ")[0], drawing.get("price"), weight, drawing["group"])
    htf = build_htf_levels(clean, at, price)
    for item in htf.get("vwaps") or []:
        add(f"{item['tf']} VWAP", item.get("value"), TF_WEIGHT.get(item["tf"], 1), "vwap")
        if item.get("key") == "week":  # the weekly VWAP carries its ±2σ band on the chart
            add("1W VWAP +2σ", item.get("upper2"), 2, "vwap_bands")
            add("1W VWAP −2σ", item.get("lower2"), 2, "vwap_bands")
    for profile in htf.get("profiles") or []:
        if profile["tf"] in ("1Q", "1Y") and profile.get("high") and profile.get("low"):
            add(f"{profile['tf']} Mitte", (profile["high"] + profile["low"]) / 2, TF_WEIGHT[profile["tf"]], "mid")
    structure: dict[str, Any] = {}
    for tf in STRUCTURE_TFS:
        candles = clean.get(tf) or []
        if len(candles) < 10:
            continue
        state = market_structure(candles, tf)
        structure[tf] = state["trend"] or "unklar"
        if state.get("protected"):
            name = "Strong Low" if state["trend"] == "UP" else "Strong High" if state["trend"] == "DOWN" else "geschütztes Level"
            add(f"{tf} {name}", state["protected"]["price"], TF_WEIGHT[tf] + 1, "structure")
        if state.get("target"):
            add(f"{tf} BOS-Ziel", state["target"]["price"], TF_WEIGHT[tf], "structure")
    for tf in TREND_TFS:
        for line in trend_drawings(clean.get(tf) or [], tf):
            if not line.get("broken"):
                add(line["label"], line["price"], TF_WEIGHT[tf], "trend")
    return {"as_of": at.isoformat(), "price": price, "price_as_of": price_as_of.isoformat(), "price_tf": price_tf, "atr": atr(clean.get("1h") or []), "lines": lines, "structure": structure,
            "orderflow": orderflow_view(lage, at),  # None unless fresh and taken around ``at``
            "source": "echte Trades" if trades and trades.get("days") else "Kerzen-Näherung"}


def zones(lines: Sequence[Mapping[str, Any]], price: float, tolerance: float,
          orderflow: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Lines merged into zones: a line joins the zone below it when it lies within ``tolerance`` of that zone's top.

    With a fresh orderflow view a zone is marked ``absorption`` when the Lage saw absorption at a level inside it.
    """
    absorbed = [level["price"] for level in (orderflow or {}).get("levels") or [] if level.get("absorption")]
    out: list[dict[str, Any]] = []
    for line in sorted(lines, key=lambda item: item["price"]):
        if out and line["price"] - out[-1]["high"] <= tolerance and line["price"] - out[-1]["low"] <= ZONE_MAX * tolerance:
            zone = out[-1]
            zone["high"] = line["price"]
            if line["label"] not in zone["labels"]:
                zone["labels"].append(line["label"])
                zone["weight"] += line["weight"]
        else:
            out.append({"low": line["price"], "high": line["price"], "labels": [line["label"]], "weight": line["weight"]})
    for zone in out:
        zone["mid"] = round((zone["low"] + zone["high"]) / 2, 2)
        zone["strength"] = "stark" if zone["weight"] >= STRONG else "mittel" if zone["weight"] >= MEDIUM else "schwach"
        zone["side"] = "am Kurs" if zone["low"] - tolerance <= price <= zone["high"] + tolerance else "über" if zone["low"] > price else "unter"
        zone["distance_pct"] = round((zone["mid"] - price) / price * 100, 2)
        zone["absorption"] = any(zone["low"] - tolerance <= value <= zone["high"] + tolerance for value in absorbed)
    return out


def _bias(structure: Mapping[str, str]) -> str:
    states = [structure[tf] for tf in STRUCTURE_TFS if tf in structure]
    if states and all(state == "UP" for state in states):
        return "aufwärts"
    if states and all(state == "DOWN" for state in states):
        return "abwärts"
    return "gemischt" if states else "unbekannt"


def _reading(side: str, start: Mapping[str, Any] | None, aim: Mapping[str, Any] | None, pad: float, bias: str) -> dict[str, Any] | None:
    """One side read from the zones: react at ``start``, wrong beyond it, aim at the next zone on the way."""
    if not start or not aim:
        return None
    long = side == "LONG"
    entry = start["high"] if long else start["low"]  # the zone's edge facing the price
    stop = start["low"] - pad if long else start["high"] + pad
    widened = abs(entry - stop) < MIN_STOP_PCT * entry  # a stop this tight is eaten by the costs
    if widened:
        stop = entry * (1 - MIN_STOP_PCT) if long else entry * (1 + MIN_STOP_PCT)
    target = aim["low"] if long else aim["high"]
    risk, reward, cost = abs(entry - stop), abs(target - entry), COST_PCT * entry
    if risk <= 0 or reward <= 0:
        return None
    with_structure = (bias == "aufwärts" and long) or (bias == "abwärts" and not long)
    against = (bias == "aufwärts" and not long) or (bias == "abwärts" and long)
    net = (reward - cost) / (risk + cost)  # what is left per unit lost, costs paid on both outcomes
    return {"side": side, "zone": start, "entry": round(entry, 2), "stop": round(stop, 2), "target": round(target, 2),
            "stop_pct": round(risk / entry * 100, 2), "stop_widened": widened, "rr": round(reward / risk, 2),
            "cost_r": round(cost / risk, 2), "rr_net": round(net, 2), "worth": net >= MIN_RR, "aim": aim,
            "structure": "mit der Struktur" if with_structure else "gegen die Struktur" if against else "Struktur gemischt"}


def _watch(side_zones: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The zone to watch on one side: the nearest of at least medium weight within reach, else the nearest zone."""
    near = [zone for zone in side_zones if abs(zone.get("distance_pct", 0.0)) <= REACH_PCT * 100]
    return next((zone for zone in near if zone["weight"] >= MEDIUM), side_zones[0] if side_zones else None)


def build(series: Mapping[str, Sequence[Mapping[str, Any]]], now: datetime | None = None,
          trades: Mapping[str, Any] | None = None, lage: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """The whole overview at ``now``; None without candles."""
    now = now or datetime.now(timezone.utc)
    data = collect(series, now, trades, lage)
    if not data:
        return None
    price = data["price"]
    tolerance = max(ZONE_ATR * data["atr"] if data["atr"] else 0.0, ZONE_PCT * price)
    pad = STOP_ATR * data["atr"] if data["atr"] else 2 * tolerance
    all_zones = zones(data["lines"], price, tolerance, data["orderflow"])
    here = next((zone for zone in all_zones if zone["side"] == "am Kurs"), None)
    above = [zone for zone in all_zones if zone["side"] == "über"]
    below = [zone for zone in all_zones if zone["side"] == "unter"][::-1]  # nearest first
    bias = _bias(data["structure"])
    upper, lower = _watch(above), _watch(below)
    span = None
    if upper and lower and upper["low"] > lower["high"]:
        width = upper["low"] - lower["high"]
        span = {"low": lower["high"], "high": upper["low"], "mid": round((upper["low"] + lower["high"]) / 2, 2),
                "width_pct": round(width / price * 100, 2), "position": round((price - lower["high"]) / width, 2)}
    flow = data["orderflow"]
    return {"ruleset": RULESET, "as_of": data["as_of"], "price": price, "price_as_of": data["price_as_of"], "price_tf": data["price_tf"],
            "price_stale": _time(data["as_of"]) - _time(data["price_as_of"]) > MAX_PRICE_AGE, "atr": data["atr"], "tolerance": round(tolerance, 2),
            "pad": round(pad, 2), "lines": len(data["lines"]), "zones": len(all_zones),
            "near": sum(1 for zone in all_zones if abs(zone["distance_pct"]) <= REACH_PCT * 100), "here": here,
            "above": above[:SHOWN], "below": below[:SHOWN], "all": sorted(all_zones, key=lambda zone: -zone["high"]), "watch": {"upper": upper, "lower": lower}, "range": span,
            "structure": data["structure"], "bias": bias, "source": data["source"],
            "orderflow": {"direction": flow.get("direction"), "strength": flow.get("strength")} if flow else None,
            "long": _reading("LONG", lower, upper, pad, bias), "short": _reading("SHORT", upper, lower, pad, bias)}


def _zone_text(zone: Mapping[str, Any]) -> str:
    span = _p(zone["low"]) if zone["high"] - zone["low"] < 1 else f"{_p(zone['low'])}–{_p(zone['high'])}"
    flow = ", Absorption gesehen" if zone.get("absorption") else ""
    labels = list(zone["labels"][:LABELS_SHOWN]) + ([f"+{len(zone['labels']) - LABELS_SHOWN} weitere"] if len(zone["labels"]) > LABELS_SHOWN else [])
    return f"{span} ({zone['strength']}, {zone['distance_pct']:+.2f} %{flow}): {', '.join(labels)}"


def _range_text(view: Mapping[str, Any]) -> str:
    span, watch = view.get("range"), view.get("watch") or {}
    if view.get("here"):
        return "Kurs steht in einer Zone: hier wird gerade entschieden. Abwarten, ob sie hält oder bricht."
    if not span:
        missing = "oben" if not watch.get("upper") else "unten"
        return f"Keine Range: {missing} liegt keine Zone mehr."
    where = "im unteren Drittel" if span["position"] < 1 / 3 else "im oberen Drittel" if span["position"] > 2 / 3 else "in der Mitte"
    return (f"Range {_p(span['low'])} bis {_p(span['high'])} ({span['width_pct']:.2f} % breit), Mitte {_p(span['mid'])}. "
            f"Kurs {where}. Im Auge behalten: unten {_p(watch['lower']['low'])}, oben {_p(watch['upper']['high'])}.")


def _reading_text(reading: Mapping[str, Any] | None, side: str) -> str:
    if not reading:
        return f"{side}: keine Zone mit Ziel auf dieser Seite."
    wrong = "unter" if side == "Long" else "über"
    stop = f"Stop {reading['stop_pct']:.2f} %" + (" (auf Mindestweite gesetzt)" if reading.get("stop_widened") else "")
    verdict = "" if reading.get("worth") else ", lohnt so nicht"
    return (f"{side} an {_p(reading['entry'])}, falsch {wrong} {_p(reading['stop'])}, Ziel {_p(reading['target'])} "
            f"({stop}, Kosten ca. {reading['cost_r']:.2f} R, nach Kosten {reading['rr_net']:.1f} R{verdict}, {reading['structure']})")


def text(view: Mapping[str, Any] | None) -> str:
    """The overview as a few plain lines (for a message or a log)."""
    if not view:
        return "Level-Übersicht: keine Kerzen."
    rows = [f"Kurs {_p(view['price'])}, Struktur {view['bias']} "
            f"({', '.join(f'{tf} {state}' for tf, state in view['structure'].items()) or 'keine Daten'}). "
            f"{view['lines']} Linien in {view['zones']} Zonen, {view['near']} davon in Reichweite."]
    rows.append(_range_text(view))
    if view.get("here"):
        rows.append("Am Kurs: " + _zone_text(view["here"]))
    rows += ["Darüber: " + _zone_text(zone) for zone in view["above"]] or ["Darüber: keine Zone."]
    rows += ["Darunter: " + _zone_text(zone) for zone in view["below"]] or ["Darunter: keine Zone."]
    rows += [_reading_text(view.get("long"), "Long"), _reading_text(view.get("short"), "Short")]
    return "\n".join(rows)


def _all_zones_html(view: Mapping[str, Any]) -> str:
    """Every zone with every line name, highest first, folded: the short lists above name only the nearest."""
    from src.dashboard.helpers import _safe

    items = view.get("all") or []
    if not items:
        return ""
    rows = []
    for zone in items:
        span = _p(zone["low"]) if zone["high"] - zone["low"] < 1 else f"{_p(zone['low'])}–{_p(zone['high'])}"
        here = " tc-levels__here" if zone["side"] == "am Kurs" else ""
        flow = " · Absorption" if zone.get("absorption") else ""
        rows.append(f"<tr class='tc-levels__row{here}'><td>{_safe(span)}</td><td>{zone['distance_pct']:+.2f} %</td>"
                    f"<td>{_safe(zone['strength'])}{flow}</td><td>{_safe(', '.join(zone['labels']))}</td></tr>")
    return (f"<details class='tc-levels__all'><summary>Alle {len(items)} Zonen mit allen Linien</summary>"
            "<div class='table-wrap'><table><thead><tr><th>Zone</th><th>Abstand</th><th>Stärke</th><th>Linien</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div></details>")


def render_de(view: Mapping[str, Any] | None, state: Mapping[str, Any] | None = None) -> str:
    """Section "Level-Übersicht" for the chart page: short, readable on a phone."""
    from src.dashboard.helpers import _safe

    head = f"<section class='cc-section tc-levels' data-levels='{RULESET}'><p class='cc-section__eyebrow'>Level-Übersicht</p>"
    if not view:
        return head + "<p class='empty'>Keine Kerzen: keine Level-Übersicht.</p></section>"
    structure = ", ".join(f"{tf} {state}" for tf, state in view["structure"].items()) or "keine Daten"
    out = [head, f"<p><b>Kurs {_safe(_p(view['price']))}</b>, Struktur <b>{_safe(view['bias'])}</b> ({_safe(structure)}). "
                 f"{view['lines']} Linien zu {view['zones']} Zonen zusammengefasst, {view['near']} davon innerhalb von "
                 f"{REACH_PCT * 100:.0f} %.</p>",
           f"<p>{_safe(_range_text(view))}</p>"]
    if view.get("orderflow") and view["orderflow"].get("direction"):
        out.append(f"<p class='cc-note'>Orderflow-Welle: {_safe(str(view['orderflow']['direction']))}"
                   f"{' (' + _safe(str(view['orderflow']['strength'])) + ')' if view['orderflow'].get('strength') else ''}.</p>")
    else:
        out.append("<p class='cc-note'>Orderflow-Lage nicht frisch: ob an den Zonen Volumen entscheidet, ist gerade nicht zu sehen.</p>")

    def rows(title: str, items: Sequence[Mapping[str, Any]]) -> str:
        if not items:
            return f"<p><b>{title}:</b> keine Zone.</p>"
        return f"<p><b>{title}:</b></p><ul>" + "".join(f"<li>{_safe(_zone_text(zone))}</li>" for zone in items) + "</ul>"

    if view.get("here"):
        out.append(rows("Am Kurs", [view["here"]]))
    out.append(rows("Darüber", view["above"]))
    out.append(rows("Darunter", view["below"]))
    out.append(_all_zones_html(view))
    out.append("<p><b>Lesart:</b></p><ul>" + f"<li>{_safe(_reading_text(view.get('long'), 'Long'))}</li>"
               + f"<li>{_safe(_reading_text(view.get('short'), 'Short'))}</li></ul>")
    if state:
        counts = summary(state)
        out.append(f"<p class='cc-note'>Beobachtet seit {_safe(str(state.get('started_at', ''))[:10])}: {counts['closed']} Besuche an "
                   f"beobachteten Zonen, {counts['rejected']} abgelehnt, {counts['accepted']} akzeptiert, {counts['unreached']} nicht erreicht, {counts['unchecked']} ungeprüft, {counts['open']} offen.</p>")
    out.append("<p class='cc-note'>Nur Analyse und Anzeige (" + RULESET + "): keine Order, kein Plan wird geändert. Zonen = Linien näher als "
               f"{ZONE_ATR} × 1h-ATR, mindestens {ZONE_PCT * 100:.2f} % vom Kurs; Gewicht nach Zeitrahmen fest von Hand gesetzt, nicht "
               f"aus Daten gelernt. Stop nie enger als {MIN_STOP_PCT * 100:.0f} %, Kosten mit {COST_PCT * 100:.2f} % je Trade gerechnet (Studie E0). "
               "Level-Reaktionen haben in den Studien S22 bis S30 nach Kosten keinen belegten Vorteil gezeigt. "
               f"Linien aus {_safe(view.get('source', ''))}. Nicht enthalten: {_safe(', '.join(MISSING))}.</p>")
    return "".join(out) + "</section>"


# --- Schatten: Besuche an beobachteten Zonen ---------------------------------------------------------------------


def load(path: Path = DEFAULT_PATH) -> dict[str, Any] | None:
    target = Path(path)
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _save(state: Mapping[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)


def summary(state: Mapping[str, Any]) -> dict[str, int]:
    visits = state.get("visits") or []
    return {"open": len(state.get("open") or []), "closed": len(visits),
            "rejected": sum(1 for visit in visits if visit["outcome"] == "abgelehnt" and visit.get("geprueft")),
            "accepted": sum(1 for visit in visits if visit["outcome"] == "akzeptiert" and visit.get("geprueft")),
            "unchecked": sum(1 for visit in visits if not visit.get("geprueft")),  # also every visit before ruleset 1.4
            "unreached": sum(1 for visit in visits if visit["outcome"] == "nicht erreicht" and visit.get("geprueft"))}


def reaction(trades: Mapping[str, Any] | None, low: float, high: float, start: Any, end: Any) -> dict[str, Any] | None:
    """Orderflow inside a zone during a visit (Uzi 07.12.2026: Reaktionen an Preiszonen mit dem Orderflow verbinden).

    From the footprint store that the runtime already holds: large taker orders (bubbles, ``[ms, price, qty, side]``)
    and the footprint rows (``[bucket_s, level, bid, ask]``: bid = aggressive sellers, ask = aggressive buyers) whose
    price lies in ``low``..``high`` and whose time lies in the visit (rows: only whole buckets inside the window). Only counted, nothing decided. None without data."""
    if not trades:
        return None
    try:
        t0, t1 = _time(start).timestamp(), _time(end).timestamp()
    except (TypeError, ValueError):
        return None
    if t1 < t0:
        return None
    first = _time(start).astimezone(timezone.utc)
    days = {(first + timedelta(days=i)).date().isoformat() for i in range(int((t1 - t0) // 86400) + 2)}
    width = float(trades.get("bucket_seconds") or 300)
    out = {"kaeufe_gross_n": 0, "kaeufe_gross_btc": 0.0, "verkaeufe_gross_n": 0, "verkaeufe_gross_btc": 0.0,
           "kaeufe_btc": 0.0, "verkaeufe_btc": 0.0}
    seen = False
    for day in days:
        for row in (trades.get("bubbles") or {}).get(day) or []:
            try:
                ms, price, qty, side = float(row[0]), float(row[1]), float(row[2]), int(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if t0 <= ms / 1000 <= t1 and low <= price <= high:
                key = "kaeufe_gross" if side > 0 else "verkaeufe_gross"
                out[key + "_n"] += 1
                out[key + "_btc"] += qty
        for row in (trades.get("days") or {}).get(day) or []:
            try:
                bucket, level, bid, ask = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            except (TypeError, ValueError, IndexError):
                continue
            if t0 <= bucket and bucket + width <= t1 and low <= level <= high:  # only whole buckets inside the window
                seen = True
                out["verkaeufe_btc"] += bid
                out["kaeufe_btc"] += ask
    if not seen and not out["kaeufe_gross_n"] and not out["verkaeufe_gross_n"]:
        return None
    out = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in out.items()}
    out["delta_btc"] = round(out["kaeufe_btc"] - out["verkaeufe_btc"], 3)
    return out


def _reached(visit: Mapping[str, Any], minutes: Sequence[Mapping[str, Any]] | None, left_at: datetime) -> bool | None:
    """Did the price or a 1-minute wick touch the zone itself? None: not provable.

    Proof of a touch is a price seen during the visit or a minute that lies wholly inside it. A wick in the first
    or last minute may be from just before or after the visit: that is no proof either way. Proof of no touch
    needs every minute from the opening one to ``left_at``, the close that showed the price outside."""
    from src.dashboard import zonen_urteil
    candles = zonen_urteil._kerzen(minutes)
    low, high, price = float(visit["low"]), float(visit["high"]), float(visit["entry_price"])
    if float(visit.get("hoch", price)) >= low and float(visit.get("tief", price)) <= high:
        return True
    opened = _time(visit["opened_at"])
    closed = _time(visit["closed_at"]) if visit.get("closed_at") else left_at
    step = timedelta(minutes=1)
    edge = False
    for begin, top, bottom, _ in candles:
        if begin + step <= opened or begin >= closed or not (top >= low and bottom <= high):
            continue
        if begin >= opened and begin + step <= closed:
            return True
        edge = True
    have = {begin for begin, *_ in candles}
    minute = opened.replace(second=0, microsecond=0)
    if minute >= left_at or edge:
        return None
    while minute < left_at:
        if minute not in have:
            return None
        minute += step
    return False


def track(state: Mapping[str, Any] | None, view: Mapping[str, Any], previous_price: float | None = None,
          trades: Mapping[str, Any] | None = None, perp: Mapping[str, Any] | None = None,
          minutes: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """One step of the shadow log, pure: close visits the price has left, open one when it stands in a zone.

    A visit starts when the price stands in a zone and it is known from which side it came (the price of the step
    before). It ends when the price is more than ``pad`` outside the zone: on the side it came from = abgelehnt,
    on the other side = akzeptiert. Back without touching the zone = nicht erreicht, not provable = ungeprüft. Nothing here feeds a plan or an order.
    """
    out = {"schema": SCHEMA, "ruleset": RULESET, "started_at": (state or {}).get("started_at") or view["as_of"],
           "open": [], "visits": list((state or {}).get("visits") or []), "last_price": view["price"], "updated_at": view["as_of"]}
    if view.get("price_stale"):
        # No fresh price: a visit must neither open nor close on an old one (08.12.2026: the watch sat on a 30m close
        # for 28 minutes, saw a zone the market had left and found no orders there). Keep everything and say so.
        out.update(open=list((state or {}).get("open") or []), last_price=(state or {}).get("last_price"),
                   price_stale=True, price_as_of=view.get("price_as_of"))
        return out
    price, last = view["price"], previous_price if previous_price is not None else (state or {}).get("last_price")
    for visit in (state or {}).get("open") or []:
        if price < visit["low"] - visit["pad"] or price > visit["high"] + visit["pad"]:
            left = "unten" if price < visit["low"] else "oben"
            closed = {**visit, "closed_at": view["as_of"], "exit_price": price, "left": left,
                      "outcome": "abgelehnt" if left == visit["from"] else "akzeptiert"}
            if closed["outcome"] == "abgelehnt" and minutes is not None:
                reached = _reached(closed, minutes, _time(view.get("price_as_of") or view["as_of"]))
                closed["outcome"] = "abgelehnt" if reached else "ungeprüft" if reached is None else "nicht erreicht"
            closed["geprueft"] = closed["outcome"] == "akzeptiert" or minutes is not None and closed["outcome"] != "ungeprüft"  # 1.4: only checked visits count
            try:  # a broken footprint store must never stop the shadow log
                flow = reaction(trades, visit["low"], visit["high"], visit["opened_at"], view["as_of"])
                # the first minutes alone: known before the visit was decided, so they can be compared with the outcome
                cut = min(_time(view["as_of"]), _time(visit["opened_at"]) + timedelta(minutes=START_MINUTES))
                start = reaction(trades, visit["low"], visit["high"], visit["opened_at"], cut)
            except Exception:  # noqa: BLE001
                flow = start = None
            try:  # 1.3: the same counts in a band around the zone (key present = visit was counted with a band)
                band = BAND_PCT * float(visit.get("entry_price") or price)
                closed["band"] = round(band, 2)
                closed["orderflow_band"] = reaction(trades, visit["low"] - band, visit["high"] + band, visit["opened_at"], view["as_of"])
            except Exception:  # noqa: BLE001
                closed.pop("band", None)
                closed.pop("orderflow_band", None)
            if perp:
                try:  # note only: the same counts from the perp store (Uzi 10.12.2026 "go perp zonen")
                    closed["orderflow_perp"] = reaction(perp, visit["low"], visit["high"], visit["opened_at"], view["as_of"])
                    closed["orderflow_perp_band"] = reaction(perp, visit["low"] - closed["band"], visit["high"] + closed["band"],
                                                             visit["opened_at"], view["as_of"])
                except Exception:  # noqa: BLE001
                    closed.pop("orderflow_perp", None)
                    closed.pop("orderflow_perp_band", None)
            if flow:
                closed["orderflow"] = flow
            # only when the visit clearly outlasted the first minutes (the exit is noticed one runtime step late)
            if start and _time(view["as_of"]) >= cut + timedelta(minutes=START_MARGIN_MINUTES):
                closed["orderflow_start"] = {**start, "minuten": START_MINUTES}
            out["visits"].append(closed)
        else:  # still in or near the zone: remember how far the price got (for the zone verdict's stop)
            out["open"].append({**visit, "hoch": max(float(visit.get("hoch", price)), price),
                                "tief": min(float(visit.get("tief", price)), price)})
    here = view.get("here")
    if here and last is not None and not any(v["low"] <= here["high"] and here["low"] <= v["high"] for v in out["open"]):
        if last < here["low"] or last > here["high"]:  # the side it came from must be known
            out["open"].append({"opened_at": view["as_of"], "low": here["low"], "high": here["high"], "labels": list(here["labels"]),
                                "weight": here["weight"], "strength": here["strength"], "pad": view["pad"], "entry_price": price,
                                "from": "unten" if last < here["low"] else "oben", "absorption": bool(here.get("absorption")),
                                "bias": view["bias"], "hoch": price, "tief": price})
    out["visits"] = out["visits"][-MAX_VISITS:]
    return out


def _trend(series: Mapping[str, Sequence[Mapping[str, Any]]], view: Mapping[str, Any]) -> dict[str, Any] | None:
    """Trend-Vermerk für neue Zonen-Urteil-Akten (Tag/4h, nur geschlossene Kerzen bis jetzt); Fehler = kein Vermerk."""
    try:
        from src.dashboard.chart_model import analytical_series
        from src.dashboard.signal_akte import trend
        teil = {tf: series[tf] for tf in ("15m", "1h", "4h", "1d") if series.get(tf)}
        return trend(analytical_series(teil, _time(view["as_of"])))
    except Exception:  # noqa: BLE001 - only a note
        return None


def update(path: Path, series: Mapping[str, Sequence[Mapping[str, Any]]], lage: Mapping[str, Any] | None = None,
           now: datetime | None = None, trades: Mapping[str, Any] | None = None,
           kontext: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    """Runtime hook: build the overview, advance the shadow log and save it. Reads only, apart from its own file."""
    view = build(series, now, trades, lage)
    if not view:
        return None
    before = load(path)
    perp = (kontext or {}).get("perp_flow")
    state = track(before, view, trades=trades, minutes=series.get("1m") or [], **({"perp": perp} if perp else {}))
    _save(state, Path(path))
    trend = _trend(series, view)
    try:  # Zonen-Urteil (Uzi 07.12.2026): paper decisions from the visits closed in this step; never stops the log
        from src.dashboard import zonen_urteil
        # all visits go in; the verdict file remembers which it has seen, so a failed step is caught up later
        zonen_urteil.update(Path(path).parent / zonen_urteil.DEFAULT_PATH.name, state["visits"], view,
                            list(series.get("1m") or []), trades, trend, kontext)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("zone verdict update failed", exc_info=True)
    try:  # S49 (Uzi 08.12.2026): early entry on exhaustion inside open visits, own file, paper shadow only
        from src.dashboard import zonen_frueh
        zonen_frueh.update(Path(path).parent / zonen_frueh.DEFAULT_PATH.name, state["open"], view,
                           list(series.get("1m") or []), trades, trend)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("zone early shadow update failed", exc_info=True)
    try:  # Uzi 10.12.2026 "go pullback-schatten": pullback with the trend at a zone, own file, paper shadow only
        from src.dashboard import pullback_schatten
        pullback_schatten.update(Path(path).parent / pullback_schatten.DEFAULT_PATH.name, state["visits"], view,
                                 list(series.get("1m") or []), trend)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("pullback shadow update failed", exc_info=True)
    try:  # Uzi 15.12.2026 "go lsob": Liquidity Sweep + Order Block (Claudius Vertesi) on 3m bars, own file, paper only
        from src.dashboard import lsob_schatten
        lsob_schatten.update(Path(path).parent / lsob_schatten.DEFAULT_PATH.name, view, list(series.get("1m") or []))
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("lsob shadow update failed", exc_info=True)
    try:  # Uzi 14.12.2026: Lagebild (one verdict from trend, zone, orderflow) and runner to the next big zone, paper only
        from src.dashboard import lagebild
        lagebild.update(Path(path).parent / lagebild.DEFAULT_PATH.name, state["visits"], view,
                        list(series.get("1m") or []), trend)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("lagebild shadow update failed", exc_info=True)
    try:  # Uzi 09.12.2026: absorption (also "zurückgeholt") and nPOC as entry signal, own file, paper shadow only
        from src.dashboard import absorption_signal
        store = (kontext or {}).get("perp_flow")
        if store:
            absorption_signal.update(Path(path).parent / absorption_signal.DEFAULT_PATH.name, store,
                                     absorption_signal.perp_kerzen(), view, trend)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("absorption signal update failed", exc_info=True)
    try:  # Uzi 11.12.2026 "go schatten": failed break / breakout retest (S55) with perp footprint, own file, paper only
        from src.dashboard import setup_schatten
        store = (kontext or {}).get("perp_flow")
        if store:
            setup_schatten.update(Path(path).parent / setup_schatten.DEFAULT_PATH.name, store)
    except Exception:  # noqa: BLE001 - a paper shadow must not stop the level watch
        logging.getLogger(__name__).warning("setup shadow update failed", exc_info=True)
    return state
