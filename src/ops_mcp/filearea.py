"""Read-only file area for the tim-ops MCP server: source code, docs, studies, journals, logs.

Roots are configured by the operator (``TIM_OPS_READ_ROOTS="code=/path;docs=/path"``); a caller can only
name a root and a relative path. Isolation rules, all checked on every call:

* the relative path has no absolute part, no ``..``, no backslash, no NUL;
* access goes through file descriptors: the root is opened once, every component is opened relative to the
  previous descriptor with O_NOFOLLOW, and the kind (regular file, one name only) is checked on the OPENED
  descriptor, so a swap between check and open cannot redirect a read (no check-then-open by path);
* reads stop at the byte/line caps, they never keep scanning the rest of the file;
* when a curated allow list is configured (approved roots), only files matching it are visible at all;
* secrets are never served: ``.env*``, keys, certificates, anything named like a password, token,
  secret, credential or passphrase, ``.git`` (history can hold old secrets), ssh and key-store folders;
* data of the protected 2025 holdout is never served: any path with a 2025 date, a data file with
  "holdout" in its name, and (default deny) any data file whose rows are not provably outside 2025 (src/ops_mcp/timecheck.py);
* answers are size-capped, text is passed through the secret redaction before it leaves.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.graph_mcp.redaction import redact_text
from src.ops_mcp import timecheck
from src.ops_mcp.readers import SourceError

MAX_READ_BYTES = 256 * 1024
MAX_READ_LINES = 2000
MAX_READ_SCAN_BYTES = 64 * 1024 * 1024   # bytes looked at per call, however far the offset reaches
MAX_LINE_BYTES = 64 * 1024
MAX_DOC_BYTES = 8 * 1024 * 1024         # a JSON document up to this size is parsed to judge its time keys
HEAD_LINES = 50                          # rows used as time evidence besides the served slice
STRICT_TIMED = {".csv", ".tsv", ".jsonl", ".ndjson"}   # row formats: time status must be provable
LENIENT_TIMED = {".json"}                # documents: only holdout rows refuse (configs have no timestamps)
MAX_LIST = 500
MAX_SEARCH_FILES = 2000
MAX_SEARCH_FILE_BYTES = 1024 * 1024
MAX_SEARCH_HITS = 100
MAX_SEARCH_DEPTH = 20
O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
O_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | O_CLOEXEC
O_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | O_CLOEXEC
DENIED_NAMES = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.crt", "id_rsa*", "id_ed25519*", "*secret*", "*password*",
                "*passphrase*", "*api-key*", "*api_key*", "*apikey*", "*token*", "*credential*", "*keychain*",
                "public-auth*", "postgres-admin-handoff*", ".netrc", ".pgpass", "*.sqlite", "*.sqlite3", "*.db")
DENIED_DIRS = {".git", ".ssh", ".gnupg", "secrets", "secret", "private", "wallets", "keys", "keystore", "node_modules"}
HOLDOUT_DATE = re.compile(r"(?<!\d)2025[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])(?!\d)")
DATA_SUFFIXES = {".csv", ".parquet", ".jsonl", ".json", ".gz", ".zip", ".npy", ".feather"}
# a path part that is the year 2025 (folder "2025", "year=2025", "2025-03") is holdout material when it names a folder or a data file
HOLDOUT_YEAR = re.compile(r"(?<!\d)2025(?!\d)")


def root_problem(path: Path) -> str | None:
    """Why a configured root must not be served at all (secret stores, holdout folders, relative paths)."""
    if not path.is_absolute():
        return "root must be an absolute path"
    for part in path.parts[1:]:
        lowered = part.lower()
        if lowered in DENIED_DIRS or "holdout" in lowered or HOLDOUT_YEAR.search(lowered) and "." not in lowered:
            return f"root path part {part!r} is a protected folder"
        if any(fnmatch.fnmatch(lowered, pattern) for pattern in DENIED_NAMES):
            return f"root path part {part!r} looks like a secret store"
    return None


def parse_roots(spec: str | None) -> dict[str, Path]:
    roots: dict[str, Path] = {}
    for item in (spec or "").split(";"):
        if not item.strip():
            continue
        name, _, path = item.partition("=")
        name = name.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", name) or not path.strip():
            raise SourceError("invalid TIM_OPS_READ_ROOTS entry")
        root = Path(path.strip()).expanduser()
        problem = root_problem(root)
        if problem:
            raise SourceError(f"invalid root {name}: {problem}")
        roots[name] = root
    return roots


def _denied(relative: Path) -> str | None:
    parts = relative.parts
    for part in parts:
        lowered = part.lower()
        if lowered in DENIED_DIRS:
            return "folder is not served (secrets or history)"
        if any(fnmatch.fnmatch(lowered, pattern) for pattern in DENIED_NAMES):
            return "name looks like a secret or key store"
    if HOLDOUT_DATE.search(relative.as_posix()):
        return "path carries a 2025 date (protected holdout)"
    name = parts[-1].lower() if parts else ""
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        is_data = not last or Path(part).suffix.lower() in DATA_SUFFIXES
        if is_data and HOLDOUT_YEAR.search(part):
            return "path names the year 2025 (protected holdout)"
        if is_data and "holdout" in part.lower() and (not last or Path(part).suffix.lower() in DATA_SUFFIXES):
            return "holdout data"
    return None


def bounded_lines(handle: Any, budget: int, max_line: int = MAX_LINE_BYTES):
    """Yield (raw, consumed_bytes, was_cut). A line longer than ``max_line`` is cut and the rest skipped without
    being held in memory; reading ends when ``budget`` bytes have been consumed (checked inside long lines too)."""
    spent = 0
    while spent <= budget:
        raw = handle.readline(max_line + 1)
        if not raw:
            return
        consumed, cut = len(raw), False
        if len(raw) > max_line and not raw.endswith(b"\n"):
            cut = True
            raw = raw[:max_line]
            while spent + consumed <= budget:
                rest = handle.readline(max_line)
                consumed += len(rest)
                if not rest or rest.endswith(b"\n"):
                    break
        spent += consumed
        yield raw, consumed, cut


def timed_kind(name: str) -> str | None:
    suffix = Path(name).suffix.lower()
    return "strict" if suffix in STRICT_TIMED else "lenient" if suffix in LENIENT_TIMED else None


def _dir_relevant(directory: str, pattern: str) -> bool:
    """Could ``pattern`` match something below ``directory``? (literal prefix of the pattern up to its last slash)"""
    cut = len(pattern)
    for mark in "*?[":
        found = pattern.find(mark)
        if found != -1:
            cut = min(cut, found)
    prefix = pattern[:cut]
    literal = prefix[:prefix.rfind("/") + 1]
    return (directory + "/").startswith(literal) or literal.startswith(directory + "/")


class FileArea:
    def __init__(self, roots: dict[str, Path], allow: dict[str, list[str]] | None = None) -> None:
        self.roots = roots
        self.allow = allow            # None = whole root (library/test use); a dict = curated, approved globs only

    # ---- path safety -------------------------------------------------------
    def _root(self, name: str) -> Path:
        if name not in self.roots:
            raise SourceError("unknown root, see files_roots")
        root = self.roots[name]
        if root.is_symlink() or not root.is_dir():
            raise SourceError("root is not a plain directory")
        return root.resolve()

    def _allowed(self, root_name: str, rel: Path, *, is_dir: bool) -> bool:
        if self.allow is None:
            return True
        patterns = self.allow.get(root_name) or []
        posix = rel.as_posix()
        if is_dir:
            return posix in ("", ".") or any(_dir_relevant(posix, p) for p in patterns)
        return any(fnmatch.fnmatchcase(posix, p) for p in patterns)

    def _resolve(self, root_name: str, relative: str, *, want: str) -> tuple[Path, Path]:
        """Name-level checks only (arguments, secret/holdout names, approved list). Returns (root, relative path).
        Nothing is opened here: the descriptor walk in ``_open_chain`` repeats every kind check on what it opens."""
        root = self._root(root_name)
        if not isinstance(relative, str) or "\x00" in relative or "\\" in relative or relative.startswith(("/", "~")):
            raise SourceError("path must be relative, without backslash or NUL")
        rel = Path(relative or ".")
        if ".." in rel.parts or rel.is_absolute():
            raise SourceError("path must stay inside the root")
        reason = _denied(rel)
        if reason:
            raise SourceError(f"refused: {reason}")
        if not self._allowed(root_name, rel, is_dir=(want == "dir")):
            raise SourceError("refused: not part of the approved read area")
        return root, rel

    def _open_chain(self, root: Path, rel: Path, *, want: str) -> int:
        """Descriptor of the target, opened component by component with O_NOFOLLOW; the caller closes it."""
        parts = [p for p in rel.parts if p != "."]
        try:
            fd = os.open(str(root), O_DIR)
        except OSError:
            raise SourceError("root is not a plain directory") from None
        try:
            for index, part in enumerate(parts):
                last = index == len(parts) - 1
                try:
                    nxt = os.open(part, O_FILE if (last and want == "file") else O_DIR, dir_fd=fd)
                except FileNotFoundError:
                    raise SourceError("not found") from None
                except OSError:
                    raise SourceError("refused: symbolic links and non-plain entries are not followed") from None
                os.close(fd)
                fd = nxt
            info = os.fstat(fd)
            if want == "file" and not stat.S_ISREG(info.st_mode):
                raise SourceError("not a regular file")
            if want == "file" and info.st_nlink > 1:
                raise SourceError("refused: hard-linked file (could point outside the root)")
            if want == "dir" and not stat.S_ISDIR(info.st_mode):
                raise SourceError("not a directory")
            return fd
        except BaseException:
            os.close(fd)
            raise

    @contextmanager
    def open_file(self, root_name: str, relative: str):
        """Yield (rel, binary file object, size) of a verified regular file; nothing but the descriptor is used afterwards."""
        root, rel = self._resolve(root_name, relative, want="file")
        fd = self._open_chain(root, rel, want="file")
        handle = os.fdopen(fd, "rb")
        try:
            yield rel, handle, os.fstat(handle.fileno()).st_size
        finally:
            handle.close()

    # ---- tools -------------------------------------------------------------
    def list_roots(self) -> dict[str, Any]:
        items = []
        for name, path in sorted(self.roots.items()):
            items.append({"root": name, "available": path.is_dir() and not path.is_symlink(),
                          "curated": self.allow is not None})
        return {"status": "PASS" if items else "NO_DATA", "read_only_verified": True, "roots": items,
                "rules": "approved files only, text only, no secrets, no .git, no 2025 holdout data, no symbolic links"
                if self.allow is not None else
                "text files only, no secrets, no .git, no 2025 holdout data, no symbolic links"}

    def list_dir(self, root_name: str, relative: str = "", limit: int | None = None) -> dict[str, Any]:
        root, rel_dir = self._resolve(root_name, relative, want="dir")
        cap = max(1, min(int(limit or 200), MAX_LIST))
        entries, hidden = [], 0
        fd = self._open_chain(root, rel_dir, want="dir")
        try:
            with os.scandir(fd) as scan:
                children = sorted(scan, key=lambda e: e.name)
                for child in children:
                    rel = rel_dir / child.name if str(rel_dir) != "." else Path(child.name)
                    if child.is_symlink() or _denied(rel):
                        hidden += 1
                        continue
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        if self._allowed(root_name, rel, is_dir=True):
                            entries.append({"name": child.name, "type": "dir"})
                        else:
                            hidden += 1
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        if self._allowed(root_name, rel, is_dir=False):
                            entries.append({"name": child.name, "type": "file", "bytes": info.st_size,
                                            "modified": int(info.st_mtime)})
                        else:
                            hidden += 1
        finally:
            os.close(fd)
        shown = entries[:cap]
        return {"status": "PASS" if shown else "NO_DATA", "read_only_verified": True, "root": root_name,
                "path": relative, "entries": shown, "truncated": len(entries) > cap, "hidden_by_rules": hidden}

    def read(self, root_name: str, relative: str, offset: int = 1, limit: int | None = None) -> dict[str, Any]:
        first = max(1, int(offset or 1))
        cap = max(1, min(int(limit or 400), MAX_READ_LINES))
        with self.open_file(root_name, relative) as (rel, handle, size):
            kind = timed_kind(rel.name)
            head, served = timecheck.TimeEvidence(), timecheck.TimeEvidence()
            columns: list[int] | None = None
            is_csv = rel.suffix.lower() == ".csv"
            if kind == "lenient":
                # a JSON document is judged by its time KEYS (prose that mentions a date is not data); too big or not JSON: dates in the text
                document = None
                try:
                    if size <= MAX_DOC_BYTES:
                        document = json.loads(handle.read(MAX_DOC_BYTES + 1))
                except ValueError:
                    document = None
                handle.seek(0)
                if document is not None:
                    head = served = timecheck.collect_document(document)
            lines: list[str] = []
            used = scanned = number = 0
            stopped = None
            eof = True
            for raw, consumed, _cut in bounded_lines(handle, MAX_READ_SCAN_BYTES):
                number += 1
                scanned += consumed
                if b"\x00" in raw:
                    raise SourceError("binary file refused")
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if is_csv and number == 1:
                    columns = timecheck.csv_time_columns(text)
                elif kind and not (kind == "lenient" and head is served):
                    if number <= HEAD_LINES:
                        timecheck.collect([text], head, columns)
                if number >= first:
                    lines.append(text)
                    used += len(raw)
                    if kind and not (is_csv and number == 1) and not (kind == "lenient" and head is served):
                        timecheck.collect([text], served, columns)
                if len(lines) >= cap or used >= MAX_READ_BYTES:
                    stopped, eof = "line or size cap reached", False
                    break
                if scanned >= MAX_READ_SCAN_BYTES:
                    stopped, eof = "scan limit reached, ask for a smaller offset", False
                    break
            probe = handle.read(1) if eof is False and stopped and stopped.startswith("line") else b""
        base = {"read_only_verified": True, "root": root_name, "path": relative, "bytes": size, "first_line": first,
                "scanned_bytes": scanned}
        if kind:
            decision, reason = timecheck.verdict(rel.name, head, served, strict=(kind == "strict"))
            if decision == "refuse":
                raise SourceError(f"refused: {reason}")
            if decision == "fail":
                return {**base, "status": "FAIL", "problem": reason, "returned_lines": 0, "text": "",
                        "note": "the slice is withheld: its timestamps cannot be trusted"}
        redacted = [redact_text(t) for t in lines]
        cut = stopped is not None and (probe != b"" or (stopped or "").startswith("scan"))
        return {**base, "status": "PASS" if redacted else ("PARTIAL" if stopped else "NO_DATA"),
                "total_lines": number if not cut else None,
                "returned_lines": len(redacted), "truncated": cut, "stopped_because": stopped,
                "next_offset": first + len(redacted) if cut else None,
                "redaction": "secret-like strings and 64-character hex values are replaced by [REDACTED]",
                "text": "\n".join(redacted)}

    def search(self, root_name: str, query: str, relative: str = "", limit: int | None = None) -> dict[str, Any]:
        if not isinstance(query, str) or not 2 <= len(query) <= 200:
            raise SourceError("query must be 2 to 200 characters")
        root, start = self._resolve(root_name, relative, want="dir")
        cap = max(1, min(int(limit or 30), MAX_SEARCH_HITS))
        state = {"hits": [], "scanned": 0, "skipped": 0, "truncated": False, "needle": query.lower(), "cap": cap}
        fd = self._open_chain(root, start, want="dir")
        try:
            self._search_dir(root_name, fd, start if str(start) != "." else Path(), state, 0)
        finally:
            os.close(fd)
        return self._found(root_name, query, state["hits"], state["scanned"], state["skipped"], state["truncated"])

    def _search_dir(self, root_name: str, dirfd: int, rel_dir: Path, state: dict[str, Any], depth: int) -> None:
        if depth > MAX_SEARCH_DEPTH:
            state["skipped"] += 1
            return
        with os.scandir(dirfd) as scan:
            children = sorted(scan, key=lambda e: e.name)
        for child in children:
            if state["truncated"]:
                return
            rel = rel_dir / child.name
            if child.is_symlink() or _denied(rel):
                continue
            info = child.stat(follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if not self._allowed(root_name, rel, is_dir=True):
                    continue
                try:
                    sub = os.open(child.name, O_DIR, dir_fd=dirfd)
                except OSError:
                    state["skipped"] += 1
                    continue
                try:
                    self._search_dir(root_name, sub, rel, state, depth + 1)
                finally:
                    os.close(sub)
                continue
            if not stat.S_ISREG(info.st_mode) or not self._allowed(root_name, rel, is_dir=False):
                continue
            if info.st_nlink > 1 or info.st_size > MAX_SEARCH_FILE_BYTES or timed_kind(child.name):
                state["skipped"] += 1      # data files are read with files_read/data_read, where their time status is checked
                continue
            state["scanned"] += 1
            if state["scanned"] > MAX_SEARCH_FILES:
                state["scanned"] -= 1
                state["truncated"] = True
                return
            try:
                fd = os.open(child.name, O_FILE, dir_fd=dirfd)
            except OSError:
                state["skipped"] += 1
                continue
            try:
                opened = os.fstat(fd)
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink > 1:
                    state["skipped"] += 1
                    os.close(fd)
                    continue
                with os.fdopen(fd, "rb") as handle:
                    for number, (raw, _consumed, _cut) in enumerate(bounded_lines(handle, MAX_SEARCH_FILE_BYTES), start=1):
                        if b"\x00" in raw:
                            break
                        text = raw.decode("utf-8", errors="replace")
                        if state["needle"] in text.lower():
                            state["hits"].append({"path": rel.as_posix(), "line": number,
                                                  "text": redact_text(text.strip()[:300])})
                            if len(state["hits"]) >= state["cap"]:
                                state["truncated"] = True
                                return
            except OSError:
                state["skipped"] += 1

    @staticmethod
    def _found(root_name: str, query: str, hits: list[dict[str, Any]], scanned: int, skipped: int, truncated: bool) -> dict[str, Any]:
        return {"status": ("PARTIAL" if truncated else "PASS") if hits else "NO_DATA", "read_only_verified": True,
                "root": root_name, "query": query, "hits": hits, "files_scanned": scanned,
                "files_skipped_too_big_or_unreadable": skipped, "truncated": truncated,
                "note": "literal, case-insensitive; data files (csv/json/jsonl) are not searched; truncated=true means the search stopped at a limit"}
