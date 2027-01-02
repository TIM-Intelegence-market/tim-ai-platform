from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import pytest_asyncio

from src.data_ingestion.durable import DurableIngestionStore, cursor_hash
from src.database.connection import Database
from src.models.market_data import Trade


SRC = Path(__file__).resolve().parents[1] / "src"
DATABASE_URL = os.getenv("TIM_DURABLE_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")
BASE = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=2)


def trade(symbol: str, trade_id: int, seconds: int = 0) -> Trade:
    return Trade(symbol, 100.0 + trade_id / 10_000, 0.25, BASE + timedelta(seconds=seconds), trade_id, False)


@pytest_asyncio.fixture
async def database():
    assert DATABASE_URL is not None
    value = Database(DATABASE_URL, min_size=1, max_size=3)
    await value.connect()
    await value.initialize_schema()
    async with value.acquire() as connection:
        await connection.execute("DELETE FROM orderflow_validations")
        await connection.execute("DELETE FROM orderflow_observations")
        await connection.execute("DELETE FROM observations")
        await connection.execute("DELETE FROM research_cases")
        await connection.execute("DELETE FROM candles")
        await connection.execute("DELETE FROM ingestion_outbox")
        await connection.execute("DELETE FROM ingestion_gap_incidents")
        await connection.execute("DELETE FROM ingestion_cursors")
        await connection.execute("DELETE FROM ingestion_metrics")
        await connection.execute("DELETE FROM agg_trades")
    yield value
    async with value.acquire() as connection:
        await connection.execute("DELETE FROM orderflow_validations")
        await connection.execute("DELETE FROM orderflow_observations")
        await connection.execute("DELETE FROM observations")
        await connection.execute("DELETE FROM research_cases")
        await connection.execute("DELETE FROM candles")
        await connection.execute("DELETE FROM ingestion_outbox")
        await connection.execute("DELETE FROM ingestion_gap_incidents")
        await connection.execute("DELETE FROM ingestion_cursors")
        await connection.execute("DELETE FROM ingestion_metrics")
        await connection.execute("DELETE FROM agg_trades")
    await value.close()


@pytest.mark.asyncio
async def test_raw_cursor_and_outbox_commit_together_and_duplicate_is_idempotent(database) -> None:
    store = DurableIngestionStore(database, queue_capacity=10)
    first = await store.ingest_trade(trade("DURABLEA", 100))
    duplicate = await store.ingest_trade(trade("DURABLEA", 100))
    assert first.raw_inserted and first.outbox_inserted
    assert duplicate.duplicate and not duplicate.outbox_inserted
    async with database.acquire() as connection:
        assert await connection.fetchval("SELECT count(*) FROM agg_trades WHERE symbol='DURABLEA'") == 1
        assert await connection.fetchval("SELECT count(*) FROM ingestion_outbox WHERE symbol='DURABLEA'") == 1
        row = await connection.fetchrow("SELECT * FROM ingestion_cursors WHERE symbol='DURABLEA'")
    assert row["last_aggregate_trade_id"] == 100
    assert row["cursor_hash"] == cursor_hash(
        symbol="DURABLEA",
        last_aggregate_trade_id=100,
        last_event_time=row["last_event_time"],
        last_trade_time=row["last_trade_time"],
        last_persisted_at=row["last_persisted_at"],
        recovery_state="NORMAL",
    )


@pytest.mark.asyncio
async def test_failure_after_cursor_write_rolls_back_raw_cursor_and_outbox(database, monkeypatch) -> None:
    store = DurableIngestionStore(database)

    async def crash_after_cursor(_connection, name, _value, _metadata=None):
        if name == "queue_depth":
            raise RuntimeError("TEST_ONLY crash after cursor")

    monkeypatch.setattr(store, "_gauge", crash_after_cursor)
    with pytest.raises(RuntimeError, match="after cursor"):
        await store.ingest_trade(trade("DURABLEB", 200))
    async with database.acquire() as connection:
        assert await connection.fetchval("SELECT count(*) FROM agg_trades WHERE symbol='DURABLEB'") == 0
        assert await connection.fetchval("SELECT count(*) FROM ingestion_outbox WHERE symbol='DURABLEB'") == 0
        assert await connection.fetchval("SELECT count(*) FROM ingestion_cursors WHERE symbol='DURABLEB'") == 0


