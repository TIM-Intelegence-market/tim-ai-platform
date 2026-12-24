"""Options gamma in TIM's analyses: Deribit snapshot, Control Center, chart group, orderflow context."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from src.dashboard import chart_live, gamma_data
from src.dashboard.app import DashboardServer, DashboardState
from src.dashboard.chart_live import KlineCache, build_live_chart
from src.dashboard.public_en import english_chart_model
from src.options_gamma import OptionQuote, build_gamma_snapshot, gex_at, parse_instrument
from src.options_gamma.snapshot import flip_nearest, max_pain, quotes_from_book_summary
from src.orderflow_scenario.positioning import GammaContext, interpret_gamma, parse_context
from tests.test_chart_live import NOW as CHART_NOW, fake_fetch

FIXTURE = Path(__file__).parent / "fixtures" / "options_gamma" / "deribit_book_summary_sample.json"
DATA = json.loads(FIXTURE.read_text())
AS_OF = datetime.fromisoformat(DATA["as_of"])
SPOT = DATA["index_price"]


def _snapshot(as_of: datetime = AS_OF) -> dict:
    return build_gamma_snapshot(DATA["result"], SPOT, as_of)


def _fake_deribit(calls: list | None = None):
    def fetch(method: str, params):
        if calls is not None:
            calls.append((method, dict(params)))
        if method == "get_book_summary_by_currency":
            assert params == {"currency": "BTC", "kind": "option"}
            # the real endpoint stamps every row; without a stamp the source time is unknown and nothing counts as fresh
            stamp = int(AS_OF.timestamp() * 1000)
            return {"jsonrpc": "2.0", "result": [{**row, "creation_timestamp": stamp} for row in DATA["result"]]}
        if method == "get_instruments":
            assert params == {"currency": "BTC", "kind": "option", "expired": "false"}
            return {"jsonrpc": "2.0", "result": [{"instrument_name": row["instrument_name"], "contract_size": 1.0,
                                                  "instrument_type": "reversed"} for row in DATA["result"]]}
        assert method == "get_index_price" and params == {"index_name": "btc_usd"}
        return {"jsonrpc": "2.0", "result": {"index_price": SPOT}}
    return fetch


# --- pure snapshot -------------------------------------------------------------------------------


@pytest.mark.parametrize("name,expected", [
    ("BTC-30OCT26-80000-C", ("BTC", datetime(2026, 10, 30, 8, tzinfo=timezone.utc), 80000.0, True)),
    ("BTC-5NOV26-75000-P", ("BTC", datetime(2026, 11, 5, 8, tzinfo=timezone.utc), 75000.0, False)),
    ("ETH-27NOV26-3500-C", ("ETH", datetime(2026, 11, 27, 8, tzinfo=timezone.utc), 3500.0, True)),
    ("XRP_USDC-30OCT26-2d5-P", None),
    ("BTC-PERPETUAL", None),
    ("BTC-30XYZ26-80000-C", None),
])
def test_parse_instrument(name, expected) -> None:
    if expected is None:
        with pytest.raises(ValueError):
            parse_instrument(name)
    else:
        assert parse_instrument(name) == expected


def test_quotes_skip_rows_without_open_interest_expired_and_foreign() -> None:
    rows = DATA["result"] + [{"instrument_name": "ETH-30OCT26-3500-C", "open_interest": 5, "mark_iv": 50},
                             {"instrument_name": "BTC-26OCT26-80000-C", "open_interest": 5, "mark_iv": 50},
                             {"instrument_name": "BTC-30OCT26-81000-C", "open_interest": 5, "mark_iv": None},
                             {"instrument_name": "nonsense", "open_interest": 5, "mark_iv": 50}]
    quotes, skipped = quotes_from_book_summary(rows, "BTC", AS_OF)
    assert len(quotes) == 20
    assert skipped == {"unparsed": 1, "other_currency": 1, "expired": 1, "no_open_interest": 4, "no_iv": 1}
    assert all(q.implied_vol < 1 for q in quotes)  # mark_iv is in percent


def test_snapshot_from_real_deribit_excerpt() -> None:
    snap = _snapshot()
    overall, main = snap["all_expiries"], snap["main_expiry"]
    assert snap["source"] == "DERIBIT_PUBLIC_OPTIONS_BOOK_SUMMARY" and snap["mode"] == "OBSERVE"
    assert overall["contracts"] == 20 and overall["regime"] == "POSITIVE_GAMMA"
    # Walls sit on their side of the price instead of both at the ATM strike.
    assert overall["call_wall"] >= SPOT and overall["put_wall"] <= SPOT
    assert overall["call_wall"] == 80000.0 and overall["put_wall"] == 78000.0
    assert SPOT * 0.85 < overall["gamma_flip"] < SPOT * 1.15
    # Main expiry: the Friday with by far the most open interest in the next seven days.
    assert main["expiry"] == "2026-10-30T08:00:00+00:00" and main["share_of_open_interest"] > 0.9
    move = snap["expected_move"]
    assert move["atm_iv"] == pytest.approx(0.3506)
    years = (datetime(2026, 10, 30, 8, tzinfo=timezone.utc) - AS_OF).total_seconds() / (365 * 86400)
    assert move["move"] == pytest.approx(SPOT * 0.3506 * math.sqrt(years), abs=0.01)
    assert move["low"] == pytest.approx(77385.24, abs=0.01) and move["high"] == pytest.approx(82360.22, abs=0.01)
    assert [item["key"] for item in snap["levels"]] == ["flip", "call_wall", "put_wall", "max_pain", "em_high", "em_low", "oi_call", "oi_put"]
    assert snap["analysis_input"]["gamma_flip"] == overall["gamma_flip"]
    assert snap["skipped"]["no_open_interest"] == 4
    # Max pain over all expiries mixes expiries and is not tradeable: it is labelled as such (P21-2-05).
    assert "max_pain" not in overall and overall["max_pain_mixed"] is not None
    assert snap["analysis_input"]["max_pain"] == main["max_pain"]
    assert len(snap["input_hash"]) == 64 and _snapshot()["input_hash"] == snap["input_hash"]


def test_flip_is_the_crossing_nearest_to_spot() -> None:
    expiry = AS_OF + timedelta(days=3)
    quotes = [OptionQuote(90.0, expiry, False, 100, 0.5), OptionQuote(100.0, expiry, True, 100, 0.5),
              OptionQuote(110.0, expiry, False, 100, 0.5)]
    flip = flip_nearest(quotes, 100.0, AS_OF)
    assert flip is not None
    assert gex_at(quotes, flip, AS_OF) == pytest.approx(0, abs=gex_at(quotes, 100.0, AS_OF) * 0.02)
    # Only calls: gamma is positive everywhere, so there is no flip.
    assert flip_nearest([quotes[1]], 100.0, AS_OF) is None
    assert flip_nearest([], 100.0, AS_OF) is None


def test_max_pain_minimises_holder_payout() -> None:
    expiry = AS_OF + timedelta(days=3)
    quotes = [OptionQuote(100.0, expiry, False, 10, 0.5), OptionQuote(100.0, expiry, True, 10, 0.5),
              OptionQuote(110.0, expiry, True, 1, 0.5), OptionQuote(90.0, expiry, False, 1, 0.5)]
    # Payout at 90: 100 (puts at 100); at 100: 0; at 110: 100 (calls at 100).
    assert max_pain(quotes) == 100.0
    assert max_pain([]) is None


def test_snapshot_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError):
        build_gamma_snapshot(DATA["result"], 0, AS_OF)
    with pytest.raises(ValueError):
        build_gamma_snapshot(DATA["result"], SPOT, AS_OF.replace(tzinfo=None))
    with pytest.raises(ValueError):
        build_gamma_snapshot([], SPOT, AS_OF)
    with pytest.raises(ValueError):  # everything expired
        build_gamma_snapshot(DATA["result"], SPOT, AS_OF + timedelta(days=10))


# --- Control Center ------------------------------------------------------------------------------


def test_refresh_stores_snapshot_and_reads_three_public_endpoints(tmp_path) -> None:
    state, calls = DashboardState(gamma_log_path=tmp_path / "gamma_levels.jsonl"), []
    snap = gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(calls), now=AS_OF)
    assert state.gamma["BTCUSDT"] is snap and snap["spot"] == SPOT
    assert [method for method, _ in calls] == ["get_book_summary_by_currency", "get_index_price", "get_instruments"]
    assert gamma_data.refresh(state, "SOLUSDT", fetch=_fake_deribit()) is None  # no options data for SOL
    assert gamma_data.DERIBIT_PUBLIC.startswith("https://www.deribit.com/api/v2/public")


def test_fetch_rejects_malformed_answers() -> None:
    with pytest.raises(ValueError):
        gamma_data.fetch_snapshot(fetch=lambda method, params: {"error": {"code": 10028}})
    with pytest.raises(ValueError):
        gamma_data.fetch_snapshot(fetch=lambda method, params: {"result": {"oops": 1}})

    def no_index(method, params):
        return {"result": DATA["result"]} if method == "get_book_summary_by_currency" else {"result": {"index_price": None}}

    with pytest.raises(ValueError):
        gamma_data.fetch_snapshot(fetch=no_index, now=AS_OF)


def test_prep_block_status_and_staleness() -> None:
    assert gamma_data.prep_block(None)["status"] == "MISSING"
    snap = _snapshot()
    fresh = gamma_data.prep_block(snap, AS_OF + timedelta(minutes=5))
    assert fresh["status"] == "OK" and fresh["age_seconds"] == 300
    assert fresh["levels"][0]["name"] == "Gamma Flip" and fresh["analysis_input"]["call_wall"] == 80000.0
    assert gamma_data.prep_block(snap, AS_OF + timedelta(minutes=21))["status"] == "STALE"
    drawings, notes = gamma_data.chart_drawings(snap, AS_OF + timedelta(minutes=21))
    assert drawings == [] and notes and "ausgeblendet" in notes[0]


def test_chart_draws_gamma_group_with_own_colours_also_in_the_public_view() -> None:
    snap = _snapshot(as_of=CHART_NOW - timedelta(minutes=3))
    # The flip has stood at this price for six hours, every other level is new with this snapshot.
    snap["level_since"] = {"flip": {"since": (CHART_NOW - timedelta(hours=6)).isoformat(), "price": 0.0}}
    model = build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma={"BTCUSDT": snap})
    gamma = [d for d in model["drawings"] if d["group"] == "gamma"]
    assert {d["label"] for d in gamma} >= {"Opt Gamma Flip", "Opt Call Gamma Wall", "Opt Put Gamma Wall", "Opt Call-OI-Wand", "Opt Put-OI-Wand"}
    # No line reaches back before its level existed: a new level is one candle long, not a day.
    wall = next(d for d in gamma if d["name"] == "Call Gamma Wall")
    assert wall["bars"] == 1 and wall["start"] == snap["as_of"] and "wandert mit dem Preis" in wall["note"]
    assert next(d for d in gamma if d["name"] == "Gamma Flip")["bars"] == 11  # from the first candle that opened after the level began
    flip = next(d for d in gamma if d["name"] == "Gamma Flip")
    assert flip["color"] == gamma_data.LEVEL_STYLE["flip"][0] and flip["p1"] == flip["p2"] == flip["price"]
    assert flip["t2"] == model["candles"][-1]["time"] and flip["bars"] > 1
    assert "gamma" in model["groups"] and "gamma" in model["default_groups"]
    # Other symbols carry no gamma.
    eth = build_live_chart("ETHUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma={"BTCUSDT": snap})
    assert not any(d["group"] == "gamma" for d in eth["drawings"])
    # The public English view shows gamma too, with English labels and notes (Uzi 27.10.2026).
    public = english_chart_model(model)
    assert public["groups"]["gamma"] == "Options gamma (Deribit)" and "gamma" in public["default_groups"]
    public_gamma = [d for d in public["drawings"] if d["group"] == "gamma"]
    labels = {d["label"] for d in public_gamma}
    assert {"Opt Gamma Flip", "Opt Call Gamma Wall", "Opt Put Gamma Wall", "Opt Most open calls", "Opt Most open puts"} <= labels
    assert any(label.startswith("Opt EM high ") for label in labels) and any(label.startswith("Opt EM low ") for label in labels)
    for d in public_gamma:
        assert not re.search(r"[äöüß]|hoch|tief|Händler|Verfall|Wand|Bestand|wandert", f"{d['name']} {d['label']} {d['note']}"), d
    stale_note = gamma_data.chart_drawings(snap, CHART_NOW + timedelta(hours=1))[1][0]
    assert english_chart_model({"notes": [stale_note]})["notes"] == ["Gamma: Deribit data is 63 min old, levels hidden."]


def test_server_serves_gamma_and_adds_it_to_prep(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(chart_live, "CACHE", KlineCache(fake_fetch()))
    state = DashboardState(gamma_log_path=tmp_path / "gamma_levels.jsonl")
    server = DashboardServer(state, port=0)
    server.start()
    port = server.server.server_address[1]
    try:
        with pytest.raises(HTTPError) as missing:
            urlopen(f"http://127.0.0.1:{port}/api/gamma", timeout=5)
        assert missing.value.code == 404
        with urlopen(f"http://127.0.0.1:{port}/api/prep", timeout=10) as response:
            assert json.loads(response.read())["gamma"]["status"] == "MISSING"
        gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF)
        with state.lock:  # the fixture's expiries lie in the past later on: only the age is made current
            current = datetime.now(timezone.utc).isoformat()
            state.gamma["BTCUSDT"] = {**state.gamma["BTCUSDT"], "as_of": current, "source_as_of": current, "source_as_of_newest": current}
        with urlopen(f"http://127.0.0.1:{port}/api/gamma?symbol=BTCUSDT", timeout=5) as response:
            body = json.loads(response.read())
        assert body["stale"] is False and body["all_expiries"]["call_wall"] == 80000.0
        with urlopen(f"http://127.0.0.1:{port}/api/prep", timeout=10) as response:
            prep = json.loads(response.read())["gamma"]
        assert prep["status"] == "OK" and prep["analysis_input"]["put_wall"] == 78000.0
    finally:
        server.stop()


# --- orderflow analysis context ----------------------------------------------------------------


def test_parse_context_reads_gamma_and_rejects_nonsense() -> None:
    parsed = parse_context({"gamma": _snapshot()["analysis_input"]})
    assert isinstance(parsed.gamma, GammaContext) and parsed.rejected == []
    assert parsed.gamma.call_wall == Decimal("80000.0") and parsed.gamma.as_of == AS_OF
    bad = parse_context({"gamma": {"gamma_flip": -5, "call_wall": 70000, "put_wall": 80000}})
    assert bad.gamma is None and any(item.startswith("gamma.gamma_flip") for item in bad.rejected)
    assert any(item.startswith("gamma:call_wall") for item in bad.rejected)
    assert parse_context({"gamma": "high"}).rejected == ["gamma:not_an_object"]
    assert parse_context({}).gamma is None


def test_interpret_gamma_reads_location_without_score() -> None:
    gamma = parse_context({"gamma": _snapshot()["analysis_input"]}).gamma
    above, summary = interpret_gamma(gamma, Decimal("80500"))
    texts = [s.text for s in above]
    assert summary["price_vs_flip"] == "ABOVE_FLIP" and summary["regime"] == "POSITIVE_GAMMA"
    assert "model_gex_positive_at_price_hedging_may_dampen_moves_if_assumption_holds" in texts
    assert summary["expected_move_location"] == "INSIDE_EXPECTED_MOVE"
    assert all(s.kind.value != "CONFIRMATION" for s in above)
    below, summary = interpret_gamma(gamma, Decimal("76000"))
    assert summary["price_vs_flip"] == "BELOW_FLIP" and summary["expected_move_location"] == "OUTSIDE_EXPECTED_MOVE"
    assert "model_gex_negative_at_price_hedging_may_amplify_moves_if_assumption_holds" in [s.text for s in below]
    at, summary = interpret_gamma(gamma, Decimal(str(gamma.gamma_flip)))
    assert summary["price_vs_flip"] == "AT_FLIP"
    assert interpret_gamma(None, Decimal("80000")) == ((), {})


def test_pipeline_carries_gamma_into_the_analysis_output() -> None:
    from src.orderflow_scenario.adapters.generic import GenericOrderflowAdapter
    from src.orderflow_scenario.cli import _pipeline_inputs
    from src.orderflow_scenario.engines.pipeline import Pipeline

    base = {"symbol": "BTCUSDT", "venue": "BINANCE", "market_type": "FUTURES", "timeframe": "30m", "price_now": 80500,
            "candles": [{"open_time": "2026-10-27T10:00:00+00:00", "timeframe": "30m", "open": 80300, "high": 80600,
                         "low": 80200, "close": 80500, "volume": 10, "closed": True}]}
    with_gamma = dict(base, gamma=_snapshot()["analysis_input"])
    outputs = []
    for data in (base, with_gamma):
        inputs = _pipeline_inputs(GenericOrderflowAdapter(), data, observed_at=datetime(2026, 10, 27, 11, tzinfo=timezone.utc))
        outputs.append(Pipeline().run(inputs).to_dict())
    plain, gamma = outputs
    assert plain["orderflow"]["gamma"] == {}
    assert gamma["orderflow"]["gamma"]["price_vs_flip"] == "ABOVE_FLIP"
    # Context only: decision and confidence do not move.
    assert gamma["decision"]["status"] == plain["decision"]["status"]
    assert gamma["orderflow"]["confidence"] == plain["orderflow"]["confidence"]


def test_refresh_appends_one_level_line_per_snapshot(tmp_path) -> None:
    """Deribit keeps no history of walls and flip: TIM logs them itself for later studies (Uzi 04.11.2026)."""
    path = tmp_path / "options" / "gamma_levels.jsonl"
    state = DashboardState(gamma_log_path=path)
    snap = gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF)
    gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF)  # same snapshot time: written once
    gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF + timedelta(minutes=5))
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2 and lines[0]["as_of"] == snap["as_of"] and lines[0]["symbol"] == "BTCUSDT"
    assert lines[0]["call_wall"] == snap["all_expiries"]["call_wall"] and lines[0]["put_wall"] == snap["all_expiries"]["put_wall"]
    assert {"gamma_flip", "regime", "max_pain", "main_call_wall", "oi_walls"} <= set(lines[0])
    assert gamma_data.refresh(DashboardState(gamma_log_path=None), "BTCUSDT", fetch=_fake_deribit(), now=AS_OF)  # no log: still works


def test_oi_walls_are_levels_of_their_own() -> None:
    snap = _snapshot()
    levels = {item["key"]: item for item in snap["levels"]}
    walls = snap["all_expiries"]["oi_walls"]
    assert levels["oi_call"]["price"] == walls["calls"][0][0] >= SPOT and levels["oi_put"]["price"] == walls["puts"][0][0] <= SPOT
    assert levels["oi_call"]["name"] == "Call-OI-Wand" and "größter offener Call-Bestand über dem Preis" in levels["oi_call"]["note"]
    assert levels["oi_put"]["note"].endswith(f"({walls['puts'][0][1]:.0f} BTC)")
    assert snap["levels"][0]["key"] == "flip" and {"oi_call", "oi_put"} <= set(gamma_data.LEVEL_STYLE)


def test_level_since_is_kept_while_the_price_stands_and_reset_when_it_moves(tmp_path) -> None:
    state = DashboardState(gamma_log_path=None)
    first = gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF)
    assert set(first["level_since"]) == {item["key"] for item in first["levels"]}
    assert {entry["since"] for entry in first["level_since"].values()} == {AS_OF.isoformat()}
    later = AS_OF + timedelta(minutes=5)
    second = gamma_data.refresh(state, "BTCUSDT", fetch=_fake_deribit(), now=later)
    since = {key: entry["since"] for key, entry in second["level_since"].items()}
    assert since["call_wall"] == since["oi_put"] == since["flip"] == AS_OF.isoformat()
    # A level that left its anchor by more than 0.25 % starts anew; slow drift is measured against the anchor.
    third = {**second, "as_of": (later + timedelta(minutes=5)).isoformat(),
             "levels": [{**item, "price": item["price"] * (1.004 if item["key"] == "put_wall" else 1.002)} for item in second["levels"]]}
    moved = gamma_data.level_since(third, second)
    assert moved["put_wall"] == {"since": third["as_of"], "price": third["levels"][2]["price"],
                                 "current": third["levels"][2]["price"], "current_since": third["as_of"]}
    assert {k: moved["call_wall"][k] for k in ("since", "price")} == {k: second["level_since"]["call_wall"][k] for k in ("since", "price")}
    assert moved["call_wall"]["current_since"] == third["as_of"]   # the start is kept, the very price is from now
    fourth = {**third, "as_of": (later + timedelta(minutes=10)).isoformat(),
              "levels": [{**item, "price": item["price"] * 1.002} for item in third["levels"]]}
    assert gamma_data.level_since(fourth, {**third, "level_since": moved})["call_wall"]["since"] == fourth["as_of"]
    # The chart starts each line at that moment, and at the snapshot time when nothing is known.
    drawings, _ = gamma_data.chart_drawings(second, later)
    assert {d["start"] for d in drawings if d["name"] in ("Call Gamma Wall", "Put-OI-Wand")} == {AS_OF.isoformat()}
    assert all(d["start"] == first["as_of"] for d in gamma_data.chart_drawings(_snapshot(), AS_OF)[0])


def test_level_starts_survive_a_restart_through_the_level_log(tmp_path) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    old = DashboardState(gamma_log_path=path)
    for minutes in (0, 5, 10):
        gamma_data.refresh(old, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF + timedelta(minutes=minutes))
    lines = path.read_text().splitlines()
    record = json.loads(lines[1])
    record["put_wall"] += 1000  # the put wall stood elsewhere at minute 5
    path.write_text("\n".join([lines[0], json.dumps(record), lines[2]]) + "\n")
    fresh = DashboardState(gamma_log_path=path)  # restart: no snapshot in memory
    snap = gamma_data.refresh(fresh, "BTCUSDT", fetch=_fake_deribit(), now=AS_OF + timedelta(minutes=15))
    since = {key: entry["since"] for key, entry in snap["level_since"].items()}
    assert since["call_wall"] == since["oi_call"] == since["flip"] == since["max_pain"] == AS_OF.isoformat()
    assert since["put_wall"] == (AS_OF + timedelta(minutes=10)).isoformat()
    assert since["em_high"] == snap["as_of"]  # not in the log
    # A gap in the log longer than the stale limit ends the walk back; a broken log gives no starts.
    late = gamma_data.refresh(DashboardState(gamma_log_path=path), "BTCUSDT", fetch=_fake_deribit(), now=AS_OF + timedelta(hours=2))
    assert late["level_since"] == {}  # the data was two hours old on arrival: nothing was observed, no start is kept
    assert gamma_data.since_from_log(snap, "BTCUSDT", tmp_path / "missing.jsonl") == {}


def test_chart_note_names_gamma_state():
    snap = _snapshot()
    note = gamma_data.state_note(snap)
    assert note and note.startswith("Gamma-Zustand: ") and "Schätzung" in note
    assert any(n == note for n in gamma_data.chart_drawings(snap, AS_OF)[1])
    assert gamma_data.level_record(snap, "BTCUSDT")["price_vs_flip"] == snap["all_expiries"]["price_vs_flip"]


def test_chart_model_carries_the_gamma_snapshot_time() -> None:
    """P18: the chart model names the as_of of the gamma snapshot behind its lines (P14 rows 16-18)."""
    snap = _snapshot(as_of=CHART_NOW - timedelta(minutes=3))
    model = build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma={"BTCUSDT": snap})
    assert model["gamma_as_of"] == snap["as_of"] == (CHART_NOW - timedelta(minutes=3)).isoformat()
    assert english_chart_model(model)["gamma_as_of"] == snap["as_of"]  # the public view keeps it
    # Stale: no lines, but the time stays visible, so the age can still be checked.
    old = build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW,
                           gamma={"BTCUSDT": _snapshot(as_of=CHART_NOW - timedelta(hours=1))})
    assert not any(d["group"] == "gamma" for d in old["drawings"])
    assert old["gamma_as_of"] == (CHART_NOW - timedelta(hours=1)).isoformat()
    # No snapshot (or none for this symbol): honest None, nothing invented.
    for gamma in (None, {}, {"BTCUSDT": None}):
        assert build_live_chart("BTCUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma=gamma)["gamma_as_of"] is None
    eth = build_live_chart("ETHUSDT", "30m", None, cache=KlineCache(fake_fetch()), now=CHART_NOW, gamma={"BTCUSDT": snap})
    assert eth["gamma_as_of"] is None


# P21-2-04: a valid JSON line that is not an object (null, array, number, string) at the end of the level log
# is ignored: the append still writes, and the restart read skips such lines.
@pytest.mark.parametrize("last", ["null", "[1, 2]", "42", '"text"'])
def test_level_log_ignores_a_json_non_object_at_the_end(tmp_path, last) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    snap = _snapshot()
    path.write_text(last + "\n", encoding="utf-8")
    assert gamma_data.append_level_log(snap, "BTCUSDT", path) is True
    assert gamma_data.append_level_log(snap, "BTCUSDT", path) is False  # same as_of: written once
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == last and json.loads(lines[1])["as_of"] == snap["as_of"] and len(lines) == 2
    path.write_text(last + "\n" + lines[1] + "\n" + last + "\n", encoding="utf-8")
    later = _snapshot(AS_OF + timedelta(minutes=5))
    assert isinstance(gamma_data.since_from_log(later, "BTCUSDT", path), dict)


# P31-K2 (critique of B10): the end of the level log after an interrupted write, and a last line longer than the
# 4096-byte tail. Records are ~490 bytes today (fixed fields, oi_walls capped at 3 per side); the long line is a
# guard, the cut line is what a crash during a write leaves behind.
def _line(snapshot: dict, **extra) -> str:
    return json.dumps({**gamma_data.level_record(snapshot, "BTCUSDT"), **extra}, sort_keys=True)


def test_level_log_append_after_a_line_without_line_end_keeps_both_records(tmp_path) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    earlier, later = _snapshot(), _snapshot(AS_OF + timedelta(minutes=5))
    path.write_text(_line(earlier), encoding="utf-8")                    # complete record, but no line end
    assert gamma_data.append_level_log(later, "BTCUSDT", path) is True
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [r["as_of"] for r in records] == [earlier["as_of"], later["as_of"]]


def test_level_log_append_after_a_cut_last_line(tmp_path) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    earlier, later = _snapshot(), _snapshot(AS_OF + timedelta(minutes=5))
    path.write_text(_line(earlier) + "\n" + _line(later)[:120], encoding="utf-8")   # crash in the middle of a write
    assert gamma_data.append_level_log(later, "BTCUSDT", path) is True
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3 and json.loads(lines[-1])["as_of"] == later["as_of"]    # new record on its own line
    assert gamma_data.append_level_log(later, "BTCUSDT", path) is False             # and not written twice
    assert gamma_data.append_level_log(earlier, "BTCUSDT", path) is True            # older as_of: not the last one


def test_level_log_cut_line_after_the_same_record_is_no_reason_to_duplicate(tmp_path) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    snap = _snapshot()
    path.write_text(_line(snap) + "\n" + '{"as_of": "20', encoding="utf-8")
    assert gamma_data.append_level_log(snap, "BTCUSDT", path) is False             # last valid record is this one


def test_level_log_long_last_line_with_the_same_as_of_is_not_duplicated(tmp_path) -> None:
    path = tmp_path / "gamma_levels.jsonl"
    snap = _snapshot()
    path.write_text(_line(_snapshot(AS_OF - timedelta(minutes=5))) + "\n" + _line(snap, note="x" * 10_000) + "\n",
                    encoding="utf-8")
    assert len(path.read_bytes().splitlines()[-1]) > 4096
    assert gamma_data.append_level_log(snap, "BTCUSDT", path) is False
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_snapshot_carries_gex_per_strike_for_the_chart_profile() -> None:
    snapshot = _snapshot()
    rows = snapshot["gex_profile"]["strikes"]
    assert rows and rows == sorted(rows)
    assert all(abs(strike / SPOT - 1) <= 0.20 + 1e-9 and call >= 0 and put <= 0 for strike, call, put, *_volume in rows)
    assert snapshot["all_expiries"]["call_wall"] in {row[0] for row in rows}


def test_chart_model_carries_the_gex_profile_only_with_a_snapshot() -> None:
    snapshot = _snapshot()
    view = chart_live._gex_view(snapshot)
    assert view["strikes"] == snapshot["gex_profile"]["strikes"] and view["regime"] == snapshot["all_expiries"]["regime"]
    assert view["net"] == snapshot["all_expiries"]["net_gex_usd_per_1pct"]
    assert chart_live._gex_view({"all_expiries": {}}) is None
    assert "gex" in chart_live.GROUP_NAMES and "gex" in english_chart_model({"groups": chart_live.GROUP_NAMES, "candles": [], "drawings": [], "notes": []}).get("groups", {})


def test_gex_profile_keeps_the_option_volume_in_its_own_columns() -> None:
    assert _snapshot()["gex_profile"]["has_volume"] is False  # the fixture has no volume field
    rows = [{**row, "volume": 10.0} if "-C" in row["instrument_name"] else row for row in DATA["result"]]
    profile = build_gamma_snapshot(rows, SPOT, AS_OF)["gex_profile"]
    assert profile["has_volume"] is True
    assert all(len(r) == 7 and r[5] >= 0 and r[6] == 0 for r in profile["strikes"])  # volume only on calls: puts stay 0
    assert any(r[5] > 0 for r in profile["strikes"])
