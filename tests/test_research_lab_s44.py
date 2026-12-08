"""S44: grid size, grab detection and daily-scale stop on synthetic data."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.research_lab.studies import s42, s44
from src.research_lab.studies.s40_daten import _day_ms
from tests.test_research_lab_s42 import _write_day


def test_grid_has_40_configs():
    assert len(s44.CONFIGS) == 40 and len(set(s44.CONFIGS)) == 40


def _market(tmp_path, last_bar):
    first = date(2021, 1, 1)
    days = [first + timedelta(days=i) for i in range(26)]  # signal on day 21, then 4 days for the full 72 h hold
    for d in days:
        s = _day_ms(d)
        rows = [[s + j * 1_800_000, 50000.0, 50050.0, 49950.0, 50000.0, 5.0, 5.0, {"4999": [2.5, 2.5], "5000": [2.5, 2.5]}]
                for j in range(48)]
        if d == days[21]:
            rows[10] = last_bar(s + 10 * 1_800_000)
        _write_day(tmp_path, d, rows)
    return s42.Market(tmp_path, first, days[-1]), _day_ms(days[21]) + 10 * 1_800_000


def test_grab_below_previous_low_gives_long_with_daily_stop(tmp_path):
    m, t = _market(tmp_path, lambda t: [t, 49990.0, 49995.0, 49900.0, 49980.0, 6.0, 24.0, {"4990": [6.0, 24.0]}])
    k = next(i for i, b in enumerate(m.bars) if b["t"] == t)
    s = s44.signal(m, k, ("PDH", "PDL"), "GRAB")
    assert s is not None and s["dir"] == 1
    assert s44.signal(m, k, ("PDH", "PDL"), "GRAB_ABS") is not None   # aggressive sellers absorbed
    assert s44.signal(m, k, ("PDH", "PDL"), "ANNAHME") is None
    dr = s44.adr(m, m.bars[k]["day"])
    assert dr == pytest.approx(100.0)
    tr = s44.simulate(m, k, s, dr)
    assert tr is not None and tr["entry"] - tr["stop"] >= s44.STOP_ADR * dr - 1e-9
