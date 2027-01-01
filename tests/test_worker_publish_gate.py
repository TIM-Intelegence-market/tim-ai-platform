import json
import subprocess
from pathlib import Path

import pytest

from scripts import worker_publish_gate as wpg

ROOT = Path(__file__).resolve().parents[1]
GOOD = '''"""Doc."""
import pytest
from src.ops import a

CASES = [1, -2, {"x": (3, None)}]


def helper(value, extra=1):
    return a.double(value) + extra


@pytest.mark.parametrize("value", [1, 2], ids=["one", "two"])
def test_double(value):
    assert helper(value) == 2 * value + 1
'''


def test_a_plain_test_file_is_accepted():
    assert wpg.test_file_blockers("tests/test_x.py", GOOD.encode()) == []


@pytest.mark.parametrize("line", [
    "print('x')", "X = open('f')", "X = [i for i in range(3)]", "X = f'{1}'", "X, Y = 1, 2", "a.b = 1", "X: int = 1", "X += 1",
    "if True:\n    X = 1", "try:\n    X = 1\nfinally:\n    X = 2", "with open('f'):\n    pass", "class TestX:\n    pass",
    "async def test_y():\n    pass", "for i in []:\n    pass", "del pytest", "'late string'",
    "pytestmark = 'x'", "pytest_plugins = ['x']", "__test__ = False", "__all__ = []",
    "def pytest_generate_tests(metafunc):\n    pass", "def setup_module():\n    pass", "def teardown_function():\n    pass",
    "def setUpModule():\n    pass", "def __getattr__(name):\n    pass",
    "@pytest.fixture(autouse=True)\ndef f():\n    pass", "@pytest.mark.skip\ndef test_y():\n    pass",
    "@pytest.mark.xfail(reason='x')\ndef test_y():\n    pass", "@pytest.mark.parametrize('v', range(3))\ndef test_y(v):\n    pass",
    "@pytest.mark.parametrize('v', [1], indirect=True)\ndef test_y(v):\n    pass",
    "@pytest.mark.parametrize('v', [1], True)\ndef test_y(v):\n    pass", "@pytest.mark.parametrize('v')\ndef test_y(v):\n    pass",
    "@pytest.mark.parametrize(1, [1])\ndef test_y():\n    pass", "@pytest.mark.parametrize('request', [1])\ndef test_y(request):\n    pass",
    "def test_y(request):\n    pass", "def test_y(capsys):\n    pass", "def test_y(caplog):\n    pass", "def testy(request):\n    pass", "def test_y(*, pytestconfig):\n    pass",
    "@pytest.mark.parametrize('v', [1])\ndef test_y(v, request):\n    pass",
    "def test_y(v=open('f')):\n    pass", "def test_y(*, v=len('x')):\n    pass", "def test_y(v: print(1)):\n    pass",
    "def test_y() -> print(1):\n    pass", "def test_double():\n    pass",
    "from src.ops.a import *", "from . import x", "from tests.test_y import z", "import tests.conftest", "import conftest",
    "from src.ops import hook as pytest_collection_modifyitems", "import os as pytest", "from src.ops import test_mode",
    "from src.ops import x as __test__", "def (", "\x00",
])
def test_anything_that_runs_on_import_or_steers_pytest_is_rejected(line):
    assert wpg.test_file_blockers("tests/test_x.py", f"{GOOD}\n\n{line}\n".encode())


@pytest.mark.parametrize("line", [
    "def test_y(tmp_path, monkeypatch):\n    pass", "@pytest.mark.parametrize('a, b', [(1, 2)])\ndef test_y(a, b):\n    pass",
    "@pytest.mark.parametrize(['a'], [[1]])\n@pytest.mark.parametrize('b', [1])\ndef test_y(a, b):\n    pass", "def other(request):\n    pass",
])
def test_ordinary_parameters_stay_allowed(line):
    assert wpg.test_file_blockers("tests/test_x.py", f"{GOOD}\n\n{line}\n".encode()) == []


HIDDEN = b"# +AAo-import os+AAo-\n"  # a comment in UTF-8, a line of code in UTF-7


@pytest.mark.parametrize("data", [
    b"# coding: utf-7\n" + HIDDEN, b"#!x\n# -*- coding: utf-7 -*-\n" + HIDDEN, b"# vim: set fileencoding=utf_7 :\n" + HIDDEN,
    b"\x0c# coding:utf-7\n" + HIDDEN, b"# coding: latin-1\n", b"# x\r# coding: utf-7\n" + HIDDEN, b"# x\ry\n", b"\xef\xbb\xbf", b"X = '\xff'\n", b"\0",
])
def test_python_must_read_the_same_text_as_the_check(repo, data):
    assert wpg.test_file_blockers("tests/test_x.py", data + GOOD.encode())
    path, base, commit, _ = repo
    for name in FIX:
        commit(FIX)
        (path / name).write_bytes(data + FIX[name].encode())
        subprocess.run(["git", "reset", "-q", "--soft", base], cwd=path, check=True)
        assert any(item.startswith(name) for item in check(path, base, commit({})))


