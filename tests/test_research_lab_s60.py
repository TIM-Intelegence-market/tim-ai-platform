"""S60: Verkaufswand und Gamma als reine Beobachtung."""
from __future__ import annotations

import gzip
import json

import pytest

from src.research_lab.studies import s60

T0 = 1_798_200_000_000 // s60.MIN * s60.MIN


def minutes(mids: list[float], walls: list[float] = (), step: int = 1) -> s60.Minutes:  # type: ignore[assignment]
    t = [T0 + i * step * s60.MIN for i in range(len(mids))]
    return s60.Minutes(t, list(mids), [[[w, T0 - 90 * s60.MIN, 300.0, 6.0] for w in walls] for _ in mids], [T0 - 90 * s60.MIN] * len(mids))


def gamma(m: s60.Minutes, call: float | None, extra: list[float] = ()) -> s60.Gamma:  # type: ignore[assignment]
    n = len(m.t)
    own = [call] if call else []
    return s60.Gamma(list(m.t), [own] * n, [[]] * n, [own + list(extra)] * n)


RISE = [49_560.0 + 10 * i for i in range(60)] + [50_150.0 - i for i in range(300)]  # von 49.560 an 50.000 heran


def groups(m: s60.Minutes, g: s60.Gamma, **kw: bool) -> list[tuple[str, float]]:
    return [(e["group"], e["center"]) for e in s60.episodes(m, g, 0, m.t[-1], **kw)]


def test_four_groups_are_told_apart():
    far = 60_000.0
    assert groups(m := minutes(RISE, [49_975]), gamma(m, 50_050))[0] == ("G04", 50_000)
    assert groups(m := minutes(RISE, [49_975]), gamma(m, far))[0] == ("G03", 50_000)
    assert groups(m := minutes(RISE, []), gamma(m, 50_050))[0] == ("G02", 50_050)
    assert groups(m := minutes(RISE, []), gamma(m, far))[0] == ("G01", 50_000)


def test_near_but_not_inside_the_span_is_no_clean_case():
    m = minutes(RISE, [49_975])
    assert ("G03", 50_000) not in groups(m, gamma(m, 60_000, [50_200]))  # 0,4 %: weder klar mit noch klar ohne


def test_one_case_per_move_and_no_case_without_approach():
    wiggle = RISE[:30] + [49_860, 49_800, 49_900, 49_800, 49_900] * 60
    m = minutes(wiggle, [49_975])
    assert len(groups(m, gamma(m, 60_000))) == 1
    flat = minutes([49_800.0, 49_900.0] * 50, [49_975])
    assert groups(flat, gamma(flat, 60_000)) == []


def test_a_gap_disarms_the_approach_and_voids_the_result():
    m = minutes(RISE, [49_975])
    m.t = [t + (20 * s60.MIN if i >= 15 else 0) for i, t in enumerate(m.t)]
    assert groups(m, gamma(m, 60_000)) == []
    m = minutes(RISE, [49_975])
    e = s60.episodes(m, gamma(m, 60_000), 0, m.t[-1])[0]
    m.t = [t + (20 * s60.MIN if i >= 100 else 0) for i, t in enumerate(m.t)]
    assert s60.measure(m, e, {})["r240"] is None


def test_zone_uses_only_what_was_known_the_minute_before():
    m = minutes(RISE, [])
    hit = next(i for i, x in enumerate(RISE) if x >= 50_000 * 0.997)
    m.walls[hit:] = [[[49_975, T0, 300.0, 6.0]]] * (len(RISE) - hit)  # Wand erst ab der Kontaktminute sichtbar
    assert groups(m, gamma(m, 60_000))[0][0] == "G01"


def test_gamma_keeps_working_for_two_hours_and_goes_stale():
    m = minutes(RISE, [49_975])
    hit = m.t[next(i for i, x in enumerate(RISE) if x >= 50_000 * 0.997)]
    jumped = s60.Gamma([hit - 100 * s60.MIN, hit - 5 * s60.MIN], [[50_000], [60_000]], [[], []], [[50_000], [60_000]])
    assert groups(m, jumped)[0][0] == "G04"
    old = s60.Gamma([hit - 30 * s60.MIN], [[50_000]], [[]], [[50_000]])
    assert groups(m, old) == []


def test_measures():
    m = minutes(RISE, [49_975])
    e = s60.episodes(m, gamma(m, 60_000), 0, m.t[-1])[0]
    start = e["t"] // (5 * s60.MIN) * 5 * s60.MIN
    assert "buy_btc" not in s60.measure(m, e, {start: [[50_000, 5.0, 1.0]]})  # Blöcke fehlen: unbekannt statt null
    flow = {start + k * 5 * s60.MIN: [[52_000, 0.0, 99.0]] for k in range(3)}
    flow[start] = [[50_000, 5.0, 1.0]]
    r = s60.measure(m, e, flow)
    assert r["r240"] == pytest.approx(1e4 * (m.mid[e["i"] + 240] / e_mid - 1)) if (e_mid := r["entry"]) else False
    assert (r["buy_btc"], r["sell_btc"], r["wall_btc"]) == (5.0, 1.0, 300.0)
    assert r["wall_age_min"] == pytest.approx((e["i"] - 1) + 90) and r["wall_left_min"] is None
    assert r["break_depth"] == pytest.approx(30.0) and r["max_drop"] == 0


