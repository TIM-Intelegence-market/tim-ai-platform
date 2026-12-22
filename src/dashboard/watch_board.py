"""TIM's watch board for /analyses (Uzi 15.12.2026).

Uzi 15.12.2026: "pro Coin Platz auf der Seite ... einmal der Chart und einmal die aktuelle Beobachtung ...
wonach gesucht wird, was höchstwahrscheinlich passieren wird ... wenn man eine tiefere Analyse haben möchte,
dass man draufklicken kann".

A local job outside the repo (``setups/beobachtung.py`` next to the coin analysis on the Mac) writes
``board.json`` and the chart pictures into one folder every few hours: Bitcoin, gold, Nasdaq and the coins TIM
follows. This module only reads that folder. Nothing is computed per visitor and no model is called, so a click on
"deeper analysis" costs nothing: it shows the fuller version the job already prepared. Rule-based paper reading,
no signal, no orders.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

DIR_ENV = "TIM_WATCH_BOARD_DIR"
DEFAULT_DIR = Path.home() / "Library/Application Support/TIM/watch-board"
MAX_BOARD_BYTES = 512_000
MAX_IMAGE_BYTES = 1_900_000  # under the server answer limit (MAX_RESPONSE_BYTES)
MAX_MARKETS = 16
IMAGE_NAME = re.compile(r"[a-z0-9]{1,24}-[1-9]\.png")
MARKET_KEY = re.compile(r"[A-Z0-9]{1,24}")
# Uzi 22.12.2026: the page in four groups; every market not named here is an altcoin.
GROUPS = (
    ("majors", {"en": "Major coins", "de": "Große Coins"}, ("BTC", "ETH", "SOL")),
    ("us", {"en": "US market", "de": "US-Markt"}, ("NASDAQ",)),
    ("metals", {"en": "Metals", "de": "Metalle"}, ("GOLD", "SILVER")),
)
ALTCOINS = ("alts", {"en": "Altcoins", "de": "Altcoins"})
TEXT_KEYS = ("look", "struct", "lean", "a", "b", "warn", "bg")


def board_dir() -> Path:
    return Path(os.environ.get(DIR_ENV) or DEFAULT_DIR)


def _text(raw: Any) -> dict[str, dict[str, str]]:
    raw = raw if isinstance(raw, dict) else {}
    return {lang: {k: str((raw.get(lang) or {}).get(k) or "")[:400] for k in TEXT_KEYS} for lang in ("en", "de")}


def _market(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not MARKET_KEY.fullmatch(str(raw.get("market", ""))):
        return None
    names = raw.get("name") if isinstance(raw.get("name"), dict) else {}
    follow = raw.get("follow") if isinstance(raw.get("follow"), dict) else None
    lean = raw.get("lean") if raw.get("lean") in ("up", "down") else None
    images = [n for n in (raw.get("images") or []) if isinstance(n, str) and IMAGE_NAME.fullmatch(n)][:4]
    return {
        "market": raw["market"],
        "name": {lang: str(names.get(lang) or raw["market"])[:40] for lang in ("en", "de")},
        "price": str(raw.get("price") or "–")[:24],
        "ch24": raw.get("ch24") if isinstance(raw.get("ch24"), (int, float)) else None,
        "floor": str(raw.get("floor") or "–")[:24],
        "ceil": str(raw.get("ceil") or "–")[:24],
        "lean": lean,
        "text": _text(raw.get("text")),
        "follow": {lang: str(follow.get(lang) or "")[:300] for lang in ("en", "de")} if follow else None,
        "images": images,
        "card": raw.get("card") if raw.get("card") in images else None,
        "as_of": str(raw.get("as_of") or "")[:32],
    }


def load(directory: Path | None = None) -> dict[str, Any]:
    """The board as written by the job; a missing, too big or broken file gives an empty board."""
    path = (directory or board_dir()) / "board.json"
    try:
        if path.stat().st_size > MAX_BOARD_BYTES:
            return {"markets": [], "built": None, "every_h": None}
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"markets": [], "built": None, "every_h": None}
    if not isinstance(data, dict):
        return {"markets": [], "built": None, "every_h": None}
    markets = [m for m in (_market(raw) for raw in (data.get("markets") or [])[:MAX_MARKETS]) if m]
    built = data.get("built") if isinstance(data.get("built"), (int, float)) else None
    every = data.get("every_h") if isinstance(data.get("every_h"), (int, float)) else None
    return {"markets": markets, "built": built, "every_h": every}


def grouped(markets: list[dict[str, Any]]) -> list[tuple[str, dict[str, str], list[dict[str, Any]]]]:
    """The markets in page order as (key, title, markets); empty groups are left out, no market gets lost."""
    named = {market for _, _, keys in GROUPS for market in keys}
    groups = [(key, title, [m for m in markets if m["market"] in keys]) for key, title, keys in GROUPS]
    groups.append((*ALTCOINS, [m for m in markets if m["market"] not in named]))
    return [group for group in groups if group[2]]


def image(name: str, directory: Path | None = None) -> bytes | None:
    """One chart picture by its plain file name; anything that is not ``<market>-<n>.png`` is refused."""
    if not IMAGE_NAME.fullmatch(name or ""):
        return None
    path = (directory or board_dir()) / name
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_IMAGE_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None
