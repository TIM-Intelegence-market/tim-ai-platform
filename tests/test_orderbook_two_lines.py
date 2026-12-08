"""P38 (Uzi "go zweite leitung" 07.12.2026): the order book recorder keeps two independent connections to the same
Binance stream. Every depth update is written exactly once (key: update id ``u``; chain ``pu`` = last written ``u``),
duplicates of the other line are dropped (``dup_dropped``), a stall of one line writes no gap while the other carries
the chain, and a gap row is written only when the chain really breaks on both lines. Fake clock, no real waiting.
"""
from __future__ import annotations

import asyncio
import json

from src.research_lab.bitunix import recorder as bitunix
from src.research_lab.orderbook import binance

T0 = 1_765_000_000.0
_yield = asyncio.sleep  # kept before tests patch asyncio.sleep


def upd(u: int, pu: int | None = None, symbol: str = "BTCUSDT") -> dict:
    pu = u - 1 if pu is None else pu
    return {"e": "depthUpdate", "E": u, "T": u, "s": symbol, "U": pu + 1, "u": u, "pu": pu, "b": [], "a": []}


# -- the merge itself (pure, explicit times) --------------------------------------------------------------------
class Sink:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    def write(self, symbol: str, row: dict, now_ms: int) -> None:
        self.rows.append((symbol, row))

    def us(self) -> list[int]:
        return [r["msg"]["u"] for _, r in self.rows if r["kind"] == "depth"]

    def gaps(self) -> list[dict]:
        return [r for _, r in self.rows if r["kind"] == "gap"]


def _merge(sink):
    return binance.ChainMerge(sink.write, hold_ms=1000)


def test_merge_both_lines_deliver_every_u_once():                                                    # (b)
    sink = Sink()
    m = _merge(sink)
    for i, u in enumerate(range(1, 51)):
        m.offer("A", upd(u), 1000 + 100 * i)
        m.offer("B", upd(u), 1000 + 100 * i + 7)                  # the same update 7 ms later on line B
        m.expire(1000 + 100 * i + 7)
    assert sink.us() == list(range(1, 51)) and sink.gaps() == []
    assert m.dup_dropped == 50


def test_merge_line_a_silent_b_carries_the_chain():                                                    # (a)
    sink = Sink()
    m = _merge(sink)
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    for i, u in enumerate(range(11, 101)):                                    # A is dead from here, B alone
        m.offer("B", upd(u), 2000 + 100 * i)
        m.expire(2000 + 100 * i)
    assert sink.us() == list(range(1, 101)) and sink.gaps() == []


def test_merge_alternating_lines_with_offset_no_dup_no_gap():                                           # (d)
    """Each line keeps its own order (as a real connection does), the lines differ by an offset that changes sides.

    Part 1: A carries only odd ids, B only even ids, B 30 ms ahead: B's update often arrives before the older one
    from A, waits in the hold and is written right after A fills the hole.
    Part 2: both carry every id, the faster line changes every 5 updates: every id once, the copy dropped.
    """
    sink = Sink()
    m = _merge(sink)
    events = []
    for k in range(20):
        t = 1000 + 100 * k
        events.append((t + 30 if k else 900, "A", 2 * k + 1))   # the very first update starts the chain
        events.append((t, "B", 2 * k + 2))
    for k in range(40):
        u, t = 41 + k, 5000 + 100 * k
        lead, lag = ("A", "B") if (k // 5) % 2 == 0 else ("B", "A")
        events.append((t, lead, u))
        events.append((t + 20, lag, u))
    for t, line, u in sorted(events):
        m.offer(line, upd(u), t)
        m.expire(t)
    assert sink.us() == list(range(1, 81)) and sink.gaps() == []
    assert m.dup_dropped == 40


def test_merge_break_on_both_lines_is_one_gap_then_the_chain_goes_on():                                  # (c)
    sink = Sink()
    m = _merge(sink)
    m.offer("A", upd(1), 1000)
    m.offer("B", upd(1), 1005)
    m.offer("A", upd(500), 90_000)                 # both lines lost 2..499: held first, the other line may fill it
    m.offer("B", upd(500), 90_004)
    m.offer("A", upd(501), 90_100)
    m.expire(90_900)
    assert sink.gaps() == []                     # still inside the hold window
    m.expire(91_000)
    gaps = sink.gaps()
    assert len(gaps) == 1 and gaps[0]["from_ms"] == 1000 and gaps[0]["to_ms"] == 90_000
    assert sink.us() == [1, 500, 501]
    kinds = [r["kind"] for _, r in sink.rows]
    assert kinds == ["depth", "gap", "depth", "depth"]      # the gap row comes right before the update after it


def test_merge_keeps_symbols_apart():
    sink = Sink()
    m = _merge(sink)
    m.offer("A", upd(10, symbol="BTCUSDT"), 1000)
    m.offer("B", upd(10, symbol="ETHUSDT"), 1001)          # same u, other symbol: not a duplicate
    m.offer("A", upd(11, symbol="ETHUSDT"), 1002)
    assert [(s, r["msg"]["u"]) for s, r in sink.rows] == [("BTCUSDT", 10), ("ETHUSDT", 10), ("ETHUSDT", 11)]
    assert m.dup_dropped == 0


# -- the recorder with two fake lines ---------------------------------------------------------------------------
class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> float:
        return self.t


class SilentWS:
    """Open, sends ``first`` and then nothing: each recv lets one second pass and times out."""

    def __init__(self, clock, first=()) -> None:
        self.clock, self.first = clock, list(first)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, msg):
        pass

    async def recv(self):
        await _yield(0)
        if self.first:
            self.clock.t += 0.05
            return self.first.pop(0)
        self.clock.t += 1.0
        raise asyncio.TimeoutError


