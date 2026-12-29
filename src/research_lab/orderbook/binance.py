"""Binance USD-M perpetual order book recorder (public, no API key, no orders).

There is no free history of the full order book, so heatmap, iceberg or spoofing rules can only be studied on a
book we record ourselves from now on. This records the public diff-depth stream ``<symbol>@depth@100ms`` (every
change of every level, 100 ms batches) plus a REST snapshot (``/fapi/v1/depth``, ``snapshot_limit`` levels per side)
on every connect and every ``snapshot_every`` seconds. :mod:`.book` rebuilds the book from these rows with the
update-id chain Binance documents (first event ``U <= lastUpdateId <= u``, then ``pu`` = previous ``u``); a broken
chain waits for the next snapshot instead of guessing.

Storage, safety and health are the Bitunix recorder's (PR #226): one gzip JSONL segment per UTC day, symbol and run
(``<root>/<symbol>/<YYYY-MM-DD>.<run_start_ms>.jsonl.gz``), symbol allowlist, paths inside ``root``, storage
errors fatal (``status: failed``, non-zero exit), ``status.json`` heartbeat, a ``gap`` row on restart.
P38: two independent connections ("lines") to the same stream; :class:`ChainMerge` writes every update once by its
update id, and a ``gap`` row (``reason: "stall"`` when the dead air was a stall) only when the chain breaks on every
line.
Rows: ``{"kind": "depth", "recv_ms", "msg"}`` (the stream's ``data``), ``{"kind": "snapshot", "recv_ms", "msg"}``
and ``{"kind": "gap", "from_ms", "to_ms"}``.

    python -m src.research_lab.orderbook record --root ~/Documents/TIM/orderbook/binance [--symbols BTCUSDT] [--seconds 600]
    python -m src.research_lab.orderbook check --root ~/Documents/TIM/orderbook/binance --symbol BTCUSDT
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.request
from collections import deque
from datetime import datetime, timezone
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from src.research_lab.bitunix.recorder import (
    DayWriter,
    StallGuard,
    StalledConnection,
    Status,
    StorageError,
    free_bytes,
    validate_symbols,
)
from src.research_lab.orderbook.book import Book

WS_BASE = "wss://fstream.binance.com/stream?streams="
REST_DEPTH = "https://fapi.binance.com/fapi/v1/depth?symbol={symbol}&limit={limit}"
SNAPSHOT_LIMITS = (5, 10, 20, 50, 100, 500, 1000)
SNAPSHOT_EVERY = 600.0   # seconds; weight 20 per 1000-level snapshot, far below the 2400/min limit
# After a gap the book needs a snapshot the next update fits to (``U <= lastUpdateId``). A snapshot that arrives behind
# the stream does not fit; the next one is then asked for after these seconds (doubling up to the maximum) instead of
# after SNAPSHOT_EVERY (PS5 28.12.2026: eight misses in a row, 80 min without a usable book).
RESYNC_RETRY_SECONDS = 2.0
RESYNC_RETRY_MAX_SECONDS = 60.0
# Two rounds of snapshots start at least this long apart per symbol (and never closer than RESYNC_RETRY_SECONDS):
# weight 20 each, so at most 1200 of the 2400 per minute, however often the chain breaks.
SNAPSHOT_SPACING_PER_SYMBOL = 1.0
FLUSH_EVERY = 5.0
# P37 / P21-1-03: depth@100ms pushes about every 100 ms for BTCUSDT (P35-B: ~847 000 updates a day, one every ~0.1 s);
# 60 s without a single update is a dead feed. Wide enough for a short exchange hiccup, short against a 24 h day.
STALL_SECONDS = 60.0
MIN_FREE_BYTES = 5 * 1024**3
# P38: two independent connections ("lines") to the same stream; a hang or drop of one is carried by the other.
# Both lines use the one endpoint this recorder has always used (a second endpoint only if officially documented).
LINES = ("A", "B")
LINE_STAGGER_SECONDS = 5.0   # line B connects this much later, and no line reconnects within this time of the other
# An update ahead of the chain (pu != last written u) waits this long for the other line to deliver the missing ones
# before it counts as a real break on both lines (gap row). Lines differ by milliseconds, a reconnect by more.
HOLD_MS = 1000
# P39: as long as another connected line has not reached the held number yet, it may still deliver the missing ones
# (live 07./08.12.: a line ran 3 s and once 22.3 s behind the exchange before its keepalive timeout dropped it). The
# hold then lasts up to HOLD_MAX_MS: above the 22.3 s seen, below the 60 s stall limit (a silent line is cut by its
# guard anyway). P42-R2: a late line now keeps its connection up to PING_TIMEOUT (60 s); a hold of 30 s would break
# the chain while that line still delivers. 55 s: as long as possible, still below the 60 s of keepalive and stall
# guard, so a line the guard cuts never leaves a hold waiting for it. Price: up to 55 s delay in file and live reader.
HOLD_MAX_MS = 55_000
MAX_HELD = 2_000   # held updates per symbol (about 200 s of BTCUSDT at ~10 per second); beyond that: break at once
# P42 (P40: a line 22 s behind was dropped by websockets' keepalive, ping_timeout default 20 s, max_queue default 16):
# a late line keeps its connection up to PING_TIMEOUT. The pong is read only while websockets reads the socket, and it
# stops reading once MAX_QUEUE messages wait unread; so the queue must hold 60 s of backlog: ~10 updates/s per symbol
# (100 ms stream), 4096 = 60 s for up to 6 symbols. Memory: ~2.7 kB per BTCUSDT message (P40) -> about 11 MB per line
# at worst. A dead line is still cut by the 60 s stall guard; the timeout stays at that level.
PING_INTERVAL = 20.0
PING_TIMEOUT = 60.0
MAX_QUEUE = 4096
# P42: how late the event loop wakes (a 1 s timer), max per minute over the last LOOP_MINUTES minutes, in status.json:
# on the next break it shows whether the loop, the process or the connection stalled.
LOOP_WATCH_SECONDS = 1.0
LOOP_MINUTES = 60


def stream_url(symbols: Iterable[str]) -> str:
    return WS_BASE + "/".join(f"{s.lower()}@depth@100ms" for s in symbols)


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")


def fetch_snapshot(symbol: str, limit: int = 1000, timeout: float = 10.0) -> dict:
    """REST depth snapshot (public). Network errors propagate to the caller, which retries later."""
    with urllib.request.urlopen(REST_DEPTH.format(symbol=symbol, limit=limit), timeout=timeout) as resp:  # noqa: S310 - fixed https host
        return json.loads(resp.read())


def parse(raw: str | bytes) -> dict | None:
    """The ``data`` of a combined-stream depth update, or None for anything else (subscribe answers, other events)."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    data = msg.get("data") if isinstance(msg, dict) else None
    if not isinstance(data, dict) or data.get("e") != "depthUpdate":
        return None
    return data


