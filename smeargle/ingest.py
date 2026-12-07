"""Ingestion of IGE cancellation decisions (Löschungsentscheide) and guidelines (Richtlinien)."""
from __future__ import annotations

import dataclasses
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from smeargle.events import DRIFT_PENDING_PREFIX, ERROR, WARNING, Event
from smeargle.extract import (
    detect_language,
    extract_pdf_text,
    parse_edition,
    repair_hyphenation,
    split_decision,
    split_guideline,
)
from smeargle.fetch import FetchError
from smeargle.models import Document
from smeargle.parse_lists import ListEntry, WiderspruchEntry, parse_loeschung_list
from smeargle.ph_search import LANGUAGE_FILTERS, PhListMismatch, PhSearchError, iter_hit_pages
from smeargle.store import Store, normalise_date

log = logging.getLogger("smeargle.ingest")

LOESCHUNG_TYPE = "Löschung"
LOESCHUNG_SOURCE = f"decision:{LOESCHUNG_TYPE}"
WIDERSPRUCH_TYPE = "Widerspruch"
WIDERSPRUCH_SOURCE = f"decision:{WIDERSPRUCH_TYPE}"
# ph.ige.ch says nothing on finality ("Der Eintrag in der Datenbank sagt nichts darüber aus, ob
# ein Entscheid rechtskräftig ist"), so the status of every Widerspruchsentscheid is unknown.
RECHTSKRAFT_UNKNOWN = "unbekannt"
_MAX_TITLE = 150
# Published mark line of a decision (not personal data), e.g. "IR-Marke Nr. 237285 - Jaguar".
_MARK_LINE = re.compile(
    r"^(?:IR-Marke|CH-Marke|enregistrement international|marque suisse|"
    r"registrazione internazionale|marchio svizzero)\b[^\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


class RunAborted(Exception):
    """Raised by the crawler's client guard to end a run (robots problem); never swallowed."""


@dataclass
class IngestReport:
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    no_text: int = 0
    errors: list[str] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    documents_only: bool = False  # the list/index was read completely; errors are single documents


DRIFT_RATIO = 0.5  # a drop to less than half of the last successful count is structure drift
DRIFT_COUNT_PREFIX = "drift:count:"


def _previous_count(store: Store, source: str) -> int:
    raw = store.get_meta(DRIFT_COUNT_PREFIX + source)
    return int(raw) if raw and raw.isdigit() else 0


def _drift_event(store: Store, source: str, count: int, what: str) -> Event | None:
    prev = _previous_count(store, source)
    if prev > 0 and count < prev * DRIFT_RATIO:
        message = f"{what} von {prev} auf {count} gesunken (Seitenstruktur des IGE geändert?)"
        # recorded as pending until the warning was delivered (the reference is reset right after)
        store.set_meta(DRIFT_PENDING_PREFIX + source, message)
        return Event(f"structure_drift:{source}", WARNING, source, message)
    return None


def make_title(number: str, date: str | None, text: str) -> str:
    base = f"Löschungsentscheid {number} ({date})" if date else f"Löschungsentscheid {number}"
    for m in _MARK_LINE.finditer(text[:3000]):
        mark = " ".join(m.group(0).split())
        if len(mark) <= 100:
            base = f"{base}: {mark}"
            break
    return base[:_MAX_TITLE]


def _needs_fetch(old: Document | None, entry: ListEntry) -> bool:
    if old is None:
        return True
    return (
        old.date != normalise_date(entry.date)
        or old.rechtskraft != entry.rechtskraft
        or old.source_url != entry.url
    )


def _is_older_than_stored(old: Document | None, entry: ListEntry | WiderspruchEntry) -> bool:
    if old is None or not old.date:
        return False
    return (normalise_date(entry.date) or "") < old.date


def ingest_loeschung(
    client, store: Store, *, list_url: str, max_new: int | None = None
) -> IngestReport:
    report = IngestReport()
    backfill_key = f"backfill:{LOESCHUNG_SOURCE}"
    initial = (not store.has_baseline(LOESCHUNG_SOURCE)) or store.get_meta(backfill_key) is not None
    try:
        resp = client.get(list_url)
    except FetchError as e:
        report.errors.append(f"list {list_url}: {e}")
        return report
    if resp.status_code != 200:
        report.errors.append(f"list {list_url}: HTTP {resp.status_code}")
        return report

    # Oldest first (same URL => same date => adjacent): older entries of a duplicate
    # number are stored first and end up as versions behind the newest one.
    # Ruling: entries with the same number AND the same date (e.g. DE and FR PDF) form
    # one group; the entry listed LAST on the page is current, the others are ignored
    # (no fetch, no version churn), so repeated runs are stable.
    last: dict[tuple[str, str], ListEntry] = {}
    parsed = parse_loeschung_list(resp.text, list_url)
    if not parsed:
        # a redesigned page (or an error page served with 200) must not count as success: no
        # run marker, no baseline, no finished marker, and the source shows an error
        report.errors.append(f"list {list_url}: 0 entries parsed (layout changed?)")
        report.events.append(Event(
            f"empty_list:{LOESCHUNG_SOURCE}", ERROR, LOESCHUNG_SOURCE,
            "Die Entscheidliste enthält keine erkannten Einträge (Seitenaufbau geändert?)",
        ))
        store.record_run(LOESCHUNG_SOURCE, errors=len(report.errors))
        return report
    drift = _drift_event(store, LOESCHUNG_SOURCE, len(parsed), "Anzahl Listeneinträge")
    if drift:
        report.events.append(drift)
    for e in parsed:
        last[(e.number, normalise_date(e.date) or "")] = e
    entries = sorted(
        last.values(),
        key=lambda e: (normalise_date(e.date) or "", e.url, e.number),
    )
    outcome: dict[str, str] = {}  # number -> new|changed|unchanged
    stored = 0
    no_text: set[str] = set()
    skipped = False
    fetched = 0
    cur_url: str | None = None
    cur_text: str | None = None  # None = failed; only the current URL is kept
    for entry in entries:
        doc_id = f"loeschung-{entry.number}"
        if store.is_purged(doc_id):  # erased on request (scripts/hide.py --purge): never again
            outcome.setdefault(entry.number, "unchanged")
            continue
        old = store.get_document(doc_id, include_hidden=True)
        if _is_older_than_stored(old, entry) or not _needs_fetch(old, entry):
            outcome.setdefault(entry.number, "unchanged")
            continue
        if entry.url != cur_url:
            if max_new is not None and fetched >= max_new:
                skipped = True
                continue
            fetched += 1
            cur_url, cur_text = entry.url, _fetch_text(client, entry.url, report)
        text = cur_text
        if text is None:
            continue
        has_text = bool(text.strip())
        if not has_text and old is not None and old.status == "ok":
            report.errors.append(f"{entry.url}: no text in PDF, kept existing document {doc_id}")
            continue
        language = detect_language(text) if has_text else "unknown"
        doc = Document(
            id=doc_id,
            kind="decision",
            type=LOESCHUNG_TYPE,
            area=None,
            language=language,
            title=make_title(entry.number, entry.date, text),
            date=entry.date,
            source_url=entry.url,
            rechtskraft=entry.rechtskraft,
            status="ok" if has_text else "no_text",
        )
        sections = (
            [dataclasses.replace(s, doc_id=doc_id) for s in split_decision(text, language)]
            if has_text else []
        )
        result = store.upsert_document(doc, sections, text)
        stored += 1
        if outcome.get(entry.number) != "new":
            outcome[entry.number] = result
        if has_text:
            no_text.discard(entry.number)
        else:
            no_text.add(entry.number)

    report.no_text = len(no_text)
    for result in outcome.values():
        if result == "new":
            report.new += 1
        elif result == "changed":
            report.changed += 1
        else:
            report.unchanged += 1

    store.record_run(LOESCHUNG_SOURCE, errors=len(report.errors))
    report.documents_only = True
    # reference for the next drift check: every run whose list was read, per-document errors or not
    store.set_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE, str(len(parsed)))
    if initial and (stored or store.has_baseline(LOESCHUNG_SOURCE)):
        store.mark_baseline(LOESCHUNG_SOURCE)
        if skipped:  # errors alone do not keep backfill open (permanent failures)
            store.set_meta(backfill_key, "1")
        else:
            store.delete_meta(backfill_key)
    return report


