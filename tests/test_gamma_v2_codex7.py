"""Regression tests for the findings of the seventh independent review (Codex, 23.12.2026, commit fd330fc)."""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.dashboard import chart_reading, gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot
from src.options_gamma.gex import certified_flips, sign_at
from src.options_gamma.models import model_profile
from src.orderflow_scenario.positioning import interpret_gamma, parse_context

NOW = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)
CALL = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}
PUT = {"instrument_name": "BTC-30DEC26-99000-P", "open_interest": 200, "mark_iv": 50.0}


# --- the perpetual's price against index levels ---------------------------------------------------------------------

def _context(**over):
    raw = {"as_of": NOW.isoformat(), "gamma_flip": 100_000.0, "gamma_flips": [{"price": 100_000.0, "direction": "POS_TO_NEG"}],
           "flip_search_low": 85_000.0, "flip_search_high": 115_000.0, "call_wall": 101_000.0, **over}
    parsed = parse_context({"gamma": raw})
    assert parsed.rejected == []
    return parsed.gamma


def test_the_analysis_moves_the_perp_price_to_the_index_scale() -> None:
    # 101,000 on the perpetual is 99,019.61 on the index when the perpetual trades 2 % above it: below the flip.
    _, summary = interpret_gamma(_context(perp_ratio=1.02), Decimal("101000"), perp=True)
    assert summary["price_vs_flip"] == "BELOW_FLIP" and summary["perp_basis_known"] is True and summary["price_on_index"] == "99019.61"
    statements, plain = interpret_gamma(_context(), Decimal("101000"), perp=True)
    assert plain["price_vs_flip"] == "ABOVE_FLIP" and plain["perp_basis_known"] is False
    assert any("perp_vs_index_distance_unknown" in s.text for s in statements)
    assert parse_context({"gamma": {"as_of": NOW.isoformat(), "gamma_flip": 100_000.0, "perp_ratio": 3.0}}).rejected != []


def test_the_chart_text_moves_the_price_and_says_when_it_cannot() -> None:
    line = {"flips": [{"price": 100_000, "direction": "POS_TO_NEG"}], "flip_search": [85_000, 115_000], "perp_ratio": 1.006, "chart_scale": "perp"}
    T = chart_reading.TEXT["de"]
    assert chart_reading._flip_text(T, line, 100_300) == T["o_flip_pos"]
    assert chart_reading._flip_text(T, {**line, "perp_ratio": None, "chart_scale": "perp_unknown"}, 100_300) == T["o_flip_neg"] + T["o_flip_basis"]


def test_the_plan_context_measures_distances_on_the_index_scale() -> None:
    from src.dashboard.vp_plans import gex_context
    at = NOW + timedelta(minutes=1)
    snap = {"as_of": NOW.isoformat(), "analysis_input": {"perp_ratio": 1.01},
            "all_expiries": {"call_wall": 100.0, "put_wall": 90.0, "gamma_flip": 95.0, "regime": "POSITIVE_GAMMA"}}
    seen = gex_context(snap, 101.0, at, market="perp")            # 101 on the perpetual = 100 on the index: at the wall
    assert seen["call_wall_dist_pct"] == 0.0 and seen["perp_basis_known"] is True
    assert gex_context({**snap, "analysis_input": {}}, 101.0, at, market="perp")["perp_basis_known"] is False


def test_the_texts_say_when_the_distance_between_perp_and_index_is_unknown() -> None:
    from src.dashboard import signal_kontext
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    inp = {"as_of": (at - timedelta(minutes=1)).isoformat(), "call_wall": 100_000.0}
    k = {"gamma": signal_kontext.gamma("LONG", 100_700.0, at, {"analysis_input": inp}, "perp")}
    assert k["gamma"]["perp_abstand_bekannt"] is False and "Abstand Perp/Deribit-Index unbekannt" in signal_kontext.text_de(k)[0]
    known = {"gamma": signal_kontext.gamma("LONG", 100_700.0, at, {"analysis_input": {**inp, "perp_ratio": 1.0}}, "perp")}
    assert "unbekannt" not in signal_kontext.text_de(known)[0]


# --- a gamma snapshot nobody could know yet --------------------------------------------------------------------------

def test_the_pipeline_takes_no_gamma_from_after_the_analysis() -> None:
    from types import SimpleNamespace
    from src.orderflow_scenario.engines.pipeline import _gamma_known
    close = datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc)
    candles = [SimpleNamespace(close_time=close)]
    gamma = SimpleNamespace(as_of=close + timedelta(minutes=10), source_as_of=None)
    assert _gamma_known(SimpleNamespace(gamma=gamma, observed_at=None, candles=candles)) is None            # replay: the candle is the clock
    assert _gamma_known(SimpleNamespace(gamma=gamma, observed_at=close + timedelta(minutes=5), candles=candles)) is None
    assert _gamma_known(SimpleNamespace(gamma=gamma, observed_at=close + timedelta(minutes=15), candles=candles)) is gamma
    assert _gamma_known(SimpleNamespace(gamma=SimpleNamespace(as_of=None, source_as_of=None), observed_at=close, candles=candles)) is None