class LoopLag:
    """Event loop lateness: the highest since start and the highest per wall-clock minute (last ``minutes``)."""

    def __init__(self, minutes: int = LOOP_MINUTES, recent_ms: int = 60_000) -> None:
        self.minutes, self.max_ms, self._per = minutes, 0, {}
        self.recent_ms = recent_ms
        self._recent: deque[tuple[int, int]] = deque()   # (wall_ms, lag_ms) of the last ``recent_ms``

    def recent_max(self, now_ms: int) -> int:
        """Highest lag of the last ``recent_ms`` before ``now_ms`` (P42-R2: kept in the gap row and the log)."""
        return max((lag for wall, lag in self._recent if wall >= now_ms - self.recent_ms), default=0)

    def add(self, lag_ms: int, wall_ms: int) -> None:
        lag_ms = max(0, int(lag_ms))
        self._recent.append((wall_ms, lag_ms))
        while self._recent and self._recent[0][0] < wall_ms - self.recent_ms:
            self._recent.popleft()
        minute = wall_ms // 60_000 * 60_000
        self._per[minute] = max(lag_ms, self._per.get(minute, 0))
        for old in sorted(self._per)[:-self.minutes]:
            del self._per[old]
        self.max_ms = max(self.max_ms, lag_ms)

    def per_minute(self) -> list[list[int]]:
        return [[m, v] for m, v in sorted(self._per.items())]


