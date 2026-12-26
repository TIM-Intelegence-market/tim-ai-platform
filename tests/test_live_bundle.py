"""Live trades stored in bundles must leave exactly what the single-trade path leaves (22.12.2026)."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.data_ingestion.binance_ws import BinanceTradeStream, StreamClosed, _End
from src.data_ingestion.durable import DurableIngestionStore
from src.data_ingestion.ingress import DurableIngress
from src.data_ingestion.latency import LatencyLog
from src.database.repository import MarketRepository
from src.orderflow import live_state
from tests.test_durable_ingestion_database_v2 import DATABASE_URL, database, trade  # noqa: F401

needs_database = pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")
pytestmark = pytest.mark.xdist_group("postgres-test-db")  # the database fixture empties the shared test database


async def _picture(database, symbol: str) -> dict:  # noqa: F811
    async with database.acquire() as connection:
        raw = await connection.fetch("SELECT aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source FROM agg_trades "
                                     "WHERE symbol=$1 ORDER BY aggregate_trade_id", symbol)
        outbox = await connection.fetch("SELECT aggregate_trade_id,worker_name,status,source,market,data_type,worker_version,max_attempts,"
                                        "attempts,input_hash FROM ingestion_outbox WHERE symbol=$1 ORDER BY aggregate_trade_id", symbol)
        cursor = await connection.fetchrow("SELECT last_aggregate_trade_id,last_event_time,last_trade_time,recovery_state,cursor_version "
                                           "FROM ingestion_cursors WHERE symbol=$1", symbol)
        gaps = await connection.fetchval("SELECT count(*) FROM ingestion_gap_incidents WHERE symbol=$1", symbol)
    return {"raw": [tuple(r) for r in raw], "outbox": [tuple(r) for r in outbox], "cursor": tuple(cursor), "gaps": gaps}


@needs_database
@pytest.mark.asyncio
async def test_a_bundle_leaves_the_same_rows_as_single_trades(database) -> None:  # noqa: F811
    single, bundled = DurableIngestionStore(database, queue_capacity=4), DurableIngestionStore(database, queue_capacity=4)
    await single.ingest_trade(trade("BUNDLEA", 100))
    for i in range(1, 8):
        last = await single.ingest_trade(trade("BUNDLEA", 100 + i, i))
    one = await _picture(database, "BUNDLEA")
    async with database.acquire() as connection:  # same starting point for the second way
        for table in ("ingestion_outbox", "ingestion_cursors", "agg_trades", "ingestion_metrics"):
            await connection.execute(f"DELETE FROM {table}")
    await bundled.ingest_trade(trade("BUNDLEA", 100))
    assert await bundled.ingest_live_bundle([trade("BUNDLEA", 100 + i, i) for i in range(1, 4)]) is not None
    result = await bundled.ingest_live_bundle([trade("BUNDLEA", 100 + i, i) for i in range(4, 8)])
    assert await _picture(database, "BUNDLEA") == one
    assert [row[2] for row in one["outbox"]] == ["PENDING"] * 4 + ["DEFERRED"] * 4  # the capacity rule, trade by trade
    assert (result.queue_depth, result.cursor.last_aggregate_trade_id) == (last.queue_depth, 107)
    assert result.cursor.cursor_hash == (await bundled.get_cursor("BUNDLEA")).cursor_hash
    snapshot = await bundled.metrics_snapshot("BUNDLEA")
    assert json.dumps(snapshot, default=str).count("received_total") >= 1


@needs_database
@pytest.mark.asyncio
async def test_anything_unusual_is_left_to_the_single_path(database) -> None:  # noqa: F811
    store = DurableIngestionStore(database)
    assert await store.ingest_live_bundle([trade("BUNDLEB", 1), trade("BUNDLEB", 2)]) is None  # no cursor yet
    await store.ingest_trade(trade("BUNDLEB", 10))
    before = await _picture(database, "BUNDLEB")
    for unusual in ([trade("BUNDLEB", 12), trade("BUNDLEB", 13)],   # a gap in front
                    [trade("BUNDLEB", 11), trade("BUNDLEB", 13)],   # a hole inside
                    [trade("BUNDLEB", 10), trade("BUNDLEB", 11)],   # a duplicate
                    [trade("BUNDLEB", 9)], []):                     # behind the cursor, nothing
        assert await store.ingest_live_bundle(unusual) is None
        assert await _picture(database, "BUNDLEB") == before        # and nothing was written
    ingress = DurableIngress(store)
    assert await ingress.ingest_bundle([trade("BUNDLEB", 10), trade("BUNDLEB", 11, 1)]) is None  # the caller goes one by one
    assert await _picture(database, "BUNDLEB") == before


@needs_database
@pytest.mark.asyncio
async def test_an_invalid_trade_does_not_cost_the_valid_ones_before_it(database) -> None:  # noqa: F811
    """Codex 23.12.2026: validation before the cursor check dropped the whole bundle, the single path had stored 11."""
    store = DurableIngestionStore(database)
    await store.ingest_trade(trade("BUNDLEE", 10))
    future = dataclasses.replace(trade("BUNDLEE", 12), event_time=datetime.now(timezone.utc) + timedelta(minutes=5))
    assert await store.ingest_live_bundle([trade("BUNDLEE", 11), future]) is None
    ingress = DurableIngress(store)
    await ingress(trade("BUNDLEE", 11))
    with pytest.raises(ValueError):
        await ingress(future)
    assert (await store.get_cursor("BUNDLEE")).last_aggregate_trade_id == 11


@needs_database
@pytest.mark.asyncio
async def test_counters_and_the_cursor_time_match_the_single_path(database) -> None:  # noqa: F811
    store = DurableIngestionStore(database)

    async def counters() -> dict:
        async with database.acquire() as con:
            rows = await con.fetch("SELECT metric_name,numeric_value AS value FROM ingestion_metrics WHERE metric_name = ANY($1)",
                                   ["received_total", "raw_persisted_total", "outbox_deferred_total", "rejected_total"])
        return {row["metric_name"]: float(row["value"]) for row in rows}

    await store.ingest_trade(trade("BUNDLEF", 10))
    before = await counters()
    timing: dict = {}
    await store.ingest_live_bundle([trade("BUNDLEF", 11 + i, i) for i in range(4)], timing=timing)
    cursor_after_bundle = (await store.get_cursor("BUNDLEF")).last_persisted_at
    after = await counters()
    assert after["received_total"] - before["received_total"] == 4
    assert after["raw_persisted_total"] - before["raw_persisted_total"] == 4
    assert after.get("outbox_deferred_total", 0) == before.get("outbox_deferred_total", 0)
    depth = (await store.ingest_live_bundle([trade("BUNDLEF", 15)])).queue_depth
    tight = DurableIngestionStore(database, queue_capacity=depth + 1)
    await tight.ingest_live_bundle([trade("BUNDLEF", 16 + i, i) for i in range(3)])  # one place left: 1 live, 2 deferred
    assert (await counters())["outbox_deferred_total"] - after.get("outbox_deferred_total", 0) == 2
    assert timing["connection"] <= timing["locked"] <= timing["committed"]
    async with database.acquire() as con:
        stored = await con.fetchval("SELECT ingest_timestamp FROM agg_trades WHERE symbol='BUNDLEF' AND aggregate_trade_id=14")
    assert cursor_after_bundle == stored
    single: dict = {}
    result = await DurableIngress(store)(trade("BUNDLEF", 19), single)  # the single path carries the same stamps
    assert not result.duplicate and single["connection"] <= single["locked"] <= single["committed"] and single["duplicate"] == 0.0
    again: dict = {}
    assert (await DurableIngress(store)(trade("BUNDLEF", 19), again)).duplicate and again["duplicate"] == 1.0


@needs_database
@pytest.mark.asyncio
async def test_a_stored_id_above_the_cursor_and_a_crash_roll_the_whole_bundle_back(database, monkeypatch) -> None:  # noqa: F811
    store = DurableIngestionStore(database)
    await store.ingest_trade(trade("BUNDLEC", 20))
    async with database.acquire() as connection:  # e.g. written by another process: the payload check belongs to the single path
        await connection.execute("INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source) "
                                 "SELECT symbol,22,trade_time,price,quantity,buyer_is_maker,source FROM agg_trades WHERE symbol='BUNDLEC'")
    before = await _picture(database, "BUNDLEC")
    assert await store.ingest_live_bundle([trade("BUNDLEC", 21, 1), trade("BUNDLEC", 22, 2)]) is None
    assert await _picture(database, "BUNDLEC") == before

    async def crash(_connection, name, _value, _metadata=None):
        if name == "queue_depth":
            raise RuntimeError("TEST_ONLY crash before commit")

    monkeypatch.setattr(store, "_gauge", crash)
    with pytest.raises(RuntimeError):
        await store.ingest_live_bundle([trade("BUNDLEC", 21, 1)])
    assert await _picture(database, "BUNDLEC") == before


@needs_database
@pytest.mark.asyncio
async def test_two_writers_never_store_a_trade_twice_or_skip_one(database) -> None:  # noqa: F811
    first, second = DurableIngestionStore(database), DurableIngestionStore(database)
    await first.ingest_trade(trade("BUNDLED", 0))
    bundles = [[trade("BUNDLED", start + i, start + i) for i in range(5)] for start in range(1, 101, 5)]

    async def write(store):
        done = 0
        for bundle in bundles:
            done += await store.ingest_live_bundle(bundle) is not None
        return done

    won = await asyncio.gather(write(first), write(second))
    picture = await _picture(database, "BUNDLED")
    assert sum(won) == len(bundles) and [row[0] for row in picture["raw"]] == list(range(0, 101))
    assert [row[0] for row in picture["outbox"]] == list(range(0, 101)) and picture["cursor"][0] == 100


def _raw(trade_id: int) -> str:
    return json.dumps({"e": "aggTrade", "s": "BTCUSDT", "a": trade_id, "p": "65000.1", "q": "0.02", "T": 1767225600000 + trade_id, "m": False})


@pytest.mark.asyncio
async def test_the_stream_hands_over_what_is_waiting_in_order_and_keeps_trades_before_the_end() -> None:
    seen: list[tuple[list[int], bool]] = []
    recovered: list[int] = []

    async def handler(trades, received, single):
        assert len(received) == len(trades) and all(abs(wall - time.time()) < 5 and mono <= time.monotonic() for wall, mono in received)
        seen.append(([t.trade_id for t in trades], single))
        return single or trades[0].trade_id != 4  # the bundle 4,5 is "not a plain bundle"

    async def single(_trade):
        raise AssertionError("the single handler is not used with a bundle handler")

    async def recover(first):
        recovered.append(first.trade_id)

    stream = BinanceTradeStream("wss://example.invalid", "BTCUSDT", single, bundle_handler=handler, bundle_size=3,
                                recovery_handler=recover, recovery_on_connect=True)
    queue: asyncio.Queue = asyncio.Queue()
    at = (time.time(), time.monotonic())
    for item in [(_raw(i), at) for i in range(1, 6)] + [("{broken", at), (_raw(6), at)]:
        queue.put_nowait(item)
    queue.put_nowait(_End(StreamClosed("server closed")))
    with pytest.raises(StreamClosed):
        await stream._process(queue)
    assert seen == [([1, 2, 3], False), ([4, 5], False), ([4], True), ([5], True), ([6], False)] and recovered == [1]


@pytest.mark.asyncio
async def test_a_message_that_ends_the_stream_does_not_cost_the_trades_before_it() -> None:
    """Codex 23.12.2026: JSON ``null`` raises outside the skipped parse errors; trades 1 and 2 must be stored first."""
    seen: list[int] = []

    async def handler(trades, _received, _single):
        seen.extend(t.trade_id for t in trades)
        return True

    async def unused(_trade):
        raise AssertionError

    stream = BinanceTradeStream("wss://example.invalid", "BTCUSDT", unused, bundle_handler=handler, bundle_size=5)
    queue: asyncio.Queue = asyncio.Queue()
    at = (time.time(), time.monotonic())
    for raw in (_raw(1), _raw(2), "null", _raw(3)):
        queue.put_nowait((raw, at))
    with pytest.raises(AttributeError):
        await stream._process(queue)
    assert seen == [1, 2]
    only_bad = BinanceTradeStream("wss://example.invalid", "BTCUSDT", unused, bundle_handler=handler, bundle_size=5)
    queue = asyncio.Queue()
    queue.put_nowait(("{broken", at))
    queue.put_nowait(_End(StreamClosed("server closed")))
    with pytest.raises(StreamClosed):
        await only_bad._process(queue)
    assert only_bad._healthy_since is None  # no stored trade, no healthy connection


def test_the_switch_is_off_when_not_set_and_capped() -> None:
    import main

    assert [main.live_bundle_size(v) for v in (None, "", "0", "1", "2", "500", "501", "-3")] == [0, 0, 0, 1, 2, 500, 500, 0]
    assert [main.orderflow_interval(v) for v in (None, "", "1", "0.1", "30", "x", "inf", "nan")] == [10.0, 10.0, 1.0, 0.5, 30.0, 10.0, 10.0, 10.0]


@pytest.mark.asyncio
async def test_one_by_one_keeps_the_timeout_per_trade() -> None:
    """Codex 23.12.2026: two slow trades of one bundle must not share one timeout."""
    async def handler(trades, _received, single):
        if single:
            await asyncio.sleep(0.06)
        return single

    async def unused(_trade):
        raise AssertionError

    stream = BinanceTradeStream("wss://example.invalid", "BTCUSDT", unused, bundle_handler=handler, bundle_size=3, handler_timeout=0.1)
    queue: asyncio.Queue = asyncio.Queue()
    for i in range(1, 4):
        queue.put_nowait((_raw(i), (time.time(), time.monotonic())))
    queue.put_nowait(_End(StreamClosed("server closed")))
    with pytest.raises(StreamClosed):  # 3 x 0.06 s is more than one timeout, yet no HandlerTimeout
        await stream._process(queue)


def test_the_latency_log_measures_the_same_trades_end_to_end(tmp_path) -> None:
    base = 1_800_000_000.0
    clock = [base + 1]
    log = LatencyLog(tmp_path / "latency.jsonl", clock=lambda: clock[0])
    log.add([base, base + 0.1], [(base + 0.2, 9.7), (base + 0.25, 9.75)],
            {"start": 10.0, "connection": 10.01, "locked": 10.03, "committed": 10.05, "committed_wall": base + 0.5})
    log.add([base - 3.0], [(base + 0.4, 10.9)], {"start": 11.0, "committed": 11.2, "committed_wall": base + 0.9}, single_path=True)
    log.failed(4)
    line = log.flush()
    assert (line["trades"], line["bundles"], line["single_path_bundles"], line["over_2s"], line["failed_trades"]) == (3, 2, 1, 1, 4)
    assert line["exchange_to_commit"]["max"] == 3.9 and line["exchange_to_commit"]["p50"] == 0.5
    assert line["receive_to_start"]["max"] == 0.3  # monotonic: start 10.0 - received 9.7
    assert line["connection_to_lock"] == {"p50": 0.02, "p95": 0.02, "p99": 0.02, "max": 0.02}
    assert json.loads((tmp_path / "latency.jsonl").read_text())["trades"] == 3 and log.flush() is None
    log.add([base] * 3, [(base, 1.0)] * 3, {"start": 1.0, "connection": 1.1, "locked": 1.2, "committed": 1.3, "committed_wall": base + 61})
    log.add([base], [(base, 2.0)], {"start": 2.0, "connection": 2.5, "locked": 2.6, "committed": 2.7, "committed_wall": base + 61})
    assert log.snapshot()["start_to_connection"]["p50"] == 0.1  # weighted per trade: 3 of 4 trades waited 0.1 s
    quiet = LatencyLog(tmp_path / "quiet.jsonl", clock=lambda: clock[0])
    quiet.failed(2)
    quiet.duplicate(1)
    clock[0] = base + 130  # two minutes later: the old minute is written, the failure belongs to the new one
    quiet.failed(5)
    first = json.loads((tmp_path / "quiet.jsonl").read_text())
    assert (first["minute"], first["trades"], first["failed_trades"], first["duplicate_trades"]) == (base // 60 * 60, 0, 2, 1)
    second = quiet.flush()
    assert (second["minute"], second["failed_trades"]) == ((base + 130) // 60 * 60, 5)


def test_a_minute_without_trades_leaves_a_line(tmp_path) -> None:
    """26.12.2026, 06:46: nothing arrived, and the record went from 06:45 to 06:47 as if nothing had happened."""
    log = LatencyLog(tmp_path / "latency.jsonl")
    for minute in (0, 60, 240, 300, 300, 240, 360, 360 + 90_000):  # two writers may share a minute; a clock may jump
        log.write({"minute": minute, "trades": 5, "writer": "rust"})
    lines = [json.loads(line) for line in (tmp_path / "latency.jsonl").read_text().splitlines()]
    assert [line["minute"] for line in lines] == [0, 60, 120, 180, 240, 300, 300, 240, 360, 90_360]
    assert [line for line in lines if line.get("no_data")] == [
        {"minute": minute, "trades": 0, "no_data": True, "writer": "rust"} for minute in (120, 180)]


@needs_database
@pytest.mark.asyncio
async def test_a_late_trade_reaches_the_orderflow_state_from_the_store(database) -> None:  # noqa: F811
    store, repository = DurableIngestionStore(database), MarketRepository(database)
    for number in (10, 12):
        await store.ingest_trade(trade("LATE", number))
    tracker = live_state.LiveOrderflowTracker("LATE", 5.0)
    since = await live_state.follow(tracker, repository, datetime.now(timezone.utc) - timedelta(days=1))
    assert [gap[:2] for gap in tracker.missing()] == [(11, 11)] and tracker.ingested == 2
    async with database.acquire() as connection:  # as a gap filler leaves it: stored below the cursor
        await connection.execute("""INSERT INTO agg_trades (symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source)
            SELECT symbol,11,trade_time,price,quantity,buyer_is_maker,source FROM agg_trades WHERE symbol='LATE' AND aggregate_trade_id=10
            ON CONFLICT DO NOTHING""")
    await live_state.follow(tracker, repository, since)
    assert tracker.missing() == [] and tracker.ingested == 3
