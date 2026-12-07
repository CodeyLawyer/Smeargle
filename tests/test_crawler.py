from datetime import datetime, timedelta, timezone

import httpx
import pytest

from smeargle import crawler
from smeargle.config import Settings
from smeargle.fetch import FetchError, RobotsChanged, RobotsUnavailable
from smeargle.ingest import GUIDELINE_SOURCES, IngestReport
from smeargle.store import Store

LIST_URL = crawler.LOESCHUNG_LIST_URL
LIST_HTML = "<html><body><p>nothing</p></body></html>"


def settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.invalid", key_file=tmp_path / "k")


class FakeClient:
    def __init__(self, start_exc=None, fail=None, changed_on=None):
        self.start_exc = start_exc
        self.fail = fail or {}  # url -> Exception
        self.changed_on = changed_on  # url that raises RobotsChanged
        self.calls = []
        self.started = False

    def start(self):
        self.started = True
        if self.start_exc:
            raise self.start_exc

    def get(self, url):
        self.calls.append(url)
        if url == self.changed_on:
            raise RobotsChanged("changed")
        if url in self.fail:
            raise self.fail[url]
        if url == LIST_URL:
            return httpx.Response(200, content=LIST_HTML.encode())
        return httpx.Response(404, content=b"")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_robots_unavailable_aborts_before_any_fetch(tmp_path, store):
    c = FakeClient(start_exc=RobotsUnavailable("down"))
    rep = crawler.run_once(settings(tmp_path), store, c)
    assert c.calls == []
    assert rep.errors and "robots" in rep.errors[0].lower()
    assert store.errors_last_run("decision:Löschung") == 1
    assert store.errors_last_run("guideline:marken") == 1


def test_robots_changed_aborts_and_records_error(tmp_path, store):
    first = GUIDELINE_SOURCES[0].url
    c = FakeClient(changed_on=first)
    rep = crawler.run_once(settings(tmp_path), store, c)
    # no further guideline fetch after the change was detected
    assert c.calls.count(first) == 1
    assert store.get_meta("crawler:last_finished") is None
    assert [u for u in c.calls if u in {s.url for s in GUIDELINE_SOURCES[1:]}] == []
    assert any("robots" in e.lower() for e in rep.errors)
    for s in GUIDELINE_SOURCES:
        assert (store.errors_last_run(f"guideline:{s.area}") or 0) >= 1


def test_run_records_report_in_meta(tmp_path, store):
    c = FakeClient(fail={LIST_URL: FetchError("down")})
    rep = crawler.run_once(settings(tmp_path), store, c)
    assert isinstance(rep, IngestReport)
    assert c.started
    for s in GUIDELINE_SOURCES:
        assert store.last_run(f"guideline:{s.area}") is not None
        assert store.errors_last_run(f"guideline:{s.area}") == 1  # HTTP 404 each
    assert store.get_meta("crawler:last_finished") is None  # every source failed (404)


def test_last_finished_set_if_one_source_completed(tmp_path, store):
    c = FakeClient(fail={LIST_URL: FetchError("down")})
    crawler.run_once(settings(tmp_path), store, c, widerspruch=lambda cl, st: IngestReport(new=1))
    assert store.get_meta("crawler:last_finished") is not None


