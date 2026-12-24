"""Watch board for /analyses (Uzi 15.12.2026): read only what the local job wrote, refuse anything else."""

import json

from src.dashboard import public_en, watch_board


def _market(key="BTC", lean="down", **extra):
    text = {lang: {"look": f"{lang} look {key}", "struct": "s.", "lean": "A.", "a": "A path", "b": "B path", "warn": "", "bg": ""} for lang in ("en", "de")}
    return {"market": key, "name": {"en": "Bitcoin", "de": "Bitcoin"}, "price": "45,330", "floor": "45,030", "ceil": "46,169",
            "lean": lean, "text": text, "follow": None, "images": [f"{key.lower()}-1.png", f"{key.lower()}-2.png"],
            "as_of": "2026-12-15T19:38+01:00", **extra}


def write_board(path, markets=None):
    path.mkdir(parents=True, exist_ok=True)
    (path / "board.json").write_text(json.dumps({"built": 1797360000, "every_h": 3, "markets": markets or [_market()]}))
    for name in ("btc-1.png", "btc-2.png"):
        (path / name).write_bytes(b"PNGDATA")
    return path


def test_load_keeps_valid_markets_and_drops_bad_ones(tmp_path):
    bad = [{"market": "evil<"}, "x", _market("ETH", lean="sideways", images=["../x.png", "eth-2.png", "ETH-1.png"])]
    board = watch_board.load(write_board(tmp_path, [_market(), *bad]))
    assert [m["market"] for m in board["markets"]] == ["BTC", "ETH"]
    eth = board["markets"][1]
    assert eth["lean"] is None and eth["images"] == ["eth-2.png"]


def test_missing_or_broken_board_is_empty(tmp_path):
    assert watch_board.load(tmp_path)["markets"] == []
    (tmp_path / "board.json").write_text("{nope")
    assert watch_board.load(tmp_path)["markets"] == []


def test_image_only_by_plain_name(tmp_path):
    write_board(tmp_path)
    assert watch_board.image("btc-2.png", tmp_path) == b"PNGDATA"
    for name in ("../board.json", "board.json", "btc-2.PNG", "btc-9.png", "/etc/passwd"):
        assert watch_board.image(name, tmp_path) is None


def test_page_shows_one_card_per_market_and_the_deeper_view(tmp_path):
    board = watch_board.load(write_board(tmp_path, [_market(), _market("GOLD", lean=None, images=["gold-2.png"])]))
    html = public_en.board_page(board, None, "de")
    assert "TIM beobachtet gerade" in html and html.count("class='wb-card'") == 2 and "<script" not in html
    assert "src='/analyses/img/btc-2.png'" in html and "href='/analyses?m=GOLD&amp;lang=de'" in html
    assert "Keine Tendenz" in html and "Tendenz runter" in html
    deep = public_en.board_page(board, "BTC", "en")
    assert "deeper analysis" in deep and "src='/analyses/img/btc-1.png'" in deep and "All markets" in deep
    assert "wb-card" not in public_en.board_page(board, "evil<", "en").split("wb-grid")[0]
    assert "No observation prepared" in public_en.board_page(watch_board.load(tmp_path / "none"), None, "en")


def test_job_can_name_the_overview_picture(tmp_path):
    """Uzi 16.12.: BTC map first in the deeper analysis, and the same map on the overview card."""
    imgs = ["btc-1.png", "btc-2.png", "btc-3.png"]
    board = watch_board.load(write_board(tmp_path, [_market(images=imgs, card="btc-1.png"), _market("ETH", card="../x.png")]))
    btc, eth = board["markets"]
    assert btc["card"] == "btc-1.png" and eth["card"] is None
    html = public_en.board_page(board, None, "en")
    assert "src='/analyses/img/btc-1.png'" in html and "src='/analyses/img/eth-2.png'" in html
    assert "btc-2.png" not in html


def test_page_is_grouped_and_loses_no_market(tmp_path):
    """Uzi 22.12.2026: major coins, US market, metals and altcoins, each under its own heading."""
    keys = ["BTC", "GOLD", "NASDAQ", "BTW", "SILVER", "ETH", "NEWCOIN"]
    board = watch_board.load(write_board(tmp_path, [_market(k) for k in keys]))
    groups = {key: [m["market"] for m in members] for key, _, members in watch_board.grouped(board["markets"])}
    assert groups == {"majors": ["BTC", "ETH"], "us": ["NASDAQ"], "metals": ["GOLD", "SILVER"], "alts": ["BTW", "NEWCOIN"]}
    html = public_en.board_page(board, None, "de")
    heads = [html.index(f"<h2>{name}</h2>") for name in ("Große Coins", "US-Markt", "Metalle", "Altcoins")]
    assert heads == sorted(heads) and html.count("class='wb-card'") == len(keys)
    only_btc = public_en.board_page({"markets": board["markets"][:1]}, None, "en")
    assert "Major coins" in only_btc and "Metals" not in only_btc


def test_intro_names_the_refresh_rhythm():
    page = lambda every, lang: public_en.board_page({"markets": [], "built": 1797360000, "every_h": every}, None, lang)
    assert "Neu jede Stunde," in page(1, "de") and "Refreshed every hour," in page(1, "en")
    assert "Neu alle 3 Stunden," in page(3, "de") and "Refreshed every 3 hours," in page(3, "en")


def test_cards_show_their_time_and_old_ones_are_marked(tmp_path):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    now = datetime.now(ZoneInfo("Europe/Berlin"))
    fresh = _market("ETH", as_of=(now - timedelta(minutes=10)).isoformat(timespec="minutes"))
    stale = _market("SOL", as_of=(now - timedelta(hours=5)).isoformat(timespec="minutes"))
    board = {"markets": [fresh, stale], "built": now.timestamp(), "every_h": 0.5}
    page = public_en.board_page(watch_board.load(write_board(tmp_path, [fresh, stale])) | {"every_h": 0.5, "built": now.timestamp()}, None, "de")
    page = page.decode() if isinstance(page, bytes) else page
    assert page.count("class='wb-old'") == 1 and "ALT ·" in page and "Stand " in page
    assert "alle 30 Minuten" in page
    assert board["every_h"] == 0.5  # the job may write half hours


def test_every_text_for_one_and_three_hours():
    assert public_en._board_every(1, True) == "jede Stunde" and public_en._board_every(3, False) == "3 hours"
