"""PDF text extraction, language detection and sectioning of IGE documents.

Sections are built with ``doc_id=""`` because the split functions do not know the
document id; ingest rebuilds them with the real id (``dataclasses.replace``).
Section texts are exact, contiguous slices of the input, so concatenating them
reproduces the input text without loss.
"""
from __future__ import annotations

import datetime
import io
import re
import unicodedata
from typing import Literal

from langdetect import DetectorFactory, detect_langs
from langdetect.lang_detect_exception import LangDetectException
from pypdf import PdfReader

from smeargle.models import Section

DetectorFactory.seed = 0  # deterministic langdetect

# Below this many non-whitespace characters detection is too unreliable.
MIN_DETECT_CHARS = 30
MIN_DETECT_PROB = 0.6


_PAGE_NO = re.compile(r"^\s*(?:\d{1,4}|\d{1,4}\s*/\s*\d{1,4})\s*$")
REPEAT_MIN_PAGES = 4
REPEAT_SHARE = 0.3


_PAGE_LABEL = re.compile(
    r"^\s*(?:seite|page|pagina|s\.|p\.)\s*\d{1,4}(?:\s*(?:von|de|sur|di|/)\s*\d{1,4})?\s*$", re.I
)


def _line_key(line: str) -> str:
    return " ".join(line.split())


_LONE_BULLET = re.compile(r"^\s*[−–—\-•·]\s*$")
EDGE_LINES = 2  # running headers/footers sit in the first/last lines of a page
EDGE_MIN_PAGES = 5  # a page-edge line repeated on this many pages is a running header/footer
_EDGE_MAX_LEN = 100
_SENTENCE_END = (".", ":", ";", ",", "!", "?")


def _edge_keys(page: str) -> set[str]:
    lines = [_line_key(l) for l in page.splitlines() if l.strip()]
    return set(lines[:EDGE_LINES]) | set(lines[-EDGE_LINES:])


def _strip_noise(pages: list[str]) -> list[str]:
    """Drop bare page numbers/labels, lone bullet glyphs, identical lines repeating on >= 30 %
    of pages, and short non-sentence lines repeated at the page edge on >= 5 pages (per-part
    running headers such as 'Teil 6 - Widerspruchsverfahren')."""
    drop: set[str] = set()
    if len(pages) >= REPEAT_MIN_PAGES:
        counts: dict[str, int] = {}
        for page in pages:
            for key in {_line_key(l) for l in page.splitlines() if l.strip()}:
                counts[key] = counts.get(key, 0) + 1
        drop = {k for k, n in counts.items() if n >= REPEAT_SHARE * len(pages)}
        edge: dict[str, int] = {}
        for page in pages:
            for key in _edge_keys(page):
                edge[key] = edge.get(key, 0) + 1
        drop |= {
            k for k, n in edge.items()
            if n >= EDGE_MIN_PAGES and len(k) <= _EDGE_MAX_LEN and not k.endswith(_SENTENCE_END)
        }
    out = []
    for page in pages:
        kept = [
            l for l in page.splitlines(keepends=True)
            if not _PAGE_NO.match(l) and not _PAGE_LABEL.match(l) and not _LONE_BULLET.match(l) and (not l.strip() or _line_key(l) not in drop)
        ]
        out.append("".join(kept))
    return out


def extract_pdf_text(data: bytes, strip_repeating: bool = False) -> str:
    """Return the text layer of a PDF, or '' if it has none.

    Never raises: corrupt, encrypted-unreadable or non-PDF bytes also yield ''.
    With ``strip_repeating`` (guidelines) page headers/footers and bare page numbers
    are removed per page before joining (header removal needs >= 4 pages).
    """
    try:
        reader = PdfReader(io.BytesIO(data))
        parts = [(page.extract_text() or "") for page in reader.pages]
    except Exception:  # noqa: BLE001 - any parser failure means "no usable text"
        return ""
    if strip_repeating:
        parts = _strip_noise(parts)
    text = "\n".join(parts)
    return text if text.strip() else ""


_HYPHEN_BREAK = re.compile(r"(\w)-\n([a-zäöüéèàâêîôûçß])")


def repair_hyphenation(text: str) -> str:
    """Join words hyphenated at a line end ('Markenschutz-<newline>gesetzes').

    Only when the next line starts lowercase; '-' before an uppercase letter or digit is a
    real compound and stays.
    """
    return _HYPHEN_BREAK.sub(r"\1\2", text)


def detect_language(text: str) -> Literal["de", "fr", "it", "unknown"]:
    """Detect de/fr/it; 'unknown' for short text (< MIN_DETECT_CHARS), other languages or low confidence."""
    if len(re.sub(r"\s+", "", text or "")) < MIN_DETECT_CHARS:
        return "unknown"
    try:
        best = detect_langs(text)[0]
    except LangDetectException:
        return "unknown"
    if best.lang in ("de", "fr", "it") and best.prob >= MIN_DETECT_PROB:
        return best.lang  # type: ignore[return-value]
    return "unknown"


