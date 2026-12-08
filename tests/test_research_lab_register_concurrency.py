"""P22-B5 / P21-4-02: the hypothesis register stays one valid hash chain under parallel writers.

Workers run in separate processes (spawn) and meet at a barrier, so their reads of the register head overlap.
Only temporary files, no real data, no network.
"""
from __future__ import annotations

import json
import multiprocessing
from pathlib import Path

import pytest

from src.research_lab.stats.register import HypothesisRegister, RegisterError, claim_holdout

CONTEXT = multiprocessing.get_context("spawn")


def _worker(path: str, limit: int, action: tuple, barrier, results) -> None:
    register = HypothesisRegister(path, limit=limit)
    barrier.wait()
    try:
        if action[0] == "register":
            register.register(action[1], "H1", {"n": action[1]})
        elif action[0] == "status":
            register.set_status(action[1], action[2])
        elif action[0] == "holdout":
            claim_holdout(action[1], [action[2]], register)
        results.put(("ok", action))
    except (RegisterError, FileExistsError) as error:
        results.put((type(error).__name__, action))


def run_parallel(path: Path, actions: list[tuple], *, limit: int = 10, rounds: int = 1) -> list[tuple]:
    outcomes = []
    for _ in range(rounds):
        barrier, results = CONTEXT.Barrier(len(actions)), CONTEXT.Queue()
        workers = [CONTEXT.Process(target=_worker, args=(str(path), limit, action, barrier, results)) for action in actions]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(60)
            assert worker.exitcode == 0
        outcomes += [results.get(timeout=5) for _ in actions]
    return outcomes


def test_r01_parallel_registrations_of_different_variants_all_land(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    actions = [("register", f"V{i}") for i in range(6)]
    assert all(kind == "ok" for kind, _ in run_parallel(path, actions))
    register = HypothesisRegister(path)
    assert register.m == 6 and len(register.events()) == 6  # events() checks the whole chain


def test_r02_same_variant_in_parallel_is_registered_once(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    outcomes = run_parallel(path, [("register", "SAME")] * 4)
    assert sorted(kind for kind, _ in outcomes) == ["RegisterError"] * 3 + ["ok"]
    assert HypothesisRegister(path).m == 1 and len(HypothesisRegister(path).events()) == 1


def test_r03_parallel_status_changes_of_two_variants(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path)
    register.register("A", "H1", {})
    register.register("B", "H1", {})
    outcomes = run_parallel(path, [("status", "A", "candidate"), ("status", "B", "failed_train")])
    assert all(kind == "ok" for kind, _ in outcomes)
    assert {name: item["status"] for name, item in register.variants().items()} == {"A": "candidate", "B": "failed_train"}
    assert len(register.events()) == 4


def test_r04_limit_holds_under_parallel_registration(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path, limit=3)
    register.register("A", "H1", {})
    register.register("B", "H1", {})
    outcomes = run_parallel(path, [("register", "C"), ("register", "D"), ("register", "E")], limit=3)
    assert sorted(kind for kind, _ in outcomes) == ["RegisterError", "RegisterError", "ok"]
    assert register.m == 3 and len(register.events()) == 3


def test_r05_invalid_status_beside_a_valid_one_writes_only_the_valid(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path)
    register.register("A", "H1", {})
    register.register("B", "H1", {})
    outcomes = dict((action[1], kind) for kind, action in run_parallel(path, [("status", "A", "nonsense"), ("status", "B", "candidate")]))
    assert outcomes == {"A": "RegisterError", "B": "ok"}
    assert [event["kind"] for event in register.events()] == ["register", "register", "status"]


def test_r06_a_failed_check_releases_the_lock(tmp_path) -> None:
    register = HypothesisRegister(tmp_path / "register.jsonl", limit=1)
    register.register("A", "H1", {})
    with pytest.raises(RegisterError):
        register.register("A", "H1", {})
    with pytest.raises(RegisterError):
        register.register("B", "H1", {})  # limit
    register.set_status("A", "candidate")  # the lock is free again
    assert register.variants()["A"]["status"] == "candidate"


def test_r08_r09_readers_never_see_a_broken_chain_and_no_lock_file_remains(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    run_parallel(path, [("register", f"V{i}") for i in range(8)])
    assert len(HypothesisRegister(path).events()) == 8
    assert sorted(item.name for item in tmp_path.iterdir()) == ["register.jsonl"]


def test_r10_holdout_is_claimed_once_in_parallel(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path)
    register.register("M1", "H1", {})
    register.set_status("M1", "candidate")
    lock = str(tmp_path / "holdout.lock")
    outcomes = run_parallel(path, [("holdout", lock, "M1")] * 3)
    assert sorted(kind for kind, _ in outcomes) == ["FileExistsError", "FileExistsError", "ok"]
    assert json.loads(Path(lock).read_text())["m"] == 1


def test_r11_a_cut_off_last_line_is_refused_not_repaired(tmp_path) -> None:
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path)
    register.register("A", "H1", {})
    with path.open("a") as handle:
        handle.write('{"kind": "register", "variant": "B", "hyp')  # a writer died mid-line
    with pytest.raises(RegisterError, match="unreadable"):
        register.events()
    with pytest.raises(RegisterError, match="unreadable"):
        register.register("C", "H1", {})
    assert path.read_text().count("\n") == 1  # nothing appended behind the broken line


def test_r12_r13_status_for_unknown_or_final_variant_writes_nothing(tmp_path) -> None:
    register = HypothesisRegister(tmp_path / "register.jsonl")
    register.register("A", "H1", {})
    register.set_status("A", "not_selected")
    with pytest.raises(RegisterError, match="not registered"):
        register.set_status("ghost", "candidate")
    with pytest.raises(RegisterError, match="final"):
        register.set_status("A", "candidate")
    assert len(register.events()) == 2


def test_a_missing_final_line_end_is_refused_and_the_register_stays_readable(tmp_path) -> None:
    """Reviewer P22-B5: a valid last line without its line end must not get the next event glued to it."""
    path = tmp_path / "register.jsonl"
    register = HypothesisRegister(path)
    register.register("A", "H1", {})
    path.write_text(path.read_text().rstrip("\n"))
    before = path.read_text()
    with pytest.raises(RegisterError, match="line end"):
        register.register("B", "H1", {})
    assert path.read_text() == before and register.m == 1  # nothing written, still readable
