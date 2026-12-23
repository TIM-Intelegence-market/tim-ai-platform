"""Level-Übersicht (src/dashboard/level_overview.py): zones, range, readings and the shadow log of zone visits."""
from __future__ import annotations

from datetime import datetime, timedelta

from src.dashboard import level_overview as lo
from src.dashboard import zonen_urteil
from tests.test_analysis_summary import NOW, _trending_series


def line(label: str, price: float, weight: int = 1) -> dict:
    return {"label": label, "price": price, "weight": weight, "group": "x"}


def view(price: float, here: dict | None = None, as_of: str = "2026-11-12T12:00:00+00:00") -> dict:
    return {"as_of": as_of, "price": price, "pad": 50.0, "bias": "gemischt", "here": here}


def test_lines_close_together_become_one_zone_with_summed_weight():
    lines = [line("1D VAL", 100.0, 2), line("1W VWAP", 100.4, 3), line("1M POC", 100.9, 4), line("1D High", 110.0, 2)]
    out = lo.zones(lines, 105.0, tolerance=0.5)
    assert [(z["low"], z["high"], z["weight"]) for z in out] == [(100.0, 100.9, 9), (110.0, 110.0, 2)]
    assert out[0]["strength"] == "stark" and out[0]["side"] == "unter" and out[1]["strength"] == "schwach" and out[1]["side"] == "über"
    assert out[0]["labels"] == ["1D VAL", "1W VWAP", "1M POC"]


def test_same_label_counts_once_and_price_inside_a_zone_is_am_kurs():
    out = lo.zones([line("1D POC", 100.0, 2), line("1D POC", 100.1, 2)], 100.3, tolerance=0.5)
    assert out[0]["weight"] == 2 and out[0]["side"] == "am Kurs"


def test_absorption_marks_the_zone_it_was_seen_in():
    flow = {"levels": [{"price": 100.2, "absorption": True}, {"price": 110.0, "absorption": False}]}
    out = lo.zones([line("a", 100.0), line("b", 110.0)], 105.0, 0.5, flow)
    assert out[0]["absorption"] and not out[1]["absorption"]


def test_watch_prefers_the_nearest_zone_of_medium_weight_within_reach():
    weak, medium = {"weight": 1, "distance_pct": -0.5}, {"weight": lo.MEDIUM, "distance_pct": -2.0}
    far = {"weight": lo.STRONG, "distance_pct": -10.0}
    assert lo._watch([weak, medium]) is medium and lo._watch([weak]) is weak and lo._watch([]) is None
    assert lo._watch([weak, far]) is weak  # a strong zone 10 % away is no range edge: the nearest zone is watched


def test_reading_runs_from_edge_to_edge_with_the_stop_behind_the_zone():
    lower = {"low": 97.0, "high": 100.0}
    upper = {"low": 110.0, "high": 111.0}
    long = lo._reading("LONG", lower, upper, 1.0, "aufwärts")
    assert (long["entry"], long["stop"], long["target"], long["rr"], long["structure"]) == (100.0, 96.0, 110.0, 2.5, "mit der Struktur")
    assert not long["stop_widened"] and long["cost_r"] == 0.07 and long["rr_net"] == 2.27 and long["worth"]
    short = lo._reading("SHORT", upper, lower, 1.0, "aufwärts")
    assert (short["entry"], short["target"], short["structure"]) == (110.0, 100.0, "gegen die Struktur")
    assert lo._reading("LONG", None, upper, 1.0, "gemischt") is None


def test_a_tight_stop_is_widened_to_the_minimum_and_the_reading_says_when_it_does_not_pay():
    lower, upper = {"low": 99.9, "high": 100.0}, {"low": 103.0, "high": 104.0}
    long = lo._reading("LONG", lower, upper, 0.1, "gemischt")  # zone stop would be 0.2 %: eaten by the costs
    assert long["stop_widened"] and long["stop"] == 98.0 and long["stop_pct"] == 2.0
    assert long["rr"] == 1.5 and long["rr_net"] < lo.MIN_RR and not long["worth"]
    assert "auf Mindestweite gesetzt" in lo._reading_text(long, "Long") and "lohnt so nicht" in lo._reading_text(long, "Long")


