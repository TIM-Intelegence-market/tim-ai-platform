"""S47 Sniper-Range: synthetic checks of profile, imbalance stack, holdout lock, look-ahead, detectors and exits."""
from __future__ import annotations

import gzip
import json
import random
from array import array
from datetime import date, timedelta

import pytest

from src.research_lab.studies import s47
from src.research_lab.studies.s40_daten import _day_ms
from src.research_lab.studies.s42_daten import footprint_day


def _write(root, d, trades):
    f = root / "fp" / "BTCUSDT" / f"{d.isoformat()}.json.gz"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(gzip.compress(json.dumps(footprint_day(trades, d)).encode()))


def _range_days(root, first, ndays, seed=1, override=None):
    """A market that swings between 49 500 and 50 500 (a clean range), one trade every 20 s."""
    rng = random.Random(seed)
    for i in range(ndays):
        d = first + timedelta(days=i)
        s = _day_ms(d)
        trades = []
        for k in range(4320):
            ts = s + k * 20_000
            phase = (k % 1080) / 1080
            px = 50_000 + 500 * (1 - 4 * abs(phase - 0.5)) * (1 if (k // 1080) % 2 else -1) + rng.uniform(-5, 5)
            q = 1.0 + rng.random()
            side = 1 if rng.random() < 0.5 else -1
            if override:
                px, q, side = override(d, k, ts, px, q, side)
            trades.append((ts, px, q, side))
        _write(root, d, trades)


def test_value_area_contains_poc_and_70_percent():
    vol = {100: 1.0, 101: 5.0, 102: 10.0, 103: 4.0, 104: 1.0}
    va = s47.value_area(vol)
    assert s47.lbin(va["POC"]) == 102
    assert s47.lbin(va["VAL"] * 1.000001) == 101 and s47.lbin(va["VAH"] * 0.999999) == 102  # 101..102 hold 15 of 21 >= 70 %
    assert s47.value_area({}) is None


def test_stacked_imbalance_diagonal():
    up = {10: (1.0, 1.0), 11: (6.0, 1.0), 12: (6.0, 1.0), 13: (6.0, 1.0)}
    assert s47.stacked(up, 1)               # buy(11..13) >= 3 x sell(10..12)
    assert not s47.stacked(up, -1)
    two = {10: (1.0, 1.0), 11: (6.0, 1.0), 12: (6.0, 1.0), 13: (1.0, 5.0)}
    assert not s47.stacked(two, 1)          # only two in a row


def test_market_refuses_2025(tmp_path):
    with pytest.raises(ValueError):
        s47.Market(tmp_path, date(2024, 12, 30), date(2025, 1, 1))


def test_state_has_no_lookahead(tmp_path):
    """Changing the last day must not change anything a detector sees before that day."""
    a, b = tmp_path / "a", tmp_path / "b"
    first = date(2021, 3, 1)
    _range_days(a, first, 4)
    _range_days(b, first, 3)
    _range_days(b, first + timedelta(days=3), 1, seed=99,
                override=lambda d, k, ts, px, q, side: (px * 1.05, q * 10, 1))
    ma, mb = s47.Market(a, first, first + timedelta(days=3)), s47.Market(b, first, first + timedelta(days=3))
    cut = s47._ms(first + timedelta(days=3))
    keys = ("va", "range_ok", "z_delta", "z_sell", "atr5", "atr1h", "cvd")
    rows_a = [{k: x[k] for k in keys} for x in ma.bars if x["end"] <= cut]
    rows_b = [{k: x[k] for k in keys} for x in mb.bars if x["end"] <= cut]
    assert rows_a and rows_a == rows_b
    assert any(x["range_ok"] for x in ma.bars)


def test_range_break_pauses_range_mode(tmp_path):
    first = date(2021, 3, 1)

    def breakout(d, k, ts, px, q, side):
        if d == first + timedelta(days=2) and k >= 2000:
            return 53_000 + (k - 2000) * 0.5, q * 3, 1    # far above the range, aggressive buying
        return px, q, side
    _range_days(tmp_path, first, 3, override=breakout)
    m = s47.Market(tmp_path, first, first + timedelta(days=2))
    after = [x for x in m.bars if x["t"] >= _day_ms(first + timedelta(days=2)) + 2000 * 20_000 + 3_600_000]
    assert after and all(x["broken"] and not x["range_ok"] for x in after)


def _toy_market(prices, va):
    """A Market with only a minute grid (for the exit simulation)."""
    m = s47.Market.__new__(s47.Market)
    n = len(prices)
    m.t0, m.n = 0, n
    m.mo, m.mh, m.ml, m.mc = (array("d", [p[i] for p in prices]) for i in range(4))
    m.mvalid = bytearray([1]) * n
    return m


def test_simulate_t1_then_breakeven():
    va = {"VAL": 100.0, "POC": 101.0, "VAH": 102.0}
    # minute 0: entry 100.2; minute 1: T1 101 traded through; minute 2: back to entry -> breakeven on the rest
    m = _toy_market([(100.2, 100.3, 100.1, 100.25), (100.3, 101.2, 100.3, 101.1), (101.0, 101.0, 100.1, 100.2)], va)
    t = s47.simulate(m, {"setup": "A", "dir": 1, "end": 0, "stop": 99.5, "limit": 100.0, "va": va}, "TAKER")
    assert t["legs"][0] == ("ZIEL", 101.0) and t["legs"][1] == ("EINSTAND", 100.2)
    assert t["gross_r"] == pytest.approx(0.5 * 0.8 / 0.7)


def test_simulate_min_stop_and_maker_miss():
    va = {"VAL": 100.0, "POC": 101.0, "VAH": 102.0}
    m = _toy_market([(100.2, 100.3, 100.15, 100.25)] * 3, va)
    t = s47.simulate(m, {"setup": "A", "dir": 1, "end": 0, "stop": 100.19, "limit": 100.0, "va": va}, "TAKER")
    assert t["stop"] == pytest.approx(100.2 * (1 - s47.MIN_STOP_FRAC))
    assert s47.simulate(m, {"setup": "A", "dir": 1, "end": 0, "stop": 99.5, "limit": 100.0, "va": va}, "MAKER") == {"skip": "maker_verpasst"}
    assert s47.simulate(m, {"setup": "A", "dir": 1, "end": 0, "stop": 99.5, "limit": 100.0,
                            "va": {"VAL": 100.0, "POC": 100.1, "VAH": 102.0}}, "TAKER") == {"skip": "ziel_hinter_einstieg"}


def test_simulate_short_stop_first_in_same_minute():
    va = {"VAL": 98.0, "POC": 99.0, "VAH": 100.0}
    m = _toy_market([(99.8, 100.6, 98.5, 99.0)], va)
    t = s47.simulate(m, {"setup": "B", "dir": -1, "end": 0, "stop": 100.5, "limit": 100.0, "va": va}, "TAKER")
    assert t["legs"] == [("STOP", 100.5), ("STOP", 100.5)] and t["gross_r"] == pytest.approx(-1.0)


def test_sweep_and_reclaim_detected(tmp_path, monkeypatch):
    """A wick through VAL with a burst of aggressive selling, back above VAL in the same 5m bar with buyers -> A long."""
    monkeypatch.setattr(s47, "BREAK_PAUSE_MS", 0)   # the toy swing leaves its value area; breaks are tested above
    first = date(2021, 3, 1)
    target_day = first + timedelta(days=2)
    hits = []

    def sweep(d, k, ts, px, q, side):
        if d == target_day and 600 <= k < 615:   # 5 minutes, early on day 3
            j = k - 600
            if j < 9:
                return 49_300.0 - j, 40.0, -1        # aggressive sellers through the value-area low
            return 49_900.0, 80.0, 1                 # buyers take it back (delta > 0)
        return px, q, side
    _range_days(tmp_path, first, 3, override=sweep)
    m = s47.Market(tmp_path, first, target_day)
    for k, b in enumerate(m.bars):
        sig = s47.detect(m, "A", k)
        if sig and _day_ms(target_day) <= b["t"]:
            hits.append(sig)
    assert hits and hits[0]["dir"] == 1 and hits[0]["stop"] < 49_300.0


def test_permutation_and_drawdown():
    assert s47.permutation_p([1.0] * 30, [-1.0] * 30, draws=500) < 0.01
    assert s47.permutation_p([0.0] * 30, [0.0] * 30, draws=200) > 0.5
    assert s47.max_drawdown([1, -2, -1, 3, -1]) == pytest.approx(3.0)
    assert s47.profit_factor([2.0, -1.0]) == pytest.approx(2.0)


def test_spread_cell_keeps_volume_and_splits_by_overlap():
    prof: dict[int, float] = {}
    lo = s47.lprice(500.5)            # a linear cell that starts in the middle of log bin 500
    s47.spread_cell(prof, lo, lo * 1.0002, 10.0)
    assert sum(prof.values()) == pytest.approx(10.0)
    assert set(prof) == {500, 501} and prof[500] == pytest.approx(5.0, rel=1e-3)


def test_maker_wait_fills_in_a_later_minute():
    va = {"VAL": 100.0, "POC": 101.0, "VAH": 102.0}
    # limit 100.1: minute 0 stays above, minute 1 trades through, minute 2 reaches T1
    m = _toy_market([(100.3, 100.4, 100.2, 100.3), (100.3, 100.3, 100.0, 100.1), (100.2, 101.5, 100.2, 101.4),
                     (101.4, 102.5, 101.3, 102.4)], va)
    sig = {"setup": "BASE", "dir": 1, "end": 0, "stop": 99.0, "limit": 100.1, "va": va}
    assert s47.simulate(m, sig, "MAKER") == {"skip": "maker_verpasst"}          # frozen studies: 1 minute
    t = s47.simulate(m, sig, "MAKER", maker_wait=5)
    assert t["entry"] == 100.1 and t["entry_ms"] == s47.M1_MS and t["legs"][0] == ("ZIEL", 101.0)
    assert s47.simulate(m, {**sig, "limit": float("nan")}, "MAKER", maker_wait=5) == {"skip": "keine_minute"}


def test_maker_not_filled_when_open_already_through_limit():
    va = {"VAL": 100.0, "POC": 101.0, "VAH": 102.0}
    m = _toy_market([(99.9, 100.1, 99.8, 100.0)] * 2, va)
    sig = {"setup": "BASE", "dir": 1, "end": 0, "stop": 99.0, "limit": 100.0, "va": va}
    assert s47.simulate(m, sig, "MAKER") == {"skip": "maker_sofort_ausfuehrbar"}


def test_count_starts_on_first_data_day(tmp_path, monkeypatch):
    """The warm-up must not ask for 2019 (the archive and the S42 loader start 2020-01-01)."""
    first = date(2020, 1, 1)
    _range_days(tmp_path / "d", first, 3)
    monkeypatch.setattr(s47, "TRAIN", (first, first + timedelta(days=2)))
    out = tmp_path / "count.json"
    assert s47.main(["count", "--daten", str(tmp_path / "d"), "--funding", str(tmp_path), "--out", str(out)]) == 0
    res = json.loads(out.read_text())
    assert set(res["setups"]) == {"A", "B", "C", "BASE"} and "stack_anteil_30m" in res


def test_years_rule_needs_two_positive_years():
    one_of_two = {"je_jahr": {2020: {"net_mean_r": 0.2}, 2021: {"net_mean_r": -0.1}}}
    two_of_three = {"je_jahr": {2020: {"net_mean_r": 0.2}, 2021: {"net_mean_r": -0.1}, 2022: {"net_mean_r": 0.1}}}
    assert not s47._years_positive(one_of_two) and s47._years_positive(two_of_three)


def test_s47b_break_ends_when_price_is_back_inside(tmp_path):
    first = date(2021, 3, 1)

    def excursion(d, k, ts, px, q, side):
        if d == first + timedelta(days=2) and 2000 <= k < 2300:
            return 53_000.0, q * 3, 1          # 100 minutes far above, aggressive buying: a break
        return px, q, side
    _range_days(tmp_path, first, 3, override=excursion)
    ma = s47.Market(tmp_path, first, first + timedelta(days=2))
    mb = s47.Market(tmp_path, first, first + timedelta(days=2), pause="zurueck")
    back = _day_ms(first + timedelta(days=2)) + 2300 * 20_000
    late = [i for i, x in enumerate(mb.bars) if x["t"] >= back + 3 * 3_600_000]
    assert any(ma.bars[i]["broken"] for i in late)            # S47: still paused hours later
    assert any(mb.bars[i]["broken"] for i, x in enumerate(mb.bars) if x["t"] < back)
    assert not all(mb.bars[i]["broken"] for i in late)        # S47b: the pause ended after the return
