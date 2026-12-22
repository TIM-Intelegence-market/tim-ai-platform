"""Hyperliquid perp recorder (public feed, no API key, no wallet, no orders).

Records the free websocket channels ``trades``, ``l2Book`` (20 levels per side; measured 22.12. only one picture every
10-18 s, not every block), ``bbo`` (best bid/ask, ~5 per second, the fine-grained price feed) and ``activeAssetCtx`` (funding, open interest, mark/oracle price) per coin. Storage, heartbeat and safety are the
Bitunix recorder's: one gzip JSONL segment per UTC day, symbol and run, ``status.json``, StorageError is fatal.
Rows: ``{"kind": "trades"|"l2Book"|"bbo"|"ctx", "recv_ms", "msg"}`` (the channel's ``data``) and
``{"kind": "gap", "from_ms", "to_ms"}``: from the last flushed row to the first new data after a reconnect or restart
(several drops in a row are one gap). Every coin/channel has its own stall limit, so one silent channel is noticed.
Trades are de-duplicated by ``tid`` (a hash, not a counter: it removes replays, it cannot show missing trades).
Hyperliquid has no public liquidation feed; liquidated fills are flagged only in per-user fills, so none are recorded.

    python -m src.research_lab.hyperliquid record --root ~/Documents/TIM/hyperliquid [--coins BTC] [--seconds 600]
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from collections import deque
from datetime import datetime, timezone
from collections.abc import Callable
from pathlib import Path

from src.research_lab import logline
from src.research_lab.bitunix.recorder import (
    DayWriter, StallGap, StalledConnection, Status, StorageError, free_bytes, validate_symbols,
)

WS_URL = "wss://api.hyperliquid.xyz/ws"
CHANNELS = {"trades": "trades", "l2Book": "l2Book", "bbo": "bbo", "activeAssetCtx": "ctx"}
PING_SECONDS = 20.0
FLUSH_EVERY = 5.0
# Seconds without a single message of one coin/channel before the connection counts as dead (ctx ticks every ~1 s,
# trades and the book of BTC many times a minute).
STALL_SECONDS = {"trades": 120.0, "l2Book": 120.0, "bbo": 60.0, "ctx": 60.0}
SEEN_TIDS = 20_000
MIN_FREE_BYTES = 5 * 1024**3


def subscribe_messages(coins) -> list[dict]:
    return [{"method": "subscribe", "subscription": {"type": t, "coin": c}} for c in coins for t in CHANNELS]


def parse(raw) -> tuple[str, str, object] | None:
    """(kind, coin, data) of a channel message, or None for acks, pongs and anything unknown."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    kind = CHANNELS.get(msg.get("channel")) if isinstance(msg, dict) else None
    data = msg.get("data") if kind else None
    if not data:
        return None
    first = data[0] if isinstance(data, list) else data
    coin = first.get("coin") if isinstance(first, dict) else None
    return (kind, coin, data) if coin else None


class Dedup:
    """Remembers the last trade ids per coin; a replayed trade after a reconnect is not written twice."""

    def __init__(self, size: int = SEEN_TIDS) -> None:
        self.size, self._order, self._seen = size, {}, {}

    def fresh(self, coin: str, trades: list) -> list:
        order, seen = self._order.setdefault(coin, deque()), self._seen.setdefault(coin, set())
        out = []
        for t in trades:
            tid = t.get("tid") if isinstance(t, dict) else None
            if tid is not None:
                if tid in seen:
                    continue
                seen.add(tid)
                order.append(tid)
                if len(order) > self.size:
                    seen.discard(order.popleft())
            out.append(t)
        return out


