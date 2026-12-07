from datetime import datetime, timedelta, timezone

import httpx
import pytest

from smeargle import crawler, status
from smeargle.config import Settings
from smeargle.events import ERROR, WARNING, Event
from smeargle.ingest import (
    DRIFT_COUNT_PREFIX, LOESCHUNG_SOURCE, GuidelineSource, IngestReport, ingest_guidelines,
)
from smeargle.store import Store
from tests.pdfmaker import make_pdf
from tests.test_fix_i2 import ListClient

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
W = "decision:Widerspruch"


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.org", key_file=tmp_path / "k")


class Quiet:
    def start(self):
        pass

    def get(self, url):
        return httpx.Response(404, content=b"")


def run(tmp_path, store, hook=None, client=None):
    return crawler.run_once(settings(tmp_path), store, client or Quiet(), widerspruch=hook)


def of(rep, key):
    return [e for e in rep.events if e.key == key]


# ---- run_once wiring (M07-M14) ----------------------------------------------------------------


def test_decision_list_level_errors_create_exactly_one_error_event(tmp_path, store):  # M09
    rep = run(tmp_path, store, hook=lambda c, s: IngestReport(errors=["hit list de: boom"]))
    [ev] = of(rep, "source_errors:decision:Widerspruch")
    assert ev.level == ERROR and ev.source == W


def test_warning_event_of_the_source_does_not_suppress_source_errors(tmp_path, store):  # M08
    def hook(c, s):
        return IngestReport(errors=["x"], events=[Event("drift", WARNING, W, "m")])
    rep = run(tmp_path, store, hook=hook)
    assert of(rep, "source_errors:decision:Widerspruch")


def test_error_event_of_the_source_suppresses_duplicate_source_errors(tmp_path, store):
    def hook(c, s):
        return IngestReport(errors=["x"], events=[Event("empty_list:x", ERROR, W, "m")])
    rep = run(tmp_path, store, hook=hook)
    assert not of(rep, "source_errors:decision:Widerspruch")


def test_guideline_error_event_suppresses_duplicate_but_warning_does_not(tmp_path, store, monkeypatch):  # M07
    url = next(s.url for s in crawler.GUIDELINE_SOURCES if s.area == "marken")
    monkeypatch.setattr(crawler, "ingest_guidelines", lambda c, st: IngestReport(
        errors=[url + ": x"], events=[Event("own", ERROR, "guideline:marken", "m")]))
    assert not of(run(tmp_path, store), "source_errors:guideline:marken")
    monkeypatch.setattr(crawler, "ingest_guidelines", lambda c, st: IngestReport(
        errors=[url + ": x"], events=[Event("own", WARNING, "guideline:marken", "m")]))
    assert of(run(tmp_path, store), "source_errors:guideline:marken")


def test_stale_events_are_attached_by_run_once(tmp_path, store):  # M10
    now = datetime.now(timezone.utc)
    store.set_meta(status.CREATED_KEY, (now - timedelta(days=90)).isoformat())
    store.set_meta(f"last_run:{W}", (now - timedelta(days=15)).isoformat())
    store.set_meta(f"errors_last_run:{W}", "0")
    store.set_meta(status.SOURCE_FINISHED_PREFIX + W, (now - timedelta(days=15)).isoformat())
    rep = run(tmp_path, store)  # no widerspruch hook: that source is not touched
    [ev] = of(rep, "stale:decision:Widerspruch")
    assert ev.level == ERROR


def test_unreadable_edition_after_text_change_creates_event(store, monkeypatch):  # M11
    src = [GuidelineSource(area="marken", url="https://x.test/m.pdf", edition="01.01.2026")]
    monkeypatch.setattr("smeargle.ingest.GUIDELINE_SOURCES", src)
    body = ["Richtlinien Muster", "1. Allgemeines",
            "Dieser Abschnitt beschreibt die allgemeinen Grundsaetze der Pruefung im Detail."]

    class C:
        def __init__(self, pdf):
            self.pdf = pdf

        def get(self, url):
            return httpx.Response(200, content=self.pdf)
    assert ingest_guidelines(C(make_pdf(body)), store).events == []
    rep = ingest_guidelines(C(make_pdf(body + ["Neuer Absatz mit genug Text fuer eine Aenderung."])), store)
    [ev] = rep.events
    assert ev.key == "guideline_edition_changed:marken" and ev.level == WARNING
    assert store.get_meta("edition_source:richtlinie-marken-1") == "unknown"


def test_run_once_deduplicates_event_keys(tmp_path, store):  # M13
    store.set_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE, "10")
    rep = run(tmp_path, store, client=ListClient())  # drift event + pending-marker event
    assert len(of(rep, "structure_drift:decision:Löschung")) == 1
    assert len({e.key for e in rep.events}) == len(rep.events)


def test_guideline_exception_creates_source_failed_for_every_area(tmp_path, store, monkeypatch):  # M14
    def boom(c, st):
        raise RuntimeError("x")
    monkeypatch.setattr(crawler, "ingest_guidelines", boom)
    rep = run(tmp_path, store)
    for area in ("marken", "patente", "designs"):
        assert of(rep, f"source_failed:guideline:{area}")


# ---- status: backfill rule (M24) and boundaries -----------------------------------------------


def status_store(created=timedelta(days=90)):
    s = Store(":memory:")
    s.set_meta(status.CREATED_KEY, (NOW - created).isoformat())
    return s


def one_source(s, marker_age, run_age, backfill=False, errors="0"):
    src = LOESCHUNG_SOURCE
    s.set_meta(f"last_run:{src}", (NOW - run_age).isoformat())
    s.set_meta(f"errors_last_run:{src}", errors)
    if marker_age is not None:
        s.set_meta(status.SOURCE_FINISHED_PREFIX + src, (NOW - marker_age).isoformat())
    if backfill:
        s.set_meta(f"backfill:{src}", "1")
    return status.compute(s, NOW, 10)["sources"][src]["state"]


def test_backfill_with_recent_run_counts_as_progress_despite_old_marker():  # M24
    s = status_store()
    assert one_source(s, timedelta(days=15), timedelta(hours=1), backfill=True) == "ok"


def test_old_marker_without_backfill_is_stale():
    s = status_store()
    assert one_source(s, timedelta(days=15), timedelta(hours=1)) == "stale"


def test_backfill_with_old_run_is_stale():
    s = status_store()
    assert one_source(s, timedelta(days=15), timedelta(days=12), backfill=True) == "stale"


def test_stale_boundary_exactly_stale_days():
    s = status_store()
    assert one_source(s, timedelta(days=10), timedelta(days=10)) == "ok"
    assert one_source(s, timedelta(days=10, seconds=1), timedelta(days=10, seconds=1)) == "stale"


def test_pending_boundary_exactly_48_hours():
    ok48 = status.compute(status_store(timedelta(hours=48)), NOW, 10)
    assert ok48["ok"] is True
    over = status.compute(status_store(timedelta(hours=48, seconds=1)), NOW, 10)
    assert over["ok"] is False
