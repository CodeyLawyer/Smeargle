"""Pagination signals (I9), Store.purge_document, and scripts/hide.py."""
import importlib.util
import sys
from pathlib import Path

import pytest

from smeargle import queries
from smeargle.models import Document, Section
from smeargle.store import Store

spec = importlib.util.spec_from_file_location(
    "hide_script", Path(__file__).parent.parent / "scripts" / "hide.py")
hide = importlib.util.module_from_spec(spec)
sys.modules["hide_script"] = hide
spec.loader.exec_module(hide)

SECRET = "Geheimtext Jaguar Hase"


def add(store, doc_id, text=SECRET, type="Löschung", date="2024-03-01"):
    store.upsert_document(
        Document(id=doc_id, kind="decision", type=type, area=None, language="de",
                 title=f"T {doc_id}", date=date, source_url="https://example.invalid/x.pdf",
                 rechtskraft=None),
        [Section(doc_id, 0, "other", "H", text)], text)


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


# ---- pagination ---------------------------------------------------------------------------


def test_list_decisions_offset_total_has_more(store):
    for i in range(7):
        add(store, f"loeschung-{i}", date=f"2024-03-0{i + 1}")
    first = queries.list_decisions(store, limit=3)
    assert first["count"] == 3 and first["total"] == 7 and first["has_more"] is True
    assert first["offset"] == 0
    second = queries.list_decisions(store, limit=3, offset=3)
    third = queries.list_decisions(store, limit=3, offset=6)
    ids = [d["id"] for r in (first, second, third) for d in r["decisions"]]
    assert len(ids) == 7 and len(set(ids)) == 7
    assert second["has_more"] is True and third["has_more"] is False and third["count"] == 1
    beyond = queries.list_decisions(store, limit=3, offset=50)
    assert beyond["decisions"] == [] and beyond["total"] == 7 and beyond["has_more"] is False
    assert queries.list_decisions(store, limit=3, offset="x")["offset"] == 0
    assert queries.list_decisions(store, limit=3, offset=-4)["offset"] == 0


def test_list_decisions_total_respects_filters_and_query(store):
    add(store, "loeschung-1", text="Jaguar")
    add(store, "loeschung-2", text="Jaguar")
    add(store, "widerspruch-3", text="Jaguar", type="Widerspruch")
    add(store, "loeschung-4", text="Hase")
    r = queries.list_decisions(store, type="Löschung", query="Jaguar", limit=1)
    assert r["total"] == 2 and r["count"] == 1 and r["has_more"] is True
    assert queries.list_decisions(store, query="Jaguar Hase", limit=50)["total"] >= 1  # OR fallback


def test_list_updates_offset_total_has_more(store):
    store.set_meta("baseline:decision:Löschung", "2000-01-01T00:00:00.000Z")
    for i in range(4):
        add(store, f"loeschung-{i}")
    r = queries.list_updates(store, limit=3)
    assert r["count"] == 3 and r["total"] == 4 and r["has_more"] is True
    r2 = queries.list_updates(store, limit=3, offset=3)
    assert r2["count"] == 1 and r2["has_more"] is False
    assert {u["id"] for u in r["updates"]}.isdisjoint({u["id"] for u in r2["updates"]})


# ---- purge --------------------------------------------------------------------------------


def test_purge_removes_everything_and_leaves_a_tombstone(store):
    add(store, "loeschung-1")
    add(store, "loeschung-1", text=SECRET + " zweite Fassung")  # a stored older version
    add(store, "loeschung-2", text="Anderes Dokument")
    assert store.count_versions("loeschung-1") == 1
    assert store.purge_document("loeschung-1") is True
    assert store.get_document("loeschung-1", include_hidden=True) is None
    assert store.count_sections("loeschung-1") == 0 and store.count_versions("loeschung-1") == 0
    assert store.search("Geheimtext", include_hidden=True) == []
    assert store.search("Anderes")[0].doc_id == "loeschung-2"
    assert store.is_purged("loeschung-1") and not store.is_purged("loeschung-2")
    assert store.purge_document("loeschung-1") is False  # already gone
    assert store.purge_document("nope") is False
    assert "Geheimtext" not in repr(store.conn.execute("SELECT * FROM meta").fetchall())


def test_ingest_skips_purged_ids(store):
    from smeargle.ingest import ingest_loeschung
    from tests.test_ingest_loeschung import DE, DIR, LIST_URL, link, make

    name = "Entscheid_Nr._200001_01.02.2026_Deutsch"
    client = make([link(name, "Entscheid Nr. 200001 01.02.2026 Deutsch")],
                  {DIR + name + ".pdf": (200, DE)})
    ingest_loeschung(client, store, list_url=LIST_URL)
    assert store.get_document("loeschung-200001") is not None
    store.purge_document("loeschung-200001")
    client2 = make([link(name, "Entscheid Nr. 200001 01.02.2026 Deutsch")],
                   {DIR + name + ".pdf": (200, DE)})
    rep = ingest_loeschung(client2, store, list_url=LIST_URL)
    assert store.get_document("loeschung-200001", include_hidden=True) is None
    assert client2.pdf_calls() == [] and rep.new == 0


# ---- scripts/hide.py ----------------------------------------------------------------------


@pytest.fixture
def env(tmp_path):
    s = Store(tmp_path / "smeargle.db")
    add(s, "loeschung-1")
    add(s, "loeschung-2", text="Zweiter Text")
    add(s, "widerspruch-3", text="Dritter Text", type="Widerspruch")
    s.close()
    return {"SMEARGLE_DATA_DIR": str(tmp_path)}, tmp_path


