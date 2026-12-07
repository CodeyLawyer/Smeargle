"""Hit-list access to the Widerspruchsentscheide in ph.ige.ch, via the documented web UI only.

Flow (what a browser does): GET the start page (session cookie + ViewState), submit the
opposition search form (normal JSF form POST, language filter set), then page through the hit
list with the UI's own paginator Ajax request (PrimeFaces DataTable "page" event). Nothing else
is called; all requests go through the injected polite client.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from smeargle.fetch import FetchError
from smeargle.parse_lists import (
    PhPaging,
    WiderspruchEntry,
    parse_partial_response,
    parse_ph_paging,
    parse_unlinked_rows,
    parse_viewstate,
    parse_widerspruch_rows,
)

PH_HOME = "https://ph.ige.ch/"
PH_ACTION = "https://ph.ige.ch/ph/index.xhtml"
FORM_ID = "phtoolForm"
TABLE_ID = "phtoolForm:tabView:oppositionResults"
SEARCH_BUTTON_SUFFIX = ":oppositionSearch"
LANGUAGE_FIELD = "phtoolForm:tabView:oppositionLanguageSelect"
# (value of the UI's language drop-down, language code)
LANGUAGE_FILTERS: tuple[tuple[str, str], ...] = (("GERMAN", "de"), ("FRENCH", "fr"), ("ITALIAN", "it"))
MAX_PAGES = 1000  # sanity bound (157 pages for German at 20 rows)
_AJAX_HEADERS = {
    "Faces-Request": "partial/ajax",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/xml, text/xml, */*; q=0.01",
}


class PhSearchError(Exception):
    """The hit list could not be read as expected (HTTP error or unexpected layout)."""


class PhListMismatch(PhSearchError):
    """All pages were read, but the row count differs slightly from the reported hit count.
    `minor`: within MISMATCH_TOLERANCE of the total; the rows read are usable and the
    difference is only a warning (a single row skipped or a list that moved while paging)."""

    def __init__(self, message: str, minor: bool):
        super().__init__(message)
        self.minor = minor


MISMATCH_TOLERANCE = 0.001  # share of the reported hits (3139 hits -> 3 rows)


@dataclass
class PhPage:
    number: int
    entries: list[WiderspruchEntry]
    paging: PhPaging
    unlinked: list[tuple[int | None, str]] = field(default_factory=list)  # listed, no document link


def build_search_form(html: str, language_value: str) -> dict[str, str]:
    """Serialise the search form like a browser (all fields, defaults as shown), with the
    language filter set and the opposition search button as submitter."""
    soup = BeautifulSoup(html or "", "html.parser")
    form = soup.find("form", id=FORM_ID)
    if form is None:
        raise PhSearchError("search form not found")
    data: dict[str, str] = {}
    button: tuple[str, str] | None = None
    for el in form.find_all(["input", "select", "textarea", "button"]):
        name = el.get("name")
        if not name or el.has_attr("disabled"):
            continue
        if el.name == "button":
            if el.get("type") == "submit" and name.endswith(SEARCH_BUTTON_SUFFIX):
                button = (name, el.get_text(" ", strip=True))
            continue
        if el.name == "select":
            opts = el.find_all("option")
            chosen = next((o for o in opts if o.has_attr("selected")), opts[0] if opts else None)
            if chosen is not None:
                data[name] = chosen.get("value", chosen.get_text(strip=True))
            continue
        typ = (el.get("type") or "text").lower()
        if typ in ("button", "submit", "image", "reset", "file"):
            continue
        if typ in ("checkbox", "radio"):
            if el.has_attr("checked"):
                v = el.get("value")
                value = "on" if v in (None, "None") else v
                if name in data and typ == "checkbox":
                    continue  # one value per name suffices for the (single-valued) form
                data[name] = value
            continue
        v = el.get("value")
        data[name] = "" if v is None else v
    if "javax.faces.ViewState" not in data:
        raise PhSearchError("ViewState not found")
    if button is None:
        raise PhSearchError("opposition search button not found")
    data[LANGUAGE_FIELD] = language_value
    data[button[0]] = button[1]
    return data


def _check(resp, what: str) -> None:
    if resp.status_code != 200:
        raise PhSearchError(f"{what}: HTTP {resp.status_code}")


def _mismatch_detail(seen: list[int | None], total: int) -> str:
    """Which hit rows were not read (by the site's own row index), to tell a row our parser
    skipped from a list that changed while it was paged. Bounded; empty if indices are unusable."""
    idx = [i for i in seen if i is not None]
    if len(idx) != len(seen):
        return "; some rows without index"
    missing = sorted(set(range(total)) - set(idx))
    dup = len(idx) - len(set(idx))
    parts = []
    if missing:
        parts.append(f"missing row indices {missing[:10]}" + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else ""))
    if dup:
        parts.append(f"{dup} duplicate rows")
    beyond = [i for i in idx if i >= total]
    if beyond:
        parts.append(f"{len(beyond)} rows beyond the reported total")
    return "; " + ", ".join(parts) if parts else ""


def iter_hit_pages(client, language_value: str) -> Iterator[PhPage]:
    """Yield the hit-list pages (page 1 from the search POST, the rest from the paginator).
    FetchError/HTTP problems raise PhSearchError after the pages already yielded;
    RunAborted (and other non-fetch exceptions) propagate unchanged."""
    try:
        home = client.get(PH_HOME)
        _check(home, "start page")
        form = build_search_form(home.text, language_value)
        resp = client.post(PH_ACTION, form)
        _check(resp, "search")
    except FetchError as e:
        raise PhSearchError(f"search: {e}") from e
    entries = parse_widerspruch_rows(resp.text, PH_ACTION)
    paging = parse_ph_paging(resp.text)
    if not entries:
        if paging.total_hits == 0:
            return
        raise PhSearchError("search result has no hit rows (layout changed?)")
    unlinked = parse_unlinked_rows(resp.text)
    yield PhPage(1, entries, paging, list(unlinked))
    total = paging.total_hits
    if total is None:
        raise PhSearchError("paging info missing on the first page (layout changed?)")
    if paging.total_pages is None and total > len(entries):
        raise PhSearchError(
            f"paging info missing: {total} hits but only {len(entries)} rows on the first page"
        )
    pages = paging.total_pages or 1
    if pages > MAX_PAGES:
        raise PhSearchError(f"implausible page count {pages}")
    rows = paging.rows_per_page or len(entries)
    rows_read = len(entries)
    seen_idx: list[int | None] = [e.row_index for e in entries]
    viewstate = parse_viewstate(resp.text) or form["javax.faces.ViewState"]
    base = {k: v for k, v in form.items() if not k.endswith(SEARCH_BUTTON_SUFFIX)}
    for page in range(2, pages + 1):
        data = dict(base)
        data.update({
            "javax.faces.partial.ajax": "true",
            "javax.faces.source": TABLE_ID,
            "javax.faces.partial.execute": TABLE_ID,
            "javax.faces.partial.render": TABLE_ID,
            "javax.faces.behavior.event": "page",
            "javax.faces.partial.event": "page",
            f"{TABLE_ID}_pagination": "true",
            f"{TABLE_ID}_first": str((page - 1) * rows),
            f"{TABLE_ID}_rows": str(rows),
            f"{TABLE_ID}_skipChildren": "true",
            f"{TABLE_ID}_encodeFeature": "true",
            TABLE_ID: TABLE_ID,
            "javax.faces.ViewState": viewstate,
        })
        try:
            r = client.post(PH_ACTION, data, headers=_AJAX_HEADERS)
            _check(r, f"page {page}")
        except FetchError as e:
            raise PhSearchError(f"page {page}: {e}") from e
        rows_here: list[WiderspruchEntry] = []
        unlinked_here: list[tuple[int | None, str]] = []
        for frag in parse_partial_response(r.text):
            rows_here.extend(parse_widerspruch_rows(frag, PH_ACTION))
            unlinked_here.extend(parse_unlinked_rows(frag))
        if not rows_here:
            raise PhSearchError(f"page {page}: no hit rows in paginator response")
        first = (page - 1) * rows
        idx = [e.row_index for e in rows_here]
        if None not in idx and idx[0] != first:
            raise PhSearchError(
                f"page {page}: paginator returned rows from offset {idx[0]}, expected {first}"
            )
        viewstate = parse_viewstate(r.text) or viewstate
        rows_read += len(rows_here)
        seen_idx.extend(e.row_index for e in rows_here)
        unlinked.extend(unlinked_here)
        yield PhPage(page, rows_here, paging, unlinked_here)
    if unlinked and len(unlinked) <= int(total * MISMATCH_TOLERANCE):
        # listed without a document link: accounted for, nothing to fetch. A larger share
        # stays unexplained (layout change?) and falls through to the count check.
        rows_read += len(unlinked)
        seen_idx.extend(i for i, _ in unlinked)
    if rows_read != total:
        raise PhListMismatch(
            f"read {rows_read} rows but the hit list reports {total} hits{_mismatch_detail(seen_idx, total)}",
            minor=abs(total - rows_read) <= int(total * MISMATCH_TOLERANCE))
