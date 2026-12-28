import copy
import json
from datetime import datetime, timezone

from src.dashboard import basis_view as bv
from src.dashboard import btc_views
from src.dashboard.public_en import desk_page
from src.research_lab.kontext import basis
from tests.test_market_stand import _desk

HOUR = datetime(2026, 12, 26, 21, tzinfo=timezone.utc).timestamp()


def _n(wert, rang=50.0, wort="normal", **extra):
    return {"wert": wert, "rang": rang, "wort": wort, "kurz": False, **extra}


ROW = {"stunde": "2026-12-26T21:00:00+00:00", "fragen": {
    "bewegung": {"schwankung_24h": _n(2.31, 23.5, "niedrig"), "spanne_24h": _n(3.31, 16.4, "niedrig"), "dvol": _n(61.43)},
    "umsatz": {"spot_24h": _n(823_272_135.0, 14.4, "niedrig"), "perp_24h": _n(8_177_028_398.0, 12.2, "niedrig"), "optionen_24h": _n(7_416_958.0, 2.2, "sehr niedrig")},
    "druck": {"spot_delta_24h": _n(-23_804_646.0), "perp_delta_24h": _n(95_788_652.0), "optionen_delta_24h": _n(-400_914.0),
              "coinbase_aufschlag": _n(-0.076, None, None, kurz=True)},
    "positionen": {"oi_binance": _n(116_723.86, 86.9, "hoch"), "oi_binance_24h": _n(0.84), "oi_bybit": _n(71_287.11), "oi_bybit_24h": _n(0.2),
                   "funding": _n(0.0019), "liq_long_24h": _n(16_801_174.0), "liq_short_24h": _n(15_944_506.0)},
    "hindernisse": {"tiefe_kauf": _n(1.24e8, None, None), "tiefe_verkauf": _n(1.05e8, None, None), "tiefe_ueberhang": _n(1.9e7, None, None),
                    "mauer_unten": {"wert": 22_054_594, "von": 48_800.0, "bis": 48_850.0}, "mauer_oben": {"wert": None, "keine": "x"},
                    "gamma": _n(2e7, 40.0, "normal", kurz=True, zone_unten=46_000.0, zone_oben=50_000.0),
                    "volumen_profil": {"wert": 49_375.0, "unten": 48_800.0, "oben": 49_700.0}}}}


