from __future__ import annotations

import ast
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.options_gamma import (
    GexObservationEngine,
    OptionQuote,
    bs_delta,
    bs_gamma,
    compute_gex_profile,
    load_chain_snapshot,
)
from src.options_gamma.gex import _total_gex, gex_at

FIXTURE = Path(__file__).parent / "fixtures" / "options_gamma" / "btc_chain_sample.json"
NOW = datetime(2026, 10, 21, 12, tzinfo=timezone.utc)


def _sample():
    return load_chain_snapshot(json.loads(FIXTURE.read_text()))


def test_gamma_matches_closed_form_reference():
    # S=K=100, T=30d, vol=50 %: d1 = 0.5*vol*sqrt(T), gamma = pdf(d1)/(S*vol*sqrt(T))
    years = 30 / 365
    d1 = 0.5 * 0.5 * math.sqrt(years)
    expected = math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (100 * 0.5 * math.sqrt(years))
    assert bs_gamma(100, 100, years, 0.5) == pytest.approx(expected, rel=1e-12)
    assert bs_gamma(100, 100, years, 0.5) == pytest.approx(0.027759, abs=1e-6)


def test_gamma_is_derivative_of_delta_and_same_for_puts():
    s, k, t, v, h = 67000.0, 70000.0, 14 / 365, 0.55, 1.0
    call_fd = (bs_delta(s + h, k, t, v, True) - bs_delta(s - h, k, t, v, True)) / (2 * h)
    put_fd = (bs_delta(s + h, k, t, v, False) - bs_delta(s - h, k, t, v, False)) / (2 * h)
    assert call_fd == pytest.approx(bs_gamma(s, k, t, v), rel=1e-5)
    assert put_fd == pytest.approx(bs_gamma(s, k, t, v), rel=1e-5)
    assert bs_delta(s, k, t, v, True) - bs_delta(s, k, t, v, False) == pytest.approx(1.0)


@pytest.mark.parametrize("args", [(0, 1, 1, 0.5), (1, 0, 1, 0.5), (1, 1, 0, 0.5), (1, 1, 1, 0)])
def test_gamma_rejects_invalid_inputs(args):
    with pytest.raises(ValueError):
        bs_gamma(*args)


def test_sample_profile_levels():
    symbol, spot, as_of, chain = _sample()
    profile = compute_gex_profile(symbol, spot, as_of, chain)
    assert profile.regime == "POSITIVE_GAMMA"
    assert profile.call_wall == 70000
    assert profile.put_wall == 65000
    assert profile.skipped_expired == 1
    assert profile.gamma_flip is not None and 60000 < profile.gamma_flip < spot
    live = [(q, (q.expiry - as_of).total_seconds() / (365 * 24 * 3600)) for q in chain if q.expiry > as_of]
    assert _total_gex(live, profile.gamma_flip - 50, 0.0) < 0 < _total_gex(live, profile.gamma_flip + 50, 0.0)
    assert profile.net_gex == pytest.approx(sum(s.call_gex + s.put_gex for s in profile.strikes))


def test_call_gex_positive_put_gex_negative_and_units():
    expiry = NOW + timedelta(days=30)
    call = OptionQuote(100, expiry, True, 10, 0.5)
    put = OptionQuote(100, expiry, False, 10, 0.5)
    profile = compute_gex_profile("X", 100, NOW, [call, put])
    (row,) = profile.strikes
    gamma = bs_gamma(100, 100, (expiry - NOW).total_seconds() / (365 * 24 * 3600), 0.5)
    assert row.call_gex == pytest.approx(gamma * 10 * 100 * 100 * 0.01)
    assert row.put_gex == pytest.approx(-row.call_gex)
    assert profile.regime == "NEUTRAL_GAMMA" or abs(profile.net_gex) < 1e-9


def test_only_puts_is_negative_regime_without_flip():
    expiry = NOW + timedelta(days=7)
    chain = [OptionQuote(k, expiry, False, 100, 0.6) for k in (90, 95, 100)]
    profile = compute_gex_profile("X", 100, NOW, chain)
    assert profile.regime == "NEGATIVE_GAMMA"
    assert profile.call_wall is None and profile.put_wall is not None
    assert profile.gamma_flip is None