@pytest.mark.asyncio
async def test_queue_overflow_defers_worker_but_never_rejects_raw_persistence(database) -> None:
    store = DurableIngestionStore(database, queue_capacity=1)
    await store.ingest_trade(trade("DURABLEC", 300))
    deferred = await store.ingest_trade(trade("DURABLEC", 301, 1))
    assert deferred.raw_inserted and deferred.outbox_inserted
    assert deferred.queue_depth == 1
    async with database.acquire() as connection:
        assert await connection.fetchval("SELECT count(*) FROM agg_trades WHERE symbol='DURABLEC'") == 2
        assert await connection.fetchval("SELECT last_aggregate_trade_id FROM ingestion_cursors WHERE symbol='DURABLEC'") == 301
        assert await connection.fetchval(
            "SELECT status FROM ingestion_outbox WHERE symbol='DURABLEC' AND aggregate_trade_id=301"
        ) == "DEFERRED"
        assert await connection.fetchval("SELECT count(*) FROM ingestion_gap_incidents WHERE symbol='DURABLEC'") == 0


@pytest.mark.asyncio
async def test_gap_resolution_requires_every_raw_id_and_outbox_retries_quarantine(database) -> None:
    store = DurableIngestionStore(database, queue_capacity=20, max_attempts=2)
    await store.ingest_trade(trade("DURABLED", 400))
    gap = await store.ingest_trade(trade("DURABLED", 403, 3))
    assert gap.gap_detected
    assert await store.resolve_gaps_through("DURABLED", 402) == 0
    await store.ingest_trade(trade("DURABLED", 401, 1))
    assert await store.resolve_gaps_through("DURABLED", 402) == 0
    await store.ingest_trade(trade("DURABLED", 402, 2))
    assert await store.resolve_gaps_through("DURABLED", 402) == 1

    claimed = await store.claim("CANDLE_V1", limit=1)
    assert len(claimed) == 1
    assert await store.fail(claimed[0].outbox_id, RuntimeError("TEST_ONLY"), retry_delay_seconds=0) == "RETRY"
    second = await store.claim("CANDLE_V1", limit=1)
    assert len(second) == 1
    assert await store.fail(second[0].outbox_id, RuntimeError("TEST_ONLY"), retry_delay_seconds=0) == "QUARANTINED"


@pytest.mark.asyncio
async def test_capacity_counts_quarantined_rows_but_ignores_deferred_ones(database) -> None:
    """The per-trade depth uses the claim index plus a cached QUARANTINED count;
    DEFERRED rows never occupy capacity, a fresh quarantine does at once."""
    store = DurableIngestionStore(database, queue_capacity=2, max_attempts=1)
    await store.ingest_trade(trade("DURABLEK", 600))
    async with database.acquire() as connection:
        await connection.execute("UPDATE ingestion_outbox SET status='DEFERRED' WHERE symbol='DURABLEK' AND aggregate_trade_id=600")
    first = await store.ingest_trade(trade("DURABLEK", 601, 1))
    assert first.queue_depth == 1  # the DEFERRED row does not count
    claimed = await store.claim("CANDLE_V1", limit=1, strict_order=True)
    assert claimed[0].aggregate_trade_id == 601
    assert await store.fail(claimed[0].outbox_id, RuntimeError("POISON"), retry_delay_seconds=0) == "QUARANTINED"
    second = await store.ingest_trade(trade("DURABLEK", 602, 2))
    assert second.queue_depth == 2  # the quarantine was counted at once, not after the cache TTL
    third = await store.ingest_trade(trade("DURABLEK", 603, 3))
    async with database.acquire() as connection:
        assert await connection.fetchval(
            "SELECT status FROM ingestion_outbox WHERE symbol='DURABLEK' AND aggregate_trade_id=603"
        ) == "DEFERRED"
    assert third.queue_depth == 2