def _lines(text: str) -> list[str]:
    """Split into lines keeping line terminators, so ''.join(lines) == text."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def _norm(line: str) -> str:
    s = unicodedata.normalize("NFKD", line)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.strip().lower()


def _build(
    lines: list[str], starts: list[tuple[int, str]], extra: dict[int, int] | None = None
) -> list[Section]:
    """Cut lines at the given (line index, kind) starts; prepend an 'other' preamble."""
    if not starts or starts[0][0] > 0:
        starts = [(0, "other")] + starts
    sections: list[Section] = []
    for n, (idx, kind) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        body = "".join(lines[idx:end])
        heading = None
        if kind != "other":
            n_head = 1 + (extra or {}).get(idx, 0)
            heading = " ".join(l.strip() for l in lines[idx : idx + n_head])
        sections.append(Section(doc_id="", ordinal=n, kind=kind, heading=heading, text=body))
    return sections


_NUM = r"(?:[ivx]+\.|[a-z]\.|\d+\.)?\s*"  # optional "I." / "A." / "1." (matched on lowercase)
_SACH = re.compile(rf"^{_NUM}(sachverhalt|faits|fatti|en fait|in fatto)\b")
# Whole-line headings only: "considerants suivants." ends a FR Faits paragraph.
_ERW = re.compile(
    rf"^{_NUM}(erwagungen|erwagung|considerants|en droit|considerandi|in diritto)\s*:?$"
)
_ROMAN = re.compile(r"^[ivx]+\.\s+\S")
# Phrases ("Aus diesen Gründen ...") may start a line; bare words only count as a heading
# line on their own, since "Dispositiv des Entscheids ..." also occurs in running text.
_DISP = re.compile(
    r"^(?:aus diesen grunden|pour ces motifs|per questi motivi)\b"
    r"|^(?:[ivx]+\.\s*)?(?:dispositiv|dispositif|dispositivo)\s*:?$"
)
# A long line starting with the phrase only counts if the verdict verb follows within 2 lines.
_VERDICT = re.compile(r"\b(verfugt|decide|deciso)\b")
_MAX_HEADING = 100


def split_decision(text: str, language: str) -> list[Section]:
    """Split a decision into sachverhalt / erwaegungen / dispositiv (+ 'other' preamble).

    Heading wording is matched for de, fr and it at once (``language`` is accepted for
    API symmetry; patterns are tolerant of case, numbering and diacritics and the
    wording sets do not collide). Without any heading: one 'other' section.
    """
    lines = _lines(text)
    if not lines:
        return []
    norm = [_norm(l) if len(l.strip()) <= _MAX_HEADING else "" for l in lines]

    sach = next((i for i, n in enumerate(norm) if n and _SACH.match(n)), None)
    disp = None
    for i in range(len(norm) - 1, -1, -1):
        if norm[i] and _DISP.match(norm[i]):
            near = " ".join(norm[i : i + 3])
            if len(norm[i]) <= 40 or _VERDICT.search(near):
                disp = i
                break
    erw = None
    for i, n in enumerate(norm):
        if not n:
            continue
        if _ERW.match(n):
            erw = i
            break
        if sach is not None and i > sach and _ROMAN.match(n) and not _SACH.match(n):
            erw = i
            break

    found: list[tuple[int, str]] = []
    for idx, kind in sorted(
        (c for c in ((sach, "sachverhalt"), (erw, "erwaegungen"), (disp, "dispositiv")) if c[0] is not None)
    ):
        if not found or idx > found[-1][0]:
            found.append((idx, kind))
    return _build(lines, found)


_GUIDE_HEAD = re.compile(r"^(\d+(?:\.\d+)+)\.?\s+(\S.*)$|^(\d{1,2})\.\s+(\S.*)$")
_LEADER = re.compile(r"(?:\.{3,}|…|(?:\.\s){3,})\s*\d*\s*$")
_TRAIL_NUM = re.compile(r"\s\d{1,4}$")
_MIN_SECTION = 80
# A heading ending in one of these words (de/fr/it) continues on the next line.
_CONNECTORS = frozenset(
    "und oder wegen von vom im in zur zum zu des der die das bei mit für nach auf an als "
    "et ou de du des la le les pour en au aux sur dans e o di del della dei per nel nella".split()
)


def _guide_heading(line: str) -> bool:
    s = line.strip()
    m = _GUIDE_HEAD.match(s)
    if not m or len(s) > _MAX_HEADING:
        return False
    title = m.group(2) or m.group(4)
    if m.group(3) is not None and len(s) > 60:  # single-level "N." must be short
        return False
    if s[-1] in ".:!?;,":  # sentence / list item
        return False
    if _TRAIL_NUM.search(s) or _LEADER.search(s):  # table-of-contents line
        return False
    return title[0].isupper()


def _depth(line: str) -> int:
    m = _GUIDE_HEAD.match(line.strip())
    return m.group(1).count(".") + 1 if m and m.group(1) else 1


_TOC_LINE = re.compile(r"^\S.{2,118}\S\s+\d{1,4}$|^\S.{0,110}(?:\.{3,}|…)\s*\d{0,4}$")
TOC_MIN_LINES = 8  # page-number-terminated lines needed to call a run a table of contents
_TOC_MAX_GAP = 3  # non-TOC lines tolerated inside the run (wrapped entries)
_TOC_MAX_START = 0.3  # the TOC must start within the first 30 % of the lines


def drop_front_matter(text: str) -> str:
    """Remove cover page and table of contents of a guideline: everything up to the end of
    the first dense run of page-number-terminated lines near the start. Returns the text
    unchanged if no such run exists or nothing would be left."""
    lines = _lines(text)
    toc = [i for i, l in enumerate(lines) if _TOC_LINE.match(l.strip())]
    run: list[int] = []
    for i in toc:
        gap = sum(1 for l in lines[run[-1] + 1 : i] if l.strip()) if run else 0
        if run and gap > _TOC_MAX_GAP:
            if len(run) >= TOC_MIN_LINES:
                break
            run = []
        run.append(i)
    if len(run) < TOC_MIN_LINES or run[0] > _TOC_MAX_START * len(lines):
        return text
    rest = "".join(lines[run[-1] + 1 :])
    return rest if rest.strip() else text


def split_guideline(text: str, drop_toc: bool = True) -> list[Section]:
    """Split guideline text at numbered headings ('1.', '1.2.3 Title'); kind 'section'.

    The heading line (plus a wrapped lowercase continuation line) stays in ``heading``
    and in ``text``. Not headings: lines ending in a page number or dotted leaders (table
    of contents), lines ending in sentence punctuation (list items), and single-level
    numbers of 3+ digits (years). Sections under 80 characters are merged into the
    previous one (no text is lost). Text before the first heading is an 'other' section.
    With ``drop_toc`` (default) cover page and table of contents are cut off first
    (``drop_front_matter``); the rest is returned without loss.
    """
    if drop_toc:
        text = drop_front_matter(text)
    lines = _lines(text)
    if not lines:
        return []
    starts: list[tuple[int, str]] = []
    extra: dict[int, int] = {}
    for i, l in enumerate(lines):
        if not _guide_heading(l):
            continue
        starts.append((i, "section"))
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        last = l.strip().rsplit(None, 1)[-1].lower()
        if (
            nxt
            and (nxt[0].islower() or last in _CONNECTORS)
            and not _GUIDE_HEAD.match(nxt)
            and len(nxt) <= 80
            and nxt[-1] not in ".:!?;,"
            and not _TRAIL_NUM.search(nxt)
        ):
            extra[i] = 1
    kept: list[tuple[int, str]] = []
    for n, (idx, kind) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        if len("".join(lines[idx:end])) < _MIN_SECTION and (kept or idx > 0):
            deeper = n + 1 < len(starts) and _depth(lines[starts[n + 1][0]]) > _depth(lines[idx])
            if not deeper:
                continue
        kept.append((idx, kind))
    return _build(lines, kept, extra)


_MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6,
    "juli": 7, "august": 8, "september": 9, "oktober": 10, "november": 11, "dezember": 12,
}
_ED_KEYWORD = r"(?:Bern|Stand|Ausgabe|Fassung|gültig\s+ab|in\s+Kraft(?:\s+ab)?|Version)"
_ED_NUMERIC = re.compile(
    _ED_KEYWORD + r"\s*[,:]?\s*(?:vom\s+|per\s+)?(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})", re.IGNORECASE
)
_ED_WORDS = re.compile(
    _ED_KEYWORD + r"\s*[,:]?\s*(?:vom\s+|per\s+)?(\d{1,2})\.?\s+([A-Za-zäÄ]+)\s+(\d{4})", re.IGNORECASE
)
_EDITION_SCAN_CHARS = 4000


def parse_edition(text: str) -> str | None:
    """Edition date of a guideline PDF as 'DD.MM.YYYY', read from the cover (first 4000
    characters), e.g. 'Bern, 1.1.2026' or 'Stand: 1. Juli 2023'. A date counts only if a
    keyword (Bern, Stand, Ausgabe, Fassung, gültig ab, in Kraft, Version) stands right in front
    of it, so other dates on the cover are not mistaken for it. None if nothing matches."""
    head = (text or "")[:_EDITION_SCAN_CHARS]
    candidates: list[tuple[int, int, int, int]] = []
    for m in _ED_NUMERIC.finditer(head):
        candidates.append((m.start(), int(m[1]), int(m[2]), int(m[3])))
    for m in _ED_WORDS.finditer(head):
        month = _MONTHS.get(m[2].lower())
        if month:
            candidates.append((m.start(), int(m[1]), month, int(m[3])))
    for _, d, mo, y in sorted(candidates):
        try:
            datetime.date(y, mo, d)
        except ValueError:
            continue
        if 1990 <= y <= 2100:
            return f"{d:02d}.{mo:02d}.{y}"
    return None
