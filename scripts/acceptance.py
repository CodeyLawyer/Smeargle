"""Acceptance runner: example questions against a locally built Smeargle index.

    python scripts/acceptance.py --db <dir-or-file>/smeargle.db [--questions docs/acceptance/questions.md]
                                 [--limit 10] [--max-miss-share 0.25] [--filter-language]

Question file format (Markdown; only table rows are read, everything else is ignored):

    | Nr | Sprache | Typ | Frage | Suchanfrage | Erwartet |

- Nr: unique label. Sprache: de|fr|it (language of the question; only used as a filter with
  --filter-language, otherwise the search runs across all languages like an agent would).
- Typ: `decision`, `decision:<Typ>` (e.g. `decision:Löschung`, `decision:Widerspruch`) or
  `guideline:<area>` (marken|patente|designs).
- Frage: the question as a specialist would ask it (documentation only).
- Suchanfrage: the search string an agent would send to search_decisions/search_guidelines.
- Erwartet: `;`-separated items, `id=<decision id | section id | guideline doc id>` and/or
  `kw=<keyword>`. A question is a hit if ANY item matches one of the top --limit results:
  an id equals the result id (an id without `#` matches every section of that document);
  a keyword occurs (case-insensitive) in the title/heading or snippet. Empty = not yet
  answered: the question is skipped and not counted.

Output: per question hit JA/NEIN and the rank of the first expected hit, then the share of
evaluated questions without hit. That share is the criterion for adding embeddings; the
threshold is the client's decision and is given via --max-miss-share.
Only ids, ranks and counts are printed, never decision text or snippets.

Exit code: 0 = miss share <= threshold, 1 = above it, 2 = input error (file, database, format).
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from smeargle import queries
from smeargle.config import db_path
from smeargle.store import Store, StoreNotReady

DEFAULT_QUESTIONS = Path(__file__).resolve().parent.parent / "docs" / "acceptance" / "questions.md"
# Placeholder only: the real threshold is the client's decision (docs/acceptance/run.md).
DEFAULT_MAX_MISS_SHARE = 0.25
LANGUAGES = ("de", "fr", "it")
AREAS = ("marken", "patente", "designs")
_NCOLS = 6


class QuestionFileError(ValueError):
    """The question file is malformed (message names the row)."""


@dataclass
class Question:
    nr: str
    language: str
    kind: str  # decision | guideline
    subtype: str | None  # decision type filter
    area: str | None  # guideline area
    text: str
    query: str
    ids: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)


@dataclass
class Result:
    question: Question
    hit: bool = False
    rank: int | None = None
    returned: int = 0
    skipped: bool = False
    error: str | None = None


@dataclass
class Summary:
    total: int
    evaluated: int
    skipped: int
    hits: int
    misses: int
    miss_share: float


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_separator(cells: list[str]) -> bool:
    return all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells)


def parse_questions(text: str) -> list[Question]:
    questions: list[Question] = []
    seen: set[str] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            continue
        cells = _cells(line)
        if _is_separator(cells) or (cells and cells[0].lower() == "nr"):
            continue
        where = f"Zeile {lineno}"
        if len(cells) != _NCOLS:
            raise QuestionFileError(f"{where}: {_NCOLS} Spalten erwartet, {len(cells)} gefunden")
        nr, lang, typ, frage, query, expect = cells
        if not nr or nr in seen:
            raise QuestionFileError(f"{where}: Nr fehlt oder doppelt ({nr!r})")
        seen.add(nr)
        lang = lang.lower()
        if lang not in LANGUAGES:
            raise QuestionFileError(f"{where}: Sprache {lang!r} unbekannt (de|fr|it)")
        kind, _, rest = typ.partition(":")
        kind, rest = kind.strip().lower(), rest.strip()
        subtype = area = None
        if kind == "decision":
            subtype = rest or None
        elif kind == "guideline":
            area = rest.lower()
            if area not in AREAS:
                raise QuestionFileError(f"{where}: guideline braucht eine Area ({'|'.join(AREAS)})")
        else:
            raise QuestionFileError(f"{where}: Typ {typ!r} unbekannt (decision|guideline:<area>)")
        if not query:
            raise QuestionFileError(f"{where}: Suchanfrage fehlt")
        ids: list[str] = []
        kws: list[str] = []
        for item in (p.strip() for p in expect.split(";")):
            if not item:
                continue
            key, sep, val = item.partition("=")
            key, val = key.strip().lower(), val.strip()
            if not sep or not val or key not in ("id", "kw"):
                raise QuestionFileError(f"{where}: Erwartet {item!r} muss id=... oder kw=... sein")
            (ids if key == "id" else kws).append(val)
        questions.append(Question(nr, lang, kind, subtype, area, frage, query, ids, kws))
    return questions


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).casefold()


def _matches(q: Question, hit: dict) -> bool:
    hid = hit.get("id", "")
    for want in q.ids:
        if hid == want or ("#" not in want and hid.split("#", 1)[0] == want):
            return True
    if q.keywords:
        raw = " ".join(str(hit.get(k) or "") for k in ("title", "heading", "snippet"))
        hay = _norm(re.sub(r"[\[\]…]", "", raw))
        if any(_norm(k) in hay for k in q.keywords):
            return True
    return False


def evaluate(store: Store, q: Question, *, limit: int = 10, filter_language: bool = False) -> Result:
    res = Result(q)
    if not q.ids and not q.keywords:
        res.skipped = True
        return res
    lang = q.language if filter_language else None
    if q.kind == "decision":
        out = queries.search_decisions(store, q.query, language=lang, type=q.subtype, limit=limit)
    else:
        out = queries.search_guidelines(store, q.query, q.area, language=lang, limit=limit)
    if "error" in out:
        res.error = f"{out['error']}: {out.get('message', '')}"
        return res
    hits = out["hits"]
    res.returned = len(hits)
    for rank, h in enumerate(hits, 1):
        if _matches(q, h):
            res.hit, res.rank = True, rank
            break
    return res


def run_questions(
    store: Store, questions: Sequence[Question], *, limit: int = 10, filter_language: bool = False
) -> list[Result]:
    return [evaluate(store, q, limit=limit, filter_language=filter_language) for q in questions]


def summarise(results: Sequence[Result]) -> Summary:
    done = [r for r in results if not r.skipped]
    hits = sum(1 for r in done if r.hit)
    misses = len(done) - hits
    share = misses / len(done) if done else 0.0
    return Summary(len(results), len(done), len(results) - len(done), hits, misses, share)


def _resolve_db(arg: str) -> Path:
    p = Path(arg)
    return db_path(p) if p.is_dir() else p


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="acceptance", description="Akzeptanzfragen gegen einen lokalen Index")
    ap.add_argument("--db", required=True, help="smeargle.db oder Datenordner")
    ap.add_argument("--questions", default=str(DEFAULT_QUESTIONS))
    ap.add_argument("--limit", type=int, default=10, help="Top-N je Frage (Standard 10)")
    ap.add_argument("--max-miss-share", type=float, default=DEFAULT_MAX_MISS_SHARE,
                    help="Schwelle fuer den Anteil Fragen ohne Treffer (Platzhalter, Betreiber legt fest)")
    ap.add_argument("--filter-language", action="store_true", help="Sprachfilter = Sprache der Frage")
    args = ap.parse_args(argv)

    try:
        questions = parse_questions(Path(args.questions).read_text(encoding="utf-8"))
    except (OSError, QuestionFileError) as e:
        print(f"Fehler Fragendatei: {e}", file=sys.stderr)
        return 2
    if not questions:
        print("Fehler Fragendatei: keine Fragen gefunden", file=sys.stderr)
        return 2
    try:
        store = Store(_resolve_db(args.db), read_only=True)
    except StoreNotReady as e:
        print(f"Fehler Index: {e}", file=sys.stderr)
        return 2
    try:
        results = run_questions(store, questions, limit=args.limit, filter_language=args.filter_language)
    finally:
        store.close()

    for r in results:
        q = r.question
        label = f"[{q.nr}] {q.language} {q.kind}{':' + (q.subtype or q.area or '') if (q.subtype or q.area) else ''}"
        if r.skipped:
            print(f"{label}: uebersprungen (keine Erwartung eingetragen)")
        elif r.error:
            print(f"{label}: FEHLER {r.error}")
        elif r.hit:
            print(f"{label}: JA (Rang {r.rank} von {r.returned})")
        else:
            print(f"{label}: NEIN ({r.returned} Treffer, kein erwarteter dabei)")
    s = summarise(results)
    if s.evaluated == 0:
        print("Fehler: keine auswertbare Frage (alle ohne Erwartung)", file=sys.stderr)
        return 2
    print(
        f"\nAusgewertet {s.evaluated} von {s.total} Fragen ({s.skipped} uebersprungen): "
        f"{s.hits} mit Treffer, {s.misses} ohne Treffer = {s.miss_share:.0%} ohne Treffer "
        f"(Schwelle {args.max_miss_share:.0%}, Top-{args.limit})"
    )
    ok = s.miss_share <= args.max_miss_share
    print("Ergebnis: " + ("unter/gleich Schwelle (Exit 0)" if ok else "ueber Schwelle: Embeddings pruefen (Exit 1)"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
