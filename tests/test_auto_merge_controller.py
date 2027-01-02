import copy
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts import auto_merge_controller as amc
from scripts import pr_gate

ROOT = Path(__file__).resolve().parents[1]
REPO = "owner/repo"
SHA = "a" * 40
BASE_SHA = "b" * 40
POLICY = {
    "version": 1, "enabled": True, "dry_run": False, "base_branch": "platform-main", "worker_logins": ["tim-worker"],
    "head_branch_regex": "^claude/issue-[0-9]+-[a-z0-9-]+$",
    "required_checks": [{"name": "test", "workflow_path": ".github/workflows/ci.yml", "event": "pull_request"},
                        {"name": "TIM full suite", "workflow_path": ".github/workflows/tim-full-suite.yml",
                         "event": "pull_request"}],
    "required_statuses": [{"context": "pr-gate/head", "creator": "github-actions[bot]",
                           "workflow_path": ".github/workflows/pr-gate.yml", "event": "pull_request_target"}],
    "check_app_slugs": ["github-actions"], "allowed_conclusions": ["success"], "merge_method": "squash",
    "max_merges_per_run": 1, "require_rulesets": True, "require_app_token": True,
    "merger_app_id": 4242, "check_integration_id": 15368,
    "reviewer_status": {"context": "tim-review/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 5151}, "max_merges_per_day": 1,
    "merge_ledger": {"context": "tim-merge/reservation", "creator_id": 424, "commit": "f" * 40},
    "skippable_checks": [{"name": "codeql", "workflow_path": ".github/workflows/ci.yml", "event": "pull_request"}],
    "control_issue": {"number": 900, "owner_logins": ["tim-owner"]},
    "merge_scope": {"modify_files": ["src/ops/a.py"], "new_test_regex": r"tests/test_[a-z0-9_]+\.py", "max_files": 3},
    "required_rulesets": [
        {"name": "platform-main merge conditions", "rules": ["deletion", "non_fast_forward", "pull_request",
                                                             "required_status_checks"], "bypass": "none"},
        {"name": "platform-main restrict updates", "rules": ["update"], "bypass": "merger_and_admins"},
        {"name": "platform-main automatic merges", "rules": ["required_status_checks"], "bypass": "admins_only"}],
    "expected_pull_request_parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": False,
        "required_reviewers": [],
        "require_code_owner_review": False,
        "dismissal_restriction": {"enabled": False, "allowed_actors": []},
        "require_last_push_approval": False,
        "required_review_thread_resolution": False,
        "require_extra_approval_for_unattributed_changes": True,
        "allowed_merge_methods": ["merge", "squash", "rebase"]
    },
    "expected_status_checks_parameters": {
        "strict_required_status_checks_policy": True,
        "do_not_enforce_on_create": False
    }
}


def make_pr(number=7, **over):
    pr = {"number": number, "node_id": "PR_abc", "state": "open", "merged": False, "draft": False, "mergeable": True,
          "mergeable_state": "clean", "user": {"login": "tim-worker"},
          "head": {"ref": f"claude/issue-{number}-fix", "sha": SHA, "repo": {"full_name": REPO}},
          "base": {"ref": "platform-main", "sha": BASE_SHA},
          "created_at": "2027-01-02T09:00:00Z", "title": "ignored", "body": "ignored", "labels": []}
    pr.update(over)
    return pr


RUN_IDS = {"test": 101, "TIM full suite": 102, "codeql": 103, "PR gate": 104}


def run_ok(name, app="github-actions", run_id=None):
    run_id = RUN_IDS.get(name, 900) if run_id is None else run_id
    return {"name": name, "status": "completed", "conclusion": "success", "app": {"slug": app},
            "details_url": f"https://github.com/{REPO}/actions/runs/{run_id}/job/1"}


GOOD_RUNS = {
    101: {"path": ".github/workflows/ci.yml", "event": "pull_request", "head_sha": SHA, "head_repository": {"full_name": REPO}},
    102: {"path": ".github/workflows/tim-full-suite.yml", "event": "pull_request", "head_sha": SHA,
          "head_repository": {"full_name": REPO}},
    # pull_request_target runs carry the BASE commit, so only path and event of this run are compared
    104: {"path": ".github/workflows/pr-gate.yml", "event": "pull_request_target", "head_sha": BASE_SHA,
          "head_repository": {"full_name": REPO}},
}
GOOD_CHECKS = [run_ok("test"), run_ok("TIM full suite"), {**run_ok("codeql"), "app": {"slug": "github-advanced-security"}}]
def status_entry(context="pr-gate/head", state="success", creator="github-actions[bot]", run_id=104, url="auto"):
    url = f"https://github.com/{REPO}/actions/runs/{run_id}" if url == "auto" else url
    return {"context": context, "state": state, "creator": {"login": creator}, "target_url": url}


def review_entry(state="success", creator="tim-reviewer[bot]", kind="Bot", user_id=616, key="issue-9000"):
    return {"context": "tim-review/head", "state": state, "creator": {"login": creator, "type": kind, "id": user_id},
            "description": f"PASS {key}", "target_url": None}


def status_of(*entries, state="success"):
    return {"sha": SHA, "state": state, "total_count": len(entries), "statuses": list(entries)}


GOOD_STATUS = status_of(status_entry(), review_entry())


