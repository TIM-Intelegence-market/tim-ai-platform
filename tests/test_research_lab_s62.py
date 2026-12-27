"""S62: Gamma-Vorzeichen gegen Schwankung, reine Beobachtung."""
from __future__ import annotations

import gzip
import io
import json
import math
import random
import zipfile
from datetime import datetime, timezone

import pytest

np = pytest.importorskip("numpy")

from src.research_lab import vol_4h
from src.research_lab.studies import s62

SLOT, DAY, MIN = s62.SLOT, s62.DAY, s62.MIN
T0 = s62.MONDAY + 2900 * s62.WEEK


def grid(*signs: int | None) -> list[tuple[int, int | None, bool]]:
    return [(T0 + i * SLOT, s, s is not None) for i, s in enumerate(signs)]


def quiet(n: int, start: int = T0, seed: int = 1) -> dict[int, tuple[float, float]]:
    rng = random.Random(seed)
    return {start + i * SLOT: (rng.gauss(0, 1), math.exp(rng.gauss(0, 0.5))) for i in range(n)}


def test_only_v2_lines_with_a_known_sign_count(tmp_path):
    def line(minute: int, **change: object) -> str:
        at = datetime(2026, 12, 28, 0, minute, tzinfo=timezone.utc).isoformat()
        return json.dumps({"schema": "tim_gamma_levels/2", "symbol": "BTCUSDT", "as_of": at, "regime": "NEGATIVE_GAMMA"} | change)

    f = tmp_path / "g.jsonl"
    f.write_text("\n".join([line(10, regime="UNKNOWN_GAMMA"), line(5, regime="POSITIVE_GAMMA"), line(0), line(15, schema="tim_gamma_levels/1"),
                            line(20, symbol="ETHUSDT"), line(25, regime=None), "kaputt", "null"]))
    assert [s for _, s in s62.load_signs(f)] == [1, 0, None, None]


def test_the_sign_is_older_than_the_start_and_fresh():
    signs = [(T0 - 16 * MIN, 1), (T0 + SLOT - 15 * MIN, 0), (T0 + SLOT, 1), (T0 + 2 * SLOT - MIN, None)]
    assert s62.sign_grid(signs, T0, T0 + 3 * SLOT) == [(T0, None, False), (T0 + SLOT, 0, True), (T0 + 2 * SLOT, None, True)]


def test_periods_need_every_bar():
    bars = {T0 + i * s62.BAR: (100.0 + i, 101.0 + i) for i in range(96)}
    del bars[T0 + SLOT + 7 * s62.BAR]
    p = s62.periods(bars)
    assert list(p) == [T0]
    steps = [100 * math.log((101 + i) / (100 + i)) for i in range(48)]
    assert p[T0] == (pytest.approx(100 * math.log(148 / 100)), pytest.approx(sum(x * x for x in steps)))


def test_the_forecast_is_the_one_of_s15():
    p = quiet(200)
    h = s62.forecasts(p)
    assert min(h) == T0 + s62.WARMUP * SLOT
    for n in (180, 199, 200):
        assert h[T0 + n * SLOT] == pytest.approx(vol_4h.forecast_variance([p[T0 + i * SLOT][0] for i in range(n)], "BTCUSDT"))


def test_nothing_after_the_start_enters_the_controls():
    p, t = quiet(260), T0 + 220 * SLOT
    y, x = s62.features(t, p, s62.forecasts(p), 50.0)
    later = p | {k: (v[0] + 3, v[1] * 9) for k, v in p.items() if k >= t}
    y2, x2 = s62.features(t, later, s62.forecasts(later), 50.0)
    assert x2 == x and y2 == pytest.approx(y + math.log(9))
    dvol = [(t - 121 * MIN, 40.0), (t - MIN, 50.0), (t, 99.0)]
    row = s62.cases([(t, 1, True)], p, dvol)[0]
    assert row["x"][2] == pytest.approx(math.log(50))
    assert s62.cases([(t, 1, True)], p, dvol[:1] + dvol[2:]) == []


def test_a_gap_in_the_week_before_drops_the_case():
    p, t = quiet(300), T0 + 220 * SLOT
    del p[t - 42 * SLOT]
    h = s62.forecasts(p)
    assert s62.features(t, p, h, 50.0) is None and s62.features(t + SLOT, p, h, 50.0) is not None
    del p[t + 5 * SLOT]
    assert s62.features(t + 5 * SLOT, p, h, 50.0) is None


