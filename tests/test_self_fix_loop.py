"""The self-fix loop against a real git repository and a GitHub that only exists in memory."""
import copy
import fcntl
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import auto_merge_controller as amc
from scripts import self_fix_loop as sfl
from scripts import self_fix_resolve as sfx
from scripts import self_fix_review as sfr

ROOT = Path(__file__).resolve().parents[1]
REPO = "owner/repo"
START = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)
BUG, FIXED = "def double(v):\n    return v + 2\n", "def double(v):\n    return 2 * v\n"
TEST = "from src.ops import a\n\n\ndef test_healthy():\n    assert a.double(2) == 4\n\n\ndef test_fault():\n    assert a.double(3) == 6\n"


def stamp(at):
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                          cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


class FakeHub:
    """GitHub as the loop sees it. `lost` names calls that take effect but whose answer never arrives; `down` fails first."""

    def __init__(self, origin):
        self.repo, self.origin = REPO, origin
        self.time, self.pulls, self.notes, self.status = START, [], [], {}
        self.control = {"id": 9000, "number": 900, "state": "open", "user": {"login": "tim-owner"}, "created_at": "2027-01-01T08:00:00Z"}
        self.events, self.runs, self.closed_extra = [], {}, []
        self.lost, self.down, self.calls = set(), set(), []
        self.hidden = False  # the search finds no pull request for a while
        self.saw = lambda answers: None

    def _seen(self, pulls):
        self.saw(pulls)  # as the real one does with every answer
        return pulls

    def _call(self, name):
        self.calls.append(name)
        if name in self.down:
            raise amc.ApiError("down")

    def _answer(self, name):
        if name in self.lost:
            raise amc.ApiError("answer lost")

    def now(self):
        self._call("now")
        return self.time

    def issue(self, number):
        self._call("issue")
        return copy.deepcopy(self.control)

    def issue_events(self, number):
        return copy.deepcopy(self.events)

    def ledger(self, spec):
        self._call("ledger")
        return copy.deepcopy(self.notes)

    def workflow_run(self, number):
        return {"status": self.runs[number]}

    def closed_pulls_since(self, base, since):
        self._call("closed_pulls_since")
        return self._seen(copy.deepcopy([pull for pull in self.pulls if pull["state"] == "closed" and pull["updated_at"] >= stamp(since)]))

    def push(self, repository, sha, branch):
        self._call("push")
        git(repository, "push", "-q", str(self.origin), f"{sha}:refs/heads/{branch}")
        self._answer("push")

    def branch_sha(self, branch):
        self._call("branch_sha")
        return git(self.origin, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}") or None

    def branches_of(self, run):
        return [name for name in git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() if name.endswith(f"-{run}")]

    def pulls_of(self, branch):
        self._call("pulls_of")
        return [] if self.hidden else self._seen(copy.deepcopy([pull for pull in self.pulls if pull["head"]["ref"] == branch]))

    def pull(self, number):
        return self.pull_of(number, None)

    def pull_of(self, number, branch):
        return self._seen([copy.deepcopy(next(pull for pull in self.pulls if pull["number"] == number))])[0]

    def add_pull(self, branch, state="open"):
        pull = {"number": 50 + len(self.pulls), "state": state, "merged_at": None, "merge_commit_sha": None, "updated_at": stamp(self.time),
                "head": {"ref": branch, "sha": self.branch_sha(branch)}, "base": {"ref": "platform-main"}}
        self.pulls.append(pull)
        return pull

    def create_pull(self, branch, base, title, body):
        self._call("create_pull")
        self.text = title + body
        pull = self.add_pull(branch)
        self._answer("create_pull")
        return pull["number"]

    def close_pull(self, number):
        self._call("close_pull")
        next(pull for pull in self.pulls if pull["number"] == number).update(state="closed", updated_at=stamp(self.time))

    def merge(self, pull):
        pull.update(state="closed", merged_at=stamp(self.time), updated_at=stamp(self.time), merge_commit_sha="e" * 40)

    def commit_status(self, sha):
        entry = self.status.get(sha)
        return {"statuses": [entry] if entry else []}

    def set_status(self, head, state, text):
        self.status[head] = {"id": len(self.calls) + 1000, "context": "tim-review/head", "state": state, "description": text,
                             "creator": {"id": 616}}
        self.calls.append(f"status {state}")


class FakeCommands:
    def __init__(self, hub):
        self.hub, self.answers, self.log, self.measured = hub, {"fix": FIXED, "test": TEST}, [], "pending"
        self.verdict, self.hooks, self.fail = "PASS", {}, set()
        self.real_tests = False  # the known good answer gets its known report; only the build tests start pytest

    def run(self, name, arguments, data, still_on=lambda: True):
        step = " ".join([name, *arguments[:1]]) if name == "reviewer" else name
        if not still_on():
            raise sfl.Rejected("switched off")
        self.log.append(step)
        self.hooks.get(step, lambda: None)()
        if step in self.fail:
            raise sfl.Rejected(f"{name} ended with an error")
        if not still_on():
            raise sfl.Rejected("switched off")
        if name == "builder":
            self.request = json.loads(data)
            return self.answers if isinstance(self.answers, bytes) else json.dumps(self.answers).encode()
        if name == "tester":
            return self.test(arguments, data)
        if name == "measure":
            return json.dumps({"run": json.loads(data)["run"], "result": self.measured}).encode()
        if step == "reviewer judge":
            return json.dumps({**json.loads(data.split(b"\n")[0]), "schema": "TIM_VERDICT_V1", "verdict": self.verdict}).encode()
        asked = json.loads(data)
        if step == "reviewer pass":
            self.hub.set_status(asked["head"], "success", f"PASS {asked['key']}")
        else:
            self.hub.set_status(asked["head"], "failure", f"WITHDRAWN {asked['run']}")
        return b""

    def test(self, arguments, data):
        if not self.real_tests:
            fixed = FIXED.encode() in data
            new = next((name for name in (self.request["test_file"],) if name.encode() in data), None)
            cases = [] if arguments else [("tests.test_old", "test_old", "")]
            if new:
                module = new.removesuffix(".py").replace("/", ".")
                cases += [(module, "test_healthy", ""), (module, "test_fault", "" if fixed else '<failure message="assert 5 == 6"/>')]
            return ("<testsuite>" + "".join(f'<testcase classname="{a}" name="{b}">{c}</testcase>' for a, b, c in cases) + "</testsuite>").encode()
        import io
        import tarfile
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            tarfile.open(fileobj=io.BytesIO(data)).extractall(folder, filter="data")
            report = Path(folder) / "r.xml"
            subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *(arguments or ["tests"])],
                           cwd=folder, capture_output=True, env={**os.environ, "PYTHONPATH": folder}, timeout=60)
            return report.read_bytes()


