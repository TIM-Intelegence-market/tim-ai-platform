"""Public Bitunix recorder (shadow, no API key): trades + top-of-book for BTCUSDT and friends.

Bitunix has no public REST endpoint for historic trades, so a Bitunix footprint can only come from recording the
public WebSocket ``trade`` channel ourselves. Each message is stored unchanged with the local receive time
(processing time) next to the exchange time (event time), one gzip JSONL segment per UTC day, symbol and run:
``<root>/<symbol>/<YYYY-MM-DD>.<run_start_ms>.jsonl.gz``. A run never appends to another run's file, so a hard
kill can only cut the tail of its own segment; :func:`read_segment` reads every segment up to such a cut.

Safety and health (review PR #226):
- Only symbols from the subscribed allowlist are written, and every target path must resolve inside ``root``.
  A message with any other symbol is dropped and counted (``rejected``).
- Network errors reconnect with backoff. Storage errors (disk full, permissions, a broken file) are fatal: the
  recorder writes ``status: "failed"`` if it still can and exits non-zero, so a supervisor (launchd) restarts it
  and the gap is visible instead of silently losing data. Below ``min_free_bytes`` free space it stops the same way.
- ``<root>/status.json`` is rewritten at every flush: last receive time, counts, gaps, free bytes. On start the
  recorder reads it and writes a ``gap`` row from the last receive time, so restarts leave a marked hole.

Known limits (docs 11.11.2026): trade ``t`` has second resolution only, no trade id; side ``s`` is the taker side;
at most 5 messages per second may be sent to the server (pings + subscriptions), 300 channels per connection.

    python -m src.research_lab.bitunix record --root ~/TIM-research/bitunix [--symbols BTCUSDT,ETHUSDT,SOLUSDT]
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import shutil
import time
import zlib
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path

from src.research_lab import logline

PUBLIC_WS = "wss://fapi.bitunix.com/public/"
CHANNELS = ("trade", "depth_book1")
# Bitunix public depth channels (docs 11.11.2026: 1, 5 or 15 levels, full snapshot per message). Uzi 17.11.2026
# "go Orderbuch": deeper book on request (``--channels trade,depth_book1,depth_book15``); the default stays as it was.
ALLOWED_CHANNELS = ("trade", "depth_book1", "depth_book5", "depth_book15")
PING_SECONDS = 20.0
# P37 / P21-1-03: an open connection without data for this long is a stall. trade and depth_book1 of BTC, ETH and SOL
# push several messages a second (P35-A: about 263 000 depth_book1 rows a day per symbol, one every ~0.3 s), so two
# minutes of silence is a dead feed, not a quiet market; long enough not to cut a feed that hiccups for a few seconds.
STALL_SECONDS = 120.0


def _log_now() -> datetime:
    """Wall-clock time for log lines only (tests replace it); never the recorder clock."""
    return datetime.now(timezone.utc)
MIN_FREE_BYTES = 2 * 1024**3
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}$")


class StorageError(RuntimeError):
    """Local write problem. Never retried as if it were a network error."""


def validate_symbols(symbols: Iterable[str]) -> tuple[str, ...]:
    out = tuple(symbols)
    if not out:
        raise ValueError("at least one symbol")
    for s in out:
        if not _SYMBOL_RE.fullmatch(s):
            raise ValueError(f"invalid symbol {s!r}")
    return out


def validate_channels(channels: Iterable[str]) -> tuple[str, ...]:
    out = tuple(dict.fromkeys(channels))
    if not out:
        raise ValueError("at least one channel")
    for c in out:
        if c not in ALLOWED_CHANNELS:
            raise ValueError(f"unknown channel {c!r} (allowed: {', '.join(ALLOWED_CHANNELS)})")
    return out


def subscribe_message(symbols: Iterable[str], channels: Iterable[str] = CHANNELS) -> dict:
    return {"op": "subscribe", "args": [{"symbol": s, "ch": c} for s in symbols for c in channels]}


def day_path(root: Path, symbol: str, ts_ms: int, run_id: int) -> Path:
    day = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    return root / symbol / f"{day}.{run_id}.jsonl.gz"


def read_segment(path: Path) -> tuple[list[dict], bool]:
    """All complete JSON rows of one segment and whether the file ended cleanly.

    Tolerates a cut tail (hard kill, power loss): rows up to the last flush are returned, ``complete`` is False.
    """
    data = path.read_bytes()
    out = bytearray()
    complete = True
    while data:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            out += d.decompress(data)
        except zlib.error:
            complete = False
            break
        if not d.eof:
            complete = False
            break
        data = d.unused_data
    rows = []
    lines = bytes(out).split(b"\n")
    if lines and lines[-1]:
        complete = False  # half-written last line
    for line in lines[:-1]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            complete = False
    return rows, complete


class DayWriter:
    """Append-only gzip writer, one open file per allowed symbol, rolled at UTC midnight."""

    def __init__(self, root: Path, symbols: Iterable[str], run_id: int = 0) -> None:
        self.root = root.resolve()
        self.run_id = run_id
        self.allowed = frozenset(validate_symbols(symbols))
        self._open: dict[str, tuple[Path, gzip.GzipFile]] = {}

    def write(self, symbol: str, row: dict, recv_ms: int) -> None:
        if symbol not in self.allowed:
            raise ValueError(f"symbol {symbol!r} not in allowlist")
        path = day_path(self.root, symbol, recv_ms, self.run_id)
        if not path.resolve().is_relative_to(self.root):
            raise ValueError(f"path {path} leaves {self.root}")
        try:
            current = self._open.get(symbol)
            if current is None or current[0] != path:
                if current is not None:
                    current[1].close()
                path.parent.mkdir(parents=True, exist_ok=True)
                current = (path, gzip.open(path, "xb"))  # noqa: SIM115 - long-lived, closed in close()
                self._open[symbol] = current
            current[1].write((json.dumps(row, separators=(",", ":")) + "\n").encode())
        except (OSError, zlib.error, EOFError) as exc:
            raise StorageError(f"write {path}: {exc}") from exc

    def flush(self) -> None:
        try:
            for _, fh in self._open.values():
                fh.flush()
        except (OSError, zlib.error) as exc:
            raise StorageError(f"flush: {exc}") from exc

    def close(self) -> None:
        errors = []
        for _, fh in self._open.values():
            try:
                fh.close()
            except (OSError, zlib.error) as exc:
                errors.append(str(exc))
        self._open.clear()
        if errors:
            raise StorageError("close: " + "; ".join(errors))


def handle(raw: str | bytes, writer: DayWriter, recv_ms: int, channels: Iterable[str] = CHANNELS) -> str | None:
    """Store one server message. Returns the channel, ``"rejected"`` for a foreign symbol, None for control."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(msg, dict):
        return None
    ch = msg.get("ch")
    symbol = msg.get("symbol")
    if ch not in channels:
        return None
    if not isinstance(symbol, str) or symbol not in writer.allowed:
        return "rejected"
    writer.write(symbol, {"kind": ch, "recv_ms": recv_ms, "msg": msg}, recv_ms)
    return ch


