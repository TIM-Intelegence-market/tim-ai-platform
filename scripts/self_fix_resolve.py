"""The operator's way out when docs/SELF_FIX_LOOP.md blocks for good. Never started by the loop itself.

Only for cases a person has looked at, and only while the loop is switched off. Facts still come from GitHub: nothing is
closed while one of its pull requests is open, and a merge is never turned into "not merged".
- `show`: the open record and what GitHub says about its branch.
- `close RUN NOTE`: end an attempt whose branch holds a foreign commit or whose merge was announced outside of the workflow.
  Needs two equal readings, 10 minutes apart, like the loop.
- `measured RUN NOTE`: the operator has checked by hand that the merged fix runs and the fault is gone.
- `accept RUN PULL NOTE`: a merge of an archived attempt that came about in another way than known.
- `replace FILE NOTE`: put a record from standard input in the place of an unreadable one, which is kept beside it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

from scripts import auto_merge_controller as amc
from scripts import self_fix_loop as loop

RUN = re.compile(r"[0-9a-f]{16}")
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

    def readings(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        """All pull requests of the branch, whatever commit they hold now."""
        pulls = {pull["number"]: pull for pull in self.hub.pulls_of(record["branch"])}
        for number in record.get("pulls", []):
            pulls.setdefault(number, self.hub.pull_of(number, record["branch"]))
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
        merged = [pull for pull in pulls if pull["merged_at"] is not None]
        if merged:
            if not amc.SHA.fullmatch(str(merged[0].get("merge_commit_sha"))):
                raise loop.LoopError("merge commit is unknown")
            self.store.save(record, state="merged", pull=merged[0]["number"], merge=merged[0]["merge_commit_sha"], note=note,
                            pulls=[pull["number"] for pull in pulls], accepted=[pull["number"] for pull in merged])
            return "it was merged: check the fix, then use `measured`"
        if any(pull["state"] != "closed" for pull in pulls):
            raise loop.LoopError("a pull request of this branch is still open; close it first")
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
        path = self.store.archive / f"{run}.json"
        record, pull = self.store._read(path), self.hub.pull(number)
        head = pull.get("head") or {}
        if not pull.get("merged_at") or (head.get("ref") != record["branch"] and head.get("sha") != record.get("head")):
            raise loop.LoopError("this pull request is not a merge of this attempt")
        record.update(accepted=sorted({*record.get("accepted", []), number}), note=note)
        self.store.replace(path, record)
        return "accepted"

    def replace(self, name: str, note: str, raw: bytes) -> str:
        self.require_off()
        path = self.store.root / name
        if name != "current.json" and not re.fullmatch(r"archive/[0-9a-f]{16}\.json", name):
            raise loop.LoopError("unknown file")
        try:
            self.store._read(path)
        except loop.LoopError:
            pass
        else:
            raise loop.LoopError("this file is readable and stays")
        if not path.exists():
            raise loop.LoopError("this file does not exist")
        record = json.loads(raw)
        states = loop.END_STATES if name != "current.json" else {"publishing"}  # GitHub then decides how it ends
        if not isinstance(record, dict) or not RECORD <= set(record) or record["state"] not in states or not RUN.fullmatch(str(record["run"])) \
                or (name != "current.json" and path.stem != record["run"]) \
                or (name == "current.json" and not amc.SHA.fullmatch(str(record.get("head")))):
            raise loop.LoopError("the new record is incomplete")
        now = self.hub.now().strftime("%Y-%m-%dT%H:%M:%SZ")  # never a typed time: it would open the daily limit early
        os.link(path, path.with_suffix(f".damaged-{record['run']}"))  # the archive reads only *.json
        self.store.replace(path, {**record, "reserved_at": now, "note": note})
        return "replaced"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show")
    for name, first in (("close", "run"), ("measured", "run"), ("accept", "run"), ("replace", "file")):
        command = commands.add_parser(name)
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
                      else resolver.replace(args.file, args.note, sys.stdin.buffer.read(1_000_000)))
    except Exception as error:  # fail closed, like the loop
        print(f"nothing resolved: {type(error).__name__}: {error}"[:300], file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
