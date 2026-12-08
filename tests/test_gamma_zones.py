"""Gamma zones confirmed by the order book: walls, archive reader, confirmation, chart band and shadow log."""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest

from src.dashboard import gamma_zones
from src.research_lab.orderbook import walls
from src.research_lab.orderbook.book import Book

T0 = 1_800_000_000_000  # ms


def _book(wall_bid: float = 0.0, wall_ask: float = 0.0) -> Book:
    """Mid 100 000, one unit per 50 USD bucket on 40 buckets per side, optional walls at 99 000 and 101 000."""
    book = Book()
    snap = {"lastUpdateId": 1,
            "bids": [[f"{99_990 - 50 * i:.1f}", "1"] for i in range(40)],
            "asks": [[f"{100_010 + 50 * i:.1f}", "1"] for i in range(40)]}
    if wall_bid:
        snap["bids"].append(["99010.0", str(wall_bid)])
    if wall_ask:
        snap["asks"].append(["101020.0", str(wall_ask)])
    book.load_snapshot(snap)
    return book


def test_wall_needs_enter_factor_and_thirty_minutes() -> None:
    tracker = walls.Tracker(50.0)
    tracker.scan(T0, _book(wall_bid=3.0))            # bucket 99 000 holds 4, below 5 x median 1
    assert not tracker.walls
    for minute in range(30):
        tracker.scan(T0 + minute * 60_000, _book(wall_bid=9.0))
    assert tracker.walls and tracker.standing() == []  # 29 minutes old
    tracker.scan(T0 + 30 * 60_000, _book(wall_bid=9.0))
    (wall,) = tracker.standing()
    assert (wall["side"], wall["low"], wall["high"], wall["qty"]) == ("bid", 99_000.0, 99_050.0, 10.0)
    assert wall["notional_usd"] == (10 * 99_025)


def test_wall_stays_on_stay_factor_and_goes_when_pulled_or_after_a_hole() -> None:
    tracker = walls.Tracker(50.0)
    for minute in range(31):
        tracker.scan(T0 + minute * 60_000, _book(wall_ask=9.0))
    assert len(tracker.standing()) == 1
    tracker.scan(T0 + 31 * 60_000, _book(wall_ask=2.0))   # 3 x median: kept (stay factor 2.5)
    assert len(tracker.standing()) == 1
    tracker.scan(T0 + 32 * 60_000, _book(wall_ask=0.5))   # pulled
    assert tracker.standing() == []
    for minute in range(33, 70):
        tracker.scan(T0 + minute * 60_000, _book(wall_ask=9.0))
    assert len(tracker.standing()) == 1
    tracker.scan(T0 + 80 * 60_000, _book(wall_ask=9.0))   # 10 minutes without a scan: age starts again
    assert tracker.standing() == []


def _rows(start_ms: int, minutes: int, wall: str, first_u: int = 2) -> list[dict]:
    rows = []
    for i in range(minutes):
        u = first_u + i
        rows.append({"kind": "depth", "recv_ms": start_ms + i * 60_000,
                     "msg": {"e": "depthUpdate", "E": start_ms + i * 60_000, "s": "BTCUSDT", "U": u - 1, "u": u, "pu": u - 1,
                             "b": [["99010.0", wall]], "a": []}})
    return rows


def _snapshot_row(at_ms: int) -> dict:
    book = _book()
    return {"kind": "snapshot", "recv_ms": at_ms,
            "msg": {"lastUpdateId": 1, "bids": [[p, str(q)] for p, q in book.bids.items()],
                    "asks": [[p, str(q)] for p, q in book.asks.items()]}}


def test_tail_follows_a_growing_segment_and_the_next_day(tmp_path: Path) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    first = folder / "2027-01-15.100.jsonl.gz"
    fh = gzip.open(first, "xb")
    rows = [_snapshot_row(T0)] + _rows(T0, 20, "9")
    fh.write(("\n".join(json.dumps(r) for r in rows) + "\n").encode())
    fh.flush()                                           # the recorder's sync flush: file still open
    tail = walls.Tail(tmp_path, "BTCUSDT")
    assert tail.advance() is True
    assert tail.book.synced and tail.view()["walls"] == [] and tail.view()["candidates"] == 1
    more = _rows(T0 + 20 * 60_000, 15, "9", first_u=22)
    fh.write(("\n".join(json.dumps(r) for r in more) + "\n").encode())
    fh.flush()
    assert tail.advance() is True
    assert [w["low"] for w in tail.view()["walls"]] == [99_000.0]
    fh.close()
    second = folder / "2027-01-16.100.jsonl.gz"          # same run, next day: the book goes on
    with gzip.open(second, "xb") as fh2:
        fh2.write((json.dumps(_rows(T0 + 35 * 60_000, 1, "0", first_u=37)[0]) + "\n").encode())
    assert tail.advance() is True
    assert tail.path == second and tail.book.synced and tail.view()["walls"] == []


