import pytest

from src.quality.candle_csv.intervals import (
    format_interval,
    infer_interval,
    is_on_grid,
    parse_interval,
)
from tests.candle_csv_helpers import BASE_TS

MONDAY_TS = BASE_TS + 4 * 86400  # 2026-01-05T00:00:00Z


@pytest.mark.parametrize(
    "text,seconds",
    [
        ("30s", 30),
        ("1m", 60),
        ("5m", 300),
        ("15m", 900),
        ("1h", 3600),
        ("4h", 14400),
        ("1d", 86400),
        ("1w", 604800),
    ],
)
def test_parse_interval_valid(text, seconds):
    interval = parse_interval(text)
    assert interval.seconds == seconds


@pytest.mark.parametrize(
    "text",
    ["", "h", "0h", "1M", "1y", "2w", "3w", "1.5h", "1H", "-1h", "1 h", "1h "],
)
def test_parse_interval_rejects(text):
    with pytest.raises(ValueError):
        parse_interval(text)


def test_infer_interval_mode():
    assert infer_interval([0, 3600, 7200, 7200 + 3600, 50000]) == 3600


def test_infer_interval_tie_goes_to_smallest_difference():
    assert infer_interval([0, 3600, 10800]) == 3600
    assert infer_interval([0, 900, 900 + 3600]) == 900


def test_infer_interval_requires_two_distinct_timestamps():
    assert infer_interval([]) is None
    assert infer_interval([BASE_TS]) is None
    assert infer_interval([BASE_TS, BASE_TS]) is None


def test_grid_intraday_and_daily():
    assert is_on_grid(BASE_TS, 3600, False)
    assert not is_on_grid(BASE_TS + 1800, 3600, False)
    assert is_on_grid(BASE_TS, 86400, False)
    assert not is_on_grid(BASE_TS + 3600, 86400, False)


def test_grid_weekly_requires_monday_midnight():
    assert is_on_grid(MONDAY_TS, 604800, True)
    assert not is_on_grid(MONDAY_TS + 3600, 604800, True)
    assert not is_on_grid(BASE_TS, 604800, True)  # Thursday
    assert not is_on_grid(BASE_TS + 86400, 604800, True)  # Friday


def test_format_interval():
    assert format_interval(None) == "unbekannt"
    assert format_interval(45) == "45s"
    assert format_interval(900) == "15m"
    assert format_interval(3600) == "1h"
    assert format_interval(86400) == "1d"
    assert format_interval(172800) == "2d"
    assert format_interval(604800) == "1w"
