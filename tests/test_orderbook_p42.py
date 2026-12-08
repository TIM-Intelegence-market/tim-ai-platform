"""P42 (Leitung 08.12.2026, follow-up of P40): health numbers and keepalive of the order book recorder.

(a) loop lag: a 1 s timer measures how late the event loop wakes; status.json gets per line last_recv_ms, the
    current and the highest lag recv - E, and the loop lag max per minute (last 60 minutes).
(b) keepalive: ping_interval 20 s, ping_timeout 60 s, max_queue large enough for 60 s of backlog.
(c) a chain break the exchange made (a live line jumps itself, L3 08.12. 05:05:03, also with one line) is a gap row
    with reason "exchange_chain"; the book resets on it as before.
"""
from __future__ import annotations

import asyncio
import json
import time

from src.research_lab.orderbook import binance, book
from tests.test_orderbook_two_lines import Clock, FeedWS, SilentWS, Sink, _line, _record, _rows, upd

_yield = asyncio.sleep


# -- (a) loop lag ------------------------------------------------------------------------------------------------
def test_loop_lag_keeps_max_per_minute_and_only_the_last_60():
    lag = binance.LoopLag()
    lag.add(5, wall_ms=0)
    lag.add(40, wall_ms=30_000)
    lag.add(7, wall_ms=61_000)
    assert lag.max_ms == 40
    assert lag.per_minute() == [[0, 40], [60_000, 7]]
    for m in range(2, 70):
        lag.add(m, wall_ms=m * 60_000)
    per = lag.per_minute()
    assert len(per) == 60 and per[-1] == [69 * 60_000, 69] and per[0] == [10 * 60_000, 10]
    assert lag.max_ms == 69


def test_loop_watch_sees_a_blocked_loop():
    async def main():
        lag = binance.LoopLag()
        handle = binance.watch_loop(lag, clock=time.time, interval=0.05)
        await asyncio.sleep(0.12)
        time.sleep(0.3)                      # the loop is blocked: the timer fires about 0.3 s late
        await asyncio.sleep(0.12)
        handle.cancel()
        return lag

    lag = asyncio.run(main())
    assert 200 <= lag.max_ms < 2000
    assert lag.per_minute() and lag.per_minute()[-1][1] == lag.max_ms


def test_status_has_per_line_lag_and_loop_lag(tmp_path, monkeypatch):
    clock = Clock()
    counts = _record(tmp_path, monkeypatch, clock, _line(lambda n: FeedWS(clock, start=1)),
                     _line(lambda n: SilentWS(clock)), 30)
    status = json.loads((tmp_path / "status.json").read_text())
    a = status["counts"]["lines"]["A"]
    assert a["last_recv_ms"] > 0
    assert a["lag_ms"] == a["last_recv_ms"] - a["last_E"]           # E of the fake = u: the lag is recv - E
    assert a["lag_max_ms"] >= a["lag_ms"]
    assert "last_recv_ms" not in status["counts"]["lines"]["B"]        # B sent nothing
    assert set(status["counts"]["loop"]) == {"lag_max_ms", "per_minute"}
    assert counts["lines"]["A"]["last_recv_ms"] == a["last_recv_ms"]


# -- (b) keepalive --------------------------------------------------------------------------------------------------
def test_connect_uses_keepalive_60s_and_a_queue_for_60s_backlog(tmp_path, monkeypatch):
    clock = Clock()
    seen = []

    def connect(url, **kw):
        seen.append(kw)
        return FeedWS(clock, start=1)

    _record(tmp_path, monkeypatch, clock, connect, connect, 10)
    assert seen and all(kw["ping_interval"] == 20 and kw["ping_timeout"] == 60 for kw in seen)
    assert all(kw["max_queue"] == binance.MAX_QUEUE for kw in seen)
    assert binance.MAX_QUEUE >= 60 * 10 * 2          # 60 s of ~10 updates/s, two symbols at least
    assert binance.PING_TIMEOUT < binance.STALL_SECONDS + 1


