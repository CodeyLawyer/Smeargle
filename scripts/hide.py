"""Hide, unhide or erase documents of the Smeargle index by id (operator tool).

Run in the crawler container (it holds the writable connection):

    docker compose exec crawler python scripts/hide.py hide <id> [<id> ...] [--reason TEXT] [--purge --yes-really]
    docker compose exec crawler python scripts/hide.py unhide <id> [<id> ...]
    docker compose exec crawler python scripts/hide.py hide-source <source> [--reason TEXT]
    docker compose exec crawler python scripts/hide.py vacuum
    docker compose exec crawler python scripts/hide.py list

- hide: the document disappears from all tool responses. NOT erasure: text stays in the
  database (versions) and in backups.
- hide --purge --yes-really: erasure from the index: document, sections and all stored versions
  are deleted, the full-text index is merged, the file is vacuumed and the WAL truncated (see
  Store.vacuum), and a tombstone keeps the crawler from fetching the document again. Backups
  taken earlier still contain the text. If the vacuum fails (database busy), run
  `vacuum` again; it is idempotent.
- vacuum: only the final step (FTS merge, VACUUM, WAL truncate), for a retry.
- hide-source: hides the documents of a source (e.g. decision:Widerspruch) that are stored NOW.
  Documents ingested later stay visible until the command is run again; there is no per-source
  switch in the crawler.
- The reason (optional, keep it generic, never put personal data in it) and the date are stored
  in the meta table for the audit trail. Only counts and ids are printed, never document text.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from smeargle.config import Settings, db_path
from smeargle.store import Store

_MAX_REASON = 200


def _stamp(reason: str | None, action: str) -> str:
    date = datetime.now(timezone.utc).strftime("%d.%m.%Y")
    text = " ".join((reason or "").split())[:_MAX_REASON]
    return f"{date} {action}" + (f": {text}" if text else "")


def _hide_ids(store: Store, ids: Sequence[str], reason: str | None, purge: bool) -> tuple[int, list[str]]:
    done, missing = 0, []
    for doc_id in ids:
        if purge:
            ok = store.purge_document(doc_id)
            if ok:
                store.set_meta(f"hidden_log:{doc_id}", _stamp(reason, "purged"))
        else:
            ok = store.set_hidden(doc_id, True)
            if ok:
                store.set_meta(f"hidden_log:{doc_id}", _stamp(reason, "hidden"))
        if ok:
            done += 1
        else:
            missing.append(doc_id)
    return done, missing


def _vacuum(store: Store, out) -> int:
    try:
        store.vacuum()
    except sqlite3.OperationalError as exc:
        out(f"vacuum failed ({exc}); run `hide.py vacuum` again when the crawler is idle")
        return 1
    out("vacuumed")
    return 0


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None,
         out=print) -> int:
    parser = argparse.ArgumentParser(prog="hide", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hide", help="hide documents by id (or erase them with --purge)")
    h.add_argument("ids", nargs="+")
    h.add_argument("--reason", default=None)
    h.add_argument("--purge", action="store_true", help="erase instead of hide (irreversible)")
    h.add_argument("--yes-really", action="store_true", help="second confirmation required by --purge")
    u = sub.add_parser("unhide", help="make hidden documents visible again")
    u.add_argument("ids", nargs="+")
    hs = sub.add_parser("hide-source", help="hide all documents of a source stored now")
    hs.add_argument("source", help="e.g. decision:Widerspruch, guideline:patente")
    hs.add_argument("--reason", default=None)
    sub.add_parser("vacuum", help="retry the final erase step (FTS merge, VACUUM, WAL truncate)")
    sub.add_parser("list", help="list hidden documents (ids and audit notes, no texts)")
    args = parser.parse_args(argv)

    settings = Settings.from_env(os.environ if env is None else env, require_contact=False)
    path = db_path(settings.data_dir)
    if not path.is_file():
        out(f"no index at {path}")
        return 2
    if args.cmd == "hide" and args.purge and not args.yes_really:
        out("--purge deletes irreversibly; repeat with --yes-really to confirm")
        return 2
    store = Store(path)
    try:
        if args.cmd == "vacuum":
            return _vacuum(store, out)
        if args.cmd == "hide":
            done, missing = _hide_ids(store, args.ids, args.reason, args.purge)
            verb = "purged" if args.purge else "hidden"
            out(f"{verb}: {done}, not found: {len(missing)}")
            for m in missing:
                out(f"  not found: {m}")
            if args.purge:  # also when the id is already gone: this is the retry path
                if _vacuum(store, out) != 0:
                    return 1
            return 0 if not missing else 1
        if args.cmd == "unhide":
            n = sum(1 for i in args.ids if store.set_hidden(i, False))
            for i in args.ids:
                store.delete_meta(f"hidden_log:{i}")
            out(f"unhidden: {n}, not found: {len(args.ids) - n}")
            return 0 if n == len(args.ids) else 1
        if args.cmd == "hide-source":
            ids = [i for i in store.document_ids(args.source, include_hidden=False)]
            done, _ = _hide_ids(store, ids, args.reason, False)
            out(f"hidden: {done} documents of {args.source} (later additions stay visible)")
            return 0
        # list
        counts = store.hidden_counts()
        rows = [
            (r["id"], store.get_meta(f"hidden_log:{r['id']}") or "")
            for r in store.conn.execute("SELECT id FROM documents WHERE hidden=1 ORDER BY id")
        ]
        out(f"hidden documents: {sum(counts.values())}")
        for src, n in sorted(counts.items()):
            out(f"  {src}: {n}")
        for doc_id, note in rows:
            out(f"  {doc_id}  {note}".rstrip())
        purged = sorted(store.meta_with_prefix("purged:").items())
        out(f"purged documents: {len(purged)}")
        for doc_id, date in purged:
            out(f"  {doc_id}  {date}")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
