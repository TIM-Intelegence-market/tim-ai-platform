"""Gamma V2: one regression test per finding of the third Codex review (of 863cd91)."""
from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.dashboard import gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot, gex_at
from src.options_gamma.gex import sign_at
from src.options_gamma.snapshot import flips_in_window
from src.orderflow_scenario.positioning import parse_context
from src.research_lab.orderbook import walls

NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def _row(name: str, oi: float = 10.0, iv: float | None = 50.0, **more) -> dict:
    return {"instrument_name": name, "open_interest": oi, "mark_iv": iv, **more}


def _snap(rows=None, **kw) -> dict:
    return build_gamma_snapshot(rows or [_row("BTC-30DEC26-100000-C")], 100_000, NOW, **kw)


def test_sign_is_right_everywhere_a_minute_before_expiry(monkeypatch) -> None:
    monkeypatch.setattr("src.options_gamma.gex.SETTLEMENT_WINDOW_SECONDS", 0)  # the pure curve, without the settlement rule
    expiry = NOW + timedelta(seconds=60)
    quotes = [OptionQuote(100_250, expiry, True, 100, 1.0), OptionQuote(100_000, expiry, False, 5.6652, 0.5)]
    assert gex_at(quotes, 99_916.81, NOW) < 0
    flips = flips_in_window(quotes, 100_000, NOW)
    assert sign_at(99_916.81, flips, 1.0, 85_000, 115_000) == "NEGATIVE"
    prices = [99_500 + 0.5 * i for i in range(2000)] + [f["price"] + d for f in flips for d in (-0.5, 0.5)]
    for price in prices:
        value = gex_at(quotes, price, NOW)
        if abs(value) > 1.0 and all(abs(price - f["price"]) > 0.02 for f in flips):
            assert sign_at(price, flips, 1.0, 85_000, 115_000) == ("POSITIVE" if value > 0 else "NEGATIVE"), price


def test_unknown_future_or_zoneless_source_time_is_not_fresh() -> None:
    snap = _snap()
    for source in (None, (NOW + timedelta(hours=1)).isoformat(), "2026-12-23T12:00:00", "garbage"):
        current = gamma_data.with_age({**snap, "source_as_of": source}, NOW)
        assert current["stale"] is True, source
        drawings, notes = gamma_data.chart_drawings({**snap, "source_as_of": source}, NOW)
        assert drawings == [] and notes
    assert gamma_data.with_age({**snap, "source_as_of": NOW.isoformat()}, NOW)["stale"] is False


def test_a_flip_note_is_built_from_the_sign_changes_not_taken_over() -> None:
    snap = _snap()
    snap["levels"] = [{"key": "flip", "name": "Gamma Flip", "price": 99_000.0, "note": "darüber dämpfen Händler"}]
    drawings, _ = gamma_data.chart_drawings(snap, NOW)
    assert "dämpfen" not in drawings[0]["note"] and "Annahme" in drawings[0]["note"]


def test_a_flip_list_that_is_no_list_says_nothing() -> None:
    for bad in ("", {}, "abc", 7):
        gamma = parse_context({"gamma": {"gamma_flips": bad, "net_gex": 5, "flip_search_low": 90_000,
                                         "flip_search_high": 110_000, "call_wall": 100_000}}).gamma
        assert gamma.flip_search_low is None, bad


def test_open_interest_without_any_mark_iv_gives_an_unknown_regime() -> None:
    snap = _snap([_row("BTC-30DEC26-100000-C", oi=200.0, iv=None)])
    for block in (snap["all_expiries"], snap["main_expiry"]):
        assert block["regime"] == "UNKNOWN_GAMMA" and block["net_gex_usd_per_1pct"] is None
        assert block["open_interest"] == 200.0
    mixed = _snap([_row("BTC-25DEC26-100000-C", oi=200.0, iv=None), _row("BTC-24SEP27-100000-C")])
    assert mixed["main_expiry"]["regime"] == "UNKNOWN_GAMMA"
    gamma_data.chart_drawings(snap, NOW)
    gamma_data.prep_block(snap, NOW)


def test_a_recovered_archive_is_no_longer_unreadable(tmp_path) -> None:
    (tmp_path / "BTCUSDT").mkdir()
    (tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz").write_bytes(gzip.compress(b""))
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.error = "ARCHIVE_UNREADABLE"
    tail.advance()
    assert "archive_status" not in tail.view()


def test_a_file_rotated_away_is_not_a_missing_folder(tmp_path, monkeypatch) -> None:
    (tmp_path / "BTCUSDT").mkdir()
    monkeypatch.setattr(walls, "segments", lambda root, symbol: [tmp_path / "BTCUSDT" / "gone.1.jsonl.gz"])
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") is None


def test_the_register_and_the_log_name_the_strike_window_used() -> None:
    snap = _snap(strike_window=0.5)
    wall = next(level for level in snap["levels"] if level["key"] == "call_wall")
    assert "±50 %" in wall["definition"]
    assert gamma_data.level_record(snap, "BTCUSDT")["strike_window"] == 0.5


def test_the_stated_contract_size_is_the_one_read() -> None:
    specs = {"BTC-30DEC26-100000-C": {"contract_size": 0.25, "instrument_type": "reversed"}}
    assert _snap(specs=specs)["contract_spec"]["contract_size"] == 0.25


def test_duplicate_volume_does_not_depend_on_row_order() -> None:
    a, b = _row("BTC-30DEC26-100000-C", volume=1.0), _row("BTC-30DEC26-100000-C", volume=20.0)
    for rows in ([a, b], [b, a]):
        assert _snap(rows + [_row("BTC-30DEC26-101000-C")])["gex_profile"]["has_volume"] is False
    same = _snap([_row("BTC-30DEC26-100000-C", oi=10), _row("BTC-30DEC26-100000-C", oi=10.0)])
    assert same["all_expiries"]["open_interest"] == 10.0


def test_the_legend_names_no_fixed_coin_and_mentions_the_late_volume() -> None:
    text = Path("src/dashboard/legend.py").read_text(encoding="utf-8")
    gex = text.split('"gex": [')[1].split('"liq": [')[0]
    assert "Block-Geschäfte" in gex and "BTC" not in gex
