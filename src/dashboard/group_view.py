"""The signal group's view for /group (Uzi 16.12.2026).

Uzi 16.12.2026: the group gets its own page next to the analysis log and the paper journal, with "die Thesen, die
Meinungen ... zusammengefasst ... welche Coins aktuell sind, wie die Gruppe gerade gerichtet ist auf den Markt und
wie sie über den Markt halt auch nachdenkt".

A local job on the Mac, outside the repository, reads the group's messages and writes ``view.json`` into one
folder every few hours. This module only reads that file: no group text, no name and no message lives in the
repository, nothing is computed per visitor and no model is called per visit. The page stays behind the login.
Community opinion only, no signal, no orders.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DIR_ENV = "TIM_GROUP_VIEW_DIR"
DEFAULT_DIR = Path.home() / "Library/Application Support/TIM/group-view"
MAX_VIEW_BYTES = 512_000
MAX_COINS = 14
MAX_VOICES = 12
MAX_THEMES = 8
MAX_SECTIONS = 4
MAX_SECTION_ITEMS = 20
COIN_KEY = re.compile(r"[A-Z0-9]{1,16}")
LEANS = ("up", "down", "mixed")
LANGS = ("de", "en")


def view_dir() -> Path:
    return Path(os.environ.get(DIR_ENV) or DEFAULT_DIR)


def _lean(value: Any) -> str | None:
    return value if value in LEANS else None


def _texts(raw: Any, limit: int) -> dict[str, str]:
    """One text per language; a missing language falls back to the other one."""
    raw = raw if isinstance(raw, dict) else {}
    out = {lang: str(raw.get(lang) or "")[:limit] for lang in LANGS}
    return {lang: out[lang] or out["en" if lang == "de" else "de"] for lang in LANGS}


def _lists(raw: Any) -> dict[str, list[str]]:
    raw = raw if isinstance(raw, dict) else {}
    out = {lang: [str(item)[:300] for item in (raw.get(lang) or []) if isinstance(item, str) and item.strip()][:MAX_THEMES]
           for lang in LANGS}
    return {lang: out[lang] or out["en" if lang == "de" else "de"] for lang in LANGS}


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _coin(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not COIN_KEY.fullmatch(str(raw.get("coin", ""))):
        return None
    interest = _number(raw.get("interest"))
    return {
        "coin": raw["coin"],
        "interest": max(0, min(10, round(interest))) if interest is not None else None,
        "lean": _lean(raw.get("lean")),
        "who": str(raw.get("who") or "")[:120],
        "note": _texts(raw.get("note"), 400),
        "last": str(raw.get("last") or "")[:32],
    }


def _voice(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not str(raw.get("name") or "").strip():
        return None
    return {
        "name": str(raw["name"])[:40],
        "lean": _lean(raw.get("lean")),
        "note": _texts(raw.get("note"), 500),
        "last": str(raw.get("last") or "")[:32],
    }


def _section(raw: Any) -> dict[str, Any] | None:
    """An extra section a local job adds to the view, e.g. one voice's view on one market: a title, a lean,
    a short text and up to two bullet lists (Uzi 16.12.2026). Only text; anything else is dropped."""
    if not isinstance(raw, dict) or not isinstance(raw.get("title"), dict):
        return None
    title = _texts(raw["title"], 80)
    if not title["de"]:
        return None

    def items(value: Any) -> dict[str, list[str]]:
        value = value if isinstance(value, dict) else {}
        out = {lang: [str(item)[:300] for item in (value.get(lang) or []) if isinstance(item, str) and item.strip()][:MAX_SECTION_ITEMS]
               for lang in LANGS}
        return {lang: out[lang] or out["en" if lang == "de" else "de"] for lang in LANGS}

    return {
        "title": title,
        "lean": _lean(raw.get("lean")),
        "text": _texts(raw.get("text"), 1600),
        "items": items(raw.get("items")),
        "items_title": _texts(raw.get("items_title"), 80),
        "more": items(raw.get("more")),
        "more_title": _texts(raw.get("more_title"), 80),
        "last": str(raw.get("last") or "")[:32],
    }


EMPTY: dict[str, Any] = {"built": None, "every_h": None, "title": None, "mood": None, "summary": None, "themes": None,
                         "coins": [], "voices": [], "sections": [], "messages": None, "source": None}


def load(directory: Path | None = None) -> dict[str, Any]:
    """The view as written by the local job; a missing, too big or broken file gives an empty view."""
    path = (directory or view_dir()) / "view.json"
    try:
        if path.stat().st_size > MAX_VIEW_BYTES:
            return dict(EMPTY)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(EMPTY)
    if not isinstance(data, dict):
        return dict(EMPTY)
    title = _texts(data.get("title"), 60) if isinstance(data.get("title"), dict) else None
    return {
        "built": _number(data.get("built")),
        "every_h": _number(data.get("every_h")),
        "title": title if title and title["de"] else None,
        "mood": _lean(data.get("mood")),
        "summary": _texts(data.get("summary"), 1600),
        "themes": _lists(data.get("themes")),
        "coins": [c for c in (_coin(raw) for raw in (data.get("coins") or [])[:MAX_COINS]) if c],
        "voices": [v for v in (_voice(raw) for raw in (data.get("voices") or [])[:MAX_VOICES]) if v],
        "sections": [s for s in (_section(raw) for raw in (data.get("sections") or [])[:MAX_SECTIONS]) if s],
        "messages": int(data["messages"]) if isinstance(data.get("messages"), int) and not isinstance(data.get("messages"), bool) else None,
        "source": data.get("source") if data.get("source") in ("model", "rules") else None,
    }