def run(env, *argv):
    lines = []
    rc = hide.main(list(argv), env=env[0], out=lines.append)
    return rc, lines


def reopen(env):
    return Store(env[1] / "smeargle.db")


def test_hide_and_unhide_print_counts_but_no_text(env):
    rc, out = run(env, "hide", "loeschung-1", "nope", "--reason", "Anfrage 12.12.2026")
    assert rc == 1 and out[0] == "hidden: 1, not found: 1"
    assert all("Geheimtext" not in line for line in out)
    s = reopen(env)
    assert s.get_document("loeschung-1") is None
    assert "hidden" in s.get_meta("hidden_log:loeschung-1") and "Anfrage" in s.get_meta("hidden_log:loeschung-1")
    s.close()
    rc, out = run(env, "list")
    assert rc == 0 and any("loeschung-1" in line for line in out)
    assert all("Geheimtext" not in line for line in out)
    rc, out = run(env, "unhide", "loeschung-1")
    assert rc == 0 and out == ["unhidden: 1, not found: 0"]
    s = reopen(env)
    assert s.get_document("loeschung-1") is not None and s.get_meta("hidden_log:loeschung-1") is None
    s.close()


def test_purge_flag_erases_and_vacuums(env):
    rc, out = run(env, "hide", "loeschung-1", "--purge", "--yes-really", "--reason", "Loeschbegehren")
    assert rc == 0 and out[0] == "purged: 1, not found: 0" and "vacuumed" in out
    s = reopen(env)
    assert s.get_document("loeschung-1", include_hidden=True) is None and s.is_purged("loeschung-1")
    assert s.get_document("loeschung-2") is not None
    s.close()
    raw = (env[1] / "smeargle.db").read_bytes()
    assert b"Geheimtext" not in raw  # gone from free pages after VACUUM
    rc, out = run(env, "list")
    assert any(line.startswith("purged documents: 1") for line in out)


def test_hide_source_hides_current_documents_only(env):
    rc, out = run(env, "hide-source", "decision:Löschung")
    assert rc == 0 and "hidden: 2" in out[0]
    s = reopen(env)
    assert s.get_document("loeschung-1") is None and s.get_document("widerspruch-3") is not None
    add(s, "loeschung-9")  # ingested later: visible (documented limitation)
    assert s.get_document("loeschung-9") is not None
    s.close()


def test_missing_index_is_an_error(tmp_path):
    rc, out = run(({"SMEARGLE_DATA_DIR": str(tmp_path)}, tmp_path), "list")
    assert rc == 2 and "no index" in out[0]


def test_sources_overview_shows_hidden_count(store):
    add(store, "loeschung-1")
    store.set_hidden("loeschung-1", True)
    ov = queries.sources_overview(store)
    by = {s["source"]: s for s in ov["sources"]}
    assert by["decision:Löschung"]["hidden"] == 1


def test_purge_needs_second_confirmation(env):
    rc, out = run(env, "hide", "loeschung-1", "--purge")
    assert rc == 2 and "--yes-really" in out[0]
    s = reopen(env)
    assert s.get_document("loeschung-1") is not None
    s.close()


def test_vacuum_command_and_purge_retry_when_document_already_gone(env):
    assert run(env, "hide", "loeschung-1", "--purge", "--yes-really")[0] == 0
    rc, out = run(env, "hide", "loeschung-1", "--purge", "--yes-really")  # gone: not found, but vacuums
    assert rc == 1 and "vacuumed" in out
    rc, out = run(env, "vacuum")
    assert rc == 0 and out == ["vacuumed"]


def test_vacuum_failure_is_reported_and_retryable(env, monkeypatch):
    import sqlite3

    def boom(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "vacuum", boom)
    rc, out = run(env, "hide", "loeschung-1", "--purge", "--yes-really")
    assert rc == 1 and "hide.py vacuum" in out[-1]


TOKEN = "Zyxwvuqplm"


def test_purged_token_is_gone_from_db_and_wal_bytes(tmp_path):
    """Byte-level: raw and lowercase (FTS tokens are lowercase) of a distinctive word."""
    s = Store(tmp_path / "smeargle.db")
    for i in range(30):
        add(s, f"loeschung-{i}", text=f"Fuelltext Nummer {i} Marke Jaguar " * 20)
    add(s, "loeschung-999", text=f"Partei {TOKEN} Inhaberin {TOKEN}")
    add(s, "loeschung-999", text=f"Partei {TOKEN} Inhaberin {TOKEN} geaendert")
    s.close()

    def blobs():
        data = b""
        for name in ("smeargle.db", "smeargle.db-wal"):
            f = tmp_path / name
            if f.exists():
                data += f.read_bytes()
        return data

    assert TOKEN.lower().encode() in blobs().lower()  # sanity: it was there
    rc = hide.main(["hide", "loeschung-999", "--purge", "--yes-really"],
                   env={"SMEARGLE_DATA_DIR": str(tmp_path)}, out=lambda m: None)
    assert rc == 0
    assert TOKEN.lower().encode() not in blobs().lower()


def test_huge_offset_is_a_clean_error_with_notice(store):
    add(store, "loeschung-1")
    for r in (queries.list_decisions(store, offset=2**70), queries.list_updates(store, offset=2**70),
              queries.list_decisions(store, offset=queries.MAX_OFFSET + 1)):
        assert r["error"] == "invalid_offset" and r["notice"]
    assert queries.list_decisions(store, offset=queries.MAX_OFFSET)["decisions"] == []