def test_tail_reads_in_small_steps_and_survives_a_missing_archive(tmp_path: Path) -> None:
    assert walls.Tail(tmp_path, "BTCUSDT").advance() is False
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    rows = [_snapshot_row(T0)] + _rows(T0, 40, "9")
    with gzip.open(folder / "2027-01-15.100.jsonl.gz", "xb") as fh:
        fh.write(("\n".join(json.dumps(r) for r in rows) + "\n").encode())
    tail = walls.Tail(tmp_path, "BTCUSDT")
    steps = 0
    while not tail.advance(max_bytes=200):
        steps += 1
        assert steps < 500
    assert steps > 1 and len(tail.view()["walls"]) == 1


WALL = {"side": "bid", "low": 99_000.0, "high": 99_050.0, "qty": 400.0, "ratio": 8.0, "notional_usd": 39_610_000,
        "since_ms": T0}
LEVELS = [{"key": "put_wall", "name": "Put Wall", "price": 99_200.0, "note": ""},
          {"key": "oi_put", "name": "Put-OI-Wand", "price": 99_000.0, "note": ""},
          {"key": "call_wall", "name": "Call Wall", "price": 105_000.0, "note": ""},
          {"key": "max_pain", "name": "Max Pain", "price": 99_020.0, "note": ""}]


def test_confirm_only_gamma_levels_near_a_wall_and_merges_levels_on_one_wall() -> None:
    (zone,) = gamma_zones.confirm(LEVELS, [WALL])
    assert zone["name"] == "Put-OI-Wand + Put Wall" and (zone["low"], zone["high"]) == (99_000.0, 99_200.0)
    far = [{**LEVELS[0], "price": 99_400.0}]             # 350 USD above the wall edge, tolerance 298
    assert gamma_zones.confirm(far, [WALL]) == []
    assert gamma_zones.confirm([LEVELS[3]], [WALL]) == []  # max pain is not a gamma level


def _view(now: datetime, **over) -> dict:
    walls_view = {"last_event_ms": int(now.timestamp() * 1000) - 5_000, "caught_up": True, "synced": True,
                  "mid": 99_500.0, "walls": [WALL], **over}
    return gamma_zones.build({"levels": LEVELS, "as_of": now.isoformat()}, walls_view, now)


def test_build_hides_zones_when_the_book_is_old_or_still_read_in() -> None:
    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    assert _view(now)["status"] == "OK" and len(_view(now)["zones"]) == 1
    stale = _view(now, last_event_ms=int((now - timedelta(minutes=11)).timestamp() * 1000))
    assert (stale["status"], stale["zones"]) == ("STALE", [])
    assert _view(now, caught_up=False)["status"] == "CATCHING_UP"
    assert _view(now, synced=False)["status"] == "STALE"
    assert gamma_zones.build({"levels": LEVELS}, None, now)["status"] == "MISSING"
    assert gamma_zones.build(None, {"last_event_ms": int(now.timestamp() * 1000), "caught_up": True, "synced": True, "walls": [WALL]}, now)["status"] == "NO_GAMMA"


def test_chart_drawing_is_a_band_with_a_plain_note() -> None:
    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    drawings, notes = gamma_zones.chart_drawings(_view(now), {"visits": [{"outcome": "gehalten"}, {"outcome": "gebrochen"}]}, now)
    (drawing,) = drawings
    assert drawing["group"] == "gamma_ob" and drawing["band"] == [99_000.0, 99_200.0] and drawing["price"] == 99_000.0
    assert "Kaufmauer" in drawing["note"] and "zurückgezogen" in drawing["note"]
    assert notes == ["Gamma-Zonen mit Orderbuch: 1 bestätigt, Berührungen 2 (1 gehalten, 1 gebrochen), Urteil ab 30."]
    assert gamma_zones.chart_drawings(_view(now), None, now + timedelta(minutes=11)) == ([], [])


