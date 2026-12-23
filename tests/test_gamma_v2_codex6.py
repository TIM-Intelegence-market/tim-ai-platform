"""Gamma V2: one regression test per finding of the sixth Codex review (of d44256f)."""
from __future__ import annotations

import gzip
import json
import os
import runpy
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.dashboard import gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot, gex_at
from src.options_gamma import gex
from src.options_gamma.gex import FlipSearchIncomplete, certified_flips, sign_at
from src.options_gamma.models import DealerModel, model_profile
from src.orderflow_scenario.positioning import interpret_gamma, parse_context
from src.research_lab.orderbook import walls

NOW = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)
CALL = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}


# --- missing IV, contradicting rows: unknown, at every price and on the way to the analyses ---------------------------

@pytest.mark.parametrize("extra", (
    [{"instrument_name": "BTC-30DEC26-101000-P", "open_interest": 1, "mark_iv": 0, "underlying_price": 101_000}],
    [{"instrument_name": "BTC-30DEC26-110000-P", "open_interest": 1, "mark_iv": 0}],
    [{"instrument_name": "BTC-30DEC26-100000-P", "open_interest": 0.001, "mark_iv": 0}],
    [{"instrument_name": "BTC-30DEC26-100000-P", "open_interest": 200, "mark_iv": 50.0},
     {"instrument_name": "BTC-30DEC26-100000-P", "open_interest": 201, "mark_iv": 50.0}],
))
def test_any_position_that_cannot_be_priced_makes_the_sign_unknown_everywhere(extra) -> None:
    snap = build_gamma_snapshot([CALL, *extra], 100_000, NOW)
    overall = snap["all_expiries"]
    assert overall["regime"] == "UNKNOWN_GAMMA" and overall["flip_search"] is None
    assert overall["missing_iv"]["sign_of_net_gex_certain"] is False
    parsed = parse_context({"gamma": snap["analysis_input"]})
    statements, summary = interpret_gamma(parsed.gamma, Decimal("110000"))
    assert "regime" not in summary and "model_gex_sign_at_price" not in summary
    assert not [s for s in statements if "gamma" in s.text and ("positive" in s.text or "negative" in s.text)]


def test_the_input_hash_changes_with_a_position_that_has_no_iv() -> None:
    def snap(oi: float) -> dict:
        return build_gamma_snapshot([CALL, {"instrument_name": "BTC-30DEC26-99000-P", "open_interest": oi, "mark_iv": 0}], 100_000, NOW)
    assert snap(1)["input_hash"] != snap(200)["input_hash"]
    assert build_gamma_snapshot([CALL], 100_000, NOW)["input_hash"] == gex.chain_input_hash(
        "BTC", 100_000, NOW, [OptionQuote(100_000.0, datetime(2026, 12, 30, 8, tzinfo=timezone.utc), True, 10.0, 0.5)], 0.0)


# --- numbers at the edge of floats -------------------------------------------------------------------------------------

def test_a_quote_floats_cannot_carry_is_never_dropped_silently() -> None:
    expiry = NOW + timedelta(days=365)
    quotes = [OptionQuote(100_000, expiry, True, 1e-300, 1.0), OptionQuote(100_000, expiry, False, 1e-323, 1e-40)]
    assert gex_at(quotes, 100_000, NOW) < 0
    try:
        search = certified_flips(gex._terms(gex.live_quotes(quotes, NOW), 0.0), 100_000)
    except FlipSearchIncomplete:
        return  # unknown is an honest answer
    assert sign_at(100_000, search["flips"], None, 85_000, 115_000, search["unsettled"], search["sign_low"]) in (None, "NEGATIVE")


