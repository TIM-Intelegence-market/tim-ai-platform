"""S59: Schwankungspreis gegen TIMs Prognose."""
from __future__ import annotations

import json
import math
import random
from datetime import date, timedelta

import pytest

from src.research_lab.studies import s59
from src.research_lab.studies.s15 import Garch

D = date(2021, 6, 1)


def trade(minute: float, iv: float, side: str = "sell", strike: int = 30_000, **extra: object) -> dict:
    return {"instrument_name": f"BTC-2JUN21-{strike}-C", "iv": iv, "direction": side, "index_price": 30_000.0,
            "timestamp": s59._ms(D) + int(minute * 60_000), **extra}


def test_sell_iv_uses_only_executable_atm_trades_inside_the_window():
    good = [trade(481, 80), trade(500, 90), trade(539, 100)]
    noise = [trade(479, 500), trade(540, 500), trade(539.99, 500), trade(500, 500, "buy"), trade(500, 500, strike=30_500),
             trade(500, 500, block_trade_id="x"), trade(500, 500, liquidation="T"), trade(500, 0)]
    assert s59.sell_iv(good + noise, D) == 90
    assert s59.sell_iv(good[:2], D) is None


def test_straddle_is_fair_when_moves_match_the_implied_vol():
    iv, rng = 80.0, random.Random(1)
    sd = iv / 100 * math.sqrt(s59.YEARS)
    # In BTC gerechnet liegt der faire Wert unter dem Maß, in dem 1/Kurs driftfrei ist
    moves = [math.exp(rng.gauss(sd * sd / 2, sd)) - 1 for _ in range(200_000)]
    assert abs(sum(s59.straddle(iv, m)[0] for m in moves) / len(moves)) < 2e-4


def test_costs_and_stress_reduce_the_result():
    gross, net = s59.straddle(80, 0.01)
    assert gross - net == pytest.approx(2 * 0.0003 + 0.00015)
    assert s59.straddle(80, 0.01, True)[1] < net
    assert s59.straddle(80, -0.2)[1] < -0.2  # Absturz: Auszahlung in BTC wächst


def test_forecast_sums_six_steps():
    flat = Garch(0.1, 0.1, 0.8)  # langfristige Varianz 1
    assert s59.day_ahead_vol(flat, 1.0) == pytest.approx(math.sqrt(6 * 365))


def test_expensive_looks_only_at_the_past():
    ratios = [(D + timedelta(days=i), 1.0 + i % 2) for i in range(100)]
    flags = s59.expensive(ratios)
    assert min(flags) == D + timedelta(days=90)
    changed = ratios[:95] + [(d, 99.0) for d, _ in ratios[95:]]
    assert all(s59.expensive(changed)[d] == f for d, f in flags.items() if d < ratios[95][0])


def test_forecast_ignores_prices_after_eight(monkeypatch):
    monkeypatch.setattr(s59, "START", date(2020, 1, 1))
    end, rng, px, opens = date(2021, 1, 20), random.Random(3), 100.0, {}
    for t in range(s59._ms(date(2020, 1, 1)), s59._ms(end) + 1, 300_000 * 12):
        px *= math.exp(rng.gauss(0, 0.005))
        opens[t] = px
    d = date(2021, 1, 10)
    later = {t: v * (1 if t <= s59._ms(d, 480) else 1.5 + t % 7) for t, v in opens.items()}
    assert s59.day_forecasts(opens, end)[d] == s59.day_forecasts(later, end)[d]


def test_judge_needs_every_year_and_holm():
    base = {"n": 300, "min_n": 200, "net": 0.002, "stress": 0.001, "by_year": {2021: {"net": 0.1}, 2022: {"net": 0.1}}}
    res = {"H1": {**base, "p": 0.04}, "H2": {**base, "p": 0.03}}
    s59.judge(res)
    assert not res["H1"]["passed"] and not res["H2"]["passed"]
    res = {"H1": {**base, "p": 0.001}, "H2": {**base, "p": 0.001, "by_year": {2021: {"net": -0.1}}}}
    s59.judge(res)
    assert res["H1"]["passed"] and not res["H2"]["passed"]


def test_check_stays_closed_without_a_pass(tmp_path):
    (tmp_path / "t.json").write_text(json.dumps({"results": {"H1": {"passed": False}}}))
    with pytest.raises(SystemExit):
        s59.main(["check", "--root", str(tmp_path), "--train", str(tmp_path / "t.json"), "--out", str(tmp_path / "o")])
    with pytest.raises(ValueError):
        s59.load_ivs(tmp_path, date(2025, 1, 2))


def test_gaps_use_the_last_known_price_and_never_drop_the_day():
    ivs, start = {D: 80.0}, s59._ms(D)
    opens = {start + m * 60_000: 100.0 for m in range(0, 541, 5)}  # danach keine Kerze mehr
    opens[s59._ms(D + timedelta(days=1), 480)] = 1.0  # nach dem Verfallsfenster, darf nicht zählen
    assert s59.cases(ivs, opens, D + timedelta(days=5))[0]["move"] == 0
    assert s59.cases(ivs, opens, D + timedelta(days=1)) == []
