"""P37 / P21-1-03: a connection that stays open but sends no data is a stall, not a quiet feed.

Each recorder must close such a connection after its ``STALL_SECONDS``, write exactly one gap row with
``reason: "stall"`` that starts at the last payload, reconnect and count the stall. A slow but living feed (one
message every ``STALL_SECONDS - 1`` s) must not be cut. Time runs on a fake clock: no real waiting.
"""
from __future__ import annotations

import asyncio
import json

from src.research_lab.bitunix import recorder as bitunix
from src.research_lab.depth import recorder as depth
from src.research_lab.orderbook import binance

T0 = 1_765_000_000.0
_yield = asyncio.sleep  # kept before tests patch asyncio.sleep


class Clock:
    def __init__(self, start: float = T0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


class SilentWS:
    """Open, answers nothing: every recv lets one second pass and times out (as wait_for would)."""

    def __init__(self, clock: Clock, first: list[str] | None = None) -> None:
        self.clock, self.first, self.sends = clock, list(first or []), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, msg):
        self.sends.append(msg)

    async def recv(self):
        await _yield(0)
        if self.first:
            self.clock.t += 0.1
            return self.first.pop(0)
        self.clock.t += 1.0
        raise asyncio.TimeoutError


class SlowWS(SilentWS):
    """Alive but slow: one message every ``every`` seconds, for ever."""

    def __init__(self, clock: Clock, every: float, make) -> None:
        super().__init__(clock)
        self.every, self.make, self.n = every, make, 0

    async def recv(self):
        await _yield(0)
        self.clock.t += self.every
        self.n += 1
        return self.make(self.n)


def _connector(conns):
    conns = list(conns)

    def connect(url, **_):
        if conns:
            return conns.pop(0)
        raise ConnectionError("refused")

    return connect


def _gaps(folder):
    rows = []
    for f in sorted(folder.glob("*.gz")):
        part, _ = bitunix.read_segment(f)
        rows.extend(part)
    return [r for r in rows if r.get("kind") == "gap"]


async def _no_sleep(_):
    await _yield(0)


# -- Bitunix --------------------------------------------------------------------------------------------------
def _bx_msg(n: int) -> str:
    return json.dumps({"ch": "trade", "symbol": "BTCUSDT", "ts": n, "data": [{"p": "1", "v": "1"}]})


def _run_bitunix(tmp_path, conns, clock, stop_after, monkeypatch):
    monkeypatch.setattr(bitunix.asyncio, "sleep", _no_sleep)
    return asyncio.run(bitunix.record(tmp_path, ["BTCUSDT"], stop_after=stop_after, connect=_connector(conns),
                                      clock=clock, disk_free=lambda _: 10**12))


def test_bitunix_silent_connection_is_a_stall(tmp_path, monkeypatch):
    clock = Clock()
    silent = SilentWS(clock, first=[_bx_msg(1)])
    live = SlowWS(clock, 1.0, _bx_msg)
    counts = _run_bitunix(tmp_path, [silent, live], clock, bitunix.STALL_SECONDS + 30, monkeypatch)
    assert counts["stalls"] == 1
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert len(gaps) == 1 and gaps[0]["reason"] == "stall"
    assert gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)          # the last payload, not the cut
    assert gaps[0]["to_ms"] >= gaps[0]["from_ms"] + bitunix.STALL_SECONDS * 1000


def test_bitunix_slow_but_living_feed_is_not_cut(tmp_path, monkeypatch):
    clock = Clock()
    slow = SlowWS(clock, bitunix.STALL_SECONDS - 1, _bx_msg)
    counts = _run_bitunix(tmp_path, [slow], clock, 5 * bitunix.STALL_SECONDS, monkeypatch)
    assert counts.get("stalls", 0) == 0 and counts["reconnects"] == 0
    assert _gaps(tmp_path / "BTCUSDT") == []


def test_bitunix_pongs_alone_do_not_count_as_data(tmp_path, monkeypatch):
    clock = Clock()
    pongs = SlowWS(clock, 5.0, lambda n: json.dumps({"op": "pong", "pong": n}))
    live = SlowWS(clock, 1.0, _bx_msg)
    counts = _run_bitunix(tmp_path, [pongs, live], clock, bitunix.STALL_SECONDS + 30, monkeypatch)
    assert counts["stalls"] == 1


# -- Binance USD-M order book (orderbook/binance.py) -----------------------------------------------------------
def _ob_msg(n: int) -> str:
    data = {"e": "depthUpdate", "E": n, "T": n, "s": "BTCUSDT", "U": n, "u": n, "pu": n - 1, "b": [], "a": []}
    return json.dumps({"stream": "btcusdt@depth@100ms", "data": data})


