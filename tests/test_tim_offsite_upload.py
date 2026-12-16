"""scripts/tim_offsite_upload.py: checksum-verified SSH upload, dumps only encrypted."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from scripts import tim_offsite_upload as off


def make_backup(d: Path, name: str, data: bytes = b"abc") -> Path:
    f = d / name
    f.write_bytes(data)
    (d / (name + ".sha256")).write_text(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    return f


class Fake:
    def __init__(self, remote_sum: str | None = None, fail_scp: bool = False):
        self.calls: list[list[str]] = []
        self.remote_sum, self.fail_scp = remote_sum, fail_scp

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        out = ""
        if cmd[0] == "scp" and self.fail_scp:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        if cmd[0] == "ssh" and "sha256sum" in cmd[-1]:
            out = f"{self.remote_sum}  x\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")


def args(tmp: Path, cmd: str, *extra: str) -> list[str]:
    return [cmd, "--dir", str(tmp), "--target", "u@h", "--remote-dir", "tim-backup", *extra]


def test_files_upload_pass(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    make_backup(tmp_path, "tim_files_20261117T020000Z.tar.gz")
    fake = Fake(hashlib.sha256(b"abc").hexdigest())
    assert off.main(args(tmp_path, "files"), fake) == 0
    assert any("mv " in c[-1] for c in fake.calls if c[0] == "ssh")


def test_remote_mismatch_fails_and_removes_copy(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    make_backup(tmp_path, "tim_files_20261117T020000Z.tar.gz")
    fake = Fake("0" * 64)
    assert off.main(args(tmp_path, "files"), fake) == 2
    assert not any("mv " in c[-1] for c in fake.calls if c[0] == "ssh")
    assert any("rm -f" in c[-1] for c in fake.calls if c[0] == "ssh")


def test_corrupt_local_file_is_not_uploaded(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    f = make_backup(tmp_path, "tim_files_20261117T020000Z.tar.gz")
    f.write_bytes(b"changed")
    fake = Fake()
    assert off.main(args(tmp_path, "files"), fake) == 2
    assert fake.calls == []


def test_dump_refused_without_encryption(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    make_backup(tmp_path, "tim_20261117T020000Z.dump")
    fake = Fake()
    assert off.main(args(tmp_path, "dump"), fake) == 2
    assert fake.calls == []


def test_unsafe_remote_dir_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    make_backup(tmp_path, "tim_files_20261117T020000Z.tar.gz")
    fake = Fake()
    code = off.main(["files", "--dir", str(tmp_path), "--target", "u@h", "--remote-dir", "x; rm -rf /"], fake)
    assert code == 2 and fake.calls == []


def test_files_upload_takes_the_archive_with_the_recorder_roots(tmp_path, monkeypatch) -> None:
    """P21-1-01: offsite picks the newest ``tim_files_*`` archive, so the recorder raw roots travel with it."""
    import tarfile

    from scripts import tim_db_backup as backup

    monkeypatch.setattr(off, "REPORT_PATH", tmp_path / "r.json")
    monkeypatch.delenv("TIM_OPTIONS_DATA_DIR", raising=False)
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "no-liquidations"))  # never the real liquidations root
    roots = ("depth", "bitunix", "options_flow", "options_raw")
    every = backup.own_data_sources(root=tmp_path / "repo", home=tmp_path / "home")
    assert all(tmp_path in path.parents for path in every.values())   # nothing outside the temporary tree
    sources = {name: every[name] for name in roots}                    # only the four synthetic roots are archived
    for name in roots:
        sources[name].mkdir(parents=True)
        (sources[name] / "day.jsonl.gz").write_bytes(b"x")
    backups = tmp_path / "backups"
    backups.mkdir()
    make_backup(backups, "tim_files_20200101T000000Z.tar.gz", b"older")
    archive = Path(backup.files_backup(backups, sources)["archive"])
    with tarfile.open(archive) as tar:
        assert {n.split("/")[0] for n in tar.getnames()} == {"depth", "bitunix", "options_flow", "options_raw"}
    fake = Fake(hashlib.sha256(archive.read_bytes()).hexdigest())
    assert off.main(["files", "--dir", str(backups), "--target", "u@h", "--remote-dir", "tim-backup"], fake) == 0
    uploaded = [c for c in fake.calls if c[0] == "scp"]
    assert uploaded and str(archive) in uploaded[0] and "20200101" not in " ".join(uploaded[0])


def test_report_keeps_the_last_pass_time_across_failures(tmp_path, monkeypatch) -> None:
    import json

    report = tmp_path / "r.json"
    monkeypatch.setattr(off, "REPORT_PATH", report)
    make_backup(tmp_path, "tim_files_20261117T020000Z.tar.gz")
    assert off.main(args(tmp_path, "files"), Fake(hashlib.sha256(b"abc").hexdigest())) == 0
    first = json.loads(report.read_text())
    assert first["last_pass_at"] == first["completed_at"]
    assert off.main(args(tmp_path, "files"), Fake("0" * 64)) == 2            # checksum mismatch -> FAIL
    second = json.loads(report.read_text())
    assert second["status"] == "FAIL" and second["last_pass_at"] == first["completed_at"]
