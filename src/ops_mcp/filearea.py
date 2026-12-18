"""Read-only file area for the tim-ops MCP server: source code, docs, studies, journals, logs.

Roots are configured by the operator (``TIM_OPS_READ_ROOTS="code=/path;docs=/path"``); a caller can only
name a root and a relative path. Isolation rules, all checked on every call:

* the relative path has no absolute part, no ``..``, no backslash, no NUL;
* no component of the path below the root is a symbolic link, the target is a regular text file
  (hard-linked files with more than one name are refused: they could point outside the root; a directory or device is refused);
* the resolved path stays inside the resolved root;
* secrets are never served: ``.env*``, keys, certificates, anything named like a password, token,
  secret, credential or passphrase, ``.git`` (history can hold old secrets), ssh and key-store folders;
* data of the protected 2025 holdout is never served: any path with a 2025 date, or a data file with
  "holdout" in its name;
* answers are size-capped, text is passed through the secret redaction before it leaves.
"""
from __future__ import annotations

import fnmatch
import os
import re
import stat
from pathlib import Path
from typing import Any

from src.graph_mcp.redaction import redact_text
from src.ops_mcp.readers import SourceError

MAX_READ_BYTES = 256 * 1024
MAX_READ_LINES = 2000
MAX_LIST = 500
MAX_SEARCH_FILES = 2000
MAX_SEARCH_FILE_BYTES = 1024 * 1024
MAX_SEARCH_HITS = 100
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


