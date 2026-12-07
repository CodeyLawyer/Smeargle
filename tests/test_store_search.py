import sqlite3

import pytest

from smeargle.models import Document, Section
from smeargle.store import Store


def make_doc(**kw):
    base = dict(
        id="d1", kind="decision", type="loeschung", area=None, language="de",
        title="Titel", date="2024-01-01", source_url="https://example.invalid/d1",
        rechtskraft=None,
    )
    base.update(kw)
    return Document(**base)


def add(store, doc_id="d1", texts=("Text",), raw=None, **kw):
    secs = [Section(doc_id, i, "para", None, t) for i, t in enumerate(texts)]
    return store.upsert_document(make_doc(id=doc_id, **kw), secs, raw or "raw " + doc_id)


def test_search_finds_accent_insensitive():
    s = Store(":memory:")
    add(s, "a", texts=("Die Gleichartigkeit der Waren ist gegeben",))
    add(s, "b", texts=("La Décision est rendue",), language="fr")
    assert [h.doc_id for h in s.search("gleichartigkeit")] == ["a"]
    assert [h.doc_id for h in s.search("Décision")] == ["b"]
    hits = s.search("decision")
    assert [h.doc_id for h in hits] == ["b"]
    assert hits[0].section_id == "b#0"
    assert "[Décision]" in hits[0].snippet
    assert isinstance(hits[0].score, float)


def test_search_and_then_or_fallback():
    s = Store(":memory:")
    add(s, "a", texts=("alpha beta",))
    add(s, "b", texts=("alpha gamma",))
    assert [h.doc_id for h in s.search("alpha beta")] == ["a"]
    assert {h.doc_id for h in s.search("beta gamma")} == {"a", "b"}  # OR fallback


def test_search_filters_language_and_type():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), language="de", type="loeschung")
    add(s, "b", texts=("marke",), language="fr", type="widerspruch")
    add(s, "c", texts=("marke",), kind="guideline", type=None, area="marken")
    assert {h.doc_id for h in s.search("marke")} == {"a", "b", "c"}
    assert [h.doc_id for h in s.search("marke", language="fr")] == ["b"]
    assert [h.doc_id for h in s.search("marke", type="loeschung")] == ["a"]
    assert [h.doc_id for h in s.search("marke", area="marken")] == ["c"]
    assert [h.doc_id for h in s.search("marke", kinds=["guideline"])] == ["c"]


def test_search_year_filter():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), date="2020-05-01")
    add(s, "b", texts=("marke",), date="2024")
    add(s, "c", texts=("marke",), date=None)
    assert {h.doc_id for h in s.search("marke")} == {"a", "b", "c"}
    assert [h.doc_id for h in s.search("marke", year_from=2022)] == ["b"]
    assert [h.doc_id for h in s.search("marke", year_to=2021)] == ["a"]
    assert {h.doc_id for h in s.search("marke", year_from=2020, year_to=2024)} == {"a", "b"}


def test_language_unknown_not_excluded_by_filter():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), language="unknown")
    add(s, "b", texts=("marke",), language="fr")
    assert {h.doc_id for h in s.search("marke", language="de")} == {"a"}


@pytest.mark.parametrize("q", ['"', "AND OR", "*", "", "   ", "NEAR(a b)", "a OR", "x" * 5000,
                               "word " * 5000, "col:val", "(((", "-foo"])
def test_search_sanitizes_fts_syntax(q):
    s = Store(":memory:")
    add(s, "a", texts=("alpha and or beta",))
    result = s.search(q)
    assert isinstance(result, list)


def test_search_blank_returns_empty():
    s = Store(":memory:")
    add(s, "a", texts=("alpha",))
    assert s.search("") == [] and s.search('"*') == []


def test_hidden_excluded_everywhere():
    s = Store(":memory:")
    s.set_meta("baseline:decision:loeschung", "2000-01-01T00:00:00.000Z")
    add(s, "a", texts=("marke",))
    add(s, "b", texts=("marke",))
    assert s.set_hidden("a", True) is True
    assert s.set_hidden("nope", True) is False
    assert [h.doc_id for h in s.search("marke")] == ["b"]
    assert [h.doc_id for h in s.search("marke", include_hidden=True)] == ["a", "b"] or \
        {h.doc_id for h in s.search("marke", include_hidden=True)} == {"a", "b"}
    assert s.source_counts() == {"decision:loeschung": 1}
    assert s.get_document("a") is None and s.get_raw_text("a") is None
    assert s.get_document("a", include_hidden=True).id == "a"
    assert s.get_raw_text("a", include_hidden=True) == "raw a"
    assert [d.id for d in s.updates_since("2000-01-01")] == ["b"]
    s.set_hidden("a", False)
    assert s.get_document("a") is not None


