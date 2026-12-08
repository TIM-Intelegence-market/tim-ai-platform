"""Test for N4: P21-1-05 Bitunix-Gap-Zähler je Symbol (Runde 3).

Leitungsregel präzisiert:
- counts.gaps zählt WIE BISHER: 1 je Reconnect (nicht je Symbol)
- counts.gaps_by_symbol erscheint in status.json NUR, wenn mindestens eine Lücke aufgetreten ist
  (ohne Lücke bleibt status.json bytegleich -> tests/test_p1_log_lines.py -k bitunix 8 passed)
"""
import asyncio
import json
from pathlib import Path

from src.research_lab.bitunix import recorder


class _FakeWS:
    def __init__(self, msgs):
        self.msgs = list(msgs)
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, m):
        self.sent.append(json.loads(m))

    async def recv(self):
        if self.msgs:
            return self.msgs.pop(0)
        raise ConnectionError("closed")


def _fast_clock():
    t = [1_762_819_200.0]

    def clock():
        t[0] += 0.5
        return t[0]

    return clock


def test_gap_counter_per_symbol_three_symbols_one_reconnect(tmp_path):
    """3 symbols, 1 reconnect -> gaps=1 (per reconnect), gaps_by_symbol={each: 1}."""
    symbols = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    trade_msgs_first = [json.dumps({"ch": "trade", "symbol": s, "ts": 1, "data": []}) for s in symbols]
    trade_msgs_second = [json.dumps({"ch": "trade", "symbol": s, "ts": 2, "data": []}) for s in symbols]

    conns = [_FakeWS(trade_msgs_first), _FakeWS(trade_msgs_second)]

    def connect(*a, **k):
        if conns:
            return conns.pop(0)
        raise ConnectionError("refused")

    async def no_sleep(_):
        return None

    orig = asyncio.sleep
    asyncio.sleep = no_sleep
    try:
        counts = asyncio.run(recorder.record(
            tmp_path, symbols, stop_after=30, connect=connect,
            clock=_fast_clock(), disk_free=lambda _: 10**12
        ))
    finally:
        asyncio.sleep = orig

    assert counts["trade"] == 6
    assert counts["gaps"] == 1  # 1 per reconnect

    status = json.loads((tmp_path / "status.json").read_text())
    assert "counts" in status
    assert "gaps" in status["counts"]
    assert "gaps_by_symbol" in status["counts"]  # present because gaps > 0

    gaps_total = status["counts"]["gaps"]
    assert isinstance(gaps_total, int)
    assert gaps_total == 1

    gaps_by_symbol = status["counts"]["gaps_by_symbol"]
    assert isinstance(gaps_by_symbol, dict)
    assert set(gaps_by_symbol.keys()) == set(symbols)
    for s in symbols:
        assert gaps_by_symbol[s] == 1

    # Gap lines in data files unchanged (1 per symbol)
    for s in symbols:
        rows = []
        for f in sorted((tmp_path / s).glob("*.gz")):
            r, _ = recorder.read_segment(f)
            rows.extend(r)
        gap_rows = [r for r in rows if r["kind"] == "gap"]
        assert len(gap_rows) == 1
        assert gap_rows[0]["from_ms"] is not None
        assert gap_rows[0]["to_ms"] is not None


def test_gap_counter_restart_writes_gap_from_status(tmp_path):
    """Restart with existing status.json -> 1 reconnect event, gaps=1, gaps_by_symbol per symbol."""
    symbols = ["BTCUSDT", "ETHUSDT"]
    (tmp_path / "status.json").write_text(json.dumps({"last_recv_ms": 1_762_819_000_000}))

    trade_msgs = [json.dumps({"ch": "trade", "symbol": s, "ts": 1, "data": []}) for s in symbols]
    conns = [_FakeWS(trade_msgs)]

    def connect(*a, **k):
        if conns:
            return conns.pop(0)
        raise ConnectionError("refused")

    async def no_sleep(_):
        return None

    orig = asyncio.sleep
    asyncio.sleep = no_sleep
    try:
        counts = asyncio.run(recorder.record(
            tmp_path, symbols, stop_after=30, connect=connect,
            clock=_fast_clock(), disk_free=lambda _: 10**12
        ))
    finally:
        asyncio.sleep = orig

    assert counts["trade"] == 2
    assert counts["gaps"] == 1  # 1 restart = 1 reconnect event

    status = json.loads((tmp_path / "status.json").read_text())
    assert status["counts"]["gaps"] == 1
    assert status["counts"]["gaps_by_symbol"] == {"BTCUSDT": 1, "ETHUSDT": 1}

    for s in symbols:
        rows = []
        for f in sorted((tmp_path / s).glob("*.gz")):
            r, _ = recorder.read_segment(f)
            rows.extend(r)
        gap_rows = [r for r in rows if r["kind"] == "gap"]
        assert len(gap_rows) == 1
        assert gap_rows[0]["from_ms"] == 1_762_819_000_000


def test_gap_counter_no_reconnect_no_gaps_by_symbol_in_status(tmp_path):
    """No reconnect -> gaps=0, gaps_by_symbol NOT in status.json (byte-identical to before)."""
    symbols = ["BTCUSDT"]
    trade_msgs = [json.dumps({"ch": "trade", "symbol": s, "ts": 1, "data": []}) for s in symbols]
    conns = [_FakeWS(trade_msgs)]

    def connect(*a, **k):
        if conns:
            return conns.pop(0)
        raise ConnectionError("refused")

    async def no_sleep(_):
        return None

    orig = asyncio.sleep
    asyncio.sleep = no_sleep
    try:
        counts = asyncio.run(recorder.record(
            tmp_path, symbols, stop_after=10, connect=connect,
            clock=_fast_clock(), disk_free=lambda _: 10**12
        ))
    finally:
        asyncio.sleep = orig

    assert counts["trade"] == 1
    assert counts["gaps"] == 0

    status = json.loads((tmp_path / "status.json").read_text())
    assert status["counts"]["gaps"] == 0
    assert "gaps_by_symbol" not in status["counts"]  # NOT present when no gaps