@pytest.fixture
def world(tmp_path):
    origin = tmp_path / "origin"
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "platform-main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    policy = json.loads((ROOT / sfl.POLICY).read_text(encoding="utf-8"))
    policy.update(enabled=True, worker_logins=["tim-worker"], merger_app_id=4242,
                  reviewer_status={"context": "tim-review/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 5151},
                  control_issue={"number": 900, "owner_logins": ["tim-owner"]},
                  merge_ledger={"context": "tim-merge/reservation", "creator_id": 424, "commit": "f" * 40})
    policy["merge_scope"]["modify_files"] = ["src/ops/a.py"]
    files = {sfl.POLICY: json.dumps(policy), sfl.GATE_POLICY: (ROOT / sfl.GATE_POLICY).read_text(encoding="utf-8"),
             "src/ops/a.py": BUG, "tests/test_old.py": "def test_old():\n    pass\n"}

    def commit(changes):
        for name, text in changes.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(text)
        git(work, "add", "-A")
        git(work, "commit", "-q", "-m", "x")
        git(work, "push", "-q", "origin", "HEAD:platform-main")

    commit(files)
    clone, inbox, state = tmp_path / "clone", tmp_path / "inbox", tmp_path / "state"
    git(tmp_path, "clone", "-q", "--bare", str(origin), str(clone))
    git(clone, "config", f"url.{origin}.insteadOf", f"https://github.com/{REPO}.git")
    inbox.mkdir()
    (state / "archive").mkdir(parents=True)
    sfl.Store(state).replace(state / "checkpoint.json", {"checked_until": "2027-01-09T00:00:00Z"})
    sfl.Store(state).keep_merges({})
    config = {"repo": REPO, "base_branch": "platform-main", "repository": str(clone), "state": str(state), "inbox": str(inbox),
              "operator_uid": os.getuid(), "author": "TIM Worker <tim-worker@example.invalid>"}

    class World:
        pass

    result = World()
    result.__dict__.update(origin=origin, clone=clone, inbox=inbox, state=state, config=config, commit=commit, policy=policy,
                           store=sfl.Store(state), hub=FakeHub(origin))
    result.commands = FakeCommands(result.hub)
    result.loop = sfl.Loop(config, result.store, result.hub, result.commands)
    result.tick = lambda hours=0.0: (setattr(result.hub, "time", result.hub.time + timedelta(hours=hours)), result.loop.tick())[1]
    result.archived = lambda: [item["state"] for item in result.store.archived()]
    result.slip = lambda name="1.json", **change: write_slip(inbox / name, **change)
    result.slip()
    return result


def write_slip(path, **change):
    path.write_text(json.dumps({"schema": "TIM_FAULT_V1", "fault": 7, "file": "src/ops/a.py", "description": "double(3) ergibt 5 GEHEIM",
                                "expected_error": "AssertionError", **change}))
    path.chmod(0o600)


def finish(world, limit=8):
    """Tick with long pauses until the attempt is over."""
    for _ in range(limit):
        if world.store.current() is None:
            return
        world.tick(0.5)
    raise AssertionError(world.store.current())


def switch_off(world):
    world.hub.control["state"] = "closed"
    world.hub.events = [{"id": 1, "event": "closed", "actor": {"login": "tim-owner"}, "created_at": "2027-01-10T11:00:00Z"}]


def switch_off_and_on(world):
    switch_off(world)
    world.hub.control["state"] = "open"
    world.hub.events.append({"id": 2, "event": "reopened", "actor": {"login": "tim-owner"}, "created_at": "2027-01-10T11:00:00Z"})


# --- the good way -------------------------------------------------------------------------------------------------------

def test_one_fault_goes_from_slip_to_measured_and_only_then_the_next_may_start(world):
    world.commands.real_tests = True
    assert world.tick() == "published"
    world.commands.real_tests = False
    record = world.store.current()
    assert world.commands.log == ["builder", *["tester"] * 5, "reviewer judge", "reviewer pass"]
    assert git(world.origin, "rev-parse", f"{record['head']}^") == record["base"]
    assert git(world.origin, "diff", "--name-only", record["base"], record["head"]).split() == ["src/ops/a.py", record["test"]]
    assert "Signed-off-by: TIM Worker <tim-worker@example.invalid>" in git(world.origin, "log", "-1", "--format=%B", record["head"])
    assert "GEHEIM" not in world.hub.text and "GEHEIM" in world.commands.request["description"]
    assert world.hub.status[record["head"]]["description"] == "PASS issue-9000"
    assert world.tick(1) == "waiting: open pull request"
    world.hub.merge(world.hub.pulls[0])
    assert world.tick() == "merged" and world.tick() == "merged: measurement pending"
    world.slip("2.json", fault=8)
    assert world.tick(30) == "merged: measurement pending" and world.commands.log.count("builder") == 1
    world.commands.measured = "fixed"
    assert world.tick() == "measured" and world.archived() == ["measured"]
    assert world.tick() == "published" and world.store.current()["fault"] == 8  # slip 1 is done, slip 2 is next


def test_the_shipped_policy_starts_nothing(world):
    world.commit({sfl.POLICY: (ROOT / sfl.POLICY).read_text(encoding="utf-8")})
    assert world.tick() == "idle: disabled by policy" and world.commands.log == [] and world.store.current() is None


# --- before publishing --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("answers", [
    b"", b"[]", b"{}", {"fix": 1, "test": TEST}, {"fix": BUG, "test": TEST}, {"fix": "", "test": TEST}, {"fix": FIXED, "test": ""},
    {"fix": FIXED, "test": TEST.replace("import a\n", "import a\nX = len('a')\n")},              # harmless, but runs on import
    {"fix": FIXED, "test": TEST.replace("== 6", "== 5")},                                         # green on the base
    {"fix": FIXED, "test": TEST.replace("a.double(3)", "a.missing(3)")},                          # red for another reason
    {"fix": FIXED, "test": TEST.replace("a.double(2) == 4", "a.double(4) == 8")},                 # no healthy case
    {"fix": "def double(v):\n    return 0\n", "test": TEST},                                      # not fixed
    {"fix": "def double(v):\n    return (\n", "test": TEST},
])
def test_a_bad_build_is_discarded_and_nothing_leaves_the_machine(world, answers):
    world.commands.answers, world.commands.real_tests = answers, True
    assert world.tick() == "discarded" and world.archived() == ["discarded"]
    assert "push" not in world.hub.calls and "reviewer judge" not in world.commands.log


def test_a_test_that_only_passes_in_company_is_no_proof(world):
    """Red alone, green in the whole suite, and the fault is still there."""
    world.commands.real_tests = True
    trick = ("import sys\n\n\ndef test_healthy():\n    pass\n\n\ndef test_fault():\n"
             "    assert any(name.endswith('test_old') for name in sys.modules)\n")
    world.commands.answers = {"fix": BUG + "# nothing\n", "test": trick}
    assert world.tick() == "discarded" and world.store.archived()[0]["reason"] == "the new test does not prove the repair"


def test_a_fix_that_only_keeps_old_tests_green_beside_the_new_test_is_discarded(world):
    original = world.commands.test

    def test(arguments, data):
        answer, new = original(arguments, data), world.commands.request["test_file"].encode() in data
        return answer if arguments or new or FIXED.encode() not in data else answer.replace(b"test_old</", b"x</").replace(
            b'name="test_old"></testcase>', b'name="test_old"><failure message="x"/></testcase>')

    world.commands.test = test
    assert world.tick() == "discarded" and "push" not in world.hub.calls


def test_an_existing_test_that_breaks_stops_the_fix(world):
    world.commands.real_tests = True
    world.commit({"tests/test_old.py": "from src.ops import a\n\n\ndef test_old():\n    assert a.double(1) == 3\n"})
    assert world.tick() == "discarded" and "push" not in world.hub.calls


@pytest.mark.parametrize("verdict", ["FAIL", "", None])
def test_without_a_passing_review_nothing_is_published(world, verdict):
    world.commands.verdict = verdict
    assert world.tick() == "discarded" and "push" not in world.hub.calls


def test_a_verdict_for_another_commit_does_not_count(world):
    original = world.commands.run
    world.commands.run = lambda name, arguments, data, *rest: (
        original(name, arguments, data, *rest).replace(b'"head": "', b'"head": "0') if arguments == ["judge"]
        else original(name, arguments, data, *rest))
    assert world.tick() == "discarded" and "push" not in world.hub.calls


@pytest.mark.parametrize("step", ["builder", "tester", "reviewer judge"])
@pytest.mark.parametrize("change", [switch_off, switch_off_and_on])
def test_switching_off_during_build_or_review_publishes_nothing(world, step, change):
    world.commands.hooks[step] = lambda: change(world)
    assert world.tick() == "discarded" and "push" not in world.hub.calls


def test_switching_off_during_the_last_look_at_the_base_pushes_nothing(world):
    original, calls = world.loop.fetch_base, []
    world.loop.fetch_base = lambda branch: (original(branch), calls.append(1), switch_off(world) if len(calls) == 2 else None)[0]
    assert world.tick() == "discarded" and "push" not in world.hub.calls


def test_switching_off_before_the_builder_starts_it_never(world):
    original = world.store.reserve
    world.store.reserve = lambda record: (original(record), switch_off(world))
    assert world.tick() == "discarded" and world.commands.log == []


def test_a_moved_base_discards_the_build(world):
    world.commands.hooks["reviewer judge"] = lambda: world.commit({"docs/x.md": "x"})
    assert world.tick() == "discarded" and "push" not in world.hub.calls


@pytest.mark.parametrize("state", ["reserved", "built", "reviewed"])
def test_a_crash_before_publishing_discards_the_attempt(world, state):
    step = {"reserved": "builder", "built": "reviewer judge", "reviewed": None}[state]
    if step:
        world.commands.hooks[step] = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
    else:
        world.loop.publish = lambda *_: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        world.tick()
    assert world.store.current()["state"] == state
    world.commands.hooks = {}
    assert world.tick() == "discarded" and "push" not in world.hub.calls


# --- limits and the reservation ----------------------------------------------------------------------------------------

def test_one_attempt_in_24_hours_and_two_per_slip(world):
    world.commands.verdict = "FAIL"
    assert world.tick() == "discarded"
    assert world.tick(23) == "idle: daily limit"
    assert world.tick(2) == "discarded"
    assert world.tick(25) == "idle: no fault slip" and world.commands.log.count("builder") == 2


def test_the_day_counts_from_the_reservation_not_from_before_the_checks(world):
    original = world.hub.ledger
    world.hub.ledger = lambda spec: (setattr(world.hub, "time", world.hub.time + timedelta(minutes=5)), original(spec))[1]
    world.commands.verdict = "FAIL"
    world.tick()
    assert world.store.archived()[0]["reserved_at"] == stamp(START + timedelta(minutes=5))


def test_a_missing_or_unreadable_archive_is_not_an_empty_one(world):
    world.commands.verdict = "FAIL"
    world.tick()
    (world.state / "archive").rename(world.state / "gone")
    with pytest.raises(sfl.LoopError, match="archive"):
        world.tick(1)
    assert world.commands.log.count("builder") == 1


