import json

import pytest

from smeargle import queries
from smeargle.models import Document, Section
from smeargle.store import Store

TEXT_DE = "Sachverhalt Die Marke Jaguar wurde nicht gebraucht. " * 5 + "Ende"


def add(store, number, *, text=TEXT_DE, sections=None, language="de", type="Löschung",
        date="2024-03-01", rechtskraft=None, status="ok", kind="decision", title=None):
    doc_id = f"loeschung-{number}"
    secs = sections if sections is not None else [text]
    store.upsert_document(
        Document(id=doc_id, kind=kind, type=type if kind == "decision" else None,
                 area=None if kind == "decision" else "marken", language=language,
                 title=title or f"Löschungsentscheid {number}", date=date,
                 source_url=f"https://example.invalid/{number}.pdf",
                 rechtskraft=rechtskraft, status=status),
        [Section(doc_id, i, "other", None, t) for i, t in enumerate(secs)] if status == "ok" else [],
        text,
    )
    return doc_id


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def test_search_returns_snippet_source_and_notice(store):
    add(store, "104712", rechtskraft="nicht_rechtskraeftig")
    r = queries.search_decisions(store, "Jaguar")
    json.dumps(r)
    assert "notice" in r and "Rechtsrat" in r["notice"]
    h = r["hits"][0]
    assert h["id"] == "loeschung-104712"
    assert "[Jaguar]" in h["snippet"]
    assert h["source_url"] == "https://example.invalid/104712.pdf"
    assert {"title", "language", "date", "rechtskraft", "score"} <= set(h)
    assert h["rechtskraft"] == "nicht_rechtskraeftig"


def test_search_one_hit_per_document(store):
    add(store, "1", sections=["Jaguar eins", "Jaguar zwei", "Jaguar drei"])
    add(store, "2", sections=["Jaguar"])
    r = queries.search_decisions(store, "Jaguar")
    assert sorted(h["id"] for h in r["hits"]) == ["loeschung-1", "loeschung-2"]


def test_search_only_decisions(store):
    add(store, "1")
    add(store, "9", kind="guideline")
    assert [h["id"] for h in queries.search_decisions(store, "Jaguar")["hits"]] == ["loeschung-1"]


def test_search_filters_and_type_alias(store):
    add(store, "1", language="de", date="2020-01-01")
    add(store, "2", language="fr", date="2024-01-01", type="Widerspruch")
    ids = lambda **kw: [h["id"] for h in queries.search_decisions(store, "Jaguar", **kw)["hits"]]
    assert ids(language="fr") == ["loeschung-2"]
    assert ids(language="FR") == ["loeschung-2"]
    assert ids(type="widerspruch") == ["loeschung-2"]
    assert ids(type="loeschung") == ["loeschung-1"]
    assert ids(year_from=2022) == ["loeschung-2"]
    assert ids(year_to=2021) == ["loeschung-1"]


def test_search_unknown_language_is_error_dict(store):
    r = queries.search_decisions(store, "Jaguar", language="xx")
    assert r["error"] == "invalid_language" and "notice" in r
    json.dumps(r)


def test_search_invalid_year_is_error_dict(store):
    r = queries.search_decisions(store, "x", year_from="abc")
    assert r["error"] == "invalid_year" and "notice" in r


@pytest.mark.parametrize("q", ["", "   ", None])
def test_search_empty_query(store, q):
    add(store, "1")
    r = queries.search_decisions(store, q)
    assert r["hits"] == [] and "notice" in r and "error" not in r


@pytest.mark.parametrize("q", [
    '"', '"Jaguar', 'Jaguar"', "Jaguar*", "(Jaguar", "Jaguar)", "NEAR(a b)", "AND", "OR NOT",
    "Jaguar AND", "NOT Jaguar", "a:b", "^Jaguar", "Jaguar -x", "'; DROP TABLE documents; --",
    "\x00Jaguar", "Jaguar " * 5000, "{}[]\\", "col:Jaguar",
], ids=lambda q: repr(q)[:20])
def test_search_special_characters_do_not_raise(store, q):
    add(store, "1")
    r = queries.search_decisions(store, q)
    assert isinstance(r["hits"], list)