def test_contrast_finds_a_planted_effect():
    rows = [{"group": g, "day": d, "r240": (d % 7 - 3) * 10 - (100 if g == "G04" else 0)} for d in range(40) for g in ("G04", "G03")]
    c = s60.contrast(rows, "G04", "G03")
    assert c["diff"] == pytest.approx(-100) and c["p"] < 0.01
    assert s60.contrast(rows, "G04", "G02") == {"diff": None}


def test_gamma_levels_move_to_the_perp_scale(tmp_path):
    m = minutes([49_950.0] * 3)
    f = tmp_path / "g.jsonl"
    stamp = s60.datetime.fromtimestamp((T0 + 30_000) / 1000, s60.timezone.utc).isoformat()
    f.write_text(json.dumps({"as_of": stamp, "spot": 50_000.0, "call_wall": 52_000.0, "oi_walls": {"calls": [[55_000, 1]]}}) + "\nkaputt\n")
    g = s60.load_gamma(f, m)
    assert g.gamma[0] == [pytest.approx(51_948)] and g.calls_oi[0] == [pytest.approx(54_945)]


def test_large_call_interest_counts_but_is_marked_apart():
    m = minutes(RISE, [49_975])
    n = len(m.t)
    g = s60.Gamma(list(m.t), [[60_000]] * n, [[50_050]] * n, [[60_000, 50_050]] * n)
    e = s60.episodes(m, g, 0, m.t[-1])[0]
    assert (e["group"], e["strict"]) == ("G04", False)
    assert s60.episodes(m, gamma(m, 50_050), 0, m.t[-1])[0]["strict"] is True


def test_result_stays_closed_until_enough_cases(tmp_path, monkeypatch):
    m = minutes(RISE, [49_975])
    monkeypatch.setattr(s60, "load_minutes", lambda _: m)
    monkeypatch.setattr(s60, "load_gamma", lambda *_: gamma(m, 50_050))
    monkeypatch.setattr(s60, "load_flow", lambda _: {})
    with pytest.raises(SystemExit, match="Noch nicht"):
        s60.main(["result", "--digest", "x", "--gamma", "x", "--flow", "x", "--out", str(tmp_path / "o")])
    assert not (tmp_path / "o").exists()


def test_digest_keeps_the_standing_wall_from_the_recording(tmp_path):
    asks = [[f"{50_010 + 50 * k}.00", "10" if k != 5 else "900"] for k in range(30)]
    bids = [[f"{49_990 - 50 * k}.00", "10"] for k in range(30)]
    rows = [{"kind": "snapshot", "recv_ms": T0, "msg": {"lastUpdateId": 1, "bids": bids, "asks": asks}}]
    rows += [{"kind": "depth", "recv_ms": T0 + k * s60.MIN, "msg": {"E": T0 + k * s60.MIN, "U": k + 1, "u": k + 1, "pu": k, "b": [], "a": []}}
             for k in range(45)]
    book = tmp_path / "BTCUSDT" / "2026-12-25.1.jsonl.gz"
    book.parent.mkdir()
    with gzip.open(book, "wt") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    s60.digest([book], tmp_path / "out")
    m = s60.load_minutes(tmp_path / "out")
    assert len(m.t) == 45 and m.mid[0] == 50_000
    assert m.walls[0] == [] and m.walls[-1] == [[50_250.0, T0, 900.0, 90.0]]
    assert m.since == [T0] * 45


def test_unknown_gamma_or_a_fresh_book_is_no_case():
    m = minutes(RISE, [])
    g = gamma(m, 60_000)
    g.gamma = [[]] * len(m.t)
    assert groups(m, g) == []
    m.since = [T0] * len(m.t)  # Buch erst seit Kurzem beobachtet: ob Wände stehen, ist noch nicht bekannt
    assert groups(m, gamma(m, 60_000)) == []


def test_flow_columns_and_archive(tmp_path):
    (tmp_path / "archive").mkdir()
    with gzip.open(tmp_path / "archive" / "perp-2026-12-25.json.gz", "wt") as f:
        json.dump({"rows": [[1_798_156_800, 50_000.0, 2.0, 7.0]]}, f)  # Speicher: erst Verkäufe, dann Käufe
    (tmp_path / "ETHUSDT").mkdir()
    with gzip.open(tmp_path / "ETHUSDT" / "perp-2026-12-26.json.gz", "wt") as f:
        json.dump({"rows": [[1_798_243_200, 2_000.0, 1.0, 1.0]]}, f)  # anderer Coin: darf nicht mitzählen
    assert s60.load_flow(tmp_path) == {1_798_156_800_000: [[50_000.0, 7.0, 2.0]]}


def test_cut_is_fixed_at_the_fortieth_valid_case():
    start = int(s60.START.timestamp() * 1000)
    rows = [{"group": "G04", "t": start + k, "r240": None if k == 3 else 1.0} for k in range(60)]
    part, ok = s60.cut(rows)
    assert ok and len(part) == 41
    late = [{**r, "t": int(s60.DEADLINE.timestamp() * 1000)} for r in rows]
    assert s60.cut(late) == ([], False)
