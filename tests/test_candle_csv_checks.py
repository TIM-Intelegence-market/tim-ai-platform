from datetime import datetime, timezone

from src.quality.candle_csv.intervals import parse_interval
from tests.candle_csv_helpers import (
    BASE_TS,
    analyze_text,
    candle,
    codes,
    findings_by_code,
    iso,
    make_csv,
    valid_rows,
)

H = parse_interval("1h")
MONDAY_TS = BASE_TS + 4 * 86400


def rows_at_hours(hours, base=BASE_TS):
    return [candle(base + h * 3600) for h in hours]


def test_clean_series():
    result = analyze_text(make_csv(valid_rows(5)))
    assert result.findings == []
    assert result.ok is True
    assert result.rows_total == 5
    assert result.rows_valid == 5
    assert result.rows_invalid == 0
    assert result.interval_seconds == 3600
    assert result.interval_source == "inferred"
    assert result.first_timestamp == BASE_TS
    assert result.last_timestamp == BASE_TS + 4 * 3600


def test_gap_of_one():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 2, 4, 5])))
    assert codes(result) == ["gap"]
    gap = result.findings[0]
    assert gap.severity == "warning"
    assert gap.line is None
    assert gap.details == {
        "first_missing": iso(BASE_TS + 3 * 3600),
        "last_missing": iso(BASE_TS + 3 * 3600),
        "missing_bars": 1,
    }


def test_gap_of_more_than_one():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 5, 6])))
    assert codes(result) == ["gap"]
    assert result.findings[0].details == {
        "first_missing": iso(BASE_TS + 2 * 3600),
        "last_missing": iso(BASE_TS + 4 * 3600),
        "missing_bars": 3,
    }


def test_multiple_gaps_sorted_by_start():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 4, 5, 8])))
    gaps = findings_by_code(result, "gap")
    assert len(gaps) == 2
    assert gaps[0].details["first_missing"] == iso(BASE_TS + 2 * 3600)
    assert gaps[0].details["missing_bars"] == 2
    assert gaps[1].details["first_missing"] == iso(BASE_TS + 6 * 3600)
    assert gaps[1].details["missing_bars"] == 2


def test_no_edge_gaps():
    result = analyze_text(make_csv(rows_at_hours([10, 11, 12])))
    assert result.findings == []
    result = analyze_text(make_csv(rows_at_hours([0, 1, 2])))
    assert result.findings == []


def test_duplicate_keeps_first_and_reports_line_and_first_line():
    text = make_csv(
        [
            candle(BASE_TS),
            candle(BASE_TS + 3600),
            candle(BASE_TS + 7200),
            candle(BASE_TS + 7200, close=103.0, high=104.0),
            candle(BASE_TS + 14400),
        ]
    )
    result = analyze_text(text)
    dupes = findings_by_code(result, "duplicate_timestamp")
    assert len(dupes) == 1
    assert dupes[0].line == 5
    assert dupes[0].details == {"first_line": 4}
    assert "out_of_order" not in codes(result)
    gaps = findings_by_code(result, "gap")
    assert len(gaps) == 1
    assert gaps[0].details["missing_bars"] == 1
    assert gaps[0].details["first_missing"] == iso(BASE_TS + 3 * 3600)


def test_duplicate_identical_rows_still_duplicate():
    result = analyze_text(
        make_csv([candle(BASE_TS), candle(BASE_TS)])
    )
    assert codes(result) == ["duplicate_timestamp", "interval_unknown"]


def test_duplicate_row_still_checked_for_ohlc():
    duplicate = candle(BASE_TS + 3600, low=102.0, close=101.0)
    text = make_csv(
        [candle(BASE_TS), candle(BASE_TS + 3600), duplicate]
    )
    result = analyze_text(text)
    assert codes(result) == ["duplicate_timestamp", "invalid_ohlc"]
    assert all(f.line == 4 for f in result.findings)


def test_out_of_order():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 3, 2, 4])))
    assert codes(result) == ["out_of_order"]
    finding = result.findings[0]
    assert finding.line == 5
    assert finding.severity == "error"
    assert result.first_timestamp == BASE_TS
    assert result.last_timestamp == BASE_TS + 4 * 3600


def test_duplicate_and_out_of_order_on_same_row():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 3, 1, 4])))
    row_findings = [f for f in result.findings if f.line == 5]
    assert [f.code for f in row_findings] == [
        "duplicate_timestamp",
        "out_of_order",
    ]


