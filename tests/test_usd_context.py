"""Dollar side for the BTC read (Uzi 17.12.2026): USDT.D, DXY, Nasdaq/S&P as one voice."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from src.dashboard import usd_context as uc

NOW = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
T = NOW.timestamp()


def _hours(start: float, end: float, n: int = 30) -> list[tuple[float, float]]:
    return [(T - (n - 1 - i) * 3600, start + (end - start) * i / (n - 1)) for i in range(n)]


def _fetch(dxy: tuple[float, float], stocks: tuple[float, float], fail_dxy: bool = False):
    def fetch(url: str) -> bytes:
        if "yahoo" in url:
            if fail_dxy:
                raise OSError("down")
            pts = _hours(*dxy)
            return json.dumps({"chart": {"result": [{"timestamp": [p[0] for p in pts],
                                                      "indicators": {"quote": [{"close": [p[1] for p in pts]}]}}]}}).encode()
        return json.dumps([[p[0] * 1000, 0, 0, 0, str(p[1])] for p in _hours(*stocks)]).encode()
    return fetch


def _usdt(start: float, end: float) -> list[dict]:
    return [{"t": t, "usdt": v} for t, v in _hours(start, end)]


def test_rising_usdt_dominance_and_dollar_weigh_on_btc() -> None:
    out = uc.build(_fetch((98.0, 98.5), (600, 600)), _usdt(10.0, 10.3), NOW)
    assert out["voices"] == {"usdt_d": -1, "dxy": -1, "stocks": 0}
    assert out["vote"] == -1
    de = uc.text(out, "de")
    assert "USDT-Dominanz 10,30 steigt" in de and "Druck" in de and "Wenn USDT.D über 10,30" in de


def test_usdt_dominance_alone_speaks_when_nobody_disagrees_but_not_against_stocks() -> None:
    alone = uc.build(_fetch((98.0, 98.0), (600, 600)), _usdt(10.3, 10.0), NOW)
    assert alone["vote"] == 1
    against = uc.build(_fetch((98.0, 98.0), (600, 590)), _usdt(10.3, 10.0), NOW)
    assert against["voices"]["stocks"] == -1 and against["vote"] == 0


def test_a_dead_source_drops_only_its_row_and_old_data_gives_no_change() -> None:
    out = uc.build(_fetch((98.0, 99.0), (600, 610), fail_dxy=True), _usdt(10.0, 10.0), NOW)
    assert [r["key"] for r in out["rows"]] == ["usdt_d", "stocks", "stocks"]
    old = [{"t": T - 10 * 86400 + i * 3600, "usdt": 10.0 + i} for i in range(30)]
    assert uc._row("usdt_d", "USDT.D", [(s["t"], s["usdt"]) for s in old], T, -1) is None


def test_the_last_good_dollar_side_is_not_handed_out_forever(monkeypatch) -> None:
    clock, answers = [1_000.0], [{"status": "OK", "vote": 1}]

    def build():
        if answers:
            return answers.pop()
        raise OSError("down")

    monkeypatch.setattr(uc.time, "time", lambda: clock[0])
    cache = uc.Cache(build)
    assert cache.get()["vote"] == 1
    clock[0] += uc.MAX_AGE - 10
    assert cache.get()["vote"] == 1  # this look fetched and failed, the next fetch is a full TTL away
    clock[0] += 20
    assert cache.get() is None  # the age limit does not wait for that fetch
    answers.append({"status": "OK", "vote": -1})
    clock[0] += uc.TTL
    assert cache.get()["vote"] == -1


def test_a_dead_source_at_the_start_is_asked_once_per_ttl(monkeypatch) -> None:
    clock, calls = [1_000.0], []

    def build():
        calls.append(clock[0])
        raise OSError("down")

    monkeypatch.setattr(uc.time, "time", lambda: clock[0])
    cache = uc.Cache(build)
    assert cache.get() is None and cache.get() is None and len(calls) == 1
    clock[0] += uc.TTL
    assert cache.get() is None and len(calls) == 2


def test_desk_verdict_counts_the_dollar_side_as_fourth_vote() -> None:
    from src.dashboard import market_desk as md

    desk = {"status": "OK", "price": 100.0, "auction": {"state": "unchanged"}, "price_read": {"structure": "mixed"},
            "flow": {}, "plans": [], "usd": {"status": "OK", "vote": -1, "rows": []}}
    v = md.verdict(desk)
    assert v["votes"]["usd"] == -1 and v["lean"] == "short"
