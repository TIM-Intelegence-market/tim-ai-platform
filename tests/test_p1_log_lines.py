"""P1: recorder log lines start with an ISO-UTC time; data files, status.json, counts and CLI JSON stay
byte-identical to 17c8867 (golden files in tests/fixtures/p1_golden/, helpers in tests/p1_harness.py)."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.research_lab import logline
from src.research_lab.bitunix import __main__ as bitunix_cli
from src.research_lab.bitunix import recorder as bitunix
from src.research_lab.depth import __main__ as depth_cli
from src.research_lab.depth import recorder as depth
from src.research_lab.options_flow import __main__ as options_cli
from src.research_lab.options_flow import recorder as options
from tests import p1_harness as h
from tests.test_research_lab_options_flow import FakeApi, trade

T0_MS = int(h.START * 1000)
SNAP = {"lastUpdateId": 11, "bids": [["100.0", "1"], ["99.9", "2"]], "asks": [["100.1", "3"], ["100.2", "4"]]}


# --- fakes per recorder ----------------------------------------------------------------------------------------

class BitunixWS:
    """Endless trade stream."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, _m):
        return None

    async def recv(self):
        return json.dumps({"ch": "trade", "symbol": "BTCUSDT", "ts": 1, "data": []})


class DepthWS:
    """Endless, gap-free depth (or aggTrade) stream."""

    def __init__(self, trades: bool) -> None:
        self.trades, self.i, self.u = trades, 0, 10

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def recv(self):
        await asyncio.sleep(0)
        self.i += 1
        if self.trades:
            data = {"e": "aggTrade", "E": T0_MS + self.i * 100, "s": "BTCUSDT", "a": self.i, "p": "100.1", "q": "0.5",
                    "f": 1, "l": 1, "T": T0_MS + self.i * 100, "m": False}
            return json.dumps({"stream": "btcusdt@aggTrade", "data": data})
        data = {"e": "depthUpdate", "E": T0_MS + self.i * 100, "T": 0, "s": "BTCUSDT", "U": self.u + 1, "u": self.u + 2,
                "pu": self.u, "b": [["99.5", "1"]], "a": [["100.4", "2"]]}
        self.u += 2
        return json.dumps({"stream": "btcusdt@depth@100ms", "data": data})


def depth_connect(url, **_):
    return DepthWS(trades="/public/" not in url)


class AsyncSleep:
    """Async sleep fake that only yields; raises KeyboardInterrupt on call ``interrupt_at``."""

    def __init__(self, interrupt_at: int | None = None) -> None:
        self.interrupt_at, self.calls = interrupt_at, 0

    async def __call__(self, _s):
        self.calls += 1
        if self.calls == self.interrupt_at:
            raise KeyboardInterrupt
        await asyncio.sleep(0)


class SyncSleep:
    def __init__(self, interrupt_at: int | None = None) -> None:
        self.interrupt_at, self.calls = interrupt_at, 0

    def __call__(self, _s):
        self.calls += 1
        if self.calls == self.interrupt_at:
            raise KeyboardInterrupt


def options_api():
    return FakeApi([trade(f"t{i}", T0_MS - 60_000 + i * 1000) for i in range(5)])


def boom():
    return RuntimeError(h.MULTILINE)


# --- one scenario = fakes for one run (N normal, E errors, F final storage error, S stopped) ---------------------

def fakes(recorder: str, case: str) -> tuple[dict, h.TickClock]:
    clock = h.TickClock()
    disk = h.LowDiskAfter(3 if recorder != "bitunix" else 2) if case == "F" else h.LowDiskAfter()
    if recorder == "bitunix":
        connect = h.Once(boom(), lambda *a, **k: BitunixWS()) if case == "E" else (lambda *a, **k: BitunixWS())
        if case == "S":  # first connect fails (log line), the reconnect is interrupted like Ctrl-C / SIGTERM
            connect = h.Once(KeyboardInterrupt(), h.Once(boom(), lambda *a, **k: BitunixWS()), at=2)
        return {"connect": connect, "clock": clock, "disk_free": disk}, clock
    if recorder == "depth":
        connect = h.Once(boom(), depth_connect) if case == "E" else depth_connect
        snap = h.Once(boom(), lambda: dict(SNAP)) if case == "E" else (lambda: dict(SNAP))
        return {"connect": connect, "clock": clock, "fetch_snapshot": snap, "disk_free": disk,
                "sleep": AsyncSleep(2 if case == "S" else None)}, clock
    api = options_api()
    fetch = h.Once(boom(), api) if case == "E" else api
    return {"fetch": fetch, "clock": clock, "disk_free": disk, "sleep": SyncSleep(2 if case == "S" else None)}, clock


SECONDS = {"bitunix": h.BITUNIX_SECONDS, "depth": 10.0, "options": 25.0}
MODULES = {"bitunix": (bitunix, bitunix_cli), "depth": (depth, depth_cli), "options": (options, options_cli)}
STATUS = {"bitunix": bitunix.Status, "depth": bitunix.Status, "options": options.Status}


