"""Builder of the group view (Uzi 16.12.2026): rules, prompt budget, model merge and the file it writes."""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import group_view_build as gb

from src.dashboard import group_view

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def _line(hours_ago, author, text, channel="chat"):
    return json.dumps({"message_id": f"{author}{hours_ago}", "channel_id": "1", "channel_name": channel, "author_name": author,
                       "content": text, "posted_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
                       "received_at": NOW.isoformat()})


def _feed(tmp_path):
    lines = [_line(100, "Autor A", "short $OLD now"),  # outside the window
             _line(30, "Autor A", "Short $XYZ here, rejection at the band, bearish on BTC"),
             _line(20, "Autor B", "I am buying BTC, bullish bounce, long BTC"),
             _line(10, "Autor A", "Still short XYZ, dump coming, sell rallies"),
             _line(5, "Tool [Bot]", "long long long BTC"),
             "{broken", _line(2, "Member C", "fc PIE looks heavy, short PIE into resistance, lower highs everywhere today")]
    path = tmp_path / "messages.jsonl"
    path.write_text("\n".join(lines))
    return path


def test_rules_count_window_coins_leans_and_skip_bots(tmp_path):
    messages = gb.load_messages(_feed(tmp_path), NOW)
    assert [m["author"] for m in messages] == ["Autor A", "Autor B", "Autor A", "Member C"]
    view = gb.rule_view(messages, {"voices": ["Autor A", "Autor B"]}, {"PIE": 9, "DEAD": 5}, NOW)
    coins = {c["coin"]: c for c in view["coins"]}
    assert set(coins) == {"XYZ", "BTC", "PIE"} and "OLD" not in coins
    assert view["coins"][0]["coin"] == "PIE" and coins["PIE"]["interest"] == 9
    assert coins["XYZ"]["lean"] == "down" and coins["BTC"]["lean"] == "mixed"
    assert [v["name"] for v in view["voices"]] == ["Autor A", "Autor B"]
    assert view["voices"][0]["lean"] == "down" and view["voices"][1]["lean"] == "up"
    assert view["messages"] == 4 and view["source"] == "rules"


def test_interest_file_shapes_and_dead_coins(tmp_path):
    path = tmp_path / "interest.json"
    path.write_text(json.dumps({"AKE": {"interesse": 6, "tot": False}, "ALGO": {"interesse": 0, "tot": True}, "btw": 10}))
    assert gb.load_interest(path) == {"AKE": 6.0, "BTW": 10.0}
    path.write_text(json.dumps([{"coin": "xau", "interest": 4}]))
    assert gb.load_interest(path) == {"GOLD": 4.0}
    assert gb.load_interest(tmp_path / "missing.json") == {}
    assert {gb.norm_coin(c) for c in ("XAUUSD", "xauusdt", "PAXG", "BTCUSDT", "USDT", "XAGUSD")} == {"GOLD", "BTC", "USDT", "SILVER"}
    assert gb.coins_in("fc xauusdt 15m and $btcusdt") == {"GOLD", "BTC"}


def test_prompt_keeps_the_newest_posts_within_budget(tmp_path, monkeypatch):
    messages = gb.load_messages(_feed(tmp_path), NOW)
    monkeypatch.setattr(gb, "MAX_PROMPT_CHARS", 120)
    prompt = gb.build_prompt(messages, {"voices": ["Autor A"]}, {"coins": [{"coin": "PIE"}]})
    assert "Member C" in prompt and "Autor B" not in prompt and "PIE" in prompt


def test_model_texts_win_but_counts_stay_and_bad_answers_are_ignored(tmp_path):
    rules = gb.rule_view(gb.load_messages(_feed(tmp_path), NOW), {"voices": ["Autor A"]}, {}, NOW)
    answer = "Here you go:\n" + json.dumps({
        "mood": "down", "summary": {"de": "Vorsichtig.", "en": "Careful."}, "themes": {"de": ["Bärenmarkt"], "en": []},
        "coins": [{"coin": "xyz", "lean": "down", "note": {"de": "Short-Idee."}}, {"coin": "bad<", "lean": "up"}],
        "voices": [{"name": "Autor A", "lean": "down", "note": {"de": "Wartet auf Retest."}}, {"name": "Fake", "lean": "up"}]})
    view = gb.merge(rules, gb.parse_json(answer))
    assert view["source"] == "model" and view["summary"]["de"] == "Vorsichtig." and view["coins"][0]["coin"] == "XYZ"
    assert view["coins"][0]["who"] == "Autor A" and view["coins"][0]["note"]["de"] == "Short-Idee."
    assert [c["coin"] for c in view["coins"]] == ["XYZ"]  # coins the model left out are not shown with raw quotes
    assert [v["name"] for v in view["voices"]] == ["Autor A"] and view["voices"][0]["note"]["de"] == "Wartet auf Retest."
    assert gb.merge(rules, gb.parse_json("no json here")) is rules


def test_main_writes_a_view_the_page_can_read_and_respects_stop_and_interval(tmp_path):
    out, feed = tmp_path / "out", _feed(tmp_path)
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"voices": ["Autor A"], "title": {"de": "Gruppe X", "en": "Group X"}}))
    assert gb.main(["--feed", str(feed), "--config", str(config), "--out", str(out), "--no-model"]) == 0
    view = group_view.load(out)
    assert (out / "view.json").stat().st_mode & 0o777 == 0o600
    assert view["built"] and view["title"]["de"] == "Gruppe X" and view["every_h"] == 3
    before = (out / "view.json").read_text()
    assert gb.main(["--feed", str(feed), "--out", str(out), "--no-model"]) == 0  # young enough: skipped
    assert (out / "view.json").read_text() == before
    (out / "STOP").write_text("")
    assert gb.main(["--feed", str(feed), "--out", str(out), "--no-model", "--now"]) == 0
    assert (out / "view.json").read_text() == before


def test_interval_uses_the_built_stamp_not_the_file_time(tmp_path):
    # Another job rewrites view.json (extra sections) every 30 min; that must not block the rebuild.
    out, feed = tmp_path / "out", _feed(tmp_path)
    assert gb.main(["--feed", str(feed), "--out", str(out), "--no-model"]) == 0
    view = json.loads((out / "view.json").read_text())
    view["built"] -= 4 * 3600
    view["sections"] = [{"title": "extra"}]
    (out / "view.json").write_text(json.dumps(view))  # fresh file time, old build
    assert gb.main(["--feed", str(feed), "--out", str(out), "--no-model"]) == 0
    assert json.loads((out / "view.json").read_text())["built"] > view["built"]
