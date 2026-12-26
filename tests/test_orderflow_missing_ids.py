"""Skipped aggTrade ids in the live orderflow (review of 26.12.2026): 100, 102, then 101 must never read as a clean delta."""
from __future__ import annotations

import asyncio
import copy
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard.orderflow_tile import section, tile
from src.models.market_data import Trade
from src.orderflow import live_state as ls

T0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
SYMBOL = "BTCUSDT"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def trade(tid: int, seconds: float, qty: float, buy: bool | None, price: float = 49_000.0) -> Trade:
    return Trade(SYMBOL, price, qty, at(seconds), tid, buyer_is_maker=None if buy is None else not buy)


A, B, C = trade(100, 0, 1, True), trade(101, 1, 3, False), trade(102, 2, 1, True)


class Store:
    """The reads of the live loop over a list of stored trades."""

    def __init__(self, *trades: Trade) -> None:
        self.trades, self.reads = list(trades), []

    async def agg_trades_since(self, symbol, since):
        self.reads.append(since)
        return sorted((t for t in self.trades if t.event_time >= since), key=lambda t: (t.event_time, t.trade_id))

    async def stored_ids(self, _repository, symbol, ids):
        self.probed = list(ids)
        return {t.trade_id for t in self.trades} & set(ids)


def step(tracker: ls.LiveOrderflowTracker, store: Store, since: datetime, now: datetime, monkeypatch) -> tuple[datetime, dict]:
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(ls, "datetime", Clock)
    since = asyncio.run(ls.follow(tracker, store, since, store.stored_ids))
    monkeypatch.undo()
    return since, tracker.snapshot(now)


def test_the_missing_sale_warns_until_it_is_stored_and_then_counts(monkeypatch) -> None:
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(A, C)
    since, early = step(tracker, store, at(-60), at(3), monkeypatch)
    window = early["windows"]["1m"]
    assert (window["trades"], window["volume"], window["delta"], window["buy_share"]) == (2, 2, 2, 1)  # wrong, and said:
    assert early["quality"]["status"] == "LÜCKE" and early["quality"]["missing_ids"] == 1
    assert early["quality"]["windows"] == {"1m": False, "5m": False, "15m": False, "day": False}
    published = copy.deepcopy(early)
    store.trades.append(B)
    _since, later = step(tracker, store, since, at(13), monkeypatch)
    window = later["windows"]["1m"]
    assert (window["trades"], window["volume"], window["delta"], window["buy_share"]) == (3, 5, -1, 0.4)
    assert later["quality"]["status"] == "OK" and later["quality"]["note"] == "" and all(later["quality"]["windows"].values())
    assert later["day"]["cvd"] == -1 and early == published
    in_order = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    in_order.ingest([A, B, C], available_at=at(13))
    assert in_order.snapshot(at(13))["snapshot_hash"] == later["snapshot_hash"]


def test_a_gap_is_filled_only_when_every_id_is_there(monkeypatch) -> None:
    trades = [trade(i, i - 100, 1, i % 3 == 0) for i in range(100, 110)]
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(*trades[:3], *trades[7:])
    since, _ = step(tracker, store, at(-60), at(10), monkeypatch)
    store.trades.append(trades[3])
    since, state = step(tracker, store, since, at(12), monkeypatch)
    assert state["quality"]["missing_ids"] == 4 and state["windows"]["1m"]["trades"] == 6
    store.trades += trades[4:7]
    _, state = step(tracker, store, since, at(14), monkeypatch)
    assert state["quality"]["status"] == "OK" and state["windows"]["1m"]["trades"] == 10


def test_a_gap_leaves_the_windows_with_time_but_the_day_stays_incomplete() -> None:
    tracker = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    tracker.ingest([A, C], available_at=at(2))
    for minute in range(1, 40):
        tracker.ingest([trade(102 + minute, 60 * minute, 1, True)], available_at=at(60 * minute))
        state = tracker.snapshot(at(60 * minute + 1))
        assert state["quality"]["windows"]["15m"] is (60 * minute + 1 - 900 > 2)
        assert (state["quality"]["missing_ids"] == 1) is (60 * minute + 1 - ls.KEEP_SECONDS <= 2)
    assert state["quality"]["windows"]["day"] is False and state["quality"]["note"] == "Tages-CVD unvollständig"
    profile = {"rows": [{"price": 49_000.0, "volume": 5}], "step": 1, "delta": -1}  # from the store, late trades included
    assert tracker.snapshot(at(60 * 39 + 2), day_profile=profile)["quality"]["windows"]["day"] is True


