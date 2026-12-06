"""Status and watchdog queries must not scan the COMPLETED outbox rows.

The outbox keeps one COMPLETED row per trade. Counting them made `tim_ingestion_control.py`
take 13-28 s on the Mac mini, so `timctl start` hit its bootstrap timeout and the watchdog
reported a false database TimeoutError.
"""
from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager

from src.data_ingestion.control import (
    ACTIVE_OUTBOX_STATUSES,
    COUNTED_OUTBOX_STATUSES,
    DEFERRED_COUNT_CAP,
    IngestionControl,
)
from src.operational import watchdog


class FakeConnection:
    def __init__(self, deferred: int = 0) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.deferred = deferred

    async def fetch(self, query: str, *args):
        self.calls.append((query, args))
        return [{"status": "PENDING", "count": 2}]

    async def fetchval(self, query: str, *args):
        self.calls.append((query, args))
        return min(self.deferred, args[0]) if args else 0

    async def fetchrow(self, query: str, *args):
        self.calls.append((query, args))
        return {"count": 0, "first_lease_expiry": None}


class FakeDatabase:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    @asynccontextmanager
    async def acquire(self):
        yield self.connection


class FakeStore:
    def __init__(self, connection: FakeConnection) -> None:
        self.database = FakeDatabase(connection)

    async def get_cursor(self, symbol: str):
        return None

    async def metrics_snapshot(self, symbol: str):
        return {}


def test_control_status_counts_only_indexed_non_completed_statuses() -> None:
    connection = FakeConnection()
    report = asyncio.run(IngestionControl(FakeStore(connection), "BTCUSDT").status())
    grouped = [(query, args) for query, args in connection.calls if "GROUP BY status" in query]
    assert len(grouped) == 1
    query, args = grouped[0]
    assert "WHERE status=ANY($1::text[])" in query
    assert args == (list(ACTIVE_OUTBOX_STATUSES),)
    assert "COMPLETED" not in COUNTED_OUTBOX_STATUSES
    assert "DEFERRED" not in ACTIVE_OUTBOX_STATUSES
    assert report["outbox_by_status"] == {"PENDING": 2}
    assert report["deferred_count_capped"] is False


def test_control_status_caps_the_deferred_count() -> None:
    """Millions of DEFERRED rows made the exact count take >40 s under load (05.12.2026)."""
    connection = FakeConnection(deferred=4_300_000)
    report = asyncio.run(IngestionControl(FakeStore(connection), "BTCUSDT").status())
    capped = [(query, args) for query, args in connection.calls if "status='DEFERRED'" in query]
    assert len(capped) == 1
    query, args = capped[0]
    assert "LIMIT $1" in query
    assert args == (DEFERRED_COUNT_CAP,)
    assert report["outbox_by_status"] == {"DEFERRED": DEFERRED_COUNT_CAP, "PENDING": 2}
    assert report["deferred_count_capped"] is True


def test_control_status_reports_small_deferred_count_exactly() -> None:
    connection = FakeConnection(deferred=59)
    report = asyncio.run(IngestionControl(FakeStore(connection), "BTCUSDT").status())
    assert report["outbox_by_status"] == {"DEFERRED": 59, "PENDING": 2}
    assert report["deferred_count_capped"] is False


def test_watchdog_queue_query_filters_in_where_clause() -> None:
    source = inspect.getsource(watchdog.IndependentWatchdog._database)
    assert "FILTER (WHERE status" not in source
    assert "FROM ingestion_outbox WHERE status IN ('PENDING','PROCESSING','RETRY','QUARANTINED')" in source


class CountingStore(FakeStore):
    def __init__(self, connection: FakeConnection) -> None:
        super().__init__(connection)
        self.metrics_calls = 0

    async def metrics_snapshot(self, symbol: str):
        self.metrics_calls += 1
        return {}

    async def release_expired_leases(self):
        return 0


def test_lean_status_runs_only_the_processing_count() -> None:
    """Restart gate on an overloaded Mac (06.12.2026): no count may walk the DEFERRED-heavy index."""
    connection = FakeConnection(deferred=4_300_000)
    store = CountingStore(connection)
    report = asyncio.run(IngestionControl(store, "BTCUSDT").status(lean=True))
    assert store.metrics_calls == 0
    assert len(connection.calls) == 1
    query, args = connection.calls[0]
    assert "WHERE status='PROCESSING'" in query and args == ()
    assert report["counts_skipped"] is True
    assert report["outbox_by_status"] is None and report["metrics"] is None
    assert report["processing"] == 0 and report["deferred_count_capped"] is None
    assert report["mode"] == "OBSERVE" and report["trading_actions"] == 0


def test_full_status_still_reports_counts_and_marks_them_present() -> None:
    connection = FakeConnection()
    store = CountingStore(connection)
    report = asyncio.run(IngestionControl(store, "BTCUSDT").status())
    assert store.metrics_calls == 1
    assert report["counts_skipped"] is False
    assert report["outbox_by_status"] == {"PENDING": 2}


def test_lean_checkpoint_stays_lean() -> None:
    connection = FakeConnection()
    store = CountingStore(connection)
    report = asyncio.run(IngestionControl(store, "BTCUSDT").checkpoint(0.0, lean=True))
    assert store.metrics_calls == 0
    assert all("GROUP BY" not in query and "DEFERRED" not in query for query, _ in connection.calls)
    assert report["counts_skipped"] is True and report["checkpoint_safe"] is False


class BusyConnection(FakeConnection):
    async def fetchrow(self, query: str, *args):
        self.calls.append((query, args))
        return {"count": 3, "first_lease_expiry": None}


def test_lean_checkpoint_reports_unsafe_when_leases_do_not_drain() -> None:
    connection = BusyConnection()
    report = asyncio.run(IngestionControl(CountingStore(connection), "BTCUSDT").checkpoint(0.0, lean=True))
    assert report["processing"] == 3
    assert report["checkpoint_safe"] is False
    assert "did not drain" in report["checkpoint_reason"]
