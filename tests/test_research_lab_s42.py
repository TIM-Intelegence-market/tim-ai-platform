"""S42 Auktions-Muster: synthetic checks of footprint loader, value area, plan rules, holdout lock and the M1 detector."""
from __future__ import annotations

import gzip
import json
from datetime import date, timedelta

import pytest

from src.research_lab.studies import s42
from src.research_lab.studies.s40_daten import HoldoutRefused, _day_ms
from src.research_lab.studies.s42_daten import footprint_day, read_day


def test_footprint_day_bins_and_sides():
    d = date(2021, 3, 1)
    s = _day_ms(d)
    fp = footprint_day([(s + 1000, 50000.0, 1.0, 1), (s + 61000, 50010.0, 2.0, -1), (s + 31 * 60000, 49990.0, 0.5, 1)], d)
    assert fp["w"] == pytest.approx(10.0)
    assert len(fp["m1"]) == 3 and len(fp["b30"]) == 2
    assert fp["b30"][0][7] == {"5000": [1.0, 0.0], "5001": [0.0, 2.0]}
    assert fp["b30"][0][5:7] == [1.0, 2.0]


def test_footprint_refuses_holdout_trade():
    d = date(2024, 12, 31)
    with pytest.raises(HoldoutRefused):
        footprint_day([(_day_ms(date(2025, 1, 1)) + 5, 1.0, 1.0, 1)], d)


def test_read_day_refuses_holdout(tmp_path):
    with pytest.raises(Exception):
        read_day(tmp_path, date(2025, 1, 2))


def test_value_area_contains_poc_and_70_percent():
    vol = {100: 1.0, 101: 5.0, 102: 10.0, 103: 4.0, 104: 1.0}
    va = s42.value_area(vol, 1.0)
    assert va["POC"] == pytest.approx(102.5)
    assert va["VAL"] == 101 and va["VAH"] == 103
    inside = sum(v for b, v in vol.items() if va["VAL"] <= b < va["VAH"])
    assert inside >= 0.7 * sum(vol.values())


def test_plan_min_stop_and_target_cap():
    stop, target = s42._plan(100.0, 1, 99.9, {"a": 100.3})
    assert stop == pytest.approx(99.4)          # widened to 0.6 %
    assert target == pytest.approx(101.2)       # zone 0.3 below 1 R ignored -> 2 R
    stop, target = s42._plan(100.0, -1, 101.0, {"a": 98.5, "b": 97.0})
    assert target == pytest.approx(98.5)        # nearest zone at >= 1 R


def test_market_refuses_2025(tmp_path):
    with pytest.raises(ValueError):
        s42.Market(tmp_path, date(2024, 12, 30), date(2025, 1, 1))


def _write_day(root, d, bars30, w=10.0):
    m1 = []
    for t, o, h, lo, c, *_ in bars30:
        for i in range(30):
            m1.append([t + i * 60000, o if i == 0 else c, h, lo, c, 0.0, 0.0])
    f = root / "fp" / "BTCUSDT" / f"{d.isoformat()}.json.gz"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(gzip.compress(json.dumps({"w": w, "m1": m1, "b30": bars30}).encode()))


def test_m1_long_absorption_at_previous_day_low(tmp_path):
    first = date(2021, 1, 1)
    days = [first + timedelta(days=i) for i in range(22)]
    for d in days:
        s = _day_ms(d)
        rows = []
        for j in range(48):
            px = 50000.0
            rows.append([s + j * 1_800_000, px, px + 50, px - 50, px, 5.0, 5.0, {"4999": [2.5, 2.5], "5000": [2.5, 2.5]}])
        _write_day(tmp_path, d, rows)
    # last day, bar 10: price comes from above to the previous-day low 49950, heavy selling, high volume, closes above
    d = days[-1]
    s = _day_ms(d)
    rows = []
    for j in range(48):
        if j == 10:
            rows.append([s + j * 1_800_000, 50000.0, 50000.0, 49945.0, 49990.0, 8.0, 22.0, {"4994": [6.0, 16.0], "4999": [2.0, 6.0]}])
        else:
            rows.append([s + j * 1_800_000, 50000.0, 50050.0, 49950.0, 50000.0, 5.0, 5.0, {"4999": [2.5, 2.5], "5000": [2.5, 2.5]}])
    _write_day(tmp_path, d, rows)
    m = s42.Market(tmp_path, first, days[-1])
    k = next(i for i, b in enumerate(m.bars) if b["t"] == s + 10 * 1_800_000)
    assert m.bars[k]["rv"] == pytest.approx(3.0)
    sig = s42.detect(m, "M1", k)
    assert sig is not None and sig["dir"] == 1 and sig["zone"] in ("PDL", "PWL", "PDVAL")
    t = s42.simulate(m, sig)
    assert t is not None and t["risk_frac"] >= s42.MIN_STOP_FRAC - 1e-12
    assert s42.detect(m, "M1", k + 1) is None
