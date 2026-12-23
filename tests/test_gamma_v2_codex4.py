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


def test_two_sign_changes_at_the_edge_of_the_window_are_found() -> None:
    soon, later = NOW + timedelta(seconds=60), NOW + timedelta(days=30)
    quotes = [OptionQuote(84_990, soon, True, 1000, 1.0), OptionQuote(85_000, soon, False, 497.60384757, 0.5),
              OptionQuote(100_000, later, True, 1, 0.6)]
    assert gex_at(quotes, 85_003.33, NOW) < 0
    assert len(search_flips(quotes, 100_000, NOW)) == 2
    _signs_agree(quotes, 100_000, [85_000 + 0.01 * i for i in range(3000)])


def test_the_sign_from_the_flips_matches_the_curve_for_random_chains() -> None:
    for seed in range(60):
        r = random.Random(seed)
        expiry = NOW + timedelta(seconds=r.choice([1, 60, 600, 3600, 86_400, 7 * 86_400]))
        quotes = [OptionQuote(100_000 + 250 * r.randint(-62, 62) + r.choice([0, -10, 10]), expiry, r.random() < 0.5,
                              r.uniform(1, 500), r.uniform(0.2, 1.2)) for _ in range(r.randint(2, 6))]
        _signs_agree(quotes, 100_000, [85_000 + 13.7 * i for i in range(2190)])


def test_a_search_that_cannot_be_settled_says_unknown(monkeypatch) -> None:
    monkeypatch.setattr(gex, "FLIP_BUDGET", 310)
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
    from src.options_gamma.snapshot import _rounded_flips
    flips = [{"price": 99_000.004, "direction": "NEG_TO_POS"}, {"price": 100_000.001, "direction": "POS_TO_NEG"},
             {"price": 100_000.004, "direction": "NEG_TO_POS"}]
    assert _rounded_flips(flips) == [{"price": 99_000.0, "direction": "NEG_TO_POS"}]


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
