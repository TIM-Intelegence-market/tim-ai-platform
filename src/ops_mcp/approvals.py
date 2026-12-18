"""Approved read areas for the ChatGPT read-only profile.

Only what a person has written into the approval manifest is readable: each entry names a root folder and the file
patterns inside it that are released (``allow``), who approved it and when. Nothing is derived from the file system
and nothing is "everything below a folder": a pattern must contain a literal part (``*`` or ``**/*`` alone is refused).

Manifest (JSON, kept outside the repository, e.g. ``~/TIM-readonly/config/approved_roots.json``)::

    {"version": 1, "roots": [
        {"kind": "read", "name": "code", "path": "/abs/path", "allow": ["src/**/*.py", "docs/**/*.md"],
         "approved_by": "Uzi", "approved_on": "2026-12-18"}]}

``kind`` is ``read`` (code, docs, studies, journals, logs, curated CCB reports) or ``data`` (recorded data files).

The fixed single sources of the other tools (plan journals, live status, KI log, live orderflow state, task database, the
market tools' file folders, the checkout the research tools read) are approved the same way, under ``sources``::

    "sources": [{"name": "journal_dir", "path": "/abs/dir", "approved_by": "Uzi", "approved_on": "2026-12-18"}]

In the ChatGPT profile NO path comes from an environment variable any more: a source that is not listed is "not configured".
"""
from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from pathlib import Path

from src.ops_mcp.filearea import DENIED_NAMES, root_problem
from src.ops_mcp.readers import SourceError

SOURCE_NAMES = ("journal_dir", "live_status", "ki_log", "orderflow_live", "task_db", "lab_dir", "orderbook_dir",
                "bitunix_dir", "repo_root")
NAME = re.compile(r"[a-z][a-z0-9_-]{1,30}")
MAX_MANIFEST_BYTES = 256 * 1024


@dataclass(frozen=True)
class Approved:
    roots: dict[str, Path]
    allow: dict[str, list[str]]


@dataclass(frozen=True)
class Sources:
    paths: dict[str, Path]


def _pattern_problem(pattern: object) -> str | None:
    if not isinstance(pattern, str) or not pattern or len(pattern) > 200:
        return "pattern must be a non-empty string"
    if pattern.startswith(("/", "~")) or ".." in pattern.split("/") or "\\" in pattern or "\x00" in pattern:
        return "pattern must be relative and stay inside the root"
    if not re.sub(r"[*?/\[\]]", "", pattern):
        return "pattern needs a literal part (a bare wildcard would release the whole root)"
    return None


def _source_problem(path: Path) -> str | None:
    """A source may be a database file (task_db is SQLite), so the database suffix rules do not apply to its last part."""
    if not path.is_absolute():
        return "path must be absolute"
    last = path.name.lower()
    if any(fnmatch.fnmatch(last, p) for p in DENIED_NAMES if p not in ("*.sqlite", "*.sqlite3", "*.db")):
        return f"path part {path.name!r} looks like a secret store"
    if "holdout" in last or "2025" in last:
        return f"path part {path.name!r} is a protected folder"
    return root_problem(path.parent)


def load_approved(path: Path | str | None) -> dict:
    """{'read': Approved, 'data': Approved} from the manifest. A missing or invalid manifest releases nothing: it raises."""
    if not path:
        raise SourceError("no approval manifest configured: nothing is released")
    manifest = Path(path).expanduser()
    try:
        info = manifest.stat()
        if info.st_size > MAX_MANIFEST_BYTES:
            raise SourceError("approval manifest too large")
        doc = json.loads(manifest.read_text(encoding="utf-8"))
    except OSError:
        raise SourceError("approval manifest cannot be read: nothing is released") from None
    except ValueError:
        raise SourceError("approval manifest is not valid JSON") from None
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("roots"), list):
        raise SourceError("approval manifest must be {version: 1, roots: [...]}")
    out: dict = {"read": Approved({}, {}), "data": Approved({}, {}), "sources": {}}
    for index, entry in enumerate(doc.get("sources") or []):
        if not isinstance(entry, dict) or entry.get("name") not in SOURCE_NAMES or not isinstance(entry.get("path"), str):
            raise SourceError(f"approval source {index}: name must be one of {', '.join(SOURCE_NAMES)} and path is required")
        if not isinstance(entry.get("approved_by"), str) or not entry["approved_by"].strip():
            raise SourceError(f"approval source {entry['name']}: approved_by is required")
        problem = _source_problem(Path(entry["path"]))
        if problem:
            raise SourceError(f"approval source {entry['name']}: {problem}")
        if entry["name"] in out["sources"]:
            raise SourceError(f"approval source {entry['name']}: duplicate")
        out["sources"][entry["name"]] = Path(entry["path"])
    for index, entry in enumerate(doc["roots"]):
        if not isinstance(entry, dict):
            raise SourceError(f"approval entry {index} is not an object")
        kind, name, root = entry.get("kind"), entry.get("name"), entry.get("path")
        if kind not in out or not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(root, str):
            raise SourceError(f"approval entry {index}: kind (read|data), name and path are required")
        if not isinstance(entry.get("approved_by"), str) or not entry["approved_by"].strip():
            raise SourceError(f"approval entry {name}: approved_by is required")
        allow = entry.get("allow")
        if not isinstance(allow, list) or not allow:
            raise SourceError(f"approval entry {name}: allow must list the released file patterns")
        for pattern in allow:
            problem = _pattern_problem(pattern)
            if problem:
                raise SourceError(f"approval entry {name}: {problem}")
        folder = Path(root)
        problem = root_problem(folder)
        if problem:
            raise SourceError(f"approval entry {name}: {problem}")
        if name in out[kind].roots:
            raise SourceError(f"approval entry {name}: duplicate")
        out[kind].roots[name] = folder
        out[kind].allow[name] = list(allow)
    return out
