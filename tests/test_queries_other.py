import time

import pytest

from smeargle import queries
from smeargle.models import Document, Section
from smeargle.store import Store


def add_g(store, area="marken", part=1, sections=None, title=None, language="de", status="ok"):
    doc_id = f"richtlinie-{area}-{part}"
    secs = sections if sections is not None else [("1. Allgemeines", "Die Verwechslungsgefahr wird geprüft."),
                                                  ("2. Absolute Ausschlussgründe", "Freihaltebedürfnis bei Gattungsbezeichnungen.")]
    store.upsert_document(
        Document(id=doc_id, kind="guideline", type=None, area=area, language=language,
                 title=title or f"Richtlinien {area}", date=None,
                 source_url=f"https://example.invalid/{area}.pdf", rechtskraft=None, status=status),
        [Section(doc_id, i, "other", h, t) for i, (h, t) in enumerate(secs)] if status == "ok" else [],
        "\n".join(t for _, t in secs),
    )
    return doc_id


def add_d(store, number, rechtskraft="rechtskraeftig", type="Löschung"):
    doc_id = f"loeschung-{number}"
    text = "Sachverhalt Jaguar"
    store.upsert_document(
        Document(id=doc_id, kind="decision", type=type, area=None, language="de",
                 title=f"Entscheid {number}", date="2024-03-01",
                 source_url=f"https://example.invalid/{number}.pdf", rechtskraft=rechtskraft),
        [Section(doc_id, 0, "other", None, text)], text)
    return doc_id


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def test_search_guidelines_filters_area(store):
    add_g(store, "marken")
    add_g(store, "patente", sections=[("1. Neuheit", "Die Verwechslungsgefahr spielt bei Patenten keine Rolle.")])
    add_d(store, 1)
    r = queries.search_guidelines(store, "Verwechslungsgefahr", "Marken")  # case-insensitive
    assert r["notice"] and r["count"] == len(r["hits"]) == 1
    h = r["hits"][0]
    assert h["id"] == "richtlinie-marken-1#0" and h["heading"] == "1. Allgemeines"
    assert h["area"] == "marken" and h["title"] == "Richtlinien marken"
    assert "Verwechslungsgefahr" in h["snippet"] and h["source_url"].endswith("marken.pdf")
    assert h["version"].startswith("v1-")
    r2 = queries.search_guidelines(store, "Verwechslungsgefahr", "patente")
    assert [x["id"] for x in r2["hits"]] == ["richtlinie-patente-1#0"]


def test_search_guidelines_one_hit_per_section_not_per_document(store):
    add_g(store, sections=[("A", "Prüfung Prüfung"), ("B", "Prüfung noch einmal"), ("C", "anderes")])
    r = queries.search_guidelines(store, "Prüfung", "marken")
    assert sorted(h["id"] for h in r["hits"]) == ["richtlinie-marken-1#0", "richtlinie-marken-1#1"]


def test_search_guidelines_errors_and_clamps(store):
    add_g(store)
    for area in (None, "", "foo", 5):
        e = queries.search_guidelines(store, "x", area)
        assert e["error"] == "invalid_area" and "marken" in e["message"] and "patente" in e["message"]
        assert "designs" in e["message"] and e["notice"]
    e = queries.search_guidelines(store, "x", "marken", language="xx")
    assert e["error"] == "invalid_language" and e["notice"]
    assert queries.search_guidelines(store, "  ", "marken") == {"hits": [], "count": 0, "notice": queries.NOTICE}
    many = [(f"H{i}", "Zeichen Zeichen") for i in range(60)]
    add_g(store, "designs", sections=many)
    assert queries.search_guidelines(store, "Zeichen", "designs", limit=999)["count"] == 50
    assert queries.search_guidelines(store, "Zeichen", "designs", limit=0)["count"] == 1
    assert queries.search_guidelines(store, "Zeichen", "designs", limit="abc")["count"] == 10
    assert queries.search_guidelines(store, 'a" OR *(', "marken")["hits"] == []


def test_search_guidelines_language_filter(store):
    add_g(store, "marken", language="de")
    assert queries.search_guidelines(store, "Verwechslungsgefahr", "marken", language="DE")["count"] == 1


def test_guideline_section_reports_version(store):
    add_g(store, sections=[("1. Allgemeines", "x" * 100)])
    r = queries.get_guideline_section(store, "richtlinie-marken-1#0", max_chars=30)
    assert r["heading"] == "1. Allgemeines" and r["text"] == "x" * 30 and r["notice"]
    assert (r["offset"], r["next_offset"], r["total_chars"]) == (0, 30, 100)
    assert r["area"] == "marken" and r["title"] == "Richtlinien marken" and r["source_url"]
    info = store.get_version_info("richtlinie-marken-1")
    assert r["version"] == f"v1-{info['content_hash'][:8]}"
    assert r["version_stored_at"] == info["updated_at"]
    last = queries.get_guideline_section(store, "richtlinie-marken-1#0", offset=90, max_chars=30)
    assert (last["text"], last["next_offset"]) == ("x" * 10, None)
    # a new text version changes the identifier
    add_g(store, sections=[("1. Allgemeines", "y" * 100)])
    r2 = queries.get_guideline_section(store, "richtlinie-marken-1#0")
    assert r2["version"].startswith("v2-") and r2["version"] != r["version"]


