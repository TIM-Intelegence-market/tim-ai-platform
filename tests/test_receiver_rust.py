"""The Rust receiver (tools/rust/receiver) against a simulated exchange that loses, repeats, garbles and disconnects.

Whatever happens, every trade between the first and the last one is stored once and unchanged, and the states it showed are
those of the Python tracker fed with the same stream. Skipped where the binary is not built.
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

from src.orderflow.live_state import LiveOrderflowTracker
from src.research_lab.depth.book import to_units
from tests.test_engine_rust import _time, _trade
from tools.rust.engine.lage import RustLage

BINARY = Path(__file__).resolve().parents[1] / "tools" / "rust" / "receiver" / "target" / "release" / "tim-receiver"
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
            for text in out:
                await socket.send(text)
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
            body = json.dumps([{**t, "M": True} for t in self.trades[first : first + int(query["limit"][0])]])
            if self.faults and self.rng.random() < 0.15:
                self.note("refused", None)
                status, extra = self.rng.choice((("429 Too Many Requests", "Retry-After: 1\r\n"), ("500 Internal Server Error", ""), ("200 OK", "")))
                body = body[:-9] if status == "200 OK" else "{}"
        writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode())
        await writer.drain()
        writer.close()


async def _record(exchange: Exchange, out: Path, seconds: int) -> subprocess.CompletedProcess:
    from websockets.asyncio.server import serve

    async with serve(exchange.socket, "127.0.0.1", 0) as sockets, await asyncio.start_server(exchange.http, "127.0.0.1", 0) as pages:
        ws, http = (s.sockets[0].getsockname()[1] for s in (sockets, pages))
        market = asyncio.create_task(exchange.trade())
        process = await asyncio.create_subprocess_exec(
            str(BINARY), f"out={out}", f"seconds={seconds}", f"ws=ws://127.0.0.1:{ws}", f"http=http://127.0.0.1:{http}", "stale_ms=800",
            "backoff_ms=50", stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        output = await asyncio.wait_for(process.communicate(), seconds + 30)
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
        assert summary["rest_requests"] == 1  # only the clock
    _compare_states(out, stored)
    print(json.dumps(exchange.seen))


def _compare_states(out: Path, stored: list[list]) -> None:
    """Every state up to the first rebuild equals the Python tracker fed with the same stream; the last one is made of what is stored."""
    states = [json.loads(line) for line in (out / "states.jsonl").read_text().splitlines()]
    tracker, lage, shown = LiveOrderflowTracker("BTCUSDT", 5.0), RustLage("BTCUSDT", 5), 0

    def same(state: dict) -> None:
        mine = lage.state(state["live"])
        assert mine["snapshot_hash"] == tracker.snapshot(_time(state["live"]["as_of_ms"]))["snapshot_hash"]
        if not state["repair_pending"] and not state["queued"]:
            assert {**state["live"], "reader": 0, "counts": 0} == {**state["durable"], "reader": 0, "counts": 0}

    for line in (out / "stream.txt").read_text().splitlines():
        if line[0] == "#":
            break
        if line[0] == "T":
            _, available, text = line.split(" ", 2)
            t = json.loads(text)
            tracker.ingest([_trade((t["a"], t["T"], t["p"], t["q"], t["m"]))], available_at=_time(int(available)))
        else:
            assert states[shown]["live"]["as_of_ms"] == int(line[2:])
            same(states[shown])
            shown += 1
    assert shown > 0
    if shown < len(states):  # rebuilt from the store
        tracker, lage = LiveOrderflowTracker("BTCUSDT", 5.0), RustLage("BTCUSDT", 5)
        for i, ms, available, price, qty, maker in stored:
            tracker.ingest([_trade((i, ms, price / 1e8, qty / 1e8, maker))], available_at=_time(available))
        last = states[-1]
        mine, want = lage.state(last["live"]), tracker.snapshot(_time(last["live"]["as_of_ms"]))
        assert {**mine["windows"], "p": mine["price"], "l": mine["levels"], "d": mine["day"]} == {**want["windows"], "p": want["price"], "l": want["levels"], "d": want["day"]}


@pytest.mark.parametrize("args", [
    [], ["out=x", "symbol=BTC/USDT"], ["out=x", "ws=wss://example.com"], ["out=x", "http=https://example.com"],
    ["out=x", "ws=ws://127.0.0.1.example.com:1"], ["out=x", "key=1"], ["out=/", "ws=ws://127.0.0.1:1", "http=http://127.0.0.1:1"]])
def test_wrong_settings_are_refused(args: list[str], tmp_path: Path) -> None:
    done = subprocess.run([str(BINARY), *args], capture_output=True, text=True, timeout=20, cwd=tmp_path)
    assert done.returncode == 2 and done.stderr.startswith("tim-receiver: ")