def test_a_plain_utf8_coding_line_is_accepted():
    for line in (b"# coding: utf-8\n", b"# -*- coding: utf-8 -*-\n", b"# x\n# y\n# coding: utf-7\n"):
        assert wpg.test_file_blockers("tests/test_x.py", line + GOOD.encode()) == []


@pytest.mark.parametrize("source", ["", "X = 1\n", "def helper():\n    pass\n"])
def test_a_file_without_a_test_is_rejected(source):
    assert any("no test function" in item for item in wpg.test_file_blockers("tests/test_x.py", source.encode()))


BRANCH = "claude/issue-7-a1b2"


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                              cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(files, **modes):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "x")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    base = commit({"src/ops/a.py": "def double(v):\n    return v\n", "tests/test_old.py": "def test_old():\n    pass\n"})
    return tmp_path, base, commit, git


def check(path, base, head, branch=BRANCH, listed=("src/ops/a.py",)):
    merge = json.loads((ROOT / ".github" / "auto-merge-policy.json").read_text(encoding="utf-8"))
    merge["merge_scope"]["modify_files"] = list(listed)
    gate = json.loads((ROOT / ".github" / "pr-gate-policy.json").read_text(encoding="utf-8"))
    return wpg.commit_blockers(path, base, head, branch, gate, merge)


FIX = {"src/ops/a.py": "def double(v):\n    return 2 * v\n", "tests/test_new.py": GOOD}


def test_one_commit_with_a_listed_fix_and_a_new_test_passes(repo):
    path, base, commit, _ = repo
    head = commit(FIX)
    assert check(path, base, head) == []
    assert check(path, base, head, listed=()), "the shipped list is empty, so nothing may be published"
    assert check(path, base, head, branch="codex/other") and check(path, base, head, branch=BRANCH + "\n")


@pytest.mark.parametrize("files", [
    {"src/ops/a.py": "x = 1\n"}, {"tests/test_new.py": GOOD}, {**FIX, "src/ops/b.py": "x = 1\n"},
    {**FIX, "tests/test_old.py": "def test_old():\n    return\n"}, {**FIX, "tests/conftest.py": ""},
    {**FIX, ".github/workflows/x.yml": ""}, {**FIX, "tests/test_new.py": GOOD + "print(1)\n"}, {},
])
def test_other_changes_are_rejected(repo, files):
    path, base, commit, _ = repo
    assert check(path, base, commit(files))


def test_the_fix_must_be_one_commit_on_the_exact_base(repo):
    path, base, commit, git = repo
    first = commit(FIX)
    second = commit({"src/ops/a.py": "def double(v):\n    return v * 2\n"})
    assert check(path, base, second) == ["the fix must be exactly one commit directly on the base"]
    assert check(path, base, base) and check(path, second, first)
    git("checkout", "-q", "-b", "side", base)
    other = commit({"src/ops/a.py": "def double(v):\n    return 3 * v\n"})
    git("merge", "-q", "-s", "ours", first)
    assert check(path, other, git("rev-parse", "HEAD"))
    for bad in ("HEAD", "--all", ""):
        with pytest.raises(wpg.PublishError):
            check(path, base, bad)
    with pytest.raises(wpg.PublishError):
        check(path, base, "a" * 40)


def test_a_changed_file_mode_is_rejected(repo):
    path, base, commit, _ = repo
    (path / "src/ops/a.py").chmod(0o755)
    assert check(path, base, commit(FIX))


def report(tmp_path, name, *cases):
    file = tmp_path / name
    file.write_text("<testsuites><testsuite>" + "".join(
        f'<testcase classname="{module}" name="{test}">{inner}</testcase>' for module, test, inner in cases)
        + "</testsuite></testsuites>")
    return wpg.read_report(file)


SKIP = '<skipped type="pytest.skip" message="no numpy">x</skipped>'
OLD = (("tests.test_old", "test_a", ""), ("tests.test_old", "test_b", SKIP))
NEW = ("tests.test_new", "test_double[one]", "")


def compare(tmp_path, *head, base=OLD):
    return wpg.report_blockers(report(tmp_path, "b.xml", *base), report(tmp_path, "h.xml", *head), ["tests/test_new.py"])