def test_shadow_log_counts_held_broken_and_pulled() -> None:
    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    view = _view(now)

    def step(state, price, minute, v=view):
        return gamma_zones.track(state, v, price, (now + timedelta(minutes=minute)).isoformat())

    state = step(None, 99_500.0, 0)
    assert state["open"] == []
    state = step(state, 99_150.0, 1)                      # into the zone from above
    assert state["open"][0]["from"] == "oben" and state["open"][0]["wall_pulled"] is False
    state = step(state, 99_100.0, 2)
    assert len(state["open"]) == 1 and state["visits"] == []
    state = step(state, 99_400.0, 3)                      # out on the side it came from
    assert state["visits"][-1]["outcome"] == "gehalten" and state["open"] == []
    state = step(state, 99_100.0, 4)
    pulled = {**view, "zones": []}
    state = step(state, 99_050.0, 5, pulled)              # wall gone while the visit runs
    assert state["open"][0]["wall_pulled"] is True
    state = step(state, 98_800.0, 6, pulled)              # through
    assert state["visits"][-1]["outcome"] == "gebrochen" and state["visits"][-1]["wall_pulled"] is True
    assert gamma_zones.summary(state) == {"open": 0, "closed": 2, "held": 1, "broken": 1, "pulled": 1}
    state = step(state, 99_500.0, 7)
    state = step(state, 99_100.0, 30)                     # 23 minutes without a step: side unknown, no visit
    assert state["open"] == []


def test_refresh_and_update_write_only_state_and_their_own_file(tmp_path: Path) -> None:
    folder = tmp_path / "book" / "BTCUSDT"
    folder.mkdir(parents=True)
    now = datetime.fromtimestamp((T0 + 39 * 60_000) / 1000, timezone.utc)
    with gzip.open(folder / "2027-01-15.100.jsonl.gz", "xb") as fh:
        fh.write(("\n".join(json.dumps(r) for r in [_snapshot_row(T0)] + _rows(T0, 40, "9")) + "\n").encode())
    state = SimpleNamespace(lock=RLock(), gamma={"BTCUSDT": {"as_of": now.isoformat(), "levels": [{"key": "put_wall", "name": "Put Wall", "price": 99_100.0, "note": ""}]}}, gamma_zones={})
    gamma_zones._TAILS.clear()
    view = gamma_zones.refresh(state, "BTCUSDT", root=tmp_path / "book", now=now)
    assert view["status"] == "OK" and state.gamma_zones["BTCUSDT"]["zones"][0]["name"] == "Put Wall"
    assert gamma_zones.refresh(state, "ETHUSDT", root=tmp_path / "book") is None
    path = tmp_path / "journal" / "watch.json"
    saved = gamma_zones.update(path, view, view["mid"], now)
    assert saved["ruleset"] == gamma_zones.RULESET and gamma_zones.load(path)["last_price"] == view["mid"]
    assert gamma_zones.update(path, None, 1.0) is None
    assert sorted(p.name for p in (tmp_path / "journal").iterdir()) == ["watch.json"]


def test_chart_model_carries_the_group_and_the_script_draws_the_band() -> None:
    from src.dashboard.chart_live import DEFAULT_GROUPS, GROUP_NAMES
    from src.dashboard.public_en import GROUPS_EN

    assert "gamma_ob" in DEFAULT_GROUPS and "gamma_ob" in GROUP_NAMES and "gamma_ob" in GROUPS_EN
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/assets/tim_chart.js").read_text(encoding="utf-8")
    assert "d.group === 'gamma_ob' && Array.isArray(d.band)" in script
    assert "zoneFill.visible = groups.has('gamma_ob')" in script


def test_tail_skips_old_rows_unparsed_and_starts_at_the_first_snapshot_in_the_window(tmp_path: Path) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    later = T0 + 100 * 60_000
    rows = [_snapshot_row(T0)] + _rows(T0, 100, "9") + [_snapshot_row(later)] + _rows(later, 5, "9")
    with gzip.open(folder / "2027-01-15.100.jsonl.gz", "xb") as fh:
        fh.write(("\n".join(json.dumps(r, separators=(",", ":")) for r in rows) + "\n").encode())
    tail = walls.Tail(tmp_path, "BTCUSDT", skip_before_ms=later)
    assert tail.advance() is True
    assert tail.book.synced and tail.view()["candidates"] == 1 and tail.view()["walls"] == []  # the wall is 4 minutes old here
    assert walls._recv_ms(b'{"kind":"gap","from_ms":1,"to_ms":2}') > later
    assert walls._recv_ms(b'{"kind":"depth","recv_ms":123,"msg":{}}') == 123


