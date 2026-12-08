from datetime import datetime, timedelta, timezone

from src.dashboard import einstieg_kontext as ek

AT = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


def tag(tage_zurueck, hoch, tief, schluss):
    offen = datetime(2026, 12, 7, tzinfo=timezone.utc) - timedelta(days=tage_zurueck)
    return {"open_time": offen, "close_time": offen + timedelta(days=1) - timedelta(milliseconds=1),
            "open": (hoch + tief) / 2, "high": hoch, "low": tief, "close": schluss, "timeframe": "1d"}


SERIES = {"1d": [tag(i, 100 + i, 90 - i, 95) for i in range(8, 0, -1)] + [tag(0, 200, 50, 120)]}  # letzte läuft noch


def test_vortag_und_woche_ohne_laufenden_tag():
    k = ek.kontext({"entry": 102.0}, SERIES, AT)
    assert k["vortag_lage"] == "ueber_vortageshoch"  # Vortag 101/89, laufender Tag 200/50 zählt nicht
    assert k["vortageshoch_pct"] == round((102 - 101) / 101 * 100, 3)
    assert k["woche_hoch_pct"] == round((102 - 107) / 107 * 100, 3)  # 7 geschlossene Tage: 1..7
    assert k["naechste_tagesmarke_pct"] == k["vortageshoch_pct"]


def test_gamma_nur_bis_planzeit():
    gamma = {"as_of": (AT - timedelta(minutes=5)).isoformat(),
             "all_expiries": {"call_wall": 102.2, "put_wall": 80.0, "gamma_flip": 95.0, "regime": "positive"}}
    k = ek.kontext({"entry": 102.0}, SERIES, AT, gamma)
    assert k["gamma"]["usable"] is True and k["gamma"]["wall_at_level"] is True
    spaet = {**gamma, "as_of": (AT + timedelta(minutes=5)).isoformat()}
    assert ek.kontext({"entry": 102.0}, SERIES, AT, spaet)["gamma"]["usable"] is False


def test_fehlt_alles_dann_kein_feld_und_plan_unveraendert():
    plans = [{"entry": None, "stop": 1.0}, {"entry": 100.0, "stop": 99.0}]
    out = ek.mit_kontext(plans, {}, AT)
    assert out == [{"entry": None, "stop": 1.0}, {"entry": 100.0, "stop": 99.0}]
    out = ek.mit_kontext([{"entry": 95.0, "stop": 94.0}], SERIES, AT)
    assert out[0]["stop"] == 94.0 and out[0]["einstieg_kontext"]["vortag_lage"] == "im_vortag"


def test_fehlt_gestern_dann_keine_tagesfelder():
    ohne_gestern = {"1d": [k for k in SERIES["1d"] if k["open_time"] != datetime(2026, 12, 6, tzinfo=timezone.utc)]}
    assert ek.kontext({"entry": 102.0}, ohne_gestern, AT) is None