def test_a_sum_within_the_error_of_its_exponents_has_no_sign() -> None:
    soon = NOW + timedelta(hours=1)
    quotes = [OptionQuote(100_000, soon, True, 1.00000001, 1e-6), OptionQuote(100_000.00000000001, soon, False, 1.0, 1e-6)]
    terms = gex._terms(gex.live_quotes(quotes, NOW), 0.0)
    assert gex._scaled(terms, 100_000.01068434665)[0] == 0.0   # the true sign is negative; the float sum said positive
    assert gex._scaled(terms, 100_000.0)[0] > 0                # at the strike the call's larger size decides safely


def test_the_stored_search_window_is_never_wider_than_what_was_searched() -> None:
    spot = 100_000.0052
    overall = build_gamma_snapshot([CALL], spot, NOW)["all_expiries"]
    low, high = overall["flip_search"]
    assert low >= spot * 0.85 and high <= spot * 1.15


# --- window and definitions ---------------------------------------------------------------------------------------------

def test_a_chain_outside_the_strike_window_still_gives_a_snapshot() -> None:
    snap = build_gamma_snapshot([{"instrument_name": "BTC-30DEC26-150000-C", "open_interest": 10, "mark_iv": 80.0}], 100_000, NOW)
    assert snap["all_expiries"]["net_gex_usd_per_1pct"] > 0 and snap["all_expiries"]["call_wall"] is None
    assert snap["all_expiries"]["open_interest"] == 10.0
    max_pain = next(item for item in snap["levels"] if item["key"] == "max_pain")
    assert "alle Strikes" in max_pain["definition"] and "±" not in max_pain["definition"]


def test_the_dealer_models_use_the_registered_wall_definition() -> None:
    expiry = NOW + timedelta(days=7)
    profile = model_profile([OptionQuote(90_000, expiry, True, 10, 0.5), OptionQuote(110_000, expiry, False, 10, 0.5)], 100_000, NOW, DealerModel.M0)
    assert profile.call_wall is None and profile.put_wall is None
    assert gex.compute_gex_profile("X", 100_000, NOW, [OptionQuote(90_000, expiry, True, 10, 0.5)]).call_wall is None


# --- perpetual against index --------------------------------------------------------------------------------------------

def test_look_back_and_entry_context_move_the_perp_price_to_the_index_scale() -> None:
    from src.dashboard import signal_kontext
    from src.dashboard.move_context import _gamma
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    inp = {"as_of": (at - timedelta(minutes=1)).isoformat(), "call_wall": 100_000.0, "gamma_flip": 100_000.0, "perp_ratio": 1.006,
           "gamma_flips": [{"price": 100_000.0, "direction": "POS_TO_NEG"}], "flip_search_low": 85_000.0, "flip_search_high": 115_000.0}
    seen = _gamma({"end": at, "close": 100_300.0}, {"analysis_input": inp}, market="perp")   # 100,300 on the perp = 99,701.79 on the index
    assert seen["sign_at_close"] == "POSITIVE" and seen["below_flip"] is True and seen["perp_basis_known"] is True
    assert seen["close_on_index"] == pytest.approx(99_701.79, abs=0.01)
    assert signal_kontext.gamma("LONG", 100_300.0, at, {"analysis_input": inp}, "perp")["lage"] == "frei"          # below the wall on the index
    assert signal_kontext.gamma("LONG", 100_700.0, at, {"analysis_input": inp}, "perp")["lage"] == "ziel_hinter_wand"
    plain = _gamma({"end": at, "close": 100_300.0}, {"analysis_input": {**inp, "perp_ratio": None}}, market="perp")
    assert plain["perp_basis_known"] is False and plain["sign_at_close"] == "NEGATIVE"  # compared as it is, and said so


def test_a_zone_band_lies_on_the_perpetuals_scale() -> None:
    level = [{"key": "call_wall", "name": "Call Gamma Wall", "price": 100_000.0}]
    wall = {"low": 100_700.0, "high": 100_750.0, "qty": 500.0, "ratio": 8.0, "notional_usd": 5e7, "since_ms": 0, "side": "ask"}
    zone = gamma_zones.confirm(level, [wall], mid=100_500.0, perp_ratio=1.006)[0]
    assert (zone["low"], zone["high"], zone["level"]) == (pytest.approx(100_600.0), 100_750.0, 100_000.0)


