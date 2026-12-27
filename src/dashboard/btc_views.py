"""Bitcoin analysis for /bitcoin (Uzi 22.12.2026): "die Hauptanalyse von Bitcoin ... doppelt getrennt".

Two views of the same market, side by side and never mixed: TIM's own read (rules only, from ``market_desk``) and
the view of one outside voice. That second view, its name included, is written by a local job on the Mac into
``btc_view.json`` next to the group view, so no name and no quote lives in the repository. Both pictures use the
same candles and the same price scale, so the only difference is what each view says. A map, not a signal; no orders.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from src.dashboard import market_desk as md
from src.dashboard.group_view import MAX_VIEW_BYTES, _lean, _number, _texts, view_dir
from src.dashboard.helpers import _safe
from src.dashboard.layout import CSS, EXTRA_CSS

FILE_NAME = "btc_view.json"
BERLIN = ZoneInfo("Europe/Berlin")
MAX_LEVELS, MAX_PATHS = 6, 4
NEAR = 0.09          # levels further from the price than this stay off the picture (the list still has them)
OLD_AFTER_H = 24     # an outside view older than this is marked as old
MOVED_PCT = 1.0      # the price moved this much since the last post: say so
KINDS = {"support": ("Unterstützung", "Support"), "resistance": ("Widerstand", "Resistance"), "target": ("Ziel", "Target"),
         "entry": ("Einstieg", "Entry"), "stop": ("Stop", "Stop"), "zone": ("Zone", "Zone")}
UP, DOWN, FLAT = "#3ddc97", "#ff6b6b", "#9aa4b2"


def _price(value: Any) -> float | None:
    number = _number(value)
    return number if number is not None and math.isfinite(number) and number > 0 else None


def load(directory: Path | None = None) -> dict[str, Any] | None:
    """The outside view as the local job wrote it; missing, too big or broken gives None. Bad entries are dropped."""
    path = (directory or view_dir()) / FILE_NAME
    try:
        if path.stat().st_size > MAX_VIEW_BYTES:
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    levels = [{"price": _price(x.get("price")), "kind": x.get("kind") if x.get("kind") in KINDS else "zone", "note": _texts(x.get("note"), 300)}
              for x in raw.get("levels") or [] if isinstance(x, dict) and _price(x.get("price"))]
    paths = [{"side": x["side"], "level": _price(x.get("level")), "target": _price(x.get("target")), "text": _texts(x.get("text"), 300)}
             for x in raw.get("paths") or [] if isinstance(x, dict) and x.get("side") in ("up", "down") and _texts(x.get("text"), 300)["de"]]
    return {"name": str(raw.get("name") or "")[:40], "lean": _lean(raw.get("lean")), "text": _texts(raw.get("text"), 600),
            "levels": levels[:MAX_LEVELS], "paths": paths[:MAX_PATHS], "last": _number(raw.get("last"))}


def tim_view(desk: Mapping[str, Any] | None, lang: str) -> dict[str, Any] | None:
    """TIM's own read in the same shape: lean and reasons, the if-then paths, the nearest named levels."""
    verdict = md.verdict(desk, lang)
    if not desk or not verdict:
        return None
    t = (lambda d, e: d) if lang == "de" else (lambda d, e: e)
    why = {("structure", -1): t("tiefere Hochs und tiefere Tiefs", "lower highs and lower lows"),
           ("structure", 1): t("höhere Hochs und höhere Tiefs", "higher highs and higher lows"),
           ("value", -1): t("der faire Preis wandert nach unten", "fair price is moving lower"),
           ("value", 1): t("der faire Preis wandert nach oben", "fair price is moving higher"),
           ("flow", -1): t("Verkäufer führten die letzte große Bewegung", "sellers led the last big move"),
           ("flow", 1): t("Käufer führten die letzte große Bewegung", "buyers led the last big move"),
           ("usd", -1): t("die Dollar-Seite drückt", "the dollar side weighs"), ("usd", 1): t("die Dollar-Seite hilft", "the dollar side helps")}
    reasons = [why[(key, vote)] for key, vote in verdict["votes"].items() if vote]
    text = (t("Warum: ", "Why: ") + ", ".join(reasons) + ".") if reasons else t("Die Regeln sehen gerade keine klare Seite.", "The rules see no clear side right now.")
    plans = desk.get("plans") or []
    broke = md.break_text(desk, lang)
    text += f" {broke}" if broke else ""
    paths = [{"side": "up" if p["side"] == "long" else "down", "level": p["level"], "target": p.get("target"), "text": r["text"]}
             for p, r in zip(plans, md.reading(desk, lang)["plans"])]
    used = [x for p in paths for x in (p["level"], p["target"]) if x]
    lines = md.chart_lines(desk, lang)
    price = desk["price"]
    near = [x for x in sorted(lines, key=lambda x: abs(x["price"] - price)) if all(abs(x["price"] / u - 1) > md.LINE_MERGE for u in used)]
    levels = [x for x in lines if any(abs(x["price"] / u - 1) <= md.LINE_MERGE for u in used)][:4]
    levels += near[:MAX_LEVELS - len(levels)]
    return {"name": "TIM", "lean": {"short": "down", "long": "up"}.get(verdict["lean"], "mixed"), "weak": verdict["strength"] == "weak", "text": text, "paths": paths,
            "levels": [{"price": x["price"], "label": re.sub(r" \((HVN|LVN|PDH|PDL|untested|ungetestet)\)", "", re.sub(r"^(Markt-Read \(1h, BTC\): |Market read \(1h, BTC\): )", "", x["title"]).split(" · ")[0]), "note": x["title"]} for x in levels]}


