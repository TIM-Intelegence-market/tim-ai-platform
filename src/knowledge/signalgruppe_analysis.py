"""Structured analysis of the signal group's channels.

Reads the stored signal group messages, groups them by asset class and author,
extracts current positions (long/short/flat) and mentioned levels, and
returns a structured summary for the dashboard and the ``/api/community``
endpoint.

This is a *read-only summary* of community opinion; it does not create
signals, confirmations, or trading decisions.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from .signalgruppe_feed import (
    CommunityCall,
    SignalgruppeMessage,
    good_calls,
)
from .signalgruppe_channels import _author_key, _label, profile_for

__all__ = [
    "AssetSummary",
    "AuthorSnapshot",
    "CommunityAnalysis",
    "build_analysis",
    "neutral_author",
]

# Asset classification: map tokens found in messages to asset classes.
_BTC_TOKENS = {"btc", "bitcoin", "xbt"}
_GOLD_TOKENS = {"gold", "xau", "xauusd", "paxg", "paxgusdt"}
_INDEX_TOKENS = {"nasdaq", "ndx", "us100", "spx", "spy", "us500", "sp500", "s&p"}
_STABLE_TOKENS = {"usdt", "usdc", "stables", "cash"}

# Direction keywords for position extraction.
_LONG_RE = re.compile(
    r"\b(?:long(?:ing|ed)?|buy(?:ing)?|bought|bull(?:ish)?)\b", re.IGNORECASE
)
_SHORT_RE = re.compile(
    r"\b(?:short(?:ing|ed)?|sell(?:ing)?|sold|bear(?:ish)?)\b", re.IGNORECASE
)
_FLAT_RE = re.compile(
    r"\b(?:closed?\s+(?:all|every|the\s+trade|position)|flat|in\s+(?:usdt|stables?|cash)|nothing\s+to\s+trade|do\s+nothing|stay\s+(?:in\s+)?stables?)\b",
    re.IGNORECASE,
)
_WAIT_RE = re.compile(
    r"\b(?:wait(?:ing)?|relax|don'?t\s+trade|no\s+trade|sit\s+(?:on\s+hands|out))\b",
    re.IGNORECASE,
)


def neutral_author(name: str) -> str:
    """Neutral label for an author: "Autor A" to "Autor D" from the local names file, otherwise "Mitglied".

    Real names never leave this module: the dashboard and ``/api/community`` only show the label.
    """
    label = _label("autoren", _author_key(name or ""))
    if label.startswith("autor ") and len(label) > 6:
        return "Autor " + label[6:].upper()
    return "Mitglied"


def _classify_asset(text: str, channel_name: str) -> str:
    """Best-effort asset classification from message text and channel name."""
    lower = text.lower()
    chan = channel_name.lower()
    if any(tok in chan for tok in ("xau", "xag", "gold")):
        return "gold"
    if any(tok in lower for tok in _GOLD_TOKENS):
        return "gold"
    if any(tok in lower for tok in _INDEX_TOKENS):
        return "indices"
    if any(tok in lower for tok in _BTC_TOKENS):
        return "btc"
    # Altcoin heuristic: a /USDT pair that is not BTC.
    pair = re.search(r"\b([A-Z]{2,10})\s*/?\s*USDT\b", text, re.IGNORECASE)
    if pair and pair.group(1).upper() not in {"BTC", "PAXG", "XAUT"}:
        return "altcoins"
    return "general"


def _extract_position(text: str) -> str:
    """Current position stance from message text."""
    if _FLAT_RE.search(text):
        return "flat"
    if _WAIT_RE.search(text) and not _LONG_RE.search(text) and not _SHORT_RE.search(text):
        return "wait"
    has_long = bool(_LONG_RE.search(text))
    has_short = bool(_SHORT_RE.search(text))
    if has_long and not has_short:
        return "long"
    if has_short and not has_long:
        return "short"
    if has_long and has_short:
        return "mixed"
    return "unknown"


def _extract_levels(text: str) -> list[str]:
    """Price levels mentioned as plain numbers (heuristic)."""
    levels: list[str] = []
    for match in re.finditer(r"(?:^|\s)(\d{1,3}(?:[.,]\d+)?k)\b", text, re.IGNORECASE):
        levels.append(match.group(1))
    for match in re.finditer(r"(?:support|resistance|level|target|tp|sl|stop)\s*(?:at|:)?\s*(\d[\d.,]*)", text, re.IGNORECASE):
        levels.append(match.group(1))
    return levels[:5]


@dataclass(frozen=True, slots=True)
class AuthorSnapshot:
    """One author's latest stance on an asset class."""
    author: str
    position: str
    latest_text: str
    posted_at: datetime
    levels: tuple[str, ...]
    reactions: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "author": self.author,
            "position": self.position,
            "latest_text": self.latest_text[:200],
            "posted_at": self.posted_at.isoformat(),
            "levels": list(self.levels),
            "reactions": self.reactions,
        }


