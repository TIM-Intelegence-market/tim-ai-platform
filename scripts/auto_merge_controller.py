#!/usr/bin/env python3
"""Fail-closed merge controller for pull requests opened by the worker identity.

Runs from the base branch (see .github/workflows/auto-merge-controller.yml), so a pull request cannot change
the rules it is judged by. It never reads PR text, labels or comments: eligibility comes from the PR author
login, the head branch and repository, the exact head SHA, the checks reported for that SHA and a fresh run
of the path gate on the PR's diff. Any unknown state, missing check, moved SHA or API error blocks the merge.

Inactive by default: the shipped policy has `enabled: false`, `dry_run: true` and no worker login.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

try:
    from scripts import pr_gate
except ImportError:  # executed as a plain script
    import pr_gate  # type: ignore[no-redef]

SHA = re.compile(r"[0-9a-f]{40}")
DRAFT_OK_STATES = {"draft", "clean"}
MERGE_METHODS = {"squash", "merge", "rebase"}
PAGE = 100
MAX_PAGES = 10


class ControllerError(RuntimeError):
    """The controller cannot reach a safe verdict; the run fails and nothing is merged."""


class ApiError(ControllerError):
    """A GitHub API call failed."""


UNBYPASSABLE_RULES = {"pull_request", "required_status_checks", "non_fast_forward", "deletion"}
# none: binds everyone. merger_and_admins: who may update the base branch at all. admins_only: the stricter
# conditions GitHub itself enforces on the merger app (current base, independent review), not on owners' merges.
BYPASS_KINDS = ("none", "merger_and_admins", "admins_only")
ADMIN_ROLE_ID = 5  # GitHub's fixed id of the repository role "admin" in ruleset bypass lists
MERGE_WINDOW = timedelta(hours=24)
LEDGER_NOTE = re.compile(r"(?:issue|event)-[0-9]+ pr=[0-9]+ sha=[0-9a-f]{40} run=[0-9a-z]+-[0-9a-f]{16}")


def _validate_loop_limits(policy: dict[str, Any]) -> None:
    """Independent review, daily limit and off switch. An enabled policy must have all three configured."""
    review = policy["reviewer_status"]
    if (not isinstance(review, dict) or set(review) != {"context", "creator", "creator_id", "app_id"}
            or not isinstance(review["context"], str) or not review["context"] or not isinstance(review["creator"], str)
            or any(type(review[key]) is not int or review[key] < 0 for key in ("creator_id", "app_id"))):
        raise ValueError("reviewer_status needs exactly context, creator, creator_id and app_id")
    if review["app_id"] and review["app_id"] in {policy["merger_app_id"], policy["check_integration_id"]}:
        raise ValueError("the reviewer app must be neither the merger app nor GitHub Actions")
    if review["context"] in {spec["context"] for spec in policy["required_statuses"]}:
        raise ValueError("reviewer_status must not reuse the context of a required status")
    others = {login.casefold() for login in policy["worker_logins"]}
    others |= {spec["creator"].casefold() for spec in policy["required_statuses"]}
    if review["creator"] and (review["creator"].casefold() in others or not review["creator"].endswith("[bot]")):
        raise ValueError("the reviewer must be its own GitHub App, neither a worker nor GitHub Actions")
    if type(policy["max_merges_per_day"]) is not int or policy["max_merges_per_day"] != 1:
        raise ValueError("max_merges_per_day must be 1")
    control = policy["control_issue"]
    if (not isinstance(control, dict) or set(control) != {"number", "owner_logins"}
            or type(control["number"]) is not int or control["number"] < 0
            or not isinstance(control["owner_logins"], list)
            or not all(isinstance(login, str) and login for login in control["owner_logins"])):
        raise ValueError("control_issue needs exactly number and owner_logins")
    if {login.casefold() for login in control["owner_logins"]} & (others | {review["creator"].casefold()}):
        raise ValueError("neither the worker nor the reviewer may own the control issue")
    ledger = policy["merge_ledger"]
    if (not isinstance(ledger, dict) or set(ledger) != {"context", "creator_id", "commit"}
            or not isinstance(ledger["context"], str) or not ledger["context"]
            or ledger["context"] in {review["context"], *(spec["context"] for spec in policy["required_statuses"])}
            or type(ledger["creator_id"]) is not int or ledger["creator_id"] < 0
            or not isinstance(ledger["commit"], str) or not re.fullmatch(r"(?:[0-9a-f]{40})?", ledger["commit"])):
        raise ValueError("merge_ledger needs exactly its own context, creator_id and commit")
    if ledger["creator_id"] and ledger["creator_id"] == review["creator_id"]:
        raise ValueError("reviewer and merger must be different identities")
    skippable = policy["skippable_checks"]
    if (not isinstance(skippable, list)
            or not all(isinstance(spec, dict) and set(spec) == {"name", "workflow_path", "event"}
                       and all(isinstance(value, str) and value for value in spec.values()) for spec in skippable)
            or {spec["name"] for spec in skippable} & {spec["name"] for spec in policy["required_checks"]}):
        raise ValueError("skippable_checks need name, workflow_path and event and must not name a required check")
    if policy["enabled"] and not (review["creator"] and review["creator_id"] and review["app_id"] and control["number"]
                                  and control["owner_logins"] and ledger["creator_id"] and ledger["commit"]):
        raise ValueError("an enabled policy needs a reviewer, a merge ledger and a control issue with an owner")


def _validate_required_rulesets(specs: Any) -> None:
    """The rulesets the base branch must be protected by. A bypass applies to every rule of its ruleset, so the
    rules that make checks mandatory may only live in rulesets without any bypass actor."""
    if not isinstance(specs, list) or not specs:
        raise ValueError("required_rulesets must be a non-empty list")
    names: set[str] = set()
    for spec in specs:
        if (not isinstance(spec, dict) or set(spec) != {"name", "rules", "bypass"} or not isinstance(spec["name"], str)
                or not spec["name"] or not isinstance(spec["rules"], list) or not spec["rules"]
                or not all(isinstance(rule, str) and rule for rule in spec["rules"])
                or len(set(spec["rules"])) != len(spec["rules"]) or spec["bypass"] not in BYPASS_KINDS):
            raise ValueError(f"every required ruleset needs exactly name, rules and bypass (one of {BYPASS_KINDS})")
        if spec["name"] in names:
            raise ValueError("required ruleset names must be unique")
        names.add(spec["name"])
        if spec["bypass"] == "merger_and_admins" and spec["rules"] != ["update"]:
            raise ValueError("the ruleset the merger app may bypass must carry the update rule and nothing else")
        if spec["bypass"] == "admins_only" and spec["rules"] != ["required_status_checks"]:
            raise ValueError("the ruleset for automatic merges must carry required_status_checks and nothing else")
    if any([spec["bypass"] for spec in specs].count(kind) != 1 for kind in BYPASS_KINDS[1:]):
        raise ValueError("exactly one ruleset each for restricted updates and for automatic merges is required")
    protected = {rule for spec in specs if spec["bypass"] == "none" for rule in spec["rules"]}
    if not UNBYPASSABLE_RULES <= protected:
        raise ValueError("pull_request, required_status_checks, non_fast_forward and deletion must all sit in "
                         "rulesets without a bypass actor")


def load_policy(path: Path) -> dict[str, Any]:
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(policy["enabled"], bool) or not isinstance(policy["dry_run"], bool):
            raise ValueError("enabled and dry_run must be booleans")
        for key in ("base_branch", "head_branch_regex", "merge_method"):
            if not isinstance(policy[key], str) or not policy[key]:
                raise ValueError(f"{key} must be a non-empty string")
        for key in ("worker_logins", "check_app_slugs", "allowed_conclusions"):
            if not isinstance(policy[key], list) or not all(isinstance(item, str) and item for item in policy[key]):
                raise ValueError(f"{key} must be a list of non-empty strings")
        for key in ("check_app_slugs", "allowed_conclusions", "required_checks"):
            if not policy[key]:
                raise ValueError(f"{key} must not be empty")
        for spec in policy["required_checks"]:
            if (not isinstance(spec, dict) or set(spec) != {"name", "workflow_path", "event"}
                    or not all(isinstance(value, str) and value for value in spec.values())):
                raise ValueError("every required check needs exactly name, workflow_path and event")
        if not policy["required_statuses"]:
            raise ValueError("required_statuses must not be empty")
        for spec in policy["required_statuses"]:
            if (not isinstance(spec, dict) or set(spec) != {"context", "creator", "workflow_path", "event"}
                    or not all(isinstance(value, str) and value for value in spec.values())):
                raise ValueError("every required status needs exactly context, creator, workflow_path and event")
        if len({spec["context"] for spec in policy["required_statuses"]}) != len(policy["required_statuses"]):
            raise ValueError("required status contexts must be unique")
        names = [spec["name"] for spec in policy["required_checks"]]
        if len(set(names)) != len(names):
            raise ValueError("required check names must be unique")
        for key in ("require_rulesets", "require_app_token"):
            if not isinstance(policy[key], bool):
                raise ValueError(f"{key} must be a boolean")
        for key in ("merger_app_id", "check_integration_id"):
            if type(policy[key]) is not int or policy[key] < 0:
                raise ValueError(f"{key} must be a non-negative integer")
        if policy["check_integration_id"] == 0:
            raise ValueError("check_integration_id must be the GitHub Actions app id")
        pr_params = policy.get("expected_pull_request_parameters")
        if not isinstance(pr_params, dict):
            raise ValueError("expected_pull_request_parameters must be a dict")
        expected_pr_keys = {"required_approving_review_count", "dismiss_stale_reviews_on_push", "required_reviewers",
                            "require_code_owner_review", "dismissal_restriction", "require_last_push_approval",
                            "required_review_thread_resolution", "require_extra_approval_for_unattributed_changes",
                            "allowed_merge_methods"}
        if set(pr_params.keys()) != expected_pr_keys:
            raise ValueError(f"expected_pull_request_parameters must have exactly {expected_pr_keys}, found {set(pr_params.keys())}")
        if type(pr_params.get("required_approving_review_count")) is not int or pr_params.get("required_approving_review_count") != 0:
            raise ValueError("expected_pull_request_parameters.required_approving_review_count must be 0 (int)")
        if type(pr_params.get("dismiss_stale_reviews_on_push")) is not bool or pr_params.get("dismiss_stale_reviews_on_push") is not False:
            raise ValueError("expected_pull_request_parameters.dismiss_stale_reviews_on_push must be False (bool)")
        if not isinstance(pr_params.get("required_reviewers"), list):
            raise ValueError("expected_pull_request_parameters.required_reviewers must be a list")
        if pr_params.get("required_reviewers") != []:
            raise ValueError("expected_pull_request_parameters.required_reviewers must be empty")
        if type(pr_params.get("require_code_owner_review")) is not bool or pr_params.get("require_code_owner_review") is not False:
            raise ValueError("expected_pull_request_parameters.require_code_owner_review must be False (bool)")
        dismissal = pr_params.get("dismissal_restriction")
        if not isinstance(dismissal, dict) or set(dismissal.keys()) != {"enabled", "allowed_actors"}:
            raise ValueError("expected_pull_request_parameters.dismissal_restriction must have exactly {enabled, allowed_actors}")
        if type(dismissal.get("enabled")) is not bool or dismissal.get("enabled") is not False:
            raise ValueError("expected_pull_request_parameters.dismissal_restriction.enabled must be False (bool)")
        if not isinstance(dismissal.get("allowed_actors"), list) or dismissal.get("allowed_actors") != []:
            raise ValueError("expected_pull_request_parameters.dismissal_restriction.allowed_actors must be []")
        if type(pr_params.get("require_last_push_approval")) is not bool or pr_params.get("require_last_push_approval") is not False:
            raise ValueError("expected_pull_request_parameters.require_last_push_approval must be False (bool)")
        if type(pr_params.get("required_review_thread_resolution")) is not bool or pr_params.get("required_review_thread_resolution") is not False:
            raise ValueError("expected_pull_request_parameters.required_review_thread_resolution must be False (bool)")
        if type(pr_params.get("require_extra_approval_for_unattributed_changes")) is not bool:
            raise ValueError("expected_pull_request_parameters.require_extra_approval_for_unattributed_changes must be a bool")
        allowed_methods = pr_params.get("allowed_merge_methods")
        if not isinstance(allowed_methods, list):
            raise ValueError("expected_pull_request_parameters.allowed_merge_methods must be a list")
        if not all(isinstance(m, str) for m in allowed_methods):
            raise ValueError("expected_pull_request_parameters.allowed_merge_methods must contain only strings")
        if sorted(allowed_methods) != ["merge", "rebase", "squash"]:
            raise ValueError("expected_pull_request_parameters.allowed_merge_methods must be ['merge', 'squash', 'rebase'] (unordered)")
        status_params = policy.get("expected_status_checks_parameters")
        if not isinstance(status_params, dict):
            raise ValueError("expected_status_checks_parameters must be a dict")
        expected_status_keys = {"strict_required_status_checks_policy", "do_not_enforce_on_create"}
        if set(status_params.keys()) != expected_status_keys:
            raise ValueError(f"expected_status_checks_parameters must have exactly {expected_status_keys}, found {set(status_params.keys())}")
        if type(status_params.get("strict_required_status_checks_policy")) is not bool:
            raise ValueError("expected_status_checks_parameters.strict_required_status_checks_policy must be a bool")
        if type(status_params.get("do_not_enforce_on_create")) is not bool or status_params.get("do_not_enforce_on_create") is not False:
            raise ValueError("expected_status_checks_parameters.do_not_enforce_on_create must be False (bool)")
        _validate_required_rulesets(policy["required_rulesets"])
        _validate_loop_limits(policy)
        _validate_scope(policy)
        if not policy["dry_run"] and not (policy["require_rulesets"] and policy["require_app_token"]
                                          and policy["merger_app_id"] > 0):
            raise ValueError("real merges require require_rulesets, require_app_token and a merger_app_id")
        if not policy["dry_run"] and policy["max_merges_per_run"] != 1:
            raise ValueError("real runs merge exactly one pull request per run (max_merges_per_run must be 1)")
        if policy["merge_method"] not in MERGE_METHODS:
            raise ValueError("merge_method must be squash, merge or rebase")
        if type(policy["max_merges_per_run"]) is not int or not 1 <= policy["max_merges_per_run"] <= 5:
            raise ValueError("max_merges_per_run must be an integer from 1 to 5")
        re.compile(policy["head_branch_regex"])
    except (OSError, ValueError, KeyError, TypeError, re.error) as error:
        raise ControllerError(f"policy unreadable or invalid: {error!r}") from error
    return policy


def _login(pr: dict[str, Any]) -> str:
    return str((pr.get("user") or {}).get("login") or "").casefold()


def is_worker_pr(pr: dict[str, Any], policy: dict[str, Any]) -> bool:
    """Cheap pre-filter. Identity and base only: never text, labels or comments."""
    workers = {login.casefold() for login in policy["worker_logins"]}
    return bool(workers) and _login(pr) in workers and (pr.get("base") or {}).get("ref") == policy["base_branch"]


def run_id_of(check: dict[str, Any], repo: str) -> int | None:
    """Workflow run id from a check's details URL; None when the check cannot be attributed to a run of this repo."""
    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/(\d+)/job/\d+",
                         str(check.get("details_url") or ""))
    return int(match.group(1)) if match else None


