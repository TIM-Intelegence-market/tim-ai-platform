"""P39 (Leitung 08.12. 10:10): live with two lines (#481) a line that is only late (3 s, once 22 s behind) made gaps.
The other line's fresh updates were held 1 s, then written behind a gap row; the late line's missing updates came
after that and were dropped as copies. One gap row even had ``to_ms < from_ms``.

An update ahead of the chain now waits as long as another line is connected and has not reached its number yet (it
may still deliver the missing ones), up to ``HOLD_MAX_MS``. Without such a line the old ``HOLD_MS`` applies. A gap row
always has ``to_ms >= from_ms``. Held updates are capped per symbol. Explicit times, no real waiting.
"""
from __future__ import annotations

from src.research_lab.orderbook import binance


def upd(u: int, pu: int | None = None, symbol: str = "BTCUSDT") -> dict:
    pu = u - 1 if pu is None else pu
    return {"e": "depthUpdate", "E": u, "T": u, "s": symbol, "U": pu + 1, "u": u, "pu": pu, "b": [], "a": []}


class Sink:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def write(self, symbol: str, row: dict, now_ms: int) -> None:
        self.rows.append(row)

    def us(self) -> list[int]:
        return [r["msg"]["u"] for r in self.rows if r["kind"] == "depth"]

    def gaps(self) -> list[dict]:
        return [r for r in self.rows if r["kind"] == "gap"]


def _merge():
    sink = Sink()
    m = binance.ChainMerge(sink.write)
    m.line_up("A")
    m.line_up("B")
    return sink, m


def test_a_late_line_fills_the_hole_no_gap():                                                            # (a)
    """B carries the chain 3 s behind the exchange; A reconnected and runs ahead. B delivers everything later."""
    sink, m = _merge()
    t = 100_000
    for u in range(1, 11):                       # B alone (A is reconnecting)
        m.offer("B", upd(u), t)
        t += 100
    # A comes back on time and joins the stream at 40 (ahead of the chain); B goes on 3 s behind the exchange, so
    # its 11.. arrive later than A's 40.. (B's u reaches 40 at b_t + 2.9 s, about 5.9 s after A's 40)
    a_t, b_t = t + 2900, t + 3000
    events = [(a_t + 100 * i, "A", 40 + i) for i in range(60)] + [(b_t + 100 * i, "B", 11 + i) for i in range(89)]
    for when, line, u in sorted(events):
        m.offer(line, upd(u), when)
        m.expire(when)
    m.expire(b_t + 100 * 89 + 5_000)
    assert sink.gaps() == []
    assert sink.us() == list(range(1, 100))     # every update once, in chain order
    assert m.held_max_ms >= 2900                # A's first update waited about 3 s for B


def test_b_both_lines_lose_the_same_updates_is_one_gap():                                                  # (b)
    sink, m = _merge()
    for u in range(1, 11):
        m.offer("A", upd(u), 1000 + u)
        m.offer("B", upd(u), 1005 + u)
    m.offer("A", upd(20, pu=19), 3000)           # 11..19 lost on both lines
    m.offer("B", upd(20, pu=19), 3010)           # B reaches the held number without the missing ones
    m.offer("A", upd(21), 3100)
    m.offer("B", upd(21), 3110)
    m.expire(3900)
    assert sink.gaps() == []                     # not before the minimum hold
    m.expire(4000)
    assert len(sink.gaps()) == 1 and sink.us() == list(range(1, 11)) + [20, 21]
    assert m.gaps_by_reason == {"other_line_passed": 1}


def test_c_gap_row_never_ends_before_it_starts():                                                         # (c)
    """The live case of 07.12. 23:59: the late line wrote its last update after the held one had arrived."""
    sink, m = _merge()
    m.offer("B", upd(1), 1000)
    m.offer("A", upd(50, pu=49), 2000)           # A fresh, held
    m.offer("B", upd(2), 2500)                   # B still writes, later than the held update arrived
    m.offer("B", upd(3), 3100)
    m.line_down("B")                             # B's connection drops: 4..49 will not come
    m.expire(3200)
    gap = sink.gaps()[0]
    assert gap["to_ms"] >= gap["from_ms"] == 3100
    assert sink.us() == [1, 2, 3, 50]


def test_d_other_line_dead_gap_after_the_short_hold():                                                    # (d)
    sink, m = _merge()
    m.offer("A", upd(1), 1000)
    m.line_down("B")
    m.offer("A", upd(30, pu=29), 2000)
    m.expire(2999)
    assert sink.gaps() == []
    m.expire(3000)
    assert len(sink.gaps()) == 1 and m.gaps_by_reason == {"no_other_line": 1}


def test_d_other_line_alive_but_never_catching_up_gap_at_the_ceiling():                                   # (d)
    sink, m = _merge()
    m.offer("A", upd(1), 1000)
    m.offer("B", upd(1), 1001)
    m.offer("A", upd(30, pu=29), 2000)           # B stays connected but sends nothing more
    m.expire(2000 + binance.HOLD_MAX_MS - 1)
    assert sink.gaps() == []
    m.expire(2000 + binance.HOLD_MAX_MS)
    assert len(sink.gaps()) == 1 and m.gaps_by_reason == {"hold_max": 1}


def test_held_updates_are_capped():
    sink, m = _merge()
    m.offer("A", upd(1), 1000)
    m.offer("B", upd(1), 1001)
    for i in range(binance.MAX_HELD + 5):        # B connected and behind, so these would wait: the cap cuts in
        m.offer("A", upd(100 + i), 2000 + i)
        m.expire(2000 + i)
    assert m.held_count() <= binance.MAX_HELD
    assert m.gaps_by_reason.get("held_limit") == 1
    assert sink.us()[:2] == [1, 100]


def test_ceiling_is_reasoned_and_above_the_seen_lag():
    assert binance.HOLD_MS == 1000
    assert binance.HOLD_MAX_MS >= 22_300        # the late line ran up to 22.3 s behind before its gap (08.12. 00:21)
    assert binance.HOLD_MAX_MS <= 60_000        # never longer than a stall: a dead line is cut by its guard
