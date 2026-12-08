"""The Rust footprint reducer (tools/rust/aggreduce, binary fpday) must give byte-identical S42 day files.

Skipped where the binary is not built (cargo build --release in tools/rust/aggreduce).
"""
from __future__ import annotations

import io
import json
import random
import zipfile
from datetime import date

import pytest

from src.research_lab.studies import s42_daten
from src.research_lab.studies.s40_daten import HoldoutRefused, _day_ms, iter_aggtrades
from src.research_lab.studies.s42_daten import (
    footprint_archive,
    footprint_day,
    rust_binary,
)

pytestmark = pytest.mark.skipif(rust_binary() is None, reason="Rust footprint reducer not built")
DAY = date(2021, 3, 1)
HEADER = "agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker"


def _zip(lines: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x.csv", "\n".join(lines) + "\n")
    return buf.getvalue()


def _row(i: int, price: str, qty: str, ts: int, maker: str = "false") -> str:
    return f"{i},{price},{qty},{i},{i},{ts},{maker}"


def _json(fp: dict) -> str:
    return json.dumps(fp, separators=(",", ":"))


def _synthetic(seed: int) -> list[str]:
    rng = random.Random(seed)
    s = _day_ms(DAY)
    lines = [HEADER] if seed % 2 else []
    ts = s - 500  # one trade before the day: counted as outside
    for i in range(1, 6000):
        ts += rng.randint(0, 40_000)
        price = f"{50000 + rng.randint(-3000, 3000) / 10:.1f}"
        qty = f"{rng.randint(1, 50000) / 1000:.3f}"
        lines.append(_row(i, price, qty, ts, rng.choice(["true", "false", "True", "1", "0"])))
    return lines


@pytest.mark.parametrize("seed", range(6))
def test_rust_matches_python_byte_for_byte(seed: int) -> None:
    archive = _zip(_synthetic(seed))
    fp, who = footprint_archive(archive, DAY)
    assert who == "rust"
    assert _json(fp) == _json(footprint_day(iter_aggtrades(archive), DAY))


def test_rust_edge_cases_match_python() -> None:
    s = _day_ms(DAY)
    cases = [
        [],
        [HEADER],
        [_row(1, "50000.0", "1", s), _row(2, "50000.00", "2", s + 1, "true"), _row(3, "1e4", "0.1", s + 86_399_999)],
        [_row(1, " 50000.5 ", " 0.001 ", s + 5, " TRUE "), _row(2, "49999.5", "3", s + 86_400_000)],  # whitespace, next day
        [_row(1, "50000", "1", (s + 7) * 1000)],  # microsecond stamp
    ]
    for lines in cases:
        archive = _zip(lines)
        fp, who = footprint_archive(archive, DAY)
        assert who == "rust"
        assert _json(fp) == _json(footprint_day(iter_aggtrades(archive), DAY))


@pytest.mark.parametrize("lines", [
    [_row(1, "50000", "1", _day_ms(date(2025, 1, 1)) + 5)],  # holdout trade
    [_row(1, "50000", "1", 1234)],  # implausible time
    [_row(1, "50000", "1", "12x")],  # broken time
    [_row(1, "nan", "1", _day_ms(DAY) + 1)],  # not a plain number
    ["1,50000,1"],  # short row
    [_row(1, "50000", "1", _day_ms(DAY) + 1).replace("1,", "\u0661,", 1)],  # Unicode digit id (Codex P25)
    [_row(1, "50000", "1", "12x").replace("1,", "\u0661,", 1)],  # Unicode id with broken time
])
def test_rust_hands_over_and_python_decides(lines: list[str]) -> None:
    archive = _zip(lines)
    try:
        expected = footprint_day(iter_aggtrades(archive), DAY)
    except (ValueError, IndexError, HoldoutRefused) as error:
        with pytest.raises(type(error)):
            footprint_archive(archive, DAY)
    else:
        fp, who = footprint_archive(archive, DAY)
        assert who == "python" and _json(fp) == _json(expected)


def test_empty_override_switches_rust_off(monkeypatch) -> None:
    monkeypatch.setenv(s42_daten.RUST_ENV, "")
    assert rust_binary() is None
    fp, who = footprint_archive(_zip([_row(1, "50000", "1", _day_ms(DAY) + 1)]), DAY)
    assert who == "python" and fp["trades"] == 1
