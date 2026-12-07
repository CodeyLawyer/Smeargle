from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from smeargle import crawler, status
from smeargle.config import Settings
from smeargle.events import ERROR, WARNING, Event, dedupe
from smeargle.fetch import FetchError, RobotsChanged, RobotsUnavailable
from smeargle.ingest import (
    GUIDELINE_SOURCES, LOESCHUNG_SOURCE, WIDERSPRUCH_SOURCE, GuidelineSource, IngestReport,
    RunAborted, ingest_guidelines, ingest_loeschung, ingest_widerspruch,
)
from smeargle.store import Store
from tests import test_ingest_loeschung as tl
from tests import test_ingest_widerspruch as tw
from tests.pdfmaker import make_pdf

DRIFT = "drift:count:"


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


def keys(events):
    return {e.key for e in events}


def test_event_is_frozen_and_dedupe_keeps_first():
    a = Event("k", WARNING, "s", "m1")
    b = Event("k", ERROR, "s", "m2")
    c = Event("x", ERROR, "s", "m3")
    assert dedupe([a, b, c]) == [a, c]
    with pytest.raises(Exception):
        a.key = "z"  # type: ignore[misc]


# ---- Löschung drift ---------------------------------------------------------------------------


def run_loeschung(store, prev=None):
    links, pdfs = tl.two_docs()
    if prev is not None:
        store.set_meta(DRIFT + LOESCHUNG_SOURCE, str(prev))
    return ingest_loeschung(tl.make(links, pdfs), store, list_url=tl.LIST_URL)


def test_loeschung_first_run_no_drift_and_count_stored(store):
    rep = run_loeschung(store)
    assert rep.events == []
    assert store.get_meta(DRIFT + LOESCHUNG_SOURCE) == "2"


def test_loeschung_drop_by_more_than_half_is_a_warning(store):
    rep = run_loeschung(store, prev=6)
    [ev] = rep.events
    assert ev.key == "structure_drift:decision:Löschung"
    assert ev.level == WARNING and ev.source == LOESCHUNG_SOURCE
    assert "6" in ev.message and "2" in ev.message
    assert rep.errors == []  # source still marked per the existing rules
    assert store.get_meta(DRIFT + LOESCHUNG_SOURCE) == "2"  # new reference afterwards


def test_loeschung_exactly_half_is_not_drift(store):
    assert run_loeschung(store, prev=4).events == []


def test_loeschung_growth_is_not_drift(store):
    assert run_loeschung(store, prev=1).events == []


def test_loeschung_count_stored_after_document_errors_but_not_after_list_failure(store):
    links, pdfs = tl.two_docs()
    store.set_meta(DRIFT + LOESCHUNG_SOURCE, "2")
    pdfs = {k: (404, b"") for k in pdfs}
    store.set_meta(DRIFT + LOESCHUNG_SOURCE, "20")
    rep = ingest_loeschung(tl.make(links[:1], pdfs), store, list_url=tl.LIST_URL)
    assert rep.errors and store.get_meta(DRIFT + LOESCHUNG_SOURCE) == "1"  # list was read
    store.set_meta(DRIFT + LOESCHUNG_SOURCE, "20")
    bad = tl.FakeClient({tl.LIST_URL: (500, b"")})
    assert ingest_loeschung(bad, store, list_url=tl.LIST_URL).errors
    assert store.get_meta(DRIFT + LOESCHUNG_SOURCE) == "20"


def test_loeschung_empty_list_is_an_error_event(store):
    store.set_meta(DRIFT + LOESCHUNG_SOURCE, "50")
    rep = ingest_loeschung(tl.make([], {}), store, list_url=tl.LIST_URL)
    [ev] = rep.events
    assert ev.key == "empty_list:decision:Löschung" and ev.level == ERROR
    assert store.get_meta(DRIFT + LOESCHUNG_SOURCE) == "50"


# ---- Widerspruch total hits -------------------------------------------------------------------


HITS = {"de": [("900002", "02.02.2026"), ("900001", "01.02.2026")], "fr": [("900003", "03.02.2026")]}


def test_widerspruch_total_drop_is_a_warning(store):
    store.set_meta(DRIFT + WIDERSPRUCH_SOURCE, "10")
    rep = ingest_widerspruch(tw.make(HITS), store)
    [ev] = rep.events
    assert ev.key == "structure_drift:decision:Widerspruch" and ev.level == WARNING
    assert rep.errors == []
    assert store.get_meta(DRIFT + WIDERSPRUCH_SOURCE) == "3"