def test_guideline_section_paging_clamps_and_errors(store):
    add_g(store, sections=[("H", "abc")])
    r = queries.get_guideline_section(store, "richtlinie-marken-1#0", offset=-5, max_chars=0)
    assert r["offset"] == 0 and r["text"] == "a"
    r = queries.get_guideline_section(store, "richtlinie-marken-1#0", offset=99)
    assert (r["text"], r["offset"], r["next_offset"], r["total_chars"]) == ("", 3, None, 3)
    r = queries.get_guideline_section(store, "richtlinie-marken-1#0", offset="x", max_chars="y")
    assert r["text"] == "abc"
    for bad in ("richtlinie-marken-1#9", "richtlinie-marken-1", "nope#0", "", None, 7):
        e = queries.get_guideline_section(store, bad)
        assert e["error"] == "not_found" and e["notice"]
    add_d(store, 5)
    assert queries.get_guideline_section(store, "loeschung-5#0")["error"] == "not_found"


def test_hidden_guideline_not_listed(store):
    add_g(store, "marken")
    add_d(store, 1)
    store.set_hidden("richtlinie-marken-1", True)
    assert queries.search_guidelines(store, "Verwechslungsgefahr", "marken")["hits"] == []
    assert queries.get_guideline_section(store, "richtlinie-marken-1#0")["error"] == "not_found"
    ov = queries.sources_overview(store)
    assert next(s for s in ov["sources"] if s["source"] == "guideline:marken")["documents"] == 0
    store.set_hidden("loeschung-1", True)
    assert queries.list_updates(store)["updates"] == []


def test_list_updates_excludes_baseline_includes_status_change(store):
    add_d(store, 1, rechtskraft="nicht_rechtskraeftig")
    add_g(store)
    store.mark_baseline("decision:Löschung")
    store.mark_baseline("guideline:marken")
    time.sleep(0.01)  # updated_at has ms resolution; baseline compares with <=
    assert queries.list_updates(store)["updates"] == []
    add_d(store, 2)  # new
    add_d(store, 1, rechtskraft="rechtskraeftig")  # status change
    add_g(store, sections=[("1. Allgemeines", "neu")])  # changed
    r = queries.list_updates(store, since="01.01.2000")
    assert r["notice"] and r["count"] == len(r["updates"]) == 3
    by = {u["id"]: u for u in r["updates"]}
    assert by["loeschung-2"]["change"] == "new"
    assert by["loeschung-1"]["change"] == "status_changed" and by["loeschung-1"]["rechtskraft"] == "rechtskraeftig"
    assert by["richtlinie-marken-1"]["change"] == "changed"
    u = by["loeschung-2"]
    assert u["title"] and u["kind"] == "decision" and u["source_url"] and u["updated_at"]
    stamps = [x["updated_at"] for x in r["updates"]]
    assert stamps == sorted(stamps, reverse=True)
    assert queries.list_updates(store, since="2000-01-01", limit=1)["count"] == 1
    assert queries.list_updates(store, since="2000-01-01", limit=0)["count"] == 1
    assert queries.list_updates(store, since="2000-01-01", limit=999)["count"] == 3
    assert queries.list_updates(store, since="2999-01-01")["updates"] == []


@pytest.mark.parametrize("bad", ["gestern", "31.02.2024", "2024-13-01", "2024/01/01", 5, "'; DROP", "2024-01-01x"])
def test_list_updates_invalid_since_is_error_dict(store, bad):
    e = queries.list_updates(store, since=bad)
    assert e["error"] == "invalid_since" and e["notice"]


def test_list_updates_accepts_iso_and_dotted_and_blank(store):
    store.set_meta("baseline:decision:Löschung", "2000-01-01T00:00:00.000Z")
    add_d(store, 1)
    for since in (None, "", "  ", "2000-01-01", "01.01.2000", "2000-01-01T00:00:00Z"):
        assert queries.list_updates(store, since=since)["count"] == 1, since


def test_sources_overview_counts_and_notes_empty_widerspruch(store):
    add_d(store, 1)
    add_d(store, 2)
    add_g(store, "marken")
    add_g(store, "patente", status="no_text")
    store.mark_baseline("decision:Löschung")
    store.record_run("decision:Löschung")
    store.set_meta("backfill:decision:Löschung", "1")
    ov = queries.sources_overview(store)
    assert ov["notice"]
    by = {s["source"]: s for s in ov["sources"]}
    assert set(by) == {"decision:Löschung", "decision:Widerspruch", "guideline:marken",
                       "guideline:patente", "guideline:designs"}
    lo = by["decision:Löschung"]
    assert (lo["documents"], lo["no_text"], lo["baseline"], lo["backfill_pending"]) == (2, 0, True, True)
    assert lo["last_run"] == store.last_run("decision:Löschung") and lo["last_run"]
    assert "note" not in lo
    assert by["guideline:patente"]["no_text"] == 1 and by["guideline:patente"]["documents"] == 1
    assert by["guideline:marken"]["baseline"] is False and by["guideline:marken"]["last_run"] is None
    w = by["decision:Widerspruch"]
    assert w["documents"] == 0 and w["last_run"] is None
    assert w["note"] == "Keine Widerspruchsentscheide indexiert (Quelle noch nicht angebunden oder leer)"
    assert "Keine Dokumente" in by["guideline:designs"]["note"]
    assert ov["total_documents"] == 4 and ov["total_no_text"] == 1