def test_expired_only_chain_gives_empty_profile_and_no_observation():
    chain = [OptionQuote(100, NOW - timedelta(days=1), True, 10, 0.5)]
    profile = compute_gex_profile("X", 100, NOW, chain)
    assert profile.strikes == () and profile.gamma_flip is None
    assert GexObservationEngine().evaluate(profile) == []


def test_hash_is_order_independent_and_input_sensitive():
    symbol, spot, as_of, chain = _sample()
    a = compute_gex_profile(symbol, spot, as_of, chain)
    b = compute_gex_profile(symbol, spot, as_of, list(reversed(chain)))
    c = compute_gex_profile(symbol, spot + 1, as_of, chain)
    assert a.input_hash == b.input_hash != c.input_hash


def test_observation_is_observe_only_and_deduplicated():
    symbol, spot, as_of, chain = _sample()
    profile = compute_gex_profile(symbol, spot, as_of, chain)
    engine = GexObservationEngine()
    (obs,) = engine.evaluate(profile)
    assert obs.kind == "POSITIVE_GAMMA_REGIME"
    assert obs.mode == "OBSERVE" and obs.rule_id == "gex_regime"
    assert obs.input_hash == profile.input_hash
    fields = {e["field"]: e for e in obs.evidence}
    assert fields["call_wall"]["value"] == 70000
    assert fields["call_wall"]["distance_pct"] == pytest.approx((70000 - spot) / spot * 100, abs=1e-4)
    json.dumps(obs.to_dict())
    assert engine.evaluate(profile) == []
    assert GexObservationEngine().evaluate(profile)[0].observation_id == obs.observation_id


def test_rejects_naive_datetimes_and_bad_types():
    with pytest.raises(ValueError):
        OptionQuote(100, datetime(2026, 11, 1), True, 1, 0.5)
    with pytest.raises(ValueError):
        compute_gex_profile("X", 100, datetime(2026, 10, 21), [])
    with pytest.raises(ValueError):
        load_chain_snapshot({"symbol": "X", "spot": 1, "as_of": NOW.isoformat(), "chain": [
            {"strike": 1, "expiry": NOW.isoformat(), "type": "future", "open_interest": 1, "implied_vol": 0.5}]})


NON_FINITE = (math.nan, math.inf, -math.inf)
QUOTE_FIELDS = {"strike": 100.0, "open_interest": 10.0, "implied_vol": 0.5, "multiplier": 1.0}


@pytest.mark.parametrize("field", sorted(QUOTE_FIELDS))
@pytest.mark.parametrize("bad", NON_FINITE)
def test_option_quote_rejects_non_finite_numbers(field, bad):
    """P21-1-06: NaN passes every `<= 0` check; NaN and +/-inf must be rejected like any invalid number."""
    values = {**QUOTE_FIELDS, field: bad}
    with pytest.raises(ValueError):
        OptionQuote(values["strike"], NOW + timedelta(days=7), True, values["open_interest"], values["implied_vol"],
                    values["multiplier"])


@pytest.mark.parametrize("field", ["strike", "open_interest", "implied_vol", "multiplier"])
@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
def test_chain_snapshot_rejects_non_finite_numbers(field, bad):
    row = {"strike": 100, "expiry": (NOW + timedelta(days=7)).isoformat(), "type": "call", "open_interest": 10,
           "implied_vol": 0.5}
    data = {"symbol": "X", "spot": 100, "as_of": NOW.isoformat(), "chain": [row]}
    if field == "multiplier":
        data["multiplier"] = bad
    else:
        row[field] = bad
    with pytest.raises(ValueError):
        load_chain_snapshot(data)


# P21-B6 critique: spot and rate are inputs of the same calculation; NaN/inf there gave net_gex = nan silently.
_ONE_QUOTE = [OptionQuote(100.0, NOW + timedelta(days=7), True, 10.0, 0.5, 1.0)]


@pytest.mark.parametrize("bad", NON_FINITE)
def test_gex_profile_rejects_non_finite_spot_and_rate(bad):
    with pytest.raises(ValueError):
        compute_gex_profile("X", bad, NOW, _ONE_QUOTE)
    with pytest.raises(ValueError):
        compute_gex_profile("X", 100.0, NOW, _ONE_QUOTE, rate=bad)
    with pytest.raises(ValueError):
        gex_at(_ONE_QUOTE, bad, NOW)
    with pytest.raises(ValueError):
        gex_at(_ONE_QUOTE, 100.0, NOW, rate=bad)