# --- partial sums are no totals ---------------------------------------------------------------------------------------

def test_an_incomplete_chain_shows_no_total_and_no_bounds() -> None:
    overall = build_gamma_snapshot([CALL, {**PUT, "mark_iv": 0}], 100_000, NOW)["all_expiries"]
    assert overall["net_gex_usd_per_1pct"] is None and overall["gross_gex_usd_per_1pct"] is None and overall["net_gex_exact"] is None
    assert overall["partial_net_gex_usd_per_1pct"] > 0
    snap = build_gamma_snapshot([CALL, {**PUT, "mark_iv": 0}], 100_000, NOW)
    assert snap["analysis_input"]["net_gex"] is None and snap["analysis_input"]["net_gex_partial"] > 0
    assert gamma_data.state_note(snap) is None


@pytest.mark.parametrize("value", (None, "12", float("nan"), True))
def test_open_interest_that_cannot_be_read_is_not_zero(value) -> None:
    snap = build_gamma_snapshot([CALL, {**PUT, "open_interest": value}], 100_000, NOW)
    assert snap["all_expiries"]["regime"] == "UNKNOWN_GAMMA" and snap["all_expiries"]["missing_iv"]["doubtful_rows"] == 1
    assert snap["skipped"]["open_interest_unreadable"] == 1


def test_a_rounded_zero_keeps_the_sign_of_the_exact_sum() -> None:
    tiny = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 1e-9, "mark_iv": 50.0}
    snap = build_gamma_snapshot([tiny], 100_000, NOW)
    overall = snap["all_expiries"]
    assert overall["net_gex_usd_per_1pct"] == 0.0 and overall["net_gex_exact"] > 0 and overall["regime"] == "POSITIVE_GAMMA"
    _, summary = interpret_gamma(parse_context({"gamma": snap["analysis_input"]}).gamma, Decimal("100000"))
    assert summary["regime"] == "POSITIVE_GAMMA"


def test_a_model_without_live_contracts_has_no_regime() -> None:
    from src.options_gamma.models import SIGN_VARYING
    assert SIGN_VARYING and all(model_profile([], 100_000, NOW, model).regime is None for model in SIGN_VARYING)


# --- an enormous term next to a tiny width (constructed) ---------------------------------------------------------------

def test_a_huge_position_with_a_huge_volatility_does_not_vanish() -> None:
    quotes = [OptionQuote(100_000, NOW + timedelta(days=30), True, 1e150, 80.0),
              OptionQuote(100_000, NOW + timedelta(days=30), False, 1.0, 0.5)]
    from src.options_gamma import gex
    found = certified_flips(gex._terms(gex.live_quotes(quotes, NOW), 0.0), 100_000.0)
    sign = sign_at(100_000.0, found["flips"], 1.0, 85_000.0, 115_000.0, found["unsettled"], found["sign_low"])
    assert found["flips"] == [] and found["sign_low"] == "POSITIVE" and sign == "POSITIVE"


# --- time: levels, lines, the book ------------------------------------------------------------------------------------

def test_a_stale_snapshot_in_between_ends_every_start(tmp_path) -> None:
    from tests import test_gamma_snapshot as base
    from src.dashboard.state import DashboardState
    state = DashboardState(gamma_log_path=None)
    first = gamma_data.refresh(state, "BTCUSDT", fetch=base._fake_deribit(), now=base.AS_OF)
    if gamma_data.with_age(first, base.AS_OF)["stale"]:
        pytest.skip("the fixture's source times are not fresh at its own time")
    stale = gamma_data.refresh(state, "BTCUSDT", fetch=base._fake_deribit(), now=base.AS_OF + timedelta(hours=3))
    assert first["level_since"]["call_wall"]["since"] == first["as_of"] and stale["level_since"] == {}


def test_the_zone_history_takes_nothing_from_after_now(tmp_path) -> None:
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    path = tmp_path / "zones.jsonl"
    zone = {"key": "put_wall", "name": "Put Gamma Wall", "level": 99_100.0, "side": "bid", "low": 99_050.0, "high": 99_150.0,
            "wall_low": 99_050.0, "wall_high": 99_100.0, "wall_qty": 300.0, "wall_usd": 3e7, "wall_ratio": 7.0, "wall_since_ms": 0}
    view = {"status": "OK", "as_of": at.isoformat(), "zones": [zone]}
    assert gamma_zones.record_history(path, "BTCUSDT", view, now=at + timedelta(minutes=10))
    finished, shown = gamma_zones._runs(path, "BTCUSDT", at)
    assert finished == [] and shown == {}
    finished, shown = gamma_zones._runs(path, "BTCUSDT", at + timedelta(minutes=11))
    assert len(shown) == 1