def test_error_in_one_source_does_not_stop_the_others(tmp_path, store, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("parse broke")
    monkeypatch.setattr(crawler, "ingest_loeschung", boom)
    c = FakeClient()
    rep = crawler.run_once(settings(tmp_path), store, c)
    assert any("parse broke" in e for e in rep.errors)
    assert store.errors_last_run("decision:Löschung") == 1
    assert GUIDELINE_SOURCES[0].url in c.calls


def test_widerspruch_hook_is_called_when_given(tmp_path, store):
    seen = []
    def hook(client, st):
        seen.append(client)
        return IngestReport(new=2)
    rep = crawler.run_once(settings(tmp_path), store, FakeClient(), widerspruch=hook)
    assert seen and rep.new == 2


NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


def mark_all_fresh(store, when, with_widerspruch=False):
    for src in crawler._all_sources(with_widerspruch):
        store.set_meta(crawler.SOURCE_FINISHED_PREFIX + src, when.isoformat())


def test_loop_skips_when_last_run_younger_than_seven_days(tmp_path, store):
    mark_all_fresh(store, NOW - timedelta(days=3))
    runs, sleeps = [], []

    def sleep(s):
        sleeps.append(s)
        raise KeyboardInterrupt

    crawler.run_loop(settings(tmp_path), store, FakeClient,
                     run=lambda *a, **k: runs.append(1) or IngestReport(),
                     sleep=sleep, now=lambda: NOW)
    assert runs == []
    assert 0 < sleeps[0] <= 4 * 86400 + 1


def test_loop_runs_when_due_then_waits(tmp_path, store):
    mark_all_fresh(store, NOW - timedelta(days=8))
    runs = []

    def sleep(s):
        raise KeyboardInterrupt

    crawler.run_loop(settings(tmp_path), store, FakeClient,
                     run=lambda *a, **k: runs.append(1) or IngestReport(),
                     sleep=sleep, now=lambda: NOW)
    assert runs == [1]


def test_loop_runs_on_first_start(tmp_path, store):
    runs = []
    crawler.run_loop(settings(tmp_path), store, FakeClient,
                     run=lambda *a, **k: runs.append(1) or IngestReport(),
                     sleep=lambda s: (_ for _ in ()).throw(KeyboardInterrupt), now=lambda: NOW)
    assert runs == [1]


def test_loeschung_list_url_matches_canonical_url_of_captured_fixture():
    from pathlib import Path

    from smeargle.crawler import LOESCHUNG_LIST_URL

    html = (Path(__file__).parent / "fixtures" / "loeschungsliste_de.html").read_text(encoding="utf-8")
    assert f'rel="canonical" href="{LOESCHUNG_LIST_URL}"' in html


def run_loop_with(tmp_path, store, run, sleeps=None, stop_after=1, client_factory=FakeClient):
    sleeps = sleeps if sleeps is not None else []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) >= stop_after:
            raise KeyboardInterrupt

    crawler.run_loop(settings(tmp_path), store, client_factory, run=run, sleep=sleep, now=lambda: NOW)
    return sleeps


def test_loop_failed_run_retries_after_one_hour_without_marking_finished(tmp_path, store):
    calls = []

    def run(*a, **k):
        calls.append(1)
        raise RuntimeError("sqlite boom")

    sleeps = run_loop_with(tmp_path, store, run, stop_after=2)
    assert calls == [1, 1]
    assert sleeps == [3600.0, 3600.0]
    assert store.get_meta("crawler:last_finished") is None


def test_loop_future_timestamp_is_clamped(tmp_path, store):
    mark_all_fresh(store, NOW + timedelta(days=300))
    runs = []
    sleeps = run_loop_with(tmp_path, store, lambda *a, **k: runs.append(1) or IngestReport())
    assert runs == []
    assert sleeps[0] <= 3600.0


def test_loop_new_client_per_run_robots_change_between_runs(tmp_path, store):
    clients = []

    def factory():
        c = FakeClient(start_exc=RobotsChanged("x") if clients else None)
        clients.append(c)
        return c

    n = []
    clock = [datetime.now(timezone.utc)]  # store stamps use the real clock

    def sleep(sec):
        n.append(sec)
        clock[0] += timedelta(hours=2)  # the failed sources are due again
        if len(n) >= 2:
            raise KeyboardInterrupt

    crawler.run_loop(settings(tmp_path), store, factory, sleep=sleep, now=lambda: clock[0])
    assert len(clients) >= 2 and clients[0] is not clients[1]


