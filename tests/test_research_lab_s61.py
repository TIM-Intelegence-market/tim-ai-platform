"""S61: Gamma-Wände mit Kaufmauer und mit Tagesmarken, reine Beobachtung."""
from __future__ import annotations

import gzip
import json

import pytest

from src.research_lab.studies import s60, s61

MIN = s60.MIN
T0 = 1_798_200_000_000 // s61.DAY * s61.DAY + 6 * 60 * MIN
FALL = [50_450.0 - 10 * i for i in range(60)] + [49_860.0 + i for i in range(300)]  # von 50.450 an 50.000 heran, dann hoch
RISE = [49_560.0 + 10 * i for i in range(60)] + [50_150.0 - i for i in range(300)]


def minutes(mids: list[float], walls: list[float] = ()) -> s60.Minutes:  # type: ignore[assignment]
    return s60.Minutes([T0 + i * MIN for i in range(len(mids))], list(mids),
                       [[[w, T0 - 90 * MIN, 300.0, 6.0] for w in walls] for _ in mids], [T0 - 90 * MIN] * len(mids))


def levels(tmp_path, m: s60.Minutes, **row: object) -> dict[int, s60.Gamma]:
    base = {"call_wall": 60_000.0, "put_wall": 40_000.0, "oi_walls": {}} | row
    f = tmp_path / "g.jsonl"
    f.write_text("".join(json.dumps({"as_of": s60.datetime.fromtimestamp(t / 1000, s60.timezone.utc).isoformat(), "spot": x, **base}) + "\n"
                         for t, x in zip(m.t, m.mid)))
    return {side: s61.load_gamma(f, m, side) for side in (1, -1)}


def days(*marks: float) -> dict[int, tuple[float, float]]:
    """Sieben volle Vortage; der jüngste trägt die Marken, die anderen liegen weit weg."""
    d = T0 // s61.DAY
    return {d - k: (70_000.0, 30_000.0) for k in range(1, 8)} | ({d - 1: (max(marks), min(marks))} if marks else {})


def found(part: str, m: s60.Minutes, g: dict[int, s60.Gamma], d: dict[int, tuple[float, float]], **kw: object) -> list[tuple[int, str, float]]:
    return [(side, e["group"], round(e["center"] if side > 0 else s61.MIRROR / e["center"], 3))
            for _, side, e in s61.collect(part, m, g, d, 0, m.t[-1], **kw)]


def test_buy_wall_with_and_without_a_put_level(tmp_path):
    m = minutes(FALL, [49_975])
    assert found("h1", m, levels(tmp_path, m, put_wall=49_950.0), {})[0] == (-1, "G04", 50_000)
    assert found("h1", m, levels(tmp_path, m), {}) == [(-1, "G03", 50_000)]
    big = levels(tmp_path, m, oi_walls={"puts": [[49_950.0, 1.0]]})
    case = s61.collect("h1", m, big, {}, 0, m.t[-1])[0][2]
    assert (case["group"], case["strict"]) == ("G04", False)
    up = minutes(RISE, [49_975])
    assert found("h1", up, levels(tmp_path, up, put_wall=49_950.0), {}) == []  # Anlauf von unten ist die Sache von S60


def test_a_bounce_off_the_buy_wall_is_negative(tmp_path):
    m = minutes(FALL, [49_975])
    r = s61.measured(s61.collect("h1", m, levels(tmp_path, m, put_wall=49_950.0), {}, 0, m.t[-1]))[0]
    i = m.t.index(r["t"])
    assert r["r240"] == pytest.approx(1e4 * (m.mid[i] / m.mid[i + 240] - 1))
    assert (r["center"], r["entry"]) == (pytest.approx(50_000), pytest.approx(m.mid[i]))
    assert r["held"] == 1.0 and r["to_round_1000"] == pytest.approx(0)
    deep = minutes(FALL[:60] + [49_700.0] * 300, [49_975])
    r = s61.measured(s61.collect("h1", deep, levels(tmp_path, deep, put_wall=49_950.0), {}, 0, deep.t[-1]))[0]
    assert r["held"] == 0.0 and r["r240"] > 0 and r["break_depth"] == pytest.approx(1e4 * (50_000 / 49_700 - 1))


@pytest.mark.parametrize(("path", "side", "key"), [(RISE, 1, "call_wall"), (FALL, -1, "put_wall")])
def test_day_levels_split_the_option_levels(tmp_path, path, side, key):
    m = minutes(path)
    g = levels(tmp_path, m, **{key: 50_000.0})
    assert found("h2", m, g, days(50_100.0, 30_000.0))[0][:2] == (side, "mit")
    assert found("h2", m, g, days(50_200.0, 30_000.0))[0][:2] == (side, "unklar")
    assert found("h2", m, g, days())[0][:2] == (side, "ohne")


