"""The live orderflow state from running sums must equal the state summed trade by trade (23.12.2026)."""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from src.models.market_data import Trade
from src.orderflow.live_state import BASELINE_MINUTES, WINDOWS, LiveOrderflowTracker


def test_windows_and_minutes_from_running_sums_equal_the_direct_sums() -> None:
    start = datetime(2026, 12, 17, 23, 40, tzinfo=timezone.utc)
    for seed in range(25):
        r = random.Random(seed)
        tracker = LiveOrderflowTracker("BTCUSDT", 5.0, keep_seconds=1000)
        at, trade_id, price = start, 0, 47_000.0
        for _ in range(8):
            batch = []
            for _ in range(r.randint(0, 300)):
                at += timedelta(milliseconds=r.choice([0, 3, 40, 900, 9_000, 61_000]))
                trade_id += 1
                price += r.choice([-5.0, -0.5, 0.0, 0.5, 5.0])
                side = None if r.random() < 0.05 else r.random() < 0.5
                batch.append(Trade("BTCUSDT", price, r.choice([0.00001, 0.00056, 0.1, r.randint(1, 200_000) / 1e5]), at, trade_id, side))
            tracker.ingest(batch, available_at=at - timedelta(seconds=r.choice([0, 0, 20])))
            now = at + timedelta(seconds=r.choice([0, 0, 0.4, 70]))
            at = now
            state = tracker.snapshot(now, [], None, None)
            moment = now.timestamp()
            for name, seconds in WINDOWS.items():  # the old way: every trade of the window, summed again
                assert state["windows"][name] == tracker._window(tracker._since(moment - seconds, moment)), (seed, name)
            view_trades = [tracker._trades[i] for i in tracker._visible(moment)]
            view = (view_trades, [t[0] for t in view_trades], list(tracker._sums)[:len(view_trades)])
            assert tracker._minute_ranges(view, moment, BASELINE_MINUTES + 3) == tracker._minutes(moment, BASELINE_MINUTES + 3), seed