def test_a_crash_while_reserving_leaves_no_half_record(world, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(sfl.json, "dump", lambda *_, **__: (_ for _ in ()).throw(KeyboardInterrupt()))
        with pytest.raises(KeyboardInterrupt):
            world.tick()
    assert world.store.current() is None and world.tick() == "published"


def test_a_leftover_that_is_linked_to_the_record_is_never_written_through(world):
    world.store.reserve({"state": "reserved", "run": "a"})
    os.link(world.store.current_path, world.state / "current.tmp")  # stopped between linking and removing
    with pytest.raises(sfl.LoopError):
        world.store.reserve({"state": "reserved", "run": "b"})
    assert world.store.current()["run"] == "a"


def test_only_one_process_works_and_a_living_push_keeps_the_lock(world):
    with world.store.lock() as mine:
        assert mine
        child = subprocess.Popen(["sleep", "30"], pass_fds=[world.store.lock_fd])
    other = sfl.Loop(world.config, sfl.Store(world.state), world.hub, world.commands)
    try:
        assert other.tick() == "busy"
    finally:
        child.kill()
        child.wait()
    assert other.tick() == "published"


def test_every_github_call_hands_the_lock_to_its_child():
    seen = []

    def runner(command, **options):
        seen.append(options["pass_fds"])
        return subprocess.CompletedProcess(command, 0, '{"number": 5}', "")

    hub = sfl.Hub(REPO, runner)
    hub.keep_open = lambda: 7
    assert hub.create_pull("b", "platform-main", "t", "x") == 5
    hub.push(Path("/"), "a" * 40, "claude/issue-1-x")
    assert seen == [[7], [7]]


def test_a_second_reservation_is_impossible(world):
    world.store.reserve({"state": "reserved", "run": "a"})
    with pytest.raises(sfl.LoopError):
        world.store.reserve({"state": "reserved", "run": "b"})
    assert world.store.current()["run"] == "a"


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"state": "odd"}'])
def test_an_unreadable_record_blocks_everything(world, text):
    world.store.current_path.write_text(text)
    with pytest.raises(sfl.LoopError):
        world.tick()
    assert world.commands.log == [] and world.store.current_path.read_text() == text


def test_an_open_merge_reservation_of_this_switch_on_blocks_a_new_build(world):
    world.hub.notes = [{"state": "pending", "description": f"issue-9000 pr=1 sha={'a' * 40} run=5-{'0' * 16}"}]
    assert world.tick() == "idle: unfinished merge"
    switch_off_and_on(world)
    assert world.tick() == "published"


@pytest.mark.parametrize("change", [
    {"file": "src/ops/b.py"}, {"file": "../x"}, {"schema": "x"}, {"fault": 0}, {"fault": True}, {"fault": "7"}, {"description": " "},
    {"expected_error": "x y"}, {"extra": 1},
])
def test_a_malformed_slip_blocks(world, change):
    world.slip(**change)
    with pytest.raises(sfl.LoopError):
        world.tick()
    assert world.store.current() is None


def test_a_slip_from_someone_else_blocks(world):
    (world.inbox / "1.json").chmod(0o666)
    with pytest.raises(sfl.LoopError):
        world.tick()
    world.slip()
    world.config["operator_uid"] = os.getuid() + 1
    with pytest.raises(sfl.LoopError):
        world.tick()
    world.config["operator_uid"] = os.getuid()
    (world.inbox / "1.json").rename(world.inbox / "real")
    (world.inbox / "1.json").symlink_to(world.inbox / "real")
    with pytest.raises(sfl.LoopError):
        world.tick()


# --- after publishing has begun ----------------------------------------------------------------------------------------

def test_never_pushed_needs_two_readings_ten_minutes_apart(world):
    world.hub.down = {"push"}
    assert world.tick().startswith("publishing interrupted")
    assert world.tick() == "waiting: no branch" and world.tick(0.1) == "waiting: no branch"
    world.hub.time -= timedelta(hours=5)  # a clock that runs backwards proves nothing
    assert world.tick() == "waiting: no branch"
    assert world.tick(5.3) == "discarded" and world.archived() == ["discarded"]


@pytest.mark.parametrize("lost", ["push", "create_pull"])
def test_a_lost_answer_ends_the_attempt_without_a_second_build(world, lost):
    world.hub.lost = {lost}
    assert world.tick().startswith("publishing interrupted")
    world.hub.lost = set()
    finish(world)
    assert world.archived() == ["ended-unmerged"] and world.commands.log.count("builder") == 1
    assert all(pull["state"] == "closed" for pull in world.hub.pulls) and "reviewer pass" not in world.commands.log
    assert world.hub.branch_sha(world.store.archived()[0]["branch"])  # the branch stays


@pytest.mark.parametrize("change", [switch_off, switch_off_and_on])
@pytest.mark.parametrize("call", ["push", "create_pull"])
def test_switching_off_while_publishing_stops_every_later_step_and_still_cleans_up(world, change, call):
    original = getattr(world.hub, call)
    setattr(world.hub, call, lambda *args: (original(*args), change(world))[0])
    assert world.tick().startswith("publishing interrupted")
    assert "reviewer pass" not in world.commands.log and (call == "create_pull") == bool(world.hub.pulls)
    finish(world)
    assert world.archived() == ["ended-unmerged"]


@pytest.mark.parametrize("cause", ["off", "new key", "closed", "old base", "too long"])
def test_an_open_pull_request_that_can_no_longer_be_merged_is_withdrawn_and_closed(world, cause):
    assert world.tick() == "published"
    {"off": lambda: switch_off(world), "new key": lambda: switch_off_and_on(world), "closed": lambda: world.hub.close_pull(50),
     "old base": lambda: world.commit({"docs/x.md": "x"}), "too long": lambda: setattr(world.hub, "time", START + timedelta(hours=7))}[cause]()
    assert world.tick() == "finishing: review withdrawn"
    head = world.store.current()["head"]
    assert world.hub.status[head]["state"] == "failure"
    finish(world)
    assert world.archived() == ["ended-unmerged"] and world.hub.pulls[0]["state"] == "closed"


def test_once_finishing_has_begun_a_restart_never_goes_back_to_waiting(world):
    world.tick()
    switch_off(world)
    world.commands.fail = {"reviewer withdraw"}
    with pytest.raises(sfl.LoopError):
        world.tick()
    world.hub.control["state"], world.hub.events, world.commands.fail = "open", [], set()  # same switch-on as before
    assert world.tick() == "finishing: review withdrawn"


def test_a_merge_between_reading_and_closing_wins(world):
    world.tick()
    switch_off(world)
    world.tick()
    original = world.hub.close_pull
    world.hub.close_pull = lambda number: (world.hub.merge(world.hub.pulls[0]), original(number))
    world.tick(0.5)
    assert world.tick() == "merged" and world.store.current()["merge"] == "e" * 40


def test_a_merge_between_the_two_last_readings_wins(world):
    world.tick()
    switch_off(world)
    assert [world.tick(0.5) for _ in range(3)][-1] == "finishing: waiting for the second reading"
    world.hub.merge(world.hub.pulls[0])
    assert world.tick(0.5) == "merged" and world.archived() == []


def test_a_merge_right_before_the_clock_is_read_wins(world):
    world.tick()
    switch_off(world)
    assert [world.tick(0.5) for _ in range(3)][-1] == "finishing: waiting for the second reading"
    original = world.hub.now
    world.hub.now = lambda: (world.hub.pulls[0]["merged_at"] or world.hub.merge(world.hub.pulls[0]), original())[1]
    assert world.tick(0.5) == "finishing: waiting for the second reading" and world.store.current()["seen"] is None
    assert world.tick() == "merged" and world.archived() == []


def test_ten_minutes_must_lie_before_the_second_reading_not_within_it(world):
    world.tick()
    switch_off(world)
    assert [world.tick(0.5) for _ in range(3)][-1] == "finishing: waiting for the second reading"
    original = world.loop.closed
    world.loop.closed = lambda *args: (original(*args), setattr(world.hub, "time", world.hub.time + timedelta(minutes=30)))[0]
    assert world.tick() == "finishing: waiting for the second reading" and world.archived() == []


def test_a_late_pass_right_before_the_clock_is_read_restarts_the_proof(world):
    world.tick()
    switch_off(world)
    for _ in range(3):
        world.tick(0.5)
    head, original = world.store.current()["head"], world.hub.now
    world.hub.now = lambda: (world.hub.set_status(head, "success", "PASS issue-9000"), original())[1]
    assert world.tick(0.5) == "finishing: waiting for the second reading"
    world.hub.now = original
    assert world.tick(0.5) == "finishing: review withdrawn"


def test_a_branch_that_appears_at_the_last_moment_is_not_called_never_pushed(world):
    world.hub.down = {"push"}
    world.tick()
    world.tick()
    world.hub.down, record, original = set(), world.store.current(), world.hub.now
    world.hub.now = lambda: (world.hub.push(world.clone, record["head"], record["branch"]), original())[1]
    assert world.tick(0.5) == "waiting: no branch" and world.archived() == []
    world.hub.now = original
    assert world.tick() == "finishing: review withdrawn"


