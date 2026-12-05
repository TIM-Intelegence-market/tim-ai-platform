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