@pytest.mark.asyncio
async def test_strict_order_reports_quarantined_head_without_skipping_pending(database) -> None:
    store = DurableIngestionStore(database, queue_capacity=20, max_attempts=1)
    await store.ingest_trade(trade("DURABLEQ", 410))
    await store.ingest_trade(trade("DURABLEQ", 411, 1))
    claimed = await store.claim("CANDLE_V1", limit=1, strict_order=True)
    assert await store.fail(claimed[0].outbox_id, RuntimeError("POISON"), retry_delay_seconds=0) == "QUARANTINED"

    result = await store.claim_detailed("CANDLE_V1", limit=1, strict_order=True)
    assert result.status == "TERMINAL_BLOCKED"
    assert result.terminal_blocker is not None
    assert result.terminal_blocker.aggregate_trade_id == 410
    async with database.acquire() as connection:
        assert await connection.fetchval(
            "SELECT status FROM ingestion_outbox WHERE symbol='DURABLEQ' AND aggregate_trade_id=411"
        ) == "PENDING"


@pytest.mark.asyncio
async def test_quarantined_head_is_reported_even_behind_older_deferred_rows(database) -> None:
    """DEFERRED rows are outside the strict order. An older DEFERRED row must not
    hide a QUARANTINED head: the worker would idle forever while reporting IDLE."""
    store = DurableIngestionStore(database, queue_capacity=20, max_attempts=1)
    await store.ingest_trade(trade("DURABLEQ", 400))
    await store.ingest_trade(trade("DURABLEQ", 410, 1))
    await store.ingest_trade(trade("DURABLEQ", 411, 2))
    async with database.acquire() as connection:
        await connection.execute(
            "UPDATE ingestion_outbox SET status='DEFERRED' WHERE symbol='DURABLEQ' AND aggregate_trade_id=400"
        )
    claimed = await store.claim("CANDLE_V1", limit=1, strict_order=True)
    assert claimed[0].aggregate_trade_id == 410
    assert await store.fail(claimed[0].outbox_id, RuntimeError("POISON"), retry_delay_seconds=0) == "QUARANTINED"

    result = await store.claim_detailed("CANDLE_V1", limit=1, strict_order=True)
    assert result.status == "TERMINAL_BLOCKED"
    assert result.terminal_blocker is not None and result.terminal_blocker.aggregate_trade_id == 410
    batch = await store.list_quarantined_batch("CANDLE_V1", 10)
    assert [item.aggregate_trade_id for item in batch] == [410]


@pytest.mark.asyncio
async def test_restart_replay_excludes_pending_and_includes_acknowledged_work(database) -> None:
    store = DurableIngestionStore(database)
    item = trade("DURABLEE", 500)
    await store.ingest_trade(item)
    assert await store.processed_trades_since("DURABLEE", BASE) == []
    claimed = await store.claim("CANDLE_V1", limit=1)
    assert await store.acknowledge(claimed[0].outbox_id, "f" * 64)
    replay = await store.processed_trades_since("DURABLEE", BASE)
    assert [value.trade_id for value in replay] == [500]


