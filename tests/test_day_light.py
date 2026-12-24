"""Tages-Ampel: calm or restless BTC day (src/dashboard/day_light.py)."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard.chart_live import KlineCache, build_live_chart
from src.dashboard.day_light import MOVES, day_light
from src.dashboard.pages.chart import _live_section
from src.dashboard.public_en import chart_page, english_chart_model
from tests.test_chart_live import NOW, fake_fetch

DAY = datetime(2026, 12, 24, 8, tzinfo=timezone.utc)


def candles(swing_pct: float, until: datetime = DAY, count: int = 200) -> list[dict]:
    out = []
    for i in range(count):
        opened = until - timedelta(hours=4 * (count - i))
        close = 50_000 * math.exp((1 if i % 2 else -1) * swing_pct / 100)
        out.append({"open_time": opened.isoformat(), "close_time": (opened + timedelta(hours=4)).isoformat(),
                    "open": 50_000.0, "close": close, "closed": True})
    return out


@pytest.mark.parametrize("swing, state", [(0.5, "calm"), (3.0, "restless")])
def test_state_and_usual_move(swing, state):
    light = day_light(candles(swing), DAY + timedelta(hours=5))
    assert light["state"] == state and (light["forecast"] > light["split"]) == (state == "restless")
    assert light["move_pct"] == MOVES[state]["mean"]
    assert light["move_usd"] == pytest.approx(50_000 * light["move_pct"] / 100, rel=0.06)
    assert light["from"] == DAY.isoformat() and light["until"] == (DAY + timedelta(days=1)).isoformat()


def test_same_light_all_day_whatever_happens_after_the_start():
    calm = candles(0.5)
    crash = [{**c, "close": 40_000.0} for c in candles(0.5, DAY + timedelta(hours=8), 2)]
    first = day_light(calm, DAY)
    assert day_light(calm + crash, DAY + timedelta(hours=9)) == first
    assert day_light(calm + crash, DAY + timedelta(hours=23, minutes=59)) == first


def test_no_light_without_the_candle_before_the_start_or_enough_history():
    assert day_light(candles(0.5), DAY + timedelta(days=1)) is None  # stale feed
    assert day_light(candles(0.5, count=50), DAY) is None
    assert day_light([], DAY) is None


def test_light_never_tells_a_direction():
    up, down = candles(1.0), candles(1.0)
    for c in down:
        c["close"] = 50_000.0 ** 2 / c["close"]  # every move mirrored
    a, b = day_light(up, DAY), day_light(down, DAY)
    assert {k: v for k, v in a.items() if k != "move_usd"} == {k: v for k, v in b.items() if k != "move_usd"}


def test_chart_model_and_pages_carry_it_for_bitcoin_only():
    model = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=NOW)
    assert model["day_light"]["state"] in MOVES
    assert english_chart_model(model)["day_light"] == model["day_light"]
    assert build_live_chart("ETHUSDT", "1h", cache=KlineCache(fake_fetch()), now=NOW)["day_light"] is None
    for html in (chart_page("BTCUSDT", "1h"), _live_section("BTCUSDT", "1h")):
        assert "id='tc-live-day'" in html and "id='tc-live-day-2'" in html


def test_the_light_changes_at_eight_utc_in_any_timezone():
    rows = candles(0.5, DAY + timedelta(days=1), 206)
    before = day_light(rows, DAY - timedelta(minutes=1))
    assert before["until"] == DAY.isoformat()
    berlin = DAY.astimezone(timezone(timedelta(hours=1)))
    assert day_light(rows, berlin) == day_light(rows, DAY) and day_light(rows, DAY)["from"] == DAY.isoformat()


def test_a_gap_or_an_open_candle_before_the_start_gives_no_light():
    rows = candles(0.5, DAY + timedelta(hours=8), 202)
    assert day_light(rows, DAY + timedelta(hours=8)) is not None
    assert day_light(rows[:199] + rows[200:], DAY + timedelta(hours=8)) is None
    assert day_light(candles(0.5)[:-1] + [{**candles(0.5)[-1], "closed": False}], DAY) is None


def test_a_broken_light_leaves_the_chart_alone(monkeypatch):
    def broken(*_):
        raise ValueError("bad candle")
    monkeypatch.setattr("src.dashboard.day_light.day_light", broken)
    model = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=NOW)
    assert model["day_light"] is None and model["candles"]
