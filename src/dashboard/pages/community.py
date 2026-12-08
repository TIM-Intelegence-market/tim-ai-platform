"""Signalgruppe dashboard page (read-only)."""
from __future__ import annotations

from typing import Any

from src.dashboard.helpers import _safe
from src.dashboard.layout import _hero, _layout, _strip_states
from src.dashboard.state import DashboardState
from src.knowledge.signalgruppe_analysis import CommunityAnalysis, build_analysis, neutral_author
from src.knowledge.signalgruppe_feed import SignalgruppeFeedStore


_POSITION_BADGE = {
    "long": "badge--green",
    "short": "badge--red",
    "flat": "badge--yellow",
    "wait": "badge--yellow",
    "mixed": "badge--yellow",
    "unknown": "",
}

_POSITION_LABEL = {
    "long": "Long",
    "short": "Short",
    "flat": "Flat",
    "wait": "Abwarten",
    "mixed": "Gemischt",
    "unknown": "Unklar",
}


def _community_page(state: DashboardState, data: dict[str, Any]) -> str:
    store = SignalgruppeFeedStore()
    messages = store.load()
    analysis = build_analysis(messages)
    return _layout(
        "Community",
        "Community",
        _render_body(analysis, len(messages)),
        strip=_strip_states(data),
    )


def _render_body(analysis: CommunityAnalysis, total_stored: int) -> str:
    parts = [
        _hero(
            "Signalgruppe",
            "Positionen und Calls aus dem Discord der Signalgruppe. Nur Beobachtung, kein Signal.",
        ),
        _summary_cards(analysis, total_stored),
    ]
    for asset in analysis.assets:
        parts.append(_asset_section(asset))
    if not analysis.assets:
        parts.append(
            "<section class='panel'><p class='empty'>Keine Nachrichten im Zeitfenster.</p></section>"
        )
    return "".join(parts)


def _summary_cards(analysis: CommunityAnalysis, total_stored: int) -> str:
    return (
        "<div class='meta-grid'>"
        f"<article class='card'><div class='card__label'>Nachrichten (Zeitfenster)</div>"
        f"<div class='card__value'>{analysis.total_messages}</div>"
        f"<div class='card__note'>Letzte {analysis.window_hours} Stunden</div></article>"
        f"<article class='card'><div class='card__label'>Gespeichert gesamt</div>"
        f"<div class='card__value'>{total_stored}</div>"
        f"<div class='card__note'>Alle Kanäle</div></article>"
        f"<article class='card'><div class='card__label'>Asset-Klassen</div>"
        f"<div class='card__value'>{len(analysis.assets)}</div>"
        f"<div class='card__note'>Mit Nachrichten</div></article>"
        f"<article class='card'><div class='card__label'>Stand</div>"
        f"<div class='card__value'>{analysis.generated_at:%H:%M}</div>"
        f"<div class='card__note'>{analysis.generated_at:%d.%m.%Y}</div></article>"
        "</div>"
    )


def _asset_section(asset: Any) -> str:
    pos_cls = _POSITION_BADGE.get(asset.dominant_position, "")
    pos_label = _POSITION_LABEL.get(asset.dominant_position, asset.dominant_position)

    author_rows = "".join(
        f"<tr>"
        f"<td>{_safe(a.author)}</td>"
        f"<td><span class='badge {_POSITION_BADGE.get(a.position, '')}'>"
        f"{_safe(_POSITION_LABEL.get(a.position, a.position))}</span></td>"
        f"<td>{_safe(a.latest_text[:120])}</td>"
        f"<td>{', '.join(a.levels) if a.levels else '–'}</td>"
        f"<td>{a.reactions}</td>"
        f"<td>{a.posted_at:%d.%m. %H:%M}</td>"
        f"</tr>"
        for a in asset.authors
    ) or "<tr><td colspan='6' class='empty'>Keine Autoren.</td></tr>"

    call_rows = ""
    if asset.calls:
        call_rows = (
            "<h3>Gute Calls (Note A/B)</h3>"
            "<div class='table-wrap'><table><thead><tr>"
            "<th>Autor</th><th>Note</th><th>Bias</th><th>Symbol</th><th>Zeitrahmen</th><th>Gruende</th>"
            "</tr></thead><tbody>"
            + "".join(
                f"<tr>"
                f"<td>{_safe(neutral_author(c.message.author_label))}</td>"
                f"<td><span class='badge badge--green'>{_safe(c.grade)}</span></td>"
                f"<td>{_safe(c.guidance.bias)}</td>"
                f"<td>{_safe(c.guidance.symbol)}</td>"
                f"<td>{_safe(c.guidance.timeframe)}</td>"
                f"<td>{_safe(', '.join(c.reasons))}</td>"
                f"</tr>"
                for c in asset.calls
            )
            + "</tbody></table></div>"
        )

    return (
        f"<section class='panel'>"
        f"<div class='panel__head'><h2>{_safe(asset.label)}</h2>"
        f"<span class='badge {pos_cls}'>{_safe(pos_label)}</span>"
        f"<span class='count-scope'>{asset.message_count} Nachrichten</span></div>"
        f"<div class='table-wrap'><table><thead><tr>"
        f"<th>Autor</th><th>Position</th><th>Letzte Nachricht</th><th>Levels</th><th>Reaktionen</th><th>Datum</th>"
        f"</tr></thead><tbody>{author_rows}</tbody></table></div>"
        f"{call_rows}"
        f"</section>"
    )
