"""Regression tests for the findings of the eighth independent review (Codex, 23.12.2026, commit 7184e3f)."""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.dashboard import chart_reading, gamma_data, gamma_zones
from src.options_gamma import OptionQuote, build_gamma_snapshot
from src.options_gamma import gex
from src.options_gamma.gex import FlipSearchIncomplete
from src.orderflow_scenario.positioning import interpret_gamma, parse_context

NOW = datetime(2026, 12, 23, 7, tzinfo=timezone.utc)
AT = datetime(2026, 12, 23, 10, tzinfo=timezone.utc)
CALL = {"instrument_name": "BTC-30DEC26-100000-C", "open_interest": 10, "mark_iv": 50.0}
INP = {"as_of": (AT - timedelta(minutes=1)).isoformat(), "call_wall": 100_000.0, "gamma_flip": 100_000.0, "perp_ratio": 1.006,
       "gamma_flips": [{"price": 100_000.0, "direction": "POS_TO_NEG"}], "flip_search_low": 85_000.0, "flip_search_high": 115_000.0}


# --- a spot price is not a perpetual's price ---------------------------------------------------------------------------

def test_a_spot_price_is_compared_with_the_index_levels_as_it_is() -> None:
    from src.dashboard import signal_kontext
    from src.dashboard.move_context import _gamma
    from src.dashboard.vp_plans import gex_context
    seen = _gamma({"end": AT, "close": 100_300.0}, {"analysis_input": INP})          # TIM's candles are spot
    assert seen["sign_at_close"] == "NEGATIVE" and seen["below_flip"] is False and seen["price_market"] == "spot"
    assert seen["perp_basis_known"] is None and seen["close_on_index"] == 100_300.0
    assert signal_kontext.gamma("LONG", 100_300.0, AT, {"analysis_input": INP})["lage"] == "ziel_hinter_wand"
    snap = {"as_of": INP["as_of"], "analysis_input": INP, "all_expiries": {"call_wall": 100_000.0, "put_wall": 90_000.0, "gamma_flip": 100_000.0}}
    assert gex_context(snap, 100_300.0, AT)["call_wall_dist_pct"] == -0.299
    context = parse_context({"gamma": INP}).gamma
    assert interpret_gamma(context, Decimal("101000"))[1]["price_vs_flip"] == "ABOVE_FLIP"                    # spot: not moved
    assert interpret_gamma(context, Decimal("100400"), perp=True)[1]["price_vs_flip"] == "AT_FLIP"            # 99,801 on the index


def test_the_pipeline_names_a_futures_price_as_the_perpetuals() -> None:
    from src.orderflow_scenario.engines import pipeline
    source = importlib.import_module("inspect").getsource(pipeline)
    assert 'price_is_perp=str(inputs.market_context.market_type).upper() in ("FUTURES", "PERP", "PERPETUAL")' in source


# --- source times in the analysis and in the context recorder ----------------------------------------------------------

def test_the_analysis_takes_no_snapshot_whose_source_times_cannot_be_trusted() -> None:
    received = AT.isoformat()
    good = {**INP, "as_of": received, "source_as_of": (AT - timedelta(minutes=3)).isoformat(), "source_as_of_newest": (AT - timedelta(minutes=1)).isoformat()}
    assert parse_context({"gamma": good}).gamma.source_as_of == AT - timedelta(minutes=3)
    for bad in ({"source_as_of_newest": (AT + timedelta(minutes=1)).isoformat()},      # newer than the receipt
                {"source_as_of": (AT - timedelta(seconds=30)).isoformat()},            # oldest after newest
                {"source_as_of": None}, {"source_as_of": "2026-12-23T09:57:00"}):      # empty, without a zone
        parsed = parse_context({"gamma": {**good, **bad}})
        assert parsed.gamma is None and any(item.startswith("gamma.source_time") for item in parsed.rejected)


def test_the_pipeline_takes_no_gamma_whose_data_was_old_at_the_analysis() -> None:
    from src.orderflow_scenario.engines.pipeline import _gamma_known
    old = SimpleNamespace(as_of=AT, source_as_of=AT - timedelta(hours=2))
    fresh = SimpleNamespace(as_of=AT, source_as_of=AT - timedelta(minutes=3))
    assert _gamma_known(SimpleNamespace(gamma=old, observed_at=AT, candles=[])) is None
    assert _gamma_known(SimpleNamespace(gamma=fresh, observed_at=AT, candles=[])) is fresh