def _done(path: Mapping[str, Any], price: float) -> bool:
    """The target of this path has already been reached: it is history, not a plan."""
    return bool(path["target"]) and (price >= path["target"] if path["side"] == "up" else price <= path["target"])


def _crossed(path: Mapping[str, Any], price: float) -> bool:
    """The price is already beyond the level of this path."""
    return bool(path["level"]) and (price > path["level"] if path["side"] == "up" else price < path["level"])


def _spread(ys: Sequence[float], gap: float, lo: float, hi: float) -> list[float]:
    """Push labels apart until they are ``gap`` away from each other, inside lo..hi; answers in input order."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out = [0.0] * len(ys)
    at = lo
    for n, i in enumerate(order):
        at = max(at, min(ys[i], hi - gap * (len(order) - 1 - n)))
        out[i] = at
        at += gap
    return out


def scale(candles: Sequence[Sequence[float]], price: float, views: Sequence[Mapping[str, Any] | None]) -> tuple[float, float]:
    """One price scale for both pictures: the candles plus every near level and open target of either view."""
    values = [c[2] for c in candles] + [c[3] for c in candles] + [price]
    for view in views:
        for item in (view or {}).get("levels") or []:
            values.append(item["price"])
        for path in (view or {}).get("paths") or []:
            values += [] if _done(path, price) else [x for x in (path["level"], path["target"]) if x]
    values = [v for v in values if abs(v / price - 1) <= NEAR]
    pad = (max(values) - min(values)) * 0.05 or price * 0.01
    return min(values) - pad, max(values) + pad


def picture(candles: Sequence[Sequence[float]], price: float, view: Mapping[str, Any], span: tuple[float, float], label: str,
            words: tuple[str, str] = ("If-then", "Target")) -> str:
    """1h candles, the view's levels with their names on the right, and its open if-then paths as dashed arrows."""
    W, H, top, bottom, x_end, x_lab = 580, 500, 14, 470, 300, 392
    lo, hi = span
    y = lambda v: top + (hi - v) / (hi - lo) * (bottom - top)
    out = [f"<svg class='bv-pic' viewBox='0 0 {W} {H}' role='img' aria-label='{_safe(label)}'>"]
    step = x_end / len(candles)
    last_day = None
    for i, (ts, *_rest) in enumerate(candles):
        day = datetime.fromtimestamp(ts, BERLIN)
        if last_day is not None and day.date() != last_day:
            x = i * step
            out.append(f"<line x1='{x:.1f}' x2='{x:.1f}' y1='{top}' y2='{bottom}' class='bv-grid'/>"
                       f"<text x='{x + 4:.1f}' y='{H - 12}' class='bv-ax'>{day:%d.%m.}</text>")
        last_day = day.date()
    for i, (_ts, o, h, low, c) in enumerate(candles):
        cls, x = ("bv-up" if c >= o else "bv-dn"), (i + .5) * step
        out.append(f"<line x1='{x:.1f}' x2='{x:.1f}' y1='{y(h):.1f}' y2='{y(low):.1f}' class='{cls}'/>"
                   f"<rect x='{x - step * .34:.1f}' y='{y(max(o, c)):.1f}' width='{step * .68:.1f}' height='{max(1.0, abs(y(o) - y(c))):.1f}' class='{cls}'/>")
    marks = [(x["price"], x["label"], UP if x["price"] < price else DOWN) for x in view["levels"] if lo < x["price"] < hi]
    paths = [p for p in view["paths"] if p["level"] and not _done(p, price) and all(lo < v < hi for v in (p["level"], p["target"]) if v)]
    for value, word in [(p["level"], words[0]) for p in paths] + [(p["target"], words[1]) for p in paths if p["target"]]:
        if all(abs(value / m[0] - 1) > md.LINE_MERGE for m in marks):
            marks.append((value, word, UP if value < price else DOWN))
    marks.append((price, "", "now"))
    ys = _spread([y(m[0]) for m in marks], 21, top + 6, bottom - 6)
    for (value, name, color), at in zip(marks, ys):
        now = color == "now"
        stroke = "#ffc53d" if now else color
        out.append(f"<path d='M0 {y(value):.1f}H{x_lab - 22}L{x_lab - 6} {at:.1f}' fill='none' stroke='{stroke}' stroke-width='{1.6 if now else 1.2}'"
                   + ("" if now else " stroke-opacity='.55' stroke-dasharray='6 5'") + "/>")
        if now:
            out.append(f"<rect x='{x_lab - 4}' y='{at - 11:.1f}' width='72' height='22' rx='5' fill='#ffc53d'/>"
                       f"<text x='{x_lab + 32}' y='{at + 5:.1f}' class='bv-now'>{md._k(value)}</text>")
        else:
            out.append(f"<text x='{x_lab}' y='{at + 5:.1f}' class='bv-lab' fill='{color}'>{md._k(value)}"
                       f"<tspan class='bv-name' dx='7'>{_safe(name[:18])}</tspan></text>")
    for p in paths:
        color = UP if p["side"] == "up" else DOWN
        x0, x1, x2 = x_end + 4, x_end + 30, x_end + 62
        if p["target"]:
            y1, y2, dash = y(price if _crossed(p, price) else p["level"]), y(p["target"]), ""  # a level already crossed needs no way back
        else:  # no target named: a short dashed arrow only shows the side, from the level or, once crossed, from the price
            y1 = y(price if _crossed(p, price) else p["level"])
            y2, dash = min(max(y1 + (-60 if p["side"] == "up" else 60), top), bottom + 8), " stroke-dasharray='7 5'"
        size = math.hypot(x2 - x1, y2 - y1) or 1
        ux, uy = (x2 - x1) / size, (y2 - y1) / size
        head = " ".join(f"{a:.1f},{b:.1f}" for a, b in ((x2, y2), (x2 - 13 * ux - 6 * uy, y2 - 13 * uy + 6 * ux), (x2 - 13 * ux + 6 * uy, y2 - 13 * uy - 6 * ux)))
        # the arrow of the stated lean is the bold one; a path against it stays visible, thin and pale (review 26.12.2026)
        against = view.get("lean") in ("up", "down") and p["side"] != view["lean"]
        look = " class='bv-against' opacity='.4'" if against else ""
        out.append(f"<g{look}><polyline points='{x0},{y(price):.1f} {x1},{y1:.1f} {x2 - 9 * ux:.1f},{y2 - 9 * uy:.1f}' fill='none' stroke='{color}' stroke-width='{1.6 if against else 3.2}' stroke-linejoin='round'{dash}/>"
                   + (f"<circle cx='{x1}' cy='{y1:.1f}' r='4.5' fill='{color}'/>" if not _crossed(p, price) else "") + f"<polygon points='{head}' fill='{color}'/></g>")
    return "".join(out) + "</svg>"