def test_robots_unavailable_mid_run_latches(tmp_path, store, loeschung_ok):
    first = GUIDELINE_SOURCES[0].url

    class C(FakeClient):
        def get(self, url):
            if url == first:
                self.calls.append(url)
                raise RobotsUnavailable("gone")
            return super().get(url)

    c = C()
    rep = crawler.run_once(settings(tmp_path), store, c)
    assert [u for u in c.calls if u in {s.url for s in GUIDELINE_SOURCES[1:]}] == []
    assert any("robots" in e.lower() for e in rep.errors)
    assert store.get_meta("crawler:last_finished") is None
    assert store.errors_last_run("decision:Löschung") != 1  # finished before the abort
    for src in [f"guideline:{s.area}" for s in GUIDELINE_SOURCES]:
        assert store.errors_last_run(src) == 1


def test_robots_change_mid_loeschung_does_not_finalise_baseline(tmp_path, store, monkeypatch):
    from smeargle.parse_lists import ListEntry

    page = "<html></html>"
    entries = [
        ListEntry(number="1", date="01.01.2020", url="https://www.ige.ch/a.pdf", rechtskraft=None, language_label=""),
        ListEntry(number="2", date="02.01.2020", url="https://www.ige.ch/b.pdf", rechtskraft=None, language_label=""),
    ]
    import smeargle.ingest as ing
    monkeypatch.setattr(ing, "parse_loeschung_list", lambda html, url: entries)

    class C(FakeClient):
        def get(self, url):
            if url == LIST_URL:
                return httpx.Response(200, content=page.encode())
            self.calls.append(url)
            raise RobotsChanged("changed")

    c = C()
    rep = crawler.run_once(settings(tmp_path), store, c)
    assert not store.has_baseline("decision:Löschung")
    assert store.get_meta("backfill:decision:Löschung") is None
    assert c.calls == ["https://www.ige.ch/a.pdf"]  # one request, then abort
    assert store.errors_last_run("decision:Löschung") == 1
    assert sum("robots" in e.lower() for e in rep.errors) == 1


def test_widerspruch_hook_exception_is_isolated(tmp_path, store):
    def hook(client, st):
        raise RuntimeError("hook broke")

    c = FakeClient()
    rep = crawler.run_once(settings(tmp_path), store, c, widerspruch=hook)
    assert any("hook broke" in e for e in rep.errors)
    assert store.errors_last_run("decision:Widerspruch") == 1


def test_lock_second_holder_is_refused(tmp_path):
    first = crawler.acquire_lock(tmp_path / "crawler.lock")
    try:
        with pytest.raises(crawler.LockHeld):
            crawler.acquire_lock(tmp_path / "crawler.lock")
    finally:
        first.close()
    crawler.acquire_lock(tmp_path / "crawler.lock").close()


def test_main_exit_code_3_when_locked(tmp_path, monkeypatch):
    monkeypatch.setenv("CRAWLER_CONTACT", "x@example.org")
    monkeypatch.setenv("SMEARGLE_DATA_DIR", str(tmp_path))
    held = crawler.acquire_lock(tmp_path / "crawler.lock")
    try:
        assert crawler.main() == 3
    finally:
        held.close()


def test_main_activates_widerspruch_hook_and_tolerates_missing_robots_on_ph_only(tmp_path, monkeypatch):
    from smeargle.ingest import ingest_widerspruch

    monkeypatch.setenv("CRAWLER_CONTACT", "x@example.org")
    monkeypatch.setenv("SMEARGLE_DATA_DIR", str(tmp_path))
    seen = {}

    def fake_run_once(settings, store, client, **kw):
        seen.update(kw)
        seen["client"] = client
        return IngestReport()

    monkeypatch.setattr(crawler, "run_once", fake_run_once)
    assert crawler.main() == 0
    assert seen["widerspruch"] is ingest_widerspruch
    assert seen["client"]._allow_missing_hosts == {"ph.ige.ch"}
    assert not seen["client"]._allow_missing_all


