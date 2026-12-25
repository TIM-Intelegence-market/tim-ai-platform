import asyncio
import gzip
import json

from src.research_lab.hyperliquid import recorder


class FakeWS:
    def __init__(self, msgs):
        self.msgs, self.sent = list(msgs), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, m):
        self.sent.append(json.loads(m))

    async def recv(self):
        if self.msgs:
            return self.msgs.pop(0)
        await asyncio.sleep(3600)


def _msg(channel, data):
    return json.dumps({"channel": channel, "data": data})


def test_records_three_channels_and_ignores_rest(tmp_path):
    msgs = [
        _msg("subscriptionResponse", {"method": "subscribe"}),
        _msg("trades", [{"coin": "BTC", "px": "1", "sz": "2", "side": "B", "time": 1, "tid": 7}]),
        _msg("l2Book", {"coin": "BTC", "time": 2, "levels": [[], []]}),
        _msg("activeAssetCtx", {"coin": "BTC", "ctx": {"funding": "0.0001", "openInterest": "5"}}),
        _msg("bbo", {"coin": "BTC", "time": 3, "bbo": [None, None]}),
        _msg("trades", [{"coin": "BTC", "px": "1", "tid": 7}]),
        _msg("trades", [{"coin": "ETH", "px": "1"}]),
    ]
    ws = FakeWS(msgs)
    clock = iter(range(0, 10_000)).__next__
    counts = asyncio.run(recorder.record(tmp_path, ["BTC"], stop_after=10, connect=lambda *a, **k: ws,
                                         clock=lambda: clock() * 0.1, min_free_bytes=0))
    assert (counts["trades"], counts["l2Book"], counts["bbo"], counts["ctx"], counts["dup_trades"]) == (1, 1, 1, 1, 1)
    assert [m["subscription"]["type"] for m in ws.sent if m.get("method") == "subscribe"] == [
        "trades", "l2Book", "bbo", "activeAssetCtx"]
    (seg,) = (tmp_path / "BTC").glob("*.jsonl.gz")
    rows = [json.loads(line) for line in gzip.open(seg, "rt")]
    assert [r["kind"] for r in rows] == ["trades", "l2Book", "ctx", "bbo"]
    assert json.loads((tmp_path / "status.json").read_text())["state"] == "stopped"


def test_rejects_bad_coin(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        asyncio.run(recorder.record(tmp_path, ["../x"], stop_after=0))


def test_restart_gap_and_silent_channel_and_sigterm(tmp_path):
    import pytest
    # restart gap: written with the first data, from the last flushed row of the previous run
    (tmp_path / "status.json").write_text(json.dumps({"last_recv_ms": 1000}))
    ws = FakeWS([_msg("trades", [{"coin": "BTC", "px": "1", "tid": 1}])])
    clock = iter(range(0, 10_000)).__next__
    counts = asyncio.run(recorder.record(tmp_path, ["BTC"], stop_after=2, connect=lambda *a, **k: ws,
                                         clock=lambda: clock() * 0.1, min_free_bytes=0))
    (seg,) = (tmp_path / "BTC").glob("*.jsonl.gz")
    rows = [json.loads(line) for line in gzip.open(seg, "rt")]
    assert rows[0]["kind"] == "gap" and rows[0]["from_ms"] == 1000 and rows[0]["to_ms"] == rows[1]["recv_ms"]
    assert counts["gaps"] == 1

    # one silent channel is a stall even while another channel talks
    t = [0.0]

    def tick():
        t[0] += 1.0
        return t[0]

    class Chatty(FakeWS):
        async def recv(self):
            await asyncio.sleep(0)
            return _msg("activeAssetCtx", {"coin": "BTC", "ctx": {}})

    c2 = asyncio.run(recorder.record(tmp_path / "b", ["BTC"], stop_after=400, connect=lambda *a, **k: Chatty([]),
                                     clock=tick, min_free_bytes=0))
    assert c2["stalls"] >= 1

    # SIGTERM: closed cleanly, status says stopped
    class Term(FakeWS):
        async def recv(self):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(recorder.record(tmp_path / "c", ["BTC"], connect=lambda *a, **k: Term([]), min_free_bytes=0))
    assert json.loads((tmp_path / "c" / "status.json").read_text())["state"] == "stopped"