def status_run_id(url: Any, repo: str) -> int | None:
    match = re.fullmatch(rf"https://github\.com/{re.escape(repo)}/actions/runs/(\d+)", str(url or ""))
    return int(match.group(1)) if match else None


def required_run_ids(checks: Sequence[dict[str, Any]] | None, status: dict[str, Any] | None,
                     policy: dict[str, Any], repo: str) -> list[int]:
    names = {spec["name"] for spec in policy["required_checks"]}
    skippable = {spec["name"] for spec in policy["skippable_checks"]}
    ids = {run_id_of(check, repo) for check in (checks or []) if check.get("name") in names
           or (check.get("name") in skippable and check.get("conclusion") == "skipped")}
    contexts = {spec["context"] for spec in policy["required_statuses"]}
    ids |= {status_run_id(entry.get("target_url"), repo) for entry in ((status or {}).get("statuses") or [])
            if isinstance(entry, dict) and entry.get("context") in contexts}
    return sorted(run_id for run_id in ids if run_id is not None)


def status_blockers(status: dict[str, Any], runs: dict[int, dict[str, Any]], policy: dict[str, Any],
                    repo: str, key: str | None = None) -> list[str]:
    """Required commit statuses must be exactly one per context, successful, from the expected creator and workflow."""
    entries = status.get("statuses")
    if not isinstance(entries, list) or type(status.get("total_count")) is not int \
            or status["total_count"] != len(entries):
        return ["commit statuses are incomplete"]
    blockers: list[str] = []
    if entries and status.get("state") != "success":
        blockers.append(f"commit status is {status.get('state')!r}")
    for spec in policy["required_statuses"]:
        matching = [entry for entry in entries if isinstance(entry, dict) and entry.get("context") == spec["context"]]
        if len(matching) != 1:
            blockers.append(f"required status {spec['context']!r} is missing or ambiguous ({len(matching)} entries)")
            continue
        entry = matching[0]
        if entry.get("state") != "success":
            blockers.append(f"required status {spec['context']!r} is {entry.get('state')!r}")
        if (entry.get("creator") or {}).get("login") != spec["creator"]:
            blockers.append(f"required status {spec['context']!r} was not created by {spec['creator']!r}")
        run_id = status_run_id(entry.get("target_url"), repo)
        run = runs.get(run_id) if run_id is not None else None
        if run is None:
            blockers.append(f"required status {spec['context']!r} cannot be attributed to a workflow run of this repository")
        elif run.get("path") != spec["workflow_path"] or run.get("event") != spec["event"]:
            blockers.append(f"required status {spec['context']!r} comes from {run.get('path')!r} on {run.get('event')!r}")
    return blockers + reviewer_blockers(entries, policy, key)


