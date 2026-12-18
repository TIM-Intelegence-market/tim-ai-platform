"""One reproducible negative test per finding of the independent acceptance of 9cd8c27 (CODEX-ABNAHME-9cd8c27.md).

Each test FAILS on commit 9cd8c27 (the original error is shown) and PASSES on the corrected commit.
Evidence matrix: docs/ops_mcp/acceptance/EVIDENZMATRIX.md
"""
import gzip
import hashlib
import json
import os
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.ops_mcp import marketdata as md
from src.ops_mcp.datafiles import DataArea
from src.ops_mcp.filearea import FileArea
from src.ops_mcp.mcp_server import OpsMcpServer
from src.ops_mcp.readers import ResearchReader, SourceError, TaskReader
from test_marketdata import FakeConn, reader, trade

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setenv("TIM_DURABLE_TEST_DATABASE_URL", "postgresql://tim_ops_ro@127.0.0.1:5433/tim_test")


# ---- 555-03 database rights over every schema -------------------------------------------------------------------
@pytest.mark.parametrize("name", ["SQL_WRITABLE", "SQL_SEQUENCES", "SQL_ROLE"])
def test_555_03_rights_are_not_pinned_to_schema_public(name):
    sql = getattr(md, name)
    assert "= 'public'" not in sql and ", 'public'," not in sql
    assert "NOT IN ('pg_catalog', 'information_schema')" in sql                  # every non-system schema is covered


def test_555_03_column_level_and_view_rights_are_asked():
    assert "has_any_column_privilege" in md.SQL_WRITABLE
    assert "'v'" in md.SQL_WRITABLE and "'m'" in md.SQL_WRITABLE and "'f'" in md.SQL_WRITABLE
    assert "(n.nspname || '.' || c.relname)" in md.SQL_WRITABLE          # offending object is named with its schema


def test_555_03_sql_file_verification_covers_all_schemas():
    sql = (ROOT / "ops/postgres/tim_ops_ro.sql").read_text()
    verification = sql[sql.index("-- Verification"):]
    assert "n.nspname = 'public'" not in verification
    assert "has_any_column_privilege" in verification


def test_555_03_writable_object_in_other_schema_is_refused_with_its_schema_name():
    r, _ = reader(FakeConn(writable=["billing.invoices"]))
    with pytest.raises(SourceError, match="billing.invoices"):
        r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:05:00Z", None)


# ---- 555-04 file system: no check-then-open race, real read limits ----------------------------------------------
def test_555_04_swap_after_the_check_cannot_redirect_the_read(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    (root / "ok.txt").write_text("harmless\n")
    outside = tmp_path / "outside.txt"
    outside.write_text("TOP-SECRET-OUTSIDE-ROOT\n")
    area = FileArea({"code": root})
    original = area._resolve

    def swapped(*args, **kwargs):
        result = original(*args, **kwargs)
        (root / "ok.txt").unlink()
        os.symlink(outside, root / "ok.txt")          # attacker swaps the checked file for a link after the check
        return result

    area._resolve = swapped
    try:
        out = area.read("code", "ok.txt")
    except SourceError:
        return
    assert "TOP-SECRET" not in json.dumps(out)


def test_555_04_swap_of_a_directory_after_the_check_cannot_redirect_the_read(tmp_path):
    root = tmp_path / "code"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "a.txt").write_text("inside\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.txt").write_text("TOP-SECRET-OUTSIDE-ROOT\n")
    area = FileArea({"code": root})
    original = area._resolve

    def swapped(*args, **kwargs):
        result = original(*args, **kwargs)
        (root / "sub" / "a.txt").unlink()
        (root / "sub").rmdir()
        os.symlink(elsewhere, root / "sub")
        return result

    area._resolve = swapped
    try:
        out = area.read("code", "sub/a.txt")
    except SourceError:
        return
    assert "TOP-SECRET" not in json.dumps(out)