class StalledConnection(ConnectionError):
    """The connection is open but no data came for longer than the stall limit: close it and reconnect."""


class StallGuard:
    """Data age of one connection (P37). Fed with times the recorder reads anyway, so it never calls the clock itself.

    ``data(t)`` on every data message, ``check(now)`` once per receive round. Control frames (pong, subscribe
    answers) are not data: a feed that only answers pings is still a dead feed.
    """

    def __init__(self, limit: float, start: float) -> None:
        self.limit, self.last = float(limit), start

    def data(self, t: float) -> None:
        self.last = t

    def remaining(self, now: float) -> float:
        return self.last + self.limit - now

    def check(self, now: float) -> None:
        silent = now - self.last
        if silent > self.limit:
            raise StalledConnection(f"no data for {silent:.0f} s (limit {self.limit:.0f} s)")


class StallGap:
    """The gap a stall opens (P37-R2). It is written only with the first accepted data message after the reconnect,
    so ``to_ms`` is the time data really came back. Further stalls or drops before that keep this one gap and its
    start (the last payload before the first stall): a dead feed over several reconnects is one gap, not several.
    """

    def __init__(self) -> None:
        self.from_ms: int | None = None

    def open(self, from_ms: int | None) -> None:
        if self.from_ms is None:
            self.from_ms = from_ms

    def close(self, to_ms: int) -> dict | None:
        """The gap row to write now, or None when no stall gap is open."""
        if self.from_ms is None:
            return None
        row = {"kind": "gap", "from_ms": self.from_ms, "to_ms": to_ms, "reason": "stall"}
        self.from_ms = None
        return row


class WriteHook:
    """A writer for ``handle``: calls ``before(recv_ms)`` right before every data row it stores, then stores it."""

    def __init__(self, writer, before: Callable[[int], None]) -> None:
        self._writer, self._before = writer, before

    def __getattr__(self, name: str):
        return getattr(self._writer, name)

    def write(self, symbol: str, row: dict, now_ms: int) -> None:
        self._before(row["recv_ms"])
        self._writer.write(symbol, row, now_ms)


class Status:
    """``<root>/status.json``: heartbeat for a supervisor and the restart-gap anchor."""

    def __init__(self, root: Path) -> None:
        self.path = root / "status.json"

    def load_last_recv_ms(self) -> int | None:
        try:
            value = json.loads(self.path.read_text()).get("last_recv_ms")
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise StorageError(f"status unreadable: {exc}") from exc
        return int(value) if isinstance(value, int) else None

    def write(self, state: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(state, separators=(",", ":")))
            os.replace(tmp, self.path)
        except OSError as exc:
            raise StorageError(f"status write: {exc}") from exc


