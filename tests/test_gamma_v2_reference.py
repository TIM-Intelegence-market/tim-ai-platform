"""Gamma V2 (G-4): independent references for the option math and edge cases.

References: the standard library's NormalDist with finite differences, and Deribit's own ticker greeks."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import NormalDist

import pytest

from src.options_gamma import OptionQuote, build_gamma_snapshot, compute_gex_profile, parse_instrument
from src.options_gamma.gex import NEG_TO_POS, POS_TO_NEG, gex_at, sign_at, zero_crossings
from src.options_gamma.greeks import bs_delta, bs_gamma
from src.options_gamma.snapshot import VERIFIED_CONTRACTS, flips_in_window, quotes_from_book_summary

FIXTURES = Path(__file__).parent / "fixtures" / "options_gamma"
DERIBIT = json.loads((FIXTURES / "deribit_ticker_greeks_2026-12-23.json").read_text())
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
N = NormalDist()


def _ref_delta(s: float, k: float, t: float, v: float, call: bool) -> float:
    d1 = (math.log(s / k) + 0.5 * v * v * t) / (v * math.sqrt(t))
    return N.cdf(d1) if call else N.cdf(d1) - 1


@pytest.mark.parametrize("moneyness", [0.6, 0.9, 1.0, 1.1, 1.6])  # ITM, ATM, OTM
@pytest.mark.parametrize("years,vol", [(1 / 365, 0.4), (30 / 365, 0.6), (1.0, 0.8), (30 / 365, 3.0)])
def test_greeks_match_an_independent_finite_difference(moneyness, years, vol) -> None:
    s, k, h = 100_000.0, 100_000.0 * moneyness, 1.0
    for call in (True, False):
        assert bs_delta(s, k, years, vol, call) == pytest.approx(_ref_delta(s, k, years, vol, call), abs=1e-12)
    fd = (_ref_delta(s + h, k, years, vol, True) - _ref_delta(s - h, k, years, vol, True)) / (2 * h)
    assert bs_gamma(s, k, years, vol) == pytest.approx(fd, rel=1e-5, abs=1e-12)


@pytest.mark.parametrize("row", DERIBIT["rows"], ids=[r[0] for r in DERIBIT["rows"]])
def test_greeks_match_deribit_on_its_underlying_price(row) -> None:
    name, stamp_ms, underlying, iv, delta, gamma, rate, _index = row
    _, expiry, strike, is_call = parse_instrument(name)
    years = (expiry.timestamp() - stamp_ms / 1000) / (365 * 86400)
    # Tolerance: Deribit rounds delta to 5 decimals and gamma to about 4 significant digits.
    assert bs_delta(underlying, strike, years, iv / 100, is_call, rate) == pytest.approx(delta, abs=5e-5)
    assert bs_gamma(underlying, strike, years, iv / 100, rate) == pytest.approx(gamma, rel=1e-3)


def test_exposure_is_the_usd_delta_change_for_a_one_percent_move() -> None:
    """gamma * OI * size * S^2 * 1 % against the finite difference of the position's delta times S * 1 %."""
    s, k, t, v, oi = 100_000.0, 105_000.0, 30 / 365, 0.55, 250.0
    quote = OptionQuote(k, NOW + timedelta(days=30), True, oi, v, multiplier=1.0)
    profile = compute_gex_profile("BTC", s, NOW, [quote])
    step = s * 1e-4
    delta_btc_per_usd = (_ref_delta(s + step, k, t, v, True) - _ref_delta(s - step, k, t, v, True)) / (2 * step) * oi
    assert profile.net_gex == pytest.approx(delta_btc_per_usd * (s * 0.01) * s, rel=1e-5)


def test_every_zero_crossing_with_its_direction() -> None:
    assert zero_crossings([1, 2, 3, 4, 5], [2, -2, -1, 1, 1]) == [
        {"price": 1.5, "direction": POS_TO_NEG}, {"price": 3.5, "direction": NEG_TO_POS}]
    assert zero_crossings([1, 2, 3], [1, 0, 1]) == []                                   # a touch is no flip
    assert zero_crossings([1, 2, 3], [-1, 0, 1]) == [{"price": 2, "direction": NEG_TO_POS}]
    assert zero_crossings([1, 2], [0, 0]) == []