def _ob_after(n: int) -> str:
    """A feed after a reconnect: Binance goes on with later update ids (P38 writes a gap only on a broken chain)."""
    return _ob_msg(n + 1000)


SNAP = {"lastUpdateId": 1, "bids": [["99.0", "1"]], "asks": [["101.0", "1"]]}


def _run_orderbook(tmp_path, conns, clock, stop_after, monkeypatch):
    monkeypatch.setattr(binance.asyncio, "sleep", _no_sleep)
    return asyncio.run(binance.record(tmp_path, ["BTCUSDT"], stop_after=stop_after, connect=_connector(conns),
                                      snapshot=lambda s, n: SNAP, clock=clock, disk_free=lambda _: 10**12))


def test_orderbook_silent_connection_is_a_stall(tmp_path, monkeypatch):
    clock = Clock()
    silent = SilentWS(clock, first=[_ob_msg(1)])
    live = SlowWS(clock, 1.0, _ob_after)
    counts = _run_orderbook(tmp_path, [silent, live], clock, binance.STALL_SECONDS + 30, monkeypatch)
    assert counts["stalls"] == 1
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert len(gaps) == 1 and gaps[0]["reason"] == "stall"
    assert gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)


def test_orderbook_slow_but_living_feed_is_not_cut(tmp_path, monkeypatch):
    clock = Clock()
    slow = SlowWS(clock, binance.STALL_SECONDS - 1, _ob_msg)
    counts = _run_orderbook(tmp_path, [slow], clock, 5 * binance.STALL_SECONDS, monkeypatch)
    assert counts.get("stalls", 0) == 0 and counts["reconnects"] == 0
    assert _gaps(tmp_path / "BTCUSDT") == []


# -- Binance depth recorder (depth/recorder.py), one stream at a time ------------------------------------------
def _dp_msg(n: int) -> str:
    data = {"e": "depthUpdate", "E": n, "T": n, "s": "BTCUSDT", "U": n, "u": n, "pu": n - 1, "b": [], "a": []}
    return json.dumps({"stream": "btcusdt@depth@100ms", "data": data})


def _tr_msg(n: int) -> str:
    data = {"e": "aggTrade", "E": n, "s": "BTCUSDT", "a": n, "p": "1", "q": "1", "f": n, "l": n, "T": n, "m": True}
    return json.dumps({"stream": "btcusdt@aggTrade", "data": data})


def _run_depth_stream(tmp_path, stream, conns, clock, run_for):
    rec = depth.Recorder(tmp_path, clock=clock, fetch_snapshot=lambda: {"lastUpdateId": 0, "bids": [], "asks": []})
    started = clock()
    url = depth.DEPTH_URL if stream == "depth" else depth.TRADE_URL
    asyncio.run(depth._stream(rec, stream, url, _connector(conns), lambda: clock() - started >= run_for, _no_sleep))
    rec.writer.close()
    return rec


def test_depth_streams_have_their_own_limits():
    assert depth.STALL_SECONDS["depth"] == 60.0
    assert depth.STALL_SECONDS["trades"] == 120.0


def test_depth_silent_depth_stream_is_a_stall(tmp_path):
    clock = Clock()
    limit = depth.STALL_SECONDS["depth"]
    rec = _run_depth_stream(tmp_path, "depth", [SilentWS(clock, first=[_dp_msg(1)]), SlowWS(clock, 1.0, _dp_msg)],
                            clock, limit + 30)
    assert rec.counts["stalls"] == 1
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert len(gaps) == 1 and gaps[0]["reason"] == "stall" and gaps[0]["stream"] == "depth"
    assert gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)


def test_depth_slow_but_living_trade_stream_is_not_cut(tmp_path):
    clock = Clock()
    limit = depth.STALL_SECONDS["trades"]
    rec = _run_depth_stream(tmp_path, "trades", [SlowWS(clock, limit - 1, _tr_msg)], clock, 5 * limit)
    assert rec.counts.get("stalls", 0) == 0 and rec.counts["reconnects"] == 0
    assert _gaps(tmp_path / "BTCUSDT") == []


def test_ordinary_reconnect_gap_has_no_stall_reason(tmp_path, monkeypatch):
    """A connection that drops (not a stall) keeps the old gap row without ``reason``."""
    clock = Clock()

    class Drops(SilentWS):
        async def recv(self):
            await _yield(0)
            if self.first:
                self.clock.t += 0.1
                return self.first.pop(0)
            raise ConnectionError("closed")

    counts = _run_orderbook(tmp_path, [Drops(clock, first=[_ob_msg(1)]), SlowWS(clock, 1.0, _ob_after)], clock, 20,
                            monkeypatch)
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert counts.get("stalls", 0) == 0 and len(gaps) == 1 and "reason" not in gaps[0]


