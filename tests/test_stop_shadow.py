"""Shadow of the SHORT (15m) plan journal with a tighter and a wider stop (src/dashboard/stop_shadow.py)."""
from __future__ import annotations

import json
from datetime import timedelta

from src.dashboard import stop_shadow as shadow
from src.dashboard.plan_journal import SCHEMA
from src.research_lab.workshop import weekly_report
from tests.test_exit_shadow import series_until
from tests.test_research_lab_exit_variants import T0, minutes_through

# Fill at 100 (stop 90, targets 115 / 120 / 130): a dip to 92 takes out only the tight stop, then up through TP3.
DIP_THEN_UP = [100, 104, 92, 100, 108, 116, 121, 126, 131, 133]
# A dip to 88 takes out the tight and the journal's stop; the wide one (85) holds and reaches TP3.
DEEP_DIP = [100, 104, 88, 100, 108, 116, 121, 126, 131, 133]


def entry(**changes) -> dict:
    base = {"id": "x", "direction": "LONG", "timeframe": "15m", "symbol": "BTCUSDT", "entry": 100.0, "fill_price": 100.0,
            "stop": 90.0, "targets": [115.0, 120.0, 130.0], "created_at": shadow._iso(T0), "filled_at": shadow._iso(T0),
            "tp_hits": [], "status": "FILLED", "max_hold_hours": 24, "stop_rule": "be_cost/1"}
    return {**base, **changes}


def write_journal(path, *entries) -> None:
    path.write_text(json.dumps({"schema": SCHEMA, "entries": list(entries)}))


def run(tmp_path, path: list[float], step: int = 15, name: str = "shadow.json") -> dict:
    candles = minutes_through(path, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / name
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)  # starts the clock before the fill
    write_journal(journal, entry())
    state = {}
    for index in range(step, len(candles) + 1, step):
        end = candles[index - 1]["close_time"]
        state = shadow.update(out, journal, series_until(candles, end), now=end)
    return state


def lines(state: dict) -> dict:
    return {line["variant"]: line for line in state["entries"]}


def test_variant_stops_keep_entry_and_targets() -> None:
    assert shadow.variant_stop(entry(), shadow.FACTORS["STOP_ENG"]) == 93.33333333
    assert shadow.variant_stop(entry(), shadow.FACTORS["STOP_WEIT"]) == 85.0
    short = entry(direction="SHORT", stop=110.0)
    assert shadow.variant_stop(short, shadow.FACTORS["STOP_WEIT"]) == 115.0


def test_tight_stop_is_taken_out_by_a_dip_the_others_survive(tmp_path) -> None:
    got = lines(run(tmp_path, DIP_THEN_UP))
    assert (got["STOP_ENG"]["exit_reason"], got["STOP_ENG"]["gross_r"]) == ("STOP", -1.0)
    assert got["BASIS"]["exit_reason"] == "TP3" and got["STOP_WEIT"]["exit_reason"] == "TP3"
    assert got["BASIS"]["gross_r"] == 2.167  # (1.5 + 2 + 3) / 3
    assert got["STOP_WEIT"]["gross_r"] == 1.444  # same target prices, risk 15 instead of 10
    assert got["STOP_WEIT"]["fee_r"] < got["BASIS"]["fee_r"] < got["STOP_ENG"]["fee_r"]  # costs in each line's own R


def test_wide_stop_survives_where_the_journal_stop_is_hit(tmp_path) -> None:
    got = lines(run(tmp_path, DEEP_DIP))
    assert got["STOP_ENG"]["exit_reason"] == "STOP" and got["BASIS"]["exit_reason"] == "STOP"
    assert got["STOP_WEIT"]["exit_reason"] == "TP3"


def test_resumable_every_minute_or_every_close_gives_the_same_trades(tmp_path) -> None:
    slow, fast = lines(run(tmp_path, DIP_THEN_UP, step=1, name="a.json")), lines(run(tmp_path, DIP_THEN_UP, step=15, name="b.json"))
    for name in shadow.FACTORS:
        assert (slow[name]["exit_reason"], slow[name]["exit_price"], slow[name]["net_r"]) == \
               (fast[name]["exit_reason"], fast[name]["exit_price"], fast[name]["net_r"]), name
        assert "data_gap" not in slow[name]