@pytest.mark.parametrize("bad", ["nan", "inf", "-inf"])
def test_chain_snapshot_rejects_non_finite_spot(bad):
    row = {"strike": 100, "expiry": (NOW + timedelta(days=7)).isoformat(), "type": "call", "open_interest": 10,
           "implied_vol": 0.5}
    with pytest.raises(ValueError):
        load_chain_snapshot({"symbol": "X", "spot": bad, "as_of": NOW.isoformat(), "chain": [row]})


def test_gex_profile_numbers_are_finite_for_valid_inputs():
    profile = compute_gex_profile("X", 100.0, NOW, _ONE_QUOTE, rate=0.03)
    assert math.isfinite(profile.net_gex) and math.isfinite(gex_at(_ONE_QUOTE, 100.0, NOW, rate=0.03))


def test_option_quote_keeps_valid_limits():
    """Zero open interest and tiny positive values stay allowed; zero or negative strike/vol/multiplier do not."""
    expiry = NOW + timedelta(days=7)
    assert OptionQuote(1e-9, expiry, False, 0.0, 1e-9, 1e-9).open_interest == 0.0
    assert OptionQuote(1e12, expiry, True, 1e12, 10.0, 100.0).strike == 1e12
    for strike, oi, vol, mult in ((0, 1, 0.5, 1), (100, -1, 0.5, 1), (100, 1, 0, 1), (100, 1, 0.5, 0)):
        with pytest.raises(ValueError):
            OptionQuote(strike, expiry, True, oi, vol, mult)


def test_package_has_no_network_or_execution_imports():
    forbidden = {"socket", "requests", "httpx", "urllib", "aiohttp", "websockets", "ccxt", "subprocess"}
    for path in (Path(__file__).parents[1] / "src" / "options_gamma").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in forbidden, f"{path.name} imports {name}"


def test_learning_doc_exercise_numbers():
    assert bs_gamma(100, 100, 30 / 365, 0.5) == pytest.approx(0.0278, abs=5e-5)
    gex = bs_gamma(67000, 70000, 30 / 365, 0.48) * 1000 * 67000**2 * 0.01
    assert gex == pytest.approx(1.88e6, rel=0.01)
    straddle_gamma = 2 * bs_gamma(100, 100, 30 / 365, 0.5)
    breakeven = 100 * 0.5 / math.sqrt(365)
    assert breakeven == pytest.approx(2.62, abs=0.01)
    assert 0.5 * straddle_gamma * breakeven**2 == pytest.approx(0.19, abs=0.005)
    assert 0.5 * straddle_gamma * 16 == pytest.approx(0.44, abs=0.005)


# P31-K1 (critique of B6): finite but extreme inputs overflowed to net_gex = inf without an error. Every GEX result
# (per quote, per strike, sums, scan values) must be finite, otherwise the chain is rejected like any invalid input.
def _quote(oi: float, multiplier: float = 1.0, is_call: bool = True) -> OptionQuote:
    return OptionQuote(100.0, NOW + timedelta(days=7), is_call, oi, 0.5, multiplier)


@pytest.mark.parametrize("chain", [
    [_quote(1e300, 1e300)],                       # one quote overflows by itself (critique's case)
    [_quote(2e307), _quote(2e307)],               # each finite, the strike sum overflows
    [_quote(2e307), _quote(2e307, is_call=False), _quote(2e307)],  # inf - inf would be nan somewhere
])
def test_gex_overflow_is_rejected_not_returned_as_inf(chain):
    with pytest.raises(ValueError, match="finite"):
        compute_gex_profile("X", 100.0, NOW, chain)
    with pytest.raises(ValueError, match="finite"):
        gex_at(chain, 100.0, NOW)


def test_large_but_finite_gex_still_works():
    profile = compute_gex_profile("X", 100.0, NOW, [_quote(1e290)])
    assert math.isfinite(profile.net_gex) and profile.net_gex > 0