def watch_loop(lag: LoopLag, clock: Callable[[], float] = time.time,
               interval: float = LOOP_WATCH_SECONDS) -> asyncio.TimerHandle:
    """Wake every ``interval`` seconds on the running loop and record how late it woke (loop time, not ``clock``,
    so a test's fake clock or patched sleep does not count). Returns a handle whose ``cancel`` stops the watch."""
    loop = asyncio.get_running_loop()
    holder: list[asyncio.TimerHandle] = []

    class _Handle:
        def cancel(self) -> None:
            holder[0].cancel()

    def tick(due: float) -> None:
        now = loop.time()
        lag.add(int((now - due) * 1000), int(clock() * 1000))
        holder[0] = loop.call_at(now + interval, tick, now + interval)

    holder.append(loop.call_at(loop.time() + interval, tick, loop.time() + interval))
    return _Handle()  # type: ignore[return-value]


class ChainMerge:
    """Writes each depth update of several lines exactly once, in update-id order, per symbol (P38, P39).

    Key is Binance's update id: an update is written when its ``pu`` is the last written ``u`` of its symbol (or it is
    the first one). An update another line already wrote (``u`` <= last written ``u``) is dropped (``dup_dropped``).
    An update ahead of the chain is held: the other line may still deliver the missing ones. It waits at least
    ``hold_ms``, and longer, up to ``hold_max_ms``, while another connected line has not reached its number (a line
    that is only late). The hold ends early when no other line is connected or the other line passed the number
    without the missing ones (lost on every line). Then one ``gap`` row (from the last written update; it never ends
    before it starts), then the held updates in order. The order book reader resets on that row and waits for the next
    snapshot, as it always did on a broken chain. A repeat on the line that wrote the last update is kept as before
    (one line never repeats an id; the book drops old events itself).
    """

    def __init__(self, write: Callable[[str, dict, int], None], hold_ms: int = HOLD_MS,
                 hold_max_ms: int = HOLD_MAX_MS, max_held: int = MAX_HELD) -> None:
        self.write, self.hold_ms, self.hold_max_ms, self.max_held = write, hold_ms, hold_max_ms, max_held
        self.last_u: dict[str, int] = {}
        self.last_line: dict[str, str] = {}
        self.last_ms: dict[str, int] = {}
        self.held: dict[str, list[tuple[int, int, str, int, dict]]] = {}
        self.connected: set[str] = set()
        self.seen: dict[tuple[str, str], int] = {}   # (line, symbol) -> highest update id received on that line
        self.dup_dropped = 0
        self.written = 0
        self.gaps = 0
        self.gaps_by_reason: dict[str, int] = {}
        self.held_max_ms = 0
        self.stall_since_write = False   # set by the recorder: the dead air before a break was a stall
        self.on_gap: Callable[[str, int], None] | None = None
        # P42: the last u per (line, symbol) on the current connection, and held ids whose own line jumped over a
        # hole on a live connection (TCP loses nothing: the exchange did not send them; L3 08.12. 05:05:03)
        self.conn_last: dict[tuple[str, str], int] = {}
        self.line_jumps: dict[str, set[int]] = {}
        self.exchange_gaps = 0
        self.health: Callable[[], dict] | None = None   # P42-R2: loop and line lag at the moment of a gap

    def _reset_line(self, line: str) -> None:
        for key in [k for k in self.conn_last if k[0] == line]:
            del self.conn_last[key]

    def line_up(self, line: str) -> None:
        self.connected.add(line)
        self._reset_line(line)

    def line_down(self, line: str) -> None:
        self.connected.discard(line)
        self._reset_line(line)

    def held_count(self) -> int:
        return sum(len(h) for h in self.held.values())

    def _put(self, symbol: str, data: dict, line: str, recv_ms: int) -> None:
        self.write(symbol, {"kind": "depth", "recv_ms": recv_ms, "msg": data}, recv_ms)
        u = data.get("u")
        if isinstance(u, int):
            self.last_u[symbol] = max(u, self.last_u.get(symbol, u))
        self.last_line[symbol], self.last_ms[symbol] = line, recv_ms
        self.written += 1
        self.stall_since_write = False

    def _drain(self, symbol: str, now_ms: int) -> None:
        held = self.held.get(symbol)
        while held:
            u, pu, line, recv_ms, data = held[0]
            if u <= self.last_u[symbol]:
                held.pop(0)
                self.line_jumps.get(symbol, set()).discard(u)
                self.dup_dropped += 1
            elif pu == self.last_u[symbol]:
                held.pop(0)
                self.line_jumps.get(symbol, set()).discard(u)
                self.held_max_ms = max(self.held_max_ms, now_ms - recv_ms)
                self._put(symbol, data, line, recv_ms)
            else:
                break

    def _break(self, symbol: str, reason: str, now_ms: int) -> None:
        """The chain broke on every line: gap row, then the oldest held update and what follows it."""
        u, pu, line, recv_ms, data = self.held[symbol].pop(0)
        jumped = u in self.line_jumps.get(symbol, set())
        self.line_jumps.get(symbol, set()).discard(u)
        if u <= self.last_u.get(symbol, u - 1):
            self.dup_dropped += 1
            return
        start = self.last_ms[symbol]
        gap = {"kind": "gap", "from_ms": start, "to_ms": max(recv_ms, start)}   # the late line may have written later
        if jumped:
            gap["reason"] = "exchange_chain"   # the exchange's own hole, not ours (P42)
            self.exchange_gaps += 1
        elif self.stall_since_write:
            gap["reason"] = "stall"
        if self.health is not None:
            gap["health"] = self.health()
        self.write(symbol, gap, gap["to_ms"])
        self.gaps += 1
        self.gaps_by_reason[reason] = self.gaps_by_reason.get(reason, 0) + 1
        if self.on_gap is not None:
            self.on_gap(symbol, gap["to_ms"])
        self.held_max_ms = max(self.held_max_ms, now_ms - recv_ms)
        self._put(symbol, data, line, recv_ms)
        self._drain(symbol, now_ms)

    def offer(self, line: str, data: dict, recv_ms: int) -> None:
        symbol, u, pu = data.get("s"), data.get("u"), data.get("pu")
        jumped = False
        if isinstance(u, int):
            key = (line, symbol)
            self.seen[key] = max(u, self.seen.get(key, u))
            prev = self.conn_last.get(key)
            jumped = isinstance(pu, int) and prev is not None and u > prev and pu != prev
            self.conn_last[key] = u if prev is None else max(u, prev)
        last = self.last_u.get(symbol)
        if not (isinstance(u, int) and isinstance(pu, int)) or last is None:
            self._put(symbol, data, line, recv_ms)     # no id to order by, or the first update: as before
            self._drain(symbol, recv_ms)
            return
        if u <= last:
            if line != self.last_line.get(symbol):
                self.dup_dropped += 1
                return
            self._put(symbol, data, line, recv_ms)     # a repeat on the writing line: kept, the book drops it
            return
        if pu == last:
            self._put(symbol, data, line, recv_ms)
            self._drain(symbol, recv_ms)
            return
        held = self.held.setdefault(symbol, [])
        if jumped:   # before the duplicate check: the fresh line may have offered this id first (KRITIK/P42 run 2)
            self.line_jumps.setdefault(symbol, set()).add(u)
        if any(h[0] == u for h in held):
            self.dup_dropped += 1
            return
        held.append((u, pu, line, recv_ms, data))
        held.sort(key=lambda h: h[0])
        self._drain(symbol, recv_ms)
        while len(held) > self.max_held:               # memory bound: a hole nobody fills any more
            self._break(symbol, "held_limit", recv_ms)

    def _waiting_for(self, symbol: str, u: int, holder: str) -> bool:
        """Another connected line has not reached ``u`` yet: it may still bring the missing updates."""
        return any(self.seen.get((line, symbol), -1) < u for line in self.connected if line != holder)

    def expire(self, now_ms: int, force: bool = False) -> None:
        """End holds that ran out (all with ``force``): the chain broke on every line."""
        for symbol, held in self.held.items():
            while held:
                u, pu, line, recv_ms, data = held[0]
                age = now_ms - recv_ms
                if force:
                    reason = "stop"
                elif age < self.hold_ms:
                    break
                elif self._waiting_for(symbol, u, line):
                    if age < self.hold_max_ms:
                        break
                    reason = "hold_max"
                elif any(other != line for other in self.connected):
                    reason = "other_line_passed"
                else:
                    reason = "no_other_line"
                self._break(symbol, reason, now_ms)

    def next_expiry_ms(self) -> int | None:
        times = [h[0][3] + self.hold_ms for h in self.held.values() if h]
        return min(times) if times else None


