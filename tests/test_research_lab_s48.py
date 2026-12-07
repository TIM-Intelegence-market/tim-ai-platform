from src.research_lab.studies import s48_price_impact as s48


def flat_day(n=1440):
    # quiet background: 1 BTC each side, price moves 1 bp per minute
    return dict(buy=[1.0] * n, sell=[1.0] * n, first=[100.0] * n, last=[100.01] * n, high=[100.02] * n, low=[99.99] * n)


def make(**arrays):
    return s48.DayMinutes("2021-01-01", **arrays)


def test_heavy_selling_with_little_movement_is_absorption_and_large_movement_is_impulse():
    d = flat_day()
    d["sell"][300] = 50.0; d["last"][300] = 100.0  # heavy selling, price unchanged: absorption
    d["sell"][400] = 50.0; d["last"][400] = 95.0   # heavy selling, price -5 %: impulse
    found = s48.events(make(**d))
    assert 300 in found["SELL_ABSORPTION"] and 300 not in found["SELL_IMPULSE"]
    assert 400 in found["SELL_IMPULSE"] and 400 not in found["SELL_ABSORPTION"]


def test_thresholds_use_only_the_minutes_before():
    d = flat_day()
    d["sell"][300] = 50.0; d["last"][300] = 100.0
    before = s48.events(make(**d))["SELL_ABSORPTION"]
    d["sell"][301:] = [1000.0] * (1440 - 301)  # huge selling afterwards must not change the decision at 300
    assert 300 in before and 300 in s48.events(make(**d))["SELL_ABSORPTION"]


def test_confirmation_needs_no_new_low_reclaim_and_buyers():
    d = flat_day()
    d["first"][300] = 100.0; d["low"][300] = 99.0
    d["last"][302] = 100.5; d["buy"][302] = 5.0; d["low"][301] = d["low"][302] = 99.5
    assert s48.confirmation(make(**d), 300, "SELL") == 302
    d["low"][301] = 98.0  # new low first: no case
    assert s48.confirmation(make(**d), 300, "SELL") is None


def test_outcome_sign_and_dedup():
    d = flat_day()
    d["last"] = [100.0] * 315 + [101.0] * (1440 - 315)
    assert round(s48.outcomes(make(**d), 300, "SELL")[15], 6) == 100.0
    assert round(s48.outcomes(make(**d), 300, "BUY")[15], 6) == -100.0
    assert s48.dedup([300, 310, 329, 330, 400]) == [300, 330, 400]


def test_trailing_quantile_matches_brute_force_and_skips_gaps():
    import math
    import random

    rng = random.Random(3)
    values = [rng.random() if rng.random() > 0.1 else math.nan for _ in range(600)]
    fast = s48._trailing_quantile(values, 0.95)
    for m in (240, 241, 417, 599):
        window = sorted(v for v in values[m - 240:m] if not math.isnan(v))
        assert abs(fast[m] - s48._quantile(window, 0.95)) < 1e-12
    assert all(math.isnan(v) for v in fast[:240])


def test_verdict_needs_enough_cases_better_than_impulse_and_positive_bound():
    def cell(n, mean, low):
        return {"n": n, "mean_bps": mean, "ci95_bps": [low, mean + 5]}
    empty = {str(h): {"n": 0} for h in s48.HORIZONS}
    table = {"B_bestaetigt": {k: dict(empty) for k in s48.KINDS}}
    table["B_bestaetigt"]["SELL_ABSORPTION"]["30"] = cell(150, 6.0, 1.0)
    table["B_bestaetigt"]["SELL_IMPULSE"]["30"] = cell(150, 2.0, -3.0)
    assert s48.verdict(table)["weiter_pruefen"] is True
    table["B_bestaetigt"]["SELL_ABSORPTION"]["30"] = cell(99, 6.0, 1.0)
    assert s48.verdict(table)["weiter_pruefen"] is False


def test_verdict_without_impulse_comparison_is_not_evaluable():
    empty = {str(h): {"n": 0} for h in s48.HORIZONS}
    table = {"B_bestaetigt": {k: dict(empty) for k in s48.KINDS}}
    table["B_bestaetigt"]["SELL_ABSORPTION"]["30"] = {"n": 100, "mean_bps": 20.0, "ci95_bps": [5.0, 30.0]}
    assert s48.verdict(table) == {"weiter_pruefen": False, "passed": []}