@pytest.mark.asyncio
async def test_real_runtime_reader_commits_before_separate_worker_enriches(database, monkeypatch) -> None:
    assert DATABASE_URL is not None
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "url-env")
    monkeypatch.setenv("TIM_ALLOW_DATABASE_URL_ENV_FOR_TESTS", "true")
    monkeypatch.setenv("TIM_RUNTIME_ENV", "test")
    monkeypatch.setenv("TIM_DURABLE_TEST_DATABASE_URL", DATABASE_URL)
    import main

    monkeypatch.setattr(main, "settings", replace(main.settings, dashboard_port=0))
    app = main.TIMApplication()
    assert app.enrichment_worker.lease_seconds == 300
    await app.database.connect()
    try:
        await app.restore_persisted_state()
        first = Trade("BTCUSDT", 100.0, 1.0, BASE, 1_000, False)
        second = Trade("BTCUSDT", 101.0, 1.0, BASE + timedelta(minutes=1), 1_001, False)
        await app.ingest_trade(first)
        async with app.database.acquire() as connection:
            assert await connection.fetchval(
                "SELECT status FROM ingestion_outbox WHERE symbol='BTCUSDT' AND aggregate_trade_id=1000"
            ) == "PENDING"
            assert await connection.fetchval("SELECT count(*) FROM candles WHERE symbol='BTCUSDT'") == 0
        assert (await app.enrichment_worker.run_once())["completed"] == 1
        await app.ingest_trade(second)
        assert (await app.enrichment_worker.run_once())["completed"] == 1
        async with app.database.acquire() as connection:
            assert await connection.fetchval(
                "SELECT count(*) FROM ingestion_outbox WHERE symbol='BTCUSDT' AND status='COMPLETED'"
            ) == 2
            assert await connection.fetchval(
                "SELECT count(*) FROM candles WHERE symbol='BTCUSDT' AND timeframe='1m'"
            ) == 1
    finally:
        await app.database.close()
        app.dashboard.server.server_close()


@pytest_asyncio.fixture
async def runtime(database, monkeypatch):
    """The real application on the test database, on 1m and 5m candles, without starting its services."""
    monkeypatch.setenv("TIM_DATABASE_SECRET_PROVIDER", "url-env")
    monkeypatch.setenv("TIM_ALLOW_DATABASE_URL_ENV_FOR_TESTS", "true")
    monkeypatch.setenv("TIM_RUNTIME_ENV", "test")
    monkeypatch.setenv("TIM_DURABLE_TEST_DATABASE_URL", DATABASE_URL)
    import main
    from src.data_ingestion import recovery

    settings = replace(main.settings, dashboard_port=0, timeframes=("1m", "5m"))
    monkeypatch.setattr(main, "settings", settings)
    monkeypatch.setattr(recovery, "settings", settings)
    async with database.acquire() as connection:  # a gap reads live_cutover_receipts
        await connection.execute((SRC / "database/migrations/006_live_cutover_deferred.sql").read_text(encoding="utf-8"))
    app = main.TIMApplication()
    await app.database.connect()
    try:
        await app.restore_persisted_state()
        yield app
    finally:
        await app.database.close()
        app.dashboard.server.server_close()


# A full hour, so that 1m and 5m candles start on their own boundary.
HOUR = BASE.replace(minute=0)


async def _feed(app, *trades: tuple[int, int, float, float]) -> None:
    """Store trades (id, seconds after HOUR, price, quantity), then let the worker finish them."""
    for trade_id, seconds, price, quantity in trades:
        await app.ingest_trade(Trade("BTCUSDT", price, quantity, HOUR + timedelta(seconds=seconds), trade_id, False))
    for _ in range(3 * len(trades)):
        await app.run_worker_once()
    async with app.database.acquire() as connection:
        assert await connection.fetchval("SELECT count(*) FROM ingestion_outbox WHERE status<>'COMPLETED'") == 0


async def _candle(app, timeframe: str) -> tuple:
    async with app.database.acquire() as connection:
        return tuple(await connection.fetchrow(
            """SELECT open,high,low,close,volume,trade_count FROM candles
               WHERE symbol='BTCUSDT' AND timeframe=$1 AND open_time=$2""",
            timeframe, HOUR,
        ))


