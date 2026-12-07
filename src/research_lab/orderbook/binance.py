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

WS_BASE = "wss://fstream.binance.com/stream?streams="
REST_DEPTH = "https://fapi.binance.com/fapi/v1/depth?symbol={symbol}&limit={limit}"
SNAPSHOT_LIMITS = (5, 10, 20, 50, 100, 500, 1000)
SNAPSHOT_EVERY = 600.0   # seconds; weight 20 per 1000-level snapshot, far below the 2400/min limit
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


def stream_url(symbols: Iterable[str]) -> str:
    return WS_BASE + "/".join(f"{s.lower()}@depth@100ms" for s in symbols)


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


class ChainMerge:
    """Writes each depth update of several lines exactly once, in update-id order, per symbol (P38).

    Key is Binance's update id: an update is written when its ``pu`` is the last written ``u`` of its symbol (or it is
    the first one). An update another line already wrote (``u`` <= last written ``u``) is dropped (``dup_dropped``).
    An update ahead of the chain is held up to ``hold_ms``: the other line may still deliver the missing ones. When the
    hold runs out the chain is broken on every line: one ``gap`` row (from the last written update to the held one),
    then the held updates in order. The order book reader resets on that row and waits for the next snapshot, as it
    always did on a broken chain. A repeat on the line that wrote the last update is kept as before (one line never
    repeats an id; the book drops old events itself).
    """

    def __init__(self, write: Callable[[str, dict, int], None], hold_ms: int = HOLD_MS) -> None:
        self.write, self.hold_ms = write, hold_ms
        self.last_u: dict[str, int] = {}
        self.last_line: dict[str, str] = {}
        self.last_ms: dict[str, int] = {}
        self.held: dict[str, list[tuple[int, int, str, int, dict]]] = {}
        self.dup_dropped = 0
        self.written = 0
        self.gaps = 0
        self.stall_since_write = False   # set by the recorder: the dead air before a break was a stall
        self.on_gap: Callable[[str, int], None] | None = None

    def _put(self, symbol: str, data: dict, line: str, recv_ms: int) -> None:
        self.write(symbol, {"kind": "depth", "recv_ms": recv_ms, "msg": data}, recv_ms)
        u = data.get("u")
        if isinstance(u, int):
            self.last_u[symbol] = max(u, self.last_u.get(symbol, u))
        self.last_line[symbol], self.last_ms[symbol] = line, recv_ms
        self.written += 1
        self.stall_since_write = False

    def _drain(self, symbol: str) -> None:
        held = self.held.get(symbol)
        while held:
            u, pu, line, recv_ms, data = held[0]
            if u <= self.last_u[symbol]:
                held.pop(0)
                self.dup_dropped += 1
            elif pu == self.last_u[symbol]:
                held.pop(0)
                self._put(symbol, data, line, recv_ms)
            else:
                break

    def offer(self, line: str, data: dict, recv_ms: int) -> None:
        symbol, u, pu = data.get("s"), data.get("u"), data.get("pu")
        last = self.last_u.get(symbol)
        if not (isinstance(u, int) and isinstance(pu, int)) or last is None:
            self._put(symbol, data, line, recv_ms)     # no id to order by, or the first update: as before
            self._drain(symbol)
            return
        if u <= last:
            if line != self.last_line.get(symbol):
                self.dup_dropped += 1
                return
            self._put(symbol, data, line, recv_ms)     # a repeat on the writing line: kept, the book drops it
            return
        if pu == last:
            self._put(symbol, data, line, recv_ms)
            self._drain(symbol)
            return
        held = self.held.setdefault(symbol, [])
        if any(h[0] == u for h in held):
            self.dup_dropped += 1
            return
        held.append((u, pu, line, recv_ms, data))
        held.sort(key=lambda h: h[0])
        self._drain(symbol)

    def expire(self, now_ms: int, force: bool = False) -> None:
        """Held updates older than the hold window (all with ``force``): the chain broke on every line."""
        for symbol, held in self.held.items():
            while held and (force or now_ms - held[0][3] >= self.hold_ms):
                u, pu, line, recv_ms, data = held.pop(0)
                if u <= self.last_u.get(symbol, u - 1):
                    self.dup_dropped += 1
                    continue
                gap = {"kind": "gap", "from_ms": self.last_ms[symbol], "to_ms": recv_ms}
                if self.stall_since_write:
                    gap["reason"] = "stall"
                self.write(symbol, gap, recv_ms)
                self.gaps += 1
                if self.on_gap is not None:
                    self.on_gap(symbol, recv_ms)
                self._put(symbol, data, line, recv_ms)
                self._drain(symbol)

    def next_expiry_ms(self) -> int | None:
        times = [h[0][3] + self.hold_ms for h in self.held.values() if h]
        return min(times) if times else None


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
    state = {"next_snapshot": None, "next_flush": clock() + FLUSH_EVERY, "snapshot_busy": False}
    connected_at: dict[str, float | None] = {name: None for name in names}

    def on_gap(symbol: str, recv_ms: int) -> None:  # book.py resets on the gap row: a snapshot must follow it
        nxt = state["next_snapshot"]
        state["next_snapshot"] = recv_ms / 1000 + 1.0 if nxt is None else min(nxt, recv_ms / 1000 + 1.0)

    merge = ChainMerge(writer.write)
    merge.on_gap = on_gap

    def sync_counts() -> None:
        counts["depth"], counts["dup_dropped"] = merge.written, merge.dup_dropped
        counts["gaps"] = restart_rows[0] + merge.gaps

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
            writer.write(s, {"kind": "snapshot", "recv_ms": now_ms, "msg": snap}, now_ms)
            counts["snapshot"] += 1
        return ok

    async def maintain(now: float) -> None:
        """Hold expiry, snapshots, flush and heartbeat; called by whichever line just ran (no separate loop)."""
        merge.expire(int(now * 1000))
        nxt = state["next_snapshot"]
        if nxt is not None and now >= nxt and not state["snapshot_busy"]:
            state["snapshot_busy"] = True
            try:
                ok = await take_snapshots()
            finally:
                state["snapshot_busy"] = False
            if state["next_snapshot"] == nxt:   # a gap during the snapshot asked for an earlier one: keep that
                state["next_snapshot"] = clock() + (snapshot_every if ok else 60.0)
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
                async with connect_line(stream_url(symbols), max_size=2**24) as ws:
                    now = clock()
                    connected_at[name] = now
                    mine["connects"] += 1
                    if restart_gap:
                        restart_gap = False
                        now_ms = int(now * 1000)
                        for s in symbols:
                            writer.write(s, {"kind": "gap", "from_ms": last_ok_ms, "to_ms": now_ms}, now_ms)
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
                raise
            except StalledConnection as exc:
                mine["stalls"] = mine.get("stalls", 0) + 1
                counts["stalls"] = counts.get("stalls", 0) + 1  # key only after the first stall
                mine["reconnects"] += 1
                counts["reconnects"] += 1
                merge.stall_since_write = True
                print(f"orderbook recorder: line {name} stall, reconnect: {exc}", flush=True)
            except Exception as exc:  # noqa: BLE001 - network side; storage re-raised above
                mine["reconnects"] += 1
                counts["reconnects"] += 1
                print(f"orderbook recorder: line {name} reconnect after {type(exc).__name__}: {exc}", flush=True)
            if not running():
                break
            await maintain(clock())
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    try:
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
        try:
            writer.close()
        except StorageError:
            pass
    return counts
