"""Pre-release check of the folders that would be shown to ChatGPT (read-only, prints a JSON report).

    python -m src.ops_mcp.preflight --manifest ~/TIM-readonly/config/approved_roots.json      # the real release check
    python -m src.ops_mcp.preflight --read-roots "code=/abs;docs=/abs" --data-roots "perp_flow=/abs"   # whole folders

For every root: how many files the server would serve, how many its rules hide (secrets, 2025 holdout, links),
which served text files still contain secret-like strings (they would be redacted on the way out, but the operator
should know), and which served files could hold holdout data without saying so (names or folders that mention
"holdout" or the year 2025 are already hidden; anything else is the operator's call).
Served data files (csv/jsonl/json) are also checked by CONTENT: a served file with rows inside 2025 is a FAIL, a file whose
time status cannot be proven is listed (the server would refuse to read it).
Exit code 1 when a root is unusable, 2 when served files need a look (REVIEW), 0 when clean. Nothing is written or changed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

from src.graph_mcp.redaction import redact_text
from src.ops_mcp import timecheck
from src.ops_mcp.approvals import load_approved
from src.ops_mcp.filearea import HEAD_LINES, FileArea, _denied, parse_roots, timed_kind
from src.ops_mcp.readers import SourceError

SAMPLE_BYTES = 256 * 1024
TEXT_SUFFIXES = {".py", ".md", ".txt", ".json", ".jsonl", ".csv", ".log", ".yaml", ".yml", ".toml", ".sql", ".rs", ".sh", ".ini"}
MAX_LISTED = 40
HEX64 = re.compile(r"\b[A-Fa-f0-9]{64}\b")


def _check_time(path: Path, real: Path, file_name: str, report: dict[str, Any]) -> None:
    try:
        with path.open("rb") as handle:
            lines = [handle.readline(65536).decode("utf-8", errors="replace") for _ in range(HEAD_LINES)]
    except OSError:
        return
    if path.suffix.lower() == ".json":
        try:
            if path.stat().st_size <= 8 * 1024 * 1024:
                evidence = timecheck.collect_document(json.loads(path.read_text(encoding="utf-8", errors="replace")))
            else:
                evidence = timecheck.collect(lines)
        except (OSError, ValueError):
            evidence = timecheck.collect(lines)
    elif path.suffix.lower() == ".csv" and lines:
        evidence = timecheck.collect(lines[1:], time_columns=timecheck.csv_time_columns(lines[0]))
    else:
        evidence = timecheck.collect(lines)
    if evidence.in_holdout:
        report["holdout_rows_in_served_files"].append(path.relative_to(real).as_posix())
    elif timecheck.verdict(file_name, evidence, evidence, strict=timed_kind(file_name) == "strict")[0] != "ok":
        report["time_status_unknown_files"] += 1


def scan_root(name: str, root: Path, allow: list[str] | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {"root": name, "path": str(root), "served": 0, "hidden_by_rules": 0, "symlinks": 0,
                              "hard_links": 0, "secret_like_content": [], "hash_only_files": 0, "problems": [],
                              "holdout_rows_in_served_files": [], "time_status_unknown_files": 0, "curated": allow is not None}
    if root.is_symlink() or not root.is_dir():
        report["problems"].append("root is missing, a symlink or not a folder")
        return report
    real = root.resolve()
    area = FileArea({name: root}, {name: allow} if allow is not None else None)
    for current, dirs, names in os.walk(real, followlinks=False):
        here = Path(current)
        kept = []
        for d in sorted(dirs):
            path = here / d
            if path.is_symlink():
                report["symlinks"] += 1
            elif _denied(path.relative_to(real)) or not area._allowed(name, path.relative_to(real), is_dir=True):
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
            elif _denied(path.relative_to(real)) or not area._allowed(name, path.relative_to(real), is_dir=False):
                report["hidden_by_rules"] += 1
            elif info.st_nlink > 1:
                report["hard_links"] += 1
            else:
                report["served"] += 1
                if timed_kind(file_name):
                    _check_time(path, real, file_name, report)
                if path.suffix.lower() in TEXT_SUFFIXES and len(report["secret_like_content"]) < MAX_LISTED:
                    try:
                        text = path.open("rb").read(SAMPLE_BYTES).decode("utf-8", errors="replace")
                    except OSError:
                        continue
                    plain = HEX64.sub("0", text)
                    if redact_text(plain) != plain:
                        report["secret_like_content"].append(path.relative_to(real).as_posix())
                    elif redact_text(text) != text:
                        report["hash_only_files"] += 1   # only 64-character hex values (hashes), replaced on output
    if report["secret_like_content"]:
        report["review"] = "served files contain words like password/token/api_key or key-shaped strings (redacted on output); check the list"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--read-roots", default="")
    parser.add_argument("--data-roots", default="")
    parser.add_argument("--manifest", default="", help="approval manifest (approved_roots.json): checks exactly what would be served")
    args = parser.parse_args(argv)
    allow: dict[str, list[str]] = {}
    try:
        if args.manifest:
            approved = load_approved(args.manifest)
            roots = {**{f"files:{k}": v for k, v in approved["read"].roots.items()},
                     **{f"data:{k}": v for k, v in approved["data"].roots.items()}}
            allow = {**{f"files:{k}": v for k, v in approved["read"].allow.items()},
                     **{f"data:{k}": v for k, v in approved["data"].allow.items()}}
        else:
            roots = {**{f"files:{k}": v for k, v in parse_roots(args.read_roots).items()},
                     **{f"data:{k}": v for k, v in parse_roots(args.data_roots).items()}}
    except SourceError as error:
        print(json.dumps({"status": "FAIL", "problem": str(error)}))
        return 1
    reports = [scan_root(name, path, allow.get(name)) for name, path in sorted(roots.items())]
    for report in reports:
        if report["holdout_rows_in_served_files"]:
            report["problems"].append("served data files contain rows inside the 2025 holdout")
    broken = [r for r in reports if r["problems"]]
    review = [r for r in reports if r.get("review")]
    status = "FAIL" if broken else "REVIEW" if review else "PASS" if reports else "NO_DATA"
    print(json.dumps({"status": status, "roots": reports}, indent=2, ensure_ascii=False))
    return 1 if broken else 2 if review else 0


if __name__ == "__main__":
    sys.exit(main())