def test_a_merge_commit_that_github_names_later_is_read_again(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.hub.pulls[0]["merge_commit_sha"] = None
    assert [world.tick(), world.tick()] == ["merged: waiting for the merge commit"] * 2 and "measure" not in world.commands.log
    world.hub.pulls[0]["merge_commit_sha"] = "e" * 40
    assert world.tick() == "merged" and world.tick() == "merged: measurement pending"


def test_a_pull_request_that_appears_late_is_closed_too(world):
    world.hub.lost = {"push"}
    world.tick()
    assert [world.tick(0.5) for _ in range(2)] == ["finishing: review withdrawn", "finishing: waiting for the second reading"]
    world.hub.add_pull(world.store.current()["branch"])
    assert world.tick(0.5) == "finishing: pull request closed"
    assert world.tick(0.5) == "finishing: waiting for the second reading" and world.tick(0.5) == "ended-unmerged"


def test_a_change_between_the_two_readings_starts_the_ten_minutes_again(world):
    world.hub.lost = {"push"}
    world.tick()
    assert [world.tick(0.5) for _ in range(2)][-1] == "finishing: waiting for the second reading"
    world.hub.add_pull(world.store.current()["branch"], state="closed")
    assert world.tick(0.5) == "finishing: waiting for the second reading" and world.tick(0.5) == "ended-unmerged"


def test_a_late_pass_is_withdrawn_again_and_restarts_the_proof(world):
    world.tick()
    switch_off(world)
    for _ in range(3):
        world.tick(0.5)
    head = world.store.current()["head"]
    world.hub.set_status(head, "success", "PASS issue-9000")
    assert world.tick(0.5) == "finishing: review withdrawn"
    assert world.tick(0.5) == "finishing: waiting for the second reading" and world.tick(0.5) == "ended-unmerged"


def test_an_announced_merge_must_have_ended_before_the_attempt_is_closed(world):
    world.tick()
    head = world.store.current()["head"]
    world.hub.notes = [{"state": "pending", "description": f"issue-9000 pr=50 sha={head} run=5-{'0' * 16}"}]
    world.hub.runs[5] = "in_progress"
    switch_off_and_on(world)
    assert [world.tick(0.5) for _ in range(3)][-1] == "finishing: a merge run is still active"
    world.hub.runs[5] = "completed"
    finish(world)
    assert world.archived() == ["ended-unmerged"]
    assert world.tick(30) == "published"  # the owner's new switch-on released the old reservation


@pytest.mark.parametrize("call", ["pulls_of", "ledger"])
def test_an_unreadable_answer_keeps_the_attempt_locked(world, call):
    world.tick()
    switch_off(world)
    world.tick()
    before, world.hub.down = world.store.current(), {call}
    with pytest.raises(amc.ApiError):
        world.tick(1)
    assert world.store.current() == before


@pytest.mark.parametrize("change", [{"head": {"sha": "b" * 40}}, {"base": {"ref": "other"}}])
def test_a_foreign_pull_request_on_our_branch_blocks(world, change):
    world.tick()
    for key, value in change.items():
        world.hub.pulls[0][key].update(value)
    with pytest.raises(sfl.LoopError):
        world.tick()


def test_a_merge_days_after_the_end_is_found_before_the_next_build(world):
    world.tick()
    switch_off(world)
    finish(world)
    world.hub.control["state"], world.hub.events = "open", []
    world.hub.time += timedelta(days=8)
    world.hub.merge(world.hub.pulls[0])
    world.slip("2.json", fault=8)
    assert world.tick() == "late merge found" and world.store.current()["state"] == "merged"
    world.commands.measured = "fixed"
    assert world.tick() == "measured" and world.archived() == ["measured"]
    assert world.tick() == "published"


@pytest.mark.parametrize("change", [{"ref": "other"}, {"sha": "b" * 40}])
def test_a_late_merge_that_is_only_half_ours_blocks(world, change):
    world.tick()
    switch_off(world)
    finish(world)
    world.hub.control["state"], world.hub.events = "open", []
    world.hub.merge(world.hub.pulls[0])
    world.hub.pulls[0]["head"].update(change)
    before = (world.state / "checkpoint.json").read_text()
    for _ in range(2):
        with pytest.raises(sfl.LoopError, match="pull request 50"):
            world.tick(30)
    assert world.commands.log.count("builder") == 1 and (world.state / "checkpoint.json").read_text() == before


@pytest.mark.parametrize("change", [{"head": {"sha": "b" * 40}}, {"head": {"ref": "other"}}, {}, {"number": 50, "merge_commit_sha": "d" * 40}])
def test_a_second_merge_after_the_measurement_blocks(world, change):
    world.commands.measured = "fixed"
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    assert [world.tick(), world.tick()] == ["merged", "measured"]
    world.slip("2.json", fault=8)
    second = world.hub.add_pull(world.hub.pulls[0]["head"]["ref"])
    world.hub.merge(second)
    for key, value in change.items():
        second.update({key: {**second[key], **value} if key == "head" else value})
    with pytest.raises(sfl.LoopError, match="pull request 5[01]"):
        world.tick(30)
    assert world.commands.log.count("builder") == 1


def test_a_merge_the_merger_recorded_is_never_closed_as_unmerged(world):
    world.tick()
    head = world.store.current()["head"]
    note = f"issue-9000 pr=50 sha={head} run=5-{'0' * 16}"
    world.hub.notes, world.hub.runs[5] = [{"state": state, "description": note} for state in ("pending", "success")], "completed"
    world.hub.pulls[0]["state"] = "closed"  # the list does not know the merge yet
    assert [world.tick(0.5) for _ in range(4)][1:] == ["finishing: a merge is recorded, waiting for the pull request"] * 3
    world.hub.merge(world.hub.pulls[0])
    assert world.tick() == "merged"


@pytest.mark.parametrize("branch_gone", [False, True])
@pytest.mark.parametrize("seen", [False, True])
@pytest.mark.parametrize("merged", [False, True])
def test_a_pull_request_once_seen_is_never_forgotten(world, branch_gone, seen, merged):
    """The answer to creating it is lost, or not; later the search shows nothing although it exists."""
    world.hub.lost = {"create_pull"} if seen else set()
    world.commands.fail = {"reviewer pass"}
    world.tick()
    world.commands.fail = {"reviewer withdraw"} if seen else set()
    if seen:
        assert world.store.current().get("pulls") is None
        with pytest.raises(sfl.LoopError):
            world.tick()
    assert world.store.current()["pulls"] == [50]
    world.hub.hidden, world.commands.fail = True, set()
    if branch_gone:
        git(world.origin, "update-ref", "-d", f"refs/heads/{world.store.current()['branch']}")
    if merged:
        world.hub.merge(world.hub.pulls[0])
        assert world.tick(0.5) == "merged" and world.store.current()["merge"] == "e" * 40
    else:
        finish(world)
        assert world.archived() == ["ended-unmerged"] and world.hub.pulls[0]["state"] == "closed"


@pytest.mark.parametrize("known", ["pull", "ledger"])
def test_a_published_attempt_is_never_called_never_pushed(world, known):
    """Stopped right after the PASS and merged; then GitHub shows neither branch nor pull request for a while."""
    world.hub.down = {"push"} if known == "ledger" else set()
    world.commands.fail = {"reviewer pass"}
    world.tick()
    record, world.hub.down = world.store.current(), set()
    if known == "ledger":
        world.hub.notes = [{"state": "success", "description": f"issue-9000 pr=50 sha={record['head']} run=5-{'0' * 16}"}]
    else:
        assert record["pull"] == 50
        world.hub.merge(world.hub.pulls[0])
        git(world.origin, "update-ref", "-d", f"refs/heads/{record['branch']}")
    world.hub.hidden = True
    if known == "pull":
        assert world.tick(0.5) == "merged"
        return
    for _ in range(4):
        with pytest.raises(sfl.LoopError, match="announced"):
            world.tick(0.5)
    assert world.archived() == []


def test_a_foreign_commit_on_our_branch_blocks_the_end(world):
    world.hub.lost = {"push"}
    world.tick()
    branch = world.store.current()["branch"]
    git(world.origin, "update-ref", f"refs/heads/{branch}", "platform-main")
    world.tick()
    with pytest.raises(sfl.LoopError, match="another commit"):
        world.tick(0.5)
    assert world.archived() == []


def test_an_interrupted_comparison_keeps_its_starting_point(world):
    before = (world.state / "checkpoint.json").read_text()
    world.hub.down = {"closed_pulls_since"}
    with pytest.raises(amc.ApiError):
        world.tick()
    assert (world.state / "checkpoint.json").read_text() == before and world.commands.log == []


def test_a_crash_between_the_last_save_and_the_archive_is_completed(world):
    world.commands.verdict = "FAIL"
    world.store.close = lambda record: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        world.tick()
    del world.store.close
    assert world.tick() == "discarded" and world.archived() == ["discarded"]


# --- commands, GitHub wrapper, configuration ---------------------------------------------------------------------------

def commands(code, limit=20):
    return sfl.Commands({"builder": [sys.executable, "-c", code]}, {"builder": limit})


def test_commands_get_no_environment_and_are_stopped(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "secret")
    code = "import os, sys; sys.stdout.write(sys.stdin.read() + str('GH_TOKEN' in os.environ) + sys.argv[1])"
    assert commands(code).run("builder", ["x"], b"in") == b"inFalsex"
    with pytest.raises(sfl.Rejected, match="switched off"):
        commands("raise SystemExit(1)").run("builder", [], b"", lambda: False)  # not even started
    with pytest.raises(sfl.Rejected, match="error"):
        commands("raise SystemExit(1)").run("builder", [], b"")
    with pytest.raises(sfl.Rejected, match="time limit"):
        commands("import time; time.sleep(30)", 1).run("builder", [], b"")
    monkeypatch.setattr(sfl, "SWITCH_POLL_SECONDS", 0.1)
    answers = [True, False]
    with pytest.raises(sfl.Rejected, match="switched off"):
        commands("import time; time.sleep(30)").run("builder", [], b"", lambda: answers.pop(0))
    monkeypatch.setattr(sfl, "MAX_OUTPUT", 3)
    with pytest.raises(sfl.Rejected, match="too much"):
        commands("print('long')").run("builder", [], b"")


def hub(*answers):
    replies = list(answers)
    return sfl.Hub(REPO, lambda command, **_: subprocess.CompletedProcess(command, 0, replies.pop(0), ""))


def test_github_answers_are_validated():
    assert hub("HTTP/2.0 200 OK\nDate: Sun, 10 Jan 2027 12:00:00 GMT\n\n{}").now() == START
    for bad in ("", "HTTP/2.0 200 OK\n\n{}", "Date: x\n"):
        with pytest.raises(sfl.LoopError):
            hub(bad).now()
    refs = json.dumps([{"ref": "refs/heads/b-2", "object": {"sha": "b" * 40}}])
    assert hub(refs).branch_sha("b") is None and hub(refs).branch_sha("b-2") == "b" * 40
    good = {"number": 1, "state": "open", "merged_at": None, "head": {"ref": "b"}, "base": {"ref": "platform-main"}}
    assert hub(json.dumps([good]), "[]").pulls_of("b") == [good]
    for change in ({"number": None}, {"state": "odd"}, {"head": {"ref": "c"}}, {"base": None}):
        with pytest.raises(sfl.LoopError):
            hub(json.dumps([{**good, **change}]), "[]").pulls_of("b")
    assert hub(json.dumps(good)).pull_of(1, "b") == good
    for number, answer in ((2, good), (1, {**good, "head": {"ref": "c"}}), (1, [])):
        with pytest.raises(sfl.LoopError):
            hub(json.dumps(answer)).pull_of(number, "b")
    with pytest.raises(sfl.LoopError):
        hub(json.dumps([{key: value for key, value in good.items() if key != "merged_at"}]), "[]").pulls_of("b")


def test_the_configuration_is_strict(tmp_path):
    path = tmp_path / "c.json"
    names = ("builder", "tester", "reviewer", "measure")
    good = {"repo": REPO, "base_branch": "platform-main", "repository": "/r", "state": "/s", "inbox": "/i", "operator_uid": 501,
            "author": "TIM Worker <w@example.invalid>", "commands": {name: ["/bin/true"] for name in names}, "limits": dict.fromkeys(names, 60)}
    path.write_text(json.dumps(good))
    path.chmod(0o600)
    assert sfl.load_config(path) == good
    for change in ({"extra": 1}, {"repository": "r"}, {"operator_uid": "501"}, {"author": "x"}, {"commands": {}},
                   {"commands": {**good["commands"], "builder": ["true"]}}, {"limits": {**good["limits"], "builder": 0}}):
        path.write_text(json.dumps({**good, **change}))
        with pytest.raises(sfl.LoopError):
            sfl.load_config(path)
    path.write_text(json.dumps(good))
    path.chmod(0o666)
    with pytest.raises(sfl.LoopError):
        sfl.load_config(path)


# --- the reviewer ------------------------------------------------------------------------------------------------------

class Model:
    def __init__(self, answer="VERDICT {nonce} PASS\n"):
        self.answer, self.statuses, self.fail = answer, [], False

    def __call__(self, command, **options):
        if command[0] == "gh":
            if self.fail:
                raise subprocess.CalledProcessError(1, "gh")
            self.statuses.append({item.split("=", 1)[0]: item.split("=", 1)[1] for item in command if "=" in item} | {"path": command[4]})
            return subprocess.CompletedProcess(command, 0, b"", b"")
        self.question, self.environment = options["input"].decode(), options["env"]
        self.seen = sorted(path.name for path in (options["cwd"] / "tests").iterdir())
        nonce = self.question.split("VERDICT ")[1].split()[0]
        return subprocess.CompletedProcess(command, 0, self.answer.replace("{nonce}", nonce).encode(), b"")


@pytest.fixture
def review(world, tmp_path):
    """A real request as the loop sends it, and a reviewer with its own clone."""
    own, state = tmp_path / "own", tmp_path / "review-state"
    git(tmp_path, "clone", "-q", "--bare", str(world.origin), str(own))
    git(own, "config", f"url.{world.origin}.insteadOf", f"https://github.com/{REPO}.git")
    for name in ("verdicts", "withdrawn"):
        (state / name).mkdir(parents=True)
    model = Model()
    reviewer = sfr.Reviewer({"repository": str(own), "state": str(state), "repo": REPO, "base_branch": "platform-main",
                             "model": ["/model"], "limit": 60}, model)
    original, sent = world.commands.run, []
    world.commands.run = lambda name, arguments, data, *rest: (
        sent.append(data) if arguments == ["judge"] else None, original(name, arguments, data, *rest))[1]
    world.tick()
    return reviewer, model, sent[0]


def test_the_reviewer_judges_passes_and_withdraws(review, monkeypatch):
    reviewer, model, raw = review
    monkeypatch.setenv("GH_TOKEN", "secret")
    verdict = reviewer.judge(raw)
    header = json.loads(raw.split(b"\n")[0])
    assert verdict == {**header, "schema": "TIM_VERDICT_V1", "verdict": "PASS"}
    assert "return 2 * v" in model.question and "GH_TOKEN" not in model.environment and len(model.seen) == 2
    request = json.dumps({"head": header["head"], "key": header["key"]}).encode()
    with pytest.raises(sfr.ReviewError):
        reviewer.set_pass(json.dumps({"head": header["head"], "key": "event-5"}).encode())
    reviewer.set_pass(request)
    assert model.statuses == [{"state": "success", "context": "tim-review/head", "description": "PASS issue-9000",
                               "path": f"repos/{REPO}/statuses/{header['head']}"}]
    model.fail = True
    with pytest.raises(sfr.ReviewError):
        reviewer.withdraw(json.dumps({"head": header["head"], "run": header["run"]}).encode())
    model.fail = False
    with pytest.raises(sfr.ReviewError, match="withdrawn"):
        reviewer.set_pass(request)  # refused although GitHub never heard of the withdrawal
    reviewer.withdraw(json.dumps({"head": header["head"], "run": header["run"]}).encode())
    assert model.statuses[-1]["state"] == "failure" and model.statuses[-1]["description"] == f"WITHDRAWN {header['run']}"


@pytest.mark.parametrize("answer", [
    "VERDICT {nonce} FAIL\n", "", "VERDICT PASS\n", "VERDICT 0000000000000000 PASS\n", "VERDICT {nonce} PASS\nDoch nicht.\n",
    "VERDICT {nonce} FAIL\nVERDICT {nonce} PASS\n", "FAIL wegen X.\nVERDICT {nonce} PASS\n", "VERDICT {nonce} PASS\nVERDICT {nonce} PASS\n",
    "Vielleicht VERDICT {nonce} PASS\n",
])
def test_anything_but_one_clear_final_pass_is_a_fail(review, answer):
    reviewer, model, raw = review
    model.answer = answer
    verdict = reviewer.judge(raw)
    assert verdict["verdict"] == "FAIL"
    with pytest.raises(sfr.ReviewError):
        reviewer.set_pass(json.dumps({"head": verdict["head"], "key": verdict["key"]}).encode())


@pytest.mark.parametrize("name", ["base", "head", "tree", "policy", "run", "key"])
def test_the_reviewer_recomputes_everything_it_is_told(review, name):
    reviewer, model, raw = review
    header, _, bundle = raw.partition(b"\n")
    value = json.loads(header)
    value[name] = "x" if name == "key" else value[name][::-1]
    with pytest.raises((sfr.ReviewError, sfl.LoopError)):
        reviewer.judge(json.dumps(value).encode() + b"\n" + bundle)
    assert not hasattr(model, "question")


def test_a_commit_nobody_judged_cannot_pass(review):
    reviewer, model, _ = review
    with pytest.raises(sfl.LoopError):
        reviewer.set_pass(json.dumps({"head": "a" * 40, "key": "issue-9000"}).encode())
    assert model.statuses == []


def test_lock_is_really_exclusive(world):
    with world.store.lock():
        handle = os.open(world.state / "lock", os.O_RDWR)
        with pytest.raises(BlockingIOError):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.close(handle)


# --- the operator's helper (scripts/self_fix_resolve.py) ------------------------------------------------------------------

def helper(world):
    return sfx.Resolver(world.config, world.store, world.hub, world.commands)


def test_the_helper_does_nothing_while_the_loop_is_on(world):
    world.tick()
    run = world.store.current()["run"]
    for call in (lambda: helper(world).close(run, "n"), lambda: helper(world).measured(run, "n"), lambda: helper(world).accept(run, 50, "n"),
                 lambda: helper(world).replace("current.json", "n", b"{}")):
        with pytest.raises(sfl.LoopError, match="switched on"):
            call()


def test_a_foreign_commit_on_our_branch_is_closed_by_the_operator_only_after_two_readings(world):
    world.tick()
    run, pull = world.store.current()["run"], world.hub.pulls[0]
    pull["head"]["sha"] = "d" * 40
    with pytest.raises(sfl.LoopError, match="another head"):
        world.tick(1)
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="still open"):
        helper(world).close(run, "n")
    pull["state"] = "closed"
    assert helper(world).close(run, "n") == "review withdrawn; call again"
    assert helper(world).close(run, "n").startswith("first reading")
    world.hub.time += timedelta(minutes=9)
    assert helper(world).close(run, "n").startswith("first reading")
    world.hub.time += timedelta(minutes=10)
    assert helper(world).close(run, "gesehen") == "ended-unmerged"
    assert [(item["state"], item["note"]) for item in world.store.archived()] == [("ended-unmerged", "gesehen")]


