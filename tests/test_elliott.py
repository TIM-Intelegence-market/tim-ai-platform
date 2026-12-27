"""Elliott wave layer and the weekend/Monday levels (src/dashboard/elliott.py, chart_live.level_drawings)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from itertools import pairwise

import pytest

from src.dashboard import elliott
from src.dashboard.chart_live import KlineCache, build_live_chart, level_drawings
from src.dashboard.public_en import english_chart_model
from tests.test_chart_live import NOW, fake_fetch


def path(*turns: float, steps: int = 12) -> list[dict]:
    """Closed candles that walk in straight legs through ``turns``."""
    prices = [turns[0]] + [a + (b - a) * (i + 1) / steps for a, b in pairwise(turns) for i in range(steps)]
    return [{"time": 3600 * i, "open": p, "high": p + .1, "low": p - .1, "close": p, "closed": True} for i, p in enumerate(prices)]


def test_a_clean_impulse_is_counted_and_mirrored():
    up = elliott.count(path(100, 110, 104, 122, 115, 127))
    assert (up["wave"], up["up"], up["end_below"]) == ("5", True, True)
    assert [p["wave"] for p in up["points"]] == ["", "1", "2", "3", "4", "5"] and up["end"] == pytest.approx(114.9)
    down = elliott.count(path(200, 190, 196, 178, 185, 173))
    assert (down["wave"], down["up"], down["end_below"]) == ("5", False, False)


@pytest.mark.parametrize("prices", [
    [100, 110, 99],                          # wave 2 beyond the start
    [100, 110, 104, 122, 109],               # wave 4 into wave 1
    [100, 120, 110, 121, 120.5, 140],        # wave 3 the shortest
    [100, 110, 104, 122, 115, 127, 99],      # A below the start
    [100, 110, 104, 122, 115, 127, 118, 128],  # B above the top of wave 5
    [100, 110, 120],                         # no turn at all
])
def test_the_fixed_rules_reject(prices):
    assert not elliott.valid(prices)


def test_too_little_data_and_a_running_candle_do_not_count():
    bars = path(100, 110, 104, 122, 115, 127)
    assert elliott.count(bars[:elliott.MIN_BARS - 1]) is None
    running = {**bars[-1], "time": bars[-1]["time"] + 3600, "low": 90.0, "close": 90.0, "closed": False}
    assert elliott.count([*bars, running]) == elliott.count(bars)


def test_a_close_beyond_the_end_never_leaves_that_count():
    out = elliott.count(path(100, 110, 104, 122, 115, 127, 60))
    assert out is None or (60 < out["end"]) != out["end_below"]


def test_the_chart_model_carries_the_count_only_where_it_belongs(monkeypatch):
    seen = []
    monkeypatch.setattr(elliott, "count", lambda candles: seen.append(len(candles)) or {"wave": "3"})
    def build(tf):
        return build_live_chart("BTCUSDT", tf, cache=KlineCache(fake_fetch()), now=NOW, liquidation_root=False)
    assert build("30m")["elliott"] is None and not seen
    assert build("4h")["elliott"] == {"wave": "3"}
    monkeypatch.setattr(elliott, "count", lambda candles: 1 / 0)
    broken = build("1d")
    assert broken["elliott"] is None and broken["candles"]
    json.dumps(broken["overview"])


def hours(start: datetime, count: int, skip: int | None = None) -> list[dict]:
    rows = []
    for i in range(count):
        begin = start + timedelta(hours=i)
        price = 100 + i
        if i != skip:
            rows.append({"open_time": begin.isoformat(), "close_time": (begin + timedelta(hours=1, milliseconds=-1)).isoformat(),
                         "open": price, "high": price + 1, "low": price - 1, "close": price, "volume": 1.0, "closed": True})
    return rows


def monday(rows: list[dict], now: datetime) -> dict[str, float]:
    return {d["name"]: d["price"] for d in level_drawings({"1h": rows}, now) if d["group"] == "monday"}


def test_weekend_and_monday_need_every_hour():
    saturday = datetime(2026, 12, 19, tzinfo=timezone.utc)
    tuesday = datetime(2026, 12, 22, 1, tzinfo=timezone.utc)
    full = monday(hours(saturday, 73), tuesday)
    assert full == {"Wochenende Hoch": 148, "Wochenende Tief": 99, "Montag Hoch": 172, "Montag Tief": 147}
    assert set(monday(hours(saturday, 73, skip=17), tuesday)) == {"Montag Hoch", "Montag Tief"}
    assert set(monday(hours(saturday, 60), datetime(2026, 12, 21, 12, tzinfo=timezone.utc))) == {"Wochenende Hoch", "Wochenende Tief"}


def test_the_new_names_are_english_on_the_public_page():
    model = {"groups": {"monday": "x", "elliott": "x"}, "drawings": [{"name": f"{a} {b}", "label": f"{a} {b}", "note": f"{a} 21.12."}
                                                                     for a in ("Wochenende", "Montag") for b in ("Hoch", "Tief")]}
    out = english_chart_model(model)
    assert [d["label"] for d in out["drawings"]] == ["Weekend high", "Weekend low", "Monday high", "Monday low"]
    assert out["drawings"][2]["note"] == "Monday 21.12." and "Elliott" in out["groups"]["elliott"]