def test_a_wall_price_that_is_no_number_measures_nothing() -> None:
    from src.dashboard import signal_kontext
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    snap = {"analysis_input": {"as_of": (at - timedelta(minutes=1)).isoformat(), "call_wall": float("nan")}}
    assert signal_kontext.gamma("LONG", 102_000.0, at, snap)["status"] != "GEMESSEN"


# --- times ------------------------------------------------------------------------------------------------------------

def test_every_reader_rejects_the_same_unusable_source_times() -> None:
    base = datetime(2026, 12, 23, 9, 59, tzinfo=timezone.utc)
    now = base + timedelta(minutes=1)
    snap = build_gamma_snapshot([CALL], 100_000, base)
    good = {**snap, "source_as_of": (base - timedelta(minutes=1)).isoformat(), "source_as_of_newest": (base - timedelta(seconds=5)).isoformat()}
    assert gamma_data.known_at(good, now, timedelta(minutes=20)) == base
    assert gamma_data.with_age(good, now)["stale"] is False and gamma_zones.gamma_check(good, now)[0] == "OK"
    for bad in ({**good, "source_as_of": "2026-12-23T09:58:00"}, {**good, "source_as_of_newest": None}, {**good, "source_as_of_newest": ""}):
        assert gamma_data.known_at(bad, now, timedelta(minutes=20)) is None
        assert gamma_data.with_age(bad, now)["stale"] is True
        assert gamma_zones.gamma_check(bad, now)[0] != "OK"


def test_the_plan_context_judges_the_age_from_the_source_time() -> None:
    from src.dashboard.vp_plans import gex_context
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    snap = build_gamma_snapshot([CALL], 100_000, at - timedelta(minutes=1))
    old = {**snap, "source_as_of": (at - timedelta(hours=2)).isoformat(), "source_as_of_newest": (at - timedelta(minutes=2)).isoformat()}
    assert gex_context(old, 100_000.0, at)["usable"] is False
    fresh = {**old, "source_as_of": (at - timedelta(minutes=3)).isoformat()}
    assert gex_context(fresh, 100_000.0, at)["usable"] is True and gex_context(fresh, 100_000.0, at)["age_seconds"] == 180


def test_a_level_does_not_keep_its_start_across_a_time_nobody_looked() -> None:
    first = build_gamma_snapshot([CALL], 99_000, NOW)
    first["level_since"] = gamma_data.level_since(first, None)
    soon = build_gamma_snapshot([CALL], 99_000, NOW + timedelta(minutes=5))
    assert gamma_data.level_since(soon, first)["call_wall"]["since"] == first["as_of"]
    later = build_gamma_snapshot([CALL], 99_000, NOW + timedelta(hours=2))
    assert gamma_data.level_since(later, first)["call_wall"]["since"] == later["as_of"]


def test_data_that_arrived_old_is_not_logged_as_an_observed_level(tmp_path) -> None:
    from tests import test_gamma_snapshot as base
    from src.dashboard.state import DashboardState
    log = tmp_path / "gamma_levels.jsonl"
    state = DashboardState(gamma_log_path=log)
    gamma_data.refresh(state, "BTCUSDT", fetch=base._fake_deribit(), now=base.AS_OF)
    lines = log.read_text().count("\n") if log.exists() else 0
    current = gamma_data.with_age(state.gamma["BTCUSDT"], base.AS_OF)
    assert lines == (0 if current["stale"] else 1)
    gamma_data.refresh(state, "BTCUSDT", fetch=base._fake_deribit(), now=base.AS_OF + timedelta(hours=3))   # same rows, now 3 h old
    assert (log.read_text().count("\n") if log.exists() else 0) == lines