def test_the_helper_never_turns_a_merge_into_not_merged(world):
    world.tick()
    run, pull = world.store.current()["run"], world.hub.pulls[0]
    pull["head"]["sha"] = "d" * 40
    world.hub.merge(pull)
    switch_off(world)
    assert helper(world).close(run, "n").startswith("it was merged") and world.store.current()["state"] == "merged"
    assert helper(world).measured(run, "n") == "measured"
    switch_off_and_on(world)
    world.slip("2.json", fault=8)
    assert world.tick(30) == "published"  # the accepted merge does not block a second time


def test_a_merge_announced_outside_of_the_workflow_is_left_to_the_operator(world):
    world.tick()
    record = world.store.current()
    world.hub.notes = [{"state": "pending", "description": f"{record['key']} pr=50 sha={record['head']} run=local-{'0' * 16}"}]
    switch_off(world)
    for _ in range(3):
        try:
            world.tick(0.5)
        except sfl.LoopError as error:
            assert "outside" in str(error)
    world.hub.pulls[0]["state"] = "closed"
    while world.store.current():
        helper(world).close(record["run"], "n")
        world.hub.time += timedelta(minutes=11)
    assert world.archived() == ["ended-unmerged"]


def test_a_second_merge_of_an_archived_attempt_is_accepted_one_by_one(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    record = world.store.archived()[0]
    for _ in range(2):
        world.hub.merge(world.hub.add_pull(record["branch"]))
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="another way"):
        world.tick(30)
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="not a merge"):
        world.hub.pull = lambda number: {"merged_at": "x", "head": {"ref": "other", "sha": "c" * 40}, "base": {"ref": "platform-main"}}
        helper(world).accept(record["run"], 51, "n")
    del world.hub.pull
    helper(world).accept(record["run"], 51, "n")
    switch_off_and_on(world)
    with pytest.raises(sfl.LoopError, match="another way"):
        world.tick()
    switch_off(world)
    helper(world).accept(record["run"], 52, "n")
    switch_off_and_on(world)
    assert world.tick() == "published"