async def record(root: Path, coins: list[str], *, stop_after: float | None = None, connect: Callable | None = None,
                 clock: Callable[[], float] = time.time, min_free_bytes: int = MIN_FREE_BYTES) -> dict:
    if connect is None:
        import websockets
        connect = websockets.connect
    coins = list(validate_symbols(coins))
    root.mkdir(parents=True, exist_ok=True)
    status = Status(root)
    writer = DayWriter(root, coins, run_id=int(clock() * 1000))
    counts = {"trades": 0, "l2Book": 0, "bbo": 0, "ctx": 0, "dup_trades": 0, "gaps": 0, "reconnects": 0, "stalls": 0}
    started, backoff = clock(), 1.0
    durable_ms = status.load_last_recv_ms()   # last row known to be flushed; the start of the next gap
    latest_ms = durable_ms
    gap = StallGap()
    gap.open(durable_ms)                       # restart gap from the previous run, written with the first data
    dedup = Dedup()

    def heartbeat(state: str) -> None:
        free = free_bytes(root)
        status.write({"state": state, "pid": os.getpid(), "coins": coins, "updated_ms": int(clock() * 1000),
                      "last_recv_ms": durable_ms, "free_bytes": free, "counts": counts})
        if free < min_free_bytes:
            raise StorageError(f"free space {free} below {min_free_bytes}")

    def flush() -> None:
        nonlocal durable_ms
        writer.flush()
        durable_ms = latest_ms
        heartbeat("running")

    def finish(state: str) -> None:
        nonlocal durable_ms
        writer.close()
        durable_ms = latest_ms
        heartbeat(state)

    try:
        heartbeat("starting")
        next_flush = clock() + FLUSH_EVERY
        while stop_after is None or clock() - started < stop_after:
            try:
                async with connect(WS_URL, ping_interval=None, max_size=2**22) as ws:
                    for m in subscribe_messages(coins):
                        await ws.send(json.dumps(m))
                    seen_at = {(c, k): clock() for c in coins for k in CHANNELS.values()}
                    next_ping = clock() + PING_SECONDS
                    while stop_after is None or clock() - started < stop_after:
                        now = clock()
                        wake = min(next_ping, next_flush, *(seen_at[ck] + STALL_SECONDS[ck[1]] for ck in seen_at))
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, wake - now))
                        except asyncio.TimeoutError:
                            raw = None
                        parsed = parse(raw) if raw is not None else None
                        if parsed and parsed[1] in coins:
                            kind, coin, data = parsed
                            recv_ms = int(clock() * 1000)
                            if kind == "trades":
                                fresh = dedup.fresh(coin, data)
                                counts["dup_trades"] += len(data) - len(fresh)
                                data = fresh
                            if data:
                                row = gap.close(recv_ms)
                                if row is not None:
                                    row.pop("reason", None)
                                    counts["gaps"] += 1
                                    for c in coins:
                                        writer.write(c, dict(row), recv_ms)
                                writer.write(coin, {"kind": kind, "recv_ms": recv_ms, "msg": data}, recv_ms)
                                counts[kind] += 1
                                latest_ms = recv_ms
                            seen_at[(coin, kind)] = clock()
                            backoff = 1.0
                        now = clock()
                        for (c, k), t in seen_at.items():
                            if now - t > STALL_SECONDS[k]:
                                raise StalledConnection(f"no {k} for {c} for {now - t:.0f} s")
                        if now >= next_ping:
                            await ws.send(json.dumps({"method": "ping"}))
                            next_ping = clock() + PING_SECONDS
                        if now >= next_flush:
                            flush()
                            next_flush = clock() + FLUSH_EVERY
            except StorageError:
                raise
            except StalledConnection as exc:
                counts["reconnects"] += 1
                counts["stalls"] += 1
                gap.open(durable_ms)
                logline.emit(f"hyperliquid recorder: stall, reconnect: {exc}", datetime.now(timezone.utc))
            except Exception as exc:  # noqa: BLE001 - network side; storage errors re-raised above
                counts["reconnects"] += 1
                gap.open(durable_ms)
                logline.emit(f"hyperliquid recorder: reconnect after {type(exc).__name__}: {exc}",
                             datetime.now(timezone.utc))
            if stop_after is not None and clock() - started >= stop_after:
                break
            if clock() >= next_flush:   # many short connections must not skip flush, disk check and status
                flush()
                next_flush = clock() + FLUSH_EVERY
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
        finish("stopped")
    except (KeyboardInterrupt, asyncio.CancelledError):
        try:
            finish("stopped")   # SIGTERM from launchd: close cleanly and say so; a write error here is not hidden
        except StorageError as exc:
            _failed(status, exc, durable_ms, counts, clock)
            raise
        raise
    except StorageError as exc:
        _failed(status, exc, durable_ms, counts, clock)
        raise
    return counts


def _failed(status: Status, exc: Exception, last_ms, counts: dict, clock) -> None:
    try:
        status.write({"state": "failed", "error": str(exc), "updated_ms": int(clock() * 1000),
                      "last_recv_ms": last_ms, "counts": counts})
    except StorageError:
        pass
