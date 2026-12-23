"""Gamma V2: one regression test per finding of the fifth Codex review (of 47b6836, the whole gamma area)."""
from __future__ import annotations

import gzip
import json
import math
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard import gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot, gex_at
from src.options_gamma import gex
from src.options_gamma.gex import certified_flips, sign_at
from src.options_gamma.models import DealerModel, model_profile
from src.orderflow_scenario.positioning import parse_context
from src.research_lab.orderbook import walls

NOW = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)


def _search(quotes, spot):
    return certified_flips(gex._terms(gex.live_quotes(quotes, NOW), 0.0), spot)


def _never_wrong(quotes, spot, search, prices) -> int:
    """The sign read from the search is the sign of the directly computed GEX, or unknown. Returns the unknown count."""
    unknown = 0
    for price in prices:
        value = gex_at(quotes, price, NOW)
        got = sign_at(price, search["flips"], None, spot * 0.85, spot * 1.15, search["unsettled"], search["sign_low"])
        if got is None:
            unknown += 1
        elif value != 0:
            assert got == ("POSITIVE" if value > 0 else "NEGATIVE"), (price, value, got)
    return unknown


# --- P1-1: two zeros inside a stretch below the resolution ----------------------------------------------------------

def test_a_dip_narrower_than_the_resolution_is_named_unknown_not_overlooked() -> None:
    spike = 100_000.0037
    quotes = [OptionQuote(100_000, NOW + timedelta(days=30), True, 10, 0.6),
              OptionQuote(spike, NOW + timedelta(hours=1), False, 1e-4, 1e-6)]  # a put with an IV of 0.0001 %
    assert gex_at(quotes, spike, NOW) < 0 < gex_at(quotes, spike + 0.01, NOW)
    search = _search(quotes, 100_000)
    assert sign_at(spike, search["flips"], None, 85_000, 115_000, search["unsettled"], search["sign_low"]) is None
    assert sign_at(spike + 1, search["flips"], None, 85_000, 115_000, search["unsettled"], search["sign_low"]) == "POSITIVE"
    unknown = _never_wrong(quotes, 100_000, search, [spike - 0.02 + 0.00001 * i for i in range(4000)])
    assert 0 < unknown < 2500  # unknown only within about a cent around the dip


# --- P1-2: two flips on one cent, spot between them (Codex's ETH example) --------------------------------------------

ETH_ROWS = [{"instrument_name": "ETH-24DEC26-1000-C", "open_interest": 10_000, "mark_iv": 1.2, "underlying_price": 999.99979452},
            {"instrument_name": "ETH-23DEC26-1000-P", "open_interest": 5_000.163482, "mark_iv": 3.0, "underlying_price": 999.99994863}]


def test_two_flips_on_one_cent_never_give_the_wrong_sign_outside() -> None:
    snap = build_gamma_snapshot(ETH_ROWS, 1000.0, NOW, currency="ETH")
    overall = snap["all_expiries"]
    assert overall["flips"] == [] and overall["flip_unsettled"] and overall["net_gex_usd_per_1pct"] < 0
    quotes = [OptionQuote(1000, NOW + timedelta(hours=25), True, 10_000, 0.012, forward_ratio=0.99999979452),
              OptionQuote(1000, NOW + timedelta(hours=1), False, 5_000.163482, 0.03, forward_ratio=0.99999994863)]
    low, high = overall["flip_search"]
    gamma = parse_context({"gamma": snap["analysis_input"]}).gamma
    for price in (999.9, 999.98, 1000.0, 1000.01, 1000.02, 1000.5):
        value = gex_at(quotes, price, NOW)
        got = sign_at(price, overall["flips"], overall["net_gex_usd_per_1pct"], low, high, overall["flip_unsettled"], overall["flip_sign_low"])
        assert got in (None, "POSITIVE" if value > 0 else "NEGATIVE"), (price, value, got)
        assert got == sign_at(price, [{"price": p, "direction": d} for p, d in gamma.gamma_flips], float(gamma.net_gex),
                              float(gamma.flip_search_low), float(gamma.flip_search_high), gamma.flip_unsettled, gamma.flip_sign_low)
    assert sign_at(1000.0, [], overall["net_gex_usd_per_1pct"], low, high, overall["flip_unsettled"], overall["flip_sign_low"]) is None
    assert sign_at(1000.5, [], overall["net_gex_usd_per_1pct"], low, high, overall["flip_unsettled"], overall["flip_sign_low"]) == "POSITIVE"
    assert gamma_data.state_note(snap) is None  # the spot itself lies in the unknown stretch


