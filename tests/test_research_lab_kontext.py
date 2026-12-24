import gzip
import json
import threading
from datetime import datetime, timezone

from src.options_gamma import recorder as options_recorder
from src.research_lab.kontext import lage, quellen

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)

ANSWERS = {
    "bybit_ticker": {"result": {"list": [{"fundingRate": "0.0001", "openInterestValue": "3000000000", "indexPrice": "47000"}]}},
    "okx_funding": {"data": [{"fundingRate": "0.00005"}]},
    "okx_oi": {"data": [{"oiUsd": "1500000000"}]},
    "coinbase_ticker": {"price": "47094.0"},
    "kraken_ticker": {"result": {}},
    "deribit_dvol": {"result": {"data": [[1, 66.0, 66.5, 65.9, 66.4]]}},
}


def _fetch_for(now_ms=NOW_MS):
    by_url = {url: ANSWERS[name] for name, url in quellen.sources(now_ms).items()}
    return lambda url: by_url[url]


def test_poll_once_stores_raw_answers_and_survives_one_failing_source():
    good = _fetch_for()

    def fetch(url):
        if "okx.com/api/v5/public/funding" in url:
            raise OSError("boom")
        return good(url)

    rows = {r["source"]: r for r in quellen.poll_once(fetch, NOW_MS)}
    assert rows["bybit_ticker"]["ok"] and rows["bybit_ticker"]["data"] == ANSWERS["bybit_ticker"]
    assert rows["okx_funding"]["ok"] is False and "OSError" in rows["okx_funding"]["error"]
    assert len(rows) == 6


def test_append_read_roundtrip_one_file_per_utc_day(tmp_path):
    quellen.append(quellen.poll_once(_fetch_for(), NOW_MS), tmp_path)
    quellen.append(quellen.poll_once(_fetch_for(NOW_MS + 60_000), NOW_MS + 60_000), tmp_path)
    assert (tmp_path / "quellen" / "2026-12-23.jsonl.gz").exists()
    assert len(quellen.read_day(tmp_path, NOW_MS)) == 12


def test_run_stops_on_seconds(tmp_path):
    written = quellen.run(tmp_path, threading.Event(), interval=0.0, fetch=lambda url: {"x": 1}, seconds=0.0)
    assert written == 6


def test_session_borders():
    assert [lage.session(h) for h in (0, 7, 8, 12, 13, 20, 21, 23)] == ["ASIA", "ASIA", "EUROPE", "EUROPE", "US", "US", "LATE", "LATE"]


def _rows(prices):
    out = []
    for i, p in enumerate(prices):
        out.append({"source": "coinbase_ticker", "recv_ms": NOW_MS - (len(prices) - i), "ok": True, "data": {"price": str(p)}})
    for name in ("bybit_ticker", "okx_funding", "okx_oi", "deribit_dvol"):
        out.append({"source": name, "recv_ms": NOW_MS, "ok": True, "data": ANSWERS[name]})
    return out


def test_build_row_without_options_marks_gap_not_guess():
    row = lage.build_row(NOW, _rows([47000, 47200, 47100]), None)
    assert row["session"] == "EUROPE" and row["price"] == 47100.0
    assert (row["day_low"], row["day_high"], row["range_rows"]) == (47000.0, 47200.0, 3)
    assert row["range_pos"] == 0.5
    assert row["funding_bybit"] == 0.0001 and row["funding_okx"] == 0.00005
    assert row["oi_usd_bybit"] == 3e9 and row["oi_usd_okx"] == 1.5e9 and row["dvol"] == 66.4
    assert row["coinbase_premium_pct"] == round((47100 / 47000 - 1) * 100, 4)
    assert row["gamma"] is None and "gamma: no input" in row["gaps"]


def test_build_row_empty_day_is_all_gaps():
    row = lage.build_row(NOW, [], None)
    assert row["price"] is None and row["range_pos"] is None and row["range_rows"] == 0
    assert any(g.startswith("price") for g in row["gaps"])


def test_bad_numbers_become_null():
    rows = _rows([47000])
    rows[1]["data"] = {"price": "nan"}
    assert lage.build_row(NOW, [r for r in rows if r["source"] != "coinbase_ticker"] + [rows[1]], None)["price"] is None