def reviewer_blockers(entries: Sequence[Any], policy: dict[str, Any], key: str | None = None) -> list[str]:
    """The independent review is a commit status on this exact SHA, set by the reviewer app and by nobody else."""
    spec = policy["reviewer_status"]
    matching = [entry for entry in entries if isinstance(entry, dict) and entry.get("context") == spec["context"]]
    if len(matching) != 1:
        return [f"independent review {spec['context']!r} is missing or ambiguous ({len(matching)} entries)"]
    blockers: list[str] = []
    creator = matching[0].get("creator") or {}
    if matching[0].get("state") != "success":
        blockers.append(f"independent review {spec['context']!r} is {matching[0].get('state')!r}")
    if not spec["creator"] or creator.get("login") != spec["creator"] or creator.get("type") != "Bot" \
            or type(creator.get("id")) is not int or creator["id"] != spec["creator_id"]:
        blockers.append(f"independent review {spec['context']!r} was not created by the reviewer app")
    if key is not None and matching[0].get("description") != review_description(key):
        blockers.append(f"independent review {spec['context']!r} does not belong to the current switch-on")
    return blockers


def control_blockers(issue: Any, events: Any, policy: dict[str, Any]) -> list[str]:
    """Off switch: the loop runs only while the control issue is open by the word of an owner.

    Everyone with write access can reopen an issue, the worker included, so an open issue alone proves nothing:
    its author and, after any close, whoever reopened it last must be a listed owner."""
    spec = policy["control_issue"]
    owners = {login.casefold() for login in spec["owner_logins"]}
    if not isinstance(issue, dict) or not isinstance(events, list) or not all(isinstance(item, dict) for item in events):
        return ["control issue unavailable"]
    if issue.get("number") != spec["number"] or issue.get("pull_request") is not None:
        return ["control issue is not the configured issue"]
    if issue.get("state") != "open":
        return ["switched off: the control issue is not open"]
    if _login(issue) not in owners:
        return ["control issue was not opened by an owner"]
    if (not all(isinstance(item.get("event"), str) and item["event"] and type(item.get("id")) is int for item in events)
            or len({item["id"] for item in events}) != len(events)):
        return ["control issue history is unreadable"]
    switches = sorted((item for item in events if item["event"] in {"closed", "reopened"}), key=lambda item: item["id"])
    times = [_time(item.get("created_at")) for item in switches]
    if times != sorted(times):
        return ["control issue history contradicts itself"]
    if switches:
        last = switches[-1]
        actor = str((last.get("actor") or {}).get("login") or "").casefold()
        if last["event"] != "reopened" or actor not in owners:
            return ["switched off: the control issue was not reopened by an owner"]
    return []


@dataclass(frozen=True)
class SwitchOn:
    """The owner's last switch-on. `key` is GitHub's own id for it; builds, reviews and merges are bound to it."""
    key: str
    at: datetime


def switch_on(issue: dict[str, Any], events: Sequence[dict[str, Any]]) -> SwitchOn:
    reopened = [item for item in events if item.get("event") == "reopened"]
    if reopened:
        last = max(reopened, key=lambda item: item["id"])
        return SwitchOn(f"event-{last['id']}", _time(last.get("created_at")))
    if type(issue.get("id")) is not int:
        raise ControllerError("control issue without an id")
    return SwitchOn(f"issue-{issue['id']}", _time(issue.get("created_at")))


def review_description(key: str) -> str:
    """Exact text of a passing review status. It names the switch-on, so a review from before a stop is void."""
    return f"PASS {key}"


