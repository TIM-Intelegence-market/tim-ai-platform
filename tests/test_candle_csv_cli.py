import json
import subprocess
import sys
from pathlib import Path

from tests.candle_csv_helpers import BASE_TS, candle, make_csv, valid_rows

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "tests" / "fixtures" / "candle_csv"


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "src.quality.candle_csv", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_exit_zero_for_valid_file(tmp_path):
    path = write(tmp_path, "valid.csv", make_csv(valid_rows(4)))
    proc = run_cli(str(path))
    assert proc.returncode == 0
    assert "Ergebnis: OK" in proc.stdout
    assert proc.stderr == ""


def test_exit_one_for_gap_only_warning(tmp_path):
    rows = [candle(BASE_TS + h * 3600) for h in (0, 1, 2, 4, 5)]
    path = write(tmp_path, "gap.csv", make_csv(rows))
    proc = run_cli(str(path))
    assert proc.returncode == 1
    assert "WARNUNGEN (1)" in proc.stdout
    assert "[gap]" in proc.stdout
    assert "Ergebnis: WARNUNGEN" in proc.stdout


def test_exit_one_for_error(tmp_path):
    rows = [candle(BASE_TS), candle(BASE_TS)]
    path = write(tmp_path, "dupes.csv", make_csv(rows))
    proc = run_cli(str(path))
    assert proc.returncode == 1
    assert "duplicate_timestamp" in proc.stdout
    assert "Ergebnis: FEHLER" in proc.stdout


def test_exit_two_for_missing_file(tmp_path):
    missing = tmp_path / "does-not-exist.csv"
    proc = run_cli(str(missing))
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "kann nicht gelesen werden" in proc.stderr


def test_exit_two_for_directory_path(tmp_path):
    proc = run_cli(str(tmp_path))
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "kann nicht gelesen werden" in proc.stderr


def test_exit_two_for_bad_option(tmp_path):
    path = write(tmp_path, "valid.csv", make_csv(valid_rows(2)))
    proc = run_cli("--unknown-option", str(path))
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr != ""


def test_exit_two_for_bad_interval(tmp_path):
    path = write(tmp_path, "valid.csv", make_csv(valid_rows(2)))
    for bad in ("1M", "1y", "2w", "0h"):
        proc = run_cli("--interval", bad, str(path))
        assert proc.returncode == 2, bad
        assert proc.stdout == ""
        assert proc.stderr != ""


def test_exit_two_for_bad_delimiter(tmp_path):
    path = write(tmp_path, "valid.csv", make_csv(valid_rows(2)))
    proc = run_cli("--delimiter", "xx", str(path))
    assert proc.returncode == 2
    assert proc.stderr != ""


def test_exit_two_for_bad_max_examples(tmp_path):
    path = write(tmp_path, "valid.csv", make_csv(valid_rows(2)))
    for bad in ("-1", "abc", "1.5"):
        proc = run_cli("--max-examples", bad, str(path))
        assert proc.returncode == 2, bad
        assert proc.stderr != ""


def test_exit_two_for_missing_file_argument():
    proc = run_cli()
    assert proc.returncode == 2
    assert proc.stderr != ""


def test_version_and_help():
    version = run_cli("--version")
    assert version.returncode == 0
    assert "0.1.0" in version.stdout
    help_proc = run_cli("--help")
    assert help_proc.returncode == 0
    assert "usage:" in help_proc.stdout.lower()
    short_help = run_cli("-h")
    assert short_help.returncode == 0


def test_multiple_files_argument_order_and_exit_code(tmp_path):
    good = write(tmp_path, "good.csv", make_csv(valid_rows(3)))
    gap_rows = [candle(BASE_TS + h * 3600) for h in (0, 1, 4)]
    gap = write(tmp_path, "gap.csv", make_csv(gap_rows))
    proc = run_cli(str(good), str(gap))
    assert proc.returncode == 1
    assert proc.stdout.index(f"Datei: {good}") < proc.stdout.index(
        f"Datei: {gap}"
    )
    assert "Ergebnis: OK" in proc.stdout
    assert "Ergebnis: WARNUNGEN" in proc.stdout


def test_multiple_files_io_error_still_reports_readable_and_exits_two(
    tmp_path,
):
    good = write(tmp_path, "good.csv", make_csv(valid_rows(3)))
    gap_rows = [candle(BASE_TS + h * 3600) for h in (0, 1, 4)]
    gap = write(tmp_path, "gap.csv", make_csv(gap_rows))
    missing = tmp_path / "missing.csv"
    proc = run_cli(str(missing), str(gap), str(good))
    assert proc.returncode == 2
    assert f"Datei: {gap}" in proc.stdout
    assert f"Datei: {good}" in proc.stdout
    assert "Ergebnis: WARNUNGEN" in proc.stdout
    assert "Ergebnis: OK" in proc.stdout
    assert "missing.csv" in proc.stderr


def test_json_format_valid_and_gap(tmp_path):
    paths = [
        write(tmp_path, "valid.csv", make_csv(valid_rows(3))),
        write(
            tmp_path,
            "gap.csv",
            make_csv([candle(BASE_TS + h * 3600) for h in (0, 1, 2, 4, 5)]),
        ),
    ]
    proc = run_cli("--format", "json", str(paths[0]), str(paths[1]))
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert [entry["path"] for entry in payload["files"]] == [
        str(paths[0]),
        str(paths[1]),
    ]
    assert payload["files"][0]["ok"] is True
    assert payload["files"][1]["ok"] is False
    gap = payload["files"][1]["findings"][0]
    assert gap["code"] == "gap"
    assert gap["details"]["missing_bars"] == 1