def test_zone_width_never_falls_below_the_share_of_the_price():
    series = _trending_series()
    v = lo.build(series, NOW)
    assert v["tolerance"] >= round(lo.ZONE_PCT * v["price"], 2) - 0.01 and v["near"] <= v["zones"]


def test_build_uses_only_closed_candles_and_renders():
    series = _trending_series()
    now_view = lo.build(series, NOW)
    assert now_view and now_view["ruleset"] == lo.RULESET and now_view["lines"] > 0 and now_view["zones"] <= now_view["lines"]
    earlier = NOW - timedelta(hours=10)
    cut = {tf: [c for c in rows if datetime.fromisoformat(str(c["close_time"]).replace("Z", "+00:00")) <= earlier] for tf, rows in series.items()}
    past, same = lo.build(series, earlier), lo.build(cut, earlier)
    assert past["price"] == same["price"] and past["zones"] == same["zones"]  # candles closing after ``earlier`` change nothing
    assert past["price"] != now_view["price"]
    html = lo.render_de(now_view, None)
    assert "Level-Übersicht" in html and "keine Order" in html and "S22 bis S30" in html
    assert "Kurs" in lo.text(now_view) and lo.text(None) == "Level-Übersicht: keine Kerzen."
    assert "keine Level-Übersicht" in lo.render_de(None)


def test_track_opens_a_visit_and_closes_it_as_rejected_or_accepted():
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D VAL"], "weight": 3, "strength": "mittel", "absorption": True}
    state = lo.track(None, view(105.0))
    assert state["open"] == [] and state["last_price"] == 105.0
    state = lo.track(state, view(100.5, zone))  # came from above into the zone
    assert len(state["open"]) == 1 and state["open"][0]["from"] == "oben" and state["open"][0]["absorption"]
    state = lo.track(state, view(100.8, zone))  # still inside: no second visit
    assert len(state["open"]) == 1 and not state["visits"]
    rejected = lo.track(state, view(160.0))  # left above, where it came from
    assert rejected["visits"][-1]["outcome"] == "abgelehnt" and rejected["open"] == []
    accepted = lo.track(state, view(40.0))  # went through
    assert accepted["visits"][-1]["outcome"] == "akzeptiert"
    assert lo.summary(accepted) == {"open": 0, "closed": 1, "rejected": 0, "accepted": 1, "unreached": 0, "unchecked": 0}


def test_track_needs_to_know_the_side_the_price_came_from():
    zone = {"low": 100.0, "high": 101.0, "labels": ["x"], "weight": 1, "strength": "schwach"}
    assert lo.track(None, view(100.5, zone))["open"] == []  # first step ever: origin unknown


def test_update_writes_its_own_file_only(tmp_path):
    path = tmp_path / "watch.json"
    state = lo.update(path, _trending_series(), None, NOW)
    assert state["schema"] == lo.SCHEMA and lo.load(path)["ruleset"] == lo.RULESET
    # its own file plus the zone verdict next to it (paper only)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tim_lagebild.json", "tim_lsob_schatten.json", "tim_pullback_schatten.json", "tim_zonen_urteil.json", "watch.json"]
    assert lo.update(tmp_path / "none.json", {}, None, NOW) is None


def test_a_chain_of_lines_cannot_grow_into_one_endless_zone():
    lines = [line(f"l{i}", 100.0 + 0.4 * i) for i in range(10)]  # each within tolerance of the one before
    out = lo.zones(lines, 90.0, tolerance=0.5)
    assert len(out) > 1 and all(z["high"] - z["low"] <= lo.ZONE_MAX * 0.5 for z in out)


def test_every_zone_with_every_line_name_is_in_the_folded_list():
    view = lo.build(_trending_series(), NOW)
    html = lo.render_de(view, None)
    assert len(view["all"]) == view["zones"]
    assert [z["high"] for z in view["all"]] == sorted((z["high"] for z in view["all"]), reverse=True)
    assert f"Alle {view['zones']} Zonen mit allen Linien" in html
    for zone in view["all"]:
        for label in zone["labels"]:
            assert label in html  # nothing hides behind "+N weitere"


