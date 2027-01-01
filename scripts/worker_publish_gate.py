"""Checks a worker fix before anything of it is pushed (docs/AUTO_MERGE_PLAN.md, step "publish").

`commit`: exactly one commit on the fixed base, allowed by the same path gate and merge scope the merge controller uses,
and every new test file does nothing when it is imported.
`reports`: the JUnit reports of base and head show the same existing tests with the same results, plus passing new ones.

The script never runs worker code. The reports come from a process that did, so they are a check against mistakes and
careless weakening, not proof against a hostile test; the isolated run and the independent review stand beside it.
Exit 0 means no objection, 1 means rejected or unreadable. Output names rules and paths only, never file contents.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

from scripts import auto_merge_controller, pr_gate

MAX_REPORT_BYTES = 50_000_000
FIXTURES = {"monkeypatch", "tmp_path"}  # others lead to `request` and with it to pytest itself, `capsys` included


class PublishError(RuntimeError):
    """The check could not be completed; the caller must not publish."""


def _literal(node: ast.AST | None) -> bool:
    """A value that runs no code when it is evaluated."""
    if node is None or isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_literal(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(key is not None and _literal(key) for key in node.keys) and all(map(_literal, node.values))
    return isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant)


def _reserved(name: str) -> bool:
    """Names pytest or Python treats specially in a module."""
    return name.lower().startswith(("pytest", "__", "setup", "teardown"))


def _parametrize(node: ast.expr) -> set[str] | None:
    """The argument names of a plain parametrize(names, values, ids=...), None for anything else."""
    if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "pytest.mark.parametrize" and len(node.args) == 2
            and all(map(_literal, node.args)) and all(item.arg == "ids" and _literal(item.value) for item in node.keywords)):
        return None
    names = ast.literal_eval(node.args[0])
    names = names.split(",") if isinstance(names, str) else names
    if not isinstance(names, (list, tuple)) or not all(isinstance(name, str) for name in names):
        return None
    return {name.strip() for name in names}


def _function_problem(node: ast.FunctionDef) -> str | None:
    arguments = node.args
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
    if _reserved(node.name):
        return "reserved function name"
    named = [_parametrize(item) for item in node.decorator_list]
    if None in named:
        return "only pytest.mark.parametrize with plain names and values may decorate a function"
    given = {name for names in named for name in names or ()}
    if node.name.startswith("test") and ("request" in given or any(
            item is not None and item.arg not in given | FIXTURES for item in every)):
        return "a test may only take its own parameters and " + ", ".join(sorted(FIXTURES))
    if not all(map(_literal, [*arguments.defaults, *arguments.kw_defaults])):
        return "default values must be plain values"
    if node.returns or any(item is not None and item.annotation for item in every) or getattr(node, "type_params", None):
        return "annotations are evaluated on import"
    return None


def _import_problem(node: ast.Import | ast.ImportFrom) -> str | None:
    if isinstance(node, ast.ImportFrom) and node.level:
        return "relative import"
    modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [alias.name for alias in node.names]
    if any(part in {"conftest", "tests"} for module in modules for part in module.split(".")):
        return "import of test helpers"
    for alias in node.names:
        bound = alias.asname or alias.name.split(".")[0]
        plain_pytest = isinstance(node, ast.Import) and alias.name == bound == "pytest"
        future = isinstance(node, ast.ImportFrom) and node.module == "__future__"
        if alias.name == "*" or (_reserved(bound) and not plain_pytest and not future):
            return "import binds a reserved name"
        if bound.startswith("test"):
            return "imported names must not look like tests"
    return None


def encoding_blockers(path: str, data: bytes) -> list[str]:
    """Python must read exactly the text that this check and the reviewer see: UTF-8, whatever a coding line may say."""
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return [f"{path}: not UTF-8"]
    if b"\r" in data or b"\0" in data or data.startswith(b"\xef\xbb\xbf"):
        return [f"{path}: carriage return, null byte or byte order mark"]
    for line in data.split(b"\n")[:2]:  # the only lines in which Python looks for a coding line
        if re.search(rb"coding[:=]", line) and not re.fullmatch(rb"# (-\*- )?coding: utf-8( -\*-)?", line):
            return [f"{path}: coding line other than UTF-8"]
    return []


def test_file_blockers(path: str, data: bytes) -> list[str]:
    """A new test file may hold a docstring, imports, plain constants and functions; nothing else runs on import."""
    if problems := encoding_blockers(path, data):
        return problems
    try:
        source = data.decode("utf-8")
        body = ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [f"{path}: not readable as Python"]
    blockers, names = [], []
    for index, node in enumerate(body):
        problem = None
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            problem = _import_problem(node)
        elif isinstance(node, ast.FunctionDef):
            problem = _function_problem(node)
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            if not _literal(node.value) or not all(isinstance(item, ast.Name) and not _reserved(item.id) for item in node.targets):
                problem = "only plain constants may be assigned"
        elif not (index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            problem = "only imports, constants and functions are allowed"
        if problem:
            blockers.append(f"{path}:{node.lineno}: {problem}")
    if len(set(names)) != len(names):
        blockers.append(f"{path}: a function is defined twice, the first one would never run")
    if not any(name.startswith("test_") for name in names):
        blockers.append(f"{path}: no test function")
    return blockers


def commit_blockers(repository: Path, base: str, head: str, branch: str, gate_policy: dict[str, Any],
                    merge_policy: dict[str, Any]) -> list[str]:
    """Same rules as the merge controller, applied before the first push."""
    if not all(auto_merge_controller.SHA.fullmatch(sha) for sha in (base, head)):
        raise PublishError("base and head must be full commit SHAs")

    def git(*args: str) -> bytes:
        try:
            return subprocess.run(["git", *args], cwd=repository, check=True, capture_output=True, timeout=120).stdout
        except (subprocess.SubprocessError, OSError) as error:
            raise PublishError(f"git {args[0]} failed") from error

    if git("rev-list", "--parents", "-n", "1", head).decode().split() != [head, base]:
        return ["the fix must be exactly one commit directly on the base"]
    blockers = []
    if not all(re.fullmatch(policy, branch) for policy in (gate_policy["applies_to_branch_regex"],
                                                           merge_policy["head_branch_regex"])):
        blockers.append("branch name is outside the worker pattern")  # the gate would not apply to it at all
    entries = pr_gate.diff_entries(repository, base, head)
    blockers += pr_gate.evaluate(entries, gate_policy) + auto_merge_controller.scope_blockers(entries, merge_policy)
    for entry in entries:
        if entry.status in {"A", "M"} and entry.path.endswith(".py"):
            check = test_file_blockers if entry.status == "A" else encoding_blockers
            blockers += check(entry.path, git("cat-file", "blob", entry.new_sha))
    return blockers


def read_report(path: Path) -> dict[tuple[str, str], list[str]]:
    try:
        if path.stat().st_size > MAX_REPORT_BYTES:
            raise PublishError("test report is too large")
        return parse_report(path.read_bytes())
    except OSError as error:
        raise PublishError("test report is unreadable") from error


def parse_report(data: bytes) -> dict[tuple[str, str], list[str]]:
    """Every test of a JUnit report with its results: passed, error, failed or skipped with the reason."""
    try:
        if b"<!" in data.replace(b"<![CDATA[", b""):
            raise PublishError("test report contains a document type")
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as error:
        raise PublishError("test report is unreadable") from error
    results: dict[tuple[str, str], list[str]] = defaultdict(list)
    for case in root.iter("testcase"):
        name, module = case.get("name"), case.get("classname")
        if not name or module is None:
            raise PublishError("test report has a test without a name")
        skipped, failure = case.find("skipped"), case.find("failure")
        if case.find("error") is not None:
            results[module, name].append("error")
        elif failure is not None:
            results[module, name].append(f"failed: {failure.get('message')}")
        elif skipped is not None:
            results[module, name].append(f"skipped: {skipped.get('type')}: {skipped.get('message')}")
        else:
            results[module, name].append("passed")
    if not results:
        raise PublishError("test report is empty")
    return {key: sorted(value) for key, value in results.items()}


def _broken(results: list[str]) -> bool:
    return any(result.startswith(("failed", "error")) for result in results)


def red_blockers(report: dict[tuple[str, str], list[str]], new_file: str, expected_error: str) -> list[str]:
    """The new tests on the unfixed base: one fails for the expected reason, one healthy case passes, nothing else breaks."""
    module = new_file.removesuffix(".py").replace("/", ".")
    if any(key[0] != module for key in report):
        return ["the red run contains foreign tests"]
    results = [result for values in report.values() for result in values]
    # pytest writes a bare `assert` failure as "assert ..." and every other exception as "Type: message"
    expected = re.compile(rf"failed: {re.escape(expected_error)}(:|\s|$)" + ("|failed: assert " if expected_error == "AssertionError" else ""))
    failed = [result for result in results if result != "passed"]
    blockers = []
    if any(len(values) != 1 for values in report.values()):
        blockers.append("a new test reports more than one result on the base")
    if not failed:
        blockers.append("the new test does not show the fault on the base")
    if not all(expected.match(result) for result in failed):
        blockers.append("the new test fails on the base for another reason than the fault")
    if "passed" not in results:
        blockers.append("the new test has no healthy case that already passes on the base")
    return blockers


def proof_blockers(red: dict[tuple[str, str], list[str]], green: dict[tuple[str, str], list[str]],
                   full: dict[tuple[str, str], list[str]], new_file: str) -> list[str]:
    """The very tests that showed the fault must pass once each on the fix, run alone as before and in the whole suite."""
    module = new_file.removesuffix(".py").replace("/", ".")
    blockers = []
    if set(green) != set(red) or any(results != ["passed"] for results in green.values()):
        blockers.append("the new tests do not all pass on the fix when they run alone as they did on the base")
    if {key: results for key, results in full.items() if key[0] == module} != green:
        blockers.append("the new tests behave differently alone and in the whole suite")
    return blockers


def report_blockers(base: dict[tuple[str, str], list[str]], head: dict[tuple[str, str], list[str]],
                    new_files: Sequence[str]) -> list[str]:
    """Existing tests must all still run with the same result; the only additions are passing tests of the new files."""
    modules = {path.removesuffix(".py").replace("/", ".") for path in new_files}
    blockers = [f"{module}::{name}: failed" for (module, name), results in head.items() if _broken(results)]
    if any(map(_broken, base.values())):
        blockers.append("the base itself has failing tests, so nothing can be compared")
    for (module, name), results in base.items():
        if (module, name) not in head:
            blockers.append(f"{module}::{name}: no longer runs")
        elif head[module, name] != results and not _broken(head[module, name]):
            blockers.append(f"{module}::{name}: different result than on the base")
    added = {key: results for key, results in head.items() if key not in base}
    for (module, name), results in added.items():
        if module not in modules:
            blockers.append(f"{module}::{name}: appears outside the new test files")
        elif results != ["passed"] and not _broken(results):
            blockers.append(f"{module}::{name}: new test did not pass exactly once")
    for module in sorted(modules - {module for module, _ in added}):
        blockers.append(f"{module}: no new test ran")
    if not modules:
        blockers.append("no new test file named")
    return blockers


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commit = commands.add_parser("commit")
    commit.add_argument("--repository", type=Path, required=True)
    for name in ("--base", "--head", "--branch"):
        commit.add_argument(name, required=True)
    commit.add_argument("--policy", type=Path, required=True, help="merge policy taken from the base")
    commit.add_argument("--gate-policy", type=Path, required=True, help="path-gate policy taken from the base")
    reports = commands.add_parser("reports")
    reports.add_argument("--base-report", type=Path, required=True)
    reports.add_argument("--head-report", type=Path, required=True)
    reports.add_argument("--new-file", action="append", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "commit":
            problems = commit_blockers(args.repository, args.base, args.head, args.branch,
                                       pr_gate.load_policy(args.gate_policy), auto_merge_controller.load_policy(args.policy))
        else:
            problems = report_blockers(read_report(args.base_report), read_report(args.head_report), args.new_file)
    except (PublishError, pr_gate.GateError, auto_merge_controller.ControllerError) as error:
        print(json.dumps({"ok": False, "problems": [f"failed closed: {error}"]}))
        return 1
    print(json.dumps({"ok": not problems, "problems": problems}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
