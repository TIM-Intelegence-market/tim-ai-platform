"""The Rust receiver (tools/rust/receiver) against a simulated exchange that loses, repeats, garbles and disconnects.

Whatever happens, every trade between the first and the last one is stored once and unchanged, and the states it showed are
those of the Python tracker (tools/rust/receiver/pruefen.py). Skipped where the binary is not built.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from src.research_lab.depth.book import to_units
from tools.rust.receiver import pruefen

BINARY = Path(__file__).resolve().parents[1] / "tools" / "rust" / "receiver" / "target" / "release" / "tim-receiver"
ENGINE = BINARY.parents[3] / "engine" / "target" / "release" / "tim-engine"
pytestmark = pytest.mark.skipif(not BINARY.exists() and not os.environ.get("TIM_ENGINE_REQUIRED"), reason="Rust receiver not built")


class Exchange:
    """Public trades of one symbol: a socket with faults and complete older trades by id over HTTP."""

    def __init__(self, seed: int, faults: bool) -> None:
        self.rng, self.faults = random.Random(seed), faults
        self.trades: list[dict] = []
        self.sockets: set = set()
        self.seen = dict.fromkeys(("lost", "twice", "garbled", "other symbol", "cut", "closed", "shutdown", "silent", "long outage", "refused"), 0)
        self.silent_until = self.down_until = 0.0

    async def trade(self) -> None:
        last_ms, price = 0, 6_000_000
        while True:
            await asyncio.sleep(0.02)
            for _ in range(self.rng.randint(0, 12)):
                last_ms, price = max(last_ms, int(time.time() * 1000)), price + self.rng.randint(-900, 900)
                self.trades.append({"a": 1000 + len(self.trades), "p": f"{price // 100}.{price % 100:02d}",
                                    "q": f"{self.rng.randint(1, 900_000) / 1e5:.5f}", "f": 1, "l": 1, "T": last_ms, "m": self.rng.random() < 0.5})
                await self.send(self.trades[-1])

    async def send(self, trade: dict) -> None:
        from websockets.exceptions import ConnectionClosed

        if not self.sockets or time.monotonic() < self.silent_until:
            return
        message = json.dumps({"e": "aggTrade", "E": trade["T"] + 1, "s": "BTCUSDT", **trade, "M": True})
        fate = self.rng.random() * 1000 if self.faults else 1000.0
        out = [message]
        if fate < 3:
            out = self.note("lost", [])
        elif fate < 6:
            out = self.note("twice", [message, message])
        elif fate < 8:
            out = self.note("garbled", [message[: self.rng.randint(1, 60)]])
        elif fate < 10:
            out = self.note("other symbol", [message.replace("BTCUSDT", "ETHUSDT")])
        elif fate < 10.7:
            out = self.note("shutdown", [json.dumps({"e": "serverShutdown", "E": trade["T"], "T": trade["T"] + 1000}), message])
        elif fate < 11.4:
            self.note("silent", None)
            self.silent_until = time.monotonic() + 1.2
        for socket in list(self.sockets):
            if fate >= 10.7 and fate < 11.4:
                continue
            try:
                for text in out:
                    await socket.send(text)
            except ConnectionClosed:  # the receiver died meanwhile: the trades of the exchange go on
                self.sockets.discard(socket)
                continue
            if fate > 999 and self.faults:
                self.sockets.discard(socket)
                if self.rng.random() < 0.3:
                    self.note("long outage", None)
                    self.down_until = time.monotonic() + 4  # more trades than one page
                if self.rng.random() < 0.5:
                    self.note("cut", None)
                    socket.transport.abort()
                else:
                    self.note("closed", None)
                    asyncio.create_task(socket.close())

    def note(self, what: str, result):
        self.seen[what] += 1
        return result

    def history(self) -> list[dict]:
        """What the HTTP side shows of the trades."""
        return self.trades

    async def socket(self, socket) -> None:
        if time.monotonic() < self.down_until:
            return
        self.sockets.add(socket)
        try:
            await socket.wait_closed()
        finally:
            self.sockets.discard(socket)

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target = urlsplit((await reader.readuntil(b"\r\n\r\n")).split()[1].decode())
        status, extra, body = "200 OK", "", json.dumps({"serverTime": int(time.time() * 1000)})
        if target.path.endswith("aggTrades"):
            query = parse_qs(target.query)
            assert query["symbol"] == ["BTCUSDT"] and 1 <= int(query["limit"][0]) <= 1000
            first = max(0, int(query["fromId"][0]) - 1000)
            body = json.dumps([{**t, "M": True} for t in self.history()[first : first + int(query["limit"][0])]])
            if self.faults and self.rng.random() < 0.15:
                self.note("refused", None)
                status, extra = self.rng.choice((("429 Too Many Requests", "Retry-After: 1\r\n"), ("500 Internal Server Error", ""), ("200 OK", "")))
                body = body[:-9] if status == "200 OK" else "{}"
        writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode())
        await writer.drain()
        writer.close()


async def _record(exchange: Exchange, out: Path, seconds: int, *more: str, patience: int = 30) -> subprocess.CompletedProcess:
    from websockets.asyncio.server import serve

    async with serve(exchange.socket, "127.0.0.1", 0) as sockets, await asyncio.start_server(exchange.http, "127.0.0.1", 0) as pages:
        ws, http = (s.sockets[0].getsockname()[1] for s in (sockets, pages))
        market = asyncio.create_task(exchange.trade())
        process = await asyncio.create_subprocess_exec(
            str(BINARY), f"out={out}", f"seconds={seconds}", f"ws=ws://127.0.0.1:{ws}", f"http=http://127.0.0.1:{http}", "stale_ms=800",
            "backoff_ms=50", *more, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output = await asyncio.wait_for(process.communicate(), seconds + patience)
        market.cancel()
        return subprocess.CompletedProcess([], process.returncode, *(x.decode() for x in output))


@pytest.mark.parametrize(("seed", "faults"), [(0, False), *((i, True) for i in range(1, 9))])
def test_nothing_is_lost_or_counted_twice(seed: int, faults: bool, tmp_path: Path) -> None:
    exchange, out = Exchange(seed, faults), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 14))
    assert done.returncode == 0, done.stderr
    summary = json.loads((out / "summary.json").read_text())
    stored = [json.loads(line) for line in (out / "trades.jsonl").read_text().splitlines()]
    assert summary["open_gaps"] == [] and summary["trades"] == len(stored) > 1500
    first, last = stored[0][0], stored[-1][0]
    assert [[i, ms, p, q, maker] for i, ms, _, p, q, maker in stored] == [
        [t["a"], t["T"], to_units(t["p"]), to_units(t["q"]), t["m"]] for t in exchange.trades[first - 1000 : last - 999]]
    if faults:
        assert summary["connected"] > 1 and 0 < summary["unreadable"] <= exchange.seen["garbled"] + exchange.seen["other symbol"]
    else:
        assert summary["connected"] == 1 and summary["lost"] == [] and summary["unreadable"] == 0
        assert summary["rest_requests"] == 2  # the clock, and the question at the end
    assert pruefen.states_of_stream(out) > 0
    compared, incomplete = pruefen.states_of_store(out)
    assert compared > incomplete  # the last state is always complete
    if not faults:
        assert incomplete == 0 and compared == len((out / "states.jsonl").read_text().splitlines())


@pytest.mark.parametrize("args", [
    [], ["out=x", "symbol=BTC/USDT"], ["out=x", "ws=wss://example.com"], ["out=x", "http=https://example.com"],
    ["out=x", "ws=ws://127.0.0.1.example.com:1"], ["out=x", "key=1"], ["out=/", "ws=ws://127.0.0.1:1", "http=http://127.0.0.1:1"]])
def test_wrong_settings_are_refused(args: list[str], tmp_path: Path) -> None:
    done = subprocess.run([str(BINARY), *args], capture_output=True, text=True, timeout=20, cwd=tmp_path)
    assert done.returncode == 2 and done.stderr.startswith("tim-receiver: ")


@pytest.mark.parametrize("args, said", [
    (["service=1"], "database= and service=1 need store=postgres"),
    (["out=x", "database=tim_engine_test_own"], "database= and service=1 need store=postgres"),
    (["store=postgres", "database=tim_engine_test_own", "service=1", "out=x"], "service=1 writes no files: no out="),
    (["store=postgres", "database=tim_engine_test_own"], "out=<new folder> is missing"),
    (["store=postgres", "database=tim_engine_test_own", "service=1"], "TIM_ENGINE_DATABASE_URL is missing"),
    (["store=postgres", "database=tim", "service=1"], "a local exchange is for a test database only")])
def test_for_tims_own_database_the_settings_must_fit(args: list[str], said: str, tmp_path: Path) -> None:
    """TIM's own database and the service are for the store in the database only, a service writes no files, and the
    address of the test database is never taken for TIM's own. Refused before anything is written. (Production use)"""
    done = subprocess.run([str(BINARY), *args, "ws=ws://127.0.0.1:1", "http=http://127.0.0.1:1"], capture_output=True, text=True,
                          timeout=20, cwd=tmp_path, env={"TIM_ENGINE_TEST_DATABASE_URL": "postgresql://tim@127.0.0.1:1/tim_engine_test_own"})
    assert done.returncode == 2 and done.stderr.splitlines()[-1] == f"tim-receiver: {said}", done.stderr
    assert list(tmp_path.iterdir()) == []


