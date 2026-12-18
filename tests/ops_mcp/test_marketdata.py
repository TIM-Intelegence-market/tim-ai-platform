import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from src.ops_mcp import marketdata as md
from src.ops_mcp.readers import SourceError

UTC = timezone.utc
DSN = "postgresql://tim_ops_ro@127.0.0.1:5433/tim_test"
T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setenv("TIM_DURABLE_TEST_DATABASE_URL", DSN)


class FakeTx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeConn:
    def __init__(self, readonly="on", role="tim_ops_ro", writable=(), privileged=False, candles=(), trades=(),
                 sequences=(), definers=(), member=False, owns=False, db_create=False, hours=()):
        self.readonly, self.role, self.writable, self.privileged = readonly, role, list(writable), privileged
        self.sequences, self.definers, self.member, self.owns, self.db_create = list(sequences), list(definers), member, owns, db_create
        self.hours = list(hours)
        self.candles, self.trades, self.sql, self.tx_args = list(candles), list(trades), [], None

    def transaction(self, **kw):
        self.tx_args = kw
        return FakeTx()

    async def fetchval(self, sql, *a):
        self.sql.append(sql)
        return self.readonly if sql == md.READ_ONLY_CHECK else T0 + timedelta(days=1)

    async def fetch(self, sql, *a):
        self.sql.append(sql)
        if sql == md.SQL_ROLE:
            return [dict(role=self.role, privileged=self.privileged, can_create=False, can_create_schema=self.db_create,
                         has_memberships=self.member, owns_objects=self.owns)]
        if sql == md.SQL_SEQUENCES:
            return [dict(relname=n) for n in self.sequences]
        if sql == md.SQL_DEFINER_FUNCTIONS:
            return [dict(relname=n) for n in self.definers]
        if sql == md.SQL_VWAP_HOURS:
            return self.hours
        if sql == md.SQL_WRITABLE:
            return [dict(relname=n) for n in self.writable]
        if sql == md.SQL_CANDLES:
            return self.candles
        if sql == md.SQL_TRADES:
            return self.trades
        return []


def candle(minute, high=2.0, low=1.0, closed=True, o=1.5, c=1.6):
    t = T0 + timedelta(minutes=minute)
    return dict(open_time=t, close_time=t + timedelta(minutes=1), open=o, high=high, low=low, close=c,
                volume=3.0, trade_count=4, closed=closed)


def trade(i, seconds, price, qty, maker):
    return dict(aggregate_trade_id=i, trade_time=T0 + timedelta(seconds=seconds), price=price, quantity=qty,
                buyer_is_maker=maker)


def reader(conn=None, **kw):
    conn = conn or FakeConn()

    async def connect(dsn, **k):
        assert k["server_settings"] == {"default_transaction_read_only": "on"}
        return type("C", (), {"transaction": conn.transaction, "fetchval": conn.fetchval, "fetch": conn.fetch,
                              "close": staticmethod(lambda: asyncio.sleep(0))})()
    return md.MarketDataReader(DSN, connect=connect, **kw), conn


