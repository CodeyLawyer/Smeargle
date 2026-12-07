from datetime import datetime, timedelta, timezone

import httpx
import pytest

from smeargle import crawler, status
from smeargle.config import Settings
from smeargle.fetch import FetchError
from smeargle.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.org", key_file=tmp_path / "k")


def make_all_fresh(store, ago=timedelta(days=1)):
    now = datetime.now(timezone.utc)
    store.set_meta(status.CREATED_KEY, (now - timedelta(days=60)).isoformat())
    for src in status.source_names():
        store.set_meta(f"last_run:{src}", (now - ago).isoformat())
        store.set_meta(f"errors_last_run:{src}", "0")
        store.set_meta(status.SOURCE_FINISHED_PREFIX + src, (now - ago).isoformat())
    store.set_meta(status.LAST_FINISHED_KEY, (now - ago).isoformat())


class Client:
    def __init__(self, start_exc=None):
        self.start_exc = start_exc

    def start(self):
        if self.start_exc:
            raise self.start_exc

    def get(self, url):
        return httpx.Response(404, content=b"")


def hook(client, st):
    from smeargle.ingest import IngestReport
    return IngestReport()


def states(store):
    return {k: v["state"] for k, v in status.compute(store, stale_days=10)["sources"].items()}


def test_start_failure_does_not_mark_fresh_sources_as_error(tmp_path, store):
    make_all_fresh(store)
    crawler.run_once(settings(tmp_path), store, Client(FetchError("net")),
                     widerspruch=hook, skip_fresh=True)
    assert set(states(store).values()) == {"ok"}
    assert status.compute(store)["ok"] is True


def test_start_failure_still_marks_stale_sources(tmp_path, store):
    make_all_fresh(store, ago=timedelta(days=8))
    crawler.run_once(settings(tmp_path), store, Client(FetchError("net")),
                     widerspruch=hook, skip_fresh=True)
    assert set(states(store).values()) == {"error"}


def test_mid_run_abort_spares_fresh_sources(tmp_path, store):
    make_all_fresh(store)
    store.set_meta(status.SOURCE_FINISHED_PREFIX + "decision:Widerspruch",
                   (datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
    from smeargle.ingest import RunAborted

    def aborting(client, st):
        raise RunAborted("x")
    crawler.run_once(settings(tmp_path), store, Client(), widerspruch=aborting, skip_fresh=True)
    s = states(store)
    assert s["decision:Widerspruch"] == "error"
    assert s["decision:Löschung"] == s["guideline:marken"] == "ok"


def test_clean_retry_after_start_failure_returns_to_200_without_stale(tmp_path, store):
    make_all_fresh(store)
    crawler.run_once(settings(tmp_path), store, Client(FetchError("net")),
                     widerspruch=hook, skip_fresh=True)
    crawler.run_once(settings(tmp_path), store, Client(), widerspruch=hook, skip_fresh=True)
    r = status.compute(store)
    assert r["ok"] is True and set(states(store).values()) == {"ok"}
    assert not [e for e in crawler.status_events(store, datetime.now(timezone.utc), 10)]


def test_clean_run_resets_stale_error_counts_of_sources_skipped_as_fresh(tmp_path, store):
    make_all_fresh(store)
    store.set_meta("errors_last_run:decision:Löschung", "1")  # left by an earlier abort
    crawler.run_once(settings(tmp_path), store, Client(), widerspruch=hook, skip_fresh=True)
    assert store.errors_last_run("decision:Löschung") == 0
    assert states(store)["decision:Löschung"] == "ok"