def _fetch_text(
    client, url: str, report: IngestReport, *, strip_repeating: bool = False
) -> str | None:
    try:
        r = client.get(url)
    except FetchError as e:
        report.errors.append(f"{url}: {e}")
        return None
    except RunAborted:
        raise
    except Exception as e:  # noqa: BLE001 - one bad item must not abort the run
        report.errors.append(f"{url}: {type(e).__name__}: {e}")
        return None
    if r.status_code != 200:
        report.errors.append(f"{url}: HTTP {r.status_code}")
        return None
    return extract_pdf_text(r.content, strip_repeating=strip_repeating)


def make_widerspruch_title(entry: WiderspruchEntry) -> str:
    """Title from the published hit-list data only: number, date and (if shown as text) the
    two marks."""
    base = (
        f"Widerspruchsentscheid {entry.number} ({entry.date})"
        if entry.date else f"Widerspruchsentscheid {entry.number}"
    )
    att, dfd = entry.attacker.strip(), entry.defender.strip()
    if att and dfd and len(att) <= 60 and len(dfd) <= 60:
        base = f"{base}: {att} / {dfd}"
    return base[:_MAX_TITLE]


_LANG_PRIORITY = {code: i for i, (_, code) in enumerate(LANGUAGE_FILTERS)}  # de > fr > it