# -- the receive timeout is capped by the guard: a stall is seen on time, not at the next ping/flush ------------
class HonourWS(SilentWS):
    """Silent after ``first``, but lets exactly the receive timeout pass that the recorder asked for."""

    timeout = [1.0]

    async def recv(self):
        await _yield(0)
        if self.first:
            self.clock.t += 0.1
            return self.first.pop(0)
        self.clock.t += HonourWS.timeout[0]
        raise asyncio.TimeoutError


def _spy_wait_for(monkeypatch):
    real = asyncio.wait_for

    async def spy(aw, timeout=None):
        HonourWS.timeout[0] = timeout
        return await real(aw, timeout=None)

    monkeypatch.setattr(asyncio, "wait_for", spy)


def test_bitunix_stall_is_seen_within_a_second_not_at_the_next_ping(tmp_path, monkeypatch):
    _spy_wait_for(monkeypatch)
    clock = Clock()
    counts = _run_bitunix(tmp_path, [HonourWS(clock, first=[_bx_msg(1)]), SlowWS(clock, 0.1, _bx_msg)], clock,
                          bitunix.STALL_SECONDS + 60, monkeypatch)
    gap = _gaps(tmp_path / "BTCUSDT")[0]
    assert counts["stalls"] == 1
    assert gap["to_ms"] - gap["from_ms"] <= bitunix.STALL_SECONDS * 1000 + 1000   # without the cap: up to a ping (20 s) late


def test_orderbook_stall_is_seen_within_a_second_not_at_the_next_flush(tmp_path, monkeypatch):
    _spy_wait_for(monkeypatch)
    clock = Clock()
    counts = _run_orderbook(tmp_path, [HonourWS(clock, first=[_ob_msg(1)]), SlowWS(clock, 0.1, _ob_after)], clock,
                            binance.STALL_SECONDS + 60, monkeypatch)
    gap = _gaps(tmp_path / "BTCUSDT")[0]
    assert counts["stalls"] == 1
    assert gap["to_ms"] - gap["from_ms"] <= binance.STALL_SECONDS * 1000 + 1000   # without the cap: up to a flush (5 s) late


# -- P37-R2 (Codex FAIL, Leitung 20:12): the stall gap ends at the first accepted data message after the reconnect ----
def _rows(folder):
    rows = []
    for f in sorted(folder.glob("*.gz")):
        rows.extend(bitunix.read_segment(f)[0])
    return rows


class LateWS(SilentWS):
    """Connects, stays silent for ``after`` seconds (1 s receive timeouts, so the recorder's loop keeps running and
    takes its connect snapshot), then sends one message a second."""

    def __init__(self, clock: Clock, after: float, make) -> None:
        super().__init__(clock)
        self.after, self.make, self.n, self.start = after, make, 0, None

    async def recv(self):
        await _yield(0)
        if self.start is None:
            self.start = self.clock.t
        self.clock.t += 1.0
        if self.clock.t - self.start < self.after:
            raise asyncio.TimeoutError
        self.n += 1
        return self.make(self.n)


def _gap_then_data(rows, data_kind):
    """The one stall gap, and the data row right after it (the gap is written just before that first message)."""
    i = next(i for i, r in enumerate(rows) if r.get("kind") == "gap")
    after = rows[i + 1]
    assert after["kind"] == data_kind, f"gap not followed by the first {data_kind} row: {after}"
    return rows[i], after


def test_bitunix_gap_ends_at_first_message_30s_after_connect(tmp_path, monkeypatch):
    clock = Clock()
    delayed = LateWS(clock, 30.0, _bx_msg)                          # connects, first data only after 30 s
    counts = _run_bitunix(tmp_path, [SilentWS(clock, first=[_bx_msg(1)]), delayed], clock,
                          bitunix.STALL_SECONDS + 60, monkeypatch)
    gap, first = _gap_then_data(_rows(tmp_path / "BTCUSDT"), "trade")
    assert counts["stalls"] == 1 and len(_gaps(tmp_path / "BTCUSDT")) == 1
    assert gap["reason"] == "stall" and gap["from_ms"] == int((T0 + 0.1) * 1000)
    assert gap["to_ms"] == first["recv_ms"]
    assert gap["to_ms"] >= gap["from_ms"] + (bitunix.STALL_SECONDS + 30) * 1000


