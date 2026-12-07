from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from smeargle import server, status
from smeargle.auth import KeyStore
from smeargle.config import Settings
from smeargle.store import Store

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
SOURCES = ["decision:Löschung", "decision:Widerspruch",
           "guideline:marken", "guideline:patente", "guideline:designs"]


def iso(dt):
    return dt.isoformat()


@pytest.fixture
def store():
    s = Store(":memory:", check_same_thread=False)
    yield s
    s.close()


def age_db(store, days):
    store.set_meta(status.CREATED_KEY, iso(NOW - timedelta(days=days)))


def finish(store, src, when, errors=0):
    store.set_meta(f"last_run:{src}", iso(when))
    store.set_meta(f"errors_last_run:{src}", str(errors))
    if not errors:
        store.set_meta(status.SOURCE_FINISHED_PREFIX + src, iso(when))


def all_ok(store, when=None):
    when = when or NOW - timedelta(days=1)
    for s in SOURCES:
        finish(store, s, when)
    store.set_meta(status.LAST_FINISHED_KEY, iso(when))


def test_source_list_is_the_five_sources(store):
    assert status.source_names() == SOURCES


def test_everything_ok(store):
    age_db(store, 30)
    all_ok(store)
    r = status.compute(store, NOW)
    assert r["ok"] is True
    assert set(r["sources"]) == set(SOURCES)
    assert {v["state"] for v in r["sources"].values()} == {"ok"}
    assert r["crawler_last_finished"] == iso(NOW - timedelta(days=1))
    one = r["sources"]["decision:Löschung"]
    assert set(one) == {"state", "last_run", "last_success", "consecutive_failures"}
    assert one["consecutive_failures"] == 0
    assert one["last_success"] == iso(NOW - timedelta(days=1))


def test_fresh_install_is_pending_but_ok_for_48_hours(store):
    age_db(store, 1)
    r = status.compute(store, NOW)
    assert r["ok"] is True
    assert {v["state"] for v in r["sources"].values()} == {"pending"}
    assert r["crawler_last_finished"] is None


def test_pending_after_48_hours_is_not_ok(store):
    store.set_meta(status.CREATED_KEY, iso(NOW - timedelta(hours=49)))
    r = status.compute(store, NOW)
    assert r["ok"] is False
    assert {v["state"] for v in r["sources"].values()} == {"pending"}


def test_unknown_creation_time_counts_as_old(store):
    r = status.compute(store, NOW)  # no marker at all: fail safe
    assert r["ok"] is False


def test_writable_store_stamps_creation_time(tmp_path):
    s = Store(tmp_path / "a.db")
    first = s.get_meta(status.CREATED_KEY)
    s.close()
    assert first
    s = Store(tmp_path / "a.db")
    assert s.get_meta(status.CREATED_KEY) == first  # not overwritten
    s.close()


def test_stale_after_default_ten_days(store):
    age_db(store, 60)
    all_ok(store)
    finish(store, "guideline:patente", NOW - timedelta(days=11))
    r = status.compute(store, NOW)
    assert r["ok"] is False
    assert r["sources"]["guideline:patente"]["state"] == "stale"
    assert r["sources"]["guideline:marken"]["state"] == "ok"


def test_stale_days_is_configurable(store):
    age_db(store, 60)
    all_ok(store, NOW - timedelta(days=4))
    assert status.compute(store, NOW, stale_days=5)["ok"] is True
    assert status.compute(store, NOW, stale_days=3)["ok"] is False


def test_error_state_and_failure_streak(store):
    age_db(store, 60)
    all_ok(store)
    finish(store, "decision:Widerspruch", NOW - timedelta(hours=2), errors=3)
    store.set_meta(status.FAIL_STREAK_PREFIX + "decision:Widerspruch", "4")
    r = status.compute(store, NOW)
    w = r["sources"]["decision:Widerspruch"]
    assert r["ok"] is False
    assert w["state"] == "error" and w["consecutive_failures"] == 4
    assert w["last_success"] == iso(NOW - timedelta(days=1))


def test_robots_changed_blocks_everything(store):
    age_db(store, 60)
    all_ok(store)
    store.set_meta("robots_changed:www.ige.ch", iso(NOW))
    r = status.compute(store, NOW)
    assert r["ok"] is False
    assert {v["state"] for v in r["sources"].values()} == {"blocked"}


def test_robots_unavailable_marker_blocks(store):
    age_db(store, 60)
    all_ok(store)
    store.set_meta(status.BLOCKED_KEY, "robots_unavailable")
    assert status.compute(store, NOW)["ok"] is False


def test_open_backfill_with_recent_run_is_ok(store):
    age_db(store, 60)
    all_ok(store)
    store.delete_meta(status.SOURCE_FINISHED_PREFIX + "decision:Widerspruch")
    store.set_meta("backfill:decision:Widerspruch", "1")
    store.set_meta("last_run:decision:Widerspruch", iso(NOW - timedelta(hours=3)))
    store.set_meta("errors_last_run:decision:Widerspruch", "0")
    assert status.compute(store, NOW)["sources"]["decision:Widerspruch"]["state"] == "ok"