# --- P1-3: values that underflow to zero far from every strike -------------------------------------------------------

def test_a_crossing_far_from_every_strike_is_found_where_it_is_not_where_floats_end() -> None:
    soon = NOW + timedelta(hours=1)
    quotes = [OptionQuote(90_000, soon, True, 100, 0.05), OptionQuote(110_000, soon, False, 100, 0.05)]
    assert gex_at(quotes, 99_000, NOW) == 0.0  # plain floats cannot tell the sign here
    search = _search(quotes, 100_000)
    width = 0.05 * math.sqrt(3600 / gex.SECONDS_PER_YEAR)
    shift = 0.5 * width

    def log_ratio(price: float) -> float:  # ln(|call part| / |put part|), exact in logs
        return (-0.5 * (math.log(price / 90_000) / width + shift) ** 2) - (-0.5 * (math.log(price / 110_000) / width + shift) ** 2)

    a, b = 95_000.0, 105_000.0
    for _ in range(80):
        middle = (a + b) / 2
        a, b = (middle, b) if log_ratio(middle) > 0 else (a, middle)
    assert [item["direction"] for item in search["flips"]] == ["POS_TO_NEG"]
    assert search["flips"][0]["price"] == pytest.approx(a, abs=0.02)
    assert sign_at(a - 5, search["flips"], None, 85_000, 115_000, search["unsettled"], search["sign_low"]) == "POSITIVE"
    assert sign_at(a + 5, search["flips"], None, 85_000, 115_000, search["unsettled"], search["sign_low"]) == "NEGATIVE"


# --- P1-4: the S41 lock with interpreter options before -m ------------------------------------------------------------

