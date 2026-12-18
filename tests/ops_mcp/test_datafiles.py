import gzip
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.ops_mcp.datafiles import DataArea
from src.ops_mcp.readers import SourceError

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def touch(path: Path, when: datetime):
    os.utime(path, (when.timestamp(), when.timestamp()))


@pytest.fixture
def area(tmp_path: Path):
    flow = tmp_path / "perp_flow"
    flow.mkdir()
    for day in ("2026-12-15", "2026-12-17", "2026-12-18"):          # 12-16 is missing
        with gzip.open(flow / f"perp-{day}.json.gz", "wt") as f:
            json.dump({"day": day, "rows": [[i, i * 2] for i in range(10)], "tick": 5}, f)
        touch(flow / f"perp-{day}.json.gz", NOW - timedelta(minutes=5))
    (flow / "perp-2025-06-01.json.gz").write_bytes(gzip.compress(b'{"day":"2025-06-01"}'))   # holdout, must stay hidden
    (flow / "state.json").write_text(json.dumps({"gaps": [], "checks": {"ok": True}, "as_of": "2026-12-18T11:00:00Z"}))
    touch(flow / "state.json", NOW - timedelta(minutes=5))
    gamma = tmp_path / "gamma"
    gamma.mkdir()
    (gamma / "gamma_levels.jsonl").write_text("\n".join(json.dumps({"as_of": f"2026-12-13T10:{i:02d}:00Z", "i": i, "regime": "long"}) for i in range(50)) + "\n")
    touch(gamma / "gamma_levels.jsonl", NOW - timedelta(days=5))
    old = tmp_path / "orderbook"
    old.mkdir()
    return DataArea({"perp_flow": flow, "gamma": gamma, "orderbook": old})


def test_catalog_reports_days_missing_days_freshness_and_hides_holdout(area):
    out = area.catalog(NOW)
    by = {d["dataset"]: d for d in out["datasets"]}
    flow = by["perp_flow"]
    assert flow["first_day"] == "2026-12-15" and flow["last_day"] == "2026-12-18"
    assert flow["missing_days"] == ["2026-12-16"] and flow["status"] == "PARTIAL"
    assert flow["hidden_by_rules"] == 1 and flow["files"] == 4
    assert "2025" not in json.dumps(flow)
    assert by["gamma"]["stale"] is True and by["gamma"]["status"] == "PARTIAL"
    assert by["orderbook"]["status"] == "NO_DATA"
    assert out["status"] == "PARTIAL" and out["read_only_verified"] is True


def test_read_lines_and_json_slices(area):
    page = area.read_data("gamma", "gamma_levels.jsonl", offset=3, limit=2)
    assert page["returned_lines"] == 2 and json.loads(page["lines"][0])["i"] == 2 and page["next_offset"] == 5
    last = area.read_data("gamma", "gamma_levels.jsonl", offset=49, limit=10)
    assert last["returned_lines"] == 2 and last["next_offset"] is None
    doc = area.read_data("perp_flow", "perp-2026-12-17.json.gz")
    assert doc["keys"]["rows"] == "list[10]" and doc["value"]["tick"] == 5 and doc["status"] == "PASS"
    rows = area.read_data("perp_flow", "perp-2026-12-17.json.gz", offset=9, limit=5, key="rows")
    assert rows["length"] == 10 and rows["returned"] == 2 and rows["items"][0] == [8, 16]
    with pytest.raises(SourceError, match="key not found"):
        area.read_data("perp_flow", "perp-2026-12-17.json.gz", key="nope")


def test_holdout_symlinks_hardlinks_and_unknown_types_are_refused(area, tmp_path):
    with pytest.raises(SourceError, match="refused"):
        area.read_data("perp_flow", "perp-2025-06-01.json.gz")
    secret = tmp_path / "private.txt"
    secret.write_text("secret")
    flow = area.roots["perp_flow"]
    os.symlink(secret, flow / "link.jsonl")
    os.link(secret, flow / "hard.jsonl")
    for name in ("link.jsonl", "hard.jsonl"):
        with pytest.raises(SourceError, match="refused"):
            area.read_data("perp_flow", name)
    (flow / "data.parquet").write_bytes(b"PAR1")
    with pytest.raises(SourceError, match="not served"):
        area.read_data("perp_flow", "data.parquet")
    with pytest.raises(SourceError, match="unknown root"):
        area.read_data("nope", "x.json")
    with pytest.raises(SourceError, match="inside the root"):
        area.read_data("gamma", "../perp_flow/state.json")


def test_gzip_bomb_is_bounded(tmp_path, monkeypatch):
    from src.ops_mcp import datafiles
    monkeypatch.setattr(datafiles, "MAX_SCAN_BYTES", 300_000)
    folder = tmp_path / "ob"
    folder.mkdir()
    with gzip.open(folder / "2026-12-15.jsonl.gz", "wb") as f:
        line = b'{"x":"' + b"a" * 1000 + b'"}\n'
        for _ in range(300_000 // len(line) + 50):
            f.write(line)
    out = DataArea({"ob": folder}).read_data("ob", "2026-12-15.jsonl.gz", offset=10 ** 9, limit=10)
    assert out["status"] == "PARTIAL" and out["returned_lines"] == 0 and "scan limit" in out["stopped_because"]


def test_secrets_inside_file_text_are_redacted(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a-2026-12-01.jsonl").write_text('{"ts":"2026-12-01T00:00:00Z","note":"api_key=sk-abcdefghijklmnopqrstuvwxyz123456"}\n')
    out = DataArea({"d": tmp_path / "d"}).read_data("d", "a-2026-12-01.jsonl")
    assert "sk-abcdef" not in json.dumps(out)
