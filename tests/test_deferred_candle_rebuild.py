"""Offline rebuild of 1m candles for DEFERRED CANDLE_V1 outbox work.

Pure tests cover the verdict and hash rules. The database tests seed raw trades
through the real store, defer rows the way the live cutover does, and check
that only the planned minutes change: candles appear, DEFERRED rows complete,
active rows, cursor, gap ledger and queue_depth stay as they were.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from math import fsum

import pytest
import pytest_asyncio

from src.data_ingestion import deferred_candles as module
from src.data_ingestion.deferred_candles import (
    BLOCKER_DEFERRED_WORK,
    BLOCKER_LIVE_WORK,
    BLOCKER_NOT_CLOSED,
    BLOCKER_OPEN_GAP,
    METRIC_REBUILT_CANDLES,
    METRIC_REBUILT_ITEMS,
    METRIC_UNCANDLED_CANDLES,
    SCOPE_UNCANDLED,
    MinutePlan,
    MinuteResult,
    candle_output_hash,
    classify_minute,
    closed_before,
    rebuild_deferred_candles,
    rebuild_uncandled_candles,
)
from src.data_ingestion.durable import DurableIngestionStore
from src.database.connection import Database
from src.models.market_data import Candle, Trade


UTC = timezone.utc
NOW = datetime(2026, 10, 12, 12, 0, 30, tzinfo=UTC)


def test_closed_before_keeps_the_safety_margin_away_from_the_live_minute() -> None:
    # 12:00:30 minus 120 s is 11:58:30, whose minute is 11:58; the last closed minute is 11:57.
    assert closed_before(NOW, 120) == datetime(2026, 10, 12, 11, 57, tzinfo=UTC)
    assert closed_before(NOW, 0) == datetime(2026, 10, 12, 11, 59, tzinfo=UTC)
    with pytest.raises(ValueError):
        closed_before(NOW, -1)


def _plan(**overrides):
    values = dict(
        symbol="BTCUSDT", open_time=datetime(2026, 10, 12, 11, 0, tzinfo=UTC), deferred_items=3,
        active_items=0, completed_items=0, raw_trades=3, min_trade_id=10, max_trade_id=12,
        open_gaps=0, closed_through=datetime(2026, 10, 12, 11, 57, tzinfo=UTC),
    )
    values.update(overrides)
    return classify_minute(**values)


def test_classify_minute_orders_blockers_and_accepts_a_clean_closed_minute() -> None:
    assert _plan().blocker is None and _plan().rebuildable
    assert _plan(open_time=datetime(2026, 10, 12, 11, 58, tzinfo=UTC)).blocker == BLOCKER_NOT_CLOSED
    assert _plan(active_items=1).blocker == BLOCKER_LIVE_WORK
    assert _plan(open_gaps=1).blocker == BLOCKER_OPEN_GAP
    # Not closed wins over everything else: the live minute is never touched.
    assert _plan(open_time=datetime(2026, 10, 12, 11, 58, tzinfo=UTC), active_items=1, open_gaps=1).blocker == BLOCKER_NOT_CLOSED
    with pytest.raises(ValueError):
        _plan(deferred_items=0)


def test_classify_uncandled_minute_sends_deferred_work_to_the_other_scope() -> None:
    clean = _plan(deferred_items=0, scope=SCOPE_UNCANDLED)
    assert clean.blocker is None
    assert _plan(deferred_items=1, scope=SCOPE_UNCANDLED).blocker == BLOCKER_DEFERRED_WORK
    assert _plan(deferred_items=1, active_items=1, scope=SCOPE_UNCANDLED).blocker == BLOCKER_LIVE_WORK
    assert _plan(deferred_items=0, open_gaps=1, scope=SCOPE_UNCANDLED).blocker == BLOCKER_OPEN_GAP
    with pytest.raises(ValueError):
        _plan(scope="SOMETHING_ELSE")
    with pytest.raises(ValueError):
        _plan(deferred_items=0, raw_trades=0, scope=SCOPE_UNCANDLED)


def test_output_hash_is_deterministic_and_bound_to_the_candle_and_rebuild_version() -> None:
    open_time = datetime(2026, 10, 12, 11, 0, tzinfo=UTC)
    first = Candle("BTCUSDT", "1m", open_time, open_time + timedelta(minutes=1), 100.0, 101.0, 99.0, 100.5, 3.0, 4)
    same = Candle("BTCUSDT", "1m", open_time, open_time + timedelta(minutes=1), 100.0, 101.0, 99.0, 100.5, 3.0, 4)
    other = Candle("BTCUSDT", "1m", open_time, open_time + timedelta(minutes=1), 100.0, 101.0, 99.0, 100.5, 3.0, 5)
    assert candle_output_hash(first) == candle_output_hash(same)
    assert candle_output_hash(first) != candle_output_hash(other)
    assert len(candle_output_hash(first)) == 64 and candle_output_hash(first).islower()
    assert module.REBUILD_VERSION == "DEFERRED_CANDLE_REBUILD_V1"


class RawConnection:
    """Raw trades and candles in memory. It answers the module's queries in Python; the SQL itself is not tested."""

    def __init__(
        self, trades: list[tuple[int, datetime, float, float]], stored: dict[datetime, dict] | None = None,
        deferred: set[int] | None = None,
    ) -> None:
        self.trades = trades
        self.deferred = set(deferred or ())  # trade IDs with a DEFERRED row
        self.completed_hashes: list[str] = []
        self.candles = dict(stored or {})
        self.candle_writes = 0

    @asynccontextmanager
    async def transaction(self):
        yield

    def _between(self, start: datetime, end: datetime) -> list[tuple[int, datetime, float, float]]:
        return [item for item in self.trades if start <= item[1] < end]

    async def fetch(self, sql, *args):
        if "FOR UPDATE OF o" in sql:
            minute = self._between(args[2], args[2] + timedelta(minutes=1))
            return [dict(outbox_id=str(item[0])) for item in minute if item[0] in self.deferred]
        if sql not in (module._UNCANDLED_SQL, module._INVENTORY_SQL):
            return []
        uncandled = sql == module._UNCANDLED_SQL
        minutes: dict[datetime, list[int]] = {}
        for trade_id, at, _, _ in self._between(args[1], args[2]) if uncandled else self.trades:
            minutes.setdefault(at.replace(second=0, microsecond=0), []).append(trade_id)
        return [
            dict(open_time=at, raw_trades=len(ids), min_trade_id=min(ids), max_trade_id=max(ids),
                 active_items=0, deferred_items=len(self.deferred.intersection(ids)), completed_items=0, open_gaps=0)
            for at, ids in sorted(minutes.items())
            if (at not in self.candles if uncandled else self.deferred.intersection(ids))
        ]

    async def fetchval(self, sql, *args):
        return 0

    async def fetchrow(self, sql, *args):
        if sql != module._CANDLE_SQL:
            return self.candles.get(args[1])
        rows = self._between(args[1], args[1] + timedelta(minutes=1))
        prices = [price for _, _, price, _ in rows]
        volume = 0.0
        for _, _, _, quantity in rows:  # one after the other like SQL sum; Python's sum() compensates since 3.12
            volume += quantity
        return dict(open=prices[0], high=max(prices), low=min(prices), close=prices[-1], volume=volume, trade_count=len(rows))

    async def execute(self, sql, *args):
        if "INSERT INTO candles" in sql:
            self.candle_writes += 1
            names = ("close_time", "open", "high", "low", "close", "volume", "trade_count")
            self.candles[args[1]] = dict(zip(names, args[2:], strict=True), closed=True)
        elif "UPDATE ingestion_outbox SET status='COMPLETED'" in sql:
            self.deferred -= {int(outbox_id) for outbox_id in args[0]}
            self.completed_hashes.append(args[2])
            return f"UPDATE {len(args[0])}"