def test_a_gamma_line_does_not_begin_before_its_level_existed() -> None:
    from src.dashboard.chart_live import place_drawings
    times = [0, 1800, 3600, 5400]
    def line(start, **over):
        return {"group": "gamma", "name": "Call Wall", "label": "Call Wall", "price": 100.0,
                "start": datetime.fromtimestamp(start, timezone.utc).isoformat(), **over}
    middle = place_drawings([line(2000)], times)[0]
    assert middle["t1"] == 3600 and "starts_inside_candle" not in middle       # the candle after the one it began in
    newest = place_drawings([line(5500)], times)[0]
    assert newest["t1"] == 3600 and newest["style"] == "dashed" and newest["starts_inside_candle"] is True
    exact = place_drawings([line(1800)], times)[0]
    assert exact["t1"] == 1800 and "starts_inside_candle" not in exact


def test_a_zone_line_lies_inside_its_band() -> None:
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    zone = {"key": "call_wall", "name": "Call Gamma Wall", "level": 100_000.0, "level_on_perp": 100_600.0, "side": "ask",
            "low": 100_600.0, "high": 100_750.0, "wall_low": 100_700.0, "wall_high": 100_750.0, "wall_qty": 500.0, "wall_usd": 5e7,
            "wall_ratio": 8.0, "wall_since_ms": 0}
    view = {"status": "OK", "as_of": at.isoformat(), "walls_as_of": at.isoformat(), "zones": [zone],
            "gamma_as_of": at.isoformat(), "gamma_source_as_of": at.isoformat()}
    drawn = gamma_zones.chart_drawings(view, now=at)[0][0]
    assert drawn["band"][0] <= drawn["price"] <= drawn["band"][1] and drawn["index_level"] == 100_000.0


def test_the_mid_carries_the_time_of_its_own_scan() -> None:
    from src.dashboard.state import DashboardState
    now = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    state = DashboardState(gamma_log_path=None)
    view = {"status": "OK", "mid": 100_050.0, "as_of": now.isoformat(), "walls_as_of": (now - timedelta(seconds=10)).isoformat()}
    state.gamma_zones = {"BTCUSDT": {**view, "mid_as_of": (now - timedelta(minutes=9)).isoformat()}}
    assert gamma_data._perp_price(state, "BTCUSDT", now) is None                      # the book is fresh, its mid is not
    state.gamma_zones = {"BTCUSDT": view}
    assert gamma_data._perp_price(state, "BTCUSDT", now) is None                      # a mid without a time is not used
    state.gamma_zones = {"BTCUSDT": {**view, "mid_as_of": (now - timedelta(seconds=40)).isoformat()}}
    assert gamma_data._perp_price(state, "BTCUSDT", now)["as_of"] == (now - timedelta(seconds=40)).isoformat()


def test_the_context_recorder_judges_the_age_of_the_data() -> None:
    from src.research_lab.kontext import lage
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    made = at - timedelta(hours=3)
    rows = [{**CALL, "underlying_price": 100_000, "creation_timestamp": int(made.timestamp() * 1000)}]
    seen = lage._gamma({"rows": rows, "index_price": 100_000, "as_of": (at - timedelta(minutes=1)).isoformat()}, at)
    assert seen["data_as_of"] == made.isoformat() and at - datetime.fromisoformat(seen["data_as_of"]) > lage.MAX_GAMMA_AGE


def test_max_pain_of_another_expiry_is_another_level() -> None:
    records = [(0.0, {"max_pain": 100_000.0}, "2026-12-25"), (300.0, {"max_pain": 100_000.0}, "2026-12-25"),
               (600.0, {"max_pain": 100_000.0}, "2026-12-26"), (900.0, {"max_pain": 100_000.0}, "2026-12-26"),
               (1200.0, {"max_pain": 100_000.0}, "2026-12-26"), (1500.0, {"max_pain": 100_000.0}, "2026-12-26")]
    runs = gamma_data._level_runs(records, "max_pain")
    assert len(runs) == 2 and [r["expiry"] for r in runs] == ["2026-12-25", "2026-12-26"]
    walls = gamma_data._level_runs([(m, {"call_wall": 100_000.0}, e) for m, _, e in records], "call_wall")
    assert len(walls) == 1


# --- S41 ---------------------------------------------------------------------------------------------------------------

def test_s41_stays_locked_through_a_reload() -> None:
    from src.research_lab.forward import gamma_callwall
    reloaded = importlib.reload(gamma_callwall)
    assert reloaded.summarize(["gehalten"] * 30, ["gebrochen"] * 30, 60, 0)["verdict"] == "NICHT_VALIDIERT"