def test_garbage_meta_does_not_crash(store):
    age_db(store, 60)
    store.set_meta("last_run:decision:Löschung", "garbage")
    store.set_meta(status.SOURCE_FINISHED_PREFIX + "decision:Löschung", "garbage")
    store.set_meta(status.FAIL_STREAK_PREFIX + "decision:Löschung", "x")
    r = status.compute(store, NOW)
    assert r["sources"]["decision:Löschung"]["state"] in {"pending", "stale"}


# ---- endpoint ---------------------------------------------------------------------------------


def make_client(tmp_path, store, stale_days=10):
    ks = KeyStore(tmp_path / "keys.json")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json", allowed_hosts=["testserver"],
                        stale_days=stale_days)
    return TestClient(server.create_app(settings, store, ks), base_url="http://testserver")


def real_now_ok(store):
    now = datetime.now(timezone.utc)
    store.set_meta(status.CREATED_KEY, iso(now - timedelta(days=60)))
    for s in SOURCES:
        finish(store, s, now - timedelta(days=1))
    store.set_meta(status.LAST_FINISHED_KEY, iso(now - timedelta(days=1)))


def test_status_endpoint_200_without_key(tmp_path, store):
    real_now_ok(store)
    with make_client(tmp_path, store) as c:
        r = c.get("/status")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and set(body["sources"]) == set(SOURCES)
    assert set(body) == {"ok", "crawler_last_finished", "warnings", "sources"}


def test_status_endpoint_503_when_stale(tmp_path, store):
    real_now_ok(store)
    old = datetime.now(timezone.utc) - timedelta(days=12)
    finish(store, "guideline:designs", old)
    with make_client(tmp_path, store) as c:
        r = c.get("/status")
    assert r.status_code == 503
    assert r.json()["ok"] is False
    assert r.json()["sources"]["guideline:designs"]["state"] == "stale"


def test_status_endpoint_respects_stale_days_setting(tmp_path, store):
    real_now_ok(store)
    for src in SOURCES:
        finish(store, src, datetime.now(timezone.utc) - timedelta(days=2))
    with make_client(tmp_path, store, stale_days=3) as c:
        assert c.get("/status").status_code == 200
    with make_client(tmp_path, store, stale_days=1) as c:
        assert c.get("/status").status_code == 503


def test_status_endpoint_503_on_robots_block(tmp_path, store):
    real_now_ok(store)
    store.set_meta("robots_changed:ph.ige.ch", "2026-12-01")
    with make_client(tmp_path, store) as c:
        assert c.get("/status").status_code == 503


def test_status_endpoint_503_when_store_unavailable(tmp_path, store):
    real_now_ok(store)
    with make_client(tmp_path, store) as c:
        store.close()
        r = c.get("/status")
    assert r.status_code == 503 and r.json() == {"ok": False, "error": "unavailable"}


def test_status_does_not_write(tmp_path):
    p = tmp_path / "ro.db"
    w = Store(p)
    w.close()
    ro = Store(p, check_same_thread=False, read_only=True)
    r = status.compute(ro, NOW)
    assert "sources" in r
    ro.close()


def test_status_leaks_no_texts(tmp_path, store):
    real_now_ok(store)
    store.set_meta("last_fetch_ok:guideline:marken", "SECRETTEXT")
    store.set_meta("edition:richtlinie-marken-1", "SECRETTEXT")
    with make_client(tmp_path, store) as c:
        assert "SECRETTEXT" not in c.get("/status").text


def test_health_semantics_unchanged_when_crawler_unhappy(tmp_path, store):
    store.set_meta("robots_changed:ph.ige.ch", "2026-12-01")  # status would be 503
    with make_client(tmp_path, store) as c:
        r = c.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
def test_status_accepts_only_get(tmp_path, store, method):
    real_now_ok(store)
    with make_client(tmp_path, store) as c:
        assert c.request(method, "/status").status_code in (401, 405)


@pytest.mark.parametrize("path", ["/status/", "/status/x", "/statusx", "/mcp", "/other"])
def test_other_paths_still_need_a_key(tmp_path, store, path):
    real_now_ok(store)
    with make_client(tmp_path, store) as c:
        for method in ("GET", "POST"):
            assert c.request(method, path).status_code == 401


def test_stale_days_env_parsing():
    base = {"CRAWLER_CONTACT": "ops@example.org"}
    assert Settings.from_env(base).stale_days == 10
    assert Settings.from_env({**base, "STALE_DAYS": "14"}).stale_days == 14
    for bad in ("0", "-3", "abc"):
        with pytest.raises(ValueError, match="STALE_DAYS"):
            Settings.from_env({**base, "STALE_DAYS": bad})
