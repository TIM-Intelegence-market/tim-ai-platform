"""scripts/tim_db_backup.py: dumps are checksummed and pruned, the password never reaches argv."""
from __future__ import annotations

import hashlib
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import tim_db_backup as backup

UTC = timezone.utc
PARTS = {"host": "127.0.0.1", "port": "5432", "user": "tim", "password": "pw-not-in-argv", "database": "tim"}


@pytest.fixture(autouse=True)
def _recorder_report_in_tmp(tmp_path, monkeypatch):
    """P34-I: main/run_files tests must never write the real data/operational/backup_recorders.json."""
    monkeypatch.setattr(backup, "RECORDER_REPORT_PATH", tmp_path / "backup_recorders.json")


def test_connection_parts_decodes_url() -> None:
    parts = backup.connection_parts("postgresql://tim:p%40ss@127.0.0.1:5433/tim?application_name=x")
    assert parts == {"host": "127.0.0.1", "port": "5433", "user": "tim", "password": "p@ss", "database": "tim"}
    with pytest.raises(backup.BackupError):
        backup.connection_parts("mysql://a@b/c")


def test_pg_env_carries_password_and_drops_foreign_pg_variables(monkeypatch) -> None:
    monkeypatch.setenv("PGSERVICE", "other")
    env = backup.pg_env(PARTS)
    assert env["PGPASSWORD"] == "pw-not-in-argv" and env["PGUSER"] == "tim"
    assert "PGSERVICE" not in env