def test_the_check_finds_a_changed_trade(tmp_path: Path) -> None:
    out = tmp_path / "run"
    assert asyncio.run(_record(Exchange(0, False), out, 6)).returncode == 0
    assert pruefen.states_of_store(out)[0] > 0
    lines = (out / "trades.jsonl").read_text().splitlines()
    (out / "trades.jsonl").write_text("\n".join(lines[:50] + lines[51:]) + "\n")
    with pytest.raises(AssertionError):
        pruefen.states_of_store(out)


def test_only_every_nth_state_is_kept_and_the_last(tmp_path: Path) -> None:
    exchange, out = Exchange(0, False), tmp_path / "run"
    assert asyncio.run(_record(exchange, out, 9, "keep=4")).returncode == 0
    moments = [json.loads(line)["live"]["as_of_ms"] for line in (out / "states.jsonl").read_text().splitlines()]
    assert len(moments) in (3, 4) and moments[1] - moments[0] > 3500
    assert pruefen.states_of_stream(out) == len(moments)


def test_the_check_knows_a_day_high_older_than_its_own_history(tmp_path: Path) -> None:
    """Found by the 24 hour run: high and low of the day lay before the 31 minutes Python was given."""
    rng, start = random.Random(3), 1_800_054_000_000  # 23:00 UTC, so the day changes on the way
    stream, stored, price = [], [], 6_000_000
    for i in range(7200):  # two hours, the high of each day in its first minutes
        ms = start + i * 1000
        price = 6_000_000 + (12_000 if i % 3600 == 60 else -12_000 if i % 3600 == 90 else rng.randint(-5_000, 5_000))
        maker, qty = rng.random() < 0.5, rng.randint(1, 90_000) / 1e5
        text = {"a": i, "p": f"{price // 100}.{price % 100:02d}", "q": f"{qty:.5f}", "T": ms, "m": maker}
        stream.append(f"T {ms + 20} {json.dumps(text)}")
        stored.append([i, ms, ms + 20, to_units(text["p"]), to_units(text["q"]), maker])
        if i % 300 == 299:
            stream.append(f"S {ms + 500}")
    done = subprocess.run([str(ENGINE), "5"], input="\n".join(stream) + "\n", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    states = [json.loads(line) for line in done.stdout.splitlines() if '"schema"' in line]
    (tmp_path / "trades.jsonl").write_text("\n".join(map(json.dumps, stored)))

    def check() -> tuple[int, int]:
        (tmp_path / "states.jsonl").write_text("\n".join(json.dumps({"live": s, "repair_pending": False, "overloaded": False}) for s in states))
        return pruefen.states_of_store(tmp_path)

    assert check() == (24, 0)
    states[10]["day"]["high"] += 1.0  # a wrong high is still found
    with pytest.raises(AssertionError):
        check()


class _Gone(Exchange):
    """The connection breaks before the end and does not come back; older trades stay available, or not."""

    def __init__(self, reachable: bool) -> None:
        super().__init__(0, False)
        self.reachable = reachable

    async def socket(self, socket) -> None:
        if self.down_until:
            return
        self.sockets.add(socket)
        await asyncio.sleep(2)
        self.sockets.discard(socket)
        self.down_until = time.monotonic() + 1000
        socket.transport.abort()

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.down_until and not self.reachable:
            writer.close()
            return
        await super().http(reader, writer)


def test_a_receiver_that_dies_does_not_end_the_simulated_exchange() -> None:
    """Killed while the exchange sends to it. Its trades must go on: every later run of a test would see none."""
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from websockets.protocol import State

    exchange = Exchange(0, False)

    async def run() -> bool:
        async with serve(exchange.socket, "127.0.0.1", 0) as server:
            client = await connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            while not exchange.sockets:
                await asyncio.sleep(0)
            client.transport.abort()  # no closing handshake, as after SIGKILL
            while any(socket.state is State.OPEN for socket in exchange.sockets):
                await asyncio.sleep(0)
            known_as_dead = bool(exchange.sockets)  # the exchange has not taken it out yet
            await exchange.send({"a": 1000, "p": "60000.00", "q": "1.00000", "f": 1, "l": 1, "T": 1, "m": False})
            return known_as_dead

    assert asyncio.run(run()) and not exchange.sockets


@pytest.mark.parametrize("reachable", [True, False])
def test_what_a_lost_connection_leaves_open_is_fetched_or_told(reachable: bool, tmp_path: Path) -> None:
    exchange, out = _Gone(reachable), tmp_path / "run"

    async def run() -> tuple[subprocess.CompletedProcess, int]:
        async def note() -> int:
            await asyncio.sleep(3.5)
            return exchange.trades[-1]["a"]

        return await asyncio.gather(_record(exchange, out, 4), note())

    done, sent = asyncio.run(run())
    summary = json.loads((out / "summary.json").read_text())
    assert summary["complete"] is reachable and done.returncode == (0 if reachable else 2), done.stderr
    assert (summary["last_id"] >= sent) is reachable


class _Hushed(Exchange):
    """Shortly before the end nothing arrives any more, but the connection stays open and is not yet called stale."""

    def __init__(self, deaf: bool = False) -> None:
        super().__init__(0, False)
        self.connected, self.deaf, self.first_held = 0.0, deaf, 0

    def hushed(self) -> bool:
        return bool(self.connected) and time.monotonic() - self.connected >= 3.6  # the run ends 4 s after it connected

    async def socket(self, socket) -> None:
        self.connected = self.connected or time.monotonic()
        await super().socket(socket)

    async def send(self, trade: dict) -> None:
        if not self.hushed():
            await super().send(trade)
        self.first_held = self.first_held or (trade["a"] if self.hushed() else 0)

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.deaf and self.hushed():
            writer.close()
            return
        await super().http(reader, writer)


def test_what_a_quiet_connection_held_back_is_asked_for_at_the_end(tmp_path: Path) -> None:
    """(Review of the store, round 3)"""
    exchange, out = _Hushed(), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 4))
    summary = json.loads((out / "summary.json").read_text())
    assert done.returncode == 0 and summary["lost"] == [] and summary["last_id"] >= exchange.first_held > 0, done.stderr