def test_widerspruch_no_drift_without_reference_or_when_stable(store):
    assert ingest_widerspruch(tw.make(HITS), store).events == []
    assert ingest_widerspruch(tw.make(HITS), store).events == []


def test_widerspruch_incomplete_listing_is_not_compared_and_not_stored(store):
    store.set_meta(DRIFT + WIDERSPRUCH_SOURCE, "10")
    fake = tw.make(HITS)
    fake.fail_list["it"] = FetchError("boom")
    rep = ingest_widerspruch(fake, store)
    assert rep.errors and keys(rep.events) == set()
    assert store.get_meta(DRIFT + WIDERSPRUCH_SOURCE) == "10"


def test_widerspruch_zero_hits_everywhere_is_an_error_event(store):
    store.set_meta(DRIFT + WIDERSPRUCH_SOURCE, "10")
    rep = ingest_widerspruch(tw.make({}), store)
    assert keys(rep.events) == {"empty_list:decision:Widerspruch"}
    assert rep.events[0].level == ERROR
    assert rep.errors
    assert store.get_meta(DRIFT + WIDERSPRUCH_SOURCE) == "10"


# ---- guidelines -------------------------------------------------------------------------------

BODY = ["Richtlinien Muster", "1. Allgemeines",
        "Dieser Abschnitt beschreibt die allgemeinen Grundsaetze der Pruefung im Detail."]


@pytest.fixture
def one_source(monkeypatch):
    src = [GuidelineSource(area="marken", url="https://x.test/m.pdf")]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", src)
    return src[0]


def gclient(status_code, content=b""):
    class C:
        def get(self, url):
            if isinstance(status_code, Exception):
                raise status_code
            return httpx.Response(status_code, content=content)
    return C()


def test_guideline_404_is_a_warning_event(store, one_source):
    rep = ingest_guidelines(gclient(404), store)
    [ev] = rep.events
    assert ev.key == "guideline_fetch_failed:marken" and ev.level == WARNING
    assert ev.source == "guideline:marken" and "404" in ev.message


def test_guideline_fetch_exception_is_a_warning_event(store, one_source):
    rep = ingest_guidelines(gclient(FetchError("down")), store)
    [ev] = rep.events
    assert ev.key == "guideline_fetch_failed:marken" and "404" not in ev.message


def test_guideline_edition_change_is_a_warning_event(store, one_source):
    old = make_pdf(["Bern, 1.7.2023"] + BODY)
    new = make_pdf(["Bern, 1.1.2027"] + BODY)
    assert ingest_guidelines(gclient(200, old), store).events == []
    rep = ingest_guidelines(gclient(200, new), store)
    [ev] = rep.events
    assert ev.key == "guideline_edition_changed:marken" and ev.level == WARNING
    assert "01.07.2023" in ev.message and "01.01.2027" in ev.message


def test_guideline_success_has_no_events(store, one_source):
    assert ingest_guidelines(gclient(200, make_pdf(BODY)), store).events == []


# ---- crawler run events -----------------------------------------------------------------------


def settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.invalid", key_file=tmp_path / "k")


class Client:
    def __init__(self, start_exc=None, get_exc=None):
        self.start_exc, self.get_exc, self.calls = start_exc, get_exc, []

    def start(self):
        if self.start_exc:
            raise self.start_exc

    def get(self, url):
        self.calls.append(url)
        if self.get_exc:
            raise self.get_exc
        return httpx.Response(404, content=b"")


def run(tmp_path, store, client, **kw):
    return crawler.run_once(settings(tmp_path), store, client, **kw)


def test_robots_unavailable_event_and_blocked_marker(tmp_path, store):
    rep = run(tmp_path, store, Client(start_exc=RobotsUnavailable("down")))
    ev = next(e for e in rep.events if e.key == "robots_unavailable")
    assert ev.level == ERROR and ev.source == "crawler"
    assert store.get_meta(status.BLOCKED_KEY) == "robots_unavailable"


def test_robots_changed_event_and_blocked_marker(tmp_path, store):
    rep = run(tmp_path, store, Client(start_exc=RobotsChanged("changed")))
    assert "robots_changed" in keys(rep.events)
    assert store.get_meta(status.BLOCKED_KEY) == "robots_changed"


