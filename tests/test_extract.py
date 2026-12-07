"""Tests for PDF text extraction, language detection and sectioning. Offline: committed fixtures."""
from __future__ import annotations

from pathlib import Path

import pytest

from smeargle.extract import (
    detect_language,
    extract_pdf_text,
    split_decision,
    split_guideline,
)

FIX = Path(__file__).parent / "fixtures"


def pdf_text(name: str) -> str:
    return extract_pdf_text((FIX / name).read_bytes())


@pytest.mark.parametrize(
    "name,word",
    [
        ("entscheid_de.pdf", "Sachverhalt"),
        ("entscheid_fr.pdf", "Faits"),
        ("entscheid_it.pdf", "Fatti"),
        ("richtlinien_marken_2026_auszug.pdf", "Richtlinien"),
    ],
)
def test_extract_text_from_fixture_pdfs(name, word):
    text = pdf_text(name)
    assert text.strip()
    assert word in text


def test_no_text_pdf_returns_empty():
    assert extract_pdf_text((FIX / "artificial_empty.pdf").read_bytes()) == ""


def test_corrupt_bytes_return_empty():
    assert extract_pdf_text(b"not a pdf at all") == ""
    assert extract_pdf_text(b"") == ""


@pytest.mark.parametrize(
    "name,lang",
    [("entscheid_de.pdf", "de"), ("entscheid_fr.pdf", "fr"), ("entscheid_it.pdf", "it")],
)
def test_detect_language_on_fixtures(name, lang):
    assert detect_language(pdf_text(name)) == lang


def test_detect_language_short_or_empty_is_unknown():
    assert detect_language("") == "unknown"
    assert detect_language("   \n ") == "unknown"
    assert detect_language("Ja") == "unknown"


def test_detect_language_other_language_is_unknown():
    text = "This is a perfectly ordinary English sentence about trademark law and cancellation."
    assert detect_language(text) == "unknown"


@pytest.mark.parametrize(
    "name,lang,start",
    [
        ("entscheid_de.pdf", "de", "Aus diesen Gr"),
        ("entscheid_fr.pdf", "fr", "Pour ces motifs"),
        ("entscheid_it.pdf", "it", "Per questi motivi"),
    ],
)
def test_split_decision_finds_dispositiv_in_each_language(name, lang, start):
    text = pdf_text(name)
    sections = split_decision(text, lang)
    kinds = [s.kind for s in sections]
    assert "sachverhalt" in kinds
    assert "erwaegungen" in kinds
    assert kinds.count("dispositiv") == 1
    disp = next(s for s in sections if s.kind == "dispositiv")
    assert disp.text.lstrip().startswith(start)
    assert "Rechtsmittelbelehrung" in disp.text or "Voies de droit" in disp.text or "rimedi" in disp.text
    assert [s.ordinal for s in sections] == list(range(len(sections)))
    # nothing lost, order preserved
    assert "".join(s.text for s in sections) == text


def test_split_decision_without_headings_returns_single_other_section():
    text = "Dies ist ein freier Text ohne jede Gliederung.\nZweite Zeile."
    sections = split_decision(text, "de")
    assert len(sections) == 1
    assert sections[0].kind == "other"
    assert text in sections[0].text


def test_split_decision_empty_text():
    assert split_decision("", "de") == []


def test_split_decision_unknown_language_still_works():
    text = "I. Sachverhalt\nA\nII. Erwägungen\nB\nAus diesen Gründen wird verfügt:\nC\n"
    kinds = [s.kind for s in split_decision(text, "unknown")]
    assert kinds == ["sachverhalt", "erwaegungen", "dispositiv"]


BODY = " Dieser Abschnitt enthält genügend Fliesstext, damit er nicht verschmolzen wird.\n"
GUIDE = (
    "Richtlinien\n"
    "1. Einleitung\nText eins." + BODY
    + "2. Rechtsgrundlagen\nText zwei, Jahr\n2018 wurde etwas geändert." + BODY
    + "2.1 Verfahren zur Eintragung\nText drei." + BODY
    + "3.1.3.1 Aktivlegitimation\nText vier." + BODY
)


def test_split_guideline_keeps_heading_text():
    sections = split_guideline(GUIDE)
    headings = [s.heading for s in sections]
    assert headings == [
        None,
        "1. Einleitung",
        "2. Rechtsgrundlagen",
        "2.1 Verfahren zur Eintragung",
        "3.1.3.1 Aktivlegitimation",
    ]
    assert sections[0].kind == "other"
    for s in sections[1:]:
        assert s.text.startswith(s.heading)
    assert "2018 wurde etwas" in sections[2].text
    assert "".join(s.text for s in sections) == GUIDE