def test_only_an_unreadable_record_can_be_replaced_and_the_old_one_is_kept(world):
    world.tick()
    good = world.store.current()
    switch_off(world)
    raw = json.dumps({**good, "state": "publishing", "reserved_at": "2020-01-01T00:00:00Z"}).encode()
    with pytest.raises(sfl.LoopError, match="readable"):
        helper(world).replace("current.json", "n", raw)
    world.store.current_path.write_text("{")
    for name, data in (("current.json", b"{}"), ("current.json", json.dumps({**good, "state": "measured"}).encode()),
                       ("checkpoint.json", raw), ("current.json", raw + b" {"),
                       ("current.json", json.dumps({**good, "state": "publishing", "branch": "claude/issue-7-x"}).encode()),
                       ("../inbox/1.json", raw), ("archive/" + "0" * 16 + ".json", raw)):
        with pytest.raises((sfl.LoopError, ValueError)):
            helper(world).replace(name, "n", data)
    assert helper(world).replace("current.json", "n", raw) == "replaced"
    assert (world.state / f"current.damaged-{good['run']}").read_text() == "{"
    assert world.store.current()["reserved_at"] == stamp(world.hub.time)  # the daily limit counts from now, whatever was typed
    world.hub.pulls[0]["state"] = "closed"
    finish(world)
    assert world.archived() == ["ended-unmerged"]


def test_every_merge_of_an_attempt_needs_its_own_look(world):
    world.tick()
    run, pull = world.store.current()["run"], world.hub.pulls[0]
    pull["head"]["sha"] = "d" * 40
    world.hub.merge(pull)
    other = world.hub.add_pull(pull["head"]["ref"])
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="still open"):
        helper(world).close(run, "n")
    world.hub.merge(other)
    other["merge_commit_sha"] = "f" * 40
    assert "#51 was merged too" in helper(world).close(run, "n")
    helper(world).measured(run, "n")
    switch_off_and_on(world)
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="51 merged our branch or our commit"):
        world.tick(30)
    hide(world, 51)
    with pytest.raises(sfl.LoopError, match="51 merged our branch too"):
        world.tick()
    other["merged_at"] = stamp(world.hub.time)
    switch_off(world)
    assert helper(world).accept(run, 51, "n") == "accepted"
    switch_off_and_on(world)
    assert world.tick() == "published"


def test_the_first_merge_of_a_closed_attempt_must_still_be_measured(world):
    world.tick()
    record, pull = world.store.current(), world.hub.pulls[0]
    pull["state"] = "closed"
    finish(world)
    assert world.archived() == ["ended-unmerged"]
    pull["head"]["sha"] = "d" * 40
    world.hub.merge(pull)
    switch_off(world)
    assert "open again" in helper(world).accept(record["run"], 50, "n")
    assert (world.store.current()["state"], world.store.current()["merge"]) == ("merged", "e" * 40)
    with pytest.raises(sfl.LoopError, match="finish it first"):
        helper(world).accept(record["run"], 50, "n")
    assert helper(world).measured(record["run"], "n") == "measured" and world.archived() == ["measured"]