def test_upsert_never_resets_hidden():
    s = Store(":memory:")
    add(s, "a", texts=("v1",))
    s.set_hidden("a", True)
    assert add(s, "a", texts=("v2",), raw="changed") == "changed"
    assert s.get_document("a") is None
    assert s.get_document("a", include_hidden=True) is not None


def test_limit_is_capped():
    s = Store(":memory:")
    for i in range(60):
        add(s, f"d{i}", texts=("marke",))
    assert len(s.search("marke", limit=10_000)) == 50
    assert len(s.search("marke", limit=0)) == 1
    assert len(s.search("marke", limit=-5)) == 1
    assert len(s.search("marke")) == 10


def test_source_counts():
    s = Store(":memory:")
    add(s, "a", type="loeschung")
    add(s, "b", type="loeschung")
    add(s, "c", type="widerspruch")
    add(s, "g", kind="guideline", type=None, area="marken")
    add(s, "n", type="widerspruch", status="no_text", texts=())
    assert s.source_counts() == {
        "decision:loeschung": 2, "decision:widerspruch": 2,
        "guideline:marken": 1, "no_text": 1,
    }


def _set_updated(s, doc_id, ts):
    with s.conn:
        s.conn.execute("UPDATE documents SET updated_at=? WHERE id=?", (ts, doc_id))


def test_updates_since_and_baseline():
    s = Store(":memory:")
    add(s, "old", type="loeschung")
    _set_updated(s, "old", "2024-01-01T00:00:00.000Z")
    add(s, "new", type="loeschung")
    _set_updated(s, "new", "2024-03-01T00:00:00.000Z")
    # no baseline yet (first ingest running): nothing is news
    assert s.updates_since("2024-01-01") == []
    s.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                   ("baseline:decision:loeschung", "2024-02-01T00:00:00.000Z"))
    assert {d.id for d in s.updates_since("2024-01-01")} == {"new"}
    # other source unaffected
    add(s, "w", type="widerspruch")
    _set_updated(s, "w", "2024-01-15T00:00:00.000Z")
    assert {d.id for d in s.updates_since("2024-01-01")} == {"new"}  # no baseline for widerspruch
    s.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                   ("baseline:decision:widerspruch", "2024-01-01T00:00:00.000Z"))
    assert {d.id for d in s.updates_since("2024-01-01")} == {"new", "w"}


def test_mark_baseline_sets_meta():
    s = Store(":memory:")
    add(s, "a", type="loeschung")
    s.mark_baseline("decision:loeschung")
    ts = s.conn.execute("SELECT value FROM meta WHERE key='baseline:decision:loeschung'").fetchone()[0]
    assert ts.endswith("Z")
    assert s.updates_since("2000-01-01") == []
    _set_updated(s, "a", "2999-01-01T00:00:00.000Z")
    assert [d.id for d in s.updates_since("2000-01-01")] == ["a"]