def test_history_and_zone_drawings_take_nothing_from_after_now(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    path = tmp_path / "gamma_levels.jsonl"
    path.write_text("".join(json.dumps({"symbol": "BTCUSDT", "as_of": (at + timedelta(minutes=m)).isoformat(), "call_wall": 100_000.0}) + "\n"
                            for m in (5, 10)))
    assert gamma_data.history_drawings(path, "BTCUSDT", 0, at) == ([], {})
    view = {"status": "OK", "as_of": (at + timedelta(minutes=5)).isoformat(), "walls_as_of": at.isoformat(), "zones": [],
            "gamma_as_of": at.isoformat(), "gamma_source_as_of": at.isoformat()}
    assert gamma_zones.chart_drawings(view, now=at) == ([], [])


def test_the_context_recorder_takes_no_options_snapshot_from_after_its_hour() -> None:
    from src.research_lab.kontext import lage
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    rows = [{**CALL, "underlying_price": 100_000}]
    with pytest.raises(ValueError):
        lage._gamma({"rows": rows, "index_price": 100_000, "as_of": (at + timedelta(minutes=30)).isoformat()}, at)
    taken = at - timedelta(minutes=30)
    assert lage._gamma({"rows": rows, "index_price": 100_000, "as_of": taken.isoformat()}, at)["as_of"] == taken.isoformat()


def test_the_chart_text_names_a_stretch_with_unknown_sign() -> None:
    from tests.test_gamma_v2_codex5 import ETH_ROWS
    rows = [{**row, "underlying_price": row["underlying_price"] * 1.0005} for row in ETH_ROWS]
    snap = build_gamma_snapshot(rows, 1000.5, NOW, currency="ETH")
    overall = snap["all_expiries"]
    assert overall["flips"] == [] and overall["flip_unsettled"]
    note = gamma_data.state_note({**snap, "spot": 1010.0})   # read at a price outside the unknown stretch
    assert note is None or "unbekanntem Vorzeichen" in note


# --- order book ---------------------------------------------------------------------------------------------------------

def test_a_crossed_book_has_no_mid_and_no_walls() -> None:
    tracker = walls.Tracker(walls.BUCKET_USD["BTCUSDT"])
    tracker.mid, tracker.last_scan_ms = 100_000.0, 1
    tracker.walls[("bid", 99_900.0)] = {"since_ms": 0}
    book = walls.Book()
    book.bids, book.asks = {Decimal("100002"): Decimal("1")}, {Decimal("100001"): Decimal("1")}
    tracker.scan(7_200_000, book)
    assert tracker.mid is None and tracker.walls == {}


def test_a_replacement_of_the_same_size_is_noticed(tmp_path) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    path = folder / "2026-12-23.1.jsonl.gz"
    data = gzip.compress(b"")
    path.write_bytes(data)
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.advance()
    resets = []
    tail.book.reset = lambda: resets.append("book")  # type: ignore[method-assign]
    tail.advance()
    assert resets == []
    other = folder / "new.tmp"
    other.write_bytes(data)
    os.replace(other, path)   # same name, same size, another file
    tail.advance()
    assert resets == ["book"]


# --- S41 ----------------------------------------------------------------------------------------------------------------

def test_s41_stays_locked_through_runpy(tmp_path) -> None:
    log = tmp_path / "empty.jsonl"
    log.write_text("")
    out = subprocess.run([sys.executable, "-m", "runpy", "src.research_lab.forward.gamma_callwall", "--log", str(log)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and '"verdict": "NICHT_VALIDIERT"' in out.stdout
    with pytest.warns(RuntimeWarning):
        namespace = runpy.run_module("src.research_lab.forward.gamma_callwall")
    assert namespace["summarize"](["gehalten"] * 30, ["gebrochen"] * 30, 60, 0)["verdict"] == "NICHT_VALIDIERT"