@pytest.mark.asyncio
async def test_a_trade_whose_acknowledgement_failed_counts_once(runtime, monkeypatch) -> None:
    store = runtime.durable_store
    acknowledge, fail, failed = store.acknowledge, store.fail, []

    async def acknowledge_fails_once(outbox_id, *args, **kwargs):
        if not failed:
            failed.append(outbox_id)
            raise TimeoutError("TEST_ONLY database did not answer")
        return await acknowledge(outbox_id, *args, **kwargs)

    async def fail_without_wait(outbox_id, error, **kwargs):
        return await fail(outbox_id, error, **{**kwargs, "retry_delay_seconds": 0})

    monkeypatch.setattr(store, "acknowledge", acknowledge_fails_once)
    monkeypatch.setattr(store, "fail", fail_without_wait)
    await _feed(runtime, (1, 0, 100.0, 1.0), (2, 10, 101.0, 2.0), (3, 300, 102.0, 1.0))
    assert len(failed) == 1
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 101.0, 100.0, 101.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_late_trade_is_in_every_candle_it_belongs_to(runtime) -> None:
    # Trade 3 is older than trade 2: first within the running minute, then (trade 5) in a minute that is already closed
    # while its 5m candle still runs.
    await _feed(runtime, (1, 0, 100.0, 1.0), (2, 20, 101.0, 1.0), (3, 10, 90.0, 2.0))
    await _feed(runtime, (4, 70, 102.0, 1.0))
    assert await _candle(runtime, "1m") == (100.0, 101.0, 90.0, 101.0, 4.0, 3)
    await _feed(runtime, (5, 30, 200.0, 4.0), (6, 300, 103.0, 1.0))
    assert await _candle(runtime, "1m") == (100.0, 200.0, 90.0, 200.0, 8.0, 4)
    assert await _candle(runtime, "5m") == (100.0, 200.0, 90.0, 102.0, 9.0, 5)


@pytest.mark.asyncio
async def test_a_restart_with_waiting_trades_of_an_earlier_candle_keeps_its_first_trades(runtime) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0))
    await runtime.ingest_trade(Trade("BTCUSDT", 101.0, 2.0, HOUR + timedelta(seconds=10), 2, False))
    await runtime.restore_persisted_state(reset=True)
    await _feed(runtime, (3, 300, 103.0, 1.0))
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 101.0, 100.0, 101.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_restart_after_the_end_of_a_candle_still_closes_it(runtime) -> None:
    # The first trade of the next candle waits, so the finished one is known to nobody after the restart.
    await _feed(runtime, (1, 0, 100.0, 1.0), (2, 10, 101.0, 2.0))
    await runtime.ingest_trade(Trade("BTCUSDT", 103.0, 1.0, HOUR + timedelta(seconds=300), 3, False))
    await runtime.restore_persisted_state(reset=True)
    await runtime.enrichment_worker.run_once()
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 101.0, 100.0, 101.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_restart_does_not_close_a_candle_without_its_waiting_trades(runtime) -> None:
    # Trade 2 stays behind while trade 3, in a later candle, was already finished by the gap filler.
    await _feed(runtime, (1, 0, 100.0, 1.0))
    await runtime.ingest_trade(Trade("BTCUSDT", 90.0, 2.0, HOUR + timedelta(seconds=10), 2, False))
    await runtime.ingest_trade(Trade("BTCUSDT", 103.0, 1.0, HOUR + timedelta(seconds=300), 3, False))
    async with runtime.database.acquire() as connection:
        await connection.execute(
            """UPDATE ingestion_outbox SET status='COMPLETED',completed_at=now(),output_hash=repeat('0',64)
               WHERE aggregate_trade_id=3"""
        )
    await runtime.restore_persisted_state(reset=True)
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 100.0, 90.0, 90.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_late_trade_with_the_same_timestamp_keeps_the_order_of_the_exchange(runtime) -> None:
    await _feed(runtime, (2, 0, 110.0, 1.0))
    await _feed(runtime, (1, 0, 100.0, 1.0), (3, 300, 103.0, 1.0))
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 110.0, 100.0, 110.0, 2.0, 2)


