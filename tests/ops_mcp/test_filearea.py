import json
import os
from pathlib import Path

import pytest

from src.ops_mcp.filearea import FileArea, parse_roots
from src.ops_mcp.readers import SourceError


@pytest.fixture
def area(tmp_path: Path):
    root = tmp_path / "code"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("line one\npassword = hunter2hunter2\nline three\n")
    (root / ".env").write_text("KEY=1")
    (root / "src" / "api-key.txt").write_text("x")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("x")
    (root / "reports").mkdir()
    (root / "reports" / "holdout_trades.csv").write_text("a,b")
    (root / "reports" / "run-2025-03-04.log").write_text("x")
    (root / "reports" / "run-2024-03-04.log").write_text("fine")
    (root / "bin.dat").write_bytes(b"ab\x00cd")
    outside = tmp_path / "outside.txt"
    outside.write_text("leak")
    os.symlink(outside, root / "link.txt")
    os.symlink(tmp_path, root / "dirlink")
    return FileArea({"code": root}), tmp_path


def test_reads_text_and_redacts(area):
    files, _ = area
    out = files.read("code", "src/a.py")
    assert "line one" in out["text"] and "hunter2" not in out["text"] and "[REDACTED]" in out["text"]
    assert out["total_lines"] == 3 and out["truncated"] is False
    part = files.read("code", "src/a.py", offset=2, limit=1)
    assert part["returned_lines"] == 1 and part["next_offset"] == 3


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", "~/x", "src/../../outside.txt", "src\\a.py", "link.txt",
                                  "dirlink/outside.txt", ".env", ".git/config", "src/api-key.txt", "reports/holdout_trades.csv",
                                  "reports/run-2025-03-04.log", "bin.dat", "src"])
def test_everything_dangerous_is_refused(area, path):
    files, _ = area
    with pytest.raises(SourceError):
        files.read("code", path)


def test_unknown_root_and_non_directory_root(tmp_path):
    files = FileArea({"x": tmp_path / "missing"})
    with pytest.raises(SourceError):
        files.read("nope", "a")
    with pytest.raises(SourceError):
        files.list_dir("x", "")


def test_list_hides_secrets_and_links(area):
    files, _ = area
    names = {e["name"] for e in files.list_dir("code", "")["entries"]}
    assert "src" in names and "reports" in names
    assert not names & {".env", ".git", "link.txt", "dirlink"}
    reports = {e["name"] for e in files.list_dir("code", "reports")["entries"]}
    assert reports == {"run-2024-03-04.log"}


def test_search_is_bounded_and_skips_protected(area):
    files, _ = area
    out = files.search("code", "line")
    assert [h["path"] for h in out["hits"]] == ["src/a.py", "src/a.py"]
    assert files.search("code", "leak")["status"] == "NO_DATA"       # symlink target never read
    assert files.search("code", "KEY=1")["status"] == "NO_DATA"       # .env never read
    assert files.search("code", "hunter2")["hits"][0]["text"].count("hunter2") == 0


def test_parse_roots():
    assert parse_roots("code=/a;docs=/b") == {"code": Path("/a"), "docs": Path("/b")}
    with pytest.raises(SourceError):
        parse_roots("Bad Name=/a")


def test_hard_linked_file_is_refused(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "private.txt").write_text("outside data")
    os.link(outside / "private.txt", root / "innocent.txt")
    (root / "single.txt").write_text("fine")
    area = FileArea({"r": root})
    with pytest.raises(SourceError, match="hard-linked"):
        area.read("r", "innocent.txt")
    assert area.read("r", "single.txt")["text"] == "fine"
    names = [e["name"] for e in area.list_dir("r")["entries"]]
    assert names == ["single.txt"]
    assert area.search("r", "outside")["hits"] == []


def test_holdout_year_folders_and_dataless_names_are_refused(tmp_path):
    (tmp_path / "2025").mkdir()
    (tmp_path / "2025" / "notes.txt").write_text("x")
    (tmp_path / "holdout").mkdir()
    (tmp_path / "holdout" / "result.md").write_text("x")
    (tmp_path / "year=2025").mkdir()
    (tmp_path / "year=2025" / "part.csv").write_text("x")
    (tmp_path / "holdout_labels.csv").write_text("x")
    (tmp_path / "PLAN-2025-review.md").write_text("a plan document, not data")
    area = FileArea({"r": tmp_path})
    for rel in ("2025/notes.txt", "holdout/result.md", "year=2025/part.csv", "holdout_labels.csv"):
        with pytest.raises(SourceError, match="refused"):
            area.read("r", rel)
    assert "document" in area.read("r", "PLAN-2025-review.md")["text"]


def test_roots_inside_secret_or_holdout_folders_are_refused():
    for spec in ("aa=relative/path", "aa=/home/u/.ssh", "aa=/data/holdout/x", "aa=/data/2025", "aa=/srv/secrets/code",
                 "aa=/x/keychain"):
        with pytest.raises(SourceError, match="invalid root"):
            parse_roots(spec)
    assert "aa" in parse_roots("aa=/home/u/code")


def test_preflight_reports_hidden_links_and_secret_like_content(tmp_path, capsys):
    from src.ops_mcp import preflight
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.md").write_text("plain notes")
    (root / "oops.txt").write_text("api_key=sk-abcdefghijklmnopqrstuvwxyz123456")
    (root / ".env").write_text("x=1")
    (root / "2025").mkdir()
    (root / "2025" / "d.csv").write_text("1")
    os.symlink(root / "ok.md", root / "link.md")
    code = preflight.main(["--read-roots", f"code={root}"])
    out = json.loads(capsys.readouterr().out)
    report = out["roots"][0]
    assert code == 2 and out["status"] == "REVIEW"
    assert report["served"] == 2 and report["hidden_by_rules"] == 2 and report["symlinks"] == 1
    assert report["secret_like_content"] == ["oops.txt"]
    (root / "oops.txt").unlink()
    assert preflight.main(["--read-roots", f"code={root}"]) == 0