def prepare(monkeypatch, recorder: str):
    h.fix_environment(monkeypatch, bitunix, depth, options)
    h.inline_to_thread(monkeypatch, depth)
    return h.spy_status(monkeypatch, STATUS[recorder])


def run_direct(recorder: str, root, kw: dict):
    if recorder == "bitunix":
        return asyncio.run(bitunix.record(root, ["BTCUSDT"], stop_after=SECONDS[recorder], **kw))
    if recorder == "depth":
        return asyncio.run(depth.record(root, stop_after=SECONDS[recorder], **kw))
    return options.record(root, "BTC", stop_after=SECONDS[recorder], **kw)


# --- N1-N4: record() directly, runs N, E, F -------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["N", "E", "F"])
@pytest.mark.parametrize("recorder", ["bitunix", "depth", "options"])
def test_record_output_is_byte_identical(monkeypatch, tmp_path, capfdbinary, recorder, case):
    writes = prepare(monkeypatch, recorder)
    kw, clock = fakes(recorder, case)
    counts = None
    if case == "F":
        with pytest.raises(bitunix.StorageError):
            run_direct(recorder, tmp_path, kw)
        assert json.loads(writes[-1])["state"] == "failed"  # gap 3: the final error is reached and written
    else:
        counts = run_direct(recorder, tmp_path, kw)
    view = h.record_view(writes, tmp_path, clock, counts, capfdbinary.readouterr().out)
    assert view == h.golden(f"{recorder}_{case}", view)


# --- P1-P4: the log lines of run E ---------------------------------------------------------------------------

EXPECTED_E = {
    "bitunix": ["bitunix recorder: reconnect after RuntimeError: zeile eins"],
    "depth": ["depth recorder: depth reconnect after RuntimeError: zeile eins",
              "depth recorder: snapshot failed: RuntimeError: zeile eins"],
    "options": ["options-flow recorder: RuntimeError: zeile eins"],
}


@pytest.mark.parametrize("recorder", ["bitunix", "depth", "options"])
def test_error_log_lines_carry_iso_time_on_every_line(monkeypatch, tmp_path, capfdbinary, recorder):
    prepare(monkeypatch, recorder)
    kw, _ = fakes(recorder, "E")
    run_direct(recorder, tmp_path, kw)
    out = capfdbinary.readouterr().out
    expected = []
    for first in EXPECTED_E[recorder]:
        expected += [h.LOG_PREFIX + first.encode() + b"\n", h.LOG_PREFIX + b"zeile zwei\n", h.LOG_PREFIX + b"zeile drei\n"]
    assert sorted(out.splitlines(keepends=True)) == sorted(expected)


def test_stamp_is_utc_and_cuts_milliseconds():
    moment = datetime(2026, 12, 4, 10, 37, 0, 123999, tzinfo=timezone(timedelta(hours=1)))
    assert logline.stamp(moment) == "2026-12-04T09:37:00.123Z"


def test_single_line_and_empty_inner_line(capsys):
    logline.emit("x", h.LOG_NOW)
    logline.emit("a\n\nb", h.LOG_NOW)
    p = h.LOG_PREFIX.decode()
    assert capsys.readouterr().out == f"{p}x\n{p}a\n{p}\n{p}b\n"


def test_every_log_line_is_flushed(monkeypatch):
    calls = []
    monkeypatch.setattr(logline, "print", lambda *a, **k: calls.append(k), raising=False)
    logline.emit("a\nb", h.LOG_NOW)
    assert calls == [{"flush": True}, {"flush": True}]


# --- N5: the CLI with injected fakes (gap 1) -----------------------------------------------------------------------

@pytest.mark.parametrize("case, code", [("N", 0), ("E", 0), ("F", 2), ("S", 0)])
@pytest.mark.parametrize("recorder", ["bitunix", "depth", "options"])
def test_cli_output_is_byte_identical(monkeypatch, tmp_path, capfdbinary, recorder, case, code):
    writes = prepare(monkeypatch, recorder)
    kw, clock = fakes(recorder, case)
    module, cli = MODULES[recorder]
    h.inject_record(monkeypatch, module, **kw)
    assert cli.main(["record", "--root", str(tmp_path), "--seconds", str(SECONDS[recorder])]) == code
    view = h.record_view(writes, tmp_path, clock, None, capfdbinary.readouterr().out)
    assert view == h.golden(f"cli_{recorder}_{case}", view)


def test_cli_audit_is_byte_identical(monkeypatch, tmp_path, capfdbinary):
    prepare(monkeypatch, "options")
    kw, _ = fakes("options", "N")
    options.record(tmp_path, "BTC", stop_after=SECONDS["options"], **kw)
    capfdbinary.readouterr()
    assert options_cli.main(["audit", "--root", str(tmp_path)]) == 0
    out = capfdbinary.readouterr().out
    assert {"stdout_hex": out.hex()} == h.golden("cli_options_audit", {"stdout_hex": out.hex()})