def test_reaction_counts_large_orders_and_delta_inside_the_zone_and_visit():
    start = "2026-12-07T15:00:00+00:00"
    t = 1796655600  # 2026-12-07T15:00:00Z
    trades = {"bubbles": {"2026-12-07": [[(t + 60) * 1000, 100.5, 30.0, -1], [(t + 120) * 1000, 100.2, 10.0, 1],
                                          [(t + 60) * 1000, 110.0, 99.0, -1], [(t - 60) * 1000, 100.5, 99.0, -1]]},
              "days": {"2026-12-07": [[t + 60, 100.5, 40.0, 5.0], [t + 60, 120.0, 99.0, 0.0]]}}
    r = lo.reaction(trades, 100.0, 101.0, start, "2026-12-07T15:10:00+00:00")
    assert r == {"kaeufe_gross_n": 1, "kaeufe_gross_btc": 10.0, "verkaeufe_gross_n": 1, "verkaeufe_gross_btc": 30.0,
                 "kaeufe_btc": 5.0, "verkaeufe_btc": 40.0, "delta_btc": -35.0}
    assert lo.reaction(None, 100.0, 101.0, start, start) is None
    assert lo.reaction({"bubbles": {}, "days": {}}, 100.0, 101.0, start, start) is None


def test_track_writes_the_reaction_on_closed_visits_and_survives_a_broken_store():
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D VAL"], "weight": 3, "strength": "mittel"}
    state = lo.track(lo.track(None, view(105.0)), view(100.5, zone))
    opened = state["open"][0]["opened_at"]
    t = int(datetime.fromisoformat(str(opened)).timestamp())
    day = datetime.fromisoformat(str(opened)).date().isoformat()
    store = {"bubbles": {day: [[t * 1000, 100.5, 20.0, -1]]}, "days": {}}
    closed = lo.track(state, view(160.0), trades=store)["visits"][-1]
    assert closed["orderflow"]["verkaeufe_gross_btc"] == 20.0
    broken = lo.track(state, view(160.0), trades={"bubbles": {day: "kaputt"}})["visits"][-1]
    assert "orderflow" not in broken and broken["outcome"] == "abgelehnt"


def test_reaction_counts_only_whole_footprint_buckets_inside_the_window():
    t = 1796655600
    trades = {"bucket_seconds": 300, "bubbles": {}, "days": {"2026-12-07": [[t, 100.5, 1.0, 0.0], [t + 600, 100.5, 7.0, 0.0]]}}
    r = lo.reaction(trades, 100.0, 101.0, "2026-12-07T16:00:00+01:00", "2026-12-07T15:12:00Z")  # offset start = 15:00 UTC
    assert r["verkaeufe_btc"] == 1.0  # the bucket from 15:10 runs past 15:12 and stays out


def _minute(at: datetime, close: float) -> dict:
    return {"open_time": (at - timedelta(minutes=1)).isoformat(), "high": close, "low": close, "close": close}


def test_the_price_is_the_newest_closed_minute_not_the_half_hour_close():
    series = dict(_trending_series())
    old = lo.build(series, NOW)
    fresh = old["price"] * 0.99
    series["1m"] = [_minute(NOW - timedelta(minutes=2), old["price"]), _minute(NOW, fresh),
                    _minute(NOW + timedelta(minutes=1), 1.0),  # closes after NOW: the future is not read
                    {"open_time": "kaputt", "close": 5}]
    v = lo.build(series, NOW)
    assert v["price"] == fresh and v["price_tf"] == "1m" and not v["price_stale"]
    assert datetime.fromisoformat(v["price_as_of"]) == NOW


def test_a_stale_price_is_named_and_neither_opens_nor_closes_a_visit():
    series = _trending_series()
    late = NOW + timedelta(minutes=20)  # no candle closed since: the last close is 20 minutes old
    v = lo.build(series, late)
    assert v["price_stale"] and v["price_tf"] != "1m"
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D VAL"], "weight": 3, "strength": "mittel"}
    state = lo.track(lo.track(None, view(105.0)), view(100.5, zone))
    stale = lo.track(state, {**view(160.0), "price_stale": True, "price_as_of": "2026-11-12T11:30:00+00:00"})
    assert stale["open"] == state["open"] and not stale["visits"] and stale["last_price"] == 100.5 and stale["price_stale"]
    opened = lo.track(lo.track(None, view(105.0)), {**view(100.5, zone), "price_stale": True})
    assert opened["open"] == [] and opened["last_price"] == 105.0
    assert lo.track(stale, view(160.0))["visits"][-1]["outcome"] == "abgelehnt"  # fresh again: the watch goes on