def test_invalid_rows_do_not_advance_order_pointer():
    text = make_csv(
        [
            candle(BASE_TS),
            candle(BASE_TS + 3600, timestamp="bad"),
            candle(BASE_TS + 7200),
        ]
    )
    result = analyze_text(text)
    assert codes(result) == ["invalid_timestamp"]
    assert result.findings[0].line == 3


def test_grid_intraday_off_grid():
    text = make_csv([candle(BASE_TS), candle(BASE_TS + 1800)])
    result = analyze_text(text, interval=H)
    assert codes(result) == ["timestamp_off_grid"]
    assert result.findings[0].line == 3
    assert result.interval_source == "given"


def test_grid_daily_off_grid():
    text = make_csv([candle(BASE_TS), candle(BASE_TS + 3600)])
    result = analyze_text(text, interval=parse_interval("1d"))
    assert codes(result) == ["timestamp_off_grid"]
    assert result.findings[0].line == 3


def test_grid_weekly_accepts_monday_midnight():
    next_monday = MONDAY_TS + 7 * 86400
    text = make_csv([candle(MONDAY_TS), candle(next_monday)])
    result = analyze_text(text, interval=parse_interval("1w"))
    assert result.findings == []
    assert result.interval_seconds == 604800
    assert result.interval_source == "given"


def test_grid_weekly_rejects_non_monday():
    text = make_csv([candle(BASE_TS)])
    result = analyze_text(text, interval=parse_interval("1w"))
    assert codes(result) == ["timestamp_off_grid"]


def test_interval_inference_mode_and_gap():
    text = make_csv(rows_at_hours([0, 1, 2, 4]))
    result = analyze_text(text)
    assert result.interval_seconds == 3600
    assert result.interval_source == "inferred"
    assert codes(result) == ["gap"]


def test_interval_inference_tie_breaks_to_smallest():
    text = make_csv(rows_at_hours([0, 1, 3]))
    result = analyze_text(text)
    assert result.interval_seconds == 3600
    assert codes(result) == ["gap"]


def test_explicit_interval_overrides_inference():
    text = make_csv(rows_at_hours([0, 2, 4, 6]))
    inferred = analyze_text(text)
    assert inferred.interval_seconds == 7200
    assert inferred.findings == []

    given = analyze_text(text, interval=H)
    assert given.interval_seconds == 3600
    assert given.interval_source == "given"
    assert codes(given) == ["gap", "gap", "gap"]
    assert all(f.details["missing_bars"] == 1 for f in given.findings)

    same = analyze_text(text, interval=parse_interval("2h"))
    assert same.interval_seconds == 7200
    assert same.interval_source == "given"
    assert same.findings == []


def test_single_row_interval_unknown():
    result = analyze_text(make_csv(valid_rows(1)))
    assert codes(result) == ["interval_unknown"]
    finding = result.findings[0]
    assert finding.severity == "warning"
    assert finding.line is None
    assert result.interval_seconds is None
    assert result.interval_source == "unknown"
    assert result.rows_total == 1
    assert result.rows_valid == 1
    assert result.rows_invalid == 0


def test_explicit_interval_with_single_row_skips_unknown_warning():
    result = analyze_text(make_csv(valid_rows(1)), interval=H)
    assert result.findings == []
    assert result.interval_seconds == 3600
    assert result.interval_source == "given"


def test_no_valid_timestamps_emits_unknown_warning():
    result = analyze_text(make_csv([candle(BASE_TS, timestamp="bad")]))
    assert codes(result) == ["invalid_timestamp", "interval_unknown"]
    assert result.first_timestamp is None
    assert result.last_timestamp is None
    assert result.rows_invalid == 1


def test_ohlc_violations():
    cases = [
        {"open": 100, "high": 99, "low": 95, "close": 98},  # high < open
        {"open": 100, "high": 101, "low": 95, "close": 102},  # high < close
        {"open": 100, "high": 105, "low": 101, "close": 103},  # low > open
        {"open": 100, "high": 105, "low": 98, "close": 97},  # low > close
        {"open": 100, "high": 99, "low": 101, "close": 100},  # high < low
    ]
    for overrides in cases:
        result = analyze_text(
            make_csv([candle(BASE_TS, volume=10, **overrides)]),
            interval=H,
        )
        assert codes(result) == ["invalid_ohlc"], overrides


def test_multiple_ohlc_violations_produce_one_finding():
    row = candle(BASE_TS, open=100, high=90, low=110, close=100, volume=10)
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == ["invalid_ohlc"]


def test_missing_field_short_circuits_only_needed_checks():
    row = candle(BASE_TS, open="", high=90, low=100, close=100, volume=10)
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == ["missing_value", "invalid_ohlc"]
    assert result.findings[0].details == {"field": "open"}