MINUTE = datetime(2026, 10, 12, 11, 0, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return MINUTE + timedelta(seconds=seconds)


@pytest.mark.parametrize("window", [(30, 60), (0, 30), (10, 30), (10, 20)], ids=["start", "end", "both", "no-trade-inside"])
@pytest.mark.asyncio
async def test_window_bound_inside_a_minute_plans_and_rebuilds_the_whole_minute(window) -> None:
    # Trades at second 5, 20 and 40: each window sees only some of them, the last one none.
    connection = RawConnection([(1, _at(5), 100.0, 0.5), (2, _at(20), 102.0, 1.0), (3, _at(40), 99.0, 0.5)])
    bounds = dict(window_start=_at(window[0]), window_end=_at(window[1]), now=NOW)

    dry = await rebuild_uncandled_candles(connection, "BTCUSDT", apply=False, **bounds)
    assert [(m.status, m.raw_trades) for m in dry.minutes] == [("PLANNED", 3)]
    assert connection.candle_writes == 0

    done = await rebuild_uncandled_candles(connection, "BTCUSDT", apply=True, **bounds)
    assert [(m.status, m.raw_trades, m.detail) for m in done.minutes] == [("REBUILT", 3, None)]
    assert (done.candles_inserted, done.conflict_minutes) == (1, 0)
    assert list(connection.candles) == [MINUTE]
    assert (connection.candles[MINUTE]["volume"], connection.candles[MINUTE]["trade_count"]) == (2.0, 3)


@pytest.mark.asyncio
async def test_rounded_window_stays_closed_and_an_empty_window_stays_empty() -> None:
    last_closed = closed_before(NOW, 120)
    live = last_closed + timedelta(minutes=1)
    connection = RawConnection([(1, last_closed + timedelta(seconds=5), 100.0, 1.0), (2, live + timedelta(seconds=5), 101.0, 1.0)])

    async def planned(start: datetime, end: datetime) -> list[datetime]:
        plans = await module.inventory_uncandled(connection, "BTCUSDT", window_start=start, window_end=end, now=NOW)
        return [plan.open_time for plan in plans]

    assert await planned(last_closed, live + timedelta(seconds=30)) == [last_closed]
    assert await planned(live + timedelta(seconds=1), live + timedelta(seconds=30)) == []
    # Same minute, but nothing was asked for: rounding must not turn this into a whole minute.
    assert await planned(last_closed + timedelta(seconds=30), last_closed + timedelta(seconds=30)) == []
    assert await planned(last_closed + timedelta(seconds=40), last_closed + timedelta(seconds=10)) == []


@pytest.mark.parametrize(
    ("quantities", "stored", "action", "writes"),
    [
        ([0.1, 0.2, 0.3], fsum([0.1, 0.2, 0.3]), "UPDATED", 1),  # history_recovery stores fsum: last digit differs
        ([250_000.0, 250_000.0, 500_000.0], 1_000_000.0005, "UPDATED", 1),
        ([0.1, 0.2, 0.3], 0.1 + 0.2 + 0.3, "UNCHANGED", 0),
    ],
    ids=["last-digit", "small-difference", "same"],
)
@pytest.mark.asyncio
async def test_completed_hash_belongs_to_the_candle_stored_after_the_run(quantities, stored, action, writes) -> None:
    connection = RawConnection(
        [(i, _at(i), 100.0, quantity) for i, quantity in enumerate(quantities, start=1)],
        {MINUTE: dict(close_time=_at(60), open=100.0, high=100.0, low=100.0, close=100.0,
                      volume=stored, trade_count=3, closed=True)},
        deferred={1, 2, 3},
    )
    report = await rebuild_deferred_candles(connection, "BTCUSDT", apply=True, now=NOW)
    assert [(m.status, m.candle_action, m.detail) for m in report.minutes] == [("REBUILT", action, None)]
    assert connection.candle_writes == writes
    assert connection.deferred == set()

    after = Candle(symbol="BTCUSDT", timeframe="1m", open_time=MINUTE, **connection.candles[MINUTE])
    assert after.volume == quantities[0] + quantities[1] + quantities[2]
    assert connection.completed_hashes == [candle_output_hash(after)]


# --- database-backed tests -------------------------------------------------

DATABASE_URL = os.getenv("TIM_DURABLE_TEST_DATABASE_URL")
database_only = pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")
SYMBOL = "DEFERREDC"
BASE = datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(hours=3)
TABLES = ("candles", "ingestion_outbox", "ingestion_gap_incidents", "ingestion_cursors", "ingestion_metrics", "agg_trades")


def trade(trade_id: int, minute: int, second: int, price: float, quantity: float = 0.5) -> Trade:
    return Trade(SYMBOL, price, quantity, BASE + timedelta(minutes=minute, seconds=second), trade_id, False)


@pytest_asyncio.fixture
async def database():
    assert DATABASE_URL is not None
    value = Database(DATABASE_URL, min_size=1, max_size=3)
    await value.connect()
    await value.initialize_schema()
    await _clean(value)
    yield value
    await _clean(value)
    await value.close()


async def _clean(value: Database) -> None:
    async with value.acquire() as connection:
        for table in TABLES:
            if table == "ingestion_metrics":
                await connection.execute("DELETE FROM ingestion_metrics")
            else:
                await connection.execute(f"DELETE FROM {table} WHERE symbol=$1", SYMBOL)


async def seed(database: Database) -> DurableIngestionStore:
    """Three minutes of raw trades; minutes 0 and 1 are deferred like a cutover does it, minute 2 stays live."""
    store = DurableIngestionStore(database, queue_capacity=1_000)
    trades = [
        trade(100, 0, 5, 100.0), trade(101, 0, 20, 102.0, 1.0), trade(102, 0, 50, 99.0),
        trade(103, 1, 10, 99.5), trade(104, 1, 40, 101.5),
        trade(105, 2, 0, 101.0), trade(106, 2, 30, 100.0),
    ]
    for item in trades:
        result = await store.ingest_trade(item)
        assert result.raw_inserted and result.outbox_inserted
    async with database.acquire() as connection:
        deferred = await connection.execute(
            """UPDATE ingestion_outbox SET status='DEFERRED',last_error='deferred by live cutover TEST',updated_at=clock_timestamp()
               WHERE symbol=$1 AND worker_name='CANDLE_V1' AND aggregate_trade_id<=104""",
            SYMBOL,
        )
        assert deferred == "UPDATE 5"
        await connection.execute(
            "INSERT INTO ingestion_metrics(metric_name,metric_kind,numeric_value) VALUES('queue_depth','GAUGE',2) ON CONFLICT(metric_name) DO UPDATE SET numeric_value=2"
        )
    return store


async def outbox_rows(database: Database) -> dict[int, dict]:
    async with database.acquire() as connection:
        rows = await connection.fetch(
            "SELECT aggregate_trade_id,status,output_hash,completed_at,last_error FROM ingestion_outbox WHERE symbol=$1 AND worker_name='CANDLE_V1' ORDER BY aggregate_trade_id",
            SYMBOL,
        )
    return {int(row["aggregate_trade_id"]): dict(row) for row in rows}


async def candles(database: Database) -> list[dict]:
    async with database.acquire() as connection:
        rows = await connection.fetch(
            "SELECT open_time,close_time,open,high,low,close,volume,trade_count,closed FROM candles WHERE symbol=$1 AND timeframe='1m' ORDER BY open_time",
            SYMBOL,
        )
    return [dict(row) for row in rows]


async def metric(database: Database, name: str) -> float | None:
    async with database.acquire() as connection:
        return await connection.fetchval("SELECT numeric_value FROM ingestion_metrics WHERE metric_name=$1", name)


@database_only
@pytest.mark.asyncio
async def test_dry_run_plans_deferred_minutes_and_writes_nothing(database) -> None:
    await seed(database)
    before = await outbox_rows(database)
    async with database.acquire() as connection:
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=False)
    assert report.applied is False and report.planned_minutes == 2 and report.blocked_minutes == 0
    assert [(m.status, m.deferred_items, m.raw_trades) for m in report.minutes] == [("PLANNED", 3, 3), ("PLANNED", 2, 2)]
    assert report.deferred_by_worker == {"CANDLE_V1": 5}
    assert await candles(database) == []
    assert await outbox_rows(database) == before
    assert await metric(database, METRIC_REBUILT_ITEMS) is None


