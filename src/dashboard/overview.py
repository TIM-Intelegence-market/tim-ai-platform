"""TIM Gesamtbild (Uzi 27.12.2026: too many indicators and layouts, "keine einheitliche Ansicht von TIM").

One start view for the chart: the marks of auction, TPO, volume profile, VWAP and gamma that lie close together
become one zone, every layer says where it points, and one line sums that up. Built only from what the chart model
already holds, so it can never disagree with the single layouts. A description, untested, no signal: nothing reads it.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

JOIN = 0.0015        # marks closer than this share of the price belong together
MAX_WIDTH = 0.008    # a zone never grows wider than this
WALL_HALF = 0.003    # gamma walls are areas, never a line
VWAP_FLAT = 0.001    # this close to the weekly average counts as "at" it
FLOW_FLAT = 0.02     # net buying below this share of the day's volume points nowhere
MIN_PERIODS = 4      # half hours a UTC day needs before its profile says anything
CLEAR = 3            # so many more layers one way than the other before the sum has a direction

# (layer, group, timeframe, name of the drawing) -> German, English
MARKS = {
    ("auction", "day", "1D", "High"): ("Hoch gestern", "Yesterday's high"),
    ("auction", "day", "1D", "Low"): ("Tief gestern", "Yesterday's low"),
    ("auction", "day", "1D", "VAH"): ("Oberkante gestern", "Yesterday's value high"),
    ("auction", "day", "1D", "VAL"): ("Unterkante gestern", "Yesterday's value low"),
    ("vp", "day", "1D", "POC"): ("Schwerpunkt gestern", "Yesterday's POC"),
    ("vwap", "vwap", "1W", "VWAP"): ("Wochenschnitt", "Weekly average"),
}
WALLS = {"call_wall": ("Call-Wand", "Call wall"), "put_wall": ("Put-Wand", "Put wall")}


def _side(value: float, low: float, high: float) -> int:
    return 1 if value > high else -1 if value < low else 0


def _today(profiles: Any) -> Mapping[str, Any] | None:
    return next((p for p in reversed(profiles or []) if p.get("running")), None)


def zones(marks: list[tuple[float, float, str, tuple[str, str]]], last: float) -> list[dict[str, Any]]:
    """``marks`` = (low, high, layer, (German, English)); neighbours join, no mark is lost, zones never overlap."""
    out: list[dict[str, Any]] = []
    for low, high, layer, name in sorted(marks):
        zone = out[-1] if out else None
        joined = zone and max(high, zone["high"]) - zone["low"] <= last * MAX_WIDTH
        if zone and low - zone["high"] <= last * JOIN and (joined or low <= zone["high"]):
            zone["high"] = max(zone["high"], high)
            zone["de"].append(name[0])
            zone["en"].append(name[1])
            zone["layers"] = sorted({*zone["layers"], layer})
        else:
            out.append({"low": low, "high": high, "de": [name[0]], "en": [name[1]], "layers": [layer]})
    return out


def overview(model: Mapping[str, Any]) -> dict[str, Any] | None:
    """Zones, one vote per layer (1 up, -1 down, 0 neutral, None no say) and the sum; None without day profiles."""
    last = model.get("last")
    tpo, vp = _today(model.get("tpo")), _today(model.get("volume_profile"))
    drawings = [d for d in model.get("drawings") or [] if not d.get("past") and not d.get("finished")]
    if not last or not model.get("tpo"):
        return None
    if tpo and tpo["periods"] < MIN_PERIODS:  # the UTC day has just begun: its profile says nothing yet
        tpo = vp = None
    marks = [(float(d["price"]), float(d["price"]), layer, name) for (layer, *key), name in MARKS.items()
             for d in drawings if [d.get("group"), d.get("tf"), d.get("name")] == key]
    marks += [(d["price"] * (1 - WALL_HALF), d["price"] * (1 + WALL_HALF), "gamma", WALLS[d["key"]])
              for d in drawings if d.get("group") == "gamma" and d.get("key") in WALLS]
    value = vp or tpo
    if value:
        marks += [(value["vah"], value["vah"], "auction", ("Oberkante heute", "Today's value high")),
                  (value["val"], value["val"], "auction", ("Unterkante heute", "Today's value low"))]
    if vp:
        marks.append((vp["poc"], vp["poc"], "vp", ("Schwerpunkt heute", "Today's POC")))
    if tpo:
        marks.append((tpo["poc"], tpo["poc"], "tpo", ("Längster Aufenthalt", "Most time spent")))

    price = {(d.get("group"), d.get("tf"), d.get("name")): float(d["price"]) for d in drawings if "price" in d}
    before = [price.get(("day", "1D", name)) for name in ("VAL", "VAH")]
    vwap = price.get(("vwap", "1W", "VWAP"))
    rows = sorted(tpo["rows"], key=lambda r: r["price"]) if tpo else []
    votes = {
        "auction": _side(last, value["val"], value["vah"]) if value else None,
        # two or more periods at the extreme: the auction did not finish there, the price often looks again
        "tpo": (rows[-1]["count"] > 1) - (rows[0]["count"] > 1) if rows else None,
        "vp": _side(vp["poc"], *before) if vp and None not in before else None,
        "vwap": _side(last, vwap * (1 - VWAP_FLAT), vwap * (1 + VWAP_FLAT)) if vwap else None,
        "flow": _side(vp["delta"], -vp["total"] * FLOW_FLAT, vp["total"] * FLOW_FLAT) if vp and vp["total"] else None,
    }
    said = [v for v in votes.values() if v is not None]
    up, down = said.count(1), said.count(-1)
    return {"zones": zones(marks, last), "votes": votes, "up": up, "down": down, "neutral": said.count(0),
            "lean": 1 if up - down >= CLEAR else -1 if down - up >= CLEAR else 0, "day_young": tpo is None and vp is None}
