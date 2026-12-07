import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from smeargle import alerts, crawler, status
from smeargle.config import Settings
from smeargle.events import ERROR, WARNING, Event
from smeargle.ingest import (
    DRIFT_COUNT_PREFIX, LOESCHUNG_SOURCE, WIDERSPRUCH_SOURCE, IngestReport, ingest_widerspruch,
)
from smeargle.store import Store
from tests import test_ingest_loeschung as tl
from tests import test_ingest_widerspruch as tw
from tests.test_alerts import ENV, FakeSMTP, mails  # noqa: F401  (fixtures below need FakeSMTP)
from tests.test_alerts import fake_smtp  # noqa: F401

W = WIDERSPRUCH_SOURCE
DEG = status.DEGRADED_PREFIX


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.org", key_file=tmp_path / "k")


class ListClient:
    """Serves the Löschung list; PDFs answer with `pdf_status`; the list with `list_status`."""

    def __init__(self, pdf_status=404, list_status=200):
        self.pdf_status, self.list_status = pdf_status, list_status

    def start(self):
        pass

    def get(self, url):
        if url == crawler.LOESCHUNG_LIST_URL:
            links, _ = tl.two_docs()
            return httpx.Response(self.list_status, content=tl.html(*links).encode())
        return httpx.Response(self.pdf_status, content=b"")


def run(tmp_path, store, client, hook=None):
    return crawler.run_once(settings(tmp_path), store, client, widerspruch=hook)


def state(store, src=LOESCHUNG_SOURCE):
    return status.compute(store, stale_days=10)["sources"][src]["state"]


def keys(rep):
    return {e.key for e in rep.events}


def ok_hook(client, st):
    return IngestReport()


def test_document_errors_only_is_degraded_and_status_stays_200(tmp_path, store):
    rep = run(tmp_path, store, ListClient())
    assert rep.errors  # PDFs failed
    assert state(store) == "degraded"
    assert store.get_meta(status.SOURCE_FINISHED_PREFIX + LOESCHUNG_SOURCE)  # list read finished
    assert "source_errors:decision:Löschung" not in keys(rep)
    assert not any(k.startswith("degraded:") for k in keys(rep))  # no immediate warning
    assert status.compute(store)["sources"][LOESCHUNG_SOURCE]["state"] == "degraded"


def test_degraded_source_does_not_flip_overall_ok(store):
    now = datetime.now(timezone.utc)
    store.set_meta(status.CREATED_KEY, (now - timedelta(days=60)).isoformat())
    for src in status.source_names():
        store.set_meta(f"last_run:{src}", now.isoformat())
        store.set_meta(f"errors_last_run:{src}", "0")
        store.set_meta(status.SOURCE_FINISHED_PREFIX + src, now.isoformat())
    store.set_meta(f"errors_last_run:{LOESCHUNG_SOURCE}", "2")
    store.set_meta(DEG + LOESCHUNG_SOURCE, "2")
    res = status.compute(store)
    assert res["sources"][LOESCHUNG_SOURCE]["state"] == "degraded" and res["ok"] is True


def test_degraded_warning_only_after_three_consecutive_runs(tmp_path, store):
    r1 = run(tmp_path, store, ListClient())
    r2 = run(tmp_path, store, ListClient())
    assert not any(k.startswith("degraded:") for k in keys(r1) | keys(r2))
    r3 = run(tmp_path, store, ListClient())
    ev = next(e for e in r3.events if e.key == "degraded:decision:Löschung")
    assert ev.level == WARNING and ev.source == LOESCHUNG_SOURCE
    assert store.get_meta(DEG + LOESCHUNG_SOURCE) == "3"


def test_list_level_failure_stays_error_with_immediate_event(tmp_path, store):
    rep = run(tmp_path, store, ListClient(list_status=500))
    assert state(store) == "error"
    ev = next(e for e in rep.events if e.key == "source_errors:decision:Löschung")
    assert ev.level == ERROR
    assert status.compute(store)["ok"] is False


def test_clean_run_after_degraded_is_ok_and_clears_streak(tmp_path, store):
    run(tmp_path, store, ListClient())
    run(tmp_path, store, ListClient())
    assert store.get_meta(DEG + LOESCHUNG_SOURCE)
    store.set_meta(status.SOURCE_FINISHED_PREFIX + LOESCHUNG_SOURCE, "2000-01-01T00:00:00+00:00")
    from tests.test_ingest_loeschung import DE, FR

    class Good(ListClient):
        def get(self, url):
            if url == crawler.LOESCHUNG_LIST_URL:
                return super().get(url)
            return httpx.Response(200, content=DE if "Deutsch" in url else FR)
    rep = crawler.run_once(settings(tmp_path), store, Good(), skip_fresh=False)
    assert not rep.errors
    assert state(store) == "ok" and store.get_meta(DEG + LOESCHUNG_SOURCE) is None


def test_list_failure_resets_degraded_streak(tmp_path, store):
    run(tmp_path, store, ListClient())
    run(tmp_path, store, ListClient())
    run(tmp_path, store, ListClient(list_status=500))
    assert store.get_meta(DEG + LOESCHUNG_SOURCE) is None
    run(tmp_path, store, ListClient())
    assert store.get_meta(DEG + LOESCHUNG_SOURCE) == "1"


def test_exception_in_source_is_error_not_degraded(tmp_path, store):
    def boom(client, st):
        raise RuntimeError("x")
    rep = run(tmp_path, store, ListClient(), hook=boom)
    assert state(store, W) == "error" and "source_failed:decision:Widerspruch" in keys(rep)