def test_existing_v1_db_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE documents (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, type TEXT, area TEXT,
        language TEXT NOT NULL, title TEXT NOT NULL, date TEXT,
        source_url TEXT NOT NULL, rechtskraft TEXT,
        status TEXT NOT NULL DEFAULT 'ok', content_hash TEXT NOT NULL,
        raw_text TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    );
    CREATE TABLE sections (
        rowid_ INTEGER PRIMARY KEY AUTOINCREMENT,
        doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL, kind TEXT NOT NULL, heading TEXT,
        text TEXT NOT NULL, UNIQUE (doc_id, ordinal)
    );
    CREATE TABLE document_versions (
        doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        version INTEGER NOT NULL, content_hash TEXT NOT NULL, raw_text TEXT NOT NULL,
        metadata TEXT NOT NULL,
        archived_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
        PRIMARY KEY (doc_id, version)
    );
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
    CREATE VIRTUAL TABLE sections_fts USING fts5(
        heading, text, content='sections', content_rowid='rowid_',
        tokenize='unicode61 remove_diacritics 2');
    CREATE TRIGGER sections_ai AFTER INSERT ON sections BEGIN
        INSERT INTO sections_fts(rowid, heading, text) VALUES (new.rowid_, new.heading, new.text);
    END;
    INSERT INTO documents(id,kind,type,language,title,source_url,content_hash,raw_text,updated_at)
        VALUES ('x','decision','loeschung','de','T','u','h','raw','2024-01-01T00:00:00.000Z');
    INSERT INTO sections(doc_id,ordinal,kind,text) VALUES ('x',0,'para','altbestand marke');
    """)
    conn.commit()
    conn.close()

    s = Store(path)
    assert [h.doc_id for h in s.search("altbestand")] == ["x"]
    s.set_hidden("x", True)
    assert s.search("altbestand") == []
    assert s.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"
    s.close()
    s2 = Store(path)  # reopening is idempotent
    assert s2.get_document("x") is None
    assert s2.get_document("x", include_hidden=True) is not None


def test_year_filter_ignores_non_iso_dates():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), date="2024")
    with s.conn:  # force a non-ISO value past write-time normalisation
        add(s, "b", texts=("marke",), date="2024")
        s.conn.execute("UPDATE documents SET date='15.03.2024' WHERE id='b'")
        add(s, "c", texts=("marke",), date="2024")
        s.conn.execute("UPDATE documents SET date='garbage' WHERE id='c'")
    assert [h.doc_id for h in s.search("marke", year_from=2000, year_to=2100)] == ["a"]
    assert [h.doc_id for h in s.search("marke", year_to=20)] == []
    assert {h.doc_id for h in s.search("marke")} == {"a", "b", "c"}


def test_upsert_normalises_ddmmyyyy_to_iso():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), date="15.03.2024")
    add(s, "b", texts=("marke",), date="2020-05-01")
    add(s, "c", texts=("marke",), date=None)
    assert s.get_document("a").date == "2024-03-15"
    assert s.get_document("b").date == "2020-05-01"
    assert s.get_document("c").date is None
    assert [h.doc_id for h in s.search("marke", year_from=2024)] == ["a"]
    assert add(s, "a", texts=("marke",), date="15.03.2024") == "unchanged"


def test_new_doc_on_migrated_db_has_created_at(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE documents (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, type TEXT, area TEXT,
        language TEXT NOT NULL, title TEXT NOT NULL, date TEXT,
        source_url TEXT NOT NULL, rechtskraft TEXT,
        status TEXT NOT NULL DEFAULT 'ok', content_hash TEXT NOT NULL,
        raw_text TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    );
    INSERT INTO documents(id,kind,type,language,title,source_url,content_hash,raw_text,updated_at)
        VALUES ('x','decision','loeschung','de','T','u','h','raw','2024-01-01T00:00:00.000Z');
    """)
    conn.commit()
    conn.close()
    s = Store(path)
    add(s, "new")
    rows = dict(s.conn.execute("SELECT id, created_at FROM documents").fetchall())
    assert rows["x"] == "2024-01-01T00:00:00.000Z"
    assert rows["new"].endswith("Z") and rows["new"] > "2024"


def test_baseline_and_date_validation():
    s = Store(":memory:")
    with pytest.raises(ValueError):
        add(s, "a", type=None, area=None)
    for bad in ("decision:", "decision", "decision:None", ":x"):
        with pytest.raises(ValueError):
            s.mark_baseline(bad)
    for bad in ("", "yesterday", "01.01.2024", "2024-13-45x"):
        with pytest.raises(ValueError):
            s.updates_since(bad)
    s.updates_since("2024-01-01")
    s.updates_since("2024-01-01T10:00:00Z")


def test_search_nfc_normalises_query():
    s = Store(":memory:")
    add(s, "a", texts=("café marke",))
    assert [h.doc_id for h in s.search("café")] == ["a"]
    assert [h.doc_id for h in s.search("café zzz")] == ["a"]


def test_non_int_year_ignored():
    s = Store(":memory:")
    add(s, "a", texts=("marke",), date="2020")
    assert [h.doc_id for h in s.search("marke", year_from="abc", year_to=None)] == ["a"]
    assert [h.doc_id for h in s.search("marke", year_from="2021")] == []
    assert [h.doc_id for h in s.search("marke", year_to=[1])] == ["a"]


