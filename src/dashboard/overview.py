"""TIM Gesamtbild (Uzi 27.12.2026: too many indicators and layouts, "keine einheitliche Ansicht von TIM").

One start view for the chart: the marks of auction, TPO, volume profile, VWAP and gamma that lie close together
become one zone, every layer says where it points, and one line sums that up. The timeframe decides how far it looks
(Uzi 28.12.2026: a 1h, a 4h and a day view): up to 1h the day, 2h and 4h the week, above that month and quarter.
Built only from what the chart model already holds, so it can never disagree with the single layouts. A description,
untested, no signal: nothing reads it.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

WALL_HALF = 0.003    # gamma walls are areas, never a line
FLOW_FLAT = 0.02     # net buying below this share of the volume points nowhere
MIN_PERIODS = 4      # half hours a UTC day needs before its profile says anything
CLEAR = 3            # so many more layers one way than the other before the sum has a direction
WEEK_DAYS = 7        # day profiles in the order flow of the week
# How far each view looks -> marks closer than ``join`` belong together, a zone never grows wider than ``width``, and
# this close to the average price counts as "at" it (shares of the price).
JOIN = {"day": 0.0015, "week": 0.003, "month": 0.006}
MAX_WIDTH = {"day": 0.008, "week": 0.015, "month": 0.03}
VWAP_FLAT = {"day": 0.001, "week": 0.002, "month": 0.004}

# view -> (layer, group, timeframe, name of the drawing) -> German, English
MARKS: dict[str, dict[tuple[str, str, str, str], tuple[str, str]]] = {
    "day": {
        ("auction", "day", "1D", "High"): ("Hoch gestern", "Yesterday's high"),
        ("auction", "day", "1D", "Low"): ("Tief gestern", "Yesterday's low"),
        ("auction", "day", "1D", "VAH"): ("Oberkante gestern", "Yesterday's value high"),
        ("auction", "day", "1D", "VAL"): ("Unterkante gestern", "Yesterday's value low"),
        ("vp", "day", "1D", "POC"): ("Schwerpunkt gestern", "Yesterday's POC"),
        ("vwap", "vwap", "1W", "VWAP"): ("Wochenschnitt", "Weekly average"),
    },
    "week": {
        ("auction", "week", "1W", "High"): ("Hoch Vorwoche", "Last week's high"),
        ("auction", "week", "1W", "Low"): ("Tief Vorwoche", "Last week's low"),
        ("auction", "week", "1W", "VAH"): ("Oberkante Vorwoche", "Last week's value high"),
        ("auction", "week", "1W", "VAL"): ("Unterkante Vorwoche", "Last week's value low"),
        ("vp", "week", "1W", "POC"): ("Schwerpunkt Vorwoche", "Last week's POC"),
        ("vp", "running", "1W", "POC lfd."): ("Schwerpunkt diese Woche", "This week's POC"),
        ("tpo", "tpo_month", "1M", "TVAH lfd."): ("Zeit-Oberkante Monat", "Month's time value high"),
        ("tpo", "tpo_month", "1M", "TPOC lfd."): ("Längster Aufenthalt Monat", "Most time spent this month"),
        ("tpo", "tpo_month", "1M", "TVAL lfd."): ("Zeit-Unterkante Monat", "Month's time value low"),
        ("vwap", "vwap", "1W", "VWAP"): ("Wochenschnitt", "Weekly average"),
        ("vwap", "vwap", "1M", "VWAP"): ("Monatsschnitt", "Monthly average"),
        ("auction", "monday", "", "Montag Hoch"): ("Hoch Montag", "Monday's high"),
        ("auction", "monday", "", "Montag Tief"): ("Tief Montag", "Monday's low"),
    },
    "month": {
        ("auction", "month", "1M", "High"): ("Hoch Vormonat", "Last month's high"),
        ("auction", "month", "1M", "Low"): ("Tief Vormonat", "Last month's low"),
        ("auction", "month", "1M", "VAH"): ("Oberkante Vormonat", "Last month's value high"),
        ("auction", "month", "1M", "VAL"): ("Unterkante Vormonat", "Last month's value low"),
        ("vp", "month", "1M", "POC"): ("Schwerpunkt Vormonat", "Last month's POC"),
        ("auction", "quarter", "1Q", "High"): ("Hoch Vorquartal", "Last quarter's high"),
        ("auction", "quarter", "1Q", "Low"): ("Tief Vorquartal", "Last quarter's low"),
        ("vp", "quarter", "1Q", "POC"): ("Schwerpunkt Vorquartal", "Last quarter's POC"),
        ("tpo", "tpo_month", "1M", "TPOC lfd."): ("Längster Aufenthalt Monat", "Most time spent this month"),
        ("vwap", "vwap", "1M", "VWAP"): ("Monatsschnitt", "Monthly average"),
        ("vwap", "vwap", "1Q", "VWAP"): ("Quartalsschnitt", "Quarterly average"),
        ("vwap", "vwap", "1Y", "VWAP"): ("Jahresschnitt", "Yearly average"),
    },
}
NAKED = {"nPOC": ("vp", "Offener Schwerpunkt", "Untouched POC"), "tPOC": ("tpo", "Offener TPO-Schwerpunkt", "Untouched TPO POC")}
WALLS = {"call_wall": ("Call-Wand", "Call wall"), "put_wall": ("Put-Wand", "Put wall")}

Mark = tuple[float, float, str, tuple[str, str]]
Prices = Mapping[tuple[Any, Any, str], float]


def view_of(interval_seconds: int | None) -> str:
    """How far the overview looks on this timeframe."""
    seconds = interval_seconds or 0
    return "day" if seconds <= 3600 else "week" if seconds <= 14400 else "month"


def _side(value: float, low: float, high: float) -> int:
    return 1 if value > high else -1 if value < low else 0


def _against(value: float | None, prices: Prices, group: str, tf: str, low: str = "VAL", high: str = "VAH") -> int | None:
    """Where ``value`` lies against a drawn value area; None when one of the three is missing."""
    edges = prices.get((group, tf, low)), prices.get((group, tf, high))
    return None if value is None or None in edges else _side(value, *edges)


def _average(last: float, prices: Prices, tf: str, flat: float) -> int | None:
    value = prices.get(("vwap", tf, "VWAP"))
    return _side(last, value * (1 - flat), value * (1 + flat)) if value else None


def _flow(profiles: list[Mapping[str, Any]]) -> int | None:
    total = sum(p["total"] for p in profiles)
    return _side(sum(p["delta"] for p in profiles), -total * FLOW_FLAT, total * FLOW_FLAT) if total else None


def _flow_days(model: Mapping[str, Any]) -> int | None:
    """Net buying of the days with stored trades (about two weeks) against what the day candles traded."""
    points = (model.get("cvd") or {}).get("spot") or []
    traded = {c["time"]: c["volume"] for c in model.get("candles") or []}
    return _flow([{"delta": points[-1][1], "total": sum(traded.get(t, 0) for t, _ in points)}]) if points else None


def _name(drawing: Mapping[str, Any]) -> str:
    """Name without its addition: "High (poor)", "High · Vormonat 11.2026" and "TVAH 11.26" are High, High and TVAH."""
    return re.sub(r"( \(.*| · .*| \d\d\.\d\d)$", "", str(drawing.get("name")))


def _today(profiles: Any) -> Mapping[str, Any] | None:
    return next((p for p in reversed(profiles or []) if p.get("running")), None)


def zones(marks: list[Mark], last: float, view: str = "day") -> list[dict[str, Any]]:
    """``marks`` = (low, high, layer, (German, English)); neighbours join, no mark is lost, zones never overlap."""
    out: list[dict[str, Any]] = []
    for low, high, layer, name in sorted(marks):
        zone = out[-1] if out else None
        joined = zone and max(high, zone["high"]) - zone["low"] <= last * MAX_WIDTH[view]
        if zone and low - zone["high"] <= last * JOIN[view] and (joined or low <= zone["high"]):
            zone["high"] = max(zone["high"], high)
            zone["de"].append(name[0])
            zone["en"].append(name[1])
            zone["layers"] = sorted({*zone["layers"], layer})
        else:
            out.append({"low": low, "high": high, "de": [name[0]], "en": [name[1]], "layers": [layer]})
    return out


def _day(model: Mapping[str, Any], last: float, prices: Prices) -> tuple[list[Mark], dict[str, int | None], bool]:
    """Marks and votes of today, and whether the UTC day has just begun (its profile says nothing yet)."""
    tpo, vp = _today(model.get("tpo")), _today(model.get("volume_profile"))
    if tpo and tpo["periods"] < MIN_PERIODS:
        tpo = vp = None
    marks: list[Mark] = []
    value = vp or tpo
    if value:
        marks += [(value["vah"], value["vah"], "auction", ("Oberkante heute", "Today's value high")),
                  (value["val"], value["val"], "auction", ("Unterkante heute", "Today's value low"))]
    if vp:
        marks.append((vp["poc"], vp["poc"], "vp", ("Schwerpunkt heute", "Today's POC")))
    if tpo:
        marks.append((tpo["poc"], tpo["poc"], "tpo", ("Längster Aufenthalt", "Most time spent")))
    rows = sorted(tpo["rows"], key=lambda r: r["price"]) if tpo else []
    votes = {
        "auction": _side(last, value["val"], value["vah"]) if value else None,
        # two or more periods at the extreme: the auction did not finish there, the price often looks again
        "tpo": (rows[-1]["count"] > 1) - (rows[0]["count"] > 1) if rows else None,
        "vp": _against(vp["poc"] if vp else None, prices, "day", "1D"),
        "vwap": _average(last, prices, "1W", VWAP_FLAT["day"]),
        "flow": _flow([vp] if vp else []),
    }
    return marks, votes, tpo is None and vp is None


def overview(model: Mapping[str, Any]) -> dict[str, Any] | None:
    """Zones, one vote per layer (1 up, -1 down, 0 neutral, None no say) and the sum; None without levels."""
    last, view = model.get("last"), view_of(model.get("interval_seconds"))
    drawings = [d for d in model.get("drawings") or [] if not d.get("past") and not d.get("finished") and "price" in d]
    prices = {(d.get("group"), d.get("tf"), _name(d)): float(d["price"]) for d in drawings}
    if not last or (view == "day" and not model.get("tpo")):
        return None
    marks: list[Mark] = [(prices[tuple(key)], prices[tuple(key)], layer, name)  # type: ignore[index]
                         for (layer, *key), name in MARKS[view].items() if tuple(key) in prices]
    if not marks and view != "day":
        return None
    young, votes = False, {}
    if view == "day":
        today, votes, young = _day(model, last, prices)
        marks += today
    else:
        tpoc = prices.get(("tpo_month", "1M", "TPOC lfd."))
        if view == "week":
            votes = {"auction": _against(last, prices, "week", "1W"),
                     "tpo": _against(tpoc, prices, "tpo_month", "1M", "TVAL", "TVAH"),
                     "vp": _against(prices.get(("running", "1W", "POC lfd.")), prices, "week", "1W"),
                     "vwap": _average(last, prices, "1M", VWAP_FLAT[view]),
                     "flow": _flow((model.get("volume_profile") or [])[-WEEK_DAYS:])}
        else:
            votes = {"auction": _against(last, prices, "month", "1M"),
                     "tpo": _against(tpoc, prices, "tpo_month", "1M", "TVAL", "TVAH"),
                     "vp": _against(prices.get(("month", "1M", "POC")), prices, "quarter", "1Q"),
                     "vwap": _average(last, prices, "1Q", VWAP_FLAT[view]),
                     "flow": _flow_days(model)}
        # an open Strong Low exists only in an uptrend, a Strong High only in a downtrend (market_structure)
        strong = {_name(d) for d in drawings if d.get("group") == "structure"}
        votes["structure"] = 1 if "Strong Low" in strong else -1 if "Strong High" in strong else None
    if view != "month":  # old POCs the price has not touched since: often the next place it looks for
        for d in drawings:
            kind, _, day = str(d.get("name")).partition(" ")
            if d.get("group") == "naked" and kind in NAKED:
                layer, german, english = NAKED[kind]
                marks.append((float(d["price"]), float(d["price"]), layer, (f"{german} {day}".strip(), f"{english} {day}".strip())))
    marks += [(d["price"] * (1 - WALL_HALF), d["price"] * (1 + WALL_HALF), "gamma", WALLS[d["key"]])
              for d in drawings if d.get("group") == "gamma" and d.get("key") in WALLS]
    said = [v for v in votes.values() if v is not None]
    up, down = said.count(1), said.count(-1)
    return {"view": view, "zones": zones(marks, last, view), "votes": votes, "up": up, "down": down, "neutral": said.count(0),
            "lean": 1 if up - down >= CLEAR else -1 if down - up >= CLEAR else 0, "day_young": young}