def test_search_limit_clamped(store):
    for i in range(60):
        add(store, str(1000 + i))
    assert len(queries.search_decisions(store, "Jaguar", limit=1000)["hits"]) == 50
    assert len(queries.search_decisions(store, "Jaguar", limit=0)["hits"]) == 1
    assert len(queries.search_decisions(store, "Jaguar", limit=-5)["hits"]) == 1
    assert len(queries.search_decisions(store, "Jaguar", limit="x")["hits"]) == 10
    assert len(queries.search_decisions(store, "Jaguar")["hits"]) == 10


def test_get_decision_pages_through_text(store):
    text = "".join(f"Zeile {i} äöü\n" for i in range(400))
    add(store, "1", text=text, rechtskraft="nicht_rechtskraeftig")
    parts, off = [], 0
    first = None
    while off is not None:
        r = queries.get_decision(store, "loeschung-1", offset=off, max_chars=700)
        json.dumps(r)
        first = first or r
        assert r["offset"] == off and r["total_chars"] == len(text)
        parts.append(r["text"])
        off = r["next_offset"]
    assert "".join(parts) == text
    assert len(parts) > 3
    assert first["rechtskraft"] == "nicht_rechtskraeftig"
    assert "rechtskräftig" in first["rechtskraft_note"]
    assert first["source_url"].endswith("1.pdf") and "Rechtsrat" in first["notice"]
    assert first["language"] == "de" and first["date"] == "2024-03-01" and first["title"]


def test_get_decision_rechtskraeftig_has_no_note(store):
    add(store, "1")
    assert "rechtskraft_note" not in queries.get_decision(store, "loeschung-1")


def test_get_decision_offset_beyond_end_returns_empty_page(store):
    add(store, "1", text="kurz")
    r = queries.get_decision(store, "loeschung-1", offset=10**9)
    assert r["text"] == "" and r["next_offset"] is None and r["total_chars"] == 4
    assert "notice" in r


def test_get_decision_negative_offset_or_zero_max_chars_clamped(store):
    add(store, "1", text="abcdef")
    r = queries.get_decision(store, "loeschung-1", offset=-5, max_chars=0)
    assert r["offset"] == 0 and r["text"] == "a" and r["next_offset"] == 1
    big = queries.get_decision(store, "loeschung-1", max_chars=10**12)
    assert big["text"] == "abcdef" and big["next_offset"] is None
    bad = queries.get_decision(store, "loeschung-1", offset="x", max_chars=None)
    assert bad["offset"] == 0 and bad["text"] == "abcdef"
    huge = "x" * 120_000
    add(store, "2", text=huge)
    r2 = queries.get_decision(store, "loeschung-2", max_chars=10**9)
    assert len(r2["text"]) == queries.MAX_CHARS_LIMIT and r2["next_offset"] == queries.MAX_CHARS_LIMIT


def test_get_decision_does_not_split_combining_characters(store):
    text = "e\u0301" * 10
    add(store, "1", text=text)
    r = queries.get_decision(store, "loeschung-1", max_chars=3)
    assert r["text"] == "e\u0301"
    assert r["next_offset"] == 2


def test_get_decision_no_text(store):
    add(store, "1", text="", status="no_text")
    r = queries.get_decision(store, "loeschung-1")
    assert r["status"] == "no_text" and r["text"] == "" and r["next_offset"] is None
    assert "kein Text" in r["status_note"]


def test_get_unknown_id_returns_not_found_not_exception(store):
    for bad in ["nope", "", None, 5, "x" * 10000]:
        r = queries.get_decision(store, bad)
        assert r["error"] == "not_found" and "notice" in r


def test_get_decision_rejects_guideline(store):
    add(store, "9", kind="guideline")
    assert queries.get_decision(store, "loeschung-9")["error"] == "not_found"


def test_list_decisions_newest_first_and_filters(store):
    add(store, "1", date="2020-05-01")
    add(store, "2", date="2024-05-01", language="fr")
    add(store, "3", date="2022-05-01", type="Widerspruch")
    add(store, "4", date=None)
    add(store, "9", kind="guideline", date="2030-01-01")
    r = queries.list_decisions(store)
    json.dumps(r)
    assert [d["id"] for d in r["decisions"]] == [
        "loeschung-2", "loeschung-3", "loeschung-1", "loeschung-4"]
    assert "notice" in r and r["count"] == 4
    d = r["decisions"][0]
    assert {"id", "title", "language", "date", "type", "rechtskraft", "source_url"} <= set(d)
    ids = lambda **kw: [d["id"] for d in queries.list_decisions(store, **kw)["decisions"]]
    assert ids(type="loeschung") == ["loeschung-2", "loeschung-1", "loeschung-4"]
    assert ids(year=2022) == ["loeschung-3"]
    assert ids(language="fr") == ["loeschung-2"]