def _time(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", value):
        raise ControllerError("unreadable timestamp")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def daily_limit_blockers(closed: Sequence[dict[str, Any]], policy: dict[str, Any], now: datetime) -> list[str]:
    """Count worker pull requests merged in the last 24 hours, whoever merged them and whatever their branch is called."""
    workers = {login.casefold() for login in policy["worker_logins"]}
    recent = 0
    for pr in closed:
        if "merged_at" not in pr:
            raise ControllerError("closed pull request without merged_at")
        if pr["merged_at"] is None or _time(pr["merged_at"]) <= now - MERGE_WINDOW:
            continue
        if not _login(pr):
            raise ControllerError("recently merged pull request without an author")
        recent += _login(pr) in workers
    if recent >= policy["max_merges_per_day"]:
        return [f"daily limit reached: {recent} worker pull request(s) merged in the last 24 hours"]
    return []


def open_reservations(entries: Sequence[dict[str, Any]], key: str) -> list[str]:
    """Merges announced under this switch-on without a recorded end (success: merged, failure: never sent)."""
    notes: dict[str, set[str]] = {"pending": set(), "success": set(), "failure": set()}
    for entry in entries:
        if entry.get("state") not in notes or not LEDGER_NOTE.fullmatch(str(entry.get("description"))):
            raise ControllerError("merge ledger has an unreadable entry")
        notes[entry["state"]].add(entry["description"])
    return sorted(note for note in notes["pending"] - notes["success"] - notes["failure"] if note.split(" ")[0] == key)


def loop_state(api: Any, policy: dict[str, Any], now: datetime, own: str | None = None) -> tuple[list[str], SwitchOn | None]:
    """Blockers from off switch, earlier runs and daily limit, and the switch-on everything must be bound to."""
    number = policy["control_issue"]["number"]
    issue, events = api.issue(number), api.issue_events(number)
    problems = control_blockers(issue, events, policy)
    if problems:
        return problems, None
    current = switch_on(issue, events)
    entries = api.ledger(policy["merge_ledger"])
    unclear = open_reservations(entries, current.key)
    if own is not None and own not in unclear:
        return ["own merge reservation is not recorded or belongs to another switch-on"], current
    unclear = [note for note in unclear if note != own]
    if unclear:  # a merge may have happened without an answer; only an owner's new switch-on clears this
        return [f"unfinished merge: {note}" for note in unclear], current
    # The ledger knows a merge before GitHub's pull request list may show it.
    if sum(entry["state"] == "success" and _time(entry.get("created_at")) > now - MERGE_WINDOW
           for entry in entries) >= policy["max_merges_per_day"]:
        return ["daily limit reached: the merge ledger records a merge in the last 24 hours"], current
    closed = api.closed_pulls_since(policy["base_branch"], now - MERGE_WINDOW)
    return daily_limit_blockers(closed, policy, now), current


def check_blockers(checks: Sequence[dict[str, Any]] | None, runs: dict[int, dict[str, Any]] | None,
                   status: dict[str, Any] | None, policy: dict[str, Any], sha: str, repo: str,
                   key: str | None = None) -> list[str]:
    """Checks must be complete and successful, and each required check must come from exactly the expected workflow."""
    if checks is None or runs is None:
        return ["check runs unavailable"]
    if status is None:
        return ["commit statuses unavailable"]
    allowed = set(policy["allowed_conclusions"])
    blockers: list[str] = []
    for run in checks:
        name = run.get("name")
        if run.get("status") != "completed":
            blockers.append(f"check {name!r} is {run.get('status')!r}, not completed")
        elif run.get("conclusion") == "skipped" and any(
                spec["name"] == name and not _identity_blockers(run, runs, spec, policy, sha, repo)
                for spec in policy["skippable_checks"]):
            continue  # a job of the expected workflow that never runs on pull requests
        elif run.get("conclusion") not in allowed:
            blockers.append(f"check {name!r} concluded {run.get('conclusion')!r}")
    for spec in policy["required_checks"]:
        candidates = [run for run in checks if run.get("name") == spec["name"]]
        if not candidates:
            blockers.append(f"required check {spec['name']!r} is missing")
        for candidate in candidates:
            if candidate.get("conclusion") != "success":
                blockers.append(f"required check {spec['name']!r} is not successful")
            blockers += _identity_blockers(candidate, runs, spec, policy, sha, repo)
    blockers += status_blockers(status, runs, policy, repo, key)
    return blockers


def _identity_blockers(check: dict[str, Any], runs: dict[int, dict[str, Any]], spec: dict[str, str],
                       policy: dict[str, Any], sha: str, repo: str) -> list[str]:
    name = spec["name"]
    if (check.get("app") or {}).get("slug") not in policy["check_app_slugs"]:
        return [f"check {name!r} is reported by a foreign app (ambiguous)"]
    run_id = run_id_of(check, repo)
    run = runs.get(run_id) if run_id is not None else None
    if run is None:
        return [f"check {name!r} cannot be attributed to a workflow run of this repository (ambiguous)"]
    problems = []
    if run.get("path") != spec["workflow_path"] or run.get("event") != spec["event"]:
        problems.append(f"check {name!r} comes from {run.get('path')!r} on {run.get('event')!r}, expected "
                        f"{spec['workflow_path']!r} on {spec['event']!r} (ambiguous)")
    if run.get("head_sha") != sha:
        problems.append(f"check {name!r} ran for another commit than the evaluated head")
    if (run.get("head_repository") or {}).get("full_name") != repo:
        problems.append(f"check {name!r} ran for a different repository")
    return problems


def _ruleset_blockers(spec: dict[str, Any], listing: list[dict[str, Any]], details: dict[int, dict[str, Any]],
                      effective: list[dict[str, Any]], policy: dict[str, Any]) -> list[str]:
    name = spec["name"]
    found = [entry for entry in listing if isinstance(entry, dict) and entry.get("name") == name]
    if len(found) != 1:
        return [f"ruleset {name!r} is missing or ambiguous ({len(found)} found)"]
    ruleset_id = found[0].get("id")
    ruleset = details.get(ruleset_id) if type(ruleset_id) is int else None
    if not isinstance(ruleset, dict):
        return [f"ruleset {name!r} could not be read"]
    if ruleset.get("id") != ruleset_id or ruleset.get("name") != name:
        return [f"ruleset {name!r}: the answer describes another ruleset"]
    if not isinstance(ruleset.get("rules"), list) or not all(isinstance(rule, dict) for rule in ruleset["rules"]):
        return [f"ruleset {name!r} has malformed rules"]
    out: list[str] = []
    if ruleset.get("enforcement") != "active":
        out.append(f"ruleset {name!r} is not active (enforcement {ruleset.get('enforcement')!r})")
    if ruleset.get("target") != "branch" or ruleset.get("source_type") != "Repository":
        out.append(f"ruleset {name!r} is not a repository branch ruleset")
    ref_name = (ruleset.get("conditions") or {}).get("ref_name") or {}
    if ref_name.get("include") != [f"refs/heads/{policy['base_branch']}"] or ref_name.get("exclude") != []:
        out.append(f"ruleset {name!r} must target exactly refs/heads/{policy['base_branch']} without exclusions")
    rules = ruleset["rules"]
    types = [rule.get("type") for rule in rules]
    if sorted(map(str, types)) != sorted(spec["rules"]):
        out.append(f"ruleset {name!r} has rules {sorted(map(str, types))}, expected exactly {sorted(spec['rules'])}")
    actors = ruleset.get("bypass_actors")
    if spec["bypass"] == "none":
        if actors != []:
            out.append(f"ruleset {name!r} must have no bypass actors (found {actors!r})")
    else:
        expected = [{"actor_id": ADMIN_ROLE_ID, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
        if spec["bypass"] == "merger_and_admins":
            expected.append({"actor_id": policy["merger_app_id"], "actor_type": "Integration", "bypass_mode": "always"})
        found_actors = ([{key: actor.get(key) for key in expected[0]} for actor in actors if isinstance(actor, dict)]
                        if isinstance(actors, list) else [])
        if (not isinstance(actors, list) or len(actors) != len(expected) or any(actor not in found_actors for actor in expected)
                or any(type(actor["actor_id"]) is not int for actor in found_actors)):
            out.append(f"ruleset {name!r} must have exactly the bypass actors {expected!r}")
    by_type = {rule.get("type"): rule for rule in rules}
    if "required_status_checks" in by_type:
        out += _status_check_rule_blockers(name, by_type["required_status_checks"].get("parameters") or {}, policy,
                                          automatic=spec["bypass"] == "admins_only")
    if "pull_request" in by_type:
        out += _pull_request_rule_blockers(name, by_type["pull_request"].get("parameters") or {}, policy)
    for kind in spec["rules"]:
        active = [rule for rule in effective if isinstance(rule, dict) and rule.get("type") == kind
                  and rule.get("ruleset_id") == ruleset_id]
        if len(active) != 1:
            out.append(f"rule {kind!r} of ruleset {name!r} is not effective on {policy['base_branch']}")
        elif kind in by_type and active[0].get("parameters") != by_type[kind].get("parameters"):
            out.append(f"rule {kind!r} of ruleset {name!r} is effective with other parameters")
    return out


def _pull_request_rule_blockers(name: str, parameters: dict[str, Any], policy: dict[str, Any]) -> list[str]:
    """Validate all required PR parameters are present and match expectations; fail-closed on any deviation."""
    out: list[str] = []
    if not isinstance(parameters, dict):
        return [f"ruleset {name!r} has PR parameters with type {type(parameters).__name__}, expected dict"]
    expected_params = policy.get("expected_pull_request_parameters", {})
    seen_keys = set(parameters.keys())
    expected_keys = set(expected_params.keys())
    extra_keys = seen_keys - expected_keys
    if extra_keys:
        out.append(f"ruleset {name!r} has unknown PR parameters: {sorted(extra_keys)}")
    for key, expected_value in expected_params.items():
        if key not in parameters:
            out.append(f"ruleset {name!r} is missing PR parameter {key!r}")
            continue
        actual_value = parameters[key]
        expected_type = type(expected_value)
        actual_type = type(actual_value)
        if actual_type is not expected_type:
            out.append(f"ruleset {name!r} has PR parameter {key!r} with type {actual_type.__name__}, expected {expected_type.__name__}")
            continue
        if isinstance(expected_value, dict):
            if not isinstance(actual_value, dict):
                out.append(f"ruleset {name!r} has PR parameter {key!r} with type {type(actual_value).__name__}, expected dict")
                continue
            if set(actual_value.keys()) != set(expected_value.keys()):
                out.append(f"ruleset {name!r} has PR parameter {key!r} with wrong keys: {sorted(actual_value.keys())}, expected {sorted(expected_value.keys())}")
                continue
            for dict_key, dict_expected in expected_value.items():
                dict_actual = actual_value.get(dict_key)
                if type(dict_actual) is not type(dict_expected):
                    out.append(f"ruleset {name!r} has PR parameter {key!r}[{dict_key!r}] with type {type(dict_actual).__name__}, expected {type(dict_expected).__name__}")
                elif dict_actual != dict_expected:
                    out.append(f"ruleset {name!r} has PR parameter {key!r}[{dict_key!r}] = {dict_actual!r}, expected {dict_expected!r}")
        elif isinstance(expected_value, list):
            if not isinstance(actual_value, list):
                out.append(f"ruleset {name!r} has PR parameter {key!r} with type {type(actual_value).__name__}, expected list")
                continue
            if len(actual_value) != len(expected_value):
                out.append(f"ruleset {name!r} has PR parameter {key!r} with {len(actual_value)} items, expected {len(expected_value)}")
                continue
            # Validate all elements have the correct type (homogeneous)
            type_errors_found = False
            if expected_value:  # only check if the expected list is non-empty
                expected_elem_type = type(expected_value[0])
                for i, elem in enumerate(actual_value):
                    if type(elem) is not expected_elem_type:
                        out.append(f"ruleset {name!r} has PR parameter {key!r}[{i}] with type {type(elem).__name__}, expected {expected_elem_type.__name__}")
                        type_errors_found = True
            # Only sort if all elements have the correct type
            if not type_errors_found and sorted(actual_value) != sorted(expected_value):
                out.append(f"ruleset {name!r} has PR parameter {key!r} = {actual_value!r}, expected {expected_value!r}")
        elif actual_value != expected_value:
            out.append(f"ruleset {name!r} has PR parameter {key!r} = {actual_value!r}, expected {expected_value!r}")
    return out


def _status_check_rule_blockers(name: str, parameters: dict[str, Any], policy: dict[str, Any],
                                automatic: bool = False) -> list[str]:
    """Validate all required_status_checks rule parameters with strict type checking.

    The ruleset for automatic merges is always strict and additionally demands the review, bound to the reviewer app:
    there GitHub itself refuses a merge onto a base the checks have not seen."""
    out: list[str] = []
    if not isinstance(parameters, dict):
        return [f"ruleset {name!r} has status check parameters with type {type(parameters).__name__}, expected dict"]
    expected_params = dict(policy.get("expected_status_checks_parameters", {}))
    if automatic:
        expected_params["strict_required_status_checks_policy"] = True
    allowed_param_keys = set(expected_params.keys()) | {"required_status_checks"}
    seen_keys = set(parameters.keys())
    unknown_keys = seen_keys - allowed_param_keys
    if unknown_keys:
        out.append(f"ruleset {name!r} has unknown status check parameters: {sorted(unknown_keys)}")
    for key, expected_value in expected_params.items():
        if key not in parameters:
            out.append(f"ruleset {name!r} is missing {key}")
        elif type(parameters.get(key)) is not type(expected_value):
            out.append(f"ruleset {name!r} has {key} with type {type(parameters.get(key)).__name__}, expected {type(expected_value).__name__}")
        elif parameters.get(key) != expected_value:
            out.append(f"ruleset {name!r} has {key}={parameters.get(key)!r}, expected {expected_value!r}")
    if "required_status_checks" not in parameters:
        out.append(f"ruleset {name!r} is missing required_status_checks")
        return out
    raw_entries = parameters.get("required_status_checks")
    if not isinstance(raw_entries, list):
        out.append(f"ruleset {name!r} has required_status_checks with type {type(raw_entries).__name__}, expected list")
        return out
    entries = []
    for i, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            out.append(f"ruleset {name!r} has malformed required_status_checks[{i}]: type {type(entry).__name__}, expected dict")
            continue
        unknown_entry_keys = set(entry.keys()) - {"context", "integration_id"}
        if unknown_entry_keys:
            out.append(f"ruleset {name!r} has unknown keys in required_status_checks[{i}]: {sorted(unknown_entry_keys)}")
        if "context" not in entry:
            out.append(f"ruleset {name!r} has required_status_checks[{i}] missing context")
            continue
        if "integration_id" not in entry:
            out.append(f"ruleset {name!r} has required_status_checks[{i}] missing integration_id")
            continue
        if not isinstance(entry.get("context"), str):
            out.append(f"ruleset {name!r} has required_status_checks[{i}].context with type {type(entry.get('context')).__name__}, expected str")
            continue
        if type(entry.get("integration_id")) is not int:
            out.append(f"ruleset {name!r} has required_status_checks[{i}].integration_id with type {type(entry.get('integration_id')).__name__}, expected int")
            continue
        entries.append(entry)
    needed = {context: policy["check_integration_id"] for context in
              [spec["name"] for spec in policy["required_checks"]] + [spec["context"] for spec in policy["required_statuses"]]}
    if automatic:
        needed[policy["reviewer_status"]["context"]] = policy["reviewer_status"]["app_id"]
    found = {entry.get("context") for entry in entries if isinstance(entry.get("context"), str)}
    extra_contexts = found - set(needed)
    if extra_contexts:
        out.append(f"ruleset {name!r} has extra required status checks: {sorted(extra_contexts)}")
    missing_contexts = set(needed) - found
    if missing_contexts:
        out.append(f"ruleset {name!r} is missing required status checks: {sorted(missing_contexts)}")
    contexts_list = [entry.get("context") for entry in entries if isinstance(entry.get("context"), str)]
    if len(contexts_list) != len(set(contexts_list)):
        out.append(f"ruleset {name!r} has duplicate required status check contexts")
    for context in sorted(needed):
        matching = [entry for entry in entries if entry.get("context") == context]
        if matching:
            for entry in matching:
                if entry.get("integration_id") != needed[context]:
                    out.append(f"required check {context!r} is not bound to the expected app (integration_id={entry.get('integration_id')}, expected {needed[context]})")
    return out


def rulesets_blockers(listing: Any, details: dict[int, dict[str, Any]] | None, effective: Any,
                      policy: dict[str, Any]) -> list[str]:
    """GitHub must report, with their bypass configuration, the rulesets that make the guarantees real."""
    if not isinstance(listing, list) or not isinstance(details, dict) or not isinstance(effective, list):
        return ["rulesets unavailable"]
    blockers: list[str] = []
    for spec in policy["required_rulesets"]:
        blockers += _ruleset_blockers(spec, listing, details, effective, policy)
    return blockers


def fetch_rulesets(api: Any, policy: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]], Any]:
    listing = api.rulesets()
    wanted = {spec["name"] for spec in policy["required_rulesets"]}
    ids = sorted({entry["id"] for entry in listing if isinstance(entry, dict) and entry.get("name") in wanted
                  and type(entry.get("id")) is int})
    return listing, {ruleset_id: api.ruleset(ruleset_id) for ruleset_id in ids}, api.branch_rules(policy["base_branch"])


def pr_blockers(pr: dict[str, Any], policy: dict[str, Any], repo: str) -> list[str]:
    """Every reason this PR must not be merged right now; an empty list means eligible."""
    blockers: list[str] = []
    head, base = pr.get("head") or {}, pr.get("base") or {}
    if pr.get("state") != "open" or pr.get("merged"):
        blockers.append("pull request is not open")
    if base.get("ref") != policy["base_branch"]:
        blockers.append(f"base branch is {base.get('ref')!r}")
    if (head.get("repo") or {}).get("full_name") != repo:
        blockers.append("head is not in this repository")
    if not re.fullmatch(policy["head_branch_regex"], str(head.get("ref") or "")):
        blockers.append("head branch name does not match the worker pattern")
    if not isinstance(head.get("sha"), str) or not SHA.fullmatch(head["sha"]):
        blockers.append("head SHA is missing or malformed")
    if _login(pr) not in {login.casefold() for login in policy["worker_logins"]}:
        blockers.append("author is not a configured worker identity")
    if pr.get("mergeable") is not True:
        blockers.append(f"mergeable is {pr.get('mergeable')!r}")
    state = pr.get("mergeable_state")
    if state not in (DRAFT_OK_STATES if pr.get("draft") else {"clean"}):
        blockers.append(f"mergeable_state is {state!r}")
    return blockers


@dataclass
class Decision:
    number: int
    outcome: str  # skipped | blocked | would-mark-ready | marked-ready | would-merge | merged | unknown
    sha: str = ""
    reasons: list[str] = field(default_factory=list)

    def line(self) -> str:
        return json.dumps({"pr": self.number, "sha": self.sha, "outcome": self.outcome, "reasons": self.reasons})


def decide(api: Any, gate: Callable[[dict[str, Any]], list[str]], policy: dict[str, Any], repo: str,
           number: int, merge_guard: Callable[..., list[str]] | None = None, on: SwitchOn | None = None) -> Decision:
    """Evaluate one PR and, when allowed by the policy, take exactly one step towards merging it."""
    try:
        pr = api.pull(number)
        sha = str((pr.get("head") or {}).get("sha") or "")
        reasons = pr_blockers(pr, policy, repo)
        if on is not None and _time(pr.get("created_at")) <= on.at:
            reasons.append("pull request is older than the last switch-on")
        if not reasons:
            comparison = api.compare(policy["base_branch"], sha) or {}
            behind = comparison.get("behind_by")
            merge_base = (comparison.get("merge_base_commit") or {}).get("sha")
            if type(behind) is not int or behind != 0:
                reasons.append(f"head is not up to date with {policy['base_branch']} (behind_by={behind!r}); "
                               "the checked tree would differ from the merged tree")
            if not isinstance(merge_base, str) or not SHA.fullmatch(merge_base) or merge_base != pr["base"].get("sha"):
                reasons.append("merge base is missing or is not the base the pull request was checked against")
        if not reasons:
            checks, status = api.check_runs(sha), api.commit_status(sha)
            ids = required_run_ids(checks, status, policy, repo)
            runs = {run_id: api.workflow_run(run_id) for run_id in ids} if len(ids) <= 20 else None
            reasons += check_blockers(checks, runs, status, policy, sha, repo, on.key if on else None)
        if not reasons:
            reasons += [f"gate: {item}" for item in gate(pr)]
        if reasons:
            return Decision(number, "blocked", sha, reasons)
        if pr.get("draft"):
            problems = merge_guard() if merge_guard is not None else []
            if problems:
                return Decision(number, "blocked", sha, problems)
            if policy["dry_run"]:
                return Decision(number, "would-mark-ready", sha)
            api.mark_ready(pr["node_id"])  # the next run re-evaluates the ready PR and merges it
            return Decision(number, "marked-ready", sha)
        fresh = api.pull(number)
        if pr_blockers(fresh, policy, repo) or fresh["head"]["sha"] != sha or fresh.get("mergeable_state") != "clean" \
                or fresh["base"].get("sha") != pr["base"].get("sha"):
            return Decision(number, "blocked", sha, ["pull request changed during evaluation"])
        again = api.compare(policy["base_branch"], sha) or {}
        if again.get("behind_by") != 0 or type(again.get("behind_by")) is not int \
                or (again.get("merge_base_commit") or {}).get("sha") != merge_base:
            return Decision(number, "blocked", sha, ["base branch moved during evaluation"])
        if merge_guard is not None:  # rules, off switch and daily limit are re-read right before every merge
            problems = merge_guard()
            if problems:
                return Decision(number, "blocked", sha, problems)
        if policy["dry_run"]:
            return Decision(number, "would-merge", sha)
        if on is None:
            return Decision(number, "blocked", sha, ["no switch-on to bind the merge to"])
        # Announce first, in a place nobody can edit: until the end is recorded, no later run merges anything.
        note = f"{on.key} pr={number} sha={sha} run={os.environ.get('GITHUB_RUN_ID') or 'local'}-{os.urandom(8).hex()}"
        api.add_ledger(policy["merge_ledger"], "pending", note)
        # Read everything again after the reservation: an off switch in between still stops this merge, and a second
        # controller sees this reservation or is seen here.
        try:
            problems = reviewer_blockers(api.commit_status(sha)["statuses"], policy, on.key)
            problems += merge_guard(note) if merge_guard is not None else ["no merge guard"]
        except Exception as error:
            problems = [f"{type(error).__name__}: {error}"[:300]]
        if problems:
            api.add_ledger(policy["merge_ledger"], "failure", note)  # nothing was sent, so this end is certain
            return Decision(number, "blocked", sha, problems)
        try:  # a lost answer may hide a merge that happened: never report it as blocked and carry on
            answer = api.merge(number, sha, policy["merge_method"])
        except Exception as error:
            return Decision(number, "unknown", sha, [f"{type(error).__name__}: {error}"[:300]])
        if not isinstance(answer, dict) or answer.get("merged") is not True \
                or not isinstance(answer.get("sha"), str) or not SHA.fullmatch(answer["sha"]):
            return Decision(number, "unknown", sha, ["GitHub did not confirm the merge"])
        reasons = [f"merge commit {answer['sha']}"]
        try:
            api.add_ledger(policy["merge_ledger"], "success", note)
        except Exception as error:
            reasons.append(f"end of the merge not recorded, the loop stays stopped: {type(error).__name__}")
        return Decision(number, "merged", sha, reasons)
    except Exception as error:  # fail closed on every error, including malformed API data
        return Decision(number, "blocked", "", [f"{type(error).__name__}: {error}"[:300]])


def run(api: Any, gate: Callable[[dict[str, Any]], list[str]], policy: dict[str, Any], repo: str,
        emit: Callable[[str], None] = print, token_kind: str = "unknown",
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> int:
    if not policy["enabled"]:
        emit("auto-merge controller is disabled by policy; nothing was evaluated.")
        return 0
    if not policy["dry_run"] and policy["require_app_token"] and token_kind != "app":
        emit(f"controller failed closed: real merges need a GitHub App token for the merger identity (token kind: {token_kind!r}).")
        return 1
    try:
        if policy["require_rulesets"]:
            problems = rulesets_blockers(*fetch_rulesets(api, policy), policy)
            if problems:
                emit(json.dumps({"scope": "rulesets", "outcome": "blocked", "reasons": problems}))
                return 1
        problems, on = loop_state(api, policy, clock())
        if problems:  # switched off or limit reached is a normal state, not a failure
            emit(json.dumps({"scope": "loop", "outcome": "blocked", "reasons": problems}))
            return 0
    except Exception as error:  # fail closed on every error while reading rules, off switch or daily limit
        emit(f"controller failed closed: {type(error).__name__}: {error}"[:400])
        return 1
    try:
        candidates = [pr for pr in api.open_pulls(policy["base_branch"]) if is_worker_pr(pr, policy)]
    except ControllerError as error:
        emit(f"controller failed closed: {error}")
        return 1
    def guard(own: str | None = None) -> list[str]:
        rules = rulesets_blockers(*fetch_rulesets(api, policy), policy) if policy["require_rulesets"] else []
        loop, current = loop_state(api, policy, clock(), own)
        if not loop and current != on:
            loop = ["switched off and on again during this run"]
        # The off switch is read once more as the very last request, so nothing slower sits between it and the merge.
        number = policy["control_issue"]["number"]
        issue, events = api.issue(number), api.issue_events(number)
        last = control_blockers(issue, events, policy)
        if last or switch_on(issue, events) != on:
            loop += last or ["switched off and on again during this run"]
        return [f"rulesets: {item}" for item in rules] + [f"loop: {item}" for item in loop]

    merged = 0
    for pr in sorted(candidates, key=lambda item: int(item["number"])):
        decision = decide(api, gate, policy, repo, int(pr["number"]), guard, on)
        emit(decision.line())
        if decision.outcome == "unknown":
            emit("controller failed closed: the merge result is unknown; the loop stays stopped until an owner switches it on again.")
            return 1
        if decision.outcome in {"merged", "would-merge"}:
            merged += 1
            if merged >= policy["max_merges_per_run"]:
                break  # later PRs are evaluated against the new base in the next run
    emit(f"evaluated {len(candidates)} worker pull request(s); dry_run={policy['dry_run']}")
    return 0


class GhApi:
    """Thin wrapper over `gh api`; every request is built from validated numbers and SHAs only."""

    def __init__(self, repo: str, runner: Callable[..., Any] = subprocess.run) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ControllerError("repository must look like owner/name")
        self.repo, self.runner = repo, runner

    def _gh(self, *args: str) -> Any:
        try:
            completed = self.runner(["gh", "api", *args], check=True, text=True, capture_output=True, timeout=90)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as error:
            raise ApiError(str(getattr(error, "stderr", "") or error)[:500]) from error
        try:
            return json.loads(completed.stdout) if completed.stdout.strip() else None
        except ValueError as error:
            raise ApiError("GitHub returned unparseable JSON") from error

    @staticmethod
    def _number(value: Any) -> int:
        if type(value) is not int or value <= 0:
            raise ControllerError("pull request number must be a positive integer")
        return value

    @staticmethod
    def _sha(value: Any) -> str:
        if not isinstance(value, str) or not SHA.fullmatch(value):
            raise ControllerError("not a full commit SHA")
        return value

    def _pages(self, path: str, key: str | None, until_empty: bool = False) -> list[dict[str, Any]]:
        """All pages or an error. `until_empty` does not trust a short page to be the last one."""
        items: list[dict[str, Any]] = []
        total = None
        for page in range(1, MAX_PAGES + 1):
            data = self._gh(f"{path}{'&' if '?' in path else '?'}per_page={PAGE}&page={page}")
            batch = (data.get(key) if isinstance(data, dict) else None) if key else data
            if not isinstance(batch, list):
                raise ApiError("unexpected response shape")
            items += batch
            if key:
                count = data.get("total_count")
                if type(count) is not int or (total is not None and count != total):
                    raise ApiError("total count is missing or changed between pages")
                total = count
            if not batch or (total is not None and len(items) >= total) or (len(batch) < PAGE and not until_empty):
                break
        else:
            raise ApiError("too many pages; refusing to decide on partial data")
        if total is not None and len(items) != total:
            raise ApiError("incomplete check list")
        return items

    def open_pulls(self, base: str) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", base):
            raise ControllerError("unsafe base branch name")
        return self._pages(f"repos/{self.repo}/pulls?state=open&base={base}", None)

    def closed_pulls_since(self, base: str, since: datetime) -> list[dict[str, Any]]:
        """Closed pull requests updated after `since`; a merge updates the PR, so none merged later is missing."""
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", base):
            raise ControllerError("unsafe base branch name")
        items: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            batch = self._gh(f"repos/{self.repo}/pulls?state=closed&base={base}&sort=updated&direction=desc"
                             f"&per_page={PAGE}&page={page}")
            if not isinstance(batch, list) or not all(isinstance(item, dict) for item in batch):
                raise ApiError("unexpected response shape")
            items += batch
            if not batch or _time(batch[-1].get("updated_at")) < since:
                return items
        raise ApiError("too many pages; refusing to decide on partial data")

    def ledger(self, spec: dict[str, Any]) -> list[dict[str, Any]]:
        """Every note of the merger app on the ledger commit. Commit statuses can be added but never edited or deleted."""
        entries = self._pages(f"repos/{self.repo}/commits/{self._sha(spec['commit'])}/statuses", None, until_empty=True)
        if not all(isinstance(entry, dict) and isinstance(entry.get("creator"), dict)
                   and type(entry["creator"].get("id")) is int for entry in entries):
            raise ApiError("merge ledger is unreadable")
        return [entry for entry in entries
                if entry.get("context") == spec["context"] and entry["creator"].get("id") == spec["creator_id"]]

    def add_ledger(self, spec: dict[str, Any], state: str, note: str) -> Any:
        return self._gh("-X", "POST", f"repos/{self.repo}/statuses/{self._sha(spec['commit'])}",
                        "-f", f"state={state}", "-f", f"context={spec['context']}", "-f", f"description={note}")

    def issue(self, number: int) -> dict[str, Any]:
        return self._gh(f"repos/{self.repo}/issues/{self._number(number)}")

    def issue_events(self, number: int) -> list[dict[str, Any]]:
        return self._pages(f"repos/{self.repo}/issues/{self._number(number)}/events", None, until_empty=True)

    def pull(self, number: int) -> dict[str, Any]:
        return self._gh(f"repos/{self.repo}/pulls/{self._number(number)}")

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        return self._pages(f"repos/{self.repo}/commits/{self._sha(sha)}/check-runs?filter=latest", "check_runs")

    def workflow_run(self, run_id: int) -> dict[str, Any]:
        return self._gh(f"repos/{self.repo}/actions/runs/{self._number(run_id)}")

    def commit_status(self, sha: str) -> dict[str, Any]:
        path = f"repos/{self.repo}/commits/{self._sha(sha)}"
        combined = self._gh(f"{path}/status?per_page=100")
        if not isinstance(combined, dict) or not isinstance(combined.get("statuses"), list):
            raise ApiError("unexpected combined status response")
        if combined.get("sha") != sha:
            raise ApiError("commit status answer is for another commit")
        entries = combined["statuses"]
        if not entries:
            return combined
        # The combined endpoint omits creator. The detailed endpoint includes it
        # and returns status history newest first, not one item per context.
        latest: dict[str, dict[str, Any]] = {}
        for entry in self._pages(f"{path}/statuses", None):
            if (not isinstance(entry, dict) or not isinstance(entry.get("context"), str)
                    or type(entry.get("id")) is not int or entry["id"] <= 0):
                raise ApiError("invalid detailed status response")
            latest.setdefault(entry["context"], entry)
        hydrated = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ApiError("invalid combined status entry")
            detailed = latest.get(entry.get("context"))
            if detailed is None or any(entry.get(key) != detailed.get(key)
                                       for key in ("id", "context", "state", "target_url")):
                raise ApiError("commit statuses changed or disagree between endpoints")
            if not isinstance(detailed.get("creator"), dict) or not detailed["creator"].get("login"):
                raise ApiError("status creator unavailable")
            hydrated.append(detailed)
        if {entry.get("context") for entry in entries} != set(latest):
            raise ApiError("commit status contexts changed or are incomplete")
        return {**combined, "statuses": hydrated}

    def compare(self, base: str, sha: str) -> dict[str, Any]:
        if not re.fullmatch(r"[A-Za-z0-9._/-]+", base):
            raise ControllerError("unsafe base branch name")
        return self._gh(f"repos/{self.repo}/compare/{base}...{self._sha(sha)}")

    def rulesets(self) -> list[dict[str, Any]]:
        return self._pages(f"repos/{self.repo}/rulesets?includes_parents=true", None)

    def ruleset(self, ruleset_id: int) -> dict[str, Any]:
        return self._gh(f"repos/{self.repo}/rulesets/{self._number(ruleset_id)}")

    def branch_rules(self, branch: str) -> list[dict[str, Any]]:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", branch):
            raise ControllerError("unsafe branch name")
        return self._gh(f"repos/{self.repo}/rules/branches/{branch}")

    def mark_ready(self, node_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_=-]+", str(node_id)):
            raise ControllerError("unsafe node id")
        self._gh("graphql", "-f", "query=mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})"
                 "{pullRequest{id}}}", "-f", f"id={node_id}")

    def merge(self, number: int, sha: str, method: str) -> Any:
        if method not in MERGE_METHODS:
            raise ControllerError("unknown merge method")
        # `sha` makes GitHub itself refuse the merge (409) when the head moved after evaluation.
        return self._gh("-X", "PUT", f"repos/{self.repo}/pulls/{self._number(number)}/merge",
                        "-f", f"sha={self._sha(sha)}", "-f", f"merge_method={method}")


def _validate_scope(policy: dict[str, Any]) -> None:
    scope = policy["merge_scope"]
    if (not isinstance(scope, dict) or set(scope) != {"modify_files", "new_test_regex", "max_files"}
            or not isinstance(scope["modify_files"], list)
            or not all(isinstance(path, str) and re.fullmatch(r"src/(?:[a-z0-9_]+/)+[a-z0-9_]+\.py", path)
                       for path in scope["modify_files"])
            or not isinstance(scope["new_test_regex"], str) or not scope["new_test_regex"].startswith("tests/")
            or type(scope["max_files"]) is not int or not 2 <= scope["max_files"] <= 5):
        raise ValueError("merge_scope needs exact src files, a new_test_regex below tests/ and max_files from 2 to 5")
    re.compile(scope["new_test_regex"])


def scope_blockers(entries: Sequence[pr_gate.Entry], policy: dict[str, Any]) -> list[str]:
    """What may be merged without a human: listed files modified in place, plus at least one new test file.

    The list may be empty; then nothing is ever merged."""
    scope = policy["merge_scope"]
    fixes = [entry for entry in entries if entry.status == "M" and entry.path in scope["modify_files"]
             and entry.old_mode == entry.new_mode == pr_gate.REGULAR]
    tests = [entry for entry in entries if entry.status == "A" and re.fullmatch(scope["new_test_regex"], entry.path)]
    blockers = [f"{entry.path}: outside the automatic scope" for entry in entries
                if entry not in fixes and entry not in tests]
    if len(entries) > scope["max_files"]:
        blockers.append(f"{len(entries)} files changed, the automatic limit is {scope['max_files']}")
    if not fixes:
        blockers.append("no fix in a listed file")
    if not tests:
        blockers.append("no new test file")
    return blockers


def make_gate(repository: Path, gate_policy_path: Path, policy: dict[str, Any],
              runner: Callable[..., Any] = subprocess.run) -> Callable[[dict[str, Any]], list[str]]:
    """Re-run the path gate and the narrower merge scope on the exact head SHA, with the base checkout's policies."""
    gate_policy = pr_gate.load_policy(gate_policy_path)

    def git(*args: str) -> str:
        return runner(["git", *args], cwd=repository, check=True, text=True, capture_output=True,
                      timeout=300).stdout.strip()

    def gate(pr: dict[str, Any]) -> list[str]:
        number, head, base = int(pr["number"]), str(pr["head"]["sha"]), str(pr["base"]["sha"])
        if not SHA.fullmatch(head) or not SHA.fullmatch(base):
            return ["malformed SHA"]
        git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
        if git("rev-parse", "FETCH_HEAD") != head:
            return ["fetched head differs from the evaluated head SHA"]
        entries = pr_gate.diff_entries(repository, base, head)
        return pr_gate.evaluate(entries, gate_policy) + scope_blockers(entries, policy)

    return gate


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--policy", type=Path, required=True, help="merge policy taken from the base branch")
    parser.add_argument("--gate-policy", type=Path, required=True, help="path-gate policy taken from the base branch")
    parser.add_argument("--repository", type=Path, default=Path("."))
    parser.add_argument("--verify-rulesets", action="store_true",
                        help="Read-only: check the rulesets and their bypass actors against the policy and exit.")
    args = parser.parse_args(argv)
    if args.verify_rulesets:
        try:
            policy = load_policy(args.policy)
            problems = rulesets_blockers(*fetch_rulesets(GhApi(args.repo), policy), policy)
        except ControllerError as error:
            print(f"verification failed closed: {error}", file=sys.stderr)
            return 1
        print(json.dumps({"scope": "rulesets", "ok": not problems, "problems": problems}))
        return 1 if problems else 0
    try:
        policy = load_policy(args.policy)
        if not policy["enabled"]:
            print("auto-merge controller is disabled by policy; nothing was evaluated.")
            return 0
        api = GhApi(args.repo)
        gate = make_gate(args.repository, args.gate_policy, policy)
    except (ControllerError, pr_gate.GateError) as error:
        print(f"controller failed closed: {error}", file=sys.stderr)
        return 1
    return run(api, gate, policy, args.repo, token_kind=os.environ.get("TIM_MERGER_TOKEN_KIND", "unknown"))


if __name__ == "__main__":
    raise SystemExit(main())