def test_split_guideline_toc_lines_are_not_headings():
    text = (
        "Inhalt\n1. Einleitung 20\n2. Rechtsgrundlagen 20\n2.1 Verfahren ........ 21\n"
        "5.6 Register- und Akteneinsicht 40\n"
        "1. Einleitung\nText." + BODY
    )
    sections = split_guideline(text)
    assert [s.heading for s in sections] == [None, "1. Einleitung"]
    assert "".join(s.text for s in sections) == text


def test_split_guideline_isolated_toc_line_is_not_heading():
    text = "Vorwort" + BODY + "7.3 Verfahrenskosten 50\n" + "1. Einleitung\nText." + BODY
    assert [s.heading for s in split_guideline(text)] == [None, "1. Einleitung"]


def test_split_guideline_list_items_and_years_are_not_headings():
    text = (
        "1. Einleitung\nText." + BODY
        + "1. Der Antrag muss schriftlich erfolgen.\n"
        + "2018. Das Jahr war gut.\n"
        + "2018 Das Jahr\n"
        + "Weiterer Text." + BODY
    )
    sections = split_guideline(text)
    assert [s.heading for s in sections] == ["1. Einleitung"]
    assert "".join(s.text for s in sections) == text


def test_split_guideline_wrapped_title_joined():
    text = (
        "Vorwort" + BODY
        + "5.7.1.1.3 Widerspruchsverfahren und Löschungsverfahren wegen\nNichtgebrauchs\nText." + BODY
    )
    sections = split_guideline(text)
    assert sections[1].heading == "5.7.1.1.3 Widerspruchsverfahren und Löschungsverfahren wegen Nichtgebrauchs"
    assert "".join(s.text for s in sections) == text


def test_split_guideline_short_sections_merged_without_loss():
    text = "Vorwort" + BODY + "1. Kurz\nx\n2. Lang\nText." + BODY
    sections = split_guideline(text)
    assert [s.heading for s in sections] == [None, "2. Lang"]
    assert "1. Kurz" in sections[0].text
    assert "".join(s.text for s in sections) == text


def test_split_decision_explicit_erwaegungen_heading_is_whole_line_only():
    text = "I. Sachverhalt\nA, pris en compte dans les\nconsiderants suivants.\nII. Examen\nB\n"
    secs = split_decision(text, "fr")
    assert [s.kind for s in secs] == ["sachverhalt", "erwaegungen"]
    assert secs[1].heading == "II. Examen"


def test_split_decision_long_phrase_line_in_reasoning_is_not_dispositiv():
    text = (
        "I. Sachverhalt\nA\nII. Erwägungen\n"
        "Aus diesen Gründen ergibt sich, dass die Marke nicht gebraucht wurde und weiter.\nX\n"
    )
    assert "dispositiv" not in [s.kind for s in split_decision(text, "de")]


@pytest.mark.parametrize("name,lang", [
    ("entscheid_de.pdf", "de"), ("entscheid_fr.pdf", "fr"), ("entscheid_it.pdf", "it"),
])
def test_split_decision_erwaegungen_starts_at_second_roman_heading(name, lang):
    sections = split_decision(pdf_text(name), lang)
    erw = next(s for s in sections if s.kind == "erwaegungen")
    sach = next(s for s in sections if s.kind == "sachverhalt")
    assert erw.heading.startswith("II.")
    assert sach.heading.startswith("I.")


def test_split_guideline_without_headings_single_other():
    sections = split_guideline("Nur Fliesstext.")
    assert len(sections) == 1 and sections[0].kind == "other"
    assert split_guideline("") == []


def test_split_guideline_on_toc_fixture_does_not_crash():
    text = pdf_text("richtlinien_marken_2026_auszug.pdf")
    sections = split_guideline(text)
    assert sections
    assert "".join(s.text for s in sections) == text


def test_strip_repeating_lines_and_page_numbers_optional():
    from tests.pdfmaker import make_pdf_pages
    pages = [["Kopfzeile Muster", f"Inhalt {i} eigener Text", f"{i}", "Seite %d von 5" % i] for i in range(1, 6)]
    data = make_pdf_pages(pages)
    plain = extract_pdf_text(data)
    assert "Kopfzeile Muster" in plain and "Seite 2 von 5" in plain
    clean = extract_pdf_text(data, strip_repeating=True)
    assert "Kopfzeile" not in clean and "Seite" not in clean
    assert "Inhalt 3 eigener Text" in clean
    assert not any(l.strip().isdigit() for l in clean.splitlines())


