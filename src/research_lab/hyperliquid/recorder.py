"""Hyperliquid perp recorder (public feed, no API key, no wallet, no orders).

Records the free websocket channels ``trades``, ``l2Book`` (20 levels per side, ~2 per second) and
``activeAssetCtx`` (funding, open interest, mark/oracle price) per coin. Storage, heartbeat and safety are the
Bitunix recorder's: one gzip JSONL segment per UTC day, symbol and run, ``status.json``, StorageError is fatal.
Rows: ``{"kind": "trades"|"l2Book"|"ctx", "recv_ms", "msg"}`` (the channel's ``data``) and
``{"kind": "gap", "from_ms", "to_ms"}`` after a reconnect or restart.
Hyperliquid has no public liquidation feed; liquidated fills are flagged only in per-user fills, so none are recorded.

    python -m src.research_lab.hyperliquid record --root ~/Documents/TIM/hyperliquid [--coins BTC] [--seconds 600]
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from collections.abc import Callable
from pathlib import Path

from src.research_lab import logline
from src.research_lab.bitunix.recorder import (
    DayWriter, StallGuard, StalledConnection, Status, StorageError, free_bytes, validate_symbols,
)

WS_URL = "wss://api.hyperliquid.xyz/ws"
CHANNELS = {"trades": "trades", "l2Book": "l2Book", "activeAssetCtx": "ctx"}
PING_SECONDS = 20.0
STALL_SECONDS = 60.0
MIN_FREE_BYTES = 5 * 1024**3


def subscribe_messages(coins) -> list[dict]:
    return [{"method": "subscribe", "subscription": {"type": t, "coin": c}} for c in coins for t in CHANNELS]


def handle(raw, writer, recv_ms: int, coins) -> str | None:
    """Write one channel message; return its kind, or None for acks, pongs and anything unknown."""
    try:
        msg = json.loads(raw)
    except (TypeError, ValueError):
        return None
    kind = CHANNELS.get(msg.get("channel")) if isinstance(msg, dict) else None
    data = msg.get("data") if kind else None
    if kind is None or data is None:
        return None
    coin = data.get("coin") if isinstance(data, dict) else (data[0].get("coin") if data else None)
    if coin not in coins:
        return None
    writer.write(coin, {"kind": kind, "recv_ms": recv_ms, "msg": data}, recv_ms)
    return kind


async def record(root: Path, coins: list[str], *, stop_after: float | None = None, connect: Callable | None = None,
                 clock: Callable[[], float] = time.time, min_free_bytes: int = MIN_FREE_BYTES) -> dict:
    if connect is None:
        import websockets
        connect = websockets.connect
    coins = list(validate_symbols(coins))
    root.mkdir(parents=True, exist_ok=True)
    status = Status(root)
    writer = DayWriter(root, coins, run_id=int(clock() * 1000))
    counts = {"trades": 0, "l2Book": 0, "ctx": 0, "gaps": 0, "reconnects": 0}
    started, backoff = clock(), 1.0
    last_ok_ms = status.load_last_recv_ms()

    def heartbeat(state: str) -> None:
        free = free_bytes(root)
        status.write({"state": state, "pid": os.getpid(), "coins": coins, "updated_ms": int(clock() * 1000),
                      "last_recv_ms": last_ok_ms, "free_bytes": free, "counts": counts})
        if free < min_free_bytes:
            raise StorageError(f"free space {free} below {min_free_bytes}")

    def gap(from_ms: int, to_ms: int) -> None:
        counts["gaps"] += 1
        for c in coins:
            writer.write(c, {"kind": "gap", "from_ms": from_ms, "to_ms": to_ms}, to_ms)

    try:
        heartbeat("starting")
        while stop_after is None or clock() - started < stop_after:
            try:
                async with connect(WS_URL, ping_interval=None, max_size=2**22) as ws:
                    for m in subscribe_messages(coins):
                        await ws.send(json.dumps(m))
                    now_ms = int(clock() * 1000)
                    if last_ok_ms is not None:
                        gap(last_ok_ms, now_ms)
                    backoff, next_ping = 1.0, clock() + PING_SECONDS
                    guard = StallGuard(STALL_SECONDS, now_ms / 1000)
                    while stop_after is None or clock() - started < stop_after:
                        now = clock()
                        try:
                            raw = await asyncio.wait_for(
                                ws.recv(), timeout=max(0.1, min(next_ping - now, guard.remaining(now))))
                        except asyncio.TimeoutError:
                            raw = None
                        if raw is not None:
                            recv_ms = int(clock() * 1000)
                            kind = handle(raw, writer, recv_ms, coins)
                            if kind:
                                guard.data(recv_ms / 1000)
                                counts[kind] += 1
                                last_ok_ms = recv_ms
                        now = clock()
                        guard.check(now)
                        if now >= next_ping:
                            await ws.send(json.dumps({"method": "ping"}))
                            next_ping = clock() + PING_SECONDS
                            writer.flush()
                            heartbeat("running")
            except StorageError:
                raise
            except StalledConnection as exc:
                counts["reconnects"] += 1
                logline.emit(f"hyperliquid recorder: stall, reconnect: {exc}", datetime.now(timezone.utc))
            except Exception as exc:  # noqa: BLE001 - network side; storage errors re-raised above
                counts["reconnects"] += 1
                logline.emit(f"hyperliquid recorder: reconnect after {type(exc).__name__}: {exc}", datetime.now(timezone.utc))
            if stop_after is not None and clock() - started >= stop_after:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
        writer.close()
        heartbeat("stopped")
    except StorageError as exc:
        try:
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
