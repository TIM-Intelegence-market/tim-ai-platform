"""Layout guide on the public view (Uzi 28.11.2026): open without login, English and German, one entry per TIM layout."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path
from urllib.request import Request, urlopen

from src.dashboard.footprint_data import _value_area
from src.dashboard.layout_guide import HIDDEN, LAYOUTS, VP_ROWS, guide_body, value_area
from src.dashboard.public_en import NAV
from tests.test_public_dashboard import server  # noqa: F401 - fixture

CHART_JS = Path(__file__).resolve().parents[1] / "src" / "dashboard" / "assets" / "tim_chart.js"


def _open(url: str):
    with urlopen(Request(url, headers={}), timeout=10) as response:  # no login header at all
        return response.status, dict(response.headers), response.read().decode()


def test_every_tim_layout_has_an_entry():
    block = CHART_JS.read_text().split("const TIM_LAYOUTS = [", 1)[1].split("];", 1)[0]
    in_chart = re.findall(r"id: '(tim:[a-z]+)'", block)
    assert in_chart and [item[0] for item in LAYOUTS] == in_chart
    # The guide leaves out exactly what the menu leaves out: the mixed layouts, those without a part.
    mixed = {re.search(r"'(tim:[a-z]+)'", row).group(1) for row in block.splitlines() if "{ id: '" in row and " part: '" not in row}
    assert "SHOW_MIXED = false;" in CHART_JS.read_text() and mixed == HIDDEN and len(HIDDEN) == 15


def test_guide_is_in_the_menu_next_to_the_chart():
    assert NAV[:2] == (("/chart", "Chart"), ("/guide", "Layout guide"))


def test_guide_is_open_in_both_languages_with_a_matching_csp(server):  # noqa: F811
    _, base = server
    for path, title, word in (("/guide", "Layout guide", "What is a layout?"), ("/guide?lang=de", "Layout-Anleitung", "Was ist ein Layout?")):
        status, headers, body = _open(base + path)
        assert status == 200 and f"<title>{title} · TIM</title>" in body and word in body, path
        style = re.search(r"<style>(.*?)</style>", body, re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        assert f"style-src 'sha256-{digest}'" in headers["Content-Security-Policy"] and "<script" not in body
        assert "href='/guide'" in body and "aria-current='page'>Layout guide" in body
    assert _open(base + "/guide?lang=xx")[0] == 200


def test_german_body_names_both_and_english_stays_english():
    de, en = guide_body("de"), guide_body("en")
    assert "Struktur (Structure)" in de and "Lesen (Read)" not in de and "Kein Layout ist ein Kauf- oder Verkaufssignal" in de
    assert "Structure" in en and "Struktur" not in en and "No layout is a buy or sell signal" in en
    assert en.count("<h3>") == de.count("<h3>") == len(LAYOUTS) - len(HIDDEN)
    assert "Volume Profile (Volume profile)" not in de


def test_volume_profile_section_matches_the_rule_of_the_chart():
    poc, vah, val, added = value_area(VP_ROWS)
    assert (poc, vah, val, added) == (106, 108, 103, [105, 107, 104, 103, 108])
    volumes = dict(VP_ROWS)
    assert sum(volumes.values()) == 1000 and sum(volumes[p] for p in range(val, vah + 1)) == 770
    assert value_area(((3, 20), (2, 50), (1, 20)))[3] == [3]  # equal neighbours: the upper one, like tim_chart.js
    low_to_high = [float(volume) for _, volume in reversed(VP_ROWS)]  # the rule TIM really uses for its day profiles
    assert _value_area(dict(enumerate(low_to_high)), low_to_high.index(190.0)) == (3, 8)
    for lang, word in (("en", "Not a buy or sell signal"), ("de", "Kein Kauf- oder Verkaufssignal")):
        body = guide_body(lang)
        assert body.count("id='volume-profile'") == 1 and word in body and "<svg" in body and "style=" not in body