def test_strip_repeating_needs_four_pages():
    from tests.pdfmaker import make_pdf_pages
    data = make_pdf_pages([["Kopfzeile Muster", f"Inhalt {i}"] for i in range(1, 4)])
    assert "Kopfzeile Muster" in extract_pdf_text(data, strip_repeating=True)


# ---- front matter / TOC and running headers (Task 18 follow-up) -------------------------

def _toc(n=12):
    lines = ["Inhalt", "Inhalt 1", "Abkürzungsverzeichnis 16", "Teil 1 – Allgemeiner Teil 20", "1. Einleitung 20"]
    for i in range(n):
        lines.append(f"2.{i + 1} Verfahren zur Eintragung von Marken (vgl. Teil 2) {21 + i}")
        if i % 3 == 0:  # wrapped entry: page number only on the second line
            lines.append(f"5.7.{i + 1} Widerspruchsverfahren und Löschungsverfahren wegen")
            lines.append(f"Nichtgebrauchs {40 + i}")
    return "\n".join(lines) + "\n"


def test_toc_and_cover_are_not_indexed_in_guideline_sections():
    cover = "Richtlinien in Markensachen\n- Allgemeiner Teil\nBern, 1.1.2026\n"
    text = cover + _toc() + "Abkürzungsverzeichnis\nNB Nota bene\n" + GUIDE
    sections = split_guideline(text)
    joined = "".join(s.text for s in sections)
    assert "Bern, 1.1.2026" not in joined and "Seite" not in joined
    assert "Nichtgebrauchs 40" not in joined and "Verfahren zur Eintragung von Marken (vgl. Teil 2) 21" not in joined
    assert [s.heading for s in sections if s.heading] == [
        "1. Einleitung", "2. Rechtsgrundlagen", "2.1 Verfahren zur Eintragung", "3.1.3.1 Aktivlegitimation",
    ]
    assert "Nota bene" in joined  # content after the TOC stays


def test_toc_fixture_followed_by_body_drops_toc():
    toc = pdf_text("richtlinien_marken_2026_auszug.pdf")
    text = toc + "\n" + GUIDE
    sections = split_guideline(text)
    joined = "".join(s.text for s in sections)
    assert joined.strip().startswith("Richtlinien\n1. Einleitung") or "Text eins." in joined
    assert not any(l.strip().endswith(("20", "21")) and l[:1].isdigit() for l in joined.splitlines())
    assert sum(1 for s in sections if s.heading == "1. Einleitung") == 1


def test_few_toc_like_lines_in_body_are_not_dropped():
    text = "Vorwort" + BODY + "Die Gebühr beträgt\n5\nSiehe Art. 12\n" + GUIDE
    assert "".join(s.text for s in split_guideline(text)) == text


def test_toc_only_document_is_kept_as_is():
    text = _toc()
    assert "".join(s.text for s in split_guideline(text)) == text


def _pages_with_headers(n=40):
    """Four parts of 10 pages: each header repeats on 25 % of pages (below the global 30 %)."""
    pages = []
    for i in range(1, n + 1):
        part = f"Teil {(i - 1) // 10 + 1} - Verfahren Nummer {(i - 1) // 10 + 1}"
        pages.append([part, f"Eigener Absatz Nummer {i} zum Thema.", "-"])
    return pages


def test_running_part_headers_and_lone_bullets_stripped():
    from tests.pdfmaker import make_pdf_pages
    clean = extract_pdf_text(make_pdf_pages(_pages_with_headers()), strip_repeating=True)
    assert "Verfahren Nummer" not in clean
    assert not any(l.strip() in ("−", "-", "–") for l in clean.splitlines())
    assert "Eigener Absatz Nummer 27 zum Thema." in clean


def test_legit_repeated_top_lines_are_kept():
    from tests.pdfmaker import make_pdf_pages
    pages = []
    for i in range(1, 41):
        top = "Beispiele:" if i % 8 == 0 else ("Es gilt Folgendes." if i % 8 == 1 else f"Titel {i}")
        pages.append([top, f"Absatz {i} mit eigenem Inhalt."])
    clean = extract_pdf_text(make_pdf_pages(pages), strip_repeating=True)
    assert clean.count("Beispiele:") == 5      # ends with ':'  -> content
    assert clean.count("Es gilt Folgendes.") == 5  # ends with '.' -> content
    assert "Titel 3" in clean


def test_rare_top_line_below_threshold_kept():
    from tests.pdfmaker import make_pdf_pages
    pages = [["Kapitel Eins", "x1"]] * 4 + [[f"Anderes {i}", f"y{i}"] for i in range(30)]
    assert extract_pdf_text(make_pdf_pages(pages), strip_repeating=True).count("Kapitel Eins") == 4