@pytest.mark.asyncio
async def test_the_worker_does_not_undo_a_candle_that_was_completed_meanwhile(runtime) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0))
    # Stored by the gap filler, never seen by the worker.
    await runtime.ingest_trade(Trade("BTCUSDT", 90.0, 2.0, HOUR + timedelta(seconds=10), 2, False))
    async with runtime.database.acquire() as connection:
        await connection.execute(
            """UPDATE ingestion_outbox SET status='COMPLETED',completed_at=now(),output_hash=repeat('0',64)
               WHERE aggregate_trade_id=2"""
        )
    await _feed(runtime, (3, 300, 103.0, 1.0))
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 100.0, 90.0, 90.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_failed_restore_is_repeated_before_the_next_trade(runtime, monkeypatch) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0), (2, 10, 101.0, 2.0))
    read = runtime.durable_store.processed_trades_since

    async def no_answer(*_args):
        raise TimeoutError("TEST_ONLY database did not answer")

    monkeypatch.setattr(runtime.durable_store, "processed_trades_since", no_answer)
    with pytest.raises(TimeoutError):
        await runtime.restore_persisted_state(reset=True)
    await runtime.ingest_trade(Trade("BTCUSDT", 101.0, 1.0, HOUR + timedelta(seconds=20), 3, False))
    with pytest.raises(TimeoutError):
        await runtime.run_worker_once()
    async with runtime.database.acquire() as connection:  # the failure is not charged to the waiting trade
        assert await connection.fetchval("SELECT attempts FROM ingestion_outbox WHERE aggregate_trade_id=3") == 0
    monkeypatch.setattr(runtime.durable_store, "processed_trades_since", read)
    await _feed(runtime, (4, 300, 103.0, 1.0))
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 101.0, 100.0, 101.0, 4.0, 3)


@pytest.mark.asyncio
async def test_a_late_trade_corrects_a_candle_closed_by_a_trade_that_is_not_acknowledged(runtime, monkeypatch) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0))
    store = runtime.durable_store
    acknowledge, fail = store.acknowledge, store.fail

    async def no_answer(*_args, **_kwargs):
        raise TimeoutError("TEST_ONLY database did not answer")

    async def fail_without_wait(outbox_id, error, **kwargs):
        return await fail(outbox_id, error, **{**kwargs, "retry_delay_seconds": 0})

    monkeypatch.setattr(store, "acknowledge", no_answer)
    monkeypatch.setattr(store, "fail", fail_without_wait)
    # Through the store: the ingress would ask the exchange for the missing trade 2.
    await store.ingest_trade(Trade("BTCUSDT", 103.0, 1.0, HOUR + timedelta(seconds=300), 3, False))
    await runtime.run_worker_once()  # closes the candles, then the acknowledgement of trade 3 fails
    monkeypatch.setattr(store, "acknowledge", acknowledge)
    await store.ingest_trade(Trade("BTCUSDT", 90.0, 2.0, HOUR + timedelta(seconds=30), 2, False))
    await _feed(runtime, (4, 310, 103.0, 1.0))
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 100.0, 90.0, 90.0, 3.0, 2)


@pytest.mark.asyncio
async def test_a_restart_with_parent_reconciliation_does_not_go_back_over_waiting_minutes(runtime) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0))
    await runtime.ingest_trade(Trade("BTCUSDT", 101.0, 1.0, HOUR + timedelta(seconds=70), 2, False))
    await runtime.ingest_trade(Trade("BTCUSDT", 103.0, 1.0, HOUR + timedelta(seconds=300), 3, False))
    async with runtime.database.acquire() as connection:  # finished apart from the worker
        await connection.execute(
            """UPDATE ingestion_outbox SET status='COMPLETED',completed_at=now(),output_hash=repeat('0',64)
               WHERE aggregate_trade_id=3"""
        )
    runtime.repository.reconcile_parents = True
    await runtime.restore_persisted_state(reset=True)