def test_a_replaced_archive_record_cannot_hide_a_merge(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    switch_off(world)
    good = world.store.archived()[0]
    name, path = f"archive/{good['run']}.json", world.store.archive / f"{good['run']}.json"
    later = stamp(world.hub.time)
    stranger = world.hub.add_pull(None)  # merged, but nothing to do with this attempt
    stranger.update(number=60, head={"ref": "other", "sha": "c" * 40})
    world.hub.merge(stranger)
    stranger["merge_commit_sha"] = "9" * 40
    world.store.replace(world.state / "checkpoint.json", {"checked_until": later})
    for wrong in ({**good, "merge": None}, {}):  # whole, but not what the loop needs
        world.store.replace(path, wrong)
        assert not helper(world).usable(name, path)
    without = {key: value for key, value in good.items() if key not in {"merge", "pull"}}
    for bad in ({**without, "state": "ended-unmerged"}, {**without, "state": "measured"}, {**good, "merge": "f" * 40}, {**good, "state": "ended-unmerged"},
                {**good, "branch": "claude/issue-7-x"}, {key: value for key, value in good.items() if key != "head"}, {**good, "base": "0" * 40},
                {key: value for key, value in
                 {**without, "state": "discarded", "fault": 9, "branch": f"claude/issue-9-{good['run']}"}.items() if key != "head"},
                {**good, "pull": 60, "merge": "9" * 40}):
        with pytest.raises((sfl.LoopError, amc.ControllerError)):
            helper(world).replace(name, "n", json.dumps(bad).encode())
    os.link(path, path.with_suffix(f".damaged-{good['run']}"))  # an earlier call stopped right here
    assert helper(world).replace(name, "n", json.dumps(good).encode()) == "replaced"
    assert world.store.archived()[0]["merge"] == good["merge"]
    assert json.loads((world.state / "checkpoint.json").read_text())["checked_until"] < later


def test_an_unreadable_checkpoint_starts_again_before_the_oldest_attempt(world):
    world.tick()
    world.hub.pulls[0]["state"] = "closed"
    finish(world)
    switch_off(world)
    path = world.state / "checkpoint.json"
    with pytest.raises(sfl.LoopError, match="readable"):
        helper(world).replace("checkpoint.json", "n", b"")
    for text in ("{}", "x"):
        path.write_text(text)
        helper(world).replace("checkpoint.json", "n", b"")
        base = int(git(world.origin, "show", "-s", "--format=%ct", world.store.archived()[0]["base"]))
        assert json.loads(path.read_text())["checked_until"] == stamp(datetime.fromtimestamp(base, timezone.utc))
    assert len(list(world.state.glob("checkpoint.damaged-*"))) == 2


def test_a_replaced_open_record_never_writes_over_another_attempt(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    switch_off(world)
    old = world.store.archived()[0]
    world.store.current_path.write_text("{")
    with pytest.raises(sfl.LoopError, match="another attempt"):
        helper(world).replace("current.json", "n", json.dumps({**old, "state": "publishing"}).encode())
    assert world.store.archived() == [old]


def test_two_merges_found_by_the_loop_itself_wait_for_the_operator_too(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.hub.merge(world.hub.add_pull(world.hub.pulls[0]["head"]["ref"]))
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    assert world.archived() == ["measured"]
    world.store.replace(world.state / "checkpoint.json", {"checked_until": stamp(world.hub.time + timedelta(days=1))})  # no time window helps here
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="51 merged our branch too"):
        world.tick(30)


def test_a_repaired_checkpoint_covers_the_open_attempt_too(world):
    world.tick()
    switch_off(world)
    (world.state / "checkpoint.json").write_text("x")
    helper(world).replace("checkpoint.json", "n", b"")
    base = int(git(world.origin, "show", "-s", "--format=%ct", world.store.current()["base"]))
    assert json.loads((world.state / "checkpoint.json").read_text())["checked_until"] == stamp(datetime.fromtimestamp(base, timezone.utc))


def test_two_damaged_files_can_be_repaired_one_after_the_other(world):
    world.tick()
    world.hub.pulls[0]["state"] = "closed"
    finish(world)
    switch_off(world)
    good = world.store.archived()[0]
    (world.store.archive / f"{good['run']}.json").write_text("x")
    (world.state / "checkpoint.json").write_text("x")
    with pytest.raises(sfl.LoopError):
        helper(world).replace("checkpoint.json", "n", b"")
    assert helper(world).replace(f"archive/{good['run']}.json", "n", json.dumps(good).encode()) == "replaced"
    helper(world).replace("checkpoint.json", "n", b"")
    assert json.loads((world.state / "checkpoint.json").read_text())["checked_until"] < stamp(world.hub.time)


def test_a_merge_once_seen_stays_known_when_github_forgets_it_for_a_while(world):
    world.tick()
    first = world.hub.pulls[0]
    world.hub.merge(first)
    first["merge_commit_sha"] = None
    second = world.hub.add_pull(first["head"]["ref"])
    world.hub.merge(second)
    world.commands.measured = "fixed"
    world.tick()
    assert world.store.current()["pull"] == 50 and set(world.store.merges()) == {"50", "51"}
    second["merged_at"], first["merge_commit_sha"] = None, "e" * 40
    world.tick(), world.tick()
    assert world.archived() == ["measured"]
    world.store.replace(world.state / "checkpoint.json", {"checked_until": stamp(world.hub.time + timedelta(days=1))})
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="51 merged our branch too"):
        world.tick(30)


def test_a_replacement_keeps_every_merge_the_damaged_record_still_names(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    switch_off(world)
    good = world.store.archived()[0]
    name, path = f"archive/{good['run']}.json", world.store.archive / f"{good['run']}.json"
    second = world.hub.add_pull(good["branch"])
    second["state"] = "closed"  # GitHub does not show the merge at the moment
    path.write_text(json.dumps({**good, "pulls": [50, 51]}, indent=1)[:-3])
    assert helper(world).replace(name, "n", json.dumps(good).encode()) == "replaced"
    new = world.store.archived()[0]
    assert (new["pulls"], new["pull"]) == ([50, 51], 50)
    world.hub.hidden = True  # the search by branch finds nothing, the one by time does
    world.hub.merge(second)
    path.write_text("{")
    with pytest.raises(sfl.LoopError, match="51, which the new record does not explain"):
        helper(world).replace(name, "n", json.dumps(good).encode())


def test_an_open_record_put_back_keeps_what_the_archive_knew(world):
    world.tick()
    world.hub.pulls[0]["state"] = "closed"
    finish(world)
    switch_off(world)
    old = world.store.archived()[0]
    world.store.replace(world.store.archive / f"{old['run']}.json", {**old, "pulls": [50, 51]})
    world.hub.add_pull(old["branch"])["state"] = "closed"
    world.store.current_path.write_text('{"accepted": [[50, "' + "e" * 40 + '"]], "pull": 5')
    world.hub.pulls[0]["number"], world.hub.pulls[1]["number"] = 50, 51
    with pytest.raises(sfl.LoopError, match="another attempt"):
        helper(world).replace("current.json", "n", json.dumps({**old, "state": "publishing", "slip": "0" * 64}).encode())
    assert helper(world).replace("current.json", "n", json.dumps({**old, "state": "publishing", "pulls": []}).encode()) == "replaced"
    assert (world.store.current()["pulls"], world.store.current()["accepted"]) == ([5, 50, 51], [])


@pytest.mark.parametrize("change", [{"state": []}, {"state": "merged"}, {"state": "merged", "pull": 50, "merge": "x"}, {"pulls": 5}, {"pulls": ["5"]},
                                    {"accepted": [5]}])
def test_a_damaged_field_makes_a_record_replaceable_instead_of_failing(world, change):
    world.tick()
    record = {key: value for key, value in world.store.current().items() if key != "pull"}
    world.store.replace(world.store.current_path, {**record, **change})
    assert not helper(world).usable("current.json", world.store.current_path)


def test_a_missing_commit_never_proves_that_a_merge_is_ours(world):
    world.tick()
    record = {key: value for key, value in world.store.current().items() if key != "head"}
    world.hub.pull = lambda number: {"number": number, "merged_at": "x", "merge_commit_sha": "e" * 40, "head": {"ref": "other"},
                                     "base": {"ref": "platform-main"}}
    with pytest.raises(sfl.LoopError, match="not a merge"):
        helper(world).merge_of_attempt(record, 50)
    record["head"] = "c" * 40
    world.hub.pull = lambda number: {"number": 9, "merged_at": "x", "merge_commit_sha": "e" * 40, "head": {"ref": record["branch"]},
                                     "base": {"ref": "platform-main"}}
    with pytest.raises(sfl.LoopError, match="not a merge"):
        helper(world).merge_of_attempt(record, 50)


def test_close_measures_only_a_merge_into_our_base_branch(world):
    world.tick()
    run, first = world.store.current()["run"], world.hub.pulls[0]
    first["base"] = {"ref": "elsewhere"}
    world.hub.merge(first)
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="not a merge"):
        helper(world).close(run, "n")
    world.hub.merge(world.hub.add_pull(first["head"]["ref"]))
    helper(world).close(run, "n")
    assert world.store.current()["pull"] == 51 and helper(world).unsettled(world.store.current()) == []


def hide(world, *numbers):
    """GitHub shows these merges no longer, and no time window helps."""
    for pull in world.hub.pulls:
        if pull["number"] in numbers:
            pull["merged_at"] = None
    world.store.replace(world.state / "checkpoint.json", {"checked_until": stamp(world.hub.time + timedelta(days=3))})


@pytest.mark.parametrize("seen_by", ["show", "close without its commit", "close while another is open", "close when a single question fails", "follow"])
def test_a_merge_seen_once_by_anybody_blocks_the_next_fault(world, monkeypatch, seen_by):
    world.tick()
    run, first = world.store.current()["run"], world.hub.pulls[0]
    world.hub.merge(first)
    problems = (sfl.LoopError, amc.ControllerError)
    if seen_by == "show":
        helper(world).show()
    elif seen_by == "follow":
        world.store.save(world.store.current(), pulls=[50, 77])
        with monkeypatch.context() as patch, pytest.raises(problems):
            patch.setattr(world.hub, "pull_of", lambda *a: (_ for _ in ()).throw(amc.ApiError("down")))
            world.tick()
        world.store.save(world.store.current(), pulls=[50])
    else:
        other = world.hub.add_pull(first["head"]["ref"]) if "another" in seen_by else None
        if "single" in seen_by:
            world.store.save(world.store.current(), pulls=[50, 77])
        if "commit" in seen_by:
            first["merge_commit_sha"] = None
        switch_off(world)
        with monkeypatch.context() as patch, pytest.raises(problems):
            if "single" in seen_by:
                patch.setattr(world.hub, "pull_of", lambda *a: (_ for _ in ()).throw(amc.ApiError("down")))
            helper(world).close(run, "n")
        world.store.save(world.store.current(), pulls=[50])
        if other:
            other["state"] = "closed"
        switch_off_and_on(world)
    hide(world, 50)
    finish(world)
    assert world.archived() == ["ended-unmerged"]
    hide(world)
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="50 merged our branch too"):
        world.tick(30)


def test_a_further_merge_found_after_the_measurement_is_not_forgotten(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    world.hub.merge(world.hub.add_pull(world.store.archived()[0]["branch"]))
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="another way"):
        world.tick(30)
    hide(world, 51)
    with pytest.raises(sfl.LoopError, match="51 merged our branch too"):
        world.tick()


def test_a_merge_on_an_early_page_is_kept_when_a_later_page_fails(world):
    pull = {"number": 51, "merged_at": "2027-01-10T00:00:00Z", "updated_at": "2027-01-10T00:00:00Z",
            "head": {"ref": "x", "sha": "a" * 40}, "base": {"ref": "platform-main"}}
    replies = [json.dumps([pull, {**pull, "number": 52, "base": {"ref": "other"}}]), "no json"]
    hub = sfl.Hub(REPO, lambda command, **_: subprocess.CompletedProcess(command, 0, replies.pop(0), ""))
    loop = sfl.Loop(world.config, world.store, hub, world.commands)
    with pytest.raises(amc.ApiError):
        loop.hub.closed_pulls_since("platform-main", datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert world.store.merges() == {"51": ["branch x", "commit " + "a" * 40]}


@pytest.mark.parametrize("known", ["branch", "commit"])
def test_a_merge_shown_with_one_name_still_blocks_after_a_repair_and_after_another_answer(world, known):
    world.tick()
    pull = world.hub.pulls[0]
    pull["state"] = "closed"
    branch, head = pull["head"]["ref"], pull["head"]["sha"]
    finish(world)
    loop = helper(world)
    shown = {"number": 50, "merged_at": "x", "base": {"ref": "platform-main"}}
    loop.saw([{**shown, "head": {"ref": branch, "sha": None} if known == "branch" else {"ref": None, "sha": head}}])
    path = world.state / "merges.json"
    path.write_bytes(path.read_bytes().rstrip()[:-1])
    switch_off(world)
    loop.replace("merges.json", "n", b"")
    loop.replace("checkpoint.json", "n", b"")
    switch_off_and_on(world)
    hide(world)
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="is unknown"):
        world.tick(30)
    loop.saw([{**shown, "head": {"ref": "other", "sha": "b" * 40}}, {**shown, "head": {"ref": "third", "sha": "c" * 40}}])
    with pytest.raises(sfl.LoopError, match="50 merged our branch too"):
        world.tick()