def test_json_output_is_deterministic(tmp_path):
    path = write(tmp_path, "gap.csv", make_csv(valid_rows(3)))
    first = run_cli("--format", "json", str(path))
    second = run_cli("--format", "json", str(path))
    assert first.returncode == second.returncode
    assert first.stdout == second.stdout


def test_interval_option_override(tmp_path):
    rows = [
        candle(BASE_TS),
        candle(BASE_TS + 2 * 3600),
        candle(BASE_TS + 4 * 3600),
    ]
    path = write(tmp_path, "two_hour.csv", make_csv(rows))
    inferred = run_cli(str(path))
    assert inferred.returncode == 0
    assert "Intervall: 2h (erkannt)" in inferred.stdout

    given = run_cli("--interval", "2h", str(path))
    assert given.returncode == 0
    assert "Intervall: 2h (angegeben)" in given.stdout

    daily = run_cli("--interval", "1d", str(path))
    assert daily.returncode == 1
    assert "timestamp_off_grid" in daily.stdout


def test_delimiter_option(tmp_path):
    rows = valid_rows(3)
    path = write(tmp_path, "semi.csv", make_csv(rows, delimiter=";"))
    default = run_cli(str(path))
    assert default.returncode == 1
    assert "schema_error" in default.stdout

    semi = run_cli("--delimiter", ";", str(path))
    assert semi.returncode == 0
    assert "Ergebnis: OK" in semi.stdout


def test_tab_delimiter_option(tmp_path):
    path = write(
        tmp_path, "tab.csv", make_csv(valid_rows(3), delimiter="\t")
    )
    proc = run_cli("--delimiter", "tab", str(path))
    assert proc.returncode == 0
    assert "Ergebnis: OK" in proc.stdout
    backslash = run_cli("--delimiter", "\\t", str(path))
    assert backslash.returncode == 0


def test_max_examples_option(tmp_path):
    rows = [
        candle(BASE_TS + i * 3600, volume="bad") for i in range(3)
    ]
    path = write(tmp_path, "bad.csv", make_csv(rows))
    default = run_cli(str(path))
    assert default.returncode == 1
    assert default.stdout.count("[invalid_number]") == 3

    limited = run_cli("--max-examples", "1", str(path))
    assert limited.returncode == 1
    assert limited.stdout.count("[invalid_number]") == 1
    assert "... und 2 weitere" in limited.stdout


def test_json_example_command():
    proc = run_cli("--format", "json", str(EXAMPLES / "gaps_1h.csv"))
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    entry = payload["files"][0]
    assert entry["ok"] is False
    assert entry["findings"][0]["code"] == "gap"
    assert entry["findings"][0]["details"]["missing_bars"] == 3


def test_examples_smoke_matrix():
    expected = {
        "valid_1h.csv": (0, {"OK"}, set()),
        "gaps_1h.csv": (1, {"WARNUNGEN"}, {"gap"}),
        "duplicates_1h.csv": (1, {"FEHLER"}, {"duplicate_timestamp"}),
        "bad_timestamps_1h.csv": (
            1,
            {"FEHLER"},
            {"invalid_timestamp", "timestamp_off_grid"},
        ),
        "out_of_order_1h.csv": (1, {"FEHLER"}, {"out_of_order"}),
        "bad_ohlc_1h.csv": (
            1,
            {"FEHLER"},
            {
                "invalid_ohlc",
                "non_positive_price",
                "negative_volume",
                "invalid_number",
                "missing_value",
            },
        ),
        "binance_headerless_1h.csv": (0, {"OK"}, set()),
        "iso_offsets_1h.csv": (0, {"OK"}, set()),
        "empty.csv": (1, {"FEHLER"}, {"empty_file"}),
    }
    for name, (exit_code, results, codes) in expected.items():
        proc = run_cli("--format", "json", str(EXAMPLES / name))
        assert proc.returncode == exit_code, name
        entry = json.loads(proc.stdout)["files"][0]
        text_proc = run_cli(str(EXAMPLES / name))
        assert text_proc.returncode == exit_code, name
        for result_word in results:
            assert f"Ergebnis: {result_word}" in text_proc.stdout, name
        found_codes = {finding["code"] for finding in entry["findings"]}
        assert codes <= found_codes, (name, found_codes)
        if name == "gaps_1h.csv":
            assert entry["findings"][0]["details"]["missing_bars"] == 3


def test_all_examples_glob_reports_every_file():
    paths = sorted(EXAMPLES.glob("*.csv"))
    proc = run_cli(*[str(path) for path in paths])
    assert proc.returncode == 1
    for path in paths:
        assert f"Datei: {path}" in proc.stdout


def test_missing_example_with_valid_exit_two():
    proc = run_cli(
        str(EXAMPLES / "does-not-exist.csv"), str(EXAMPLES / "valid_1h.csv")
    )
    assert proc.returncode == 2
    assert "Ergebnis: OK" in proc.stdout
    assert "does-not-exist.csv" in proc.stderr