def test_list_decisions_query_and_errors_and_limit(store):
    add(store, "1", text="Jaguar Katze", date="2021-01-01")
    add(store, "2", text="Puma", date="2022-01-01")
    ids = lambda **kw: [d["id"] for d in queries.list_decisions(store, **kw)["decisions"]]
    assert ids(query="jaguar") == ["loeschung-1"]
    assert ids(query='"((') == []
    assert queries.list_decisions(store, language="zz")["error"] == "invalid_language"
    assert queries.list_decisions(store, year="abc")["error"] == "invalid_year"
    for i in range(60):
        add(store, str(100 + i))
    assert len(ids(limit=1000)) == 50
    assert len(ids(limit=0)) == 1


def test_resolve_citation_three_languages(store):
    add(store, "104712")
    add(store, "104713", language="fr")
    add(store, "104714", language="it")
    for text in ["Entscheid Nr. 104712", "Décision n° 104713", "Decisione n° 104714",
                 "vgl. entscheid nr 104712.", "Décision no 104713", "Décision N° 104713",
                 "Decisione nr. 104714"]:
        r = queries.resolve_citation(store, text)
        json.dumps(r)
        assert len(r["matches"]) == 1, text
        assert "notice" in r
    m = queries.resolve_citation(store, "Entscheid Nr. 104712")["matches"][0]
    assert m == {"id": "loeschung-104712", "title": "Löschungsentscheid 104712",
                 "language": "de", "date": "2024-03-01",
                 "source_url": "https://example.invalid/104712.pdf"}


@pytest.mark.parametrize("num", ["104 712", "104.712", "104'712", "104\u2019712", "104\u00a0712"])
def test_resolve_citation_number_formats(store, num):
    add(store, "104712")
    r = queries.resolve_citation(store, f"Entscheid Nr. {num} sagt")
    assert [m["id"] for m in r["matches"]] == ["loeschung-104712"]


def test_resolve_citation_multiple_in_one_text(store):
    add(store, "104712")
    add(store, "104713", language="fr")
    text = ("Siehe Entscheid Nr. 104712 und Décision n° 104713, ferner Entscheid Nr. 104712 "
            "sowie Entscheid Nr. 104712 und 104713.")
    r = queries.resolve_citation(store, text)
    assert [m["id"] for m in r["matches"]] == ["loeschung-104712", "loeschung-104713"]


def test_resolve_citation_unknown_returns_empty(store):
    add(store, "104712")
    for text in ["Entscheid Nr. 999999", "kein Zitat", "", None, "Nr. 104712", 5]:
        r = queries.resolve_citation(store, text)
        assert r["matches"] == [] and "notice" in r


def test_resolve_citation_ignores_guidelines_and_partial_numbers(store):
    add(store, "104712")
    add(store, "9", kind="guideline")
    assert queries.resolve_citation(store, "Entscheid Nr. 4712")["matches"] == []
    assert queries.resolve_citation(store, "Entscheid Nr. 9")["matches"] == []


def test_resolve_citation_long_input_ok(store):
    add(store, "104712")
    r = queries.resolve_citation(store, "Entscheid Nr. " * 100000)
    assert r["matches"] == []


def test_hidden_decision_invisible_in_all_four(store):
    add(store, "1")
    add(store, "2")
    store.set_hidden("loeschung-1", True)
    assert [h["id"] for h in queries.search_decisions(store, "Jaguar")["hits"]] == ["loeschung-2"]
    assert queries.get_decision(store, "loeschung-1")["error"] == "not_found"
    assert [d["id"] for d in queries.list_decisions(store)["decisions"]] == ["loeschung-2"]
    assert [d["id"] for d in queries.list_decisions(store, query="Jaguar")["decisions"]] == ["loeschung-2"]
    assert queries.resolve_citation(store, "Entscheid Nr. 1")["matches"] == []


