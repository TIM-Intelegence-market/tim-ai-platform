"""EMA 200 in the TIM chart (Uzi 27.12.2026: "200 ema linie in jedes Timeframe locked"): always on, no layer.

The calculation lives in tim_chart.js between BEGIN/END markers; it is run here in node with hand-made candles.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src.dashboard.chart_live import GROUP_NAMES
from src.dashboard.legend import chart_legend
from src.dashboard.market_desk import _ema

SOURCE = (Path(__file__).resolve().parent.parent / "src" / "dashboard" / "assets" / "tim_chart.js").read_text(encoding="utf-8")


def _line(closes: list[float], length: int = 200) -> list[dict]:
    if not shutil.which("node"):
        pytest.skip("node not installed")
    code = re.search(r"// BEGIN emaLine.*?// END emaLine", SOURCE, re.DOTALL)
    assert code, "emaLine markers missing"
    bars = [{"time": 60 * i, "close": c} for i, c in enumerate(closes)]
    program = code.group(0) + f"\nprocess.stdout.write(JSON.stringify(emaLine({json.dumps(bars)}, {length})));"
    return json.loads(subprocess.run(["node", "-e", program], capture_output=True, text=True, timeout=30, check=True).stdout)


def test_line_starts_at_candle_200_and_equals_the_python_ema() -> None:
    closes = [49_000 + (i * 37 % 211) * 5 + i for i in range(1000)]
    line = _line(closes)
    assert len(line) == 801 and line[0]["time"] == 60 * 199 and line[-1]["time"] == 60 * 999
    assert line[0]["value"] == pytest.approx(sum(closes[:200]) / 200)
    for end in (200, 201, 640, 1000):  # same figure as the EMA 200 on the market read page
        assert line[end - 200]["value"] == pytest.approx(_ema(closes[:end], 200))


def test_fewer_than_200_candles_give_no_invented_line() -> None:
    assert _line([1.0] * 199) == []
    assert len(_line([1.0] * 200)) == 1


def test_ema_is_no_layer_so_nothing_can_switch_it_off() -> None:
    assert not [key for key, name in GROUP_NAMES.items() if "200" in name]
    assert "emaSeries.applyOptions" not in SOURCE and "removeSeries(emaSeries" not in SOURCE
    assert "EMA 200" in chart_legend("de") and "EMA 200" in chart_legend("en")
