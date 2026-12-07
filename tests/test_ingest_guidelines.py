import time
from pathlib import Path

import httpx
import pytest

from smeargle.extract import extract_pdf_text, split_guideline, repair_hyphenation
from smeargle.fetch import RobotsDisallowed
from smeargle.ingest import (
    GUIDELINE_SOURCES, GuidelineSource, ingest_guidelines, validate_guideline_sources,
)
from smeargle.store import Store
from tests.pdfmaker import make_pdf, make_pdf_pages

FIX = Path(__file__).parent / "fixtures"
EMPTY = (FIX / "artificial_empty.pdf").read_bytes()
MARKEN_PDF = (FIX / "richtlinien_marken_2026_auszug.pdf").read_bytes()
MARKEN = next(s for s in GUIDELINE_SOURCES if s.area == "marken")


BODY = [
    "Richtlinien Muster",
    "1. Allgemeines",
    "Dieser Abschnitt beschreibt die allgemeinen Grundsaetze der Pruefung von Gesuchen im Detail.",
    "1.1 Zustaendigkeit der Behoerde",
    "Die Behoerde ist fuer saemtliche Verfahren nach diesen Richtlinien ausschliesslich zustaendig.",
]
V1 = make_pdf(BODY)
V2 = make_pdf(BODY + ["1.2 Neue Regel", "Diese neue Regel gilt ab sofort fuer alle Verfahren ohne Ausnahme."])


class FakeClient:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        v = self.pages[url]
        if isinstance(v, Exception):
            raise v
        status, content = v
        return httpx.Response(status, content=content)


def only(client_pages, monkeypatch, sources):
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", sources)
    return FakeClient(client_pages)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def one_source(monkeypatch):
    src = [GuidelineSource(area="marken", url="https://x.test/m.pdf")]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", src)
    return src[0]


def test_sources_are_german_with_documented_urls():
    assert {s.area for s in GUIDELINE_SOURCES} == {"marken", "patente", "designs"}
    assert GUIDELINE_SOURCES
    for s in GUIDELINE_SOURCES:
        assert s.language == "de" and s.url.startswith("https://www.ige.ch/") and s.part >= 1
    assert MARKEN.url.endswith("/richtlinien_marken/Richtlinien_Marken_D_2026.pdf")


def test_guideline_sections_have_area_and_language(store, one_source):
    c = FakeClient({one_source.url: (200, MARKEN_PDF)})
    rep = ingest_guidelines(c, store)
    assert (rep.new, rep.errors) == (1, [])
    d = store.get_document("richtlinie-marken-1")
    assert (d.kind, d.type, d.area, d.language, d.status) == ("guideline", None, "marken", "de", "ok")
    assert d.source_url == one_source.url
    expected = split_guideline(extract_pdf_text(MARKEN_PDF, strip_repeating=True))
    assert len(expected) > 1 and store.count_sections("richtlinie-marken-1") == len(expected)
    hits = store.search("Richtlinien", area="marken", kinds=["guideline"])
    assert hits and all(h.doc_id == "richtlinie-marken-1" for h in hits)
    assert store.search("Richtlinien", area="patente") == []