def test_robots_change_mid_run_event(tmp_path, store):
    rep = run(tmp_path, store, Client(get_exc=RobotsChanged("changed")))
    assert "robots_changed" in keys(rep.events)
    assert store.get_meta(status.BLOCKED_KEY) == "robots_changed"


def test_start_failure_event(tmp_path, store):
    rep = run(tmp_path, store, Client(start_exc=FetchError("net")))
    assert "start_failed" in keys(rep.events)
    assert store.get_meta(status.BLOCKED_KEY) is None


def test_generic_abort_event(tmp_path, store):
    def hook(client, st):
        raise RunAborted("something")
    rep = run(tmp_path, store, Client(), widerspruch=hook)
    assert "run_aborted" in keys(rep.events)


def test_source_exception_event_has_no_exception_text(tmp_path, store):
    def hook(client, st):
        raise RuntimeError("Muster AG gegen Beispiel GmbH")
    rep = run(tmp_path, store, Client(), widerspruch=hook)
    ev = next(e for e in rep.events if e.key == "source_failed:decision:Widerspruch")
    assert ev.level == ERROR and "RuntimeError" in ev.message
    assert "Muster" not in "".join(e.message for e in rep.events)


def test_empty_list_event_through_run_once(tmp_path, store):
    class C(Client):
        def get(self, url):
            return httpx.Response(200, content=b"<html><body>nothing</body></html>")
    rep = run(tmp_path, store, C())
    assert "empty_list:decision:Löschung" in keys(rep.events)
    assert sum(1 for e in rep.events if e.key == "empty_list:decision:Löschung") == 1


def test_guideline_failures_become_events_through_run_once(tmp_path, store):
    rep = run(tmp_path, store, Client())  # every guideline URL answers 404
    assert {f"guideline_fetch_failed:{a}" for a in ("marken", "patente", "designs")} <= keys(rep.events)


def test_clean_run_clears_blocked_marker(tmp_path, store):
    store.set_meta(status.BLOCKED_KEY, "robots_changed")

    class C(Client):
        def get(self, url):
            if url == crawler.LOESCHUNG_LIST_URL:
                links, _ = tl.two_docs()
                return httpx.Response(200, content=tl.html(*links).encode())
            return httpx.Response(404, content=b"")
    run(tmp_path, store, C())
    assert store.get_meta(status.BLOCKED_KEY) is None


def test_ack_robots_clears_blocked_marker(store):
    store.set_meta(status.BLOCKED_KEY, "robots_changed")

    class C:
        def fetch_robots(self, host):
            return b"User-agent: *\nDisallow:\n"
    crawler.ack_robots(store, C(), out=lambda s: None)
    assert store.get_meta(status.BLOCKED_KEY) is None


def test_stale_events_for_old_sources(tmp_path, store):
    now = datetime.now(timezone.utc)
    store.set_meta(status.CREATED_KEY, (now - timedelta(days=60)).isoformat())
    for src in status.source_names():
        store.set_meta(f"last_run:{src}", (now - timedelta(days=1)).isoformat())
        store.set_meta(f"errors_last_run:{src}", "0")
        store.set_meta(status.SOURCE_FINISHED_PREFIX + src, (now - timedelta(days=1)).isoformat())
    store.set_meta(status.SOURCE_FINISHED_PREFIX + "guideline:patente",
                   (now - timedelta(days=15)).isoformat())
    [ev] = crawler.status_events(store, now, 10)
    assert ev.key == "stale:guideline:patente" and ev.level == ERROR


def test_loeschung_drift_counts_raw_list_entries_not_deduplicated_ones(store):
    links, pdfs = tl.two_docs()
    dup = [
        tl.link("Entscheid_Nr._200001_01.02.2026_Francais", "Décision n° 200001 01.02.2026 Français"),
        tl.link("Entscheid_Nr._200002_02.02.2026_Deutsch", "Entscheid Nr. 200002 02.02.2026 Deutsch"),
    ]
    pages = {**pdfs}
    for lk in dup:
        pages[tl.DIR + lk.split('"/fileadmin/x/loeschungsverfahren/')[1].split('"')[0]] = (200, tl.DE)
    store.set_meta(DRIFT + LOESCHUNG_SOURCE, "5")  # raw 4 entries: 4 >= 2.5; deduplicated 2 < 2.5
    rep = ingest_loeschung(tl.make(links + dup, pages), store, list_url=tl.LIST_URL)
    assert rep.events == []