PAGE_CSS = (
    ".bv-bar{display:flex;gap:12px;justify-content:flex-end;margin:0 0 4px}.bv-bar a[aria-current]{font-weight:700;color:var(--text)}"
    ".bv-top{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 16px;margin:0 0 6px}.bv-top h1{margin:0;font-size:1.5rem}"
    ".bv-px{font-family:var(--font-mono);font-size:1.4rem;font-weight:700}.bv-soft{color:var(--text-soft);font-size:.88rem;margin:0}"
    ".bv-cmp{margin:0 0 14px;font-size:1.02rem}"
    ".bv-two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,460px),1fr));gap:16px;align-items:start}"
    ".bv-card{min-width:0;padding:16px;border:1px solid var(--line);border-top-width:5px;border-radius:14px;background:var(--surface)}"
    ".bv-card--tim{border-top-color:#4c8dff}.bv-card--other{border-top-color:#f5a524}"
    ".bv-head{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;margin:0 0 6px}.bv-head h2{margin:0;font-size:1.3rem}"
    ".bv-lean{padding:3px 11px;border-radius:999px;font-weight:700;font-size:.9rem;border:1px solid}"
    ".bv-lean--up{color:#3ddc97}.bv-lean--down{color:#ff6b6b}.bv-lean--mixed{color:#ffc53d}"
    ".bv-untested{margin:10px 0;padding:8px 11px;border-left:4px solid #ffc53d;background:rgba(255,197,61,.08);border-radius:6px;font-size:.92rem;font-weight:600;color:#ffc53d}"
    ".bv-text{margin:8px 0 10px;line-height:1.5}.bv-warn{margin:0 0 10px;padding:8px 11px;border-left:4px solid #ffc53d;background:rgba(255,197,61,.08);border-radius:6px;font-size:.92rem}"
    ".bv-pic{display:block;width:100%;height:auto;border-radius:10px;background:#0b0f17}"
    ".bv-grid{stroke:#1d2430}.bv-ax{fill:#8b96a8;font-size:14px}.bv-up{stroke:#26a69a;fill:#26a69a}.bv-dn{stroke:#ef5350;fill:#ef5350}"
    ".bv-lab{font-size:15px;font-weight:700}.bv-name{fill:#c3cad6;font-size:13px;font-weight:400}.bv-now{fill:#0b0f17;font-size:15px;font-weight:700;text-anchor:middle}"
    ".bv-card h3{margin:14px 0 6px;font-size:.95rem}.bv-list{list-style:none;margin:0;padding:0;display:grid;gap:7px}"
    ".bv-list li{padding:8px 11px;border-left:4px solid;border-radius:6px;background:#0b0f17;line-height:1.45;font-size:.95rem}"
    ".bv-list .bv-pu{border-color:#3ddc97}.bv-list .bv-pd{border-color:#ff6b6b}.bv-list .bv-done{border-color:#566072;color:var(--text-soft)}"
    ".bv-lv{display:table;width:100%;min-width:0;border-collapse:collapse;font-size:.9rem}.bv-lv td{padding:5px 6px;border-bottom:1px solid #1d2430;vertical-align:top;text-align:left}"
    ".bv-lv td:first-child{font-family:var(--font-mono);font-weight:700;white-space:nowrap}"
)
STYLE = CSS + EXTRA_CSS + PAGE_CSS