def test_only_fills_after_the_start_count_and_the_journal_is_never_written(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal, entry(), entry(id="mid", timeframe="1h"), entry(id="open", filled_at=None, status="OPEN"))
    before = journal.read_text()
    late = T0 + timedelta(minutes=30)
    state = shadow.update(out, journal, series_until(candles, late), now=late)  # first run after the fill
    assert state["entries"] == [] and journal.read_text() == before
    write_journal(journal, entry(), entry(id="new", filled_at=shadow._iso(late)), entry(id="gone", filled_at=shadow._iso(late), excluded=True))
    end = candles[-1]["close_time"]
    state = shadow.update(out, journal, series_until(candles, end), now=end)
    assert {line["base_id"] for line in state["entries"]} == {"new"}


def test_missing_fill_minute_is_a_data_gap_and_stays_out_of_the_sample(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry())
    end = candles[-1]["close_time"]
    series = series_until(candles, end)
    series["1m"] = series["1m"][5:]
    state = shadow.update(out, journal, series, now=end)
    assert all(line.get("data_gap") for line in state["entries"])
    assert state["summary"]["complete"] == 0 and state["summary"]["data_gaps"] == 1


def closed(base: str, day: float, basis: float, tight: float, wide: float) -> list[dict]:
    filled = shadow._iso(T0 + timedelta(days=day))
    return [{"id": f"{base}:{name}", "base_id": base, "variant": name, "status": "CLOSED", "filled_at": filled,
             "net_r": net, "gross_r": net + 0.2, "fee_r": 0.1, "slippage_r": 0.1}
            for name, net in (("BASIS", basis), ("STOP_ENG", tight), ("STOP_WEIT", wide))]


def test_verdict_needs_the_full_sample_and_judges_each_variant() -> None:
    state = {"entries": [line for index in range(40) for line in closed(f"t{index}", index, -0.2, -0.6 if index % 2 else 0.4, 0.3 + index % 3 * 0.1)]}
    assert shadow.verdict(state, 41) is None
    result = shadow.verdict(state, 40)
    assert result["STOP_WEIT"]["result"] == "BESSER" and result["STOP_WEIT"]["band_low"] > 0
    assert result["STOP_ENG"]["result"] == "NICHT_BELEGT" and result["STOP_ENG"]["band_low"] < 0 < result["STOP_ENG"]["band_high"]
    assert result == shadow.verdict(state, 40)  # fixed seed
    worse = {"entries": [line for index in range(40) for line in closed(f"t{index}", index, 0.5, 0.0 - index % 2 * 0.1, 0.5)]}
    assert shadow.verdict(worse, 40)["STOP_ENG"]["result"] == "SCHLECHTER"
    assert shadow.verdict(worse, 40)["STOP_WEIT"]["result"] == "NICHT_BELEGT"


def test_better_needs_to_survive_double_costs() -> None:
    rows = []
    for index in range(40):
        basis, tight, wide = closed(f"t{index}", index, 0.0, 0.0, 0.05)
        wide.update(fee_r=0.2, slippage_r=0.2, gross_r=0.45)  # ahead by 0.05 R, behind once costs double
        rows += [basis, tight, wide]
    result = shadow.verdict({"entries": rows}, 40)["STOP_WEIT"]
    assert result["band_low"] > 0 and result["stress_mean_diff_r"] < 0 and result["result"] == "NICHT_BELEGT"


def test_summary_shows_progress_only_and_the_report_line_follows(tmp_path) -> None:
    state = run(tmp_path, DIP_THEN_UP)
    summary = state["summary"]
    assert summary["trades"] == 1 and summary["complete"] == 1 and summary["verdicts"] == {}
    assert not any(name in summary for name in shadow.FACTORS)
    line = weekly_report._stop_shadow_line(summary)
    assert "1 von 40 Trades" in line and "keine Zwischenzahlen" in line
    done = {**summary, "verdicts": {"40": {"STOP_ENG": {"result": "SCHLECHTER", "mean_diff_r": -0.21},
                                           "STOP_WEIT": {"result": "NICHT_BELEGT", "mean_diff_r": 0.04}}}}
    line = weekly_report._stop_shadow_line(done)
    assert "nach 40 Trades" in line and "engerer Stop schlechter (-0,21 R je Trade)" in line and "Uzis Entscheidung" in line