@pytest.mark.asyncio
async def test_a_restart_looks_past_deferred_trades_for_the_last_finished_one(runtime) -> None:
    await _feed(runtime, (1, 0, 100.0, 1.0), (2, 10, 101.0, 2.0))
    await runtime.ingest_trade(Trade("BTCUSDT", 103.0, 1.0, HOUR + timedelta(seconds=300), 3, False))
    async with runtime.database.acquire() as connection:
        await connection.execute("UPDATE ingestion_outbox SET status='DEFERRED' WHERE aggregate_trade_id=3")
    await runtime.ingest_trade(Trade("BTCUSDT", 104.0, 1.0, HOUR + timedelta(seconds=301), 4, False))
    await runtime.restore_persisted_state(reset=True)
    await runtime.run_worker_once()
    assert await _candle(runtime, "1m") == await _candle(runtime, "5m") == (100.0, 101.0, 100.0, 101.0, 3.0, 2)


@pytest.mark.asyncio
async def test_two_concurrent_gap_resolvers_leave_the_cursor_normal(database) -> None:
    """Each resolver used to see the other's gap as still open, so at times neither wrote NORMAL; hence many runs."""
    store = DurableIngestionStore(database)
    for run in range(40):
        symbol = f"RESOLVERS{run}"
        for trade_id in range(100, 106):
            await store.ingest_trade(trade(symbol, trade_id))
        for first in (101, 103):
            await store.record_gap(symbol=symbol, missing_from_id=first, missing_to_id=first + 1, reason="TRADE_ID_GAP")
        await store.set_recovery_state(symbol, "GAP_DETECTED")
        gaps = [gap["gap_id"] for gap in await store.open_gaps(symbol)]
        assert await asyncio.gather(*(store.resolve_gap(gap) for gap in gaps)) == [True, True]
        assert (await store.get_cursor(symbol)).recovery_state == "NORMAL", run


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["resolve_gap", "resolve_gaps_through"])
async def test_failure_while_closing_leaves_the_gap_open_and_the_next_run_heals(database, monkeypatch, method) -> None:
    store = DurableIngestionStore(database)
    for trade_id in (100, 101, 102):
        await store.ingest_trade(trade("HEALS", trade_id))
    gap_id = await store.record_gap(symbol="HEALS", missing_from_id=101, missing_to_id=101, reason="TRADE_ID_GAP")
    await store.set_recovery_state("HEALS", "GAP_DETECTED")
    arguments = (gap_id,) if method == "resolve_gap" else ("HEALS", 102)

    async def timeout(*_args, **_kwargs):
        raise TimeoutError

    with monkeypatch.context() as broken:
        broken.setattr(store, "_write_cursor", timeout)
        with pytest.raises(TimeoutError):
            await getattr(store, method)(*arguments)
    assert [gap["gap_id"] for gap in await store.open_gaps("HEALS")] == [gap_id]
    assert await getattr(store, method)(*arguments)
    assert await store.open_gaps("HEALS") == []
    assert (await store.get_cursor("HEALS")).recovery_state == "NORMAL"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["resolve_gap", "resolve_gaps_through"])