def test_heading_text_is_preserved(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    hits = store.search("Zustaendigkeit", area="marken")
    assert hits and "1.1 Zustaendigkeit der Behoerde" in hits[0].snippet.replace("[", "").replace("]", "")
    assert store.count_sections("richtlinie-marken-1") == len(split_guideline(extract_pdf_text(V1)))


def test_unchanged_guideline_not_new_version(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    rep = ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 0, 1)
    assert store.count_versions("richtlinie-marken-1") == 0


def test_changed_guideline_keeps_old_version(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    rep = ingest_guidelines(FakeClient({one_source.url: (200, V2)}), store)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 1, 0)
    assert store.count_versions("richtlinie-marken-1") == 1
    assert "Neue Regel" in store.get_raw_text("richtlinie-marken-1")
    assert store.search("Neue Regel", area="marken")


def test_pdf_without_textlayer_is_flagged(store, one_source):
    rep = ingest_guidelines(FakeClient({one_source.url: (200, EMPTY)}), store)
    assert (rep.new, rep.no_text, rep.errors) == (1, 1, [])
    d = store.get_document("richtlinie-marken-1")
    assert d.status == "no_text" and d.language == "de"
    assert store.count_sections("richtlinie-marken-1") == 0
    assert store.search("Richtlinien") == []


@pytest.mark.parametrize("bad", [EMPTY, b"<html>error</html>"])
def test_empty_response_never_overwrites_existing_text(store, one_source, bad):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    before = store.get_raw_text("richtlinie-marken-1")
    rep = ingest_guidelines(FakeClient({one_source.url: (200, bad)}), store)
    assert rep.errors and rep.changed == 0 and rep.no_text == 0
    assert store.get_raw_text("richtlinie-marken-1") == before
    assert store.get_document("richtlinie-marken-1").status == "ok"
    assert store.count_versions("richtlinie-marken-1") == 0
    assert store.count_sections("richtlinie-marken-1") > 0


def test_one_failing_source_does_not_abort_others(store, monkeypatch):
    srcs = [
        GuidelineSource(area="marken", url="https://x.test/a.pdf"),
        GuidelineSource(area="patente", url="https://x.test/b.pdf", part=1),
        GuidelineSource(area="patente", url="https://x.test/c.pdf", part=2),
        GuidelineSource(area="designs", url="https://x.test/d.pdf"),
        GuidelineSource(area="designs", url="https://x.test/e.pdf", part=2),
    ]
    pages = {
        "https://x.test/a.pdf": (404, b""),
        "https://x.test/b.pdf": RobotsDisallowed("x"),
        "https://x.test/c.pdf": (200, V1),
        "https://x.test/d.pdf": RuntimeError("boom"),
        "https://x.test/e.pdf": (200, V2),
    }
    c = only(pages, monkeypatch, srcs)
    rep = ingest_guidelines(c, store)
    assert rep.new == 2 and len(rep.errors) == 3
    assert store.get_document("richtlinie-patente-2") and store.get_document("richtlinie-designs-2")
    assert store.get_document("richtlinie-marken-1") is None


def test_first_ingestion_is_not_news_but_change_is(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    assert store.has_baseline("guideline:marken")
    assert store.updates_since("2000-01-01") == []
    time.sleep(0.01)  # store timestamps have ms resolution; baseline compares with <=
    ingest_guidelines(FakeClient({one_source.url: (200, V2)}), store)
    assert [d.id for d in store.updates_since("2000-01-01")] == ["richtlinie-marken-1"]


def test_new_area_after_baseline_is_news_per_area(store, monkeypatch):
    a = GuidelineSource(area="marken", url="https://x.test/a.pdf")
    b = GuidelineSource(area="patente", url="https://x.test/b.pdf")
    pages = {a.url: (200, V1), b.url: (200, V2)}
    c = only(pages, monkeypatch, [a])
    ingest_guidelines(c, store)
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", [a, b])
    ingest_guidelines(FakeClient(pages), store)
    assert [d.id for d in store.updates_since("2000-01-01")] == []  # patente is its own first run
    assert store.has_baseline("guideline:patente")


def test_failed_first_run_sets_no_baseline(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (500, b"")}), store)
    assert not store.has_baseline("guideline:marken")


def test_multipart_areas_share_one_baseline_run(store, monkeypatch):
    srcs = [GuidelineSource(area="patente", url=f"https://x.test/{n}.pdf", part=n) for n in (1, 2)]
    c = only({s.url: (200, V1 if s.part == 1 else V2) for s in srcs}, monkeypatch, srcs)
    rep = ingest_guidelines(c, store)
    assert rep.new == 2
    assert store.updates_since("2000-01-01") == []


def test_hidden_stays_hidden_after_reingest(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, V1)}), store)
    store.set_hidden("richtlinie-marken-1", True)
    ingest_guidelines(FakeClient({one_source.url: (200, V2)}), store)
    assert store.get_document("richtlinie-marken-1") is None
    assert store.get_document("richtlinie-marken-1", include_hidden=True) is not None