def test_same_tests_plus_passing_new_ones_are_accepted(tmp_path):
    assert compare(tmp_path, *OLD, NEW) == []


@pytest.mark.parametrize("head", [
    OLD, (OLD[0], NEW), (*OLD, NEW, ("tests.test_old", "test_c", "")), (*OLD, NEW, NEW),
    (("tests.test_old", "test_a", SKIP), OLD[1], NEW), (OLD[0], ("tests.test_old", "test_b", SKIP.replace("numpy", "time")), NEW),
    (OLD[0], ("tests.test_old", "test_b", ""), NEW), (*OLD, (*NEW[:2], SKIP)), (*OLD, (*NEW[:2], "<failure/>")),
    (("tests.test_old", "test_a", "<failure/>"), OLD[1], NEW), (("tests.test_old", "test_a", "<error/>"), OLD[1], NEW),
    (*OLD, OLD[0], NEW), (*OLD, NEW, ("", "tests.test_new", "<error/>")),
])
def test_missing_changed_failing_or_foreign_tests_are_rejected(tmp_path, head):
    assert compare(tmp_path, *head)


def test_the_proof_needs_the_same_tests_alone_and_in_the_suite(tmp_path):
    def proof(red, green, full):
        named = [report(tmp_path, f"{index}.xml", *(("tests.test_new", *case) for case in cases)) for index, cases in enumerate((red, green, full))]
        named[2].update(report(tmp_path, "old.xml", *OLD))
        return wpg.proof_blockers(*named, "tests/test_new.py")

    red, good = (("a", ""), ("b", "<failure/>")), (("a", ""), ("b", ""))
    assert proof(red, good, good) == []
    for green, full in ((red, good), (good[:1], good[:1]), (good, good[:1]), ((*good, ("c", "")), (*good, ("c", ""))),
                        ((*good, ("b", "")), (*good, ("b", ""))), (good, red)):
        assert proof(red, green, full)


@pytest.mark.parametrize("message, fine", [
    ("ValueError: x", True), ("ValueError", True), ("ValueErrorExtra: x", False), ("KeyError: ValueError", False), ("assert 1 == 2", False)])
def test_the_expected_error_is_matched_as_a_whole_name(tmp_path, message, fine):
    red = report(tmp_path, "r.xml", ("tests.test_new", "a", ""), ("tests.test_new", "b", f'<failure message="{message}"/>'))
    assert (wpg.red_blockers(red, "tests/test_new.py", "ValueError") == []) is fine


def test_one_name_with_two_results_is_no_proof(tmp_path):
    cases = (("tests.test_new", "a", ""), ("tests.test_new", "b", '<failure message="ValueError"/>'))
    assert wpg.red_blockers(report(tmp_path, "r.xml", *cases), "tests/test_new.py", "ValueError") == []
    twice = report(tmp_path, "r.xml", *cases, ("tests.test_new", "b", ""))
    assert wpg.red_blockers(twice, "tests/test_new.py", "ValueError")


def test_a_red_base_or_an_already_known_new_test_cannot_be_compared(tmp_path):
    assert compare(tmp_path, *OLD, NEW, base=(*OLD, ("tests.test_old", "test_z", "<failure/>")))
    assert compare(tmp_path, *OLD, NEW, base=(*OLD, NEW))


@pytest.mark.parametrize("text", [
    "", "<testsuites/>", "<x", '<testsuite><testcase name="a"/></testsuite>', '<testsuite><testcase classname="a"/></testsuite>',
    '<!DOCTYPE x [<!ENTITY a "b">]><testsuite><testcase classname="a" name="b"/></testsuite>',
])
def test_unreadable_reports_fail_closed(tmp_path, text, capsys):
    (tmp_path / "r.xml").write_text(text)
    with pytest.raises(wpg.PublishError):
        wpg.read_report(tmp_path / "r.xml")
    arguments = ["reports", "--base-report", str(tmp_path / "r.xml"), "--head-report", str(tmp_path / "no.xml"), "--new-file", "x"]
    assert wpg.main(arguments) == 1 and json.loads(capsys.readouterr().out)["ok"] is False


def test_the_shipped_policies_reject_every_commit_on_the_command_line(repo, capsys):
    path, base, commit, _ = repo
    code = wpg.main(["commit", "--repository", str(path), "--base", base, "--head", commit(FIX), "--branch", BRANCH,
                     "--policy", str(ROOT / ".github/auto-merge-policy.json"),
                     "--gate-policy", str(ROOT / ".github/pr-gate-policy.json")])
    answer = json.loads(capsys.readouterr().out)
    assert code == 1 and answer["problems"] == ["src/ops/a.py: outside the automatic scope", "no fix in a listed file"]
