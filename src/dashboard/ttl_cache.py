"""Small in-memory cache for dashboard answers: one build per key at a time, expired answers are dropped."""

from __future__ import annotations

import gzip
import threading
import time
from collections.abc import Callable
from typing import Any

MAX_ITEMS = 256
GZIP_MIN_BYTES = 2048


class TTLCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, tuple[float, float, Any]] = {}  # key -> built at, seconds kept, value
        self.building: dict[str, threading.RLock] = {}

    def _hit(self, key: str, ttl: float) -> tuple[float, float, Any] | None:
        hit = self.items.get(key)
        return hit if hit and self.clock() - hit[0] < ttl else None

    def get(self, key: str, ttl: float, build: Callable[[], Any]) -> Any:
        with self.lock:
            hit = self._hit(key, ttl)
            if hit:
                return hit[2]
            building = self.building.setdefault(key, threading.RLock())
        with building:  # a second request for the same answer waits for the first build instead of repeating it
            with self.lock:
                hit = self._hit(key, ttl)
            if hit:
                return hit[2]
            value = build()
            with self.lock:
                now = self.clock()
                self.items = {k: v for k, v in self.items.items() if now - v[0] < v[1]}  # chart answers are ~1 MB each
                if len(self.items) >= MAX_ITEMS:
                    self.items.clear()
                if len(self.building) > MAX_ITEMS:
                    self.building.clear()
                self.items[key] = (now, ttl, value)
            return value


def gzip_json(payload: bytes, content_type: str, accept_encoding: str | None) -> bytes | None:
    """The packed answer for a client that takes gzip, else None. JSON data only: pages can carry a form token."""
    if len(payload) < GZIP_MIN_BYTES or not content_type.startswith("application/json"):
        return None
    for part in (accept_encoding or "").lower().split(","):
        name, _, quality = part.strip().partition(";")
        if name.strip() == "gzip":
            return None if quality.replace(" ", "") in ("q=0", "q=0.0", "q=0.00", "q=0.000") else gzip.compress(payload, 1)
    return None