def test_bitunix_two_silent_connections_are_one_gap(tmp_path, monkeypatch):
    clock = Clock()
    conns = [SilentWS(clock, first=[_bx_msg(1)]), SilentWS(clock), SlowWS(clock, 1.0, _bx_msg)]
    counts = _run_bitunix(tmp_path, conns, clock, 2 * bitunix.STALL_SECONDS + 30, monkeypatch)
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert counts["stalls"] == 2 and counts["gaps"] == 1 and len(gaps) == 1
    gap, first = _gap_then_data(_rows(tmp_path / "BTCUSDT"), "trade")
    assert gap["from_ms"] == int((T0 + 0.1) * 1000) and gap["to_ms"] == first["recv_ms"]
    assert gap["to_ms"] >= gap["from_ms"] + 2 * bitunix.STALL_SECONDS * 1000


def test_orderbook_gap_ends_at_first_message_and_a_snapshot_follows(tmp_path, monkeypatch):
    clock = Clock()
    counts = _run_orderbook(tmp_path, [SilentWS(clock, first=[_ob_msg(1)]), LateWS(clock, 30.0, _ob_after)], clock,
                            binance.STALL_SECONDS + 60, monkeypatch)
    rows = _rows(tmp_path / "BTCUSDT")
    gap, first = _gap_then_data(rows, "depth")
    assert counts["stalls"] == 1 and len(_gaps(tmp_path / "BTCUSDT")) == 1
    assert gap["reason"] == "stall" and gap["to_ms"] == first["recv_ms"]
    assert gap["to_ms"] >= gap["from_ms"] + (binance.STALL_SECONDS + 30) * 1000
    # the gap resets the rebuilt book (book.py): a snapshot must come after it, or the book waits SNAPSHOT_EVERY
    i = rows.index(gap)
    assert any(r["kind"] == "snapshot" for r in rows[i + 1:])


def test_orderbook_two_silent_connections_are_one_gap(tmp_path, monkeypatch):
    clock = Clock()
    conns = [SilentWS(clock, first=[_ob_msg(1)]), SilentWS(clock), SlowWS(clock, 1.0, _ob_after)]
    counts = _run_orderbook(tmp_path, conns, clock, 2 * binance.STALL_SECONDS + 30, monkeypatch)
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert counts["stalls"] == 2 and counts["gaps"] == 1 and len(gaps) == 1
    assert gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)


def test_orderbook_stall_then_drop_is_still_one_stall_gap(tmp_path, monkeypatch):
    """A drop before the first message after a stall does not open a second gap: the stall gap keeps running."""
    clock = Clock()

    class DropsAtOnce(SilentWS):
        async def recv(self):
            await _yield(0)
            raise ConnectionError("closed")

    conns = [SilentWS(clock, first=[_ob_msg(1)]), DropsAtOnce(clock), SlowWS(clock, 1.0, _ob_after)]
    _run_orderbook(tmp_path, conns, clock, binance.STALL_SECONDS + 30, monkeypatch)
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert len(gaps) == 1 and gaps[0]["reason"] == "stall" and gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)


def test_depth_gap_ends_at_first_message_and_a_snapshot_follows(tmp_path):
    clock = Clock()
    limit = depth.STALL_SECONDS["depth"]
    rec = _run_depth_stream(tmp_path, "depth", [SilentWS(clock, first=[_dp_msg(1)]), LateWS(clock, 30.0, _dp_msg)],
                            clock, limit + 60 + depth.SNAPSHOT_MIN_SECONDS)
    rows = _rows(tmp_path / "BTCUSDT")
    gap, first = _gap_then_data(rows, "depth")
    assert rec.counts["stalls"] == 1 and len(_gaps(tmp_path / "BTCUSDT")) == 1
    assert gap["reason"] == "stall" and gap["stream"] == "depth" and gap["to_ms"] == first["recv_ms"]
    assert gap["to_ms"] >= gap["from_ms"] + (limit + 30) * 1000
    i = rows.index(gap)
    assert any(r["kind"] == "snapshot" for r in rows[i + 1:])        # replay invalidates on the gap (replay.py)


def test_depth_two_silent_connections_are_one_gap(tmp_path):
    clock = Clock()
    limit = depth.STALL_SECONDS["trades"]
    conns = [SilentWS(clock, first=[_tr_msg(1)]), SilentWS(clock), SlowWS(clock, 1.0, _tr_msg)]
    rec = _run_depth_stream(tmp_path, "trades", conns, clock, 2 * limit + 30)
    gaps = _gaps(tmp_path / "BTCUSDT")
    assert rec.counts["stalls"] == 2 and len(gaps) == 1 and gaps[0]["stream"] == "trades"
    assert gaps[0]["from_ms"] == int((T0 + 0.1) * 1000)
