"""The Rust store (tools/rust/receiver/src/db.rs) leaves in TIM's tables what the Python store leaves, and survives crashes.

Needs the built program and TIM_DURABLE_TEST_DATABASE_URL with a database whose name begins with tim_engine_test: the store refuses others.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import signal
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest

from src.data_ingestion.durable import DurableIngestionStore, cursor_hash
from src.database.connection import Database
from src.models.market_data import Trade
from src.research_lab.depth.book import to_units
from tests.test_engine_rust import _time
from tests.test_receiver_rust import BINARY, Exchange, _record
from tools.rust.receiver import pruefen

URL = os.getenv("TIM_DURABLE_TEST_DATABASE_URL", "")
READY = URL.rsplit("/", 1)[-1].startswith("tim_engine_test")
STORE = BINARY.with_name("tim-store")
pytestmark = pytest.mark.skipif(not (READY and STORE.exists()) and not os.environ.get("TIM_ENGINE_REQUIRED"),
                                reason="Rust store not built or no tim_engine_test database")
TABLES = "ingestion_outbox,ingestion_cursors,ingestion_gap_incidents,ingestion_metrics,agg_trades"


@pytest.fixture
def url() -> str:
    """The test database with TIM's schema and empty tables."""
    assert READY

    async def prepare() -> None:
        database = Database(URL, min_size=1, max_size=1)
        await database.connect()
        await database.initialize_schema()
        async with database.acquire() as connection:
            await connection.execute(f"DROP TABLE IF EXISTS engine_trade_availability; TRUNCATE {TABLES} CASCADE")
        await database.close()

    asyncio.run(prepare())
    return URL


def _raw(rng: random.Random, number: int) -> dict:
    price = rng.choice((f"{rng.randint(100, 9_999_999) / 100:.2f}", "60000", "0.00001000", "100000.1"))
    qty = rng.choice((f"{rng.randint(1, 900_000) / 1e5:.5f}", "0.00001", "0.00010", "1", "0.00000001", "123.45678901"))
    return {"a": number, "p": price, "q": qty, "T": NOW + number * 37 + rng.choice((0, 0, -200)), "m": rng.random() < 0.5}


NOW = int(time.time() * 1000) // 86_400_000 * 86_400_000 - 3_600_000  # yesterday 23:00 UTC, whole seconds included


async def _picture(connection: asyncpg.Connection) -> dict:
    cursor = await connection.fetchrow("SELECT * FROM ingestion_cursors")
    assert cursor["cursor_hash"] == cursor_hash(**{k: cursor[k] for k in (
        "symbol", "last_aggregate_trade_id", "last_event_time", "last_trade_time", "last_persisted_at", "recovery_state")})
    assert cursor["last_persisted_at"] == await connection.fetchval(
        "SELECT ingest_timestamp FROM agg_trades WHERE aggregate_trade_id=$1", cursor["last_aggregate_trade_id"])

    async def rows(query: str) -> list[tuple]:
        return [tuple(r) for r in await connection.fetch(query)]

    return {
        "raw": await rows("SELECT symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source FROM agg_trades ORDER BY 2"),
        "outbox": await rows("SELECT outbox_id,worker_name,idempotency_key,source,market,symbol,data_type,aggregate_trade_id,status,attempts,"
                             "max_attempts,input_hash,worker_version FROM ingestion_outbox ORDER BY aggregate_trade_id"),
        "gaps": await rows("SELECT gap_id,source,market,symbol,data_type,missing_from_id,missing_to_id,gap_started_at,gap_ended_at,reason,status,"
                           "resolved_at IS NULL,details FROM ingestion_gap_incidents ORDER BY missing_from_id,missing_to_id"),
        "cursor": tuple(cursor[k] for k in ("last_aggregate_trade_id", "last_event_time", "last_trade_time", "cursor_version", "recovery_state")),
        "metrics": await rows("SELECT metric_name,metric_kind,numeric_value,metadata::text FROM ingestion_metrics WHERE metric_name<>'source_to_store_latency' ORDER BY 1"),
    }


