"""Offline merge of two order book files (P42 part 2): ChainMerge's chain rule, a gap only where both sources fail."""
from __future__ import annotations

import gzip
import json

from src.research_lab.orderbook import book, merge
from src.research_lab.orderbook.__main__ import main


def row(t: int, u: int, pu: int, symbol: str = "BTCUSDT") -> dict:
    return {"kind": "depth", "recv_ms": t,
            "msg": {"e": "depthUpdate", "E": t, "T": t, "s": symbol, "U": pu, "u": u, "pu": pu, "b": [], "a": []}}


SNAP_ROW = {"kind": "snapshot", "recv_ms": 0,
            "msg": {"lastUpdateId": 100, "bids": [["99.0", "1"]], "asks": [["101.0", "1"]]}}
GAP_ROW = {"kind": "gap", "from_ms": 0, "to_ms": 1}


def merged(a: list[dict], b: list[dict], **kwargs) -> tuple[list[dict], dict]:
    out: list[dict] = []
    report = merge.merge_rows(a, b, out.append, **kwargs)
    return out, report


def us(out: list[dict]) -> list[int]:
    return [r["msg"]["u"] for r in out if r.get("kind") == "depth"]


def test_complementary_sources_close_the_hole():
    a = [row(1000, 105, 100), row(1100, 106, 105), row(3000, 110, 109)]
    b = [row(1200, 107, 106), row(1300, 108, 107), row(1400, 109, 108), row(3100, 110, 109)]
    out, report = merged(a, b)
    assert us(out) == [105, 106, 107, 108, 109, 110]
    assert report["merged"]["gaps"] == 0 and report["merged"]["written"] == 6
    assert report["merged"]["duplicates_dropped"] == 1          # 110 came from both
    assert report["source_a"]["own_breaks"] == 1                # A alone: 110 after 106
    assert report["source_b"]["own_breaks"] == 0


def test_a_hole_in_both_sources_stays_one_gap():
    a = [row(1000, 105, 100), row(1100, 106, 105), row(3000, 110, 109)]
    b = [row(1200, 107, 106), row(3100, 110, 109)]
    out, report = merged(a, b)
    assert report["merged"]["gaps"] == 1
    kinds = [r.get("kind") for r in out]
    assert "gap" in kinds and us(out) == [105, 106, 107, 110]
    assert report["merged"]["gap_rows"][0]["last_u"] == 107


def test_hold_gives_the_other_source_time():
    a = [row(1000, 105, 100)]
    b = [row(1500, 110, 109), row(1600, 109, 108), row(1700, 108, 107), row(1800, 107, 106), row(1900, 106, 105)]
    out, report = merged(a, b, hold_ms=1000)
    assert report["merged"]["gaps"] == 0 and us(out) == [105, 106, 107, 108, 109, 110]
    out0, report0 = merged(a, b, hold_ms=0)
    # hold 0: the gap is written at once; afterwards the same line's older updates are kept as repeats
    # (ChainMerge's documented rule - book.apply drops them itself).
    assert report0["merged"]["gaps"] == 1 and us(out0) == [105, 110, 109, 108, 107, 106]


def test_default_hold_is_a_minute():
    a = [row(1000, 105, 100)]
    b = [row(2000, 110, 109), row(7000, 106, 105), row(7100, 107, 106), row(7200, 108, 107), row(7300, 109, 108)]
    out, report = merged(a, b)                                   # default: MERGE_HOLD_MS = 60 s
    assert merge.MERGE_HOLD_MS == 60_000 and report["merged"]["gaps"] == 0
    assert us(out) == [105, 106, 107, 108, 109, 110]
    _, report1 = merged(a, b, hold_ms=1000)                      # the old default: the 5 s late source came too late
    assert report1["merged"]["gaps"] == 1


def test_snapshot_is_copied_and_input_gap_is_not():
    a = [SNAP_ROW, GAP_ROW, row(1000, 105, 100)]
    b = [row(1100, 106, 105)]
    out, report = merged(a, b)
    assert out[0] == SNAP_ROW
    assert all(r.get("kind") != "gap" for r in out)
    assert report["source_a"]["gap_rows"] == 1 and report["merged"]["gaps"] == 0


def test_merged_file_replays_where_one_source_breaks():
    a = [SNAP_ROW, row(1000, 105, 100), row(1100, 106, 105), row(3000, 110, 109)]
    b = [row(1200, 107, 106), row(1300, 108, 107), row(1400, 109, 108)]
    out, _ = merged(a, b)
    assert sum(1 for _ in book.replay(out)) == 6
    assert sum(1 for _ in book.replay(a)) == 2


def test_cut_tail_is_read_up_to_the_last_line(tmp_path):
    path = tmp_path / "cut.jsonl.gz"
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(r) for r in [row(1000, 105, 100), row(1100, 106, 105)]) + "\n")
    path.write_bytes(path.read_bytes()[:-8])   # no trailer: as after a hard kill
    problems: list[str] = []
    rows = list(merge.read_rows(path, problems))
    assert [r["msg"]["u"] for r in rows] == [105, 106]
    assert problems and "EOFError" in problems[0]


def test_cli_merge_writes_the_file(tmp_path, capsys):
    a, b, out = tmp_path / "a.jsonl", tmp_path / "b.jsonl", tmp_path / "out.jsonl"
    a.write_text("\n".join(json.dumps(r) for r in [row(1000, 105, 100), row(1100, 106, 105), row(3000, 110, 109)]) + "\n")
    b.write_text("\n".join(json.dumps(r) for r in [row(1200, 107, 106), row(1300, 108, 107),
                                                   row(1400, 109, 108)]) + "\n")
    assert main(["merge", "--a", str(a), "--b", str(b), "--out", str(out)]) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r["msg"]["u"] for r in rows if r["kind"] == "depth"] == [105, 106, 107, 108, 109, 110]
    report = json.loads(capsys.readouterr().out)
    assert report["merged"]["gaps"] == 0