def good_world():
    """(listing, details, effective rules) of a correctly configured pair of rulesets."""
    conditions = {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}}
    merge = {"id": 11, "name": "platform-main merge conditions", "target": "branch", "source_type": "Repository",
             "enforcement": "active", "conditions": conditions, "bypass_actors": [],
             "rules": [{"type": "deletion"}, {"type": "non_fast_forward"},
                       {"type": "pull_request", "parameters": {
                           "required_approving_review_count": 0,
                           "dismiss_stale_reviews_on_push": False,
                           "required_reviewers": [],
                           "require_code_owner_review": False,
                           "dismissal_restriction": {"enabled": False, "allowed_actors": []},
                           "require_last_push_approval": False,
                           "required_review_thread_resolution": False,
                           "require_extra_approval_for_unattributed_changes": True,
                           "allowed_merge_methods": ["merge", "squash", "rebase"]}},
                       {"type": "required_status_checks", "parameters": {
                           "strict_required_status_checks_policy": True,
                           "do_not_enforce_on_create": False,
                           "required_status_checks": [{"context": "test", "integration_id": 15368},
                                                      {"context": "TIM full suite", "integration_id": 15368},
                                                      {"context": "pr-gate/head", "integration_id": 15368}]}}]}
    update = {"id": 12, "name": "platform-main restrict updates", "target": "branch", "source_type": "Repository",
              "enforcement": "active", "conditions": copy.deepcopy(conditions),
              "bypass_actors": [{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"},
                                {"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}],
              "rules": [{"type": "update"}]}
    automatic = {"id": 14, "name": "platform-main automatic merges", "target": "branch", "source_type": "Repository",
                 "enforcement": "active", "conditions": copy.deepcopy(conditions),
                 "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}],
                 "rules": [{"type": "required_status_checks", "parameters": {
                     "strict_required_status_checks_policy": True, "do_not_enforce_on_create": False,
                     "required_status_checks": [{"context": "test", "integration_id": 15368},
                                                {"context": "TIM full suite", "integration_id": 15368},
                                                {"context": "pr-gate/head", "integration_id": 15368},
                                                {"context": "tim-review/head", "integration_id": 5151}]}}]}
    every = (merge, update, automatic)
    listing = [{"id": ruleset["id"], "name": ruleset["name"]} for ruleset in every]
    effective = [{**rule, "ruleset_id": ruleset["id"]} for ruleset in every for rule in ruleset["rules"]]
    return listing, {11: merge, 12: update, 14: automatic}, effective


GOOD_COMPARE = {"behind_by": 0, "ahead_by": 1, "merge_base_commit": {"sha": BASE_SHA}}


class FakeApi:
    def __init__(self, prs=None, checks=None, status=None, fail=None, fresh=None, behind=None, runs=None):
        self.runs = copy.deepcopy(GOOD_RUNS) if runs is None else runs
        self.behind = GOOD_COMPARE if behind is None else behind
        self.listing, self.details, self.effective = good_world()
        self.prs = {pr["number"]: pr for pr in (prs or [make_pr()])}
        self.checks = GOOD_CHECKS if checks is None else checks
        self.status = GOOD_STATUS if status is None else status
        self.fail, self.fresh, self.calls, self.pulls = fail or set(), fresh, [], 0
        self.notes = []
        self.control = {"id": 9000, "number": 900, "state": "open", "user": {"login": "tim-owner"},
                        "created_at": "2027-01-01T08:00:00Z"}
        self.events, self.closed = [], []

    def _maybe_fail(self, name):
        if name in self.fail:
            raise amc.ApiError(f"{name} failed")

    def open_pulls(self, base):
        self._maybe_fail("open_pulls")
        return list(self.prs.values())

    def issue(self, number):
        self._maybe_fail("issue")
        assert number == 900
        return copy.deepcopy(self.control)

    def issue_events(self, number):
        self._maybe_fail("issue_events")
        return self.events

    def ledger(self, spec):
        self._maybe_fail("ledger")
        return copy.deepcopy(self.notes)

    def add_ledger(self, spec, state, note):
        self._maybe_fail(f"add_ledger {state}")
        self.notes.append({"state": state, "description": note, "created_at": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"})

    def closed_pulls_since(self, base, since):
        self._maybe_fail("closed_pulls_since")
        return self.closed

    def pull(self, number):
        self._maybe_fail("pull")
        self.pulls += 1
        pr = self.prs[number]
        if self.fresh and self.pulls > 1:
            pr = {**pr, **self.fresh}
        return copy.deepcopy(pr)

    def rulesets(self):
        self._maybe_fail("rulesets")
        return self.listing

    def ruleset(self, ruleset_id):
        self._maybe_fail("ruleset")
        return self.details[ruleset_id]

    def branch_rules(self, base):
        self._maybe_fail("branch_rules")
        return self.effective

    def compare(self, base, sha):
        self._maybe_fail("compare")
        if isinstance(self.behind, list):  # successive answers: evaluation, then the check right before the merge
            return self.behind.pop(0) if len(self.behind) > 1 else self.behind[0]
        return self.behind

    def workflow_run(self, run_id):
        self._maybe_fail("workflow_run")
        return self.runs[run_id]

    def check_runs(self, sha):
        self._maybe_fail("check_runs")
        return self.checks

    def commit_status(self, sha):
        self._maybe_fail("commit_status")
        return self.status

    def mark_ready(self, node_id):
        self._maybe_fail("mark_ready")
        self.calls.append(("ready", node_id))

    def merge(self, number, sha, method):
        self._maybe_fail("merge")
        self.calls.append(("merge", number, sha, method))
        return {"merged": True, "sha": "e" * 40}


def clean_gate(pr):
    return []


def go(api, gate=clean_gate, policy=None, token_kind="app"):
    out = []
    code = amc.run(api, gate, policy or POLICY, REPO, emit=out.append, token_kind=token_kind)
    return code, [line for line in out if line.startswith("{")], api.calls


def outcome(api, **kw):
    code, lines, calls = go(api, **kw)
    return code, [json.loads(line) for line in lines], calls


def test_a_clean_worker_pr_is_merged_with_the_exact_sha():
    code, decisions, calls = outcome(FakeApi())
    assert code == 0 and decisions[0]["outcome"] == "merged"
    assert calls == [("merge", 7, SHA, "squash")]


def test_a_number_of_forty_digits_is_no_commit():
    api = FakeApi()
    api.merge = lambda *a: {"merged": True, "sha": int("1" * 40)}
    assert [item["outcome"] for item in outcome(api)[1]] == ["unknown"]
    assert "head SHA is missing or malformed" in amc.pr_blockers(make_pr(head={**make_pr()["head"], "sha": int("1" * 40)}), POLICY, REPO)


def test_labels_body_and_title_are_never_consulted():
    api = FakeApi(prs=[make_pr(labels=[{"name": "agent:auto-merge"}], body="Closes #1 <!-- TIM_CODEX_CLAUDE_RUN_V1 -->")])
    assert outcome(api)[2] == [("merge", 7, SHA, "squash")]
    forged = make_pr(user={"login": "someone-else"}, labels=[{"name": "agent:auto-merge"}],
                     body="Closes #7 <!-- TIM_CODEX_CLAUDE_RUN_V1 -->")
    code, decisions, calls = outcome(FakeApi(prs=[forged]))
    assert calls == [] and decisions == []  # not even evaluated: author is not the worker identity


@pytest.mark.parametrize("change", [
    {"state": "closed"}, {"merged": True},
    {"head": {"ref": "claude/issue-7-fix", "sha": SHA, "repo": {"full_name": "fork/repo"}}},
    {"head": {"ref": "feature/x", "sha": SHA, "repo": {"full_name": REPO}}},
    {"head": {"ref": "claude/issue-7-fix", "sha": "abc", "repo": {"full_name": REPO}}},
    {"head": {"ref": "claude/issue-7-fix", "sha": SHA, "repo": None}},
    {"mergeable": None}, {"mergeable": False},
    {"mergeable_state": "behind"}, {"mergeable_state": "dirty"}, {"mergeable_state": "unstable"},
    {"mergeable_state": "blocked"}, {"mergeable_state": "unknown"}, {"mergeable_state": None},
    {"head": None},
])
def test_unknown_or_unsafe_pr_state_blocks(change):
    code, decisions, calls = outcome(FakeApi(prs=[make_pr(**change)]))
    assert calls == [] and decisions and decisions[0]["outcome"] == "blocked"


def test_a_pr_without_an_author_is_never_evaluated_or_merged():
    code, decisions, calls = outcome(FakeApi(prs=[make_pr(user=None)]))
    assert calls == [] and decisions == []


def _checks(*extra, drop=()):
    return [c for c in GOOD_CHECKS if c["name"] not in drop] + list(extra)


@pytest.mark.parametrize("checks", [
    None, [], _checks(drop=("test",)), _checks(drop=("TIM full suite",)),
    _checks(drop=("test",)) + [run_ok("test", app="evil-app")],
    _checks({"name": "extra", "status": "in_progress", "conclusion": None}),
    _checks({"name": "extra", "status": "completed", "conclusion": "failure"}),
    _checks({"name": "extra", "status": "completed", "conclusion": "skipped"}),
    _checks({"name": "extra", "status": "completed", "conclusion": "cancelled"}),
    _checks({"name": "test", "status": "completed", "conclusion": "failure", "app": {"slug": "github-actions"},
             "details_url": f"https://github.com/{REPO}/actions/runs/101/job/2"}),
    _checks({"name": "test", "status": "queued", "conclusion": None, "app": {"slug": "github-actions"},
             "details_url": f"https://github.com/{REPO}/actions/runs/101/job/2"}),
])
def test_missing_pending_failed_or_spoofed_checks_block(checks):
    api = FakeApi(checks=checks)
    if checks is None:
        api.check_runs = lambda sha: None
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"


def _blocked_with(api):
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"
    return " ".join(decisions[0]["reasons"])


def test_a_job_named_test_from_another_workflow_is_ambiguous_and_blocks():
    runs = copy.deepcopy(GOOD_RUNS)
    runs[777] = {"path": ".github/workflows/other.yml", "event": "pull_request", "head_sha": SHA,
                 "head_repository": {"full_name": REPO}}
    api = FakeApi(checks=_checks(run_ok("test", run_id=777)), runs=runs)
    assert "ambiguous" in _blocked_with(api)


@pytest.mark.parametrize("change, expected", [
    ({"path": ".github/workflows/other.yml"}, "expected"),
    ({"event": "push"}, "expected"),
    ({"event": "pull_request_target"}, "expected"),
    ({"head_sha": "c" * 40}, "another commit"),
    ({"head_repository": {"full_name": "fork/repo"}}, "different repository"),
    ({"head_repository": None}, "different repository"),
])
def test_required_checks_must_come_from_the_expected_workflow_for_this_head(change, expected):
    runs = copy.deepcopy(GOOD_RUNS)
    runs[101].update(change)
    assert expected in _blocked_with(FakeApi(runs=runs))


def test_a_check_that_cannot_be_attributed_to_a_run_of_this_repo_blocks():
    for url in ("", None, "https://github.com/evil/repo/actions/runs/101/job/1", "https://example.com/actions/runs/101/job/1",
                f"https://github.com/{REPO}/actions/runs/101"):
        checks = _checks({**run_ok("test"), "details_url": url}, drop=("test",))
        assert "attributed" in _blocked_with(FakeApi(checks=checks))


def test_an_unknown_workflow_run_or_an_api_error_while_resolving_runs_blocks():
    code, decisions, calls = outcome(FakeApi(runs={102: GOOD_RUNS[102]}))  # run 101 cannot be resolved
    assert calls == [] and decisions[0]["outcome"] == "blocked"
    api = FakeApi()
    api.workflow_run = lambda run_id: (_ for _ in ()).throw(amc.ApiError("boom"))
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"


def test_the_same_check_twice_from_the_expected_workflow_is_fine_but_one_failure_blocks():
    both = _checks(run_ok("test"))
    assert outcome(FakeApi(checks=both))[2] == [("merge", 7, SHA, "squash")]
    failing = _checks({**run_ok("test"), "conclusion": "failure"})
    assert outcome(FakeApi(checks=failing))[2] == []


@pytest.mark.parametrize("status", [
    None,
    status_of(),                                                                     # gate status missing
    status_of(status_entry(state="pending"), state="pending"),                       # still running
    status_of(status_entry(state="failure"), state="failure"),
    status_of(status_entry(state="error"), state="failure"),
    status_of(status_entry(creator="tim-worker")),                                   # spoofed by the worker identity
    status_of(status_entry(creator="github-actions")),                               # wrong login spelling
    status_of(status_entry(context="PR gate")),                                      # wrong context
    status_of(status_entry(), status_entry(state="failure"), state="failure"),       # duplicate context
    status_of(status_entry(), status_entry(creator="tim-worker")),                   # duplicate, one spoofed
    status_of(status_entry(), status_entry(context="other", state="failure"), state="failure"),
    status_of(status_entry(), status_entry(context="other", state="pending"), state="pending"),
    status_of(status_entry(url=None)), status_of(status_entry(url="")),
    status_of(status_entry(url="https://github.com/evil/repo/actions/runs/104")),
    status_of(status_entry(url=f"https://github.com/{REPO}/pull/7")),
    status_of(status_entry(run_id=999)),                                             # run that does not resolve
    {"state": "success", "total_count": 5, "statuses": [status_entry()]},            # truncated list
    {"state": "success", "total_count": 1, "statuses": "nope"},
])
def test_bad_missing_or_spoofed_commit_statuses_block(status):
    if status and isinstance(status["statuses"], list):  # the review is fine, so only the named defect can block
        status = {**status, "total_count": status["total_count"] + 1, "statuses": [*status["statuses"], review_entry()]}
    api = FakeApi(status=status)
    if status is None:
        api.commit_status = lambda sha: None
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"


@pytest.mark.parametrize("change", [{"path": ".github/workflows/other.yml"}, {"event": "pull_request"},
                                    {"event": "push"}])
def test_the_gate_status_must_come_from_the_gate_workflow(change):
    runs = copy.deepcopy(GOOD_RUNS)
    runs[104].update(change)
    assert "comes from" in _blocked_with(FakeApi(runs=runs))


def test_a_clean_gate_status_from_the_gate_workflow_is_accepted():
    assert outcome(FakeApi(status=status_of(status_entry(), review_entry())))[2] == [("merge", 7, SHA, "squash")]


def test_gate_violations_and_gate_crashes_block():
    assert outcome(FakeApi(), gate=lambda pr: [".github/x: protected path"])[2] == []

    def boom(pr):
        raise RuntimeError("git exploded")

    code, decisions, calls = outcome(FakeApi(), gate=boom)
    assert calls == [] and decisions[0]["outcome"] == "blocked"


def test_head_moving_between_evaluation_and_merge_blocks():
    api = FakeApi(fresh={"head": {"ref": "claude/issue-7-fix", "sha": "c" * 40, "repo": {"full_name": REPO}}})
    code, decisions, calls = outcome(api)
    assert calls == [] and "changed during evaluation" in decisions[0]["reasons"][0]


def test_state_change_between_evaluation_and_merge_blocks():
    assert outcome(FakeApi(fresh={"mergeable_state": "behind"}))[2] == []
    assert outcome(FakeApi(fresh={"state": "closed"}))[2] == []


def test_merge_api_refusal_is_recorded_and_never_raises():
    code, decisions, calls = outcome(FakeApi(fail={"merge"}))
    assert code == 1 and decisions[0]["outcome"] == "unknown" and "ApiError" in decisions[0]["reasons"][0]


@pytest.mark.parametrize("fresh", [
    {"base": {"ref": "other", "sha": BASE_SHA}}, {"base": {"ref": "platform-main", "sha": "c" * 40}},
    {"user": {"login": "someone"}}, {"merged": True}, {"mergeable": None},
])
def test_any_change_of_the_pull_request_before_the_merge_blocks(fresh):
    code, decisions, calls = outcome(FakeApi(fresh=fresh))
    assert calls == [] and "changed during evaluation" in decisions[0]["reasons"][0]


@pytest.mark.parametrize("base", [None, {}, {"sha": None}, {"sha": "abc"}, {"sha": "c" * 40}])
def test_the_merge_base_must_be_the_checked_base(base):
    assert "merge base" in _blocked_with(FakeApi(behind={"behind_by": 0, "merge_base_commit": base}))


@pytest.mark.parametrize("answer", [None, {}, {"merged": False}, {"merged": True}, {"merged": True, "sha": "abc"}, {"merged": "true"}, "ok"])
def test_an_unconfirmed_merge_stops_the_run_before_the_next_candidate(answer):
    api = FakeApi(prs=[make_pr(7), make_pr(8)])
    api.merge = lambda number, sha, method: (api.calls.append(number), answer)[1]
    code, decisions, calls = outcome(api)
    assert code == 1 and calls == [7] and [d["outcome"] for d in decisions] == ["unknown"]


def real_skipped(name="codeql", run_id=101):
    """Shape GitHub really returns for a CI job that never runs on pull requests (seen on PR 650, 2027-01-01)."""
    return {**run_ok(name, run_id=run_id), "conclusion": "skipped"}


def test_only_the_named_job_of_the_expected_workflow_may_be_skipped():
    assert outcome(FakeApi(checks=_checks(real_skipped(), drop=("codeql",))))[2] == [("merge", 7, SHA, "squash")]
    runs = {**copy.deepcopy(GOOD_RUNS), 777: {**GOOD_RUNS[101], "path": ".github/workflows/other.yml"}}
    for bad in (real_skipped("lint"), real_skipped("test"), real_skipped(run_id=777), {**real_skipped(), "details_url": ""},
                {**real_skipped(), "app": {"slug": "evil"}}, {**real_skipped(), "conclusion": "failure"}):
        assert outcome(FakeApi(checks=_checks(bad, drop=("codeql",)), runs=runs))[2] == [], bad


@pytest.mark.parametrize("behind", [{"behind_by": 1}, {"behind_by": 40}, {}, {"behind_by": None}, {"behind_by": "0"},
                                    {"behind_by": False}, {"behind_by": 1, "merge_base_commit": {"sha": BASE_SHA}}])
def test_a_head_that_is_behind_the_base_or_unknown_is_never_merged(behind):
    code, decisions, calls = outcome(FakeApi(behind=behind))
    assert calls == [] and "up to date" in decisions[0]["reasons"][0]


@pytest.mark.parametrize("name", ["pull", "compare", "check_runs", "commit_status"])
def test_api_errors_while_evaluating_block(name):
    code, decisions, calls = outcome(FakeApi(fail={name}))
    assert calls == [] and decisions[0]["outcome"] == "blocked"


def test_listing_failure_fails_the_run_and_merges_nothing():
    api = FakeApi(fail={"open_pulls"})
    out = []
    assert amc.run(api, clean_gate, POLICY, REPO, emit=out.append) == 1 and api.calls == []


def test_draft_is_marked_ready_first_and_merged_only_on_a_later_run():
    api = FakeApi(prs=[make_pr(draft=True, mergeable_state="draft")])
    code, decisions, calls = outcome(api)
    assert decisions[0]["outcome"] == "marked-ready" and calls == [("ready", "PR_abc")]
    assert not any(call[0] == "merge" for call in calls)


def test_dry_run_changes_nothing():
    code, decisions, calls = outcome(FakeApi(), policy={**POLICY, "dry_run": True})
    assert decisions[0]["outcome"] == "would-merge" and calls == []
    draft = FakeApi(prs=[make_pr(draft=True, mergeable_state="draft")])
    assert outcome(draft, policy={**POLICY, "dry_run": True})[1][0]["outcome"] == "would-mark-ready"


def test_disabled_policy_touches_nothing_at_all():
    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"API used while disabled: {name}")

    out = []
    assert amc.run(Untouchable(), clean_gate, {**POLICY, "enabled": False}, REPO, emit=out.append) == 0
    assert "disabled" in out[0]


def test_empty_worker_list_means_no_pr_is_eligible():
    assert outcome(FakeApi(), policy={**POLICY, "worker_logins": []})[1] == []


def test_at_most_the_configured_number_of_would_merge_decisions_per_dry_run():
    api = FakeApi(prs=[make_pr(7), make_pr(8), make_pr(9)])
    code, decisions, calls = outcome(api, policy={**POLICY, "dry_run": True, "max_merges_per_run": 2})
    assert [d["pr"] for d in decisions] == [7, 8] and calls == []


def test_a_real_run_merges_at_most_one_pull_request():
    api = FakeApi(prs=[make_pr(7), make_pr(8)])
    code, decisions, calls = outcome(api)
    assert [call[1] for call in calls] == [7] and [d["pr"] for d in decisions] == [7]


def test_a_policy_for_real_merges_must_allow_exactly_one_merge_per_run(tmp_path):
    for value in (2, 3, 5):
        path = tmp_path / "policy.json"
        path.write_text(json.dumps({**POLICY, "max_merges_per_run": value}))
        with pytest.raises(amc.ControllerError, match="exactly one"):
            amc.load_policy(path)
    path.write_text(json.dumps({**POLICY, "dry_run": True, "max_merges_per_run": 3}))
    assert amc.load_policy(path)["max_merges_per_run"] == 3


def test_the_rulesets_are_read_again_right_before_the_merge():
    api = FakeApi()
    reads = []
    original = api.rulesets
    api.rulesets = lambda: (reads.append(1), original())[1]
    assert outcome(api)[2] == [("merge", 7, SHA, "squash")]
    assert len(reads) == 3, "once at the start of the run before and again after the reservation"


def test_a_ruleset_that_changes_after_the_start_of_the_run_blocks_the_merge():
    api = FakeApi()
    original = api.rulesets
    state = {"calls": 0}

    def rulesets():
        state["calls"] += 1
        if state["calls"] == 2:  # between the start check and the merge someone adds a bypass to the merge conditions
            api.details[MERGE]["bypass_actors"] = [{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}]
        return original()

    api.rulesets = rulesets
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked" and "rulesets:" in decisions[0]["reasons"][0]


def test_a_ruleset_read_error_right_before_the_merge_blocks_it():
    api = FakeApi()
    original = api.ruleset
    state = {"calls": 0}

    def ruleset(ruleset_id):
        state["calls"] += 1
        if state["calls"] > 3:  # three rulesets at the start of the run
            raise amc.ApiError("rate limited")
        return original(ruleset_id)

    api.ruleset = ruleset
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"


def test_the_dry_run_also_applies_the_guard_so_would_merge_means_it_would_pass():
    api = FakeApi()
    original = api.rulesets
    state = {"calls": 0}

    def rulesets():
        state["calls"] += 1
        if state["calls"] == 2:
            api.details[UPDATE]["bypass_actors"] = []
        return original()

    api.rulesets = rulesets
    code, decisions, calls = outcome(api, policy={**POLICY, "dry_run": True})
    assert decisions[0]["outcome"] == "blocked"


# --- independent review, off switch, daily limit ------------------------------------------------------

@pytest.mark.parametrize("entries", [
    [],
    [review_entry(state="pending")], [review_entry(state="failure")], [review_entry(state="error")],
    [review_entry(creator="tim-worker")], [review_entry(creator="tim-worker", kind="User")],
    [review_entry(user_id=617)], [review_entry(user_id=None)], [review_entry(user_id="616")], [review_entry(key="event-1")],
    [review_entry(creator="github-actions[bot]")], [review_entry(kind="User")], [review_entry(kind=None)],
    [{**review_entry(), "creator": None}], [{**review_entry(), "context": "TIM-review/head"}],
    [review_entry(), review_entry()],
])
def test_without_the_reviewer_apps_own_pass_nothing_is_merged(entries):
    code, decisions, calls = outcome(FakeApi(status=status_of(status_entry(), *entries)))
    assert calls == [] and decisions[0]["outcome"] == "blocked"
    assert any("independent review" in reason for reason in decisions[0]["reasons"])


def event(number, kind, actor, at="2027-01-01T20:00:00Z"):
    return {"id": number, "event": kind, "actor": {"login": actor}, "created_at": at}


def reviewed(api, key):
    api.status = status_of(status_entry(), review_entry(key=key))
    return api


def test_a_review_from_before_a_stop_is_void_even_on_a_new_pull_request():
    events = [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner", "2027-01-02T08:00:00Z")]
    for key, merges in (("issue-9000", 0), ("event-1", 0), ("event-2", 1)):
        api = reviewed(FakeApi(), key)
        api.events = events
        assert len(outcome(api)[2]) == merges, key


def test_two_switch_ons_in_the_same_second_are_different():
    same = "2027-01-02T08:00:00Z"
    api = reviewed(FakeApi(), "event-2")
    api.events = [event(1, "closed", "tim-owner", same), event(2, "reopened", "tim-owner", same),
                  event(3, "closed", "tim-owner", same), event(4, "reopened", "tim-owner", same)]
    assert outcome(api)[2] == []
    assert len(outcome(reviewed(api, "event-4"))[2]) == 1


NOTE = f"issue-9000 pr=6 sha={SHA} run=1-{'0' * 16}"


@pytest.mark.parametrize("notes", [
    [{"state": "pending", "description": NOTE}],
    [{"state": "success", "description": NOTE.replace("pr=6", "pr=5")}, {"state": "pending", "description": NOTE}],
    [{"state": "error", "description": NOTE}], [{"state": "pending", "description": "x"}],
    [{"state": "pending", "description": None}],
])
def test_an_unfinished_or_unreadable_merge_note_keeps_the_loop_stopped(notes):
    api = FakeApi()
    api.notes = notes
    code, out = run_closed(api)
    assert api.calls == [] and api.pulls == 0 and len(out) == 1


@pytest.mark.parametrize("broken", ["lost answer", "end not recorded"])
def test_a_merge_without_a_recorded_end_stops_later_runs_until_the_owner_switches_on_again(broken):
    api = FakeApi(fail={"merge"} if broken == "lost answer" else {"add_ledger success"})
    outcome(api)
    assert [note["state"] for note in api.notes] == ["pending"]
    api.fail, before = set(), list(api.calls)
    api.prs = {8: make_pr(8)}
    assert outcome(api)[2] == before  # a restart with a new pull request
    api.events = [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner")]
    assert outcome(reviewed(api, "event-2"))[2] == [*before, ("merge", 8, SHA, "squash")]


@pytest.mark.parametrize("events", [
    [event(1, "closed", "tim-owner")],
    [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner")],
])
def test_switching_off_while_the_reservation_is_written_stops_the_merge(events):
    api = FakeApi()
    add = api.add_ledger

    def add_and_switch(spec, state, note):
        add(spec, state, note)
        api.events = events
        api.control["state"] = "open" if len(events) == 2 else "closed"

    api.add_ledger = add_and_switch
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked"
    assert [note["state"] for note in api.notes] == ["pending", "failure"]  # a certain end, so nothing stays locked
    assert amc.open_reservations(api.notes, "issue-9000") == []


@pytest.mark.parametrize("events", [
    [event(1, "closed", "tim-owner")], [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner")]])
def test_switching_off_during_the_last_check_stops_the_merge(events):
    api = FakeApi()
    original = api.closed_pulls_since

    def closed_pulls_since(base, since):
        if api.notes:  # the slow reads after the reservation; the switch was already read before them
            api.events, api.control["state"] = events, "open" if len(events) == 2 else "closed"
        return original(base, since)

    api.closed_pulls_since = closed_pulls_since
    assert outcome(api)[2] == [] and [note["state"] for note in api.notes] == ["pending", "failure"]


@pytest.mark.parametrize("change", ["withdrawn", "unreadable"])
def test_a_review_withdrawn_after_the_reservation_stops_the_merge(change):
    api = FakeApi()
    add = api.add_ledger

    def add_and_change(spec, state, note):
        add(spec, state, note)
        if change == "unreadable":  # the review itself stays valid, so only the read error can stop the merge
            api.fail = {"commit_status"}
        else:
            api.status = status_of(status_entry(), review_entry(state="failure"))

    api.add_ledger = add_and_change
    assert outcome(api)[2] == [] and [note["state"] for note in api.notes] == ["pending", "failure"]


def test_every_reservation_is_unique_even_when_the_same_workflow_run_is_repeated(monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    first, second = FakeApi(), FakeApi()
    outcome(first), outcome(second)
    assert first.notes[0]["description"] != second.notes[0]["description"]
    assert all(amc.LEDGER_NOTE.fullmatch(api.notes[0]["description"]) for api in (first, second))


@pytest.mark.parametrize("age, merges", [(23, 0), (25, 1), (None, 0)])
def test_a_merge_in_the_ledger_counts_for_the_daily_limit_before_the_pull_list_shows_it(age, merges):
    api = FakeApi()
    at = None if age is None else f"{datetime.now(timezone.utc) - timedelta(hours=age):%Y-%m-%dT%H:%M:%SZ}"
    api.notes = [{"state": "success", "description": NOTE, "created_at": at}]
    assert run_closed(api)[0] in (0, 1) and len(api.calls) == merges


def test_a_combined_status_without_a_total_blocks():
    status = {key: value for key, value in GOOD_STATUS.items() if key != "total_count"}
    assert outcome(FakeApi(status=status))[2] == []


def test_the_reservation_is_written_before_the_merge_and_must_be_exclusive():
    api = FakeApi()
    assert len(outcome(api)[2]) == 1 and [note["state"] for note in api.notes] == ["pending", "success"]
    assert outcome(FakeApi(fail={"add_ledger pending"}))[2] == []
    for extra in ([], [{"state": "pending", "description": NOTE}]):  # not stored, or a second controller was faster
        api = FakeApi()
        api.add_ledger = lambda spec, state, note: api.notes.extend(extra and [*extra, {"state": state, "description": note}] if state == "pending" else [])
        assert outcome(api)[2] == []


@pytest.mark.parametrize("created, reopened, merges", [
    ("2027-01-01T08:00:01Z", None, 1), ("2027-01-01T08:00:00Z", None, 0), (None, None, 0),
    ("2027-01-02T09:00:00Z", "2027-01-02T08:59:59Z", 1),
    ("2027-01-02T09:00:00Z", "2027-01-02T10:00:00Z", 0),   # built before the stop: needs a new run
    ("2027-01-02T09:00:00Z", None, 1),
])
def test_switching_on_again_does_not_revive_older_pull_requests(created, reopened, merges):
    api = FakeApi(prs=[make_pr(created_at=created)])
    if reopened:
        api.events = [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner", reopened)]
        reviewed(api, "event-2")
    assert len(outcome(api)[2]) == merges


def test_off_and_on_again_during_a_run_stops_that_run():
    api = FakeApi()
    original = api.check_runs

    def check_runs(sha):
        api.events = [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner")]
        return original(sha)

    api.check_runs = check_runs
    code, decisions, calls = outcome(api)
    assert calls == [] and "during this run" in decisions[0]["reasons"][0]


@pytest.mark.parametrize("control, events", [
    ({"state": "closed"}, []),
    ({"state": None}, []),
    ({"user": {"login": "tim-worker"}}, []), ({"user": None}, []),
    ({"number": 901}, []), ({"pull_request": {"url": "x"}}, []),
    ({}, [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-worker")]),         # the worker switches itself on
    ({}, [event(1, "closed", "tim-owner"), event(2, "reopened", "tim-owner"),
          event(3, "closed", "tim-owner"), event(4, "reopened", "tim-worker")]),
    ({}, [event(4, "reopened", "tim-worker"), event(2, "reopened", "tim-owner")]),        # order of the answer is irrelevant
    ({}, [event(1, "closed", "tim-owner")]),                                              # history disagrees with state
    ({}, [{**event(1, "reopened", "x"), "actor": None}]), ({}, [{"event": "reopened"}]),
    ({}, None), ({}, ["x"]),
    ({}, [{"id": 1}, {"id": 2}]),                                                        # event types missing
    ({}, [event(1, "closed", "tim-owner"), {**event(2, "x", "tim-worker"), "event": None}]),
    ({}, [event(2, "closed", "tim-owner"), event(2, "reopened", "tim-owner")]),          # duplicate id
    ({}, [event(1, "closed", "tim-owner", "2027-01-02T00:00:00Z"), event(2, "reopened", "tim-owner")]),  # ids against times
])
def test_the_off_switch_stops_before_any_pull_request_is_looked_at(control, events):
    api = FakeApi(fail={"open_pulls"})
    api.control.update(control)
    api.events = events
    code, decisions, calls = outcome(api)
    assert code == 0 and calls == [] and [d["scope"] for d in decisions] == ["loop"]


def test_an_owner_can_switch_the_loop_back_on_and_other_events_do_not_matter():
    api = reviewed(FakeApi(), "event-2")
    api.events = [event(1, "closed", "tim-worker"), event(2, "reopened", "Tim-Owner"), event(3, "labeled", "tim-worker")]
    assert outcome(api)[2] == [("merge", 7, SHA, "squash")]


@pytest.mark.parametrize("name", ["issue", "issue_events", "closed_pulls_since", "ledger"])
def test_an_unreadable_switch_or_history_fails_closed(name):
    code, out = run_closed(FakeApi(fail={name}))
    assert code == 1 and "failed closed" in out[0]


@pytest.mark.parametrize("draft", [False, True])
def test_switching_off_during_the_run_stops_the_next_write(draft):
    api = FakeApi(prs=[make_pr(draft=True, mergeable_state="draft") if draft else make_pr()])
    original = api.check_runs

    def check_runs(sha):
        api.control["state"] = "closed"
        return original(sha)

    api.check_runs = check_runs
    code, decisions, calls = outcome(api)
    assert calls == [] and decisions[0]["outcome"] == "blocked" and "switched off" in decisions[0]["reasons"][0]


NOW = datetime(2027, 1, 2, 12, 0, 0, tzinfo=timezone.utc)


def merged_pr(hours_ago, **over):
    stamp = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return make_pr(5, **{"state": "closed", "merged_at": stamp, "updated_at": stamp, **over})


def run_at_now(api):
    out = []
    amc.run(api, clean_gate, POLICY, REPO, emit=out.append, token_kind="app", clock=lambda: NOW)
    return out, api.calls


@pytest.mark.parametrize("pr, merges", [
    (merged_pr(1), 0), (merged_pr(23.9), 0), (merged_pr(24), 1), (merged_pr(40), 1),
    (merged_pr(1, merged_at=None), 1),                                       # closed without a merge
    (merged_pr(1, user={"login": "tim-owner"}), 1),                          # normal pull requests do not use up the day
    (merged_pr(1, user={"login": "TIM-WORKER"}), 0),
    (merged_pr(1, head={"ref": "codex/research-422"}), 0), (merged_pr(1, head=None), 0),  # any branch counts
    (merged_pr(1, user=None), 0), ({"number": 5, "user": {"login": "tim-owner"}}, 0),     # unreadable: fail closed
    (merged_pr(1, merged_at="yesterday"), 0), (merged_pr(1, merged_at=5), 0),  # unreadable: fail closed
])
def test_at_most_one_worker_merge_in_24_hours(pr, merges):
    api = FakeApi()
    api.closed = [pr]
    assert len(run_at_now(api)[1]) == merges


def test_a_merge_by_someone_else_during_the_run_uses_up_the_day():
    api = FakeApi()
    original = api.check_runs

    def check_runs(sha):
        api.closed = [merged_pr(0)]
        return original(sha)

    api.check_runs = check_runs
    out, calls = run_at_now(api)
    assert calls == [] and "daily limit" in out[0]


def test_other_authors_and_other_bases_are_not_evaluated():
    prs = [make_pr(7, user={"login": "human"}), make_pr(8, base={"ref": "main", "sha": BASE_SHA})]
    code, decisions, calls = outcome(FakeApi(prs=prs))
    assert decisions == [] and calls == []


def test_worker_login_comparison_ignores_case_only():
    assert outcome(FakeApi(prs=[make_pr(user={"login": "Tim-Worker"})]))[2] == [("merge", 7, SHA, "squash")]
    assert outcome(FakeApi(prs=[make_pr(user={"login": "tim-worker2"})]))[1] == []


# --- base race, branch rules, merger token -----------------------------------------------------------

def test_base_moving_between_evaluation_and_merge_blocks_the_merge():
    moved = {"behind_by": 1, "merge_base_commit": {"sha": BASE_SHA}}
    api = FakeApi(behind=[GOOD_COMPARE, moved])
    code, decisions, calls = outcome(api)
    assert calls == [] and "base branch moved" in decisions[0]["reasons"][0]
    other_base = {"behind_by": 0, "merge_base_commit": {"sha": "e" * 40}}
    assert outcome(FakeApi(behind=[GOOD_COMPARE, other_base]))[2] == []
    assert outcome(FakeApi(behind=[GOOD_COMPARE, {}]))[2] == []


def test_the_compare_is_repeated_right_before_the_merge():
    api = FakeApi(behind=[GOOD_COMPARE, GOOD_COMPARE])
    seen = []
    original = api.compare
    api.compare = lambda base, sha: (seen.append(sha), original(base, sha))[1]
    assert outcome(api)[2] == [("merge", 7, SHA, "squash")] and len(seen) == 2


def run_closed(api, policy=POLICY):
    out = []
    code = amc.run(api, clean_gate, policy, REPO, emit=out.append, token_kind="app")
    return code, out


def mutate(api, ruleset_id, fn):
    fn(api.details[ruleset_id])
    return api


MERGE, UPDATE, AUTO = 11, 12, 14


def status_rule(api):
    return next(rule for rule in api.details[MERGE]["rules"] if rule["type"] == "required_status_checks")["parameters"]


def auto_rule(api):
    return api.details[AUTO]["rules"][0]["parameters"]


def _pop_pr_params(a):
    api = mutate(a, MERGE, lambda r: None)
    next(rule for rule in api.details[MERGE]["rules"] if rule["type"] == "pull_request")["parameters"].clear()
    return api

@pytest.mark.parametrize("name, fn", [
    # pull_request rule parameter completeness
    ("PR rule missing required_approving_review_count", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("required_approving_review_count"))),
    ("PR rule missing dismiss_stale_reviews_on_push", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("dismiss_stale_reviews_on_push"))),
    ("PR rule missing required_reviewers", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("required_reviewers"))),
    ("PR rule missing require_code_owner_review", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("require_code_owner_review"))),
    ("PR rule missing dismissal_restriction", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("dismissal_restriction"))),
    ("PR rule missing require_last_push_approval", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("require_last_push_approval"))),
    ("PR rule missing required_review_thread_resolution", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("required_review_thread_resolution"))),
    ("PR rule missing require_extra_approval_for_unattributed_changes", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("require_extra_approval_for_unattributed_changes"))),
    ("PR rule missing allowed_merge_methods", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].pop("allowed_merge_methods"))),
    ("PR rule has extra parameter", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(extra_param=True))),
    ("PR rule wrong dismiss_stale_reviews_on_push", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(dismiss_stale_reviews_on_push=True))),
    ("PR rule wrong required_reviewers", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(required_reviewers=["user1"]))),
    ("PR rule wrong require_code_owner_review", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(require_code_owner_review=True))),
    ("PR rule wrong require_last_push_approval", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(require_last_push_approval=True))),
    ("PR rule wrong required_review_thread_resolution", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(required_review_thread_resolution=True))),
    ("PR rule wrong require_extra_approval_for_unattributed_changes", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(require_extra_approval_for_unattributed_changes=False))),
    ("PR rule wrong allowed_merge_methods", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(allowed_merge_methods=["squash"]))),
    ("PR rule wrong dismissal_restriction enabled", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"]["dismissal_restriction"].update(enabled=True))),
    ("status check rule missing do_not_enforce_on_create", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"].pop("do_not_enforce_on_create"))),
    ("status check rule wrong do_not_enforce_on_create", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"].update(do_not_enforce_on_create=True))),
    ("status check rule has duplicate contexts", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"].append(
        {"context": "test", "integration_id": 15368}))),
    ("status check rule has extra context", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"].append(
        {"context": "extra-check", "integration_id": 15368}))),
    # Type validation: wrong types must be rejected
    ("PR rule required_approving_review_count is bool not int", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(required_approving_review_count=False))),
    ("PR rule dismiss_stale_reviews_on_push is int not bool", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(dismiss_stale_reviews_on_push=0))),
    ("PR rule required_reviewers is dict not list", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(required_reviewers={}))),
    ("PR rule allowed_merge_methods is string not list", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(allowed_merge_methods="squash"))),
    ("status check strict policy is string not bool", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"].update(strict_required_status_checks_policy="true"))),
    ("status check do_not_enforce_on_create is int not bool", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"].update(do_not_enforce_on_create=0))),
    ("status check integration_id is string not int", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"][0].update(integration_id="15368"))),
    ("status check context is int not string", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"][0].update(context=1))),
    # Unknown/unexpected parameters must be rejected
    ("PR rule has unknown security parameter", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(unknown_security_param=True))),
    ("status check rule has unknown parameter", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"].update(unknown_param="value"))),
    ("status check entry has unknown key", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"][0].update(unknown_key="value"))),
    ("status check malformed entry (not dict)", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "required_status_checks")["parameters"]["required_status_checks"].append("malformed"))),
    # the reported flaw: a bypass actor on the ruleset that carries the mandatory checks
    ("merger app bypasses the merge conditions", lambda a: mutate(a, MERGE, lambda r: r.update(bypass_actors=[
        {"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}]))),
    ("any bypass on the merge conditions", lambda a: mutate(a, MERGE, lambda r: r.update(bypass_actors=[
        {"actor_id": 1, "actor_type": "RepositoryRole", "bypass_mode": "pull_request"}]))),
    ("bypass list missing on the merge conditions", lambda a: mutate(a, MERGE, lambda r: r.pop("bypass_actors"))),
    ("bypass list null on the merge conditions", lambda a: mutate(a, MERGE, lambda r: r.update(bypass_actors=None))),
    ("no bypass actor on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r.update(bypass_actors=[]))),
    ("bypass list missing on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r.pop("bypass_actors"))),
    ("a third bypass actor on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"].append(
        {"actor_id": 9, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}))),
    ("admins missing on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"].pop())),
    ("write role instead of admins on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"][1].update(
        actor_id=4))),
    ("merger twice on restrict updates", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"].__setitem__(
        1, dict(r["bypass_actors"][0])))),
    ("malformed bypass actor", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"].__setitem__(1, "admin"))),
    ("wrong merger app id", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"][0].update(actor_id=7))),
    ("merger bypass only for pull requests", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"][0].update(
        bypass_mode="pull_request"))),
    ("merger is not an integration", lambda a: mutate(a, UPDATE, lambda r: r["bypass_actors"][0].update(
        actor_type="Team"))),
    ("restrict updates carries a mandatory rule", lambda a: mutate(a, UPDATE, lambda r: r["rules"].append(
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}}))),
    ("merge conditions lose a rule", lambda a: mutate(a, MERGE, lambda r: r.update(
        rules=[rule for rule in r["rules"] if rule["type"] != "deletion"]))),
    ("merge conditions gain a rule", lambda a: mutate(a, MERGE, lambda r: r["rules"].append({"type": "creation"}))),
    ("merge conditions not active", lambda a: mutate(a, MERGE, lambda r: r.update(enforcement="evaluate"))),
    ("merge conditions disabled", lambda a: mutate(a, MERGE, lambda r: r.update(enforcement="disabled"))),
    ("restrict updates not active", lambda a: mutate(a, UPDATE, lambda r: r.update(enforcement="evaluate"))),
    ("a tag ruleset", lambda a: mutate(a, MERGE, lambda r: r.update(target="tag"))),
    ("an organization ruleset", lambda a: mutate(a, MERGE, lambda r: r.update(source_type="Organization"))),
    ("other branch", lambda a: mutate(a, MERGE, lambda r: r["conditions"]["ref_name"].update(include=["refs/heads/main"]))),
    ("default-branch alias", lambda a: mutate(a, MERGE, lambda r: r["conditions"]["ref_name"].update(include=["~DEFAULT_BRANCH"]))),
    ("base branch excluded", lambda a: mutate(a, MERGE, lambda r: r["conditions"]["ref_name"].update(
        exclude=["refs/heads/platform-main"]))),
    ("two branches", lambda a: mutate(a, MERGE, lambda r: r["conditions"]["ref_name"].update(
        include=["refs/heads/platform-main", "refs/heads/x"]))),
    ("no conditions", lambda a: mutate(a, MERGE, lambda r: r.pop("conditions"))),
    ("not strict", lambda a: status_rule(a).update(strict_required_status_checks_policy=False)),
    ("strict missing", lambda a: status_rule(a).pop("strict_required_status_checks_policy")),
    ("strict as string", lambda a: status_rule(a).update(strict_required_status_checks_policy="true")),
    ("test not required", lambda a: status_rule(a).update(required_status_checks=[
        entry for entry in status_rule(a)["required_status_checks"] if entry["context"] != "test"])),
    ("full suite not required", lambda a: status_rule(a).update(required_status_checks=[
        entry for entry in status_rule(a)["required_status_checks"] if entry["context"] != "TIM full suite"])),
    ("gate status not required", lambda a: status_rule(a).update(required_status_checks=[
        entry for entry in status_rule(a)["required_status_checks"] if entry["context"] != "pr-gate/head"])),
    ("check bound to any app", lambda a: status_rule(a)["required_status_checks"][0].pop("integration_id")),
    ("check bound to another app", lambda a: status_rule(a)["required_status_checks"][0].update(integration_id=1)),
    ("no required checks at all", lambda a: status_rule(a).update(required_status_checks=[])),
    ("human approvals required", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request")["parameters"].update(
        required_approving_review_count=1))),
    ("approvals unknown", lambda a: mutate(a, MERGE, lambda r: next(
        rule for rule in r["rules"] if rule["type"] == "pull_request").pop("parameters"))),
    ("rule not effective on the branch", lambda a: a.effective.__setitem__(slice(None), [
        rule for rule in a.effective if not (rule["type"] == "deletion" and rule["ruleset_id"] == MERGE)])),
    ("effective rules come from another ruleset", lambda a: a.effective.__setitem__(slice(None), [
        {**rule, "ruleset_id": 99} for rule in a.effective])),
    ("ruleset missing from the listing", lambda a: a.listing.pop(1)),
    ("ruleset twice in the listing", lambda a: a.listing.append({"id": 13, "name": "platform-main merge conditions"})),
    ("automatic merges missing", lambda a: a.listing.pop()),
    ("automatic merges not strict", lambda a: auto_rule(a).update(strict_required_status_checks_policy=False)),
    ("automatic merges without the review", lambda a: auto_rule(a)["required_status_checks"].pop()),
    ("review bound to GitHub Actions", lambda a: auto_rule(a)["required_status_checks"][3].update(integration_id=15368)),
    ("merger bypasses automatic merges", lambda a: a.details[AUTO]["bypass_actors"].append(
        {"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"})),
    ("merger instead of admins bypasses automatic merges", lambda a: a.details[AUTO].update(bypass_actors=[
        {"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}])),
    ("the review is demanded from every pull request", lambda a: status_rule(a)["required_status_checks"].append(
        {"context": "tim-review/head", "integration_id": 5151})),
    ("effective rule is weaker than the ruleset claims", lambda a: next(
        rule for rule in a.effective if rule["ruleset_id"] == AUTO).update(parameters={
            "strict_required_status_checks_policy": False, "required_status_checks": []})),
    ("effective rule twice", lambda a: a.effective.append(dict(a.effective[0]))),
    ("detail answer has another id", lambda a: a.details[AUTO].update(id=99)),
    ("detail answer has another name", lambda a: a.details[AUTO].update(name="other")),
    ("malformed rule entry", lambda a: a.details[AUTO]["rules"].append("x")),
    ("listing empty", lambda a: a.listing.clear()),
    ("details missing", lambda a: a.details.pop(MERGE)),
])
def test_every_deviation_in_the_rulesets_blocks_everything(name, fn):
    api = _built(fn)
    code, out = run_closed(api)
    assert code == 1 and api.calls == [], name
    # either a precise ruleset finding or, when the data cannot even be read, a fail-closed message
    assert json.loads(out[0])["scope"] == "rulesets" if out[0].startswith("{") else "failed closed" in out[0], name


def _built(fn):
    api = FakeApi()
    result = fn(api)  # the lambdas mutate the fake and may return it (mutate helper) or an unrelated value
    return result if isinstance(result, FakeApi) else api


@pytest.mark.parametrize("failing", ["rulesets", "ruleset", "branch_rules"])
def test_the_403_for_missing_rulesets_fails_the_run_closed(failing):
    api = FakeApi(fail={failing})
    code, out = run_closed(api)
    assert code == 1 and api.calls == [] and "failed closed" in out[0]


@pytest.mark.parametrize("bad", [None, {}, "x", 5])
def test_unreadable_ruleset_answers_block_everything(bad):
    for attribute in ("listing", "details", "effective"):
        api = FakeApi()
        setattr(api, attribute, bad)
        if attribute == "details":
            api.ruleset = lambda ruleset_id: bad
        assert run_closed(api)[0] == 1 and api.calls == []


def test_extra_unrelated_rulesets_do_not_hurt_and_the_complete_pair_allows_the_merge():
    api = FakeApi()
    api.listing.append({"id": 50, "name": "something else"})
    api.effective.append({"type": "creation", "ruleset_id": 50})
    assert outcome(api)[2] == [("merge", 7, SHA, "squash")]


def test_the_rulesets_check_can_only_be_skipped_in_a_dry_run():
    api = FakeApi()
    api.listing.clear()
    dry = {**POLICY, "dry_run": True, "require_rulesets": False}
    assert outcome(api, policy=dry)[1][0]["outcome"] == "would-merge"
    code, decisions, calls = outcome(api, policy={**POLICY, "dry_run": True})  # required: stop before any PR
    assert code == 1 and decisions[0]["scope"] == "rulesets" and len(decisions) == 1


def test_the_verify_command_reports_without_touching_anything(tmp_path, capsys, monkeypatch):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**POLICY, "dry_run": True}))
    good, bad = FakeApi(), FakeApi()
    mutate(bad, MERGE, lambda r: r.update(bypass_actors=[{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}]))
    monkeypatch.setattr(amc, "GhApi", lambda repo: good)
    assert amc.main(["--repo", REPO, "--policy", str(path), "--gate-policy", str(path), "--verify-rulesets"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    monkeypatch.setattr(amc, "GhApi", lambda repo: bad)
    assert amc.main(["--repo", REPO, "--policy", str(path), "--gate-policy", str(path), "--verify-rulesets"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and "no bypass actors" in report["problems"][0]
    assert good.calls == [] and bad.calls == []


@pytest.mark.parametrize("kind", ["github-token", "unknown", "", "App"])
def test_real_merges_need_the_merger_app_token(kind):
    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"API used without an app token: {name}")

    out = []
    assert amc.run(Untouchable(), clean_gate, POLICY, REPO, emit=out.append, token_kind=kind) == 1
    assert "App token" in out[0]
    assert outcome(FakeApi(), policy={**POLICY, "dry_run": True}, token_kind=kind)[1][0]["outcome"] == "would-merge"


def test_closed_pull_requests_are_paged_until_the_window_is_covered():
    def page(count, stamp):
        return json.dumps([{"updated_at": stamp}] * count)

    gh = Gh([page(100, "2027-01-02T11:00:00Z"), page(100, "2027-01-01T11:00:00Z"), page(1, "2026-12-01T00:00:00Z")])
    assert len(amc.GhApi(REPO, gh).closed_pulls_since("platform-main", NOW - timedelta(hours=24))) == 200
    assert len(gh.argv) == 2 and "state=closed" in gh.argv[0][2] and "sort=updated&direction=desc" in gh.argv[0][2]
    with pytest.raises(amc.ApiError, match="too many pages"):
        amc.GhApi(REPO, Gh([page(100, "2027-01-02T11:00:00Z")] * 10)).closed_pulls_since("platform-main", NOW - timedelta(hours=24))
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([json.dumps({"message": "x"})])).closed_pulls_since("platform-main", NOW)
    with pytest.raises(amc.ControllerError):
        amc.GhApi(REPO, Gh([])).closed_pulls_since("a b", NOW)


def test_control_issue_requests_are_validated():
    gh = Gh([json.dumps({"number": 900}), json.dumps([])])
    api = amc.GhApi(REPO, gh)
    assert api.issue(900) == {"number": 900} and gh.argv[0] == ["gh", "api", "repos/owner/repo/issues/900"]
    assert api.issue_events(900) == [] and gh.argv[1][2].startswith("repos/owner/repo/issues/900/events?")
    short = Gh([json.dumps([{"id": 1}]), json.dumps([{"id": 2}]), json.dumps([])])
    assert len(amc.GhApi(REPO, short).issue_events(900)) == 2  # a short page is not trusted to be the last


def test_ledger_requests_keep_only_notes_of_the_merger_app():
    spec = POLICY["merge_ledger"]
    mine = {"context": spec["context"], "creator": {"id": 424}, "state": "pending", "description": NOTE}
    page = [mine, {**mine, "creator": {"id": 7}}, {**mine, "context": "other"}]
    gh = Gh([json.dumps(page), json.dumps([]), json.dumps({"id": 1})])
    api = amc.GhApi(REPO, gh)
    assert api.ledger(spec) == [mine] and f"/commits/{'f' * 40}/statuses?" in gh.argv[0][2]
    api.add_ledger(spec, "pending", NOTE)
    assert gh.argv[2][2:5] == ["-X", "POST", f"repos/owner/repo/statuses/{'f' * 40}"]
    assert f"description={NOTE}" in gh.argv[2] and "state=pending" in gh.argv[2] and len(NOTE) <= 140
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([json.dumps([{**mine, "creator": None}]), json.dumps([])])).ledger(spec)
    for creator in ({}, {"id": "424"}):
        with pytest.raises(amc.ApiError):
            amc.GhApi(REPO, Gh([json.dumps([{**mine, "creator": creator}]), json.dumps([])])).ledger(spec)


@pytest.mark.parametrize("change", [
    {"context": "tim-review/head"}, {"context": "pr-gate/head"}, {"context": ""}, {"creator_id": 616}, {"creator_id": 0},
    {"creator_id": True}, {"commit": ""}, {"commit": "abc"}, {"extra": 1},
])
def test_an_enabled_policy_needs_a_separate_merge_ledger(tmp_path, change):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(POLICY))
    amc.load_policy(path)
    path.write_text(json.dumps({**POLICY, "merge_ledger": {**POLICY["merge_ledger"], **change}}))
    with pytest.raises(amc.ControllerError):
        amc.load_policy(path)


