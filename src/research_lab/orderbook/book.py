"""Rebuild a Binance USD-M order book from recorded rows (:mod:`.binance`) and summarise a recording.

Chain rule (Binance docs, "How to manage a local order book correctly", USD-M futures): after a snapshot with
``lastUpdateId`` drop every event with ``u < lastUpdateId``; the first applied event has
``U <= lastUpdateId <= u``; every later event has ``pu`` equal to the previous event's ``u``. A quantity of 0
removes the level. Any break (or a ``gap`` row) marks the book unsynced until the next snapshot; nothing is
guessed in between.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from src.research_lab.bitunix.recorder import read_segment


QTY_EXPONENTS = (-30, 30)  # accepted magnitude of a positive quantity (1e-30 .. <1e31)
QTY_DIGITS = 40            # accepted significant digits; feed quantities have about 10 (<= 8 decimals)


def _qty(q: object) -> Decimal | None:
    """A feed quantity as an exact Decimal, or None when it is not a valid quantity.

    Strings are taken as written; a JSON number goes through its shortest text form (``Decimal(0.1)`` would carry
    the binary error). Valid: 0 (removes a level) or a finite positive number within ``QTY_EXPONENTS`` and
    ``QTY_DIGITS``. These bounds keep every bucket sum far inside the exact context of :mod:`.walls` and every float
    view away from underflow and overflow. Invalid (NaN, Infinity, empty, None, negative, garbage, out of bounds) is
    handled like a chain break by :class:`Book`, never as a quantity."""
    try:
        qty = Decimal(q if isinstance(q, str) else repr(q))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not qty.is_finite() or qty < 0:
        return None
    if qty == 0:
        return Decimal(0)
    low, high = QTY_EXPONENTS
    if not low <= qty.adjusted() <= high or len(qty.as_tuple().digits) > QTY_DIGITS:
        return None
    return qty


def _levels(rows: object) -> dict[str, Decimal] | None:
    """``[[price, qty], ...]`` as ``{price: qty}``; None when any quantity is invalid (the whole message is unusable)."""
    out: dict[str, Decimal] = {}
    for p, q in rows or []:
        qty = _qty(q)
        if qty is None:
            return None
        out[p] = qty
    return out


@dataclass
class Book:
    # P21-2-03: quantities as Decimal, exactly as the feed's strings say (recorder format unchanged); float only
    # for display (:meth:`top`, wall views).
    bids: dict[str, Decimal] = field(default_factory=dict)
    asks: dict[str, Decimal] = field(default_factory=dict)
    last_u: int | None = None
    synced: bool = False      # True once the first event after a snapshot fitted the chain
    _pending: bool = False    # snapshot loaded, waiting for the first fitting event
    invalid: int = 0          # snapshots and events refused for an invalid quantity (kept across resets)

    def reset(self) -> None:
        self.bids.clear()
        self.asks.clear()
        self.last_u, self.synced, self._pending = None, False, False

    def load_snapshot(self, snap: dict) -> None:
        """A snapshot with any invalid quantity is refused: the book stays empty until the next snapshot."""
        bids, asks = _levels(snap.get("bids")), _levels(snap.get("asks"))
        if bids is None or asks is None:
            self.invalid += 1
            self.reset()
            return
        self.bids = {p: q for p, q in bids.items() if q > 0}
        self.asks = {p: q for p, q in asks.items() if q > 0}
        self.last_u, self.synced, self._pending = int(snap["lastUpdateId"]), False, True

    def apply(self, ev: dict) -> str:
        """``"applied"``, ``"old"`` (before the snapshot), ``"nobook"`` (waiting for a snapshot) or ``"break"``."""
        if self.last_u is None:
            return "nobook"
        u, first, prev = int(ev["u"]), int(ev["U"]), ev.get("pu")
        if self._pending:
            if u < self.last_u:
                return "old"
            if not first <= self.last_u <= u:
                self.reset()
                return "break"
            self._pending, self.synced = False, True
        elif prev is None or int(prev) != self.last_u:
            self.reset()
            return "break"
        bids, asks = _levels(ev.get("b")), _levels(ev.get("a"))
        if bids is None or asks is None:  # an invalid quantity is a break like a broken chain: nothing is guessed
            self.invalid += 1
            self.reset()
            return "break"
        for side, levels in ((self.bids, bids), (self.asks, asks)):
            for p, qty in levels.items():
                if qty == 0:
                    side.pop(p, None)
                else:
                    side[p] = qty
        self.last_u = u
        return "applied"

    def top(self, n: int = 10) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        bids = sorted(((float(p), float(q)) for p, q in self.bids.items()), reverse=True)[:n]
        asks = sorted((float(p), float(q)) for p, q in self.asks.items())[:n]
        return bids, asks

    @property
    def crossed(self) -> bool:
        if not self.bids or not self.asks:
            return False
        return max(float(p) for p in self.bids) >= min(float(p) for p in self.asks)


def replay(rows: Iterable[dict]) -> Iterator[tuple[int, Book]]:
    """Yield ``(event time ms, book)`` after every applied event; the same Book object is updated in place."""
    book = Book()
    for row in rows:
        kind = row.get("kind")
        if kind == "gap":
            book.reset()
        elif kind == "snapshot":
            if not book.synced:          # a synced book keeps running; later snapshots only help after a break
                book.load_snapshot(row["msg"])
        elif kind == "depth":
            if book.apply(row["msg"]) == "applied":
                yield int(row["msg"].get("E", row.get("recv_ms", 0))), book


def check(paths: Iterable[Path]) -> dict:
    """Summary of a recording: rows per kind, chain breaks, share of events on a synced book, crossed books (every 100th event), bytes."""
    out = {"files": 0, "bytes": 0, "complete": True, "rows": {}, "applied": 0, "old": 0, "nobook": 0, "breaks": 0,
           "crossed": 0, "first_ms": None, "last_ms": None, "levels_bid": 0, "levels_ask": 0}
    rows: list[dict] = []
    for path in sorted(paths):
        r, complete = read_segment(path)
        out["files"] += 1
        out["bytes"] += path.stat().st_size
        out["complete"] = out["complete"] and complete
        rows += r
    book = Book()
    for row in rows:
        kind = row.get("kind", "?")
        out["rows"][kind] = out["rows"].get(kind, 0) + 1
        t = row.get("recv_ms") or row.get("to_ms")
        if t is not None:
            out["first_ms"] = t if out["first_ms"] is None else min(out["first_ms"], t)
            out["last_ms"] = t if out["last_ms"] is None else max(out["last_ms"], t)
        if kind == "gap":
            book.reset()
        elif kind == "snapshot" and not book.synced:
            book.load_snapshot(row["msg"])
        elif kind == "depth":
            res = book.apply(row["msg"])
            out["breaks" if res == "break" else res] += 1
            if res == "applied" and out["applied"] % 100 == 0 and book.crossed:   # sampled: O(levels) per check
                out["crossed"] += 1
    out["levels_bid"], out["levels_ask"] = len(book.bids), len(book.asks)
    out["invalid_quantity"] = book.invalid
    depth = out["rows"].get("depth", 0)
    out["synced_share"] = round(out["applied"] / depth, 4) if depth else 0.0
    hours = (out["last_ms"] - out["first_ms"]) / 3_600_000 if out["first_ms"] is not None and out["last_ms"] != out["first_ms"] else 0
    out["hours"] = round(hours, 3)
    out["bytes_per_day_estimate"] = int(out["bytes"] * 24 / hours) if hours else None
    return out