def _write(folder, *rows, day="2026-12-26"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{day}.jsonl").write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))


def test_load_takes_the_newest_whole_row_and_no_later_one(tmp_path):
    later = {**ROW, "stunde": "2026-12-26T23:00:00+00:00"}
    _write(tmp_path, ROW, later, '{"stunde": "2026-12-2', "[]", "{}")
    assert bv.load(tmp_path, HOUR + 700)["hour"] == HOUR
    assert bv.load(tmp_path, HOUR + 2 * 3600 + 700)["hour"] == HOUR + 7200
    assert bv.load(tmp_path, HOUR + 30 * 3600) is None  # older than a day
    assert bv.load(tmp_path / "none", HOUR) is None


def test_every_number_of_the_producer_has_a_name(tmp_path):
    produced = basis.build(basis.Sources(tmp_path, tmp_path, (tmp_path,), tmp_path, tmp_path), datetime.fromtimestamp(HOUR, timezone.utc), lambda url: [])
    assert {k for numbers in produced["fragen"].values() for k in numbers} == set(bv.NUMBERS)
    assert set(produced["fragen"]) == set(bv.QUESTIONS)
    text = bv.block("en", {**produced, "hour": HOUR}, HOUR)  # nothing available: said, not invented
    assert text.count("bs-v'>missing<") == len(bv.NUMBERS) and "calm" not in text


def test_block_keeps_its_own_time_and_says_it_is_no_direction_or_signal():
    row = {**ROW, "hour": HOUR}
    de, en = bv.block("de", row, HOUR + 700), bv.block("en", row, HOUR + 700)
    assert "Stand 26.12. 22:00 Berlin, jede Stunde neu" in de
    assert "Beschreibung, keine Richtung und kein Signal" in de
    assert "As of 26.12. 22:00 Berlin, new every hour" in en
    assert "A description, not a direction and not a signal" in en


def test_summary_in_both_languages():
    row = {**ROW, "hour": HOUR}
    de, en = bv.block("de", row, HOUR + 700), bv.block("en", row, HOUR + 700)
    for part in ("<b>ruhig</b>", "2,3 %", "Perp 8,18 Mrd. $, Spot 823 Mio. $", "uneinig: Käufer führen bei Perp, Verkäufer bei Spot, nicht ungewöhnlich stark",
                 "Perp +96 Mio. $, Spot −24 Mio. $", "116.724 BTC", "48.800–48.850 (22 Mio. $)", "keine, die 30 Minuten steht", "26.12. 22:00", "Verkaufsmauer: keine", "noch kein Vergleich"):
        assert part in de, part
    for part in ("<b>calm</b>", "2.3%", "Perp $8.18bn, Spot $823m", "Perp +$96m, Spot −$24m", "116,724 BTC", "open interest: high", "46,000 / 50,000", "not a signal"):
        assert part in en, part
    assert "ALT" not in de and "OLD" not in en


def test_unusual_pressure_and_same_side():
    row = copy.deepcopy({**ROW, "hour": HOUR})
    row["fragen"]["druck"]["spot_delta_24h"] = _n(5e8, 97.0, "sehr hoch")
    assert "buyers lead in spot and perp, unusually strong in spot" in bv.block("en", row, HOUR)
    row["fragen"]["druck"]["spot_delta_24h"] = _n(1e6, 3.0, "sehr niedrig")  # little buying after a month of heavy buying
    assert "buyers lead in spot and perp, not unusually strong" in bv.block("en", row, HOUR)
    row["fragen"]["druck"]["spot_delta_24h"] = _n(1e6, None, None)
    assert "no comparison yet" in bv.sentence("en", row, HOUR)


def test_a_number_without_rank_is_not_called_missing_and_small_amounts_are_no_zero():
    row = copy.deepcopy({**ROW, "hour": HOUR})
    row["fragen"]["positionen"]["oi_binance"] = _n(116_723.86, None, None)
    row["fragen"]["positionen"]["liq_long_24h"] = _n(40_000.0)
    text = bv.block("en", row, HOUR)
    assert "open interest: no comparison yet" in text and "$40k longs" in text
    assert bv._usd(-30_000, True, True) == "−30 Tsd. $" and bv._usd(-400_914, False, True) == "−$0.4m"


def test_old_picture_is_marked_and_not_in_the_morning_line():
    row = {**ROW, "hour": HOUR}
    assert "OLD, no new picture since" in bv.block("en", row, HOUR + 3 * 3600)
    assert bv.sentence("en", row, HOUR + 3 * 3600) == ""
    assert bv.sentence("en", row, HOUR + 700) == ("movement calm, volume low, open interest: high; "
                                                  "split: buyers lead in perp, sellers in spot, not unusually strong")


def _pages(monkeypatch, tmp_path, *rows):
    monkeypatch.setenv("TIM_KONTEXT_DIR", str(tmp_path))
    monkeypatch.setattr(bv.time, "time", lambda: HOUR + 700)
    if rows:
        _write(tmp_path / "basis", *rows)
    desk = _desk()
    return [desk_page(desk, "en"), btc_views.page(desk, None, "en", now=HOUR + 700)]


def test_both_pages_show_the_block(tmp_path, monkeypatch):
    for html in _pages(monkeypatch, tmp_path, ROW):
        assert html.count("Market picture from all recorded data") == 1 and "<b>calm</b>" in html and "id='tc-basis' data-fresh" in html


def test_pages_load_without_a_picture_and_with_an_odd_one(tmp_path, monkeypatch):
    for html in _pages(monkeypatch, tmp_path):
        assert "No current picture" in html
    for question, key, item in (("bewegung", "schwankung_24h", 5), ("hindernisse", "mauer_unten", {"wert": 1}),
                                ("hindernisse", "volumen_profil", {"wert": 1, "unten": None, "oben": 2}), ("umsatz", "perp_24h", _n(1.0, 5, [1]))):
        row = copy.deepcopy(ROW)
        row["fragen"][question][key] = item
        for html in _pages(monkeypatch, tmp_path, row):
            assert "No current picture" in html, key
        assert bv.sentence("en") == "" or question == "hindernisse"