def test_sign_comes_from_the_crossing_next_to_the_price() -> None:
    flips = [{"price": 90.0, "direction": POS_TO_NEG}, {"price": 100.0, "direction": NEG_TO_POS}]
    assert [sign_at(p, flips, 5.0, 80, 120) for p in (85, 95, 110)] == ["POSITIVE", "NEGATIVE", "POSITIVE"]
    assert sign_at(90.0, flips, 5.0, 80, 120) is None and sign_at(130, flips, 5.0, 80, 120) is None
    assert sign_at(100, [], -1.0, 80, 120) == "NEGATIVE" and sign_at(100, [], None, 80, 120) is None


def test_multiple_crossings_agree_with_the_curve_itself() -> None:
    near, far = NOW + timedelta(days=1), NOW + timedelta(days=90)
    quotes = [OptionQuote(92_000, near, False, 3000, 0.5), OptionQuote(108_000, near, True, 3000, 0.5),
              OptionQuote(100_000, far, True, 2000, 0.5), OptionQuote(100_000, far, False, 1000, 0.5)]
    flips = flips_in_window(quotes, 100_000, NOW)
    assert len(flips) >= 2 and {f["direction"] for f in flips} == {NEG_TO_POS, POS_TO_NEG}
    net = gex_at(quotes, 100_000, NOW)
    for price in (86_000, 92_000, 100_000, 108_000, 114_000):
        assert sign_at(price, flips, net, 85_000, 115_000) == ("POSITIVE" if gex_at(quotes, price, NOW) > 0 else "NEGATIVE")


def _row(name: str, **over) -> dict:
    return {"instrument_name": name, "open_interest": 10.0, "mark_iv": 50.0, **over}


@pytest.mark.parametrize("row,reason", [
    (_row("BTC-23DEC26-100000-C"), "expired"),                                 # settled 08:00 UTC today
    (_row("BTC-24DEC26-100000-C", mark_iv=None), "no_iv"),
    (_row("BTC-24DEC26-100000-C", mark_iv=float("nan")), "no_iv"),
    (_row("BTC-24DEC26-100000-C", mark_iv=float("inf")), "no_iv"),
    (_row("BTC-24DEC26-100000-C", open_interest=None), "open_interest_unreadable"),
    (_row("BTC-24DEC26-100000-C", open_interest=-1.0), "no_open_interest"),
])
def test_unusable_rows_are_left_out_with_a_reason(row, reason) -> None:
    quotes, skipped = quotes_from_book_summary([row], "BTC", NOW)
    assert quotes == [] and skipped[reason] == 1


def test_duplicate_instruments_count_once() -> None:
    quotes, skipped = quotes_from_book_summary([_row("BTC-24DEC26-100000-C")] * 2, "BTC", NOW)
    assert len(quotes) == 1 and skipped["duplicate"] == 1


def test_contract_size_is_never_assumed() -> None:
    rows = [_row("BTC-24DEC26-100000-C")]
    for specs in ({}, {"BTC-24DEC26-100000-C": {"contract_size": None, "instrument_type": "reversed"}},
                  {"BTC-24DEC26-100000-C": {"contract_size": 1.0, "instrument_type": "linear"}}):
        quotes, skipped = quotes_from_book_summary(rows, "BTC", NOW, specs)
        assert quotes == [] and skipped["no_contract_spec"] == 1
    quotes, _ = quotes_from_book_summary(rows, "BTC", NOW, {"BTC-24DEC26-100000-C": {"contract_size": 0.1, "instrument_type": "reversed"}})
    assert quotes[0].multiplier == 1.0 and quotes[0].open_interest == 10.0  # OI is already in base currency
    quotes, skipped = quotes_from_book_summary([_row("SOL-24DEC26-200-C")], "SOL", NOW)
    assert quotes == [] and skipped["no_contract_spec"] == 1 and set(VERIFIED_CONTRACTS) == {"BTC", "ETH"}


def test_extreme_iv_and_the_last_second_before_expiry_stay_finite() -> None:
    for vol, seconds in ((5.0, 3600), (0.01, 3600), (0.5, 1)):
        quote = OptionQuote(100_000, NOW + timedelta(seconds=seconds), True, 100, vol)
        assert math.isfinite(compute_gex_profile("BTC", 100_000, NOW, [quote]).net_gex)


def test_overflow_is_refused_not_passed_on() -> None:
    with pytest.raises(ValueError):
        compute_gex_profile("BTC", 100_000, NOW, [OptionQuote(100_000, NOW + timedelta(days=1), True, 1e308, 0.5)])


def test_a_listed_instrument_list_is_required_for_a_live_snapshot() -> None:
    with pytest.raises(ValueError):
        build_gamma_snapshot([_row("BTC-24DEC26-100000-C")], 100_000, NOW, specs={})