def test_control_issue_number_is_validated():
    for bad in (0, "900", True):
        with pytest.raises(amc.ControllerError):
            amc.GhApi(REPO, Gh([])).issue(bad)


def test_ruleset_requests_are_validated():
    gh = Gh([json.dumps([]), json.dumps({"id": 11}), json.dumps([])])
    api = amc.GhApi(REPO, gh)
    assert api.rulesets() == []
    assert gh.argv[0][2].startswith("repos/owner/repo/rulesets?includes_parents=true")
    assert api.ruleset(11) == {"id": 11} and gh.argv[1] == ["gh", "api", "repos/owner/repo/rulesets/11"]
    assert api.branch_rules("platform-main") == []
    assert gh.argv[2] == ["gh", "api", "repos/owner/repo/rules/branches/platform-main"]
    for bad in ("a/b", "x y"):
        with pytest.raises(amc.ControllerError):
            amc.GhApi(REPO, Gh([])).branch_rules(bad)
    for bad in ("11", 0, True, -3):
        with pytest.raises(amc.ControllerError):
            amc.GhApi(REPO, Gh([])).ruleset(bad)
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([subprocess.CalledProcessError(1, "gh", stderr="Upgrade to GitHub Pro")])).rulesets()


def test_the_controller_workflow_is_manual_only_and_distinguishes_the_token_kind():
    text = (ROOT / ".github" / "workflows" / "auto-merge-controller.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "\n  schedule:" not in text and "pull_request" not in text and "push:" not in text
    assert "if: github.ref == 'refs/heads/platform-main'" in text
    assert "\n    environment: tim-merger\n" in text  # key only reachable from platform-main, not as a repository secret
    assert "TIM_MERGER_TOKEN_KIND" in text and "create-github-app-token" in text
    assert "ref: platform-main" in text and "persist-credentials: false" not in text


# --- policy -------------------------------------------------------------------------------------------

def test_the_shipped_policy_is_inert():
    policy = amc.load_policy(ROOT / ".github" / "auto-merge-policy.json")
    assert policy["enabled"] is False and policy["dry_run"] is True and policy["worker_logins"] == []
    assert policy["require_rulesets"] is True and policy["require_app_token"] is True and policy["merger_app_id"] == 0
    assert policy["reviewer_status"]["creator"] == "" and policy["control_issue"]["number"] == 0


def test_the_shipped_policy_cannot_be_enabled_without_reviewer_and_control_issue(tmp_path):
    shipped = json.loads((ROOT / ".github" / "auto-merge-policy.json").read_text(encoding="utf-8"))
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**shipped, "enabled": True}))
    with pytest.raises(amc.ControllerError, match="reviewer, a merge ledger and a control issue"):
        amc.load_policy(path)