def test_sources_ruling_urls_and_titles():
    by = {s.area: s for s in GUIDELINE_SOURCES}
    assert by["patente"].url.endswith("/patente/d/richtlinien_patente/Patentrichtlinien_Teile_1-4_DE.pdf")
    assert by["designs"].url.endswith("/designs/d/Designrichtlinien_Teile_1-3_DE.pdf")
    assert by["patente"].title == "Richtlinien Patente (Teile 1\u20134)"
    assert by["designs"].title == "Richtlinien Designs (Teile 1\u20133)"
    assert by["marken"].title == "Richtlinien in Markensachen"
    assert (by["marken"].edition, by["patente"].edition, by["designs"].edition) == (
        "01.01.2026", "01.07.2023", "01.07.2023")
    assert all(s.part == 1 for s in GUIDELINE_SOURCES)
    assert not any("Sachpruefung" in s.url for s in GUIDELINE_SOURCES)


def test_source_uniqueness_is_validated(monkeypatch):
    validate_guideline_sources(GUIDELINE_SOURCES)
    a = GuidelineSource(area="marken", url="https://x.test/a.pdf")
    with pytest.raises(ValueError):
        validate_guideline_sources([a, GuidelineSource(area="marken", url="https://x.test/b.pdf")])
    with pytest.raises(ValueError):
        validate_guideline_sources([a, GuidelineSource(area="patente", url=a.url)])
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", [a, a])
    with pytest.raises(ValueError):
        ingest_guidelines(FakeClient({}), Store(":memory:"))


def _noisy_pdf(pages=5, extra_page=None):
    out = []
    for i in range(1, pages + 1):
        out.append([
            "Richtlinien Rauschen Stand 2026", f"{i}",
            f"{i}. Kapitel Nummer{i}",
            f"Dieser Inhalt der Seite{i} beschreibt ausfuehrlich die Regeln dieses Kapitels fuer Gesuche.",
            f"Seite {i} von {pages}",
        ])
    return make_pdf_pages(out)


def test_ingested_guideline_text_has_no_header_footer_noise(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, _noisy_pdf())}), store)
    raw = store.get_raw_text("richtlinie-marken-1")
    assert "Rauschen" not in raw and "Seite 2 von 5" not in raw
    assert "Seite3" in raw and "Kapitel Nummer3" in raw
    assert not any(l.strip().isdigit() for l in raw.splitlines())
    assert store.search("Rauschen") == []


def test_hyphen_repair_unit():
    assert repair_hyphenation("des Markenschutz-\ngesetzes gilt") == "des Markenschutzgesetzes gilt"
    assert repair_hyphenation("Marken-\nSchutz") == "Marken-\nSchutz"
    assert repair_hyphenation("Typ A-\n12 Stueck") == "Typ A-\n12 Stueck"
    assert repair_hyphenation("ein - \nkleiner") == "ein - \nkleiner"


def test_hyphenated_word_is_searchable_raw_text_untouched(store, one_source):
    pdf = make_pdf([
        "1. Allgemeines",
        "Nach den Bestimmungen des Markenschutz-",
        "gesetzes sind saemtliche Gesuche vollstaendig und fristgerecht einzureichen, sonst Abweisung.",
        "Die Marken-",
        "Schutz-Regel bleibt ein echtes Kompositum und wird nicht repariert werden hier.",
    ])
    ingest_guidelines(FakeClient({one_source.url: (200, pdf)}), store)
    assert store.search("Markenschutzgesetzes", area="marken")
    raw = store.get_raw_text("richtlinie-marken-1")
    assert "Markenschutz-\ngesetzes" in raw
    assert "Marken-\nSchutz-Regel" in raw