def test_a_merge_only_a_damaged_record_knew_is_kept(world):
    world.tick()
    good = world.store.current()
    world.store.current_path.write_text(json.dumps({**good, "state": "merged", "pull": 50, "merge": None})[:-1])
    switch_off(world)
    helper(world).replace("current.json", "n", json.dumps({**good, "state": "publishing"}).encode())
    assert helper(world).unsettled(world.store.current()) == [50]


def test_a_damaged_record_that_speaks_of_a_merge_needs_its_number(world):
    world.tick()
    good = world.store.current()
    world.store.current_path.write_text(json.dumps({**good, "state": "merged", "pull": 50, "merge": "e" * 40}).replace('"pull": 50', '"pull": #'))
    switch_off(world)
    new = {key: value for key, value in good.items() if key != "pull"} | {"state": "publishing"}
    with pytest.raises(sfl.LoopError, match="name it as pull"):
        helper(world).replace("current.json", "n", json.dumps(new).encode())
    helper(world).replace("current.json", "n", json.dumps({**new, "pull": 50}).encode())
    assert helper(world).unsettled(world.store.current()) == [50]


@pytest.mark.parametrize("name", ["merges.json", "merges-copy.json"])
@pytest.mark.parametrize("damage", [lambda text: text[:-5], lambda text: text.replace('"52"', '"51"'), lambda text: text.replace('"51"', '"53"'),
                                    lambda text: text.replace("other", "others"), lambda text: "{}", None])
def test_whatever_happens_to_one_copy_of_the_merges_nothing_is_lost(world, name, damage):
    ours, theirs = ["branch claude/issue-7-" + "a" * 16, "commit " + "b" * 40], ["branch other", "commit " + "c" * 40]
    good = {"50": ours, "51": ours, "52": theirs}
    world.store.keep_merges(good)
    assert world.store.merges() == good
    path = world.state / name
    path.write_text(damage(path.read_text())) if damage else path.unlink()
    with pytest.raises(sfl.LoopError, match="is unreadable"):
        world.store.merges()
    switch_off(world)
    assert "restored" in helper(world).replace("merges.json", "n", b"")
    assert len(list(world.state.glob("*.damaged-merges"))) == (1 if damage else 0)
    assert world.store.merges() == good and not helper(world).usable("checkpoint.json", world.state / "checkpoint.json")


def test_two_damaged_copies_of_the_merges_block_for_good(world):
    for path in world.store.merges_paths:
        path.write_text("{}")
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="new installation"):
        helper(world).replace("merges.json", "n", b"{}")
    assert helper(world).usable("checkpoint.json", world.state / "checkpoint.json")
    with pytest.raises(sfl.LoopError, match="is unreadable"):
        world.store.merges()


@pytest.mark.parametrize("stop", ["merges-copy.json", "merges.json", "unlink"])
@pytest.mark.parametrize("lost", [None, "merges-copy.json", "merges.json"])
def test_a_stop_while_the_list_is_written_loses_nothing(world, monkeypatch, stop, lost):
    """Also when the newer copy is damaged before anybody reads it again (round 14 of the review)."""
    old = {"50": ["branch x", "commit " + "a" * 40]}
    new = {**old, "51": ["branch x", "commit " + "b" * 40]}
    world.store.keep_merges(old)
    with monkeypatch.context() as patch:
        real = world.store.replace

        def stopped(path, value):
            if path.name == stop:
                raise KeyboardInterrupt
            real(path, value)

        patch.setattr(world.store, "replace", stopped)
        if stop == "unlink":
            patch.setattr(Path, "unlink", lambda path, missing_ok=False, real=Path.unlink: real(path, missing_ok) if missing_ok else stopped(Path(stop), None))
        with pytest.raises(KeyboardInterrupt):
            world.store.keep_merges(new)
    if lost:
        (world.state / lost).write_text("{")
    assert world.store.merges() == new
    assert not world.store.merges_note.exists() and {world.store._read(path) == new for path in world.store.merges_paths} == {True}


def test_a_damaged_note_or_two_different_copies_block_for_good(world):
    switch_off(world)
    world.store.merges_note.write_text("{")
    for _ in range(2):
        with pytest.raises(sfl.LoopError, match="is unreadable"):
            world.store.merges()
        with pytest.raises(sfl.LoopError, match="new installation"):
            helper(world).replace("merges.json", "n", b"")
        world.store.merges_note.unlink(missing_ok=True)
        world.store.replace(world.state / "merges.json", {"51": ["branch x"]})


def test_a_damaged_list_stops_an_open_attempt_and_the_operator_too(world):
    world.tick()
    run = world.store.current()["run"]
    (world.state / "merges-copy.json").write_text("{")
    before = world.store.current_path.read_bytes()
    switch_off(world)
    tool = helper(world)
    for call in (world.tick, tool.show, lambda: tool.close(run, "n"), lambda: tool.measured(run, "n"), lambda: tool.accept("a" * 16, 50, "n")):
        with pytest.raises(sfl.LoopError, match="merges-copy.json is unreadable"):
            call()
    assert world.store.current_path.read_bytes() == before


def test_a_name_that_is_there_twice_is_damage_even_if_the_last_value_is_right(world):
    world.store.keep_merges({"51": ["branch x"]})
    path = world.state / "merges.json"
    path.write_text(path.read_text().replace('"51"', '"51": [], "51"', 1))
    with pytest.raises(sfl.LoopError, match="is unreadable"):
        world.store.merges()


def test_a_record_written_with_its_old_checksum_gets_a_new_one(world):
    path = world.state / "checkpoint.json"
    world.store.replace(path, {**json.loads(path.read_text()), "checked_until": "2027-01-08T00:00:00Z"})
    assert world.store._read(path) == {"checked_until": "2027-01-08T00:00:00Z"}


@pytest.mark.parametrize("change", [('"measured"', '"discarded"'), ('"pull": 50', '"pull": 5'), ('"sum"', '"sun"')])
def test_damage_that_is_still_valid_json_is_found(world, change):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    path = world.store.archive / f"{world.store.archived()[0]['run']}.json"
    assert change[0] in path.read_text()
    path.write_text(path.read_text().replace(*change))
    with pytest.raises(sfl.LoopError, match="is unreadable"):
        world.store.archived()


def test_a_torn_commit_is_no_answer(world):
    world.tick()
    branch, head = world.store.current()["branch"], world.store.current()["head"]
    world.hub.pulls[0]["state"] = "closed"
    finish(world)
    loop = helper(world)
    loop.saw([{"number": 50, "merged_at": "x", "base": {"ref": "platform-main"}, "head": {"ref": "other", "sha": head[:12]}}])
    assert world.store.merges() == {"50": ["branch other"]} and branch
    hide(world)
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="is unknown"):
        world.tick(30)


def test_close_keeps_a_new_number_before_it_gives_up(world):
    world.tick()
    world.hub.add_pull(world.hub.pulls[0]["head"]["ref"])
    world.hub.pulls[0]["state"] = "closed"
    switch_off(world)
    with pytest.raises(sfl.LoopError, match="still open"):
        helper(world).close(world.store.current()["run"], "n")
    assert world.store.current()["pulls"] == [50, 51]


def test_a_damaged_list_of_merges_blocks_and_keeps_what_can_be_read(world):
    world.tick()
    world.hub.merge(world.hub.pulls[0])
    world.commands.measured = "fixed"
    world.tick(), world.tick()
    path = world.state / "merges.json"
    before = world.store.merges()
    path.write_text(path.read_text().rstrip()[:-1])
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="merges.json"):
        world.tick(30)
    switch_off(world)
    assert "restored" in helper(world).replace("merges.json", "n", b"") and world.store.merges() == before
    with pytest.raises(sfl.LoopError, match="readable"):
        helper(world).replace("merges.json", "n", b"")
    helper(world).replace("checkpoint.json", "n", b"")
    switch_off_and_on(world)
    assert world.tick() == "published"


def test_an_open_record_put_back_takes_no_claim_along(world):
    world.tick()
    good = world.store.current()
    switch_off(world)
    world.store.current_path.write_text("{")
    new = {**good, "state": "publishing", "accepted": [[51, "9" * 40]], "merge": "e" * 40, "seen": {"x": 1}}
    assert helper(world).replace("current.json", "n", json.dumps(new).encode()) == "replaced"
    assert world.store.current()["accepted"] == [] and not {"merge", "seen"} & set(world.store.current())


def test_a_claimed_merge_in_an_attempt_that_ended_unmerged_hides_nothing(world):
    world.tick()
    good, pull = world.store.current(), world.hub.pulls[0]
    switch_off(world)
    world.store.current_path.write_text("{")
    helper(world).replace("current.json", "n", json.dumps({**good, "state": "publishing", "merge": "e" * 40}).encode())
    assert "merge" not in world.store.current()
    pull["state"] = "closed"
    finish(world)
    path = world.store.archive / f"{good['run']}.json"
    world.store.replace(path, {**world.store.archived()[0], "merge": "e" * 40})
    world.hub.merge(pull)
    switch_off_and_on(world)
    world.slip("2.json", fault=8)
    with pytest.raises(sfl.LoopError, match="another way"):
        world.tick(30)
    switch_off(world)
    assert "open again" in helper(world).accept(good["run"], 50, "n")
