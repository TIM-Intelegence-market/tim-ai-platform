"""Regression tests for the gamma findings of the first ChatGPT review (23.12.2026, commit 156fd01)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.dashboard import gamma_data
from src.options_gamma import OptionQuote, build_gamma_snapshot
from src.options_gamma import gex
from src.options_gamma.gex import FlipSearchIncomplete
from src.orderflow_scenario.positioning import interpret_gamma, parse_context
from src.research_lab.ki_entry import zones

NOW = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)
AT = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
CALL = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}


def test_the_perp_chart_reads_the_field_the_chart_model_really_has() -> None:
    import inspect
    from src.dashboard import chart_live
    source = inspect.getsource(chart_live)
    assert 'model.get("candle_market") == "perp" and gamma_items' in source and 'model.get("market") == "perp"' not in source


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def test_a_zone_counts_rejections_only_since_its_newest_option_level() -> None:
    flip = {"group": "gamma", "label": "Opt Gamma Flip", "price": 99_700.0, "start": _iso(10_000.0)}
    wall = {"group": "gamma", "label": "Opt Call Gamma Wall", "price": 100_000.0, "start": _iso(13_600.0)}
    candle = {"open": 100_200.0, "high": 100_300.0, "low": 100_000.0, "close": 100_100.0}
    early = [{**candle, "time": 10_900.0}, {**candle, "time": 11_800.0}]            # after the flip, before the wall
    zone = zones.build({"drawings": [flip, wall]}, 100_050.0, early)[0]
    assert len(zone["sources"]) == 2 and zone["rejections"] == 0 and zone["strength"] == 5.0
    week = {"group": "week", "label": "PWH", "price": 99_700.0}
    mixed = zones.build({"drawings": [week, wall]}, 100_050.0, early)[0]
    assert mixed["rejections"] == 0                                                   # the earlier part (99,700) was not touched
    assert zones.build({"drawings": [{k: v for k, v in wall.items() if k != "start"}]}, 100_050.0, early)[0]["rejections"] == 0


def test_a_level_that_moved_after_the_close_is_not_known_at_the_close() -> None:
    first = {"as_of": _iso(10_000.0), "levels": [{"key": "flip", "price": 100_000.0}]}
    first["level_since"] = gamma_data.level_since(first, None)
    second = {"as_of": _iso(10_300.0), "levels": [{"key": "flip", "price": 100_200.0}]}   # within 0.25 %: the start is kept
    since = gamma_data.level_since(second, first)["flip"]
    assert since["since"] == first["as_of"] and since["current_since"] == second["as_of"]
    line = {"group": "gamma", "label": "Opt Gamma Flip", "price": 100_200.0, "start": since["since"], "price_since": since["current_since"]}
    assert zones.marks({"drawings": [line]}, 100_100.0, known_by=10_200.0) == []
    assert len(zones.marks({"drawings": [line]}, 100_100.0, known_by=10_400.0)) == 1


def test_the_entry_decision_passes_the_close_of_its_candle() -> None:
    import inspect
    from src.research_lab.ki_entry import decide
    assert inspect.getsource(decide).count("BAR_S)") >= 2 and "zones.build(model, price, candles[:-1])" not in inspect.getsource(decide)


def test_max_pain_does_not_bridge_a_short_change_of_expiry() -> None:
    records = [(0.0, {"max_pain": 100_000.0}, "A"), (300.0, {"max_pain": 100_000.0}, "B"), (600.0, {"max_pain": 100_000.0}, "A"),
               (900.0, {"max_pain": 100_000.0}, "A")]
    runs = gamma_data._level_runs(records, "max_pain")
    assert [(r["expiry"], r["start"]) for r in runs] == [("A", 0.0), ("B", 300.0), ("A", 600.0)]


def test_a_line_ends_no_later_than_the_snapshot_that_was_not_shown() -> None:
    records = [(0.0, {"call_wall": 100_000.0}, None), (180.0, {"_unobserved": True}, None), (240.0, {"call_wall": 100_000.0}, None)]
    runs = gamma_data._level_runs(records, "call_wall")
    assert [(r["start"], r["end"]) for r in runs][0] == (0.0, 180.0) and runs[1]["start"] == 240.0


def test_an_underflowed_sum_is_not_handed_on_as_zero() -> None:
    row = {"instrument_name": "BTC-23DEC26-130000-C", "open_interest": 50, "mark_iv": 50.0}
    snap = build_gamma_snapshot([row], 100_000, datetime(2026, 12, 23, 7, tzinfo=timezone.utc))
    assert snap["all_expiries"]["net_gex_exact"] == 0 and snap["analysis_input"]["net_gex"] is None
    context = parse_context({"gamma": snap["analysis_input"]}).gamma
    assert context is None or "regime" not in interpret_gamma(context, Decimal("100000"))[1]


def test_half_a_pair_of_source_times_is_not_a_replay() -> None:
    from src.dashboard.vp_plans import gex_context
    snap = build_gamma_snapshot([CALL], 100_000, AT)
    half = {**snap, "source_as_of_newest": (AT + timedelta(minutes=1)).isoformat()}
    assert gamma_data.known_at(half, AT + timedelta(minutes=2), timedelta(minutes=30)) is None
    assert gamma_data.with_age(half, AT + timedelta(minutes=2))["stale"] is True
    assert gex_context(half, 100_000.0, AT + timedelta(minutes=2))["usable"] is False


def test_a_strike_exactly_on_the_edge_of_the_window_counts() -> None:
    near = {"instrument_name": "BTC-30DEC26-105000-C", "open_interest": 1, "mark_iv": 60.0}
    edge = {"instrument_name": "BTC-30DEC26-135000-C", "open_interest": 1000, "mark_iv": 0}
    overall = build_gamma_snapshot([near, edge], 100_000, NOW, strike_window=0.35)["all_expiries"]
    assert overall["walls_known"] is False and overall["call_wall"] is None


@pytest.mark.parametrize("vol", (2e-16, 1e10))
def test_a_volatility_no_market_quotes_makes_the_sign_unknown(vol) -> None:
    quotes = [OptionQuote(100_000, NOW + timedelta(days=365), True, 1, 0.5), OptionQuote(100_000, NOW + timedelta(days=365), False, 3, vol)]
    with pytest.raises(FlipSearchIncomplete):
        gex._terms(gex.live_quotes(quotes, NOW), 0.0)