def test_an_older_open_trade_keeps_its_place_in_the_sample() -> None:
    rows = [line for index in range(41) for line in closed(f"t{index}", index, 0.0, 0.1, 0.2)]
    rows[2]["status"] = "FILLED"  # the wide stop of the oldest trade is still alive
    state = {"entries": rows}
    assert len(shadow.complete(state)) == 40 and shadow.verdict(state, 40) is None
    rows[2]["status"] = "CLOSED"
    result = shadow.verdict(state, 40)
    assert result["base_ids"] == [f"t{index}" for index in range(40)]
    gap = {"entries": rows, "excluded": ["t1"]}
    rows[3]["data_gap"] = "x"  # trade t1 is out twice over: the sample moves on to t40
    assert shadow.verdict(gap, 40)["base_ids"] == ["t0", *[f"t{index}" for index in range(2, 41)]]


def test_too_few_days_give_no_verdict_from_the_band() -> None:
    rows = [line for index in range(40) for line in closed(f"t{index}", index % 5 + index / 1000, 0.0, 0.5, 0.5)]
    assert shadow.verdict({"entries": rows}, 40)["STOP_WEIT"]["result"] == "ZU_WENIG_TAGE"


def test_an_unreadable_state_file_is_never_overwritten(tmp_path) -> None:
    import pytest

    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal, entry())
    for broken in ("{", json.dumps({"schema": "other"})):
        out.write_text(broken)
        with pytest.raises(ValueError):
            shadow.update(out, journal, series_until(candles, T0), now=T0)
        assert out.read_text() == broken and shadow.load_or_none(out) is None


