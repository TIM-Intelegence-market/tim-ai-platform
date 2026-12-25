"""Gamma V2: one regression test per finding of the fourth Codex review (of 87f9715)."""
from __future__ import annotations

import gzip
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.dashboard import gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot, gex_at
from src.options_gamma import gex
from src.options_gamma.gex import FlipSearchIncomplete, search_flips, sign_at
from src.orderflow_scenario.positioning import parse_context
from src.research_lab.orderbook import walls

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def _signs_agree(quotes, spot: float, prices) -> None:
    flips = search_flips(quotes, spot, NOW)
    net = gex_at(quotes, spot, NOW)
    for price in prices:
        value = gex_at(quotes, price, NOW)
        if abs(value) > 1e-6 and all(abs(price - f["price"]) > 0.02 for f in flips):
            got = sign_at(price, flips, net, spot * 0.85, spot * 1.15)
            # without any flip and with nothing at spot the sign is unknown; it is never the wrong one
            assert got == ("POSITIVE" if value > 0 else "NEGATIVE") or (got is None and not flips and abs(net) < 0.005), price


def test_two_sign_changes_at_the_edge_of_the_window_are_found(monkeypatch) -> None:
    monkeypatch.setattr("src.options_gamma.gex.SETTLEMENT_WINDOW_SECONDS", 0)  # the pure curve, without the settlement rule
    soon, later = NOW + timedelta(seconds=60), NOW + timedelta(days=30)
    quotes = [OptionQuote(84_990, soon, True, 1000, 1.0), OptionQuote(85_000, soon, False, 497.60384757, 0.5),
              OptionQuote(100_000, later, True, 1, 0.6)]
    assert gex_at(quotes, 85_003.33, NOW) < 0
    assert len(search_flips(quotes, 100_000, NOW)) == 2
    _signs_agree(quotes, 100_000, [85_000 + 0.01 * i for i in range(3000)])


def test_the_sign_from_the_flips_matches_the_curve_for_random_chains(monkeypatch) -> None:
    monkeypatch.setattr("src.options_gamma.gex.SETTLEMENT_WINDOW_SECONDS", 0)  # the pure curve, without the settlement rule
    for seed in range(60):
        r = random.Random(seed)
        expiry = NOW + timedelta(seconds=r.choice([1, 60, 600, 3600, 86_400, 7 * 86_400]))
        quotes = [OptionQuote(100_000 + 250 * r.randint(-62, 62) + r.choice([0, -10, 10]), expiry, r.random() < 0.5,
                              r.uniform(1, 500), r.uniform(0.2, 1.2)) for _ in range(r.randint(2, 6))]
        _signs_agree(quotes, 100_000, [85_000 + 13.7 * i for i in range(2190)])


def test_a_search_that_cannot_be_settled_says_unknown(monkeypatch) -> None:
    monkeypatch.setattr(gex, "FLIP_BUDGET", 310)
    monkeypatch.setattr(gex, "SETTLEMENT_WINDOW_SECONDS", 0)
    expiry = NOW + timedelta(seconds=60)
    quotes = [OptionQuote(100_250, expiry, True, 100, 1.0), OptionQuote(100_000, expiry, False, 5.6652, 0.5)]
    with pytest.raises(FlipSearchIncomplete):
        search_flips(quotes, 100_000, NOW)
    rows = [{"instrument_name": "BTC-23DEC26-100250-C", "open_interest": 100, "mark_iv": 100.0},
            {"instrument_name": "BTC-23DEC26-100000-P", "open_interest": 5.6652, "mark_iv": 50.0}]
    snap = build_gamma_snapshot(rows, 100_000, datetime(2026, 12, 23, 7, 59, tzinfo=timezone.utc))
    assert snap["all_expiries"]["flip_search"] is None and snap["analysis_input"]["flip_search_low"] is None
    assert parse_context({"gamma": snap["analysis_input"]}).gamma.flip_search_low is None
    gamma_data.chart_drawings(snap, datetime(2026, 12, 23, 7, 59, tzinfo=timezone.utc))