class FeedWS(SilentWS):
    """One update every ``every`` seconds, ids from ``start`` on, for ever."""

    def __init__(self, clock, start: int, every: float = 0.5) -> None:
        super().__init__(clock)
        self.u, self.every = start, every

    async def recv(self):
        await _yield(0)
        self.clock.t += self.every
        msg = json.dumps({"stream": "btcusdt@depth@100ms", "data": upd(self.u)})
        self.u += 1
        return msg


def _line(factory):
    """A connector for one line: ``factory(n)`` gives its n-th connection (n = 0, 1, ...)."""
    n = [0]

    def connect(url, **_):
        conn = factory(n[0])
        n[0] += 1
        return conn

    return connect


async def _no_sleep(_):
    await _yield(0)


def _record(tmp_path, monkeypatch, clock, line_a, line_b, seconds):
    monkeypatch.setattr(binance.asyncio, "sleep", _no_sleep)
    return asyncio.run(binance.record(tmp_path, ["BTCUSDT"], stop_after=seconds, connect=[line_a, line_b],
                                      snapshot=lambda s, n: {"lastUpdateId": 1, "bids": [], "asks": []},
                                      clock=clock, disk_free=lambda _: 10**12))


def _rows(tmp_path):
    rows = []
    for f in sorted((tmp_path / "BTCUSDT").glob("*.gz")):
        rows.extend(bitunix.read_segment(f)[0])
    return rows


def _us(rows):
    return [r["msg"]["u"] for r in rows if r["kind"] == "depth"]


def test_record_line_a_silent_b_delivers_no_gap_chain_complete(tmp_path, monkeypatch):                  # (a)
    clock = Clock()
    feed = {"b": None}

    def b(n):
        feed["b"] = FeedWS(clock, start=1)
        return feed["b"]

    counts = _record(tmp_path, monkeypatch, clock, _line(lambda n: SilentWS(clock)), _line(b),
                     3 * binance.STALL_SECONDS)
    rows = _rows(tmp_path)
    us = _us(rows)
    assert [r for r in rows if r["kind"] == "gap"] == [] and counts["gaps"] == 0
    assert us == list(range(1, len(us) + 1)) and len(us) > 50
    assert counts["lines"]["A"]["stalls"] >= 1 and counts["lines"]["B"].get("stalls", 0) == 0


def test_record_both_lines_deliver_every_u_once(tmp_path, monkeypatch):                                    # (b)
    clock = Clock()
    counts = _record(tmp_path, monkeypatch, clock, _line(lambda n: FeedWS(clock, start=1)),
                     _line(lambda n: FeedWS(clock, start=1)), 60)
    us = _us(_rows(tmp_path))
    assert us == sorted(set(us)) == list(range(1, len(us) + 1))
    assert counts["dup_dropped"] >= 1 and counts["gaps"] == 0 and counts["depth"] == len(us)


def test_record_both_lines_silent_is_exactly_one_gap(tmp_path, monkeypatch):                              # (c)
    clock = Clock()
    first = json.dumps({"stream": "btcusdt@depth@100ms", "data": upd(1)})

    def line(n):
        return SilentWS(clock, first=[first]) if n == 0 else FeedWS(clock, start=1000)

    counts = _record(tmp_path, monkeypatch, clock, _line(line), _line(line), 3 * binance.STALL_SECONDS)
    rows = _rows(tmp_path)
    gaps = [r for r in rows if r["kind"] == "gap"]
    assert len(gaps) == 1 and counts["gaps"] == 1 and gaps[0]["reason"] == "stall"
    assert counts["stalls"] >= 2
    us = _us(rows)
    assert us[0] == 1 and us[1] == 1000 and us == sorted(set(us))
    i = rows.index(gaps[0])
    assert rows[i + 1]["kind"] == "depth" and rows[i + 1]["msg"]["u"] == 1000 and gaps[0]["to_ms"] == rows[i + 1]["recv_ms"]
    assert any(r["kind"] == "snapshot" for r in rows[i + 1:])        # book.py resets on the gap: snapshot again


def test_record_one_line_stall_writes_no_gap_but_counts_it(tmp_path, monkeypatch):
    clock = Clock()
    first = json.dumps({"stream": "btcusdt@depth@100ms", "data": upd(1)})
    counts = _record(tmp_path, monkeypatch, clock,
                     _line(lambda n: SilentWS(clock, first=[first]) if n == 0 else FeedWS(clock, start=1)),
                     _line(lambda n: FeedWS(clock, start=1)), 3 * binance.STALL_SECONDS)
    assert counts["gaps"] == 0 and counts["lines"]["A"]["stalls"] == 1 and counts["lines"]["A"]["reconnects"] >= 1


def test_record_lines_connect_staggered(tmp_path, monkeypatch):
    clock = Clock()
    at = {"A": [], "B": []}

    def track(name):
        def factory(n):
            at[name].append(clock())
            return FeedWS(clock, start=1)
        return factory

    _record(tmp_path, monkeypatch, clock, _line(track("A")), _line(track("B")), 30)
    assert at["A"] and at["B"] and at["B"][0] - at["A"][0] >= binance.LINE_STAGGER_SECONDS
