from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
import unicodedata
from datetime import date as _date, datetime, timezone
from pathlib import Path
from typing import Literal

from smeargle.models import Document, DocHit, Hit, Section

_META_FIELDS = [f.name for f in dataclasses.fields(Document)]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    type TEXT,
    area TEXT,
    language TEXT NOT NULL,
    title TEXT NOT NULL,
    date TEXT,
    source_url TEXT NOT NULL,
    rechtskraft TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    content_hash TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    hidden INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sections (
    rowid_ INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL,
    heading TEXT,
    text TEXT NOT NULL,
    UNIQUE (doc_id, ordinal)
);
CREATE TABLE IF NOT EXISTS document_versions (
    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    metadata TEXT NOT NULL,
    archived_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (doc_id, version)
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
    heading, text,
    content='sections', content_rowid='rowid_',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS sections_ai AFTER INSERT ON sections BEGIN
    INSERT INTO sections_fts(rowid, heading, text)
    VALUES (new.rowid_, new.heading, new.text);
END;
CREATE TRIGGER IF NOT EXISTS sections_ad AFTER DELETE ON sections BEGIN
    INSERT INTO sections_fts(sections_fts, rowid, heading, text)
    VALUES ('delete', old.rowid_, old.heading, old.text);
END;
CREATE TRIGGER IF NOT EXISTS sections_au AFTER UPDATE ON sections BEGIN
    INSERT INTO sections_fts(sections_fts, rowid, heading, text)
    VALUES ('delete', old.rowid_, old.heading, old.text);
    INSERT INTO sections_fts(rowid, heading, text)
    VALUES (new.rowid_, new.heading, new.text);
END;
"""


SCHEMA_VERSION = 2
_MAX_TOKENS = 20
_MAX_LIMIT = 50
_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
_TOKEN_RE = re.compile(r"[^\W_]+")


_DDMMYYYY = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")
_ISO_DATE_ARG = re.compile(r"^\d{4}-\d{2}-\d{2}(T[0-9:.]+Z?)?$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def normalise_date(value: str | None) -> str | None:
    if value is None:
        return None
    m = _DDMMYYYY.match(value.strip())
    return f"{m[3]}-{m[2]}-{m[1]}" if m else value


_normalise_date = normalise_date


def _year_arg(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def _hash(raw_text: str) -> str:
    return hashlib.sha256(raw_text.encode("utf-8")).hexdigest()


class StoreNotReady(RuntimeError):
    """Read-only open failed: database or schema not created yet."""


class Store:
    def __init__(self, path: Path | str, *, check_same_thread: bool = True,
                 read_only: bool = False) -> None:
        """`check_same_thread=False` lets the connection be used from several threads; the
        caller then MUST serialise all access itself (smeargle.server does, with one lock).

        `read_only=True` (server): no schema creation, no migration, no write of any kind
        (SQLite `mode=ro` plus `query_only`). Raises StoreNotReady if the file or schema is
        missing (the crawler creates and migrates the database)."""
        self.path = path
        if read_only:
            p = Path(path)
            if not p.is_file():
                raise StoreNotReady(f"database {p.name} does not exist yet")
            self.conn = sqlite3.connect(f"file:{p.resolve().as_posix()}?mode=ro", uri=True,
                                        check_same_thread=check_same_thread, timeout=10)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA query_only=ON")
            try:
                self.conn.execute("SELECT COUNT(*) FROM documents").fetchone()
                self.conn.execute("SELECT COUNT(*) FROM meta").fetchone()
            except sqlite3.OperationalError as exc:
                self.conn.close()
                raise StoreNotReady(f"database schema missing or unreadable ({exc})") from None
            return
        self.conn = sqlite3.connect(str(path), check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        if str(path) != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(_SCHEMA)
        self._migrate()
        # creation time of the index: lets /status tell a fresh install from a dead crawler
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('db:created_at', ?)",
            (datetime.now(timezone.utc).isoformat(),),
        )
        self.conn.commit()

    def _migrate(self) -> None:
        """Upgrade older databases in place, driven by meta.schema_version."""
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        version = int(row["value"]) if row else 1
        if version < 2:
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(documents)")}
            if "hidden" not in cols:
                self.conn.execute(
                    "ALTER TABLE documents ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0"
                )
            if "created_at" not in cols:
                self.conn.execute(
                    "ALTER TABLE documents ADD COLUMN created_at TEXT NOT NULL DEFAULT ''"
                )
                self.conn.execute("UPDATE documents SET created_at=updated_at")
        if self.conn.execute(
            "SELECT 1 FROM documents WHERE created_at='' LIMIT 1"
        ).fetchone():
            self.conn.execute(
                "UPDATE documents SET created_at=COALESCE(NULLIF(updated_at,''), ?)"
                " WHERE created_at=''",
                (_utc_now(),),
            )
        if version < SCHEMA_VERSION:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    def close(self) -> None:
        self.conn.close()

    def get_raw_text(self, doc_id: str, *, include_hidden: bool = False) -> str | None:
        row = self.conn.execute(
            "SELECT raw_text FROM documents WHERE id=?"
            + ("" if include_hidden else " AND hidden=0"),
            (doc_id,),
        ).fetchone()
        return row["raw_text"] if row else None

    def get_document(self, doc_id: str, *, include_hidden: bool = False) -> Document | None:
        row = self.conn.execute(
            f"SELECT {', '.join(_META_FIELDS)} FROM documents WHERE id=?"
            + ("" if include_hidden else " AND hidden=0"),
            (doc_id,),
        ).fetchone()
        return Document(**dict(row)) if row else None

    def upsert_document(
        self, doc: Document, sections: list[Section], raw_text: str
    ) -> Literal["new", "changed", "unchanged"]:
        if doc.type is None and doc.area is None:
            raise ValueError("document needs a type or an area")
        doc = dataclasses.replace(doc, date=_normalise_date(doc.date))
        new_hash = _hash(raw_text)
        meta = dataclasses.asdict(doc)
        with self.conn:
            old = self.conn.execute(
                "SELECT * FROM documents WHERE id=?", (doc.id,)
            ).fetchone()
            if old is None:
                result, version = "new", 1
            else:
                old_meta = {k: old[k] for k in _META_FIELDS}
                if old["content_hash"] == new_hash and old_meta == meta:
                    return "unchanged"
                self.conn.execute(
                    "INSERT INTO document_versions"
                    "(doc_id, version, content_hash, raw_text, metadata)"
                    " VALUES (?,?,?,?,?)",
                    (doc.id, old["version"], old["content_hash"], old["raw_text"],
                     json.dumps(old_meta, ensure_ascii=False)),
                )
                self.conn.execute("DELETE FROM sections WHERE doc_id=?", (doc.id,))
                result, version = "changed", old["version"] + 1
            self.conn.execute(
                "INSERT INTO documents(id, kind, type, area, language, title, date,"
                " source_url, rechtskraft, status, content_hash, raw_text, version,"
                " created_at)"
                " VALUES (:id,:kind,:type,:area,:language,:title,:date,:source_url,"
                ":rechtskraft,:status,:content_hash,:raw_text,:version,:created_at)"
                " ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, type=excluded.type,"
                " area=excluded.area, language=excluded.language, title=excluded.title,"
                " date=excluded.date, source_url=excluded.source_url,"
                " rechtskraft=excluded.rechtskraft, status=excluded.status,"
                " content_hash=excluded.content_hash, raw_text=excluded.raw_text,"
                " version=excluded.version,"
                " updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
                {**meta, "content_hash": new_hash, "raw_text": raw_text, "version": version,
                 "created_at": _utc_now()},
            )
            self.conn.executemany(
                "INSERT INTO sections(doc_id, ordinal, kind, heading, text)"
                " VALUES (?,?,?,?,?)",
                [(doc.id, s.ordinal, s.kind, s.heading, s.text) for s in sections],
            )
        return result

    # ---- hidden, counters, baseline -------------------------------------

    def set_hidden(self, doc_id: str, hidden: bool) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE documents SET hidden=? WHERE id=?", (1 if hidden else 0, doc_id)
            )
        return cur.rowcount > 0

    def purge_document(self, doc_id: str) -> bool:
        """Real erasure: delete the document with its sections (and their FTS entries) and ALL
        stored versions. Leaves a tombstone (`purged:<id>`, date only) so the crawler does not
        fetch it again. Text may remain in free pages of the file until `vacuum()`, and in
        backups. Returns False if the id is unknown."""
        self.conn.commit()
        self.conn.execute("PRAGMA secure_delete=ON")  # overwrite freed pages with zeros
        with self.conn:
            if self.conn.execute("SELECT 1 FROM documents WHERE id=?", (doc_id,)).fetchone() is None:
                return False
            self.conn.execute("DELETE FROM document_versions WHERE doc_id=?", (doc_id,))
            self.conn.execute("DELETE FROM sections WHERE doc_id=?", (doc_id,))
            self.conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                (f"purged:{doc_id}", _utc_now()[:10]),
            )
        return True

    def is_purged(self, doc_id: str) -> bool:
        return self.get_meta(f"purged:{doc_id}") is not None

    def vacuum(self) -> None:
        """Make deleted text disappear from the files (retryable, idempotent). Order matters:
        1. FTS5 'optimize' merges the index segments, so purged tokens leave sections_fts_data
           (a plain delete only writes tombstones);
        2. VACUUM rewrites the database; in WAL mode its pages first land in the WAL;
        3. wal_checkpoint(TRUNCATE) copies them into the main file and empties the WAL.
        Needs a moment without concurrent writers; raises sqlite3.OperationalError if busy."""
        self.conn.commit()
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.execute("INSERT INTO sections_fts(sections_fts) VALUES('optimize')")
        self.conn.commit()
        self.conn.execute("VACUUM")
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def document_ids(self, source: str | None = None, *, include_hidden: bool = True) -> list[str]:
        """Ids of all documents, optionally of one source ('<kind>:<type|area>')."""
        sql = "SELECT id FROM documents WHERE 1=1"
        params: list[str] = []
        if source:
            kind, _, name = source.partition(":")
            sql += " AND kind=? AND COALESCE(type, area)=?"
            params += [kind, name]
        if not include_hidden:
            sql += " AND hidden=0"
        return [r["id"] for r in self.conn.execute(sql + " ORDER BY id", params)]

    def mark_baseline(self, source: str) -> None:
        """Mark everything currently stored for `source` (<kind>:<type|area>) as baseline."""
        kind, _, name = source.partition(":")
        if not kind or not name or name == "None":
            raise ValueError(f"invalid baseline source {source!r}; expected '<kind>:<type|area>'")
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                (f"baseline:{source}", _utc_now()),
            )

    def has_baseline(self, source: str) -> bool:
        return self.get_meta(f"baseline:{source}") is not None

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))

    def meta_with_prefix(self, prefix: str) -> dict[str, str]:
        """All meta entries whose key starts with `prefix` (key without the prefix)."""
        return {
            r["key"][len(prefix):]: r["value"]
            for r in self.conn.execute(
                "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
            )
        }

    def delete_meta(self, key: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM meta WHERE key=?", (key,))

    def record_run(self, source: str, errors: int = 0) -> None:
        """Remember that an ingest run for `source` (<kind>:<type|area>) completed just now,
        with the number of errors it reported."""
        self.set_meta(f"last_run:{source}", _utc_now())
        self.set_meta(f"errors_last_run:{source}", str(int(errors)))

    def errors_last_run(self, source: str) -> int | None:
        v = self.get_meta(f"errors_last_run:{source}")
        return int(v) if v is not None and v.isdigit() else None

    def hidden_counts(self) -> dict[str, int]:
        """Hidden documents per source ('<kind>:<type|area>')."""
        return {
            f"{r['kind']}:{r['src']}": r["n"]
            for r in self.conn.execute(
                "SELECT kind, COALESCE(type, area) AS src, COUNT(*) AS n FROM documents"
                " WHERE hidden=1 GROUP BY kind, src"
            )
        }

    def last_run(self, source: str) -> str | None:
        return self.get_meta(f"last_run:{source}")

    def source_stats(self) -> dict[str, dict[str, int]]:
        """Visible documents per source: {'<kind>:<type|area>': {'count', 'no_text'}}."""
        return {
            f"{r['kind']}:{r['src']}": {"count": r["n"], "no_text": r["nt"]}
            for r in self.conn.execute(
                "SELECT kind, COALESCE(type, area) AS src, COUNT(*) AS n,"
                " SUM(status='no_text') AS nt FROM documents WHERE hidden=0"
                " GROUP BY kind, src"
            )
        }

    def count_sections(self, doc_id: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM sections WHERE doc_id=?", (doc_id,)
        ).fetchone()[0]

    def count_versions(self, doc_id: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM document_versions WHERE doc_id=?", (doc_id,)
        ).fetchone()[0]

    def count_visible(self) -> int:
        """Number of non-hidden documents (also serves as a cheap DB access check)."""
        return self.conn.execute("SELECT COUNT(*) FROM documents WHERE hidden=0").fetchone()[0]

    def source_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self.conn.execute(
            "SELECT kind, COALESCE(type, area) AS src, COUNT(*) AS n FROM documents"
            " WHERE hidden=0 GROUP BY kind, src"
        ):
            counts[f"{r['kind']}:{r['src']}"] = r["n"]
        no_text = self.conn.execute(
            "SELECT COUNT(*) FROM documents WHERE hidden=0 AND status='no_text'"
        ).fetchone()[0]
        if no_text:
            counts["no_text"] = no_text
        return counts

    def updates_since(self, date: str) -> list[Document]:
        return [e["doc"] for e in self.updates_detailed(date)]

    def updates_detailed(self, date: str) -> list[dict]:
        """Like updates_since, newest first, as dicts {doc, updated_at, version, change}.

        change: 'new' (version 1, or first stored after the source's baseline even if it
        already has older versions, e.g. a duplicate-number pair); sources without baseline yield nothing, 'status_changed' (only the Rechtskraft differs from the
        previous version, same text), else 'changed'.
        """
        if not isinstance(date, str) or not _ISO_DATE_ARG.match(date):
            raise ValueError(f"date must be ISO (YYYY-MM-DD), got {date!r}")
        _date.fromisoformat(date[:10])  # raises ValueError for impossible dates
        baselines = {
            r["key"][len("baseline:"):]: r["value"]
            for r in self.conn.execute("SELECT key, value FROM meta WHERE key LIKE 'baseline:%'")
        }
        rows = self.conn.execute(
            f"SELECT {', '.join(_META_FIELDS)}, updated_at, created_at, version, content_hash FROM documents"
            " WHERE hidden=0 AND updated_at >= ? ORDER BY updated_at DESC, id",
            (date,),
        ).fetchall()
        out = []
        for r in rows:
            src = f"{r['kind']}:{r['type'] or r['area']}"
            base = baselines.get(src)
            # no baseline yet = the first ingest of this source is still running (or crashed):
            # that is baseline period, not news (spec 7)
            if base is None or r["updated_at"] <= base:
                continue
            change = "new"
            base_created = r["created_at"] <= base
            if r["version"] > 1 and base_created:
                change = "changed"
                prev = self.conn.execute(
                    "SELECT content_hash, metadata FROM document_versions"
                    " WHERE doc_id=? AND version=?", (r["id"], r["version"] - 1),
                ).fetchone()
                if prev is not None and prev["content_hash"] == r["content_hash"]:
                    old = json.loads(prev["metadata"])
                    if old.get("rechtskraft") != r["rechtskraft"]:
                        change = "status_changed"
            out.append({
                "doc": Document(**{k: r[k] for k in _META_FIELDS}),
                "updated_at": r["updated_at"], "version": r["version"], "change": change,
            })
        return out

    def get_section(self, section_id: str, *, include_hidden: bool = False) -> Section | None:
        """Section by '<doc_id>#<ordinal>' (Section.id)."""
        doc_id, sep, ordinal = str(section_id or "").rpartition("#")
        if not sep or not ordinal.isascii() or not ordinal.isdigit() or len(ordinal) > 9:
            return None
        row = self.conn.execute(
            "SELECT s.doc_id, s.ordinal, s.kind, s.heading, s.text FROM sections s"
            " JOIN documents d ON d.id = s.doc_id WHERE s.doc_id=? AND s.ordinal=?"
            + ("" if include_hidden else " AND d.hidden=0"),
            (doc_id, int(ordinal)),
        ).fetchone()
        return Section(**dict(row)) if row else None

    def get_version_info(self, doc_id: str, *, include_hidden: bool = False) -> dict | None:
        """Current version number, text hash and last-change timestamp of a document."""
        row = self.conn.execute(
            "SELECT version, content_hash, updated_at FROM documents WHERE id=?"
            + ("" if include_hidden else " AND hidden=0"),
            (doc_id,),
        ).fetchone()
        return dict(row) if row else None

    # ---- search ---------------------------------------------------------

    @staticmethod
    def _fts_tokens(query: str) -> list[str]:
        return [f'"{t}"' for t in _TOKEN_RE.findall(query or "")[:_MAX_TOKENS]]

    @staticmethod
    def _search_filters(kinds, language, type, area, year_from, year_to, include_hidden):
        where, params = [], []
        if not include_hidden:
            where.append("d.hidden=0")
        if kinds:
            where.append(f"d.kind IN ({','.join('?' * len(kinds))})")
            params += list(kinds)
        if language:
            where.append("(d.language=? OR d.language='unknown')")
            params.append(language)
        if type:
            where.append("d.type=?")
            params.append(type)
        if area:
            where.append("d.area=?")
            params.append(area)
        year_from, year_to = _year_arg(year_from), _year_arg(year_to)
        if year_from is not None:
            where.append("CAST(substr(d.date,1,4) AS INTEGER) >= ?")
            params.append(year_from)
        if year_to is not None:
            where.append("CAST(substr(d.date,1,4) AS INTEGER) <= ?")
            params.append(year_to)
        if year_from is not None or year_to is not None:
            # only ISO-like dates (YYYY or YYYY-...) are filterable
            where.append(
                "(d.date GLOB '[0-9][0-9][0-9][0-9]' OR d.date GLOB '[0-9][0-9][0-9][0-9]-*')"
            )
        extra = "".join(f" AND {w}" for w in where)
        return extra, params

    def search(
        self,
        query: str,
        *,
        kinds: list[str] | None = None,
        language: str | None = None,
        type: str | None = None,
        area: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = 10,
        include_hidden: bool = False,
    ) -> list[Hit]:
        tokens = self._fts_tokens(unicodedata.normalize("NFC", query or ""))
        if not tokens:
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(_MAX_LIMIT, limit))

        extra, params = self._search_filters(
            kinds, language, type, area, year_from, year_to, include_hidden
        )
        sql = (
            "SELECT s.doc_id, s.ordinal, d.title, d.language, d.source_url,"
            " snippet(sections_fts, -1, '[', ']', '…', 32) AS snip,"
            " bm25(sections_fts) AS rank"
            " FROM sections_fts JOIN sections s ON s.rowid_ = sections_fts.rowid"
            " JOIN documents d ON d.id = s.doc_id"
            f" WHERE sections_fts MATCH ?{extra} ORDER BY rank LIMIT ?"
        )

        def run(match: str) -> list[sqlite3.Row]:
            return self.conn.execute(sql, [match, *params, limit]).fetchall()

        rows = run(" AND ".join(tokens))
        widened = False
        if not rows and len(tokens) >= 2:
            rows = run(" OR ".join(tokens))
            widened = bool(rows)
        return [
            Hit(
                section_id=f"{r['doc_id']}#{r['ordinal']}",
                doc_id=r["doc_id"],
                title=r["title"],
                language=r["language"],
                snippet=r["snip"] or "",
                source_url=r["source_url"],
                score=float(-r["rank"]),
                widened=widened,
            )
            for r in rows
        ]

    # ---- listing, citation lookup ---------------------------------------

    def list_documents(
        self,
        *,
        kind: str | None = None,
        type: str | None = None,
        language: str | None = None,
        year: int | None = None,
        query: str | None = None,
        limit: int = 50,
        include_hidden: bool = False,
        offset: int = 0,
    ) -> list[Document]:
        """Documents by metadata, newest first (undated last). Same sanitising as search()."""
        return self.list_documents_page(
            kind=kind, type=type, language=language, year=year, query=query, limit=limit,
            include_hidden=include_hidden, offset=offset,
        )[0]

    def list_documents_page(
        self,
        *,
        kind: str | None = None,
        type: str | None = None,
        language: str | None = None,
        year: int | None = None,
        query: str | None = None,
        limit: int = 50,
        include_hidden: bool = False,
        offset: int = 0,
    ) -> tuple[list[Document], int]:
        """Like list_documents, plus the total number of matching documents (all pages)."""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = _MAX_LIMIT
        limit = max(1, min(_MAX_LIMIT, limit))
        try:
            offset = max(0, int(offset))
        except (TypeError, ValueError):
            offset = 0
        where, params = [], []
        if not include_hidden:
            where.append("d.hidden=0")
        if kind:
            where.append("d.kind=?")
            params.append(kind)
        if type:
            where.append("d.type=?")
            params.append(type)
        if language:
            where.append("(d.language=? OR d.language='unknown')")
            params.append(language)
        year = _year_arg(year)
        if year is not None:
            where.append("d.date GLOB '[0-9][0-9][0-9][0-9]*'")
            where.append("CAST(substr(d.date,1,4) AS INTEGER)=?")
            params.append(year)
        fts_sql = (
            "d.id IN (SELECT s.doc_id FROM sections_fts"
            " JOIN sections s ON s.rowid_ = sections_fts.rowid WHERE sections_fts MATCH ?)"
        )
        matches: list[str | None] = [None]
        if query is not None:
            tokens = self._fts_tokens(unicodedata.normalize("NFC", query))
            if not tokens:
                return [], 0
            matches = [" AND ".join(tokens)]
            if len(tokens) >= 2:
                matches.append(" OR ".join(tokens))
            where.append(fts_sql)
        where_sql = " WHERE " + " AND ".join(where) if where else ""
        count_sql = f"SELECT COUNT(*) FROM documents d{where_sql}"
        sql = (
            f"SELECT {', '.join('d.' + f for f in _META_FIELDS)} FROM documents d{where_sql}"
            + " ORDER BY (d.date IS NULL), d.date DESC, d.id LIMIT ? OFFSET ?"
        )
        for m in matches:
            base = [*params, *([m] if m is not None else [])]
            total = self.conn.execute(count_sql, base).fetchone()[0]
            if total:
                rows = self.conn.execute(sql, [*base, limit, offset]).fetchall()
                return [Document(**dict(r)) for r in rows], total
        return [], 0

    def find_decisions_by_number(
        self, number: str, *, include_hidden: bool = False
    ) -> list[Document]:
        """Decisions whose id equals the number or ends in '-<number>' (e.g. loeschung-104712)."""
        number = str(number or "")
        if not (number.isascii() and number.isdigit()):
            return []
        rows = self.conn.execute(
            f"SELECT {', '.join(_META_FIELDS)} FROM documents"
            " WHERE kind='decision' AND (id=? OR id LIKE ?)"
            + ("" if include_hidden else " AND hidden=0")
            + " ORDER BY id",
            (number, f"%-{number}"),
        ).fetchall()
        return [Document(**dict(r)) for r in rows]

    def search_documents(
        self,
        query: str,
        *,
        kinds: list[str] | None = None,
        language: str | None = None,
        type: str | None = None,
        area: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = 10,
        include_hidden: bool = False,
    ) -> list[DocHit]:
        """Like search(), but one row per document (its best-ranked section)."""
        tokens = self._fts_tokens(unicodedata.normalize("NFC", query or ""))
        if not tokens:
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 10
        limit = max(1, min(_MAX_LIMIT, limit))
        extra, params = self._search_filters(
            kinds, language, type, area, year_from, year_to, include_hidden
        )
        # aux functions (bm25/snippet) cannot be used in window functions, so: rank all
        # matching sections, keep the best per document (bare-column MIN), limit, and only
        # then compute snippets for the survivors (second MATCH on the same rowid).
        sql = (
            "WITH ranked AS MATERIALIZED ("
            "SELECT s.doc_id AS doc_id, s.rowid_ AS rid, s.ordinal AS ordinal,"
            " bm25(sections_fts) AS rank"
            " FROM sections_fts JOIN sections s ON s.rowid_ = sections_fts.rowid"
            " JOIN documents d ON d.id = s.doc_id"
            f" WHERE sections_fts MATCH ?{extra}),"
            " best AS (SELECT doc_id, rid, ordinal, MIN(rank) AS rank FROM ranked"
            " GROUP BY doc_id ORDER BY rank, doc_id LIMIT ?)"
            " SELECT b.doc_id, b.ordinal, b.rank, d.title, d.language, d.source_url, d.date,"
            " d.rechtskraft, snippet(sections_fts, -1, '[', ']', '…', 32) AS snip"
            " FROM best b JOIN sections_fts ON sections_fts.rowid = b.rid"
            " JOIN documents d ON d.id = b.doc_id"
            " WHERE sections_fts MATCH ? ORDER BY b.rank, b.doc_id"
        )

        def run(match: str) -> list[sqlite3.Row]:
            return self.conn.execute(sql, [match, *params, limit, match]).fetchall()

        rows = run(" AND ".join(tokens))
        widened = False
        if not rows and len(tokens) >= 2:
            rows = run(" OR ".join(tokens))
            widened = bool(rows)
        return [
            DocHit(
                section_id=f"{r['doc_id']}#{r['ordinal']}", doc_id=r["doc_id"],
                title=r["title"], language=r["language"], date=r["date"],
                rechtskraft=r["rechtskraft"], snippet=r["snip"] or "",
                source_url=r["source_url"], score=float(-r["rank"]), widened=widened,
            )
            for r in rows
        ]