def test_no_required_check_of_the_shipped_policy_is_manual_only():
    """A required check whose workflow never runs on its event can never turn green and would block every merge."""
    for spec in amc.load_policy(ROOT / ".github" / "auto-merge-policy.json")["required_checks"]:
        assert f"\n  {spec['event']}:" in (ROOT / spec["workflow_path"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("change", [
    {"enabled": "yes"}, {"dry_run": 1}, {"merge_method": "fast-forward"}, {"worker_logins": "bot"},
    {"required_checks": []}, {"required_checks": ["test"]}, {"required_checks": [{"name": "test"}]},
    {"required_checks": [{"name": "t", "workflow_path": "w", "event": "e"}, {"name": "t", "workflow_path": "x", "event": "e"}]},
    {"required_checks": [{"name": "t", "workflow_path": "w", "event": "e", "extra": "x"}]},
    {"required_statuses": []}, {"required_statuses": ["pr-gate/head"]}, {"required_statuses": [{"context": "x"}]},
    {"required_statuses": [{"context": "c", "creator": "u", "workflow_path": "w", "event": "e"},
                           {"context": "c", "creator": "v", "workflow_path": "w", "event": "e"}]},
    {"dry_run": False, "require_rulesets": False}, {"dry_run": False, "require_app_token": False},
    {"dry_run": False, "merger_app_id": 0}, {"merger_app_id": -1}, {"merger_app_id": "4242"},
    {"check_integration_id": 0}, {"check_integration_id": None},
    {"require_rulesets": "yes"}, {"require_app_token": 1}, {"required_rulesets": []}, {"required_rulesets": "update"},
    {"required_rulesets": [{"name": "x", "rules": [], "bypass": "none"}]},
    {"required_rulesets": [{"name": "x", "rules": ["update"], "bypass": "everyone"}]},
    {"required_rulesets": [{"name": "x", "rules": ["update"]}]},
    # the mandatory rules must sit in rulesets without bypass: a merger-bypass ruleset may not carry them
    {"required_rulesets": [{"name": "a", "rules": ["pull_request", "required_status_checks", "non_fast_forward",
                                                   "deletion", "update"], "bypass": "merger_and_admins"}]},
    {"required_rulesets": [{"name": "a", "rules": ["update"], "bypass": "merger_and_admins"}]},
    {"required_rulesets": [{"name": "a", "rules": ["pull_request", "deletion"], "bypass": "none"},
                           {"name": "b", "rules": ["update"], "bypass": "merger_and_admins"}]},
    {"required_rulesets": [{"name": "a", "rules": ["pull_request", "required_status_checks", "non_fast_forward",
                                                   "deletion"], "bypass": "none"},
                           {"name": "a", "rules": ["update"], "bypass": "merger_and_admins"}]},
    {"reviewer_status": None}, {"reviewer_status": {"context": "tim-review/head"}},
    {"reviewer_status": {"context": "", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 5151}},
    {"reviewer_status": {"context": "tim-review/head", "creator": "", "creator_id": 616, "app_id": 5151}},               # enabled without a reviewer
    {"reviewer_status": {"context": "tim-review/head", "creator": "tim-reviewer", "creator_id": 616, "app_id": 5151}},   # a user account, not an app
    {"reviewer_status": {"context": "tim-review/head", "creator": "GitHub-Actions[bot]", "creator_id": 616, "app_id": 5151}},
    {"reviewer_status": {"context": "pr-gate/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 5151}},
    {"worker_logins": ["Tim-Reviewer[bot]"]},                                         # worker reviews itself
    {"max_merges_per_day": 0}, {"max_merges_per_day": 2}, {"max_merges_per_day": True},
    {"control_issue": None}, {"control_issue": {"number": 900}}, {"control_issue": {"number": 0, "owner_logins": ["o"]}},
    {"control_issue": {"number": 900, "owner_logins": []}}, {"control_issue": {"number": True, "owner_logins": ["o"]}},
    {"control_issue": {"number": 900, "owner_logins": ["TIM-worker"]}},
    {"control_issue": {"number": 900, "owner_logins": ["tim-reviewer[bot]"]}},
    {"merge_scope": None}, {"merge_scope": {**POLICY["merge_scope"], "modify_files": "src/a/b.py"}},
    {"reviewer_status": {"context": "tim-review/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 0}},
    {"reviewer_status": {"context": "tim-review/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 4242}},   # merger reviews
    {"reviewer_status": {"context": "tim-review/head", "creator": "tim-reviewer[bot]", "creator_id": 616, "app_id": 15368}},
    {"skippable_checks": None}, {"skippable_checks": [{"name": "codeql"}]},
    {"skippable_checks": [{"name": "test", "workflow_path": "w", "event": "e"}]},     # a required check may never be skipped
    {"required_rulesets": POLICY["required_rulesets"][:2]},                           # automatic merges not enforced
    {"required_rulesets": [*POLICY["required_rulesets"][:2], {**POLICY["required_rulesets"][2], "rules": ["update"]}]},
    {"required_rulesets": [*POLICY["required_rulesets"], {"name": "x", "rules": ["update"], "bypass": "merger_and_admins"}]},
    {"merge_scope": {**POLICY["merge_scope"], "modify_files": ["src/"]}},
    {"merge_scope": {**POLICY["merge_scope"], "modify_files": ["src/a/../b.py"]}},
    {"merge_scope": {**POLICY["merge_scope"], "modify_files": ["scripts/a.py"]}},
    {"merge_scope": {**POLICY["merge_scope"], "new_test_regex": ".*"}},
    {"merge_scope": {**POLICY["merge_scope"], "max_files": 40}},
    {"check_app_slugs": []}, {"allowed_conclusions": []}, {"max_merges_per_run": 0},
    {"max_merges_per_run": 99}, {"max_merges_per_run": True}, {"head_branch_regex": "("}, {"base_branch": ""},
])
def test_invalid_policy_fails_closed(tmp_path, change):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**POLICY, **change}))
    with pytest.raises(amc.ControllerError):
        amc.load_policy(path)


def test_missing_policy_key_or_file_fails_closed(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({k: v for k, v in POLICY.items() if k != "required_checks"}))
    with pytest.raises(amc.ControllerError):
        amc.load_policy(path)
    with pytest.raises(amc.ControllerError):
        amc.load_policy(tmp_path / "missing.json")


def test_main_with_disabled_policy_never_builds_an_api(tmp_path, capsys):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({**POLICY, "enabled": False}))
    assert amc.main(["--repo", "not a repo", "--policy", str(path), "--gate-policy", str(path)]) == 0
    assert "disabled" in capsys.readouterr().out
    path.write_text("{}")
    assert amc.main(["--repo", REPO, "--policy", str(path), "--gate-policy", str(path)]) == 1


# --- GhApi --------------------------------------------------------------------------------------------

class Gh:
    def __init__(self, replies):
        self.replies, self.argv = list(replies), []

    def __call__(self, argv, **kwargs):
        self.argv.append(argv)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return subprocess.CompletedProcess(argv, 0, stdout=reply, stderr="")


def test_merge_request_carries_the_sha_and_validates_inputs():
    gh = Gh(["{}"])
    amc.GhApi(REPO, gh).merge(7, SHA, "squash")
    assert gh.argv[0] == ["gh", "api", "-X", "PUT", "repos/owner/repo/pulls/7/merge", "-f", f"sha={SHA}",
                          "-f", "merge_method=squash"]
    api = amc.GhApi(REPO, Gh([]))
    for bad in (lambda: api.merge("7", SHA, "squash"), lambda: api.merge(7, "abc", "squash"),
                lambda: api.merge(7, SHA, "ff"), lambda: api.check_runs("../x"), lambda: api.pull(True),
                lambda: api.open_pulls("main; rm -rf /"), lambda: api.mark_ready("x y")):
        with pytest.raises(amc.ControllerError):
            bad()
    with pytest.raises(amc.ControllerError):
        amc.GhApi("not a repo")


def test_compare_request_uses_a_validated_range():
    gh = Gh([json.dumps({"behind_by": 0})])
    assert amc.GhApi(REPO, gh).compare("platform-main", SHA) == {"behind_by": 0}
    assert gh.argv[0] == ["gh", "api", f"repos/owner/repo/compare/platform-main...{SHA}"]
    with pytest.raises(amc.ControllerError):
        amc.GhApi(REPO, Gh([])).compare("a b", SHA)


def test_the_documented_rulesets_satisfy_the_controllers_verification():
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    docs = {}
    for name in ("merge-conditions", "restrict-updates"):
        ruleset = json.loads((ROOT / "docs" / "rulesets" / f"platform-main-{name}.json").read_text(encoding="utf-8"))
        for actor in ruleset["bypass_actors"][:1]:
            assert actor["actor_id"] == 0  # placeholder to be replaced by the merger app id on import
            actor["actor_id"] = 4242
        docs[name] = ruleset
    auto = json.loads((ROOT / "docs" / "rulesets" / "platform-main-automatic-merges.json").read_text(encoding="utf-8"))
    policy["reviewer_status"] = {**policy["reviewer_status"], "app_id": 5151}
    review = auto["rules"][0]["parameters"]["required_status_checks"][-1]
    assert review == {"context": "tim-review/head", "integration_id": 0}  # placeholder for the reviewer app id
    review["integration_id"] = 5151
    merge, update = docs["merge-conditions"], docs["restrict-updates"]
    assert merge["bypass_actors"] == [], "the ruleset that makes the checks mandatory must have no bypass actor"
    assert [(actor["actor_type"], actor["actor_id"]) for actor in update["bypass_actors"]] == [
        ("Integration", 4242), ("RepositoryRole", 5)]
    assert [rule["type"] for rule in update["rules"]] == ["update"]
    details, listing, effective = {}, [], []
    for number, ruleset in ((11, merge), (12, update), (14, auto)):
        details[number] = {**ruleset, "id": number, "source_type": "Repository"}
        listing.append({"id": number, "name": ruleset["name"]})
        effective += [{**rule, "ruleset_id": number} for rule in ruleset["rules"]]
    assert amc.rulesets_blockers(listing, details, effective, policy) == []
    checks = next(rule for rule in merge["rules"] if rule["type"] == "required_status_checks")["parameters"]
    assert {entry["context"] for entry in checks["required_status_checks"]} == \
        {spec["name"] for spec in policy["required_checks"]} | {spec["context"] for spec in policy["required_statuses"]}


def test_incomplete_pull_request_parameters_block():
    """Incomplete PR rulesets must be rejected; missing parameters block merges."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    ruleset = {
        "id": 11, "name": "platform-main merge conditionsgo", "target": "branch", "source_type": "Repository",
        "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},  # missing 8 parameters
            {"type": "required_status_checks", "parameters": {
                **policy["expected_status_checks_parameters"],
                "required_status_checks": [
                    {"context": "test", "integration_id": 15368},
                    {"context": "TIM full suite", "integration_id": 15368},
                    {"context": "pr-gate/head", "integration_id": 15368}
                ]
            }}
        ]
    }
    listing = [{"id": 11, "name": "platform-main merge conditionsgo"}, {"id": 12, "name": "platform-main restrict updates"}]
    details = {
        11: ruleset,
        12: {
            "id": 12, "name": "platform-main restrict updates", "target": "branch", "source_type": "Repository",
            "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
            "bypass_actors": [{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}],
            "rules": [{"type": "update"}]
        }
    }
    effective = [
        {"type": "deletion", "ruleset_id": 11}, {"type": "non_fast_forward", "ruleset_id": 11},
        {"type": "pull_request", "ruleset_id": 11}, {"type": "required_status_checks", "ruleset_id": 11},
        {"type": "update", "ruleset_id": 12}
    ]
    blockers = amc.rulesets_blockers(listing, details, effective, policy)
    assert any("is missing PR parameter" in blocker for blocker in blockers), f"Expected missing parameter error, got: {blockers}"


def test_incomplete_status_checks_parameters_block():
    """Incomplete status-checks parameters must be rejected."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    ruleset = {
        "id": 11, "name": "platform-main merge conditionsgo", "target": "branch", "source_type": "Repository",
        "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": copy.deepcopy(policy["expected_pull_request_parameters"])},
            {"type": "required_status_checks", "parameters": {
                "strict_required_status_checks_policy": True,  # missing do_not_enforce_on_create
                "required_status_checks": [
                    {"context": "test", "integration_id": 15368},
                    {"context": "TIM full suite", "integration_id": 15368},
                    {"context": "pr-gate/head", "integration_id": 15368}
                ]
            }}
        ]
    }
    listing = [{"id": 11, "name": "platform-main merge conditionsgo"}, {"id": 12, "name": "platform-main restrict updates"}]
    details = {
        11: ruleset,
        12: {
            "id": 12, "name": "platform-main restrict updates", "target": "branch", "source_type": "Repository",
            "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
            "bypass_actors": [{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}],
            "rules": [{"type": "update"}]
        }
    }
    effective = [
        {"type": "deletion", "ruleset_id": 11}, {"type": "non_fast_forward", "ruleset_id": 11},
        {"type": "pull_request", "ruleset_id": 11}, {"type": "required_status_checks", "ruleset_id": 11},
        {"type": "update", "ruleset_id": 12}
    ]
    blockers = amc.rulesets_blockers(listing, details, effective, policy)
    assert any("is missing do_not_enforce_on_create" in blocker for blocker in blockers), f"Expected missing parameter error, got: {blockers}"


def test_incorrect_explicit_template_values_block():
    """Explicit template values that don't match policy expectations must be rejected."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    ruleset = {
        "id": 11, "name": "platform-main merge conditionsgo", "target": "branch", "source_type": "Repository",
        "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"}, {"type": "non_fast_forward"},
            {"type": "pull_request", "parameters": {
                **copy.deepcopy(policy["expected_pull_request_parameters"]),
                "required_approving_review_count": 1  # Should be 0
            }},
            {"type": "required_status_checks", "parameters": {
                **copy.deepcopy(policy["expected_status_checks_parameters"]),
                "required_status_checks": [
                    {"context": "test", "integration_id": 15368},
                    {"context": "TIM full suite", "integration_id": 15368},
                    {"context": "pr-gate/head", "integration_id": 15368}
                ]
            }}
        ]
    }
    listing = [{"id": 11, "name": "platform-main merge conditionsgo"}, {"id": 12, "name": "platform-main restrict updates"}]
    details = {
        11: ruleset,
        12: {
            "id": 12, "name": "platform-main restrict updates", "target": "branch", "source_type": "Repository",
            "enforcement": "active", "conditions": {"ref_name": {"include": ["refs/heads/platform-main"], "exclude": []}},
            "bypass_actors": [{"actor_id": 4242, "actor_type": "Integration", "bypass_mode": "always"}],
            "rules": [{"type": "update"}]
        }
    }
    effective = [
        {"type": "deletion", "ruleset_id": 11}, {"type": "non_fast_forward", "ruleset_id": 11},
        {"type": "pull_request", "ruleset_id": 11}, {"type": "required_status_checks", "ruleset_id": 11},
        {"type": "update", "ruleset_id": 12}
    ]
    blockers = amc.rulesets_blockers(listing, details, effective, policy)
    assert any("required_approving_review_count" in blocker and "0" in blocker for blocker in blockers), f"Expected incorrect value error, got: {blockers}"


@pytest.mark.parametrize("bad_param_type", [
    [],      # list instead of dict
    "invalid",  # string instead of dict
    None,    # None instead of dict
    True,    # bool instead of dict
])
def test_non_dict_pull_request_parameters_block(bad_param_type):
    """Non-dict PR parameters must produce blockers, not AttributeError."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    blockers = amc._pull_request_rule_blockers("test-ruleset", bad_param_type, policy)
    assert len(blockers) > 0
    assert "expected dict" in blockers[0]
    assert type(bad_param_type).__name__ in blockers[0]


@pytest.mark.parametrize("bad_param_type", [
    [],      # list instead of dict
    "invalid",  # string instead of dict
    None,    # None instead of dict
    True,    # bool instead of dict
])
def test_non_dict_status_check_parameters_block(bad_param_type):
    """Non-dict status check parameters must produce blockers, not AttributeError."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    blockers = amc._status_check_rule_blockers("test-ruleset", bad_param_type, policy)
    assert len(blockers) > 0
    assert "expected dict" in blockers[0]
    assert type(bad_param_type).__name__ in blockers[0]


def test_heterogeneous_merge_methods_blocked():
    """Heterogeneous merge methods array must produce clear blocker."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    parameters = {
        **copy.deepcopy(policy["expected_pull_request_parameters"]),
        "allowed_merge_methods": ["merge", 1, "rebase"]  # Mixed types
    }
    blockers = amc._pull_request_rule_blockers("test-ruleset", parameters, policy)
    assert any("allowed_merge_methods" in b and "type" in b for b in blockers), f"Expected type error for heterogeneous array, got: {blockers}"


