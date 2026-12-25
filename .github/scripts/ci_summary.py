"""Joins the results of the CI test machines (job `test` in ci.yml).

Fails unless every machine reported, all saw the same tests, and each test was given to exactly one machine. That a machine
ran what it was given is covered by its own exit code, which the job checks first. The last line printed has pytest's form
("6114 passed, 49 skipped in 300.00s"): src/operational/dashboard_refresh.py reads the counts from this job's log.
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def check_plan(reports: list[dict], shards: list[str]) -> list[str]:
    """Problems with the split; an empty list means every test was given to exactly one machine."""
    names = sorted(report["shard"] for report in reports)
    if names != sorted(shards):
        return [f"expected machines {sorted(shards)}, got {names}"]
    problems = []
    every = reports[0]["all"]
    if not every:
        problems.append("no tests were collected")
    for report in reports[1:]:
        if report["all"] != every:
            problems.append(f"machine {report['shard']} collected other tests than {reports[0]['shard']}: "
                            f"{sorted(set(report['all']) ^ set(every))[:10]}")
    given = Counter(test for report in reports for test in report["chosen"])
    expected = Counter(every)
    if given != expected:
        problems.append(f"not given to exactly one machine: {sorted((given - expected) + (expected - given))[:10]}")
    return problems


def counts(junit_files: list[Path]) -> tuple[Counter, float]:
    """Results over all machines. A module skipped while collecting appears on every machine and is counted once."""
    result: Counter = Counter()
    seconds, seen = 0.0, set()
    for file in junit_files:
        for case in ET.parse(file).getroot().iter("testcase"):
            if not case.get("classname"):
                if case.get("name") in seen:
                    continue
                seen.add(case.get("name"))
            seconds += float(case.get("time") or 0)
            kinds = {child.tag for child in case}
            result["failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"] += 1
    return result, seconds


def slowest(junit_file: Path, limit: int = 6) -> str:
    """Seconds per module on one machine: the numbers for _MODULE_SECONDS in tests/conftest.py."""
    modules: Counter = Counter()
    for case in ET.parse(junit_file).getroot().iter("testcase"):
        modules[case.get("classname") or "collection"] += float(case.get("time") or 0)
    return ", ".join(f"{name} {seconds:.0f}s" for name, seconds in modules.most_common(limit)) + f" (all: {modules.total():.0f}s)"


def main(folder: str, shards: list[str]) -> int:
    root = Path(folder)
    reports = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(root.rglob("shard.json"))]
    junit = sorted(root.rglob("pytest.junit.xml"))
    problems = check_plan(reports, shards) if reports else ["no machine reported its tests"]
    if len(junit) != len(shards):
        problems.append(f"{len(junit)} result files for {len(shards)} machines")
    for problem in problems:
        print(f"::error::{problem}")
    for file in junit:
        print(f"{file.parent.name}: {slowest(file)}")
    total, seconds = counts(junit)
    parts = [f"{total[kind]} {kind}" for kind in ("failed", "passed", "skipped") if total[kind]]
    print(f"{', '.join(parts) or 'no tests ran'} in {seconds:.2f}s")
    return 1 if problems or total["failed"] or not total["passed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