def csp() -> str:
    """Plain HTML and inline SVG, no script; only this page's own style block."""
    digest = base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode()
    return (f"default-src 'none'; style-src 'sha256-{digest}'; script-src 'none'; connect-src 'none'; img-src 'self' data:; "
            "font-src 'none'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def _stamp(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, BERLIN).strftime("%d.%m. %H:%M") if ts else "–"


def _lean_word(lean: str | None, t: Any, weak: bool = False) -> str:
    if weak and lean in ("up", "down"):
        return t("Leicht hoch (Long), schwach", "Slightly up (long), weak") if lean == "up" else t("Leicht runter (Short), schwach", "Slightly down (short), weak")
    return {"up": t("Eher hoch (Long)", "Leaning up (long)"), "down": t("Eher runter (Short)", "Leaning down (short)")}.get(lean or "", t("Keine klare Richtung", "No clear direction"))


def _card(kind: str, view: Mapping[str, Any], when: str, warn: str, pic: str, price: float, t: Any) -> str:
    rows = []
    for p in sorted(view["paths"], key=lambda p: _done(p, price)):
        if not p["text"]:
            continue  # a member's version carries no words of the outside view
        done = _done(p, price)
        tag = t("Ziel schon erreicht: ", "Target already reached: ") if done else ""
        if kind == "other" and not p["target"] and _crossed(p, price):
            tag = t("Kurs ist jetzt über dieser Marke: ", "Price is above this level now: ") if p["side"] == "up" else t("Kurs ist jetzt unter dieser Marke: ", "Price is below this level now: ")
        rows.append(f"<li class='{'bv-done' if done else 'bv-pu' if p['side'] == 'up' else 'bv-pd'}'>{tag}{_safe(p['text'])}</li>")
    levels = "".join(f"<tr><td>{md._k(x['price'])}</td><td>{_safe(x['note'])}</td></tr>" for x in sorted(view["levels"], key=lambda x: -x["price"]))
    return (f"<article class='bv-card bv-card--{kind}'><div class='bv-head'><h2>{_safe(view['name'])}</h2>"
            f"<span class='bv-lean bv-lean--{_safe(view['lean'] or 'mixed')}'>{_lean_word(view['lean'], t, bool(view.get('weak')))}</span></div>"
            + (f"<p class='bv-untested'>{_safe(md.UNTESTED[t('de', 'en')])}</p>" if kind == "tim" else "") +
            f"<p class='bv-soft'>{_safe(when)}</p><p class='bv-text'>{_safe(view['text'])}</p>"
            + (f"<p class='bv-warn'>{_safe(warn)}</p>" if warn else "") + pic
            + (f"<h3>{t('Wenn-Dann', 'If-then')}</h3><ul class='bv-list'>{''.join(rows)}</ul>" if rows else "")
            + (f"<h3>{t('Marken', 'Levels')}</h3><table class='bv-lv'><tbody>{levels}</tbody></table>" if levels else "") + "</article>")


def page(desk: Mapping[str, Any] | None, other: Mapping[str, Any] | None, lang: str, now: float | None = None, named: bool = True) -> str:
    """The Bitcoin category: one line that compares, then the two views, each with its own picture, plan and levels."""
    from src.dashboard import basis_view, market_stand
    from src.dashboard.public_en import READING_DISCLAIMER, _old_note, shell

    de, now = lang == "de", now or time.time()
    t = (lambda d, e: d) if de else (lambda d, e: e)
    title = t("Bitcoin-Analyse", "Bitcoin analysis")
    bar = "<div class='bv-bar'>" + "".join(f"<a href='/bitcoin?lang={code}'" + (" aria-current='page'" if (code == "de") == de else "") + f">{label}</a>"
                                           for code, label in (("en", "English"), ("de", "Deutsch"))) + "</div>"
    tim = tim_view(desk, lang)
    if not desk or not tim or not desk.get("candles"):
        body = f"<section class='cc-section'>{bar}<h1>{title}</h1><p>" + t("Die Rechnung läuft noch, bitte in einer Minute neu laden.",
                                                                        "The read is being computed, please reload in a minute.") + "</p></section>"
        return shell(title, "/bitcoin", body, extra_css=PAGE_CSS, disclaimer=READING_DISCLAIMER)
    price, candles = desk["price"], desk["candles"]
    voice = None
    if other:
        # Members get direction and levels only, no name and no sentence a person wrote (rule of the group view, 26.12.2026).
        voice = {**other, "name": (other["name"] if named else "") or t("Zweite Sicht", "Second view"),
                 "text": other["text"][lang] if named else t("Hier stehen nur Richtung und Marken.", "Only direction and levels are shown here."),
                 "paths": [{**p, "text": p["text"][lang] if named else ""} for p in other["paths"]],
                 "levels": [{"price": x["price"], "label": KINDS[x["kind"]][0 if de else 1],
                             "note": KINDS[x["kind"]][0 if de else 1] + (": " + x["note"][lang] if named and x["note"][lang] else "")} for x in other["levels"]]}
    words = (t("Wenn-Dann", "If-then"), t("Ziel", "Target"))
    span = scale(candles, price, (tim, voice))
    made = datetime.fromisoformat(str(desk["generated_at"])).timestamp()
    cards = [_card("tim", tim, t(f"Eigene Regeln, gerechnet {_stamp(made)}", f"Own rules, computed {_stamp(made)}"), "",
                   picture(candles, price, tim, span, t("TIMs Sicht im 1h-Chart", "TIM's view on the 1h chart"), words), price, t)]
    compare = ""
    if voice:
        last, warn = voice["last"], ""
        # a post inside the running hour is compared with that hour's open: its close is the price of right now
        then = next((c[1] if i == 0 else c[4] for i, c in enumerate(reversed(candles)) if last and c[0] <= last), None)
        moved = (price / then - 1) * 100 if then else None
        if last and now - last > OLD_AFTER_H * 3600:
            warn = t("Letzter Beitrag ist älter als ein Tag. Diese Sicht kann überholt sein.", "The last post is more than a day old. This view may be out of date.")
        elif moved is not None and abs(moved) >= MOVED_PCT:
            warn = t(f"Seit dem letzten Beitrag hat sich der Kurs um {moved:+.1f} % bewegt. Diese Sicht kann überholt sein.",
                     f"Price has moved {moved:+.1f}% since the last post. This view may be out of date.")
        cards.append(_card("other", voice, t(f"Aus eigenen Beiträgen zusammengefasst, letzter Beitrag {_stamp(last)}", f"Summed up from own posts, last post {_stamp(last)}"),
                           warn, picture(candles, price, voice, span, t("Zweite Sicht im 1h-Chart", "Second view on the 1h chart"), words), price, t))
        sides = {tim["lean"], voice["lean"]}
        compare = (t("Beide sehen gerade dieselbe Richtung.", "Both point the same way right now.") if len(sides) == 1 and sides <= {"up", "down"} else
                   t("Die beiden Sichten widersprechen sich gerade.", "The two views disagree right now.") if sides == {"up", "down"} else
                   t("Mindestens eine der beiden Sichten hat gerade keine klare Richtung.", "At least one of the two views has no clear direction right now."))
    else:
        cards.append("<article class='bv-card bv-card--other'><p class='bv-text'>" + t("Die zweite Sicht ist gerade nicht verfügbar.", "The second view is not available right now.") + "</p></article>")
    body = (_old_note(md.stale_since(desk, now), 0, de) + f"<section class='cc-section'>{bar}<div class='bv-top'><h1>{title}</h1><span class='bv-px'>{md._k(price)}</span>"
            f"<p class='bv-soft'>{t('Zwei getrennte Sichten, gleicher Chart, gleiche Preisskala', 'Two separate views, same chart, same price scale')} · {_stamp(made)} Berlin</p></div>"
            + market_stand.line(desk, lang, now, t("TIMs Stand beim Laden dieser Seite, gleich wie auf Markt-Read und unter dem Chart. Die zweite Sicht ist davon getrennt.",
                                                    "TIM's stand when this page was loaded, the same as on Market read and under the chart. The second view is separate from it."))
            + "<div id='tc-basis' data-fresh>" + basis_view.block(lang, now=now) + "</div>"
            + (f"<p class='bv-cmp'>{compare}</p>" if compare else "") + f"<div class='bv-two'>{''.join(cards)}</div></section>")
    return shell(title, "/bitcoin", body, extra_css=PAGE_CSS, disclaimer=READING_DISCLAIMER)