def test_written_verdicts_stay_and_the_trial_ends_after_the_follow_up(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    state = shadow.update(out, journal, series_until(candles, T0), now=T0)
    state["entries"] = [line for index in range(80) for line in closed(f"t{index}", index, 0.0, 0.1, 0.2)]
    out.write_text(json.dumps(state))
    end = candles[-1]["close_time"]
    state = shadow.update(out, journal, series_until(candles, end), now=end)
    assert set(state["verdicts"]) == {"40", "80"} and state["summary"]["ended"]
    first = json.dumps(state["verdicts"])
    # Later: a trade of the sample is excluded in the journal, and new trades appear.
    write_journal(journal, entry(id="t3", excluded=True), entry(id="late"), entry(id="broken", stop=None), entry(id="out", excluded=True))
    state = shadow.update(out, journal, series_until(candles, end), now=end)
    assert json.dumps(state["verdicts"]) == first and state["verdicts"]["40"]["base_ids"][3] == "t3"
    assert state["excluded"] == ["t3"]
    assert not any(line["base_id"] in {"late", "broken", "out"} for line in state["entries"])  # ended: nothing new


def test_incomplete_and_excluded_journal_trades_are_counted_not_followed(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry(), entry(id="broken", stop=None), entry(id="out", excluded=True))
    end = candles[-1]["close_time"]
    state = shadow.update(out, journal, series_until(candles, end), now=end)
    assert {line["base_id"] for line in state["entries"]} == {"x"}
    assert state["skipped"] == ["broken"] and state["excluded"] == ["out"]
    assert "1 ausgeschlossen, 1 unvollständig" in weekly_report._stop_shadow_line(state["summary"])


def test_catching_up_after_an_outage_judges_every_missed_close(tmp_path) -> None:
    stepwise, once = lines(run(tmp_path, DIP_THEN_UP, step=15, name="a.json")), lines(run(tmp_path, DIP_THEN_UP, step=135, name="b.json"))
    for name in shadow.FACTORS:
        assert (stepwise[name]["exit_reason"], stepwise[name]["exit_price"], stepwise[name].get("stop_path")) == \
               (once[name]["exit_reason"], once[name]["exit_price"], once[name].get("stop_path")), name
    assert stepwise["BASIS"].get("stop_path")  # the safety net moved the stop before target 1


def test_short_trade_mirrors_the_long_one(tmp_path) -> None:
    candles = minutes_through([200 - price for price in DIP_THEN_UP], per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry(direction="SHORT", stop=110.0, targets=[85.0, 80.0, 70.0]))
    end = candles[-1]["close_time"]
    got = lines(shadow.update(out, journal, series_until(candles, end), now=end))
    assert got["STOP_ENG"]["exit_reason"] == "STOP" and got["BASIS"]["exit_reason"] == "TP3" and got["STOP_WEIT"]["exit_reason"] == "TP3"


def test_a_missing_minute_in_the_middle_is_a_data_gap_only_while_the_line_lives(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry())
    end = candles[-1]["close_time"]
    series = series_until(candles, end)
    del series["1m"][40]  # after the tight stop was hit (minute 29), while the other two lines are open
    state = shadow.update(out, journal, series, now=end)
    got = lines(state)
    assert "data_gap" not in got["STOP_ENG"] and got["BASIS"].get("data_gap") and got["STOP_WEIT"].get("data_gap")
    assert state["summary"]["complete"] == 0 and state["summary"]["data_gaps"] == 1
    assert state["summary"]["data_gaps_by_line"] == {"BASIS": 1, "STOP_ENG": 0, "STOP_WEIT": 1}


def test_a_gap_between_two_runs_is_seen_too(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry())
    middle = candles[59]["close_time"]
    shadow.update(out, journal, series_until(candles, middle), now=middle)
    end = candles[-1]["close_time"]
    series = series_until(candles, end)
    series["1m"] = [c for index, c in enumerate(series["1m"]) if not 60 <= index < 62]  # two minutes lost in an outage
    got = lines(shadow.update(out, journal, series, now=end))
    assert got["BASIS"].get("data_gap") and got["STOP_WEIT"].get("data_gap") and "data_gap" not in got["STOP_ENG"]


def test_no_new_trades_beyond_the_cap_and_no_overlapping_runs(tmp_path, monkeypatch) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    monkeypatch.setattr(shadow, "MAX_TRADES", 2)
    write_journal(journal, entry(id="a"), entry(id="b"), entry(id="c"))
    end = candles[-1]["close_time"]
    state = shadow.update(out, journal, series_until(candles, end), now=end)
    assert {line["base_id"] for line in state["entries"]} == {"a", "b"} and state["summary"]["ended"]
    before = out.read_text()
    assert shadow._RUNNING.acquire(blocking=False)
    try:
        assert shadow.update(out, journal, series_until(candles, end), now=end) == {"busy": True}
    finally:
        shadow._RUNNING.release()
    assert out.read_text() == before


def test_a_missing_15m_close_is_a_data_gap_and_a_late_one_holds_the_minutes_back(tmp_path) -> None:
    candles = minutes_through(DIP_THEN_UP, per_leg=15)
    journal, out = tmp_path / "short.json", tmp_path / "shadow.json"
    write_journal(journal)
    shadow.update(out, journal, series_until(candles, T0), now=T0)
    write_journal(journal, entry())
    late = candles[74]["close_time"]  # five 15m bars are over, the fifth has not arrived yet
    series = series_until(candles, late)
    series["15m"] = series["15m"][:4]
    state = shadow.update(out, journal, series, now=late)
    open_lines = [line for line in state["entries"] if line["status"] == "FILLED"]
    assert open_lines and all(line["evaluated_through"] == shadow._iso(candles[74]["close_time"]) for line in open_lines)
    later = candles[89]["close_time"]
    series = series_until(candles, later)
    series["15m"] = series["15m"][:4]  # still missing: no line may run past the unjudged close
    state = shadow.update(out, journal, series, now=later)
    assert all(line["evaluated_through"] == shadow._iso(candles[74]["close_time"]) for line in state["entries"] if line["status"] == "FILLED")
    end = candles[-1]["close_time"]
    series = series_until(candles, end)
    del series["15m"][4]  # it never comes, later closes do
    got = lines(shadow.update(out, journal, series, now=end))
    assert "data_gap" not in got["STOP_ENG"]  # closed before the hole
    assert "15m-Schluss" in got["BASIS"]["data_gap"] and "15m-Schluss" in got["STOP_WEIT"]["data_gap"]


def test_report_line_names_the_last_run(tmp_path) -> None:
    summary = run(tmp_path, DIP_THEN_UP)["summary"]
    assert summary["checked_at"] and "Letzter Lauf 04.11." in weekly_report._stop_shadow_line(summary)
    assert "Noch kein Lauf" in weekly_report._stop_shadow_line({**summary, "checked_at": None})
