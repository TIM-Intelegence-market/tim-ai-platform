"""Build the signal group's view for /group (Uzi 16.12.2026).

Uzi 16.12.2026: the group gets its own page with its theses and opinions summed up: which coins are current, which
way the group leans and how it thinks about the market.

Runs on the Mac every few hours, never per visitor. It reads the read-only bot feed of the group (``messages.jsonl``),
counts coins and leanings by plain rules and asks the local Claude command line once per run for the written summary
(``--no-model`` or a failing call keeps the rule texts). It writes ``view.json`` for ``src/dashboard/group_view.py``.
It posts nothing anywhere. Names, the page title and the voices to follow come from a local config file outside the
repository, so no name of the group or its people is stored here.

    python scripts/group_view_build.py --feed <messages.jsonl> [--config <config.json>] [--interest <json>] [--now]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_OUT = Path.home() / "Library/Application Support/TIM/group-view"
WINDOW_H = 72
EVERY_H = 3
MAX_PROMPT_CHARS = 60_000
MODEL_TIMEOUT_S = 300
BULL = re.compile(r"\b(long(?:ing|s)?|buy(?:ing)?|bought|bull(?:ish)?|pump(?:ing)?|moon|bounce|accumulat\w*|reclaim\w*|breakout|higher)\b", re.IGNORECASE)
BEAR = re.compile(r"\b(short(?:ing|s)?|sell(?:ing)?|sold|bear(?:ish)?|dump(?:ing)?|crash\w*|reject\w*|breakdown|lower|capitulat\w*)\b", re.IGNORECASE)
TAGGED = re.compile(r"(?:\$|\b(?:fc|long|short)\s+\$?)([A-Za-z][A-Za-z0-9]{1,9})\b", re.IGNORECASE)
UPPER = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\b")
MAJORS = {"BTC", "ETH", "SOL", "XRP", "BNB", "DOGE", "ADA", "LTC", "AVAX", "LINK", "SUI", "TON", "TRX", "XAU", "XAG", "PAXG",
          "GOLD", "SILVER", "QQQ", "SPX", "NASDAQ", "HYPE", "PEPE", "WIF", "TAO", "FET", "ENA", "ONDO", "NEAR", "APT", "ARB", "OP"}
STOP = {"THE", "AND", "FOR", "YOU", "ARE", "NOT", "BUT", "ALL", "CAN", "NOW", "GET", "WAS", "HAS", "ITS", "OUT", "OFF", "TP",
        "SL", "TPS", "USD", "USDT", "USDC", "EMA", "SMA", "RSI", "ATH", "ATL", "HTF", "LTF", "MTF", "IMO", "LOL", "OK", "PNL", "ROI",
        "DCA", "FOMC", "CPI", "ETF", "LONG", "SHORT", "BUY", "SELL", "SPOT", "LOW", "HIGH", "WAIT", "RETEST", "FIB", "POC", "VWAP",
        "OI", "CVD", "TA", "FA", "GM", "GN", "NFA", "DYOR", "AI", "US", "EU", "UK", "AM", "PM", "UTC", "CEST", "CET", "ME", "MY",
        "WE", "IT", "IS", "IN", "ON", "AT", "TO", "OF", "OR", "IF", "SO", "UP", "NO", "BE", "DO", "GO", "AN", "AS", "BY", "MA",
        "PUMP", "DUMP", "MOON", "BULL", "BEAR", "LETS", "WHAT", "THIS", "THAT", "JUST", "LIKE", "WILL", "WITH", "FROM", "HAVE",
        "WOULDVE", "CEASEFIRE", "CEASEFIRES", "WTF", "OMG"}
ALIAS = {"XAU": "GOLD", "PAXG": "GOLD", "XAG": "SILVER"}


def norm_coin(raw: str) -> str:
    """One name per market: BTCUSDT and BTC are the same coin, XAUUSD and PAXG are gold."""
    coin = raw.upper()
    for quote in ("USDT", "USDC", "USD", "PERP"):
        if coin.endswith(quote) and len(coin) > len(quote) + 1:
            coin = coin[: -len(quote)]
            break
    return ALIAS.get(coin, coin)


def _parse_time(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def load_messages(path: Path, now: datetime, hours: float = WINDOW_H) -> list[dict[str, Any]]:
    """Messages of the last ``hours`` with text, oldest first; broken lines are skipped."""
    since = now - timedelta(hours=hours)
    out = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        posted = _parse_time(raw.get("posted_at")) if isinstance(raw, dict) else None
        text = str(raw.get("content") or "").strip() if posted else ""
        if posted and since <= posted <= now + timedelta(minutes=5) and text:
            author = str(raw.get("author_name") or raw.get("author_id") or "?")
            if "[bot]" in author.lower():
                continue  # automatic posts are not the group's opinion
            out.append({"at": posted, "author": author[:40],
                        "channel": str(raw.get("channel_name") or raw.get("channel_id") or "")[:40], "text": text})
    return sorted(out, key=lambda m: m["at"])


def lean_of(text: str) -> int:
    """+1 bullish words win, -1 bearish words win, 0 neither or a tie."""
    bull, bear = len(BULL.findall(text)), len(BEAR.findall(text))
    return (bull > bear) - (bear > bull)


def coins_in(text: str, known: Iterable[str] = ()) -> set[str]:
    """Coins named in a post: tagged ($X, fc X, long X, short X) always, plain capitals only when well known."""
    known = set(known) | MAJORS
    found = {m.upper() for m in TAGGED.findall(text)}
    found |= {m for m in UPPER.findall(text) if m in known}
    return {norm_coin(c) for c in found if c not in STOP and not c.isdigit()} - STOP


def _lean_word(score: float, count: int) -> str | None:
    if count == 0:
        return None
    share = score / count
    return "up" if share >= 0.25 else "down" if share <= -0.25 else "mixed"


def _stamp(at: datetime) -> str:
    return at.isoformat(timespec="minutes")


def _excerpt(text: str, limit: int = 220) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def load_interest(path: Path | None) -> dict[str, float]:
    """Optional interest 0-10 per coin from the local interest job: {"COIN": {"interesse": n, "tot": bool}}, {"COIN": n}
    or [{"coin": .., "interest": ..}]; coins marked as no longer discussed are left out."""
    if not path:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict) and isinstance(data.get("coins"), (list, dict)):
        data = data["coins"]
    out: dict[str, float] = {}
    items = data.items() if isinstance(data, dict) else ((d.get("coin") or d.get("symbol"), d) for d in data if isinstance(d, dict)) \
        if isinstance(data, list) else ()
    for coin, value in items:
        if isinstance(value, dict):
            if value.get("tot"):
                continue  # no longer discussed
            value = value.get("interesse", value.get("interest", value.get("score")))
        if isinstance(coin, str) and isinstance(value, (int, float)) and not isinstance(value, bool):
            out[norm_coin(coin)] = float(value)
    return out


def rule_view(messages: list[dict[str, Any]], config: dict[str, Any], interest: dict[str, float], now: datetime) -> dict[str, Any]:
    """Coins, leanings and voices by plain counting; the texts are short German/English sentences."""
    voices_cfg = [str(v) for v in config.get("voices") or []]
    coin_hits: dict[str, list[dict[str, Any]]] = defaultdict(list)
    total = 0.0
    weight_sum = 0.0
    for m in messages:
        lean = lean_of(m["text"])
        weight = 2.0 if m["author"] in voices_cfg else 1.0
        total += lean * weight
        weight_sum += weight if lean else 0
        for coin in coins_in(m["text"], interest):
            coin_hits[coin].append({**m, "lean": lean})
    ranked = sorted(coin_hits, key=lambda c: (interest.get(c, 0), len({h["author"] for h in coin_hits[c]}), len(coin_hits[c])), reverse=True)
    coins = []
    for coin in ranked[:12]:
        hits = coin_hits[coin]
        score = sum(h["lean"] for h in hits)
        lean = _lean_word(score, sum(1 for h in hits if h["lean"]))
        who = [a for a, _ in Counter(h["author"] for h in hits).most_common(3)]
        recency = max(0.0, 10 - (now - hits[-1]["at"]).total_seconds() / 3600 / 7.2)
        word = {"up": ("eher Long", "mostly long"), "down": ("eher Short", "mostly short"), "mixed": ("gemischt", "mixed")}.get(lean or "", ("ohne Richtung", "no direction"))
        coins.append({"coin": coin, "interest": round(interest.get(coin, recency), 1), "lean": lean, "who": ", ".join(who),
                      "last": _stamp(hits[-1]["at"]),
                      "note": {"de": f"{len(hits)} Nennungen in {WINDOW_H} h, {word[0]}. Zuletzt: „{_excerpt(hits[-1]['text'], 160)}“",
                               "en": f"{len(hits)} mentions in {WINDOW_H} h, {word[1]}. Latest: “{_excerpt(hits[-1]['text'], 160)}”"}})
    by_author: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in messages:
        by_author[m["author"]].append(m)
    extra = [a for a, ms in sorted(by_author.items(), key=lambda kv: -sum(len(m["text"]) > 80 for m in kv[1]))
             if a not in voices_cfg and sum(len(m["text"]) > 80 for m in ms) >= 3][: int(config.get("extra_voices", 4))]
    voices = []
    for name in [*voices_cfg, *extra]:
        posts = by_author.get(name) or []
        if not posts:
            continue
        leans = [lean_of(m["text"]) for m in posts]
        long_posts = [m for m in posts if len(m["text"]) > 40] or posts
        voices.append({"name": name, "lean": _lean_word(sum(leans), sum(1 for x in leans if x)), "last": _stamp(posts[-1]["at"]),
                       "note": {"de": f"{len(posts)} Beiträge in {WINDOW_H} h. Zuletzt: „{_excerpt(long_posts[-1]['text'])}“",
                                "en": f"{len(posts)} posts in {WINDOW_H} h. Latest: “{_excerpt(long_posts[-1]['text'])}”"}})
    mood = _lean_word(total, int(weight_sum) or 0) if weight_sum else None
    top = ", ".join(c["coin"] for c in coins[:5]) or "–"
    mood_de = {"up": "eher bullisch", "down": "eher bärisch", "mixed": "gemischt"}.get(mood or "", "ohne klare Richtung")
    mood_en = {"up": "leaning bullish", "down": "leaning bearish", "mixed": "mixed"}.get(mood or "", "without a clear lean")
    return {"mood": mood, "messages": len(messages), "coins": coins, "voices": voices, "source": "rules",
            "summary": {"de": f"Die Gruppe ist in den letzten {WINDOW_H} Stunden {mood_de} ({len(messages)} Beiträge). Am meisten besprochen: {top}.",
                        "en": f"Over the last {WINDOW_H} hours the group is {mood_en} ({len(messages)} posts). Most discussed: {top}."},
            "themes": {"de": [], "en": []}}


PROMPT = """Du fasst die Beiträge einer privaten Krypto-Trading-Gruppe für ihren Leser zusammen (nur Zusammenfassung, keine
Empfehlung, kein Signal). Wichtige Stimmen: {voices}. Andere Mitglieder nur, wenn sie einen guten Punkt haben.
Antworte NUR mit einem JSON-Objekt, ohne Text davor oder danach, in genau dieser Form:
{{"mood": "up"|"down"|"mixed",
 "summary": {{"de": "3-5 einfache Sätze: wie die Gruppe gerade auf den Markt schaut und warum", "en": "same in English"}},
 "themes": {{"de": ["bis 6 kurze Thesen/Denkweisen der Gruppe, je ein Satz, mit wer"], "en": ["same in English"]}},
 "coins": [{{"coin": "TICKER", "lean": "up"|"down"|"mixed", "note": {{"de": "1-2 Sätze: was die Gruppe zu dem Coin denkt, Zonen falls genannt", "en": "same"}}}}],
 "voices": [{{"name": "genau wie im Text", "lean": "up"|"down"|"mixed", "note": {{"de": "1-2 Sätze: aktuelle These dieser Person", "en": "same"}}}}]}}
