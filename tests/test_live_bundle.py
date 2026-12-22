"""Live trades stored in bundles must leave exactly what the single-trade path leaves (22.12.2026)."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from src.data_ingestion.binance_ws import BinanceTradeStream, StreamClosed, _End
from src.data_ingestion.durable import DurableIngestionStore
from src.data_ingestion.ingress import DurableIngress
from src.data_ingestion.latency import LatencyLog
from tests.test_durable_ingestion_database_v2 import DATABASE_URL, database, trade  # noqa: F401

needs_database = pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")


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
    result = await ingress.ingest_bundle([trade("BUNDLEB", 10), trade("BUNDLEB", 11, 1)])  # duplicate, then new: one by one
    assert result.cursor.last_aggregate_trade_id == 11 and (await _picture(database, "BUNDLEB"))["gaps"] == 0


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
    seen: list[list[int]] = []
    recovered: list[int] = []

    async def handler(trades, received):
        assert len(received) == len(trades) and all(abs(at - time.time()) < 5 for at in received)
        seen.append([t.trade_id for t in trades])

    async def single(_trade):
        raise AssertionError("the single handler is not used with a bundle handler")

    async def recover(first):
        recovered.append(first.trade_id)

    stream = BinanceTradeStream("wss://example.invalid", "BTCUSDT", single, bundle_handler=handler, bundle_size=3,
                                recovery_handler=recover, recovery_on_connect=True)
    queue: asyncio.Queue = asyncio.Queue()
    for item in [(_raw(i), time.time()) for i in range(1, 6)] + [("{broken", time.time()), (_raw(6), time.time())]:
        queue.put_nowait(item)
    queue.put_nowait(_End(StreamClosed("server closed")))
    with pytest.raises(StreamClosed):
        await stream._process(queue)
    assert seen == [[1, 2, 3], [4, 5], [6]] and recovered == [1]


def test_the_latency_log_measures_the_same_trades_end_to_end(tmp_path) -> None:
    log = LatencyLog(tmp_path / "latency.jsonl")
    base = 1_800_000_000.0
    log.add([base, base + 0.1], [base + 0.2, base + 0.25], {"start": 10.0, "connection": 10.01, "locked": 10.03, "committed": 10.05,
                                                              "committed_wall": base + 0.5})
    log.add([base - 3.0], [base + 0.4], {"start": 11.0, "committed": 11.2, "committed_wall": base + 0.9}, single_path=True)
    line = log.flush()
    assert (line["trades"], line["bundles"], line["single_path_bundles"], line["over_2s"]) == (3, 2, 1, 1)
    assert line["exchange_to_commit"]["max"] == 3.9 and line["exchange_to_commit"]["p50"] == 0.5
    assert line["connection_to_lock"] == {"p50": 0.02, "p95": 0.02, "p99": 0.02, "max": 0.02}
    assert json.loads((tmp_path / "latency.jsonl").read_text())["trades"] == 3 and log.flush() is None