# -- (c) exchange chain break -------------------------------------------------------------------------------------
def test_one_line_jump_is_exchange_chain_gap():
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.offer("A", upd(20, pu=15), 2100)                 # the live line itself jumps: 11..15 never came
    m.offer("A", upd(21), 2200)
    m.expire(3200)
    (gap,) = sink.gaps()
    assert gap["reason"] == "exchange_chain"
    assert m.exchange_gaps == 1 and sink.us() == list(range(1, 11)) + [20, 21]


def test_both_lines_jump_is_one_exchange_chain_gap():
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    m.line_up("B")
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
        m.offer("B", upd(u), 1000 + 100 * i + 5)
    m.offer("A", upd(20, pu=15), 2100)
    m.offer("B", upd(20, pu=15), 2105)
    m.offer("A", upd(21), 2200)
    m.offer("B", upd(21), 2205)
    m.expire(3300)
    assert [g.get("reason") for g in sink.gaps()] == ["exchange_chain"] and m.exchange_gaps == 1


def test_fresh_line_ahead_after_reconnect_is_not_exchange_chain():
    """L1/L2: the late line drops, the fresh line is ahead; that hole is ours, not the exchange's."""
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.line_down("A")
    m.line_up("B")
    m.offer("B", upd(30, pu=29), 3000)                 # first update of a new connection: no jump of its own
    m.offer("B", upd(31), 3100)
    m.expire(4100)
    (gap,) = sink.gaps()
    assert gap.get("reason") != "exchange_chain" and m.exchange_gaps == 0