def free_bytes(root: Path) -> int:
    return shutil.disk_usage(root).free


async def record(
    root: Path, symbols: list[str], *, stop_after: float | None = None, connect: Callable | None = None,
    clock: Callable[[], float] = time.time, min_free_bytes: int = MIN_FREE_BYTES,
    disk_free: Callable[[Path], int] = free_bytes, channels: Iterable[str] = CHANNELS,
) -> dict[str, int]:
    """Record until cancelled (or ``stop_after`` seconds). Network errors reconnect; StorageError propagates."""
    if connect is None:
        import websockets

        connect = websockets.connect
    symbols = list(validate_symbols(symbols))
    channels = validate_channels(channels)
    root.mkdir(parents=True, exist_ok=True)
    status = Status(root)
    writer = DayWriter(root, symbols, run_id=int(clock() * 1000))
    counts = {c: 0 for c in channels} | {"rejected": 0, "gaps": 0, "gaps_by_symbol": {s: 0 for s in symbols}, "reconnects": 0}
    started = clock()
    backoff = 1.0
    last_ok_ms = status.load_last_recv_ms()  # restart gap from the previous run
    stall_gap = StallGap()  # open from a stall until the first accepted data message after it

    def close_stall_gap(recv_ms: int) -> None:
        row = stall_gap.close(recv_ms)
        if row is not None:
            counts["gaps"] += 1
            for s in symbols:
                writer.write(s, dict(row), recv_ms)
                counts["gaps_by_symbol"][s] += 1

    hooked = WriteHook(writer, close_stall_gap)

    def heartbeat(state: str) -> None:
        free = disk_free(root)
        counts_out = dict(counts)
        if counts["gaps"] == 0:
            counts_out.pop("gaps_by_symbol", None)
        status.write({"state": state, "pid": os.getpid(), "symbols": symbols, "channels": list(channels), "updated_ms": int(clock() * 1000),
                      "last_recv_ms": last_ok_ms, "free_bytes": free, "counts": counts_out})
        if free < min_free_bytes:
            raise StorageError(f"free space {free} below {min_free_bytes}")

    try:
        heartbeat("starting")
        while stop_after is None or clock() - started < stop_after:
            try:
                async with connect(PUBLIC_WS, ping_interval=None, max_size=2**22) as ws:
                    await ws.send(json.dumps(subscribe_message(symbols, channels)))
                    now_ms = int(clock() * 1000)
                    if last_ok_ms is not None and stall_gap.from_ms is None:  # an open stall gap keeps running
                        counts["gaps"] += 1
                        for s in symbols:
                            writer.write(s, {"kind": "gap", "from_ms": last_ok_ms, "to_ms": now_ms}, now_ms)
                            counts["gaps_by_symbol"][s] += 1
                    backoff = 1.0
                    next_ping = clock() + PING_SECONDS
                    guard = StallGuard(STALL_SECONDS, now_ms / 1000)
                    while stop_after is None or clock() - started < stop_after:
                        now = clock()
                        timeout = max(0.1, min(next_ping - now, guard.remaining(now)))
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        except asyncio.TimeoutError:
                            raw = None
                        if raw is not None:
                            recv_ms = int(clock() * 1000)
                            ch = handle(raw, hooked, recv_ms, channels)
                            if ch:
                                guard.data(recv_ms / 1000)
                                counts[ch] += 1
                                if ch != "rejected":
                                    last_ok_ms = recv_ms
                        now = clock()
                        guard.check(now)
                        if now >= next_ping:
                            await ws.send(json.dumps({"op": "ping", "ping": int(clock())}))
                            next_ping = clock() + PING_SECONDS
                            writer.flush()
                            heartbeat("running")
            except StorageError:
                raise
            except StalledConnection as exc:
                counts["stalls"] = counts.get("stalls", 0) + 1  # key only after the first stall: unchanged output before
                counts["reconnects"] += 1
                stall_gap.open(last_ok_ms)
                logline.emit(f"bitunix recorder: stall, reconnect: {exc}", _log_now())
            except Exception as exc:  # noqa: BLE001 - network side (ConnectionClosed, handshake, OSError); storage re-raised above
                counts["reconnects"] += 1
                logline.emit(f"bitunix recorder: reconnect after {type(exc).__name__}: {exc}", _log_now())
            if stop_after is not None and clock() - started >= stop_after:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
        writer.close()
        heartbeat("stopped")
    except StorageError as exc:
        try:
            counts_out = dict(counts)
            if counts["gaps"] == 0:
                counts_out.pop("gaps_by_symbol", None)
            status.write({"state": "failed", "error": str(exc), "updated_ms": int(clock() * 1000),
                          "last_recv_ms": last_ok_ms, "counts": counts_out})
        except StorageError:
            pass
        raise
    finally:
        try:
            writer.close()
        except StorageError:
            pass
    if counts["gaps"] == 0:
        counts = dict(counts)
        counts.pop("gaps_by_symbol", None)
    return counts
