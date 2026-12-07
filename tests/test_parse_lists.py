"""Tests for the cancellation list parser. Offline: uses the committed fixture."""
from __future__ import annotations

from pathlib import Path

import pytest

from smeargle.parse_lists import ListEntry, dedupe_entries, parse_loeschung_list

FIXTURE = Path(__file__).parent / "fixtures" / "loeschungsliste_de.html"
BASE = "https://www.ige.ch/de/etwas-schuetzen/marken/liste"


@pytest.fixture(scope="module")
def entries() -> list[ListEntry]:
    return parse_loeschung_list(FIXTURE.read_text(encoding="utf-8"), BASE)


def by_number(entries, number):
    return [e for e in entries if e.number == number]


def test_parses_known_entries(entries):
    e = by_number(entries, "104699")[0]
    assert e.date == "03.02.2026"
    assert e.url == (
        "https://www.ige.ch/fileadmin/user_upload/schuetzen/marken/d/loeschungsverfahren/"
        "Decision_n___104699_03.02.2026_Francais.pdf"
    )
    e = by_number(entries, "102516")[0]
    assert e.date == "07.09.2022"
    assert e.url.startswith("https://www.ige.ch/fileadmin/")
    e = by_number(entries, "104347")[0]
    assert e.date == "15.04.2026"
    assert e.url.endswith("Entscheid_Nr._104347_15.04.2026_Deutsch.pdf")
    assert len(entries) > 150


def test_no_download_or_non_decision_links(entries):
    assert all("eID=" not in e.url and e.url.lower().endswith(".pdf") for e in entries)
    assert all("/loeschungsverfahren/" in e.url for e in entries)
    assert len({(e.number, e.url) for e in entries}) == len(entries)


def test_language_label_from_link_text(entries):
    assert by_number(entries, "104712")[0].language_label == "Deutsch"
    assert by_number(entries, "104699")[0].language_label == "Français"
    assert by_number(entries, "102860")[0].language_label == "Italiano"


def test_rechtskraft_marker_detected(entries):
    assert by_number(entries, "100003")[0].rechtskraft == "nicht_rechtskraeftig"  # anchor text
    assert by_number(entries, "103118")[0].rechtskraft == "nicht_rechtskraeftig"  # sibling text FR
    assert by_number(entries, "102860")[0].rechtskraft == "nicht_rechtskraeftig"  # IT
    assert by_number(entries, "104712")[0].rechtskraft is None
    assert by_number(entries, "104699")[0].rechtskraft is None


def test_sibling_marker_does_not_leak_to_next_entry():
    html = (
        '<p><a class="download" href="/x/loeschungsverfahren/a.pdf">Entscheid Nr. 100001 01.01.2020 Deutsch</a>'
        " (noch nicht rechtskräftig)</p>"
        '<p><a class="download" href="/x/loeschungsverfahren/b.pdf">Entscheid Nr. 100002 02.01.2020 Deutsch</a></p>'
    )
    r = parse_loeschung_list(html, "https://h.ch/")
    assert [e.rechtskraft for e in r] == ["nicht_rechtskraeftig", None]


def test_dedupe_keeps_latest_date():
    a = ListEntry("104712", "29.01.2026", "Deutsch", "https://h/a.pdf", None)
    b = ListEntry("104712", "09.04.2026", "Deutsch", "https://h/b.pdf", None)
    assert dedupe_entries([a, b]) == [b]
    assert dedupe_entries([b, a]) == [b]


def test_dedupe_compares_dates_not_strings():
    old = ListEntry("1", "25.10.2021", None, "https://h/o.pdf", None)
    new = ListEntry("1", "21.07.2022", None, "https://h/n.pdf", None)
    other = ListEntry("2", None, None, "https://h/x.pdf", None)
    assert dedupe_entries([new, old, other]) == [new, other]
    undated = ListEntry("1", None, None, "https://h/u.pdf", None)
    assert dedupe_entries([undated, old]) == [old]


def test_dedupe_on_fixture(entries):
    d = dedupe_entries(entries)
    numbers = [e.number for e in d]
    assert len(numbers) == len(set(numbers))
    assert by_number(d, "104712")[0].date == "09.04.2026"
    assert by_number(d, "101173")[0].date == "21.07.2022"


@pytest.mark.parametrize("html", ["", "   ", "<<<>>>garbage", "<html><body><a href='/x'>y</a></body></html>"])
def test_empty_or_garbage_html_returns_empty(html):
    assert parse_loeschung_list(html, "https://h.ch/") == []


@pytest.mark.parametrize(
    "first,second",
    [("105168", "105169"), ("103090", "103091"), ("100099", "100102")],
)
def test_multi_number_pdf_emits_one_entry_per_number(entries, first, second):
    a, b = by_number(entries, first), by_number(entries, second)
    assert len(a) == 1 and len(b) == 1
    assert (a[0].url, a[0].date, a[0].rechtskraft) == (b[0].url, b[0].date, b[0].rechtskraft)


def test_multi_number_rechtskraft_shared(entries):
    assert by_number(entries, "100102")[0].rechtskraft == "nicht_rechtskraeftig"


def test_href_filename_number_wins_over_text_and_title():
    html = (
        '<p><a class="download" href="/x/loeschungsverfahren/Loe_Entscheid_Nr._102530_05.10.2022_Franzoesisch_.pdf"'
        ' title="Décision n° 102529 05.10.2022 Français">10252 05.10.2022 Français</a></p>'
    )
    r = parse_loeschung_list(html, "https://h.ch/")
    assert [e.number for e in r] == ["102530"]


def test_same_pdf_twice_collapses(entries):
    assert len(by_number(entries, "102530")) == 1
    assert by_number(entries, "102529") == []