def _widerspruch_needs_fetch(
    old: Document | None, entry: WiderspruchEntry, urls: set[str], trust_urls: bool
) -> bool:
    """`urls` = every link seen for this number+date. A stored decision whose link is still
    among them (or whose language list failed this run: `trust_urls` False) is never
    refetched merely because another language row won this time."""
    if old is None:
        return True
    if old.date != normalise_date(entry.date) or old.rechtskraft != RECHTSKRAFT_UNKNOWN:
        return True
    return trust_urls and old.source_url not in urls


def ingest_widerspruch(client, store: Store, *, max_new: int | None = None) -> IngestReport:
    """Widerspruchsentscheide from ph.ige.ch (hit list per language filter de/fr/it, then one
    PDF per decision, full text as published).

    Same rules as ingest_loeschung: the first run (or a run while a backfill is open) is not
    news; `max_new` caps the PDF downloads per run, the rest is picked up by the next runs
    (stored decisions are not fetched again), and the baseline moves on until a run is
    complete. Incomplete hit lists (one language failed) keep the backfill open. RunAborted
    always propagates."""
    report = IngestReport()
    backfill_key = f"backfill:{WIDERSPRUCH_SOURCE}"
    initial = (not store.has_baseline(WIDERSPRUCH_SOURCE)) or store.get_meta(backfill_key) is not None

    collected: list[tuple[WiderspruchEntry, str]] = []
    unlinked: list[tuple[str, str]] = []
    incomplete = False
    for value, code in LANGUAGE_FILTERS:
        try:
            for page in iter_hit_pages(client, value):
                collected.extend((e, code) for e in page.entries)
                unlinked.extend((code, n) for _, n in page.unlinked)
        except RunAborted:
            raise
        except PhListMismatch as e:
            report.errors.append(f"hit list {code}: {e}")
            incomplete = incomplete or not e.minor  # a minor gap is a warning (degraded), not a failed list
        except PhSearchError as e:
            report.errors.append(f"hit list {code}: {e}")
            incomplete = True
        except Exception as e:  # noqa: BLE001 - one language must not abort the run
            report.errors.append(f"hit list {code}: {type(e).__name__}: {e}")
            incomplete = True

    if unlinked:  # listed without a document link: not stored, picked up once a link appears
        log.info("hit list: %d hits without document link: %s", len(unlinked),
                 ", ".join(f"{c}:{n}" for c, n in unlinked[:10]))

    if not collected and not incomplete:  # every list answered, none has a hit: layout change
        report.errors.append("hit list: 0 hits in all languages (layout changed?)")
        report.events.append(Event(
            f"empty_list:{WIDERSPRUCH_SOURCE}", ERROR, WIDERSPRUCH_SOURCE,
            "Die Trefferlisten enthalten keine Treffer (Seitenaufbau geändert?)",
        ))
    elif not incomplete:
        drift = _drift_event(store, WIDERSPRUCH_SOURCE, len(collected), "Anzahl Treffer")
        if drift:
            report.events.append(drift)

    # Same number AND date = one decision. Winner among the rows read: fixed language
    # priority de > fr > it, then the row listed last; so the choice does not depend on which
    # lists succeeded in a way that matters (see _widerspruch_needs_fetch). Oldest first so
    # that an older entry of a re-used number becomes a version behind the newest one.
    groups: dict[tuple[str, str], list[tuple[WiderspruchEntry, str]]] = {}
    for e, code in collected:
        groups.setdefault((e.number, normalise_date(e.date) or ""), []).append((e, code))
    cand_urls: dict[tuple[str, str], set[str]] = {}
    last: dict[tuple[str, str], tuple[WiderspruchEntry, str]] = {}
    for key, rows in groups.items():
        cand_urls[key] = {r[0].url for r in rows}
        best = rows[0]
        for r in rows[1:]:
            if _LANG_PRIORITY[r[1]] <= _LANG_PRIORITY[best[1]]:
                best = r
        last[key] = best
    entries = sorted(
        last.items(), key=lambda kv: (kv[0][1], kv[1][0].url, kv[0][0])
    )
    outcome: dict[str, str] = {}
    stored = 0
    no_text: set[str] = set()
    skipped = False
    fetched = 0
    for key, (entry, filter_lang) in entries:
        doc_id = f"widerspruch-{entry.number}"
        if store.is_purged(doc_id):  # erased on request (scripts/hide.py --purge): never again
            outcome.setdefault(entry.number, "unchanged")
            continue
        old = store.get_document(doc_id, include_hidden=True)
        if _is_older_than_stored(old, entry) or not _widerspruch_needs_fetch(
            old, entry, cand_urls[key], trust_urls=not incomplete
        ):
            outcome.setdefault(entry.number, "unchanged")
            continue
        if max_new is not None and fetched >= max_new:
            skipped = True
            continue
        fetched += 1
        text = _fetch_text(client, entry.url, report)
        if text is None:
            continue
        has_text = bool(text.strip())
        if not has_text and old is not None and old.status == "ok":
            report.errors.append(f"{entry.url}: no text in PDF, kept existing document {doc_id}")
            continue
        detected = detect_language(text) if has_text else "unknown"
        language = detected if detected != "unknown" else (entry.language or filter_lang)
        doc = Document(
            id=doc_id,
            kind="decision",
            type=WIDERSPRUCH_TYPE,
            area=None,
            language=language,
            title=make_widerspruch_title(entry),
            date=entry.date,
            source_url=entry.url,
            rechtskraft=RECHTSKRAFT_UNKNOWN,
            status="ok" if has_text else "no_text",
        )
        sections = (
            [dataclasses.replace(s, doc_id=doc_id) for s in split_decision(text, language)]
            if has_text else []
        )
        result = store.upsert_document(doc, sections, text)
        stored += 1
        if outcome.get(entry.number) != "new":
            outcome[entry.number] = result
        if has_text:
            no_text.discard(entry.number)
        else:
            no_text.add(entry.number)

    report.no_text = len(no_text)
    for result in outcome.values():
        if result == "new":
            report.new += 1
        elif result == "changed":
            report.changed += 1
        else:
            report.unchanged += 1

    if collected:  # an empty hit list (layout change?) is not a successful run
        store.record_run(WIDERSPRUCH_SOURCE, errors=len(report.errors))
    report.documents_only = bool(collected) and not incomplete
    if collected and not incomplete:  # total hits of a complete listing: drift reference
        store.set_meta(DRIFT_COUNT_PREFIX + WIDERSPRUCH_SOURCE, str(len(collected)))
    if initial and (stored or store.has_baseline(WIDERSPRUCH_SOURCE)):
        store.mark_baseline(WIDERSPRUCH_SOURCE)
        if skipped or incomplete:  # per-document errors alone do not keep backfill open
            store.set_meta(backfill_key, "1")
        else:
            store.delete_meta(backfill_key)
    return report