def test_run_once_writes_hourly_line_with_gamma(tmp_path):
    quellen.append(_rows([47000, 47100]), tmp_path)
    expiry = "BTC-26JAN27-50000-C"
    snap = {"source": "x", "currency": "BTC", "as_of": NOW.isoformat(), "index_price": 47000.0,
            "rows": [{"instrument_name": f"BTC-26JAN27-{k}-{t}", "open_interest": 50.0, "mark_iv": 55.0}
                     for k in (40000, 45000, 50000, 55000) for t in ("C", "P")]}
    options_recorder.append(snap, tmp_path / "opt")
    out = lage.run_once(tmp_path, tmp_path / "opt", NOW)
    row = json.loads(out.read_text().splitlines()[-1])
    assert row["gamma"] is not None and row["gamma"]["regime"].endswith("GAMMA")
    assert row["hour_utc"] == "2026-12-23T12:00:00+00:00"


def test_truncated_last_gzip_member_keeps_earlier_rows(tmp_path):
    quellen.append(quellen.poll_once(_fetch_for(), NOW_MS), tmp_path)
    path = quellen.day_file(tmp_path, NOW_MS)
    cut = gzip.compress(b'{"source":"x","recv_ms":1,"ok":true}\n')[:-6]
    with path.open("ab") as handle:
        handle.write(cut)
    assert len(quellen.read_day(tmp_path, NOW_MS)) == 6


def test_recv_ms_is_taken_per_source_and_rolls_the_day(tmp_path, monkeypatch):
    import itertools
    midnight = int(datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp() * 1000)
    ticks = itertools.count(midnight - 2_000, 1_000)  # 2 s before midnight, one second per call
    monkeypatch.setattr(quellen.time, "time", lambda: next(ticks) / 1000)
    rows = quellen.poll_once(lambda url: {"x": 1})
    quellen.append(rows, tmp_path)
    assert len({r["recv_ms"] for r in rows}) == 6
    assert (tmp_path / "quellen" / "2026-12-23.jsonl.gz").exists() and (tmp_path / "quellen" / "2026-12-24.jsonl.gz").exists()


def test_num_rejects_bool_and_non_positive_prices():
    assert lage._num(True) is None and lage._num("-1", positive=True) is None and lage._num("-0.0001") == -0.0001
    row = lage.build_row(NOW, [{"source": "coinbase_ticker", "recv_ms": 1, "ok": True, "data": {"price": "-1"}}], None)
    assert row["price"] is None


def test_odd_bybit_shape_becomes_gap_not_exception():
    rows = [{"source": "bybit_ticker", "recv_ms": 1, "ok": True, "data": {"result": {"list": [None]}}}]
    row = lage.build_row(NOW, rows, None)
    assert row["funding_bybit"] is None and "funding_bybit: no input" in row["gaps"]


def test_stale_gamma_is_dropped_with_gap(tmp_path):
    snap = {"source": "x", "currency": "BTC", "as_of": "2026-12-23T08:00:00+00:00", "index_price": 47000.0,
            "rows": [{"instrument_name": f"BTC-26JAN27-{k}-{t}", "open_interest": 50.0, "mark_iv": 55.0}
                     for k in (40000, 45000, 50000, 55000) for t in ("C", "P")]}
    row = lage.build_row(NOW, [], snap)
    assert row["gamma"] is None and any("stale" in g for g in row["gaps"])


def test_rows_received_after_the_evaluated_time_are_not_used():
    later = NOW_MS + 60_000
    rows = _rows([47000, 47100]) + [
        {"source": "coinbase_ticker", "recv_ms": later, "ok": True, "data": {"price": "99999"}},
        {"source": "deribit_dvol", "recv_ms": later, "ok": True, "data": {"result": {"data": [[1, 1, 1, 1, 123.0]]}}},
        {"source": "okx_oi", "ok": True, "data": {"data": [{"oiUsd": "7"}]}},       # no receipt time: cannot be placed
    ]
    row = lage.build_row(NOW, rows, None)
    assert row["price"] == 47100.0 and row["dvol"] == 66.4 and row["day_high"] == 47100.0
    assert row["oi_usd_okx"] == 1.5e9