def test_zone_uses_every_standing_wall_not_only_the_five_largest() -> None:
    """Offline check 22.11.2026: a smaller wall right at the put wall dropped out behind five larger walls further away."""
    book = Book()
    bids = [[f"{99_990 - 50 * i:.1f}", "1"] for i in range(40)]
    for k in range(5):                                         # five large walls far below the level
        bids.append([f"{98_060 + 50 * k:.1f}", "20"])
    bids.append(["99010.0", "6"])                                # the small wall at the level (bucket 99 000 holds 7)
    book.load_snapshot({"lastUpdateId": 1, "bids": bids, "asks": [[f"{100_010 + 50 * i:.1f}", "1"] for i in range(40)]})
    tracker = walls.Tracker(50.0)
    for minute in range(31):
        tracker.scan(T0 + minute * 60_000, book)
    shown, every = tracker.standing(), tracker.standing(None)
    assert len(shown) == 5 and all(w["low"] < 98_400 for w in shown)
    assert any(w["low"] == 99_000.0 for w in every) and len(every) == 6
    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    view = _view(now, walls=shown, walls_all=every)
    assert view["ruleset"] == "gamma-orderbuch/1.1" and len(view["walls"]) == 5
    (zone,) = view["zones"]
    assert zone["wall_low"] == 99_000.0 and "Put Wall" in zone["name"]
    assert _view(now, walls=shown)["zones"] == []               # an old reader without walls_all keeps the old answer


def test_old_gamma_snapshot_with_fresh_walls_marked_stale_no_gamma_ob_zone() -> None:
    """P21-2-01: an old gamma snapshot (older than STALE_AFTER) with fresh walls must be marked
    STALE/NO_GAMMA and must not draw a confirmed gamma-ob zone.

    The gamma snapshot age (Deribit fetch time) is separate from the order book walls age.
    Even if walls are fresh, an old gamma snapshot means the gamma levels are not current,
    so no confirmed zones should be drawn.
    """
    from datetime import timedelta

    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    fresh_walls_view = {"last_event_ms": int(now.timestamp() * 1000) - 5_000, "caught_up": True, "synced": True,
                        "mid": 99_500.0, "walls": [WALL]}
    # Gamma snapshot is old: 25 minutes, beyond gamma_data.STALE_AFTER (20 minutes, the plain gamma layer's rule).
    # (The red baseline used exactly 20 minutes; at the boundary the gamma layer itself still shows the snapshot.)
    old_gamma_as_of = now - timedelta(minutes=25)
    gamma_with_old_as_of = {"levels": LEVELS, "as_of": old_gamma_as_of.isoformat()}

    view = gamma_zones.build(gamma_with_old_as_of, fresh_walls_view, now)

    # Expectation: status should indicate stale/no-gamma, and no zones should be confirmed
    # The current implementation does NOT check gamma age, only walls age.
    # This test captures the red baseline - it will fail until the implementation checks gamma age.
    assert view["status"] in ("STALE", "NO_GAMMA"), f"Expected STALE or NO_GAMMA, got {view['status']}"
    assert view["zones"] == [], f"Expected no zones with old gamma, got {view['zones']}"

    # Chart drawings must not produce gamma_ob drawings for an old gamma snapshot
    drawings, _ = gamma_zones.chart_drawings(view, None, now)
    assert drawings == [], f"Expected no gamma_ob drawings with old gamma, got {drawings}"


def test_gamma_age_uses_the_gamma_layer_rule_and_fails_closed_without_time() -> None:
    """P21-2-01: zones follow gamma_data.STALE_AFTER exactly; a snapshot without a readable as_of draws nothing."""
    from src.dashboard import gamma_data

    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    walls_view = {"last_event_ms": int(now.timestamp() * 1000) - 5_000, "caught_up": True, "synced": True,
                  "mid": 99_500.0, "walls": [WALL]}
    at_limit = gamma_zones.build({"levels": LEVELS, "as_of": (now - gamma_data.STALE_AFTER).isoformat()}, walls_view, now)
    assert at_limit["status"] == "OK" and at_limit["zones"]          # the plain gamma layer still shows this snapshot
    assert gamma_data.with_age({"as_of": at_limit["gamma_as_of"]}, now)["stale"] is False
    for broken in ({"levels": LEVELS}, {"levels": LEVELS, "as_of": None}, {"levels": LEVELS, "as_of": "gestern"}):
        view = gamma_zones.build(broken, walls_view, now)
        assert view["status"] == "STALE" and view["zones"] == []
        assert gamma_zones.chart_drawings(view, None, now)[0] == []