async def test_a_gap_row_held_elsewhere_stays_open_and_does_not_stop_ingestion(database, method) -> None:
    store = DurableIngestionStore(database)
    for trade_id in (100, 101, 102):
        await store.ingest_trade(trade("HELD", trade_id))
    gap_id = await store.record_gap(symbol="HELD", missing_from_id=101, missing_to_id=101, reason="TRADE_ID_GAP")
    arguments = (gap_id,) if method == "resolve_gap" else ("HELD", 102)
    async with database.acquire() as other:
        async with other.transaction():
            await other.execute("SELECT 1 FROM ingestion_gap_incidents WHERE gap_id=$1 FOR UPDATE", gap_id)
            closing = asyncio.create_task(getattr(store, method)(*arguments))
            await asyncio.sleep(0.2)
            await asyncio.wait_for(store.ingest_trade(trade("HELD", 103)), 2)
            assert not await asyncio.wait_for(closing, 2)
    assert [gap["gap_id"] for gap in await store.open_gaps("HELD")] == [gap_id]
    assert await getattr(store, method)(*arguments)
    assert (await store.get_cursor("HELD")).recovery_state == "NORMAL"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["resolve_gap", "resolve_gaps_through"])
async def test_a_gap_row_held_only_briefly_is_waited_for_and_closed(database, method) -> None:
    store = DurableIngestionStore(database)
    for trade_id in (100, 101, 102):
        await store.ingest_trade(trade("BRIEF", trade_id))
    gap_id = await store.record_gap(symbol="BRIEF", missing_from_id=101, missing_to_id=101, reason="TRADE_ID_GAP")
    arguments = (gap_id,) if method == "resolve_gap" else ("BRIEF", 102)
    async with database.acquire() as other:
        async with other.transaction():
            await other.execute("UPDATE ingestion_gap_incidents SET status='CATCHING_UP' WHERE gap_id=$1", gap_id)
            closing = asyncio.create_task(getattr(store, method)(*arguments))
            await asyncio.sleep(0.1)
    assert await closing
    assert await store.open_gaps("BRIEF") == []
    assert (await store.get_cursor("BRIEF")).recovery_state == "NORMAL"


@pytest.mark.asyncio
async def test_a_gap_given_up_after_the_check_is_not_closed(database) -> None:
    store = DurableIngestionStore(database)
    await store.ingest_trade(trade("GIVENUP", 100))
    gap_id = await store.record_gap(symbol="GIVENUP", missing_from_id=100, missing_to_id=100, reason="TRADE_ID_GAP")
    await store.set_gap_status(gap_id, "IRREPARABLE", error="decided by a person")
    async with database.acquire() as connection:
        assert await store._close_verified_gaps(connection, "GIVENUP", [gap_id]) == 0
        assert await connection.fetchval("SELECT status FROM ingestion_gap_incidents WHERE gap_id=$1", gap_id) == "IRREPARABLE"


@pytest.mark.asyncio
@pytest.mark.parametrize('statuses', [[], ['COMPLETED'], ['PENDING', 'PROCESSING', 'RETRY', 'QUARANTINED', 'COMPLETED']])
async def test_metrics_queue_population_and_oldest_ignore_completed(database, statuses):
    store = DurableIngestionStore(database)
    for i, status in enumerate(statuses):
        await store.ingest_trade(trade('METRICS', 100 + i, i))
        async with database.acquire() as connection:
            await connection.execute("UPDATE ingestion_outbox SET status=$1,created_at=$2,completed_at=CASE WHEN $1='COMPLETED' THEN now() END,output_hash=CASE WHEN $1='COMPLETED' THEN repeat('0',64) END WHERE aggregate_trade_id=$3", status, BASE + timedelta(seconds=i), 100+i)
    before = datetime.now(timezone.utc)
    result = await store.metrics_snapshot('METRICS')
    after = datetime.now(timezone.utc)
    active = [i for i, status in enumerate(statuses) if status != 'COMPLETED']
    assert result['queue_depth'] == len(active)
    assert result['queue_quarantined'] == statuses.count('QUARANTINED')
    if active:
        oldest = BASE + timedelta(seconds=min(active))
        assert (before-oldest).total_seconds() <= result['queue_oldest_age'] <= (after-oldest).total_seconds()
    else:
        assert result['queue_oldest_age'] is None