def test_all_sql_is_read_only():
    stmts = [v for k, v in vars(md).items() if k.startswith("SQL_") or k == "READ_ONLY_CHECK"]
    assert stmts and all(s.lstrip().upper().startswith(("SELECT", "SHOW")) for s in stmts)
    for s in stmts:
        assert not any(w in s.upper().split() for w in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE"))


@pytest.mark.parametrize("conn, message", [
    (FakeConn(readonly="off"), "not read-only"),
    (FakeConn(role="tim"), "role must be tim_ops_ro"),
    (FakeConn(writable=["candles"]), "write rights on a table: candles"),
    (FakeConn(privileged=True), "privileged"),
    (FakeConn(db_create=True), "privileged"),
    (FakeConn(member=True), "member of another role"),
    (FakeConn(owns=True), "owns objects"),
    (FakeConn(sequences=["agg_trades_seq"]), "reach a sequence: agg_trades_seq"),
    (FakeConn(definers=["rebuild"]), "reach a security-definer function: rebuild"),
])
def test_role_that_could_write_is_refused(conn, message):
    r, _ = reader(conn)
    with pytest.raises(SourceError, match=message):
        r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T13:00:00Z", 10)


def test_candles_gap_edges_and_quality():
    r, conn = reader(FakeConn(candles=[candle(0), candle(1), candle(4)]))
    out = r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z", 10)
    assert out["status"] == "PARTIAL" and out["read_only_verified"] is True
    assert out["gaps_inside_result"] == [{"after": "2026-12-17T12:01:00Z", "before": "2026-12-17T12:04:00Z", "candles": 2}]
    edge = next(c for c in out["data_quality"]["checks"] if c["name"] == "complete at window edges")
    assert edge["result"] == "PARTIAL" and "end" in edge["detail"]
    assert conn.tx_args["readonly"] is True


def test_candles_pass_fail_and_no_data():
    full = [candle(m) for m in range(10)]
    r, _ = reader(FakeConn(candles=full))
    assert r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z", 20)["status"] == "PASS"
    r, _ = reader(FakeConn(candles=[candle(0, high=1.0, low=2.0)]))
    assert r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:01:00Z", 20)["status"] == "FAIL"
    r, _ = reader(FakeConn(candles=[]))
    assert r.candles("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:01:00Z", 20)["status"] == "NO_DATA"


def test_holdout_and_window_limits():
    r, _ = reader()
    with pytest.raises(SourceError, match="holdout"):
        r.candles("BTCUSDT", "1h", "2025-03-01T00:00:00Z", "2025-03-02T00:00:00Z", 10)
    with pytest.raises(SourceError, match="holdout"):
        r.orderflow("BTCUSDT", "1m", "2024-12-31T22:00:00Z", "2025-01-01T01:00:00Z")
    r.candles("BTCUSDT", "1h", "2024-12-31T00:00:00Z", "2025-01-01T00:00:00Z", 10)  # ends exactly at the boundary
    with pytest.raises(SourceError, match="too long"):
        r.trades("BTCUSDT", "2026-12-17T00:00:00Z", "2026-12-17T05:00:00Z", 10)
    with pytest.raises(SourceError):
        r.trades("BTC;DROP", "2026-12-17T00:00:00Z", "2026-12-17T00:10:00Z", 10)


def test_volume_profile_exact_decimal_price_levels():
    # float: 100.1 // 0.1 == 1000.0 -> wrong level 100.0; Decimal must give 100.1
    rows = [trade(1, 1, 100.1, 2.0, False), trade(2, 2, 100.19, 1.0, True), trade(3, 3, 100.0, 0.5, False)]
    r, _ = reader(FakeConn(trades=rows))
    out = r.volume_profile("BTCUSDT", "2026-12-17T12:00:00Z", "2026-12-17T12:10:00Z", 0.1)
    levels = {l[0]: l for l in out["levels"]}
    assert set(levels) == {"100", "100.1"} and levels["100.1"][1] == "3" and levels["100.1"][2] == "2"
    assert out["poc"] == "100.1" and out["total_volume"] == "3.5" and out["bin_size"] == "0.1"
    assert out["trade_id_gaps"] == 0


def test_orderflow_uses_reference_engine_and_marks_gaps():
    ids = [1, 2, 3, 4]
    rows = [trade(i, s, 100.0 + i, 1.0, m) for i, s, m in zip(ids, (10, 20, 70, 80), (False, False, True, False))]
    r, _ = reader(FakeConn(trades=rows))
    out = r.orderflow("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:02:00Z")
    assert out["status"] == "PASS" and out["trade_id_gaps"] == []
    cvd = [row[6] for row in out["rows"]]
    assert cvd == ["2", "2"]                      # engine cumulative delta: +2, then 0 net
    assert out["rows"][0][10] and out["method"]["arithmetic"] == "Decimal"

    gap = [trade(1, 10, 100.0, 1.0, False), trade(2, 20, 100.0, 1.0, False),
           trade(9, 70, 100.0, 1.0, False), trade(10, 80, 100.0, 1.0, False)]   # ids 3..8 missing
    r, _ = reader(FakeConn(trades=gap))
    out = r.orderflow("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:02:00Z")
    assert out["status"] == "PARTIAL"
    assert out["trade_id_gaps"][0]["missing_ids"] == 6
    assert [row[6] for row in out["rows"]] == [None, None]    # no unbroken CVD across the gap
    assert [row[8] for row in out["rows"]] == [0, 1]          # new segment after the gap
    assert [row[7] for row in out["rows"]] == ["2", "2"]      # segment CVD restarts at 0


def test_empty_orderflow_is_no_data_not_ok():
    r, _ = reader(FakeConn(trades=[]))
    out = r.orderflow("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:02:00Z")
    assert out["status"] == "NO_DATA"


def test_footprint_bars_from_reference_module():
    rows = [trade(1, 5, 100.04, 1.0, False), trade(2, 6, 100.01, 2.0, True)]
    r, _ = reader(FakeConn(candles=[candle(0)], trades=rows))
    out = r.footprint("BTCUSDT", "1m", "2026-12-17T12:00:00Z", "2026-12-17T12:01:00Z", 0.1)
    assert out["status"] == "PASS" and out["bars"][0]["levels"] == [["100", "2", "1"]]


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
    assert out["status"] == "PASS" and out["totals"] == {"count": 1, "long_usd": 0.0, "short_usd": 200.0}
    out = r.liquidations("2026-12-17T00:00:00Z", "2026-12-18T12:00:00Z")
    assert out["status"] == "PARTIAL" and out["days_missing"] == ["2026-12-18"]


def test_bybit_liquidations_and_quiet_day_is_unknown(tmp_path: Path):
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
    out = r.liquidations("2026-12-17T13:00:00Z", "2026-12-17T14:00:00Z", "bybit")
    assert out["totals"]["count"] == 0 and out["status"] == "PARTIAL"
    assert any(c["result"] == "UNKNOWN" for c in out["data_quality"]["checks"])


def test_inventory_queries_exclude_holdout_year():
    from src.ops_mcp import marketdata as md
    for sql in (md.SQL_CANDLE_RANGE, md.SQL_TRADE_RANGE, md.SQL_OBS_RANGE):
        assert "2025-01-01" in sql and "2026-01-01" in sql


def test_value_area_decimal_matches_reference_and_stays_exact():
    from src.dashboard.market_desk import _value_area
    levels = {Decimal("100.5"): Decimal("1.25"), Decimal("101.0"): Decimal("9.5"), Decimal("101.5"): Decimal("4.0"),
              Decimal("102.0"): Decimal("2.0"), Decimal("102.5"): Decimal("0.25")}
    ref = _value_area(0.5, {float(k): float(v) for k, v in levels.items()})
    mine = md.value_area_decimal(Decimal("0.5"), levels)
    assert (float(mine["poc"]), float(mine["val"]), float(mine["vah"])) == (ref["poc"], ref["val"], ref["vah"])
    assert all(isinstance(v, Decimal) for v in mine.values())
    # a level that a float cannot hold exactly stays exact
    tiny = md.value_area_decimal(Decimal("0.00000001"), {Decimal("0.10000001"): Decimal("3"), Decimal("0.10000002"): Decimal("1")})
    assert tiny["poc"] == Decimal("0.10000001") and tiny["vah"] == Decimal("0.10000002")
    assert md.value_area_decimal(Decimal("1"), {}) is None


def hour(h, n, pv, q, ppq, lo, hi, first, last):
    return dict(hour=T0 + timedelta(hours=h), n=n, pv=Decimal(pv), q=Decimal(q), ppq=Decimal(ppq), lo=lo, hi=hi,
                first_at=T0 + timedelta(seconds=first), last_at=T0 + timedelta(seconds=last))


def test_vwap_is_trade_based_exact_and_flags_gaps():
    # hour 0: 2 trades 100 x 1 and 102 x 3 -> pv 406, q 4, ppq 100*100*1 + 102*102*3 = 41212
    good = hour(0, 2, "406", "4", "41212", 1, 2, 1, 3500)
    r, conn = reader(FakeConn(hours=[good]))
    out = r.vwap("BTCUSDT", "2026-12-17T12:00:00Z", "2026-12-17T13:00:00Z")
    assert out["vwap"] == "101.5" and out["trades"] == 2 and out["total_volume"] == "4"
    assert out["data_quality"]["status"] == "PASS"
    assert md.SQL_VWAP_HOURS in conn.sql
    assert not any("FROM candles" in q for q in conn.sql)
    gappy = hour(0, 2, "406", "4", "41212", 1, 5, 1, 3500)
    r, _ = reader(FakeConn(hours=[gappy]))
    assert r.vwap("BTCUSDT", "2026-12-17T12:00:00Z", "2026-12-17T13:00:00Z")["status"] == "PARTIAL"
    r, _ = reader(FakeConn(hours=[]))
    assert r.vwap("BTCUSDT", "2026-12-17T12:00:00Z", "2026-12-17T13:00:00Z")["status"] == "NO_DATA"
    with pytest.raises(SourceError, match="holdout"):
        r.vwap("BTCUSDT", "2025-06-01T00:00:00Z", "2025-06-02T00:00:00Z")
    with pytest.raises(SourceError, match="too long"):
        r.vwap("BTCUSDT", "2026-12-01T00:00:00Z", "2026-12-17T00:00:00Z")


def test_too_many_price_levels_is_a_clear_refusal():
    trades = [trade(i, i % 3000, 100 + i * 0.01, 1.0, False) for i in range(1, 5200)]
    r, _ = reader(FakeConn(trades=trades))
    with pytest.raises(SourceError, match="too many price levels"):
        r.volume_profile("BTCUSDT", "2026-12-17T12:00:00Z", "2026-12-17T13:00:00Z", "0.01")
