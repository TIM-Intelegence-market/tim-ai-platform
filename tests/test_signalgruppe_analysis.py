"""Tests for the signal group analysis module."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.knowledge.signalgruppe_analysis import (
    AssetSummary,
    AuthorSnapshot,
    CommunityAnalysis,
    _classify_asset,
    _extract_levels,
    _extract_position,
    build_analysis,
)
from src.knowledge.signalgruppe_feed import SignalgruppeMessage


def _msg(content: str, *, author: str = "Trader1", channel: str = "general", minutes_ago: int = 10, reactions: int = 0) -> SignalgruppeMessage:
    now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
    return SignalgruppeMessage(
        channel_id="ch1",
        channel_name=channel,
        message_id=f"msg-{content[:8]}-{minutes_ago}",
        author_id=f"uid-{author}",
        author_name=author,
        content=content,
        posted_at=now - timedelta(minutes=minutes_ago),
        received_at=now,
        source="test",
        reactions=reactions,
    )


class TestClassifyAsset:
    def test_btc_in_text(self):
        assert _classify_asset("BTC looking strong today", "general") == "btc"

    def test_gold_in_channel(self):
        assert _classify_asset("price at 2650", "xau-analysis") == "gold"

    def test_gold_in_text(self):
        assert _classify_asset("XAUUSD heading up", "general") == "gold"

    def test_index_in_text(self):
        assert _classify_asset("NASDAQ pullback coming", "general") == "indices"

    def test_altcoin_pair(self):
        assert _classify_asset("ETH/USDT breakout", "general") == "altcoins"

    def test_general_fallback(self):
        assert _classify_asset("good morning everyone", "chat") == "general"


class TestExtractPosition:
    def test_long(self):
        assert _extract_position("I'm longing BTC here") == "long"

    def test_short(self):
        assert _extract_position("shorting this level") == "short"

    def test_flat(self):
        assert _extract_position("closed all positions, in USDT") == "flat"

    def test_wait(self):
        assert _extract_position("just waiting for now, nothing to do") == "wait"

    def test_mixed(self):
        assert _extract_position("long BTC short ETH") == "mixed"

    def test_unknown(self):
        assert _extract_position("nice chart update") == "unknown"


class TestExtractLevels:
    def test_k_level(self):
        levels = _extract_levels("watching 95k closely")
        assert "95k" in levels

    def test_support_level(self):
        levels = _extract_levels("support at 2650")
        assert "2650" in levels

    def test_max_five(self):
        text = "support at 100, 200, 300, 400, 500, 600, 700"
        assert len(_extract_levels(text)) <= 5


class TestBuildAnalysis:
    def test_empty(self):
        result = build_analysis([])
        assert isinstance(result, CommunityAnalysis)
        assert result.total_messages == 0
        assert result.assets == ()

    def test_groups_by_asset(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        msgs = [
            _msg("BTC long from 95k", author="Alice", minutes_ago=5),
            _msg("XAUUSD bullish, target 2700", author="Bob", minutes_ago=10),
        ]
        result = build_analysis(msgs, now=now)
        assert result.total_messages == 2
        asset_keys = [a.asset for a in result.assets]
        assert "btc" in asset_keys
        assert "gold" in asset_keys

    def test_author_snapshot(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        msgs = [
            _msg("I'm longing BTC at 95k", author="Alice", minutes_ago=30),
            _msg("BTC short from here", author="Alice", minutes_ago=5),
        ]
        result = build_analysis(msgs, now=now)
        btc = next(a for a in result.assets if a.asset == "btc")
        assert len(btc.authors) == 1
        assert btc.authors[0].position == "short"

    def test_dominant_position(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        msgs = [
            _msg("BTC long", author="A", minutes_ago=5),
            _msg("buying BTC", author="B", minutes_ago=10),
            _msg("BTC short", author="C", minutes_ago=15),
        ]
        result = build_analysis(msgs, now=now)
        btc = next(a for a in result.assets if a.asset == "btc")
        assert btc.dominant_position == "long"

    def test_old_messages_excluded(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        msgs = [_msg("BTC long", minutes_ago=100 * 60)]  # 100 hours ago
        result = build_analysis(msgs, now=now, max_age=timedelta(hours=72))
        assert result.total_messages == 0

    def test_to_dict(self):
        result = build_analysis([])
        d = result.to_dict()
        assert "generated_at" in d
        assert "assets" in d
        assert d["rule"].startswith("Community")


class TestNeutralAuthor:
    def setup_method(self):
        from src.knowledge.signalgruppe_channels import set_source_names
        set_source_names({"autoren": {"Autor A": ["Trader One"]}, "kanaele": {"Kanal 4": ["metal-room"]}})

    def teardown_method(self):
        from src.knowledge.signalgruppe_channels import set_source_names
        set_source_names(None)

    def test_mapped_author_gets_label(self):
        from src.knowledge.signalgruppe_analysis import neutral_author
        assert neutral_author("Trader One") == "Autor A"

    def test_unmapped_author_is_hidden(self):
        from src.knowledge.signalgruppe_analysis import neutral_author
        assert neutral_author("Somebody Else") == "Mitglied"
        assert neutral_author("") == "Mitglied"

    def test_analysis_and_api_never_show_real_names(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        msgs = [
            _msg("BTC long from 95k", author="Trader One", minutes_ago=5),
            _msg("BTC short", author="Somebody Else", minutes_ago=6),
        ]
        result = build_analysis(msgs, now=now)
        btc = next(a for a in result.assets if a.asset == "btc")
        assert {a.author for a in btc.authors} == {"Autor A", "Mitglied"}
        text = str(result.to_dict())
        assert "Trader One" not in text and "Somebody Else" not in text

    def test_gold_channel_from_profile(self):
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        result = build_analysis([_msg("price holding 2650", channel="metal-room", minutes_ago=5)], now=now)
        assert [a.asset for a in result.assets] == ["gold"]


def test_community_page_renders_without_feed(tmp_path, monkeypatch):
    from src.dashboard.pages import community
    from src.dashboard.state import DashboardState
    from src.knowledge.signalgruppe_feed import SignalgruppeFeedStore

    monkeypatch.setattr(community, "SignalgruppeFeedStore", lambda: SignalgruppeFeedStore(tmp_path))
    page = community._community_page(DashboardState(), {})
    assert "Signalgruppe" in page and "Keine Nachrichten im Zeitfenster." in page


def test_community_is_in_the_research_navigation():
    from src.dashboard.navigation import AREA_BY_KEY

    assert ("Signalgruppe", "/community") in AREA_BY_KEY["forschung"]["pages"]