def test_day_levels_are_past_and_complete(tmp_path):
    m = minutes(RISE)
    g = levels(tmp_path, m, call_wall=50_000.0)
    today = T0 // s61.DAY
    assert found("h2", m, g, days() | {today: (50_000.0, 49_000.0)})[0][1] == "ohne"  # der laufende Tag zählt nicht
    missing = days()
    del missing[today - 4]
    assert found("h2", m, g, missing) == []  # ein unbekannter Tag: weder mit noch ohne
    flow = {d * s61.DAY + k * 5 * MIN: [[50_000.0 + k, 1.0, 1.0], [49_000.0 - k, 1.0, 1.0]] for d, n in ((1, 288), (2, 200)) for k in range(n)}
    assert s61.extremes(flow) == {1: (50_287.0, 48_713.0)}


def test_shifted_levels_stay_clear_of_real_ones(tmp_path):
    m = minutes(RISE)
    g = levels(tmp_path, m, call_wall=49_407.0)  # x 1,012 = 50.000
    d = days(50_100.0, 30_000.0)
    assert found("h2", m, g, d, shifts=(1.012,))[0][1] == "mit"
    near = levels(tmp_path, m, call_wall=49_407.0, gamma_flip=50_200.0)
    assert found("h2", m, near, d, shifts=(1.012,)) == []


def test_one_case_per_move(tmp_path):
    m = minutes(RISE[:30] + [49_860, 49_800, 49_900, 49_800, 49_900] * 40)
    g = levels(tmp_path, m, call_wall=50_000.0, main_call_wall=50_100.0)
    assert found("h2", m, g, days()) == [(1, "ohne", 50_000.0)]