@dataclass(frozen=True, slots=True)
class AssetSummary:
    """Aggregated community view on one asset class."""
    asset: str
    label: str
    authors: tuple[AuthorSnapshot, ...]
    calls: tuple[CommunityCall, ...]
    dominant_position: str
    message_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset": self.asset,
            "label": self.label,
            "dominant_position": self.dominant_position,
            "message_count": self.message_count,
            "authors": [a.to_dict() for a in self.authors],
            "calls": [_neutral_call(c) for c in self.calls],
        }


# Fields of a call that name a person or a channel of the group; the API leaves them out.
_IDENTIFYING_FIELDS = ("author_id", "channel_id", "channel_name", "message_id")


def _neutral_call(call: CommunityCall) -> dict[str, Any]:
    data = {k: v for k, v in call.to_dict().items() if k not in _IDENTIFYING_FIELDS}
    data["author"] = neutral_author(call.message.author_label)
    return data


_ASSET_LABELS = {
    "btc": "Bitcoin",
    "altcoins": "Altcoins",
    "gold": "Gold",
    "indices": "Nasdaq / Indizes",
    "general": "Allgemein",
}


@dataclass(frozen=True, slots=True)
class CommunityAnalysis:
    """Full community analysis across all asset classes."""
    generated_at: datetime
    total_messages: int
    window_hours: int
    assets: tuple[AssetSummary, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at.isoformat(),
            "total_messages": self.total_messages,
            "window_hours": self.window_hours,
            "rule": "Community-Meinung, nur Beobachtung. Kein Call ist eine Bestätigung oder ein Auftrag.",
            "assets": [a.to_dict() for a in self.assets],
        }


def _dominant(positions: list[str]) -> str:
    counts: dict[str, int] = defaultdict(int)
    for p in positions:
        counts[p] += 1
    if not counts:
        return "unknown"
    return max(counts, key=lambda k: counts[k])


def build_analysis(
    messages: Sequence[SignalgruppeMessage],
    *,
    max_age: timedelta = timedelta(hours=72),
    now: datetime | None = None,
) -> CommunityAnalysis:
    """Build a structured community analysis from stored messages."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - max_age

    recent = [m for m in messages if m.posted_at >= cutoff]

    # Group messages by asset class.
    by_asset: dict[str, list[SignalgruppeMessage]] = defaultdict(list)
    for msg in recent:
        profile = profile_for(msg)
        if profile is not None and profile.key == "gold_silber":
            asset = "gold"
        else:
            asset = _classify_asset(msg.content, msg.channel_name)
        by_asset[asset].append(msg)

    # Build per-asset summaries.
    asset_order = ["btc", "altcoins", "gold", "indices", "general"]
    summaries: list[AssetSummary] = []

    for asset_key in asset_order:
        asset_msgs = by_asset.get(asset_key, [])
        if not asset_msgs:
            continue

        # Per-author: take their latest message for this asset.
        by_author: dict[str, list[SignalgruppeMessage]] = defaultdict(list)
        for msg in asset_msgs:
            by_author[msg.author_name or msg.author_id or "unbekannt"].append(msg)

        author_snapshots: list[AuthorSnapshot] = []
        positions: list[str] = []
        for author, msgs in sorted(by_author.items()):
            latest = max(msgs, key=lambda m: m.posted_at)
            pos = _extract_position(latest.content)
            levels = _extract_levels(latest.content)
            author_snapshots.append(AuthorSnapshot(
                author=neutral_author(author),
                position=pos,
                latest_text=latest.content.strip(),
                posted_at=latest.posted_at,
                levels=tuple(levels),
                reactions=latest.reactions,
            ))
            if pos not in ("unknown", "mixed"):
                positions.append(pos)

        calls = good_calls(asset_msgs, observed_at=now, max_age=max_age)

        summaries.append(AssetSummary(
            asset=asset_key,
            label=_ASSET_LABELS.get(asset_key, asset_key),
            authors=tuple(sorted(author_snapshots, key=lambda a: a.posted_at, reverse=True)),
            calls=tuple(calls[:5]),
            dominant_position=_dominant(positions),
            message_count=len(asset_msgs),
        ))

    return CommunityAnalysis(
        generated_at=now,
        total_messages=len(recent),
        window_hours=int(max_age.total_seconds() / 3600),
        assets=tuple(summaries),
    )
