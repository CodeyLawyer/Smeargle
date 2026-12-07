import dataclasses

import pytest

from smeargle.models import Document, Section
from smeargle.store import Store


def doc(i="loeschung-1", rechtskraft="rechtskraeftig", title="T"):
    return Document(id=i, kind="decision", type="Löschung", area=None, language="de", title=title,
                    date="2024-01-01", source_url="https://example.invalid/x.pdf",
                    rechtskraft=rechtskraft, status="ok")


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def put(store, d, text):
    return store.upsert_document(d, [Section(d.id, 0, "other", "H", text)], text)


def old_baseline(store, source="decision:Löschung"):
    """Everything stored so far is baseline (stamped in 2000), later writes are news."""
    with store.conn:
        store.conn.execute(
            "UPDATE documents SET created_at='2000-01-01T00:00:00.000Z',"
            " updated_at='2000-01-01T00:00:00.000Z'")
    store.set_meta(f"baseline:{source}", "2001-01-01T00:00:00.000Z")


def test_get_section_roundtrip_and_hidden(store):
    put(store, doc(), "Hallo Welt")
    s = store.get_section("loeschung-1#0")
    assert (s.doc_id, s.ordinal, s.heading, s.text) == ("loeschung-1", 0, "H", "Hallo Welt")
    assert store.get_section("loeschung-1#1") is None
    assert store.get_section("nope") is None and store.get_section("loeschung-1#x") is None
    store.set_hidden("loeschung-1", True)
    assert store.get_section("loeschung-1#0") is None
    assert store.get_section("loeschung-1#0", include_hidden=True) is not None


def test_version_info(store):
    put(store, doc(), "v1")
    info = store.get_version_info("loeschung-1")
    assert info["version"] == 1 and len(info["content_hash"]) == 64 and info["updated_at"]
    put(store, doc(), "v2")
    assert store.get_version_info("loeschung-1")["version"] == 2
    assert store.get_version_info("zzz") is None
    store.set_hidden("loeschung-1", True)
    assert store.get_version_info("loeschung-1") is None


def test_updates_detailed_change_kinds(store):
    put(store, doc("b"), "text")
    put(store, doc("c", rechtskraft="nicht_rechtskraeftig"), "text")
    old_baseline(store)
    put(store, doc("a"), "text")
    put(store, doc("b"), "text 2")
    put(store, doc("c", rechtskraft="rechtskraeftig"), "text")
    got = {e["doc"].id: e["change"] for e in store.updates_detailed("2000-01-01")}
    assert got == {"a": "new", "b": "changed", "c": "status_changed"}
    assert all(e["updated_at"] for e in store.updates_detailed("2000-01-01"))
    assert [d.id for d in store.updates_since("2000-01-01")] == [e["doc"].id for e in store.updates_detailed("2000-01-01")]


def test_updates_detailed_respects_baseline_and_hidden(store):
    put(store, doc("a"), "text")
    store.mark_baseline("decision:Löschung")
    assert store.updates_detailed("2000-01-01") == []
    put(store, doc("b"), "text")
    store.set_hidden("b", True)
    assert store.updates_detailed("2000-01-01") == []


def test_source_stats_counts_and_no_text_per_source_hidden_excluded(store):
    put(store, doc("a"), "text")
    put(store, doc("b"), "text")
    store.upsert_document(dataclasses.replace(doc("c"), status="no_text"), [], "")
    store.upsert_document(dataclasses.replace(doc("d"), status="no_text"), [], "")
    store.set_hidden("d", True)
    g = Document(id="richtlinie-marken-1", kind="guideline", type=None, area="marken", language="de",
                 title="G", date=None, source_url="https://example.invalid/g.pdf", rechtskraft=None)
    store.upsert_document(g, [Section(g.id, 0, "other", None, "x")], "x")
    assert store.source_stats() == {
        "decision:Löschung": {"count": 3, "no_text": 1},
        "guideline:marken": {"count": 1, "no_text": 0},
    }


def test_source_without_baseline_yields_no_updates(store):
    """I2: while the first ingest runs (no baseline yet) nothing is news."""
    put(store, doc("a"), "text")
    put(store, doc("a"), "text 2")
    assert store.updates_detailed("2000-01-01") == []
    old_baseline(store)
    put(store, doc("b"), "text")
    assert [e["doc"].id for e in store.updates_detailed("2000-01-01")] == ["b"]


def test_text_and_status_change_together_is_changed(store):
    put(store, doc("c", rechtskraft="nicht_rechtskraeftig"), "text")
    old_baseline(store)
    put(store, doc("c", rechtskraft="rechtskraeftig"), "text new")
    assert [e["change"] for e in store.updates_detailed("2000-01-01")] == ["changed"]
