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
        _msg("trades", [{"coin": "ETH", "px": "1"}]),
    ]
    ws = FakeWS(msgs)
    clock = iter(range(0, 10_000)).__next__
    counts = asyncio.run(recorder.record(tmp_path, ["BTC"], stop_after=3, connect=lambda *a, **k: ws,
                                         clock=lambda: clock() * 0.1, min_free_bytes=0))
    assert (counts["trades"], counts["l2Book"], counts["ctx"]) == (1, 1, 1)
    assert [m["subscription"]["type"] for m in ws.sent if m.get("method") == "subscribe"] == [
        "trades", "l2Book", "activeAssetCtx"]
    (seg,) = (tmp_path / "BTC").glob("*.jsonl.gz")
    rows = [json.loads(line) for line in gzip.open(seg, "rt")]
    assert [r["kind"] for r in rows] == ["trades", "l2Book", "ctx"]
    assert json.loads((tmp_path / "status.json").read_text())["state"] == "stopped"


def test_rejects_bad_coin(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        asyncio.run(recorder.record(tmp_path, ["../x"], stop_after=0))
