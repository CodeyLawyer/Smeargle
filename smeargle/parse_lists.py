"""Parser for the IGE cancellation (Löschungsverfahren) list page."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date as _date
from html import unescape
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup, NavigableString, Tag

_NUMBER_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_DATE_RE = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(\d{4})(?!\d)")
_LANG_RE = re.compile(r"\b(Deutsch|Fran[cç]ais|Italiano)\b", re.IGNORECASE)
_LANG_LABELS = {"deutsch": "Deutsch", "francais": "Français", "français": "Français", "italiano": "Italiano"}
_RECHTSKRAFT_RE = re.compile(
    r"noch\s+nicht\s+rechtskr(?:ä|ae|a)ftig"
    r"|pas\s+encore\s+ex(?:é|e)cutoire"
    r"|non\s+ancora\s+cresciut[ao]\s+in\s+giudicato",
    re.IGNORECASE,
)
_MARKER_FILENAME_RE = re.compile(r"noch_nicht_rechtskraeftig|pas_encore_executoire|non_ancora_cresciuta_in_giudicato", re.I)
_DECISION_PATH = "/loeschungsverfahren/"


@dataclass
class ListEntry:
    number: str
    date: str | None
    language_label: str | None
    url: str
    rechtskraft: str | None


def _parse_date(value: str | None) -> _date | None:
    if not value:
        return None
    m = _DATE_RE.fullmatch(value)
    if not m:
        return None
    try:
        return _date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def _sibling_text(a: Tag) -> str:
    parts: list[str] = []
    for sib in a.next_siblings:
        if isinstance(sib, NavigableString):
            parts.append(str(sib))
        else:
            break
    return "".join(parts)


def _first(regex: re.Pattern, *sources: str) -> re.Match | None:
    for s in sources:
        m = regex.search(s)
        if m:
            return m
    return None


def _parse_anchor(a: Tag, base_url: str) -> list[ListEntry]:
    href = (a.get("href") or "").strip()
    if not href:
        return []
    url = urljoin(base_url, href)
    path = urlparse(url).path
    if not path.lower().endswith(".pdf") or _DECISION_PATH not in path.lower():
        return []
    text = a.get_text(" ", strip=True)
    title = str(a.get("title") or "")
    filename = unquote(path.rsplit("/", 1)[-1])

    # Numbering order: href filename, link text, title (filename is authoritative).
    numbers: list[str] = []
    for source in (filename, text, title):
        numbers = list(dict.fromkeys(_NUMBER_RE.findall(source)))
        if numbers:
            break
    if not numbers:
        return []
    dm = _first(_DATE_RE, text, title, filename)
    date = dm.group(0) if dm else None
    lm = _LANG_RE.search(text)
    label = _LANG_LABELS[lm.group(1).lower()] if lm else None
    marked = (
        _RECHTSKRAFT_RE.search(text)
        or _RECHTSKRAFT_RE.search(title)
        or _RECHTSKRAFT_RE.search(_sibling_text(a))
        or _MARKER_FILENAME_RE.search(filename)
    )
    rk = "nicht_rechtskraeftig" if marked else None
    return [ListEntry(n, date, label, url, rk) for n in numbers]


def parse_loeschung_list(html: str, base_url: str) -> list[ListEntry]:
    """Extract decision entries; one entry per (url, number); multi-number PDFs yield one entry per number."""
    if not html or not html.strip():
        return []
    try:
        soup = BeautifulSoup(html, "html.parser")
        entries: list[ListEntry] = []
        seen: set[tuple[str, str]] = set()
        for a in soup.find_all("a", href=True):
            for entry in _parse_anchor(a, base_url):
                key = (entry.url, entry.number)
                if key in seen:
                    continue
                seen.add(key)
                entries.append(entry)
        return entries
    except Exception:  # hardened against malformed input
        return []


def dedupe_entries(entries: list[ListEntry]) -> list[ListEntry]:
    """One entry per number: the latest date wins (undated loses); ties keep the first."""
    best: dict[str, ListEntry] = {}
    for e in entries:
        cur = best.get(e.number)
        if cur is None:
            best[e.number] = e
            continue
        d_new, d_cur = _parse_date(e.date), _parse_date(cur.date)
        if d_new is not None and (d_cur is None or d_new > d_cur):
            best[e.number] = e
    return list(best.values())


# ---------------------------------------------------------------------------
# Widerspruchsentscheide (ph.ige.ch, JSF/PrimeFaces hit list)
# ---------------------------------------------------------------------------

_PH_DOC_PATH_RE = re.compile(r"^/ph/api/data/\d+/[0-9a-f]+$", re.IGNORECASE)
_PH_NUMBER_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,40}$")
_PH_META_RE = re.compile(r"\(\s*(\d{2}\.\d{2}\.\d{4})\s*,\s*([A-Za-z]{2})\s*\)")
_PH_LANGS = {"de": "de", "fr": "fr", "it": "it"}
_PH_STATUS_ICON_RE = re.compile(r"/(success|error|unknown)\.png", re.IGNORECASE)
_PH_PAGE_OF_RE = re.compile(r"(\d+)\s+\D+?\s*(\d+)\s*$")
_PH_ROWCOUNT_RE = re.compile(r"rowCount\s*:\s*(\d+)")
_PH_ROWS_RE = re.compile(r"paginator\s*:\s*\{[^}]*?\brows\s*:\s*(\d+)")
_VIEWSTATE_INPUT_RE = re.compile(r'name="javax\.faces\.ViewState"[^>]*?value="([^"]*)"')


@dataclass
class WiderspruchEntry:
    """One hit row as shown by the IGE hit list (published data only)."""

    number: str
    date: str | None  # TT.MM.JJJJ as shown
    language: str | None  # de|fr|it as shown in the row ("(28.07.2026, DE)")
    url: str  # PDF link of the row (no session needed)
    attacker: str = ""  # shown text of the opposing mark ("" if the mark is an image)
    defender: str = ""  # shown text of the contested mark
    status_icon: str | None = None  # success|error|unknown (opposition outcome icon, NOT Rechtskraft)
    classes: str | None = None  # "Betroffene Klassen" as shown
    themes: str | None = None  # "Themen" as shown
    row_index: int | None = None  # absolute row index of the hit list (data-ri), if present


def _ph_clean(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


def _ph_after_label(span: Tag | None) -> str | None:
    if span is None:
        return None
    txt = _ph_clean(span.get_text(" ", strip=True))
    _, _, rest = txt.partition(":")
    return rest.strip() or None


_PH_UNLINKED_RE = re.compile(r"Entscheid-Nr\.?\s*(\S{1,41})")


def parse_unlinked_rows(html: str) -> list[tuple[int | None, str]]:
    """Hit rows that name a decision number but carry no link (nothing to fetch, e.g. a
    decision listed before its document is published): (row index, number)."""
    if not html or not html.strip():
        return []
    try:
        soup = BeautifulSoup(html, "html.parser")
        out: list[tuple[int | None, str]] = []
        for tr in soup.find_all("tr", attrs={"data-ri": True}):
            cells = tr.find_all("td", recursive=False)
            if len(cells) < 4 or cells[3].find("a", href=True) is not None:
                continue
            m = _PH_UNLINKED_RE.search(_ph_clean(cells[3].get_text(" ", strip=True)))
            if m:
                ri = str(tr.get("data-ri", ""))
                out.append((int(ri) if ri.isdigit() else None, m.group(1)))
        return out
    except Exception:  # hardened against malformed input
        return []


def parse_widerspruch_rows(html: str, base_url: str) -> list[WiderspruchEntry]:
    """Hit rows from a full hit-list page or from the HTML fragment of a paginator response.
    Rows without a valid decision link or number are skipped."""
    if not html or not html.strip():
        return []
    try:
        soup = BeautifulSoup(html, "html.parser")
        out: list[WiderspruchEntry] = []
        for tr in soup.find_all("tr", attrs={"data-ri": True}):
            cells = tr.find_all("td", recursive=False)
            if len(cells) < 4:
                continue
            comment = cells[3]
            a = comment.find("a", href=True)
            if a is None:
                continue
            url = urljoin(base_url, a["href"].strip())
            if not _PH_DOC_PATH_RE.match(urlparse(url).path):
                continue
            number = _ph_clean(a.get_text(" ", strip=True))
            if not _PH_NUMBER_RE.match(number):
                continue
            meta = _PH_META_RE.search(_ph_clean(_sibling_text(a)))
            date = meta.group(1) if meta else None
            lang = _PH_LANGS.get(meta.group(2).lower()) if meta else None
            icon = None
            img = cells[2].find("img")
            if img is not None:
                m = _PH_STATUS_ICON_RE.search(img.get("src") or "")
                icon = m.group(1).lower() if m else None
            classes = themes = None
            for span in comment.find_all("span"):
                sid = str(span.get("id") or "")
                if sid.endswith(":niceClasses"):
                    classes = _ph_after_label(span)
                elif sid.endswith(":themes"):
                    themes = _ph_after_label(span)
            out.append(WiderspruchEntry(
                number=number, date=date, language=lang, url=url,
                attacker=_ph_clean(cells[0].get_text(" ", strip=True)),
                defender=_ph_clean(cells[1].get_text(" ", strip=True)),
                status_icon=icon, classes=classes, themes=themes,
                row_index=int(tr["data-ri"]) if str(tr.get("data-ri", "")).isdigit() else None,
            ))
        return out
    except Exception:  # hardened against malformed input
        return []


@dataclass
class PhPaging:
    total_hits: int | None
    rows_per_page: int | None
    total_pages: int | None


def parse_ph_paging(html: str) -> PhPaging:
    """Hit count, rows per page and page count of a hit-list page (None if not present)."""
    total = rows = pages = None
    m = _PH_ROWCOUNT_RE.search(html or "")
    if m:
        total = int(m.group(1))
    m = _PH_ROWS_RE.search(html or "")
    if m:
        rows = int(m.group(1))
    try:
        soup = BeautifulSoup(html or "", "html.parser")
        cur = soup.find(class_="ui-paginator-current")
        if cur is not None:
            m = _PH_PAGE_OF_RE.search(_ph_clean(cur.get_text(" ", strip=True)))
            if m:
                pages = int(m.group(2))
    except Exception:
        pass
    if pages is None and total is not None and rows:
        pages = -(-total // rows)
    return PhPaging(total, rows, pages)


def parse_viewstate(text: str) -> str | None:
    """javax.faces.ViewState from a full page (hidden input) or a JSF partial response."""
    if not text:
        return None
    m = re.search(r'<update id="[^"]*javax\.faces\.ViewState[^"]*"\s*>\s*<!\[CDATA\[(.*?)\]\]>', text, re.S)
    if m:
        return m.group(1)
    m = _VIEWSTATE_INPUT_RE.search(text)
    return unescape(m.group(1)) if m else None


def parse_partial_response(text: str) -> list[str]:
    """HTML fragments (CDATA contents of <update> elements, except ViewState) of a JSF
    partial response."""
    return [
        m.group(2)
        for m in re.finditer(r'<update id="([^"]*)"\s*>\s*<!\[CDATA\[(.*?)\]\]>', text or "", re.S)
        if "javax.faces.ViewState" not in m.group(1)
    ]
