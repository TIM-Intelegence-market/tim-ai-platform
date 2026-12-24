"""S57 Options-Verfall: Größe ohne Blick nach vorn, Sperre ab 2025, Regeln und Urteil."""
from __future__ import annotations

import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.research_lab.studies import s57

D = date(2021, 6, 25)


def _row(name: str, minute: int, amount: float = 1.0, day: date = D) -> dict:
    return {"instrument_name": name, "timestamp": s57._ms(day, minute), "amount": amount}


def test_name_and_holdout_lock() -> None:
    assert s57.parse_name("BTC-2JUL21-36000-C") == (date(2021, 7, 2), 36000)
    assert s57.parse_name("BTC-PERPETUAL") is None
    with pytest.raises(ValueError):
        s57._days(s57.START, date(2025, 1, 2))


def test_size_counts_only_known_atm_contracts_of_the_expiry() -> None:
    rows = [_row("BTC-25JUN21-34000-C", 60), _row("BTC-25JUN21-34000-P", 7 * 60),  # der zweite ist um 07:00 noch unbekannt
            _row("BTC-25JUN21-40000-C", 60), _row("BTC-2JUL21-34000-C", 60)]
    empty: tuple = ({}, {})
    totals = {D - timedelta(days=i): empty for i in range(1, 31)}
    totals[D - timedelta(days=1)] = ({(D, 34000): 5.0}, {})
    totals[D] = s57.day_totals(rows, D)
    assert s57.expiry_size(totals, D, 34000) == 6.0
    del totals[D - timedelta(days=30)]
    assert s57.expiry_size(totals, D, 34000) is None


def test_big_day_ignores_the_future() -> None:
    sizes = [(D + timedelta(days=i), float(i % 10)) for i in range(200)]
    before = s57.big_days(sizes[:190])
    after = s57.big_days(sizes[:190] + [(d, 1e9) for d, _ in sizes[190:]])
    assert all(after[d] == v for d, v in before.items())
    assert min(before) == D + timedelta(days=180) and sum(before.values()) == 1


def test_trade_directions() -> None:
    fall = {"day": D, "big": True, "p7": 100.0, "p755": 99.5, "p8": 99.0, "p930": 100.0, "fund": 0.0}
    rise = {**fall, "p755": 100.5, "p8": 101.0}
    assert [round(r, 4) for *_, r in s57.trades([fall, rise], "H1")] == [0.01, -0.01]
    assert [round(r, 4) for *_, r in s57.trades([fall, rise], "H2")] == [0.0101]
    assert round(s57.trades([{**fall, "fund": 0.001}], "H2")[0][2], 4) == 0.0091  # Long zahlt
    assert round(s57.trades([{**fall, "fund": 0.001}], "H1")[0][2], 4) == 0.01  # Gutschrift zählt nicht


def test_planted_effect_is_found_and_costs_reject_a_small_one() -> None:
    def res(effect: float) -> dict:
        ts = [(D + timedelta(days=i), i % 5 == 0, (effect if i % 5 == 0 else 0.0) + (0.001 if i % 2 else -0.001))
              for i in range(500)]
        out = {"H1": s57.summary(ts), "H2": s57.summary([(d, b, 0.0) for d, b, _ in ts])}
        s57.judge_train(out)
        return out
    assert res(0.004)["H1"]["passed"] and not res(0.004)["H2"]["passed"]
    assert not res(0.001)["H1"]["passed"]


def test_validation_stays_closed_without_a_passed_training(tmp_path) -> None:
    train = tmp_path / "t.json"
    train.write_text('{"results": {"H1": {"passed": false}}}')
    with pytest.raises(SystemExit):
        s57.main(["check", "--root", str(tmp_path), "--train", str(train), "--out", str(tmp_path / "o.json")])


def test_funding_reads_archive_zips_but_never_2025(tmp_path: Path) -> None:
    folder = tmp_path / "funding" / "BTCUSDT"
    folder.mkdir(parents=True)
    t = s57._ms(D, 8 * 60)
    with zipfile.ZipFile(folder / "BTCUSDT-fundingRate-2021-06.zip", "w") as z:
        z.writestr("x.csv", f"calc_time,funding_interval_hours,last_funding_rate\n{t - 28_800_000},8,0.5\n{t + 2},8,0.0001\n")
    (folder / "BTCUSDT-fundingRate-2025-01.zip").write_bytes(b"kein zip")  # Öffnen würde scheitern
    assert s57.load_funding(tmp_path, s57.HOLDOUT) == {D: 0.0001}
