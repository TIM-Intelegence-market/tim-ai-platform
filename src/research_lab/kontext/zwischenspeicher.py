"""What the hourly picture (``basis``) keeps between two runs, so that a run reads only what is new.

``cached``   the extract of a file that is no longer written, valid for exactly that size and change time
``Inflate``  a gzip reader that notes points from which a later run can go on reading the same growing file

Everything here can be deleted at any time: the next run then reads the raw files in full and gets the same numbers.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

FORMAT = 1            # raise when the reading points or extracts change their shape
CLOSED_S = 7200       # a file unchanged for this long is kept; a file still written to is read every time
DICT = 32_768         # deflate looks back at most this far
MARK = b"\x00\x00\xff\xff"  # end of a sync flush: the stream continues on a byte boundary
PROOF = 4096          # compressed bytes behind a point that must read the same from there
TRAILER = 8           # checksum and length behind the deflate stream of a gzip member


def write_json(path: Path, value: Any) -> None:
    """Keep ``value``; a full disk or a refused folder costs the next run time, never this run its numbers."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{path.name}.part")
        part.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
        os.replace(part, path)
    except OSError as error:
        logging.getLogger("kontext").warning("Zwischenspeicher nicht geschrieben: %s", error)


def rules(*files: str | None) -> str:
    """Fingerprint of the program files an extract depends on: other rules make every kept extract worthless."""
    return hashlib.sha256(b"".join(Path(f).read_bytes() for f in files if f)).hexdigest()[:12]


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cached(folder: Path | None, kind: str, path: Path, parse: Callable[[Path], Any], version: str = "") -> Any:
    """``parse(path)`` (JSON values only), taken from ``folder`` if the file has not changed since."""
    if folder is None:
        return parse(path)
    stat = path.stat()
    key = [FORMAT, version, stat.st_size, stat.st_mtime_ns]
    place = folder / f"{kind}-{path.name}-{hashlib.sha256(str(path).encode()).hexdigest()[:12]}.json"
    kept = read_json(place)
    if isinstance(kept, dict) and kept.get("key") == key and "value" in kept:
        return kept["value"]
    value = parse(path)
    after = path.stat()
    if time.time() - stat.st_mtime > CLOSED_S and (after.st_size, after.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns):
        write_json(place, {"key": key, "value": value})
    return value


class Inflate:
    """Stands in for ``zlib.decompressobj`` in the wall reader. ``note(offset, window)`` is called at most once per call of
    ``decompress`` with a file offset from which reading can go on and the 32 KB of plain text before it."""

    def __init__(self, note: Callable[[int, bytes], None], window: bytes | None = None) -> None:
        self.note, self.window = note, window or b""
        self.raw = window is not None  # resumed inside a member: no header, and the trailer is ours to skip
        self.inner = zlib.decompressobj(-zlib.MAX_WBITS, zdict=window) if self.raw else zlib.decompressobj(16 + zlib.MAX_WBITS)
        self.trailer = b""
        self.eof, self.unused_data = False, b""
        self.offset = 0                # file offset of the next compressed byte, set by the reader

    def decompress(self, data: bytes) -> bytes:
        if self.inner.eof:             # the end was reached before, only the trailer was cut off
            return self._end(data)
        at = data.rfind(MARK, 0, max(0, len(data) - PROOF))
        cut = at + len(MARK) if at >= 0 else 0
        head = self.inner.decompress(data[:cut])
        before = (self.window + head)[-DICT:]
        ended = self.inner.eof         # within the first part: the rest belongs to the next member
        tail = b"" if ended else self.inner.decompress(data[cut:])
        if cut and tail and not self.inner.eof and len(before) == DICT and self._proven(before, data[cut:], tail):
            self.note(self.offset + cut, before)
        self.window = (before + tail)[-DICT:]
        self.offset += len(data)
        if self.inner.eof:
            self._end(self.inner.unused_data + (data[cut:] if ended else b""))
        return head + tail

    @staticmethod
    def _proven(window: bytes, data: bytes, expected: bytes) -> bool:
        """The four marker bytes can also occur by chance: only a point that reads the same text is one."""
        try:
            return zlib.decompressobj(-zlib.MAX_WBITS, zdict=window).decompress(data) == expected
        except zlib.error:
            return False

    def _end(self, data: bytes) -> bytes:
        if self.raw:
            need = TRAILER - len(self.trailer)
            self.trailer, data = self.trailer + data[:need], data[need:]
            if len(self.trailer) < TRAILER:
                return b""
        self.eof, self.unused_data = True, data
        return b""


def pack(window: bytes) -> str:
    return base64.b64encode(zlib.compress(window)).decode("ascii")


def unpack(text: str) -> bytes:
    return zlib.decompress(base64.b64decode(text))
