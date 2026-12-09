"""Absorption verdict of big order zones on the chart (absorb-zone/1, Uzi 09.12.2026 "go bubble"). Display only.

The verdict function lives in tim_chart.js between BEGIN/END markers; it is run here in node with hand-made candles.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parent.parent / "src" / "dashboard" / "assets" / "tim_chart.js"
ROW, PRICE = 10.0, 49_380.0


def _verdict(zone: dict, closes: list[float], last_closed: bool | None = None) -> dict | None:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    source = re.search(r"// BEGIN tapeVerdict.*?// END tapeVerdict", JS.read_text(encoding="utf-8"), re.S)
    assert source, "tapeVerdict markers missing"
    candles = [{"time": 60 * i, "open": c, "high": c + 5, "low": c - 5, "close": c} for i, c in enumerate(closes)]
    if last_closed is not None:
        candles[-1]["closed"] = last_closed
    program = (source.group(0) + f"\nprocess.stdout.write(JSON.stringify(tapeVerdict({json.dumps(zone)}, "
               f"{json.dumps(candles)}, {ROW})));")
    result = subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(result.stdout)


def _zone(sell: float = 250.0, buy: float = 241.0, last_sell: int | None = 120, last_buy: int | None = 60) -> dict:
    return {"price": PRICE, "buy": buy, "sell": sell, "lastSell": last_sell, "lastBuy": last_buy}


def test_mixed_zone_that_held_and_rose_is_sellers_absorbed() -> None:
    # Today's case in small: big orders of both sides near 49,380, last sell in candle 2, price holds, then rises.
    closes = [49_390, 49_385, 49_375, 49_380, 49_400, 49_440, 49_460, 49_470]
    assert _verdict(_zone(), closes) == {"side": -1, "confirmed": 5 * 60, "broken": None}


def test_sellers_getting_through_is_no_absorption() -> None:
    closes = [49_390, 49_385, 49_360, 49_440, 49_460, 49_470]  # candle 2 closes 2 rows below: sellers won first
    assert _verdict(_zone(), closes) is None


def test_reaction_only_in_the_running_candle_is_not_judged_yet() -> None:
    closes = [49_390, 49_385, 49_380, 49_390, 49_460]  # the last candle is still running
    assert _verdict(_zone(), closes) is None
    assert _verdict(_zone(), closes + [49_465])["confirmed"] == 4 * 60  # once it has closed, it counts
    assert _verdict(_zone(), closes, last_closed=False) is None
    assert _verdict(_zone(), closes, last_closed=True)["confirmed"] == 4 * 60  # a newest candle marked closed counts at once


def test_close_through_the_zone_after_the_reaction_marks_it_broken() -> None:
    closes = [49_390, 49_385, 49_380, 49_440, 49_400, 49_350, 49_340]
    assert _verdict(_zone(), closes) == {"side": -1, "confirmed": 3 * 60, "broken": 5 * 60}


def test_buyers_absorbed_is_the_mirror() -> None:
    closes = [49_370, 49_375, 49_385, 49_360, 49_320, 49_300, 49_290]
    assert _verdict(_zone(sell=50.0, buy=300.0, last_sell=0, last_buy=120), closes) == {"side": 1, "confirmed": 4 * 60, "broken": None}


def test_too_few_sells_or_too_slow_reaction_gives_no_verdict() -> None:
    closes = [49_390, 49_385, 49_380, 49_440, 49_460, 49_470]
    assert _verdict(_zone(sell=100.0, buy=300.0, last_buy=None), closes) is None  # sells only 25 %
    slow = [49_390, 49_385, 49_380] + [49_400] * 40 + [49_460, 49_470]  # reaction after more than 30 candles
    assert _verdict(_zone(), slow) is None