def test_non_positive_prices():
    row = candle(BASE_TS, open=-1, high=105, low=-2, close=101, volume=10)
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == ["non_positive_price", "non_positive_price"]
    assert [f.details["field"] for f in result.findings] == ["open", "low"]


def test_non_positive_zero_price_also_invalid_ohlc():
    row = candle(BASE_TS, open=100, high=105, low=95, close=0, volume=10)
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == ["non_positive_price", "invalid_ohlc"]
    assert result.findings[0].details == {"field": "close"}


def test_negative_volume_is_error_and_zero_volume_is_allowed():
    negative = analyze_text(
        make_csv([candle(BASE_TS, volume=-1)]), interval=H
    )
    assert codes(negative) == ["negative_volume"]
    zero = analyze_text(make_csv([candle(BASE_TS, volume=0)]), interval=H)
    assert zero.findings == []


def test_numeric_errors_integration_and_field_order():
    row = candle(
        BASE_TS,
        open="abc",
        high="NaN",
        low="inf",
        close="",
        volume="-inf",
    )
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == [
        "invalid_number",
        "invalid_number",
        "invalid_number",
        "missing_value",
        "invalid_number",
    ]
    assert [f.details["field"] for f in result.findings] == [
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]
    assert all("abc" not in f.message for f in result.findings)


def test_row_with_price_and_volume_findings():
    row = candle(BASE_TS, open=-5, high=10, low=-10, close=5, volume=-1)
    result = analyze_text(make_csv([row]), interval=H)
    assert codes(result) == [
        "non_positive_price",
        "non_positive_price",
        "negative_volume",
    ]


def test_empty_and_schema_files_do_not_emit_interval_unknown():
    empty = analyze_text(make_csv([], header=True))
    assert codes(empty) == ["empty_file"]
    assert empty.interval_seconds is None
    assert empty.interval_source == "unknown"
    assert empty.rows_total == 0

    schema = analyze_text("timestamp,open\n1,2\n")
    assert codes(schema) == ["schema_error"]
    assert schema.interval_seconds is None


def test_explicit_interval_on_empty_file_is_reported():
    result = analyze_text(make_csv([], header=True), interval=H)
    assert codes(result) == ["empty_file"]
    assert result.interval_seconds == 3600
    assert result.interval_source == "given"


def test_row_counts_and_finding_lines():
    text = "\n".join(
        [
            "timestamp,open,high,low,close,volume",
            f"{iso(BASE_TS)},100,105,95,101,1000",
            f"{iso(BASE_TS + 3600)},100,105,95,101,1000",
            f"{iso(BASE_TS + 3600)},100,105,95,102,1000",
            "too,few,fields",
        ]
    )
    result = analyze_text(text)
    assert result.rows_total == 4
    assert result.rows_valid == 2
    assert result.rows_invalid == 2
    assert [(f.code, f.line) for f in result.findings] == [
        ("duplicate_timestamp", 4),
        ("malformed_row", 5),
    ]


def test_finding_order_row_gap_unknown():
    text = make_csv(
        [
            candle(BASE_TS),
            candle(BASE_TS + 3600, volume=-5),
        ]
    )
    result = analyze_text(text)
    assert [f.code for f in result.findings] == ["negative_volume"]
    assert result.findings[0].line == 3


def test_off_grid_stamp_does_not_hide_the_missing_candle():
    rows = [candle(BASE_TS), candle(BASE_TS + 3600), candle(BASE_TS + 7200 + 600), candle(BASE_TS + 10800), candle(BASE_TS + 14400)]
    result = analyze_text(make_csv(rows), interval=H)
    assert codes(result) == ["timestamp_off_grid", "gap"]
    assert result.findings[-1].details == {"first_missing": iso(BASE_TS + 7200), "last_missing": iso(BASE_TS + 7200), "missing_bars": 1}


def test_shifted_daily_candles_still_show_their_gap():
    days = [candle(BASE_TS + 16 * 3600 + day * 86400) for day in (0, 1, 3)]
    gaps = findings_by_code(analyze_text(make_csv(days), interval=parse_interval("1d")), "gap")
    assert [gap.details["missing_bars"] for gap in gaps] == [1]


def test_monthly_candles_are_named_as_not_checked():
    months = [candle(int(datetime(2026, month, 1, tzinfo=timezone.utc).timestamp())) for month in range(1, 8)]
    result = analyze_text(make_csv(months))
    assert codes(result) == ["interval_unknown"] and "Monatskerzen" in result.findings[0].message


def test_german_time_column():
    assert analyze_text(make_csv(valid_rows(3)).replace("timestamp", "Zeit", 1)).ok