def test_without_an_answer_at_the_end_the_run_is_not_called_whole(tmp_path: Path) -> None:
    """Nothing was reported lost, but nobody says what the quiet connection held back. (Review of the store, round 4)"""
    exchange, out = _Hushed(deaf=True), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 4))
    summary = json.loads((out / "summary.json").read_text())
    assert done.returncode == 2 and summary["complete"] is False and summary["lost"] == [], done.stderr


def test_the_stream_file_holds_what_was_fetched_at_the_end(tmp_path: Path) -> None:
    """More than one page is missing at the end; whatever went into the states is written down. (Review of the store, round 3)"""
    exchange, out = _Gone(True), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 8))
    stored = [json.loads(line)[0] for line in (out / "trades.jsonl").read_text().splitlines()]
    written = [json.loads(line.split(" ", 2)[2])["a"] for line in (out / "stream.txt").read_text().splitlines() if line[0] == "T"]
    assert done.returncode == 0 and len(stored) > 1300, done.stderr
    assert written == stored


def test_a_server_that_never_answers_is_given_up(tmp_path: Path) -> None:
    async def run() -> subprocess.CompletedProcess:
        async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.read()
            writer.close()

        async with await asyncio.start_server(silent, "127.0.0.1", 0) as server, await asyncio.start_server(Exchange(0, False).http, "127.0.0.1", 0) as pages:
            ws, http = (s.sockets[0].getsockname()[1] for s in (server, pages))
            process = await asyncio.create_subprocess_exec(
                str(BINARY), f"out={tmp_path / 'run'}", "seconds=3", f"ws=ws://127.0.0.1:{ws}", f"http=http://127.0.0.1:{http}", "stale_ms=800",
                "backoff_ms=50", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            output = await asyncio.wait_for(process.communicate(), 30)
            return subprocess.CompletedProcess([], process.returncode, *(x.decode() for x in output))

    done = asyncio.run(run())
    summary = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert len(summary["lost"]) >= 2 and summary["complete"] is False and done.returncode == 2


class _Flood(Exchange):
    """One trade is left out of the stream. While the receiver asks for it, the answer waits and more trades come than the
    receiver keeps unprocessed, so the last of them finds no room: the receiver reads it and hands it to nobody. After it the
    stream stays quiet, and the HTTP side shows that trade or never does."""

    def __init__(self, shown: bool) -> None:
        super().__init__(0, False)
        self.shown, self.asked, self.flooded = shown, asyncio.Event(), asyncio.Event()

    async def trade(self) -> None:
        now = int(time.time() * 1000)
        self.trades = [{"a": 1000 + i, "p": "60000.00", "q": "0.01000", "f": 1, "l": 1, "T": now - 120_000 + i, "m": i % 2 == 0}
                       for i in range(100_005)]
        while not self.sockets:
            await asyncio.sleep(0.01)
        for i in (0, 1, 3):
            await self.send(self.trades[i])
        await self.asked.wait()
        for trade in self.trades[4:]:  # 100,001 trades for a room of 100,000
            await self.send(trade)
        while self.sockets:  # the receiver gives the connection up when a message finds no room
            await asyncio.sleep(0.01)
        self.flooded.set()

    def history(self) -> list[dict]:
        return self.trades if self.shown else self.trades[:-1]

    async def http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        if b"aggTrades" in head and not self.asked.is_set():
            self.asked.set()
            await self.flooded.wait()
        again = asyncio.StreamReader()
        again.feed_data(head)
        await super().http(again, writer)


@pytest.mark.parametrize("shown", [False, True])
def test_a_trade_that_was_read_and_found_no_room_belongs_to_the_run(shown: bool, tmp_path: Path) -> None:
    """The receiver read a trade and could not hand it on. No later trade shows that it is missing. Where the exchange shows
    it at the end it is fetched; where it does not, the run is not called whole. Before, the run ended as whole without it.
    (Review of the store, round 4, third reading)"""
    exchange, out = _Flood(shown), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 6))
    summary = json.loads((out / "summary.json").read_text())
    newest = exchange.trades[-1]["a"]
    assert summary["lost"][0] == "too many unprocessed messages" and summary["left_out"] == [newest, newest], summary
    assert summary["complete"] is shown and done.returncode == (0 if shown else 2), done.stderr
    assert summary["last_id"] == (newest if shown else newest - 1) and summary["open_gaps"] == []


