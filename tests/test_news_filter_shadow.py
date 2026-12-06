"""News-Filter im Schatten (src/dashboard/news_filter_shadow.py): nur mitschreiben, kein Blick in die Zukunft."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from src.dashboard import news_filter_shadow as nf

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def candles(n: int, end: datetime, spike: bool = False) -> dict:
    rows = []
    for i in range(n):
        close = end - timedelta(minutes=15 * (n - 1 - i))
        big = spike and i >= n - 4
        rows.append({"open_time": (close - timedelta(minutes=15)).isoformat(), "close_time": close.isoformat(),
                     "high": 101.0 + (5 if big else 0), "low": 99.0, "volume": 10.0 * (5 if big else 1)})
    return {"15m": rows}


def write_log(path, items) -> None:
    path.write_text("".join(json.dumps(i) + "\n" for i in items))


def headline(title: str, at: datetime, hid: str = "h1") -> dict:
    return {"id": hid, "feed": "CoinDesk", "title": title, "link": "", "time": at.isoformat()}


def test_keywords_match_word_starts_only() -> None:
    assert nf.keywords("Exchange HACKED, funds drained") == ["hack", "hacked", "drained"]
    assert nf.keywords("Bitcoin liquidations top $1B") == ["liquidat"]
    assert nf.keywords("Shanghai urban seaward") == []  # mitten im Wort zählt nicht
    # Wie im Rücktest: Wortanfang genügt, also zählen auch "banner" und "warehouse" (bekannte Schwäche, bewusst gleich).
    assert nf.keywords("warehouse banner") == ["ban", "war"]


def test_blocks_only_with_headline_and_market(tmp_path) -> None:
    log, out = tmp_path / "headlines.jsonl", tmp_path / "shadow.jsonl"
    write_log(log, [headline("Major exchange hacked", T0 - timedelta(minutes=30))])
    state = nf.update(out, candles(700, T0, spike=True), now=T0, headline_log=log, calendar=[])
    assert state["headline"]["hit"] and state["market"]["hit"] and state["block"]
    quiet = nf.update(tmp_path / "quiet.jsonl", candles(700, T0), now=T0, headline_log=log, calendar=[])
    assert quiet["headline"]["hit"] and quiet["market"]["hit"] is False and not quiet["block"]


def test_headline_visible_only_from_first_sight(tmp_path) -> None:
    """Eine Meldung, die erst jetzt im Log auftaucht, zählt ab jetzt, nicht ab ihrer Veröffentlichung."""
    log, out = tmp_path / "headlines.jsonl", tmp_path / "shadow.jsonl"
    write_log(log, [])
    nf.update(out, candles(700, T0, spike=True), now=T0, headline_log=log, calendar=[])
    write_log(log, [headline("Exchange hack", T0 - timedelta(minutes=110))])
    later = T0 + timedelta(minutes=30)
    state = nf.update(out, candles(700, later, spike=True), now=later, headline_log=log, calendar=[])
    seen = [r for r in nf.load(out) if r["kind"] == "headline"][0]
    assert seen["seen_at"] == later.isoformat()
    assert state["headline"]["headlines"][0]["visible_at"] == later.isoformat()


def test_future_headline_is_ignored(tmp_path) -> None:
    log, out = tmp_path / "headlines.jsonl", tmp_path / "shadow.jsonl"
    write_log(log, [headline("Exchange hack", T0 + timedelta(minutes=5))])
    state = nf.update(out, candles(700, T0, spike=True), now=T0, headline_log=log, calendar=[])
    assert not state["headline"]["hit"] and not [r for r in nf.load(out) if r["kind"] == "headline"]


def test_calendar_alone_blocks(tmp_path) -> None:
    log = tmp_path / "headlines.jsonl"
    write_log(log, [])
    event = [{"kind": "CPI", "time": T0 + timedelta(minutes=20)}]
    state = nf.update(tmp_path / "s.jsonl", candles(700, T0), now=T0, headline_log=log, calendar=event)
    assert state["calendar"]["hit"] and state["block"]


def test_state_written_on_change_or_hourly_and_state_at(tmp_path) -> None:
    log, out = tmp_path / "headlines.jsonl", tmp_path / "shadow.jsonl"
    write_log(log, [])
    assert nf.update(out, candles(700, T0), now=T0, headline_log=log, calendar=[]) is not None
    assert nf.update(out, candles(700, T0), now=T0 + timedelta(minutes=1), headline_log=log, calendar=[]) is None
    assert nf.update(out, candles(700, T0), now=T0 + timedelta(hours=1), headline_log=log, calendar=[]) is not None
    rows = nf.load(out)
    assert nf.state_at(rows, T0 + timedelta(minutes=30))["at"] == T0.isoformat()
    assert nf.state_at(rows, T0 - timedelta(minutes=1)) is None
    assert nf.state_at(rows, T0 + timedelta(hours=3)) is None  # Lücke: nicht werten


def test_short_market_history_is_unknown_not_quiet(tmp_path) -> None:
    log = tmp_path / "headlines.jsonl"
    write_log(log, [])
    state = nf.update(tmp_path / "s.jsonl", candles(20, T0, spike=True), now=T0, headline_log=log, calendar=[])
    assert state["market"]["hit"] is None and state["market"]["status"] == "base_short" and not state["block"]


def test_evaluate_counts_blocked_trades(tmp_path) -> None:
    log, out, journal = tmp_path / "headlines.jsonl", tmp_path / "shadow.jsonl", tmp_path / "j.json"
    write_log(log, [headline("Exchange hacked", T0 - timedelta(minutes=10))])
    nf.update(out, candles(700, T0, spike=True), now=T0, headline_log=log, calendar=[])
    journal.write_text(json.dumps({"entries": [
        {"status": "CLOSED", "filled_at": (T0 + timedelta(minutes=5)).isoformat(), "net_r": -1.1},
        {"status": "CLOSED", "filled_at": (T0 - timedelta(days=1)).isoformat(), "net_r": 2.0},
        {"status": "EXPIRED", "filled_at": None, "net_r": None}]}))
    book = nf.evaluate(out, {"30m": journal})["books"]["30m"]
    assert book == {"trades": 1, "no_shadow": 1, "net_r": -1.1, "blocked": 1, "blocked_losers": 1,
                    "blocked_winners": 0, "blocked_r": -1.1}