@pytest.fixture
def loeschung_ok(monkeypatch):
    """A Löschung step that succeeded (the plain FakeClient list page parses to 0 entries,
    which is an error since I1)."""
    monkeypatch.setattr(crawler, "ingest_loeschung", lambda *a, **k: IngestReport(unchanged=1))


def test_ph_robots_problem_aborts_only_the_widerspruch_source(tmp_path, store, loeschung_ok):
    from smeargle.ingest import RunAborted  # noqa: F401
    from tests.pdfmaker import make_pdf

    class Client(FakeClient):
        def get(self, url):
            if url in {g.url for g in GUIDELINE_SOURCES}:
                self.calls.append(url)
                return httpx.Response(200, content=make_pdf(["Richtlinie Text Abschnitt eins."]))
            return super().get(url)

    def hook(client, st):
        client.get("https://ph.ige.ch/")  # guard turns the robots problem into RunAborted
        return IngestReport()

    c = Client(fail={"https://ph.ige.ch/": RobotsUnavailable("5xx")})
    rep = crawler.run_once(settings(tmp_path), store, c, widerspruch=hook)
    assert any("decision:Widerspruch" in e for e in rep.errors)
    assert store.errors_last_run("decision:Widerspruch") == 1
    assert store.errors_last_run("decision:Löschung") != 1
    for g in GUIDELINE_SOURCES:
        assert store.errors_last_run(f"guideline:{g.area}") == 0
    assert store.get_meta("crawler:last_finished") is None


def _pdf_client():
    from tests.pdfmaker import make_pdf

    class Client(FakeClient):
        def get(self, url):
            if url in {g.url for g in GUIDELINE_SOURCES}:
                self.calls.append(url)
                return httpx.Response(200, content=make_pdf(["Richtlinie Text Abschnitt eins."]))
            return super().get(url)

    return Client


def _ph_abort_hook(client, st):
    client.get("https://ph.ige.ch/")
    return IngestReport()


def test_retry_after_ph_abort_skips_finished_sources(tmp_path, store, loeschung_ok):
    Client = _pdf_client()
    c1 = Client(fail={"https://ph.ige.ch/": RobotsUnavailable("5xx")})
    crawler.run_once(settings(tmp_path), store, c1, widerspruch=_ph_abort_hook)
    assert store.get_meta("crawler:source_finished:decision:Löschung") is not None
    c2 = Client()
    crawler.run_once(settings(tmp_path), store, c2, widerspruch=lambda cl, st: IngestReport(new=1),
                     skip_fresh=True)
    assert LIST_URL not in c2.calls
    assert [u for u in c2.calls if u in {g.url for g in GUIDELINE_SOURCES}] == []
    assert store.get_meta("crawler:last_finished") is not None


def test_skip_fresh_off_runs_everything(tmp_path, store):
    Client = _pdf_client()
    crawler.run_once(settings(tmp_path), store, Client())
    c2 = Client()
    crawler.run_once(settings(tmp_path), store, c2)
    assert LIST_URL in c2.calls


def test_source_with_open_backfill_is_not_marked_finished(tmp_path, store):
    store.set_meta("backfill:decision:Löschung", "1")
    crawler.run_once(settings(tmp_path), store, _pdf_client()())
    assert store.get_meta("crawler:source_finished:decision:Löschung") is None
    assert store.get_meta(f"crawler:source_finished:guideline:{GUIDELINE_SOURCES[0].area}") is not None


def test_source_with_errors_is_not_marked_finished(tmp_path, store):
    crawler.run_once(settings(tmp_path), store, FakeClient())  # guideline PDFs 404
    assert store.get_meta(f"crawler:source_finished:guideline:{GUIDELINE_SOURCES[0].area}") is None


def test_old_marker_runs_source_again_and_future_marker_is_clamped(tmp_path, store):
    Client = _pdf_client()
    old = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=300)).isoformat()
    store.set_meta("crawler:source_finished:decision:Löschung", old)
    for g in GUIDELINE_SOURCES:
        store.set_meta(f"crawler:source_finished:guideline:{g.area}", future)
    c = Client()
    crawler.run_once(settings(tmp_path), store, c, skip_fresh=True)
    assert LIST_URL in c.calls  # older than 7 days -> runs
    assert [u for u in c.calls if u in {g.url for g in GUIDELINE_SOURCES}] == []  # future = now = fresh


