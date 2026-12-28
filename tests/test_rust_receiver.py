"""TIM starts and watches the Rust trade receiver (src/data_ingestion/rust_receiver.py, switch TIM_TRADE_RECEIVER).

A small program stands in for the Rust one: it writes down what it was started with and moves a cursor in a file, or does
not. No trade may be stored by two writers, so every test goes by the order of what happens: the program is gone before
run() returns, and Python's stream begins only after that. The Rust program itself is tested in test_receiver_rust.py and
test_store_rust.py, where it is built.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.data_ingestion import rust_receiver
from src.data_ingestion.durable import CursorState
from src.data_ingestion.latency import LatencyLog
from src.data_ingestion.rust_receiver import ADDRESS, RustReceiver

URL = "postgresql://tim:not%20a%20real%20secret@127.0.0.1:5432/tim"
# Each start takes the next entry of the plan, the last one for good: "store" moves the cursor, "exit" ends at once,
# "idle" runs and stores nothing, "deaf" does the same and ignores the request to end.
PROGRAM = r'''#!{python}
import json, os, signal, sys, time
here = os.path.dirname(os.path.abspath(__file__))
plan = json.load(open(os.path.join(here, "plan.json")))
number = len([name for name in os.listdir(here) if name.startswith("start-")])
with open(os.path.join(here, "new-%d" % number), "w") as out:
    json.dump({{"pid": os.getpid(), "argv": sys.argv[1:], "environ": dict(os.environ)}}, out)
os.replace(os.path.join(here, "new-%d" % number), os.path.join(here, "start-%d.json" % number))  # whole or not there
mode = plan[min(number, len(plan) - 1)]
if mode == "deaf":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "exit":
    sys.exit(3)
print("not the line of a minute", flush=True)
print(json.dumps({{"writer": "rust", "minute": 60 * number, "trades": 7, "bundles": 1}}), flush=True)
while True:
    if mode == "store":
        cursor = os.path.join(here, "cursor")
        last = int(open(cursor).read())
        with open(cursor + ".new", "w") as out:
            out.write(str(last + 1))
        os.replace(cursor + ".new", cursor)
    time.sleep(0.02)
'''


class Cursors:
    """Stands in for the store: the cursor is what the program left in its file, stored when the file last changed."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.older, self.answers, self.state, self.late = folder, 0.0, True, "NORMAL", 0.0

    async def get_cursor(self, symbol: str) -> CursorState | None:
        if not self.answers:
            raise ConnectionError("no database")
        file = self.folder / "cursor"
        if not file.exists():
            return None
        at = datetime.fromtimestamp(file.stat().st_mtime, tz=timezone.utc) - timedelta(seconds=self.older)
        traded = at - timedelta(seconds=self.late)  # stored just now, but late at the exchange
        return CursorState("BINANCE", "SPOT", symbol, "AGG_TRADE", int(file.read_text()), traded, traded, at, 1, "", self.state, at)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A program to start, a cursor that was stored just now, and short times."""
    program = tmp_path / "tim-receiver"
    program.write_text(PROGRAM.format(python=sys.executable))
    program.chmod(0o755)
    (tmp_path / "cursor").write_text("1000")
    for name, seconds in (("POLL_SECONDS", 0.05), ("STALL_SECONDS", 2.0), ("RESTART_PAUSE_SECONDS", 0.05), ("END_SECONDS", 1.0)):
        monkeypatch.setattr(rust_receiver, name, seconds)
    return tmp_path


def _plan(folder: Path, *modes: str) -> None:
    (folder / "plan.json").write_text(json.dumps(modes))


def _starts(folder: Path) -> list[dict]:
    return [json.loads(file.read_text()) for file in sorted(folder.glob("start-*.json"))]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _receiver(folder: Path, cursors: Cursors, seen: list | None = None, minutes: list | None = None, program: str | None = None) -> RustReceiver:
    return RustReceiver(program or str(folder / "tim-receiver"), "btcusdt", "tim", URL, cursors,
                        (seen if seen is not None else []).append, (minutes if minutes is not None else []).append)


async def _until(condition, seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "not within the time"
        await asyncio.sleep(0.02)


def test_the_program_runs_with_the_address_in_its_environment_and_its_cursor_is_published(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TIM_SOMETHING_OF_THE_RUNTIME", "not for the program")
    _plan(folder, "store")
    seen, log = [], LatencyLog(folder / "latency.jsonl")

    async def run() -> None:
        receiver = _receiver(folder, Cursors(folder), seen)
        receiver.on_minute = log.write
        task = asyncio.create_task(receiver.run())
        await _until(lambda: len({c.last_aggregate_trade_id for c in seen}) >= 3 and (folder / "latency.jsonl").exists())
        assert not task.done()
        receiver.stop()
        assert await asyncio.wait_for(task, 10) is None

    asyncio.run(run())
    (start,) = _starts(folder)
    assert start["argv"] == ["symbol=BTCUSDT", "store=postgres", "database=tim", "service=1"]  # the address is no argument
    assert start["environ"][ADDRESS] == URL and "TIM_SOMETHING_OF_THE_RUNTIME" not in start["environ"]
    assert not _alive(start["pid"])
    assert seen[-1].last_aggregate_trade_id > seen[0].last_aggregate_trade_id >= 1000
    # The line of the minute as the latency log writes its own, and nothing else the program printed.
    # The program does not measure the last two: null, not 0.
    line = {"bundles": 1, "minute": 0, "trades": 7, "writer": "rust", "failed_trades": None, "duplicate_trades": None}
    assert (folder / "latency.jsonl").read_text() == json.dumps(line, sort_keys=True) + "\n"


def test_a_program_that_keeps_ending_is_given_up_after_five_starts(folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    _plan(folder, "exit")
    began = time.monotonic()
    with caplog.at_level(logging.WARNING, logger=rust_receiver.__name__):
        reason = asyncio.run(_receiver(folder, Cursors(folder)).run())
    assert reason == "5 starts within 600 s, last end: exit code 3"
    assert len(_starts(folder)) == 5 and not any(_alive(start["pid"]) for start in _starts(folder))
    assert time.monotonic() - began >= 0.05 * (1 + 2 + 4 + 8)  # not at once again
    assert URL not in caplog.text and "secret" not in caplog.text and "TIM's own stream takes over" in caplog.text


def test_a_program_that_ended_is_started_again_and_goes_on(folder: Path) -> None:
    _plan(folder, "exit", "exit", "store")
    seen: list = []

    async def run() -> None:
        receiver = _receiver(folder, Cursors(folder), seen)
        task = asyncio.create_task(receiver.run())
        await _until(lambda: len(_starts(folder)) == 3 and len({c.last_aggregate_trade_id for c in seen}) >= 3)
        await asyncio.sleep(0.3)
        assert not task.done() and len(_starts(folder)) == 3  # it stores: no further start
        receiver.stop()
        assert await asyncio.wait_for(task, 10) is None

    asyncio.run(run())
    assert not any(_alive(start["pid"]) for start in _starts(folder))


@pytest.mark.parametrize("mode", ["idle", "deaf"])
def test_a_program_that_stores_nothing_is_ended_before_python_takes_over(folder: Path, mode: str) -> None:
    """Also one that does not listen: it is killed. It is not started again."""
    _plan(folder, mode)
    seen: list = []
    began = time.monotonic()
    reason = asyncio.run(_receiver(folder, Cursors(folder), seen).run())
    assert reason == "no trade stored for 2 s"
    assert 2.0 <= time.monotonic() - began < 12
    (start,) = _starts(folder)
    assert not _alive(start["pid"])
    assert {c.last_aggregate_trade_id for c in seen} == {1000}  # the cursor was read and published all the while


def test_without_a_program_a_fresh_cursor_or_an_answer_nothing_is_started(folder: Path) -> None:
    _plan(folder, "store")
    cursors = Cursors(folder)
    nothing = "TIM_TRADE_RECEIVER does not name a program that can be run"
    assert asyncio.run(_receiver(folder, cursors, program=str(folder / "missing")).run()) == nothing
    assert asyncio.run(_receiver(folder, cursors, program="tim-receiver").run()) == nothing  # not found through any PATH
    (folder / "plain").write_text("not a program")
    assert asyncio.run(_receiver(folder, cursors, program=str(folder / "plain")).run()) == nothing
    assert asyncio.run(_receiver(folder, cursors, program=str(folder)).run()) == nothing
    # A cursor from a longer outage is for Python's catch-up and the gap filler.
    cursors.older = rust_receiver.MAX_BEHIND_SECONDS + 30
    assert asyncio.run(_receiver(folder, cursors).run()).startswith("the cursor is 33")
    cursors.older = rust_receiver.MAX_BEHIND_SECONDS - 30
    cursors.answers = False  # asked again a few times, then given up: Python's own stream will say more
    assert asyncio.run(_receiver(folder, cursors).run()) == "the cursor cannot be read, last end: never started"
    cursors.answers = True
    (folder / "cursor").unlink()
    assert asyncio.run(_receiver(folder, cursors).run()) == "no durable cursor to continue from"
    assert _starts(folder) == []


def test_a_program_that_ended_is_started_again_although_the_cursor_cannot_be_read_for_a_moment(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The database that made the program end is likely the reason the cursor cannot be read either. It is asked again."""
    monkeypatch.setattr(rust_receiver, "CURSOR_TRIES", 200)
    _plan(folder, "exit", "store")
    cursors, seen = Cursors(folder), []

    async def run() -> None:
        receiver = _receiver(folder, cursors, seen)
        cursors.answers = False
        task = asyncio.create_task(receiver.run())
        await asyncio.sleep(0.5)
        assert not task.done() and _starts(folder) == []  # no start without knowing how old the cursor is
        cursors.answers = True
        await _until(lambda: len(_starts(folder)) == 1)
        cursors.answers = False
        await asyncio.sleep(0.5)
        assert not task.done() and len(_starts(folder)) == 1
        cursors.answers = True
        await _until(lambda: len(_starts(folder)) == 2 and len({c.last_aggregate_trade_id for c in seen}) >= 3)
        receiver.stop()
        assert await asyncio.wait_for(task, 10) is None

    asyncio.run(run())
    assert not any(_alive(start["pid"]) for start in _starts(folder))


