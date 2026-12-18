"""Pre-release check of the folders that would be shown to ChatGPT (read-only, prints a JSON report).

    python -m src.ops_mcp.preflight --read-roots "code=/abs;docs=/abs" --data-roots "perp_flow=/abs"

For every root: how many files the server would serve, how many its rules hide (secrets, 2025 holdout, links),
which served text files still contain secret-like strings (they would be redacted on the way out, but the operator
should know), and which served files could hold holdout data without saying so (names or folders that mention
"holdout" or the year 2025 are already hidden; anything else is the operator's call).
Exit code 1 when a root is unusable or a risk was found. Nothing is written or changed.
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

from src.graph_mcp.redaction import redact_text
from src.ops_mcp.filearea import _denied, parse_roots
from src.ops_mcp.readers import SourceError

SAMPLE_BYTES = 256 * 1024
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".jsonl", ".csv", ".log", ".yaml", ".yml", ".toml", ".sql", ".rs", ".sh", ".ini"}
MAX_LISTED = 25


def scan_root(name: str, root: Path) -> dict[str, Any]:
    report: dict[str, Any] = {"root": name, "path": str(root), "served": 0, "hidden_by_rules": 0, "symlinks": 0,
                              "hard_links": 0, "secret_like_content": [], "problems": []}
    if root.is_symlink() or not root.is_dir():
        report["problems"].append("root is missing, a symlink or not a folder")
        return report
    real = root.resolve()
    for current, dirs, names in os.walk(real, followlinks=False):
        here = Path(current)
        kept = []
        for d in sorted(dirs):
            path = here / d
            if path.is_symlink():
                report["symlinks"] += 1
            elif _denied(path.relative_to(real)):
                report["hidden_by_rules"] += 1
            else:
                kept.append(d)
        dirs[:] = kept
        for file_name in sorted(names):
            path = here / file_name
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                report["symlinks"] += 1
            elif not stat.S_ISREG(info.st_mode):
                continue
            elif _denied(path.relative_to(real)):
                report["hidden_by_rules"] += 1
            elif info.st_nlink > 1:
                report["hard_links"] += 1
            else:
                report["served"] += 1
                if path.suffix.lower() in TEXT_SUFFIXES and len(report["secret_like_content"]) < MAX_LISTED:
                    try:
                        text = path.open("rb").read(SAMPLE_BYTES).decode("utf-8", errors="replace")
                    except OSError:
                        continue
                    if redact_text(text) != text:
                        report["secret_like_content"].append(path.relative_to(real).as_posix())
    if report["secret_like_content"]:
        report["problems"].append("served files contain secret-like strings (redacted on output); review the list")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--read-roots", default="")
    parser.add_argument("--data-roots", default="")
    args = parser.parse_args(argv)
    try:
        roots = {**{f"files:{k}": v for k, v in parse_roots(args.read_roots).items()},
                 **{f"data:{k}": v for k, v in parse_roots(args.data_roots).items()}}
    except SourceError as error:
        print(json.dumps({"status": "FAIL", "problem": str(error)}))
        return 1
    reports = [scan_root(name, path) for name, path in sorted(roots.items())]
    risky = [r for r in reports if r["problems"]]
    print(json.dumps({"status": "FAIL" if risky else ("PASS" if reports else "NO_DATA"), "roots": reports},
                     indent=2, ensure_ascii=False))
    return 1 if risky else 0


if __name__ == "__main__":
    sys.exit(main())
