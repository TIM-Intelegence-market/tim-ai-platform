"""Candle audit: candles are repaired only from minutes whose trade IDs prove them complete."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone

from zoneinfo import ZoneInfo

import asyncpg
import pytest
import pytest_asyncio

from src.data_ingestion import candle_audit
from src.data_ingestion.candle_audit import DAY, MINUTE, audit_day, build_parents, proven_minutes, undo
from src.database.connection import Database

SYMBOL = "CANDLEAUDIT"
START = datetime(2026, 11, 3, tzinfo=timezone.utc)


def row(index: int, first: int, last: int, count: int | None = None) -> dict:
    return {"open_time": START + index * MINUTE, "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0,
            "volume": 2.0, "trade_count": last - first + 1 if count is None else count, "first_id": first, "last_id": last}


def chain(count: int) -> list[dict]:
    return [row(i, 10 + 2 * i, 11 + 2 * i) for i in range(-1, count + 1)]


def test_only_minutes_without_a_hole_in_the_trade_ids_count_as_proven() -> None:
    assert len(proven_minutes(SYMBOL, chain(10), START, START + 10 * MINUTE)) == 10
    inside = chain(10)
    inside[4]["trade_count"] = 1
    assert START + 3 * MINUTE not in proven_minutes(SYMBOL, inside, START, START + 10 * MINUTE)
    # A hole between two minutes leaves both open: the missing trade may belong to either.
    between = chain(10)
    between[4].update(first_id=17, trade_count=1)
    assert len(proven_minutes(SYMBOL, between, START, START + 10 * MINUTE)) == 8
    # A minute without any trade row takes both neighbours with it.
    assert len(proven_minutes(SYMBOL, [r for i, r in enumerate(chain(10)) if i != 4], START, START + 10 * MINUTE)) == 7


def test_parents_need_every_minute() -> None:
    minutes = proven_minutes(SYMBOL, chain(1440), START, START + DAY)
    parents = build_parents(minutes, START)
    assert len(parents) == 288 + 96 + 24 + 6 + 1
    assert parents[-1].trade_count == 2880 and parents[-1].volume == 2880.0
    del minutes[START + 7 * MINUTE]
    kept = {(c.timeframe, c.open_time) for c in build_parents(minutes, START)}
    assert len(kept) == 415 - 5 and ("5m", START + 5 * MINUTE) not in kept


DATABASE_URL = os.getenv("TIM_DURABLE_TEST_DATABASE_URL")
database_only = pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")


@pytest_asyncio.fixture
async def connection():
    database = Database(DATABASE_URL, min_size=1, max_size=1)
    await database.connect()
    await database.initialize_schema()
    async with database.acquire() as con:
        await con.execute("DELETE FROM candles WHERE symbol=$1", SYMBOL)
        await con.execute("DELETE FROM agg_trades WHERE symbol=$1", SYMBOL)
        await con.execute(
            """INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source)
               SELECT $1, 1000+i, $2::timestamptz + (i-3)*interval '30 seconds', 100+(i%7), 0.1, false, 'BINANCE_SPOT_AGGTRADE'
               FROM generate_series(0, 2886) i""", SYMBOL, START)
        yield con
        await con.execute("DELETE FROM candles WHERE symbol=$1", SYMBOL)
        await con.execute("DELETE FROM agg_trades WHERE symbol=$1", SYMBOL)
    await database.close()


@database_only
@pytest.mark.asyncio
async def test_dry_run_writes_nothing_then_apply_repairs_and_a_second_run_is_clean(connection, tmp_path) -> None:
    dry = await audit_day(connection, SYMBOL, START, apply=False, receipts=tmp_path)
    assert dry["missing"] == {"1m": 1440, "5m": 288, "15m": 96, "1h": 24, "4h": 6, "1d": 1}
    assert dry["applied"] == 0 and not list(tmp_path.iterdir())
    assert await connection.fetchval("SELECT count(*) FROM candles WHERE symbol=$1", SYMBOL) == 0

    assert (await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path))["applied"] == 1855
    again = await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    assert again["missing"] == again["wrong"] == {} and again["applied"] == 0 and again["conflicts"] == []


@database_only
@pytest.mark.asyncio
async def test_a_late_trade_minute_is_corrected_and_the_old_row_kept_in_the_receipt(connection, tmp_path) -> None:
    await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path / "first")
    late = START + 61 * MINUTE
    await connection.execute(
        "UPDATE candles SET volume=0.1, trade_count=1 WHERE symbol=$1 AND timeframe='1m' AND open_time=$2", SYMBOL, late)
    await connection.execute("DELETE FROM candles WHERE symbol=$1 AND timeframe='1d'", SYMBOL)
    await connection.execute(
        "UPDATE candles SET trade_count=9999 WHERE symbol=$1 AND timeframe='4h' AND open_time=$2", SYMBOL, START)
    report = await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path / "second")
    assert report["wrong"] == {"1m": 1} and report["missing"] == {"1d": 1}
    assert report["conflicts"] == [["4h", START.isoformat()]]
    receipt = json.loads(next((tmp_path / "second").iterdir()).read_text())
    assert [old["trade_count"] for old in receipt["replaced"]] == [1] and [new["timeframe"] for new in receipt["written"]] == ["1m", "1d"]


@database_only
@pytest.mark.asyncio
async def test_a_missing_raw_trade_leaves_its_minutes_and_parents_alone(connection, tmp_path) -> None:
    await connection.execute("DELETE FROM agg_trades WHERE symbol=$1 AND aggregate_trade_id=1500", SYMBOL)
    report = await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    assert 1 <= report["unproven_minutes"] <= 2
    assert "1d" not in report["missing"] and report["missing"]["1h"] == 23


@database_only
@pytest.mark.asyncio
async def test_a_conflicting_minute_never_reaches_its_parents(connection, tmp_path) -> None:
    await connection.execute(
        """INSERT INTO candles (symbol, timeframe, open_time, close_time, open, high, low, close, volume, trade_count, closed)
           VALUES ($1, '1m', $2, $2::timestamptz + interval '1 minute', 100, 106, 100, 101, 1, 9999, true)""", SYMBOL, START)
    report = await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    assert report["conflicts"] == [["1m", START.isoformat()]]
    assert report["missing"] == {"1m": 1439, "5m": 287, "15m": 95, "1h": 23, "4h": 5}


@database_only
@pytest.mark.asyncio
async def test_a_failed_repair_leaves_no_valid_receipt(connection, tmp_path, monkeypatch) -> None:
    async def fail(*_args) -> None:
        raise RuntimeError("database gone")
    monkeypatch.setattr("src.data_ingestion.candle_audit.add", fail)
    with pytest.raises(RuntimeError):
        await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    assert [path.suffix for path in tmp_path.iterdir()] == [".failed"]


async def table(connection) -> list[tuple]:
    return [tuple(row) for row in await connection.fetch(
        "SELECT * FROM candles WHERE symbol=$1 ORDER BY timeframe, open_time", SYMBOL)]


@database_only
@pytest.mark.asyncio
async def test_undo_restores_exactly_the_old_candles(connection, tmp_path) -> None:
    await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path / "first")
    await connection.execute(
        "UPDATE candles SET volume=0.1, trade_count=1 WHERE symbol=$1 AND timeframe='1m' AND open_time=$2", SYMBOL, START)
    await connection.execute("DELETE FROM candles WHERE symbol=$1 AND timeframe='1d'", SYMBOL)
    before = await table(connection)
    assert (await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path / "second"))["applied"] == 2
    repaired = await table(connection)
    receipt = next((tmp_path / "second").iterdir())
    assert before != repaired and await undo(connection, receipt) == 2
    assert await table(connection) == before
    with pytest.raises(ValueError):  # already taken back
        await undo(connection, next((tmp_path / "second").iterdir()))
    assert await table(connection) == before


@database_only
@pytest.mark.asyncio
async def test_undo_changes_nothing_when_one_candle_moved_on(connection, tmp_path) -> None:
    await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    await connection.execute(
        "UPDATE candles SET trade_count=trade_count+1 WHERE symbol=$1 AND timeframe='1d'", SYMBOL)
    before = await table(connection)
    with pytest.raises(ValueError):
        await undo(connection, next(tmp_path.iterdir()))
    assert await table(connection) == before


@database_only
@pytest.mark.asyncio
async def test_without_a_safe_receipt_nothing_is_written(connection, tmp_path, monkeypatch) -> None:
    def fail(_path) -> None:
        raise OSError("disk full")
    monkeypatch.setattr("src.data_ingestion.candle_audit._sync", fail)
    with pytest.raises(OSError):
        await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    assert await table(connection) == []


@database_only
@pytest.mark.asyncio
async def test_the_receipt_is_on_disk_before_the_first_write_and_a_crash_after_commit_keeps_it(
        connection, tmp_path, monkeypatch) -> None:

    steps = []
    real_sync, real_write = candle_audit._sync, candle_audit.add
    monkeypatch.setattr(candle_audit, "_sync", lambda path: (steps.append(path.name), real_sync(path)))

    async def write(*args) -> None:
        steps.append("write")
        await real_write(*args)
    monkeypatch.setattr(candle_audit, "add", write)

    def crash(*_args) -> None:
        raise KeyboardInterrupt
    with monkeypatch.context() as broken:
        broken.setattr("pathlib.Path.rename", crash)
        folder = tmp_path / "a" / "b"
        with pytest.raises(KeyboardInterrupt):
            await audit_day(connection, SYMBOL, START, apply=True, receipts=folder)
    first = steps.index("write")
    # The receipt comes last: only its full sync empties the drive cache on macOS, folder entries included.
    assert steps[:first - 1] == ["b", "a", tmp_path.name] and steps[first - 1].endswith(".json.pending")
    pending = next(folder.iterdir())
    assert pending.suffix == ".pending" and len(await table(connection)) == 1855
    assert (await audit_day(connection, SYMBOL, START, apply=True, receipts=folder))["applied"] == 0
    assert await undo(connection, pending) == 1855 and await table(connection) == []


@database_only
@pytest.mark.asyncio
async def test_a_candle_that_appears_meanwhile_stops_the_day_and_survives(connection, tmp_path, monkeypatch) -> None:

    async def other_writer() -> None:
        con = await asyncpg.connect(DATABASE_URL)
        await con.execute(
            """INSERT INTO candles(symbol,timeframe,open_time,close_time,open,high,low,close,volume,trade_count,closed)
               VALUES($1,'1d',$2,$2::timestamptz + interval '1 day',5,5,5,5,1,1,true)""", SYMBOL, START)
        await con.close()

    def store_then_race(path, content, real=candle_audit.store_receipt) -> None:
        real(path, content)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(asyncio.run, other_writer()).result()
    monkeypatch.setattr(candle_audit, "store_receipt", store_then_race)
    with pytest.raises(RuntimeError, match="appeared meanwhile"):
        await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    rows = await table(connection)
    assert len(rows) == 1 and rows[0][1] == "1d"


@database_only
@pytest.mark.asyncio
async def test_an_old_receipt_cannot_take_back_a_newer_repair(connection, tmp_path, monkeypatch) -> None:
    async def fail(*_args) -> None:
        raise RuntimeError("database gone")
    with monkeypatch.context() as broken:
        broken.setattr("src.data_ingestion.candle_audit.add", fail)
        with pytest.raises(RuntimeError):
            await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path)
    failed = next(tmp_path.iterdir())
    assert (await audit_day(connection, SYMBOL, START, apply=True, receipts=tmp_path))["applied"] == 1855
    repaired = await table(connection)
    with pytest.raises(ValueError, match="failed"):
        await undo(connection, failed)
    died = failed.rename(failed.with_suffix(".pending"))  # the same receipt after a crash of the whole process
    with pytest.raises(ValueError, match="newer receipt"):
        await undo(connection, died)
    assert await table(connection) == repaired
    assert await undo(connection, next(tmp_path.glob("*.json"))) == 1855  # an older void receipt blocks nothing


@pytest.mark.asyncio
async def test_a_london_day_with_a_clock_change_is_refused() -> None:
    with pytest.raises(ValueError, match="UTC"):
        await audit_day(None, SYMBOL, datetime(2026, 3, 29, tzinfo=ZoneInfo("Europe/London")), apply=False)


@pytest.mark.asyncio
async def test_a_day_must_start_at_midnight() -> None:
    with pytest.raises(ValueError):
        await audit_day(None, SYMBOL, START + MINUTE, apply=False)
    with pytest.raises(ValueError):
        await audit_day(None, SYMBOL, START.replace(tzinfo=timezone(timedelta(hours=1))), apply=False)


@pytest.mark.asyncio
async def test_the_running_day_is_refused() -> None:
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    with pytest.raises(ValueError):
        await audit_day(None, SYMBOL, today, apply=False)
    with pytest.raises(ValueError):
        await audit_day(None, SYMBOL, today + timedelta(days=1), apply=False)


def test_the_nightly_window_holds_only_finished_days() -> None:
    late = datetime(2026, 12, 23, 0, 9, tzinfo=timezone.utc)
    assert candle_audit.last_finished_days(3, late) == (date(2026, 12, 19), date(2026, 12, 22))
    assert candle_audit.last_finished_days(3, late + MINUTE) == (date(2026, 12, 20), date(2026, 12, 23))
    berlin = datetime(2026, 12, 23, 0, 30, tzinfo=ZoneInfo("Europe/Berlin"))
    assert candle_audit.last_finished_days(1, berlin) == (date(2026, 12, 21), date(2026, 12, 22))


@pytest.mark.asyncio
@pytest.mark.parametrize("written, fails, restarts", [([0, 0], False, 0), ([0, 2], False, 1), ([2], True, 1), ([], True, 0)])
async def test_the_service_restarts_only_after_a_written_candle(monkeypatch, written, fails, restarts) -> None:
    class FakeDatabase:
        def __init__(self, *_args, **_kwargs) -> None: ...
        async def connect(self) -> None: ...
        async def close(self) -> None: ...

        @asynccontextmanager
        async def acquire(self):
            yield None

    results = iter(written)

    async def audited(*_args, **_kwargs) -> dict:
        try:
            return {"applied": next(results)}
        except StopIteration:
            raise RuntimeError("day failed") from None

    calls = []
    monkeypatch.setattr("src.database.connection.Database", FakeDatabase)
    monkeypatch.setattr(candle_audit, "audit_day", audited)
    monkeypatch.setattr(candle_audit, "service_pid", lambda _service: 100)
    monkeypatch.setattr(candle_audit.subprocess, "run", lambda command, **_kwargs: calls.append(command))
    job = candle_audit.run(SYMBOL, date(2026, 12, 20), date(2026, 12, 22), apply=True, restart="com.tim.runtime")
    if fails:
        with pytest.raises(RuntimeError, match="day failed"):
            await job
    else:
        assert await job == 0
    assert calls == [["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.tim.runtime"]] * restarts


@pytest.mark.parametrize("arguments", [["--days", "0"], ["--days", "3", "--from", "2026-12-20"], ["--undo", "x", "--days", "3"]])
def test_contradicting_day_choices_are_refused(monkeypatch, arguments) -> None:
    monkeypatch.setattr("sys.argv", ["candle_audit", *arguments])
    with pytest.raises(SystemExit):
        candle_audit.main()


def launchd(monkeypatch, code: int, looks: list) -> list[list[str]]:
    """Fake launchctl: kickstart ends with ``code``; ``looks`` are the answers of service_pid, the last one repeats."""
    kickstarts: list[list[str]] = []
    left = list(looks)

    def fake_run(command, **kwargs):
        assert kwargs == {"check": True, "timeout": 120}
        kickstarts.append(command)
        if code:
            raise subprocess.CalledProcessError(code, command)

    def look(_service):
        answer = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(candle_audit.subprocess, "run", fake_run)
    monkeypatch.setattr(candle_audit, "service_pid", look)
    monkeypatch.setattr(candle_audit.time, "sleep", lambda _seconds: None)
    return kickstarts


KICKSTART = ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.tim.runtime"]
NO_ANSWER = [subprocess.TimeoutExpired("launchctl", 5), subprocess.CalledProcessError(113, "launchctl"), OSError("gone")]


@pytest.mark.parametrize("looks", [
    [100, 200], [100, 100, None, 200], [None, None, 200], [100, *NO_ANSWER, 200], [100] * 100 + [200]])
def test_a_restart_already_in_progress_counts_once_a_new_process_runs(monkeypatch, looks) -> None:
    # 2026-12-28 01:11: launchctl answered 37 although the runtime had stopped and come back after the repair.
    kickstarts = launchd(monkeypatch, 37, looks)
    candle_audit.restart_service("com.tim.runtime")
    assert kickstarts == [KICKSTART]  # never a second restart of the live service


@pytest.mark.parametrize("looks", [[100, 100], [100, None], [None, None], [100, NO_ANSWER[0]], *([error, 100] for error in NO_ANSWER)])
def test_a_restart_in_progress_without_a_proven_new_process_still_fails(monkeypatch, looks) -> None:
    # Without a process number from before, a running process may be the old one with the old candles.
    kickstarts = launchd(monkeypatch, 37, looks)
    with pytest.raises(subprocess.CalledProcessError) as failure:
        candle_audit.restart_service("com.tim.runtime")
    assert failure.value.returncode == 37
    assert kickstarts == [KICKSTART]


@pytest.mark.parametrize("before", [100, None, *NO_ANSWER])
def test_the_service_is_restarted_even_if_its_process_number_is_unknown(monkeypatch, before) -> None:
    kickstarts = launchd(monkeypatch, 0, [before, AssertionError("no look after a clean restart")])
    candle_audit.restart_service("com.tim.runtime")
    assert kickstarts == [KICKSTART]


def test_any_other_launchctl_error_fails_at_once(monkeypatch) -> None:
    kickstarts = launchd(monkeypatch, 113, [100, AssertionError("no look after another error")])
    with pytest.raises(subprocess.CalledProcessError) as failure:
        candle_audit.restart_service("com.tim.runtime")
    assert failure.value.returncode == 113
    assert kickstarts == [KICKSTART]


@pytest.mark.parametrize("output, pid", [
    ('{\n\t"LastExitStatus" = 0;\n\t"PID" = 821;\n};\n', 821), ('{\n\t"LastExitStatus" = 0;\n};\n', None)])
def test_the_process_number_of_a_service_is_read_from_launchctl(monkeypatch, output, pid) -> None:
    def fake_run(command, **kwargs):
        assert command == ["launchctl", "list", "com.tim.runtime"]
        assert kwargs == {"capture_output": True, "text": True, "check": True, "timeout": 5}
        return subprocess.CompletedProcess(command, 0, stdout=output)

    monkeypatch.setattr(candle_audit.subprocess, "run", fake_run)
    assert candle_audit.service_pid("com.tim.runtime") == pid
