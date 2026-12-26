"""Group view for /group (Uzi 16.12.2026): read only what the local job wrote, refuse anything else."""

import json

from src.dashboard import group_view, public_en


def _view(**extra):
    return {"built": 1797360000, "every_h": 3, "mood": "down", "messages": 412, "source": "model",
            "summary": {"de": "Die Gruppe ist vorsichtig.", "en": "The group is careful."},
            "themes": {"de": ["Bärenmarkt hält", "Kleine Coins shorten"], "en": ["Bear market holds"]},
            "coins": [{"coin": "BTC", "interest": 9.6, "lean": "down", "who": "Autor A", "note": {"de": "Short am Band."},
                       "last": "2026-12-15T19:38+01:00"}],
            "voices": [{"name": "Autor A", "lean": "mixed", "note": {"en": "Waits for a retest."}, "last": "2026-12-15T19:00+01:00"}],
            **extra}


def write_view(path, view=None):
    path.mkdir(parents=True, exist_ok=True)
    (path / "view.json").write_text(json.dumps(view or _view()))
    return path


def test_load_keeps_valid_entries_and_drops_bad_ones(tmp_path):
    bad_coins = [{"coin": "evil<"}, "x", {"coin": "ETH", "lean": "sideways", "interest": 99}]
    view = group_view.load(write_view(tmp_path, _view(coins=[*_view()["coins"], *bad_coins], voices=[{"name": " "}, "y"],
                                                      mood="moon", source="other", messages=True)))
    assert [c["coin"] for c in view["coins"]] == ["BTC", "ETH"]
    assert view["coins"][0]["interest"] == 10 and view["coins"][1]["interest"] == 10 and view["coins"][1]["lean"] is None
    assert view["voices"] == [] and view["mood"] is None and view["source"] is None and view["messages"] is None


def test_missing_language_falls_back_to_the_other(tmp_path):
    view = group_view.load(write_view(tmp_path))
    assert view["coins"][0]["note"]["en"] == "Short am Band." and view["voices"][0]["note"]["de"] == "Waits for a retest."
    assert view["themes"]["en"] == ["Bear market holds"]


def test_missing_broken_or_huge_view_is_empty(tmp_path):
    assert group_view.load(tmp_path)["built"] is None
    (tmp_path / "view.json").write_text("{nope")
    assert group_view.load(tmp_path)["coins"] == []
    (tmp_path / "view.json").write_text(json.dumps([1, 2]))
    assert group_view.load(tmp_path)["voices"] == []
    (tmp_path / "view.json").write_text(" " * (group_view.MAX_VIEW_BYTES + 1))
    assert group_view.load(tmp_path)["built"] is None


def test_page_escapes_text_and_shows_an_empty_state(tmp_path):
    view = group_view.load(write_view(tmp_path, _view(summary={"de": "<script>x</script>"}, title={"de": "Meine Gruppe"})))
    page = public_en.group_page(view, "de", owner=True)
    assert "<script>x" not in page and "&lt;script&gt;" in page and "Meine Gruppe" in page and "Eher bärisch" in page
    assert "Gemischt" in page and "Interesse 10/10" in page
    empty = public_en.group_page(group_view.load(tmp_path / "none"), "en")
    assert "No summary prepared right now." in empty


def test_extra_sections_are_kept_escaped_and_bounded(tmp_path):
    good = {"title": {"de": "Autor A zu BTC"}, "lean": "down", "text": {"de": "Eher abwärts <b>"},
            "items_title": {"de": "Level"}, "items": {"de": ["43.700 Zone", " ", 5]}, "more": {"de": ["Unter 43.700: 40k"]},
            "last": "2026-12-16T20:52+01:00"}
    sections = [good, {"title": "x"}, {"title": {"de": ""}}, "y", *[good] * 6]
    view = group_view.load(write_view(tmp_path, _view(sections=sections)))
    assert len(view["sections"]) == 1  # only the first four are looked at, three of those are bad
    assert len(group_view.load(write_view(tmp_path, _view(sections=[good] * 6)))["sections"]) == 4
    first = view["sections"][0]
    assert first["items"]["en"] == ["43.700 Zone"] and first["title"]["en"] == "Autor A zu BTC" and first["lean"] == "down"
    page = public_en.group_page(view, "de", owner=True)
    assert "Autor A zu BTC" in page and "Eher abwärts &lt;b&gt;" in page and "<li>Unter 43.700: 40k</li>" in page
    assert "<b>" not in page.split("Eher abwärts")[1][:20]


def test_view_without_sections_still_renders(tmp_path):
    view = group_view.load(write_view(tmp_path))
    assert view["sections"] == [] and "Autor A" in public_en.group_page(view, "en", owner=True)


def test_a_member_sees_no_name_and_no_group_text(tmp_path):
    """Uzi 26.12.2026 "gruppe privat": names and what people wrote (who bought how much) are for the owner only."""
    section = {"title": {"de": "Autor A zu BTC"}, "text": {"de": "bought 10k LIT at $2"}, "items": {"de": ["Marke von Autor A"]},
               "more": {"de": ["Mehr von Autor A"]}}
    view = group_view.load(write_view(tmp_path, _view(sections=[section], title={"de": "Geheime Gruppe", "en": "Secret group"})))
    for lang in ("de", "en"):
        page = public_en.group_page(view, lang)
        for private in ("Autor A", "Short am Band", "Waits for a retest", "vorsichtig", "careful", "Bärenmarkt", "Bear market", "10k LIT", "Geheime Gruppe", "Secret group", "Stimmen", "voices"):
            assert private not in page, private
        assert "BTC" in page and ("Interesse 10/10" in page or "Interest 10/10" in page)
    assert "sieht nur der Betreiber" in public_en.group_page(view, "de") and "Eher bärisch" in public_en.group_page(view, "de")
    full = public_en.group_page(view, "de", owner=True)
    assert "Autor A" in full and "10k LIT" in full and "Geheime Gruppe" in full and "wichtigsten Stimmen" in full and "sieht nur der Betreiber" not in full


def test_an_old_group_view_says_so():
    import time

    from src.dashboard import group_view, public_en

    view = {**group_view.EMPTY, "every_h": 2.0, "built": time.time()}
    assert "out of date" not in public_en.group_page(view, "en")
    assert "out of date" in public_en.group_page({**view, "built": time.time() - 5 * 3600}, "en")
