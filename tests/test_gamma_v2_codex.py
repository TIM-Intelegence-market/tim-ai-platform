"""Gamma V2: one regression test per finding of the first Codex review of 567e79d (packages G-1 to G-4)."""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from src.dashboard import chart_live, chart_reading, gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot, compute_gex_profile, gex_at
from src.options_gamma.gex import sign_at
from src.options_gamma.snapshot import flips_in_window
from src.orderflow_scenario.positioning import parse_context
from src.research_lab.ki_entry import zones
from src.research_lab.orderbook import walls

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def _row(name: str, oi: float = 10.0, iv: float | None = 50.0) -> dict:
    return {"instrument_name": name, "open_interest": oi, "mark_iv": iv}


def test_the_renamed_gamma_walls_keep_their_weight_in_the_entry_search() -> None:
    for name in ("Opt Call Gamma Wall", "Opt Put Gamma Wall", "Opt Call Wall"):
        assert zones.weight("gamma", name) == 3.0
    past = {"drawings": [{"group": "gamma", "label": "Opt Call Gamma Wall", "price": 100_000.0, "past": True}]}
    assert zones.marks(past, 100_000.0) == []


def test_two_sign_changes_between_two_grid_points_are_found(monkeypatch) -> None:
    monkeypatch.setattr("src.options_gamma.gex.SETTLEMENT_WINDOW_SECONDS", 0)  # the pure curve, without the settlement rule
    quotes = [OptionQuote(100_000, NOW + timedelta(days=30), True, 100, 0.5),
              OptionQuote(100_050, NOW + timedelta(seconds=1), False, 100, 0.5)]
    assert gex_at(quotes, 100_050, NOW) < 0 < gex_at(quotes, 100_000, NOW)
    flips = flips_in_window(quotes, 100_000, NOW)
    assert len(flips) == 2
    assert sign_at(100_050, flips, None, 85_000, 115_000) == "NEGATIVE"


def test_profile_finds_the_flips_of_two_expiries_on_one_strike() -> None:
    quotes = [OptionQuote(100_000, NOW + timedelta(days=1), True, 100, 0.5),
              OptionQuote(100_000, NOW + timedelta(days=90), False, 400, 0.5)]
    found = flips_in_window(quotes, 100_000, NOW)
    assert len(found) == 2
    assert compute_gex_profile("BTC", 100_000, NOW, quotes).gamma_flip in {f["price"] for f in found}


def test_the_chart_reading_takes_the_sign_from_all_flips() -> None:
    line = {"flips": [{"price": 95_000, "direction": "NEG_TO_POS"}, {"price": 105_000, "direction": "POS_TO_NEG"}],
            "flip_search": [85_000, 115_000], "perp_ratio": 1.0}
    T = chart_reading.TEXT["de"]
    assert chart_reading._flip_text(T, line, 106_000) == T["o_flip_neg"]
    assert chart_reading._flip_text(T, line, 100_000) == T["o_flip_pos"]
    assert chart_reading._flip_text(T, {}, 100_000) == T["o_flip_unknown"]


def test_open_interest_without_mark_iv_stays_in_the_observed_numbers() -> None:
    rows = [_row("BTC-30DEC26-100000-C"), _row("BTC-30DEC26-105000-C", oi=200.0, iv=None)]
    snap = build_gamma_snapshot(rows, 100_000, NOW)
    by_strike = {r[0]: r for r in snap["gex_profile"]["strikes"]}
    assert by_strike[105_000][3] == 200.0 and by_strike[105_000][1] == 0
    assert snap["all_expiries"]["open_interest"] == 210.0
    assert snap["all_expiries"]["oi_walls"]["calls"][0] == [105_000, 200.0]


def test_two_different_rows_for_one_instrument_are_left_out() -> None:
    rows = [_row("BTC-30DEC26-100000-C"), _row("BTC-30DEC26-101000-C"), _row("BTC-30DEC26-101000-C", oi=99.0)]
    snap = build_gamma_snapshot(rows, 100_000, NOW)
    assert snap["all_expiries"]["open_interest"] == 10.0 and snap["skipped"]["conflicting_duplicate"] == 2


def test_an_older_bar_layout_and_stale_bars_are_not_shown() -> None:
    snap = build_gamma_snapshot([_row("BTC-30DEC26-100000-C")], 100_000, NOW)
    assert chart_live._gex_view(snap)["currency"] == "BTC"
    assert chart_live._gex_view({**snap, "gex_profile": {"strikes": [[100_000, 1, -1, 2, 2]]}}) is None
    assert gamma_data.with_age(snap, NOW + timedelta(minutes=1))["stale"] is False
    old_source = {**snap, "source_as_of": (NOW - timedelta(hours=2)).isoformat()}
    assert gamma_data.with_age(old_source, NOW)["stale"] is True


def test_a_damaged_recording_is_named_as_damaged(tmp_path) -> None:
    (tmp_path / "BTCUSDT").mkdir()
    (tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz").write_bytes(b"this is not gzip" * 10)
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.advance()
    assert gamma_zones.build(None, tail.view(), NOW)["status"] == "ARCHIVE_DAMAGED"
    (tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz").write_bytes(gzip.compress(b""))


def test_a_refused_file_status_is_named_as_unreadable(tmp_path, monkeypatch) -> None:
    (tmp_path / "BTCUSDT").mkdir()
    segment = tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz"
    segment.write_bytes(gzip.compress(b""))
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.advance()
    real = Path.stat

    def refused(self, *args, **kwargs):
        if self == segment:
            raise PermissionError("no")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(walls, "segments", lambda root, symbol: [segment])
    monkeypatch.setattr(Path, "stat", refused)
    tail.advance()
    assert tail.view()["archive_status"] == "ARCHIVE_UNREADABLE"


def test_broken_flip_input_is_refused_and_a_missing_list_means_unknown() -> None:
    bad = parse_context({"gamma": {"gamma_flips": [{"price": 10 ** 400, "direction": "NEG_TO_POS"}], "flip_search_low": 1,
                                   "flip_search_high": 2, "call_wall": 100}})
    assert bad.gamma.gamma_flips == () and bad.gamma.flip_search_low is None
    assert any(r.startswith("gamma.gamma_flips") for r in bad.rejected)
    missing = parse_context({"gamma": {"net_gex": 5, "flip_search_low": 90_000, "flip_search_high": 110_000, "call_wall": Decimal("100000")}})
    assert missing.gamma.flip_search_low is None


def test_the_layout_guide_describes_the_three_columns() -> None:
    text = Path("src/dashboard/layout_guide.py").read_text(encoding="utf-8")
    assert "drei getrennte Spalten" in text and "green calls" not in text