def test_the_context_recorder_takes_no_rows_from_after_their_receipt() -> None:
    from src.research_lab.kontext import lage
    rows = [{**CALL, "underlying_price": 100_000, "creation_timestamp": int((AT + timedelta(minutes=1)).timestamp() * 1000)}]
    with pytest.raises(ValueError):
        lage._gamma({"rows": rows, "index_price": 100_000, "as_of": AT.isoformat()}, AT)


# --- a wall next to a strike that could not be priced --------------------------------------------------------------------

def test_no_gamma_wall_is_named_next_to_an_unpriced_strike() -> None:
    big = {"instrument_name": "BTC-30DEC26-101000-C", "open_interest": 200, "mark_iv": 0}
    overall = build_gamma_snapshot([CALL, big], 100_000, NOW)["all_expiries"]
    assert overall["call_wall"] is None and overall["walls_known"] is False and overall["regime"] == "UNKNOWN_GAMMA"
    assert overall["oi_walls"]["calls"][0][0] == 101_000.0                       # the open interest itself is known
    far = {"instrument_name": "BTC-30DEC26-150000-C", "open_interest": 200, "mark_iv": 0}
    overall = build_gamma_snapshot([CALL, far], 100_000, NOW, strike_window=0.15)["all_expiries"]
    assert overall["call_wall"] == 100_000.0 and overall["walls_known"] is True   # far outside the wall window: the wall stands


def test_a_sum_floats_cannot_carry_is_not_called_neutral() -> None:
    row = {"instrument_name": "BTC-23DEC26-115000-C", "open_interest": 100, "mark_iv": 20.0}
    at = datetime(2026, 12, 23, 7, 0, tzinfo=timezone.utc)   # one hour before the 08:00 expiry
    overall = build_gamma_snapshot([row], 100_000, at)["all_expiries"]
    assert overall["net_gex_exact"] == 0 and overall["regime"] in ("POSITIVE_GAMMA", "UNKNOWN_GAMMA")


# --- history: unobserved time, expiry, brief changes -------------------------------------------------------------------

def _log(path, minutes, wall, expiry="2026-12-25T08:00:00+00:00"):
    return json.dumps({"symbol": "BTCUSDT", "as_of": (AT + timedelta(minutes=minutes)).isoformat(), "call_wall": wall,
                       "max_pain": 100_000.0, "main_expiry": expiry}) + "\n"


def test_a_snapshot_that_was_not_shown_ends_the_line_in_the_history(tmp_path) -> None:
    gamma_data._LOG_CACHE.clear()
    path = tmp_path / "gamma_levels.jsonl"
    path.write_text(_log(path, 0, 100_000.0) + _log(path, 10, 100_000.0))
    gamma_data.note_unobserved({"as_of": (AT + timedelta(minutes=5)).isoformat()}, "BTCUSDT", path)
    past, open_since = gamma_data.history_drawings(path, "BTCUSDT", 0, AT + timedelta(minutes=11))
    assert open_since["call_wall"]["since"] == (AT + timedelta(minutes=10)).isoformat()
    assert [d["start"] for d in past if d["key"] == "call_wall"] == [AT.isoformat()]
    snap = {"as_of": (AT + timedelta(minutes=15)).isoformat(), "levels": [{"key": "call_wall", "price": 100_000.0}]}
    assert gamma_data.since_from_log(snap, "BTCUSDT", path)["call_wall"]["since"] == (AT + timedelta(minutes=10)).isoformat()
    assert path.read_text().count("\n") == 2                                      # the level log itself keeps its format


def test_the_current_max_pain_line_does_not_take_the_start_of_another_expiry() -> None:
    def snap(minutes, expiry):
        return {"as_of": (AT + timedelta(minutes=minutes)).isoformat(), "main_expiry": {"expiry": expiry},
                "levels": [{"key": "max_pain", "price": 100_000.0}, {"key": "call_wall", "price": 101_000.0}]}
    first = snap(0, "2026-12-25")
    first["level_since"] = gamma_data.level_since(first, None)
    same = gamma_data.level_since(snap(5, "2026-12-25"), first)
    other = gamma_data.level_since(snap(5, "2026-12-26"), first)
    assert same["max_pain"]["since"] == first["as_of"] and other["max_pain"]["since"] == snap(5, "")["as_of"]
    assert other["call_wall"]["since"] == first["as_of"]