@pytest.mark.parametrize("bad_integration_id", [
    False,   # bool instead of int
    3.14,    # float instead of int
])
def test_status_check_integration_id_type_blocked(bad_integration_id):
    """Status check integration_id with wrong type must be rejected."""
    policy = {**amc.load_policy(ROOT / ".github" / "auto-merge-policy.json"), "merger_app_id": 4242}
    required_status_checks = [
        {"context": "test", "integration_id": bad_integration_id}
    ]
    parameters = {
        **copy.deepcopy(policy["expected_status_checks_parameters"]),
        "required_status_checks": required_status_checks
    }
    blockers = amc._status_check_rule_blockers("test-ruleset", parameters, policy)
    assert len(blockers) > 0, f"Expected blocker for bad integration_id type {type(bad_integration_id).__name__}, got: {blockers}"


def test_commit_status_request_asks_for_a_full_page():
    gh = Gh([json.dumps(status_of())])
    amc.GhApi(REPO, gh).commit_status(SHA)
    assert gh.argv[0] == ["gh", "api", f"repos/owner/repo/commits/{SHA}/status?per_page=100"]


def test_commit_status_recovers_creator_from_detailed_api_and_ignores_old_history():
    detailed = {"id": 42, **status_entry()}
    summary = {key: value for key, value in detailed.items() if key != "creator"}
    old = {**detailed, "id": 41, "state": "pending", "creator": {"login": "foreign"}}
    gh = Gh([json.dumps(status_of(summary)), json.dumps([detailed, old])])
    result = amc.GhApi(REPO, gh).commit_status(SHA)
    assert result["statuses"] == [detailed]
    result["statuses"].append(review_entry())
    result["total_count"] += 1
    assert amc.status_blockers(result, GOOD_RUNS, POLICY, REPO) == []
    assert gh.argv[1][2].endswith("/statuses?per_page=100&page=1")