def test_loop_passes_skip_fresh(tmp_path, store):
    seen = {}
    run_loop_with(tmp_path, store, lambda *a, **k: seen.update(k) or IngestReport())
    assert seen["skip_fresh"] is True


# ---- robots digest between runs (C1) --------------------------------------------------------

ROBOTS_A = b"User-agent: *\nDisallow: /a\n"
ROBOTS_B = ROBOTS_A + b"Disallow: /*loeschungsverfahren*\n"


class RobotsServer:
    def __init__(self, body=ROBOTS_A):
        self.body = body
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path == "/robots.txt":
            if request.url.host == "ph.ige.ch":
                return httpx.Response(404)
            return httpx.Response(200, content=self.body)
        return httpx.Response(404)


def real_client(tmp_path, store, server):
    from smeargle.fetch import PoliteClient
    from smeargle.fetch import RobotsChangedSinceAck
    from smeargle import robots

    return PoliteClient(
        settings(tmp_path), transport=httpx.MockTransport(server),
        sleep=lambda s: None, allow_missing_robots={"ph.ige.ch"},
        robots_gate=robots.make_gate(store, RobotsChangedSinceAck),
    )


def test_first_run_stores_digest_and_changed_robots_aborts_next_run(tmp_path, store):
    srv = RobotsServer()
    crawler.run_once(settings(tmp_path), store, real_client(tmp_path, store, srv))
    assert store.get_meta("robots_digest:www.ige.ch")

    srv.body = ROBOTS_B
    before = len(srv.requests)
    rep = crawler.run_once(settings(tmp_path), store, real_client(tmp_path, store, srv))
    assert len(srv.requests) - before == 1  # only robots.txt, nothing else
    assert any("robots" in e.lower() and "ack-robots" in e for e in rep.errors)
    for src in ["decision:Löschung", *[f"guideline:{s.area}" for s in GUIDELINE_SOURCES]]:
        assert store.errors_last_run(src) == 1
    from smeargle import queries
    ov = queries.sources_overview(store)
    assert "www.ige.ch" in ov["robots_changed"]


def test_ack_robots_stores_digest_prints_changes_and_next_run_proceeds(tmp_path, store):
    srv = RobotsServer()
    crawler.run_once(settings(tmp_path), store, real_client(tmp_path, store, srv))
    srv.body = ROBOTS_B
    out = []
    n = len(srv.requests)
    rc = crawler.ack_robots(store, real_client(tmp_path, store, srv), out=out.append)
    assert rc == 0
    assert {r.url.path for r in srv.requests[n:]} == {"/robots.txt"}
    assert any("+ Disallow: /*loeschungsverfahren*" in line for line in out)
    from smeargle import queries
    assert "robots_changed" not in queries.sources_overview(store)
    rep = crawler.run_once(settings(tmp_path), store, real_client(tmp_path, store, srv))
    assert not any("ack-robots" in e for e in rep.errors)  # the run proceeded


def test_ack_robots_fetch_failure_stores_nothing(tmp_path, store):
    class Down(RobotsServer):
        def __call__(self, request):
            return httpx.Response(503)

    out = []
    rc = crawler.ack_robots(store, real_client(tmp_path, store, Down()), out=out.append)
    assert rc == 1
    assert store.get_meta("robots_digest:www.ige.ch") is None


# ---- per-source retry schedule (I7) ---------------------------------------------------------