def test_a_stop_while_the_next_start_waits_starts_nothing(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rust_receiver, "RESTART_PAUSE_SECONDS", 30.0)
    _plan(folder, "exit")

    async def run() -> None:
        receiver = _receiver(folder, Cursors(folder))
        task = asyncio.create_task(receiver.run())
        await _until(lambda: len(_starts(folder)) == 1)
        await asyncio.sleep(0.3)
        receiver.stop()
        assert await asyncio.wait_for(task, 5) is None

    asyncio.run(run())
    assert len(_starts(folder)) == 1


@pytest.mark.parametrize("mode", ["store", "idle"])
def test_a_cursor_that_cannot_be_read_says_nothing_about_the_program(folder: Path, mode: str) -> None:
    """TIM's own pool may be busy while the program stores, and a Python that cannot reach the database would not store
    either: the program stays. That time does not count."""
    _plan(folder, mode)
    cursors, seen = Cursors(folder), []

    async def run() -> str | None:
        receiver = _receiver(folder, cursors, seen)
        task = asyncio.create_task(receiver.run())
        await _until(lambda: len(seen) >= 1)
        cursors.answers = False
        await asyncio.sleep(3 * rust_receiver.STALL_SECONDS)
        (start,) = _starts(folder)
        assert not task.done() and _alive(start["pid"])
        known = len(seen)
        cursors.answers = True
        if mode == "idle":  # that time does not count, then it is given up
            await asyncio.sleep(0.5 * rust_receiver.STALL_SECONDS)
            assert not task.done()
            return await asyncio.wait_for(task, 6)
        await _until(lambda: len({c.last_aggregate_trade_id for c in seen[known:]}) >= 3)
        await asyncio.sleep(2 * rust_receiver.STALL_SECONDS)
        assert not task.done() and len(_starts(folder)) == 1
        receiver.stop()
        return await asyncio.wait_for(task, 10)

    assert asyncio.run(run()) == ("no trade stored for 2 s" if mode == "idle" else None)
    assert not _alive(_starts(folder)[0]["pid"])