@pytest.mark.parametrize("change", [
    {"id": 43}, {"state": "failure"}, {"context": "different"}, {"target_url": "foreign"},
    {"creator": None}, {"creator": {}},
])
def test_commit_status_blocks_changed_or_unattributable_details(change):
    detailed = {"id": 42, **status_entry()}
    summary = {key: value for key, value in detailed.items() if key != "creator"}
    gh = Gh([json.dumps(status_of(summary)), json.dumps([{**detailed, **change}])])
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, gh).commit_status(SHA)


def test_commit_status_does_not_trust_combined_creator_or_suppress_api_errors():
    detailed = {"id": 42, **status_entry(creator="foreign")}
    combined = {**detailed, "creator": {"login": "github-actions[bot]"}}
    gh = Gh([json.dumps(status_of(combined)), json.dumps([detailed])])
    result = amc.GhApi(REPO, gh).commit_status(SHA)
    assert any("was not created by" in reason for reason in amc.status_blockers(result, GOOD_RUNS, POLICY, REPO))
    gh = Gh([json.dumps(status_of(combined)), subprocess.CalledProcessError(1, "gh", stderr="HTTP 403")])
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, gh).commit_status(SHA)


def test_the_shipped_policy_merges_with_nothing_but_activation_values(tmp_path):
    shipped = json.loads((ROOT / ".github" / "auto-merge-policy.json").read_text(encoding="utf-8"))
    policy = {**shipped, "enabled": True, "dry_run": False, "worker_logins": ["tim-worker"], "merger_app_id": 4242,
              "reviewer_status": POLICY["reviewer_status"], "control_issue": POLICY["control_issue"],
              "merge_ledger": {**shipped["merge_ledger"], "creator_id": 424, "commit": "f" * 40}}
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(policy))
    policy = amc.load_policy(path)
    api = FakeApi()
    for index, (number, file) in enumerate(((11, "merge-conditions"), (12, "restrict-updates"), (14, "automatic-merges"))):
        text = (ROOT / "docs" / "rulesets" / f"platform-main-{file}.json").read_text(encoding="utf-8")
        text = text.replace('"actor_id": 0', '"actor_id": 4242').replace('"integration_id": 0', '"integration_id": 5151')
        api.details[number] = {**json.loads(text), "id": number, "source_type": "Repository"}
        api.listing[index]["name"] = api.details[number]["name"]
    api.effective = [{**rule, "ruleset_id": number} for number, item in api.details.items() for rule in item["rules"]]
    assert outcome(api, policy=policy)[2] == [("merge", 7, SHA, "squash")]
    for change in ({"worker_logins": []}, {"enabled": False}, {"dry_run": True}):
        api.calls.clear()
        api.notes.clear()
        assert outcome(api, policy={**policy, **change})[2] == []