def test_failed_source_retried_within_an_hour_fresh_sources_skipped(tmp_path, store, monkeypatch):
    clock = [datetime.now(timezone.utc)]  # store stamps use the real clock
    store_calls = []

    def fake_loeschung(client, st, **k):
        store_calls.append("loeschung")
        return IngestReport(errors=["list: down"])

    monkeypatch.setattr(crawler, "ingest_loeschung", fake_loeschung)
    guideline_calls = []
    monkeypatch.setattr(
        crawler, "ingest_guidelines",
        lambda c, st: guideline_calls.append(1) or IngestReport(unchanged=3))
    sleeps = []

    def sleep(sec):
        sleeps.append(sec)
        clock[0] += timedelta(seconds=sec)
        if len(sleeps) >= 3:
            raise KeyboardInterrupt

    class Quiet(FakeClient):
        pass

    crawler.run_loop(settings(tmp_path), store, Quiet, sleep=sleep, now=lambda: clock[0])
    # guidelines finished in the first pass and were skipped on the retries; Löschung retried
    assert guideline_calls == [1]
    assert len(store_calls) >= 2
    assert sleeps[0] <= 3600.0
    # first retry about one hour later, then backoff (2 h) is capped by the 1 h slice
    assert all(s <= 3600.0 for s in sleeps)


def test_backoff_doubles_up_to_24_hours():
    assert crawler._backoff(1).total_seconds() == 3600
    assert crawler._backoff(2).total_seconds() == 7200
    assert crawler._backoff(3).total_seconds() == 4 * 3600
    assert crawler._backoff(20).total_seconds() == 24 * 3600


def test_next_due_uses_per_source_markers(tmp_path, store):
    srcs = crawler._all_sources(False)
    for s_ in srcs:
        store.set_meta(crawler.SOURCE_FINISHED_PREFIX + s_, (NOW - timedelta(days=1)).isoformat())
    due = crawler._next_due(store, srcs, NOW)
    assert 5.9 * 86400 < due <= 6 * 86400
    # one source fails: it is due about an hour after its last attempt, the others are not
    bad = srcs[0]
    store.delete_meta(crawler.SOURCE_FINISHED_PREFIX + bad)
    store.set_meta(f"last_run:{bad}", (NOW - timedelta(minutes=30)).isoformat())
    assert 1700 < crawler._next_due(store, srcs, NOW) <= 1800
    # never attempted: now
    store.delete_meta(f"last_run:{bad}")
    assert crawler._next_due(store, srcs, NOW) == 0.0


def test_fail_streak_backoff_is_persisted(tmp_path, store):
    srcs = crawler._all_sources(False)
    bad = srcs[0]
    store.record_run(bad, errors=2)
    crawler._update_streaks(store, srcs, NOW)
    crawler._update_streaks(store, srcs, NOW)
    assert store.get_meta(crawler.FAIL_STREAK_PREFIX + bad) == "2"
    store.set_meta(crawler.SOURCE_FINISHED_PREFIX + bad, NOW.isoformat())
    crawler._update_streaks(store, srcs, NOW)
    assert store.get_meta(crawler.FAIL_STREAK_PREFIX + bad) is None


def test_ack_prints_before_storing_and_resets_backoff(tmp_path, store):
    srv = RobotsServer()
    crawler.run_once(settings(tmp_path), store, real_client(tmp_path, store, srv))
    srv.body = ROBOTS_B
    for src in crawler._all_sources(True):
        store.set_meta(crawler.FAIL_STREAK_PREFIX + src, "5")
    seen = []

    def out(line):
        # nothing may be stored while the diff is still being printed
        seen.append((line, store.get_meta("robots_digest:www.ige.ch")))

    crawler.ack_robots(store, real_client(tmp_path, store, srv), out=out)
    from smeargle import robots as rb
    old = rb.digest_of(ROBOTS_A)
    assert all(d == old for line, d in seen if line != "robots.txt acknowledged; the next run proceeds.")
    assert store.get_meta("robots_digest:www.ige.ch") == rb.digest_of(ROBOTS_B)
    assert all(store.get_meta(crawler.FAIL_STREAK_PREFIX + s_) is None for s_ in crawler._all_sources(True))
