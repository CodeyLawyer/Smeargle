import dataclasses
import sqlite3

from smeargle.models import Document, Section
from smeargle.store import Store


def make_doc(**kw):
    base = dict(
        id="d1", kind="decision", type="Urteil", area="Patent", language="de",
        title="Titel", date="01.01.2024", source_url="https://example.invalid/d1",
        rechtskraft="rechtskräftig",
    )
    base.update(kw)
    return Document(**base)


def make_sections(doc_id="d1", texts=("Erster Abschnitt", "Zweiter Abschnitt")):
    return [Section(doc_id, i, "para", None, t) for i, t in enumerate(texts)]


def count(store, table):
    return store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_upsert_new_then_unchanged():
    s = Store(":memory:")
    assert s.upsert_document(make_doc(), make_sections(), "raw") == "new"
    assert s.upsert_document(make_doc(), make_sections(), "raw") == "unchanged"
    assert count(s, "document_versions") == 0


def test_upsert_changed_keeps_old_version():
    s = Store(":memory:")
    s.upsert_document(make_doc(), make_sections(), "raw v1")
    assert s.upsert_document(make_doc(), make_sections(texts=("Neu",)), "raw v2") == "changed"
    assert count(s, "document_versions") == 1
    assert s.conn.execute("SELECT version FROM documents WHERE id='d1'").fetchone()[0] == 2
    old = s.conn.execute("SELECT version, raw_text FROM document_versions").fetchone()
    assert tuple(old) == (1, "raw v1")
    assert s.get_raw_text("d1") == "raw v2"
    assert count(s, "sections") == 1
    assert count(s, "sections_fts") == 1


def test_changed_removes_old_fts_rows():
    s = Store(":memory:")
    s.upsert_document(make_doc(), make_sections(texts=("alpha", "beta")), "r1")
    s.upsert_document(make_doc(), make_sections(texts=("gamma",)), "r2")
    q = "SELECT COUNT(*) FROM sections_fts WHERE sections_fts MATCH ?"
    assert s.conn.execute(q, ("alpha",)).fetchone()[0] == 0
    assert s.conn.execute(q, ("gamma",)).fetchone()[0] == 1


def test_metadata_change_marks_changed():
    s = Store(":memory:")
    s.upsert_document(make_doc(), make_sections(), "raw")
    r = s.upsert_document(make_doc(rechtskraft="nicht rechtskräftig"), make_sections(), "raw")
    assert r == "changed"
    assert s.conn.execute("SELECT version FROM documents WHERE id='d1'").fetchone()[0] == 2
    assert count(s, "document_versions") == 1
    assert s.get_document("d1").rechtskraft == "nicht rechtskräftig"


def test_raw_text_is_kept():
    s = Store(":memory:")
    s.upsert_document(make_doc(), make_sections(), "Rohtext ÄÖÜ")
    assert s.get_raw_text("d1") == "Rohtext ÄÖÜ"
    assert s.get_raw_text("missing") is None


def test_get_document_roundtrip():
    s = Store(":memory:")
    d = make_doc(status="no_text")
    s.upsert_document(d, [], "")
    # DD.MM.YYYY is normalised to ISO at write time
    assert s.get_document("d1") == dataclasses.replace(d, date="2024-01-01")
    assert s.get_document("missing") is None


def test_section_id_and_fts_diacritics():
    sec = Section("d1", 3, "para", None, "x")
    assert sec.id == "d1#3"
    s = Store(":memory:")
    s.upsert_document(make_doc(), make_sections(texts=("Gebühr für Prüfung",)), "r")
    q = "SELECT COUNT(*) FROM sections_fts WHERE sections_fts MATCH ?"
    assert s.conn.execute(q, ("gebuhr",)).fetchone()[0] == 1


def test_schema_is_idempotent(tmp_path):
    p = tmp_path / "db.sqlite"
    s1 = Store(p)
    s1.upsert_document(make_doc(), make_sections(), "raw")
    s1.close()
    s2 = Store(p)
    assert s2.get_raw_text("d1") == "raw"
    assert s2.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert s2.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    s2.close()
