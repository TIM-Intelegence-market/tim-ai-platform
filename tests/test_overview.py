"""TIM Gesamtbild: the one start view (src/dashboard/overview.py)."""
from __future__ import annotations

import json
from copy import deepcopy
from itertools import pairwise
from pathlib import Path

import pytest

from src.dashboard import overview as module
from src.dashboard.chart_live import KlineCache, build_live_chart
from src.dashboard.overview import MAX_WIDTH, overview, zones
from src.dashboard.pages.chart import _live_section
from src.dashboard.public_en import chart_page, english_chart_model
from tests.test_chart_live import NOW, fake_fetch

SCRIPT = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")


def level(group: str, tf: str, name: str, price: float, **more) -> dict:
    return {"group": group, "tf": tf, "name": name, "price": price, **more}


def model(last: float = 102.0) -> dict:
    return {
        "last": last,
        "tpo": [{"running": True, "periods": 30, "poc": 100.05, "vah": 101.0, "val": 99.0,
                 "rows": [{"price": 98.0, "count": 1}, {"price": 100.0, "count": 9}, {"price": 103.0, "count": 2}]}],
        "volume_profile": [{"running": True, "poc": 100.0, "vah": 101.0, "val": 99.0, "delta": 5.0, "total": 100.0}],
        "drawings": [level("day", "1D", "High", 98.0), level("day", "1D", "Low", 94.0), level("day", "1D", "VAH", 97.0),
                     level("day", "1D", "VAL", 95.0), level("day", "1D", "POC", 96.0), level("vwap", "1W", "VWAP", 100.1),
                     level("gamma", "Opt", "Call Wall", 110.0, key="call_wall"),
                     level("gamma", "Opt", "Put Wall", 80.0, key="put_wall", past=True)],
    }


def test_close_marks_of_several_layers_become_one_zone_and_none_is_lost():
    out = overview(model())["zones"]
    middle = next(z for z in out if "Wochenschnitt" in z["de"])
    assert middle["layers"] == ["tpo", "vp", "vwap"] and (middle["low"], middle["high"]) == (100.0, 100.1)
    assert sum(len(z["de"]) for z in out) == 11  # 5 day levels, VWAP, 4 of today, one live wall; the past wall stays out
    assert all(a["high"] < b["low"] for a, b in pairwise(out))
    assert all(len(z["de"]) == len(z["en"]) for z in out)


def test_zones_stay_narrow_and_gamma_is_never_a_line():
    ladder = zones([(100 + i / 10, 100 + i / 10, "vp", ("a", "a")) for i in range(40)], 100.0)
    assert len(ladder) > 1 and all(z["high"] - z["low"] <= 100 * MAX_WIDTH + 1e-9 for z in ladder)
    wall = next(z for z in overview(model())["zones"] if "gamma" in z["layers"])
    assert wall["high"] > wall["low"]


def test_the_sum_needs_a_clear_majority():
    up = overview(model())
    assert up["votes"] == {"auction": 1, "tpo": 1, "vp": 1, "vwap": 1, "flow": 1} and up["lean"] == 1
    mixed = overview(model(last=98.5))
    assert (mixed["up"], mixed["down"], mixed["lean"]) == (3, 2, 0)


def test_missing_data_says_nothing_instead_of_neutral():
    bare = model()
    bare["volume_profile"], bare["drawings"] = [], []
    out = overview(bare)
    assert out["votes"]["vp"] is out["votes"]["flow"] is out["votes"]["vwap"] is None
    assert out["up"] + out["down"] + out["neutral"] == 2
    assert overview({**model(), "tpo": []}) is None and overview({**model(), "last": None}) is None


def test_a_day_that_has_just_begun_does_not_count():
    young = deepcopy(model())
    young["tpo"][0]["periods"] = 2
    out = overview(young)
    assert out["day_young"] and out["votes"]["auction"] is out["votes"]["flow"] is None
    assert not any("heute" in name for z in out["zones"] for name in z["de"])


def test_chart_model_carries_it_and_a_failure_leaves_the_chart_alone(monkeypatch):
    def build(tf):
        return build_live_chart("BTCUSDT", tf, cache=KlineCache(fake_fetch()), now=NOW, liquidation_root=False)

    assert build("30m")["overview"]["zones"] and build("1d")["overview"] is None
    json.dumps(english_chart_model(build("30m"))["overview"])
    monkeypatch.setattr(module, "overview", lambda _model: 1 / 0)
    broken = build("30m")
    assert broken["overview"] is None and broken["candles"]


@pytest.mark.parametrize("html", [chart_page("BTCUSDT", "1h"), _live_section("BTCUSDT", "1h")])
def test_both_pages_have_the_block(html):
    assert "id='tc-live-overview'" in html and "id='tc-live-overview-2'" in html


def test_the_old_start_moves_once_and_no_layout_is_gone():
    start = SCRIPT[SCRIPT.index("const START_V2"):SCRIPT.index("function activeLayout()")]
    assert "=== 'tim:read'" in start and "removeItem" in start and "own:" not in start
    assert SCRIPT.count("{ id: 'tim:") == 23  # the 22 from before and the overview
    assert "Beschreibt nur die Lage, kein Signal." in SCRIPT and "Describes the situation, not a signal." in SCRIPT
