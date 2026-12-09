"""absorption-signal/1 (Uzi 09.12.2026): Absorption, auch "zurückgeholt", und nPOC als Papier-Einstieg. Nur Schatten."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.dashboard import absorption_signal as a

T0 = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)
ZONE = 49_375.0  # liegt auf einer 25-USD-Stufe


def _rows(closes: list[float], start: datetime = T0) -> list[dict]:
    return [{"open_time": (start + timedelta(minutes=i)).isoformat(), "high": c + 5, "low": c - 5, "close": c, "closed": True}
            for i, c in enumerate(closes)]


def _store(sells: float = 300.0, buys: float = 100.0, minute: int = 1) -> dict:
    """Große Verkäufe (3 Orders) und Käufe (1 Order) an ZONE in Minute ``minute``."""
    ms = int((T0 + timedelta(minutes=minute, seconds=10)).timestamp() * 1000)
    rows = [[ms + i, ZONE, sells / 3, -1] for i in range(3)] + [[ms + 5, ZONE, buys, 1]]
    return {"bubbles": {T0.date().isoformat(): rows}}


def _at(rows: list[dict]) -> datetime:
    return datetime.fromisoformat(rows[-1]["open_time"]) + timedelta(minutes=1, seconds=20)


def _lauf(closes: list[float], store: dict | None = None, view: dict | None = None) -> dict:
    """Schritt für Schritt wie live: jede Minute eine Kerze mehr."""
    stand = a._leer()
    rows = _rows(closes)
    for i in range(1, len(rows) + 1):
        stand = a.schritt(stand, store or _store(), rows[:i], _at(rows[:i]), view)
    return stand


def test_sellers_absorbed_and_price_moves_away_opens_long_at_confirmation() -> None:
    stand = _lauf([ZONE + 10, ZONE, ZONE - 10, ZONE + 20, ZONE + 60, ZONE + 140, ZONE + 150])
    assert len(stand["trades"]) == 1
    trade = stand["trades"][0]
    assert trade["richtung"] == "LONG" and trade["art"] == "gehalten" and trade["status"] == "OFFEN"
    assert trade["einstieg"] == ZONE + 140  # Schluss der Bestätigungskerze (5 Stufen = 125 USD über der Zone)
    assert trade["eroeffnet"].startswith("2026-12-09T14:06")  # Schluss der Kerze 14:05
    assert trade["stop"] < ZONE - 10  # unter dem tiefsten Tief seit der ersten großen Verkaufsorder
    assert trade["zone"]["aufgesaugt"] == "Verkäufer"


def test_brief_dip_below_and_reclaimed_is_zurueckgeholt() -> None:
    # Uzis zweiter Fall in klein: kurz unter die Zone (nicht mehr als 0,3 %), dann zurück und weg.
    closes = [ZONE + 10, ZONE - 60, ZONE - 80, ZONE + 5, ZONE + 60, ZONE + 130]
    trade = _lauf(closes)["trades"][0]
    assert trade["art"] == "zurueckgeholt" and trade["richtung"] == "LONG"


def test_sellers_getting_far_through_is_no_absorption() -> None:
    closes = [ZONE + 10, ZONE - 60, ZONE - 200, ZONE + 5, ZONE + 60, ZONE + 130]  # 200 USD > 0,3 % darunter
    assert _lauf(closes)["trades"] == []


def test_dip_not_reclaimed_in_time_is_no_absorption() -> None:
    closes = [ZONE + 10] + [ZONE - 50] * 11 + [ZONE + 10, ZONE + 140]
    assert _lauf(closes)["trades"] == []


def test_too_little_absorbed_volume_is_ignored() -> None:
    closes = [ZONE + 10, ZONE, ZONE + 60, ZONE + 140]
    assert _lauf(closes, _store(sells=90.0, buys=10.0))["trades"] == []
    assert _lauf(closes, _store(sells=160.0, buys=400.0))["trades"] == []  # Verkäufe unter 40 % der großen Orders


def test_no_entry_after_the_fact_and_running_candle_never_counts() -> None:
    rows = _rows([ZONE + 10, ZONE, ZONE + 60, ZONE + 140, ZONE + 150, ZONE + 160])
    # erst am Ende gerechnet: die Bestätigung (Minute 3) ist nicht die jüngste Kerze, also kein Einstieg nachträglich
    assert a.schritt(a._leer(), _store(), rows, _at(rows))["trades"] == []
    laufend = _rows([ZONE + 10, ZONE, ZONE + 60]) + [{**_rows([ZONE + 140], T0 + timedelta(minutes=3))[0], "closed": False}]
    assert a.schritt(a._leer(), _store(), laufend, _at(laufend))["trades"] == []


def test_stale_candles_decide_nothing() -> None:
    rows = _rows([ZONE + 10, ZONE, ZONE + 60, ZONE + 140])
    assert a.schritt(a._leer(), _store(), rows, _at(rows) + timedelta(minutes=5))["trades"] == []


def test_trade_follows_to_target_and_a_second_long_is_skipped_while_one_is_open() -> None:
    closes = [ZONE + 10, ZONE, ZONE - 10, ZONE + 20, ZONE + 60, ZONE + 140]
    stand = _lauf(closes)
    trade = stand["trades"][0]
    risiko = trade["risiko"]
    weiter = closes + [trade["einstieg"] + 3.2 * risiko]
    stand = _lauf(weiter)
    assert stand["trades"][0]["status"] == "GESCHLOSSEN" and stand["trades"][0]["grund"] == "ZIEL_2"
    assert stand["trades"][0]["netto_r"] < 2.25  # Kosten abgezogen

    zweite = _store()
    ms = int((T0 + timedelta(minutes=2, seconds=30)).timestamp() * 1000)
    zweite["bubbles"][T0.date().isoformat()] += [[ms + i, ZONE + 25, 70.0, -1] for i in range(3)]
    stand = _lauf([ZONE + 10, ZONE, ZONE + 30, ZONE + 20, ZONE + 60, ZONE + 140, ZONE + 170], zweite)
    assert [t["status"] for t in stand["trades"]] == ["OFFEN", "UEBERSPRUNGEN"]


def test_npoc_and_tim_zone_are_noted_and_npoc_target_tracked() -> None:
    view = {"all": [{"low": ZONE - 30, "high": ZONE + 20, "labels": ["1D nPOC 04.12.", "London High"]},
                    {"low": ZONE + 300, "high": ZONE + 310, "labels": ["1D nPOC 05.12."]},
                    {"low": ZONE + 900, "high": ZONE + 950, "labels": ["1W VAH"]}]}
    closes = [ZONE + 10, ZONE, ZONE - 10, ZONE + 20, ZONE + 60, ZONE + 140, ZONE + 320]
    trade = _lauf(closes, view=view)["trades"][0]
    assert trade["an_npoc"] and trade["npoc_labels"] == ["1D nPOC 04.12."]
    assert trade["an_tim_zone"] and "London High" in trade["tim_zone_labels"]
    assert trade["npoc_ziel"] == ZONE + 300 and trade["npoc_erreicht"]
    ohne = _lauf(closes)["trades"][0]
    assert not ohne["an_npoc"] and ohne["npoc_ziel"] is None and not ohne["an_tim_zone"]


def test_bilanz_counts_groups_only_for_closed_trades() -> None:
    stand = {"trades": [{"status": "GESCHLOSSEN", "netto_r": 2.0, "art": "zurueckgeholt", "an_npoc": True, "trend_tag": "mit"},
                        {"status": "GESCHLOSSEN", "netto_r": -1.1, "art": "gehalten", "an_tim_zone": True},
                        {"status": "OFFEN", "art": "gehalten"}]}
    b = a.bilanz(stand)
    assert b["alle"]["n"] == 2 and b["zurueckgeholt"]["n"] == 1 and b["an_npoc"]["summe_r"] == 2.0
    assert b["an_tim_zone"]["n"] == 1 and b["mit_tagestrend"]["n"] == 1 and b["offen"] == 1
    assert "erst ab 30" in a.render(b)[1]


def test_update_without_perp_data_does_nothing(tmp_path) -> None:
    assert a.update(tmp_path / "x.json", None, _rows([ZONE])) is None
    assert a.update(tmp_path / "x.json", _store(), []) is None
    assert not (tmp_path / "x.json").exists()


def test_update_writes_own_file(tmp_path) -> None:
    rows = _rows([ZONE + 10, ZONE, ZONE + 60, ZONE + 140])
    stand = a.update(tmp_path / "x.json", _store(), rows, now=_at(rows))
    assert stand["trades"][0]["richtung"] == "LONG"
    assert a.laden(tmp_path / "x.json")["trades"][0]["id"] == stand["trades"][0]["id"]
