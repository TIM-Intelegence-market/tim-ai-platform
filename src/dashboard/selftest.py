"""TIM checks its own pages (Uzi 26.12.2026, package 1 of the self-learning plan).

The reviews of 26.12.2026 found pages that said things the data did not carry: "running" during the pause, a check
dated in the future shown as done, group names for members, an old chart that looked fresh. Each of these is a check
here. The server runs them after its start and then every ``EVERY_S``; the result is written to ``RESULT_FILE`` and the
owner sees it on the journal page. A check only reads rendered pages and state; it changes nothing and starts nothing.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

EVERY_S = 6 * 3600.0
FIRST_AFTER_S = 180.0  # the runtime needs its first candles and the first market read
RESULT_FILE = Path("data/operational/selftest.json")
CANDLE_OLD_S = 300.0
PAGES = ("/journal", "/group", "/bitcoin", "/desk", "/live", "/chart")
PAUSE_WORDS = ("still running",)
DONE_DATE = re.compile(r"Checked on (\d{1,2} [A-Z][a-z]{2} \d{4})")
MIN_NAME = 4  # shorter names would match ordinary words


def _text(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html)


def check_render(ctx: Mapping[str, Any]) -> str | None:
    missing = [f"{path} ({role})" for (path, role), html in ctx["pages"].items() if not html]
    return "no page for " + ", ".join(sorted(missing)) if missing else None


def check_names(ctx: Mapping[str, Any]) -> str | None:
    seen = [f"{path}: {name}" for path in ("/group", "/bitcoin") for name in ctx["names"]
            if name.lower() in _text(ctx["pages"].get((path, "member")) or "").lower()]
    return "members can read " + ", ".join(seen) if seen else None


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
    for (path, _), html in ctx["pages"].items():
        for found in DONE_DATE.findall(html or ""):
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


def check_live(ctx: Mapping[str, Any]) -> str | None:
    page = _text(ctx["pages"].get(("/live", "member")) or "")
    return "the live page shows a loss of 100 %" if "-100.00 %" in page or "−100.00 %" in page else None


CHECKS: tuple[tuple[str, str, Callable[[Mapping[str, Any]], str | None]], ...] = (
    ("render", "Every page can be built", check_render),
    ("names", "Members see no names from the group", check_names),
    ("pause", "The pause is visible in the journal", check_pause),
    ("future", "Nothing in the future is shown as done", check_future),
    ("candles", "The chart has fresh candles", check_candles),
    ("live", "The ended real-money test is not shown as a loss", check_live),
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
    return sorted({n.strip() for n in names if len(n.strip()) >= MIN_NAME})


def _candle_age(server: Any, now: float) -> float | None:
    newest = [rows[-1]["close_time"] for rows in server.state.chart_series().values() if rows]
    return now - max(datetime.fromisoformat(t).timestamp() for t in newest) if newest else None


def context(server: Any, now: float | None = None) -> dict[str, Any]:
    from src.dashboard import paper_pause

    now = time.time() if now is None else now
    pages: dict[tuple[str, str], str | None] = {}
    for path in PAGES:
        for role in ("member", "owner"):
            try:
                pages[(path, role)] = server.render_page(path, {}, member=True, owner=role == "owner")
            except Exception:  # noqa: BLE001 - a page that cannot be built is what the first check reports
                pages[(path, role)] = None
    return {"now": now, "pages": pages, "names": _names(server), "paused": paper_pause.since(), "candle_age": _candle_age(server, now)}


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
