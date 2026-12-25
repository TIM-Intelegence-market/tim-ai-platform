from src.quality.candle_csv.parser import (
    parse_bytes,
    parse_number_field,
    parse_timestamp,
)
from tests.candle_csv_helpers import BASE_TS, candle, iso, make_csv, valid_rows


def parse(text: str, **kwargs):
    return parse_bytes("test.csv", text.encode("utf-8"), **kwargs)


def test_named_header_and_values():
    text = make_csv(valid_rows(2))
    result = parse(text)
    assert result.file_findings == []
    assert result.header_detected is True
    assert result.header_line == 1
    assert len(result.rows) == 2
    assert result.rows[0].line == 2
    assert result.rows[0].timestamp == BASE_TS
    assert result.rows[0].values["open"] == 100.0
    assert result.rows[0].timestamp_finding is None
    assert result.rows[0].numeric_findings == []


def test_header_aliases_case_whitespace_and_bom():
    text = (
        "\ufeff TS , O , H , L , C , Vol \n"
        f"{iso(BASE_TS)},1,2,0.5,1.5,10\n"
    )
    result = parse(text)
    assert result.file_findings == []
    assert result.header_detected is True
    row = result.rows[0]
    assert row.timestamp == BASE_TS
    assert row.values == {
        "open": 1.0,
        "high": 2.0,
        "low": 0.5,
        "close": 1.5,
        "volume": 10.0,
    }


def test_utf8_sig_file_decodes():
    text = make_csv(valid_rows(1))
    data = text.encode("utf-8-sig")
    result = parse_bytes("bom.csv", data)
    assert result.file_findings == []
    assert len(result.rows) == 1


def test_extra_header_columns_ignored():
    columns = (
        "open_time",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "close_time",
        "ignore",
    )
    rows = [
        {
            "open_time": iso(BASE_TS),
            "open": 1,
            "high": 2,
            "low": 0.5,
            "close": 1.5,
            "volume": 10,
            "close_time": "whatever",
            "ignore": "0",
        }
    ]
    text = make_csv(rows, columns=columns)
    result = parse(text)
    assert result.file_findings == []
    assert result.rows[0].timestamp == BASE_TS
    assert result.rows[0].numeric_findings == []


def test_header_detection_ignores_datetime_alias_in_data():
    text = make_csv(valid_rows(1), header=False)
    result = parse(text)
    assert result.header_detected is False
    assert result.header_line is None
    assert len(result.rows) == 1
    assert result.rows[0].line == 1


def test_headerless_six_columns():
    row = [iso(BASE_TS), "100", "105", "95", "101", "1000"]
    result = parse(make_csv([row], header=False))
    assert result.file_findings == []
    assert result.rows[0].timestamp == BASE_TS
    assert result.rows[0].values["volume"] == 1000.0


def test_headerless_twelve_columns_accepted():
    ts_ms = str(BASE_TS * 1000)
    row = [ts_ms, "100", "105", "95", "101", "1000"] + ["0"] * 6
    result = parse(make_csv([row, row[:6] + ["0"] * 6], header=False))
    assert result.file_findings == []
    assert len(result.rows) == 2
    assert result.rows[0].timestamp == BASE_TS


def test_semicolon_and_tab_delimiters():
    rows = valid_rows(1)
    semicolon = make_csv(rows, delimiter=";")
    assert parse(semicolon, delimiter=";").rows[0].timestamp == BASE_TS
    tabbed = make_csv(rows, delimiter="\t")
    assert parse(tabbed, delimiter="\t").rows[0].values["open"] == 100.0


def test_blank_and_whitespace_lines_are_skipped():
    text = (
        make_csv(valid_rows(1)).splitlines()[0]
        + "\n\n   \n"
        + f"{iso(BASE_TS)},100,105,95,101,1000\n"
        + f"{iso(BASE_TS + 3600)},100,105,95,101,1000\n"
    )
    result = parse(text)
    assert result.file_findings == []
    assert [row.line for row in result.rows] == [4, 5]


def test_malformed_rows_are_reported_and_parsing_continues():
    text = "\n".join(
        [
            "timestamp,open,high,low,close,volume",
            f"{iso(BASE_TS)},100,105,95,101,1000",
            "bad,row,too,few",
            f"{iso(BASE_TS + 3600)},100,105,95,101,1000,extra",
            f"{iso(BASE_TS + 7200)},100,105,95,101,1000",
        ]
    )
    result = parse(text)
    assert len(result.rows) == 4
    malformed = [
        (row.line, row.malformed.code if row.malformed else None)
        for row in result.rows
    ]
    assert malformed == [
        (2, None),
        (3, "malformed_row"),
        (4, "malformed_row"),
        (5, None),
    ]
    assert result.rows[1].timestamp is None


def test_headerless_short_row_is_malformed():
    rows = [
        [iso(BASE_TS), "100", "105", "95", "101", "1000"],
        [iso(BASE_TS + 3600), "100", "105"],
        [iso(BASE_TS + 7200), "100", "105", "95", "101", "1000"],
    ]
    result = parse(make_csv(rows, header=False))
    assert result.rows[1].malformed.code == "malformed_row"
    assert result.rows[1].malformed.line == 2
    assert result.rows[2].timestamp == BASE_TS + 7200


def test_headerless_too_few_columns_is_schema_error():
    text = "a,b,c\n1,2,3\n"
    result = parse(text)
    assert [f.code for f in result.file_findings] == ["schema_error"]
    assert result.file_findings[0].line == 1
    assert result.rows == []


