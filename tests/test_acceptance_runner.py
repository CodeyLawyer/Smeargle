"""Offline tests for scripts/acceptance.py against a small fixture index (no network)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from smeargle.models import Document, Section
from smeargle.store import Store

_SPEC = importlib.util.spec_from_file_location(
    "acceptance", Path(__file__).resolve().parent.parent / "scripts" / "acceptance.py"
)
acc = importlib.util.module_from_spec(_SPEC)
sys.modules["acceptance"] = acc
_SPEC.loader.exec_module(acc)

SECRET_BODY = "VOLLTEXT-GEHEIMNIS Nichtgebrauch der Marke nicht glaubhaft gemacht"

QUESTIONS = """\
# Titel (wird ignoriert)

Freitext wird ignoriert.

| Nr | Sprache | Typ | Frage | Suchanfrage | Erwartet |
|----|---------|-----|-------|-------------|----------|
| 1 | de | decision | Wann ist Nichtgebrauch glaubhaft? | Nichtgebrauch glaubhaft | id=loeschung-100001 |
| 2 | fr | decision:Löschung | Défaut d'usage ? | défaut d'usage | kw=défaut d'usage |
| 3 | de | guideline:marken | Was ist Verwechslungsgefahr? | Verwechslungsgefahr | id=richtlinie-marken-1#1 |
| 4 | de | decision | Gibt es nichts dazu? | Quantenchromodynamik | id=loeschung-100001 |
| 5 | it | decision | Terzo | uso effettivo | id=loeschung-100002; kw=effettivo |
| 6 | de | decision | Noch ohne Erwartung | Nichtgebrauch | |
"""


def _add_decision(store, number, language, text, title=None):
    doc_id = f"loeschung-{number}"
    store.upsert_document(
        Document(id=doc_id, kind="decision", type="Löschung", area=None, language=language,
                 title=title or f"Löschungsentscheid {number}", date="2024-03-01",
                 source_url=f"https://example.invalid/{number}.pdf", rechtskraft="rechtskraeftig"),
        [Section(doc_id, 0, "other", None, text)], text)


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "smeargle.db"
    s = Store(path)
    _add_decision(s, "100001", "de", SECRET_BODY)
    _add_decision(s, "100002", "de", "Nichtgebrauch Nichtgebrauch Nichtgebrauch")
    _add_decision(s, "100003", "fr", "Le défaut d'usage de la marque est établi.")
    _add_decision(s, "100004", "it", "L'uso effettivo del marchio non è provato.")
    s.upsert_document(
        Document(id="richtlinie-marken-1", kind="guideline", type=None, area="marken",
                 language="de", title="Richtlinien Marken", date=None,
                 source_url="https://example.invalid/m.pdf", rechtskraft=None),
        [Section("richtlinie-marken-1", 0, "other", "1. Allgemeines", "Einleitung ohne Bezug."),
         Section("richtlinie-marken-1", 1, "other", "2. Verwechslungsgefahr",
                 "Die Verwechslungsgefahr wird nach Zeichenaehnlichkeit geprueft.")],
        "Einleitung\nVerwechslungsgefahr",
    )
    s.close()
    return path


def test_parse_questions_table():
    qs = acc.parse_questions(QUESTIONS)
    assert [q.nr for q in qs] == ["1", "2", "3", "4", "5", "6"]
    q1, q2, q3, _, q5, q6 = qs
    assert (q1.language, q1.kind, q1.subtype, q1.query) == ("de", "decision", None, "Nichtgebrauch glaubhaft")
    assert q1.ids == ["loeschung-100001"] and q1.keywords == []
    assert (q2.kind, q2.subtype, q2.keywords) == ("decision", "Löschung", ["défaut d'usage"])
    assert (q3.kind, q3.area) == ("guideline", "marken")
    assert q5.ids == ["loeschung-100002"] and q5.keywords == ["effettivo"]
    assert q6.ids == [] and q6.keywords == []


@pytest.mark.parametrize("row", [
    "| 1 | xx | decision | F | S | id=a |",          # unknown language
    "| 1 | de | foo | F | S | id=a |",               # unknown type
    "| 1 | de | guideline | F | S | id=a |",         # guideline without area
    "| 1 | de | decision | F | S | zufall |",        # expectation without id=/kw=
    "| 1 | de | decision | F | | id=a |",            # empty search query
    "| 1 | de | decision | F | S |",                 # too few columns
])
def test_parse_questions_rejects_malformed_rows(row):
    header = "| Nr | Sprache | Typ | Frage | Suchanfrage | Erwartet |\n|--|--|--|--|--|--|\n"
    with pytest.raises(acc.QuestionFileError):
        acc.parse_questions(header + row + "\n")


def test_parse_questions_rejects_duplicate_nr():
    row = "| 1 | de | decision | F | S | id=a |\n"
    with pytest.raises(acc.QuestionFileError):
        acc.parse_questions(row + row)


def test_evaluate_hit_ranks_and_keywords(db):
    store = Store(db, read_only=True)
    try:
        res = {r.question.nr: r for r in acc.run_questions(store, acc.parse_questions(QUESTIONS))}
    finally:
        store.close()
    assert res["1"].hit and res["1"].rank is not None and res["1"].rank >= 1
    assert res["2"].hit and res["2"].rank == 1          # keyword in snippet of the FR decision
    assert res["3"].hit and res["3"].rank == 1          # guideline section id
    assert not res["4"].hit and res["4"].rank is None   # nothing matches
    assert res["5"].hit
    assert res["6"].skipped and not res["6"].hit        # no expectation yet


def test_summary_counts_and_miss_share(db):
    store = Store(db, read_only=True)
    try:
        results = acc.run_questions(store, acc.parse_questions(QUESTIONS))
    finally:
        store.close()
    s = acc.summarise(results)
    assert (s.total, s.evaluated, s.skipped, s.hits, s.misses) == (6, 5, 1, 4, 1)
    assert s.miss_share == pytest.approx(0.2)


def test_main_exit_codes_and_no_fulltext(db, tmp_path, capsys):
    qfile = tmp_path / "q.md"
    qfile.write_text(QUESTIONS, encoding="utf-8")
    # 1 miss of 5 = 20 %: passes at 25 %, fails at 10 %
    assert acc.main(["--db", str(db), "--questions", str(qfile), "--max-miss-share", "0.25"]) == 0
    out = capsys.readouterr().out
    assert "VOLLTEXT-GEHEIMNIS" not in out and "Nichtgebrauch der Marke nicht glaubhaft" not in out
    assert "20" in out
    assert acc.main(["--db", str(db), "--questions", str(qfile), "--max-miss-share", "0.1"]) == 1


def test_main_prints_per_question_line_with_rank(db, tmp_path, capsys):
    qfile = tmp_path / "q.md"
    qfile.write_text(QUESTIONS, encoding="utf-8")
    acc.main(["--db", str(db), "--questions", str(qfile)])
    lines = capsys.readouterr().out.splitlines()
    l2 = next(l for l in lines if l.startswith("[2]"))
    l4 = next(l for l in lines if l.startswith("[4]"))
    assert "JA" in l2 and "Rang 1" in l2
    assert "NEIN" in l4
    assert any("ohne Treffer" in l for l in lines)


def test_main_input_errors_return_2(db, tmp_path, capsys):
    bad = tmp_path / "bad.md"
    bad.write_text("| 1 | zz | decision | F | S | id=a |\n", encoding="utf-8")
    assert acc.main(["--db", str(db), "--questions", str(bad)]) == 2
    good = tmp_path / "good.md"
    good.write_text(QUESTIONS, encoding="utf-8")
    assert acc.main(["--db", str(tmp_path / "missing.db"), "--questions", str(good)]) == 2
    empty = tmp_path / "empty.md"
    empty.write_text("nur Text\n", encoding="utf-8")
    assert acc.main(["--db", str(db), "--questions", str(empty)]) == 2