def test_the_gate_workflow_reports_exactly_the_status_the_policy_requires():
    policy = amc.load_policy(ROOT / ".github" / "auto-merge-policy.json")
    text = (ROOT / ".github" / "workflows" / "pr-gate.yml").read_text(encoding="utf-8")
    spec = policy["required_statuses"][0]
    assert f"context={spec['context']}" in text and spec["workflow_path"] == ".github/workflows/pr-gate.yml"
    assert "pull_request_target:" in text and spec["event"] == "pull_request_target"
    assert "statuses: write" in text and "state=pending" in text
    assert "if: always()" in text and "continue-on-error: true" in text and "if: steps.gate.outcome != 'success'" in text
    for forbidden in ("github.event.pull_request.title", "github.event.pull_request.body", "head_commit.message"):
        assert forbidden not in text  # no PR-controlled text in status descriptions or commands


def test_workflow_run_lookup_is_validated_and_check_runs_ask_for_the_latest():
    gh = Gh([json.dumps({"path": "p"}), json.dumps({"total_count": 0, "check_runs": []})])
    api = amc.GhApi(REPO, gh)
    assert api.workflow_run(101) == {"path": "p"}
    assert gh.argv[0] == ["gh", "api", "repos/owner/repo/actions/runs/101"]
    api.check_runs(SHA)
    assert "filter=latest" in gh.argv[1][2]
    for bad in ("101", 0, -1, True, "../x"):
        with pytest.raises(amc.ControllerError):
            amc.GhApi(REPO, Gh([])).workflow_run(bad)


