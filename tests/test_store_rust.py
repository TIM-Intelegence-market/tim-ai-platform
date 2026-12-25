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
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg
import pytest

from src.data_ingestion.durable import DurableIngestionStore, cursor_hash
from src.database.connection import Database
from src.models.market_data import Trade
from src.research_lab.depth.book import to_units
from tests.test_engine_rust import _time
from tests.test_receiver_rust import BINARY, Exchange, _Hushed, _record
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


TIMS_OWN = "?application_name=tim_observe_runtime"  # what settings.database_url puts behind the name of the database


def _name(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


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
    _same_rows(seed, url, production=False)


@pytest.mark.parametrize("seed", range(8))
def test_on_tims_own_database_only_what_python_does(seed: int, url: str) -> None:
    """Named exactly, the database is treated as TIM's own: the store leaves what `ingest_trade` leaves and nothing else.
    No incident is closed, no table is added and no trade is read back. (Production use)"""
    _same_rows(seed, url, production=True)


def _same_rows(seed: int, url: str, production: bool) -> None:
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
                # The store closes a filled gap itself, except on TIM's own database: there TIM's gap filler does.
                for gap in await connection.fetch("SELECT gap_id FROM ingestion_gap_incidents WHERE status='OPEN' AND NOT $1", production):
                    await store.resolve_gap(gap["gap_id"])
                have = {r[0] for r in await connection.fetch("SELECT aggregate_trade_id FROM agg_trades")}
                progress.append((min(have), max(have), set(range(min(have), max(have))) - have))
            python = await _picture(connection)
            await connection.execute(f"TRUNCATE {TABLES} CASCADE")
            named, address = ([_name(url)], {"TIM_ENGINE_DATABASE_URL": url + TIMS_OWN}) if production else ([], {"TIM_ENGINE_TEST_DATABASE_URL": url})
            done = subprocess.run([str(STORE), "BTCUSDT", str(queue), str(historical), *named], input="\n".join(lines) + "\nL 0\n",
                                  capture_output=True, text=True, timeout=60, env=address)
            assert done.returncode == 0 and done.stderr == "", done.stderr
            rust = await _picture(connection)
            added = await connection.fetchval("SELECT to_regclass('engine_trade_availability') IS NOT NULL")
        await database.close()
        for part in python:
            assert rust[part] == python[part], part
        out = done.stdout.splitlines()
        assert out[:-1:2] == ["Ok(())"] * len(batches)
        shown = [json.loads(line) for line in out[1:-1:2]]
        assert [(p["first_id"], p["last_id"], {i for a, b in p["gaps"] for i in range(a, b + 1)}) for p in shown] == progress
        assert added != production
        if production:
            assert out[-1] == "[]" and all(gap[10] == "OPEN" for gap in rust["gaps"])
            return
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
        # Once set, the next writing transaction and whatever its connection asks after it wait until the event is set.
        self.hold: asyncio.Event | None = None
        self.held: asyncio.StreamWriter | None = None
        self.hold_at = lambda data: b"START TRANSACTION" in data and b"REPEATABLE" not in data
        # The next commit of a writing transaction reaches the database, but neither its answer nor a later one comes back.
        self.lose_commit = False

    async def connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.down:
            writer.close()
            return
        from_database, to_database = await asyncio.open_connection("127.0.0.1", self.port)
        self.writers |= {writer, to_database}

        writing = False

        async def pump(source: asyncio.StreamReader, target: asyncio.StreamWriter, answers: bool) -> None:
            nonlocal writing
            while data := await source.read(65536):
                if answers and (self.mute or target in self.silent):
                    self.swallowed += 1
                    continue
                if not answers and self.hold and (target is self.held or (self.held is None and self.hold_at(data))):
                    self.held = target
                    await self.hold.wait()
                if not answers:
                    writing = (writing or (b"START TRANSACTION" in data and b"REPEATABLE" not in data)) and b"ROLLBACK\0" not in data
                    if writing and b"COMMIT\0" in data:
                        writing = False
                        if self.lose_commit:
                            self.lose_commit = False
                            self.silent.add(writer)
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


class _OlderFirst(_Refusing):
    """Keeps its first trade back. Once `late` is set, whoever is connected gets that one before the next trade."""

    late = False

    async def send(self, trade: dict) -> None:
        if trade["a"] == 1000:
            return
        if self.late and self.sockets:
            self.late = False
            await super().send(self.trades[0])
        await super().send(trade)


def test_an_older_trade_is_stored_while_a_restart_still_catches_up(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store holds trades, but not the first one of the exchange. After a restart the exchange refuses the first question,
    so the receiver still waits to catch up, and now the stream brings that first trade. Nothing would ever fetch it: it has
    to be stored like at any other time. Before, it was dropped without a note and the run ended as whole. (Review of the
    store, round 4, fifth reading)"""
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    exchange = _OlderFirst(2, False)
    for number, seconds in enumerate((2, 7)):
        exchange.refused, exchange.late = number == 0, number == 1
        done = asyncio.run(_record(exchange, tmp_path / str(number), seconds, "store=postgres"))
        assert done.returncode == 0, done.stderr
    assert exchange.refused and not exchange.late
    summary = json.loads((tmp_path / "1" / "summary.json").read_text())
    assert summary["complete"] is True, summary
    assert _query(url, "SELECT min(aggregate_trade_id) FROM agg_trades") == [(1000,)]
    assert summary["left_out"] is None
    _complete(exchange, tmp_path / "1", url)


class _GapAtTheEdge(Exchange):
    """Five trades and a quiet stream. The first three are two days older than the fourth, which is as far back as the
    store's progress reaches, and the fifth is ten seconds newer. The first question for the second trade is refused, the
    second answered, the third refused; `again` says whether later ones are answered."""

    def __init__(self, again: bool) -> None:
        super().__init__(0, False)
        now, day = int(time.time() * 1000) - 60_000, 86_400_000
        times = (now - 2 * day + 1000, now - 2 * day + 2000, now - 2 * day + 3000, now, now + 10_000)
        self.trades = [{"a": 1000 + i, "p": "60000.00", "q": "0.01000", "f": 1, "l": 1, "T": ms, "m": i % 2 == 0} for i, ms in enumerate(times)]
        self.again, self.asked, self.delivered = again, 0, asyncio.Event()

    async def trade(self) -> None:
        await asyncio.Event().wait()

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        if b"fromId=1001&" in request:
            self.asked += 1
            if self.asked in (1, 3) or (self.asked > 3 and not self.again):
                writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            self.delivered.set()
        again = asyncio.StreamReader()
        again.feed_data(request)
        await super().http(again, writer)


@pytest.mark.parametrize("again", [False, True])
def test_a_gap_stays_open_when_the_store_begins_behind_it_after_a_failed_repair(again: bool, url: str, tmp_path: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The store lacks a trade that is two days old, just inside what its progress reaches back. The first repair gets no
    answer. A newer trade is stored. The next repair fetches the missing trade, but its commit fails: the database ends it
    because TIM's lock is taken. The connection is given up, and read anew the progress begins behind the gap, because the
    newest trade has moved on. The gap is not closed by that. The run asks for the trade until it is stored, and is not
    whole before. (Review of the store, round 5: the gap was gone with the new progress, and the run ended as whole without
    a trade the exchange had already delivered. Round 6: the test could wait for ever when the run ended early, it held the
    lock by the clock with half a second to spare, and with `again` nothing showed that the progress had moved)"""
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    exchange = _GapAtTheEdge(again)

    def store(*lines: str) -> list[str]:
        done = subprocess.run([str(STORE), "BTCUSDT", "50000", "1000"], input="\n".join(lines) + "\n", capture_output=True, text=True,
                              timeout=30, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
        assert done.returncode == 0, done.stderr
        return done.stdout.splitlines()

    held = [f"T {t['T']} {json.dumps({k: t[k] for k in 'apqTm'})}" for t in exchange.trades[:4] if t["a"] != 1001]
    assert store(*held, "C") == ["Ok(())"]
    assert json.loads(store("P")[0]) == {"first_id": 1000, "last_id": 1003, "gaps": [[1001, 1001]]}

    async def run() -> subprocess.CompletedProcess:
        connection = await asyncpg.connect(url)
        waiting = ("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted"
                   " AND database=(SELECT oid FROM pg_database WHERE datname=current_database())")

        async def until(question: str, answer: int) -> None:
            """Not for ever: a run that ended early never gets there."""
            async def ask() -> None:
                while await connection.fetchval(question) != answer:
                    await asyncio.sleep(0.05)

            await asyncio.wait_for(ask(), 30)

        async def block() -> None:
            await until("SELECT max(aggregate_trade_id) FROM agg_trades", 1004)
            # Whoever connects from now on finds the store's progress behind the gap: so will the run after its commit failed.
            assert json.loads((await asyncio.to_thread(store, "P"))[0]) == {"first_id": 1003, "last_id": 1004, "gaps": []}
            async with connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock($1)", DurableIngestionStore._QUEUE_LOCK_KEY)
                await asyncio.wait_for(exchange.delivered.wait(), 60)
                # The commit of the repair waits for the lock, and after 5 s the database ends it. The lock is held until
                # that has happened, however long the program took to get there.
                await until(waiting, 1)
                await until(waiting, 0)

        done, _ = await asyncio.gather(_record(exchange, tmp_path / "run", 19, "store=postgres", "stale_ms=60000"), block())
        await connection.close()
        return done

    done = asyncio.run(run())
    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert "(57014)" in done.stderr and exchange.asked >= 3, done.stderr  # the commit was ended, and asked again afterwards
    stored = [row[0] for row in _query(url, "SELECT aggregate_trade_id FROM agg_trades ORDER BY 1")]
    if again:
        assert (done.returncode, summary["complete"], summary["open_gaps"]) == (0, True, []), (done.stderr, summary)
        assert stored == [1000, 1001, 1002, 1003, 1004]
    else:
        assert (done.returncode, summary["complete"], summary["open_gaps"]) == (2, False, [[1001, 1001]]), (done.stderr, summary)
        assert stored == [1000, 1002, 1003, 1004]
        # The store itself no longer tells the gap: only the run that knew it does.
        assert json.loads(store("P")[0]) == {"first_id": 1003, "last_id": 1004, "gaps": []}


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
    # The store could not be read at the end. The report is written all the same and says so; before, the run ended without
    # one, also where the store was away only for that moment. (Found by Opus, 24.12.)
    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert summary["complete"] is False and summary["trades"] is None and summary["error"].startswith("store not readable at the end"), summary
    assert "store not readable at the end" in done.stderr


def test_a_writer_that_was_given_up_stores_nothing_later(url: str) -> None:
    """What it asked reaches the database only after the program has turned to a new connection. The cursor has not moved,
    because the trade fills a gap, so nothing else would stop it. (Review of the store, round 3)"""
    line = _Line(urlsplit(url).port)
    trade = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in (100, 101, 103)}

    async def run() -> None:
        line.hold = asyncio.Event()
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = _Store(url.replace(f":{line.port}/", f":{port}/"))
            line.hold.set()
            assert await asyncio.to_thread(store.ask, trade[100], trade[103], "C") == "Ok(())"
            line.hold.clear()
            assert await asyncio.to_thread(store.ask, trade[101], "C") == "Err(Unavailable)"  # after ten seconds without an answer
            await asyncio.sleep(1.2)
            assert await asyncio.to_thread(store.ask, trade[101], "C") == "Ok(())"  # through a new connection
            line.hold.set()
            await asyncio.sleep(1.5)  # now the old one hears from the database again
            await asyncio.to_thread(store.close)

    asyncio.run(run())
    assert line.held is not None
    counted = dict(_query(url, "SELECT metric_name,numeric_value FROM ingestion_metrics WHERE metric_kind='COUNTER'"))
    assert (counted["received_total"], counted.get("duplicate_total", 0)) == (3, 0)  # 101 came in once


def test_reading_where_the_store_stands_may_take_longer_than_reaching_it(url: str) -> None:
    """On a large table reading the progress is the slow part of connecting. It has the long limit of its own; under the
    short one for reaching the database such a store never came up. (Review of the store, round 4)"""
    line = _Line(urlsplit(url).port)
    line.hold_at = lambda data: b"CREATE TABLE IF NOT EXISTS engine_trade_availability" in data
    trade = f"T {NOW} {json.dumps(_raw(random.Random(1), 100))}"

    async def run() -> None:
        line.hold = asyncio.Event()
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = _Store(url.replace(f":{line.port}/", f":{port}/"))
            asking = asyncio.create_task(asyncio.to_thread(store.ask, trade, "C"))
            await asyncio.sleep(12)  # reached at once, but the first answer about its tables takes longer than ten seconds
            given_up = asking.done()
            line.hold.set()
            assert line.held is not None and not given_up
            assert await asking == "Ok(())"
            await asyncio.to_thread(store.close)

    asyncio.run(run())
    assert _query(url, "SELECT count(*) FROM agg_trades") == [(1,)]


def test_the_first_questions_about_a_busy_table_may_wait_as_long_as_the_others(url: str) -> None:
    """Reading where the store stands and loading its trades have a long limit, because they read much. Their first questions
    had the short one of five seconds: while the table was locked for longer, as by maintenance, such a store did not come up
    and could not load. (Found by DeepSeek, 24.12.)"""
    first = _Store(url)
    first.store(f"T {NOW} {json.dumps(_raw(random.Random(1), 100))}")  # its own table is there from now on
    first.close()

    async def run() -> tuple[str, str]:
        async def locked(ask: Callable[[], str]) -> str:
            busy = await asyncpg.connect(url)
            await busy.execute("BEGIN; LOCK TABLE agg_trades IN ACCESS EXCLUSIVE MODE")
            asking = asyncio.create_task(asyncio.to_thread(ask))
            await asyncio.sleep(7)
            given_up = asking.done()
            await busy.execute("ROLLBACK")
            await busy.close()
            assert not given_up
            return await asking

        store: list[_Store] = []
        progress = await locked(lambda: store.append(_Store(url)) or store[0].ask("P"))
        loaded = await locked(lambda: store[0].ask(f"L {NOW - 86_400_000}"))
        await asyncio.to_thread(store[0].close)
        return progress, loaded

    progress, loaded = asyncio.run(run())
    assert json.loads(progress) == {"first_id": 100, "last_id": 100, "gaps": []}, progress
    assert [row[0] for row in json.loads(loaded)] == [100], loaded


def test_a_new_connection_that_is_refused_for_good_is_told_as_such(url: str) -> None:
    """The program gave up a connection that said nothing. When it connects anew, a table is gone: waiting does not bring it
    back, so the store says so, as it does on a connection that was never given up. Before, it tried again for ever.
    (Review of the store, round 4, second reading)"""
    line = _Line(urlsplit(url).port)
    trade = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in (100, 101)}

    async def run() -> str:
        line.hold = asyncio.Event()
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = _Store(url.replace(f":{line.port}/", f":{port}/"))
            line.hold.set()
            assert await asyncio.to_thread(store.ask, trade[100], "C") == "Ok(())"
            line.hold.clear()
            assert await asyncio.to_thread(store.ask, trade[101], "C") == "Err(Unavailable)"  # after ten seconds without an answer
            await asyncio.to_thread(_query, url, "ALTER TABLE agg_trades RENAME TO agg_trades_away")
            try:
                await asyncio.sleep(1.2)
                return await asyncio.to_thread(store.ask, trade[101], "C")  # through a new connection
            finally:
                await asyncio.to_thread(_query, url, "ALTER TABLE agg_trades_away RENAME TO agg_trades")
                line.hold.set()
                await asyncio.to_thread(store.close)

    answer = asyncio.run(run())
    assert answer.startswith("Err(Broken(") and "42P01" in answer, answer
    assert _query(url, "SELECT aggregate_trade_id FROM agg_trades") == [(100,)]


def test_a_commit_whose_answer_never_comes_counts_once(url: str) -> None:
    """The database has stored the bundle, but the program never hears of it and gives the connection up. The same trade goes
    once more through a new connection: one row, counted as a repeat, as when Python gets a trade twice. (Review of the
    store, round 4)"""
    line = _Line(urlsplit(url).port)
    trade = {n: f"T {NOW + n} {json.dumps(_raw(random.Random(n), n))}" for n in (100, 101)}

    async def run() -> None:
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = _Store(url.replace(f":{line.port}/", f":{port}/"))
            assert await asyncio.to_thread(store.ask, trade[100], "C") == "Ok(())"
            line.lose_commit = True
            assert await asyncio.to_thread(store.ask, trade[101], "C") == "Err(Unavailable)"  # after ten seconds without an answer
            assert await asyncio.to_thread(_query, url, "SELECT count(*) FROM agg_trades") == [(2,)]  # and yet it is stored
            await asyncio.sleep(1.2)
            assert await asyncio.to_thread(store.ask, trade[101].replace(f"T {NOW + 101} ", f"T {NOW + 999} "), "C") == "Ok(())"
            assert json.loads(await asyncio.to_thread(store.ask, "P")) == {"first_id": 100, "last_id": 101, "gaps": []}
            await asyncio.to_thread(store.close)

    asyncio.run(run())
    assert line.swallowed > 0 and not line.lose_commit
    assert _query(url, "SELECT aggregate_trade_id,count(*) FROM agg_trades GROUP BY 1 ORDER BY 1") == [(100, 1), (101, 1)]
    assert _query(url, "SELECT aggregate_trade_id FROM ingestion_outbox ORDER BY 1") == [(100,), (101,)]
    assert _query(url, "SELECT available_ms FROM engine_trade_availability ORDER BY aggregate_trade_id") == [(NOW + 100,), (NOW + 101,)]
    counted = dict(_query(url, "SELECT metric_name,numeric_value FROM ingestion_metrics WHERE metric_kind='COUNTER'"))
    assert (counted["received_total"], counted["raw_persisted_total"], counted["duplicate_total"]) == (3, 2, 1)


def test_an_incident_that_was_given_up_meanwhile_stays_as_it_is(url: str) -> None:
    """Between reading the open incidents and closing one, somebody declares it beyond repair. That decision stands, as with
    Python's own `resolve_gap`. (Review of the store, round 4)"""
    line = _Line(urlsplit(url).port)
    line.hold_at = lambda data: b"UPDATE ingestion_gap_incidents" in data
    trade = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in (100, 101, 102)}

    async def run() -> None:
        line.hold = asyncio.Event()
        async with await asyncio.start_server(line.connect, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            store = _Store(url.replace(f":{line.port}/", f":{port}/"))
            assert await asyncio.to_thread(store.ask, trade[100], trade[102], "C") == "Ok(())"
            filling = asyncio.create_task(asyncio.to_thread(store.ask, trade[101], "C"))
            for _ in range(80):
                if line.held is None:
                    await asyncio.sleep(0.05)
            assert line.held is not None
            connection = await asyncpg.connect(url)
            await connection.execute("UPDATE ingestion_gap_incidents SET status='IRREPARABLE',last_error='decided by a person'")
            await connection.close()
            line.hold.set()
            assert await filling == "Ok(())"
            await asyncio.to_thread(store.close)

    asyncio.run(run())
    assert _query(url, "SELECT status,last_error FROM ingestion_gap_incidents") == [("IRREPARABLE", "decided by a person")]
    assert _query(url, "SELECT count(*) FROM agg_trades") == [(3,)]


def test_closing_an_incident_too_slowly_does_not_hold_the_trades_back(url: str) -> None:
    """Counting the trades of a wide old gap can take longer than a statement may. Then the incident stays open for a
    later time, but the bundle that filled it is stored; before, it was refused again and again. (Review of the store, round 3)"""
    trade = {n: f"T {NOW} {json.dumps(_raw(random.Random(n), n))}" for n in (100, 101, 102)}
    _query(url, "CREATE OR REPLACE FUNCTION probe_slow() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(7); RETURN NEW; END $$")
    _query(url, "CREATE TRIGGER probe_slow BEFORE UPDATE ON ingestion_gap_incidents FOR EACH ROW EXECUTE FUNCTION probe_slow()")
    try:
        done = subprocess.run([str(STORE), "BTCUSDT", "50", "50"], input="\n".join([trade[100], trade[102], "C", trade[101], "C", "P"]) + "\n",
                              capture_output=True, text=True, timeout=40, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
    finally:
        _query(url, "DROP TRIGGER probe_slow ON ingestion_gap_incidents")
        _query(url, "DROP FUNCTION probe_slow()")
    out = done.stdout.splitlines()
    assert out[:2] == ["Ok(())", "Ok(())"] and json.loads(out[2]) == {"first_id": 100, "last_id": 102, "gaps": []}, (out, done.stderr)
    assert "incidents stay open" in done.stderr
    assert _query(url, "SELECT status FROM ingestion_gap_incidents") == [("OPEN",)]
    assert _query(url, "SELECT recovery_state FROM ingestion_cursors") == [("GAP_DETECTED",)]


class _Lagging(Exchange):
    """Its HTTP side is always some trades behind its stream."""

    def history(self) -> list[dict]:
        return self.trades[: max(0, len(self.trades) - 40)]


def test_the_stream_takes_over_again_while_the_history_lags(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a long break more trades wait at the exchange than the queue holds, so new ones are left out and fetched in
    order. The fetched trades never reach the newest of the stream, and still the stream takes over. (Review of the store,
    round 4)"""
    exchange, now = _Lagging(5, False), int(time.time() * 1000)
    exchange.trades = [{"a": 1000 + i, "p": f"{60000 + i % 50}.00", "q": "0.01000", "f": 1, "l": 1, "T": now - 150_000 + i, "m": i % 2 == 0}
                       for i in range(130_000)]  # 30,000 more than the queue holds: fetching those takes some seconds
    before = _Store(url)
    before.store(f"T {now} {json.dumps(exchange.trades[0])}")
    before.close()
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    done = asyncio.run(_record(exchange, tmp_path / "run", 16, "store=postgres", patience=90))
    assert done.returncode == 0, done.stderr
    states = [json.loads(line) for line in (tmp_path / "run" / "states.jsonl").read_text().splitlines()]
    assert states[0]["overloaded"] and not any(s["overloaded"] for s in states[-4:]), [s["overloaded"] for s in states]
    # Counted only for trades that went from the stream straight into the state.
    assert json.loads((tmp_path / "run" / "summary.json").read_text())["arrival_to_computed_us"]["n"] > 300
    _complete(exchange, tmp_path / "run", url)


class _LateHistory(_Hushed):
    """Shows no older trades until its stream falls quiet shortly before the end. The trading goes on."""

    def hushed(self) -> bool:
        return bool(self.connected) and time.monotonic() - self.connected >= 5.6  # the run ends 6 s after it connected

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        if b"aggTrades" in request and not self.hushed():
            writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        again = asyncio.StreamReader()
        again.feed_data(request)
        await super().http(again, writer)


def test_a_full_last_page_is_not_the_end(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a restart the exchange shows no older trades, so those of the stream are kept for later. Shortly before the end
    the connection falls quiet, and only then the exchange answers: with a full page, which the kept trades follow. What
    was traded after them is asked for as well. Before, the run was called whole without it. (Review of the store, round 4,
    second reading)"""
    exchange, now = _LateHistory(), int(time.time() * 1000)
    exchange.trades = [{"a": 1000 + i, "p": "60000.00", "q": "0.01000", "f": 1, "l": 1, "T": now - 1000 + i, "m": i % 2 == 0} for i in range(101)]
    before = _Store(url)
    before.store(f"T {now} {json.dumps(exchange.trades[0])}")
    before.close()
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    done = asyncio.run(_record(exchange, tmp_path / "run", 6, "store=postgres"))
    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert done.returncode == 0 and summary["complete"] is True, done.stderr
    assert exchange.first_held > 2001 and summary["last_id"] >= exchange.first_held, (exchange.first_held, summary["last_id"])
    _complete(exchange, tmp_path / "run", url)


def test_what_the_database_will_never_take_is_told_as_such(url: str) -> None:
    """A rule of the table refuses one trade for good; that is not the same as a database that is away. What only has to
    wait, like a trade from the future on a slow clock, stays a matter of trying again. (Review of the store, round 3)"""
    trade = {"a": 7, "p": "100.5", "q": "2", "T": NOW, "m": True}
    lines = [f"T 1 {json.dumps(trade)}", "C", f"T 1 {json.dumps({**trade, 'a': 8})}", "C", "P",
             f"T 1 {json.dumps({**trade, 'a': 9, 'T': int(time.time() * 1000) + 3_600_000})}", "C"]
    _query(url, "ALTER TABLE agg_trades ADD CONSTRAINT probe CHECK (aggregate_trade_id<>8)")
    try:
        done = subprocess.run([str(STORE), "BTCUSDT", "50", "50"], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=30,
                              env={"TIM_ENGINE_TEST_DATABASE_URL": url})
    finally:
        _query(url, "ALTER TABLE agg_trades DROP CONSTRAINT probe")
    out = done.stdout.splitlines()
    assert out[0] == "Ok(())" and out[1].startswith("Err(Broken(") and "23514" in out[1], out
    assert json.loads(out[2]) == {"first_id": 7, "last_id": 7, "gaps": []} and out[3] == "Err(Unavailable)"


def test_a_cursor_without_a_number_counts_as_in_python(url: str) -> None:
    """TIM writes such a cursor for a symbol without trades. Trades that come into the table past it leave it that way, and
    the next live trade is the first one the cursor sees: no gap is told. (Review of the store, round 3)"""
    rng = random.Random(5)
    older, newer = [_raw(rng, n) for n in range(100, 106)], [_raw(rng, n) for n in (110, 111, 103, 112)]
    newer[2] = older[3]  # 103 once more, unchanged

    async def run() -> None:
        database = Database(url, min_size=1, max_size=2)
        await database.connect()
        store, pictures = DurableIngestionStore(database), []
        async with database.acquire() as connection:
            for rust in (False, True):
                await connection.execute(f"TRUNCATE {TABLES} CASCADE")
                assert (await store.bootstrap_cursor("BTCUSDT")).last_aggregate_trade_id is None
                await connection.executemany(
                    "INSERT INTO agg_trades(symbol,aggregate_trade_id,trade_time,price,quantity,buyer_is_maker,source) "
                    "VALUES('BTCUSDT',$1,$2,$3,$4,$5,'BINANCE_SPOT_AGGTRADE')",
                    [(t["a"], _time(t["T"]), float(t["p"]), float(t["q"]), t["m"]) for t in older])
                if rust:
                    lines = [x for t in newer for x in (f"T {NOW + 60_000_000} {json.dumps(t)}", "C")]
                    done = subprocess.run([str(STORE), "BTCUSDT", "50000", "1000"], input="\n".join(lines) + "\n", capture_output=True,
                                          text=True, timeout=30, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
                    assert done.stdout.splitlines() == ["Ok(())"] * len(newer), done.stdout + done.stderr
                else:
                    for t in newer:
                        await store.ingest_trade(Trade("BTCUSDT", float(t["p"]), float(t["q"]), _time(t["T"]), t["a"], t["m"]))
                pictures.append(await _picture(connection))
        await database.close()
        assert pictures[0]["gaps"] == [] and pictures[0]["cursor"][0] == 112
        for part in pictures[0]:
            assert pictures[1][part] == pictures[0][part], part

    asyncio.run(run())


def test_the_state_of_each_second_is_made_while_a_backlog_is_stored(url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a long break tens of thousands of trades wait for the store. Storing them all first would leave seconds without
    a state. (Review of the store, round 3)"""
    exchange, now = Exchange(4, False), int(time.time() * 1000)
    exchange.trades = [{"a": 1000 + i, "p": f"{60000 + i % 50}.00", "q": "0.01000", "f": 1, "l": 1, "T": now - 90_000 + i, "m": i % 2 == 0}
                       for i in range(80_000)]
    before = _Store(url)
    before.store(f"T {now} {json.dumps(exchange.trades[0])}")
    before.close()
    monkeypatch.setenv("TIM_ENGINE_TEST_DATABASE_URL", url)
    done = asyncio.run(_record(exchange, tmp_path / "run", 8, "store=postgres", patience=60))
    assert done.returncode == 0, done.stderr
    times = [json.loads(line)["live"]["as_of_ms"] for line in (tmp_path / "run" / "states.jsonl").read_text().splitlines()]
    assert len({ms // 1000 for ms in times}) >= 7, times
    # While the run lasts no second is left out. The last state may come later: before it everything left is stored.
    assert max(later - earlier for earlier, later in zip(times[:7], times[1:7])) < 2000, times
    _complete(exchange, tmp_path / "run", url)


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


async def _service(exchange: Exchange, url: str, seconds: int, folder: Path, before=None, during=None,
                   moments: list[float] | None = None) -> subprocess.CompletedProcess:
    """The receiver as TIM starts it: for the database named exactly, as a service, given nothing but the address in the
    form TIM builds it. `before` runs ahead of the start and `during` beside the run; `moments` takes when each line came."""
    from websockets.asyncio.server import serve

    async with serve(exchange.socket, "127.0.0.1", 0) as sockets, await asyncio.start_server(exchange.http, "127.0.0.1", 0) as pages:
        ws, http = (s.sockets[0].getsockname()[1] for s in (sockets, pages))
        market = asyncio.create_task(exchange.trade())
        if before is not None:
            await before()
        process = await asyncio.create_subprocess_exec(
            str(BINARY), "symbol=BTCUSDT", "store=postgres", f"database={_name(url)}", "service=1", f"seconds={seconds}",
            f"ws=ws://127.0.0.1:{ws}", f"http=http://127.0.0.1:{http}", "stale_ms=800", "backoff_ms=50",
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=folder, env={"TIM_ENGINE_DATABASE_URL": url + TIMS_OWN})
        beside = asyncio.create_task(during()) if during is not None else None

        async def lines() -> str:
            text = ""
            async for line in process.stdout:
                text += line.decode()
                if moments is not None:
                    moments.append(time.time())
            return text

        out, err, _ = await asyncio.wait_for(asyncio.gather(lines(), process.stderr.read(), process.wait()), seconds + 30)
        if beside is not None:
            await asyncio.wait_for(beside, 30)
        market.cancel()
        return subprocess.CompletedProcess([], process.returncode, out, err.decode())


def _python_trade(t: dict) -> Trade:
    return Trade("BTCUSDT", float(t["p"]), float(t["q"]), _time(t["T"]), t["a"], t["m"])


def test_as_a_service_it_goes_on_behind_pythons_cursor_and_leaves_what_python_would(url: str, tmp_path: Path) -> None:
    """TIM's own stream stored the first trade and is gone. The service fetches what happened since, in order, goes on with
    the stream and tells after every minute how long its trades took. In the tables it leaves what Python leaves for the
    same trades, and on disk nothing. (Production use)"""
    exchange, folder, moments = Exchange(0, False), tmp_path / "empty", []
    folder.mkdir()

    async def run() -> tuple[subprocess.CompletedProcess, dict, dict]:
        database = Database(url, min_size=1, max_size=2)
        await database.connect()
        store = DurableIngestionStore(database)

        async def python_first() -> None:
            while len(exchange.trades) < 150:
                await asyncio.sleep(0.05)
            await store.ingest_trade(_python_trade(exchange.trades[0]))

        # The line of a minute comes when that minute is over, so the run begins five seconds before one ends.
        await asyncio.sleep((55 - time.time()) % 60)
        done = await _service(exchange, url, 9, folder, python_first, moments=moments)
        async with database.acquire() as connection:
            rust = await _picture(connection)
            added = await connection.fetchval("SELECT to_regclass('engine_trade_availability') IS NOT NULL")
            assert not added
            await connection.execute(f"TRUNCATE {TABLES} CASCADE")
            for t in exchange.trades[: len(rust["raw"])]:
                await store.ingest_trade(_python_trade(t))
            python = await _picture(connection)
        await database.close()
        return done, rust, python

    done, rust, python = asyncio.run(run())
    assert done.returncode == 0 and done.stderr == "", done.stderr
    assert len(rust["raw"]) > 500 and rust["gaps"] == []
    for part in python:
        assert rust[part] == python[part], part
    assert list(folder.iterdir()) == []
    first, second = (json.loads(line) for line in done.stdout.splitlines())  # nothing but one line a minute
    assert first["writer"] == second["writer"] == "rust" and first["minute"] % 60 == 0 and second["minute"] == first["minute"] + 60
    # The first one came when its minute was over and not with the end of the run, four seconds later.
    assert 0 <= moments[0] - second["minute"] < 2.5 and moments[1] - moments[0] > 1.5, (moments, second["minute"])
    # Every trade the service stored is in one line: brought by the stream with its times, or fetched and only counted.
    assert sum(line["trades"] + line["fetched_trades"] for line in (first, second)) == len(rust["raw"]) - 1
    assert first["fetched_trades"] >= 149 and second["fetched_trades"] == 0 and min(first["trades"], second["trades"]) > 150
    for line in (first, second):
        assert 0 <= line["exchange_to_commit"]["p50"] <= line["exchange_to_commit"]["max"] < 5
        assert line["over_2s"] == 0 and line["receive_to_start"] is None and line["bundles"] >= 1


class _Skipping(Exchange):
    """The stream leaves three trades out, and whoever asks for them gets no answer."""

    hole = (1300, 1301, 1302)

    def __init__(self) -> None:
        super().__init__(0, False)
        self.asked = 0

    async def send(self, trade: dict) -> None:
        if trade["a"] not in self.hole:
            await super().send(trade)

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await reader.readuntil(b"\r\n\r\n")
        if f"fromId={self.hole[0]}&".encode() in request:
            self.asked += 1
            writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        again = asyncio.StreamReader()
        again.feed_data(request)
        await super().http(again, writer)


def test_on_tims_own_database_a_gap_is_left_to_the_gap_filler(url: str, tmp_path: Path) -> None:
    """The stream leaves trades out and the one question before the next trade gets no answer. The trade goes in, the gap is
    on record as Python records it, and the service never asks for it again: not in its repairs, and not when it is started
    anew with the gap still open. On TIM's own database that is the gap filler's work, which then has the candles built
    anew. While the service stores, Python's own functions fill and close the gap, and the service goes on with the cursor
    as they left it. (Production use)"""
    exchange = _Skipping()
    first, last = exchange.hole[0], exchange.hole[-1]

    async def run() -> None:
        database = Database(url, min_size=1, max_size=2)
        await database.connect()
        store = DurableIngestionStore(database)

        async def value(query: str):
            async with database.acquire() as connection:
                return await connection.fetchval(query)

        done = await _service(exchange, url, 8, tmp_path)  # longer than to the next of the repairs a test database would get
        assert done.returncode == 0 and done.stderr.count("\n") == 1 and f"older trades from {first}: " in done.stderr, done.stderr
        assert exchange.asked == 1
        async with database.acquire() as connection:
            stored = [r[0] for r in await connection.fetch("SELECT aggregate_trade_id FROM agg_trades ORDER BY 1")]
            (gap,) = await connection.fetch("SELECT gap_id,missing_from_id,missing_to_id,status FROM ingestion_gap_incidents")
        assert stored[0] < first - 100 and stored == [n for n in range(stored[0], stored[-1] + 1) if n not in exchange.hole]
        assert stored[-1] > last + 1000 and tuple(gap)[1:] == (first, last, "OPEN")
        assert await value("SELECT recovery_state FROM ingestion_cursors") == "GAP_DETECTED"
        filled_at = []

        async def gap_filler() -> None:
            """What TIM's gap filler does with the gap, once the service that began with it open stores again."""
            while await value("SELECT last_aggregate_trade_id FROM ingestion_cursors") < stored[-1] + 300:
                await asyncio.sleep(0.05)
            filled = await store.ingest_historical_batch([_python_trade(exchange.trades[n - 1000]) for n in exchange.hole])
            assert (filled.raw_inserted, filled.duplicates) == (3, 0)
            assert await store.resolve_gap(gap["gap_id"])
            filled_at.append(await value("SELECT last_aggregate_trade_id FROM ingestion_cursors"))

        again = await _service(exchange, url, 8, tmp_path, during=gap_filler)
        assert again.returncode == 0 and again.stderr == "", again.stderr
        assert exchange.asked == 1
        async with database.acquire() as connection:
            after = [r[0] for r in await connection.fetch("SELECT aggregate_trade_id FROM agg_trades ORDER BY 1")]
            assert after == list(range(stored[0], after[-1] + 1)) and after[-1] > filled_at[0] + 1000  # it went on for seconds
            assert [tuple(r) for r in await connection.fetch("SELECT status,count(*) FROM ingestion_gap_incidents GROUP BY 1")] == [("RESOLVED", 1)]
            # Every bundle since has written the cursor, and none of them the state the service began with.
            assert tuple(await connection.fetchrow("SELECT last_aggregate_trade_id,recovery_state FROM ingestion_cursors")) == (after[-1], "NORMAL")
            assert await connection.fetchval("SELECT count(*) FROM ingestion_outbox WHERE status='DEFERRED'") == 3  # the filler's
            assert await connection.fetchval("SELECT count(*) FROM ingestion_outbox") == len(after)
        await database.close()

    asyncio.run(run())


def test_a_service_ends_when_the_process_that_started_it_is_gone(url: str, tmp_path: Path) -> None:
    """A service has no end of its own. Its parent is its only way to be stopped, and without that one it must not go on
    storing next to whoever stores then. (Production use)"""
    from websockets.asyncio.server import serve

    exchange, said = Exchange(0, False), tmp_path / "said.txt"
    mine = "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND application_name='tim-receiver'"

    async def run() -> None:
        async with serve(exchange.socket, "127.0.0.1", 0) as sockets, await asyncio.start_server(exchange.http, "127.0.0.1", 0) as pages:
            ws, http = (s.sockets[0].getsockname()[1] for s in (sockets, pages))
            market = asyncio.create_task(exchange.trade())
            connection = await asyncpg.connect(url)
            # No seconds=: left alone it would run for years. The shell that started it ends after three seconds.
            command = (f'"{BINARY}" store=postgres database={_name(url)} service=1 ws=ws://127.0.0.1:{ws} http=http://127.0.0.1:{http} '
                       f'stale_ms=800 backoff_ms=50 > /dev/null 2> "{said}" & sleep 3')
            shell = await asyncio.create_subprocess_exec("/bin/sh", "-c", command, env={"TIM_ENGINE_DATABASE_URL": url + TIMS_OWN})
            # It runs, and under its own name, whatever name the address asks for.
            while not (await connection.fetchval(mine) and await connection.fetchval("SELECT count(*) FROM agg_trades") > 100):
                assert shell.returncode is None, said.read_text()
                await asyncio.sleep(0.05)
            assert await asyncio.wait_for(shell.wait(), 20) == 0
            for _ in range(100):
                if "the process that started this one is gone" in said.read_text() and not await connection.fetchval(mine):
                    break
                await asyncio.sleep(0.05)
            assert said.read_text() == "tim-receiver: the process that started this one is gone\n"
            assert await connection.fetchval(mine) == 0
            stored = await connection.fetchval("SELECT count(*) FROM agg_trades")
            await asyncio.sleep(1)
            assert await connection.fetchval("SELECT count(*) FROM agg_trades") == stored and len(exchange.trades) > stored + 50
            await connection.close()
            market.cancel()

    asyncio.run(run())


LOCAL = ["ws=ws://127.0.0.1:1", "http=http://127.0.0.1:1"]  # nobody there: a refusal must not ask the real exchange first


def test_tims_own_database_is_taken_by_its_exact_name_only(url: str) -> None:
    """And never through the address of the test database. Nothing is written, nothing is even asked. (Production use)"""
    name = _name(url)
    for wrong in ("tim_engine_test", name[:-1], name + "x"):
        for program in ([str(STORE), "BTCUSDT", "50000", "1000", wrong], [str(BINARY), "store=postgres", f"database={wrong}", "service=1", *LOCAL]):
            done = subprocess.run(program, input="P\n", capture_output=True, text=True, timeout=30, env={"TIM_ENGINE_DATABASE_URL": url})
            assert done.returncode != 0 and f"only a database with the name {wrong} is allowed" in done.stderr, done.stderr
    for program in ([str(STORE), "BTCUSDT", "50000", "1000", name], [str(BINARY), "store=postgres", f"database={name}", "service=1", *LOCAL]):
        done = subprocess.run(program, input="P\n", capture_output=True, text=True, timeout=30, env={"TIM_ENGINE_TEST_DATABASE_URL": url})
        assert done.returncode != 0 and ("TIM_ENGINE_DATABASE_URL is missing" in done.stderr or done.stderr == "Error: NotPresent\n"), done.stderr
    assert _query(url, "SELECT count(*) FROM agg_trades") == [(0,)]
    assert _query(url, "SELECT to_regclass('engine_trade_availability') IS NULL") == [(True,)]