class SyncWatch:
    """Applies the written rows to a :class:`.book.Book` per symbol, exactly as the reader will, and reports when that
    book lost its chain without a gap row (a snapshot that did not fit or was refused, a repeated update, an invalid quantity).

    ``row(...)`` returns the seconds after which a new snapshot is needed, or None. Rows themselves are not changed."""

    def __init__(self) -> None:
        self.books: dict[str, Book] = {}
        self.misses: dict[str, int] = {}   # in a row, per symbol
        self.total_misses = 0

    def row(self, symbol: str, row: dict) -> float | None:
        book, kind, lost = self.books.setdefault(symbol, Book()), row["kind"], False
        try:
            if kind == "gap":
                book.reset()
            elif kind == "snapshot" and not book.synced:
                lost = True                    # stays so when the book refuses the snapshot, silently or by raising
                book.load_snapshot(row["msg"])
                lost = book.last_u is None
            elif kind == "depth":
                result = book.apply(row["msg"])
                lost = result == "break"
                if result == "applied":
                    self.misses.pop(symbol, None)
        except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
            pass   # a malformed message is stored as before; watching it must never stop the recording
        if not lost:
            return None
        n = self.misses[symbol] = self.misses.get(symbol, 0) + 1
        self.total_misses += 1
        return min(RESYNC_RETRY_SECONDS * 2 ** min(n - 1, 10), RESYNC_RETRY_MAX_SECONDS)


