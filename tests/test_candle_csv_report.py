import json

from src.quality.candle_csv.intervals import parse_interval
from src.quality.candle_csv.report import render_json, render_text
from tests.candle_csv_helpers import (
    BASE_TS,
    analyze_text,
    candle,
    iso,
    make_csv,
    valid_rows,
)

H = parse_interval("1h")


def rows_at_hours(hours):
    return [candle(BASE_TS + h * 3600) for h in hours]


def test_text_report_clean_exact_layout():
    result = analyze_text(make_csv(valid_rows(3)))
    output = render_text([result], max_examples=10)
    assert output == "\n".join(
        [
            "Datei: test.csv",
            "Zeilen: 3 gelesen, 3 gültig, 0 ungültig",
            "Intervall: 1h (erkannt)",
            "Zeitraum: 2026-01-01T00:00:00Z bis 2026-01-01T02:00:00Z (UTC)",
            "Befunde: 0 Fehler, 0 Warnungen",
            "Ergebnis: OK",
        ]
    )


def test_text_report_unknown_interval_for_single_row():
    result = analyze_text(make_csv(valid_rows(1)))
    output = render_text([result])
    assert "Intervall: unbekannt" in output
    assert "WARNUNGEN (1)" in output
    assert "[interval_unknown]" in output
    assert "Zeile" not in output.split("WARNUNGEN (1)")[1]
    assert output.endswith("Ergebnis: WARNUNGEN")


def test_text_report_given_interval_label():
    result = analyze_text(make_csv(valid_rows(1)), interval=H)
    output = render_text([result])
    assert "Intervall: 1h (angegeben)" in output


def test_text_report_no_valid_rows_period_line():
    result = analyze_text(make_csv([candle(BASE_TS, timestamp="bad")]))
    output = render_text([result])
    assert "Zeitraum: keine gültigen Zeilen" in output


def test_text_report_file_level_finding_uses_line_zero():
    result = analyze_text(make_csv([], header=True))
    output = render_text([result])
    assert "  [empty_file] Zeile 0: " in output
    assert "Ergebnis: FEHLER" in output


def test_text_report_warning_only_gap():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 2, 4, 5])))
    output = render_text([result])
    lines = output.splitlines()
    assert "Befunde: 0 Fehler, 1 Warnungen" in lines
    assert "FEHLER" not in output
    warning_index = lines.index("WARNUNGEN (1)")
    assert lines[warning_index + 1] == (
        f"  [gap] Lücke: 1 fehlende Kerze(n) von "
        f"{iso(BASE_TS + 3 * 3600)} bis {iso(BASE_TS + 3 * 3600)}"
    )
    assert lines[-1] == "Ergebnis: WARNUNGEN"


def test_text_report_errors_before_warnings():
    rows = [
        candle(BASE_TS),
        candle(BASE_TS + 3600),
        candle(BASE_TS + 7200, volume=-1),
        candle(BASE_TS + 14400),
    ]
    result = analyze_text(make_csv(rows))
    output = render_text([result])
    assert output.index("FEHLER (1)") < output.index("WARNUNGEN (1)")
    assert "  [negative_volume] Zeile 4: " in output
    assert "  [gap]" in output
    assert output.endswith("Ergebnis: FEHLER")


def test_text_report_truncates_errors_with_max_examples():
    rows = [
        candle(BASE_TS, volume="bad"),
        candle(BASE_TS + 3600, volume="bad"),
        candle(BASE_TS + 7200, volume="bad"),
    ]
    result = analyze_text(make_csv(rows))
    output = render_text([result], max_examples=2)
    assert "Befunde: 3 Fehler, 0 Warnungen" in output
    assert "FEHLER (3)" in output
    assert output.count("[invalid_number]") == 2
    assert "  ... und 1 weitere" in output


def test_text_report_truncates_warnings_with_max_examples():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 4, 5, 8])))
    output = render_text([result], max_examples=1)
    assert "Befunde: 0 Fehler, 2 Warnungen" in output
    assert "WARNUNGEN (2)" in output
    assert output.count("[gap]") == 1
    assert "  ... und 1 weitere" in output