def test_gamma_expires_between_build_and_draw() -> None:
    from src.dashboard import gamma_data

    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    walls_view = {"last_event_ms": int(now.timestamp() * 1000), "caught_up": True, "synced": True,
                  "mid": 99_500.0, "walls": [WALL]}
    gamma = {"levels": LEVELS, "as_of": (now - gamma_data.STALE_AFTER + timedelta(seconds=1)).isoformat()}
    view = gamma_zones.build(gamma, walls_view, now)
    assert view["zones"]
    assert gamma_zones.chart_drawings(view, None, now + timedelta(seconds=2)) == ([], [])


def test_public_page_gets_the_zones_in_english() -> None:
    """Uzi 22.11.2026 "öffentlich": the yellow zones on tim-online.online too, without German text."""
    from src.dashboard.public_en import english_chart_model

    now = datetime(2027, 1, 15, 12, tzinfo=timezone.utc)
    drawings, notes = gamma_zones.chart_drawings(_view(now), {"visits": [{"outcome": "gehalten"}, {"outcome": "gebrochen"}]}, now)
    model = english_chart_model({"drawings": drawings, "notes": notes, "groups": {"gamma_ob": "x"}})
    (drawing,) = model["drawings"]
    assert drawing["label"].startswith("Gamma zone ") and drawing["band"] == [99_000.0, 99_200.0]
    assert drawing["note"].startswith("Gamma level ") and "buy wall" in drawing["note"] and "pulled at any time" in drawing["note"]
    assert model["notes"] == ["Gamma zones with an order book wall: 1 confirmed, touches 2 (1 held, 1 broken), verdict from 30. Display only, not a signal."]
    script = (Path(__file__).resolve().parents[1] / "src/dashboard/public_server.py").read_text(encoding="utf-8")
    assert "gamma_zones=gamma_zones" in script


# P21-2-03: a bucket at exactly ENTER_FACTOR x the usual bucket is a wall; float sums made it 4.999...
def test_wall_threshold_is_exact_for_decimal_quantities() -> None:
    snap = {"lastUpdateId": 1,
            "bids": [[f"{99_990 - 50 * i:.1f}", "0.04"] for i in range(40) if 99_990 - 50 * i != 99_040],
            "asks": [[f"{100_010 + 50 * i:.1f}", "0.04"] for i in range(40)]}
    snap["bids"] += [["99040.0", "0.01"], ["99030.0", "0.01"], ["99020.0", "0.18"]]  # bucket 99 000: 0.20 = 5 x 0.04
    book = Book()
    book.load_snapshot(snap)
    bids, _asks, _mid = walls.buckets(book, 50.0)
    assert str(bids[99_000.0]) == "0.20"
    tracker = walls.Tracker(50.0)
    tracker.scan(T0, book)
    assert ("bid", 99_000.0) in tracker.walls
    for minute in range(1, 31):                        # one scan per minute; a longer hole clears the walls
        tracker.scan(T0 + minute * 60_000, book)
    (wall,) = tracker.standing()
    assert (wall["qty"], wall["ratio"], wall["notional_usd"]) == (0.2, 5.0, round(0.2 * 99_025))
    assert all(isinstance(wall[k], (int, float)) for k in ("qty", "ratio", "notional_usd"))


# P21-B9 review: Decimal's default 28-digit context rounded 4.9999999999999999999999999999 up to 5 (a wall).
def _long_book(wall: str, parts: int = 1) -> Book:
    snap = {"lastUpdateId": 1,
            "bids": [[f"{99_990 - 50 * i:.1f}", "1"] for i in range(40) if 99_990 - 50 * i != 99_040],
            "asks": [[f"{100_010 + 50 * i:.1f}", "1"] for i in range(40)]}
    snap["bids"].append(["99040.0", wall])
    for k in range(1, parts):
        snap["bids"].append([f"{99_040 - k:.1f}", "0." + "0" * 28 + "1"])  # 1e-29 extra parts in the same bucket
    book = Book()
    book.load_snapshot(snap)
    return book