Regeln: nur was in den Beiträgen steht, nichts erfinden, Zahlen nur übernehmen. Einfache Sprache, kein Fachjargon.
Coins höchstens 10, die gerade aktuell sind (diese Liste zuerst prüfen: {coins}). Stimmen: die wichtigen Stimmen, die etwas
gesagt haben, plus höchstens 4 weitere mit gutem Punkt.

Beiträge der letzten {hours} Stunden (alt nach neu):
{posts}"""


def build_prompt(messages: list[dict[str, Any]], config: dict[str, Any], rules: dict[str, Any]) -> str:
    voices = [str(v) for v in config.get("voices") or []]
    lines = [f"[{m['at'].strftime('%d.%m. %H:%M')}] {m['author']} ({m['channel']}): {_excerpt(m['text'], 400)}" for m in messages
             if m["author"] in voices or len(m["text"]) > 60]
    posts, size = [], 0
    for line in reversed(lines):  # newest first until the budget is used, then back in order
        if size + len(line) > MAX_PROMPT_CHARS:
            break
        posts.append(line)
        size += len(line) + 1
    return PROMPT.format(voices=", ".join(voices) or "–", coins=", ".join(c["coin"] for c in rules["coins"]) or "–",
                         hours=WINDOW_H, posts="\n".join(reversed(posts)))


def ask_model(prompt: str, config: dict[str, Any]) -> dict[str, Any] | None:
    """One call of the local Claude command line; anything but a JSON object gives None."""
    command = [str(config.get("claude") or "claude"), "-p", "--model", str(config.get("model") or "sonnet"), "--output-format", "text",
               "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence",
               "--disable-slash-commands", "--setting-sources", ""]  # text in, text out: no tools, no servers, no memory
    try:
        done = subprocess.run(command, input=prompt, capture_output=True, text=True, timeout=MODEL_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse_json(done.stdout) if done.returncode == 0 else None


def parse_json(text: str) -> dict[str, Any] | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _texts(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    out = {lang: str(raw.get(lang) or "").strip() for lang in ("de", "en")}
    return out if out["de"] or out["en"] else None


def merge(rules: dict[str, Any], model: dict[str, Any] | None) -> dict[str, Any]:
    """Model texts over rule texts; counts, interest, names and times always from the rules."""
    if not model:
        return rules
    view = json.loads(json.dumps(rules))
    leans = ("up", "down", "mixed")
    view["source"] = "model"
    view["mood"] = model.get("mood") if model.get("mood") in leans else view["mood"]
    view["summary"] = _texts(model.get("summary")) or view["summary"]
    themes = model.get("themes") if isinstance(model.get("themes"), dict) else {}
    view["themes"] = {lang: [str(t) for t in (themes.get(lang) or []) if isinstance(t, str)][:8] for lang in ("de", "en")}
    by_coin = {c["coin"]: c for c in view["coins"]}
    ordered = []
    for raw in model.get("coins") or []:
        if not isinstance(raw, dict):
            continue
        coin = norm_coin(str(raw.get("coin") or ""))
        if not re.fullmatch(r"[A-Z0-9]{1,16}", coin):
            continue
        entry = by_coin.pop(coin, {"coin": coin, "interest": None, "lean": None, "who": "", "last": "", "note": {}})
        entry["lean"] = raw.get("lean") if raw.get("lean") in leans else entry["lean"]
        entry["note"] = _texts(raw.get("note")) or entry["note"]
        ordered.append(entry)
    view["coins"] = (ordered or list(by_coin.values()))[:12]  # the model's coins only, when it named any
    by_name = {v["name"]: v for v in view["voices"]}
    for raw in model.get("voices") or []:
        if isinstance(raw, dict) and raw.get("name") in by_name:
            voice = by_name[raw["name"]]
            voice["lean"] = raw.get("lean") if raw.get("lean") in leans else voice["lean"]
            voice["note"] = _texts(raw.get("note")) or voice["note"]
    return view


def write_view(out: Path, view: dict[str, Any]) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    target = out / "view.json"
    tmp = out / ".view.json.tmp"
    tmp.write_text(json.dumps(view, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.chmod(0o600)  # private group content
    os.replace(tmp, target)
    return target


def built_at(view_path: Path) -> float:
    """Build time of the last view; other jobs rewrite the file, so its mtime is not the build time."""
    try:
        return float(json.loads(view_path.read_text(encoding="utf-8"))["built"])
    except (OSError, ValueError, KeyError, TypeError):
        return view_path.stat().st_mtime


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--interest", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--now", action="store_true", help="build even if the last view is younger than the interval")
    parser.add_argument("--no-model", action="store_true")
    args = parser.parse_args(argv)
    config: dict[str, Any] = {}
    if args.config:
        try:
            config = json.loads(args.config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"config unreadable: {type(exc).__name__}", file=sys.stderr)
            return 2
    every = float(config.get("every_h") or EVERY_H)
    if (args.out / "STOP").exists():
        print("stopped (STOP file)")
        return 0
    view_path = args.out / "view.json"
    if not args.now and view_path.exists() and time.time() - built_at(view_path) < every * 3600 - 300:
        print("fresh enough, skipped")
        return 0
    now = datetime.now(timezone.utc)
    messages = load_messages(args.feed, now)
    rules = rule_view(messages, config, load_interest(args.interest), now)
    model = None if args.no_model or not messages else ask_model(build_prompt(messages, config, rules), config)
    view = merge(rules, model)
    view.update({"built": int(now.timestamp()), "every_h": every})
    if isinstance(config.get("title"), dict):
        view["title"] = config["title"]
    path = write_view(args.out, view)
    print(f"wrote {path} messages={len(messages)} coins={len(view['coins'])} voices={len(view['voices'])} source={view['source']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