def test_short_top_level_heading_kept_when_next_is_deeper():
    long = "Ein ausfuehrlicher Absatz mit genug Text, damit der Abschnitt lang genug wird fuer sich.\n"
    text = "1. Allgemeines\n" + long + "2. Absolute Gruende\n2.1 Erster Grund\n" + long
    secs = split_guideline(text)
    heads = [s.heading for s in secs]
    assert "2. Absolute Gruende" in heads and "2.1 Erster Grund" in heads
    assert "".join(s.text for s in secs) == text
    # a short heading followed by a same-level one is still merged
    text2 = "1. Allgemeines\n" + long + "2. Kurz\n3. Weiter\n" + long
    assert "2. Kurz" not in [s.heading for s in split_guideline(text2)]


def test_metadata_only_change_is_not_a_version(store, monkeypatch):
    a = GuidelineSource(area="marken", url="https://x.test/a.pdf", title="Alt")
    pages = {a.url: (200, V1), "https://x.test/b.pdf": (200, V1)}
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", [a])
    ingest_guidelines(FakeClient(pages), store)
    b = GuidelineSource(area="marken", url="https://x.test/b.pdf", title="Neu")
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", [b])
    rep = ingest_guidelines(FakeClient(pages), store)
    assert (rep.new, rep.changed, rep.unchanged) == (0, 0, 1)
    assert store.count_versions("richtlinie-marken-1") == 0
    assert store.updates_since("2000-01-01") == []


def test_partial_multipart_first_run_sets_baseline_only_when_complete(store, monkeypatch):
    srcs = [GuidelineSource(area="patente", url=f"https://x.test/{n}.pdf", part=n) for n in (1, 2)]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", srcs)
    ingest_guidelines(FakeClient({srcs[0].url: (200, V1), srcs[1].url: (500, b"")}), store)
    assert not store.has_baseline("guideline:patente")
    ingest_guidelines(FakeClient({srcs[0].url: (200, V1), srcs[1].url: (200, V2)}), store)
    assert store.has_baseline("guideline:patente")
    assert store.updates_since("2000-01-01") == []


def test_last_run_recorded_per_area_on_success_only(store, one_source):
    c = FakeClient({one_source.url: (500, b"")})
    ingest_guidelines(c, store)
    assert store.get_meta("last_run:guideline:marken") is None
    c = FakeClient({one_source.url: (200, V1)})
    ingest_guidelines(c, store)
    assert store.get_meta("last_run:guideline:marken").endswith("Z")


def test_errors_last_run_recorded_per_area(store, monkeypatch):
    srcs = [GuidelineSource(area="marken", url="https://x.test/m.pdf"),
            GuidelineSource(area="marken", url="https://x.test/m2.pdf", part=2)]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", srcs)
    c = FakeClient({srcs[0].url: (200, V1), srcs[1].url: (500, b"")})
    ingest_guidelines(c, store)
    assert store.get_meta("errors_last_run:guideline:marken") == "1"
    c = FakeClient({srcs[0].url: (200, V1), srcs[1].url: (200, V2)})
    ingest_guidelines(c, store)
    assert store.get_meta("errors_last_run:guideline:marken") == "0"


# ---- editions (C2) --------------------------------------------------------------------------


def cover(date_line):
    return make_pdf(["Richtlinien Muster", date_line] + BODY[1:])


def test_parse_edition_variants():
    from smeargle.extract import parse_edition

    assert parse_edition(extract_pdf_text(MARKEN_PDF, strip_repeating=True)) == "01.01.2026"
    assert parse_edition("Titel\nBern, 1.7.2023\nInhalt") == "01.07.2023"
    assert parse_edition("Stand: 1. Juli 2023") == "01.07.2023"
    assert parse_edition("Ausgabe vom 01.01.2027") == "01.01.2027"
    assert parse_edition("Bern, 31.02.2026") is None  # impossible date
    assert parse_edition("Datum 1.1.2026 ohne Stichwort") is None
    assert parse_edition("") is None
    assert parse_edition("x" * 5000 + "Bern, 1.1.2026") is None  # only the cover is scanned


def test_edition_from_pdf_cover_is_stored_with_source(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, cover("Bern, 1.7.2023"))}), store)
    assert store.get_meta("edition:richtlinie-marken-1") == "01.07.2023"
    assert store.get_meta("edition_source:richtlinie-marken-1") == "pdf"
    assert store.get_meta("last_fetch_ok:guideline:marken")