def test_a_gap_known_only_later_does_not_mark_an_earlier_state() -> None:
    tracker = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    tracker.ingest([A], available_at=at(0))
    tracker.ingest([C], available_at=at(20))
    assert tracker.snapshot(at(10))["quality"]["missing_ids"] == 0
    assert tracker.snapshot(at(20))["quality"]["missing_ids"] == 1


def test_an_old_last_trade_is_a_delay_not_a_live_state() -> None:
    tracker = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    assert tracker.snapshot(at(0))["quality"]["status"] == "VERZUG"
    tracker.ingest([A], available_at=at(0))
    assert tracker.snapshot(at(15))["quality"]["status"] == "OK"
    state = tracker.snapshot(at(61))
    assert state["stale"] is False and state["quality"]["status"] == "VERZUG" and "61 s" in state["quality"]["note"]


@pytest.mark.parametrize("seed", range(30))
def test_random_late_deliveries_end_as_if_everything_had_come_in_order(seed: int, monkeypatch) -> None:
    """Over 70 minutes, with trades of unknown side: once nothing is missing, windows and day equal the ordered stream."""
    rng = random.Random(seed)
    seconds, trades = 0.0, []
    for i in range(700):
        seconds += rng.choice((0.0, 0.5, 3.0, 12.0))
        trades.append(trade(1000 + i, seconds, rng.randint(1, 9) / 7, rng.choice((True, False, False, None)), 49_000 + rng.randint(-30, 30)))
    arrives = {t.trade_id: t.event_time.timestamp() + (rng.uniform(5, 400) if i and rng.random() < 0.04 else 0) for i, t in enumerate(trades)}
    arrives[trades[-1].trade_id] = trades[-1].event_time.timestamp()
    tracker, store, since, whole = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(), at(-60), 0
    for now in (at(10 * k) for k in range(1, int(seconds // 10) + 50)):
        store.trades = [t for t in trades if arrives[t.trade_id] <= now.timestamp()]
        since, state = step(tracker, store, since, now, monkeypatch)
        there = {t.trade_id for t in store.trades}
        if state["quality"]["missing_ids"]:
            continue
        # Nothing is said to be missing, so nothing below the newest stored trade is.
        assert there == set(range(1000, max(there) + 1)) if there else True
        ordered = ls.LiveOrderflowTracker(SYMBOL, 5.0)
        ordered.ingest(store.trades, available_at=now)
        want = ordered.snapshot(now)
        assert state["windows"] == want["windows"] and state["levels"] == want["levels"] and state["wave"] == want["wave"]
        assert state["day"] == want["day"] and tracker.unknown_trades == ordered.unknown_trades and tracker.ingested == ordered.ingested
        whole += 1
    assert whole > 20


def test_a_trade_whose_time_runs_against_its_id_is_found_and_the_loop_goes_on(monkeypatch) -> None:
    odd = [trade(100, 0, 1, True), trade(101, 5, 3, False), trade(102, 2, 1, True), trade(104, 4, 1, True), trade(105, 6, 1, True)]
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(odd[0], odd[2])
    since, _ = step(tracker, store, at(-60), at(3), monkeypatch)
    store.trades = list(odd)
    since, state = step(tracker, store, since, at(13), monkeypatch)
    assert state["windows"]["1m"]["trades"] == 5 and state["quality"]["missing_ids"] == 1  # 103 is still open
    store.trades.append(trade(103, 4.5, 2, False))
    since, state = step(tracker, store, since, at(23), monkeypatch)
    assert state["quality"]["missing_ids"] == 1  # not read again at once
    _, state = step(tracker, store, since, at(13 + ls.REBUILD_PAUSE_SECONDS), monkeypatch)
    assert state["quality"]["missing_ids"] == 0 and state["windows"]["5m"]["trades"] == 6


def test_a_failed_repair_does_not_stop_the_state(monkeypatch) -> None:
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(A, C)

    async def broken(_repository, _symbol, _ids):
        raise TimeoutError

    store.stored_ids = broken
    since, state = step(tracker, store, at(-60), at(3), monkeypatch)
    assert since == C.event_time and state["windows"]["1m"]["trades"] == 2 and state["quality"]["status"] == "LÜCKE"


def test_hours_of_an_outage_are_looked_up_in_samples_and_read_only_for_the_window(monkeypatch) -> None:
    """Eight hours filled later, one trade a second: at most PROBE_IDS lookups, and no read of more than the kept half hour."""
    hours = 8 * 3600
    all_trades = [trade(i, i, 1, i % 2 == 0) for i in range(hours + 60)]
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(*all_trades[:60], *all_trades[-60:])
    since, state = step(tracker, store, at(-60), at(hours + 60), monkeypatch)
    assert len(store.probed) == ls.PROBE_IDS and store.probed[0] == 60 and store.probed[-1] == hours - 1
    store.trades = all_trades[:hours - 5000] + all_trades[-60:]  # filled from the old end, not there yet
    since, state = step(tracker, store, since, at(hours + 70), monkeypatch)
    assert state["quality"]["windows"]["1m"] is True and state["quality"]["windows"]["15m"] is False and len(store.reads) == 2
    store.trades = all_trades
    _, state = step(tracker, store, since, at(hours + 80), monkeypatch)
    assert store.reads[-1] >= at(hours + 59 - ls.KEEP_SECONDS)
    assert state["quality"]["missing_ids"] == 0 and state["windows"]["15m"]["trades"] > 870
    assert state["quality"]["windows"] == {"1m": True, "5m": True, "15m": True, "day": False}  # the day still lacks hours


def test_the_day_profile_does_not_hide_a_missing_trade(monkeypatch) -> None:
    """The profile comes from the same store: it lacks the trade too, and re-reads late ones only after a while."""
    profile = {"rows": [{"price": 49_000.0, "volume": 5}], "step": 1, "delta": 2}
    tracker, store = ls.LiveOrderflowTracker(SYMBOL, 5.0), Store(A, C)
    since, _ = step(tracker, store, at(-60), at(3), monkeypatch)
    assert tracker.snapshot(at(3), day_profile=profile)["quality"]["windows"]["day"] is False
    store.trades.append(B)
    step(tracker, store, since, at(13), monkeypatch)
    assert tracker.snapshot(at(13), day_profile=profile)["quality"]["windows"]["day"] is False
    assert tracker.snapshot(at(14 + ls.PROFILE_TAIL_LAG), day_profile=profile)["quality"]["windows"]["day"] is True


def test_a_rebuild_that_would_lose_a_kept_trade_is_refused() -> None:
    tracker = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    tracker.ingest([A, C], available_at=at(2))
    with pytest.raises(ValueError):
        tracker.rebuild([A, B], at(3))
    assert tracker.snapshot(at(3))["windows"]["1m"]["trades"] == 2


def test_tile_and_chart_say_gap_and_age() -> None:
    tracker = ls.LiveOrderflowTracker(SYMBOL, 5.0)
    tracker.ingest([A, C], available_at=at(2))
    state = tracker.snapshot(at(3))
    shown = tile(state, at(4))
    assert shown.state == "warn" and "1 Trade fehlt noch" in shown.reason and "1 Trade fehlt noch" in section(state, at(4))
    tracker.rebuild([A, B, C], at(4))
    state = tracker.snapshot(at(4))
    assert tile(state, at(4)).state == "ok" and "nicht erreicht" not in tile(state, at(4)).detail
    old = tile(state, at(12))
    assert old.state == "ok" and "Berechnet vor 8 s, letzter Trade vor 10 s (Ziel 2 s nicht erreicht)" in old.detail
    assert tile(state, at(47)).state == "warn"  # 45 s old: not green, although it was computed within the last minute