def test_a_price_shown_just_before_a_gap_stays_in_the_brief_list() -> None:
    records = [(0.0, {"call_wall": 100_000.0}, None), (300.0, {"call_wall": 105_000.0}, None), (1800.0 + 300, {"call_wall": 100_000.0}, None)]
    runs = gamma_data._level_runs(records, "call_wall")
    assert runs[0]["brief"] == [{"price": 105_000.0, "start": 300.0, "last": 300.0}]


# --- zones and lines on the perpetual's scale ---------------------------------------------------------------------------

ZONE = {"key": "call_wall", "name": "Call Gamma Wall", "level": 100_000.0, "level_on_perp": 100_600.0, "side": "ask",
        "low": 100_600.0, "high": 100_750.0, "wall_low": 100_700.0, "wall_high": 100_750.0, "wall_qty": 500.0, "wall_usd": 5e7,
        "wall_ratio": 8.0, "wall_since_ms": 0}


def test_an_earlier_zone_is_drawn_inside_its_band(tmp_path) -> None:
    gamma_zones._HISTORY_LAST.clear()
    path = tmp_path / "zones.jsonl"
    gamma_zones.record_history(path, "BTCUSDT", {"status": "OK", "zones": [ZONE]}, now=AT)
    gamma_zones.record_history(path, "BTCUSDT", {"status": "OK", "zones": []}, now=AT + timedelta(minutes=5))
    drawn = gamma_zones.history_drawings(path, "BTCUSDT", 0, AT + timedelta(minutes=6))[0]
    assert drawn["price"] == 100_600.0 and drawn["index_level"] == 100_000.0 and drawn["band"][0] <= drawn["price"] <= drawn["band"][1]


def test_zones_compared_without_a_known_distance_say_so() -> None:
    view = {"status": "OK", "as_of": AT.isoformat(), "walls_as_of": AT.isoformat(), "zones": [ZONE], "perp_basis_known": False,
            "gamma_as_of": AT.isoformat(), "gamma_source_as_of": AT.isoformat()}
    drawings, notes = gamma_zones.chart_drawings(view, now=AT)
    assert drawings[0]["perp_basis_known"] is False and any("Zuordnung unsicher" in note for note in notes)
    drawings, notes = gamma_zones.chart_drawings({**view, "perp_basis_known": True}, now=AT)
    assert "perp_basis_known" not in drawings[0] and not any("unsicher" in note for note in notes)


def test_the_flip_text_reads_the_scale_of_its_chart() -> None:
    T = chart_reading.TEXT["de"]
    line = {"flips": [{"price": 100_000, "direction": "POS_TO_NEG"}], "flip_search": [85_000, 115_000], "perp_ratio": 1.006}
    assert chart_reading._flip_text(T, line, 100_300) == T["o_flip_neg"]                                   # spot chart: as it is
    assert chart_reading._flip_text(T, {**line, "chart_scale": "perp"}, 100_300) == T["o_flip_pos"]       # perp chart: 99,701.79
    assert chart_reading._flip_text(T, {**line, "chart_scale": "perp_unknown"}, 100_300) == T["o_flip_neg"] + T["o_flip_basis"]


# --- option levels that did not exist yet ------------------------------------------------------------------------------