def test_edition_falls_back_to_configured_value(store, monkeypatch):
    src = [GuidelineSource(area="marken", url="https://x.test/m.pdf", edition="01.01.2026")]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", src)
    ingest_guidelines(FakeClient({src[0].url: (200, V1)}), store)
    assert store.get_meta("edition:richtlinie-marken-1") == "01.01.2026"
    assert store.get_meta("edition_source:richtlinie-marken-1") == "config"


def test_new_edition_on_cover_logs_warning_and_is_stored(store, one_source, caplog):
    import logging

    ingest_guidelines(FakeClient({one_source.url: (200, cover("Bern, 1.7.2023"))}), store)
    with caplog.at_level(logging.WARNING, logger="smeargle.ingest"):
        ingest_guidelines(FakeClient({one_source.url: (200, cover("Bern, 1.1.2027"))}), store)
    assert any("new edition" in r.message and "01.01.2027" in r.message for r in caplog.records)
    assert store.get_meta("edition:richtlinie-marken-1") == "01.01.2027"
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="smeargle.ingest"):
        ingest_guidelines(FakeClient({one_source.url: (200, cover("Bern, 1.1.2027"))}), store)
    assert not [r for r in caplog.records if "new edition" in r.message]


def test_failed_fetch_keeps_last_successful_fetch_date(store, one_source):
    ingest_guidelines(FakeClient({one_source.url: (200, cover("Bern, 1.7.2023"))}), store)
    ok = store.get_meta("last_fetch_ok:guideline:marken")
    rep = ingest_guidelines(FakeClient({one_source.url: (404, b"")}), store)
    assert rep.errors and "404" in rep.errors[0]
    assert store.get_meta("last_fetch_ok:guideline:marken") == ok


# ---- R4: configured edition only for the text it was verified for -----------------------


def _cfg_source(monkeypatch):
    src = [GuidelineSource(area="marken", url="https://x.test/m.pdf", edition="01.07.2023")]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", src)
    return src[0]


def test_config_edition_kept_while_text_unchanged(store, monkeypatch):
    src = _cfg_source(monkeypatch)
    for _ in range(2):
        ingest_guidelines(FakeClient({src.url: (200, V1)}), store)
    assert store.get_meta("edition:richtlinie-marken-1") == "01.07.2023"
    assert store.get_meta("edition_source:richtlinie-marken-1") == "config"


def test_changed_text_without_cover_date_makes_edition_unknown(store, monkeypatch, caplog):
    import logging

    from smeargle import queries

    src = _cfg_source(monkeypatch)
    ingest_guidelines(FakeClient({src.url: (200, V1)}), store)
    with caplog.at_level(logging.WARNING, logger="smeargle.ingest"):
        ingest_guidelines(FakeClient({src.url: (200, V2)}), store)
    assert any("edition is now unknown" in r.message for r in caplog.records)
    assert store.get_meta("edition:richtlinie-marken-1") == "unbekannt"
    assert store.get_meta("edition_source:richtlinie-marken-1") == "unknown"
    m = next(s for s in queries.sources_overview(store)["sources"] if s["source"] == "guideline:marken")
    assert m["edition"] == "unbekannt" and "edition_note" in m
    hit = queries.search_guidelines(store, "Regel", "marken")["hits"][0]
    assert hit["edition"] == "unbekannt" and "Ausgabe unbekannt" in hit["title"]


def test_cover_date_that_stops_parsing_does_not_fall_back_to_config(store, monkeypatch):
    src = _cfg_source(monkeypatch)
    ingest_guidelines(FakeClient({src.url: (200, cover("Bern, 1.1.2027"))}), store)
    ingest_guidelines(FakeClient({src.url: (200, V2)}), store)
    assert store.get_meta("edition:richtlinie-marken-1") == "unbekannt"
    # a readable cover again restores a real value
    ingest_guidelines(FakeClient({src.url: (200, cover("Bern, 1.7.2027"))}), store)
    assert store.get_meta("edition:richtlinie-marken-1") == "01.07.2027"
