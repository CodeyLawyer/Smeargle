from datetime import datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from smeargle import alerts, crawler, status
from smeargle.config import Settings
from smeargle.events import ERROR, WARNING, Event
from smeargle.store import Store
from tests.test_alerts import ENV, fake_smtp, mails  # noqa: F401
from tests.test_status import make_client, real_now_ok

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_guideline_404_opens_an_alert_that_gets_resolved(tmp_path, store, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)

    class C:
        def start(self):
            pass

        def get(self, url):
            return httpx.Response(404, content=b"")
    st = Settings(data_dir=tmp_path, crawler_contact="x@example.org", key_file=tmp_path / "k")
    rep = crawler.run_once(st, store, C())
    assert any(e.key == "source_errors:guideline:marken" and e.level == ERROR for e in rep.events)
    assert store.get_meta(alerts.OPEN_PREFIX + "guideline:marken")


def test_503_unavailable_path_has_no_store_header(tmp_path):
    s = Store(":memory:", check_same_thread=False)
    real_now_ok(s)
    with make_client(tmp_path, s) as c:
        s.close()
        r = c.get("/status")
    assert r.status_code == 503 and r.headers["cache-control"] == "no-store"


def test_mailto_prefix_in_crawler_contact_is_accepted():
    env = {k: v for k, v in ENV.items() if k != "SMEARGLE_SMTP_TO"}
    cfg = alerts.config_from_env({**env, "CRAWLER_CONTACT": "mailto:operator@example.org"})
    assert cfg.recipients == ("operator@example.org",)
    cfg = alerts.config_from_env({**env, "CRAWLER_CONTACT": "MAILTO:operator@example.org"})
    assert cfg.recipients == ("operator@example.org",)


def test_single_timestamp_parser_and_declared_stale_days_type():
    assert crawler._parse_ts is status.parse_ts and alerts._ts is status.parse_ts
    assert status.parse_ts("2026-12-20T12:00:00Z") == NOW
    assert status.parse_ts("garbage") is None and status.parse_ts(None) is None
    assert Settings.__dataclass_fields__["stale_days"].type in (int, "int")
    assert isinstance(Settings.from_env({"CRAWLER_CONTACT": "a@b.ch"}).stale_days, int)


def ev(key, source, level=ERROR):
    return Event(key, level, source, "m")


def test_alternating_keys_of_one_outage_do_not_realert_within_20h(store):
    store.set_meta(status.CREATED_KEY, "2000-01-01T00:00:00+00:00")
    send = lambda events, t: alerts.process(  # noqa: E731
        store, events, env=ENV, now=NOW + t, stale_days=10)
    src = "decision:Löschung"
    assert send([ev("source_failed:" + src, src)], timedelta(0)) is True
    assert send([ev("empty_list:" + src, src)], timedelta(hours=2)) is False
    assert send([ev("source_errors:" + src, src)], timedelta(hours=19)) is False
    assert send([ev("empty_list:" + src, src)], timedelta(hours=21)) is True
    assert len(mails()) == 2


def test_other_sources_and_warnings_are_not_suppressed(store):
    store.set_meta(status.CREATED_KEY, "2000-01-01T00:00:00+00:00")
    send = lambda events, t: alerts.process(  # noqa: E731
        store, events, env=ENV, now=NOW + t, stale_days=10)
    assert send([ev("source_failed:a", "guideline:marken")], timedelta(0)) is True
    assert send([ev("source_failed:b", "guideline:patente")], timedelta(hours=1)) is True
    assert send([ev("guideline_fetch_failed:marken", "guideline:marken", WARNING)],
                timedelta(hours=2)) is True