def test_search_many_sections_per_doc_still_fills_limit(store):
    for i in range(60):
        add(store, str(1000 + i), sections=["Jaguar a", "Jaguar b", "Jaguar c"])
    assert len(queries.search_decisions(store, "Jaguar", limit=50)["hits"]) == 50
    for i in range(30):
        add(store, str(2000 + i), sections=[f"Puma {j}" for j in range(5)])
    assert len(queries.search_decisions(store, "Puma", limit=20)["hits"]) == 20


@pytest.mark.parametrize("text", [
    "Entscheid\xa0Nr.\xa0104712", "Entscheid\u202fNr.\u202f104712", "Entscheid-Nr. 104712",
    "Entscheid\u2009Nr.\u2009104712",
])
def test_resolve_citation_unicode_spaces_and_hyphen(store, text):
    add(store, "104712")
    assert [m["id"] for m in queries.resolve_citation(store, text)["matches"]] == ["loeschung-104712"]


@pytest.mark.parametrize("conn", ["sowie", "bzw.", "ainsi que", "et", "e", "und", "oder"])
def test_resolve_citation_connectors(store, conn):
    add(store, "100000")
    add(store, "100001")
    r = queries.resolve_citation(store, f"Entscheide Nr. 100000 {conn} 100001")
    assert [m["id"] for m in r["matches"]] == ["loeschung-100000", "loeschung-100001"]


def test_get_decision_offset_beyond_end_is_clamped_in_echo(store):
    add(store, "1", text="kurz")
    r = queries.get_decision(store, "loeschung-1", offset=10**9)
    assert r["offset"] == 4 and r["text"] == "" and r["next_offset"] is None


def test_get_decision_does_not_split_zwj_sequence(store):
    fam = "\U0001F468\u200d\U0001F469\u200d\U0001F467"  # 5 code points
    text = "aa" + fam + "b"
    add(store, "1", text=text)
    parts, off = [], 0
    while off is not None:
        r = queries.get_decision(store, "loeschung-1", offset=off, max_chars=6)
        parts.append(r["text"])
        off = r["next_offset"]
    assert "".join(parts) == text
    assert parts[0] == "aa" and parts[1] == fam + "b"


def test_notice_in_document_language(store):
    add(store, "1", language="fr")
    add(store, "2", language="it")
    assert "Pas un conseil juridique" in queries.get_decision(store, "loeschung-1")["notice_fr"]
    assert "Non costituisce consulenza" in queries.get_decision(store, "loeschung-2")["notice_it"]
    assert "notice_fr" not in queries.get_decision(store, "loeschung-2")


def test_get_decision_unknown_rechtskraft_has_note(store):
    doc_id = add(store, "900001", type="Widerspruch", rechtskraft="unbekannt")
    out = queries.get_decision(store, doc_id)
    assert out["rechtskraft"] == "unbekannt"
    assert "nichts darüber aus" in out["rechtskraft_note"]


# ---- type validation (G4) ------------------------------------------------------------------


@pytest.mark.parametrize("spelling", [
    "Löschung", "löschung", "LÖSCHUNG", "loeschung", "Loeschung",
    "Löschung", "löschung",  # NFD umlaut
    "radiation", "cancellazione",
])
def test_type_spellings_resolve_to_loeschung(store, spelling):
    add(store, "1")
    add(store, "2", type="Widerspruch")
    ids = [h["id"] for h in queries.search_decisions(store, "Jaguar", type=spelling)["hits"]]
    assert ids == ["loeschung-1"], spelling


@pytest.mark.parametrize("spelling", ["Widerspruch", "WIDERSPRUCH", "opposition", "opposizione"])
def test_type_spellings_resolve_to_widerspruch(store, spelling):
    add(store, "1")
    add(store, "2", type="Widerspruch")
    ids = [h["id"] for h in queries.search_decisions(store, "Jaguar", type=spelling)["hits"]]
    assert ids == ["loeschung-2"], spelling


@pytest.mark.parametrize("bad", ["Prüfung", "pruefung", "Marke", "xyz"])
def test_unknown_type_is_a_clear_error_in_search_and_list(store, bad):
    add(store, "1")
    for r in (queries.search_decisions(store, "Jaguar", type=bad),
              queries.list_decisions(store, type=bad)):
        assert r["error"] == "invalid_type"
        assert "Löschung" in r["message"] and "Widerspruch" in r["message"]
        assert r["notice"]
        assert "hits" not in r and "decisions" not in r