def fake_tool(tmp_path: Path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!{sys.executable}\nimport os, sys\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def test_backup_writes_checksummed_dump_without_password_in_argv(tmp_path: Path) -> None:
    argv_log = tmp_path / "argv.txt"
    tool = fake_tool(tmp_path, "pg_dump", (
        f"open({str(argv_log)!r}, 'w').write(' '.join(sys.argv) + '|' + os.environ.get('PGPASSWORD', ''))\n"
        "out = sys.argv[sys.argv.index('--file') + 1]\n"
        "open(out, 'wb').write(b'PGDMP fake dump')"
    ))
    result = backup.backup(tmp_path / "backups", 14, PARTS, pg_dump=tool)
    dump = Path(result["dump"])
    assert result["status"] == "PASS" and dump.is_file()
    assert result["sha256"] == hashlib.sha256(b"PGDMP fake dump").hexdigest()
    assert (dump.parent / (dump.name + ".sha256")).read_text().split()[0] == result["sha256"]
    argv, password = argv_log.read_text().split("|")
    assert "pw-not-in-argv" not in argv and password == "pw-not-in-argv"
    assert not [path for path in dump.parent.iterdir() if path.name.startswith(".tim_dump.")]


def test_failed_pg_dump_leaves_no_partial_dump(tmp_path: Path) -> None:
    tool = fake_tool(tmp_path, "pg_dump", "sys.stderr.write('connection refused'); sys.exit(1)")
    with pytest.raises(backup.BackupError, match="connection refused"):
        backup.backup(tmp_path / "backups", 14, PARTS, pg_dump=tool)
    assert list((tmp_path / "backups").iterdir()) == []


def make_dump(directory: Path, when: datetime, content: bytes = b"x") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"tim_{backup.stamp(when)}.dump"
    path.write_bytes(content)
    path.with_name(path.name + ".sha256").write_text(f"{hashlib.sha256(content).hexdigest()}  {path.name}\n")
    return path


def test_prune_removes_old_dumps_but_keeps_the_newest_and_foreign_files(tmp_path: Path) -> None:
    now = datetime(2026, 10, 20, 3, 15, tzinfo=UTC)
    old = make_dump(tmp_path, now - timedelta(days=20))
    recent = make_dump(tmp_path, now - timedelta(days=2))
    foreign = tmp_path / "notes.txt"
    foreign.write_text("keep")
    assert backup.prune(tmp_path, 14, now) == [old.name]
    assert not old.exists() and recent.exists() and foreign.exists()
    lonely = tmp_path / "lonely"
    only = make_dump(lonely, now - timedelta(days=100))
    assert backup.prune(lonely, 14, now) == [] and only.exists()


def test_prune_by_count_keeps_the_newest_ones(tmp_path: Path) -> None:
    now = datetime(2026, 10, 20, 3, 15, tzinfo=UTC)
    made = [make_dump(tmp_path, now - timedelta(days=day)) for day in range(6)]
    removed = backup.prune(tmp_path, 14, now, keep_count=3)
    assert removed == sorted(path.name for path in made[3:])
    assert [path.exists() for path in made] == [True, True, True, False, False, False]
    assert backup.prune(tmp_path, 14, now, keep_count=1) == sorted(path.name for path in made[1:3])
    assert made[0].exists()


def fake_free(monkeypatch, start: int, per_removed: int, directory: Path) -> None:
    """Free space grows by per_removed for each dump that disappeared since the call started."""
    initial = len(backup.dumps(directory))
    monkeypatch.setattr(backup, "free_bytes", lambda path: start + per_removed * (initial - len(backup.dumps(path))))


def test_make_room_deletes_oldest_until_the_next_dump_fits(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 12, 3, 15, tzinfo=UTC)
    made = [make_dump(tmp_path, now - timedelta(days=day), b"y" * 100) for day in range(5)]
    fake_free(monkeypatch, 10, 100, tmp_path)
    removed, needed, free = backup.make_room(tmp_path)
    assert needed == 125 and free >= needed
    assert removed == [made[4].name, made[3].name]
    assert all(path.exists() for path in made[:3])


def test_make_room_fails_fast_and_keeps_two_dumps(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 12, 3, 15, tzinfo=UTC)
    made = [make_dump(tmp_path, now - timedelta(days=day), b"y" * 100) for day in range(4)]
    fake_free(monkeypatch, 0, 10, tmp_path)
    with pytest.raises(backup.BackupError, match="not enough space"):
        backup.make_room(tmp_path)
    assert [path.exists() for path in made] == [True, True, False, False]


def test_full_disk_never_starts_pg_dump(tmp_path: Path, monkeypatch) -> None:
    directory = tmp_path / "backups"
    now = datetime(2026, 10, 12, 3, 15, tzinfo=UTC)
    make_dump(directory, now - timedelta(days=1), b"y" * 100)
    marker = tmp_path / "ran"
    tool = fake_tool(tmp_path, "pg_dump", f"open({str(marker)!r}, 'w').write('x')")
    monkeypatch.setattr(backup, "free_bytes", lambda path: 0)
    with pytest.raises(backup.BackupError, match="not enough space"):
        backup.backup(directory, 14, PARTS, pg_dump=tool)
    assert not marker.exists()


def test_backup_prunes_by_count_and_removes_stale_temporaries(tmp_path: Path) -> None:
    directory = tmp_path / "backups"
    now = backup.utc_now()
    made = [make_dump(directory, now - timedelta(days=day + 1)) for day in range(4)]
    stale = directory / ".tim_dump.abc123"
    stale.write_bytes(b"partial")
    old = (now - timedelta(hours=7)).timestamp()
    os.utime(stale, (old, old))
    fresh = directory / ".tim_dump.fresh1"
    fresh.write_bytes(b"other run")
    tool = fake_tool(tmp_path, "pg_dump", "open(sys.argv[sys.argv.index('--file') + 1], 'wb').write(b'PGDMP new')")
    result = backup.backup(directory, 14, PARTS, keep_count=3, pg_dump=tool)
    assert result["status"] == "PASS"
    assert result["removed_temporaries"] == [stale.name] and fresh.exists() and not stale.exists()
    assert result["pruned"] == sorted(path.name for path in made[2:])
    assert len(backup.dumps(directory)) == 3


def test_main_rejects_keep_count_below_one() -> None:
    with pytest.raises(SystemExit):
        backup.main(["backup", "--keep-count", "0"])


def test_backup_unit_caps_the_number_of_dumps() -> None:
    unit = (Path(backup.ROOT) / "ops/systemd/tim-backup.service").read_text()
    assert "--keep-count 3" in unit


def test_verified_newest_rejects_tampered_dump(tmp_path: Path) -> None:
    now = datetime(2026, 10, 20, tzinfo=UTC)
    make_dump(tmp_path, now - timedelta(days=1), b"older")
    newest = make_dump(tmp_path, now, b"newest")
    assert backup.verified_newest(tmp_path)[0] == newest
    newest.write_bytes(b"tampered")
    with pytest.raises(backup.BackupError, match="checksum mismatch"):
        backup.verified_newest(tmp_path)
    with pytest.raises(backup.BackupError, match="no TIM dump"):
        backup.verified_newest(tmp_path / "empty")


@pytest.mark.parametrize("name", ["tim", "postgres", "tim_test", "x; DROP DATABASE tim_restore_test", "TIM_restore_test"])
def test_scratch_database_name_is_guarded(name: str) -> None:
    with pytest.raises(backup.BackupError):
        backup.scratch_name("tim", name)
    assert backup.scratch_name("tim", "tim_restore_test") == "tim_restore_test"


def test_compare_requires_non_empty_restore_without_lost_rows() -> None:
    cutoff = datetime(2026, 10, 1, tzinfo=UTC)
    restored = {"candles": {"cutoff": cutoff, "rows": 10}, "agg_trades": {"cutoff": cutoff, "rows": 99}}
    assert backup.compare(restored, restored)["status"] == "PASS"
    backfilled = backup.compare(restored, {**restored, "candles": {"cutoff": cutoff, "rows": 13}})
    assert backfilled["status"] == "PASS"
    assert backfilled["tables"]["candles"]["backfilled_after_dump"] == 3
    assert backfilled["tables"]["candles"]["match"] is False
    assert backup.compare(restored, {**restored, "candles": {"cutoff": cutoff, "rows": 9}})["status"] == "FAIL"
    empty = {"candles": {"cutoff": None, "rows": 0}, "agg_trades": {"cutoff": None, "rows": 0}}
    assert backup.compare(empty, empty)["status"] == "FAIL"


def test_restore_test_always_drops_the_scratch_database(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "calls.txt"
    record = f"open({str(log)!r}, 'a').write(os.path.basename(sys.argv[0]) + ' ' + ' '.join(sys.argv[1:]) + '\\n')"
    tools = {
        "dropdb": fake_tool(tmp_path, "dropdb", record),
        "createdb": fake_tool(tmp_path, "createdb", record),
        "pg_restore": fake_tool(tmp_path, "pg_restore", record + "\nsys.exit(1)"),
        "psql": fake_tool(tmp_path, "psql", "print(100)"),
    }
    monkeypatch.setattr(backup, "free_bytes", lambda path: 20 * 2**30)
    make_dump(tmp_path / "backups", datetime(2026, 10, 1, tzinfo=UTC))
    with pytest.raises(backup.BackupError, match="pg_restore failed"):
        backup.restore_test(tmp_path / "backups", "tim_restore_test", "postgresql://tim@127.0.0.1/tim", PARTS,
                            tools=tools, storage_path=tmp_path)
    calls = log.read_text().splitlines()
    assert calls[0].startswith("dropdb") and calls[1].startswith("createdb") and calls[-1].startswith("dropdb")
    assert all("pw-not-in-argv" not in call for call in calls)
    # pg_hba.conf admits the TIM role only to its own database: never go through template1/postgres.
    assert all("--maintenance-db tim" in call for call in calls if call.startswith(("dropdb", "createdb")))
    assert calls[0] == "dropdb --if-exists --maintenance-db tim tim_restore_test"
    assert calls[1] == "createdb --maintenance-db tim tim_restore_test"


def test_restore_test_creates_scratch_in_requested_tablespace(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "calls.txt"
    record = f"open({str(log)!r}, 'a').write(os.path.basename(sys.argv[0]) + ' ' + ' '.join(sys.argv[1:]) + '\\n')"
    tools = {
        "dropdb": fake_tool(tmp_path, "dropdb", record),
        "createdb": fake_tool(tmp_path, "createdb", record),
        "pg_restore": fake_tool(tmp_path, "pg_restore", record + "\nsys.exit(1)"),
        "psql": fake_tool(tmp_path, "psql", "print(100)"),
    }
    monkeypatch.setattr(backup, "free_bytes", lambda path: 20 * 2**30)
    make_dump(tmp_path / "backups", datetime(2026, 10, 1, tzinfo=UTC))
    with pytest.raises(backup.BackupError, match="pg_restore failed"):
        backup.restore_test(tmp_path / "backups", "tim_restore_test", "postgresql://tim@127.0.0.1/tim", PARTS,
                            tools=tools, storage_path=tmp_path, tablespace="tim_restore_scratch")
    calls = log.read_text().splitlines()
    assert calls[1] == "createdb --maintenance-db tim --tablespace tim_restore_scratch tim_restore_test"
    assert calls[-1] == "dropdb --if-exists --maintenance-db tim tim_restore_test"


def test_restore_test_reports_space_check_when_scratch_setup_fails(tmp_path: Path, monkeypatch) -> None:
    tools = {
        "dropdb": fake_tool(tmp_path, "dropdb", "sys.stderr.write('pg_hba.conf rejects connection')\nsys.exit(1)"),
        "createdb": fake_tool(tmp_path, "createdb", ""),
        "pg_restore": fake_tool(tmp_path, "pg_restore", ""),
        "psql": fake_tool(tmp_path, "psql", "print(100)"),
    }
    monkeypatch.setattr(backup, "free_bytes", lambda path: 20 * 2**30)
    make_dump(tmp_path / "backups", datetime(2026, 10, 1, tzinfo=UTC))
    with pytest.raises(backup.BackupError, match="dropdb failed") as error:
        backup.restore_test(tmp_path / "backups", "tim_restore_test", "postgresql://tim@127.0.0.1/tim", PARTS,
                            tools=tools, storage_path=tmp_path)
    assert error.value.evidence["restore_space"]["status"] == "PASS"


def test_restore_checks_database_disk_before_any_scratch_mutation(tmp_path: Path, monkeypatch) -> None:
    """A tiny dump and ample backup-disk space must not permit a full database disk."""
    directory = tmp_path / "backups"
    database_disk = tmp_path / "postgresql-volume"
    database_disk.mkdir()
    dump = make_dump(directory, datetime(2026, 10, 1, tzinfo=UTC), b"small compressed dump")
    calls = []
    tool = fake_tool(tmp_path, "psql", "print(50 * 2**30)")
    def free(path):
        calls.append(path)
        return (30 if path == database_disk else 200) * 2**30
    monkeypatch.setattr(backup, "free_bytes", free)
    marker = tmp_path / "scratch-was-touched"
    mutation = fake_tool(tmp_path, "mutation", f"open({str(marker)!r}, 'w').write('unsafe')")
    with pytest.raises(backup.BackupError, match="not enough restore space") as error:
        backup.restore_test(directory, "tim_restore_test", "postgresql://tim@127.0.0.1/tim", PARTS,
                            tools={"psql": tool, "dropdb": mutation, "createdb": mutation, "pg_restore": mutation},
                            storage_path=database_disk)
    assert calls == [database_disk]
    assert not marker.exists() and dump.exists()
    space = error.value.evidence["restore_space"]
    assert space["status"] == "FAIL" and space["source_database_bytes"] == 50 * 2**30
    assert space["space_needed_bytes"] == 108 * 2**30


def test_restore_space_keeps_live_reserve_at_boundary(tmp_path: Path, monkeypatch) -> None:
    tool = fake_tool(tmp_path, "psql", "print(10 * 2**30)")
    needed = 28 * 2**30
    monkeypatch.setattr(backup, "free_bytes", lambda path: needed - 1)
    with pytest.raises(backup.BackupError, match="including live reserve"):
        backup.restore_space_check(PARTS, tmp_path, psql=tool)
    monkeypatch.setattr(backup, "free_bytes", lambda path: needed)
    assert backup.restore_space_check(PARTS, tmp_path, psql=tool)["status"] == "PASS"


@pytest.mark.parametrize("size", ["unknown", "0", "-100"])
def test_restore_refuses_unknown_or_invalid_source_size(tmp_path: Path, size: str) -> None:
    tool = fake_tool(tmp_path, "psql", f"print({size!r})")
    with pytest.raises(backup.BackupError, match="database size"):
        backup.restore_space_check(PARTS, tmp_path, psql=tool)


def test_restore_requires_explicit_local_storage_path_before_pg_call(tmp_path: Path) -> None:
    for path in (None, Path("relative"), tmp_path / "missing"):
        with pytest.raises(backup.BackupError, match="restore-storage-path"):
            backup.restore_space_check(PARTS, path, psql="must-not-run")
    with pytest.raises(backup.BackupError, match="local PostgreSQL"):
        backup.restore_space_check({**PARTS, "host": "remote.example"}, tmp_path, psql="must-not-run")


def test_main_writes_fail_report_without_secret(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(backup, "BACKUP_REPORT_PATH", tmp_path / "report.json")
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "files.json")
    monkeypatch.setattr(backup, "own_data_sources", lambda: {"perp_flow": tmp_path / "none"})
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "file")
    monkeypatch.setenv("TIM_DATABASE_SECRET_FILE", str(tmp_path / "missing"))
    assert backup.main(["backup", "--dir", str(tmp_path / "b"), "--no-diskutil"]) == 2
    report = (tmp_path / "report.json").read_text()
    assert '"status": "FAIL"' in report
    # the own-data copy runs anyway and reports on its own (here: no folder to copy)
    assert '"status": "FAIL"' in (tmp_path / "files.json").read_text()


def fake_volume(monkeypatch, mount: Path, *, external_device: bool = True) -> None:
    """Pretend ``mount`` is its own volume (device 2) while / and everything else is device 1."""
    monkeypatch.setattr(backup, "mount_point", lambda path: mount if str(path).startswith(str(mount)) else Path("/"))
    monkeypatch.setattr(backup, "device_of", lambda path: 2 if external_device and path == mount else 1)


def test_mirror_copies_newest_verified_dump_and_checks_the_copy(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    make_dump(source, now - timedelta(days=1), b"older")
    newest = make_dump(source, now, b"newest dump")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    target = volume / "live"
    result = backup.mirror(source, target, 14)
    copy = target / newest.name
    assert result["status"] == "PASS" and result["copied"] is True and copy.read_bytes() == b"newest dump"
    assert (target / (copy.name + ".sha256")).read_text().split()[0] == hashlib.sha256(b"newest dump").hexdigest()
    assert result["volume"]["mount_point"] == str(volume) and result["volume"]["external"] is None
    # second run: nothing to copy, copy verified in place
    again = backup.mirror(source, target, 14)
    assert again["copied"] is False and again["pruned"] == []


def test_mirror_replaces_a_damaged_copy_and_prunes_by_count(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    newest = make_dump(source, now, b"good")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    target = volume / "live"
    target.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    for days in (1, 2, 3):
        make_dump(target, now - timedelta(days=days), b"old copy")
    damaged = target / newest.name
    damaged.write_bytes(b"bit rot")
    stale = target / ".tim_mirror.abc"
    stale.write_bytes(b"half")
    os.utime(stale, (now.timestamp() - 7 * 3600,) * 2)
    monkeypatch.setattr(backup, "utc_now", lambda: now)  # fixed clock: the age rule must not prune the copies
    result = backup.mirror(source, target, 14, keep_count=2)
    assert damaged.read_bytes() == b"good" and result["copied"] is True
    assert len(result["pruned"]) == 2 and not stale.exists() and result["removed_temporaries"] == [".tim_mirror.abc"]
    assert sorted(p.name for p in target.iterdir() if p.suffix == ".dump") == sorted(
        [newest.name, f"tim_{backup.stamp(now - timedelta(days=1))}.dump"])


def test_mirror_refuses_system_disk_and_missing_volume(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    make_dump(source, now, b"dump")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume, external_device=False)
    with pytest.raises(backup.BackupError, match="not on a separate mounted volume") as info:
        backup.mirror(source, volume / "live", 14)
    assert info.value.evidence["volume"]["mount_point"] == str(volume)
    assert not (volume / "live").exists()
    with pytest.raises(backup.BackupError, match="absolute"):
        backup.mirror(source, Path("Volumes/relative"), 14)
    # unmounted SSD: the nearest mount point is / (nothing exists under /Volumes/TIM-Backup)
    monkeypatch.setattr(backup, "mount_point", lambda path: Path("/"))
    with pytest.raises(backup.BackupError, match="attach the backup SSD"):
        backup.mirror(source, tmp_path / "gone" / "live", 14)


def test_mirror_rejects_internal_volume_via_diskutil(tmp_path: Path, monkeypatch) -> None:
    import plistlib

    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    make_dump(source, now, b"dump")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    internal = plistlib.dumps({"Internal": True, "RemovableMediaOrExternalDevice": False, "Encrypted": False})
    tool = fake_tool(tmp_path, "diskutil", f"sys.stdout.buffer.write({internal!r})")
    with pytest.raises(backup.BackupError, match="internal disk"):
        backup.mirror(source, volume / "live", 14, diskutil=tool)
    external = plistlib.dumps({"Internal": False, "RemovableMediaOrExternalDevice": True, "Encrypted": True,
                               "FilesystemName": "APFS"})
    tool = fake_tool(tmp_path, "diskutil", f"sys.stdout.buffer.write({external!r})")
    result = backup.mirror(source, volume / "live", 14, diskutil=tool)
    assert result["volume"] == {"target": str(volume / "live"), "mount_point": str(volume), "external": True,
                                "encrypted": True, "file_system": "APFS"}


def test_mirror_bad_copy_leaves_no_file(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    newest = make_dump(source, now, b"dump")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    monkeypatch.setattr(backup.shutil, "copyfile", lambda src, dst: Path(dst).write_bytes(b"truncated"))
    with pytest.raises(backup.BackupError, match="does not match"):
        backup.mirror(source, volume / "live", 14)
    assert list((volume / "live").iterdir()) == [] and newest.exists()


def test_main_mirror_needs_no_database_secret(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 10, 26, 5, 15, tzinfo=UTC)
    source = tmp_path / "live"
    make_dump(source, now, b"dump")
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    monkeypatch.setattr(backup, "MIRROR_REPORT_PATH", tmp_path / "backup_mirror.json")
    monkeypatch.delenv("TIM_DATABASE_SECRET_PROVIDER", raising=False)
    monkeypatch.setitem(sys.modules, "config.settings", None)  # importing settings would raise ImportError
    code = backup.main(["mirror", "--dir", str(source), "--target", str(volume / "live"), "--no-diskutil"])
    report = __import__("json").loads((tmp_path / "backup_mirror.json").read_text())
    assert code == 0 and report["status"] == "PASS" and report["command"] == "mirror"
    # unmounted volume: FAIL report with the mount evidence, exit 2
    monkeypatch.setattr(backup, "mount_point", lambda path: Path("/"))
    code = backup.main(["mirror", "--dir", str(source), "--target", str(tmp_path / "gone"), "--no-diskutil"])
    report = __import__("json").loads((tmp_path / "backup_mirror.json").read_text())
    assert code == 2 and report["status"] == "FAIL" and report["volume"]["mount_point"] == "/"


# --- own collected data (files) ---------------------------------------------------------------

def _own_data(tmp_path: Path) -> dict[str, Path]:
    perp = tmp_path / "data" / "perp_flow"
    (perp / "archive").mkdir(parents=True)
    (perp / "perp-2026-11-04.json.gz").write_bytes(b"today")
    (perp / "archive" / "perp-2026-10-20.json.gz").write_bytes(b"old day")
    (perp / "state.json.tmp").write_bytes(b"half written")
    liq = tmp_path / "liq"
    (liq / "raw" / "binance").mkdir(parents=True)
    (liq / "raw" / "binance" / "2026-11-04.jsonl").write_text('{"kind":"alive"}\n')
    (liq / "run.lock").write_text("pid")
    return {"perp_flow": perp, "options": tmp_path / "data" / "options", "liquidations": liq}


def test_files_backup_archives_own_data_without_temporaries_and_keeps_seven(tmp_path: Path) -> None:
    import tarfile

    sources = _own_data(tmp_path)
    target_dir = tmp_path / "backups"
    for day in range(9):
        old = target_dir / f"tim_files_202610{10 + day:02d}T021500Z.tar.gz"
        target_dir.mkdir(exist_ok=True)
        old.write_bytes(b"old")
    result = backup.files_backup(target_dir, sources)
    archive = Path(result["archive"])
    # P34: the missing options folder is named and turns the report to WARN (was a silent PASS)
    assert result["status"] == "WARN" and result["mirror"] is False and "options" not in result["sources"]
    assert result["missing_sources"] == {"options": [str(tmp_path / "data" / "options")]}
    assert (archive.with_name(archive.name + ".sha256")).read_text().split()[0] == hashlib.sha256(archive.read_bytes()).hexdigest()
    with tarfile.open(archive) as tar:
        names = sorted(tar.getnames())
    assert names == ["liquidations/raw/binance/2026-11-04.jsonl", "perp_flow/archive/perp-2026-10-20.json.gz",
                     "perp_flow/perp-2026-11-04.json.gz"]
    assert len(backup.files_archives(target_dir)) == backup.FILES_KEEP_COUNT and archive in backup.files_archives(target_dir)
    # the database dumps' pattern never matches the file copies (prune of dumps leaves them alone)
    assert backup.dumps(target_dir) == []


def test_files_backup_brings_back_every_small_folder_byte_for_byte(tmp_path: Path) -> None:
    """22.12.2026: journal, Bybit flow, macro, news and research were in no backup."""
    import tarfile

    names = ("journal", "bybit_flow", "macro", "news", "research", "hermes", "candle_audit", "monkey_bands")
    for name in names:
        (tmp_path / "data" / name / "sub").mkdir(parents=True)
        (tmp_path / "data" / name / "sub" / "a.jsonl").write_text(f"{name}\n")
    (tmp_path / "data/journal/x.jsonl.lock").write_text("")
    sources = {name: path for name, path in backup.own_data_sources(root=tmp_path, home=tmp_path / "home").items()
               if name in names}
    assert set(sources) == set(names)
    result = backup.files_backup(tmp_path / "backups", sources)
    assert result["status"] == "PASS"
    with tarfile.open(result["archive"]) as tar:
        tar.extractall(tmp_path / "back", filter="data")
    for name in names:
        assert (tmp_path / "back" / name / "sub/a.jsonl").read_text() == f"{name}\n"
    assert not list((tmp_path / "back").rglob("*.lock"))


def test_a_file_shortened_during_the_backup_does_not_break_the_archive(tmp_path: Path, monkeypatch) -> None:
    import tarfile

    folder = tmp_path / "macro"
    folder.mkdir()
    (folder / "a.json").write_text("x" * 5000)
    (folder / "b.json").write_text("b")

    def shorten(self, name=None, arcname=None, fileobj=None, real=tarfile.TarFile.gettarinfo):
        info = real(self, name, arcname, fileobj)
        if Path(name).name == "a.json":
            Path(name).write_text("neu")
        return info
    monkeypatch.setattr(tarfile.TarFile, "gettarinfo", shorten)
    result = backup.files_backup(tmp_path / "backups", {"macro": folder})
    monkeypatch.undo()
    with tarfile.open(result["archive"]) as tar:
        assert tar.extractfile("macro/a.json").read() == b"neu" and tar.extractfile("macro/b.json").read() == b"b"


def test_files_backup_copies_to_a_mounted_mirror_volume(tmp_path: Path, monkeypatch) -> None:
    sources = {name: path for name, path in _own_data(tmp_path).items() if path.is_dir()}  # mirror only, no missing source
    volume = tmp_path / "Volumes" / "TIM-Backup"
    volume.mkdir(parents=True)
    fake_volume(monkeypatch, volume)
    result = backup.files_backup(tmp_path / "backups", sources, mirror_target=volume / "live")
    copy = Path(result["mirror"])
    assert copy.parent == volume / "live" and copy.read_bytes() == Path(result["archive"]).read_bytes()
    # without the volume: still PASS, the report says why there is no second copy
    monkeypatch.setattr(backup, "mount_point", lambda path: Path("/"))
    alone = backup.files_backup(tmp_path / "backups", sources, mirror_target=tmp_path / "gone")
    assert alone["status"] == "PASS" and alone["mirror"] is False and "separate mounted volume" in alone["mirror_reason"]


def test_main_files_needs_no_database_secret(tmp_path: Path, monkeypatch) -> None:
    sources = {name: path for name, path in _own_data(tmp_path).items() if path.is_dir()}  # secret question only
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "backup_files.json")
    monkeypatch.setattr(backup, "own_data_sources", lambda: sources)
    monkeypatch.setitem(sys.modules, "config.settings", None)
    code = backup.main(["files", "--dir", str(tmp_path / "b"), "--target", str(tmp_path / "gone"), "--no-diskutil"])
    report = __import__("json").loads((tmp_path / "backup_files.json").read_text())
    assert code == 0 and report["status"] == "PASS" and report["files"]["perp_flow"] == 2


def test_pg_dump_timeout_is_reported_as_timeout(monkeypatch) -> None:
    """05.12.2026: the nightly dump hit the 1 h limit and was reported as "could not run"."""
    import subprocess

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs["timeout"])

    monkeypatch.setattr(backup.subprocess, "run", slow)
    parts = {"host": "127.0.0.1", "port": "5432", "user": "u", "password": "", "database": "d"}
    with pytest.raises(backup.BackupError, match="timed out after 14400 s"):
        backup.run_pg(["/x/pg_dump"], parts, timeout=backup.PG_DUMP_TIMEOUT_SECONDS)


def test_backup_passes_long_timeout_and_cleans_up_after_timeout(tmp_path: Path, monkeypatch) -> None:
    seen: list[float] = []

    def timed_out(command, parts, *, timeout):
        seen.append(timeout)
        Path(command[command.index("--file") + 1]).write_bytes(b"partial")
        raise backup.BackupError(f"pg_dump timed out after {timeout:.0f} s")

    monkeypatch.setattr(backup, "run_pg", timed_out)
    with pytest.raises(backup.BackupError, match="timed out"):
        backup.backup(tmp_path / "backups", 14, PARTS)
    assert seen == [backup.PG_DUMP_TIMEOUT_SECONDS]


RECORDER_ROOTS = {"depth": "TIM-research/depth", "bitunix": "TIM-research/bitunix",
                  "options_flow": "TIM-research/options-flow",
                  "options_raw": "Library/Application Support/TIM/research-lab/options/raw"}


def _recorder_roots(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """Synthetic sources as ``own_data_sources`` builds them: a temporary home, one raw file per recorder root."""
    home = tmp_path / "home"
    monkeypatch.delenv("TIM_OPTIONS_DATA_DIR", raising=False)
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    every = backup.own_data_sources(root=tmp_path / "repo", home=home)
    assert all(tmp_path in path.parents for path in every.values())   # nothing outside the temporary tree
    sources = {name: every[name] for name in RECORDER_ROOTS}           # only the synthetic roots are archived
    for name in RECORDER_ROOTS:
        sources[name].mkdir(parents=True)
        (sources[name] / f"{name}-2026-12-01.jsonl.gz").write_bytes(name.encode() * 10)
    (sources["depth"] / "status.json.tmp").write_text("half")  # temporaries stay out, as for the other sources
    return sources


def test_own_data_sources_names_the_four_recorder_raw_roots(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TIM_OPTIONS_DATA_DIR", raising=False)
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))  # paths only; nothing is read here
    home = tmp_path / "home"
    sources = backup.own_data_sources(root=tmp_path, home=home)
    assert {name: sources[name] for name in RECORDER_ROOTS} == {name: home / rel for name, rel in RECORDER_ROOTS.items()}
    # the older sources keep their archive names; the new names do not collide with them
    assert sources["perp_flow"] == tmp_path / "data/perp_flow" and sources["options"] == tmp_path / "data/options"
    assert len(set(sources.values())) == len(sources)
    # the Mac code bundle goes into the daily full archive, not the recorder copy
    assert sources["mac_code"] == home / "TIM-mac-code-sicherung" and not backup.is_recorder("mac_code")
    monkeypatch.setenv("TIM_OPTIONS_DATA_DIR", str(tmp_path / "elsewhere"))
    assert backup.own_data_sources(root=tmp_path, home=home)["options_raw"] == tmp_path / "elsewhere"


def test_options_raw_root_follows_the_options_recorder_default(tmp_path: Path, monkeypatch) -> None:
    from src.options_gamma import recorder

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TIM_OPTIONS_DATA_DIR", raising=False)
    assert backup.options_raw_root() == recorder.default_dir()
    monkeypatch.setenv("TIM_OPTIONS_DATA_DIR", str(tmp_path / "custom"))
    assert backup.options_raw_root() == recorder.default_dir() == tmp_path / "custom"


def test_files_backup_archives_all_four_recorder_roots(tmp_path: Path, monkeypatch) -> None:
    import subprocess

    sources = _recorder_roots(tmp_path, monkeypatch)
    result = backup.files_backup(tmp_path / "backups", sources)
    assert result["status"] == "PASS"
    assert set(result["sources"]) == set(RECORDER_ROOTS)
    listing = subprocess.run(["tar", "-tzf", result["archive"]], check=True, capture_output=True, text=True).stdout.split()
    assert sorted(listing) == sorted(f"{name}/{name}-2026-12-01.jsonl.gz" for name in RECORDER_ROOTS)
    assert result["files"] == {name: 1 for name in RECORDER_ROOTS}
    assert result["source_bytes"] == {name: len(name) * 10 for name in RECORDER_ROOTS}


def test_files_backup_refuses_before_writing_when_the_disk_is_short(tmp_path: Path, monkeypatch) -> None:
    sources = _recorder_roots(tmp_path, monkeypatch)
    monkeypatch.setattr(backup, "free_bytes", lambda directory: 10)
    with pytest.raises(backup.BackupError) as caught:
        backup.files_backup(tmp_path / "backups", sources)
    assert caught.value.evidence["space_free_bytes"] == 10 and caught.value.evidence["bytes"]["depth"] == 50
    assert list((tmp_path / "backups").iterdir()) == []


# P34 (P32-H): the running recorders write below ~/Documents/TIM/..., not below ~/TIM-research; the files backup
# skipped the missing ~/TIM-research folders silently and so kept none of their data. Paths only, nothing real is read.
DOCUMENTS_RECORDERS = {"depth@documents": "Documents/TIM/orderbook/binance",
                       "bitunix@documents": "Documents/TIM/bitunix-check/rec",
                       "options_flow@documents": "Documents/TIM/options-flow/rec"}


def test_own_data_sources_also_names_the_recorder_folders_below_documents(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("TIM_RECORDER_ROOTS", raising=False)
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    home = tmp_path / "home"
    sources = backup.own_data_sources(root=tmp_path, home=home)
    assert {name: sources[name] for name in DOCUMENTS_RECORDERS} == {n: home / rel for n, rel in DOCUMENTS_RECORDERS.items()}
    assert home / "Documents" not in sources.values()                   # never the whole Documents folder


def test_own_data_sources_names_the_tim_gate_recorder_folder_beside_the_homes(tmp_path: Path, monkeypatch) -> None:
    """Options-flow moved to the tim-gate account (15.12.2026): new day files in /Users/Shared/TIM-daten, old ones stay."""
    monkeypatch.delenv("TIM_RECORDER_ROOTS", raising=False)
    monkeypatch.delenv("TIM_SHARED_DATA_DIR", raising=False)
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    home = tmp_path / "Users/uzi61"
    sources = backup.own_data_sources(root=tmp_path, home=home)
    assert sources["options_flow@shared"] == tmp_path / "Users/Shared/TIM-daten/options-flow/rec"
    assert sources["options_flow@documents"] == home / "Documents/TIM/options-flow/rec"   # old folder still backed up
    assert backup.is_recorder("options_flow@shared")
    # Bitunix follows the same move: new folder beside the homes, the Documents folder stays in the backup
    assert sources["bitunix@shared"] == tmp_path / "Users/Shared/TIM-daten/bitunix/rec"
    assert sources["bitunix@documents"] == home / "Documents/TIM/bitunix-check/rec"
    assert backup.is_recorder("bitunix@shared")
    # the order book recorder too; the chart reads it through TIM_ORDERBOOK_ROOT, so both folders stay in the backup
    assert sources["depth@shared"] == tmp_path / "Users/Shared/TIM-daten/orderbook/binance"
    assert sources["depth@documents"] == home / "Documents/TIM/orderbook/binance"
    assert backup.is_recorder("depth@shared")
    monkeypatch.setenv("TIM_SHARED_DATA_DIR", str(tmp_path / "elsewhere"))
    assert backup.own_data_sources(root=tmp_path, home=home)["options_flow@shared"] == tmp_path / "elsewhere/options-flow/rec"


def test_recorder_roots_are_configurable_but_never_a_whole_home_or_documents(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    home = tmp_path / "home"
    monkeypatch.setenv("TIM_RECORDER_ROOTS", os.pathsep.join([f"depth={tmp_path / 'x'}", f"newrec={tmp_path / 'y'}"]))
    sources = backup.own_data_sources(root=tmp_path, home=home)
    assert sources["depth@env1"] == tmp_path / "x" and sources["newrec@env2"] == tmp_path / "y"
    for bad in (f"depth={home / 'Documents'}", f"depth={home}", "depth=/", "depth=relative/path", "nameonly"):
        monkeypatch.setenv("TIM_RECORDER_ROOTS", bad)
        with pytest.raises(backup.BackupError):
            backup.own_data_sources(root=tmp_path, home=home)


def test_a_missing_recorder_is_a_warning_not_a_silent_pass(tmp_path: Path) -> None:
    import tarfile

    documents_depth = tmp_path / "home/Documents/TIM/orderbook/binance"
    documents_depth.mkdir(parents=True)
    (documents_depth / "BTCUSDT-2026-12-07.jsonl.gz").write_bytes(b"book")
    sources = {"depth": tmp_path / "home/TIM-research/depth", "depth@documents": documents_depth,
               "bitunix": tmp_path / "home/TIM-research/bitunix", "bitunix@documents": tmp_path / "nowhere"}
    result = backup.files_backup(tmp_path / "backups", sources)
    assert result["status"] == "WARN"
    assert result["missing_sources"] == {"bitunix": sorted([str(tmp_path / "home/TIM-research/bitunix"), str(tmp_path / "nowhere")])}
    assert "bitunix" in result["reason"] and "depth" not in result["missing_sources"]  # one candidate found is enough
    with tarfile.open(result["archive"]) as tar:
        assert tar.getnames() == ["depth@documents/BTCUSDT-2026-12-07.jsonl.gz"]


def test_all_sources_found_stays_pass(tmp_path: Path) -> None:
    folder = tmp_path / "rec"
    folder.mkdir()
    (folder / "day.jsonl.gz").write_bytes(b"x")
    result = backup.files_backup(tmp_path / "backups", {"depth": tmp_path / "gone", "depth@documents": folder})
    assert result["status"] == "PASS" and result["missing_sources"] == {}


def test_secret_looking_files_never_enter_the_archive(tmp_path: Path) -> None:
    import tarfile

    folder = tmp_path / "rec"
    folder.mkdir()
    for name in ("day.jsonl.gz", ".env", ".env.local", "api.key", "cert.pem", "store.p12"):
        (folder / name).write_bytes(b"x")
    result = backup.files_backup(tmp_path / "backups", {"depth": folder})
    with tarfile.open(result["archive"]) as tar:
        assert tar.getnames() == ["depth/day.jsonl.gz"]
    assert result["files"] == {"depth": 1}


def test_main_files_with_a_missing_source_reports_warn_and_exits_zero(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "rec"
    folder.mkdir()
    (folder / "day.jsonl.gz").write_bytes(b"x")
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "backup_files.json")
    # P34-I: recorder groups leave the archive, so an archive source stands in for the missing one here
    monkeypatch.setattr(backup, "own_data_sources", lambda: {"perp_flow": folder, "options": tmp_path / "gone"})
    monkeypatch.setitem(sys.modules, "config.settings", None)
    code = backup.main(["files", "--dir", str(tmp_path / "b"), "--target", str(tmp_path / "none"), "--no-diskutil"])
    report = __import__("json").loads((tmp_path / "backup_files.json").read_text())
    assert code == 0 and report["status"] == "WARN" and list(report["missing_sources"]) == ["options"]


# Critique P34-K: the block on whole folders compared the raw path; ".." and a symlink got Documents through. An empty
# recorder folder (e.g. no macOS access to Documents for the backup job) passed with 0 files.
def test_recorder_roots_block_dot_dot_symlinks_and_secret_folders(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    home = tmp_path / "home"
    (home / "Documents/TIM/orderbook/binance").mkdir(parents=True)
    (home / ".ssh").mkdir()
    (tmp_path / "link").symlink_to(home / "Documents")
    bad = [home / "Documents/../Documents", tmp_path / "link", tmp_path / "link/TIM", home / "Documents/TIM",
           home / "Documents/other", home / ".ssh", home / "Library", home / "Library/Keychains/x"]
    for path in bad:
        monkeypatch.setenv("TIM_RECORDER_ROOTS", f"depth={path}")
        with pytest.raises(backup.BackupError):
            backup.own_data_sources(root=tmp_path, home=home)
    monkeypatch.setenv("TIM_RECORDER_ROOTS", f"depth={tmp_path / 'link/TIM/orderbook/binance'}")
    assert backup.own_data_sources(root=tmp_path, home=home)["depth@env1"] == (home / "Documents/TIM/orderbook/binance").resolve()


def test_an_empty_recorder_folder_is_a_warning(tmp_path: Path) -> None:
    empty, full = tmp_path / "empty", tmp_path / "full"
    empty.mkdir()
    full.mkdir()
    (full / "day.jsonl.gz").write_bytes(b"x")
    result = backup.files_backup(tmp_path / "backups", {"depth": full, "bitunix@documents": empty})
    assert result["status"] == "WARN" and result["missing_sources"] == {"bitunix": [str(empty)]}
    assert "bitunix" in result["reason"]


# P34-H (critique P34-2 point 5): below ~/Documents/TIM any subfolder was allowed (e.g. Documents/TIM/keys). Only the
# recorder folders are allowed now, checked on the resolved path, so a symlink from outside does not get around it.
def test_below_documents_tim_only_the_recorder_folders_are_allowed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("TIM_S12_DATA_DIR", str(tmp_path / "liq"))
    home = tmp_path / "home"
    tim = home / "Documents/TIM"
    for folder in ("keys", "live-trader/conf", "orderbook/binance", "options-flow/rec", "bitunix-check/rec"):
        (tim / folder).mkdir(parents=True)
    (tmp_path / "outside").symlink_to(tim / "keys")
    for bad in (tim / "keys", tim / "live-trader", tim / "live-trader/conf", tmp_path / "outside",
                tim / "orderbook-copy", tim / "bitunix-checkX"):
        monkeypatch.setenv("TIM_RECORDER_ROOTS", f"depth={bad}")
        with pytest.raises(backup.BackupError):
            backup.own_data_sources(root=tmp_path, home=home)
    for good in ("orderbook/binance", "options-flow/rec", "bitunix-check/rec", "orderbook"):
        monkeypatch.setenv("TIM_RECORDER_ROOTS", f"depth={tim / good}")
        assert backup.own_data_sources(root=tmp_path, home=home)["depth@env1"] == (tim / good).resolve()


# P34-I (critique P34-3 point 7): the recorder folders (~14 GB, growing) must not go into the daily full archive
# (7 copies would fill the disk). Closed day files are copied once into <backup dir>/recorder-days instead.
TODAY = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)


def _recorder(tmp_path: Path, name: str = "rec") -> Path:
    folder = tmp_path / name
    (folder / "BTCUSDT").mkdir(parents=True)
    (folder / "BTCUSDT/2026-12-05.1796411373988.jsonl.gz").write_bytes(b"day five")
    (folder / "BTCUSDT/2026-12-06.1796411373988.jsonl.gz").write_bytes(b"day six")
    (folder / "BTCUSDT/2026-12-07.1796411373988.jsonl.gz").write_bytes(b"today, still written")
    (folder / "status.json").write_text("{}")
    return folder


def test_recorder_groups_leave_the_full_archive(tmp_path: Path, monkeypatch) -> None:
    import tarfile

    perp = tmp_path / "perp"
    perp.mkdir()
    (perp / "day.json.gz").write_bytes(b"p")
    sources = {"perp_flow": perp, "depth@documents": _recorder(tmp_path), "bitunix": tmp_path / "gone",
               "newrec@env1": _recorder(tmp_path, "env")}
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "files.json")
    monkeypatch.setattr(backup, "RECORDER_REPORT_PATH", tmp_path / "recorders.json")
    monkeypatch.setattr(backup, "own_data_sources", lambda: sources)
    monkeypatch.setattr(backup, "utc_now", lambda: TODAY)
    files = backup.run_files(tmp_path / "b", None, True)
    with tarfile.open(files["archive"]) as tar:
        assert {name.split("/")[0] for name in tar.getnames()} == {"perp_flow"}
    assert files["status"] == "PASS"                                   # the recorders are reported elsewhere
    copied = backup.run_recorder_copy(tmp_path / "b")
    assert copied["status"] == "WARN" and list(copied["missing_sources"]) == ["bitunix"]
    assert (tmp_path / "b/recorder-days/depth@documents/BTCUSDT/2026-12-06.1796411373988.jsonl.gz").read_bytes() == b"day six"


def test_recorder_copy_takes_closed_day_files_once_and_never_overwrites(tmp_path: Path, monkeypatch) -> None:
    source = _recorder(tmp_path)
    target = tmp_path / "backups/recorder-days"
    first = backup.recorder_copy(target, {"depth": source}, now=TODAY)
    assert first["status"] == "PASS" and first["sources"]["depth"]["copied"] == 2
    copied = sorted(p.relative_to(target).as_posix() for p in target.rglob("*.gz"))
    assert copied == ["depth/BTCUSDT/2026-12-05.1796411373988.jsonl.gz", "depth/BTCUSDT/2026-12-06.1796411373988.jsonl.gz"]
    assert first["sources"]["depth"]["open_or_undated"] == 2           # today's file and status.json stay out
    second = backup.recorder_copy(target, {"depth": source}, now=TODAY)
    assert second["sources"]["depth"]["copied"] == 0 and second["sources"]["depth"]["present"] == 2
    # a backup copy that differs is never overwritten: reported as a conflict, the run warns
    clash = target / "depth/BTCUSDT/2026-12-05.1796411373988.jsonl.gz"
    clash.write_bytes(b"other content")
    third = backup.recorder_copy(target, {"depth": source}, now=TODAY)
    assert clash.read_bytes() == b"other content"
    assert third["status"] == "WARN" and third["sources"]["depth"]["conflicts"] == ["BTCUSDT/2026-12-05.1796411373988.jsonl.gz"]
    # the next day, yesterday's file is closed and copied; nothing is deleted
    later = backup.recorder_copy(target, {"depth": source}, now=TODAY + timedelta(days=1))
    assert later["sources"]["depth"]["copied"] == 1 and clash.exists()


def test_recorder_copy_checks_the_space_before_copying(tmp_path: Path, monkeypatch) -> None:
    source = _recorder(tmp_path)
    monkeypatch.setattr(backup, "free_bytes", lambda directory: 3)
    with pytest.raises(backup.BackupError) as caught:
        backup.recorder_copy(tmp_path / "days", {"depth": source}, now=TODAY)
    assert caught.value.evidence["space_free_bytes"] == 3
    assert not list((tmp_path / "days").rglob("*.gz"))


def test_main_files_also_writes_the_recorder_report(tmp_path: Path, monkeypatch) -> None:
    perp = tmp_path / "perp"
    perp.mkdir()
    (perp / "day.json.gz").write_bytes(b"p")
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "files.json")
    monkeypatch.setattr(backup, "RECORDER_REPORT_PATH", tmp_path / "recorders.json")
    sources = {"perp_flow": perp, "depth": _recorder(tmp_path)}
    monkeypatch.setattr(backup, "own_data_sources", lambda: sources)
    monkeypatch.setitem(sys.modules, "config.settings", None)
    code = backup.main(["files", "--dir", str(tmp_path / "b"), "--target", str(tmp_path / "none"), "--no-diskutil"])
    report = __import__("json").loads((tmp_path / "recorders.json").read_text())
    assert code == 0 and report["status"] == "PASS", report
    assert report["sources"]["depth"]["copied"] >= 1


def test_main_files_fails_when_the_recorder_copy_fails(tmp_path: Path, monkeypatch) -> None:
    """Critique P34-4 point 4: a failed recorder copy must not end in exit 0."""
    perp = tmp_path / "perp"
    perp.mkdir()
    (perp / "day.json.gz").write_bytes(b"p")
    sources = {"perp_flow": perp, "depth": _recorder(tmp_path)}
    monkeypatch.setattr(backup, "own_data_sources", lambda: sources)
    monkeypatch.setattr(backup, "FILES_REPORT_PATH", tmp_path / "files.json")
    monkeypatch.setitem(sys.modules, "config.settings", None)
    monkeypatch.setattr(backup, "recorder_copy", lambda *a, **k: (_ for _ in ()).throw(backup.BackupError("disk full")))
    code = backup.main(["files", "--dir", str(tmp_path / "b"), "--target", str(tmp_path / "none"), "--no-diskutil"])
    assert code == 2 and __import__("json").loads(backup.RECORDER_REPORT_PATH.read_text())["status"] == "FAIL"


def test_sundays_the_copies_are_checked_against_their_checksums(tmp_path: Path) -> None:
    """Critique P34-4 point 6: a damaged copy of the same size counted as present."""
    source = _recorder(tmp_path)
    target = tmp_path / "days"
    backup.recorder_copy(target, {"depth": source}, now=TODAY)
    damaged = target / "depth/BTCUSDT/2026-12-05.1796411373988.jsonl.gz"
    damaged.write_bytes(b"day fivE")                                     # same size, other content
    monday = backup.recorder_copy(target, {"depth": source}, now=TODAY + timedelta(days=1))
    assert monday["status"] == "PASS"                                    # weekdays trust the index (cheap)
    sunday = backup.recorder_copy(target, {"depth": source}, now=datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc))
    assert sunday["status"] == "WARN" and sunday["sources"]["depth"]["damaged"] == ["BTCUSDT/2026-12-05.1796411373988.jsonl.gz"]
    assert damaged.read_bytes() == b"day fivE"                           # reported, never touched


def test_a_damaged_copy_stays_reported_after_sunday(tmp_path: Path) -> None:
    """Critique P34-5: found on Sunday, the damage was PASS again on Monday. It is remembered until a check is clean."""
    source = _recorder(tmp_path)
    target = tmp_path / "days"
    sunday = datetime(2026, 12, 13, 3, 0, tzinfo=timezone.utc)
    backup.recorder_copy(target, {"depth": source}, now=TODAY)
    damaged = target / "depth/BTCUSDT/2026-12-05.1796411373988.jsonl.gz"
    damaged.write_bytes(b"day fivE")
    assert backup.recorder_copy(target, {"depth": source}, now=sunday)["status"] == "WARN"
    monday = backup.recorder_copy(target, {"depth": source}, now=sunday + timedelta(days=1))
    assert monday["status"] == "WARN" and monday["sources"]["depth"]["damaged"] == ["BTCUSDT/2026-12-05.1796411373988.jsonl.gz"]
    damaged.write_bytes(b"day five")                                     # repaired by hand
    assert backup.recorder_copy(target, {"depth": source}, now=sunday + timedelta(days=7))["status"] == "PASS"
    assert backup.recorder_copy(target, {"depth": source}, now=sunday + timedelta(days=8))["status"] == "PASS"
