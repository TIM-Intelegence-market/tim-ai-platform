"""Lets TIM repair one small fault at a time: build, prove, review, publish, follow up. No model runs in this process.

This is the publisher of docs/SELF_FIX_LOOP.md. It owns the only durable state and the only GitHub token of the worker
side. Builder, tester, reviewer and measurement are separate commands under separate users; they get everything on standard
input and answer on standard output, so they share no writable file with this process.

One call of `tick` does at most one thing: finish what is open, or start one new fault. Rules that hold everywhere:
- The switch-on key is read once at the start. Every later step stops when the loop is off or was switched on again.
- A reservation exists before any work and only evidence from GitHub ends it once publishing has begun, never a timeout.
- Anything unreadable leaves the state untouched and blocks new work.

Inactive by default: without `enabled: true` in the merge policy of the base branch nothing is started.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from scripts import auto_merge_controller as amc
from scripts import pr_gate
from scripts import worker_publish_gate as gate

POLICY, GATE_POLICY = ".github/auto-merge-policy.json", ".github/pr-gate-policy.json"
CONFIRM_GAP = timedelta(minutes=10)  # two equal readings of GitHub, this far apart, count as proof of "not there"
PUBLISHED_LIMIT = timedelta(hours=6)  # afterwards the attempt is given up, which still needs the full proof
MAX_OUTPUT = 60_000_000
MAX_SOURCE = 400_000
MAX_ATTEMPTS = 2  # per fault slip
SWITCH_POLL_SECONDS = 60
OPEN_STATES = {"reserved", "built", "reviewed", "publishing", "published", "finishing", "merged"}
END_STATES = {"discarded", "ended-unmerged", "measured"}
ERROR_NAME = re.compile(r"[A-Z][A-Za-z]{2,40}")
AUTHOR = re.compile(r"[A-Za-z0-9 .-]+ <[A-Za-z0-9+._-]+@[A-Za-z0-9.-]+>")


class LoopError(RuntimeError):
    """Nothing may be concluded; the state stays as it is."""


class Rejected(RuntimeError):
    """This attempt failed before anything was published. The text is one of our own fixed reasons."""


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_sha(value: Any) -> bool:
    return isinstance(value, str) and bool(amc.SHA.fullmatch(value))


def sha_or_none(value: Any) -> str | None:
    return value if is_sha(value) else None


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({name for name, _ in pairs}) < len(pairs):
        raise ValueError("a name is there twice")
    return dict(pairs)


class Store:
    """One open record, an archive nobody deletes from, and the lock that makes this process the only writer."""

    def __init__(self, root: Path) -> None:
        self.root, self.current_path, self.archive = root, root / "current.json", root / "archive"
        self.merges_paths = (root / "merges-copy.json", root / "merges.json")  # two equal ones, so that one can be damaged and nothing is lost
        self.merges_note = root / "merges-new.json"  # the list being written, until both copies hold it
        self.lock_fd = -1

    @contextmanager
    def lock(self) -> Iterator[bool]:
        """False when another run, or a push it started, is still alive."""
        self.lock_fd = os.open(self.root / "lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(self.lock_fd)  # no explicit unlock: a child that inherited the descriptor keeps the lock
            self.lock_fd = -1

    def _sync(self, directory: Path) -> None:
        handle = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)

    @staticmethod
    def _sum(value: dict[str, Any]) -> str:
        return _digest(json.dumps(value, sort_keys=True).encode())

    def _write(self, path: Path, value: dict[str, Any], flags: int) -> None:
        value = {key: item for key, item in value.items() if key != "sum"}  # a record the operator copied may still carry its old one
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({**value, "sum": self._sum(value)}, stream, indent=1, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        self._sync(path.parent)

    def _prepare(self, path: Path, value: dict[str, Any]) -> Path:
        """A complete file beside the target. A leftover is removed, never overwritten: it may be linked to the record."""
        temporary = path.with_suffix(".tmp")
        temporary.unlink(missing_ok=True)
        self._write(temporary, value, os.O_EXCL)
        return temporary

    def replace(self, path: Path, value: dict[str, Any]) -> None:
        os.replace(self._prepare(path, value), path)
        self._sync(path.parent)

    @classmethod
    def _read(cls, path: Path) -> dict[str, Any]:
        """Exactly what was written. The checksum also finds damage that is still valid JSON, such as a changed number or a key that is there twice."""
        try:
            value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_once)
        except (OSError, ValueError) as error:
            raise LoopError(f"state file {path.name} is unreadable") from error
        if not isinstance(value, dict) or value.pop("sum", None) != cls._sum(value):
            raise LoopError(f"state file {path.name} is unreadable")
        return value

    def merges(self) -> dict[str, Any]:
        """Every merge into the base branch that was ever seen: number, then "branch NAME" and "commit SHA". Both copies must be whole.

        A note that is still there means a call was stopped while writing them: it alone is sure to be complete, and both are written again from it."""
        if self.merges_note.exists():
            self.keep_merges(self._read(self.merges_note))
        first, second = (self._read(path) for path in self.merges_paths)
        if first != second:
            raise LoopError("state file merges.json is unreadable: its copy says something else")
        return first

    def keep_merges(self, value: dict[str, Any]) -> None:
        for path in (self.merges_note, *self.merges_paths):
            self.replace(path, value)
        self.merges_note.unlink()
        self._sync(self.root)

    def damaged_merges(self) -> tuple[Path, dict[str, Any]]:
        """The damaged copy and what the whole one says. Nothing is ever read out of a damaged one."""
        if self.merges_note.exists():  # unreadable, or nobody would ask; either copy may be older than what it held
            raise LoopError("the note of a stopped call is damaged; only a new installation helps")
        for path, other in (self.merges_paths, self.merges_paths[::-1]):
            try:
                self._read(path)
            except LoopError:
                try:
                    return path, self._read(other)
                except LoopError as error:
                    raise LoopError("both copies of the seen merges are damaged; only a new installation helps") from error
        raise LoopError("the two copies of the seen merges differ; only a new installation helps")

    def current(self) -> dict[str, Any] | None:
        if not self.current_path.exists():
            return None
        record = self._read(self.current_path)
        if record.get("state") not in OPEN_STATES | END_STATES:
            raise LoopError("open record has an unknown state")
        return record

    def reserve(self, record: dict[str, Any]) -> None:
        """The record appears complete or not at all, and never over another one."""
        temporary = self._prepare(self.current_path, record)
        try:
            os.link(temporary, self.current_path)
        except FileExistsError as error:
            raise LoopError("another attempt is already reserved") from error
        finally:
            temporary.unlink()
        self._sync(self.root)

    def save(self, record: dict[str, Any], **changes: Any) -> None:
        record.update(changes)
        self.replace(self.current_path, record)

    def close(self, record: dict[str, Any]) -> None:
        """Move a finished record to the archive. The current file is renamed, so no moment exists without the record."""
        os.replace(self.current_path, self.archive / f"{record['run']}.json")
        self._sync(self.archive)
        self._sync(self.root)

    def reopen(self, record: dict[str, Any]) -> None:
        if self.current_path.exists():
            raise LoopError("another attempt is open")
        self.reserve(record)  # the archived copy is replaced when the record is closed again

    def archived(self) -> list[dict[str, Any]]:
        try:
            names = sorted(name for name in os.listdir(self.archive) if name.endswith(".json"))
        except OSError as error:  # a missing archive must not look like an empty one
            raise LoopError("archive is unreadable") from error
        return [self._read(self.archive / name) for name in names]


class Hub(amc.GhApi):
    """The worker's view of GitHub. Every argument is a validated number, SHA or a branch name made by this module."""

    def __init__(self, repo: str, runner: Callable[..., Any] = subprocess.run) -> None:
        super().__init__(repo, self._run)
        self.raw_runner = runner
        self.keep_open: Callable[[], int] = lambda: -1
        self.saw: Callable[[list[Any]], None] = lambda answers: None

    def _run(self, command: Sequence[str], **options: Any) -> Any:
        """Every child keeps our lock open: after a crash no later run starts while a push or request is still on its way."""
        fd = self.keep_open()
        return self.raw_runner(command, pass_fds=[fd] if fd >= 0 else [], **options)

    def _gh(self, *args: str) -> Any:
        """Every answer goes to `saw` page by page, before anybody checks it, asks on or concludes anything."""
        answer = super()._gh(*args)
        self.saw(answer if isinstance(answer, list) else [answer])
        return answer

    def now(self) -> datetime:
        """GitHub's clock. The clock of this machine decides nothing."""
        try:
            answer = self.runner(["gh", "api", "-i", "rate_limit"], check=True, text=True, capture_output=True, timeout=90).stdout
            line = next(line for line in answer.splitlines() if line.lower().startswith("date:"))
            return parsedate_to_datetime(line.split(":", 1)[1].strip()).astimezone(timezone.utc)
        except (subprocess.SubprocessError, OSError, StopIteration, ValueError, TypeError) as error:
            raise LoopError("GitHub's time is unavailable") from error

    def branch_sha(self, branch: str) -> str | None:
        refs = self._pages(f"repos/{self.repo}/git/matching-refs/heads/{branch}", None)
        found = [ref["object"]["sha"] for ref in refs if ref.get("ref") == f"refs/heads/{branch}"]
        return self._sha(found[0]) if found else None

    def branches_of(self, run: str) -> list[str]:
        """Every branch that carries this run in its name, whatever fault number stands in front."""
        refs = self._pages(f"repos/{self.repo}/git/matching-refs/heads/claude/issue-", None)
        return [ref["ref"].removeprefix("refs/heads/") for ref in refs if str(ref.get("ref")).endswith(f"-{run}")]

    def pulls_of(self, branch: str) -> list[dict[str, Any]]:
        owner = self.repo.split("/")[0]
        pulls = self._pages(f"repos/{self.repo}/pulls?state=all&head={owner}:{branch}", None, until_empty=True)
        return [self._checked(pull, branch) for pull in pulls]

    def pull_of(self, number: int, branch: str) -> dict[str, Any]:
        """One known pull request by its number, independent of any search."""
        pull = self._checked(self.pull(number), branch)
        if pull["number"] != number:
            raise LoopError("pull request is unreadable")
        return pull

    @staticmethod
    def _checked(pull: Any, branch: str) -> dict[str, Any]:
        if (not isinstance(pull, dict) or type(pull.get("number")) is not int or pull.get("state") not in {"open", "closed"}
                or "merged_at" not in pull or (pull.get("head") or {}).get("ref") != branch or not (pull.get("base") or {}).get("ref")):
            raise LoopError("pull request is unreadable")
        return pull

    def push(self, repository: Path, sha: str, branch: str) -> None:
        """Create the branch, never move one."""
        self.runner(["git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", "-c", "core.hooksPath=/dev/null",
                     "push", f"--force-with-lease=refs/heads/{branch}:", f"https://github.com/{self.repo}.git",
                     f"{self._sha(sha)}:refs/heads/{branch}"],
                    cwd=repository, check=True, capture_output=True, timeout=300)

    def create_pull(self, branch: str, base: str, title: str, body: str) -> int:
        answer = self._gh("-X", "POST", f"repos/{self.repo}/pulls", "-f", f"title={title}", "-f", f"head={branch}",
                          "-f", f"base={base}", "-f", f"body={body}")
        return self._number((answer or {}).get("number"))

    def close_pull(self, number: int) -> None:
        self._gh("-X", "PATCH", f"repos/{self.repo}/pulls/{self._number(number)}", "-f", "state=closed")


