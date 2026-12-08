"""Append-only hash-chained event log: idempotent appends, verified chain, tolerated crash tail."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.dashboard import journal_log as jl


def _events(*ids: str) -> list[dict]:
    return [{"event_id": i, "kind": "X", "payload": {"n": i}} for i in ids]


def test_append_is_idempotent_and_read_verifies_the_chain(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    assert jl.read(path).events == [] and jl.read(path).head == jl.GENESIS
    written = jl.append(path, _events("a", "b"))
    assert [e["seq"] for e in written] == [0, 1] and written[0]["previous"] == jl.GENESIS and written[1]["previous"] == written[0]["hash"]
    assert jl.append(path, _events("a", "b")) == []
    assert [e["event_id"] for e in jl.append(path, _events("b", "c"))] == ["c"]
    state = jl.read(path)
    assert [e["event_id"] for e in state.events] == ["a", "b", "c"] and state.head == state.events[-1]["hash"]
    assert all(e["log_version"] == jl.LOG_VERSION for e in state.events)


@pytest.mark.parametrize("damage", ["edit", "delete", "reorder", "duplicate"])
def test_edited_logs_are_refused(tmp_path: Path, damage: str) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a", "b", "c"))
    lines = path.read_text().splitlines()
    if damage == "edit":
        lines[1] = lines[1].replace('"n": "b"', '"n": "B"')
    elif damage == "delete":
        del lines[0]
    elif damage == "reorder":
        lines = lines[::-1]
    else:
        lines.append(lines[2])
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(jl.LogError):
        jl.read(path)
    with pytest.raises(jl.LogError):
        jl.append(path, _events("d"))


def test_truncated_last_line_is_dropped_and_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a", "b"))
    good = path.read_bytes()
    path.write_bytes(good + b'{"event_id": "c", "kind": "X", "payload": {"n": "c"}, "seq": 2, "previous": "x", "hash": "y"'[:50])
    state = jl.read(path)
    assert [e["event_id"] for e in state.events] == ["a", "b"] and state.dropped_tail and state.valid_bytes == len(good)
    jl.append(path, _events("c"))
    state = jl.read(path)
    assert [e["event_id"] for e in state.events] == ["a", "b", "c"] and state.dropped_tail is None
    assert path.read_bytes().startswith(good)


def test_append_refuses_when_another_writer_changed_the_log(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a"))
    stale = jl.read(path)
    jl.append(path, _events("b"))  # a second process wrote in between
    before = path.read_bytes()
    with pytest.raises(jl.LogError):
        jl.append(path, _events("c"), stale)
    assert path.read_bytes() == before  # nothing truncated, nothing written
    assert [e["event_id"] for e in jl.append(path, _events("c"))] == ["c"]


def test_events_need_identity_and_kind(tmp_path: Path) -> None:
    with pytest.raises(jl.LogError):
        jl.append(tmp_path / "log.jsonl", [{"kind": "X"}])
    assert jl.event_id("a", {"b": 1}) == jl.event_id("a", {"b": 1}) != jl.event_id("a", {"b": 2})
    assert jl.content_hash([1, 2]) != jl.content_hash([2, 1])


def test_a_known_prefix_is_not_verified_again_but_the_new_tail_is(tmp_path: Path, monkeypatch) -> None:
    """07.12.2026: about 17 journal steps a minute re-verified whole logs of up to 8 MB; only the tail is new."""
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a", "b", "c"))
    first = jl.read(path)
    jl.append(path, _events("d"), first)
    digests = []
    real = jl._digest
    monkeypatch.setattr(jl, "_digest", lambda previous, body: digests.append(body["seq"]) or real(previous, body))
    second = jl.read(path)
    assert digests == [3]  # only the appended event was checked
    monkeypatch.setattr(jl, "_digest", real)
    jl._VERIFIED.clear()
    fresh = jl.read(path)
    assert second.events == fresh.events and second.head == fresh.head and second.ids == fresh.ids
    assert (second.valid_bytes, second.total_bytes) == (fresh.valid_bytes, fresh.total_bytes)


@pytest.mark.parametrize("damage", ["edit", "truncate", "same_length_edit"])
def test_damage_after_a_cached_read_is_still_refused(tmp_path: Path, damage: str) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a", "b", "c"))
    jl.read(path)  # prefix now known
    lines = path.read_text().splitlines()
    if damage == "edit":
        lines[0] = lines[0].replace('"n": "a"', '"n": "AAA"')
    elif damage == "same_length_edit":
        lines[1] = lines[1].replace('"n": "b"', '"n": "B"')
    else:
        del lines[1]
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(jl.LogError):
        jl.read(path)


def test_a_crash_tail_is_not_cached_as_verified(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a"))
    with path.open("ab") as handle:
        handle.write(b'{"event_id": "half')
    state = jl.read(path)
    assert state.dropped_tail is not None and len(state.events) == 1
    jl.append(path, _events("b"), state)  # overwrites the tail
    assert [e["event_id"] for e in jl.read(path).events] == ["a", "b"]


def test_a_crash_tail_after_a_known_prefix_is_dropped_and_errors_name_the_file_line(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    jl.append(path, _events("a", "b"))
    known = jl.read(path)
    with path.open("ab") as handle:
        handle.write(b'{"event_id": "half')
    state = jl.read(path)
    assert state.dropped_tail is not None and state.valid_bytes == known.total_bytes and len(state.events) == 2
    jl.append(path, _events("c"), state)
    assert [e["event_id"] for e in jl.read(path).events] == ["a", "b", "c"]
    with path.open("ab") as handle:
        handle.write(b"not json\n" + path.read_bytes().splitlines()[0] + b"\n")
    with pytest.raises(jl.LogError, match="line 4 "):
        jl.read(path)