def test_trend_vermerk_aus_geschlossenen_kerzen():
    series = _trending_series()
    v = lo.build(series, NOW)
    t = lo._trend(series, v)
    assert set(t) == {"tag", "h4", "m5"} and all(x["richtung"] in ("AUF", "AB", "UNBEKANNT") for x in t.values())
    assert lo._trend({}, {"as_of": "kaputt"}) is None  # ein Fehler kostet nur den Vermerk


def test_a_visit_that_never_touched_the_zone_is_not_a_rejection():
    zone = {"low": 100.0, "high": 101.0, "labels": ["1D VAL"], "weight": 3, "strength": "mittel", "absorption": False}
    state = lo.track(lo.track(None, view(160.0)), view(101.5, zone))  # near the zone, not in it
    start = lo._time(state["open"][0]["opened_at"])

    def minutes(low: float, present=range(5)) -> list[dict]:
        return [{"open_time": (start + lo.timedelta(minutes=i)).isoformat(), "close_time": (start + lo.timedelta(minutes=i + 1)).isoformat(),
                 "open": 101.6, "high": 102.0, "low": low, "close": 101.8, "closed": True} for i in present]

    left = {**view(160.0), "as_of": (start + lo.timedelta(minutes=5)).isoformat()}
    assert lo.track(state, left, minutes=minutes(101.2))["visits"][-1]["outcome"] == "nicht erreicht"
    assert lo.summary(lo.track(state, left, minutes=minutes(101.2)))["unreached"] == 1
    assert lo.track(state, left, minutes=minutes(100.9))["visits"][-1]["outcome"] == "abgelehnt"  # a wick is enough
    assert lo.track(state, left, minutes=minutes(100.9))["visits"][-1]["geprueft"] is True
    known = {**left, "price_as_of": (start + lo.timedelta(minutes=3)).isoformat()}  # the close that showed the price outside
    assert lo.track(state, known, minutes=minutes(101.2, range(3)))["visits"][-1]["outcome"] == "nicht erreicht"
    for unproven in ([], minutes(101.2, [0, 2, 3, 4]), minutes(101.2, range(4))):  # a hole: the touch may be in it
        done = lo.track(state, left, minutes=unproven)
        assert done["visits"][-1]["outcome"] == "ungeprüft" and done["visits"][-1]["geprueft"] is False
        assert lo.summary(done)["rejected"] == 0 and lo.summary(done)["unchecked"] == 1
        assert zonen_urteil.urteil(done["visits"][-1]) is None  # no paper verdict from it either
    blind = lo.track(state, left)["visits"][-1]  # a caller without minutes: old outcome, not counted, no verdict
    assert blind["geprueft"] is False and zonen_urteil.urteil({**blind, "orderflow": {"verkaeufe_gross_btc": 9}}) is None


def test_a_wick_in_the_first_or_last_minute_proves_nothing():
    opened = lo._time("2026-12-22T10:00:30+00:00")
    visit = {"low": 100.0, "high": 101.0, "entry_price": 101.5, "opened_at": opened.isoformat(), "closed_at": (opened + timedelta(minutes=3)).isoformat()}
    left = opened + timedelta(minutes=3)

    def minutes(touch: int) -> list[dict]:
        first = opened.replace(second=0)
        return [{"open_time": (first + timedelta(minutes=i)).isoformat(), "close_time": (first + timedelta(minutes=i + 1)).isoformat(),
                 "open": 101.6, "high": 102.0, "low": 100.9 if i == touch else 101.2, "close": 101.8, "closed": True} for i in range(4)]

    assert lo._reached(visit, minutes(1), left) is True     # a minute wholly inside the visit
    assert lo._reached(visit, minutes(0), left) is None     # may be from the 30 s before the visit
    assert lo._reached(visit, minutes(3), left) is None     # may be from the 30 s after it
    assert lo._reached(visit, minutes(9), left) is False
