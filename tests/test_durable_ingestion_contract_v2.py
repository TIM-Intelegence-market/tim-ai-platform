from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.data_ingestion.durable import (
    DurableOutboxWorker,
    OutboxItem,
    cursor_hash,
    outbox_identity,
)
from src.models.market_data import Trade


NOW = datetime(2026, 8, 1, 12, tzinfo=timezone.utc)


def test_cursor_and_worker_identities_are_deterministic_and_domain_separated() -> None:
    first = cursor_hash(
        symbol="BTCUSDT",
        last_aggregate_trade_id=42,
        last_event_time=NOW,
        last_trade_time=NOW,
        last_persisted_at=NOW,
        recovery_state="NORMAL",
    )
    assert first == cursor_hash(
        symbol="BTCUSDT",
        last_aggregate_trade_id=42,
        last_event_time=NOW,
        last_trade_time=NOW,
        last_persisted_at=NOW,
        recovery_state="NORMAL",
    )
    assert first != cursor_hash(
        symbol="BTCUSDT",
        last_aggregate_trade_id=42,
        last_event_time=NOW,
        last_trade_time=NOW,
        last_persisted_at=NOW,
        recovery_state="GAP_DETECTED",
    )
    candle_id, event_key = outbox_identity("BTCUSDT", 42, "CANDLE_V1")
    research_id, same_event_key = outbox_identity("BTCUSDT", 42, "RESEARCH_V1")
    assert event_key == same_event_key
    assert candle_id != research_id
    assert all(len(value) == 64 for value in (first, candle_id, event_key))


def test_schema_contract_is_transactional_bounded_retryable_and_quarantinable() -> None:
    root = Path(__file__).resolve().parents[1]
    migration = (root / "src/database/migrations/004_durable_ingestion.sql").read_text()
    assert migration.startswith("BEGIN;") and migration.rstrip().endswith("COMMIT;")
    for table in ("ingestion_cursors", "ingestion_outbox", "ingestion_gap_incidents", "ingestion_metrics"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in migration
    assert "UNIQUE (worker_name, idempotency_key)" in migration
    assert "'QUARANTINED'" in migration
    assert "max_attempts" in migration
    assert "lease_expires_at" in migration
    assert "cursor_hash" in migration


class WorkerStore:
    def __init__(self, *, max_attempts: int = 2) -> None:
        self.item = OutboxItem(
            outbox_id="a" * 64,
            worker_name="CANDLE_V1",
            idempotency_key="b" * 64,
            symbol="BTCUSDT",
            aggregate_trade_id=7,
            status="PROCESSING",
            attempts=1,
            max_attempts=max_attempts,
            input_hash="c" * 64,
            worker_version="1.0.0",
            created_at=NOW,
            started_at=NOW,
        )
        self.claimed = False
        self.acknowledged: list[str] = []
        self.failures = 0
        self.metrics = []

    async def claim(self, *_args, **_kwargs):
        if self.claimed:
            return []
        self.claimed = True
        return [self.item]

    async def load_trade(self, *_args):
        return Trade("BTCUSDT", 100.0, 1.0, NOW, 7, False)

    async def acknowledge(self, _outbox_id, output_hash):
        self.acknowledged.append(output_hash)
        return True

    async def fail(self, _outbox_id, _error):
        self.failures += 1
        return "QUARANTINED" if self.item.attempts >= self.item.max_attempts else "RETRY"

    async def record_metric(self, *args, **kwargs):
        self.metrics.append((args, kwargs))


@pytest.mark.asyncio
async def test_worker_acknowledges_with_output_hash_and_exposes_idempotency_key() -> None:
    store = WorkerStore()
    seen = []

    async def handler(item, trade):
        seen.append((item.idempotency_key, trade.trade_id))
        return {"candle": "persisted", "idempotency_key": item.idempotency_key}

    result = await DurableOutboxWorker(store, "CANDLE_V1", handler).run_once()
    assert result == {"claimed": 1, "completed": 1, "retried": 0, "quarantined": 0}
    assert seen == [("b" * 64, 7)]
    assert len(store.acknowledged) == 1
    assert store.acknowledged[0] == hashlib.sha256(
        ('{"result":{"candle":"persisted","idempotency_key":"' + "b" * 64 + '"},"worker":"CANDLE_V1"}').encode()
    ).hexdigest()


@pytest.mark.asyncio
async def test_worker_crash_is_retryable_then_quarantined_at_attempt_limit() -> None:
    async def crash(_item, _trade):
        raise RuntimeError("TEST_ONLY worker crash")

    retry_store = WorkerStore(max_attempts=2)
    retry = await DurableOutboxWorker(retry_store, "CANDLE_V1", crash).run_once()
    assert retry["retried"] == 1 and retry_store.failures == 1

    quarantine_store = WorkerStore(max_attempts=1)
    quarantine = await DurableOutboxWorker(quarantine_store, "CANDLE_V1", crash).run_once()
    assert quarantine["quarantined"] == 1 and quarantine_store.failures == 1


class MetricTimeoutStore(WorkerStore):
    async def record_metric(self, *_args, **_kwargs):
        raise TimeoutError()


class StrictMetricTimeoutStore(MetricTimeoutStore):
    async def claim_strict_prefix(self, *_args, **_kwargs):
        return await self.claim()

    async def load_trades(self, symbol, ids):
        return {trade_id: await self.load_trade(symbol, trade_id) for trade_id in ids}

    async def acknowledge(self, outbox_id, output_hash, *, charge_attempt=False):
        return await super().acknowledge(outbox_id, output_hash)


@pytest.mark.asyncio
@pytest.mark.parametrize(("store_type", "strict_order"), [(MetricTimeoutStore, False), (StrictMetricTimeoutStore, True)])
async def test_unrecorded_latency_metric_never_turns_finished_work_into_a_failure(store_type, strict_order, caplog) -> None:
    store = store_type()

    async def handler(_item, _trade):
        return {"candle": "persisted"}

    with caplog.at_level("WARNING"):
        result = await DurableOutboxWorker(store, "CANDLE_V1", handler, strict_order=strict_order).run_once()
    assert (result["claimed"], result["completed"], result["retried"], result["quarantined"]) == (1, 1, 0, 0)
    assert len(store.acknowledged) == 1
    assert store.failures == 0
    assert "worker_latency not recorded (TimeoutError)" in caplog.text


def test_only_transient_database_errors_count_as_transient_quarantine() -> None:
    from src.data_ingestion.durable import is_transient_quarantine
    assert is_transient_quarantine("TimeoutError: ")
    assert is_transient_quarantine("recovery_error=ConnectionDoesNotExistError: closed; previous_error=TimeoutError: ")
    assert not is_transient_quarantine("recovery_error=ValueError: x; previous_error=TimeoutError: ")
    assert not is_transient_quarantine("DurableIngestionError: out-of-order")
    assert not is_transient_quarantine(None) and not is_transient_quarantine("")
    assert not is_transient_quarantine("InterfaceError: another operation is in progress")
    from src.data_ingestion.durable import recovery_replays
    assert recovery_replays("TimeoutError: ") == 0
    assert recovery_replays("recovery_error=TimeoutError: ; previous_error=recovery_error=TimeoutError: ; previous_error=x") == 2


def test_active_statuses_match_the_indexed_capacity_count() -> None:
    """_active_depth hard-codes the claim-index statuses plus QUARANTINED; keep both in step."""
    from src.data_ingestion.durable import ACTIVE_OUTBOX_STATUSES
    assert set(ACTIVE_OUTBOX_STATUSES) == {"PENDING", "RETRY", "PROCESSING", "QUARANTINED"}
