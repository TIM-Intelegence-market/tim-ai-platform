"""The operator's way out when docs/SELF_FIX_LOOP.md blocks for good. Never started by the loop itself.

Only for cases a person has looked at, and only while the loop is switched off. Facts still come from GitHub: nothing is
closed while one of its pull requests is open, and a merge is never turned into "not merged".
- `show`: the open record and what GitHub says about its branch.
- `close RUN NOTE`: end an attempt whose branch holds a foreign commit or whose merge was announced outside of the workflow.
  Needs two equal readings, 10 minutes apart, like the loop.
- `measured RUN NOTE`: the operator has checked by hand that the merged fix runs and the fault is gone.
- `accept RUN PULL NOTE`: a merge of an archived attempt that came about in another way than known. The first merge of an attempt
  opens it again and then needs `measured`; only a further one is settled by this command alone.
- `replace FILE NOTE`: put a record from standard input in the place of an unreadable one, which is kept beside it. For
  checkpoint.json the input is ignored: the comparison simply starts again before the oldest attempt. For merges.json the new
  list must name everything the damaged one still shows; checkpoint.json has to be replaced after it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from scripts import auto_merge_controller as amc
from scripts import self_fix_loop as loop

RUN = re.compile(r"[0-9a-f]{16}")
MAX_RECORD = 1_000_000
RECORD = {"run", "branch", "state", "slip", "fault", "base", "key"}


class Resolver(loop.Loop):
    def require_off(self) -> dict[str, Any]:
        policy = self.policies(self.fetch_base(self.config["base_branch"]))[0]
        if policy["enabled"] and not self.switch(policy)[0]:
            raise loop.LoopError("the loop is switched on; switch it off first")
        return policy

    def open_record(self, run: str) -> dict[str, Any]:
        record = self.store.current()
        if record is None or record.get("run") != run:
            raise loop.LoopError("this attempt is not the open one")
        return record

    def readings(self, record: dict[str, Any], keep: bool = True) -> list[dict[str, Any]]:
        """All pull requests of the branch, whatever commit they hold now. New numbers go into the open record before any further question."""
        pulls = {pull["number"]: pull for pull in self.hub.pulls_of(record["branch"])}
        if keep and set(pulls) - set(record.get("pulls", [])):
            self.store.save(record, pulls=sorted({*record.get("pulls", []), *pulls}))
        for number in record.get("pulls", []):
            if number not in pulls:
                pulls[number] = self.hub.pull_of(number, record["branch"])
        return [pulls[number] for number in sorted(pulls)]

    def show(self) -> str:
        record = self.store.current()
        if record is None:
            return "no open attempt"
        pulls = [{name: pull.get(name) for name in ("number", "state", "merged_at", "merge_commit_sha")} for pull in self.readings(record)]
        return json.dumps({"record": record, "branch": self.hub.branch_sha(record["branch"]), "pulls": pulls}, indent=1, sort_keys=True)

    def close(self, run: str, note: str) -> str:
        policy, record = self.require_off(), self.open_record(run)
        if record["state"] not in {"publishing", "published", "finishing"}:
            raise loop.LoopError("this state needs no help or another command")
        pulls = self.readings(record)
        if any(pull["state"] != "closed" for pull in pulls):
            raise loop.LoopError("a pull request of this branch is still open; close it first")
        # into our base branch first; only such a merge runs anywhere and can be measured
        merged = sorted((pull for pull in pulls if pull["merged_at"] is not None), key=lambda pull: pull["base"]["ref"] != self.config["base_branch"])
        if merged:
            merge = self.merge_of_attempt(record, merged[0]["number"])
            self.store.save(record, state="merged", pull=merge[0], merge=merge[1], note=note, pulls=[pull["number"] for pull in pulls],
                            accepted=[merge])
            further = "".join(f"; #{number} was merged too and needs its own check and `accept` afterwards" for number in self.unsettled(record))
            return f"it was merged as #{merge[0]}: check the fix, then use `measured`{further}"
        self.store.save(record, state="finishing", reason=record.get("reason") or "closed by the operator",
                        pulls=[pull["number"] for pull in pulls])
        if self.withdrawn(record, policy) is None:
            self.store.save(record, seen=None)
            self.commands.run("reviewer", ["withdraw"], json.dumps({"head": record["head"], "run": record["run"]}).encode())
            return "review withdrawn; call again"
        for entry in self.announced(record, policy):
            if entry.get("state") == "success":
                raise loop.LoopError("a merge is recorded although no pull request shows it")
            if entry["description"].split("run=")[1].split("-")[0].isdecimal() and not self.run_ended(entry["description"]):
                raise loop.LoopError("a merge run is still active")
        if not self.confirmed(record, lambda: self.unmerged(record, policy)):
            return "first reading noted; call again after 10 minutes"
        self.store.save(record, note=note)
        return self.end(record, "ended-unmerged", record["reason"])

    @staticmethod
    def merge_of(pull: dict[str, Any]) -> list[Any]:
        """Number and merge commit, the pair self_fix_loop.py compares."""
        if not pull.get("merged_at") or not amc.SHA.fullmatch(str(pull.get("merge_commit_sha"))):
            raise loop.LoopError("merge commit is unknown")
        return [pull["number"], pull["merge_commit_sha"]]

    def merge_of_attempt(self, record: dict[str, Any], number: int) -> list[Any]:
        """The same, and only when this pull request carried the branch or the commit of this attempt into the base branch."""
        pull = self.hub.pull(number)
        head = pull.get("head") or {}
        same_commit = bool(amc.SHA.fullmatch(str(head.get("sha")))) and head.get("sha") == record.get("head")
        if (pull.get("number") != number or not pull.get("merged_at") or (pull.get("base") or {}).get("ref") != self.config["base_branch"]
                or (head.get("ref") != record["branch"] and not same_commit)):
            raise loop.LoopError("this pull request is not a merge of this attempt")
        return self.merge_of(pull)

    def unmerged(self, record: dict[str, Any], policy: dict[str, Any]) -> list[Any] | None:
        pulls, review = self.readings(record), self.withdrawn(record, policy)
        if review is None or any(pull["state"] != "closed" or pull["merged_at"] is not None for pull in pulls):
            return None
        return [review, self.hub.branch_sha(record["branch"]), *(pull["number"] for pull in pulls)]

    def measured(self, run: str, note: str) -> str:
        self.require_off()
        record = self.open_record(run)
        if record["state"] != "merged" or not amc.SHA.fullmatch(str(record.get("merge"))):
            raise loop.LoopError("this attempt is not merged")
        self.store.save(record, note=note)
        return self.end(record, "measured", "checked by the operator")

    def accept(self, run: str, number: int, note: str) -> str:
        self.require_off()
        current = self.store.current()
        if current is not None and current.get("run") == run:
            raise loop.LoopError("this attempt is open; finish it first")
        path = self.store.archive / f"{run}.json"
        record = self.store._read(path)
        merge = self.merge_of_attempt(record, number)
        record.update(accepted=[*(item for item in record.get("accepted", []) if item != merge), merge], note=note)
        if record["state"] == "measured":
            self.store.replace(path, record)
            return "accepted"
        record.update(state="merged", reason="merged after the attempt was closed", pull=number, merge=merge[1],
                      pulls=sorted({*record.get("pulls", []), number}))
        self.store.reopen(record)
        return "this attempt is open again: check the fix, then use `measured`"

    # --- damaged files -------------------------------------------------------------------------------------------------
    def flaw(self, name: str, record: Any) -> str | None:
        """What the loop would stumble over in this record. The same question for a file that is there and for its replacement."""
        if not isinstance(record, dict) or not RECORD <= set(record) or not isinstance(record["state"], str) or not RUN.fullmatch(str(record["run"])):
            return "fields are missing"
        state, sha = record["state"], lambda key: bool(amc.SHA.fullmatch(str(record.get(key))))
        if state not in (loop.END_STATES | loop.OPEN_STATES if name == "current.json" else loop.END_STATES):
            return "unknown state"
        if type(record["fault"]) is not int or record["branch"] != f"claude/issue-{record['fault']}-{record['run']}" or not sha("base"):
            return "fault, branch or base do not fit"
        if name != "current.json" and name != f"archive/{record['run']}.json":
            return "the run has another name"
        if not sha("head") and (state not in {"reserved", "discarded"} or "head" in record):
            return "the commit of the attempt is missing"
        if not isinstance(record.get("pulls", []), list) or any(type(item) is not int for item in record.get("pulls", [])):
            return "the pull requests are unreadable"
        if not isinstance(record.get("accepted", []), list) or any(
                not isinstance(item, list) or len(item) != 2 or type(item[0]) is not int or not amc.SHA.fullmatch(str(item[1]))
                for item in record.get("accepted", [])):
            return "the accepted merges are unreadable"
        if state == "merged" and (type(record.get("pull")) is not int or not (record.get("merge") is None or sha("merge"))):
            return "the merge is unreadable"
        if state == "measured" and (type(record.get("pull")) is not int or not sha("merge")):
            return "the merge is missing"
        if state == "finishing" and not isinstance(record.get("reason"), str):
            return "the reason is missing"
        try:
            amc._time(record.get("reserved_at"))
            if state == "published":
                amc._time(record.get("published_at"))
        except amc.ControllerError:
            return "a time is missing"
        return None

    def usable(self, name: str, path: Path) -> bool:
        try:
            value = self.store.merges() if name == "merges.json" else self.store._read(path)
            if name == "merges.json":
                return True
            if name == "checkpoint.json":
                amc._time(value.get("checked_until"))
                return True
        except (loop.LoopError, amc.ControllerError):
            return False
        return self.flaw(name, value) is None

    def began(self, record: dict[str, Any]) -> datetime:
        """No merge of an attempt is older than the commit it started from."""
        if not amc.SHA.fullmatch(str(record.get("base"))):
            raise loop.LoopError("the base commit is missing")
        return datetime.fromtimestamp(int(self.git("show", "-s", "--format=%ct", record["base"])), timezone.utc)

    def compare_again_from(self, moment: datetime) -> None:
        self.store.replace(self.store.root / "checkpoint.json", {"checked_until": moment.strftime("%Y-%m-%dT%H:%M:%SZ")})

    @staticmethod
    def keep(path: Path, run: str) -> None:
        """The damaged file stays under a name of its own; the archive reads only *.json."""
        for number in range(100):
            kept = path.with_suffix(f".damaged-{run}" + (f"-{number}" if number else ""))
            if kept.exists() and kept.samefile(path):
                return  # an earlier call was stopped right after this step
            if not kept.exists():
                os.link(path, kept)
                return
        raise loop.LoopError("too many damaged copies")

    @staticmethod
    def merged_in(text: str, record: dict[str, Any]) -> set[int]:
        """Pull requests a damaged record calls merged. If it does not say which one, the operator has to, in `pull` of the new record."""
        merged = {int(number) for number in re.findall(r'([0-9]{1,9})\s*,\s*"[0-9a-f]{40}"', text)}  # as in "accepted"
        if re.search(r'"(merged|measured)"|"merge"\s*:\s*"', text):
            named = re.findall(r'"pull"\s*:\s*([0-9]{1,9})\s*[,}]', text) or [record.get("pull")]
            if type(named[0]) is not int and not isinstance(named[0], str):
                raise loop.LoopError("the damaged record speaks of a merge without a readable number; name it as pull in the new record")
            merged |= set(map(int, named))
        return merged

    @staticmethod
    def require_all_named(text: str, merges: Any) -> None:
        """Nobody guesses what belongs together in a damaged list: the operator writes it anew, and everything still readable must be in it.

        A number that was none (a torn one, say) is written down with any branch and commit that is not ours."""
        if not loop.Store.are_merges(merges):
            raise loop.LoopError('the new list is not of the form {"51": ["branch NAME", "commit SHA"]}')
        names = {name for entry in merges.values() for name in entry}
        # every run of digits outside of a name counts as a number, whatever is broken around it; better one too many than one too few
        outside = re.sub(r'(branch|commit) [^\s",:\[\]{}]*', " ", text)
        digits = re.findall(r"(?<![0-9])[0-9]{1,9}(?![0-9])", outside) + re.findall(r"(?<![0-9])([0-9]{1,9})[^\w\s]{0,3}\s*:", text)  # or in front of a colon
        missing = {str(int(number)) for number in digits if int(number)} - set(merges)
        missing |= {f"commit {sha}" for sha in re.findall(r"(?<!branch )(?<![0-9a-f])[0-9a-f]{40}(?![0-9a-f])", text)} - names
        missing |= {f"branch {branch}" for branch in re.findall(r"claude/issue-[0-9]+-[0-9a-f]{16}(?![\w/.-])", text)} - names
        if missing:
            raise loop.LoopError(f"the new list lacks what the damaged one still shows: {sorted(missing)}")

    @staticmethod
    def keep_known(record: dict[str, Any], *texts: str) -> None:
        """Pull requests an old record still names, readable or not, go into the new one, so that each is asked for by itself."""
        for text in texts:
            named = " ".join(re.findall(r'"pulls?"\s*:\s*(\[[^"\]]*|[0-9]+)', text))
            record["pulls"] = sorted({*record.get("pulls", []), *map(int, re.findall(r"[0-9]+", named))})

    def require_github_agrees(self, record: dict[str, Any]) -> None:
        """An archived attempt may only claim what GitHub shows: every merge of its branch is named, and every named one is real."""
        named = [[record["pull"], record["merge"]]] if record["state"] == "measured" else []
        named += [item for item in record.get("accepted", []) if item not in named]
        if record["state"] != "measured" and (named or record.get("merge")):
            raise loop.LoopError("only a measured attempt has a merge")
        for item in named:
            if self.merge_of_attempt(record, item[0]) != item:
                raise loop.LoopError("GitHub shows another merge than the new record")
        closed = self.hub.closed_pulls_since(self.config["base_branch"], self.began(record))
        for pull in closed:
            head = pull.get("head") or {}
            ours = head.get("ref") == record["branch"] or ("head" in record and head.get("sha") == record["head"])
            if ours and pull.get("merged_at") and self.merge_of(pull) not in named:
                raise loop.LoopError(f"GitHub shows pull request {pull['number']}, which the new record does not explain")
        seen = {(pull.get("head") or {}).get("ref") for pull in closed}
        seen |= set(self.hub.branches_of(record["run"]))
        if any(str(branch).endswith(f"-{record['run']}") and branch != record["branch"] for branch in seen):
            raise loop.LoopError("GitHub knows this run under another fault number")
        for pull in self.readings(record, keep=False):  # those the search finds and those the record names
            if pull["state"] != "closed" or (pull["merged_at"] is not None and self.merge_of(pull) not in named):
                raise loop.LoopError(f"GitHub shows pull request {pull['number']}, which the new record does not explain")

    def require_same_attempt(self, record: dict[str, Any]) -> str:
        """Closing the open record writes over the archived one of the same run, which is right only for an attempt opened again.

        Gives the text of the archived one, so that what it knew can be kept."""
        path = self.store.archive / f"{record['run']}.json"
        if path.exists():
            old = self.store._read(path)
            if (old.get("state") == "measured" or any(old.get(key) != record.get(key) for key in ("branch", "base", "slip"))
                    or old.get("head") not in {None, record["head"]}):
                raise loop.LoopError("the archive holds another attempt under this run")
            return path.read_text(encoding="utf-8")
        return ""

    def replace(self, name: str, note: str, raw: bytes) -> str:
        self.require_off()
        path = self.store.root / name
        if name not in {"current.json", "checkpoint.json", "merges.json"} and not re.fullmatch(r"archive/[0-9a-f]{16}\.json", name):
            raise loop.LoopError("unknown file")
        if not path.exists():
            raise loop.LoopError("this file does not exist")
        if self.usable(name, path):
            raise loop.LoopError("this file is readable and stays")
        if name == "merges.json":
            merges = json.loads(raw) if len(raw) <= MAX_RECORD else None
            self.require_all_named(path.read_text(encoding="utf-8", errors="replace"), merges)
            self.keep(path, "merges")
            self.store.replace(self.store.root / "checkpoint.json", {})  # first: what cannot be read any more must be looked for again
            self.store.replace(path, merges)
            return "replaced; now replace checkpoint.json, then all since the oldest attempt are compared again"
        if name == "checkpoint.json":
            self.keep(path, "checkpoint")
            known = [*self.store.archived(), *(record for record in [self.store.current()] if record)]
            self.compare_again_from(min([self.began(record) for record in known], default=self.hub.now()))
            return "the comparison starts again"
        record = json.loads(raw) if len(raw) <= MAX_RECORD else None
        now = self.hub.now().strftime("%Y-%m-%dT%H:%M:%SZ")  # never a typed time: it would open the daily limit early
        if isinstance(record, dict):
            record |= {"reserved_at": now, "note": note}
        problem = self.flaw(name, record)
        if problem or (name == "current.json" and record["state"] != "publishing"):  # GitHub then decides how an open one ends
            raise loop.LoopError(f"the new record is incomplete: {problem or 'only publishing can be open again'}")
        if "head" not in record and b'"head"' in path.read_bytes():
            raise loop.LoopError("the new record needs the commit of the attempt")
        if record["state"] != "discarded" and self.git("rev-parse", f"{record['head']}^").decode().strip() != record["base"]:
            raise loop.LoopError("this commit does not stand on this base")
        start = self.began(record)
        known = path.read_text(encoding="utf-8", errors="replace")
        merged = self.merged_in(known, record)
        if name == "current.json":
            record["accepted"] = []  # what was accepted or merged before is only a claim now; GitHub is asked again
            for claim in ("merge", "seen"):
                record.pop(claim, None)
            self.keep_known(record, known, self.require_same_attempt(record))
        else:
            self.keep_known(record, known)
            self.require_github_agrees(record)
            checkpoint = self.store.root / "checkpoint.json"
            if self.usable("checkpoint.json", checkpoint):  # a damaged one blocks until it is replaced as well, and then starts before this attempt
                until = amc._time(self.store._read(checkpoint)["checked_until"])
                self.compare_again_from(min(start, until))  # what the damaged record hid is compared once more
        for number in sorted(merged):
            self.keep_merge(number, record["branch"])  # settled only if the new record says so and GitHub agreed
        self.keep(path, record["run"])
        self.store.replace(path, record)
        return "replaced"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0], allow_abbrev=False)
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show")
    for name, first in (("close", "run"), ("measured", "run"), ("accept", "run"), ("replace", "file")):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument(first)
        if name == "accept":
            command.add_argument("pull", type=int)
        command.add_argument("note")
    args = parser.parse_args(argv)
    try:
        if "run" in args and not RUN.fullmatch(args.run):
            raise loop.LoopError("RUN is not a run name")
        config = loop.load_config(args.config)
        store, hub = loop.Store(Path(config["state"])), loop.Hub(config["repo"])
        resolver = Resolver(config, store, hub, loop.Commands(config["commands"], config["limits"]))
        with store.lock() as mine:
            if not mine:
                raise loop.LoopError("the loop is running")
            hub.keep_open = lambda: store.lock_fd
            result = (resolver.show() if args.command == "show" else resolver.close(args.run, args.note) if args.command == "close"
                      else resolver.measured(args.run, args.note) if args.command == "measured"
                      else resolver.accept(args.run, args.pull, args.note) if args.command == "accept"
                      else resolver.replace(args.file, args.note, sys.stdin.buffer.read(MAX_RECORD + 1)))
    except Exception as error:  # fail closed, like the loop
        print(f"nothing resolved: {type(error).__name__}: {error}"[:300], file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
