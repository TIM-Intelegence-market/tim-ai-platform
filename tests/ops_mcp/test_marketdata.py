import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.ops_mcp import marketdata as md
from src.ops_mcp.readers import SourceError

UTC = timezone.utc
DSN = "postgresql://tim_ops_ro@127.0.0.1:5433/tim_test"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setenv("TIM_DURABLE_TEST_DATABASE_URL", DSN)


class FakeTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, readonly="on"):
        self.readonly, self.sql, self.tx_args = readonly, [], None

    def transaction(self, **kw):
        self.tx_args = kw
        return FakeTx()

    async def fetchval(self, sql, *a):
        self.sql.append(sql)
        return self.readonly if sql == md.READ_ONLY_CHECK else datetime(2026, 12, 18, tzinfo=UTC)

    async def fetch(self, sql, *a):
        self.sql.append(sql)
        t = lambda m: datetime(2026, 12, 17, 0, m, tzinfo=UTC)
        if sql == md.SQL_CANDLES:
            return [dict(open_time=t(0), close_time=t(1), open=1, high=2, low=1, close=2, volume=3, trade_count=4, closed=True),
                    dict(open_time=t(3), close_time=t(4), open=1, high=2, low=1, close=2, volume=3, trade_count=4, closed=True)]
        if sql == md.SQL_PROFILE:
            return [dict(level=100.0, volume=1.0, buy_volume=1.0, sell_volume=None, trades=1),
                    dict(level=101.0, volume=5.0, buy_volume=2.0, sell_volume=3.0, trades=2)]
        return []


def reader(conn=None, **kw):
    conn = conn or FakeConn()

    async def connect(dsn, **k):
        assert k["server_settings"] == {"default_transaction_read_only": "on"}
        return type("C", (), {"transaction": conn.transaction, "fetchval": conn.fetchval, "fetch": conn.fetch,
                              "fetchrow": None, "close": staticmethod(lambda: asyncio.sleep(0))})()
    r = md.MarketDataReader(DSN, connect=connect, **kw)
    return r, conn


def test_all_sql_is_read_only():
    stmts = [v for k, v in vars(md).items() if k.startswith("SQL_") or k == "READ_ONLY_CHECK"]
    assert stmts and all(s.lstrip().upper().startswith(("SELECT", "SHOW")) for s in stmts)
    for s in stmts:
        assert not any(w in s.upper().split() for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE"))


def test_candles_reports_gaps_and_uses_readonly_tx():
    r, conn = reader()
    out = r.candles("BTCUSDT", "1m", "2026-12-17T00:00:00Z", "2026-12-18T00:00:00Z", 10)
    assert out["gaps_inside_result"] == [{"after": "2026-12-17T00:00:00Z", "before": "2026-12-17T00:03:00Z", "candles": 2}]
    assert out["first"] == "2026-12-17T00:00:00Z" and out["source"].startswith("postgres")
    assert conn.tx_args["readonly"] is True


def test_session_not_readonly_is_refused():
    r, _ = reader(FakeConn(readonly="off"))
    with pytest.raises(SourceError, match="not read-only"):
        r.candles("BTCUSDT", "1m", "2026-12-17T00:00:00Z", "2026-12-18T00:00:00Z", 10)


def test_holdout_and_window_limits():
    r, _ = reader()
    with pytest.raises(SourceError, match="holdout"):
        r.candles("BTCUSDT", "1h", "2025-03-01T00:00:00Z", "2025-03-02T00:00:00Z", 10)
    with pytest.raises(SourceError, match="too long"):
        r.trades("BTCUSDT", "2026-12-17T00:00:00Z", "2026-12-17T05:00:00Z", 10)
    with pytest.raises(SourceError):
        r.trades("BTC;DROP", "2026-12-17T00:00:00Z", "2026-12-17T00:10:00Z", 10)


def test_volume_profile_poc_and_value_area():
    r, _ = reader()
    out = r.volume_profile("BTCUSDT", "2026-12-17T00:00:00Z", "2026-12-17T01:00:00Z", 1.0)
    assert out["poc"] == 101.0 and out["total_volume"] == 6.0 and out["value_area_70"]["low"] == 101.0


def test_liquidations_from_files(tmp_path: Path):
    folder = tmp_path / "liquidations" / "raw" / "binance"
    folder.mkdir(parents=True)
    ns = int(datetime(2026, 12, 17, 12, tzinfo=UTC).timestamp() * 1e9)
    order = {"o": {"s": "BTCUSDT", "S": "BUY", "ap": "100", "z": "2", "p": "100", "q": "2"}}
    lines = [json.dumps({"kind": "alive", "receive_ns": ns}),
             json.dumps({"kind": "message", "receive_ns": ns, "payload": json.dumps(order)})]
    (folder / "2026-12-17.jsonl").write_text("\n".join(lines))
    r, _ = reader(lab_dir=tmp_path)
    out = r.liquidations("2026-12-17T00:00:00Z", "2026-12-18T00:00:00Z")
    assert out["totals"] == {"count": 1, "long_usd": 0.0, "short_usd": 200.0} and out["days_missing"] == []
    assert out["events"][0]["time"] == "2026-12-17T12:00:00Z"


def test_bybit_liquidations(tmp_path: Path):
    folder = tmp_path / "liquidations" / "raw" / "bybit"
    folder.mkdir(parents=True)
    ns = int(datetime(2026, 12, 17, 12, tzinfo=UTC).timestamp() * 1e9)
    payload = {"topic": "allLiquidation.BTCUSDT", "data": [{"T": 1, "s": "BTCUSDT", "S": "Sell", "v": "0.5", "p": "100"}]}
    pong = {"success": True, "op": "ping"}
    lines = [json.dumps({"kind": "message", "receive_ns": ns, "payload": json.dumps(x)}) for x in (payload, pong)]
    (folder / "2026-12-17.jsonl").write_text("\n".join(lines))
    r, _ = reader(lab_dir=tmp_path)
    out = r.liquidations("2026-12-17T00:00:00Z", "2026-12-18T00:00:00Z", "bybit")
    assert out["totals"] == {"count": 1, "long_usd": 0.0, "short_usd": 50.0}
