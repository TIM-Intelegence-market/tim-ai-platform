"""TIM's live trades through the Rust receiver (tools/rust/receiver), started and watched from here (25.12.2026).

With ``TIM_TRADE_RECEIVER`` set to the built ``tim-receiver`` file the runtime starts that program in place of its own
stream client. The program reads Binance's public aggTrade stream and stores the trades in TIM's tables by the rules
of ``DurableIngestionStore``. Everything behind the raw trade stays Python: outbox worker, gap filler, candles.

The program is believed nothing it does not show. Once a second this module reads the durable cursor, and the cursor
alone says whether trades arrive. A cursor that cannot be read says nothing: TIM's own pool may be busy while the
program stores, so such a time does not count. A program that ends by itself is started again after a pause. When it cannot be started, keeps ending,
lets the cursor stand still or would begin too far behind, ``run`` returns the reason and the caller's own stream takes
over. Never both at once: ``run`` returns only after the program has ended and was collected.

Since 28.12.2026 the way back needs no restart of TIM: ``wait_until_calm`` watches the same cursor while Python receives.
Once it has shown fresh trades and no open gap without a break for a while, the caller ends its stream and calls ``run``
again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.data_ingestion.durable import CursorState, DurableIngestionStore

log = logging.getLogger(__name__)
ADDRESS = "TIM_ENGINE_DATABASE_URL"  # the only thing the program is given besides its arguments
STALL_SECONDS = 120.0  # no new trade stored for this long: the dashboard calls the stream stale at the same age
RESTART_PAUSE_SECONDS = 2.0  # before the first restart, twice as long before each further one
# An older cursor is a longer outage. Python's catch-up and the background gap filler are built for that; the program
# would fetch it all in order and overrun the outbox capacity.
MAX_BEHIND_SECONDS = 300.0
MAX_STARTS = 5  # within START_WINDOW_SECONDS, then Python takes over
START_WINDOW_SECONDS = 600.0
POLL_SECONDS = 1.0
CURSOR_SECONDS = 5.0  # one read of the cursor; a busy pool must not hold a stop back for long
END_SECONDS = 5.0  # between asking the program to end and killing it
CURSOR_TRIES = 6  # before a start: a database that does not answer is asked again, a second apart
# The way back from Python: so long the newest stored trade was young and no gap was open, without a break.
RETURN_AFTER_SECONDS = 600.0
FRESH_SECONDS = 15.0  # older than this at the exchange, the state of the trades is called late as well
# A program given up again before it ran this long waits twice as long the next time, up to the maximum: every change
# costs a short pause, and one that keeps failing must not cost it every ten minutes.
STEADY_SECONDS = 3600.0
RETURN_MAX_SECONDS = 2 * 3600.0
SAY_SECONDS = 600.0  # what holds the way back goes into the log at most this often
_NO_ANSWER = object()


class RustReceiver:
    def __init__(self, binary: str, symbol: str, database: str, database_url: str, store: DurableIngestionStore,
                 on_cursor: Callable[[CursorState], None], on_minute: Callable[[dict[str, Any]], None]) -> None:
        """``database`` is the exact name of TIM's database: the program refuses any other one that is no test
        database. ``database_url`` reaches the program through its environment only, never through its arguments.
        ``on_cursor`` gets the durable cursor once a second, ``on_minute`` the program's latency line of a minute."""
        self.binary = Path(binary)
        self.symbol = symbol.upper()
        self.database = database
        self.database_url = database_url
        self.store = store
        self.on_cursor = on_cursor
        self.on_minute = on_minute
        self._stop = asyncio.Event()
        self._starts: deque[float] = deque()
        self._return_after: float | None = None  # not given up yet

    def stop(self) -> None:
        """Request shutdown; run() ends the program and returns None."""
        self._stop.set()

    async def run(self) -> str | None:
        """Keep the program running until stop() (None) or until Python has to take over (the reason)."""
        began = time.monotonic()
        try:
            reason = await self._run()
        except Exception as error:  # noqa: BLE001 - whatever fails here, the trades go on through Python
            log.exception("Rust trade receiver: the supervision failed")
            reason = f"supervision failed: {type(error).__name__}"
        if reason is not None:
            if self._return_after is None or time.monotonic() - began >= STEADY_SECONDS:
                self._return_after = RETURN_AFTER_SECONDS
            else:
                self._return_after = min(2 * self._return_after, RETURN_MAX_SECONDS)
            log.warning("Rust trade receiver given up (%s); TIM's own stream takes over, the way back opens after %.0f calm "
                        "minutes", reason, self._return_after / 60)
        return reason

    async def wait_until_calm(self) -> bool:
        """While Python receives: True once run() may be called again, False after stop().

        Calm is a program that can be run, a cursor that can be read, no open gap (``NORMAL``) and a newest trade that is
        young at the exchange. Anything else starts the time anew. A cursor without an answer says nothing, as in _watch:
        such a time does not count."""
        calm_for, before, said = 0.0, None, None
        while not await self._stopped_within(POLL_SECONDS):
            asked = time.monotonic()
            cursor = await self._cursor()
            if cursor is _NO_ANSWER:
                before = None
                continue
            against = self._not_calm(cursor)
            if against is None:
                calm_for += 0.0 if before is None else asked - before
                before = asked
                if calm_for >= (self._return_after or RETURN_AFTER_SECONDS):
                    return True
                continue
            calm_for, before = 0.0, None
            if said is None or asked - said >= SAY_SECONDS:  # a gap nobody can fill holds the way back for good
                said = asked
                log.info("Rust trade receiver: no way back yet (%s)", against)
        return False

    def _not_calm(self, cursor: Any) -> str | None:
        if not self._runnable():
            return "the program cannot be run"
        if cursor is None or cursor.last_trade_time is None:
            return "no durable cursor"
        if cursor.recovery_state != "NORMAL":
            return f"open gap: {cursor.recovery_state}"
        age = (datetime.now(timezone.utc) - cursor.last_trade_time).total_seconds()
        return f"the newest trade is {age:.0f} s old" if age > FRESH_SECONDS else None

    def _runnable(self) -> bool:
        return self.binary.is_absolute() and self.binary.is_file() and os.access(self.binary, os.X_OK)

    async def _run(self) -> str | None:
        ended = None
        while not self._stop.is_set():
            now = time.monotonic()
            while self._starts and now - self._starts[0] > START_WINDOW_SECONDS:
                self._starts.popleft()
            # Not at once again: a database that was away for a moment is back after the pause.
            if ended is not None and await self._stopped_within(RESTART_PAUSE_SECONDS * 2 ** max(0, len(self._starts) - 1)):
                break
            refused = await self._refused(ended or "never started")
            if refused is not None:
                return refused
            if self._stop.is_set():
                break
            self._starts.append(time.monotonic())
            try:
                process = await asyncio.create_subprocess_exec(
                    str(self.binary), f"symbol={self.symbol}", "store=postgres", f"database={self.database}", "service=1",
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, env={ADDRESS: self.database_url})
            except OSError as error:
                return f"the program does not start: {type(error).__name__}"
            log.info("Rust trade receiver started (pid %s)", process.pid)
            lines = asyncio.create_task(self._lines(process.stdout), name="tim-rust-receiver-lines")
            try:
                ended, stalled = await self._watch(process)
            finally:
                await self._end(process)
                await asyncio.wait({lines}, timeout=END_SECONDS)  # its last line, written while it ended
                lines.cancel()
            if stalled:
                return ended  # it ran and stored nothing: starting it again would only cost more time
            if not self._stop.is_set():
                log.warning("Rust trade receiver ended (%s)", ended)
        return None

    async def _stopped_within(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        except TimeoutError:
            pass
        return self._stop.is_set()

    async def _refused(self, ended: str) -> str | None:
        """Why the program is not started (again); None when it may be."""
        if not self._runnable():
            return "TIM_TRADE_RECEIVER does not name a program that can be run"
        if len(self._starts) >= MAX_STARTS:
            return f"{MAX_STARTS} starts within {START_WINDOW_SECONDS:.0f} s, last end: {ended}"
        for _ in range(CURSOR_TRIES):
            cursor = await self._cursor()
            if cursor is not _NO_ANSWER or await self._stopped_within(POLL_SECONDS):
                break
        if cursor is _NO_ANSWER:
            return None if self._stop.is_set() else f"the cursor cannot be read, last end: {ended}"
        if cursor is None or cursor.last_aggregate_trade_id is None or cursor.last_persisted_at is None:
            return "no durable cursor to continue from"
        behind = (datetime.now(timezone.utc) - cursor.last_persisted_at).total_seconds()
        if behind > MAX_BEHIND_SECONDS:
            return f"the cursor is {behind:.0f} s old, last end: {ended}"
        return None

    async def _cursor(self) -> Any:
        """The cursor, None where there is none, _NO_ANSWER without an answer."""
        try:
            async with asyncio.timeout(CURSOR_SECONDS):
                return await self.store.get_cursor(self.symbol)
        except Exception as error:  # noqa: BLE001 - asked again a second later
            log.debug("Rust trade receiver: cursor not read (%s)", type(error).__name__)
            return _NO_ANSWER

    async def _watch(self, process: asyncio.subprocess.Process) -> tuple[str, bool]:
        """Until the program has ended, stop() was called or its cursor stands still: what happened, and whether it
        was the cursor."""
        moved, last_id, blind_since = time.monotonic(), None, None
        ended = asyncio.create_task(process.wait())
        stopped = asyncio.create_task(self._stop.wait())
        try:
            while True:
                done, _ = await asyncio.wait({ended, stopped}, timeout=POLL_SECONDS, return_when=asyncio.FIRST_COMPLETED)
                if stopped in done:
                    return "stop requested", False
                if ended in done:
                    return f"exit code {process.returncode}", False
                asked = time.monotonic()
                cursor = await self._cursor()
                if cursor is _NO_ANSWER or cursor is None:
                    blind_since = asked if blind_since is None else blind_since
                    continue  # nothing seen, nothing judged: handing over to a Python that cannot reach it would not help
                self.on_cursor(cursor)
                if blind_since is not None:
                    # The time without an answer does not count, it was cut off as well. The time before it does: single
                    # unread cursors must not keep a program that stands still.
                    moved, blind_since = moved + time.monotonic() - blind_since, None
                if cursor.last_aggregate_trade_id != last_id:
                    moved, last_id = time.monotonic(), cursor.last_aggregate_trade_id
                elif time.monotonic() - moved > STALL_SECONDS:
                    return f"no trade stored for {STALL_SECONDS:.0f} s", True
        finally:
            ended.cancel()
            stopped.cancel()

    @staticmethod
    async def _end(process: asyncio.subprocess.Process) -> None:
        """The program is gone when this returns: nobody else may store trades before that."""
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(process.wait(), END_SECONDS)
            except TimeoutError:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        await process.wait()

    async def _lines(self, stream: asyncio.StreamReader) -> None:
        """The program's line of each minute goes where Python's own latency lines go."""
        try:
            async for raw in stream:
                try:
                    line = json.loads(raw)
                except ValueError:
                    line = None
                if isinstance(line, dict) and line.get("writer") == "rust" and isinstance(line.get("minute"), int):
                    # The program does not count these two and writes a constant 0. Null says so: not measured.
                    self.on_minute({**line, "failed_trades": None, "duplicate_trades": None})
                else:
                    log.warning("Rust trade receiver: unexpected output ignored")
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the measurement never stops the ingestion
            log.warning("Rust trade receiver: latency lines no longer read (%s)", type(error).__name__)