class _LateLast(Exchange):
    """The last trade of the stream has a higher id than the one before it and an earlier trade time. Nothing comes after it."""

    def __init__(self) -> None:
        super().__init__(0, False)

    async def trade(self) -> None:
        now = int(time.time() * 1000)
        self.trades = [{"a": 1000 + i, "p": "60000.00", "q": "0.01000", "f": 1, "l": 1, "T": now - 1000 + i, "m": i % 2 == 0}
                       for i in range(50)]
        self.trades[-1]["T"] = now - 61_000
        while not self.sockets:
            await asyncio.sleep(0.01)
        for trade in self.trades:
            await self.send(trade)


def test_a_run_whose_last_trade_came_too_late_for_the_states_is_whole(tmp_path: Path) -> None:
    """That trade is stored, but no state ever shows it, so the states end before it. Nothing is missing, and the run says so.
    Before, it compared what it had read with how far the states reach and ended as incomplete. (Review of the store, round 4,
    fourth reading)"""
    exchange, out = _LateLast(), tmp_path / "run"
    done = asyncio.run(_record(exchange, out, 3))
    summary = json.loads((out / "summary.json").read_text())
    stored = [json.loads(line)[0] for line in (out / "trades.jsonl").read_text().splitlines()]
    assert done.returncode == 0 and summary["complete"] is True and summary["left_out"] is None, (done.stderr, summary)
    assert stored == [t["a"] for t in exchange.trades] and summary["last_id"] == exchange.trades[-1]["a"]