def test_an_option_zone_counts_no_rejection_from_before_it_existed() -> None:
    from src.research_lab.ki_entry import zones
    start = 10_000.0
    wall = {"group": "gamma", "label": "Opt Call Gamma Wall", "price": 100_000.0,
            "start": datetime.fromtimestamp(start, timezone.utc).isoformat()}
    candle = {"open": 99_900.0, "high": 100_010.0, "low": 99_850.0, "close": 99_900.0}
    before = [{**candle, "time": start - 900 * n} for n in (3, 2, 1)]
    after = [{**candle, "time": start + 900 * n} for n in (0, 1, 2)]
    model = {"drawings": [wall]}
    old = zones.build(model, 99_950.0, before)[0]
    new = zones.build(model, 99_950.0, after)[0]
    assert old["rejections"] == 0 and old["strength"] == 3.0
    assert new["rejections"] == zones.rejections(new, after) and new["strength"] == 3.0 + min(zones.REACT_MAX, new["rejections"] * zones.REACT_EACH)
    day = {"group": "day", "label": "PDH", "price": 100_000.0}
    assert zones.build({"drawings": [wall, day]}, 99_950.0, before)[0]["rejections"] == zones.rejections(old, before)   # a mixed zone keeps them
    assert zones.build(model, 99_950.0, before, known_by=start - 1) == []                                              # not known at that close


# --- floats (constructed) and the package reload -------------------------------------------------------------------------

def test_factors_outside_the_normal_float_range_make_the_sign_unknown() -> None:
    quotes = [OptionQuote(100_000, NOW + timedelta(days=365), True, 1e300, 0.5, multiplier=1e-321),
              OptionQuote(100_000, NOW + timedelta(days=365), False, 1.1e-21, 0.5)]
    with pytest.raises(FlipSearchIncomplete):
        gex._terms(gex.live_quotes(quotes, NOW), 0.0)


def test_the_mantissa_is_smaller_by_its_own_error() -> None:
    terms = gex._terms(gex.live_quotes([OptionQuote(100_000, NOW + timedelta(days=30), True, 10, 0.5)], NOW), 0.0)
    value, _ = gex._scaled(terms, 100_000.0)
    assert 0 < value < 1.0 and value == pytest.approx(1.0, rel=1e-9)


def test_s41_stays_locked_when_the_package_is_loaded_again() -> None:
    import sys
    from src.research_lab import forward
    importlib.reload(forward)
    importlib.reload(forward)
    assert sum(type(finder).__name__ == "_S41Finder" for finder in sys.meta_path) == 1
    module = importlib.reload(importlib.import_module("src.research_lab.forward.gamma_callwall"))
    assert module.summarize(["gehalten"] * 30, ["gebrochen"] * 30, 60, 0)["verdict"] == "NICHT_VALIDIERT"


def test_s41_lock_also_holds_when_the_frozen_file_is_run_directly(tmp_path) -> None:
    """Uzi 24.12.2026 "sperre zu": a direct start of the frozen file used to print the frozen rule's verdict."""
    import runpy
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = root / "src/research_lab/forward/gamma_callwall.py"
    log = tmp_path / "empty.jsonl"
    log.write_text("")  # no snapshots: nothing is fetched and nothing of the study is evaluated
    for cwd in (root, tmp_path):
        out = subprocess.run([sys.executable, str(script), "--log", str(log)], cwd=cwd, capture_output=True, text=True, check=True)
        result = json.loads(out.stdout)
        assert result["verdict"] == "NICHT_VALIDIERT" and result["verdict_frozen_rule"] == "ZU_WENIG_DATEN"
    namespace = runpy.run_path(str(script), run_name="anything")
    assert namespace["summarize"]([], [], 0, 0)["verdict"] == "NICHT_VALIDIERT"
    module = importlib.import_module("src.research_lab.forward.gamma_callwall")
    locked = module.summarize([], [], 0, 0)  # the import is locked once, not twice
    assert locked["verdict"] == "NICHT_VALIDIERT" and locked["verdict_frozen_rule"] == "ZU_WENIG_DATEN"


def test_unsettled_stretch_is_english_on_the_public_page() -> None:
    from src.dashboard import public_en

    german = ("Gamma-Zustand: Modell-GEX am Indexpreis POSITIV (Händler-Absicherung könnte Bewegungen dämpfen). "
              "Vorzeichenwechsel bei steigendem Preis (±15 %): 46,986 (− → +); 1 sehr schmale Stelle(n) mit unbekanntem Vorzeichen bei 46,986.37. "
              "Schätzung, Annahme: Händler long Calls, short Puts; Open Interest 8 h alt.")
    text = public_en.english_note(german)
    assert text is not None and "sehr schmale" not in text and "very narrow stretch(es) with unknown sign at 46,986.37" in text