def test_missing_required_header_column_is_schema_error_at_header_line():
    text = "\n\ntimestamp,open,high,low,close\n1,2,3,4,5\n"
    result = parse(text)
    assert [f.code for f in result.file_findings] == ["schema_error"]
    assert result.file_findings[0].line == 3
    assert "volume" in result.file_findings[0].message
    assert result.rows == []


def test_invalid_utf8_is_schema_error():
    result = parse_bytes("bad.csv", b"timestamp,open\n\xff\xfe\x00")
    assert [f.code for f in result.file_findings] == ["schema_error"]
    assert result.file_findings[0].line is None
    assert result.rows == []


def test_empty_variants_are_empty_file():
    for data in (b"", b"\n\n   \n", b"timestamp,open,high,low,close,volume\n"):
        result = parse_bytes("empty.csv", data)
        assert [f.code for f in result.file_findings] == ["empty_file"]
        assert result.file_findings[0].line is None
        assert result.rows == []


def test_epoch_units_are_equivalent():
    expected = BASE_TS
    cases = [
        str(BASE_TS),
        str(BASE_TS * 1000),
        str(BASE_TS * 1_000_000),
        str(BASE_TS * 1_000_000_000),
    ]
    for raw in cases:
        seconds, kind, reason = parse_timestamp(raw)
        assert seconds == expected
        assert kind[0] == "epoch"
        assert reason is None


def test_iso_formats_and_offsets():
    cases = {
        "2026-01-01": BASE_TS,
        "2026-01-01T00:00:00Z": BASE_TS,
        "2026-01-01T00:00:00.000Z": BASE_TS,
        "2026-01-01 00:00:00Z": BASE_TS,
        "2026-01-01T01:00:00+01:00": BASE_TS,
        "2025-12-31T19:00:00-05:00": BASE_TS,
    }
    for raw, expected in cases.items():
        seconds, kind, reason = parse_timestamp(raw)
        assert seconds == expected, raw
        assert kind == ("iso", None)
        assert reason is None


def test_timestamp_boundaries_inclusive():
    assert parse_timestamp("1970-01-01T00:00:00Z")[0] == 0
    assert parse_timestamp("2100-01-01T00:00:00Z")[0] == 4102444800
    assert parse_timestamp("1969-12-31T23:59:59Z")[0] is None
    assert parse_timestamp("2100-01-01T00:00:01Z")[0] is None


def test_rejected_timestamps():
    cases = [
        "not-a-date",
        "",
        "1767225600.0",
        "1.7672256e9",
        "2026-01-01T00:00:00",
        "2026-01-01T00:00:00.500Z",
        "2026-01-01T00:00:00+0100",
        "2026-13-01T00:00:00Z",
        "12345",
    ]
    for raw in cases:
        seconds, kind, reason = parse_timestamp(raw)
        assert seconds is None, raw
        assert reason is not None


def test_mixed_epoch_and_iso_rejected():
    rows = [
        candle(BASE_TS, timestamp=str(BASE_TS)),
        candle(BASE_TS + 3600, timestamp=iso(BASE_TS + 3600)),
    ]
    result = parse(make_csv(rows))
    assert result.rows[0].timestamp == BASE_TS
    assert result.rows[1].timestamp is None
    finding = result.rows[1].timestamp_finding
    assert finding.code == "invalid_timestamp"
    assert finding.line == 3


def test_mixed_epoch_units_rejected():
    rows = [
        candle(BASE_TS, timestamp=str(BASE_TS)),
        candle(BASE_TS + 3600, timestamp=str((BASE_TS + 3600) * 1000)),
    ]
    result = parse(make_csv(rows))
    assert result.rows[0].timestamp == BASE_TS
    assert result.rows[1].timestamp is None
    assert result.rows[1].timestamp_finding.code == "invalid_timestamp"


def test_iso_date_and_datetime_share_kind():
    rows = [
        candle(BASE_TS, timestamp="2026-01-01"),
        candle(BASE_TS + 3600, timestamp="2026-01-01T01:00:00Z"),
    ]
    result = parse(make_csv(rows))
    assert all(row.timestamp is not None for row in result.rows)


def test_invalid_timestamp_row_still_checks_numbers():
    rows = [
        candle(
            BASE_TS,
            timestamp="bad",
            open="",
            close="oops",
        )
    ]
    result = parse(make_csv(rows))
    row = result.rows[0]
    assert row.timestamp is None
    assert row.timestamp_finding.code == "invalid_timestamp"
    numeric = {f.details["field"]: f.code for f in row.numeric_findings}
    assert numeric == {"open": "missing_value", "close": "invalid_number"}


def test_number_parsing_accepts_scientific_and_dot():
    value, issue = parse_number_field(" 1.5e2 ", "open", 2)
    assert value == 150.0
    assert issue is None
    value, issue = parse_number_field(" 0.25 ", "low", 2)
    assert value == 0.25
    assert issue is None


def test_number_parsing_rejects_missing_and_nonfinite():
    value, issue = parse_number_field("  ", "volume", 5)
    assert value is None
    assert issue.code == "missing_value"
    assert issue.details == {"field": "volume"}
    for raw in ("abc", "NaN", "nan", "inf", "-inf", "Infinity", "1,5"):
        value, issue = parse_number_field(raw, "close", 5)
        assert value is None, raw
        assert issue.code == "invalid_number", raw
        assert issue.details == {"field": "close"}