def test_single_unread_cursors_do_not_keep_a_program_that_stands_still(folder: Path) -> None:
    """Every third cursor is not read: the cursor that is read never moves, so the program is given up all the same."""
    _plan(folder, "idle")
    cursors, asked = Cursors(folder), 0
    read = cursors.get_cursor

    async def sometimes(symbol: str) -> CursorState | None:
        nonlocal asked
        asked += 1
        if asked > 1 and asked % 3 == 0:
            raise ConnectionError("no database")
        return await read(symbol)

    cursors.get_cursor = sometimes
    assert asyncio.run(asyncio.wait_for(_receiver(folder, cursors).run(), 15)) == "no trade stored for 2 s"


def test_the_way_back_opens_after_a_calm_time_without_a_break(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every single disturbance starts the time anew: an open gap, an old trade, no program."""
    monkeypatch.setattr(rust_receiver, "RETURN_AFTER_SECONDS", 0.5)
    monkeypatch.setattr(rust_receiver, "FRESH_SECONDS", 5.0)
    cursors, program = Cursors(folder), folder / "tim-receiver"
    receiver = _receiver(folder, cursors)

    async def disturbed(disturb, calm_again) -> None:
        task = asyncio.create_task(receiver.wait_until_calm())
        await asyncio.sleep(0.3)
        disturb()
        await asyncio.sleep(0.8)
        assert not task.done()
        calm_again()
        os.utime(folder / "cursor")
        began = time.monotonic()
        assert await asyncio.wait_for(task, 5) is True
        assert time.monotonic() - began >= 0.4  # the calm before the disturbance does not count

    async def run() -> None:
        await disturbed(lambda: setattr(cursors, "state", "GAP_DETECTED"), lambda: setattr(cursors, "state", "NORMAL"))
        await disturbed(lambda: setattr(cursors, "late", 6.0), lambda: setattr(cursors, "late", 0.0))
        await disturbed(lambda: program.chmod(0o644), lambda: program.chmod(0o755))
        task = asyncio.create_task(receiver.wait_until_calm())
        await asyncio.sleep(0.2)
        receiver.stop()
        assert await asyncio.wait_for(task, 5) is False

    asyncio.run(run())
    assert _starts(folder) == []  # waiting starts nothing


def test_time_without_an_answer_does_not_count_as_calm_and_does_not_undo_it(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rust_receiver, "RETURN_AFTER_SECONDS", 1.0)
    cursors = Cursors(folder)

    async def run() -> None:
        began = time.monotonic()
        task = asyncio.create_task(_receiver(folder, cursors).wait_until_calm())
        await asyncio.sleep(0.6)
        cursors.answers = False
        await asyncio.sleep(1.2)
        assert not task.done()
        cursors.answers = True
        assert await asyncio.wait_for(task, 5) is True
        assert 2.1 <= time.monotonic() - began < 2.75  # 1.0 calm and 1.2 without an answer; anew it would be 2.8

    asyncio.run(run())


def test_what_holds_the_way_back_is_said_once_in_a_while(folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    cursors = Cursors(folder)
    cursors.state = "CATCHING_UP"

    async def run() -> None:
        receiver = _receiver(folder, cursors)
        task = asyncio.create_task(receiver.wait_until_calm())
        await asyncio.sleep(0.5)
        receiver.stop()
        await task

    with caplog.at_level("INFO"):
        asyncio.run(run())
    assert [r.getMessage() for r in caplog.records if "no way back yet" in r.getMessage()] == [
        "Rust trade receiver: no way back yet (open gap: CATCHING_UP)"]


def test_a_program_that_keeps_failing_waits_longer_for_its_next_return(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rust_receiver, "MAX_STARTS", 0)  # given up at once
    receiver = _receiver(folder, Cursors(folder))
    waits = []
    for _ in range(8):
        asyncio.run(receiver.run())
        waits.append(receiver._return_after / 60)
    assert waits == [10, 20, 40, 80, 120, 120, 120, 120]
    monkeypatch.setattr(rust_receiver, "POLL_SECONDS", 0.05)
    receiver._return_after = 0.6  # and it is this time that is waited for
    began = time.monotonic()
    assert asyncio.run(asyncio.wait_for(receiver.wait_until_calm(), 5)) is True
    assert 0.6 <= time.monotonic() - began < 5
    monkeypatch.setattr(rust_receiver, "STEADY_SECONDS", 0.0)  # it ran long enough this time
    asyncio.run(receiver.run())
    assert receiver._return_after == rust_receiver.RETURN_AFTER_SECONDS


class _Stream:
    """Runs until it is stopped, like BinanceTradeStream."""

    def __init__(self, events: list) -> None:
        self.events, self.stopped, self.error, self.last_writes = events, asyncio.Event(), None, 0

    async def run(self) -> None:
        self.events.append("python stream runs")
        if self.error is not None:
            raise self.error
        await self.stopped.wait()
        await asyncio.sleep(0.05)  # what it still has to finish
        self.events.append("python stream ended")

    def stop(self) -> None:
        self.events.append("python stream stopped")
        self.stopped.set()

    def finishing(self) -> bool:
        self.last_writes -= 1
        if self.last_writes >= 0:
            self.events.append("python still writes")
        return self.last_writes >= 0

    def reopen(self) -> None:
        self.events.append("python stream reopened")
        self.stopped.clear()


class _Receiver:
    """Gives up with the reasons in order. ``calm``: whether the trades are calm after each of them; None never ends."""

    def __init__(self, events: list, reasons: list[str | None], calm: list) -> None:
        self.events, self.reasons, self.calm, self.stopped = events, reasons, calm, asyncio.Event()

    async def run(self) -> str | None:
        self.events.append("rust receiver runs")
        await asyncio.sleep(0)
        self.events.append("rust receiver ended")
        return None if self.stopped.is_set() else self.reasons.pop(0)

    async def wait_until_calm(self) -> bool:
        await asyncio.sleep(0.05)
        calm = self.calm.pop(0)
        if isinstance(calm, Exception):
            raise calm
        if calm is None:
            await self.stopped.wait()
            return False
        return calm

    def stop(self) -> None:
        self.events.append("rust receiver stopped")
        self.stopped.set()


def _app(receiver: _Receiver | None, events: list) -> SimpleNamespace:
    state = SimpleNamespace(lock=threading.Lock(), system_health={})
    return SimpleNamespace(rust_receiver=receiver, stream=_Stream(events), dashboard_state=state, worker_stop=asyncio.Event(),
                           ingest_latency=SimpleNamespace(flush=lambda: None))


RUST = ["rust receiver runs", "rust receiver ended"]


def _run_and_stop(app: SimpleNamespace, until: int = 3) -> None:
    """_receive_trades until so many events have happened, then the stop of the runtime."""
    from main import TIMApplication

    async def run() -> None:
        task = asyncio.create_task(TIMApplication._receive_trades(app))
        await _until(lambda: len(app.stream.events) >= until)
        await asyncio.sleep(0.2)
        assert not task.done()
        TIMApplication.request_stop(app)
        await asyncio.wait_for(task, 5)

    asyncio.run(run())


def test_the_runtime_returns_to_the_rust_receiver_when_the_trades_are_calm() -> None:
    from main import TIMApplication

    events: list = []
    app = _app(_Receiver(events, ["no trade stored for 120 s", None], [True]), events)
    asyncio.run(TIMApplication._receive_trades(app))
    assert events == [*RUST, "python stream runs", "python stream stopped", "python stream ended", "python stream reopened", *RUST]
    assert app.dashboard_state.system_health == {"trade_receiver": "rust"}

    events.clear()  # a last write of Python that goes on holds the program back
    app = _app(_Receiver(events, ["one", None], [True]), events)
    app.stream.last_writes = 2
    asyncio.run(TIMApplication._receive_trades(app))
    assert events[4:-2] == ["python stream ended", "python still writes", "python still writes", "python stream reopened"]

    events.clear()  # a second time: Python begins again only after the program has ended
    app = _app(_Receiver(events, ["one", "two"], [True, None]), events)
    _run_and_stop(app, until=9)
    assert events[:9] == [*RUST, "python stream runs", "python stream stopped", "python stream ended", "python stream reopened",
                          *RUST, "python stream runs"]
    assert events[9:] == ["python stream stopped", "rust receiver stopped", "python stream ended"]
    assert app.dashboard_state.system_health == {"trade_receiver": "python (two)"}


def test_python_goes_on_when_its_last_write_does_not_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Neither two writers nor nobody: the program does not begin beside it, and the wait has a bound."""
    monkeypatch.setattr("main.LAST_WRITE_SECONDS", 0.25)
    events: list = []
    app = _app(_Receiver(events, ["one"], [True, None]), events)
    app.stream.last_writes = 10_000
    _run_and_stop(app, until=10)
    assert events.count("rust receiver runs") == 1 and events.count("python stream runs") == 2
    assert app.dashboard_state.system_health == {"trade_receiver": "python (one)"}


def test_a_stop_while_the_last_write_is_awaited_wins() -> None:
    from main import TIMApplication

    events: list = []
    app = _app(_Receiver(events, ["one"], [True]), events)
    app.stream.last_writes = 10_000

    async def run() -> None:
        task = asyncio.create_task(TIMApplication._receive_trades(app))
        await _until(lambda: "python still writes" in events)
        TIMApplication.request_stop(app)
        await asyncio.wait_for(task, 2)

    asyncio.run(run())
    assert events.count("python stream runs") == 1 and events.count("rust receiver runs") == 1


def test_a_stop_during_the_way_back_starts_no_receiver() -> None:
    from main import TIMApplication

    events: list = []
    app = _app(_Receiver(events, ["one"], [True]), events)

    async def run() -> None:
        task = asyncio.create_task(TIMApplication._receive_trades(app))
        await _until(lambda: "python stream stopped" in events)  # it is still finishing
        TIMApplication.request_stop(app)
        await asyncio.wait_for(task, 5)

    asyncio.run(run())
    assert events.count("rust receiver runs") == 1 and "python stream reopened" not in events


def test_python_goes_on_when_the_way_back_cannot_be_watched_and_its_own_error_is_not_hidden() -> None:
    from main import TIMApplication

    events: list = []
    app = _app(_Receiver(events, ["one"], [RuntimeError("broken")]), events)
    _run_and_stop(app)
    assert events == [*RUST, "python stream runs", "python stream stopped", "rust receiver stopped", "python stream ended"]

    events.clear()
    app = _app(_Receiver(events, ["one"], [None]), events)
    app.stream.error = ValueError("stream")
    with pytest.raises(ValueError, match="stream"):
        asyncio.run(asyncio.wait_for(TIMApplication._receive_trades(app), 5))


def test_the_runtime_lets_python_receive_only_after_the_rust_receiver_gave_up() -> None:
    from main import TIMApplication

    events: list = []
    app = _app(None, events)  # not switched on: Python's stream, and nothing is said about a receiver
    _run_and_stop(app, until=1)
    assert events == ["python stream runs", "python stream stopped", "python stream ended"]
    assert app.dashboard_state.system_health == {} and app.worker_stop.is_set()

    events.clear()
    app = _app(_Receiver(events, ["exit code 2"], [None]), events)
    _run_and_stop(app)
    assert events == [*RUST, "python stream runs", "python stream stopped", "rust receiver stopped", "python stream ended"]
    assert app.dashboard_state.system_health == {"trade_receiver": "python (exit code 2)"}

    events.clear()
    app = _app(_Receiver(events, [None], []), events)  # the stop was requested: nobody receives any more
    asyncio.run(TIMApplication._receive_trades(app))
    assert events == RUST
    assert app.dashboard_state.system_health == {"trade_receiver": "rust"}


def test_the_cursor_is_published_as_a_stored_trade_publishes_it() -> None:
    from main import TIMApplication

    app = _app(None, [])
    app._publish_trade_time = lambda cursor: TIMApplication._publish_trade_time(app, cursor)
    at = datetime(2026, 12, 25, 15, 0, 1, 250000, tzinfo=timezone.utc)
    TIMApplication._publish_cursor(app, CursorState("BINANCE", "SPOT", "BTCUSDT", "AGG_TRADE", 77, at, at, at, 1, "", "GAP_DETECTED", at))
    assert app.dashboard_state.system_health == {
        "cursor_trade_id": 77, "recovery_state": "GAP_DETECTED", "last_raw_persisted_at": "2026-12-25T15:00:01.250000+00:00",
        "last_trade_at": "2026-12-25T15:00:01.250000+00:00"}


def test_the_switch_is_one_variable_and_without_it_nothing_changes(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    for name, value in (("TIM_DATABASE_SECRET_PROVIDER", "url-env"), ("TIM_ALLOW_DATABASE_URL_ENV_FOR_TESTS", "true"),
                        ("TIM_RUNTIME_ENV", "test"), ("TIM_DURABLE_TEST_DATABASE_URL", URL)):
        monkeypatch.setenv(name, value)
    import main

    def build(**settings) -> main.TIMApplication:
        monkeypatch.setattr(main, "settings", replace(main.settings, dashboard_port=0, public_dashboard_enabled=False, **settings))
        app = main.TIMApplication()
        app.dashboard.server.server_close()
        return app

    monkeypatch.delenv("TIM_TRADE_RECEIVER", raising=False)
    assert build().rust_receiver is None
    monkeypatch.setenv("TIM_TRADE_RECEIVER", "")
    assert build().rust_receiver is None
    monkeypatch.setenv("TIM_TRADE_RECEIVER", "/somewhere/tim-receiver")
    app = build()
    receiver = app.rust_receiver
    assert (receiver.binary, receiver.symbol, receiver.database, receiver.database_url) == (
        Path("/somewhere/tim-receiver"), "BTCUSDT", main.settings.database_name, URL)
    assert receiver.store is app.durable_store and receiver.on_minute == app.ingest_latency.write
    # The program leaves gaps to the background gap filler. Where that one is off, the program stays off as well.
    with caplog.at_level(logging.WARNING, logger="tim"):
        assert build(gap_background_fill=False).rust_receiver is None
    assert "TIM_TRADE_RECEIVER ignored" in caplog.text
