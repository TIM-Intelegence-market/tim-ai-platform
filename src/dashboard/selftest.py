"""TIM checks its own pages (Uzi 26.12.2026, package 1 of the self-learning plan).

The reviews of 26.12.2026 found pages that said things the data did not carry: "running" during the pause, a check
dated in the future shown as done, group names for members, an old chart that looked fresh. Each of these is a check
here. The server runs them after its start and then every ``EVERY_S``; the result is written to ``RESULT_FILE`` and the
owner sees it on the journal page. A check only reads rendered pages and state; it changes nothing and starts nothing.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

EVERY_S = 6 * 3600.0
RETRY_S = 600.0  # after a failed check: look again soon, so a start-up gap does not stay red for hours
FIRST_AFTER_S = 180.0  # the runtime needs its first candles and the first market read
RESULT_FILE = Path("data/operational/selftest.json")
CANDLE_OLD_S = 300.0
PAGES = ("/journal", "/group", "/bitcoin", "/desk", "/live", "/chart", "/analyses", "/guide")
NAME_PAGES = ("/group", "/bitcoin")  # searched for names
GERMAN_PAGES = NAME_PAGES + ("/desk", "/analyses", "/guide")  # pages with a German version
GUARD_TEXT = "could not be shown"  # what a page writes in place of a part that failed
PAUSE_WORDS = ("still running",)
DONE_DATE = re.compile(r"(?<!will be )checked\s+on\s+(\d{1,2} [A-Z][a-z]{2} \d{4})", re.IGNORECASE)
LIVE_PERCENT = re.compile(r"(?<!\w)[-−]\s?(\d[\d,]*(?:\.\d+)?)\s?%")
LIVE_SCHEMA, LIVE_NO_DATA = "tim-live-status/1", "No live data right now."
LIVE_UNKNOWN = "result unknown: the balance does not show whether money was lost or taken out"
LIVE_CLAIM = re.compile(r"(?<!\w)[-−+]\s?\d[\d,.]*\s?[$%]|\b(?:lost|loss(?! per day)|losses|profits?|gain(?:s|ed)?|paid out|payouts?|taken out|withdr[ae]w\w*)\b", re.IGNORECASE)
MIN_NAME = 3  # shorter names say too little to search for


def _text(page: str) -> str:
    """What a reader sees: no styles, no scripts, no tags, entities as characters."""
    page = re.sub(r"<(style|script)\b.*?</\1>", " ", page, flags=re.DOTALL | re.IGNORECASE)
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def check_render(ctx: Mapping[str, Any]) -> str | None:
    missing = [f"{path} ({role})" for (path, role), page in ctx["pages"].items() if not page]
    if missing:
        return "no page for " + ", ".join(sorted(missing))
    holes = sorted({path for (path, _), page in ctx["pages"].items() if GUARD_TEXT in page})
    return "a part is missing on " + ", ".join(holes) if holes else None


def check_names(ctx: Mapping[str, Any]) -> str | None:
    if ctx["names"] is None:
        return "the group files could not be read"
    seen = set()
    for (path, role), page in ctx["pages"].items():
        if path in NAME_PAGES and role.startswith("member"):
            text = _text(page or "")
            seen |= {f"{path}: {name}" for name in ctx["names"] if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE)}
    return "members can read " + ", ".join(sorted(seen)) if seen else None


def check_pause(ctx: Mapping[str, Any]) -> str | None:
    if ctx["paused"] is None:
        return None
    page = ctx["pages"].get(("/journal", "member")) or ""
    if "Paused since" not in page:
        return "paper trading is paused, the journal does not say so"
    words = [w for w in PAUSE_WORDS if w in page]
    return "paused, but the journal says: " + ", ".join(words) if words else None


def check_future(ctx: Mapping[str, Any]) -> str | None:
    late = []
    for (path, _), page in ctx["pages"].items():
        for found in DONE_DATE.findall(_text(page or "")):
            try:
                day = datetime.strptime(found, "%d %b %Y").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if day > ctx["now"]:
                late.append(f"{path}: {found}")
    return "shown as done, but in the future: " + ", ".join(sorted(set(late))) if late else None


def check_candles(ctx: Mapping[str, Any]) -> str | None:
    age = ctx["candle_age"]
    if age is None:
        return "no candles in the chart"
    return f"newest chart candle is {age / 60:.0f} min old" if age > CANDLE_OLD_S else None


def _live_ended(status: Mapping[str, Any]) -> bool:
    """A stopped real-money account without a position that holds less than the 1 $ risk of one trade (as in ``live_page``)."""
    equity, position = status.get("equity_usd"), status.get("position")
    return bool(status.get("stopped")) and isinstance(equity, (int, float)) and 0 <= equity < 1 and not (isinstance(position, Mapping) and position)


def check_live(ctx: Mapping[str, Any]) -> str | None:
    """The account file has no deposits or withdrawals: an emptied, stopped account proves neither a loss nor a withdrawal."""
    page = " ".join(_text(ctx["pages"].get(("/live", "member")) or "").split())
    total = [p for p in LIVE_PERCENT.findall(page) if float(p.replace(",", "")) >= 99]
    if total:
        return f"the live page shows a loss of {total[0]} %"
    status = ctx["live"]
    if not status or status.get("schema") != LIVE_SCHEMA:
        if ctx["live_file"]:
            return "the account file is there but cannot be used"
        return None if LIVE_NO_DATA in page else "there is no account file, the live page does not say so"
    if not _live_ended(status):
        return None
    if LIVE_UNKNOWN not in page:
        return "the account is empty and stopped, the live page does not say that the result is unknown"
    claim = LIVE_CLAIM.search(page.replace(LIVE_UNKNOWN, ""))
    return f"the account is empty and stopped, but the live page claims: {claim.group(0)}" if claim else None


CHECKS: tuple[tuple[str, str, Callable[[Mapping[str, Any]], str | None]], ...] = (
    ("render", "Every page can be built, no part missing", check_render),
    ("names", "Members see no names from the group", check_names),
    ("pause", "The pause is visible in the journal", check_pause),
    ("future", "Nothing in the future is shown as done", check_future),
    ("candles", "The chart has fresh candles", check_candles),
    ("live", "The ended real-money test claims neither a loss nor a withdrawal", check_live),
)


def evaluate(ctx: Mapping[str, Any]) -> dict[str, Any]:
    """All checks on one context; a check that fails by itself counts as failed, with its error as the reason."""
    rows = []
    for key, title, check in CHECKS:
        try:
            problem = check(ctx)
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            problem = f"check failed: {type(exc).__name__}"
        rows.append({"key": key, "title": title, "ok": problem is None, "problem": problem})
    return {"at": ctx["now"], "passed": sum(r["ok"] for r in rows), "total": len(rows), "checks": rows}


def _names(server: Any) -> list[str]:
    from src.dashboard import btc_views, group_view

    view, other = group_view.load(server.group_view_dir), btc_views.load(server.group_view_dir)
    names = [v["name"] for v in view.get("voices") or []] + ([other["name"]] if other and other.get("name") else [])
    for coin in view.get("coins") or []:  # "who" lists the people behind a coin
        names += re.split(r"[,;/&]| und | and ", coin.get("who") or "")
    return sorted({n.strip() for n in names if len(n.strip()) >= MIN_NAME})


def _candle_age(server: Any, now: float) -> float | None:
    series = server.state.chart_series()
    series = {"1m": series["1m"]} if series.get("1m") else series  # the live stream; other frames are also filled by request
    newest = [rows[-1]["close_time"] for rows in series.values() if rows]
    return now - max(datetime.fromisoformat(t).timestamp() for t in newest) if newest else None


def _views(server: Any) -> list[tuple[str, str, dict[str, str]]]:
    """Every page a visitor can open, as (path, role, query)."""
    from src.dashboard.public_en import JOURNAL_KEYS

    views = [(path, role, {}) for path in PAGES for role in ("member", "owner")]
    views += [(path, "member-de", {"lang": "de"}) for path in GERMAN_PAGES] + [("/logins", "owner", {})]
    try:
        journals = server.journals()
    except Exception:  # noqa: BLE001 - the journal page itself reports it
        journals = {}
    for key in JOURNAL_KEYS:  # the journals with a page; the newest plan stands for the page of one trade
        entries = [e for e in (journals.get(key) or {}).get("entries") or [] if e.get("id")]
        if entries:
            newest = max(entries, key=lambda e: str(e.get("created_at") or ""))
            views.append(("/journal/trade", f"member, {key}", {"rule": key, "id": str(newest["id"])}))
    return views


def context(server: Any, now: float | None = None) -> dict[str, Any]:
    from src.dashboard import paper_pause

    now = time.time() if now is None else now
    pages: dict[tuple[str, str], str | None] = {}
    for path, role, query in _views(server):
        try:
            pages[(path, role)] = server.render_page(path, query, member=True, owner=role == "owner")
        except Exception:  # noqa: BLE001 - a page that cannot be built is what the first check reports
            pages[(path, role)] = None

    def read(what: Callable[[], Any]) -> Any:
        try:  # a broken file is a finding of its check, never the end of the run
            return what()
        except Exception:  # noqa: BLE001
            return None

    return {"now": now, "pages": pages, "names": read(lambda: _names(server)), "paused": paper_pause.since(),
            "live": read(server.live_status), "live_file": read(server.live_status_file.exists), "candle_age": read(lambda: _candle_age(server, now))}


def run_failed(exc: BaseException, now: float | None = None) -> dict[str, Any]:
    """The result when the run itself broke: shown as a failure, never as "not run yet" or as the last good result."""
    logging.getLogger(__name__).warning("self-test run failed", exc_info=exc)
    row = {"key": "run", "title": "The self-test ran", "ok": False, "problem": f"run failed: {type(exc).__name__}"}
    return {"at": time.time() if now is None else now, "passed": 0, "total": len(CHECKS), "checks": [row]}


def run(server: Any, path: Path | None = None, now: float | None = None) -> dict[str, Any]:
    result = evaluate(context(server, now))
    target = path or RESULT_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass  # the page still shows the result
    return result


def box(result: Mapping[str, Any] | None, when: Callable[[Any], str], safe: Callable[[Any], str]) -> str:
    """The owner's line on the journal page: how many checks passed, and each failed one with its reason."""
    if not result:
        return "<p class='ja-banner'><b>Self-test:</b> not run yet since the last start.</p>"
    failed = [r for r in result["checks"] if not r["ok"]]
    head = f"<b>Self-test {safe(when(result['at']))}:</b> {result['passed']} of {result['total']} checks passed."
    if not failed:
        return f"<p class='ja-banner'>{head}</p>"
    items = "".join(f"<li>{safe(r['title'])}: {safe(r['problem'])}</li>" for r in failed)
    return f"<div class='ja-banner'>{head} Failed:<ul>{items}</ul></div>"
