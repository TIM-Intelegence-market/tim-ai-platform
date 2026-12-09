"""Status and watchdog queries must not scan the COMPLETED outbox rows.

The outbox keeps one COMPLETED row per trade. Counting them made `tim_ingestion_control.py`
take 13-28 s on the Mac mini, so `timctl start` hit its bootstrap timeout and the watchdog
reported a false database TimeoutError.
"""
from __future__ import annotations

import asyncio
import inspect
import importlib.util
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.data_ingestion.control import (
    ACTIVE_OUTBOX_STATUSES,
    COUNTED_OUTBOX_STATUSES,
    DEFERRED_COUNT_CAP,
    LEAN_READABILITY_PROBES,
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


def test_watchdog_freshness_query_uses_the_primary_key_not_a_table_scan() -> None:
    """max(ingest_timestamp) has no index: on the server it scanned 10 GB every 30 s."""
    source = inspect.getsource(watchdog.IndependentWatchdog._database)
    assert "max(ingest_timestamp)" not in source
    assert "ORDER BY aggregate_trade_id DESC LIMIT 1" in source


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
    probes = [query for query, _ in connection.calls[:-1]]
    assert probes == list(LEAN_READABILITY_PROBES)
    assert all(query.endswith("LIMIT 1") for query in probes)
    assert all("count(" not in query for query in probes)
    query, args = connection.calls[-1]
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


class BrokenTableConnection(FakeConnection):
    def __init__(self, broken: str) -> None:
        super().__init__()
        self.broken = broken

    async def fetchrow(self, query: str, *args):
        if self.broken in query:
            raise RuntimeError(f"relation {self.broken} is not readable")
        return await super().fetchrow(query, *args)


@pytest.mark.parametrize("table", ["ingestion_metrics", "ingestion_gap_incidents"])
def test_lean_status_still_fails_when_a_metrics_or_gap_table_is_unreadable(table: str) -> None:
    """Codex review PR #433: the lean gate must keep the readability proof of the full report."""
    connection = BrokenTableConnection(table)
    with pytest.raises(RuntimeError, match=table):
        asyncio.run(IngestionControl(CountingStore(connection), "BTCUSDT").status(lean=True))


class SlowConnection(FakeConnection):
    async def fetchrow(self, query: str, *args):
        await asyncio.sleep(5)
        return await super().fetchrow(query, *args)


def test_lean_status_does_not_swallow_a_slow_query() -> None:
    async def bounded() -> None:
        await asyncio.wait_for(IngestionControl(CountingStore(SlowConnection()), "BTCUSDT").status(lean=True), 0.05)

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(bounded())


def _control_script():
    path = Path(__file__).resolve().parents[1] / "scripts/tim_ingestion_control.py"
    spec = importlib.util.spec_from_file_location("tim_ingestion_control_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.settings = SimpleNamespace(database_url="postgresql://test.invalid/none", symbol="BTCUSDT")
    return module


class ScriptDatabase(FakeDatabase):
    def __init__(self, connection: FakeConnection, *, lost: bool = False) -> None:
        super().__init__(connection)
        self.lost = lost
        self.closed = False

    async def connect(self) -> None:
        if self.lost:
            raise ConnectionError("database is gone")

    async def close(self) -> None:
        self.closed = True


def test_script_lean_status_exits_3_when_the_database_is_lost(monkeypatch) -> None:
    module = _control_script()
    database = ScriptDatabase(FakeConnection(), lost=True)
    monkeypatch.setattr(module, "Database", lambda *args, **kwargs: database)
    code, report = asyncio.run(module.run("status", "BTCUSDT", 30.0, True))
    assert code == 3 and report["status"] == "ERROR" and report["error_type"] == "ConnectionError"
    assert report["mode"] == "OBSERVE" and report["trading_actions"] == 0
    assert database.closed is True


def test_script_lean_status_exits_2_without_a_valid_cursor(monkeypatch) -> None:
    module = _control_script()
    database = ScriptDatabase(FakeConnection())
    monkeypatch.setattr(module, "Database", lambda *args, **kwargs: database)
    monkeypatch.setattr(module, "DurableIngestionStore", lambda db: CountingStore(db.connection))
    code, report = asyncio.run(module.run("status", "BTCUSDT", 30.0, True))
    assert code == 2 and report["cursor_valid"] is False and report["counts_skipped"] is True


def test_script_lean_status_exits_3_when_a_gate_table_is_unreadable(monkeypatch) -> None:
    module = _control_script()
    database = ScriptDatabase(BrokenTableConnection("ingestion_gap_incidents"))
    monkeypatch.setattr(module, "Database", lambda *args, **kwargs: database)
    monkeypatch.setattr(module, "DurableIngestionStore", lambda db: CountingStore(db.connection))
    code, report = asyncio.run(module.run("status", "BTCUSDT", 30.0, True))
    assert code == 3 and report["status"] == "ERROR"


def test_lean_probes_project_every_column_metrics_snapshot_reads() -> None:
    """Codex re-review PR #433: SELECT 1 would miss a dropped column or a column-level grant."""
    import re

    from src.data_ingestion.durable import DurableIngestionStore

    source = inspect.getsource(DurableIngestionStore.metrics_snapshot)
    metrics_probe, gap_probe = LEAN_READABILITY_PROBES
    assert "SELECT metric_name,numeric_value,updated_at FROM ingestion_metrics" in source
    for column in ("metric_name", "numeric_value", "updated_at"):
        assert column in metrics_probe
    gap_query = source[source.index("gaps = await") : source.index("cursor = await")]
    for column in set(re.findall(r"\b(status|missing_to_id|missing_from_id|symbol)\b", gap_query)):
        assert column in gap_probe
    assert {"status", "missing_to_id", "missing_from_id", "symbol"} <= set(re.findall(r"\w+", gap_probe))


@pytest.mark.parametrize("column", ["numeric_value", "missing_to_id"])
def test_lean_status_fails_when_a_needed_column_is_missing(column: str) -> None:
    connection = BrokenTableConnection(column)
    with pytest.raises(RuntimeError, match=column):
        asyncio.run(IngestionControl(CountingStore(connection), "BTCUSDT").status(lean=True))
