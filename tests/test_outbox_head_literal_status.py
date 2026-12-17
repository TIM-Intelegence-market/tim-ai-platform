"""Ordered outbox head queries name the active statuses literally (17.12.2026).

With ``status=ANY($n)`` PostgreSQL's generic plan cannot match the partial index on the active statuses and walked the
``status <> 'COMPLETED'`` index past every DEFERRED row on each claim (478,293 rows, 38,633 pages read per call on the
live database); the live 1-minute candles fell minutes behind. The literal list lets the planner use the partial index.
"""
import inspect
import re

from src.data_ingestion import durable


def test_literal_matches_the_active_statuses():
    assert durable.ACTIVE_OUTBOX_SQL == "status IN ('PENDING','PROCESSING','RETRY','QUARANTINED')"
    assert "DEFERRED" not in durable.ACTIVE_OUTBOX_SQL and "COMPLETED" not in durable.ACTIVE_OUTBOX_SQL


def test_no_ordered_head_query_binds_the_statuses():
    source = inspect.getsource(durable.DurableIngestionStore)
    for query in re.findall(r'"""(.*?)"""', source, flags=re.S):
        if "ORDER BY aggregate_trade_id" in query and "LIMIT" in query and "ingestion_outbox" in query:
            assert "status=ANY(" not in query, query