def test_sources_overview_widerspruch_present_has_no_note_and_other_source_listed(store):
    add_d(store, 7, type="Widerspruch")
    ov = queries.sources_overview(store)
    w = next(s for s in ov["sources"] if s["source"] == "decision:Widerspruch")
    assert w["documents"] == 1 and "note" not in w
    add_d(store, 8, type="Prüfung")
    ov = queries.sources_overview(store)
    assert "decision:Prüfung" in {s["source"] for s in ov["sources"]}
    assert ov["total_documents"] == 2


@pytest.mark.parametrize("bad", ["T::", "2000-01-01T::", "2000-01-01T10", "2000-01-01T10:00:00.Z",
                                 "2000-01-01T25:00:00", "2000-01-01T10:00:00ZZ", "2000-01-01 10:00"])
def test_list_updates_strict_since(store, bad):
    assert queries.list_updates(store, since=bad)["error"] == "invalid_since"


def test_list_updates_since_with_z_and_fraction_keeps_same_second(store):
    store.set_meta("baseline:decision:Löschung", "2000-01-01T00:00:00.000Z")
    add_d(store, 1)
    ts = store.get_version_info("loeschung-1")["updated_at"]  # e.g. 2026-12-05T10:00:00.123Z
    assert queries.list_updates(store, since=ts[:19] + "Z")["count"] == 1
    assert queries.list_updates(store, since=ts)["count"] == 1
    assert queries.list_updates(store, since=ts[:16])["count"] == 1


def test_sources_overview_all_hidden_note_and_errors_last_run(store):
    add_d(store, 1)
    store.set_hidden("loeschung-1", True)
    store.set_meta("errors_last_run:decision:Löschung", "3")
    ov = queries.sources_overview(store)
    lo = next(s for s in ov["sources"] if s["source"] == "decision:Löschung")
    assert lo["documents"] == 0 and lo["note"] == "alle Dokumente ausgeblendet"
    assert lo["errors_last_run"] == 3
    other = next(s for s in ov["sources"] if s["source"] == "guideline:marken")
    assert other["errors_last_run"] is None


# ---- editions in responses (C2) -----------------------------------------------------------


def test_guideline_responses_carry_edition_and_title(store):
    add_g(store, "marken", title="Richtlinien in Markensachen (Ausgabe 2026)")
    store.set_meta("edition:richtlinie-marken-1", "01.01.2026")
    store.set_meta("edition_source:richtlinie-marken-1", "pdf")
    r = queries.search_guidelines(store, "Verwechslungsgefahr", "marken")
    h = r["hits"][0]
    assert h["edition"] == "01.01.2026" and h["edition_source"] == "pdf"
    assert h["title"] == "Richtlinien in Markensachen (Ausgabe 01.01.2026)"
    g = queries.get_guideline_section(store, h["id"])
    assert g["edition"] == "01.01.2026" and g["title"] == h["title"]


def test_sources_overview_shows_edition_and_last_successful_fetch(store):
    add_g(store, "marken")
    store.set_meta("edition:richtlinie-marken-1", "01.01.2026")
    store.set_meta("edition_source:richtlinie-marken-1", "config")
    store.set_meta("last_fetch_ok:guideline:marken", "2026-12-01T10:00:00+00:00")
    store.record_run("guideline:marken", errors=1)
    ov = queries.sources_overview(store)
    m = next(s for s in ov["sources"] if s["source"] == "guideline:marken")
    assert m["edition"] == "01.01.2026" and m["edition_source"] == "config"
    assert m["last_successful_fetch"] == "2026-12-01T10:00:00+00:00"
    assert m["errors_last_run"] == 1 and "fetch_problem" in m
    p = next(s for s in ov["sources"] if s["source"] == "guideline:patente")
    assert p["last_successful_fetch"] is None and p["edition"] is None


def test_guideline_language_filter_note_and_overview_does_not_advertise_pruefung(store):
    add_g(store, "marken")
    r = queries.search_guidelines(store, "Verwechslungsgefahr", "marken", language="fr")
    assert r["hits"] == [] and "nur auf Deutsch" in r["note"]
    assert "note" not in queries.search_guidelines(store, "Verwechslungsgefahr", "marken", language="de")
    ov = queries.sources_overview(store)
    assert "decision:Prüfung" not in {s["source"] for s in ov["sources"]}
    assert any("Markenprüfung" in x and "nicht angebunden" in x for x in ov["not_included"])