@pytest.mark.parametrize("options", (["-B", "-m"], ["-X", "utf8", "-m"], ["-Bm"]))
def test_s41_stays_locked_whatever_options_come_before_m(tmp_path, options) -> None:
    log = tmp_path / "empty.jsonl"
    log.write_text("")
    out = subprocess.run([sys.executable, *options, "src.research_lab.forward.gamma_callwall", "--log", str(log)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and '"verdict": "NICHT_VALIDIERT"' in out.stdout
    assert "BESTANDEN\"" not in out.stdout.replace("NICHT_BESTANDEN", "")


# --- P1-5: one settlement rule for snapshot and dealer models ---------------------------------------------------------

def test_the_dealer_models_stop_counting_an_option_when_the_snapshot_does() -> None:
    at = datetime(2026, 12, 25, 7, 45, tzinfo=timezone.utc)  # 15 minutes before the expiry
    quotes = [OptionQuote(100_000, datetime(2026, 12, 25, 8, tzinfo=timezone.utc), True, 100, 0.5)]
    assert gex_at(quotes, 100_000, at) == 0.0
    profile = model_profile(quotes, 100_000, at, DealerModel.M0)
    assert profile.net_gex == 0 and profile.used == 0 and profile.skipped == 1


def test_open_interest_without_iv_in_the_settlement_window_is_reported_as_settling() -> None:
    at = datetime(2026, 12, 25, 7, 45, tzinfo=timezone.utc)
    rows = [{"instrument_name": "BTC-25DEC26-100000-P", "open_interest": 200, "mark_iv": 0},
            {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}]
    overall = build_gamma_snapshot(rows, 100_000, at)["all_expiries"]
    assert overall["settling"] == {"contracts": 1, "open_interest": 200.0, "window_minutes": 30}
    assert overall["missing_iv"]["open_interest"] == 0.0  # settling, not "IV missing": it has no gamma any more


# --- P1-6: duplicate rows that differ only in the underlying price ---------------------------------------------------

def test_two_rows_with_different_underlying_prices_are_a_conflict_in_either_order() -> None:
    row = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}
    other = {"instrument_name": "BTC-30DEC26-105000-C", "open_interest": 5, "mark_iv": 50.0, "underlying_price": 100_000}
    pair = [{**row, "underlying_price": 100_000}, {**row, "underlying_price": 110_000}]
    results = [build_gamma_snapshot([*order, other], 100_000, NOW) for order in (pair, pair[::-1])]
    assert results[0]["skipped"]["conflicting_duplicate"] == 2
    assert results[0]["all_expiries"]["net_gex_usd_per_1pct"] == results[1]["all_expiries"]["net_gex_usd_per_1pct"]
    assert results[0]["input_hash"] == results[1]["input_hash"]


# --- P1-7: the strike window must not change statements about the whole chain ----------------------------------------

def test_the_strike_window_changes_the_walls_only() -> None:
    rows = [{"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0},
            {"instrument_name": "BTC-30DEC26-95000-P", "open_interest": 5, "mark_iv": 55.0},
            {"instrument_name": "BTC-30DEC26-60000-P", "open_interest": 4_000, "mark_iv": 90.0},   # outside ±35 %
            {"instrument_name": "BTC-08JAN27-150000-C", "open_interest": 9_000, "mark_iv": 80.0}]  # outside, another expiry
    narrow, wide = (build_gamma_snapshot(rows, 100_000, NOW, strike_window=w) for w in (0.35, 0.60))
    for key in ("net_gex_usd_per_1pct", "gross_gex_usd_per_1pct", "regime", "flips", "open_interest", "contracts", "scenarios"):
        assert narrow["all_expiries"][key] == wide["all_expiries"][key], key
    assert narrow["all_expiries"]["open_interest"] == 13_015.0
    assert narrow["main_expiry"]["expiry"] == wide["main_expiry"]["expiry"]
    assert narrow["main_expiry"]["max_pain"] == wide["main_expiry"]["max_pain"]
    assert narrow["main_expiry"]["share_of_open_interest"] == wide["main_expiry"]["share_of_open_interest"]
    assert narrow["input_hash"] == wide["input_hash"]
    assert narrow["all_expiries"]["oi_walls"]["puts"][0][0] == 95_000.0 and wide["all_expiries"]["oi_walls"]["puts"][0][0] == 60_000.0


# --- P1-8: open interest without IV ---------------------------------------------------------------------------------

def test_a_net_gex_that_missing_iv_could_turn_around_is_unknown() -> None:
    rows = [{"instrument_name": "BTC-30DEC26-101000-C", "open_interest": 10, "mark_iv": 50.0},
            {"instrument_name": "BTC-30DEC26-99000-P", "open_interest": 200, "mark_iv": 0}]
    overall = build_gamma_snapshot(rows, 100_000, NOW)["all_expiries"]
    assert overall["net_gex_usd_per_1pct"] > 0  # the partial sum, shown as what it is
    assert overall["regime"] == "UNKNOWN_GAMMA" and overall["flip_search"] is None and overall["flips"] == []
    assert overall["missing_iv"]["open_interest"] == 200.0 and overall["missing_iv"]["sign_of_net_gex_certain"] is False
    assert overall["missing_iv"]["max_gex_usd_per_1pct"] > overall["net_gex_usd_per_1pct"]
    at_the_money = [rows[0], {"instrument_name": "BTC-30DEC26-100000-P", "open_interest": 0.1, "mark_iv": 0}]
    assert build_gamma_snapshot(at_the_money, 100_000, NOW)["all_expiries"]["missing_iv"]["max_gex_usd_per_1pct"] is None
    small_far = [{**rows[0], "open_interest": 1000}, {"instrument_name": "BTC-30DEC26-70000-P", "open_interest": 0.01, "mark_iv": 0}]
    certain = build_gamma_snapshot(small_far, 100_000, NOW)["all_expiries"]
    assert certain["regime"] == "POSITIVE_GAMMA" and certain["missing_iv"]["sign_of_net_gex_certain"] is True


def test_the_bound_for_missing_iv_is_never_below_the_gamma_of_any_volatility() -> None:
    from src.options_gamma.snapshot import Position, _missing_iv_bound
    expiry = NOW + timedelta(days=7)
    for strike in (70_000, 95_000, 99_900, 100_100, 130_000):
        _, bound = _missing_iv_bound([Position(strike, expiry, False, 1.0)], set(), 100_000, NOW)
        worst = max(abs(gex_at([OptionQuote(strike, expiry, False, 1.0, iv / 1000)], 100_000, NOW)) for iv in range(1, 5000))
        assert bound >= worst * (1 - 1e-9), strike


# --- P1-9: an old source time behind a fresh receipt -----------------------------------------------------------------

def test_look_back_and_entry_context_judge_the_age_from_the_source_time() -> None:
    from src.dashboard import signal_kontext
    from src.dashboard.move_context import FEHLT, OK, _gamma
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)

    def snap(source_minutes: int, **extra) -> dict:
        return {"analysis_input": {"as_of": (at - timedelta(minutes=5)).isoformat(), "call_wall": 101_000.0,
                                   "source_as_of": (at - timedelta(minutes=source_minutes)).isoformat(),
                                   "source_as_of_newest": (at - timedelta(minutes=6)).isoformat(), **extra}}

    event = {"end": at, "close": 100_000.0}
    assert _gamma(event, snap(10))["status"] == OK and signal_kontext.gamma("LONG", 102_000.0, at, snap(10))["status"] == "GEMESSEN"
    assert _gamma(event, snap(120))["status"] == FEHLT and signal_kontext.gamma("LONG", 102_000.0, at, snap(120))["status"] != "GEMESSEN"
    for broken in (snap(10, source_as_of=None), snap(10, source_as_of_newest=(at + timedelta(minutes=1)).isoformat())):
        assert _gamma(event, broken)["status"] == FEHLT and signal_kontext.gamma("LONG", 102_000.0, at, broken)["status"] != "GEMESSEN"


def test_a_snapshot_without_wall_and_range_measures_nothing() -> None:
    from src.dashboard import signal_kontext
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    bare = {"analysis_input": {"as_of": (at - timedelta(minutes=1)).isoformat()}}
    assert signal_kontext.gamma("LONG", 102_000.0, at, bare)["status"] != "GEMESSEN"
    assert signal_kontext.gamma("LONG", 102_000.0, at, {"analysis_input": {**bare["analysis_input"], "expected_move_high": 103_000.0}}) == {
        "status": "GEMESSEN", "wand": None, "spanne_rand": 103_000.0, "lage": "frei"}


def test_a_live_snapshot_carries_its_source_times_into_the_analysis_input() -> None:
    from tests import test_gamma_snapshot as base
    snap = gamma_data.fetch_snapshot("BTC", fetch=base._fake_deribit(), now=base.AS_OF)
    assert "source_as_of" in snap["analysis_input"] and snap["analysis_input"]["source_as_of"] == snap["source_as_of"]
    assert snap["analysis_input"]["source_as_of_newest"] == snap["source_as_of_newest"]


# --- P2-10: an old order book is not a fresh perpetual price ---------------------------------------------------------

def test_the_perp_price_and_the_drawn_zones_go_by_the_time_of_the_book() -> None:
    from src.dashboard.state import DashboardState
    now = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    state = DashboardState(gamma_log_path=None)
    view = {"status": "OK", "mid": 100_050.0, "as_of": now.isoformat(), "walls_as_of": (now - timedelta(minutes=9)).isoformat()}
    state.gamma_zones = {"BTCUSDT": view}
    assert gamma_data._perp_price(state, "BTCUSDT", now) is None
    state.gamma_zones = {"BTCUSDT": {**view, "walls_as_of": (now - timedelta(seconds=30)).isoformat()}}
    assert gamma_data._perp_price(state, "BTCUSDT", now)["as_of"] == (now - timedelta(seconds=30)).isoformat()
    zone = {"key": "put_wall", "name": "Put Gamma Wall", "level": 99_100.0, "side": "bid", "low": 99_050.0, "high": 99_150.0,
            "wall_low": 99_050.0, "wall_high": 99_100.0, "wall_qty": 300.0, "wall_usd": 3e7, "wall_ratio": 7.0, "wall_since_ms": 0}
    drawn = {**view, "zones": [zone], "gamma_as_of": now.isoformat(), "gamma_source_as_of": now.isoformat()}
    assert len(gamma_zones.chart_drawings(drawn, now=now + timedelta(seconds=30))[0]) == 1          # book 9.5 minutes old
    assert gamma_zones.chart_drawings(drawn, now=now + timedelta(minutes=2))[0] == []                # book 11 minutes old


# --- P2-11: a replaced file of the same run --------------------------------------------------------------------------

def test_a_replaced_file_of_the_same_run_starts_with_an_empty_book(tmp_path) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    path = folder / "2026-12-23.1.jsonl.gz"
    path.write_bytes(gzip.compress(b"x" * 5000))
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail._open(path)
    resets = []
    tail.book.reset = lambda: resets.append("book")        # type: ignore[method-assign]
    tail.tracker.reset = lambda: resets.append("tracker")  # type: ignore[method-assign]
    tail._open(path)
    assert resets == []                      # the same file read on: nothing is thrown away
    tail.offset = 10 ** 9                    # the file on disk is now shorter than what was read: it was replaced
    tail.advance()
    assert resets[:2] == ["book", "tracker"]


# --- P2-12: a level that just moved does not inherit the start of the old one ----------------------------------------

def test_a_level_that_just_moved_starts_now_and_the_old_stretch_is_drawn(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    start = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)

    def line(minutes: int, call: float) -> str:
        return json.dumps({"symbol": "BTCUSDT", "as_of": (start + timedelta(minutes=minutes)).isoformat(), "call_wall": call}) + "\n"

    path = tmp_path / "gamma_levels.jsonl"
    path.write_text("".join(line(m, 100_000.0) for m in range(-60, 5, 5)) + line(5, 105_000.0))
    past, open_since = gamma_data.history_drawings(path, "BTCUSDT", 0, start + timedelta(minutes=6))
    assert open_since["call_wall"] == {"since": (start + timedelta(minutes=5)).isoformat(), "price": 105_000.0, "brief": 0}
    assert [(d["price"], d["end"]) for d in past if d["key"] == "call_wall"] == [(100_000.0, (start + timedelta(minutes=5)).isoformat())]


# --- P2-13: the newest source time counts as well --------------------------------------------------------------------

def test_a_newest_source_time_after_the_receipt_is_not_fresh() -> None:
    base = datetime(2026, 12, 23, 8, tzinfo=timezone.utc)
    snap = build_gamma_snapshot([{"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}], 100_000, base)
    snap["source_as_of"] = (base - timedelta(minutes=1)).isoformat()
    now = base + timedelta(minutes=2)
    ok = {**snap, "source_as_of_newest": (base - timedelta(seconds=5)).isoformat()}
    assert gamma_zones.gamma_check(ok, now)[0] == "OK" and gamma_data.with_age(ok, now)["stale"] is False
    for newest in (base + timedelta(minutes=1), base + timedelta(hours=5), base - timedelta(minutes=3)):
        bad = {**snap, "source_as_of_newest": newest.isoformat()}
        assert gamma_zones.gamma_check(bad, now)[0] != "OK", newest
        assert gamma_data.with_age(bad, now)["stale"] is True, newest


# --- still open after review 4: the perpetual is not the index (E-10), forward ratios in the helpers ----------------

def test_a_level_is_compared_with_the_walls_on_the_perpetuals_scale() -> None:
    level = [{"key": "call_wall", "name": "Call Gamma Wall", "price": 100_000.0}]
    wall = {"low": 100_700.0, "high": 100_750.0, "qty": 500.0, "ratio": 8.0, "notional_usd": 5e7, "since_ms": 0, "side": "ask"}
    assert gamma_zones.confirm(level, [wall], mid=100_500.0) == []                      # 0.7 % away on the index scale
    zone = gamma_zones.confirm(level, [wall], mid=100_500.0, perp_ratio=1.006)[0]       # the perpetual trades 0.6 % higher
    assert zone["level"] == 100_000.0 and zone["wall_low"] == 100_700.0


def test_the_helpers_keep_the_forward_ratio() -> None:
    from src.options_gamma.snapshot import quotes_from_book_summary
    rows = [{"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0, "underlying_price": 101_000}]
    assert quotes_from_book_summary(rows, "BTC", NOW, spot=100_000)[0][0].forward_ratio == pytest.approx(1.01)
    data = {"symbol": "BTC", "spot": 100_000, "as_of": NOW.isoformat(),
            "chain": [{"strike": 100_000, "expiry": "2026-12-30T08:00:00+00:00", "type": "call", "open_interest": 10,
                       "implied_vol": 0.5, "forward_ratio": 1.01}]}
    assert gex.load_chain_snapshot(data)[3][0].forward_ratio == 1.01
