"""S63 Datenlader: ohne Netz, mit künstlichen Archiven."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import date, datetime, timezone

import pytest

from src.research_lab.studies import s63_daten as sd
from src.research_lab.studies.s40_daten import HoldoutRefused, _day_ms

DAY = date(2021, 3, 1)
T = _day_ms(DAY)


def _zip(rows: list[tuple]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "\n".join(",".join(map(str, r)) for r in rows))
    return buf.getvalue()


def test_orders_join_same_millisecond_and_side_only():
    trades = [(T + 5, 50_000.0, 1.0, 1), (T + 5, 50_010.0, 1.5, 1),   # eine Kauforder, 125.015 USD
              (T + 5, 50_000.0, 1.9, -1),                              # andere Seite, 95.000 USD: zu klein
              (T + 6, 50_000.0, 2.0, -1),                              # genau 100.000 USD: zählt
              (T + 7, 50_000.0, 1.0, 1), (T + 8, 50_000.0, 1.5, 1)]    # zwei Millisekunden: zwei kleine Orders
    rows, seen = sd.large_orders(trades, DAY)
    assert seen == 6
    assert [(r[0] - T, r[2], r[3]) for r in rows] == [(5, 2.5, 1), (6, 2.0, -1)]
    assert rows[0][1] == pytest.approx(125_015 / 2.5)


def test_orders_drop_other_days_and_refuse_holdout():
    assert sd.large_orders([(T - 1, 5e4, 9.0, 1)], DAY) == ([], 0)
    with pytest.raises(HoldoutRefused):
        sd.large_orders([(sd.HOLDOUT_START_MS, 9e4, 9.0, 1)], date(2024, 12, 31))


def test_day_is_stored_once_checked_and_raw_zip_not_kept(tmp_path):
    archive = _zip([(1, "50000", "3", 1, 1, T + 10, "true"), (2, "50000", "1", 2, 2, T + 11, "false")])
    calls = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        name = url.rsplit("/", 1)[1].removesuffix(".CHECKSUM")
        return f"{hashlib.sha256(archive).hexdigest()}  {name}\n".encode() if url.endswith("CHECKSUM") else archive

    first = sd.load_orders_day(tmp_path, DAY, fetch)
    assert first["orders"] == 1 and len(calls) == 2
    assert sd.load_orders_day(tmp_path, DAY, fetch) == first and len(calls) == 2
    assert sd.read_orders(tmp_path, DAY) == [(T + 10, 50_000.0, 3.0, -1)]
    assert not list(tmp_path.rglob("*.zip"))
    assert sd.read_orders(tmp_path, date(2021, 3, 2)) is None
    next(tmp_path.rglob("*.csv.gz")).write_bytes(b"x")
    with pytest.raises(ValueError, match="verändert"):
        sd.read_orders(tmp_path, DAY)


def test_holdout_day_is_refused_before_any_request(tmp_path):
    def fetch(url: str) -> bytes:
        raise AssertionError("keine Anfrage erlaubt")

    with pytest.raises(HoldoutRefused):
        sd.load_orders_day(tmp_path, date(2025, 1, 1), fetch)
    assert max(r.end_ms for r in [*sd.kline_refs(sd.Market.USDM, "1m"), *sd.funding_refs(), *sd.oi_refs()]) == sd.HOLDOUT_START_MS


def _yahoo(rows: list[tuple[datetime, float | None]]) -> bytes:
    return json.dumps({"chart": {"result": [{"timestamp": [int(t.timestamp()) for t, _ in rows],
                                              "indicators": {"quote": [{"close": [c for _, c in rows]}]}}]}}).encode()


def test_yahoo_uses_new_york_days_skips_empty_and_refuses_2025():
    u = timezone.utc
    body = _yahoo([(datetime(2021, 3, 1, 5, tzinfo=u), 90.0), (datetime(2021, 3, 2, 5, tzinfo=u), None),
                   (datetime(2021, 3, 3, 14, 30, tzinfo=u), 91.8)])
    values = sd.parse_yahoo(body)
    assert [d for d, _ in values] == [date(2021, 3, 1), date(2021, 3, 3)]
    assert sd._changes(values) == {date(2021, 3, 3): pytest.approx(2.0)}
    assert sd._changes([(date(2021, 3, 1), 1.0), (date(2021, 3, 7), 2.0)]) == {}
    with pytest.raises(HoldoutRefused):
        sd.parse_yahoo(_yahoo([(datetime(2025, 1, 1, tzinfo=u), 1.0)]))


def test_share_change_ignores_coins_that_join_the_basket():
    caps = {date(2021, 3, 1): {"usdt": 10.0, "btc": 90.0}, date(2021, 3, 2): {"usdt": 11.0, "btc": 89.0, "neu": 900.0},
            date(2021, 3, 3): {"usdt": 11.0, "btc": 89.0, "neu": 900.0, "fremd": 5e6}}
    changes = sd.share_changes(caps, ["usdt", "btc", "neu"])
    assert changes[date(2021, 3, 2)] == pytest.approx(10.0)
    assert changes[date(2021, 3, 3)] == pytest.approx(0.0)


def test_low_disk_space_stops_the_load(tmp_path):
    with pytest.raises(SystemExit, match="GB frei"):
        sd.laden(tmp_path, ["funding"], fetch=lambda url: b"", min_free_gb=1e9)
    assert not list(tmp_path.iterdir())


def test_missing_days_decide_readiness():
    first, end = date(2024, 1, 1), date(2024, 4, 10)  # 100 Tage
    have = set(sd._span(first, end))
    assert sd._day_check(have - {date(2024, 1, 5), date(2024, 1, 6)}, first, end)["ok"]
    assert not sd._day_check(have - {date(2024, 1, 5), date(2024, 1, 6), date(2024, 1, 7)}, first, end)["ok"]
