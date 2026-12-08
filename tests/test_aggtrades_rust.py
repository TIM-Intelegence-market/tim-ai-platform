"""The Rust aggTrades reducer (tools/rust/aggreduce) must give exactly the Python reference result.

Skipped where the Rust binary is not built (cargo build --release in tools/rust/aggreduce).
"""
from __future__ import annotations

import pytest

from src.research_lab.data import aggtrades
from src.research_lab.data.aggtrades import (
    AggTradeDayStore,
    reduce_day,
    reduce_day_rust,
    reduce_day_rust_traced,
    rust_binary,
)
from tests.test_research_lab_s2 import DAY, FakeArchive, csv_text, synthetic_day, zipped

pytestmark = pytest.mark.skipif(rust_binary() is None, reason="Rust reducer not built")


@pytest.mark.parametrize("seed", range(8))
def test_rust_matches_reference_on_synthetic_days(seed: int) -> None:
    rows, _ = synthetic_day(100 + seed)
    payload = zipped("x.csv", csv_text(rows, header=seed % 2 == 0))
    assert reduce_day_rust(payload, DAY.date()) == reduce_day(payload, DAY.date())


def _day(rows: list[list[str]]) -> bytes:
    return zipped("x.csv", csv_text(rows))


def _row(trade_id: int, price: str, qty: str, second: int, maker: str = "True") -> list[str]:
    return [str(trade_id), price, qty, "1", "1", str(int(DAY.timestamp() * 1000) + second * 1000), maker, "True"]


def test_rust_edge_cases_match_reference() -> None:
    cases = [
        [],  # empty day
        [_row(1, "7000.10", "0.10000000", 1), _row(2, "7000.1", "0.2", 2), _row(3, "7000.100", "1", 3, "false")],  # equal prices, different text: first wins
        [_row(1, "6999.99", "0.00000001", 5, "1"), _row(2, "7000.00", "12.5", 5, "0"), _row(3, "6999.990", "3.000000000", 61)],
        [_row(1, " 7000.5 ", " 0.5 ", 1, " TRUE ")],  # whitespace around fields
    ]
    for rows in cases:
        payload = _day(rows)
        assert reduce_day_rust(payload, DAY.date()) == reduce_day(payload, DAY.date())


@pytest.mark.parametrize("rows", [
    [_row(1, "7000", "0.123456789", 1)],  # more than eight decimals
    [_row(1, "7000", "0", 1)],  # zero quantity
    [_row(1, "7000", "1", 1, "maybe")],  # unknown flag
    [_row(2, "7000", "1", 1), _row(1, "7000", "1", 2)],  # ids out of order in one minute
    [_row(1, "7000", "1", 86_400)],  # next day
    [_row(1, "7e3", "1e-1", 1)],  # exponent notation: Rust hands it to the reference
    [_row(i, "7000", "9999999999", 1, "False") for i in range(1, 21)],  # buy sum beyond i64 (Codex P24)
    [_row(i, "7000", "9999999999", 1, "True") for i in range(1, 21)],  # sell sum beyond i64
    [_row(1, "7000", "99999999999", 1)],  # quantity alone beyond what Rust handles exactly
    [["\u0661"] + _row(1, "7000", "1", 1)[1:]],  # Unicode digit id (Codex P25, same rule as fpday)
])
def test_rust_raises_or_returns_like_reference(rows: list[list[str]]) -> None:
    payload = _day(rows)
    try:
        expected = reduce_day(payload, DAY.date())
    except ValueError as error:
        with pytest.raises(type(error)):
            reduce_day_rust(payload, DAY.date())
    else:
        assert reduce_day_rust(payload, DAY.date()) == expected


def test_store_prefers_rust_and_verify_compares_with_reference(tmp_path) -> None:
    rows, _ = synthetic_day(77)
    fake = FakeArchive()
    fake.add(DAY.date(), rows)
    entry = AggTradeDayStore(tmp_path, fake).fetch(DAY.date(), verify=True)
    assert entry["reduction"] == "rust" and entry["verified_both"] is True


def test_empty_override_switches_rust_off(monkeypatch) -> None:
    monkeypatch.setenv(aggtrades.RUST_ENV, "")
    assert rust_binary() is None


def test_hand_over_is_reported_as_reference(tmp_path) -> None:
    rows = [_row(i, "7000", "9999999999", 1, "False") for i in range(1, 21)]
    (result, who) = reduce_day_rust_traced(_day(rows), DAY.date())
    assert who == "reference" and result == reduce_day(_day(rows), DAY.date())
    fake = FakeArchive()
    fake.add(DAY.date(), rows)
    entry = AggTradeDayStore(tmp_path, fake).fetch(DAY.date())
    assert entry["reduction"] == "reference"
    (_, who) = reduce_day_rust_traced(_day([_row(1, "7000", "1", 1)]), DAY.date())
    assert who == "rust"