@database_only
@pytest.mark.asyncio
async def test_apply_rebuilds_raw_backed_candles_and_completes_only_deferred_rows(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        cursor_before = await connection.fetchrow("SELECT * FROM ingestion_cursors WHERE symbol=$1", SYMBOL)
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
        cursor_after = await connection.fetchrow("SELECT * FROM ingestion_cursors WHERE symbol=$1", SYMBOL)
    assert (report.rebuilt_minutes, report.rebuilt_items, report.blocked_minutes, report.conflict_minutes) == (2, 5, 0, 0)
    assert (report.candles_inserted, report.candles_updated, report.candles_unchanged) == (2, 0, 0)
    assert report.live_queue_mutations == 0 and report.gap_ledger_mutations == 0 and report.trading_actions == 0

    built = await candles(database)
    assert [c["open_time"] for c in built] == [BASE, BASE + timedelta(minutes=1)]
    first = built[0]
    assert (first["open"], first["high"], first["low"], first["close"]) == (100.0, 102.0, 99.0, 99.0)
    assert (first["volume"], first["trade_count"], first["closed"]) == (2.0, 3, True)
    assert first["close_time"] == BASE + timedelta(minutes=1)
    second = built[1]
    assert (second["open"], second["high"], second["low"], second["close"], second["trade_count"]) == (99.5, 101.5, 99.5, 101.5, 2)

    rows = await outbox_rows(database)
    for trade_id in (100, 101, 102, 103, 104):
        assert rows[trade_id]["status"] == "COMPLETED"
        assert rows[trade_id]["completed_at"] is not None and rows[trade_id]["last_error"] is None
    assert len({rows[i]["output_hash"] for i in (100, 101, 102)}) == 1
    assert rows[100]["output_hash"] != rows[103]["output_hash"]
    assert rows[100]["output_hash"] == report.minutes[0].output_hash
    # Live rows of minute 2 and the cursor are untouched; queue_depth only counts active rows.
    assert rows[105]["status"] == "PENDING" and rows[106]["status"] == "PENDING"
    assert dict(cursor_after) == dict(cursor_before)
    assert await metric(database, "queue_depth") == 2
    assert await metric(database, METRIC_REBUILT_ITEMS) == 5
    assert await metric(database, METRIC_REBUILT_CANDLES) == 2


@database_only
@pytest.mark.asyncio
async def test_rerun_after_apply_has_nothing_left_and_stays_idempotent(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        first = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
        candles_after_first = await candles(database)
        second = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
    assert first.rebuilt_minutes == 2
    assert second.planned_minutes == 0 and second.rebuilt_minutes == 0 and second.deferred_by_worker == {}
    assert await candles(database) == candles_after_first
    assert await metric(database, METRIC_REBUILT_ITEMS) == 5


@database_only
@pytest.mark.asyncio
async def test_minute_with_live_work_is_blocked_and_untouched(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        # One row of minute 0 is still live (RETRY): the whole minute belongs to the worker.
        await connection.execute(
            "UPDATE ingestion_outbox SET status='RETRY' WHERE symbol=$1 AND worker_name='CANDLE_V1' AND aggregate_trade_id=101", SYMBOL
        )
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
    assert report.planned_minutes == 2 and report.rebuilt_minutes == 1 and report.blocked_minutes == 1
    assert report.minutes[0].status == "BLOCKED" and report.minutes[0].blocker == BLOCKER_LIVE_WORK
    rows = await outbox_rows(database)
    assert rows[100]["status"] == "DEFERRED" and rows[101]["status"] == "RETRY" and rows[102]["status"] == "DEFERRED"
    assert rows[103]["status"] == "COMPLETED" and rows[104]["status"] == "COMPLETED"
    assert [c["open_time"] for c in await candles(database)] == [BASE + timedelta(minutes=1)]


@database_only
@pytest.mark.asyncio
async def test_inventory_counts_only_unfinished_rows_and_ignores_completed_ones(database) -> None:
    """The per-minute counts read the trade-ID range through the partial active
    index; COMPLETED rows are not counted (completed_items is always 0), so a
    huge finished outbox cannot slow the inventory down."""
    await seed(database)
    async with database.acquire() as connection:
        await connection.execute(
            """UPDATE ingestion_outbox SET status='COMPLETED',completed_at=clock_timestamp(),output_hash=repeat('a',64)
               WHERE symbol=$1 AND worker_name='CANDLE_V1' AND aggregate_trade_id=101""",
            SYMBOL,
        )
        await connection.execute(
            "UPDATE ingestion_outbox SET status='QUARANTINED' WHERE symbol=$1 AND worker_name='CANDLE_V1' AND aggregate_trade_id=104",
            SYMBOL,
        )
        plans = await module.inventory(connection, SYMBOL)
        uncandled = await module.inventory_uncandled(connection, SYMBOL, window_start=BASE)
    assert [(p.deferred_items, p.active_items, p.completed_items, p.raw_trades) for p in plans] == [(2, 0, 0, 3), (1, 1, 0, 2)]
    assert plans[1].blocker == BLOCKER_LIVE_WORK
    by_minute = {p.open_time: (p.deferred_items, p.active_items, p.completed_items) for p in uncandled}
    assert by_minute[BASE] == (2, 0, 0) and by_minute[BASE + timedelta(minutes=1)] == (1, 1, 0)


@database_only
@pytest.mark.asyncio
async def test_open_gap_next_to_the_minute_blocks_it_until_the_gap_is_resolved(database) -> None:
    store = await seed(database)
    # IDs 103..104 exist; a missing trade right before 103 could still belong to minute 1.
    gap_id = await store.record_gap(symbol=SYMBOL, missing_from_id=102, missing_to_id=102, reason="TEST_GAP")
    async with database.acquire() as connection:
        # record_gap lands on an already persisted id here; the ledger, not the raw table, is what blocks.
        blocked = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
        assert blocked.planned_minutes == 2 and blocked.blocked_minutes == 2 and blocked.rebuilt_minutes == 0
        assert {m.blocker for m in blocked.minutes} == {BLOCKER_OPEN_GAP}
        assert await candles(database) == []
        await connection.execute("UPDATE ingestion_gap_incidents SET status='RESOLVED',resolved_at=clock_timestamp() WHERE gap_id=$1", gap_id)
        resolved = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
    assert resolved.rebuilt_minutes == 2 and resolved.blocked_minutes == 0


@database_only
@pytest.mark.asyncio
async def test_time_spanning_gap_blocks_only_the_minutes_it_overlaps(database) -> None:
    store = await seed(database)
    # A gap recorded far away in trade ids but whose time span covers minute 1 only.
    await store.record_gap(symbol=SYMBOL, missing_from_id=900, missing_to_id=950, reason="TRADE_ID_GAP")
    async with database.acquire() as connection:
        await connection.execute(
            "UPDATE ingestion_gap_incidents SET gap_started_at=$2,gap_ended_at=$3 WHERE symbol=$1 AND missing_from_id=900",
            SYMBOL, BASE + timedelta(minutes=1, seconds=20), BASE + timedelta(minutes=1, seconds=45),
        )
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
    assert [(m.status, m.blocker) for m in report.minutes] == [("REBUILT", None), ("BLOCKED", BLOCKER_OPEN_GAP)]


@database_only
@pytest.mark.asyncio
async def test_recent_minute_inside_the_safety_margin_is_not_closed_yet(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        # Pretend "now" is 30 s after minute 1 opened: minute 0 is closed, minute 1 is not.
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True, now=BASE + timedelta(minutes=1, seconds=30), safety_seconds=0)
    assert [(m.status, m.blocker) for m in report.minutes] == [("REBUILT", None), ("BLOCKED", BLOCKER_NOT_CLOSED)]


@database_only
@pytest.mark.asyncio
async def test_existing_partial_candle_is_replaced_by_the_raw_backed_one(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        await connection.execute(
            """INSERT INTO candles(symbol,timeframe,open_time,close_time,open,high,low,close,volume,trade_count,closed)
               VALUES($1,'1m',$2,$3,100.0,100.0,100.0,100.0,0.5,1,false)""",
            SYMBOL, BASE, BASE + timedelta(minutes=1),
        )
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
    assert (report.candles_inserted, report.candles_updated, report.candles_unchanged) == (1, 1, 0)
    assert report.minutes[0].candle_action == "UPDATED"
    first = (await candles(database))[0]
    assert (first["high"], first["low"], first["trade_count"], first["closed"]) == (102.0, 99.0, 3, True)


@database_only
@pytest.mark.asyncio
async def test_deferred_rows_of_other_workers_are_reported_but_never_touched(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        await connection.execute(
            """INSERT INTO ingestion_outbox(outbox_id,worker_name,idempotency_key,source,market,symbol,data_type,aggregate_trade_id,input_hash,worker_version,status)
               VALUES(repeat('b',64),'FEATURE_V1',repeat('c',64),'BINANCE','SPOT',$1,'AGG_TRADE',100,repeat('d',64),'1.0.0','DEFERRED')""",
            SYMBOL,
        )
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True)
        feature_status = await connection.fetchval("SELECT status FROM ingestion_outbox WHERE worker_name='FEATURE_V1' AND symbol=$1", SYMBOL)
    assert report.deferred_by_worker == {"CANDLE_V1": 5, "FEATURE_V1": 1}
    assert report.rebuilt_minutes == 2 and feature_status == "DEFERRED"


@database_only
@pytest.mark.asyncio
async def test_max_minutes_bounds_one_run_oldest_first(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True, max_minutes=1)
    assert report.planned_minutes == 1 and report.rebuilt_minutes == 1
    assert [c["open_time"] for c in await candles(database)] == [BASE]
    rows = await outbox_rows(database)
    assert rows[103]["status"] == "DEFERRED" and rows[104]["status"] == "DEFERRED"


@database_only
@pytest.mark.asyncio
async def test_spent_time_budget_stops_early_and_the_next_run_resumes(database, monkeypatch) -> None:
    """A run stops starting minutes once its budget is spent and still says where to go on."""
    await seed(database)
    calls: list[int] = []

    def clock() -> float:  # the budget starts at 0, every later reading is long past it
        calls.append(1)
        return 0.0 if len(calls) == 1 else 999.0

    monkeypatch.setattr(module, "_monotonic", clock)
    async with database.acquire() as connection:
        first = await rebuild_deferred_candles(
            connection, SYMBOL, apply=True, count_deferred=False, time_budget_seconds=60.0,
        )
    assert first.planned_minutes == 2 and first.rebuilt_minutes == 1
    assert first.next_min_trade_id == 103  # minute 1 was not started
    # Even a budget spent before the first minute still rebuilds one minute, so a run always progresses.
    monkeypatch.setattr(module, "_monotonic", lambda: 0.0)
    async with database.acquire() as connection:
        second = await rebuild_deferred_candles(
            connection, SYMBOL, apply=True, count_deferred=False, min_trade_id=first.next_min_trade_id,
            time_budget_seconds=60.0,
        )
    assert second.rebuilt_minutes == 1
    assert all(row["status"] == "COMPLETED" for trade_id, row in (await outbox_rows(database)).items() if trade_id <= 104)


@database_only
@pytest.mark.asyncio
async def test_a_query_timeout_names_the_step(database, monkeypatch) -> None:
    await seed(database)

    async def slow(*_args, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(module, "_rebuild_minute", slow)
    async with database.acquire() as connection:
        with pytest.raises(TimeoutError, match=r"minute .* after 0 rebuilt"):
            await rebuild_deferred_candles(connection, SYMBOL, apply=True, count_deferred=False)
    monkeypatch.setattr(module, "inventory", slow)
    async with database.acquire() as connection:
        with pytest.raises(TimeoutError, match="inventory from trade 7"):
            await rebuild_deferred_candles(connection, SYMBOL, apply=True, count_deferred=False, min_trade_id=7)


@database_only
@pytest.mark.asyncio
async def test_min_trade_id_skips_older_deferred_rows(database) -> None:
    """The gap filler passes its lowest filled ID: older (legacy) DEFERRED minutes stay untouched."""
    await seed(database)
    async with database.acquire() as connection:
        report = await rebuild_deferred_candles(
            connection, SYMBOL, apply=True, min_trade_id=104, count_deferred=False,
        )
    assert report.deferred_by_worker == {}
    assert [c["open_time"] for c in await candles(database)] == [BASE + timedelta(minutes=1)]
    rows = await outbox_rows(database)
    assert all(rows[i]["status"] == "DEFERRED" for i in (100, 101, 102))  # minute 0 lies below the floor
    with pytest.raises(ValueError):
        async with database.acquire() as connection:
            await rebuild_deferred_candles(connection, SYMBOL, apply=False, min_trade_id=-1)


@database_only
@pytest.mark.asyncio
async def test_max_rows_reads_a_small_window_and_reports_where_the_next_run_starts(database) -> None:
    """07.12.2026: one run reads a bounded window of DEFERRED rows and says where the next one starts.

    Before, every run joined all DEFERRED rows above the start (millions on the Mac) before picking the
    oldest minutes: 4 to 8 minutes per query and a TimeoutError while the live candles fell behind.
    """
    await seed(database)
    async with database.acquire() as connection:
        # Two rows of minute 0 only: the minute is still planned and rebuilt whole (all three of its trades).
        first = await rebuild_deferred_candles(connection, SYMBOL, apply=True, max_rows=2, count_deferred=False)
    assert first.rebuilt_minutes == 1 and first.rebuilt_items == 3
    assert first.next_min_trade_id == 103 and first.gap_blocked_min_trade_id is None
    rows = await outbox_rows(database)
    assert all(rows[i]["status"] == "COMPLETED" for i in (100, 101, 102)) and rows[103]["status"] == "DEFERRED"
    async with database.acquire() as connection:
        second = await rebuild_deferred_candles(connection, SYMBOL, apply=True, max_rows=2, count_deferred=False,
                                                min_trade_id=first.next_min_trade_id)
        third = await rebuild_deferred_candles(connection, SYMBOL, apply=True, max_rows=2, count_deferred=False,
                                               min_trade_id=second.next_min_trade_id)
    assert second.rebuilt_minutes == 1 and second.next_min_trade_id == 105
    assert third.planned_minutes == 0 and third.next_min_trade_id is None  # nothing left: the caller keeps its start
    assert [c["open_time"] for c in await candles(database)] == [BASE, BASE + timedelta(minutes=1)]
    with pytest.raises(ValueError):
        async with database.acquire() as connection:
            await rebuild_deferred_candles(connection, SYMBOL, apply=False, max_rows=0)


@database_only
@pytest.mark.asyncio
async def test_open_minute_keeps_the_start_but_a_gap_blocked_minute_does_not(database) -> None:
    await seed(database)
    async with database.acquire() as connection:
        await connection.execute(
            """INSERT INTO ingestion_gap_incidents(gap_id,source,market,symbol,data_type,missing_from_id,missing_to_id,reason,status)
               VALUES($1,'BINANCE','SPOT',$2,'AGG_TRADE',90,99,'TRADE_ID_GAP','OPEN')""", "a" * 64, SYMBOL)
        report = await rebuild_deferred_candles(connection, SYMBOL, apply=True, count_deferred=False)
    assert report.blocked_minutes == 1 and report.rebuilt_minutes == 1  # minute 0 touches the gap 90..99
    assert report.gap_blocked_min_trade_id == 100  # kept aside for the next fill
    assert report.next_min_trade_id == 105  # not pinned to the gap-blocked minute
    async with database.acquire() as connection:
        dry = await rebuild_deferred_candles(connection, SYMBOL, apply=False, count_deferred=False)
    assert dry.next_min_trade_id is None  # a dry run never moves anything


def test_next_start_waits_for_a_minute_that_is_not_closed_yet() -> None:
    from src.data_ingestion.deferred_candles import RebuildReport, held_aside_from, next_start


    def plan(minute: int, low: int, high: int, blocker=None):
        return MinutePlan(symbol=SYMBOL, open_time=BASE + timedelta(minutes=minute), deferred_items=1, active_items=0,
                          completed_items=0, raw_trades=high - low + 1, min_trade_id=low, max_trade_id=high,
                          open_gaps=0, blocker=blocker)

    plans = [plan(0, 10, 12), plan(1, 13, 15, "MINUTE_NOT_CLOSED")]
    report = RebuildReport(symbol=SYMBOL, mode="OBSERVE", scope="DEFERRED", applied=True, checked_at_utc="",
                           closed_through_utc="", planned_minutes=2)
    report.minutes.append(MinuteResult(open_time=plans[0].open_time.isoformat(), status="REBUILT", deferred_items=1, raw_trades=3))
    report.minutes.append(MinuteResult(open_time=plans[1].open_time.isoformat(), status="BLOCKED", deferred_items=1, raw_trades=3,
                                       blocker="MINUTE_NOT_CLOSED"))
    assert next_start(plans, report, BASE) == 13
    assert next_start([], report, BASE) is None
    stuck = [plan(0, 10, 12, "ACTIVE_LIVE_WORK_IN_MINUTE"), plan(1, 13, 15)]
    report.minutes[1] = MinuteResult(open_time=stuck[1].open_time.isoformat(), status="REBUILT", deferred_items=1, raw_trades=3)
    report.minutes[0] = MinuteResult(open_time=stuck[0].open_time.isoformat(), status="BLOCKED", deferred_items=1, raw_trades=3)
    assert next_start(stuck, report, BASE + timedelta(minutes=30)) == 10  # live work on its way: wait for it
    assert next_start(stuck, report, BASE + timedelta(hours=2)) == 16  # stuck for hours: held aside, not pinned
    assert held_aside_from(stuck, BASE + timedelta(hours=2)) == 10


# --- second scope: raw trades without any outbox work ----------------------

async def seed_uncandled(database: Database) -> None:
    """Minutes 10 and 11 reach agg_trades directly (like a promoted offline candidate): no outbox rows."""
    async with database.acquire() as connection:
        rows = [
            (SYMBOL, 700, BASE + timedelta(minutes=10, seconds=5), 90.0, 0.5, False, "BINANCE_SPOT_AGGTRADE"),
            (SYMBOL, 701, BASE + timedelta(minutes=10, seconds=40), 91.0, 1.5, True, "BINANCE_SPOT_AGGTRADE"),
            (SYMBOL, 702, BASE + timedelta(minutes=11, seconds=1), 89.0, 0.5, False, "BINANCE_SPOT_AGGTRADE"),
        ]
        await connection.executemany(
            "INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source) VALUES($1,$2,$3,$4,$5,$6,$7)",
            rows,
        )


@database_only
@pytest.mark.asyncio
async def test_uncandled_scope_builds_candles_for_minutes_without_outbox_rows_only(database) -> None:
    await seed(database)             # minutes 0,1 deferred; minute 2 live
    await seed_uncandled(database)   # minutes 10,11 without outbox rows
    async with database.acquire() as connection:
        report = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=BASE - timedelta(hours=1))
        outbox_statuses = await connection.fetch(
            "SELECT status, count(*) AS n FROM ingestion_outbox WHERE symbol=$1 GROUP BY status ORDER BY status", SYMBOL
        )
    # Minutes 0 and 1 are blocked (deferred work belongs to the other scope), minute 2 is blocked by live work,
    # minutes 10 and 11 are rebuilt.
    assert report.scope == SCOPE_UNCANDLED and report.planned_minutes == 5
    assert [(m.status, m.blocker) for m in report.minutes] == [
        ("BLOCKED", BLOCKER_DEFERRED_WORK), ("BLOCKED", BLOCKER_DEFERRED_WORK), ("BLOCKED", BLOCKER_LIVE_WORK),
        ("REBUILT", None), ("REBUILT", None),
    ]
    assert report.rebuilt_minutes == 2 and report.rebuilt_items == 0 and report.candles_inserted == 2
    built = await candles(database)
    assert [c["open_time"] for c in built] == [BASE + timedelta(minutes=10), BASE + timedelta(minutes=11)]
    assert (built[0]["open"], built[0]["high"], built[0]["low"], built[0]["close"], built[0]["volume"], built[0]["trade_count"]) == (90.0, 91.0, 90.0, 91.0, 2.0, 2)
    # No outbox row was created or changed.
    assert [(r["status"], int(r["n"])) for r in outbox_statuses] == [("DEFERRED", 5), ("PENDING", 2)]
    assert await metric(database, METRIC_UNCANDLED_CANDLES) == 2
    assert await metric(database, METRIC_REBUILT_ITEMS) is None


@database_only
@pytest.mark.asyncio
async def test_uncandled_scope_dry_run_and_window_bounds(database) -> None:
    await seed_uncandled(database)
    async with database.acquire() as connection:
        dry = await rebuild_uncandled_candles(connection, SYMBOL, apply=False, window_start=BASE)
        assert dry.planned_minutes == 2 and dry.rebuilt_minutes == 0 and await candles(database) == []
        # Window ends before minute 11: only minute 10 is in scope.
        narrow = await rebuild_uncandled_candles(
            connection, SYMBOL, apply=True, window_start=BASE, window_end=BASE + timedelta(minutes=11)
        )
        assert [m.open_time for m in narrow.minutes] == [(BASE + timedelta(minutes=10)).isoformat()]
        # A window entirely in the future (after the last closed minute) is empty.
        empty = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=datetime.now(UTC) + timedelta(hours=1))
        assert empty.planned_minutes == 0
        # Second pass finds only minute 11 and is then idempotent.
        rest = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=BASE)
        again = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=BASE)
    assert rest.rebuilt_minutes == 1 and again.planned_minutes == 0
    assert len(await candles(database)) == 2


@database_only
@pytest.mark.asyncio
async def test_uncandled_scope_replaces_an_unclosed_candle_and_respects_open_gaps(database) -> None:
    await seed_uncandled(database)
    store = DurableIngestionStore(database)
    async with database.acquire() as connection:
        await connection.execute(
            """INSERT INTO candles(symbol,timeframe,open_time,close_time,open,high,low,close,volume,trade_count,closed)
               VALUES($1,'1m',$2,$3,90.0,90.0,90.0,90.0,0.5,1,false)""",
            SYMBOL, BASE + timedelta(minutes=10), BASE + timedelta(minutes=11),
        )
        # Missing ids right after 702 could belong to minute 11.
        gap_id = await store.record_gap(symbol=SYMBOL, missing_from_id=703, missing_to_id=710, reason="TRADE_ID_GAP")
        report = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=BASE)
        assert [(m.status, m.blocker, m.candle_action) for m in report.minutes] == [
            ("REBUILT", None, "UPDATED"), ("BLOCKED", BLOCKER_OPEN_GAP, None),
        ]
        await connection.execute("UPDATE ingestion_gap_incidents SET status='RESOLVED' WHERE gap_id=$1", gap_id)
        resolved = await rebuild_uncandled_candles(connection, SYMBOL, apply=True, window_start=BASE)
    assert resolved.rebuilt_minutes == 1
    first = (await candles(database))[0]
    assert (first["closed"], first["trade_count"], first["high"]) == (True, 2, 91.0)


