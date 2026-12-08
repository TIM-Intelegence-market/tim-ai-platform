"""Offline merge of two recorded order book files by update id (P42, part 2).

Both files are recorder segments of the same symbol (rows as in :mod:`.binance`: ``depth``, ``snapshot`` and
``gap``). The merge follows the chain rule of :class:`~.binance.ChainMerge`, but offline: the two sources are read
in recording order and every depth update is written once, in update-id order. An update ahead of the chain is held
until the other source had its chance (``hold_ms`` of stream time); a ``gap`` row is written only where neither
source delivered the missing ids.

Assumptions (documented instead of asked):
- rows of one file come in recording order; the two files are interleaved by ``recv_ms`` (``to_ms`` for gap rows),
  source A before source B on a tie;
- input ``gap`` rows are counted but not copied: the merged chain decides where a gap is;
- input ``snapshot`` rows are copied through in time order (the reader ignores them on a synced book);
- the merged stream starts at the first depth update of either source; updates before it are duplicates;
- the output is gzip when the name ends in ``.gz``, plain text otherwise (same JSONL rows as the recorder).

    python -m src.research_lab.orderbook merge --a DATEI --b DATEI --out DATEI [--hold-ms 60000]
"""
from __future__ import annotations

import gzip
import json
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.research_lab.orderbook.binance import ChainMerge

# Offline there is no urgency: a source may be seconds late and the other one already delivered. Holding 60 s of
# stream time closes such holes (P42-R2, Leitung 08.12. 14:12: "merge Haltezeit 60 s"; the kritiker measured gaps
# at 1000 ms and none at 60000 ms on the Mac+PS5 pair). Only updates ahead of the chain are held, so memory stays
# bounded by the updates of one minute per source (~600 at 100 ms batches).
MERGE_HOLD_MS = 60_000


def read_rows(path: Path, problems: list[str] | None = None) -> Iterator[dict]:
    """The JSON rows of one segment, streamed (a cut last line is skipped, never guessed).

    A cut tail (hard kill, power loss, a segment still being written) ends the file quietly, as
    :func:`~src.research_lab.bitunix.recorder.read_segment` tolerates it; the reason goes to ``problems``.
    """
    opener = gzip.open if str(path).endswith(".gz") else open
    try:
        with opener(path, "rt", encoding="utf-8") as fh:  # type: ignore[operator]
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row
    except (EOFError, zlib.error) as exc:
        if problems is not None:
            problems.append(f"{path}: {type(exc).__name__}: {exc} (abgeschnittenes Dateiende, bis zur letzten Zeile gelesen)")


@contextmanager
def _output(path: Path) -> Iterator[Callable[[dict], None]]:
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if str(path).endswith(".gz") else open
    fh = opener(path, "wt", encoding="utf-8")  # type: ignore[operator]
    try:
        yield lambda row: fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    finally:
        fh.close()


def _time(row: Mapping[str, Any]) -> int:
    """Sort key of one row: recv_ms when there is one, else to_ms (a reconnect moment), else from_ms."""
    for key in ("recv_ms", "to_ms", "from_ms"):
        value = row.get(key)
        if isinstance(value, int):
            return value
    return 0


def _interleave(a_rows: Iterable[dict], b_rows: Iterable[dict]) -> Iterator[tuple[str, dict]]:
    """Rows of both sources in recording order; A first on equal times."""
    it_a, it_b = iter(a_rows), iter(b_rows)
    a, b = next(it_a, None), next(it_b, None)
    while a is not None or b is not None:
        if b is None or (a is not None and _time(a) <= _time(b)):
            yield "a", a
            a = next(it_a, None)
        else:
            yield "b", b
            b = next(it_b, None)


def _source() -> dict:
    return {"rows": 0, "depth": 0, "snapshot": 0, "gap_rows": 0, "own_breaks": 0, "own_duplicates": 0,
            "first_ms": None, "last_ms": None, "_last_u": None}


def _count_own(source: dict, msg: Mapping[str, Any]) -> None:
    """Chain breaks inside one source alone (same rule as ChainMerge without holding): after a break the next
    update anchors the chain again, as ChainMerge does after writing its gap row."""
    u, pu = msg.get("u"), msg.get("pu")
    if not isinstance(u, int):
        return
    last = source["_last_u"]
    if last is None:
        source["_last_u"] = u
    elif u <= last:
        source["own_duplicates"] += 1
    elif pu == last:
        source["_last_u"] = u
    else:
        source["own_breaks"] += 1
        source["_last_u"] = u


def merge_rows(a_rows: Iterable[dict], b_rows: Iterable[dict], write: Callable[[dict], None],
               *, hold_ms: int = MERGE_HOLD_MS) -> dict:
    """Merge two row streams and return the report; ``write`` receives every output row in order."""
    sources = {"a": _source(), "b": _source()}
    gaps: list[dict] = []
    merge = ChainMerge(lambda symbol, row, recv_ms: _emit(write, gaps, merge, symbol, row), hold_ms=hold_ms)
    now = 0
    for name, row in _interleave(a_rows, b_rows):
        source = sources[name]
        source["rows"] += 1
        t = _time(row)
        if t > now:
            now = t
            merge.expire(now)
        source["first_ms"] = t if source["first_ms"] is None else min(source["first_ms"], t)
        source["last_ms"] = t if source["last_ms"] is None else max(source["last_ms"], t)
        kind = row.get("kind")
        if kind == "depth":
            source["depth"] += 1
            msg = row.get("msg")
            if isinstance(msg, dict):
                _count_own(source, msg)
                merge.offer(name, msg, int(row.get("recv_ms") or 0))
        elif kind == "snapshot":
            source["snapshot"] += 1
            write(row)
        elif kind == "gap":
            source["gap_rows"] += 1
    merge.expire(now, force=True)
    return {"source_a": _clean(sources["a"]), "source_b": _clean(sources["b"]),
            "merged": {"written": merge.written, "duplicates_dropped": merge.dup_dropped,
                       "gaps": merge.gaps, "gap_rows": gaps}}


def _emit(write: Callable[[dict], None], gaps: list[dict], merge: ChainMerge, symbol: str, row: dict) -> None:
    if row.get("kind") == "gap":
        gaps.append({"symbol": symbol, "from_ms": row.get("from_ms"), "to_ms": row.get("to_ms"),
                     "last_u": merge.last_u.get(symbol)})
    write(row)


def _clean(source: dict) -> dict:
    return {key: value for key, value in source.items() if not key.startswith("_")}


def merge_files(a: Path, b: Path, out: Path, *, hold_ms: int = MERGE_HOLD_MS) -> dict:
    """Merge two recorded files into ``out`` and return the report (with the file names)."""
    problems: list[str] = []
    with _output(out) as write:
        report = merge_rows(read_rows(a, problems), read_rows(b, problems), write, hold_ms=hold_ms)
    return {"a": str(a), "b": str(b), "out": str(out), "problems": problems, **report}