def test_hook_degraded_vs_fatal_report(tmp_path, store):
    def doc_errors(client, st):
        return IngestReport(errors=["https://x/1.pdf: HTTP 404"], new=1, documents_only=True)
    rep = run(tmp_path, store, ListClient(), hook=doc_errors)
    assert state(store, W) == "degraded"
    assert "source_errors:decision:Widerspruch" not in keys(rep)

    def fatal(client, st):
        return IngestReport(errors=["hit list de: boom"])
    rep = run(tmp_path, store, ListClient(), hook=fatal)
    assert state(store, W) == "error" and "source_errors:decision:Widerspruch" in keys(rep)
    assert store.get_meta(DEG + W) is None


def test_widerspruch_ingest_sets_fatal_for_list_problems_only(store):
    fake = tw.make({"de": [("900001", "01.02.2026")]}, pdfs={"900001": (404, b"")})
    rep = ingest_widerspruch(fake, store)
    assert rep.errors and rep.documents_only is True  # per-document failure
    fake = tw.make({"de": [("900002", "01.02.2026")]})
    fake.fail_list["fr"] = RuntimeError("boom")
    assert ingest_widerspruch(fake, store).documents_only is False  # incomplete list
    assert ingest_widerspruch(tw.make({}), store).documents_only is False  # empty everywhere


def test_loeschung_drift_reference_updates_despite_document_errors(tmp_path, store):
    store.set_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE, "2")
    run(tmp_path, store, ListClient())  # list has 2 entries, PDFs fail
    assert store.get_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE) == "2"
    store.set_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE, "9")
    run(tmp_path, store, ListClient())
    assert store.get_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE) == "2"


def test_robots_block_overrides_degraded(store):
    store.set_meta(status.CREATED_KEY, "2000-01-01T00:00:00+00:00")
    store.set_meta(f"last_run:{LOESCHUNG_SOURCE}", datetime.now(timezone.utc).isoformat())
    store.set_meta(f"errors_last_run:{LOESCHUNG_SOURCE}", "2")
    store.set_meta(DEG + LOESCHUNG_SOURCE, "1")
    store.set_meta(status.BLOCKED_KEY, "robots_changed")
    assert state(store) == "blocked"


# ---- mail rule for degraded -------------------------------------------------------------------

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def degraded_event():
    return Event("degraded:decision:Löschung", WARNING, LOESCHUNG_SOURCE, "x")


def test_degraded_warning_mail_at_most_once_per_seven_days(store):
    store.set_meta(status.CREATED_KEY, "2000-01-01T00:00:00+00:00")
    send = lambda t: alerts.process(store, [degraded_event()], env=ENV, now=NOW + t, stale_days=10)  # noqa: E731
    assert send(timedelta(0)) is True
    assert send(timedelta(days=1)) is False  # not after the 20 h window
    assert send(timedelta(days=6, hours=23)) is False
    assert send(timedelta(days=7, minutes=1)) is True
    assert len(mails()) == 2


# ---- I3: events logged, drift pending marker, warnings count ----------------------------------


def test_every_event_is_logged_individually(tmp_path, store, caplog):
    caplog.set_level(logging.INFO)
    rep = run(tmp_path, store, ListClient(list_status=500))
    lines = [r for r in caplog.records if r.getMessage().startswith("event ")]
    assert len(lines) == len(rep.events) >= 1
    for r, e in zip(lines, rep.events):
        msg = r.getMessage()
        assert f"level={e.level}" in msg and f"source={e.source}" in msg and f"key={e.key}" in msg
        assert r.levelno == (logging.ERROR if e.level == ERROR else logging.WARNING)


def drift_run(tmp_path, store):
    store.set_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE, "10")
    return run(tmp_path, store, ListClient())


def test_drift_sets_pending_marker_and_status_warnings_count(tmp_path, store):
    rep = drift_run(tmp_path, store)
    assert "structure_drift:decision:Löschung" in keys(rep)
    assert store.get_meta(status.DRIFT_PENDING_PREFIX + LOESCHUNG_SOURCE)
    res = status.compute(store)
    assert res["warnings"] == 1
    assert "von 10 auf 2" not in str(res)  # a count, never text


def test_pending_drift_is_repeated_until_delivered_even_after_reference_reset(tmp_path, store):
    drift_run(tmp_path, store)
    assert store.get_meta(DRIFT_COUNT_PREFIX + LOESCHUNG_SOURCE) == "2"
    store.close()
    store2 = Store(tmp_path / "t.db")  # survives a restart
    rep = run(tmp_path, store2, ListClient())
    assert "structure_drift:decision:Löschung" in keys(rep)
    store2.close()


def test_delivery_clears_pending_marker(tmp_path, store, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    drift_run(tmp_path, store)
    assert len(mails()) == 1
    assert store.get_meta(status.DRIFT_PENDING_PREFIX + LOESCHUNG_SOURCE) is None
    assert status.compute(store)["warnings"] == 0
    rep = run(tmp_path, store, ListClient())
    assert "structure_drift:decision:Löschung" not in keys(rep)


def test_failed_delivery_keeps_pending_marker(tmp_path, store, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    FakeSMTP.fail_send = True
    drift_run(tmp_path, store)
    assert store.get_meta(status.DRIFT_PENDING_PREFIX + LOESCHUNG_SOURCE)


def test_unconfigured_smtp_keeps_pending_marker(tmp_path, store):
    drift_run(tmp_path, store)
    assert store.get_meta(status.DRIFT_PENDING_PREFIX + LOESCHUNG_SOURCE)
