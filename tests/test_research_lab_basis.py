import gzip
import json
import math
import os
import random
import time
import zlib
from datetime import datetime, timedelta, timezone

import pytest

from src.research_lab.kontext import basis, quellen, zwischenspeicher
from src.research_lab.liquidations import store as liq_store

HOUR = 3600
END = int(datetime(2026, 12, 23, 12, tzinfo=timezone.utc).timestamp())
NOW = datetime.fromtimestamp(END + 300, timezone.utc)
HOURS = basis.HISTORY + basis.WINDOW


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _klines(hours=HOURS + 1, end=END, future=True):
    rows = []
    for t in range(end - hours * HOUR, end + (HOUR if future else 0), HOUR):
        price = 50_000 * (1.01 if (t // HOUR) % 2 else 1.0)
        rows.append([t * 1000, "50000", str(price + 100), str(price - 100), str(price), "1", 0, "1000", 5, "1", "600", "0"])
    return rows


def _fetch(url):
    if "klines" in url:
        return _klines()
    return [{"fundingTime": (END - k * 8 * HOUR - 4 * HOUR) * 1000 + 3, "fundingRate": "0.0001"} for k in range(95)][::-1]


def _perp(folder, start, end, segments=None):
    (folder / "archive").mkdir(parents=True)
    days = {}
    for t in range(start, end + 300, 300):
        days.setdefault(_iso(t)[:10], []).append([t, 50_000.0, 1.0, 2.0])
    for i, (day, rows) in enumerate(sorted(days.items())):
        target = folder / "archive" if i < 5 else folder
        (target / f"perp-{day}.json.gz").write_bytes(gzip.compress(json.dumps({"day": day, "rows": rows}).encode()))
    (folder / "state.json").write_text(json.dumps({"tick": 5.0, "segments": segments or [[start * 1000, end * 1000 + 1000]]}))


def _trade(i, t, side="buy", kind="C", **extra):
    raw = {"trade_id": str(i), "timestamp": t * 1000, "instrument_name": f"BTC-1JAN27-50000-{kind}", "direction": side,
           "price": 0.01, "amount": 1.0, "index_price": 50_000.0, **extra}
    return {"kind": "trade", "recv_ms": t * 1000 + 500, "raw": raw}


def _gz(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress("".join(json.dumps(r) + "\n" for r in rows).encode()))


def _liquidations(root, start, end, hole=None):
    for venue in ("binance", "bybit"):
        for t in range(start, end + 60, 60):
            if not (hole and hole[0] <= t < hole[1]):
                liq_store.append(root, liq_store.make_record("alive", venue, "s", t * 10**9, t))
    event = {"e": "forceOrder", "o": {"s": "BTCUSDT", "S": "SELL", "X": "FILLED", "ap": "50000", "z": "2", "T": (END - 1800) * 1000}}
    other = {"e": "forceOrder", "o": {**event["o"], "s": "ETHUSDT"}}
    for payload in (event, event, other):  # the repeated event counts once, the other coin not at all
        liq_store.append(root, liq_store.make_record("message", "binance", "s", (END - 1799) * 10**9, 1, json.dumps(payload)))


def _book(root, last=None, minutes=70):
    last = last or END + 290
    msg = {"lastUpdateId": 10, "bids": [[str(50_000 - 10 * i), "1"] for i in range(1, 200)] + [["49000", "200"]],
           "asks": [[str(50_000 + 10 * i), "1"] for i in range(1, 200)]}
    first = last - minutes * 60
    rows = [{"recv_ms": first * 1000, "kind": "snapshot", "msg": msg}]
    for n, t in enumerate(range(first, last + 1, 30)):
        rows.append({"recv_ms": t * 1000, "kind": "depth", "msg": {"E": t * 1000, "U": 10 + n, "u": 11 + n, "pu": 10 + n, "b": [], "a": []}})
    rows[1]["msg"]["U"], rows[1]["msg"]["u"] = 9, 11
    _gz(root / "BTCUSDT" / "2026-12-23.1.jsonl.gz", rows)


def _premium(root, t, bybit_t=None):
    quellen.append([
        {"source": "coinbase_ticker", "recv_ms": t * 1000, "ok": True, "data": {"price": "49975"}},
        {"source": "bybit_ticker", "recv_ms": (bybit_t or t) * 1000, "ok": True, "data": {"result": {"list": [{"indexPrice": "50000"}]}}}], root)


@pytest.fixture
def src(tmp_path):
    start = END - (HOURS + 1) * HOUR
    data = tmp_path / "data"
    _perp(data / "perp_flow", start, END)
    for name in ("oi-BTCUSDT-1h.jsonl", "oi-BTCUSDT-bybit-1h.jsonl"):
        (data / "perp_flow" / name).write_text("".join(
            json.dumps({"t": t, "oi": 100_000 + (t - start) / HOUR, "oi_usd": 1}) + "\n" for t in range(start, END + HOUR, HOUR)))
    (data / "options").mkdir()
    (data / "options" / "gamma_levels.jsonl").write_text("".join(json.dumps(
        {"as_of": _iso(t), "symbol": "BTCUSDT", "schema": "x/2", "net_gex_usd_per_1pct": t % 7, "call_wall": 52_000.0, "put_wall": 48_000.0,
         "gamma_flip": 49_000.0, "regime": "POSITIVE_GAMMA"}) + "\n" for t in range(END - 10 * 86_400, END + 7200, HOUR)))
    options = tmp_path / "options"
    trades = [_trade(i, t) for i, t in enumerate(range(start, END + 1, 600))]
    trades += [_trade("p", END - 100, kind="P"), _trade("b", END - 90, block_trade_id="B"), _trade("p", END - 100, kind="P")]
    _gz(options / "BTCOPTTRADES" / "2026-12-22.1.jsonl.gz", trades)
    candles = [[t * 1000, 60, 60, 60, 60.0 + (t % 5)] for t in range(END - 86_400, END + 300, 60)]
    _gz(options / "BTCOPTDVOL" / "2026-12-22.1.jsonl.gz", [{"kind": "dvol", "recv_ms": (END + 290) * 1000, "result": {"data": candles}}])
    _liquidations(tmp_path / "liq", start, END)
    _book(tmp_path / "book")
    root = tmp_path / "kontext"
    _premium(root, END + 240)
    return basis.Sources(root, data, (options,), tmp_path / "book", tmp_path / "liq")


def test_full_row_has_every_number_and_the_right_values(src):
    row = basis.build(src, NOW, _fetch)
    assert row["fehlt"] == [] and row["stunde"] == _iso(END)
    q = row["fragen"]
    assert set(q) == set(basis.QUESTIONS)
    assert q["bewegung"]["schwankung_24h"]["wert"] == round(100 * math.sqrt(24) * math.log(1.01), 2)
    assert q["umsatz"]["spot_24h"]["wert"] == 24_000 and q["druck"]["spot_delta_24h"]["wert"] == 24 * 200
    assert q["umsatz"]["perp_24h"]["wert"] == round(24 * 12 * 3 * 50_002.5)
    assert q["druck"]["perp_delta_24h"]["wert"] == round(24 * 12 * 50_002.5)
    assert q["umsatz"]["perp_24h"]["vergleichswerte"] == 720 and q["umsatz"]["perp_24h"]["rang"] == 50.0
    # 144 calls and one put bought (500 USD each): the block counts as turnover only, the repeated id once
    assert q["umsatz"]["optionen_24h"]["wert"] == 146 * 500 and q["druck"]["optionen_delta_24h"]["wert"] == 143 * 500
    assert q["positionen"]["oi_binance"]["rang"] == 100.0
    assert q["positionen"]["liq_long_24h"]["wert"] == 100_000 and q["positionen"]["liq_short_24h"]["wert"] == 0
    assert q["positionen"]["funding"]["wert"] == 0.01 and q["positionen"]["funding"]["kurz"] is False
    assert q["hindernisse"]["mauer_unten"]["von"] == 49_000 and q["hindernisse"]["mauer_oben"]["wert"] is None
    # 50 orders of 1 BTC on each side within 1 %; the large order 2 % below is a wall, not depth
    assert (q["hindernisse"]["tiefe_kauf"]["wert"], q["hindernisse"]["tiefe_verkauf"]["wert"]) == (2_487_250, 2_512_750)
    assert q["hindernisse"]["tiefe_ueberhang"]["wert"] == -25_500
    assert q["hindernisse"]["gamma"]["kurz"] is True and q["hindernisse"]["gamma"]["stand"] == _iso(END)
    assert q["hindernisse"]["volumen_profil"]["unten"] <= 50_002.5 <= q["hindernisse"]["volumen_profil"]["oben"]
    assert q["druck"]["coinbase_aufschlag"]["rang"] is None and q["druck"]["coinbase_aufschlag"]["wort"] is None
    assert q["druck"]["coinbase_aufschlag"]["wert"] == -0.05


def test_running_hour_and_later_states_are_not_used(src):
    path = src.tim_data / "perp_flow" / "perp-2026-12-23.json.gz"
    payload = json.loads(gzip.decompress(path.read_bytes()))
    before = basis.build(src, NOW, _fetch)
    payload["rows"].append([END, 50_000.0, 1e6, 1e6])
    path.write_bytes(gzip.compress(json.dumps(payload).encode()))
    quellen.append([{"source": "coinbase_ticker", "recv_ms": (END + 400) * 1000, "ok": True, "data": {"price": "60000"}}], src.root)
    late = {**_trade("late", END - 60), "recv_ms": (END + 400) * 1000}
    _gz(src.options_dirs[0] / "BTCOPTTRADES" / "2026-12-23.2.jsonl.gz", [late])
    _gz(src.options_dirs[0] / "BTCOPTDVOL" / "2026-12-23.2.jsonl.gz", [
        {"kind": "dvol", "recv_ms": (END + 400) * 1000, "result": {"data": [[(END + 180) * 1000, 1, 1, 1, 1.0]]}}])
    event = {"e": "forceOrder", "o": {"s": "BTCUSDT", "S": "SELL", "X": "FILLED", "ap": "50000", "z": "9", "T": (END - 5) * 1000}}
    liq_store.append(src.liquidations, liq_store.make_record("message", "binance", "s", (END + 400) * 10**9, 1, json.dumps(event)))
    assert basis.build(src, NOW, _fetch) == before


def test_missing_inputs_are_named_and_do_not_stop_the_others(src, tmp_path):
    def broken(url):
        raise OSError("offline")

    empty = basis.Sources(tmp_path / "leer", src.tim_data, (tmp_path / "nichts",), tmp_path / "nichts", src.liquidations)
    row = basis.build(empty, NOW, broken)
    q = row["fragen"]
    assert row["preis"] is None and q["umsatz"]["perp_24h"]["wert"] is not None
    assert "offline" in q["bewegung"]["schwankung_24h"]["fehlt"] and q["positionen"]["funding"]["wert"] is None
    assert q["hindernisse"]["tiefe_kauf"]["fehlt"] == "keine Orderbuch-Aufnahme"
    assert q["umsatz"]["optionen_24h"]["fehlt"] == "keine Options-Trades aufgenommen"
    assert len(row["fehlt"]) == sum("fehlt" in n for numbers in q.values() for n in numbers.values())


def test_hole_in_the_perp_record_or_in_the_liquidation_stream_makes_the_number_missing(src, tmp_path):
    state = src.tim_data / "perp_flow" / "state.json"
    hole = END - 5 * HOUR
    state.write_text(json.dumps({"tick": 5.0, "segments": [[(END - HOURS * HOUR) * 1000, hole * 1000], [(hole + 60) * 1000, END * 1000]]}))
    _liquidations(tmp_path / "liq2", END - 48 * HOUR, END, hole=(hole, hole + 2 * HOUR))
    row = basis.build(basis.Sources(src.root, src.tim_data, src.options_dirs, src.book_root, tmp_path / "liq2"), NOW, _fetch)
    assert row["fragen"]["umsatz"]["perp_24h"]["fehlt"] == "Perp-Aufnahme mit Lücke"
    assert row["fragen"]["hindernisse"]["volumen_profil"]["wert"] is None
    assert row["fragen"]["positionen"]["liq_long_24h"]["fehlt"] == "Liquidations-Aufnahme mit Lücke"


def test_stopped_recorders_are_missing_not_old_values(src):
    row = basis.build(src, NOW + timedelta(hours=6), _fetch)
    q = row["fragen"]
    for question, key in (("bewegung", "dvol"), ("umsatz", "perp_24h"), ("umsatz", "optionen_24h"), ("positionen", "oi_binance"),
                          ("positionen", "liq_long_24h"), ("hindernisse", "tiefe_kauf"), ("hindernisse", "gamma"),
                          ("druck", "coinbase_aufschlag"), ("umsatz", "spot_24h")):
        assert q[question][key]["wert"] is None and q[question][key]["fehlt"], key


def test_rank_word_and_short_history():
    assert basis.rank(5, [1] * 500 + [9] * 220, 720) == (69.4, False)
    assert basis.rank(1, [1] * 200, 720) == (50.0, True)
    assert basis.rank(1, [1] * 100, 720) == (None, True)
    assert [basis.word(p) for p in (None, 0, 10, 25, 74.9, 75, 90)] == [None, "sehr niedrig", "niedrig", "normal", "normal", "hoch", "sehr hoch"]


def test_covered_share_counts_overlapping_gaps_once():
    assert basis.covered_share([(0, 10), (5, 20), (95, 200)], 0, 100) == pytest.approx(0.75)


def test_run_once_appends_and_depth_history_grows_from_own_rows(src):
    basis.run_once(src, NOW, _fetch)
    out = basis.run_once(src, NOW + timedelta(minutes=2), _fetch)
    assert len(out.read_text().splitlines()) == 2
    later = basis._own_history(src.root, END + HOUR)
    assert len(later["tiefe_kauf"]) == 1  # two runs in one hour are one value
    assert basis._own_history(src.root, END) == {}


def test_book_just_after_midnight_continues_from_the_day_before(tmp_path):
    midnight = int(datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp())
    _book(tmp_path, midnight - 10)
    old = tmp_path / "BTCUSDT" / "2026-12-23.1.jsonl.gz"
    count = len(gzip.decompress(old.read_bytes()).splitlines()) - 2
    _gz(tmp_path / "BTCUSDT" / "2026-12-24.1.jsonl.gz", [{"recv_ms": (midnight + 20) * 1000, "kind": "depth", "msg": {
        "E": (midnight + 20) * 1000, "U": 11 + count, "u": 12 + count, "pu": 11 + count, "b": [], "a": []}}])
    state = basis.read_book(tmp_path, datetime.fromtimestamp(midnight + 60, timezone.utc))
    assert state["as_of"] == midnight + 20 and [w["low"] for w in state["walls"]] == [49_000.0]


def test_book_ignores_rows_received_after_the_evaluation_time(tmp_path):
    _book(tmp_path, END + 290)
    now = datetime.fromtimestamp(END + 200, timezone.utc)
    assert basis.read_book(tmp_path, now)["as_of"] <= END + 200


def _options(src, trades):
    _gz(src.options_dirs[0] / "BTCOPTTRADES" / "2026-12-22.1.jsonl.gz", trades)
    return basis.build(src, NOW, _fetch)["fragen"]["umsatz"]["optionen_24h"]


def test_options_gap_row_silence_and_early_stop(src):
    every = [_trade(i, t) for i, t in enumerate(range(END - 40 * 86_400, END + 1, 600))]
    small = _options(src, [*every, {"kind": "gap", "from_ms": (END - 9 * HOUR) * 1000, "to_ms": (END - 8 * HOUR) * 1000}])
    assert small["wert"] and small["abdeckung"] == round(23 / 24, 4)
    large = _options(src, [*every, {"kind": "gap", "from_ms": (END - 9 * HOUR) * 1000, "to_ms": (END - 7 * HOUR) * 1000}])
    assert large["fehlt"] == "Options-Aufnahme mit Lücke"
    silent = _options(src, [t for t in every if not END - 9 * HOUR < t["raw"]["timestamp"] / 1000 < END - 7 * HOUR])
    assert silent["fehlt"] == "Options-Aufnahme mit Lücke"  # nobody wrote a gap row, the silence itself is one
    assert "vollen Stunde" in _options(src, [t for t in every if t["raw"]["timestamp"] / 1000 < END - 300])["fehlt"]


def test_premium_needs_two_fresh_prices_of_the_same_moment(tmp_path):
    _premium(tmp_path, END, bybit_t=END - 1200)
    with pytest.raises(basis.Missing):
        basis.read_premium(tmp_path, NOW)
    _premium(tmp_path, END + 60)
    assert basis.read_premium(tmp_path, NOW) == (END + 60, pytest.approx(-0.05))
    with pytest.raises(basis.Missing):
        basis.read_premium(tmp_path, NOW + timedelta(minutes=10))


def test_short_observation_says_nothing_about_walls_or_depth(src, tmp_path):
    _book(src.book_root, minutes=20)
    q = basis.build(src, NOW, _fetch)["fragen"]["hindernisse"]
    assert all("beobachtet" in q[k]["fehlt"] for k in ("mauer_unten", "mauer_oben", "tiefe_kauf", "tiefe_verkauf"))
    _book(src.book_root, minutes=40)
    q = basis.build(src, NOW, _fetch)["fragen"]["hindernisse"]
    assert q["mauer_unten"]["wert"] and "beobachtet" in q["tiefe_kauf"]["fehlt"]


def test_hour_that_failed_the_exchange_check_is_not_used(src):
    path = src.tim_data / "perp_flow" / "state.json"
    state = json.loads(path.read_text())
    path.write_text(json.dumps({**state, "checks": [{"hour": _iso(END - 3 * HOUR), "ok": False}]}))
    q = basis.build(src, NOW, _fetch)["fragen"]
    assert q["umsatz"]["perp_24h"]["fehlt"] and q["hindernisse"]["volumen_profil"]["fehlt"]


def test_odd_rows_are_skipped_and_a_torn_line_costs_only_itself(src):
    for name in ("perp_flow/oi-BTCUSDT-1h.jsonl", "options/gamma_levels.jsonl"):
        with (src.tim_data / name).open("a") as handle:
            handle.write('{}\n{"t": null, "as_of": 5}\n')
    out = src.root / "basis" / "2026-12-23.jsonl"
    out.parent.mkdir()
    out.write_text('{}\n{"stunde": "2026-12-2')
    basis.run_once(src, NOW, _fetch)
    rows = basis.read_jsonl(out)
    assert len(rows) == 2 and rows[-1]["fehlt"] == []


def test_liquidation_received_after_the_full_hour_counts_for_its_own_time(src):
    event = {"e": "forceOrder", "o": {"s": "BTCUSDT", "S": "BUY", "X": "FILLED", "ap": "50000", "z": "1", "T": END * 1000 - 500}}
    liq_store.append(src.liquidations, liq_store.make_record("message", "binance", "s", END * 10**9 + 10**8, 1, json.dumps(event)))
    assert basis.build(src, NOW, _fetch)["fragen"]["positionen"]["liq_short_24h"]["wert"] == 50_000


def _close(folder):
    """Give every file an old change time, so that its extract is kept."""
    for path in [folder] if folder.is_file() else folder.rglob("*"):
        if path.is_file():
            os.utime(path, (1, 1))


def test_second_run_reads_extracts_and_gives_the_same_numbers(src, tmp_path, monkeypatch):
    plain = basis.build(src, NOW, _fetch)
    for folder in (src.tim_data / "perp_flow", tmp_path / "options", tmp_path / "liq"):
        _close(folder)
    first = basis.build(src, NOW, _fetch)
    monkeypatch.setattr(basis, "_trades", None)
    monkeypatch.setattr(basis, "_dvol_candles", None)
    monkeypatch.setattr(basis, "_liquidation_day", None)
    monkeypatch.setattr(basis, "_perp_hours", None)
    assert first["fehlt"] == [] and plain == first == basis.build(src, NOW, _fetch)
    path = src.options_dirs[0] / "BTCOPTTRADES" / "2026-12-22.1.jsonl.gz"
    path.write_bytes(path.read_bytes())  # written again: the extract no longer counts
    assert "TypeError" in basis.build(src, NOW, _fetch)["fragen"]["umsatz"]["optionen_24h"]["fehlt"]


def _long_book(root, first, last, step_ms=500, close=False):
    """A growing recorder file: noisy depth rows, sync flush every 5 s like the recorder."""
    rng = random.Random(3)
    path = root / "BTCUSDT" / "2026-12-23.1.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    pack = zlib.compressobj(6, zlib.DEFLATED, 31)
    bids = [[str(50_000 - 10 * i), "1"] for i in range(1, 200)] + [["49000", "200"]]
    asks = [[str(50_000 + 10 * i), "1"] for i in range(1, 200)]
    rows = [{"recv_ms": first * 1000, "kind": "snapshot", "msg": {"lastUpdateId": 10, "bids": bids, "asks": asks}}]
    out = b""
    for n, t in enumerate(range(first * 1000, last * 1000 + 1, step_ms)):
        rows.append({"recv_ms": t, "kind": "depth", "msg": {"E": t, "U": 10 + n if n else 9, "u": 11 + n, "pu": 10 + n, "b": [
            [str(50_000 - 10 * rng.randint(1, 90)), str(rng.randint(1, 9) / 7)] for _ in range(6)], "a": []}})
        if t % 600_000 == 0:  # the recorder writes a snapshot every few minutes, a later start needs one
            rows.append({"recv_ms": t, "kind": "snapshot", "msg": {"lastUpdateId": 11 + n, "bids": bids, "asks": asks}})
        if n % 10 == 0:
            out += pack.compress("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode()) + pack.flush(zlib.Z_SYNC_FLUSH)
            rows = []
    out += pack.compress("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode())
    path.write_bytes(out + pack.flush(zlib.Z_FINISH if close else zlib.Z_SYNC_FLUSH))
    return path


@pytest.mark.parametrize("close", [False, True])
def test_order_book_goes_on_from_a_kept_point_with_the_same_result(tmp_path, monkeypatch, close):
    monkeypatch.setattr(basis.wall_rules, "CHUNK", 1 << 16)
    cache = tmp_path / "cache"
    now = datetime.fromtimestamp(END, timezone.utc)
    path = _long_book(tmp_path, END - 3 * HOUR, END - 5)
    basis.read_book(tmp_path, now, cache)
    stat = path.stat()
    longer = _long_book(tmp_path, END - 3 * HOUR, END + HOUR - 5, close=close)
    assert longer.stat().st_ino == stat.st_ino
    later = now + timedelta(hours=1)
    read = []
    feed = basis._Book._feed
    monkeypatch.setattr(basis._Book, "_feed", lambda self, data: (read.append(len(data)), feed(self, data))[1])
    resumed = basis.read_book(tmp_path, later, cache)
    part = sum(read)
    read.clear()
    assert resumed == basis.read_book(tmp_path, later) and resumed["walls"]
    assert part < 0.7 * sum(read)


def test_damaged_point_costs_time_not_the_book(tmp_path, monkeypatch):
    monkeypatch.setattr(basis.wall_rules, "CHUNK", 1 << 16)
    now, cache = datetime.fromtimestamp(END, timezone.utc), tmp_path / "cache"
    path = _long_book(tmp_path, END - 3 * HOUR, END - 5)
    full = basis.read_book(tmp_path, now, cache)
    kept = json.loads((cache / "orderbuch.json").read_text())
    assert kept["points"]
    for point in kept["points"]:
        point.update(offset=point["offset"] + 7, before=basis._before(path, point["offset"] + 7), recv_ms=(END - 3 * HOUR) * 1000)
    (cache / "orderbuch.json").write_text(json.dumps(kept))
    assert basis.read_book(tmp_path, now, cache) == full


def test_trailer_cut_between_two_reads_does_not_damage_the_next_member():
    text = "".join(f"{random.Random(i).random()}\n" for i in range(20_000)).encode()
    pack = zlib.compressobj(6, zlib.DEFLATED, 31)
    head = pack.compress(text[:200_000]) + pack.flush(zlib.Z_SYNC_FLUSH)
    data = head + pack.compress(text[200_000:]) + pack.flush() + gzip.compress(b"next")
    reader = zwischenspeicher.Inflate(lambda *_: None, text[200_000 - zwischenspeicher.DICT:200_000])
    end = len(data) - len(gzip.compress(b"next")) - 3
    got = reader.decompress(data[len(head):end])
    assert not reader.eof and got == text[200_000:]
    assert reader.decompress(data[end:]) == b"" and reader.eof and gzip.decompress(reader.unused_data) == b"next"


def test_run_stops_at_its_limit_and_names_what_is_open(src, monkeypatch):
    def slow(*_):
        while True:
            try:
                time.sleep(5)
            except Exception:  # noqa: BLE001, S112 - readers skip odd rows like this and must not swallow the limit
                continue

    monkeypatch.setattr(basis, "read_liquidations", slow)
    out = basis.run_once(src, NOW, _fetch, limit=2)
    q = json.loads(out.read_text())["fragen"]
    assert q["umsatz"]["spot_24h"]["wert"] and q["positionen"]["liq_long_24h"]["fehlt"] == basis.TIME_UP
    assert q["hindernisse"]["mauer_unten"]["fehlt"] == basis.TIME_UP


def test_hours_without_a_run_get_a_row_that_says_so(src):
    basis.run_once(src, NOW - timedelta(hours=3), _fetch)
    out = basis.run_once(src, NOW, _fetch)
    rows = basis.read_jsonl(out)
    assert [r["stunde"][11:13] for r in rows] == ["09", "10", "11", "12"]
    assert [bool(r.get("ausgelassen")) for r in rows] == [False, True, True, False] and rows[1]["fehlt"]


def test_no_second_run_while_the_first_is_at_it(src):
    inside = []
    basis.run_once(src, NOW, lambda url: (inside.append(basis.run_once(src, NOW, _fetch)), _fetch(url))[1])
    assert set(inside) == {None} and len((src.root / "basis" / "2026-12-23.jsonl").read_text().splitlines()) == 1


def test_connection_that_runs_over_midnight_has_no_hole(tmp_path):
    midnight = int(datetime(2026, 12, 23, tzinfo=timezone.utc).timestamp())
    for venue in ("binance", "bybit"):
        for t in range(midnight - 2 * HOUR - 30, END + 60, 60):
            liq_store.append(tmp_path, liq_store.make_record("alive", venue, "s", t * 10**9, t))
    found = basis.read_liquidations(tmp_path, END, NOW)
    assert found.connected[midnight - HOUR] == found.connected[midnight] == 1.0


def test_aborted_reading_leaves_its_points_for_the_next_run(tmp_path, monkeypatch):
    monkeypatch.setattr(basis.wall_rules, "CHUNK", 1 << 16)
    now, cache = datetime.fromtimestamp(END, timezone.utc), tmp_path / "cache"
    _long_book(tmp_path, END - 6 * HOUR, END - 5)
    feed, read = basis._Book._feed, []

    def limited(self, data):
        read.append(len(data))
        if len(read) == 12:
            raise basis.TimeUp
        feed(self, data)

    monkeypatch.setattr(basis._Book, "_feed", limited)
    with pytest.raises(basis.TimeUp):
        basis.read_book(tmp_path, now, cache)
    read[:] = [0] * 12
    resumed = basis.read_book(tmp_path, now, cache)
    part = sum(read)
    read[:] = [0] * 12
    assert resumed == basis.read_book(tmp_path, now) and part < 0.8 * sum(read)


def test_refused_cache_folder_costs_no_number(src, tmp_path):
    for folder in (src.tim_data / "perp_flow", tmp_path / "options", tmp_path / "liq"):
        _close(folder)
    (src.root / "basis-cache").write_text("a file where the folder should be")
    assert basis.build(src, NOW, _fetch)["fehlt"] == []


def test_hours_are_named_at_most_a_week_back(src):
    old = src.root / "basis" / "2026-12-01.jsonl"
    old.parent.mkdir()
    old.write_text(json.dumps({"stunde": "2026-12-01T05:00:00+00:00"}) + "\n")
    assert len(basis._skipped(src.root, END)) == 7 * 24


def test_everything_after_the_deadline_is_missing_without_reading(src):
    q = basis.build(src, NOW, lambda url: pytest.fail("read after the deadline"), -math.inf)["fragen"]
    assert {n["fehlt"] for numbers in q.values() for n in numbers.values()} == {basis.TIME_UP}