def handle(raw: str | bytes, writer: DayWriter, recv_ms: int) -> str | None:
    """Store one combined-stream message. ``"depth"``, ``"rejected"`` (foreign symbol) or None (anything else)."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    data = msg.get("data") if isinstance(msg, dict) else None
    if not isinstance(data, dict) or data.get("e") != "depthUpdate":
        return None
    symbol = data.get("s")
    if not isinstance(symbol, str) or symbol not in writer.allowed:
        return "rejected"
    writer.write(symbol, {"kind": "depth", "recv_ms": recv_ms, "msg": data}, recv_ms)
    return "depth"


async def record(
    root: Path, symbols: list[str], *, stop_after: float | None = None,
    connect: Callable | Sequence[Callable] | None = None,
    snapshot: Callable[[str, int], dict] = fetch_snapshot, snapshot_limit: int = 1000,
    snapshot_every: float = SNAPSHOT_EVERY, clock: Callable[[], float] = time.time,
    min_free_bytes: int = MIN_FREE_BYTES, disk_free: Callable[[Path], int] = free_bytes, lines: int = 1,
) -> dict:
    """Record until cancelled (or ``stop_after`` seconds) over ``lines`` connections (P38; the CLI runs 2).

    ``connect`` is one connector for every line or a list with one per line (then ``lines`` = its length). Network
    errors and stalls reconnect that line only; a gap row is written only when the update chain breaks on every line.
    StorageError propagates."""
    if snapshot_limit not in SNAPSHOT_LIMITS:
        raise ValueError(f"snapshot_limit must be one of {SNAPSHOT_LIMITS}")
    if connect is None:
        import websockets

        connect = websockets.connect
    connects = list(connect) if isinstance(connect, (list, tuple)) else [connect] * lines
    if not 1 <= len(connects) <= len(LINES):
        raise ValueError(f"lines must be 1..{len(LINES)}")
    names = LINES[:len(connects)]
    symbols = list(validate_symbols(symbols))
    root.mkdir(parents=True, exist_ok=True)
    status = Status(root)
    writer = DayWriter(root, symbols, run_id=int(clock() * 1000))
    counts: dict = {"depth": 0, "snapshot": 0, "snapshot_errors": 0, "rejected": 0, "gaps": 0, "reconnects": 0,
                    "dup_dropped": 0, "lines": {name: {"connects": 0, "reconnects": 0} for name in names}}
    started = clock()
    last_ok_ms = status.load_last_recv_ms()
    restart_gap = last_ok_ms is not None   # the previous run's end: one gap row at the first connect, as before
    state = {"next_snapshot": None, "next_flush": clock() + FLUSH_EVERY, "snapshot_busy": False,
             "last_snapshot": None}
    spacing = max(RESYNC_RETRY_SECONDS, SNAPSHOT_SPACING_PER_SYMBOL * len(symbols))
    connected_at: dict[str, float | None] = {name: None for name in names}

    def snapshot_at(when: float) -> None:
        if state["last_snapshot"] is not None:
            when = max(when, state["last_snapshot"] + spacing)
        nxt = state["next_snapshot"]
        state["next_snapshot"] = when if nxt is None else min(nxt, when)

    def on_gap(symbol: str, recv_ms: int) -> None:  # book.py resets on the gap row: a snapshot must follow it
        snapshot_at(recv_ms / 1000 + 1.0)

    sync = SyncWatch()

    def store(symbol: str, row: dict, now_ms: int) -> None:
        writer.write(symbol, row, now_ms)
        retry = sync.row(symbol, row)
        if retry is not None:
            snapshot_at(clock() + retry)

    merge = ChainMerge(store)
    loop_lag = LoopLag()
    line_lag = {name: LoopLag() for name in names}

    def health() -> dict:
        """P42-R2: the evidence at this moment, for gap rows and the log (status.json is overwritten)."""
        now_ms = int(clock() * 1000)
        lines_now = {}
        for n in names:
            c = counts["lines"][n]
            lines_now[n] = {k: c[k] for k in ("lag_ms", "lag_max_ms", "last_recv_ms") if k in c}
            if "lag_ms" in c:
                lines_now[n]["lag_max_ms_60s"] = line_lag[n].recent_max(now_ms)
        return {"at_ms": now_ms, "at": _iso(now_ms), "loop_lag_max_ms_60s": loop_lag.recent_max(now_ms),
                "lines": lines_now}

    merge.health = health
    merge.on_gap = on_gap

    def sync_counts() -> None:
        counts["depth"], counts["dup_dropped"] = merge.written, merge.dup_dropped
        counts["held_max_ms"], counts["gaps_by_reason"] = merge.held_max_ms, dict(merge.gaps_by_reason)
        counts["gaps"] = restart_rows[0] + merge.gaps
        counts["exchange_chain_gaps"] = merge.exchange_gaps
        counts["snapshot_misses"] = sync.total_misses
        counts["loop"] = {"lag_max_ms": loop_lag.max_ms, "per_minute": loop_lag.per_minute()}

    restart_rows = [0]

    def running() -> bool:
        return stop_after is None or clock() - started < stop_after

    def heartbeat(state_name: str) -> None:
        free = disk_free(root)
        sync_counts()
        status.write({"state": state_name, "pid": os.getpid(), "symbols": symbols, "feed": "binance-usdm-depth@100ms",
                      "updated_ms": int(clock() * 1000), "last_recv_ms": last_ok_ms, "free_bytes": free,
                      "counts": counts})
        if free < min_free_bytes:
            raise StorageError(f"free space {free} below {min_free_bytes}")

    async def take_snapshots() -> bool:
        ok = True
        for s in symbols:
            try:
                snap = await asyncio.to_thread(snapshot, s, snapshot_limit)
            except Exception as exc:  # noqa: BLE001 - network/HTTP; the book waits for the next snapshot
                counts["snapshot_errors"] += 1
                print(f"orderbook recorder: snapshot {s} failed: {type(exc).__name__}: {exc}", flush=True)
                ok = False
                continue
            if not isinstance(snap, dict) or "lastUpdateId" not in snap:
                counts["snapshot_errors"] += 1
                ok = False
                continue
            now_ms = int(clock() * 1000)
            store(s, {"kind": "snapshot", "recv_ms": now_ms, "msg": snap}, now_ms)
            counts["snapshot"] += 1
        return ok

    async def maintain(now: float) -> None:
        """Hold expiry, snapshots, flush and heartbeat; called by whichever line just ran (no separate loop)."""
        merge.expire(int(now * 1000))
        nxt = state["next_snapshot"]
        if nxt is not None and now >= nxt and not state["snapshot_busy"]:
            state["snapshot_busy"], state["last_snapshot"] = True, now
            state["next_snapshot"] = float("inf")   # a gap or a miss meanwhile asks for an earlier one: that one stays
            ok = False
            try:
                ok = await take_snapshots()
            finally:   # also after an exception: a next snapshot is always due
                state["snapshot_busy"] = False
                snapshot_at(clock() + (snapshot_every if ok else 60.0))
        if now >= state["next_flush"]:
            writer.flush()
            heartbeat("running")
            state["next_flush"] = clock() + FLUSH_EVERY

    async def line(name: str, connect_line: Callable, delay: float) -> None:
        nonlocal last_ok_ms, restart_gap
        mine = counts["lines"][name]
        other = [n for n in names if n != name]
        while running() and clock() - started < delay:   # line B starts later
            await asyncio.sleep(min(1.0, delay - (clock() - started)))
        backoff = 1.0
        while running():
            # stagger: never (re)connect within LINE_STAGGER_SECONDS of the other line's connect, so that one exchange
            # restart does not catch both lines
            while running():
                last_other = max((connected_at[n] for n in other if connected_at[n] is not None), default=None)
                wait = 0.0 if last_other is None else LINE_STAGGER_SECONDS - (clock() - last_other)
                if wait <= 0:
                    break
                await asyncio.sleep(min(1.0, wait))
            if not running():
                break
            try:
                async with connect_line(stream_url(symbols), max_size=2**24, ping_interval=PING_INTERVAL,
                                        ping_timeout=PING_TIMEOUT, max_queue=MAX_QUEUE) as ws:
                    now = clock()
                    connected_at[name] = now
                    mine["connects"] += 1
                    merge.line_up(name)   # P39: a connected line may still bring what another line missed
                    if restart_gap:
                        restart_gap = False
                        now_ms = int(now * 1000)
                        for s in symbols:
                            writer.write(s, {"kind": "gap", "from_ms": last_ok_ms, "to_ms": now_ms, "health": health()},
                                         now_ms)
                        restart_rows[0] += 1
                    if state["next_snapshot"] is None:
                        # first events must be on the wire before the snapshot so the chain can start (Binance docs)
                        state["next_snapshot"] = now + 1.0
                    backoff = 1.0
                    guard = StallGuard(STALL_SECONDS, now)
                    while running():
                        now = clock()
                        timeout = max(0.1, min(1.0, guard.remaining(now)))
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
                        except asyncio.TimeoutError:
                            raw = None
                        if raw is not None:
                            recv_ms = int(clock() * 1000)
                            data = parse(raw)
                            if data is not None:
                                guard.data(recv_ms / 1000)
                                e_ms = data.get("E")
                                if isinstance(e_ms, int):   # P42: how far this line is behind the exchange
                                    mine["last_recv_ms"], mine["last_E"] = recv_ms, e_ms
                                    mine["lag_ms"] = recv_ms - e_ms
                                    mine["lag_max_ms"] = max(mine["lag_ms"], mine.get("lag_max_ms", mine["lag_ms"]))
                                    line_lag[name].add(mine["lag_ms"], recv_ms)
                                if data.get("s") in writer.allowed:
                                    written = merge.written
                                    merge.offer(name, data, recv_ms)
                                    if merge.written != written:
                                        last_ok_ms = recv_ms
                                else:
                                    counts["rejected"] += 1
                        now = clock()
                        guard.check(now)
                        await maintain(now)
            except StorageError:
                merge.line_down(name)
                raise
            except StalledConnection as exc:
                merge.line_down(name)
                mine["stalls"] = mine.get("stalls", 0) + 1
                counts["stalls"] = counts.get("stalls", 0) + 1  # key only after the first stall
                mine["reconnects"] += 1
                counts["reconnects"] += 1
                merge.stall_since_write = True
                h = health()
                print(f"orderbook recorder: {h['at']} line {name} stall, reconnect: {exc} health={json.dumps(h)}",
                      flush=True)
            except Exception as exc:  # noqa: BLE001 - network side; storage re-raised above
                merge.line_down(name)
                mine["reconnects"] += 1
                counts["reconnects"] += 1
                h = health()
                print(f"orderbook recorder: {h['at']} line {name} reconnect after {type(exc).__name__}: {exc} "
                      f"health={json.dumps(h)}", flush=True)
            if not running():
                break
            await maintain(clock())
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    watch = None
    try:
        watch = watch_loop(loop_lag, clock)
        heartbeat("starting")
        tasks = [asyncio.create_task(line(name, c, i * LINE_STAGGER_SECONDS))
                 for i, (name, c) in enumerate(zip(names, connects))]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for t in done:
            if t.exception() is not None:
                raise t.exception()
        merge.expire(int(clock() * 1000), force=True)   # held updates at the end: written, with their gap
        sync_counts()
        writer.close()
        heartbeat("stopped")
    except StorageError as exc:
        try:
            sync_counts()
            status.write({"state": "failed", "error": str(exc), "updated_ms": int(clock() * 1000),
                          "last_recv_ms": last_ok_ms, "counts": counts})
        except StorageError:
            pass
        raise
    finally:
        if watch is not None:
            watch.cancel()
        try:
            writer.close()
        except StorageError:
            pass
    return counts