@dataclass(frozen=True)
class GuidelineSource:
    area: str
    url: str
    language: str = "de"
    part: int = 1
    title: str = ""
    edition: str = ""  # configured edition date (DD.MM.YYYY); fallback if the PDF cover has none


# Sources per docs (guideline-urls.md): one combined PDF per area, part=1. The URLs are fixed on
# purpose (no automatic discovery); per 01.01.2027 new editions are announced for Marken, Patente
# and Designs, so they must be reviewed by then (deploy/DEPLOY.md). `edition` is the verified
# edition date; the date on the PDF cover wins when it can be read (see parse_edition).
# Deliberately NOT ingested: the separate Sachpruefung PDF (RiLi_Sachpruefung_CH-Patent_DE.pdf,
# relation to Teile 1-4 unclear) and any drafts per 01.01.2027 (not in force).
_BASE = "https://www.ige.ch/fileadmin/user_upload/schuetzen/"
GUIDELINE_SOURCES: list[GuidelineSource] = [
    GuidelineSource(
        area="marken",
        url=_BASE + "marken/d/richtlinien_marken/Richtlinien_Marken_D_2026.pdf",
        title="Richtlinien in Markensachen",
        edition="01.01.2026",
    ),
    GuidelineSource(
        area="patente",
        url=_BASE + "patente/d/richtlinien_patente/Patentrichtlinien_Teile_1-4_DE.pdf",
        title="Richtlinien Patente (Teile 1–4)",
        edition="01.07.2023",
    ),
    GuidelineSource(
        area="designs",
        url=_BASE + "designs/d/Designrichtlinien_Teile_1-3_DE.pdf",
        title="Richtlinien Designs (Teile 1–3)",
        edition="01.07.2023",
    ),
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


EDITION_UNKNOWN = "unbekannt"


def _record_edition(
    store: Store, doc_id: str, src: GuidelineSource, text: str,
    events: list[Event] | None = None,
) -> None:
    """Store the edition (meta `edition:<doc_id>`, `edition_source:<doc_id>` = pdf|config|unknown).

    The cover date wins. The configured edition is trusted only for the PDF text it was
    verified against: the content hash of the first fetch without a readable cover is pinned
    (`edition_config_hash:<doc_id>`). If the cover cannot be read and the text differs from the
    pinned one (or a cover date was readable before), the edition is stored as 'unbekannt' with
    a warning, never as the stale configured value. A cover date that differs from the stored
    one means a new edition: warn (no automatic discovery of new URLs)."""
    previous = store.get_meta(f"edition:{doc_id}")
    prev_source = store.get_meta(f"edition_source:{doc_id}")
    parsed = parse_edition(text) if text else None
    if parsed:
        if previous and previous != parsed and previous != EDITION_UNKNOWN:
            log.warning(
                "guideline %s: edition on the PDF cover is now %s, stored edition was %s "
                "(new edition? review GUIDELINE_SOURCES and the IGE page)", doc_id, parsed, previous,
            )
            if events is not None:
                events.append(Event(
                    f"guideline_edition_changed:{src.area}", WARNING, f"guideline:{src.area}",
                    f"Ausgabe auf dem Deckblatt geändert ({previous} -> {parsed}); "
                    "neue Ausgabe und URL beim IGE prüfen",
                ))
        store.set_meta(f"edition:{doc_id}", parsed)
        store.set_meta(f"edition_source:{doc_id}", "pdf")
        return
    if not src.edition:
        return
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    pinned = store.get_meta(f"edition_config_hash:{doc_id}")
    first_sight = previous is None
    if first_sight and pinned is None:
        store.set_meta(f"edition_config_hash:{doc_id}", digest)
        pinned = digest
    if pinned == digest and prev_source != "pdf" or first_sight:
        store.set_meta(f"edition:{doc_id}", src.edition)
        store.set_meta(f"edition_source:{doc_id}", "config")
        return
    if previous != EDITION_UNKNOWN:
        log.warning(
            "guideline %s: no readable edition on the PDF cover and the text changed; edition is "
            "now unknown (configured %s was verified for an earlier text)", doc_id, src.edition,
        )
        if events is not None:
            events.append(Event(
                f"guideline_edition_changed:{src.area}", WARNING, f"guideline:{src.area}",
                "Text geändert, auf dem Deckblatt ist keine Ausgabe lesbar; Ausgabe beim IGE prüfen",
            ))
    store.set_meta(f"edition:{doc_id}", EDITION_UNKNOWN)
    store.set_meta(f"edition_source:{doc_id}", "unknown")


def validate_guideline_sources(sources) -> None:
    seen_keys: set[tuple[str, int]] = set()
    seen_urls: set[str] = set()
    for s in sources:
        if (s.area, s.part) in seen_keys:
            raise ValueError(f"duplicate guideline source (area, part) = ({s.area!r}, {s.part})")
        if s.url in seen_urls:
            raise ValueError(f"duplicate guideline source url {s.url}")
        seen_keys.add((s.area, s.part))
        seen_urls.add(s.url)


validate_guideline_sources(GUIDELINE_SOURCES)


def _guideline_title(src: GuidelineSource) -> str:
    base = src.title or f"Richtlinien {src.area.capitalize()}"
    return f"{base} (Teil {src.part})" if src.part > 1 else base


def ingest_guidelines(client, store: Store) -> IngestReport:
    report = IngestReport()
    sources = list(GUIDELINE_SOURCES)
    validate_guideline_sources(sources)
    # first ingestion of an area is not news (decided before any source is stored)
    initial = {s.area for s in sources if not store.has_baseline(f"guideline:{s.area}")}
    stored_ids: set[str] = set()
    for src in sources:
        doc_id = f"richtlinie-{src.area}-{src.part}"
        text = _fetch_text(client, src.url, report, strip_repeating=True)
        if text is None:
            reason = "HTTP 404 (Datei nicht mehr vorhanden, neue Ausgabe?)" if (
                report.errors and report.errors[-1].startswith(src.url)
                and "HTTP 404" in report.errors[-1]
            ) else "Abruf fehlgeschlagen"
            report.events.append(Event(
                f"guideline_fetch_failed:{src.area}", WARNING, f"guideline:{src.area}",
                f"Richtlinien-PDF: {reason}",
            ))
            continue
        store.set_meta(f"last_fetch_ok:guideline:{src.area}", _now_iso())
        has_text = bool(text.strip())
        old = store.get_document(doc_id, include_hidden=True)
        if not has_text and old is not None and old.status == "ok":
            report.errors.append(f"{src.url}: no text in PDF, kept existing document {doc_id}")
            continue
        doc = Document(
            id=doc_id,
            kind="guideline",
            type=None,
            area=src.area,
            language=src.language,
            title=_guideline_title(src),
            date=None,
            source_url=src.url,
            rechtskraft=None,
            status="ok" if has_text else "no_text",
        )
        if old is not None and old.status == doc.status and store.get_raw_text(
            doc_id, include_hidden=True
        ) == text:
            # text hash decides: metadata-only edits (title/url in code) are no new version
            doc = dataclasses.replace(
                doc, title=old.title, source_url=old.source_url, language=old.language
            )
        sections = (
            [
                dataclasses.replace(
                    s, doc_id=doc_id, text=repair_hyphenation(s.text),
                    heading=repair_hyphenation(s.heading) if s.heading else s.heading,
                )
                for s in split_guideline(text)
            ]
            if has_text else []
        )
        result = store.upsert_document(doc, sections, text)
        stored_ids.add(doc_id)
        _record_edition(store, doc_id, src, text if has_text else "", report.events)
        if result == "new":
            report.new += 1
        elif result == "changed":
            report.changed += 1
        else:
            report.unchanged += 1
        if not has_text:
            report.no_text += 1
    for area in sorted({x.area for x in sources if f"richtlinie-{x.area}-{x.part}" in stored_ids}):
        urls = [x.url for x in sources if x.area == area]
        store.record_run(
            f"guideline:{area}",
            errors=sum(1 for e in report.errors if any(e.startswith(u) for u in urls)),
        )
    for area in sorted(initial):
        ids = {f"richtlinie-{x.area}-{x.part}" for x in sources if x.area == area}
        if ids <= stored_ids:  # baseline only once every part of the area is stored
            store.mark_baseline(f"guideline:{area}")
    return report
