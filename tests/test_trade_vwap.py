"""VWAP from single trades (review of 26.12.2026, rank 4): exact with every trade, else a marked estimate."""
from __future__ import annotations

import asyncio
import math
import json
import random
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.dashboard import trade_vwap as tv
from src.dashboard.chart_live import vwap_drawings
from src.dashboard.htf_levels import build_htf_levels
from src.dashboard.pages.prep import _htf_section
from src.data_ingestion.durable import DurableIngestionStore
from src.database.repository import MarketRepository
from tests.test_durable_ingestion_database_v2 import DATABASE_URL, database  # noqa: F401
from src.models.market_data import Trade

MONDAY = datetime(2026, 12, 21, tzinfo=timezone.utc)
SYMBOL = "BTCUSDT"


class Repository:
    """The one query of the module over trades [id, time, price, quantity]."""

    def __init__(self, trades: list[tuple]) -> None:
        self.trades, self.reads, self.database = trades, [], self

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetchval(self, _sql, symbol):
        return min((t[1] for t in self.trades), default=None)

    async def fetch(self, _sql, symbol, start, end, bucket):
        self.reads.append((start, end))
        found: dict[int, list[tuple]] = {}
        for t in self.trades:
            if start <= t[1] < end:
                found.setdefault(int(t[1].timestamp()) // bucket * bucket, []).append(t)
        return [{"bucket": k, "volume": math.fsum(t[3] for t in v), "weighted": math.fsum(t[2] * t[3] for t in v),
                 "squares": math.fsum(t[2] ** 2 * t[3] for t in v), "trades": len(v), "first": min(t[0] for t in v), "last": max(t[0] for t in v),
                 "newest": max(t[1] for t in v).timestamp()}
                for k, v in sorted(found.items())]


def run(repository: Repository, now: datetime, passes: int = 1, store=None, path=None) -> dict:
    for _ in range(passes):
        store = asyncio.run(tv.refresh(repository, store, SYMBOL, now, path))
    return store


def week(trades: list[tuple[float, float]]) -> list[tuple]:
    """One trade on Sunday, then these (price, quantity) on Monday at 00:00, 00:25, 00:50."""
    return [(1, MONDAY - timedelta(hours=1), 100.0, 5.0)] + [(2 + i, MONDAY + timedelta(minutes=25 * i), p, q) for i, (p, q) in enumerate(trades)]


@pytest.mark.parametrize("trades,value", [([(100, 98), (110, 1), (100, 1)], 100.10), ([(100, 1), (110, 98), (100, 1)], 109.80)])
def test_the_same_candle_gives_two_vwaps_from_trades_and_a_marked_estimate_without(trades: list, value: float) -> None:
    now = MONDAY + timedelta(hours=1)
    candle = {"timeframe": "1h", "open_time": MONDAY, "close_time": now, "open": 100.0, "high": 110.0, "low": 100.0, "close": 100.0, "volume": 100.0}
    store = run(Repository(week(trades)), now, passes=3)
    exact = build_htf_levels({"1h": [candle]}, now, 101.0, {"vwap": store})
    item = exact["vwaps"][0]
    assert item["value"] == pytest.approx(value) and (item["method"], item["trades"], item["anchor"]) == ("trades", 3, MONDAY.isoformat())
    assert item["sigma"] == pytest.approx(math.sqrt(sum(q * (p - value) ** 2 for p, q in trades) / 100))
    assert "1W VWAP" in {level["label"] for level in exact["levels"]}
    drawn = vwap_drawings(exact["vwaps"][:1], [candle], "1h", now, {"vwap": store})
    assert drawn[0]["price"] == pytest.approx(value) and drawn[0]["label"] == "1W VWAP" and "aus allen Einzeltrades" in drawn[0]["note"]
    assert "alle 3 Einzeltrades" in _htf_section(exact)

    guess = build_htf_levels({"1h": [candle]}, now, 101.0)
    item = guess["vwaps"][0]
    assert item["value"] == pytest.approx(103.33333333) and item["method"] == "candles"
    assert "1W VWAP ≈" in {level["label"] for level in guess["levels"]}
    assert "Näherung aus 1h-Kerzen" in vwap_drawings([item], [], "1h", now)[0]["note"] and "Näherung aus 1 1h-Kerzen" in _htf_section(guess)


def test_a_missing_trade_or_an_unproven_start_blocks_the_exact_value() -> None:
    now, whole = MONDAY + timedelta(hours=1), week([(100, 98), (110, 1), (100, 1)])
    assert tv.since(run(Repository(whole), now), MONDAY, now)[0]["trades"] == 3
    for lost in (1, 2):  # the first of the week (only the number before the anchor gives it away), one in the middle
        value, reason = tv.since(run(Repository(whole[:lost] + whole[lost + 1:]), now), MONDAY, now)
        assert value is None and "lückenhaft" in reason
    assert tv.since(run(Repository(whole[1:]), now, 3), MONDAY, now) == (None, "Trades reichen nicht bis vor den Anker")
    assert tv.since(run(Repository(whole), now), MONDAY, now + timedelta(minutes=16)) == (None, "Trades nicht aktuell eingelesen")
    assert tv.since(None, MONDAY, now)[0] is None
    # The recording stands still: read just now, but the newest trade is hours old.
    late = now + timedelta(hours=3)
    assert tv.since(run(Repository(whole), late), MONDAY, late) == (None, "keine frischen Trades")


def test_a_late_trade_reaches_the_value_and_whole_days_are_read_once(tmp_path) -> None:
    rng = random.Random(3)
    trades = [(i, MONDAY - timedelta(days=2) + timedelta(minutes=7 * i), 100 + rng.random() * 9, rng.random()) for i in range(1, 1200)]
    now, path = MONDAY + timedelta(days=2, hours=5), tmp_path / "sums" / "vwap.json"
    gone = next(t for t in trades if t[1] > MONDAY + timedelta(hours=9))
    repository = Repository([t for t in trades if t is not gone])
    store = run(repository, now, passes=6, path=path)
    assert sorted(store["days"]) == ["2026-12-20", "2026-12-21", "2026-12-22"]  # and Sunday, which proves the start of the week
    assert tv.since(store, MONDAY, now)[0] is None
    repository.trades = trades
    for minutes in range(0, 121, 10):
        store = run(repository, now + timedelta(minutes=minutes), store=store, path=path)
    later = now + timedelta(minutes=120)
    seen = [t for t in trades if MONDAY <= t[1] < later]
    value = tv.since(store, MONDAY, later)[0]
    assert value["value"] == pytest.approx(sum(t[2] * t[3] for t in seen) / sum(t[3] for t in seen)) and value["trades"] == len(seen)
    # After a restart the finished days come from the file: only the running day is read.
    repository.reads = []
    again = run(repository, later, path=path)
    assert tv.since(again, MONDAY, later)[0] == value and [start for start, _ in repository.reads] == [MONDAY + timedelta(days=2)]
    # Changed sums with sound trade numbers, or a file without a checksum: not trusted, read again from the database.
    saved = json.loads(path.read_text())
    changed = json.loads(path.read_text())
    changed["days"]["2026-12-22"]["rows"][0][2] *= 2
    for stored in (changed, {k: v for k, v in saved.items() if k != "sha256"}):
        path.write_text(json.dumps(stored))
        assert run(repository, later, path=path)["days"].keys() == {"2026-12-22"}
    path.write_text("{broken")
    assert run(repository, later, path=path)["days"].keys() == {"2026-12-22"}


def test_the_line_is_the_running_value_and_never_ahead_of_its_trades() -> None:
    rng = random.Random(5)
    trades = [(i, MONDAY - timedelta(days=83) + timedelta(minutes=15 * i), 100 + rng.random() * 9, rng.random()) for i in range(1, 8200)]
    now = MONDAY + timedelta(days=2, hours=5)
    store = run(Repository(trades), now, passes=90)
    for moment, value, _sigma in tv.curve(store, MONDAY, now, 180):  # 5-minute sums on 3-minute candles: may lag, never lead
        known = [[t for t in trades if MONDAY <= t[1] and t[1].timestamp() < end] for end in range(moment + 60, moment + 181, 60)]
        assert any(value == pytest.approx(sum(t[2] * t[3] for t in k) / sum(t[3] for t in k)) for k in known if k)
    for anchor, step in ((MONDAY, 3600), (MONDAY, 60), (MONDAY, 300), (datetime(2026, 10, 1, tzinfo=timezone.utc), 14_400)):
        line = tv.curve(store, anchor, now, step)
        assert len(line) > 20
        for moment, value, _sigma in line[:: max(1, len(line) // 20)]:
            seen = [t for t in trades if anchor <= t[1] and t[1].timestamp() < min(moment + step, now.timestamp())]
            assert value == pytest.approx(sum(t[2] * t[3] for t in seen) / sum(t[3] for t in seen))


def test_only_days_that_serve_an_anchor_are_read() -> None:
    begin = datetime(2026, 7, 22, tzinfo=timezone.utc)
    day = MONDAY.date()
    assert tv._oldest(day, begin.date()).isoformat() == "2026-09-30"  # the year cannot be proven, the quarter can
    assert tv._oldest(day, datetime(2025, 7, 1).date()).isoformat() == "2025-12-31"
    assert tv._oldest(day, datetime(2026, 12, 10).date()).isoformat() == "2026-12-20" and tv._oldest(day, day) == day


def test_a_new_day_and_a_new_year_start_over() -> None:
    trades = [(i, datetime(2026, 12, 30, tzinfo=timezone.utc) + timedelta(minutes=9 * i), 100 + i % 7, 1.0) for i in range(1, 500)]
    repository = Repository(trades)
    store = run(repository, datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc), passes=3)
    now = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)
    store = run(repository, now, passes=3, store=store)
    assert list(store["days"]) == ["2026-12-31"] and tv.since(store, now.replace(minute=0), now)[0]["trades"] == 4  # 00:00, 00:09, 00:18, 00:27


def test_the_running_week_survives_the_turn_of_the_year() -> None:
    monday = datetime(2026, 12, 28, tzinfo=timezone.utc)
    trades = [(i, monday - timedelta(days=1) + timedelta(minutes=9 * i), 100 + i % 7, 1.0) for i in range(1, 1100)]
    repository = Repository(trades)
    store = run(repository, datetime(2026, 12, 31, 23, 58, tzinfo=timezone.utc), passes=6)
    now = datetime(2027, 1, 1, 0, 2, tzinfo=timezone.utc)
    repository.reads = []
    store = run(repository, now, store=store)
    assert tv.since(store, monday, now)[0]["trades"] == sum(monday <= t[1] < now for t in trades)
    # At midnight only the end of the old day is read, not the whole of it.
    assert min(start for start, _ in repository.reads) >= datetime(2026, 12, 31, 23, 45, tzinfo=timezone.utc)


def test_a_gap_over_midnight_heals_within_the_hour() -> None:
    trades = [(i, MONDAY - timedelta(hours=5) + timedelta(minutes=2 * i), 100 + i % 7, 1.0) for i in range(1, 1500)]
    midnight = MONDAY + timedelta(days=1)
    repository = Repository([t for t in trades if not midnight - timedelta(minutes=10) <= t[1] < midnight + timedelta(minutes=10)])
    now = midnight + timedelta(minutes=30)
    store = run(repository, now, passes=4)
    assert tv.since(store, MONDAY, now)[1] == "Trades seit dem Anker lückenhaft"
    repository.trades = trades
    for minutes in range(32, 100, 2):
        now = midnight + timedelta(minutes=minutes)
        store = run(repository, now, store=store)
    assert tv.since(store, MONDAY, now)[0]["trades"] == sum(MONDAY <= t[1] < now for t in trades)


def test_a_day_that_cannot_be_read_costs_neither_the_running_day_nor_every_pass() -> None:
    trades = [(i, MONDAY - timedelta(days=3) + timedelta(minutes=9 * i), 100 + i % 7, 1.0) for i in range(1, 1100)]
    now, bad = MONDAY + timedelta(days=3, hours=8), MONDAY + timedelta(days=1)

    class Slow(Repository):
        async def fetch(self, sql, symbol, start, end, bucket):
            rows = await super().fetch(sql, symbol, start, end, bucket)
            if start == bad:
                raise TimeoutError
            return rows

    repository = Slow(trades)
    store = run(repository, now, passes=10)
    assert store["running"]["read_to"] == now.timestamp() and sorted(store["days"]) == ["2026-12-20", "2026-12-21", "2026-12-23"]
    assert tv.since(store, MONDAY, now)[1] == "Trades seit dem Anker noch nicht alle eingelesen"
    assert sum(start == bad for start, _ in repository.reads) == 1


@pytest.mark.skipif(not DATABASE_URL, reason="isolated durable-ingestion PostgreSQL URL not provided")
@pytest.mark.xdist_group("postgres-test-db")
@pytest.mark.asyncio
async def test_the_query_sums_the_stored_trades(database) -> None:  # noqa: F811
    store, start = DurableIngestionStore(database), datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=2)
    for number, (price, quantity) in enumerate([(100.0, 98.0), (110.0, 1.0), (100.0, 1.0)]):
        await store.ingest_trade(Trade("VWAP", price, quantity, start + timedelta(seconds=number), 10 + number, buyer_is_maker=False))
    rows = await tv._read(MarketRepository(database), "VWAP", start, start + timedelta(minutes=1))
    assert [row[1:7] for row in rows] == [[100.0, pytest.approx(10010.0), pytest.approx(1002100.0), 3, 10, 12]]
    assert rows[0][0] % 300 == 0


def test_the_footprint_store_carries_the_sums_and_survives_a_failed_read(monkeypatch, tmp_path) -> None:
    import threading

    from src.dashboard import footprint_data

    async def nothing(*_args):
        return []

    repository = Repository(week([(100, 1), (101, 1), (102, 1)]))
    repository.agg_trade_levels = repository.agg_trade_bubbles = nothing
    state, now = SimpleNamespace(lock=threading.Lock(), footprint={}), MONDAY + timedelta(hours=1)
    asyncio.run(footprint_data.refresh(repository, state, SYMBOL, now, vwap_path=tmp_path / "v.json"))
    assert tv.since(state.footprint["vwap"], MONDAY, now)[0]["value"] == pytest.approx(101)
    repository.database = None
    asyncio.run(footprint_data.refresh(repository, state, SYMBOL, now, vwap_path=tmp_path / "v.json"))
    assert tv.since(state.footprint["vwap"], MONDAY, now)[0]["value"] == pytest.approx(101)