def test_reconnect_resets_the_lines_own_chain():
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    for i, u in enumerate(range(1, 6)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.line_down("A")
    m.line_up("A")
    m.offer("A", upd(30, pu=29), 3000)
    m.expire(4100)
    assert [g.get("reason") for g in sink.gaps()] == [None] and m.exchange_gaps == 0


def test_book_resets_on_exchange_chain_gap_and_resyncs_on_snapshot():
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    rows = [{"kind": "snapshot", "recv_ms": 900, "msg": {"lastUpdateId": 2, "bids": [["100", "1"]], "asks": []}}]
    for i, u in enumerate(range(2, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.offer("A", upd(20, pu=15), 2100)
    m.expire(3200)
    rows += [r for _, r in sink.rows]
    rows.append({"kind": "snapshot", "recv_ms": 3300, "msg": {"lastUpdateId": 21, "bids": [["101", "1"]], "asks": []}})
    rows.append({"kind": "depth", "recv_ms": 3400, "msg": upd(21)})
    states = [(t, b.synced) for t, b in book.replay(rows)]
    times = [t for t, _ in states]
    assert 20 not in times                             # the update right after the break is not applied unsynced
    assert [r.get("reason") for r in rows if r["kind"] == "gap"] == ["exchange_chain"]
    assert states[-1] == (21, True)


def test_record_counts_exchange_chain_gaps(tmp_path, monkeypatch):
    clock = Clock()

    class JumpWS(FeedWS):
        async def recv(self):
            if self.u == 20:
                self.u = 31                            # the exchange skips 20..29 on this live connection
                await _yield(0)
                self.clock.t += self.every
                return json.dumps({"stream": "btcusdt@depth@100ms", "data": upd(30, pu=25)})
            return await super().recv()

    counts = _record(tmp_path, monkeypatch, clock, _line(lambda n: JumpWS(clock, start=1)),
                     _line(lambda n: SilentWS(clock)), 40)
    gaps = [r for r in _rows(tmp_path) if r["kind"] == "gap"]
    assert [g.get("reason") for g in gaps] == ["exchange_chain"]
    assert counts["exchange_chain_gaps"] == 1


# -- P42-R2 (KRITIK/P42.md): the evidence is kept at the moment of the break, not only for 60 minutes ---------------
def test_loop_lag_recent_max_is_the_last_60_seconds():
    lag = binance.LoopLag()
    lag.add(5, wall_ms=0)
    lag.add(40, wall_ms=30_000)
    lag.add(7, wall_ms=61_000)
    assert lag.recent_max(61_000) == 40
    assert lag.recent_max(91_000) == 7
    assert lag.recent_max(200_000) == 0


def test_gap_row_carries_the_health_at_that_moment():
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.health = lambda: {"at_ms": 3200, "loop_lag_max_ms_60s": 28_000, "lines": {"A": {"lag_ms": 22_300}}}
    m.line_up("A")
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.offer("A", upd(20, pu=15), 2100)
    m.expire(3200)
    (gap,) = sink.gaps()
    assert gap["health"]["loop_lag_max_ms_60s"] == 28_000 and gap["health"]["lines"]["A"]["lag_ms"] == 22_300


def test_record_gap_row_has_loop_and_line_lag(tmp_path, monkeypatch):
    clock = Clock()

    class JumpWS(FeedWS):
        async def recv(self):
            if self.u == 20:
                self.u = 31
                await _yield(0)
                self.clock.t += self.every
                return json.dumps({"stream": "btcusdt@depth@100ms", "data": upd(30, pu=25)})
            return await super().recv()

    _record(tmp_path, monkeypatch, clock, _line(lambda n: JumpWS(clock, start=1)), _line(lambda n: SilentWS(clock)), 40)
    (gap,) = [r for r in _rows(tmp_path) if r["kind"] == "gap"]
    h = gap["health"]
    assert h["at_ms"] > 0 and h["at"].endswith("+00:00") and "loop_lag_max_ms_60s" in h
    a = h["lines"]["A"]
    assert {"lag_ms", "lag_max_ms", "lag_max_ms_60s", "last_recv_ms"} <= set(a)
    assert a["lag_max_ms_60s"] >= a["lag_ms"] > 0                       # the window holds the line's recent lags
    assert "B" in h["lines"]                                           # a silent line is listed too (no values)


def test_stall_log_line_has_iso_time_and_health(tmp_path, monkeypatch, capsys):
    clock = Clock()
    _record(tmp_path, monkeypatch, clock, _line(lambda n: SilentWS(clock)), _line(lambda n: FeedWS(clock, start=1)),
            3 * binance.STALL_SECONDS)
    lines = [l for l in capsys.readouterr().out.splitlines() if "stall" in l]
    assert lines
    line = lines[0]
    iso = line.split()[2]
    assert iso[:4].isdigit() and "T" in iso and iso.endswith("+00:00")
    health = json.loads(line.split("health=", 1)[1])
    assert "loop_lag_max_ms_60s" in health and set(health["lines"]) == {"A", "B"}


def test_exchange_hole_marked_when_the_fresh_line_offers_first():
    """KRITIK/P42 run 2: B just reconnected and is ahead, A is live and jumps over the same hole 5 ms after B."""
    sink = Sink()
    m = binance.ChainMerge(sink.write, hold_ms=1000)
    m.line_up("A")
    for i, u in enumerate(range(1, 11)):
        m.offer("A", upd(u), 1000 + 100 * i)
    m.line_up("B")
    m.offer("B", upd(20, pu=15), 2100)                 # first update of B's new connection: no jump of its own
    m.offer("A", upd(20, pu=15), 2105)                 # A's own chain jumps 10 -> 20: the exchange's hole
    m.offer("B", upd(21), 2200)
    m.offer("A", upd(21), 2205)
    m.expire(3300)
    assert [g.get("reason") for g in sink.gaps()] == ["exchange_chain"] and m.exchange_gaps == 1


def test_hold_max_is_55s_below_keepalive_and_stall():
    assert binance.HOLD_MAX_MS == 55_000
    assert binance.HOLD_MAX_MS < binance.PING_TIMEOUT * 1000 and binance.HOLD_MAX_MS < binance.STALL_SECONDS * 1000
