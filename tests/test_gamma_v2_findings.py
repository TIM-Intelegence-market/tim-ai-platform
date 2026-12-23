"""Gamma V2: one reproducible regression test per finding of the Phase A/B report (E-01 ... E-18).

Fixed findings are ordinary tests. Findings whose correction is NOT part of the released packages G-1 to G-4 are
strict ``xfail`` tests: they reproduce the defect today and turn the suite red as soon as it is fixed without the
marker being removed. They are open defects, not passed checks."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.dashboard import gamma_data, gamma_zones, legend
from src.dashboard.chart_live import _gex_view
from src.dashboard.public_en import english_chart_model
from src.options_gamma import OptionQuote, build_gamma_snapshot, compute_gex_profile
from src.options_gamma import levels as register
from src.options_gamma.gex import NEG_TO_POS
from src.options_gamma.greeks import bs_gamma
from src.options_gamma.snapshot import OI_DELAY_HOURS, flip_nearest, flip_note
from src.orderflow_scenario.positioning import interpret_gamma, parse_context
from src.research_lab.forward import gamma_callwall

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = json.loads((ROOT / "tests/fixtures/options_gamma/deribit_book_summary_sample.json").read_text())
AS_OF = datetime.fromisoformat(FIXTURE["as_of"])
SPOT = FIXTURE["index_price"]
JS = (ROOT / "src/dashboard/assets/tim_chart.js").read_text()


def _snapshot(rows=None) -> dict:
    return build_gamma_snapshot(rows or FIXTURE["result"], SPOT, AS_OF)


def _english(note: str) -> str:
    return english_chart_model({"groups": {}, "candles": [], "drawings": [], "notes": [note]})["notes"][0]


def test_e01_s41_is_marked_not_validated_and_its_originals_are_unchanged() -> None:
    status = (ROOT / "docs/research_lab/studien/S41_STATUS_NICHT_VALIDIERT.md").read_text()
    assert "NICHT VALIDIERT" in status and "Open-Interest" in status and "Gamma-Exposure" in status
    for path, digest in (("docs/research_lab/studien/S41_GAMMA_CALLWALL_VORWAERTS_PRAEREGISTRIERUNG.md",
                          "15e2ba341d10bd5c26fb40f8f43b18aebefca17d0dde1776f03551c67b07504c"),
                         ("src/research_lab/forward/gamma_callwall.py",
                          "54cf26a0e9004da12e1d7a53c16635b22a78076ba14f751f83731551be68a84d")):
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest
    assert gamma_callwall.FROZEN
    # The defect itself: the logged feature is the gamma wall, which differs from the OI wall.
    near = AS_OF + timedelta(days=3)
    rows = [{"instrument_name": f"BTC-{near:%-d%b%y}-81000-C".upper(), "open_interest": 50.0, "mark_iv": 40.0},
            {"instrument_name": f"BTC-{(AS_OF + timedelta(days=180)):%-d%b%y}-100000-C".upper(), "open_interest": 60.0, "mark_iv": 40.0}]
    snap = build_gamma_snapshot(rows, 80_000, AS_OF)
    record = gamma_data.level_record(snap, "BTCUSDT")
    assert record["call_wall"] == 81_000 and record["oi_walls"]["calls"][0][0] == 100_000
    assert record["definitions"]["call_wall"] == "call_gamma_wall"


@pytest.mark.xfail(strict=True, reason="E-02: scenarios for the dealer position are package G-5")
def test_e02_the_snapshot_reports_how_the_regime_depends_on_the_positioning_assumption() -> None:
    assert "scenarios" in _snapshot()["all_expiries"]


def test_e02_the_assumption_is_stated_prominently_until_then() -> None:
    assert "ANNAHME, nicht beobachtet" in JS and "ASSUMPTION, not observed" in JS
    assert "Annahme" in gamma_data.state_note(_snapshot())
    assert _snapshot()["analysis_input"]["assumption"] == register.ASSUMPTION
    assert "Modellannahme, nicht beobachtet" in legend.__loader__.get_source(legend.__name__)


def test_e03_no_text_claims_an_effect_as_fact_or_ties_it_to_above_or_below_the_flip() -> None:
    texts = "".join((ROOT / p).read_text() for p in (
        "src/dashboard/assets/tim_chart.js", "src/dashboard/legend.py", "src/dashboard/gamma_data.py",
        "src/options_gamma/snapshot.py", "src/options_gamma/observations.py", "src/dashboard/chart_reading.py",
        "src/dashboard/move_context.py", "src/orderflow_scenario/positioning.py"))
    for claim in ("darüber dämpfen Händler", "moves get amplified", "Ausschläge werden verstärkt",
                  "Ausschläge werden gedämpft", "above_gamma_flip_dealer_hedging", "where option dealers tend to amplify"):
        assert claim not in texts


def _two_flips() -> list[OptionQuote]:
    near, far = AS_OF + timedelta(days=1), AS_OF + timedelta(days=90)
    return [OptionQuote(92_000, near, False, 3000, 0.5), OptionQuote(108_000, near, True, 3000, 0.5),
            OptionQuote(100_000, far, True, 2000, 0.5), OptionQuote(100_000, far, False, 1000, 0.5)]


def test_e03_the_gamma_state_note_is_translated_for_the_public_view() -> None:
    english = _english(gamma_data.state_note(_snapshot()))
    assert english.startswith("Gamma state: model GEX") and "assumption" in english


def test_e04_profile_and_snapshot_use_the_same_flip_rule() -> None:
    quotes = _two_flips()
    assert compute_gex_profile("BTC", 100_000, AS_OF, quotes).gamma_flip == pytest.approx(flip_nearest(quotes, 100_000, AS_OF), rel=2e-3)


def test_e04_statements_follow_the_direction_of_the_crossing() -> None:
    # Positive below 90k, negative above: "above the flip = dampening" would be exactly wrong here.
    raw = {"gamma_flip": 90_000, "net_gex": -1.0, "flip_search_low": 76_500, "flip_search_high": 103_500,
           "gamma_flips": [{"price": 90_000, "direction": "POS_TO_NEG"}]}
    gamma = parse_context({"gamma": raw}).gamma
    above = [s.text for s in interpret_gamma(gamma, __import__("decimal").Decimal("95000"))[0]]
    below = [s.text for s in interpret_gamma(gamma, __import__("decimal").Decimal("85000"))[0]]
    assert any("model_gex_negative" in t for t in above) and any("model_gex_positive" in t for t in below)
    # Without the crossings nothing is claimed about an effect.
    bare = parse_context({"gamma": {"gamma_flip": 90_000}}).gamma
    assert not any("model_gex" in s.text for s in interpret_gamma(bare, __import__("decimal").Decimal("95000"))[0])
    assert "darunter positiv, darüber negativ" in flip_note([{"price": 90_000, "direction": "POS_TO_NEG"}], 90_000)
    assert "darunter negativ" in flip_note([{"price": 1.0, "direction": NEG_TO_POS}], 1.0)


def test_e05_each_quantity_has_its_own_column_and_labelled_maximum() -> None:
    assert "vMax" not in JS and "column.fmt(max)" in JS and "columns.forEach" in JS


def test_e06_volume_is_volume_and_never_turned_into_exposure() -> None:
    rows = [{**r, "volume": 10.0} if r["instrument_name"].endswith("-C") else r for r in FIXTURE["result"]]
    profile = _snapshot(rows)["gex_profile"]
    assert profile["columns"] == ["strike", "call_gex", "put_gex", "call_oi", "put_oi", "call_volume", "put_volume"]
    traded = [r for r in profile["strikes"] if r[5]]
    assert traded and all(r[5] % 10 == 0 for r in traded)  # plain contract counts, not USD exposure


def test_e07_one_definition_per_level_id() -> None:
    levels = _snapshot()["levels"]
    assert {item["level_id"] for item in levels} <= set(register.REGISTER)
    assert len({item["level_id"] for item in levels}) == len(levels)
    for item in levels:
        assert item["definition"] and item["unit"] and item["source"] and item["computed_at"] and item["expiry_scope"]
    names = {item["level_id"]: item["name"] for item in levels}
    assert names["call_gamma_wall"] == "Call Gamma Wall" and names["call_oi_wall"] == "Call-OI-Wand"


def test_e08_the_level_log_names_its_schema_and_definitions() -> None:
    record = gamma_data.level_record(_snapshot(), "BTCUSDT")
    assert record["schema"] == register.LOG_SCHEMA and record["definitions"]["put_wall"] == "put_gamma_wall"


def test_e09_every_order_book_cause_has_its_own_message_in_both_languages() -> None:
    notes = list(gamma_zones.BOOK_NOTES.values()) + [gamma_zones.READER_STOPPED_NOTE]
    english = [_english(f"Gamma-Zonen: {note}.") for note in notes]
    assert len(set(notes)) == len(notes) == len(set(english))
    assert not any("without an English text" in text for text in english)


def test_e09_a_reader_still_working_through_the_day_file_says_so() -> None:
    """Root cause seen on 23.12.2026: no applied row yet was reported as "no archive", so main.py waited 60 s
    instead of 5 s between 4 MB steps."""
    view = gamma_zones.build(None, {"last_event_ms": None, "caught_up": False, "synced": False}, AS_OF)
    assert view["status"] == "CATCHING_UP"
    assert gamma_zones.build(None, {"last_event_ms": None, "caught_up": True}, AS_OF)["status"] == "NO_BOOK_EVENT"


def test_e09_folder_problems_are_told_apart(tmp_path) -> None:
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") == "NO_ARCHIVE_FOLDER"
    (tmp_path / "BTCUSDT").mkdir()
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") == "ARCHIVE_EMPTY"
    segment = tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz"
    segment.mkdir()  # something that cannot be opened as a file, also for root
    assert gamma_zones.archive_status(tmp_path, "BTCUSDT") == "ARCHIVE_UNREADABLE"


@pytest.mark.xfail(strict=True, reason="E-10: index/perpetual basis is not shown (not in G-1 to G-4)")
def test_e10_the_snapshot_shows_the_basis_between_index_and_perpetual() -> None:
    assert "perp_basis" in _snapshot()


@pytest.mark.xfail(strict=True, reason="E-11: 15-minute smoothing of past levels (package G-6)")
def test_e11_a_level_that_stood_five_minutes_is_in_the_history() -> None:
    t = AS_OF.timestamp()
    records = [(t + 300 * i, {"call_wall": price}, None) for i, price in enumerate((80_000, 80_000, 90_000, 80_000, 80_000))]
    assert 90_000 in {run["price"] for run in gamma_data._level_runs(records, "call_wall")}


def test_e12_the_chart_gets_source_time_and_open_interest_delay() -> None:
    view = _gex_view({**_snapshot(), "source_as_of": "2026-12-23T16:00:00+00:00"})
    assert view["source_as_of"] == "2026-12-23T16:00:00+00:00" and view["oi_delay_hours"] == 8


@pytest.mark.xfail(strict=True, reason="E-13: no minimum remaining time / separate 0DTE profile (package G-6)")
def test_e13_one_contract_a_second_before_expiry_does_not_outweigh_a_hundred_monthly_ones() -> None:
    monthly = OptionQuote(100_000, AS_OF + timedelta(days=30), True, 100, 0.5)
    expiring = OptionQuote(100_000, AS_OF + timedelta(seconds=1), True, 1, 0.5)
    base = compute_gex_profile("BTC", 100_000, AS_OF, [monthly]).net_gex
    assert compute_gex_profile("BTC", 100_000, AS_OF, [monthly, expiring]).net_gex < 2 * base


def test_e14_contract_specification_is_stated_with_its_source() -> None:
    spec = _snapshot()["contract_spec"]
    assert "23.12.2026" in spec["source"] and spec["unit"] == "1 contract = 1 BTC, inverse option"


def test_e15_vanna_and_charm_are_not_fed_into_chart_or_analysis_without_evidence() -> None:
    assert not any(k in json.dumps(_snapshot()) for k in ("vanna", "charm"))


@pytest.mark.xfail(strict=True, reason="E-16: gamma uses the index price, Deribit's own greeks use the expiry's underlying")
def test_e16_long_dated_gamma_matches_the_exchange_on_the_price_tim_uses() -> None:
    fixture = json.loads((ROOT / "tests/fixtures/options_gamma/deribit_ticker_greeks_2026-12-23.json").read_text())
    name, stamp, _underlying, iv, _delta, gamma, _rate, index = fixture["rows"][4]
    expiry = datetime(2027, 9, 24, 8, tzinfo=timezone.utc)
    years = (expiry.timestamp() - stamp / 1000) / (365 * 86400)
    assert bs_gamma(index, 46_000, years, iv / 100) == pytest.approx(gamma, rel=0.01)  # today about 4 % off


def test_e17_the_eight_hour_delay_of_open_interest_is_disclosed() -> None:
    assert _snapshot()["open_interest_delay_hours"] == OI_DELAY_HOURS == 8
    assert "8 h" in JS and "8 h" in gamma_data.state_note(_snapshot())


def test_e18_a_repeated_instrument_is_not_counted_twice() -> None:
    doubled = _snapshot(FIXTURE["result"] + FIXTURE["result"])
    assert doubled["all_expiries"]["open_interest"] == _snapshot()["all_expiries"]["open_interest"]
