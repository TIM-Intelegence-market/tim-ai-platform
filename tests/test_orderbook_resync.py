"""After a gap the recorder must get a snapshot the next update fits to (PS5 28.12.2026: snapshots behind the stream,
80 min without a usable book because the next try came only after ten minutes)."""
from __future__ import annotations

import asyncio

from src.research_lab.orderbook import binance, book
from tests.test_orderbook_two_lines import Clock, FeedWS, _line, _no_sleep, _rows, upd


def depth(u: int) -> dict:
    return {"kind": "depth", "recv_ms": u, "msg": upd(u)}


def snap(u: int) -> dict:
    return {"kind": "snapshot", "recv_ms": u, "msg": {"lastUpdateId": u, "bids": [], "asks": []}}


def test_watch_agrees_with_the_book():
    """SyncWatch and a reader judge the same rows the same way: fits, misses, old and repeated updates, bad values."""
    bad = {"kind": "depth", "recv_ms": 25, "msg": {**upd(25), "b": [["1", "NaN"]]}}
    rows = [depth(1), snap(1), depth(2), depth(3), snap(3), depth(4), snap(6), depth(5), depth(6), depth(7), snap(1),
            depth(8), {"kind": "gap", "from_ms": 8, "to_ms": 9}, depth(20), snap(21), depth(21), depth(22),
            depth(22), depth(23), snap(24), depth(24), bad, depth(26), snap(27), depth(27)]
    watch, b, misses = binance.SyncWatch(), book.Book(), 0
    for row in rows:
        retry = watch.row("BTCUSDT", row)
        if row["kind"] == "gap":
            b.reset()
        elif row["kind"] == "snapshot":
            if not b.synced:
                b.load_snapshot(row["msg"])
        else:
            missed = b.apply(row["msg"]) == "break"
            misses += missed
            assert (retry is not None) == missed
        assert b.synced == watch.books["BTCUSDT"].synced
    assert misses == watch.total_misses == 4 and b.synced


def test_retry_waits_longer_after_each_miss_and_starts_over_after_a_fit():
    watch = binance.SyncWatch()

    def miss(u):
        watch.row("BTCUSDT", snap(u))
        return watch.row("BTCUSDT", depth(u + 5))

    assert [miss(u) for u in range(0, 80, 10)] == [2, 4, 8, 16, 32, 60, 60, 60]
    watch.row("BTCUSDT", snap(100))
    assert watch.row("BTCUSDT", depth(100)) is None
    watch.row("BTCUSDT", {"kind": "gap", "from_ms": 1, "to_ms": 2})
    assert miss(200) == 2


def _record(tmp_path, monkeypatch, clock, lines, snapshot, seconds):
    monkeypatch.setattr(binance.asyncio, "sleep", _no_sleep)
    return asyncio.run(binance.record(tmp_path, ["BTCUSDT"], stop_after=seconds, connect=lines, snapshot=snapshot,
                                      clock=clock, disk_free=lambda _: 10**12))


def test_late_snapshots_are_repeated_within_seconds(tmp_path, monkeypatch):
    clock = Clock()
    feed = FeedWS(clock, start=1000)
    calls = []

    def snapshot(symbol, limit):
        calls.append(clock())
        return {"lastUpdateId": feed.u - 50 if len(calls) <= 3 else feed.u, "bids": [], "asks": []}

    counts = _record(tmp_path, monkeypatch, clock, [_line(lambda n: feed)], snapshot, 120)
    assert len(calls) == 4 and calls[-1] - calls[0] < 20 and counts["snapshot_misses"] == 3
    assert len(list(book.replay(_rows(tmp_path)))) > 150


def test_a_malformed_message_never_stops_the_recording():
    watch = binance.SyncWatch()
    watch.row("BTCUSDT", snap(1))
    for msg in ({}, {"u": 2}, {"u": "x", "U": 1, "pu": 1}, {**upd(1), "b": [["1"]]}):
        assert watch.row("BTCUSDT", {"kind": "depth", "recv_ms": 1, "msg": msg}) is None


def test_snapshots_keep_their_distance_however_often_the_chain_breaks(tmp_path, monkeypatch):
    clock = Clock()
    calls = []

    class Broken(FeedWS):
        """Every update jumps ahead: a gap twice a second."""
        async def recv(self):
            self.u += 10
            return await super().recv()

    def snapshot(symbol, limit):
        calls.append(clock())
        return {"lastUpdateId": 1, "bids": [], "asks": []}

    counts = _record(tmp_path, monkeypatch, clock, [_line(lambda n: Broken(clock, start=1))], snapshot, 120)
    assert counts["gaps"] > 50 and len(calls) > 10
    assert min(b - a for a, b in zip(calls, calls[1:])) >= binance.RESYNC_RETRY_SECONDS


def test_a_refused_snapshot_is_asked_for_again():
    watch = binance.SyncWatch()
    refused = {"kind": "snapshot", "recv_ms": 1, "msg": {"lastUpdateId": 1, "bids": [["1", "NaN"]], "asks": []}}
    endless = {"kind": "snapshot", "recv_ms": 1, "msg": {"lastUpdateId": float("inf"), "bids": [], "asks": []}}
    assert [watch.row("BTCUSDT", r) for r in (refused, endless, snap(2), depth(2))] == [2, 4, None, None]


def test_an_exception_while_snapshotting_leaves_a_next_snapshot_due(tmp_path, monkeypatch):
    clock = Clock()
    feed, calls, real = FeedWS(clock, start=1000), [], binance.SyncWatch.row

    def row(self, symbol, r):
        if r["kind"] == "snapshot" and len(calls) == 1:
            raise RuntimeError("unexpected")
        return real(self, symbol, r)

    def snapshot(symbol, limit):
        calls.append(clock())
        return {"lastUpdateId": feed.u, "bids": [], "asks": []}

    monkeypatch.setattr(binance.SyncWatch, "row", row)
    _record(tmp_path, monkeypatch, clock, [_line(lambda n: feed)], snapshot, 120)
    assert len(calls) == 2 and calls[1] - calls[0] < 70


def test_two_symbols_are_watched_apart():
    watch = binance.SyncWatch()
    for symbol in ("BTCUSDT", "ETHUSDT"):
        watch.row(symbol, snap(1))
    assert watch.row("BTCUSDT", depth(1)) is None and watch.row("ETHUSDT", depth(5)) == 2
    assert watch.books["BTCUSDT"].synced and not watch.books["ETHUSDT"].synced