def test_midnight_uses_the_day_of_the_state_before(tmp_path):
    m = minutes(RISE)
    hit = next(i for i, x in enumerate(RISE) if x >= 50_000 * 0.997)
    move = (T0 // s61.DAY + 1) * s61.DAY - m.t[hit]  # der Kontakt fällt genau auf Mitternacht
    m.t = [t + move for t in m.t]
    m.since = [t + move for t in m.since]
    g = levels(tmp_path, m, call_wall=50_000.0)
    d = days() | {T0 // s61.DAY: (50_000.0, 49_000.0)}  # erst mit Mitternacht abgeschlossen
    assert found("h2", m, g, d)[0][1] == "ohne"


def test_shifted_levels_share_one_pause(tmp_path):
    m = minutes(RISE)
    g = levels(tmp_path, m, call_wall=49_407.0, main_call_wall=49_213.0)  # x 1,012 und x 1,016 = 50.000
    assert len(found("h2", m, g, days(), shifts=(1.012, 1.016))) == 1


def test_a_different_mix_of_sides_is_no_effect():
    trend = {1: 50.0, -1: -50.0}
    rows = [{"group": g, "side": s, "day": d, "r240": trend[s] + d % 5 - 2} for g, s, n in
            (("mit", 1, 1), ("mit", -1, 3), ("ohne", 1, 3), ("ohne", -1, 1)) for d in range(40) for _ in range(n)]
    c = s61.contrast(rows, "mit", "ohne", (1, -1))
    assert c["diff"] == pytest.approx(0) and c["n"] == [160, 160] and c["smallest_cell"] == 40
    down = [{**r, "r240": r["r240"] - 60 * (r["group"] == "mit")} for r in rows]
    c = s61.contrast(down, "mit", "ohne", (1, -1))
    assert c["diff"] == pytest.approx(-60) and c["p"] < 0.001
    assert s61.contrast([r for r in rows if r["group"] == "mit"], "mit", "ohne", (1, -1))["diff"] is None
    one_side = s61.contrast([r for r in down if r["side"] == 1], "mit", "ohne", (1, -1))
    assert one_side["diff"] is None and s61.verdict("h2", True, one_side, one_side) == "KEIN_URTEIL"  # eine Seite fehlt ganz


def test_results_stay_closed(tmp_path, monkeypatch):
    m = minutes(RISE)
    g = levels(tmp_path, m, call_wall=50_000.0)
    with pytest.raises(SystemExit, match="Noch nicht"):
        s61.evaluate("h2", m, g, days())
    args = ["h2", "--digest", "x", "--gamma", "x", "--flow", "x", "--out", str(tmp_path / "o")]
    with pytest.raises(SystemExit, match="erst S60"):
        s61.main(args)
    (tmp_path / "count.json").write_text('{"phase": "count"}')
    with pytest.raises(SystemExit, match="erst S60"):
        s61.main([*args, "--s60", str(tmp_path / "count.json")])
    monkeypatch.setattr(s61, "START", s60.datetime.fromtimestamp(T0 / 1000, s60.timezone.utc))
    monkeypatch.setattr(s61, "TARGET", {"h1": ("G04", 1), "h2": ("mit", 1)})
    out = s61.evaluate("h2", m, g, days(50_100.0, 30_000.0))
    assert out["verdict"] == "KEIN_URTEIL" and out["table"]["mit"]["n"] == 1


@pytest.mark.parametrize(("check", "expected"), [(-80.0, "BELEGT"), (0.0, "BELEGT_OPTIONSMARKE_OFFEN")])
def test_full_run_to_a_verdict(monkeypatch, check, expected):
    """Tagesmarke wirkt; ob daneben gelegte Marken gleich gut abschneiden, entscheidet über den Beitrag der Options-Marke."""
    start = int(s61.START.timestamp() * 1000)

    def rows(value: dict[str, float]) -> list[dict[str, object]]:
        return [{"group": g, "side": side, "strict": None, "t": start + d * s61.DAY + k, "day": d, "r240": v + d % 7 - 3}
                for d in range(50) for k, (g, v) in enumerate(value.items()) for side in (1, -1)]

    monkeypatch.setattr(s61, "collect", lambda *a: a[6] if len(a) > 6 else (1.0,))
    monkeypatch.setattr(s61, "measured", lambda s: rows({"mit": -80.0, "ohne": 0.0}) if s == (1.0,) else rows({"mit": -80.0 - check, "ohne": 0.0}))
    m = s60.Minutes([start + 60 * s61.DAY], [50_000.0], [[]], [start])
    assert s61.evaluate("h2", m, {}, {})["verdict"] == expected


def test_minutes_of_s60_are_refused(tmp_path):
    (tmp_path / "2026-12-28.1.min.gz").touch()
    with pytest.raises(SystemExit, match="anderen Studie"):
        s61.only_bids(tmp_path)


def test_cut_is_fixed_at_the_target():
    start = int(s61.START.timestamp() * 1000)
    rows = [{"group": "mit", "t": start + k, "r240": None if k == 3 else 1.0} for k in range(100)]
    part, ok = s61.cut(rows, "h2")
    assert ok and len(part) == 81
    assert s61.cut([{**r, "t": int(s61.DEADLINE.timestamp() * 1000)} for r in rows], "h2") == ([], False)


def test_verdict_rules():
    good = {"diff": -50.0, "p": 0.01, "n": [80, 60], "smallest_cell": 20}
    assert s61.verdict("h2", True, good, good) == "BELEGT"
    for weak in ({"diff": -5.0}, {"p": 0.06}, {"n": [80, 39]}, {"diff": None, "p": None}):
        assert s61.verdict("h2", True, good, good | weak) == "BELEGT_OPTIONSMARKE_OFFEN"
    assert s61.verdict("h2", True, good | {"p": 0.04}, good) == s61.verdict("h2", True, good | {"diff": -20.0}, good) == "NICHT_BELEGT"
    for thin in ({"n": [80, 39]}, {"smallest_cell": 9}):
        assert s61.verdict("h2", True, good | thin, good) == "KEIN_URTEIL"
    assert s61.verdict("h2", False, good, good) == "KEIN_URTEIL"
    assert s61.verdict("h1", True, good, {"diff": -5.0, "n": [10, 60]}) == "BELEGT_GAMMA"
    assert s61.verdict("h1", True, good, {"diff": -5.0, "n": [9, 60]}) == "BELEGT_NUR_OPTIONSMARKE"
    assert s61.verdict("h1", True, good, {"diff": 5.0, "n": [20, 60]}) == "BELEGT_NUR_OPTIONSMARKE"


def test_digest_keeps_buy_walls(tmp_path):
    asks = [[f"{50_010 + 50 * k}.00", "10"] for k in range(30)]
    bids = [[f"{49_990 - 50 * k}.00", "10" if k != 5 else "900"] for k in range(30)]
    rows = [{"kind": "snapshot", "recv_ms": T0, "msg": {"lastUpdateId": 1, "bids": bids, "asks": asks}}]
    rows += [{"kind": "depth", "recv_ms": T0 + k * MIN, "msg": {"E": T0 + k * MIN, "U": k + 1, "u": k + 1, "pu": k, "b": [], "a": []}}
             for k in range(45)]
    book = tmp_path / "BTCUSDT" / "2026-12-28.1.jsonl.gz"
    book.parent.mkdir()
    with gzip.open(book, "wt") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    s61.digest([book], tmp_path / "out")
    m = s60.load_minutes(tmp_path / "out")
    assert m.walls[0] == [] and m.walls[-1] == [[49_700.0, T0, 900.0, 90.0]]
    assert s61.mirrored(m).walls[-1][0][0] == pytest.approx(s61.MIRROR / 49_725 - 25)


def test_count_shows_only_numbers(tmp_path, monkeypatch, capsys):
    m = minutes(RISE)
    monkeypatch.setattr(s60, "load_minutes", lambda _: m)
    monkeypatch.setattr(s60, "load_flow", lambda _: {})
    levels(tmp_path, m)
    out = tmp_path / "c.json"
    assert s61.main(["count", "--digest", "x", "--gamma", str(tmp_path / "g.jsonl"), "--flow", "x", "--out", str(out)]) == 0
    assert set(json.loads(out.read_text())) == {"study", "phase", "minutes", "from", "to", "thin_days", "days_without_marks", "h1", "h2"}
    capsys.readouterr()
    with pytest.raises(SystemExit, match="gibt es schon"):
        s61.main(["h1", "--digest", "x", "--gamma", "x", "--flow", "x", "--out", str(out)])
