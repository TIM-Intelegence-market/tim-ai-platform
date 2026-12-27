"""Real liquidations for the chart from the S12 collector's raw record (src/dashboard/liquidation_events.py)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

from src.dashboard import liquidation_events as le
from src.research_lab.liquidations import store

NOW = datetime(2026, 11, 9, 14, 0, tzinfo=timezone.utc)


def _binance(ms: int, side: str, price: str, qty: str, status: str = "FILLED") -> str:
    return json.dumps({"e": "forceOrder", "E": ms, "o": {"s": "BTCUSDT", "S": side, "o": "LIMIT", "f": "IOC", "q": qty, "p": price,
                                                           "ap": price, "X": status, "l": qty, "z": qty, "T": ms}})


def _bybit(ms: int, side: str, price: str, qty: str) -> str:
    return json.dumps({"topic": "allLiquidation.BTCUSDT", "type": "snapshot", "ts": ms,
                       "data": [{"T": ms, "s": "BTCUSDT", "S": side, "v": qty, "p": price}]})


def _write(root, venue: str, payloads: list[tuple[int, str]]) -> None:
    for ms, payload in payloads:
        store.append(root, store.make_record("message", venue, "s1", ms * 1_000_000, ms * 1_000_000, payload=payload))


def test_items_from_both_venues_largest_first_with_counts(tmp_path) -> None:
    first = int((NOW - timedelta(hours=6)).timestamp())
    t1 = int((NOW - timedelta(hours=5)).timestamp() * 1000)
    t2 = int((NOW - timedelta(hours=2)).timestamp() * 1000)
    old = int((NOW - timedelta(hours=9)).timestamp() * 1000)  # before the window: counted nowhere
    _write(tmp_path, "binance", [(t1, _binance(t1, "SELL", "74000", "2.0")), (t2, _binance(t2, "BUY", "74500", "0.01")),
                                 (old, _binance(old, "SELL", "73000", "5")), (t2 + 1, _binance(t2 + 1, "SELL", "74400", "1", status="NEW"))])
    _write(tmp_path, "bybit", [(t2, _bybit(t2, "Buy", "74490", "0.5")), (t2, _bybit(t2, "Buy", "74490", "0.5"))])  # duplicate once
    part = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert part["counts"] == {"binance": 2, "bybit": 1} and part["note"] is None
    assert [i["venue"] for i in part["items"]] == ["binance", "bybit"]  # the 745 $ Binance short is under the 5 000 $ floor
    assert part["items"][0]["side"] == "long" and part["items"][0]["usd"] == 148_000 and part["items"][0]["time"] == t1 / 1000
    assert part["items"][1]["side"] == "long" and part["items"][1]["quantity"] == 0.5
    assert part["usd"]["binance"] == 148_745 and part["max_usd"] == 148_000


def test_incremental_read_picks_up_appended_lines_and_waits_for_a_cut_line(tmp_path) -> None:
    first = int((NOW - timedelta(hours=3)).timestamp())
    t1 = int((NOW - timedelta(hours=1)).timestamp() * 1000)
    _write(tmp_path, "binance", [(t1, _binance(t1, "SELL", "74000", "1"))])
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["counts"]["binance"] == 1
    path = store.raw_path(tmp_path, "binance", store.utc_day(t1 * 1_000_000))
    _write(tmp_path, "binance", [(t1 + 1000, _binance(t1 + 1000, "BUY", "74100", "1"))])
    with path.open("ab") as handle:  # a record still being written
        handle.write(b'{"kind":"message","venue":"binance","receive_ns":1,"mono_ns":1,"payload":"{\\"e\\":')
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["counts"]["binance"] == 2
    with path.open("ab") as handle:
        handle.write(b'x"}\n')
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["counts"]["binance"] == 2  # the finished line is no event


def test_missing_record_and_missing_venue_are_said(tmp_path) -> None:
    first = int((NOW - timedelta(hours=3)).timestamp())
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["note"].startswith("Liquidationen: kein Mitschnitt")
    assert le.chart_items(tmp_path, "ETHUSDT", first, NOW) == {"items": [], "counts": {}, "usd": {}, "min_usd": None, "max_usd": None,
                                                               "source": le.SOURCE, "note": None}
    (tmp_path / "raw" / "binance").mkdir(parents=True)
    part = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert part["note"] == "Liquidationen: nur Binance im Mitschnitt, Bybit fehlt." and part["items"] == []
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["note"] == "Liquidationen: keine Ereignisse im gezeigten Fenster."


def test_live_chart_carries_real_liquidations_and_translates_the_note(tmp_path) -> None:
    from src.dashboard.chart_live import KlineCache, build_live_chart
    from src.dashboard.public_en import english_chart_model as english_model
    from tests.test_chart_live import NOW as CHART_NOW, fake_fetch

    t1 = int((CHART_NOW - timedelta(hours=2)).timestamp() * 1000)
    _write(tmp_path, "binance", [(t1, _binance(t1, "BUY", "60000", "3"))])
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    model = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=CHART_NOW, liquidation_root=tmp_path)
    assert model["liquidations"]["items"][0]["side"] == "short" and model["liquidations"]["counts"] == {"binance": 1, "bybit": 0}
    assert "liqev" in model["default_groups"] and model["groups"]["liqev"].startswith("Liquidationen (echt")
    english = english_model(model)
    assert english["groups"]["liqev"] == "Liquidations (real, Binance + Bybit)"
    skipped = build_live_chart("BTCUSDT", "1h", cache=KlineCache(fake_fetch()), now=CHART_NOW, liquidation_root=False)
    assert skipped["liquidations"] is None
    eth = build_live_chart("ETHUSDT", "1h", cache=KlineCache(fake_fetch()), now=CHART_NOW, liquidation_root=tmp_path)
    assert eth["liquidations"] is None


def _fresh(root, first, now):
    le._parts.clear()
    return le.chart_items(root, "BTCUSDT", first, now)


def test_reused_part_equals_a_fresh_build_while_files_grow_and_now_moves(tmp_path) -> None:
    # Stack sampler 15.12.2026: the chart rebuilt this part per request. A stored part may only be reused when a fresh
    # build would give the very same answer.
    import random

    rng = random.Random(7)
    first = int((NOW - timedelta(hours=6)).timestamp())
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    now = NOW - timedelta(hours=4)
    reused = 0
    for step in range(60):
        if rng.random() < 0.4:   # sometimes a new line, also one stamped after "now" (clock skew)
            ms = int(now.timestamp() * 1000) + rng.choice([-60_000, -1, 0, 1, 90_000])
            venue = rng.choice(["binance", "bybit"])
            payload = _binance(ms, rng.choice(["BUY", "SELL"]), str(74000 + step), "1") if venue == "binance" else \
                _bybit(ms, rng.choice(["Buy", "Sell"]), str(74000 + step), "1")
            _write(tmp_path, venue, [(ms, payload)])
        now += timedelta(seconds=rng.choice([0, 1, 30, 120]))
        before = dict(le._parts)
        got = le.chart_items(tmp_path, "BTCUSDT", first, now)
        reused += before.get((str(tmp_path), first)) is not None and le._parts.get((str(tmp_path), first)) is before.get((str(tmp_path), first))
        assert got == _fresh(tmp_path, first, now), step
    assert reused > 5   # the cache was really used, not rebuilt every time


def test_caller_cannot_change_the_stored_part(tmp_path) -> None:
    first = int((NOW - timedelta(hours=3)).timestamp())
    t1 = int((NOW - timedelta(hours=1)).timestamp() * 1000)
    _write(tmp_path, "binance", [(t1, _binance(t1, "SELL", "74000", "1"))])
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    part = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    part["items"][0]["usd"] = -1
    part["counts"]["binance"] = 99
    again = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert again["items"][0]["usd"] == 74000 and again["counts"]["binance"] == 1


def _one_file(tmp_path, price: str):
    first = int((NOW - timedelta(hours=3)).timestamp())
    t1 = int((NOW - timedelta(hours=1)).timestamp() * 1000)
    _write(tmp_path, "binance", [(t1, _binance(t1, "SELL", price, "1"))])
    (tmp_path / "raw" / "bybit").mkdir(parents=True, exist_ok=True)
    return first, store.raw_path(tmp_path, "binance", store.utc_day(t1 * 1_000_000))


def test_file_cut_to_zero_is_read_again(tmp_path) -> None:  # Codex PR525 finding 1
    first, path = _one_file(tmp_path, "74000")
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["counts"]["binance"] == 1
    path.write_bytes(b"")
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW) == _fresh(tmp_path, first, NOW)
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["counts"]["binance"] == 0


def test_same_length_rewrite_is_read_again(tmp_path) -> None:  # Codex PR525 finding 2
    first, path = _one_file(tmp_path, "74000")
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["items"][0]["usd"] == 74000
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"74000", b"75000"))   # same length, same inode
    assert len(path.read_bytes()) == len(raw)
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["items"][0]["usd"] == 75000


def test_replaced_file_is_read_again(tmp_path) -> None:
    first, path = _one_file(tmp_path, "74000")
    le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    raw = path.read_bytes().replace(b"74000", b"76000")
    path.unlink()
    path.write_bytes(raw)
    assert le.chart_items(tmp_path, "BTCUSDT", first, NOW)["items"][0]["usd"] == 76000


def test_parallel_readers_end_on_the_newest_state(tmp_path) -> None:  # Codex PR525 finding 3
    import threading

    first, path = _one_file(tmp_path, "74000")
    t2 = int((NOW - timedelta(minutes=30)).timestamp() * 1000)
    errors: list[BaseException] = []

    def reader():
        try:
            for _ in range(30):
                le.chart_items(tmp_path, "BTCUSDT", first, NOW)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader) for _ in range(6)]
    for t in threads:
        t.start()
    for k in range(10):
        _write(tmp_path, "binance", [(t2 + k, _binance(t2 + k, "BUY", "74100", "1"))])
    for t in threads:
        t.join()
    assert not errors
    got = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert got == _fresh(tmp_path, first, NOW) and got["counts"]["binance"] == 11
    assert le._cache[path][0] == path.stat().st_size


def test_same_length_edit_far_before_the_end_is_read_again(tmp_path) -> None:  # Codex PR525 Nachprüfung
    first = int((NOW - timedelta(hours=3)).timestamp())
    t1 = int((NOW - timedelta(hours=2)).timestamp() * 1000)
    rows = [(t1 + k, _binance(t1 + k, "SELL", "74000" if k else "74001", "1")) for k in range(80)]   # > 4 KB
    _write(tmp_path, "binance", rows)
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    path = store.raw_path(tmp_path, "binance", store.utc_day(t1 * 1_000_000))
    assert path.stat().st_size > 2 * le._FINGERPRINT
    before = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"74001", b"75001"))   # first record only, same length, same inode
    after = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert after == _fresh(tmp_path, first, NOW) and after != before



def test_same_length_edit_with_partial_last_line_is_read_again(tmp_path) -> None:  # Codex PR525 Prüfung 3
    first = int((NOW - timedelta(hours=3)).timestamp())
    t1 = int((NOW - timedelta(hours=2)).timestamp() * 1000)
    rows = [(t1 + k, _binance(t1 + k, "SELL", "74000" if k else "74001", "1")) for k in range(80)]   # > 4 KB
    _write(tmp_path, "binance", rows)
    (tmp_path / "raw" / "bybit").mkdir(parents=True)
    path = store.raw_path(tmp_path, "binance", store.utc_day(t1 * 1_000_000))
    with path.open("ab") as handle:
        handle.write(b'{"partial"')   # the collector is in the middle of a line
    before = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    raw = path.read_bytes()
    stat = path.stat()
    path.write_bytes(raw.replace(b"74001", b"75001"))   # same length, same inode, early record
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))   # written again
    after = le.chart_items(tmp_path, "BTCUSDT", first, NOW)
    assert after == _fresh(tmp_path, first, NOW) and after != before


def test_line_without_event_keeps_the_generation(tmp_path) -> None:  # Codex PR525 Prüfung 4
    t1 = int((NOW - timedelta(hours=2)).timestamp() * 1000)
    _write(tmp_path, "binance", [(t1, _binance(t1, "SELL", "74000", "1"))])
    path = store.raw_path(tmp_path, "binance", store.utc_day(t1 * 1_000_000))
    le._cache.clear()
    assert len(le.events_of(path, "binance")) == 1
    gen = le._cache[path][4]
    with path.open("ab") as handle:
        handle.write(b'{"kind":"heartbeat"}\n')
    assert len(le.events_of(path, "binance")) == 1 and le._cache[path][4] == gen
    assert le._cache[path][0] == path.stat().st_size
    t2 = t1 + 1000
    _write(tmp_path, "binance", [(t2, _binance(t2, "BUY", "74100", "2"))])
    assert len(le.events_of(path, "binance")) == 2 and le._cache[path][4] != gen


def test_the_suite_never_reads_the_real_record_of_the_mac():
    from src.research_lab.liquidations.store import DEFAULT_ROOT

    assert le.default_root() != DEFAULT_ROOT
