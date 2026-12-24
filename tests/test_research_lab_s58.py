"""S58 Fibonacci: Schwünge ohne Blick nach vorn, Ausstiege vorsichtig, Sperre ab 2025."""
from __future__ import annotations

import random
import zipfile
from pathlib import Path

import pytest

from src.research_lab.studies import s58

H = 3_600_000
S = s58.Swing(0, 100.0, 200.0)  # Aufwärtsschwung


def _bars(rows: list[tuple[float, float, float, float]]) -> list[s58.Bar]:
    return [s58.Bar(i * H, *r) for i, r in enumerate(rows)]


def _run(rows: list[tuple[float, float, float, float]], swing: s58.Swing = S, ratio: float = 0.6, funding: list = [], **kw):  # noqa: B006
    bars = _bars(rows)
    return s58.trade(swing, ratio, bars, [b.t for b in bars], funding, **kw)


def _walk(n: int, seed: int) -> list[s58.Bar]:
    rng, price, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = price
        path = [o := o * (1 + rng.gauss(0, 0.01)) for _ in range(4)]
        out.append(s58.Bar(i * H, price, max(price, *path), min(price, *path), path[-1]))
        price = path[-1]
    return out


def test_swings_never_change_when_later_bars_arrive() -> None:
    bars = _walk(1500, 1)
    full = s58.swings(bars, H)
    assert len(full) > 10 and {s.end > s.start for s in full} == {True, False}
    for cut in range(100, 1500, 50):
        assert s58.swings(bars[:cut], H) == [s for s in full if s.known <= bars[cut - 1].t + H]


def test_swing_ends_are_real_extremes_and_all_marks_are_still_ahead() -> None:
    bars = _walk(1500, 2)
    for s in s58.swings(bars, H):
        past = [b for b in bars if b.t < s.known]
        assert s.end in {b.h for b in past} | {b.l for b in past} and s.start in {b.h for b in past} | {b.l for b in past}
        assert abs(past[-1].c - s.end) < 0.5 * abs(s.end - s.start)


def test_target_stop_and_missed() -> None:
    win = _run([(180, 185, 170, 175), (150, 150, 139, 145), (150, 201, 150, 200)])
    assert isinstance(win, s58.Trade) and win.gross == pytest.approx(1.5) and win.cost == pytest.approx(0.0016 * 140 / 40)
    loss = _run([(150, 150, 139, 145), (145, 201, 99, 150)])  # beides in einer Kerze: Stop zählt
    assert isinstance(loss, s58.Trade) and loss.gross == -1 and loss.cost == pytest.approx(0.0018 * 140 / 40)
    gap = _run([(150, 150, 139, 145), (90, 95, 80, 90)])
    assert isinstance(gap, s58.Trade) and gap.gross == pytest.approx(-1.25)
    assert _run([(180, 201, 170, 200), (150, 150, 90, 95)]) == "missed"
    assert _run([(180, 185, 170, 175)]) == "open"
    assert _run([(150, 201, 139, 145)]) == "open"  # Ziel in der Einstiegskerze zählt nicht


def test_short_is_the_mirror_image() -> None:
    win = _run([(150, 161, 150, 155), (150, 150, 99, 100)], s58.Swing(0, 200.0, 100.0))
    assert isinstance(win, s58.Trade) and win.gross == pytest.approx(1.5)
    gap = _run([(150, 161, 150, 155), (210, 215, 205, 210)], s58.Swing(0, 200.0, 100.0), funding=[(H, 0.001)])
    assert isinstance(gap, s58.Trade) and gap.gross == pytest.approx(-1.25) and gap.funding == pytest.approx(-0.004)


def test_tiny_samples_cannot_help_another_test_through_holm() -> None:
    res = {"a": {"n": 3, "p": 0.0001}, "b": {"n": 100, "p": 0.015}, "c": {"n": 100, "p": 0.5}, "d": {"n": 100, "p": 0.6}}
    for s in res.values():
        s |= {"net": 1.0, "vs_other_marks": 1.0}
    s58.judge_train(res)
    assert not any(s["passed"] for s in res.values())
    res["b"]["p"] = 0.012
    s58.judge_train(res)
    assert [k for k, s in res.items() if s["passed"]] == ["b"]


def test_missing_funding_stops_the_run() -> None:
    bars = _walk(200, 3)
    fund = [(t * 8 * H, 0.0) for t in range(25)]
    assert s58.check_data(bars, fund) == 0
    with pytest.raises(SystemExit):
        s58.check_data(bars, fund[:-1])


def test_funding_only_while_open_and_stress_ignores_credits() -> None:
    rows = [(150, 150, 139, 145), (145, 150, 140, 145), (150, 201, 150, 200)]
    fund = [(0, 0.5), (H, 0.001), (2 * H, -0.002), (3 * H, 0.5)]
    assert _run(rows, funding=fund).funding == pytest.approx(-0.001 * 140 / 40)
    assert _run(rows, funding=fund, stress=True).funding == pytest.approx(0.001 * 140 / 40)


def test_files_from_2025_are_never_opened(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "BTCUSDT-1h-2024-12.zip", "w") as z:
        z.writestr("x.csv", "open_time,open,high,low,close\n5,1,3,0,2\n")
    (tmp_path / "BTCUSDT-1h-2025-01.zip").write_bytes(b"kein zip")
    assert s58.load_bars(tmp_path, 2 * s58.HOLDOUT) == [s58.Bar(5, 1, 3, 0, 2)]


def test_no_edge_is_reported_on_a_random_walk() -> None:
    data = {}
    for seed, sym in enumerate(s58.SYMBOLS):
        hours = _walk(20_000, seed + 10)
        four = [s58.Bar(g[0].t, g[0].o, max(b.h for b in g), min(b.l for b in g), g[-1].c) for g in (hours[i:i + 4] for i in range(0, 20_000, 4))]
        data[sym] = {"1h": hours, "times": [b.t for b in hours], "funding": [], "4h": s58.swings(four, 4 * H)}
    res = {str(r): s58.evaluate(data, "4h", r, 0, s58.TRAIN_END) for r in s58.FIB}
    s58.judge_train(res)
    assert all(s["n"] > 40 and abs(s["gross"]) < 0.4 and not s["passed"] for s in res.values())
