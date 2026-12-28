#!/usr/bin/env python3
"""Daily PostgreSQL backup and weekly restore test for the TIM server (OBSERVE only).

backup        pg_dump -Fc into the backup directory, sha256 next to it, prune old dumps
              (by age and by count; before the dump only as far as free space requires).
restore-test  restore the newest verified dump into a scratch database, compare row
              counts with the live database up to the dump's newest timestamp, drop it.
mirror        copy the newest verified dump to a second volume (external SSD), verify the
              copy's checksum, prune old copies there. Needs no database access.
files         tar.gz of TIM's own collected market data (perp orderflow and its archive, open
              interest, gamma levels, S12 liquidations) with sha256; also copied to the mirror
              volume when it is mounted. Runs after every ``backup`` too. Needs no database access.

The password comes from TIM's secret provider and reaches the PostgreSQL tools only
through PGPASSWORD, never through argv or a log line.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UTC = timezone.utc
DUMP_PATTERN = re.compile(r"^tim_(\d{8}T\d{6}Z)\.dump$")
REPORT_PATH = ROOT / "data/operational/restore_test.json"
BACKUP_REPORT_PATH = ROOT / "data/operational/backup_last_run.json"
MIRROR_REPORT_PATH = ROOT / "data/operational/backup_mirror.json"
FILES_REPORT_PATH = ROOT / "data/operational/backup_files.json"
RECORDER_REPORT_PATH = ROOT / "data/operational/backup_recorders.json"
# Closed recorder day files are copied once below the backup directory (P34-I), never into the full archive.
RECORDER_COPY_DIR = "recorder-days"
RECORDER_INDEX = ".index.json"
DAY_IN_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})")
FILES_PATTERN = re.compile(r"^tim_files_(\d{8}T\d{6}Z)\.tar\.gz$")
FILES_KEEP_COUNT = 7
# Second copy: an external volume mounted on the Mac (APFS, encrypted), never the system disk.
DEFAULT_MIRROR_TARGET = Path("/Volumes/TIM-Backup/live")
# A new dump needs room for about the size of the previous one plus growth.
SPACE_FACTOR = 1.25
# Before a new dump exists, space pruning never goes below this many verified-or-not old dumps.
MIN_KEPT_BEFORE_DUMP = 2
# A restore needs the expanded database, index/WAL working space, and room for
# the live writer. The compressed dump size cannot estimate that requirement.
RESTORE_SPACE_FACTOR = 2
RESTORE_RESERVE_BYTES = 8 * 2**30
STALE_TEMPORARY = timedelta(hours=6)
# (table, time column) pairs whose history only grows: rows are never deleted, but a gap backfill
# may insert older rows after the dump, so live counts up to a cutoff can exceed the dump's.
COMPARED_TABLES = (("candles", "open_time"), ("agg_trades", "trade_time"))


class BackupError(RuntimeError):
    def __init__(self, message: str, *, evidence: dict[str, Any] | None = None):
        super().__init__(message)
        self.evidence = evidence or {}


def default_backup_directory() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/TIM/backups/live"
    return Path("/var/backups/tim")


def utc_now() -> datetime:
    return datetime.now(UTC)


def stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def connection_parts(database_url: str) -> dict[str, str]:
    parsed = urlsplit(database_url)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.username or not parsed.path.strip("/"):
        raise BackupError("database URL is not a PostgreSQL URL")
    return {
        "host": parsed.hostname or "127.0.0.1",
        "port": str(parsed.port or 5432),
        "user": unquote(parsed.username),
        "password": unquote(parsed.password or ""),
        "database": unquote(parsed.path.strip("/")),
    }


def pg_env(parts: dict[str, str]) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update({"PGHOST": parts["host"], "PGPORT": parts["port"], "PGUSER": parts["user"]})
    if parts["password"]:
        env["PGPASSWORD"] = parts["password"]
    return env


def run_pg(command: list[str], parts: dict[str, str], *, timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(command, env=pg_env(parts), capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise BackupError(f"{Path(command[0]).name} timed out after {timeout:.0f} s") from exc
    except OSError as exc:
        raise BackupError(f"{Path(command[0]).name} could not run") from exc
    if result.returncode != 0:
        # stderr of the PostgreSQL tools never contains PGPASSWORD; keep only the tail.
        raise BackupError(f"{Path(command[0]).name} failed: {result.stderr.strip()[-300:]}")
    return result


# 04.12.2026 the dump took 33 min; on 05.12.2026 it hit the old 1 h limit under heavy load
# (ingestion_outbox 61 GB). A nightly oneshot can wait longer; a killed dump leaves no backup.
PG_DUMP_TIMEOUT_SECONDS = 4 * 3600


def dumps(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.iterdir() if DUMP_PATTERN.match(path.name))


def dump_time(path: Path) -> datetime:
    match = DUMP_PATTERN.match(path.name)
    if not match:
        raise BackupError(f"not a TIM dump: {path.name}")
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def remove_dump(path: Path) -> None:
    path.unlink()
    sidecar = path.with_name(path.name + ".sha256")
    if sidecar.exists():
        sidecar.unlink()


def prune(directory: Path, keep_days: int, now: datetime, keep_count: int | None = None) -> list[str]:
    """Delete TIM dumps older than keep_days or beyond the newest keep_count, but never the newest one."""
    removed: list[str] = []
    existing = dumps(directory)
    newest_first = list(reversed(existing))
    for rank, path in enumerate(newest_first):
        if rank == 0:
            continue
        too_old = now - dump_time(path) > timedelta(days=keep_days)
        too_many = keep_count is not None and rank >= keep_count
        if too_old or too_many:
            remove_dump(path)
            removed.append(path.name)
    return sorted(removed)


def free_bytes(directory: Path) -> int:
    return shutil.disk_usage(directory).free


def remove_stale_temporaries(directory: Path, now: datetime, prefix: str = ".tim_dump.") -> list[str]:
    """pg_dump runs killed hard (OOM, power loss) leave .tim_dump.* behind; the unit is a oneshot."""
    removed: list[str] = []
    for path in directory.iterdir():
        if path.name.startswith(prefix) and path.is_file() and not path.is_symlink():
            modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            if now - modified > STALE_TEMPORARY:
                path.unlink()
                removed.append(path.name)
    return sorted(removed)


def make_room(directory: Path, needed: int | None = None) -> tuple[list[str], int, int]:
    """Free space for the next dump by deleting the oldest dumps, keeping MIN_KEPT_BEFORE_DUMP.

    Returns (removed, needed, free). Raises BackupError before pg_dump starts when even that is
    not enough, so a full disk fails fast with a readable reason instead of an ENOSPC mid-dump.
    Without ``needed`` the requirement is estimated from the newest dump in ``directory``.
    """
    existing = dumps(directory)
    if needed is None:
        needed = int(existing[-1].stat().st_size * SPACE_FACTOR) if existing else 0
    removed: list[str] = []
    free = free_bytes(directory)
    while free < needed and len(existing) > MIN_KEPT_BEFORE_DUMP:
        oldest = existing.pop(0)
        remove_dump(oldest)
        removed.append(oldest.name)
        free = free_bytes(directory)
    if free < needed:
        raise BackupError(
            f"not enough space in {directory}: need about {needed // 2**20} MiB, free {free // 2**20} MiB, "
            f"{len(existing)} dumps kept"
        )
    return removed, needed, free


def backup(
    directory: Path,
    keep_days: int,
    parts: dict[str, str],
    *,
    keep_count: int | None = None,
    pg_dump: str = "pg_dump",
) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o750)
    started = utc_now()
    stale = remove_stale_temporaries(directory, started)
    made_room, needed, free = make_room(directory)
    target = directory / f"tim_{stamp(started)}.dump"
    descriptor, temporary = tempfile.mkstemp(prefix=".tim_dump.", dir=directory)
    os.close(descriptor)
    try:
        run_pg([pg_dump, "--format=custom", "--no-owner", "--file", temporary, parts["database"]], parts, timeout=PG_DUMP_TIMEOUT_SECONDS)
        os.chmod(temporary, 0o640)
        checksum = sha256_file(Path(temporary))
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    target.with_name(target.name + ".sha256").write_text(f"{checksum}  {target.name}\n", encoding="utf-8")
    return {
        "status": "PASS",
        "command": "backup",
        "started_at": started.isoformat(),
        "completed_at": utc_now().isoformat(),
        "dump": str(target),
        "bytes": target.stat().st_size,
        "sha256": checksum,
        "pruned": sorted(made_room + prune(directory, keep_days, utc_now(), keep_count)),
        "pruned_for_space": made_room,
        "removed_temporaries": stale,
        "space_needed_bytes": needed,
        "space_free_before_bytes": free,
        "trading_actions": 0,
    }


def verified_newest(directory: Path) -> tuple[Path, str]:
    existing = dumps(directory)
    if not existing:
        raise BackupError(f"no TIM dump in {directory}")
    newest = existing[-1]
    sidecar = newest.with_name(newest.name + ".sha256")
    if not sidecar.is_file():
        raise BackupError(f"checksum file missing for {newest.name}")
    expected = sidecar.read_text(encoding="utf-8").split()[0]
    actual = sha256_file(newest)
    if actual != expected:
        raise BackupError(f"checksum mismatch for {newest.name}")
    return newest, actual


def scratch_name(main_database: str, scratch: str) -> str:
    if scratch == main_database or not scratch.endswith("_restore_test") or not re.fullmatch(r"[a-z_][a-z0-9_]*", scratch):
        raise BackupError("scratch database must be a separate *_restore_test name")
    return scratch


def restore_space_check(parts: dict[str, str], storage_path: Path | None, *, psql: str = "psql") -> dict[str, Any]:
    """Check the operator-confirmed PostgreSQL filesystem, never the dump disk.

    storage_path must be on the filesystem holding PostgreSQL's data, indexes,
    and default temporary files. This local check cannot cover a remote server
    or a cluster using separate tablespace/WAL filesystems.
    """
    if storage_path is None or not storage_path.is_absolute() or not storage_path.is_dir():
        raise BackupError("restore requires --restore-storage-path on the PostgreSQL data filesystem")
    if parts["host"] not in {"localhost", "127.0.0.1", "::1"} and not parts["host"].startswith("/"):
        raise BackupError("restore space check requires a local PostgreSQL server")
    result = run_pg(
        [psql, "--no-psqlrc", "--tuples-only", "--no-align", "--dbname", parts["database"],
         "--command", "SELECT pg_database_size(current_database())"],
        parts, timeout=60,
    )
    try:
        database_bytes = int(result.stdout.strip())
    except ValueError as exc:
        raise BackupError("cannot determine expanded source database size") from exc
    if database_bytes <= 0:
        raise BackupError("expanded source database size must be positive")
    needed = database_bytes * RESTORE_SPACE_FACTOR + RESTORE_RESERVE_BYTES
    free = free_bytes(storage_path)
    evidence = {
        "storage_path": str(storage_path.resolve()),
        "source_database_bytes": database_bytes,
        "space_needed_bytes": needed,
        "space_free_before_bytes": free,
        "reserve_bytes": RESTORE_RESERVE_BYTES,
        "estimate_factor": RESTORE_SPACE_FACTOR,
        "status": "PASS" if free >= needed else "FAIL",
    }
    if free < needed:
        raise BackupError(
            f"not enough restore space on {storage_path}: need {needed // 2**20} MiB "
            f"including live reserve, free {free // 2**20} MiB; no scratch database created",
            evidence={"restore_space": evidence},
        )
    return evidence


async def count_rows(database_url: str, cutoffs: dict[str, datetime | None] | None) -> dict[str, dict[str, Any]]:
    import asyncpg

    connection = await asyncpg.connect(database_url, timeout=10, command_timeout=600)
    try:
        result: dict[str, dict[str, Any]] = {}
        for table, column in COMPARED_TABLES:
            if cutoffs is None:
                newest = await connection.fetchval(f"SELECT max({column}) FROM {table}")
            else:
                newest = cutoffs.get(table)
            count = 0
            if newest is not None:
                count = await connection.fetchval(f"SELECT count(*) FROM {table} WHERE {column} <= $1", newest)
            result[table] = {"cutoff": newest, "rows": int(count)}
        return result
    finally:
        await connection.close()


def with_database(database_url: str, database: str) -> str:
    parsed = urlsplit(database_url)
    return parsed._replace(path="/" + database).geturl()


def compare(restored: dict[str, dict[str, Any]], live: dict[str, dict[str, Any]]) -> dict[str, Any]:
    tables = {}
    for table, _ in COMPARED_TABLES:
        tables[table] = {
            "cutoff": restored[table]["cutoff"].isoformat() if restored[table]["cutoff"] else None,
            "restored_rows": restored[table]["rows"],
            "live_rows": live[table]["rows"],
            "match": restored[table]["rows"] == live[table]["rows"],
            # rows backfilled into the past after the dump; fewer live rows than restored is a loss
            "backfilled_after_dump": live[table]["rows"] - restored[table]["rows"],
        }
    empty = all(entry["restored_rows"] == 0 for entry in tables.values())
    passed = all(entry["backfilled_after_dump"] >= 0 for entry in tables.values()) and not empty
    return {"status": "PASS" if passed else "FAIL", "tables": tables, "empty_restore": empty}


def restore_test(
    directory: Path,
    scratch: str,
    database_url: str,
    parts: dict[str, str],
    *,
    tools: dict[str, str] | None = None,
    storage_path: Path | None = None,
    tablespace: str | None = None,
) -> dict[str, Any]:
    tools = {"dropdb": "dropdb", "createdb": "createdb", "pg_restore": "pg_restore", "psql": "psql", **(tools or {})}
    scratch = scratch_name(parts["database"], scratch)
    space = restore_space_check(parts, storage_path, psql=tools["psql"])
    dump, checksum = verified_newest(directory)
    # dropdb/createdb connect to a maintenance database first; pg_hba.conf on the Mac admits the
    # TIM role only to its own database, so template1/postgres would be rejected (B3, 26.10.2026).
    maintenance = ["--maintenance-db", parts["database"]]
    try:
        run_pg([tools["dropdb"], "--if-exists", *maintenance, scratch], parts, timeout=300)
        # A dedicated scratch tablespace keeps the restored copy off the live data filesystem;
        # storage_path must then be the tablespace's filesystem.
        placement = ["--tablespace", tablespace] if tablespace else []
        run_pg([tools["createdb"], *maintenance, *placement, scratch], parts, timeout=300)
    except BackupError as exc:
        exc.evidence["restore_space"] = space
        raise
    try:
        run_pg([tools["pg_restore"], "--no-owner", "--exit-on-error", "--dbname", scratch, str(dump)], parts, timeout=7200)
        restored = asyncio.run(count_rows(with_database(database_url, scratch), None))
        live = asyncio.run(count_rows(database_url, {table: entry["cutoff"] for table, entry in restored.items()}))
    except BackupError as exc:
        exc.evidence["restore_space"] = space
        raise
    finally:
        run_pg([tools["dropdb"], "--if-exists", *maintenance, scratch], parts, timeout=300)
    result = compare(restored, live)
    return {
        **result,
        "command": "restore-test",
        "completed_at": utc_now().isoformat(),
        "dump": str(dump),
        "dump_sha256": checksum,
        "scratch_database_dropped": True,
        "restore_space": space,
        "trading_actions": 0,
    }


def device_of(path: Path) -> int:
    return os.stat(path).st_dev


def mount_point(path: Path) -> Path:
    """Nearest existing ancestor of ``path`` that is a mount point."""
    current = path
    while not current.exists():
        if current.parent == current:
            break
        current = current.parent
    current = current.resolve()
    while not os.path.ismount(current) and current.parent != current:
        current = current.parent
    return current


def volume_check(target: Path, source: Path, *, diskutil: str | None = None) -> dict[str, Any]:
    """Refuse a mirror target that lives on the system disk or on the volume holding the source dumps.

    The nearest mount point of ``target`` must be a separate volume from ``/`` and from ``source``.
    With ``diskutil`` (macOS) the volume must also report an external or removable device, so an
    APFS volume carved out of the internal disk is rejected as well. Absent SSD: the mount point
    collapses to /Volumes or / and the check fails before anything is written.
    """
    if not target.is_absolute():
        raise BackupError("mirror target must be an absolute path")
    mount = mount_point(target)
    evidence: dict[str, Any] = {"target": str(target), "mount_point": str(mount), "external": None}
    system_devices = {device_of(Path("/"))}
    if source.exists():
        system_devices.add(device_of(source))
    if mount == Path("/") or device_of(mount) in system_devices:
        raise BackupError(
            f"mirror target {target} is not on a separate mounted volume (mount point {mount}); "
            "attach the backup SSD first, nothing was written",
            evidence={"volume": evidence},
        )
    if diskutil:
        try:
            result = subprocess.run([diskutil, "info", "-plist", str(mount)], capture_output=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BackupError("diskutil could not run", evidence={"volume": evidence}) from exc
        if result.returncode != 0:
            raise BackupError(f"diskutil failed for {mount}", evidence={"volume": evidence})
        import plistlib

        try:
            info = plistlib.loads(result.stdout)
        except Exception as exc:  # noqa: BLE001 - any malformed plist is a hard stop
            raise BackupError("diskutil output is not a plist", evidence={"volume": evidence}) from exc
        external = bool(info.get("RemovableMediaOrExternalDevice")) or info.get("Internal") is False
        evidence["external"] = external
        evidence["encrypted"] = info.get("Encrypted")
        evidence["file_system"] = info.get("FilesystemName") or info.get("FilesystemType")
        if not external:
            raise BackupError(f"mirror volume {mount} is an internal disk, not an external SSD",
                              evidence={"volume": evidence})
    return evidence


def mirror(
    directory: Path,
    target: Path,
    keep_days: int,
    *,
    keep_count: int | None = None,
    diskutil: str | None = None,
) -> dict[str, Any]:
    """Copy the newest verified dump to ``target`` on a separate volume and verify the copy."""
    started = utc_now()
    volume = volume_check(target, directory, diskutil=diskutil)
    dump, checksum = verified_newest(directory)
    target.mkdir(parents=True, exist_ok=True, mode=0o750)
    stale = remove_stale_temporaries(target, started, prefix=".tim_mirror.")
    copy = target / dump.name
    sidecar = copy.with_name(copy.name + ".sha256")
    copied = False
    made_room: list[str] = []
    needed = 0
    free = free_bytes(target)
    if copy.is_file() and sidecar.is_file() and sha256_file(copy) == checksum:
        pass  # already mirrored and intact
    else:
        if copy.exists():
            remove_dump(copy)
        needed = int(dump.stat().st_size * SPACE_FACTOR)
        made_room, needed, free = make_room(target, needed)
        descriptor, temporary = tempfile.mkstemp(prefix=".tim_mirror.", dir=target)
        os.close(descriptor)
        try:
            shutil.copyfile(dump, temporary)
            os.chmod(temporary, 0o640)
            actual = sha256_file(Path(temporary))
            if actual != checksum:
                raise BackupError(f"mirror copy of {dump.name} does not match the source checksum")
            os.replace(temporary, copy)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        sidecar.write_text(f"{checksum}  {copy.name}\n", encoding="utf-8")
        copied = True
    return {
        "status": "PASS",
        "command": "mirror",
        "started_at": started.isoformat(),
        "completed_at": utc_now().isoformat(),
        "source": str(dump),
        "mirrored": str(copy),
        "bytes": copy.stat().st_size,
        "sha256": checksum,
        "copied": copied,
        "pruned": sorted(made_room + prune(target, keep_days, utc_now(), keep_count)),
        "pruned_for_space": made_room,
        "removed_temporaries": stale,
        "space_needed_bytes": needed,
        "space_free_before_bytes": free,
        "volume": volume,
        "trading_actions": 0,
    }


def options_raw_root(home: Path | None = None) -> Path:
    """Raw root of ``src.options_gamma.recorder`` (same rule as its ``default_dir``). Not imported from there: that
    module pulls in the dashboard and its settings, which the files backup must not need."""
    env = os.environ.get("TIM_OPTIONS_DATA_DIR")
    return Path(env) if env else (home or Path.home()) / "Library/Application Support/TIM/research-lab/options/raw"


# Further folders of a recorder, relative to home (P34): the running recorders were started with these ``--root``
# folders, not with the ~/TIM-research ones their run commands document. Only these folders, never Documents itself.
RECORDER_ALTERNATES = {
    "depth": "Documents/TIM/orderbook/binance",
    "bitunix": "Documents/TIM/bitunix-check/rec",
    "options_flow": "Documents/TIM/options-flow/rec",
}
# Recorders moved to the hidden service account tim-gate (15.12.2026) write below /Users/Shared/TIM-daten, beside the
# homes (home.parent / "Shared"), so the backup still finds them while it runs as uzi61. Relative to that folder.
SHARED_RECORDERS = {
    "options_flow": "options-flow/rec",
    "bitunix": "bitunix/rec",
    "depth": "orderbook/binance",
}
SHARED_DATA_DIR = "Shared/TIM-daten"


def shared_data_root(home: Path) -> Path:
    """Folder of the tim-gate recorders: ``TIM_SHARED_DATA_DIR`` or ``<home>/../Shared/TIM-daten``."""
    env = os.environ.get("TIM_SHARED_DATA_DIR")
    return Path(env) if env else home.parent / SHARED_DATA_DIR


# More recorder folders without a code change: "name=/absolute/folder" entries separated by os.pathsep.
RECORDER_ROOTS_ENV = "TIM_RECORDER_ROOTS"
# Archive name "group@variant": every variant is copied; a group is missing when none of its folders exists.
VARIANT = "@"
# Never archived, whatever folder they sit in: a recorder folder holds market data, not secrets.
SECRET_NAMES = (".env",)
SECRET_SUFFIXES = (".key", ".pem", ".p12", ".pfx")


def _configured_roots(home: Path) -> dict[str, Path]:
    """``TIM_RECORDER_ROOTS`` as archive names; fails closed on anything that would copy a whole home or Documents.

    Checked on the resolved path (".." and symlinks, critique P34-K): never /, a home, a parent of them, ~/.ssh or
    ~/Library; below ~/Documents only the recorder folders of ``RECORDER_ALTERNATES`` (Documents/TIM/orderbook,
    options-flow, bitunix-check) or a folder inside them, never Documents/TIM/keys or another sibling (P34-H)."""
    roots: dict[str, Path] = {}
    entries = [item for item in os.environ.get(RECORDER_ROOTS_ENV, "").split(os.pathsep) if item.strip()]
    home = home.resolve()
    documents = home / "Documents"
    recorder_folders = {home / Path(rel).parts[0] / Path(rel).parts[1] / Path(rel).parts[2]
                        for rel in RECORDER_ALTERNATES.values()}  # ~/Documents/TIM/<recorder>
    for index, entry in enumerate(entries, start=1):
        name, separator, raw = entry.partition("=")
        name, path = name.strip(), Path(raw.strip()).expanduser()
        if not separator or not name or VARIANT in name or not path.is_absolute():
            raise BackupError(f"{RECORDER_ROOTS_ENV}: entry {index} must be name=/absolute/folder")
        path = path.resolve()
        inside = lambda folder: path == folder or folder in path.parents  # noqa: E731
        whole = path == Path("/") or path in home.parents or path == home
        secret = inside(home / ".ssh") or inside(home / "Library")
        documents_too_wide = inside(documents) and not any(inside(folder) for folder in recorder_folders)
        if whole or secret or documents_too_wide:
            raise BackupError(f"{RECORDER_ROOTS_ENV}: entry {index} names a folder that must not be copied")
        roots[f"{name}{VARIANT}env{index}"] = path
    return roots


def own_data_sources(root: Path = ROOT, home: Path | None = None) -> dict[str, Path]:
    """Archive name -> folder of TIM's own collected data. Missing folders are reported by ``files_backup``.

    The recorder raw roots are the ones their run commands document (``--root ~/TIM-research/...``), the options
    recorder's default, the folders the running recorders really use (``RECORDER_ALTERNATES``, P34) and any folder
    named in ``TIM_RECORDER_ROOTS``."""
    from src.research_lab.liquidations.store import data_root

    home = home or Path.home()
    return {
        "perp_flow": root / "data/perp_flow",
        "options": root / "data/options",
        # small files no table holds (basis report 22.12.2026): journals, Bybit flow, macro, news, study results
        **{name: root / "data" / name for name in ("journal", "bybit_flow", "macro", "news", "research", "hermes")},
        # receipts of repaired candles, the only way back; the folder appears with the first repair
        **({"candle_audit": root / "data/candle_audit"} if (root / "data/candle_audit").is_dir() else {}),
        # order book weight, no exchange hands it out again (28.12.2026); the folder appears with the first reading
        **({"monkey_bands": root / "data/monkey_bands"} if (root / "data/monkey_bands").is_dir() else {}),
        "liquidations": data_root(),
        "depth": home / "TIM-research/depth",
        "bitunix": home / "TIM-research/bitunix",
        "options_flow": home / "TIM-research/options-flow",
        "options_raw": options_raw_root(home),
        # git bundle of the Mac code kept outside git (~/TIM-mac-code/auffrischen.sh writes it here)
        "mac_code": home / "TIM-mac-code-sicherung",
        **{f"{name}{VARIANT}documents": home / rel for name, rel in RECORDER_ALTERNATES.items()},
        **{f"{name}{VARIANT}shared": shared_data_root(home) / rel for name, rel in SHARED_RECORDERS.items()},
        **_configured_roots(home),
    }


def is_recorder(name: str) -> bool:
    """Recorder raw folders (growing day files) go to ``recorder_copy``, not into the daily full archive (P34-I)."""
    group = name.split(VARIANT)[0]
    return group in RECORDER_ALTERNATES or group in SHARED_RECORDERS or f"{VARIANT}env" in name


def _missing(sources: dict[str, Path], filled: set[str]) -> dict[str, list[str]]:
    """Groups ("depth" with "depth@documents" ...) none of whose folders holds a file, with every folder tried."""
    groups: dict[str, list[str]] = {}
    for name in sources:
        groups.setdefault(name.split(VARIANT)[0], []).append(name)
    return {group: sorted(str(sources[name]) for name in names if name not in filled)
            for group, names in sorted(groups.items()) if not any(name in filled for name in names)}


def _secret_like(path: Path) -> bool:
    return path.name.startswith(SECRET_NAMES) or path.name.lower().endswith(SECRET_SUFFIXES)


def tree_size(folder: Path) -> tuple[int, int]:
    """Files and bytes ``_add_tree`` would take from ``folder`` (same skip rules)."""
    files = size = 0
    for path in folder.rglob("*"):
        if path.name.endswith((".tmp", ".lock")) or _secret_like(path) or path.is_symlink() or not path.is_file():
            continue
        try:
            size += path.stat().st_size
        except FileNotFoundError:
            continue
        files += 1
    return files, size


def files_archives(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(path for path in directory.iterdir() if FILES_PATTERN.match(path.name))


def _add_tree(archive: Any, folder: Path, arcname: str) -> int:
    """Add the regular files below ``folder``; temporaries, locks and files that vanish meanwhile are skipped.

    Each file is copied first (large ones to a temporary file): some writers shorten a file in place, and ``tarfile`` breaks off the whole archive
    when a file ends before the size it saw at the start."""
    import tarfile

    added = 0
    for path in sorted(folder.rglob("*")):
        if path.name.endswith((".tmp", ".lock")) or _secret_like(path) or path.is_symlink() or not path.is_file():
            continue
        try:
            entry = archive.gettarinfo(path, arcname=f"{arcname}/{path.relative_to(folder).as_posix()}")
            source = path.open("rb")
        except FileNotFoundError:
            continue  # replaced by its collector between listing and reading
        with source, tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024) as content:
            shutil.copyfileobj(source, content)
            entry.type, entry.linkname, entry.size = tarfile.REGTYPE, "", content.tell()
            content.seek(0)
            archive.addfile(entry, content)
        added += 1
    return added


def files_backup(
    directory: Path,
    sources: dict[str, Path],
    *,
    keep_count: int = FILES_KEEP_COUNT,
    mirror_target: Path | None = None,
    diskutil: str | None = None,
) -> dict[str, Any]:
    """tar.gz of the own-data folders next to the dumps, sha256 beside it, keep the newest ``keep_count``.

    The collectors keep writing while this runs; a day file caught mid-write is complete again in
    the next day's copy. The newest copy also goes to ``mirror_target`` when that external volume
    is mounted; without it the report says ``mirror: false`` instead of failing.
    """
    import tarfile

    directory.mkdir(parents=True, exist_ok=True, mode=0o750)
    started = utc_now()
    stale = remove_stale_temporaries(directory, started, prefix=".tim_files.")
    included = {name: str(path) for name, path in sources.items() if path.is_dir()}
    if not included:
        raise BackupError("no own-data folder found", evidence={"sources": {k: str(v) for k, v in sources.items()}})
    sizes = {name: tree_size(Path(path)) for name, path in included.items()}
    # A folder without a single file counts as missing too (critique P34-K: e.g. no macOS access for the job).
    # P34: a source none of whose folders holds a file is named, not skipped silently, and turns the report to WARN.
    missing = _missing(sources, {name for name, (count, _) in sizes.items() if count > 0})
    raw_bytes = sum(size for _, size in sizes.values())
    # The raw recorder trees are large and mostly gzip already: never start an archive that could fill the disk
    # the database dumps and the recorders share; the report says why instead.
    needed, free = int(raw_bytes * SPACE_FACTOR), free_bytes(directory)
    if free < needed:
        raise BackupError("not enough free space for the files archive",
                          evidence={"space_needed_bytes": needed, "space_free_bytes": free,
                                    "bytes": {name: size for name, (_, size) in sizes.items()}})
    target = directory / f"tim_files_{stamp(started)}.tar.gz"
    descriptor, temporary = tempfile.mkstemp(prefix=".tim_files.", dir=directory)
    os.close(descriptor)
    try:
        with tarfile.open(temporary, "w:gz") as archive:
            counts = {name: _add_tree(archive, Path(path), name) for name, path in included.items()}
        os.chmod(temporary, 0o640)
        checksum = sha256_file(Path(temporary))
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    target.with_name(target.name + ".sha256").write_text(f"{checksum}  {target.name}\n", encoding="utf-8")
    pruned = []
    for old in files_archives(directory)[:-keep_count]:
        remove_dump(old)
        pruned.append(old.name)
    mirrored: Any = False
    mirror_reason = "mirror volume not mounted"
    if mirror_target is not None:
        try:
            volume_check(mirror_target, directory, diskutil=diskutil)
            mirror_target.mkdir(parents=True, exist_ok=True, mode=0o750)
            copy = mirror_target / target.name
            shutil.copyfile(target, copy)
            if sha256_file(copy) != checksum:
                copy.unlink()
                raise BackupError(f"mirror copy of {target.name} does not match")
            copy.with_name(copy.name + ".sha256").write_text(f"{checksum}  {copy.name}\n", encoding="utf-8")
            for old in files_archives(mirror_target)[:-keep_count]:
                remove_dump(old)
            mirrored, mirror_reason = str(copy), ""
        except BackupError as exc:
            mirror_reason = str(exc)[:300]
    return {
        "status": "WARN" if missing else "PASS",
        **({"reason": "missing or empty source: " + ", ".join(missing)} if missing else {}),
        "missing_sources": missing,
        "command": "files",
        "started_at": started.isoformat(),
        "completed_at": utc_now().isoformat(),
        "archive": str(target),
        "bytes": target.stat().st_size,
        "sha256": checksum,
        "sources": included,
        "files": counts,
        "source_bytes": {name: size for name, (_, size) in sizes.items()},
        "space_needed_bytes": needed,
        "space_free_before_bytes": free,
        "pruned": pruned,
        "removed_temporaries": stale,
        "mirror": mirrored,
        "mirror_reason": mirror_reason,
        "trading_actions": 0,
    }


def _copy_once(source: Path, destination: Path) -> str:
    """Copy ``source`` to a new ``destination`` and return its sha256; an existing destination is never replaced."""
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    descriptor, temporary = tempfile.mkstemp(prefix=".tim_rec.", dir=destination.parent)
    digest = hashlib.sha256()
    try:
        with os.fdopen(descriptor, "wb") as out, source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())  # the index must never name a copy that is not on the disk (critique P34-4)
        os.chmod(temporary, 0o640)
        os.link(temporary, destination)  # fails if the destination appeared meanwhile: never overwrite
    finally:
        os.unlink(temporary)
    return digest.hexdigest()


def recorder_copy(target: Path, sources: dict[str, Path], *, now: datetime | None = None) -> dict[str, Any]:
    """Copy every closed recorder day file once to ``target/<source>/<relative path>`` (P34-I).

    A day file is closed when the date in its name is before today (UTC); today's file, status files and undated
    files stay out. A file already in the copy with the same size and sha256 is skipped (the index spares hashing it
    again); a different file there is never overwritten but reported as a conflict. Nothing is ever deleted.
    On Sundays every indexed copy is hashed again against the index; a damaged copy is reported, never touched."""
    now = now or utc_now()
    started = utc_now()
    verify = now.astimezone(UTC).weekday() == 6  # weekly: cheap on weekdays, still finds a silently damaged copy
    target.mkdir(parents=True, exist_ok=True, mode=0o750)
    index_path = target / RECORDER_INDEX
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        index = {}
    plan: list[tuple[str, Path, Path, str]] = []
    report: dict[str, dict[str, Any]] = {}
    filled: set[str] = set()
    for name, folder in sources.items():
        entry = report[name] = {"path": str(folder), "copied": 0, "present": 0, "open_or_undated": 0,
                                "conflicts": [], "damaged": [], "bytes_copied": 0}
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if path.name.endswith((".tmp", ".lock")) or _secret_like(path) or path.is_symlink() or not path.is_file():
                continue
            filled.add(name)
            day = DAY_IN_NAME.search(path.name)
            if not day or day.group(1) >= now.astimezone(UTC).strftime("%Y-%m-%d"):
                entry["open_or_undated"] += 1
                continue
            relative = path.relative_to(folder).as_posix()
            destination, key = target / name / relative, f"{name}/{relative}"
            if not destination.exists():
                plan.append((name, path, destination, key))
                continue
            size = path.stat().st_size
            known = index.get(key)
            if known and known.get("size") == size == destination.stat().st_size:
                if verify:  # the result is remembered, so a damage found on Sunday stays reported (critique P34-5)
                    known["damaged"] = sha256_file(destination) != known.get("sha256")
                if known.get("damaged"):
                    entry["damaged"].append(relative)
                    continue
                entry["present"] += 1
            elif size == destination.stat().st_size and sha256_file(path) == sha256_file(destination):
                index[key] = {"size": size, "sha256": sha256_file(destination)}
                entry["present"] += 1
            else:
                entry["conflicts"].append(relative)
    needed = int(sum(path.stat().st_size for _, path, _, _ in plan) * 1.05)
    free = free_bytes(target)
    if plan and free < needed:
        raise BackupError("not enough free space for the recorder day files",
                          evidence={"space_needed_bytes": needed, "space_free_bytes": free, "files_to_copy": len(plan)})
    for name, path, destination, key in plan:
        try:
            checksum = _copy_once(path, destination)
        except FileExistsError:
            report[name]["conflicts"].append(key.split("/", 1)[1])
            continue
        size = destination.stat().st_size
        index[key] = {"size": size, "sha256": checksum}
        report[name]["copied"] += 1
        report[name]["bytes_copied"] += size
    atomic_json(index_path, index)
    missing = _missing(sources, filled)
    conflicts = [name for name, entry in report.items() if entry["conflicts"]]
    damaged = [name for name, entry in report.items() if entry["damaged"]]
    reasons = ([f"missing or empty source: {', '.join(missing)}"] if missing else []) + (
        [f"conflicting copies (not overwritten): {', '.join(conflicts)}"] if conflicts else []) + (
        [f"damaged copies (checksum differs from the index): {', '.join(damaged)}"] if damaged else [])
    return {
        "status": "WARN" if reasons else "PASS",
        **({"reason": "; ".join(reasons)} if reasons else {}),
        "command": "recorders",
        "started_at": started.isoformat(),
        "completed_at": utc_now().isoformat(),
        "target": str(target),
        "sources": report,
        "missing_sources": missing,
        "space_needed_bytes": needed,
        "space_free_before_bytes": free,
        "verified": verify,
        "trading_actions": 0,
    }


def run_recorder_copy(directory: Path) -> dict[str, Any]:
    """``recorder_copy`` after the archive, at low priority, with its report written; never raises."""
    try:
        try:
            os.nice(10)  # the recorders and TIM keep running on the same Mac
        except OSError:
            pass
        sources = {name: path for name, path in own_data_sources().items() if is_recorder(name)}
        payload = recorder_copy(directory / RECORDER_COPY_DIR, sources)
    except Exception as exc:  # noqa: BLE001 - leave evidence, never stop the caller
        payload = {"status": "FAIL", "command": "recorders", "reason": f"{type(exc).__name__}: {exc}"[:500],
                   "completed_at": utc_now().isoformat(), "trading_actions": 0}
        if isinstance(exc, BackupError):
            payload.update(exc.evidence)
    atomic_json(RECORDER_REPORT_PATH, payload)
    return payload


def run_files(directory: Path, target: Path | None, no_diskutil: bool) -> dict[str, Any]:
    """``files_backup`` with its report written; never raises (the DB backup must not depend on it).

    The recorder raw folders are left to ``run_recorder_copy`` (P34-I): 7 full copies of them would fill the disk."""
    try:
        diskutil = None if no_diskutil or sys.platform != "darwin" else shutil.which("diskutil")
        sources = {name: path for name, path in own_data_sources().items() if not is_recorder(name)}
        payload = files_backup(directory, sources, mirror_target=target, diskutil=diskutil)
    except Exception as exc:  # noqa: BLE001 - leave evidence, never stop the caller
        payload = {"status": "FAIL", "command": "files", "reason": f"{type(exc).__name__}: {exc}"[:500],
                   "completed_at": utc_now().isoformat(), "trading_actions": 0}
        if isinstance(exc, BackupError):
            payload.update(exc.evidence)
    atomic_json(FILES_REPORT_PATH, payload)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TIM PostgreSQL backup and restore test (OBSERVE only)")
    parser.add_argument("command", choices=("backup", "restore-test", "mirror", "files"))
    parser.add_argument("--dir", type=Path, default=default_backup_directory())
    parser.add_argument("--keep-days", type=int, default=14)
    parser.add_argument("--keep-count", type=int, default=None,
                        help="keep at most this many dumps (the newest is always kept)")
    parser.add_argument("--scratch-db", default="tim_restore_test")
    parser.add_argument("--restore-storage-path", type=Path,
                        help="operator-confirmed local filesystem holding PostgreSQL data, indexes and temp files")
    parser.add_argument("--restore-tablespace", default=None,
                        help="restore-test: create the scratch database in this tablespace; "
                             "--restore-storage-path must then point at its filesystem")
    parser.add_argument("--target", type=Path, default=DEFAULT_MIRROR_TARGET,
                        help="mirror: folder on the external backup volume (default /Volumes/TIM-Backup/live)")
    parser.add_argument("--no-diskutil", action="store_true",
                        help="mirror: skip the external-device check via diskutil (tests, Linux)")
    args = parser.parse_args(argv)
    if args.keep_count is not None and args.keep_count < 1:
        parser.error("--keep-count must be at least 1")
    if args.command == "files":
        payload = run_files(args.dir, args.target, args.no_diskutil)
        recorders = run_recorder_copy(args.dir)
        payload = {**payload, "recorders": {"status": recorders["status"], "report": str(RECORDER_REPORT_PATH)}}
        print(json.dumps(payload, indent=2, sort_keys=True))
        # WARN: the copy exists, a source is missing. A failed recorder copy fails the run too (critique P34-4).
        return 0 if payload["status"] in {"PASS", "WARN"} and recorders["status"] in {"PASS", "WARN"} else 2
    report_path = {"backup": BACKUP_REPORT_PATH, "restore-test": REPORT_PATH, "mirror": MIRROR_REPORT_PATH}[args.command]
    try:
        if args.command == "mirror":
            # No database access: the mirror reads finished dumps only and needs no secret.
            diskutil = None if args.no_diskutil or sys.platform != "darwin" else shutil.which("diskutil")
            payload = mirror(args.dir, args.target, args.keep_days, keep_count=args.keep_count, diskutil=diskutil)
        else:
            from config.settings import settings

            database_url = settings.database_url
            parts = connection_parts(database_url)
            if args.command == "backup":
                payload = backup(args.dir, args.keep_days, parts, keep_count=args.keep_count)
            else:
                payload = restore_test(args.dir, args.scratch_db, database_url, parts,
                                       storage_path=args.restore_storage_path,
                                       tablespace=args.restore_tablespace)
    except Exception as exc:  # fail closed and leave evidence, never a secret
        payload = {"status": "FAIL", "command": args.command, "reason": f"{type(exc).__name__}: {exc}"[:500],
                   "completed_at": utc_now().isoformat(), "trading_actions": 0}
        if isinstance(exc, BackupError):
            payload.update(exc.evidence)
    atomic_json(report_path, payload)
    if args.command == "backup":
        # The daily job also copies TIM's own collected data; its result has its own report.
        files = run_files(args.dir, args.target, args.no_diskutil)
        recorders = run_recorder_copy(args.dir)  # after the archive, at low priority (P34-I)
        payload = {**payload, "files": {"status": files["status"], "report": str(FILES_REPORT_PATH)},
                   "recorders": {"status": recorders["status"], "report": str(RECORDER_REPORT_PATH)}}
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if payload["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