def test_controls_name_hour_weekend_and_direction():
    p = {T0 + i * SLOT: (-1.0, 1.0) for i in range(300)}
    h = s62.forecasts(p)
    monday = T0 + 42 * 5 * SLOT
    _, x = s62.features(monday, p, h, 50.0)
    assert x[6:10] == [0.0, 6.0, 0.0, 18.0] and x[10:] == [0.0] * 6
    _, x = s62.features(monday + 5 * DAY + 2 * SLOT, p, h, 50.0)
    assert x[10:] == [0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    assert s62.features(monday + 5 * DAY - SLOT, p, h, 50.0)[1][-1] == 0.0


def test_phases_and_gaps():
    assert s62.runs(grid(1, 1, None, 1, 0, 0, 1)) == [(1, 3, 4), (0, 2, 2), (1, 1, 1)]
    assert s62.runs(grid(1, *[None] * 5, 1)) == [(1, 2, 7)]


def test_gaps_and_short_turns_do_not_add_phases():
    signs = [1] * 60 + [None] * 12 + [1] * 60 + [0] + [1] * 60
    rows = [{"t": t, "sign": s} for t, s, _ in grid(*signs * 6)]
    assert "unter 6 Phasen je Vorzeichen" in s62.shortfalls(grid(*signs * 6), rows)
    signs = ([1] * 60 + [0] * 6) * 6
    rows = [{"t": t, "sign": s} for t, s, _ in grid(*signs)]
    assert "unter 6 Phasen je Vorzeichen" not in s62.shortfalls(grid(*signs), rows)


LENGTHS = {"positiv": [12, 12], "negativ": [24, 24]}


@pytest.mark.parametrize("follow", [False, True])
def test_none_is_not_invented_and_the_controls_take_part_of_an_effect(follow):
    """Ein Unterschied, der tagelang anhält, steckt auch in der vergangenen Schwankung: gemessen wird nur, was darüber hinausgeht."""
    rng = np.random.default_rng(3)

    def found(effect: float) -> float:
        made = (s62.invented(rng, LENGTHS, follow, effect, 22)[0] for _ in range(30))
        return float(np.mean([s62.coefficient(rows, [r["sign"] for r in rows]) for rows in made]))

    assert found(0.0) == pytest.approx(0.0, abs=0.06)
    assert 0.15 < found(0.4) < 0.4


def test_bootstrap_matches_a_plain_loop():
    rows, _ = s62.invented(np.random.default_rng(4), LENGTHS, False, 0.0, 22)
    weeks: dict[int, list] = {}
    for r in rows:
        weeks.setdefault((r["t"] - s62.MONDAY) // s62.WEEK, []).append(r)
    blocks = [weeks[w] for w in sorted(weeks)]
    pick = np.random.default_rng(s62.SEED).multinomial(len(blocks), np.full(len(blocks), 1 / len(blocks)), 40)
    plain = []
    for draw in pick:
        some = [r for b, k in zip(blocks, draw) for _ in range(k) for r in b]
        plain.append(s62.coefficient(some, [r["sign"] for r in some]) or 0.0)
    assert s62.bootstrap_sd(rows, 40) == pytest.approx(np.std(plain), rel=1e-6)


def test_shifts_are_whole_weeks_and_never_the_real_series():
    rows, g = s62.invented(np.random.default_rng(5), LENGTHS, False, 0.0, 22)
    moved = s62.shifted(rows, g)
    assert len(moved) == 21
    signs = [s for _, s, _ in g]
    assert moved[0] == pytest.approx(s62.coefficient(rows, signs[-42:] + signs[:-42]))


def test_minimum_numbers():
    rows, g = s62.invented(np.random.default_rng(6), LENGTHS, False, 0.0, 22)
    assert s62.shortfalls(g, rows) == []
    assert s62.shortfalls(g[:42 * 19], rows[:42 * 19])[0].startswith("unter 20 volle Wochen")
    one = [(t, 1, True) for t, _, _ in g]
    assert len(s62.shortfalls(one, [r | {"sign": 1} for r in rows])) == 3
    assert s62.shortfalls(g, [r | {"sign": None if i % 4 == 0 else r["sign"]} for i, r in enumerate(rows)])[-1].startswith("über 20%")


def test_verdict():
    good = {"diff": 0.3, "t": 5.0, "sd": 0.06, "shifted": [0.1, 0.29]}
    assert s62.verdict(good, [], 4.0) == "BELEGT"
    assert s62.verdict(good, ["unter 20 volle Wochen"], 4.0) == "KEIN_URTEIL"
    for change in ({"diff": 0.19}, {"t": 3.9}, {"shifted": [0.31]}, {"diff": -0.3, "t": -5.0}):
        assert s62.verdict(good | change, [], 4.0) == "NICHT_BELEGT"


def test_weeks_run_from_monday_to_monday():
    assert s62.full_weeks(T0, T0 + 15 * DAY) == (T0, T0 + 14 * DAY)
    assert s62.full_weeks(T0 + 1, T0 + 14 * DAY) == (T0 + 7 * DAY, T0 + 14 * DAY)
    assert datetime.fromtimestamp(T0 / 1000, timezone.utc).weekday() == 0


def test_count_shows_signs_only_and_result_stays_shut(tmp_path):
    f = tmp_path / "g.jsonl"
    start = s62.V2_START.timestamp()
    f.write_text("".join(json.dumps({"schema": "tim_gamma_levels/2", "symbol": "BTCUSDT", "spot": 48_000 + k, "regime": "NEGATIVE_GAMMA",
                                     "as_of": datetime.fromtimestamp(start + 300 * k, timezone.utc).isoformat()}) + "\n" for k in range(600)))
    assert s62.main(["count", "--gamma", str(f), "--out", str(tmp_path / "c.json")]) == 0
    out = json.loads((tmp_path / "c.json").read_text())
    assert (out["all"]["negativ"], out["all"]["positiv"], out["all"]["unbekannt"]) == (12, 0, 0) and out["phases"]["negativ"] == [12]
    assert "48000" not in json.dumps(out)
    with pytest.raises(SystemExit, match="gibt es schon"):
        s62.main(["count", "--gamma", str(f), "--out", str(tmp_path / "c.json")])
    (tmp_path / "c.json").write_text(json.dumps(out | {"slots": 200}))
    with pytest.raises(SystemExit, match="kein Vergleich"):
        s62.main(["power", "--count", str(tmp_path / "c.json"), "--start", "2027-01-25", "--out", str(tmp_path / "p.json")])
    with pytest.raises(SystemExit):
        s62.main(["power", "--out", str(tmp_path / "p.json")])
    assert (s62.START, s62.CRITICAL, s62.CODE) == (None, None, None)
    with pytest.raises(SystemExit, match="nicht eingefroren"):
        s62.main(["result", "--gamma", str(f), "--dvol", "x", "--klines", "x", "--out", str(tmp_path / "r.json")])


def test_result_waits_for_the_day_and_for_unchanged_code(tmp_path, monkeypatch):
    monkeypatch.setattr(s62, "START", datetime(2027, 1, 25, tzinfo=timezone.utc))
    monkeypatch.setattr(s62, "CRITICAL", 4.0)
    monkeypatch.setattr(s62, "CODE", dict.fromkeys(s62.SOURCES, "alt"))
    call = ["result", "--gamma", "x", "--dvol", "x", "--klines", "x", "--out", str(tmp_path / "r.json")]
    monkeypatch.setattr(s62, "DEADLINE", datetime(2999, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(SystemExit, match="ab dem 30.06.2027"):
        s62.main(call)
    monkeypatch.setattr(s62, "DEADLINE", datetime(2020, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(SystemExit, match="geändert"):
        s62.main(call)


def test_recorded_dvol_and_archive_candles(tmp_path):
    rows = [{"kind": "dvol", "recv_ms": T0, "result": {"data": [[T0 - MIN, 1, 1, 1, 51.5], [T0 - 2 * MIN, 1, 1, 1, 40.0]]}},
            {"kind": "dvol", "recv_ms": T0 + 1, "result": {"data": []}},
            {"kind": "dvol", "recv_ms": T0 + 2, "result": {"data": [[T0 - 121 * MIN, 1, 1, 1, 60.0]]}}]
    (tmp_path / "2026-12-28.1.jsonl.gz").write_bytes(gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode()))
    assert s62.load_dvol(tmp_path) == [(T0, 51.5)]
    first = s62._ms(s62.HISTORY)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("k.csv", "".join(f"{t},100,102,99,101,5,{t + s62.BAR - 1},500,9,2,200,0\n" for t in (first - s62.BAR, first)))
    (tmp_path / "k.zip").write_bytes(buffer.getvalue())
    assert s62.load_bars([tmp_path / "k.zip"]) == {first: (100.0, 101.0)}


def test_evaluate_end_to_end(monkeypatch):
    rows = s62.invented(np.random.default_rng(8), LENGTHS, False, 0.0, 1)[1]
    assert len(rows) == 42
    monkeypatch.setattr(s62, "BOOT", 50)
    start = s62._ms(datetime(2027, 1, 25, tzinfo=timezone.utc))
    history = start - 200 * SLOT
    p = quiet(200 + 42 * 23, history)
    signs = [(start + i * SLOT - MIN, (i // 12) % 2) for i in range(42 * 23)]
    p = {t: (r, v * (2.0 if t >= start and ((t - start) // SLOT // 12) % 2 else 1.0)) for t, (r, v) in p.items()}
    dvol = [(t, 50.0 + (t // SLOT) % 7) for t, _ in signs]
    out = s62.evaluate(signs, dvol, p, start, 4.0)
    assert (out["slots"], out["missing"], out["verdict"]) == (42 * 22, [], "BELEGT")
    assert out["measure"]["diff"] == pytest.approx(math.log(2), abs=0.15)


def test_power_sets_the_strictest_limit():
    out = s62.power(LENGTHS, 0.05, 22, 3, draws=50)
    assert len(out["limits"]) == 12 and out["critical"] == max(s62.MIN_CRITICAL, *out["limits"].values())
    assert s62.MIN_CRITICAL == pytest.approx(2.4977, abs=1e-4)
    rare = s62.power({"positiv": [2], "negativ": [200]}, 0.0, 22, 2, draws=50)
    assert rare["no_verdict"]["frei_10_x1"] == 1.0 and rare["begin"] is False


@pytest.mark.parametrize("memory", [2, 40])
def test_invented_volatility_does_not_drift_and_keeps_the_phases(memory):
    rng = np.random.default_rng(9)
    early, late, spans = [], [], []
    for _ in range(40):
        rows, g = s62.invented(rng, LENGTHS, True, 0.0, 22, memory)
        level = [r["x"][3] for r in rows]
        early.append(np.mean(level[:200]))
        late.append(np.mean(level[-200:]))
        spans += [n for _, _, n in s62.runs(g)[1:-1]]
    assert np.mean(late) == pytest.approx(np.mean(early), abs=0.35)
    assert min(spans) >= 12 and np.mean(spans) < 40


def test_lost_days_have_no_sign():
    rows, g = s62.invented(np.random.default_rng(10), LENGTHS, False, 0.0, 22, gone=0.15)
    assert sum(s is None for _, s, _ in g) / len(g) == pytest.approx(0.15, abs=0.08)
    assert len(rows) == len(g)


def test_power_needs_a_monday_with_twenty_weeks_left(tmp_path):
    (tmp_path / "c.json").write_text(json.dumps({"phases": LENGTHS, "slots": 126, "all": {"unbekannt": 0, "fehlt": 0}, "code": s62.code_sums()}))
    good = json.loads((tmp_path / "c.json").read_text())
    for day in ("2027-01-26", "2027-02-15"):
        with pytest.raises(SystemExit, match="Montag"):
            s62.main(["power", "--count", str(tmp_path / "c.json"), "--start", day, "--out", str(tmp_path / "p.json")])
    for change in ({"slots": 125}, {"code": {}}):
        (tmp_path / "c.json").write_text(json.dumps(good | change))
        with pytest.raises(SystemExit, match="126 gezählte"):
            s62.main(["power", "--count", str(tmp_path / "c.json"), "--start", "2027-01-25", "--out", str(tmp_path / "p.json")])


def test_result_takes_perp_candles_only(tmp_path, monkeypatch):
    monkeypatch.setattr(s62, "START", datetime(2027, 1, 25, tzinfo=timezone.utc))
    monkeypatch.setattr(s62, "CRITICAL", 4.0)
    monkeypatch.setattr(s62, "CODE", s62.code_sums())
    monkeypatch.setattr(s62, "DEADLINE", datetime(2020, 1, 1, tzinfo=timezone.utc))
    with pytest.raises(SystemExit, match="falsche Kursdateien"):
        s62.main(["result", "--gamma", "x", "--dvol", "x", "--klines", "spot/BTCUSDT-5m-2027-01.zip", "--out", str(tmp_path / "r.json")])