def test_555_04_read_stops_at_its_limit_and_does_not_scan_the_rest(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    # a NUL byte far behind the requested lines: the old code kept iterating the whole file and refused it
    (root / "big.txt").write_bytes(b"line\n" * 300_000 + b"\x00bad\n")
    out = FileArea({"code": root}).read("code", "big.txt", offset=1, limit=2)
    assert out["returned_lines"] == 2 and out["truncated"] is True
    assert out["scanned_bytes"] < 4096


def test_555_04_search_reads_through_descriptors_and_respects_the_limit(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    for i in range(5):
        (root / f"f{i}.txt").write_text("needle here\n" * 10)
    out = FileArea({"code": root}).search("code", "needle", limit=3)
    assert len(out["hits"]) == 3 and out["truncated"] is True


# ---- 555-04/06 only curated, explicitly approved read areas -----------------------------------------------------
def test_555_06_only_approved_files_are_visible(tmp_path):
    root = tmp_path / "reports"
    (root / "review-venv").mkdir(parents=True)
    (root / "review-venv" / "tool.py").write_text("print('x')\n")
    (root / "notes.txt").write_text("db_password = hunter2hunter2hunter2\n")
    (root / "report.md").write_text("# report\n")
    area = FileArea({"ccb_reports": root}, {"ccb_reports": ["*.md"]})
    names = [e["name"] for e in area.list_dir("ccb_reports")["entries"]]
    assert "report.md" in names and "notes.txt" not in names
    with pytest.raises(SourceError, match="approved"):
        area.read("ccb_reports", "notes.txt")
    with pytest.raises(SourceError, match="approved"):
        area.read("ccb_reports", "review-venv/tool.py")
    assert area.search("ccb_reports", "hunter2")["hits"] == []


def test_555_06_manifest_without_curated_patterns_releases_nothing(tmp_path):
    from src.ops_mcp.approvals import load_approved
    manifest = tmp_path / "approved.json"
    entry = {"kind": "read", "name": "ccb_reports", "path": str(tmp_path), "approved_by": "Uzi"}
    for allow in (None, [], ["*"], ["**/*"], ["../x.md"]):
        manifest.write_text(json.dumps({"version": 1, "roots": [{**entry, **({"allow": allow} if allow is not None else {})}]}))
        with pytest.raises(SourceError):
            load_approved(manifest)
    with pytest.raises(SourceError, match="nothing is released"):
        load_approved(tmp_path / "missing.json")
    manifest.write_text(json.dumps({"version": 1, "roots": [{**entry, "allow": ["*.md"]}]}))
    assert load_approved(manifest)["read"].allow == {"ccb_reports": ["*.md"]}


def test_555_06_chatgpt_profile_reads_only_the_manifest(tmp_path, monkeypatch):
    import src.ops_mcp.mcp_server as ms
    seen = {}
    monkeypatch.setattr(ms.OpsMcpServer, "serve", lambda self, *a, **k: seen.update(files=self.files, data=self.data))
    free = tmp_path / "free"
    free.mkdir()
    (free / "a.md").write_text("x")
    manifest = tmp_path / "approved.json"
    manifest.write_text(json.dumps({"version": 1, "roots": [
        {"kind": "read", "name": "docs", "path": str(free), "allow": ["*.md"], "approved_by": "Uzi"}]}))
    monkeypatch.setenv("TIM_OPS_PROFILE", "chatgpt_readonly")
    monkeypatch.setenv("TIM_OPS_APPROVED_ROOTS", str(manifest))
    monkeypatch.setenv("TIM_OPS_READ_ROOTS", f"other={tmp_path}")          # must be ignored in this profile
    ms.main()
    assert set(seen["files"].roots) == {"docs"} and seen["files"].allow == {"docs": ["*.md"]}
    monkeypatch.setenv("TIM_OPS_APPROVED_ROOTS", str(tmp_path / "missing.json"))
    with pytest.raises(SourceError):
        ms.main()


# ---- 555-05 holdout: default deny, timestamps inside the file ---------------------------------------------------
def _data(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    return d, DataArea({"flow": d})


def test_555_05_dated_name_does_not_excuse_holdout_rows(tmp_path):
    d, area = _data(tmp_path)
    rows = [json.dumps({"recv_ms": 1735689600000 + i * 1000, "v": i}) for i in range(5)]      # 2025-01-01 00:00:00 UTC
    (d / "flow-2026-12-01.jsonl").write_text("\n".join(rows) + "\n")
    with pytest.raises(SourceError, match="holdout"):
        area.read_data("flow", "flow-2026-12-01.jsonl")


def test_555_05_file_area_also_checks_data_rows(tmp_path):
    root = tmp_path / "res"
    root.mkdir()
    (root / "series.csv").write_text("time,price\n2025-03-01T10:00:00Z,100\n2025-03-01T10:01:00Z,101\n")
    with pytest.raises(SourceError, match="refused"):
        FileArea({"res": root}).read("res", "series.csv")


def test_555_05_unknown_time_status_is_refused_by_default(tmp_path):
    d, area = _data(tmp_path)
    (d / "mystery.jsonl").write_text(json.dumps({"price": 1}) + "\n" + json.dumps({"price": 2}) + "\n")
    with pytest.raises(SourceError, match="refused by default"):
        area.read_data("flow", "mystery.jsonl")


def test_555_05_undated_file_with_holdout_head_and_2026_slice_is_refused(tmp_path):
    d, area = _data(tmp_path)
    old = [json.dumps({"ts": "2025-06-01T00:00:00Z", "i": i}) for i in range(60)]
    new = [json.dumps({"ts": "2026-02-01T00:00:00Z", "i": i}) for i in range(60)]
    (d / "mixed.jsonl").write_text("\n".join(old + new) + "\n")
    with pytest.raises(SourceError):
        area.read_data("flow", "mixed.jsonl", offset=70, limit=5)


def test_555_05_json_document_with_2025_as_of_is_refused(tmp_path):
    d, area = _data(tmp_path)
    (d / "state-2026-12-01.json").write_text(json.dumps({"as_of": "2025-04-01T00:00:00Z", "levels": [1, 2]}))
    with pytest.raises(SourceError, match="holdout"):
        area.read_data("flow", "state-2026-12-01.json")


def test_555_05_undated_file_with_only_2026_times_is_served(tmp_path):
    d, area = _data(tmp_path)
    rows = [json.dumps({"ts": f"2026-03-01T00:{i:02d}:00Z", "i": i}) for i in range(10)]
    (d / "ok.jsonl").write_text("\n".join(rows) + "\n")
    assert area.read_data("flow", "ok.jsonl")["returned_lines"] == 10


# ---- 555-07 tool_health is not part of the ChatGPT profile ------------------------------------------------------
def _server(profile):
    def boom():
        raise AssertionError("tool_health probe must never run in the ChatGPT profile")
    s = OpsMcpServer(TaskReader(None), ResearchReader(ROOT), health=boom, **({"profile": profile} if profile else {}))
    s.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    return s


def test_555_07_chatgpt_profile_has_no_tool_health_and_never_probes():
    s = _server("chatgpt_readonly")
    names = [t["name"] for t in s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert "tool_health" not in names and len(names) == 28 and "data_catalog" in names
    reply = s.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "tool_health", "arguments": {}}})
    assert "error" in reply and "unknown tool" in reply["error"]["message"]


def test_555_07_default_profile_unchanged():
    s = _server(None)
    names = [t["name"] for t in s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert len(names) == 29 and "tool_health" in names


# ---- 555-08 CVD window boundary ---------------------------------------------------------------------------------
def test_555_08_gap_ending_exactly_on_a_window_start_belongs_to_that_window():
    rows = [trade(1, 180, 100.0, 1.0, False), trade(2, 240, 100.0, 1.0, False),
            trade(9, 300, 100.0, 1.0, False), trade(10, 360, 100.0, 1.0, False)]     # ids 3..8 missing; 12:05:00 first after gap
    r, _ = reader(FakeConn(trades=rows))
    out = r.orderflow("BTCUSDT", "5m", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z")
    assert [row[1 - 1] for row in out["rows"]] == ["2026-12-17T12:00:00Z", "2026-12-17T12:05:00Z"]
    assert [row[8] for row in out["rows"]] == [0, 1]                  # old code: [1, 1] (restart one window too early)
    assert [row[7] for row in out["rows"]] == ["2", "2"]


def test_555_08_gap_inside_a_window_and_at_its_end_edge():
    rows = [trade(1, 10, 100.0, 1.0, False), trade(5, 299, 100.0, 1.0, False),          # gap inside window 1 (ids 2..4)
            trade(6, 301, 100.0, 1.0, False)]
    r, _ = reader(FakeConn(trades=rows))
    out = r.orderflow("BTCUSDT", "5m", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z")
    assert [row[8] for row in out["rows"]] == [1, 1]
    last = [trade(1, 10, 100.0, 1.0, False), trade(2, 20, 100.0, 1.0, False), trade(7, 600, 100.0, 1.0, False)]
    r, _ = reader(FakeConn(trades=last))
    out = r.orderflow("BTCUSDT", "5m", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z")
    assert out["status"] == "PARTIAL"            # a gap ending exactly at the (exclusive) window end is never lost silently


# ---- 555-09 unknown coverage / invalid timestamps are never PASS -------------------------------------------------
def _touch(path, when):
    os.utime(path, (when.timestamp(), when.timestamp()))


def test_555_09_unknown_coverage_is_partial_not_pass(tmp_path):
    d = tmp_path / "gamma"
    d.mkdir()
    (d / "gamma_levels.jsonl").write_text("{}\n")
    _touch(d / "gamma_levels.jsonl", NOW - timedelta(minutes=1))
    item = DataArea({"gamma": d}).catalog(NOW)["datasets"][0]
    assert item["status"] == "PARTIAL" and item["coverage"] == "unknown"


def test_555_09_future_modification_time_is_a_failure(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    (d / "a-2026-12-18.jsonl").write_text("{}\n")
    _touch(d / "a-2026-12-18.jsonl", NOW + timedelta(days=30))
    item = DataArea({"flow": d}).catalog(NOW)["datasets"][0]
    assert item["status"] == "FAIL" and any("future" in p for p in item["problems"])


def test_555_09_invalid_date_in_a_file_name_is_a_failure(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    for day in ("2026-12-17", "2026-12-18", "2026-13-45"):
        (d / f"a-{day}.jsonl").write_text("{}\n")
        _touch(d / f"a-{day}.jsonl", NOW - timedelta(minutes=1))
    item = DataArea({"flow": d}).catalog(NOW)["datasets"][0]
    assert item["status"] == "FAIL" and item["invalid_name_samples"] == ["a-2026-13-45.jsonl"]


def test_555_09_invalid_timestamps_in_rows_withhold_the_slice(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    rows = [json.dumps({"recv_ms": 17356896000000000, "i": 1}), json.dumps({"time": "1970-01-01T00:00:00Z"})]   # year ~2500 / 1970
    (d / "x-2026-12-01.jsonl").write_text("\n".join(rows) + "\n")
    out = DataArea({"flow": d}).read_data("flow", "x-2026-12-01.jsonl")
    assert out["status"] == "FAIL" and "lines" not in out


def test_555_09_complete_fresh_dated_dataset_is_still_pass(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    for day in ("2026-12-17", "2026-12-18"):
        (d / f"a-{day}.jsonl").write_text("{}\n")
        _touch(d / f"a-{day}.jsonl", NOW - timedelta(minutes=1))
    assert DataArea({"flow": d}).catalog(NOW)["datasets"][0]["status"] == "PASS"


# ---- N2 separate installation, log and secret paths --------------------------------------------------------------
def test_n2_templates_do_not_share_paths_with_the_ccb_bridge():
    folder = ROOT / "ops/chatgpt-readonly"
    for path in folder.glob("*.template"):
        text = "\n".join(line for line in path.read_text().splitlines() if not line.lstrip().startswith("#"))
        assert "CCB-TIM-Bridge" not in text, path.name
        assert "ergebnisse" not in text or path.name == "export_ccb_reports.sh.template", path.name
    plist = (folder / "com.tim.chatgpt-readonly-tunnel.plist.template").read_text()
    profile = (folder / "tunnel-profile.yaml.template").read_text()
    for part in ("bin/tunnel-client", "tunnel/profile.yaml", "logs/tunnel.log", "run/tunnel.pid", "run/health.url"):
        assert f"TIM-readonly/{part}" in plist
    assert "TIM-readonly/secret/runtime_key" in profile
    assert "TIM_OPS_PROFILE=\"chatgpt_readonly\"" in (folder / "run_tim_ops_readonly.sh.template").read_text()


# ---- item 10: the passed trade-based VWAP stays byte-identical --------------------------------------------------
def test_item10_vwap_sql_is_unchanged_since_the_passed_acceptance():
    assert hashlib.sha256(md.SQL_VWAP_HOURS.encode()).hexdigest() == \
        "12316cf243efef4b1d101ac170ddbaad3601d725f20ebdd7a7c7d078805200d2"


# ---- holdout boundaries (555-05, edge cases of the time check itself) --------------------------------------------
@pytest.mark.parametrize("stamp, expected", [
    ("2024-12-31T23:59:59Z", "ok"), ("2025-01-01T00:00:00Z", "refuse"),
    ("2025-12-31T23:59:59Z", "refuse"), ("2026-01-01T00:00:00Z", "ok")])
def test_555_05_holdout_boundaries_in_rows(tmp_path, stamp, expected):
    d = tmp_path / "flow"
    d.mkdir()
    (d / "b.jsonl").write_text("\n".join(json.dumps({"ts": stamp}) for _ in range(3)) + "\n")
    area = DataArea({"flow": d})
    if expected == "refuse":
        with pytest.raises(SourceError):
            area.read_data("flow", "b.jsonl")
    else:
        assert area.read_data("flow", "b.jsonl")["returned_lines"] == 3


def test_555_05_gzip_rows_are_checked_too(tmp_path):
    d = tmp_path / "flow"
    d.mkdir()
    with gzip.open(d / "ob-2026-12-01.jsonl.gz", "wt") as f:
        f.write(json.dumps({"E": 1735700000000, "T": 1735700000000}) + "\n")           # 2025-01-01 03:33 UTC
    with pytest.raises(SourceError, match="holdout"):
        DataArea({"flow": d}).read_data("flow", "ob-2026-12-01.jsonl.gz")


def test_555_05_csv_numbers_in_price_columns_are_not_mistaken_for_times(tmp_path):
    root = tmp_path / "res"
    root.mkdir()
    # 1735689600123 in a SIZE column looks like a 2025 epoch but the header says it is not a time
    (root / "bars.csv").write_text("window_start_ms,size_e8\n1793145600000,1735689600123\n1793145660000,1735689600124\n")
    assert FileArea({"res": root}).read("res", "bars.csv")["returned_lines"] == 3
    (root / "bars2.csv").write_text("window_start_ms,size_e8\n1735689600000,5\n1735689660000,6\n")      # a real 2025 time column
    with pytest.raises(SourceError, match="holdout"):
        FileArea({"res": root}).read("res", "bars2.csv")


def test_555_05_json_prose_that_mentions_2025_is_not_holdout_data(tmp_path):
    root = tmp_path / "res"
    root.mkdir()
    (root / "idea.json").write_text(json.dumps({"at": "2026-11-01T01:00:34Z", "prompt": "no period from 2025-01-01 (holdout locked)"}, indent=2))
    assert "holdout locked" in FileArea({"res": root}).read("res", "idea.json")["text"]
    (root / "data.json").write_text(json.dumps({"rows": [{"ts": 1735689600000}]}, indent=2))
    with pytest.raises(SourceError, match="holdout"):
        FileArea({"res": root}).read("res", "data.json")


# ---- follow-up findings of the self review (18.12.): holdout gap and fixed paths -------------------------------------
def test_gap1_rows_without_a_time_are_refused_even_in_a_dated_file(tmp_path):
    d, area = _data(tmp_path)
    (d / "c-2026-12-01.csv").write_text("a,b\n" + "\n".join(f"{i},1735689600000" for i in range(5)) + "\n")   # 2025 epoch, unnamed column
    with pytest.raises(SourceError, match="no recognisable timestamp"):
        area.read_data("flow", "c-2026-12-01.csv")
    rows = [json.dumps({"ts": "2026-03-01T00:00:00Z", "i": 1}), json.dumps({"price": 1, "note": "no time here"})]
    (d / "m-2026-12-01.jsonl").write_text("\n".join(rows) + "\n")
    with pytest.raises(SourceError, match="no recognisable timestamp"):
        area.read_data("flow", "m-2026-12-01.jsonl")


def test_gap1_file_area_refuses_untimed_rows_in_row_formats(tmp_path):
    root = tmp_path / "res"
    root.mkdir()
    (root / "r.jsonl").write_text(json.dumps({"ts": "2026-03-01T00:00:00Z"}) + "\n" + json.dumps({"x": 1}) + "\n")
    with pytest.raises(SourceError, match="refused"):
        FileArea({"res": root}).read("res", "r.jsonl")


def test_gap1_every_returned_row_timed_is_served_and_unsorted_files_stay_judged_by_the_slice(tmp_path):
    d, area = _data(tmp_path)
    rows = [json.dumps({"ts": f"2026-0{m}-01T00:00:00Z", "i": i}) for i, m in enumerate((5, 3, 4, 1))]   # unsorted, all 2026
    (d / "u-2026-12-01.jsonl").write_text("\n".join(rows) + "\n")
    assert area.read_data("flow", "u-2026-12-01.jsonl")["returned_lines"] == 4


def _manifest(tmp_path, sources=None, extra_root=True):
    free = tmp_path / "free"
    free.mkdir(exist_ok=True)
    doc = {"version": 1, "roots": [{"kind": "read", "name": "docs", "path": str(free), "allow": ["*.md"], "approved_by": "Uzi"}],
           "sources": sources or []}
    path = tmp_path / "approved.json"
    path.write_text(json.dumps(doc))
    return path


def test_gap2_chatgpt_profile_ignores_fixed_path_environment_variables(tmp_path, monkeypatch):
    import src.ops_mcp.mcp_server as ms
    seen = {}
    monkeypatch.setattr(ms.OpsMcpServer, "serve", lambda self, *a, **k: seen.update(trading=self.trading, tasks=self.tasks,
                                                                                      market=self.market))
    for name in ("TIM_OPS_JOURNAL_DIR", "TIM_OPS_LIVE_STATUS", "TIM_OPS_KI_LOG", "TIM_OPS_ORDERFLOW_LIVE", "TIM_OPS_TASK_DB",
                 "TIM_OPS_LAB_DIR", "TIM_OPS_ORDERBOOK_DIR", "TIM_OPS_BITUNIX_DIR"):
        monkeypatch.setenv(name, str(tmp_path / "sneaky"))
    monkeypatch.setenv("TIM_OPS_PROFILE", "chatgpt_readonly")
    monkeypatch.setenv("TIM_OPS_APPROVED_ROOTS", str(_manifest(tmp_path)))
    ms.main()
    t = seen["trading"]
    assert t.journal_dir is None and t.live_status_path is None and t.ki_log is None and t.orderflow_live_path is None
    assert seen["tasks"].path is None
    assert seen["market"].lab_dir is None and seen["market"].orderbook_dir is None and seen["market"].bitunix_dir is None


def test_gap2_approved_sources_are_used_exactly_as_listed(tmp_path, monkeypatch):
    import src.ops_mcp.mcp_server as ms
    seen = {}
    monkeypatch.setattr(ms.OpsMcpServer, "serve", lambda self, *a, **k: seen.update(trading=self.trading, tasks=self.tasks))
    journal = tmp_path / "journal"
    sources = [{"name": "journal_dir", "path": str(journal), "approved_by": "Uzi"},
               {"name": "task_db", "path": str(tmp_path / "tasks.sqlite"), "approved_by": "Uzi"}]
    monkeypatch.setenv("TIM_OPS_PROFILE", "chatgpt_readonly")
    monkeypatch.setenv("TIM_OPS_APPROVED_ROOTS", str(_manifest(tmp_path, sources)))
    monkeypatch.setenv("TIM_OPS_JOURNAL_DIR", str(tmp_path / "sneaky"))
    ms.main()
    assert seen["trading"].journal_dir == journal and seen["tasks"].path == tmp_path / "tasks.sqlite"


@pytest.mark.parametrize("source", [
    {"name": "journal_dir", "path": "relative/dir", "approved_by": "Uzi"},
    {"name": "journal_dir", "path": "/home/x/.ssh/journal", "approved_by": "Uzi"},
    {"name": "journal_dir", "path": "/home/x/holdout/journal", "approved_by": "Uzi"},
    {"name": "journal_dir", "path": "/abs/journal"},
    {"name": "not_a_source", "path": "/abs/x", "approved_by": "Uzi"}])
def test_gap2_invalid_source_entries_release_nothing(tmp_path, source):
    from src.ops_mcp.approvals import load_approved
    with pytest.raises(SourceError):
        load_approved(_manifest(tmp_path, [source]))