class Commands:
    """Runs the builder, tester, reviewer and measurement commands of the configuration without any of our environment."""

    def __init__(self, commands: dict[str, list[str]], limits: dict[str, int]) -> None:
        self.commands, self.limits = commands, limits

    def run(self, name: str, arguments: Sequence[str], data: bytes, still_on: Callable[[], bool] = lambda: True) -> bytes:
        """Standard output of one command. It is stopped at its time limit and as soon as the loop is switched off."""
        if not still_on():
            raise Rejected("switched off")
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as target:
            source.write(data)
            source.seek(0)
            process = subprocess.Popen([*self.commands[name], *arguments], stdin=source, stdout=target,
                                       stderr=subprocess.DEVNULL, start_new_session=True, cwd="/",
                                       env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8"})
            deadline, reason = time.monotonic() + self.limits[name], None
            try:
                while reason is None:
                    try:
                        process.wait(timeout=max(0.1, min(SWITCH_POLL_SECONDS, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            reason = f"{name} exceeded its time limit"
                        elif os.fstat(target.fileno()).st_size > MAX_OUTPUT:
                            reason = f"{name} wrote too much"
                        elif not still_on():
                            reason = "switched off"
            finally:
                for number in (signal.SIGTERM, signal.SIGKILL):
                    if process.poll() is None:
                        try:
                            os.killpg(process.pid, number)
                            process.wait(timeout=10)
                        except (PermissionError, ProcessLookupError, subprocess.TimeoutExpired):
                            pass  # started through sudo: its own time limit ends it, and its answer is never read
            if reason or process.returncode:
                raise Rejected(reason or f"{name} ended with an error")
            if os.fstat(target.fileno()).st_size > MAX_OUTPUT:
                raise Rejected(f"{name} wrote too much")
            target.seek(0)
            return target.read()


def read_slip(path: Path, owner_uid: int, listed: Sequence[str]) -> dict[str, Any]:
    """A fault slip: which listed file is wrong and how the fault shows. Only the operator may have written it."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(handle, "rb") as stream:
            info = os.fstat(stream.fileno())
            if info.st_uid != owner_uid or info.st_mode & 0o022 or info.st_size > 20_000:
                raise LoopError("fault slip has the wrong owner, mode or size")
            raw = stream.read()
        slip = json.loads(raw)
    except (OSError, ValueError) as error:
        raise LoopError("fault slip is unreadable") from error
    if not isinstance(slip, dict) or set(slip) != {"schema", "fault", "file", "description", "expected_error"} \
            or slip["schema"] != "TIM_FAULT_V1" or type(slip["fault"]) is not int or slip["fault"] <= 0 \
            or not isinstance(slip["description"], str) or not slip["description"].strip() \
            or not isinstance(slip["expected_error"], str) or not ERROR_NAME.fullmatch(slip["expected_error"]):
        raise LoopError("fault slip is malformed")
    if slip["file"] not in listed:
        raise LoopError("fault slip names a file outside the automatic scope")
    return {**slip, "digest": _digest(raw)}


class Loop:
    def __init__(self, config: dict[str, Any], store: Store, hub: Any, commands: Any) -> None:
        self.config, self.store, self.hub, self.commands = config, store, hub, commands
        if hub is not None:
            hub.saw = self.saw
        self.repository = Path(config["repository"])

    def saw(self, pulls: list[Any]) -> None:
        """Keeps every merge into our base branch that an answer shows, ours or not."""
        for pull in pulls:
            if (isinstance(pull, dict) and type(pull.get("number")) is int and pull.get("merged_at")
                    and (pull.get("base") or {}).get("ref") == self.config["base_branch"]):
                head = pull.get("head") or {}
                self.keep_merge(pull["number"], head.get("ref"), head.get("sha"))

    def keep_merge(self, number: int, branch: Any, commit: Any = None) -> None:
        """Every branch and commit this merge was ever shown with. Names are only added, so a later answer cannot undo an earlier one."""
        known = self.store.merges()
        before = known.get(str(number))
        commit = sha_or_none(commit)  # anything else is no answer, and require_names asks again
        branch = branch if isinstance(branch, str) else None
        after = sorted({*(before or []), *(f"{kind} {name}" for kind, name in (("branch", branch), ("commit", commit)) if name)})
        if after != before:
            self.store.keep_merges({**known, str(number): after})

    def unsettled(self, record: dict[str, Any]) -> list[int]:
        """Merges of this attempt that nobody has measured or accepted yet. One matching name is enough."""
        settled = {merge[0] for merge in record.get("accepted", [])} | ({record.get("pull")} if record["state"] == "measured" else set())
        ours = {f"branch {record['branch']}", f"commit {record.get('head')}"}
        return sorted({int(number) for number, names in self.store.merges().items() if ours & set(names)} - settled)

    def require_names(self) -> None:
        """A merge whose branch or commit is unknown could be ours. It is asked for once more, then it blocks."""
        def unclear() -> list[int]:
            return [int(number) for number, names in self.store.merges().items() if {name.split(" ")[0] for name in names} != {"branch", "commit"}]

        for number in unclear():
            self.hub.pull(number)  # the answer goes through saw()
        if unclear():
            raise LoopError(f"branch or commit of the merged pull requests {unclear()} is unknown")

    # --- git, without a work tree and without hooks ---------------------------------------------------------------
    def git(self, *args: str, data: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
        try:
            return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.repository, check=True, input=data,
                                  capture_output=True, timeout=300, env={**os.environ, **(env or {})}).stdout
        except (subprocess.SubprocessError, OSError) as error:
            raise LoopError(f"git {args[0]} failed") from error

    def fetch_base(self, branch: str) -> str:
        self.git("fetch", "--no-tags", f"https://github.com/{self.hub.repo}.git", f"refs/heads/{branch}")
        return self.git("rev-parse", "FETCH_HEAD").decode().strip()

    def policies(self, base: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        """Both policies as they stand on the base, and one checksum over them."""
        raw = [self.git("show", f"{base}:{path}") for path in (POLICY, GATE_POLICY)]
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("merge.json", "gate.json")]
            for path, data in zip(paths, raw):
                path.write_bytes(data)
            return amc.load_policy(paths[0]), pr_gate.load_policy(paths[1]), _digest(b"\0".join(raw))

    def tree(self, base: str, files: dict[str, bytes]) -> str:
        with tempfile.TemporaryDirectory() as folder:
            env = {"GIT_INDEX_FILE": str(Path(folder) / "index")}
            self.git("read-tree", base, env=env)
            for path, data in files.items():
                blob = self.git("hash-object", "-w", "--stdin", data=data).decode().strip()
                self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            return self.git("write-tree", env=env).decode().strip()

    def commit(self, tree: str, base: str, fault: int) -> str:
        name, mail = self.config["author"][:-1].split(" <")
        env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", name), ("EMAIL", mail))}
        message = f"TIM: Fehlerzettel {fault} behoben\n\nSigned-off-by: {self.config['author']}\n"
        return self.git("commit-tree", tree, "-p", base, "-F", "-", data=message.encode(), env=env).decode().strip()

    # --- switch ----------------------------------------------------------------------------------------------------
    def switch(self, policy: dict[str, Any]) -> tuple[list[str], str]:
        number = policy["control_issue"]["number"]
        issue, events = self.hub.issue(number), self.hub.issue_events(number)
        problems = amc.control_blockers(issue, events, policy)
        return problems, "" if problems else amc.switch_on(issue, events).key

    def still_on(self, policy: dict[str, Any], key: str) -> bool:
        return self.switch(policy) == ([], key)

    def require_on(self, policy: dict[str, Any], record: dict[str, Any]) -> None:
        if not self.still_on(policy, record["key"]):
            raise Rejected("switched off")

    # --- one call --------------------------------------------------------------------------------------------------
    def tick(self) -> str:
        with self.store.lock() as mine:
            if not mine:
                return "busy"
            self.hub.keep_open = lambda: self.store.lock_fd
            record = self.store.current()
            self.store.merges()  # damaged: nothing goes on, not even an open attempt
            if record is None:
                return self.start()
            if record["state"] in END_STATES:  # stopped between the last save and the archive
                self.store.close(record)
                return record["state"]
            if record["state"] in {"reserved", "built", "reviewed"}:
                return self.end(record, "discarded", "interrupted before publishing")
            return self.follow(record)

    def end(self, record: dict[str, Any], state: str, reason: str) -> str:
        self.store.save(record, state=state, reason=reason)
        self.store.close(record)
        return state

    def start(self) -> str:
        now = self.hub.now()
        base_branch = self.config["base_branch"]
        base = self.fetch_base(base_branch)
        policy, gate_policy, checksum = self.policies(base)
        if policy["base_branch"] != base_branch:
            raise LoopError("configuration and policy name different base branches")
        if not policy["enabled"]:
            return "idle: disabled by policy"
        problems, key = self.switch(policy)
        if problems:
            return "idle: switched off"
        archive = self.store.archived()
        if self.late_merge(archive, base_branch, now):
            return "late merge found"
        if amc.open_reservations(self.hub.ledger(policy["merge_ledger"]), key):
            return "idle: unfinished merge"
        if any(amc._time(item.get("reserved_at")) > now - amc.MERGE_WINDOW for item in archive):
            return "idle: daily limit"
        slip = self.next_slip(archive, policy["merge_scope"]["modify_files"])
        if slip is None:
            return "idle: no fault slip"
        run, reserved = secrets.token_hex(8), self.hub.now()  # read again: the day counts from here, not from before the checks
        record = {"run": run, "key": key, "fault": slip["fault"], "slip": slip["digest"], "file": slip["file"], "base": base,
                  "policy": checksum, "branch": f"claude/issue-{slip['fault']}-{run}", "state": "reserved",
                  "test": f"tests/test_selffix_{slip['fault']}_{run}.py", "reserved_at": reserved.strftime("%Y-%m-%dT%H:%M:%SZ")}
        self.store.reserve(record)
        try:
            self.build(record, slip, policy, gate_policy)
            self.review(record, policy)
        except Rejected as error:
            return self.end(record, "discarded", str(error))
        except (LoopError, gate.PublishError, pr_gate.GateError, amc.ControllerError) as error:
            return self.end(record, "discarded", f"{type(error).__name__} before publishing")
        return self.publish(record, policy)

    def next_slip(self, archive: list[dict[str, Any]], listed: Sequence[str]) -> dict[str, Any] | None:
        for path in sorted(Path(self.config["inbox"]).glob("*.json")):
            slip = read_slip(path, self.config["operator_uid"], listed)
            tries = [item for item in archive if item.get("slip") == slip["digest"]]
            if len(tries) < MAX_ATTEMPTS and not any(item["state"] == "measured" for item in tries):
                return slip
        return None

    def late_merge(self, archive: list[dict[str, Any]], base_branch: str, now: datetime) -> bool:
        """Compare every merge since the last confirmed comparison with the whole archive, however old the attempt is."""
        path = self.store.root / "checkpoint.json"
        since = amc._time(self.store._read(path).get("checked_until"))
        for pull in self.hub.closed_pulls_since(base_branch, since):
            head = pull.get("head") or {}
            if "merged_at" not in pull or not head.get("ref") or not is_sha(head.get("sha")):
                raise LoopError("closed pull request is unreadable")
            if pull["merged_at"] is None:
                continue
            merge = (pull.get("number"), sha_or_none(pull.get("merge_commit_sha")))
            record = next((item for item in archive if item["branch"] == head["ref"] or item.get("head") == head["sha"]), None)
            if record is not None and list(merge) in record.get("accepted", []):
                continue  # the operator looked at it (scripts/self_fix_resolve.py)
            ours = record is not None and (record["branch"], record.get("head")) == (head["ref"], head["sha"])
            if record is None or (ours and record["state"] == "measured" and (record.get("pull"), record["merge"]) == merge):
                continue  # not our work, or exactly the merge that was already followed up
            if not ours or record.get("merge"):
                raise LoopError(f"pull request {pull.get('number')} merged our branch or our commit in another way than known")
            record.update(state="merged", reason="merged after the attempt was closed", pull=merge[0], merge=merge[1],
                          pulls=sorted({*record.get("pulls", []), merge[0]}))
            self.store.reopen(record)
            return True  # the checkpoint stays, so the next call looks for more
        self.require_names()
        for item in archive:  # seen at any time by anybody, even if GitHub does not show it now
            for number in self.unsettled(item):
                raise LoopError(f"pull request {number} merged our branch too and waits for the operator")
        until = now - timedelta(hours=1)
        if until > since:
            self.store.replace(path, {"checked_until": until.strftime("%Y-%m-%dT%H:%M:%SZ")})
        return False

    # --- before publishing ----------------------------------------------------------------------------------------
    def report(self, tree: str, scope: Sequence[str], on: Callable[[], bool]) -> dict[tuple[str, str], list[str]]:
        return gate.parse_report(self.commands.run("tester", scope, self.git("archive", "--format=tar", tree), on))

    def build(self, record: dict[str, Any], slip: dict[str, Any], policy: dict[str, Any], gate_policy: dict[str, Any]) -> None:
        def on() -> bool:
            return self.still_on(policy, record["key"])

        source = self.git("show", f"{record['base']}:{record['file']}")
        request = {"description": slip["description"], "expected_error": slip["expected_error"], "file": record["file"],
                   "base": record["base"], "source": source.decode("utf-8"), "test_file": record["test"]}
        try:
            answer = json.loads(self.commands.run("builder", [], json.dumps(request).encode(), on))
            fix, test = answer["fix"].encode(), answer["test"].encode()
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            raise Rejected("the builder gave no usable answer") from error
        if not 0 < len(fix) <= MAX_SOURCE or not 0 < len(test) <= MAX_SOURCE or fix == source:
            raise Rejected("the builder gave no usable answer")
        tree = self.tree(record["base"], {record["file"]: fix, record["test"]: test})
        head = self.commit(tree, record["base"], record["fault"])
        if gate.commit_blockers(self.repository, record["base"], head, record["branch"], gate_policy, policy):
            raise Rejected("the change is outside the allowed scope")
        only_test = self.tree(record["base"], {record["test"]: test})
        red, green = self.report(only_test, [record["test"]], on), self.report(tree, [record["test"]], on)
        if gate.red_blockers(red, record["test"], slip["expected_error"]):
            raise Rejected("the new test does not prove the fault on the base")
        before, after = self.report(f"{record['base']}^{{tree}}", [], on), self.report(tree, [], on)
        if gate.proof_blockers(red, green, after, record["test"]):
            raise Rejected("the new test does not prove the repair")
        alone = self.report(self.tree(record["base"], {record["file"]: fix}), [], on)  # the new test cannot touch this run
        if alone != before or gate.report_blockers(before, after, [record["test"]]):
            raise Rejected("the test reports of base and fix differ in an unexpected way")
        self.require_on(policy, record)
        self.store.save(record, state="built", head=head, tree=tree)

    def review(self, record: dict[str, Any], policy: dict[str, Any]) -> None:
        """An independent verdict, bound to exactly this commit, base, tree, policy, attempt and switch-on."""
        bound = {name: record[name] for name in ("run", "key", "base", "head", "tree", "policy")}
        ref = f"refs/selffix/{record['run']}"
        self.git("update-ref", ref, record["head"])
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / "fix.bundle"
            self.git("bundle", "create", str(bundle), ref, f"^{record['base']}")
            header = json.dumps(bound, sort_keys=True).encode()
            raw = self.commands.run("reviewer", ["judge"], header + b"\n" + bundle.read_bytes(),
                                    lambda: self.still_on(policy, record["key"]))
        try:
            verdict = json.loads(raw)
        except ValueError as error:
            raise Rejected("the review gave no usable answer") from error
        if verdict != {**bound, "schema": "TIM_VERDICT_V1", "verdict": "PASS"}:
            raise Rejected("the independent review did not pass")
        self.store.save(record, state="reviewed", verdict=_digest(raw))

    # --- publishing -----------------------------------------------------------------------------------------------
    def publish(self, record: dict[str, Any], policy: dict[str, Any]) -> str:
        """From the first line on, only GitHub's answers decide how this attempt ends."""
        try:
            if self.fetch_base(policy["base_branch"]) != record["base"]:
                raise Rejected("the base moved during the build")
            self.require_on(policy, record)  # last question before the push
        except (Rejected, LoopError, amc.ControllerError) as error:
            return self.end(record, "discarded", str(error))
        self.store.save(record, state="publishing")
        try:
            self.hub.push(self.repository, record["head"], record["branch"])
            self.require_on(policy, record)
            number = self.hub.create_pull(record["branch"], policy["base_branch"], f"TIM: Fehlerzettel {record['fault']} behoben",
                                          pull_text(record))
            self.store.save(record, pull=number, pulls=[number])
            self.commands.run("reviewer", ["pass"], json.dumps({"head": record["head"], "key": record["key"]}).encode(),
                              lambda: self.still_on(policy, record["key"]))
        except (Rejected, LoopError, amc.ControllerError, subprocess.SubprocessError, OSError) as error:
            return f"publishing interrupted: {type(error).__name__}"  # the next call clears it up
        self.store.save(record, state="published", published_at=self.hub.now().strftime("%Y-%m-%dT%H:%M:%SZ"))
        return "published"

    # --- after publishing ----------------------------------------------------------------------------------------
    def pulls(self, record: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
        """Every pull request of our branch that was ever seen. A number is kept at once; the search may forget it, we do not."""
        pulls = self.hub.pulls_of(record["branch"])
        known, found = set(record.get("pulls", [])), {pull["number"] for pull in pulls}
        if found - known:
            self.store.save(record, pulls=sorted(known | found))
        pulls += [self.hub.pull_of(number, record["branch"]) for number in sorted(known - found)]
        if any((pull.get("head") or {}).get("sha") != record["head"] or pull["base"]["ref"] != policy["base_branch"] for pull in pulls):
            raise LoopError("a pull request of this branch has another head or base")
        return pulls

    def follow(self, record: dict[str, Any]) -> str:
        """Works with the loop switched off as well: reading, withdrawing and closing are always allowed."""
        policy = self.policies(record["base"])[0]
        if record["state"] == "merged" and record.get("merge"):
            return self.measure(record)
        pulls = self.pulls(record, policy)
        merged = [pull for pull in pulls if pull["merged_at"] is not None]
        if merged:  # the first one that was seen stays the one to measure; a further one waits in unsettled()
            first = (record.get("pull") if record["state"] == "merged" else None) or merged[0]["number"]
            commit = next((sha_or_none(pull.get("merge_commit_sha")) for pull in merged if pull["number"] == first), None)
            self.store.save(record, state="merged", pull=first, merge=commit)
            return "merged" if record["merge"] else "merged: waiting for the merge commit"
        if record["state"] == "merged":
            raise LoopError("the merged pull request is missing")
        if record["state"] == "publishing" and not pulls and self.hub.branch_sha(record["branch"]) is None:
            # Our lock proves that no push of ours is still running.
            return self.end(record, "discarded", "never pushed") if self.confirmed(record, lambda: self.nothing(record, policy)) else "waiting: no branch"
        if record["state"] != "finishing":
            reason = self.give_up_reason(record, pulls, policy)
            if reason is None:
                return "waiting: open pull request"
            self.store.save(record, state="finishing", reason=reason, seen=None)  # from here on there is only one way
        return self.finish(record, pulls, policy)

    def give_up_reason(self, record: dict[str, Any], pulls: list[dict[str, Any]], policy: dict[str, Any]) -> str | None:
        if record["state"] == "publishing":
            return "publishing was interrupted"
        if [pull["state"] for pull in pulls] != ["open"]:
            return "the pull request is not open"
        if not self.still_on(policy, record["key"]):
            return "switched off"
        if self.fetch_base(policy["base_branch"]) != record["base"]:
            return "the base moved"
        if self.hub.now() > amc._time(record["published_at"]) + PUBLISHED_LIMIT:
            return "not merged in time"
        return None

    def finish(self, record: dict[str, Any], pulls: list[dict[str, Any]], policy: dict[str, Any]) -> str:
        """Withdraw the review, let every announced merge run end, close, then read "not merged" twice."""
        if self.withdrawn(record, policy) is None:
            self.store.save(record, seen=None)
            try:
                self.commands.run("reviewer", ["withdraw"], json.dumps({"head": record["head"], "run": record["run"]}).encode())
            except Rejected as error:
                raise LoopError("the review could not be withdrawn") from error
            return "finishing: review withdrawn"
        for entry in self.announced(record, policy):
            if entry.get("state") == "success":  # the merger knows it before the pull request list shows it
                return "finishing: a merge is recorded, waiting for the pull request"
            if not self.run_ended(entry["description"]):
                return "finishing: a merge run is still active"
        still_open = [pull["number"] for pull in pulls if pull["state"] == "open"]
        if still_open:
            self.store.save(record, seen=None)
            for number in still_open:
                self.hub.close_pull(number)
            return "finishing: pull request closed"
        if not self.confirmed(record, lambda: self.closed(record, policy)):
            return "finishing: waiting for the second reading"
        return self.end(record, "ended-unmerged", record["reason"])

    def announced(self, record: dict[str, Any], policy: dict[str, Any]) -> list[dict[str, Any]]:
        """What the merger wrote down about our commit."""
        entries = self.hub.ledger(policy["merge_ledger"])
        if not all(amc.LEDGER_NOTE.fullmatch(str(entry.get("description"))) for entry in entries):
            raise LoopError("merge ledger has an unreadable entry")
        return [entry for entry in entries if f" sha={record['head']} " in entry["description"]]

    def withdrawn(self, record: dict[str, Any], policy: dict[str, Any]) -> Any:
        """The id of our withdrawal while it is the newest review status."""
        review = self.review_status(record["head"], policy) or {}
        ours = (review.get("state"), review.get("description")) == ("failure", f"WITHDRAWN {record['run']}")
        return review.get("id") if ours else None

    def closed(self, record: dict[str, Any], policy: dict[str, Any]) -> list[Any] | None:
        pulls, review = self.pulls(record, policy), self.withdrawn(record, policy)
        if review is None or any(pull["state"] != "closed" or pull["merged_at"] is not None for pull in pulls):
            return None
        if self.hub.branch_sha(record["branch"]) not in {None, record["head"]}:
            raise LoopError("our branch holds another commit")
        return [review, *sorted(pull["number"] for pull in pulls)]

    def nothing(self, record: dict[str, Any], policy: dict[str, Any]) -> list[Any] | None:
        if self.announced(record, policy):
            raise LoopError("a merge was announced for a commit that seems never pushed")
        return None if self.hub.branch_sha(record["branch"]) or self.pulls(record, policy) else ["no branch"]

    def review_status(self, head: str, policy: dict[str, Any]) -> dict[str, Any] | None:
        spec = policy["reviewer_status"]
        entries = [entry for entry in self.hub.commit_status(head)["statuses"] if entry.get("context") == spec["context"]]
        if entries and entries[0]["creator"].get("id") != spec["creator_id"]:
            return None  # somebody else wrote over it; withdrawing once more puts ours on top
        return entries[0] if entries else None

    def run_ended(self, note: str) -> bool:
        run = note.split("run=")[1].split("-")[0]
        if not run.isdecimal():
            raise LoopError("a merge was announced outside of the workflow")
        return self.hub.workflow_run(int(run)).get("status") == "completed"

    def confirmed(self, record: dict[str, Any], observe: Callable[[], list[Any] | None]) -> bool:
        """True when a reading that began at least CONFIRM_GAP after an equal one ended shows the same. None proves nothing."""
        began, seen = self.hub.now(), record.get("seen")
        what = observe()
        if what is not None and seen and seen["what"] == what:
            return began >= amc._time(seen["at"]) + CONFIRM_GAP
        stamp = self.hub.now().strftime("%Y-%m-%dT%H:%M:%SZ")
        self.store.save(record, seen=None if what is None else {"what": what, "at": stamp})
        return False

    def measure(self, record: dict[str, Any]) -> str:
        """A merged fix blocks the next fault until the operator's own check confirms that it runs and the fault is gone."""
        if not is_sha(record.get("merge")):
            raise LoopError("merge commit is unknown")
        try:
            answer = json.loads(self.commands.run("measure", [], json.dumps(
                {name: record[name] for name in ("fault", "file", "merge", "run")}).encode()))
        except (Rejected, ValueError) as error:
            raise LoopError("the fix could not be measured") from error
        if answer == {"run": record["run"], "result": "fixed"}:
            return self.end(record, "measured", "fixed")
        return "merged: measurement pending"


def pull_text(record: dict[str, Any]) -> str:
    """Fixed text only. Nothing a model wrote and nothing from the fault slip's description goes to GitHub here."""
    return (f"Automatische Behebung zu Fehlerzettel {record['fault']}.\n\n"
            f"- Geänderte Datei: `{record['file']}`\n- Neuer Test: `{record['test']}`\n"
            "- Vor dem Veröffentlichen belegt: Der neue Test zeigt den Fehler auf dem alten Stand, alle bisherigen Tests laufen "
            "unverändert, eine unabhängige Prüfung hat genau diesen Stand angenommen.\n"
            "- Eingespielt wird nur durch die getrennte Einspielstelle (docs/AUTO_MERGE_PLAN.md).\n")


def load_config(path: Path) -> dict[str, Any]:
    """The file belongs to the administrator; whoever could change it could replace every command."""
    try:
        info = path.stat()
        config = json.loads(path.read_text(encoding="utf-8"))
        if info.st_mode & 0o022 or info.st_uid not in {0, os.getuid()}:
            raise ValueError("wrong owner or mode")
        if set(config) != {"repo", "base_branch", "repository", "state", "inbox", "operator_uid", "author", "commands", "limits"}:
            raise ValueError("wrong keys")
        if type(config["operator_uid"]) is not int or not AUTHOR.fullmatch(config["author"]):
            raise ValueError("operator_uid or author")
        if not all(Path(config[key]).is_absolute() for key in ("repository", "state", "inbox")):
            raise ValueError("paths must be absolute")
        names = {"builder", "tester", "reviewer", "measure"}
        if set(config["commands"]) != names or set(config["limits"]) != names:
            raise ValueError("commands and limits need exactly builder, tester, reviewer and measure")
        for name in names:
            command, limit = config["commands"][name], config["limits"][name]
            if (not isinstance(command, list) or not command or not all(isinstance(item, str) for item in command)
                    or not Path(command[0]).is_absolute() or type(limit) is not int or not 0 < limit <= 7200):
                raise ValueError(name)
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise LoopError(f"configuration unreadable or invalid: {error}") from error
    return config


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("init", "tick"))
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        store, hub = Store(Path(config["state"])), Hub(config["repo"])
        if args.command == "init":
            store.archive.mkdir(mode=0o700)
            for path in store.merges_paths:
                store._write(path, {}, os.O_EXCL)
            store._write(store.root / "checkpoint.json", {"checked_until": hub.now().strftime("%Y-%m-%dT%H:%M:%SZ")}, os.O_EXCL)
            result = "ready"
        else:
            result = Loop(config, store, hub, Commands(config["commands"], config["limits"])).tick()
    except Exception as error:  # fail closed: the state stays as it is and blocks new work
        print(json.dumps({"ok": False, "result": "blocked", "reason": f"{type(error).__name__}: {error}"[:300]}))
        return 1
    print(json.dumps({"ok": True, "result": result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