def test_check_runs_are_paginated_and_incomplete_lists_are_refused():
    page1 = json.dumps({"total_count": 150, "check_runs": [run_ok(f"c{i}") for i in range(100)]})
    page2 = json.dumps({"total_count": 150, "check_runs": [run_ok(f"d{i}") for i in range(50)]})
    for broken in ({"check_runs": [run_ok("d")]}, {"total_count": 101, "check_runs": [run_ok("d")]},
                   {"total_count": "150", "check_runs": [run_ok("d")]}, {"total_count": 150, "check_runs": [run_ok("d")] * 51}):
        with pytest.raises(amc.ApiError):  # a shortened answer must never look complete
            amc.GhApi(REPO, Gh([page1, json.dumps(broken), page1])).check_runs(SHA)
    assert len(amc.GhApi(REPO, Gh([page1, page2])).check_runs(SHA)) == 150
    short = json.dumps({"total_count": 150, "check_runs": [run_ok("c")]})
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([short])).check_runs(SHA)


def test_gh_failures_and_garbage_become_api_errors():
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([subprocess.CalledProcessError(1, "gh", stderr="HTTP 403")])).pull(7)
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh(["not json"])).pull(7)
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([OSError("gh missing")])).pull(7)
    with pytest.raises(amc.ApiError):
        amc.GhApi(REPO, Gh([json.dumps({"check_runs": "nope"})])).check_runs(SHA)


# --- automatic scope ----------------------------------------------------------------------------------

def entry(status, path):
    return pr_gate.Entry("000000" if status == "A" else "100644", "000000" if status == "D" else "100644", status, path)


FIX, NEW_TEST = entry("M", "src/ops/a.py"), entry("A", "tests/test_fix_a.py")


@pytest.mark.parametrize("entries, allowed", [
    ([FIX, NEW_TEST], True),
    ([FIX, NEW_TEST, entry("A", "tests/test_fix_b.py")], True),
    ([FIX], False), ([NEW_TEST], False), ([], False),
    ([pr_gate.Entry("100755", "100755", "M", "src/ops/a.py"), NEW_TEST], False),
    ([FIX, entry("M", "tests/test_fix_a.py")], False),                         # an existing test is changed
    ([FIX, NEW_TEST, entry("M", "tests/test_old.py")], False),
    ([FIX, NEW_TEST, entry("D", "src/ops/a.py")], False),
    ([entry("D", "src/ops/a.py"), NEW_TEST], False), ([entry("A", "src/ops/a.py"), NEW_TEST], False),
    ([FIX, NEW_TEST, entry("A", "src/ops/b.py")], False), ([FIX, NEW_TEST, entry("M", "src/paper/a.py")], False),
    ([FIX, entry("A", "tests/conftest.py")], False), ([FIX, entry("A", "tests/sub/test_x.py")], False),
    ([FIX, NEW_TEST, entry("M", "docs/x.md")], False),
    ([FIX, NEW_TEST, entry("A", "tests/test_b.py"), entry("A", "tests/test_c.py")], False),
])
def test_only_a_listed_fix_with_a_new_test_is_in_scope(entries, allowed):
    assert (amc.scope_blockers(entries, POLICY) == []) is allowed


def test_nothing_outside_the_list_depends_on_a_listed_file():
    """Proof behind the list: no study, signal, recording, page or trading module imports a listed file."""
    listed = amc.load_policy(ROOT / ".github" / "auto-merge-policy.json")["merge_scope"]["modify_files"]
    names = {path: Path(path).stem for path in listed}
    package = {str(Path(path).parent) for path in listed}
    sources = [ROOT / "main.py", *(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").rglob("*.py")]
    for path, stem in names.items():
        assert (ROOT / path).is_file()
        folder = str(Path(path).parent).replace("/", ".")
        pattern = re.compile(rf"{re.escape(folder)}\.{stem}\b|from\s+(?:{re.escape(folder)}|\.)\s+import\b[^\n]*\b{stem}\b"
                             rf"|from\s+\.{stem}\b")
        users = {str(source.relative_to(ROOT)) for source in sources if pattern.search(source.read_text(encoding="utf-8"))}
        assert all(str(Path(user).parent) in package for user in users), (path, sorted(users))


# --- gate integration with real git -------------------------------------------------------------------

def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_make_gate_runs_the_real_path_gate_on_the_fetched_head(tmp_path):
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "platform-main")
    (origin / "src").mkdir()
    (origin / "src" / "a.py").write_text("x = 1\n")
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", "base")
    base = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-qb", "work")
    (origin / "src" / "a.py").write_text("x = 2\n")
    (origin / ".github").mkdir()
    (origin / ".github" / "evil.yml").write_text("a: b\n")
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", "work")
    head = git(origin, "rev-parse", "HEAD")
    git(origin, "update-ref", "refs/pull/7/head", head)
    git(origin, "checkout", "-q", "platform-main")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    gate = amc.make_gate(clone, ROOT / ".github" / "pr-gate-policy.json", POLICY)
    pr = make_pr(head={"ref": "claude/issue-7-fix", "sha": head, "repo": {"full_name": REPO}}, base={"ref": "platform-main", "sha": base})
    violations = gate(pr)
    assert any("protected path" in item for item in violations)
    assert any("outside the automatic scope" in item for item in violations)
    wrong = {**pr, "head": {**pr["head"], "sha": "d" * 40}}
    assert gate(wrong) == ["fetched head differs from the evaluated head SHA"]
    assert gate({**pr, "head": {**pr["head"], "sha": "zz"}}) == ["malformed SHA"]


@pytest.mark.parametrize("sha", ["c" * 40, None])
def test_commit_status_of_another_commit_is_an_error(sha):
    with pytest.raises(amc.ApiError, match="another commit"):
        amc.GhApi(REPO, Gh([json.dumps({**status_of(), "sha": sha})])).commit_status(SHA)


def test_a_required_check_must_succeed_even_if_the_policy_tolerates_other_conclusions():
    checks = [{**run_ok("test"), "conclusion": "neutral"}, run_ok("TIM full suite")]
    policy = {**POLICY, "allowed_conclusions": ["success", "neutral"]}
    assert outcome(FakeApi(checks=checks), policy=policy)[2] == []