@database_only
@pytest.mark.asyncio
async def test_r6_postgres_repair_and_retry(database):
    """Exercise the actual outbox, minutes, parent SQL, and rollback together."""
    from src.data_ingestion.parent_repair import write, persist
    from src.data_ingestion.aggregator import timeframe_seconds
    start = datetime(2026,1,1,tzinfo=UTC)
    step = timedelta(minutes=1)
    frames=("5m","15m","1h","4h","1d")
    def make(tf, i=0):
        n = timeframe_seconds(tf)//60
        return Candle(SYMBOL,tf,start+i*step,start+(i+n)*step,100.,100.,100.,100.,float(n),n)
    async with database.acquire() as con:
        await con.execute("""INSERT INTO candles
            (symbol,timeframe,open_time,close_time,open,high,low,close,volume,trade_count,closed)
            SELECT $1,'1m',t,t+interval '1 minute',100,100,100,100,1,1,true
            FROM generate_series($2::timestamptz,$3::timestamptz,interval '1 minute') AS series(t)""",
            SYMBOL,start,start+1439*step)
        for tf in frames:
            await write(con,make(tf))
    store=DurableIngestionStore(database,queue_capacity=1000)
    for i,qty in enumerate([1.,4.,4.31039]):
        result=await store.ingest_trade(Trade(SYMBOL,100.,qty,start+step+timedelta(seconds=i),100+i,False))
        assert result.raw_inserted
    async with database.acquire() as con:
        await con.execute("UPDATE ingestion_outbox SET status='DEFERRED' WHERE symbol=$1",SYMBOL)
        async def do_fill():
            return await rebuild_deferred_candles(con,SYMBOL,apply=True,now=NOW,reconcile_parents=True)
        with pytest.raises(RuntimeError,match="simulate interruption"):
            async with con.transaction():
                assert (await do_fill()).rebuilt_minutes==1
                assert await con.fetchval("SELECT trade_count FROM candles WHERE symbol=$1 AND timeframe='4h'",SYMBOL)==242
                raise RuntimeError("simulate interruption")
        assert await con.fetchval("SELECT count(*) FROM ingestion_outbox WHERE symbol=$1 AND status='DEFERRED'",SYMBOL)==3
        assert await con.fetchval("SELECT trade_count FROM candles WHERE symbol=$1 AND timeframe='4h'",SYMBOL)==240
        assert (await do_fill()).rebuilt_minutes==1
        assert (await do_fill()).rebuilt_minutes==0
        async with con.transaction():
            for tf in frames:
                old=make(tf)
                current=await persist(con,old,NOW)
                assert current.volume==pytest.approx(old.volume+8.31039)
                assert current.trade_count==old.trade_count+2