def test_text_report_max_examples_zero():
    rows = [
        candle(BASE_TS, volume="bad"),
        candle(BASE_TS + 3600, volume="bad"),
    ]
    result = analyze_text(make_csv(rows))
    output = render_text([result], max_examples=0)
    assert "FEHLER (2)" in output
    assert "[invalid_number]" not in output
    assert "  ... und 2 weitere" in output


def test_text_report_multiple_files_blank_line_separated():
    first = analyze_text(make_csv(valid_rows(2)), path="a.csv")
    second = analyze_text(make_csv(valid_rows(1)), path="b.csv")
    output = render_text([first, second])
    blocks = output.split("\n\n")
    assert len(blocks) == 2
    assert blocks[0].startswith("Datei: a.csv\n")
    assert blocks[1].startswith("Datei: b.csv\n")


def test_json_schema_clean_file():
    result = analyze_text(make_csv(valid_rows(3)))
    payload = json.loads(render_json([result]))
    assert list(payload.keys()) == ["files"]
    assert len(payload["files"]) == 1
    entry = payload["files"][0]
    assert list(entry.keys()) == [
        "path",
        "interval_seconds",
        "interval_source",
        "rows_total",
        "rows_valid",
        "rows_invalid",
        "first_timestamp",
        "last_timestamp",
        "counts",
        "findings",
        "ok",
    ]
    assert entry["path"] == "test.csv"
    assert entry["interval_seconds"] == 3600
    assert entry["interval_source"] == "inferred"
    assert entry["rows_total"] == 3
    assert entry["rows_valid"] == 3
    assert entry["rows_invalid"] == 0
    assert entry["first_timestamp"] == "2026-01-01T00:00:00Z"
    assert entry["last_timestamp"] == "2026-01-01T02:00:00Z"
    assert entry["counts"] == {
        "error": 0,
        "warning": 0,
        "by_code": {},
    }
    assert entry["findings"] == []
    assert entry["ok"] is True


def test_json_gap_finding_and_details():
    result = analyze_text(make_csv(rows_at_hours([0, 1, 2, 4, 5])))
    payload = json.loads(render_json([result]))
    entry = payload["files"][0]
    assert entry["ok"] is False
    assert entry["counts"] == {
        "error": 0,
        "warning": 1,
        "by_code": {"gap": 1},
    }
    finding = entry["findings"][0]
    assert finding["code"] == "gap"
    assert finding["severity"] == "warning"
    assert finding["line"] is None
    assert finding["details"] == {
        "first_missing": iso(BASE_TS + 3 * 3600),
        "last_missing": iso(BASE_TS + 3 * 3600),
        "missing_bars": 1,
    }


def test_json_duplicate_and_numeric_details():
    rows = [
        candle(BASE_TS),
        candle(BASE_TS, open="abc"),
    ]
    result = analyze_text(make_csv(rows))
    payload = json.loads(render_json([result]))
    findings = payload["files"][0]["findings"]
    assert findings[0]["code"] == "duplicate_timestamp"
    assert findings[0]["details"] == {"first_line": 2}
    assert findings[1]["details"] == {"field": "open"}
    by_code = payload["files"][0]["counts"]["by_code"]
    assert list(by_code) == sorted(by_code)


def test_json_empty_file_null_fields():
    result = analyze_text(make_csv([], header=True))
    payload = json.loads(render_json([result]))
    entry = payload["files"][0]
    assert entry["interval_seconds"] is None
    assert entry["interval_source"] == "unknown"
    assert entry["first_timestamp"] is None
    assert entry["last_timestamp"] is None
    assert entry["findings"][0]["code"] == "empty_file"
    assert entry["findings"][0]["line"] is None
    assert "details" not in entry["findings"][0]


def test_json_is_complete_not_truncated():
    rows = [
        candle(BASE_TS, volume="bad"),
        candle(BASE_TS + 3600, volume="bad"),
        candle(BASE_TS + 7200, volume="bad"),
    ]
    result = analyze_text(make_csv(rows))
    payload = json.loads(render_json([result]))
    assert len(payload["files"][0]["findings"]) == 3


def test_rendering_is_deterministic():
    result_a = analyze_text(make_csv(rows_at_hours([0, 1, 4, 5, 8])))
    result_b = analyze_text(make_csv(rows_at_hours([0, 1, 4, 5, 8])))
    assert render_text([result_a]) == render_text([result_b])
    assert render_json([result_a]) == render_json([result_b])
