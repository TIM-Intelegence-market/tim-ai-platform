"""S43: synthetic checks of the logistic fit, the binomial test and the label/feature timing."""
from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from src.research_lab.studies import s42, s43
from src.research_lab.studies.s40_daten import _day_ms
from tests.test_research_lab_s42 import _write_day


def test_fit_separates_simple_data():
    rng = random.Random(1)
    xs = [[rng.gauss(0, 1)] for _ in range(2000)]
    ys = [int(x[0] > 0) for x in xs]
    w = s43.fit(xs, ys)
    assert w[1] > 1.0
    assert s43.score(w, [2.0]) > 0.8 and s43.score(w, [-2.0]) < 0.2


def test_binom_p_upper():
    assert s43.binom_p_upper(0, 10, 0.3) == pytest.approx(1.0)
    assert s43.binom_p_upper(10, 10, 0.5) == pytest.approx(0.5 ** 10)


def test_features_use_only_closed_bars_and_label_starts_after(tmp_path):
    first = date(2021, 1, 1)
    days = [first + timedelta(days=i) for i in range(22)]
    for n, d in enumerate(days):
        s = _day_ms(d)
        rows = []
        for j in range(48):
            px = 50000.0 + 10 * j + n
            rows.append([s + j * 1_800_000, px, px + 60, px - 60, px + 5, 5.0, 4.0, {str(int(px // 10)): [5.0, 4.0]}])
        _write_day(tmp_path, d, rows)
    m = s42.Market(tmp_path, first, days[-1])
    k = len(m.bars) - 10
    f = s43.features(m, k)
    assert f is not None and len(f) == len(s43.FEATURES)
    before = list(f)
    m.bars[k + 1]["c"] += 9999  # the future must not change the features
    assert s43.features(m, k) == before
    t = s43.outcome(m, k, 1)
    assert t is not None and t["entry_ms"] == m.ends[k]
    assert t["risk_frac"] >= s42.MIN_STOP_FRAC - 1e-12