def test_two_flips_on_one_cent_cancel_instead_of_turning_the_sign() -> None:
    from src.options_gamma.snapshot import _cents
    flips = [{"price": 99_000.004, "direction": "NEG_TO_POS"}, {"price": 100_000.001, "direction": "POS_TO_NEG"},
             {"price": 100_000.004, "direction": "NEG_TO_POS"}]
    unsettled = [[99_000.001, 99_000.006], [100_000.0005, 100_000.002], [100_000.003, 100_000.0045]]
    # the pair on one cent cancels, and the stretch it lies in is named as unknown (Codex 5: never read from one point)
    assert _cents({"flips": flips, "unsettled": unsettled}) == (
        [{"price": 99_000.0, "direction": "NEG_TO_POS"}], [[99_000.0, 99_000.01], [100_000.0, 100_000.01]])


def test_chart_and_zones_agree_on_a_source_time_after_the_receipt() -> None:
    base = datetime(2026, 12, 23, 8, tzinfo=timezone.utc)
    snap = build_gamma_snapshot([{"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}], 100_000, base)
    snap["source_as_of"] = (base + timedelta(minutes=5)).isoformat()
    now = base + timedelta(minutes=10)
    assert gamma_zones.gamma_check(snap, now)[0] == "FUTURE_GAMMA"
    assert gamma_data.with_age(snap, now)["stale"] is True
    assert gamma_data.chart_drawings(snap, now)[0] == []


def test_a_flip_list_with_an_impossible_entry_says_nothing() -> None:
    base = {"net_gex": -5, "flip_search_low": 90_000, "flip_search_high": 110_000, "call_wall": 100_000}
    bad_lists = ([{"price": 0, "direction": "NEG_TO_POS"}], [{"price": 120_000, "direction": "NEG_TO_POS"}],
                 [{"price": 95_000, "direction": "NEG_TO_POS"}, {"price": 96_000, "direction": "NEG_TO_POS"}],
                 [{"price": 96_000, "direction": "NEG_TO_POS"}, {"price": 95_000, "direction": "POS_TO_NEG"}])
    for flips in bad_lists:
        parsed = parse_context({"gamma": {**base, "gamma_flips": flips}})
        assert parsed.gamma.flip_search_low is None and parsed.gamma.gamma_flips == (), flips
    good = parse_context({"gamma": {**base, "gamma_flips": [{"price": 95_000, "direction": "NEG_TO_POS"}]}})
    assert good.gamma.gamma_flips == ((95_000.0, "NEG_TO_POS"),) and good.rejected == []


def test_an_empty_folder_after_a_rotation_is_reported_as_empty(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    gone = folder / "2026-12-23.1.jsonl.gz"
    calls = iter([[gone], []])
    monkeypatch.setattr(walls, "segments", lambda root, symbol: next(calls))
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") == "ARCHIVE_EMPTY"
    monkeypatch.setattr(gamma_zones.Path, "is_dir", lambda self: (_ for _ in ()).throw(PermissionError()))
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") == "ARCHIVE_UNREADABLE"


def test_damage_in_one_file_is_not_reported_for_its_readable_successor(tmp_path) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    (folder / "2026-12-23.1.jsonl.gz").write_bytes(b"\x1f\x8b\x08\x00garbage-not-deflate" * 4)
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.advance()
    assert tail.view().get("archive_status") == "ARCHIVE_DAMAGED"
    (folder / "2026-12-23.2.jsonl.gz").write_bytes(gzip.compress(b""))
    tail.advance()
    tail.advance()
    assert "archive_status" not in tail.view()


def test_an_expired_row_does_not_blur_the_stated_contract_size() -> None:
    rows = [{"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0},
            {"instrument_name": "BTC-01DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}]
    specs = {"BTC-30DEC26-100000-C": {"contract_size": 0.25, "instrument_type": "reversed"},
             "BTC-01DEC26-100000-C": {"contract_size": 1.0, "instrument_type": "reversed"}}
    assert build_gamma_snapshot(rows, 100_000, NOW, specs=specs)["contract_spec"]["contract_size"] == 0.25


# --- findings outside G-1 to G-4, released by Uzi on 23.12. ("alle Befunde") ---------------------------------------


def test_move_analysis_never_reads_a_gamma_snapshot_from_after_the_move() -> None:
    from src.dashboard.move_context import FEHLT, OK, _gamma
    end = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    event = {"end": end, "close": 100_000.0}

    def snap(minutes: int, wall: float) -> dict:
        return {"analysis_input": {"as_of": (end + timedelta(minutes=minutes)).isoformat(), "call_wall": wall}}

    assert _gamma(event, snap(3, 1.0))["status"] == FEHLT
    picked = _gamma(event, snap(3, 1.0), [snap(-70, 2.0), snap(-12, 3.0), snap(-2, 4.0)])
    assert picked["status"] == OK and picked["call_wall"] == 4.0


def test_the_state_keeps_the_snapshots_a_later_move_analysis_needs() -> None:
    from tests import test_gamma_snapshot as base
    from src.dashboard.state import DashboardState
    state = DashboardState(gamma_log_path=None)
    for minutes in (0, 5, 500):
        gamma_data.refresh(state, "BTCUSDT", fetch=base._fake_deribit(), now=base.AS_OF + timedelta(minutes=minutes))
    assert [item["as_of"] for item in state.gamma_recent["BTCUSDT"]] == [(base.AS_OF + timedelta(minutes=500)).isoformat()]


def test_entry_context_never_reads_a_gamma_snapshot_from_after_the_entry() -> None:
    from src.dashboard import signal_kontext
    at = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
    later = {"analysis_input": {"as_of": (at + timedelta(minutes=1)).isoformat(), "call_wall": 101_000.0}}
    earlier = {"analysis_input": {"as_of": (at - timedelta(minutes=1)).isoformat(), "call_wall": 101_000.0}}
    assert signal_kontext.gamma("LONG", 102_000.0, at, later)["status"] != "GEMESSEN"
    assert signal_kontext.gamma("LONG", 102_000.0, at, earlier)["status"] == "GEMESSEN"


def test_s41_cannot_report_a_pass_from_the_command_line_either(tmp_path) -> None:
    import subprocess
    import sys
    log = tmp_path / "empty.jsonl"
    log.write_text("")
    out = subprocess.run([sys.executable, "-m", "src.research_lab.forward.gamma_callwall", "--log", str(log)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and '"verdict": "NICHT_VALIDIERT"' in out.stdout and "BESTANDEN\"" not in out.stdout.replace("NICHT_BESTANDEN", "")


def test_a_zone_takes_only_a_wall_on_the_levels_own_side_of_the_price() -> None:
    level = [{"key": "call_wall", "name": "Call Gamma Wall", "price": 100_100.0}]
    wall = {"low": 100_050.0, "high": 100_100.0, "qty": 500.0, "ratio": 8.0, "notional_usd": 5e7, "since_ms": 0}
    assert gamma_zones.confirm(level, [{**wall, "side": "bid"}], mid=100_000.0) == []
    assert gamma_zones.confirm(level, [{**wall, "side": "ask"}], mid=100_000.0)[0]["side"] == "ask"


def test_a_zone_that_ends_because_the_gamma_level_moved_is_not_a_pulled_wall() -> None:
    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    zone = {"key": "put_wall", "name": "Put Gamma Wall", "level": 99_100.0, "side": "bid", "low": 99_050.0, "high": 99_150.0,
            "wall_low": 99_050.0, "wall_high": 99_100.0, "wall_qty": 300.0, "wall_usd": 3e7, "wall_ratio": 7.0, "wall_since_ms": 0}
    view = {"status": "OK", "zones": [zone], "wall_keys": [["bid", 99_050.0]]}
    state = gamma_zones.track(None, view, 99_500.0, now.isoformat())
    state = gamma_zones.track(state, view, 99_120.0, (now + timedelta(minutes=1)).isoformat())
    moved = {"status": "OK", "zones": [], "wall_keys": [["bid", 99_050.0]]}   # level gone, wall still standing
    state = gamma_zones.track(state, moved, 99_110.0, (now + timedelta(minutes=2)).isoformat())
    assert state["open"][0]["wall_pulled"] is False
    gone = {"status": "OK", "zones": [], "wall_keys": []}
    state = gamma_zones.track(state, gone, 99_110.0, (now + timedelta(minutes=3)).isoformat())
    assert state["open"][0]["wall_pulled"] is True