class FileArea:
    def __init__(self, roots: dict[str, Path]) -> None:
        self.roots = roots

    # ---- path safety -------------------------------------------------------
    def _root(self, name: str) -> Path:
        if name not in self.roots:
            raise SourceError("unknown root, see files_roots")
        root = self.roots[name]
        if root.is_symlink() or not root.is_dir():
            raise SourceError("root is not a plain directory")
        return root.resolve()

    def _resolve(self, root_name: str, relative: str, *, want: str) -> tuple[Path, Path]:
        root = self._root(root_name)
        if not isinstance(relative, str) or "\x00" in relative or "\\" in relative or relative.startswith(("/", "~")):
            raise SourceError("path must be relative, without backslash or NUL")
        rel = Path(relative or ".")
        if ".." in rel.parts or rel.is_absolute():
            raise SourceError("path must stay inside the root")
        reason = _denied(rel)
        if reason:
            raise SourceError(f"refused: {reason}")
        current = root
        for part in rel.parts:
            current = current / part
            try:
                info = current.lstat()
            except OSError:
                raise SourceError("not found") from None
            if stat.S_ISLNK(info.st_mode):
                raise SourceError("refused: symbolic links are not followed")
        resolved = current.resolve()
        if resolved != root and root not in resolved.parents:
            raise SourceError("path leaves the root")
        info = resolved.lstat()
        if want == "file" and not stat.S_ISREG(info.st_mode):
            raise SourceError("not a regular file")
        if want == "file" and info.st_nlink > 1:
            raise SourceError("refused: hard-linked file (could point outside the root)")
        if want == "dir" and not stat.S_ISDIR(info.st_mode):
            raise SourceError("not a directory")
        return root, resolved

    # ---- tools -------------------------------------------------------------
    def list_roots(self) -> dict[str, Any]:
        items = []
        for name, path in sorted(self.roots.items()):
            items.append({"root": name, "available": path.is_dir() and not path.is_symlink()})
        return {"status": "PASS" if items else "NO_DATA", "read_only_verified": True, "roots": items,
                "rules": "text files only, no secrets, no .git, no 2025 holdout data, no symbolic links"}

    def list_dir(self, root_name: str, relative: str = "", limit: int | None = None) -> dict[str, Any]:
        root, directory = self._resolve(root_name, relative, want="dir")
        cap = max(1, min(int(limit or 200), MAX_LIST))
        entries, hidden = [], 0
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            rel = child.relative_to(root)
            if _denied(rel) or child.is_symlink():
                hidden += 1
                continue
            info = child.lstat()
            if stat.S_ISDIR(info.st_mode):
                entries.append({"name": child.name, "type": "dir"})
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                entries.append({"name": child.name, "type": "file", "bytes": info.st_size, "modified": int(info.st_mtime)})
        shown = entries[:cap]
        return {"status": "PASS" if shown else "NO_DATA", "read_only_verified": True, "root": root_name,
                "path": relative, "entries": shown, "truncated": len(entries) > cap, "hidden_by_rules": hidden}

    def read(self, root_name: str, relative: str, offset: int = 1, limit: int | None = None) -> dict[str, Any]:
        _, path = self._resolve(root_name, relative, want="file")
        size = path.stat().st_size
        first = max(1, int(offset or 1))
        cap = max(1, min(int(limit or 400), MAX_READ_LINES))
        lines: list[str] = []
        used = 0
        total = 0
        with path.open("rb") as handle:
            for number, raw in enumerate(handle, start=1):
                if b"\x00" in raw:
                    raise SourceError("binary file refused")
                total = number
                if number < first or len(lines) >= cap or used >= MAX_READ_BYTES:
                    continue
                text = raw.decode("utf-8", errors="replace").rstrip("\n")
                used += len(raw)
                lines.append(redact_text(text))
        cut = first + len(lines) <= total
        return {"status": "PASS" if lines else "NO_DATA", "read_only_verified": True, "root": root_name,
                "path": relative, "bytes": size, "total_lines": total, "first_line": first,
                "returned_lines": len(lines), "truncated": cut, "next_offset": first + len(lines) if cut else None,
                "redaction": "secret-like strings and 64-character hex values are replaced by [REDACTED]",
                "text": "\n".join(lines)}

    def search(self, root_name: str, query: str, relative: str = "", limit: int | None = None) -> dict[str, Any]:
        if not isinstance(query, str) or not 2 <= len(query) <= 200:
            raise SourceError("query must be 2 to 200 characters")
        root, start = self._resolve(root_name, relative, want="dir")
        cap = max(1, min(int(limit or 30), MAX_SEARCH_HITS))
        needle, hits, scanned, skipped = query.lower(), [], 0, 0
        for current, dirs, files in os.walk(start, followlinks=False):
            here = Path(current)
            dirs[:] = sorted(d for d in dirs if not _denied((here / d).relative_to(root)) and not (here / d).is_symlink())
            for name in sorted(files):
                path = here / name
                rel = path.relative_to(root)
                if _denied(rel) or path.is_symlink():
                    continue
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size > MAX_SEARCH_FILE_BYTES:
                    skipped += 1
                    continue
                scanned += 1
                if scanned > MAX_SEARCH_FILES:
                    return self._found(root_name, query, hits, scanned - 1, skipped, True)
                try:
                    with path.open("rb") as handle:
                        for number, raw in enumerate(handle, start=1):
                            if b"\x00" in raw:
                                break
                            if needle in raw.decode("utf-8", errors="replace").lower():
                                hits.append({"path": rel.as_posix(), "line": number,
                                             "text": redact_text(raw.decode("utf-8", errors="replace").strip()[:300])})
                                if len(hits) >= cap:
                                    return self._found(root_name, query, hits, scanned, skipped, True)
                except OSError:
                    skipped += 1
        return self._found(root_name, query, hits, scanned, skipped, False)

    @staticmethod
    def _found(root_name: str, query: str, hits: list[dict[str, Any]], scanned: int, skipped: int, truncated: bool) -> dict[str, Any]:
        return {"status": ("PARTIAL" if truncated else "PASS") if hits else "NO_DATA", "read_only_verified": True,
                "root": root_name, "query": query, "hits": hits, "files_scanned": scanned,
                "files_skipped_too_big_or_unreadable": skipped, "truncated": truncated,
                "note": "literal, case-insensitive; truncated=true means the search stopped at a limit"}
