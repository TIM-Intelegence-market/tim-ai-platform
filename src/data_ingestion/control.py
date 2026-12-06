from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from src.data_ingestion.durable import ACTIVE_OUTBOX_STATUSES, DurableIngestionStore, cursor_hash

# COMPLETED rows are never counted: the outbox keeps one per trade (tens of millions), and a
# full count took 13-28 s on the Mac, longer than the safe-start bootstrap timeout. Every
# status listed here is covered by a partial index.
COUNTED_OUTBOX_STATUSES = (*ACTIVE_OUTBOX_STATUSES, "DEFERRED")
# DEFERRED is historical recovery work (reported, never counted as done). On the Mac it held
# 4.3 million rows on 05.12.2026; counting them exactly scanned the whole partial index and took
# more than 40 s under load, so every safe restart timed out and the dashboard agent rolled back.
# Above this cap the status reports the cap and sets deferred_count_capped.
DEFERRED_COUNT_CAP = 10_000
# Columns metrics_snapshot reads (durable.py). Projecting them with LIMIT 1 proves table, columns
# and column privileges without counting anything.
LEAN_READABILITY_PROBES = (
    "SELECT metric_name,numeric_value,updated_at FROM ingestion_metrics LIMIT 1",
    "SELECT symbol,status,missing_from_id,missing_to_id FROM ingestion_gap_incidents LIMIT 1",
)
# The restart gate (scripts/timctl) calls status up to four times per restart and needs only the
# cursor and the in-flight count. On 06.12.2026 the Mac was overloaded and the restart still ran
# into the 40 s limit although DEFERRED was capped: the queue-depth and per-status counts walk the
# index over every non-COMPLETED row (millions of DEFERRED entries). The lean report skips them;
# PROCESSING is covered by the small claim index.


class IngestionControl:
    """Bounded runtime-control evidence for safe stop/start orchestration."""

    def __init__(self, store: DurableIngestionStore, symbol: str) -> None:
        self.store = store
        self.symbol = symbol

    async def status(self, *, lean: bool = False) -> dict[str, Any]:
        """Report cursor and outbox state. ``lean`` skips every count except PROCESSING."""
        cursor = await self.store.get_cursor(self.symbol)
        metrics = None if lean else await self.store.metrics_snapshot(self.symbol)
        async with self.store.database.acquire() as connection:
            statuses: list[Any] = []
            deferred = 0
            if lean:
                # The full report reads these tables through metrics_snapshot. Keep that
                # readability proof without counting: a broken table must still fail the gate.
                for probe in LEAN_READABILITY_PROBES:
                    await connection.fetchrow(probe)
            else:
                statuses = await connection.fetch(
                    """SELECT status,count(*) AS count FROM ingestion_outbox
                       WHERE status=ANY($1::text[]) GROUP BY status ORDER BY status""",
                    list(ACTIVE_OUTBOX_STATUSES),
                )
                deferred = await connection.fetchval(
                    """SELECT count(*) FROM (SELECT 1 FROM ingestion_outbox
                       WHERE status='DEFERRED' LIMIT $1) AS capped""",
                    DEFERRED_COUNT_CAP,
                )
            processing = await connection.fetchrow(
                """SELECT count(*) AS count,min(lease_expires_at) AS first_lease_expiry
                   FROM ingestion_outbox WHERE status='PROCESSING'"""
            )
        outbox_by_status = {str(row["status"]): int(row["count"]) for row in statuses}
        deferred = int(deferred or 0)
        deferred_capped = deferred >= DEFERRED_COUNT_CAP
        if deferred:
            outbox_by_status["DEFERRED"] = deferred
        outbox_by_status = dict(sorted(outbox_by_status.items()))
        cursor_valid = False
        cursor_payload: dict[str, Any] | None = None
        if cursor is not None:
            expected = cursor_hash(
                symbol=cursor.symbol,
                last_aggregate_trade_id=cursor.last_aggregate_trade_id,
                last_event_time=cursor.last_event_time,
                last_trade_time=cursor.last_trade_time,
                last_persisted_at=cursor.last_persisted_at,
                recovery_state=cursor.recovery_state,
            )
            cursor_valid = expected == cursor.cursor_hash and cursor.cursor_version == 1
            cursor_payload = {
                "source": cursor.source,
                "market": cursor.market,
                "symbol": cursor.symbol,
                "data_type": cursor.data_type,
                "last_aggregate_trade_id": cursor.last_aggregate_trade_id,
                "last_event_time": cursor.last_event_time.isoformat() if cursor.last_event_time else None,
                "last_trade_time": cursor.last_trade_time.isoformat() if cursor.last_trade_time else None,
                "last_persisted_at": cursor.last_persisted_at.isoformat() if cursor.last_persisted_at else None,
                "cursor_version": cursor.cursor_version,
                "cursor_hash": cursor.cursor_hash,
                "recovery_state": cursor.recovery_state,
                "updated_at": cursor.updated_at.isoformat(),
            }
        return {
            "mode": "OBSERVE",
            "trading_actions": 0,
            "symbol": self.symbol,
            "cursor_valid": cursor_valid,
            "cursor": cursor_payload,
            "outbox_by_status": None if lean else outbox_by_status,
            "deferred_count_capped": None if lean else deferred_capped,
            "counts_skipped": lean,
            "processing": int(processing["count"] or 0),
            "first_lease_expiry": (
                processing["first_lease_expiry"].isoformat() if processing["first_lease_expiry"] else None
            ),
            "metrics": metrics,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def checkpoint(self, timeout_seconds: float = 30.0, *, lean: bool = False) -> dict[str, Any]:
        """Wait for in-flight work only; durable pending/retry work may remain."""
        timeout_seconds = max(0.0, min(timeout_seconds, 300.0))
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while True:
            await self.store.release_expired_leases()
            report = await self.status(lean=lean)
            if report["processing"] == 0:
                report["checkpoint_safe"] = bool(report["cursor_valid"])
                report["checkpoint_reason"] = (
                    "durable cursor valid; pending/retry work remains recoverable"
                    if report["checkpoint_safe"]
                    else "no valid durable cursor"
                )
                return report
            if asyncio.get_running_loop().time() >= deadline:
                report["checkpoint_safe"] = False
                report["checkpoint_reason"] = "processing leases did not drain before bounded timeout"
                return report
            await asyncio.sleep(min(0.25, max(0.0, deadline - asyncio.get_running_loop().time())))
