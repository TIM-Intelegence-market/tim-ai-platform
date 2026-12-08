"""S45: grid size, acceptance detection, limit fill at the zone and daily-scale stop on synthetic data."""
from __future__ import annotations

from datetime import date, timedelta

from src.research_lab.studies import s42, s45
from src.research_lab.studies.s40_daten import _day_ms
from tests.test_research_lab_s42 import _write_day


def test_grid_has_40_configs():
    assert len(s45.CONFIGS) == 40 and len(set(s45.CONFIGS)) == 40


def _market(tmp_path, bars):
    first = date(2021, 1, 1)
    days = [first + timedelta(days=i) for i in range(26)]
    for d in days:
        s = _day_ms(d)
        rows = [[s + j * 1_800_000, 50000.0, 50050.0, 49950.0, 50000.0, 5.0, 5.0, {"4999": [2.5, 2.5], "5000": [2.5, 2.5]}]
                for j in range(48)]
        if d == days[21]:
            for j, f in bars.items():
                rows[j] = f(s + j * 1_800_000)
        _write_day(tmp_path, d, rows)
    return s42.Market(tmp_path, first, days[-1]), _day_ms(days[21])


def test_acceptance_above_previous_high_then_limit_fill(tmp_path):
    # bar 10: opens at 50040 (below PDH 50050), closes 50090 with heavy buying -> acceptance above PDH
    # bar 11: comes back below 50050 -> limit at the zone traded through
    m, s0 = _market(tmp_path, {
        10: lambda t: [t, 50040.0, 50095.0, 50035.0, 50090.0, 24.0, 6.0, {"5008": [24.0, 6.0]}],
        11: lambda t: [t, 50090.0, 50092.0, 50020.0, 50060.0, 5.0, 5.0, {"5005": [5.0, 5.0]}],
    })
    k = next(i for i, b in enumerate(m.bars) if b["t"] == s0 + 10 * 1_800_000)
    s = s45.signal(m, k, ("PDH", "PDL"), "LIMIT_ZONE")
    assert s is not None and s["dir"] == 1 and s["limit"] == s["z"]
    assert s45.signal(m, k, ("PDH", "PDL"), "STARK_MARKT") is not None   # rv and delta strong enough
    dr = s45.adr(m, m.bars[k]["day"])
    t = s45.simulate(m, k, s, dr)
    assert t is not None and t["kind"] == "LIMIT" and t["entry"] == s["z"]
    assert t["entry"] - t["stop"] >= s45.STOP_ADR * dr - 1e-9
    c = s45.costs(t, type("F", (), {"cost": staticmethod(lambda d, a, b: 0.0)})())
    assert abs(c["cost_r"] * t["risk_frac"] - (s45.ENTRY_LIMIT_COST + s42.EXIT_COST[t["how"]])) < 1e-12


def test_no_acceptance_without_volume(tmp_path):
    m, s0 = _market(tmp_path, {10: lambda t: [t, 50040.0, 50095.0, 50035.0, 50090.0, 3.0, 2.0, {"5008": [3.0, 2.0]}]})
    k = next(i for i, b in enumerate(m.bars) if b["t"] == s0 + 10 * 1_800_000)
    assert s45.signal(m, k, ("PDH", "PDL"), "LIMIT_ZONE") is None