def _batches(rng: random.Random) -> list[list[dict]]:
    """Trades in order, with holes that are partly filled later, repeats, and repeats inside a batch."""
    trades = [_raw(rng, 5000 + i) for i in range(rng.randint(150, 500))]
    late, batches, at = [], [], 0
    while at < len(trades):
        size = rng.choice((1, 1, 2, 7, 40, 150))
        batch, at = trades[at : at + size], at + size
        if rng.random() < 0.4 and len(batch) > 2:
            first = rng.randrange(1, len(batch))
            lost = batch[first : first + rng.randint(1, 30)]
            batch = batch[:first] + batch[first + len(lost) :]
            late.append(lost)
        if rng.random() < 0.3 and batches:
            batch = batch + rng.sample(batches[-1], min(3, len(batches[-1])))
        if rng.random() < 0.2:
            batch = batch + batch[:2]
        batches.append(batch)
        if late and rng.random() < 0.5:
            lost = late.pop(rng.randrange(len(late)))
            batches.append(lost if rng.random() < 0.6 else rng.sample(lost, max(1, len(lost) // 2)))
    return [b for b in batches if b]


@pytest.mark.parametrize("seed", range(24))
def test_the_same_rows_as_python(seed: int, url: str) -> None:
    rng = random.Random(seed)
    batches = _batches(rng)
    queue, historical = rng.choice(((50_000, 1_000), (60, 20), (200, 0), (30, 30)))
    lines = []
    for number, batch in enumerate(batches):
        lines += [f"T {NOW + 60_000_000 + number} {json.dumps(t)}" for t in sorted(batch, key=lambda t: t["a"])] + ["C", "P"]

    async def compare() -> None:
        database = Database(url, min_size=1, max_size=2)
        await database.connect()
        store = DurableIngestionStore(database, queue_capacity=queue, historical_queue_capacity=historical)
        progress = []
        async with database.acquire() as connection:
            for batch in batches:
                for t in sorted(batch, key=lambda t: t["a"]):
                    await store.ingest_trade(Trade("BTCUSDT", float(t["p"]), float(t["q"]), _time(t["T"]), t["a"], t["m"]))
                for gap in await connection.fetch("SELECT gap_id FROM ingestion_gap_incidents WHERE status='OPEN'"):
                    await store.resolve_gap(gap["gap_id"])
                have = {r[0] for r in await connection.fetch("SELECT aggregate_trade_id FROM agg_trades")}
                progress.append((min(have), max(have), set(range(min(have), max(have))) - have))
            python = await _picture(connection)
            await connection.execute(f"TRUNCATE {TABLES} CASCADE")
            done = subprocess.run([str(STORE), "BTCUSDT", str(queue), str(historical)], input="\n".join(lines) + "\nL 0\n",
                                  capture_output=True, text=True, timeout=60, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
            assert done.returncode == 0 and done.stderr == "", done.stderr
            rust = await _picture(connection)
        await database.close()
        for part in python:
            assert rust[part] == python[part], part
        out = done.stdout.splitlines()
        assert out[:-1:2] == ["Ok(())"] * len(batches)
        shown = [json.loads(line) for line in out[1:-1:2]]
        assert [(p["first_id"], p["last_id"], {i for a, b in p["gaps"] for i in range(a, b + 1)}) for p in shown] == progress
        first: dict = {}
        for number, batch in enumerate(batches):
            for t in batch:
                first.setdefault(t["a"], [t["a"], t["T"], NOW + 60_000_000 + number, to_units(t["p"]), to_units(t["q"])])
        assert json.loads(out[-1]) == [first[i] for i in sorted(first)]  # with the first arrival

    asyncio.run(compare())


def test_what_others_do_with_the_open_work_counts_at_once(url: str) -> None:
    """Another writer fills the shared queue and a worker empties it: capacity, depth and high water are never from memory."""

    async def run() -> None:
        connection, rng = await asyncpg.connect(url), random.Random(1)
        store = await asyncio.create_subprocess_exec(str(STORE), "BTCUSDT", "55", "20", stdin=-1, stdout=-1, env={"TIM_ENGINE_TEST_DATABASE_URL": url})

        async def commit(numbers: range) -> tuple[float, float, int]:
            lines = [f"T {NOW + 60_000_000} {json.dumps(_raw(rng, n))}\n" for n in numbers] + ["C\n"]
            store.stdin.write("".join(lines).encode())
            assert await asyncio.wait_for(store.stdout.readline(), 10) == b"Ok(())\n"
            depth, high = [await connection.fetchval("SELECT numeric_value FROM ingestion_metrics WHERE metric_name=$1", name)
                           for name in ("queue_depth", "queue_high_water")]
            return depth, high, await connection.fetchval("SELECT count(*) FROM ingestion_outbox WHERE status='DEFERRED'")

        assert await commit(range(100, 140)) == (40, 40, 0)
        await connection.execute("UPDATE ingestion_outbox SET status='COMPLETED',completed_at=clock_timestamp(),output_hash=input_hash")
        assert await commit(range(150, 160)) == (10, 40, 0)
        await connection.execute("INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source) "
                                 "SELECT 'ETHUSDT',i,now(),1,1,true,'BINANCE_SPOT_AGGTRADE' FROM generate_series(1,45) i")
        await connection.execute(
            "INSERT INTO ingestion_outbox(outbox_id,worker_name,idempotency_key,source,market,symbol,data_type,aggregate_trade_id,input_hash,worker_version) "
            "SELECT lpad(i::text,64,'0'),'CANDLE_V1',lpad(i::text,64,'0'),'BINANCE','SPOT','ETHUSDT','AGG_TRADE',i,repeat('0',64),'1.0.0' FROM generate_series(1,45) i")
        assert await commit(range(160, 162)) == (55, 55, 2)  # full: both wait
        store.stdin.close()
        await store.wait()
        await connection.close()

    asyncio.run(run())


def test_the_progress_begins_two_days_before_the_newest_trade(url: str) -> None:
    """What is older stays as it is: nothing is claimed about it, and storing one of these trades makes no gap up to today."""
    day, rng = 86_400_000, random.Random(3)

    def trade(number: int, ms: int) -> str:
        return f"T {NOW} {json.dumps({**_raw(rng, number), 'T': NOW - 5 * day + ms})}"

    old = [trade(n, n) for n in (10, 11, 14, 15)]
    # Ids and times cross at the border: 20 is later than 21.
    new = [trade(20, 3 * day + 5), trade(21, 3 * day + 1), trade(22, 3 * day + 9), trade(30, 5 * day), trade(31, 5 * day)]

    def store(*lines: str) -> list[str]:
        done = subprocess.run([str(STORE), "BTCUSDT", "50000", "1000"], input="\n".join(lines) + "\n", capture_output=True, text=True,
                              timeout=30, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines()

    assert json.loads(store(*old, *new, "C", "P")[1])["gaps"] == [[12, 13], [16, 19], [23, 29]]  # its own trades since the start
    # The gap across the border is told as well: nobody knows when its trades were.
    after = {"first_id": 20, "last_id": 31, "gaps": [[16, 19], [23, 29]]}
    out = store("P", trade(12, 12), "C", "P", trade(23, 4 * day), "C", "P", trade(17, 17), "C", "P", f"L {NOW - 5 * day}", f"L {NOW - 2 * day}")
    assert [json.loads(out[i]) for i in (0, 2, 4, 6)] == [
        after, after, {**after, "gaps": [[16, 19], [24, 29]]}, {**after, "gaps": [[16, 16], [18, 19], [24, 29]]}]
    assert [t[0] for t in json.loads(out[7])] == [10, 11, 12, 14, 15, 17, 20, 21, 22, 23, 30, 31]
    assert [t[0] for t in json.loads(out[8])] == [17, 20, 21, 22, 23, 30, 31]

    async def open_gaps() -> list[tuple]:
        connection = await asyncpg.connect(url)
        found = await connection.fetch("SELECT missing_from_id,missing_to_id FROM ingestion_gap_incidents WHERE status='OPEN' ORDER BY 1")
        await connection.close()
        return [tuple(r) for r in found]

    assert asyncio.run(open_gaps()) == [(12, 13), (16, 19), (23, 29)]  # none of them is filled


class _Store:
    """The Rust store as a process that is asked line by line."""

    def __init__(self, url: str) -> None:
        self.process = subprocess.Popen([str(STORE), "BTCUSDT", "50000", "1000"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                        env={"TIM_ENGINE_TEST_DATABASE_URL": url})

    def ask(self, *lines: str) -> str:
        self.process.stdin.write("\n".join(lines) + "\n")
        self.process.stdin.flush()
        return self.process.stdout.readline().strip()

    def store(self, *trades: str) -> None:
        for _ in range(3):  # a refused try reads everything anew
            if self.ask(*trades, "C") == "Ok(())":
                return
        raise AssertionError("not stored")

    def close(self) -> None:
        self.process.stdin.close()
        assert self.process.wait(10) == 0


def _query(url: str, query: str) -> list[tuple]:
    async def run() -> list[tuple]:
        connection = await asyncpg.connect(url)
        rows = await connection.fetch(query)
        await connection.close()
        return [tuple(r) for r in rows]

    return asyncio.run(run())


def test_two_writers_fill_one_gap_together(url: str) -> None:
    line = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in range(100, 104)}
    first = _Store(url)
    first.store(line[100], line[103])
    second = _Store(url)
    assert json.loads(second.ask("P"))["gaps"] == [[101, 102]]
    first.store(line[101])
    second.store(line[102])  # still believes that 101 is missing
    first.close()
    second.close()
    assert _query(url, "SELECT status FROM ingestion_gap_incidents") == [("RESOLVED",)]
    assert _query(url, "SELECT recovery_state FROM ingestion_cursors") == [("NORMAL",)]


def test_trades_of_others_keep_their_time_and_their_arrival(url: str) -> None:
    """Rows of an older collector are finer than a millisecond; Python cuts that off. Stored by Python, they have no arrival of their own."""
    late = NOW + 50_000_000
    _query(url, "INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source,ingest_timestamp) "
                f"VALUES('BTCUSDT',7,to_timestamp({NOW // 1000})+interval '59.9999 seconds',100.5,2,true,'BINANCE_SPOT_AGGTRADE',"
                f"to_timestamp({NOW // 1000 + 61}))")
    store = _Store(url)
    before = json.loads(store.ask("L 0"))
    assert before == [[7, NOW + 59_999, NOW + 61_000, to_units("100.5"), to_units("2")]]
    store.store(f'T {late} {{"a":7,"p":"100.5","q":"2","T":{NOW + 59_999},"m":true}}')
    assert json.loads(store.ask("L 0")) == before
    now = int(time.time() * 1000)
    store.store(f'T {now} {{"a":8,"p":"1","q":"1","T":{NOW + 60_000},"m":true}}', f'T {now} {{"a":9,"p":"1","q":"1","T":{now},"m":true}}')
    store.close()
    assert _query(url, "SELECT numeric_value<5 FROM ingestion_metrics WHERE metric_name='source_to_store_latency'") == [(True,)]  # of the last one


def test_raw_trades_beyond_the_cursor_do_not_stop_the_store(url: str) -> None:
    """Somebody stored trades without moving the cursor. Python then sees a gap and goes on; so does Rust."""
    line = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in range(100, 107)}
    first = _Store(url)
    first.store(*(line[n] for n in range(100, 106)))
    first.close()
    _query(url, "UPDATE ingestion_cursors SET last_aggregate_trade_id=100")
    second = _Store(url)
    second.store(line[106])
    second.close()
    assert _query(url, "SELECT last_aggregate_trade_id,recovery_state FROM ingestion_cursors") == [(106, "GAP_DETECTED")]
    assert _query(url, "SELECT missing_from_id,missing_to_id FROM ingestion_gap_incidents") == [(101, 105)]


def test_other_content_under_a_known_id_stops_and_changes_nothing(url: str) -> None:
    trade = {"a": 7, "p": "100.5", "q": "2", "T": NOW, "m": True}
    lines = [f"T 1 {json.dumps(trade)}", "C"]
    for change in ({"p": "100.6"}, {"q": "2.1"}, {"T": NOW + 1}, {"m": False}):
        lines += [f"T 1 {json.dumps({**trade, 'a': 8})}", f"T 1 {json.dumps({**trade, **change})}", "C", "P"]
    lines += [f"T 1 {json.dumps({**trade, 'a': 9})}", f"T 1 {json.dumps({**trade, 'a': 9, 'p': '1'})}", "C", "P"]
    done = subprocess.run([str(STORE), "BTCUSDT", "50", "50"], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=30,
                          env={"TIM_ENGINE_TEST_DATABASE_URL": url})
    out = done.stdout.splitlines()
    assert out == ["Ok(())"] + ["Err(Conflict(7))", '{"first_id":7,"last_id":7,"gaps":[]}'] * 4 + ["Err(Conflict(9))", '{"first_id":7,"last_id":7,"gaps":[]}']


@pytest.mark.parametrize("seed", range(6))
def test_killed_and_cut_off_nothing_is_lost(seed: int, url: str, tmp_path: Path) -> None:
    """The program is killed at random moments, the database drops its connections, the exchange has its faults as well."""
    from websockets.asyncio.server import serve

    exchange, rng = Exchange(100 + seed, True), random.Random(seed)

    async def run() -> int:
        kills = 0
        admin = await asyncpg.connect(URL)

        async def cut() -> None:
            while True:
                await asyncio.sleep(rng.uniform(0.3, 2.5))
                await admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=current_database() AND application_name='tim-receiver'")

        async with serve(exchange.socket, "127.0.0.1", 0) as sockets, await asyncio.start_server(exchange.http, "127.0.0.1", 0) as pages:
            ws, http = (s.sockets[0].getsockname()[1] for s in (sockets, pages))
            tasks = [asyncio.create_task(exchange.trade()), asyncio.create_task(cut())]
            for number in range(4):
                process = await asyncio.create_subprocess_exec(
                    str(BINARY), f"out={tmp_path / str(number)}", f"seconds={5 if number == 3 else 60}", "store=postgres", f"ws=ws://127.0.0.1:{ws}",
                    f"http=http://127.0.0.1:{http}", "stale_ms=800", "backoff_ms=50", env={"TIM_ENGINE_TEST_DATABASE_URL": url}, stderr=subprocess.PIPE)
                if number < 3:
                    await asyncio.sleep(rng.uniform(1, 4))
                    if process.returncode is None:
                        process.send_signal(signal.SIGKILL)
                        kills += 1
                else:
                    tasks[1].cancel()
                _, errors = await asyncio.wait_for(process.communicate(), 60)
                assert b"panicked" not in errors, errors.decode()
            for task in tasks:
                task.cancel()
        await admin.close()
        assert process.returncode == 0, errors.decode()
        return kills

    assert asyncio.run(run()) >= 1
    _complete(exchange, tmp_path / "3", url)


def _complete(exchange: Exchange, out: Path, url: str) -> None:
    """Every trade of the exchange from the first stored one on, once, with work, arrival and closed gaps."""
    summary = json.loads((out / "summary.json").read_text())
    assert summary["open_gaps"] == [] and summary["waiting"] == 0
    assert summary["arrival_to_stored_ms"]["n"] > 0

    async def check() -> None:
        connection = await asyncpg.connect(url)
        rows = await connection.fetch("SELECT aggregate_trade_id,trade_time,price,quantity,buyer_is_maker FROM agg_trades ORDER BY 1")
        first, last = rows[0][0], rows[-1][0]
        assert [tuple(r) for r in rows] == [(t["a"], _time(t["T"]), float(t["p"]), float(t["q"]), t["m"]) for t in exchange.trades[first - 1000 : last - 999]]
        assert len(rows) > 500
        for table in ("ingestion_outbox", "engine_trade_availability"):
            assert await connection.fetchval(f"SELECT count(*) FROM {table}") == len(rows)
        assert await connection.fetchval("SELECT count(*) FROM ingestion_gap_incidents WHERE status<>'RESOLVED'") == 0
        assert (await connection.fetchrow("SELECT last_aggregate_trade_id,recovery_state FROM ingestion_cursors"))[:] == (last, "NORMAL")
        await connection.close()

    asyncio.run(check())
    compared, _ = pruefen.states_of_store(out)
    assert compared > 0


class _Line:
    """Between program and database: answers are swallowed, so it is open whether a commit counted, then nobody is there."""

    def __init__(self, port: int) -> None:
        self.port, self.mute, self.down, self.swallowed, self.writers, self.silent = port, False, False, 0, set(), set()

    async def connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.down:
            writer.close()
            return
        from_database, to_database = await asyncio.open_connection("127.0.0.1", self.port)
        self.writers |= {writer, to_database}

        async def pump(source: asyncio.StreamReader, target: asyncio.StreamWriter, answers: bool) -> None:
            while data := await source.read(65536):
                if answers and (self.mute or target in self.silent):
                    self.swallowed += 1
                    continue
                target.write(data)
            target.close()

        await asyncio.gather(pump(reader, to_database, False), pump(from_database, writer, True), return_exceptions=True)

    async def fail(self) -> None:
        for _ in range(3):
            await asyncio.sleep(1.2)
            self.mute = True
            await asyncio.sleep(0.2)
            self.down = True
            for writer in self.writers:
                writer.close()
            self.writers.clear()
            await asyncio.sleep(1.5)
            self.mute = self.down = False


def test_the_database_is_away_and_comes_back(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exchange, line = Exchange(1, False), _Line(urlsplit(url).port)

    async def run() -> subprocess.CompletedProcess:
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url.replace(f":{line.port}/", f":{port}/"))
            fail = asyncio.create_task(line.fail())
            done = await _record(exchange, tmp_path / "run", 11, "store=postgres")
            await fail
            return done

    done = asyncio.run(run())
    assert done.returncode == 0 and "panicked" not in done.stderr, done.stderr
    assert line.swallowed >= 3 and done.stderr.count("tim-receiver: database:") >= 3
    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert summary["arrival_to_stored_ms"]["max"] > 1000 and summary["arrival_to_computed_us"]["p95"] < 100_000  # calculated on meanwhile
    _complete(exchange, tmp_path / "run", url)


class _Refusing(Exchange):
    """Refuses the first request for older trades."""

    refused = False

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        if b"aggTrades" in request and not self.refused:
            self.refused = True
            writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        again = asyncio.StreamReader()
        again.feed_data(request)
        await super().http(again, writer)


def test_a_restart_continues_although_the_exchange_refuses_at_first(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    exchange = _Refusing(2, False)
    for number, seconds in enumerate((2, 7)):
        exchange.refused = number == 0
        done = asyncio.run(_record(exchange, tmp_path / str(number), seconds, "store=postgres"))
        assert done.returncode == 0, done.stderr
    assert exchange.refused
    _complete(exchange, tmp_path / "1", url)


def test_what_arrived_before_the_end_is_stored(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last commit takes until after the end; meanwhile trades arrive that nobody has looked at yet."""
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    exchange = Exchange(4, False)

    async def run() -> tuple[subprocess.CompletedProcess, int]:
        connection = await asyncpg.connect(url)

        async def block() -> int:
            await asyncio.sleep(3)
            async with connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock($1)", DurableIngestionStore._QUEUE_LOCK_KEY)
                await asyncio.sleep(2.2)
                sent = exchange.trades[-1]["a"]
                await asyncio.sleep(0.3)
            return sent

        done, sent = await asyncio.gather(_record(exchange, tmp_path / "run", 4, "store=postgres"), block())
        await connection.close()
        return done, sent

    done, sent = asyncio.run(run())
    assert done.returncode == 0, done.stderr
    assert json.loads((tmp_path / "run" / "summary.json").read_text())["last_id"] >= sent
    _complete(exchange, tmp_path / "run", url)


def test_a_database_that_stops_answering_is_left(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection stays open, but no answer comes any more, as behind a broken proxy."""
    exchange, line = Exchange(2, False), _Line(urlsplit(url).port)

    async def run() -> subprocess.CompletedProcess:
        async def hush() -> None:
            await asyncio.sleep(2)
            line.silent = set(line.writers)

        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url.replace(f":{line.port}/", f":{port}/"))
            done, _ = await asyncio.gather(_record(exchange, tmp_path / "run", 16, "store=postgres"), hush())
            return done

    done = asyncio.run(run())
    assert done.returncode == 0 and "no answer" in done.stderr and line.swallowed > 0, done.stderr
    _complete(exchange, tmp_path / "run", url)


def test_a_database_that_never_answers_again_ends_the_run_in_time(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """New connections get no answer either. The run says so and ends; it does not wait 90 s for each try. (Review, round 3)"""
    exchange, line = Exchange(3, False), _Line(urlsplit(url).port)

    async def run() -> subprocess.CompletedProcess:
        async def hush() -> None:
            await asyncio.sleep(2)
            line.mute = True

        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url.replace(f":{line.port}/", f":{port}/"))
            begun = time.monotonic()
            done, _ = await asyncio.gather(_record(exchange, tmp_path / "run", 4, "store=postgres", patience=90), hush())
            assert time.monotonic() - begun < 85
            return done

    done = asyncio.run(run())
    assert done.returncode == 2 and done.stderr.count("database: no answer") >= 3, done.stderr
    assert not (tmp_path / "run" / "summary.json").read_text()  # the store could not be read at the end


def test_the_run_writes_down_its_own_days_only(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Not every trade the table holds: that would be years."""
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    old = int(time.time() * 1000) - 3 * 86_400_000
    store = _Store(url)
    store.store(*(f'T {old} {{"a":{n},"p":"1","q":"1","T":{old + n},"m":true}}' for n in (998, 999)))
    store.close()
    done = asyncio.run(_record(Exchange(0, False), tmp_path / "run", 4, "store=postgres"))
    assert done.returncode == 0, done.stderr
    stored = [json.loads(line)[0] for line in (tmp_path / "run" / "trades.jsonl").read_text().splitlines()]
    assert stored[:2] == [999, 1000] and len(stored) > 100  # with the last one before