def test_list_documents_filters_order_and_hidden():
    s = Store(":memory:")
    add(s, "a", texts=("jaguar",), date="2020-01-01", language="de")
    add(s, "b", texts=("puma",), date="2024-01-01", language="fr", type="widerspruch")
    add(s, "c", texts=("jaguar",), date=None, language="unknown")
    add(s, "g", texts=("jaguar",), kind="guideline", type=None, area="marken")
    assert [d.id for d in s.list_documents(kind="decision")] == ["b", "a", "c"]
    assert [d.id for d in s.list_documents(kind="decision", language="de")] == ["a", "c"]
    assert [d.id for d in s.list_documents(kind="decision", type="widerspruch")] == ["b"]
    assert [d.id for d in s.list_documents(kind="decision", year=2020)] == ["a"]
    assert [d.id for d in s.list_documents(kind="decision", query="jaguar")] == ["a", "c"]
    assert s.list_documents(kind="decision", query='"(') == []
    assert len(s.list_documents(limit=2)) == 2
    s.set_hidden("a", True)
    assert [d.id for d in s.list_documents(kind="decision")] == ["b", "c"]
    assert [d.id for d in s.list_documents(kind="decision", include_hidden=True)] == ["b", "a", "c"]


def test_find_decisions_by_number_exact_suffix_and_hidden():
    s = Store(":memory:")
    add(s, "loeschung-104712", texts=("x",))
    add(s, "loeschung-4712", texts=("x",))
    add(s, "richtlinie-marken-4712", texts=("x",), kind="guideline", type=None, area="marken")
    assert [d.id for d in s.find_decisions_by_number("4712")] == ["loeschung-4712"]
    assert [d.id for d in s.find_decisions_by_number("104712")] == ["loeschung-104712"]
    assert s.find_decisions_by_number("12") == []
    assert s.find_decisions_by_number("") == []
    s.set_hidden("loeschung-4712", True)
    assert s.find_decisions_by_number("4712") == []


def test_search_documents_one_row_per_doc_with_limit_semantics():
    s = Store(":memory:")
    for i in range(60):
        add(s, f"d{i}", texts=("jaguar eins", "jaguar zwei", "jaguar drei"))
    rows = s.search_documents("jaguar", limit=50)
    assert len(rows) == 50 and len({r.doc_id for r in rows}) == 50
    s2 = Store(":memory:")
    for i in range(30):
        add(s2, f"d{i}", texts=tuple(f"jaguar {j}" for j in range(5)))
    assert len(s2.search_documents("jaguar", limit=20)) == 20


def test_search_documents_metadata_filters_hidden_and_fallback():
    s = Store(":memory:")
    add(s, "a", texts=("alpha beta", "alpha"), language="de", date="2020-01-01",
        rechtskraft="nicht_rechtskraeftig")
    add(s, "b", texts=("alpha gamma",), language="fr", type="widerspruch", date="2024-01-01")
    add(s, "g", texts=("alpha",), kind="guideline", type=None, area="marken")
    r = s.search_documents("alpha beta")
    assert [x.doc_id for x in r] == ["a"]
    assert r[0].date == "2020-01-01" and r[0].rechtskraft == "nicht_rechtskraeftig"
    assert r[0].title == "Titel" and r[0].language == "de" and r[0].source_url
    assert "[" in r[0].snippet and isinstance(r[0].score, float)
    assert {x.doc_id for x in s.search_documents("beta gamma")} == {"a", "b"}
    assert {x.doc_id for x in s.search_documents("alpha", kinds=["decision"])} == {"a", "b"}
    assert [x.doc_id for x in s.search_documents("alpha", language="fr")] == ["b"]
    assert [x.doc_id for x in s.search_documents("alpha", type="widerspruch")] == ["b"]
    assert [x.doc_id for x in s.search_documents("alpha", year_to=2021, kinds=["decision"])] == ["a"]
    assert s.search_documents("") == [] and s.search_documents('"(') == []
    s.set_hidden("a", True)
    assert {x.doc_id for x in s.search_documents("alpha", kinds=["decision"])} == {"b"}