@pytest.mark.parametrize(("wall", "parts", "is_wall"), [
    ("4.9999999999999999999999999999", 1, False),            # 29 significant digits, just under 5 x median 1
    ("4." + "9" * 39, 1, False),                             # 40 significant digits (the accepted maximum)
    ("4." + "9" * 29, 2, True),                              # 4.99..9 (29 nines) + 1e-29 = 5 exactly
    ("5", 1, True),
])
def test_wall_threshold_does_not_round_long_quantities(wall, parts, is_wall) -> None:
    tracker = walls.Tracker(50.0)
    tracker.scan(T0, _long_book(wall, parts))
    assert (("bid", 99_000.0) in tracker.walls) is is_wall
    bids, _asks, _mid = walls.buckets(_long_book(wall, parts), 50.0)
    if parts == 1:
        assert str(bids[99_000.0]) == wall                    # the bucket sum is not rounded


# P21-B9 review 2: a positive median of 1e-400 underflowed to float 0.0 and the display ratio divided by zero.
def test_tiny_quantities_never_divide_by_a_float_zero() -> None:
    def tiny(q: str) -> Book:
        book = Book()
        book.bids = {f"{99_990 - 50 * i:.1f}": Decimal(q) for i in range(40)}   # built directly, bypassing _qty
        book.asks = {f"{100_010 + 50 * i:.1f}": Decimal(q) for i in range(40)}
        return book
    tracker = walls.Tracker(50.0)
    tracker.scan(T0, tiny("1e-400"))                    # no wall (all buckets equal), and no ZeroDivisionError
    assert tracker.mid is not None and not tracker.walls
    book = tiny("1e-400")
    book.bids["99040.0"] = Decimal("5e-400")
    tracker.scan(T0 + 60_000, book)
    assert tracker.walls[("bid", 99_000.0)]["ratio"] == 5.0


def test_tail_view_reports_invalid_quantities(tmp_path) -> None:
    assert walls.Tail(tmp_path, "BTCUSDT").view()["invalid_quantity"] == 0


# P21-B9 rule 0b (review 4/5): a break for an invalid quantity also restarts the walls' standing time; after the next
# snapshot a wall needs the full STAND_SECONDS again. Other breaks and gap rows are left to the tracker's own hole rule
# (3 x SCAN_SECONDS): a re-sync within that time keeps the wall standing, as before.
def _resync_rows(at_ms: int, last_id: int, bad_row: dict) -> list[dict]:
    snap = _snapshot_row(at_ms + 20_000)
    snap["msg"]["lastUpdateId"] = last_id
    return [bad_row, snap] + _rows(at_ms + 30_000, 1, "9", first_u=last_id + 1)


@pytest.mark.parametrize(("kind", "standing", "invalid"), [
    ("invalid_quantity", False, 1),   # rule 0b: the wall starts again
    ("chain_break", True, 0),         # pu does not fit: unchanged, re-synced within 180 s, the wall keeps its age
    ("gap", True, 0),                 # gap row: unchanged as well
])
def test_only_an_invalid_quantity_break_restarts_the_standing_time(tmp_path: Path, kind, standing, invalid) -> None:
    folder = tmp_path / "BTCUSDT"
    folder.mkdir()
    rows = [_snapshot_row(T0)] + _rows(T0, 35, "9")
    at = T0 + 35 * 60_000
    if kind == "gap":
        bad = {"kind": "gap", "from_ms": at, "to_ms": at + 10_000}
    elif kind == "chain_break":
        bad = _rows(at, 1, "9", first_u=90)[0]          # pu 89 does not follow u 36
    else:
        bad = _rows(at, 1, "abc", first_u=37)[0]
    rows += _resync_rows(at, 100, bad)
    with gzip.open(folder / "2027-01-15.100.jsonl.gz", "xb") as fh:
        fh.write(("\n".join(json.dumps(r) for r in rows) + "\n").encode())
    tail = walls.Tail(tmp_path, "BTCUSDT")
    tail.advance()
    assert tail.book.synced                              # re-synced within a minute after the break
    assert bool(tail.view()["walls"]) is standing
    assert tail.view()["invalid_quantity"] == invalid
