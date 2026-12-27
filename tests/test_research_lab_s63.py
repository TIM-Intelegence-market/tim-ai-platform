"""S63 §10. Ausschließlich erzeugte Daten und lokale Testdateien."""
import json
import random
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from src.research_lab.studies import s63 as s
from src.research_lab.studies import s63_daten as data

D, H, M = s.DAY, s.HOUR, s.MINUTE
START = data._day_ms(date(2021, 3, 1))


def bar(t, price=10010, step=H, low=None, high=None, buy=5):
    return data.Kline(t, price, high if high is not None else price + 1,
                      low if low is not None else price - 1, price, 10, t + step - 1, buy)


def sample(days=1):
    end = START + days * D
    hours = [bar(t) for t in range(START - 5 * D, end, H)]
    for i, b in enumerate(hours):
        if b.open_time >= START and b.open_time % D == 5 * H:
            hours[i] = bar(b.open_time, 10005, low=9999, high=10010)
    minutes = [bar(t, (10001, 10001, 10151, 10151, 10151, 10301)[t // M % 6], M)
               for t in range(START - 3 * D, end, M)]
    bars = {"1m": minutes, "1h": hours, "spot": hours.copy()}
    # Steigende Zickzackkurse mit genug Vorlauf, damit Struktur und EMA dieser Ebenen wirklich stimmen.
    for tf, step, before in (("15m", H // 4, 5), ("4h", 4 * H, 60), ("1d", D, 150)):
        bars[tf] = [bar(t, 9000 + i + 12 * abs(i % 24 - 12), step)
                    for i, t in enumerate(range(START - before * D, end, step))]
    oi = [data.OpenInterest(t - 5 * M, 100 + i) for i, t in enumerate(range(START - 4 * D, end, H))]
    funding = [data.FundingRate(t, 0.0001) for t in range(START - D, end, 8 * H)]
    orders = {t // D: [(t + i * 1000, 10000, 150, 1) for i in range(3)]
              for t in range(START - 3 * D, end, D)}
    changes = {key: {date(2021, 3, 1) + timedelta(days=i): 0.0 for i in range(-2, days)} for key in s.MACRO}
    return s.Inputs(bars, oi, funding, orders, changes)


def test_01_keine_zukunft():
    inputs = sample(21)
    cases = list(s.setups(inputs, START, START + 20 * D, Counter()))
    assert len(cases) == 20
    for number in (1, 2, 4, 5, 7):
        assert any(case.votes[number] for case in cases), number
    for case in cases:
        t = case.time + H
        assert set(case.votes) == set(range(1, 39))
        for extreme in (None, 1_000_000, 10):  # gelöscht, extrem hoch, extrem tief
            bars = {}
            for tf, series in inputs.bars.items():
                step = H if tf == "spot" else data.INTERVAL_MS[tf]
                bars[tf] = [b for b in series if b.open_time + step <= t]
                if extreme:
                    bars[tf].extend(bar(b.open_time, extreme, step, buy=0)
                                    for b in series if b.open_time + step > t)
            oi = [x for x in inputs.oi if x.time <= t - 5 * M]
            funding = [x for x in inputs.funding if x.time <= t]
            if extreme:
                oi.append(data.OpenInterest(t - 5 * M + 1, 1e12))
                funding.append(data.FundingRate(t + 1, -1))
            orders = {k: [r for r in rows if r[0] + 2000 <= t] for k, rows in inputs.orders.items()}
            if extreme:
                orders[t // D].extend((t - i, 10000, 1e6, -1) for i in range(3))
            changes = {k: {d: x if data._day_ms(d) + D <= t else 1e6
                           for d, x in series.items() if extreme or data._day_ms(d) + D <= t}
                       for k, series in inputs.changes.items()}
            altered = s.Inputs(bars, oi, funding, orders, changes)
            actual = list(s.setups(altered, case.time, t, Counter()))
            assert actual == [case]
            assert [actual[0].selected(arm) for arm in s.ARMS] == [case.selected(arm) for arm in s.ARMS]


def test_02_bekanntheit():
    d = date(2021, 3, 1)
    changes = {k: {d: 1.0} for k in s.MACRO}
    t = START + D
    assert not any(s._macro(changes, t - 1000)[0].values())
    assert s._macro(changes, t)[0] == {"usdt": -1, "dxy": -1, "qqq": 1, "spy": 1}
    assert not any(s._macro(changes, t + D)[0].values())
    snaps = [data.OpenInterest(t - 5 * M, 10), data.OpenInterest(t - 5 * M + 1, 999)]
    assert s._oi(snaps, t) == 10
    assert s._oi(snaps[:1], t + 15 * M) == 10
    assert s._oi(snaps[:1], t + 15 * M + 1) is None
    orders = {t // D - 3: [], t // D - 2: [], t // D - 1: [(t - 2000 - i, 10000, 150, 1) for i in range(3)]}
    assert s._orders(orders, t - 1) == 0
    assert s._orders(orders, t) == 1
    quarters = [bar(START + i * H // 4, step=H // 4) for i in range(1004)]
    del quarters[-4]
    frames = s._frames(quarters, [], [], [], START + 251 * H)
    assert len(frames["30m"]) == 500
    assert frames["30m"][-1]["open_time"].timestamp() == (START + 251 * H - H // 2) / 1000
    earlier = s._frames(quarters, [], [], [], START + 100 * H)["30m"]
    assert earlier[-1]["open_time"].timestamp() == (START + 100 * H - H // 2) / 1000
    orders[t // D - 1].extend((t - 1999 + i, 10000, 1e6, -1) for i in range(3))
    assert s._orders(orders, t) == 1


def test_03_holdout(monkeypatch, tmp_path):
    cutoff = s.protocol.HOLDOUT_START_MS
    with pytest.raises(data.HoldoutRefused):
        data.read_orders(tmp_path, date(2025, 1, 1))
    monkeypatch.setattr(data, "data_files", lambda root: {"BTCUSDT-1h-2025-01.zip": "x"})
    with pytest.raises(data.HoldoutRefused):
        s._hashes(tmp_path)
    with pytest.raises(data.HoldoutRefused):
        data.large_orders([(cutoff, 10000, 20, 1)], date(2024, 12, 31))
    with pytest.raises(data.HoldoutRefused):
        s.Inputs({"1h": [bar(cutoff)]}, [], [], {}, {})
    with pytest.raises(data.HoldoutRefused):
        s.Inputs({}, [], [], {cutoff // D - 1: [(cutoff, 10000, 20, 1)]}, {})
    body = {"chart": {"result": [{"timestamp": [cutoff // 1000], "indicators": {"quote": [{"close": [None]}]}}]}}
    with pytest.raises(data.HoldoutRefused):
        data.parse_yahoo(json.dumps(body).encode())


def test_04_ausloeser():
    limits = {"val": 10000, "vah": 10300}
    rejected = Counter()
    prev = bar(START - H)
    first = bar(START, 10005, low=9999)
    broken = bar(START, 9998, low=9990)
    second = bar(START + H, 10005)
    assert s._trigger([prev, prev, first], START, limits, set(), rejected) == (1, 9999)
    assert s._trigger([prev, broken, second], START, limits, set(), rejected) == (1, 9990)
    assert s._trigger([broken, bar(START + H, 9999), bar(START + 2 * H, 10005)],
                      START, limits, set(), rejected) is None
    assert s._trigger([prev, replace(broken, open_time=START - H), first],
                      START, limits, set(), rejected) is None
    double = bar(START, 10005, low=9999, high=10301)
    assert s._trigger([prev, prev, double], START, limits, set(), rejected) is None
    assert rejected["doppelkerze"] == 1
    assert s._trigger([prev, prev, bar(START, 10299, high=10301)], START, limits, set(), rejected) == (-1, 10301)
    inputs = sample()
    inputs.bars["1h"][-16] = bar(START + 8 * H, 10005, low=9999)
    assert len(list(s.setups(inputs, START, START + D, rejected))) == 1
    inputs.bars["1h"][-19] = replace(double, open_time=START + 5 * H)
    assert [x.time for x in s.setups(inputs, START, START + D, rejected)] == [START + 8 * H]


def test_05_doppeltes_risiko():
    hours = [bar(START + i * H, 10000, low=9990, high=10010) for i in range(15)]
    # ATR 20, Stop 9985, Verlust 15 + 18 = 33. Zielabstand 66 + 16 = 82.
    rejected = Counter()
    for target in (10081.99, 10082, 10082.01):
        desk = {"plans": [{"kind": "fail_down", "target": target}]}
        result = s._risk(hours, 1, 9990, desk, rejected)
        assert result == ((9985, target) if target >= 10082 else None)
    assert rejected["2r"] == 1


def test_06_stimmen_und_einheiten():
    t = START + 6 * H
    for direction in (1, -1, 0):
        price = 10000
        hours = [bar(t - (250 - i) * H, price - 50 * direction, buy=5 + direction) for i in range(250)]
        hours[-1] = bar(t - H, price, buy=5 + direction)
        hours[-3] = bar(t - 3 * H, price - 500 * direction, buy=5 + direction)
        hours[-2] = bar(t - 2 * H, price - 500 * direction, buy=5 + direction)
        oi = [data.OpenInterest(x - 5 * M, 100 if x < t - H else 105) for x in range(t - 250 * H, t + H, H)]
        orders = {t // D - i: [] for i in range(3)}
        if direction:
            orders[t // D] = [(t - 3000 - i, 10000, 150, direction) for i in range(3)]
        profiles = [{"start": (START - 2 * D) // 1000, "end": (START - D) // 1000,
                     "poc": price + 100 * direction - 2.5, "poc_mid": price + 100 * direction, "step": 5, "complete": True},
                    {"end": START // 1000, "val": 9900, "vah": 10100, "complete": True},
                    {"end": t // 1000, "val": 9900 + direction, "vah": 10100 + direction, "complete": False}]
        minutes = [bar(x, price - 20 * direction, M) for x in range(START - D, t, M)]
        trend_bars = [bar(b.open_time, price - 50 * direction) for b in hours]
        trend_bars[-15] = bar(hours[-15].open_time, price - 20 * direction)
        trend_bars[-1] = bar(hours[-1].open_time, price)
        frames = {tf: s._chart(trend_bars) for tf in ("15m", "30m", "1h", "4h", "1D")}
        macro = dict.fromkeys(s.MACRO, direction)
        funding = [data.FundingRate(t, -0.001 * direction)]
        desk = {"price_read": {"tf": "1h", "structure": "mixed"},
                "auction": {"range": {"val": price - (1 if direction == 1 else 200),
                                      "vah": price + (1 if direction == -1 else 200)}},
                "flow": {"move_pct": direction, "cvd_btc": direction},
                "absorptions": [{"kind": "selling" if direction == 1 else "buying"}] if direction else []}
        values = s._values(frames, hours, hours, oi, funding, orders, profiles, minutes, desk, macro, START, t)
        for key in (1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 16, 17, 18, 19, 23, 24, 32, 33, 34, 35):
            assert values[key] == direction, key
        assert all(values[key] is None for key in s.MISSING)
        assert all(values[key] == 0 for key in (10, 15, 25, 26))
        if direction:
            model = s._desk(hours, hours, oi, sample_profiles(), frames["4h"], {"status": "OK", "vote": 0}, t)
            assert s.market_desk.verdict(model)["votes"]["flow"] == direction
    votes = dict.fromkeys(range(1, 39), 0)
    for i, n in enumerate((1, 2, 8, 9, 14, 16), 1):
        votes[n] = 1
        sources, margin = s._votes(votes)
        assert margin == i // 2
        assert sources["Orderbuch"] == 0
        assert (margin >= s.VERDICT_MARGIN) == (n == 16)


def sample_profiles():
    return [s._profile([bar(x, 10000, M) for x in range(day, day + D, M)], day, None)
            for day in (START - 2 * D, START - D)]


def test_07_market_read(monkeypatch):
    build = Mock(wraps=s.market_desk.build)
    verdict = Mock(wraps=s.market_desk.verdict)
    monkeypatch.setattr(s.market_desk, "build", build)
    monkeypatch.setattr(s.market_desk, "verdict", verdict)
    inputs = sample()
    inputs.bars["4h"] = [bar(b.open_time, step=4 * H) for b in inputs.bars["4h"]]  # ohne Trend, also neutral
    cases = list(s.setups(inputs, START, START + D, Counter()))
    assert len(cases) == 1
    case = cases[0]
    desk = verdict.call_args.args[0]
    assert build.call_count >= 1 and verdict.call_count == 1
    assert s.market_desk.verdict(desk)["lean"] == "neutral"
    assert case.selected("B") and case.market_side == "long"
    assert (case.val, case.vah) == (desk["auction"]["range"]["val"], desk["auction"]["range"]["vah"])
    assert case.target == next(p["target"] for p in desk["plans"] if p["kind"] == "fail_down")
    assert build.call_args.kwargs["now"].timestamp() == (case.time + H) / 1000 - 1


def test_08_alle_arme():
    inputs = sample(3)
    end = START + 3 * D
    cases = list(s.setups(inputs, START, end, Counter()))
    assert len(cases) == 3
    all_signals = [replace(x, margin=3 * x.side, market_side=s.SIDES[x.side]) for x in cases]
    arms, trades = s._backtests(inputs.bars["1h"], all_signals, inputs.funding, START, end)
    assert trades["A"] == trades["B"] == trades["Rahmen"]
    assert arms["A"] == arms["Rahmen"]
    assert arms["A"]["netto"]["offen"] == 1
    assert arms["A"]["ignoriert"] == 2
    assert arms["A"]["brutto"]["expectancy_r"] == 0
    assert arms["A"]["stress"]["trades"] == arms["A"]["netto"]["trades"]
    for case in cases[::2]:
        entry = inputs.bars["1h"][case.index + 1]
        inputs.bars["1h"][case.index + 1] = replace(entry, high=11000)
    arms, trades = s._backtests(inputs.bars["1h"], all_signals, inputs.funding, START, end)
    assert trades["A"] == trades["Rahmen"] and len(trades["A"]) == 2
    assert arms["A"]["netto"]["expectancy_r"] < arms["A"]["brutto"]["expectancy_r"]


def test_09_zufall_und_bootstrap():
    from src.research_lab.stats.random_entry import random_entry_pvalue

    rng = random.Random(931)
    start, end = s.SECTIONS["training"]
    false_positives = 0
    for _ in range(200):
        price = 10000
        bars = []
        for i in range(160):
            change = rng.choice((-40, 40))
            bars.append(replace(bar(start + i * H, price, low=min(price, price + change) - 1,
                                    high=max(price, price + change) + 1), close=price + change))
            price += change
        cases = []
        for i in range(20, 100):
            side = 1 if i % 2 else -1
            close = bars[i].close
            margin = 3 * side if i % 20 < 5 else 0
            cases.append(s.Setup(i, bars[i].open_time, side, close, close - 80 * side, close + 160 * side,
                                 0, 0, {}, {}, margin, None, False))
        _, trades = s._backtests(bars, cases, [], start, end)
        z1 = random_entry_pvalue(bars, trades["A"], H, runs=s.RUNS, seed=6301, start_ms=start, end_ms=end)
        z2 = s._z2(bars, cases, [], 6303)
        false_positives += max(z1, z2) < 0.05
    assert false_positives <= 16

    # 200 getrennte Einstiege, jeder mit +0,5 R netto. Der Vergleich enthält
    # gleich viele Verlustfälle und die übrigen Stunden als Zufallspool.
    bars = [bar(start + i * H, 10000, low=9990, high=10010) for i in range(2500)]
    cases = []
    winners = set(rng.sample(range(20, 2420, 6), 200))
    for i in range(20, 2420, 6):
        take = i in winners
        entry = 10003
        risk = 100
        target_r = (0.5 * risk + 2 * entry * 0.0005 + entry * 0.0003 * 0.9995) / (risk * 0.9997 * 0.9995)
        bars[i + 1] = bar(start + (i + 1) * H, 10000, low=9990 if take else 9800, high=10100)
        cases.append(s.Setup(i, bars[i].open_time, 1, 10000, entry - risk, 10000 + (risk - 3) * target_r,
                             0, 0, {}, {}, 3 if take else 0, None if take else "long", False))
    inputs = s.Inputs({"1h": bars}, [], [], {}, {})
    result, trades = s._evaluate(inputs, cases, "training", True)
    assert (result, trades) == s._evaluate(inputs, cases, "training", True)
    assert result["arme"]["A"]["netto"]["trades"] == 200
    assert result["arme"]["A"]["netto"]["expectancy_r"] == pytest.approx(0.5)
    assert result["p"]["H1"] < 0.05
    assert result["p"]["H2"] < 0.05
    assert result["H1"] == result["H2"] == "BESTANDEN"


def test_10_count_und_sperren(monkeypatch, tmp_path):
    inputs = sample()
    monkeypatch.setattr(data, "datenreife", lambda root: {"ok": True})
    monkeypatch.setattr(data, "data_files", lambda root: {"synthetisch": "a" * 64})
    monkeypatch.setattr(s, "_load", lambda root, end: inputs)
    path = tmp_path / "count.json"
    s.main(["count", "--data", str(tmp_path), "--out", str(path)])
    counted = json.loads(path.read_text())
    assert counted["gate"] == 0
    assert counted["abschnitte"]["training"]["gesamt"]["Rahmen"] == 1
    assert counted["abschnitte"]["training"]["jahre"]["2020"]["long"]["A"] == 0
    assert counted["abschnitte"]["validierung"]["jahre"]["2024"]["short"]["B"] == 0

    def check(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                assert key.lower() not in ("r", "rendite", "treffer", "ausstieg", "kurse")
                assert not any(word in key.lower() for word in ("rendite", "treffer", "ausstieg", "profit"))
                check(value)
        else:
            assert isinstance(obj, int) or isinstance(obj, str) and len(obj) == 64

    check(counted)
    out = tmp_path / "training.json"
    with pytest.raises(ValueError, match="Gate"):
        s.evaluate(tmp_path, "training", counted, out)
    counted["gate"] = 1
    for name, threshold in s.GATE.items():
        counted["abschnitte"][name]["gesamt"].update(A=threshold, B=threshold)
    wrong = {**counted, "hashes": {**counted["hashes"], "s63.py": "wrong"}}
    with pytest.raises(ValueError, match="Hash"):
        s.evaluate(tmp_path, "training", wrong, out)
    monkeypatch.setattr(s, "_frozen", lambda: "synthetic")
    with pytest.raises(ValueError, match="Training"):
        s.evaluate(tmp_path, "validierung", counted, out)
    case, = s.setups(inputs, START, START + D, Counter())
    inputs.bars["1h"].extend(bar(t) for t in range(START + D, START + 60 * D, H))
    cases = [replace(case, time=START + i * D + 5 * H, index=case.index + i * 24,
                     margin=3, market_side="long") for i in range(60)]
    monkeypatch.setattr(s, "setups", lambda *args: iter(cases))
    counted["abschnitte"]["training"] = s._counts(cases, Counter(), "training")
    out.touch()
    with pytest.raises(FileExistsError):
        s.evaluate(tmp_path, "training", counted, out)
    # Fehler vor der Rechnung verbrauchen den einmaligen Lauf nicht.
    with pytest.raises(FileNotFoundError):
        s.evaluate(tmp_path, "training", counted, tmp_path / "fehlt" / "x.json")
    other = json.loads(json.dumps(counted))
    other["abschnitte"]["training"]["gesamt"]["Vorsprung_1"] += 1
    with pytest.raises(ValueError, match="weichen ab"):
        s.evaluate(tmp_path, "training", other, tmp_path / "x.json")
    assert not (tmp_path / "evaluate_training.lock").exists()
    out = tmp_path / "first.json"
    s.evaluate(tmp_path, "training", counted, out)
    result = json.loads(out.read_text())
    assert result["hashes"] == counted["hashes"]
    assert result["H1"] == "KEIN URTEIL"
    assert set(json.loads((tmp_path / "trades_training.json").read_text())) == set(s.ARMS)
    with pytest.raises(ValueError, match="Training"):
        s.evaluate(tmp_path, "validierung", counted, tmp_path / "val.json", result)
    assert json.loads((tmp_path / "evaluate_training.lock").read_text())["commit"] == "synthetic"
    with pytest.raises(FileExistsError):
        s.evaluate(tmp_path, "training", counted, tmp_path / "other.json")


def test_11_offener_poc():
    t = START + 5 * H
    limits = {"val": 9000, "vah": 11000}
    profiles = [{"end": (START - D) // 1000, "poc": 10100, "poc_mid": 10110, "step": 20, "complete": True},
                {"end": START // 1000, "val": 1, "vah": 2, "complete": True}, {"val": 1, "vah": 2, "complete": False}]
    calm = [bar(x, 10000, M) for x in range(START - D, t, M)]

    def vote(minutes):
        return s._auction(10000, limits, profiles, minutes, START, t)[11]

    # Die Zeile reicht von 10100 bis unter 10120, wie im Chart; gezeichnet wird die Mitte 10110.
    for low, high, expected in ((9999, 10099.9, 1), (9999, 10100, 0), (10119.9, 10130, 0), (10120, 10130, 1)):
        assert vote([*calm[:-1], bar(t - M, 10000, M, low=low, high=high)]) == expected
    assert vote(calm[:100] + calm[101:]) == 1


def test_12_ablehnungen():
    limits, rejected = {"val": 10000, "vah": 10300}, Counter()
    prev = bar(START - H)
    assert s._trigger([prev, prev, bar(START, 10051, low=9999)], START, limits, set(), rejected) is None
    assert s._trigger([prev, prev, bar(START, 10248, high=10301)], START, limits, set(), rejected) is None
    assert rejected["zone"] == 2
    hours = [bar(START + i * H, 10000, low=9990, high=10010) for i in range(15)]
    for target, ok in ((9918.01, False), (9917.99, True)):
        desk = {"plans": [{"kind": "fail_up", "target": target}]}
        assert bool(s._risk(hours, -1, 10010, desk, rejected)) is ok
    assert rejected["2r"] == 1
    for change, reason, number in (("tag", "unvollstaendiger_tag", 1), ("luecke", "luecke_15", 14), ("range", "keine_balance", 1)):
        inputs, rejected = sample(), Counter()
        if change == "tag":
            del inputs.bars["1m"][-(2 * 1440):-(2 * 1440) + 15]
        elif change == "luecke":
            del inputs.bars["1h"][-25]
        else:
            inputs.bars["1m"] = [bar(b.open_time, 10010 + 500 * ((b.open_time - START) // D), M) for b in inputs.bars["1m"]]
        assert not list(s.setups(inputs, START, START + D, rejected)), change
        assert rejected[reason] == number, change


def test_13_statistik_von_hand(monkeypatch):
    from src.research_lab.stats import random_entry

    results = {0: 1.0, 1: 0.0, 2: 0.0, 3: 0.0}
    monkeypatch.setattr(random_entry, "simulate_trade_detail", lambda bars, index, *args: (results[index], "target"))
    cases = [s.Setup(i, i, 1, 100, 99, 102, 0, 0, {}, {}, 3 if i == 0 else 0, None, False) for i in range(4)]
    # Nur eine von vier Drehungen erreicht die beobachtete Summe.
    assert s._z2([], cases, [], 1) == pytest.approx(1 / 4, abs=0.02)
    trade = Mock(signal_time=START, r=1.0)
    # A gewinnt nur in einem von 39 Monaten; fehlt er in der Ziehung, zählt sie gegen A.
    assert s._h2([trade], [Mock(signal_time=START, r=0.0)], "training", 1) == pytest.approx((38 / 39) ** 39, abs=0.02)


def test_14_laden_schneidet_am_abschnittsende(monkeypatch, tmp_path):
    end = s.SECTIONS["training"][1]
    read = []
    monkeypatch.setattr(data, "read_klines", lambda root, market, tf: [
        bar(end - data.INTERVAL_MS[tf], step=data.INTERVAL_MS[tf]), bar(end, step=data.INTERVAL_MS[tf])])
    monkeypatch.setattr(data, "read_oi", lambda root: [data.OpenInterest(end - 1, 1), data.OpenInterest(end, 1)])
    monkeypatch.setattr(data, "read_funding", lambda root: [data.FundingRate(end - 1, 0), data.FundingRate(end, 0)])
    monkeypatch.setattr(data, "usdt_changes", lambda root: {date(2023, 12, 31): 1.0, date(2024, 1, 1): 1.0})
    monkeypatch.setattr(data, "makro_changes", lambda root: {k: {date(2024, 1, 2): 1.0} for k in data.MAKRO})
    monkeypatch.setattr(data, "read_orders", lambda root, day: read.append(day) or [])
    inputs = s._load(tmp_path, end)
    assert all(len(b) == 1 for b in inputs.bars.values()) and len(inputs.oi) == len(inputs.funding) == 1
    assert inputs.changes == {"usdt": {date(2023, 12, 31): 1.0}, "dxy": {}, "qqq": {}, "spy": {}}
    assert inputs.orders.get(end // D) is None and not read
    assert inputs.orders.get(end // D - 1) == [] and read == [date(2023, 12, 31)]


def test_15_einfrieren(monkeypatch, tmp_path):
    def git(*args):
        s.subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.org", "-c", "commit.gpgsign=false",
                          *args], cwd=tmp_path, check=True, capture_output=True)

    files = {"CODE": "a.py", "LOADER": "b.py", "PLAN": "plan.md"}
    for name, file in files.items():
        (tmp_path / file).write_text("| Stand | Version 0.4, Entwurf |\n")
        monkeypatch.setattr(s, name, tmp_path / file)
    monkeypatch.setattr(s, "ROOT", tmp_path)
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "x")
    with pytest.raises(ValueError, match="1.0"):
        s._frozen()
    (tmp_path / "plan.md").write_text("| Stand | 27.12.2026, **Version 1.0, eingefroren.** |\n")
    with pytest.raises(ValueError, match="ohne Commit"):
        s._frozen()
    git("commit", "-qam", "y")
    assert len(s._frozen()) == 40


def test_16_validierung_nach_bestandenem_training(monkeypatch, tmp_path):
    inputs = sample()
    hashes = {"synthetisch": "a"}
    monkeypatch.setattr(s, "_hashes", lambda root: hashes)
    monkeypatch.setattr(s, "_frozen", lambda: "commit")
    monkeypatch.setattr(s, "_load", lambda root, end: inputs)
    monkeypatch.setattr(s, "setups", lambda *args: iter(()))
    seen = []
    monkeypatch.setattr(s, "_evaluate", lambda inputs, cases, name, carry: seen.append((name, carry)) or ({}, {}))
    monkeypatch.setattr(s, "_gate", lambda sections: True)
    counted = {"gate": 1, "hashes": hashes, "abschnitte": {n: s._counts([], Counter(), n) for n in s.SECTIONS}}
    training = {"abschnitt": "training", "H1": "BESTANDEN", "H2": "NICHT BESTANDEN", "hashes": hashes, "commit": "commit"}
    with pytest.raises(ValueError, match="Training"):
        s.evaluate(tmp_path, "validierung", counted, tmp_path / "v.json", training | {"commit": "anderer"})
    s.evaluate(tmp_path, "validierung", counted, tmp_path / "v.json", training)
    assert seen == [("validierung", False)]
    assert json.loads((tmp_path / "v.json").read_text())["abschnitt"] == "validierung"
