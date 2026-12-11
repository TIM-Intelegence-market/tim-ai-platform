"""S55/S56: Kernregeln auf künstlichen Kerzen (kein Look-ahead, Stop vor Ziel, Holdout-Sperre, Kosten)."""
from __future__ import annotations

import math
import zipfile
from pathlib import Path

from src.research_lab.studies import s55

DAY = s55.DAY_MS
M15 = 900_000


def _bar(t: int, o: float, h: float, l: float, c: float, v: float = 10.0, tbv: float = 5.0) -> dict:
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "tbv": tbv, "delta": 2 * tbv - v, "br": tbv / v}


def _flat_days(n_days: int, price: float = 100.0) -> list[dict]:
    return [_bar(d * DAY + k * M15, price, price + 1, price - 1, price) for d in range(n_days) for k in range(96)]


def test_load_klines_skips_holdout_files(tmp_path: Path) -> None:
    row = "1704067200000,1,2,0.5,1.5,10,0,0,0,6,0,0\n"
    for name in ("BTCUSDT-15m-2024-01", "BTCUSDT-15m-2025-01"):
        with zipfile.ZipFile(tmp_path / f"{name}.zip", "w") as z:
            z.writestr(f"{name}.csv", "open_time,open\n" + row.replace("1704067200000", "1735689600000") if "2025" in name else row)
    bars = s55.load_klines(tmp_path)
    assert len(bars) == 1 and bars[0]["t"] == 1704067200000
    assert math.isclose(bars[0]["delta"], 2.0) and math.isclose(bars[0]["br"], 0.6)


def test_context_uses_only_previous_day() -> None:
    bars = _flat_days(3)
    for b in bars[96:192]:  # Tag 1 hat ein höheres Hoch
        b["h"] = 120.0
    D = s55.daily_profile(bars)
    s55.add_context(bars, D)
    assert math.isnan(bars[10]["pd_h"])  # Tag 0 kennt keinen Vortag
    assert bars[100]["pd_h"] == 101.0  # Tag 1 sieht nur Tag 0, nicht sein eigenes Hoch
    assert bars[200]["pd_h"] == 120.0


def test_poc_sits_where_volume_is() -> None:
    bars = _flat_days(1)
    bars[5]["v"] = 10_000.0
    bars[5]["h"], bars[5]["l"] = 110.0, 109.9
    D = s55.daily_profile(bars)
    assert 109.8 < D[0]["poc"] < 110.1


def test_simulate_stop_wins_when_both_hit_same_bar() -> None:
    bars = [_bar(i * M15, 100, 100.5, 99.5, 100) for i in range(5)]
    bars[2] = _bar(2 * M15, 100, 103, 98, 100)  # trifft Stop 99 und Ziel 102 in einer Kerze
    res = s55.simulate(bars, [(0, 1, 99.0)], 2.0, "15m")
    assert res[0]["grund"] == "stop" and res[0]["R"] < -1.0


def test_simulate_costs_and_target() -> None:
    bars = [_bar(i * M15, 100, 100.5, 99.5, 100) for i in range(5)]
    bars[2] = _bar(2 * M15, 100, 102.5, 99.6, 102)
    res = s55.simulate(bars, [(0, 1, 99.0)], 2.0, "15m")
    t = res[0]
    assert t["grund"] == "ziel" and math.isclose(t["R_brutto"], 2.0)
    assert 1.8 < t["R"] < 2.0  # Gebühr 0,13 % + Funding kleiner als 0,2 R bei 1 % Risiko


def test_min_stop_widened_on_1h() -> None:
    bars = [_bar(i * 3_600_000, 100, 100.2, 99.9, 100) for i in range(4)]
    res = s55.simulate(bars, [(0, 1, 99.8)], 2.0, "1h")
    assert math.isclose(res[0]["stop"], 99.0)


def test_failed_break_signal_and_stop() -> None:
    bars = _flat_days(3)
    D = s55.daily_profile(bars)
    s55.add_context(bars, D)
    i = 2 * 96 + 40
    bars[i].update(h=103.0, c=102.0, tbv=8.0, br=0.8)  # Ausbruch über Vortageshoch 101 mit Käufern
    bars[i + 1].update(c=100.5)  # schließt zurück unter das Vortageshoch
    S = s55.h3_fav(bars)
    assert S and S[0][0] == i + 1 and S[0][1] == -1
    assert S[0][2] > 103.0  # Stop über dem höchsten Hoch seit dem Ausbruch


def test_stats_and_split() -> None:
    ts = [{"t": 1_600_000_000_000 + k * DAY, "R": r, "R_brutto": r + 0.1}
          for k, r in enumerate([1.0, -1.0, 2.0, -1.0] * 5)]
    st = s55.stats(ts, draws=200)
    assert st["n"] == 20 and math.isclose(st["mittel_R"], 0.25)
    sp = s55.split(ts)
    assert sp["training_2020_2023"]["n"] == 20 and sp["validierung_2024"]["n"] == 0
