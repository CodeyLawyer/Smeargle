"""Optional fixed weekly crawl window (CRAWL_WEEKDAY / CRAWL_HOUR, UTC)."""
from datetime import datetime, timedelta, timezone

import pytest

from smeargle import crawler
from smeargle.config import Settings
from smeargle.ingest import LOESCHUNG_SOURCE, IngestReport
from smeargle.store import Store
from tests.test_crawler import FakeClient

UTC = timezone.utc
W = datetime(2026, 12, 6, 3, tzinfo=UTC)  # Sunday 03:00 UTC: window start for (6, 3)
TUESDAY = datetime(2026, 12, 8, 12, tzinfo=UTC)  # window closed
SOURCES = crawler._all_sources(False)


def plain(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.invalid", key_file=tmp_path / "k")


def windowed(tmp_path, weekday=6, hour=3):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.invalid", key_file=tmp_path / "k",
                    crawl_weekday=weekday, crawl_hour=hour)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def mark(store, when, sources=SOURCES):
    """Clean finished marker; the last attempt is the successful one."""
    for src in sources:
        store.set_meta(crawler.SOURCE_FINISHED_PREFIX + src, when.isoformat())
        store.set_meta(f"last_run:{src}", when.isoformat())
        store.set_meta(f"errors_last_run:{src}", "0")


def loop_once(settings, store, t, run):
    """One pass of run_loop at fake time `t`; returns the first sleep."""
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        raise KeyboardInterrupt

    crawler.run_loop(settings, store, FakeClient, run=run, sleep=sleep, now=lambda: t)
    return sleeps[0]


# ---- config ---------------------------------------------------------------------------------

BASE_ENV = {"CRAWLER_CONTACT": "x@example.org"}


def test_window_off_by_default():
    s = Settings.from_env(BASE_ENV)
    assert s.crawl_weekday is None
    assert s.crawl_hour == 3


def test_window_values_are_parsed():
    s = Settings.from_env({**BASE_ENV, "CRAWL_WEEKDAY": " 6 ", "CRAWL_HOUR": "5"})
    assert (s.crawl_weekday, s.crawl_hour) == (6, 5)
    s = Settings.from_env({**BASE_ENV, "CRAWL_WEEKDAY": "0", "CRAWL_HOUR": "0"})
    assert (s.crawl_weekday, s.crawl_hour) == (0, 0)
    assert Settings.from_env({**BASE_ENV, "CRAWL_WEEKDAY": "", "CRAWL_HOUR": ""}).crawl_weekday is None
    # leading zeros are accepted for both
    s = Settings.from_env({**BASE_ENV, "CRAWL_WEEKDAY": "06", "CRAWL_HOUR": "07"})
    assert (s.crawl_weekday, s.crawl_hour) == (6, 7)


@pytest.mark.parametrize("name,value", [
    ("CRAWL_WEEKDAY", "7"), ("CRAWL_WEEKDAY", "-1"), ("CRAWL_WEEKDAY", "Sun"), ("CRAWL_WEEKDAY", "1.5"),
    ("CRAWL_WEEKDAY", "07"), ("CRAWL_WEEKDAY", "+6"), ("CRAWL_WEEKDAY", "-0"),
    ("CRAWL_WEEKDAY", "٦"), ("CRAWL_WEEKDAY", "6_0"), ("CRAWL_WEEKDAY", "6.0"),
    ("CRAWL_HOUR", "24"), ("CRAWL_HOUR", "-1"), ("CRAWL_HOUR", "x"),
    ("CRAWL_HOUR", "+5"), ("CRAWL_HOUR", "-0"), ("CRAWL_HOUR", "٥"), ("CRAWL_HOUR", "1_0"),
])
def test_invalid_window_values_are_rejected(name, value):
    with pytest.raises(ValueError, match=name):
        Settings.from_env({**BASE_ENV, name: value})


def test_main_refuses_invalid_weekday(tmp_path, monkeypatch):
    monkeypatch.setenv("CRAWLER_CONTACT", "x@example.org")
    monkeypatch.setenv("SMEARGLE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CRAWL_WEEKDAY", "9")
    monkeypatch.setattr(crawler, "PoliteClient", lambda *a, **k: pytest.fail("must not crawl"))
    monkeypatch.setattr(crawler, "run_once", lambda *a, **k: pytest.fail("must not crawl"))
    assert crawler.main() == 2


@pytest.mark.parametrize("weekday,hour,warned", [("", "5", True), ("6", "5", False), ("", "", False)])
def test_main_warns_when_hour_is_set_without_weekday(tmp_path, monkeypatch, caplog, weekday, hour, warned):
    monkeypatch.setenv("CRAWLER_CONTACT", "x@example.org")
    monkeypatch.setenv("SMEARGLE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CRAWL_WEEKDAY", weekday)
    monkeypatch.setenv("CRAWL_HOUR", hour)
    monkeypatch.setattr(crawler, "PoliteClient", lambda *a, **k: object())  # never crawls
    monkeypatch.setattr(crawler, "run_once", lambda *a, **k: IngestReport())
    with caplog.at_level("WARNING", logger="smeargle.crawler"):
        assert crawler.main() == 0
    hits = [r for r in caplog.records if r.levelname == "WARNING" and "CRAWL_HOUR" in r.getMessage()]
    assert bool(hits) is warned


# ---- pure window functions ------------------------------------------------------------------


def test_in_window_boundaries():
    assert crawler._in_window(W, 6, 3)
    assert crawler._in_window(W.replace(minute=59, second=59), 6, 3)
    assert not crawler._in_window(W.replace(hour=4), 6, 3)
    assert not crawler._in_window(W - timedelta(seconds=1), 6, 3)
    assert not crawler._in_window(W - timedelta(days=1), 6, 3)  # Saturday 03:00
    # an aware non-UTC time is judged in UTC: 04:30+01:00 is 03:30 UTC
    assert crawler._in_window(datetime(2026, 12, 6, 4, 30, tzinfo=timezone(timedelta(hours=1))), 6, 3)


def test_next_window_start():
    assert crawler._next_window_start(W, 6, 3) == W  # at the start: this window
    assert crawler._next_window_start(W + timedelta(seconds=1), 6, 3) == W + timedelta(days=7)
    assert crawler._next_window_start(W.replace(hour=4), 6, 3) == W + timedelta(days=7)
    assert crawler._next_window_start(W - timedelta(hours=17), 6, 3) == W  # Saturday 10:00
    assert crawler._next_window_start(TUESDAY, 6, 3) == datetime(2026, 12, 13, 3, tzinfo=UTC)
    # wrap Sunday -> Monday
    sunday_late = datetime(2026, 12, 6, 23, 59, 59, tzinfo=UTC)
    assert crawler._next_window_start(sunday_late, 0, 0) == datetime(2026, 12, 7, 0, tzinfo=UTC)
    # DST switch in Europe (28.03.2027) is irrelevant: UTC throughout
    sat = datetime(2027, 3, 27, 12, tzinfo=UTC)
    assert crawler._next_window_start(sat, 6, 3) - sat == timedelta(hours=15)


# ---- schedule (_next_due) -------------------------------------------------------------------


def test_never_run_source_is_due_outside_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=1), SOURCES[1:])
    assert crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path)) == 0.0


def test_open_first_crawl_is_retried_by_backoff_outside_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=1), SOURCES[1:])
    store.set_meta(f"last_run:{SOURCES[0]}", (TUESDAY - timedelta(minutes=30)).isoformat())
    assert 1700 < crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path)) <= 1800


def test_fresh_source_waits_for_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=1))  # Monday 12:00, refresh age reached Wednesday 12:00
    due = crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path))
    assert due == (datetime(2026, 12, 13, 3, tzinfo=UTC) - TUESDAY).total_seconds()


def test_missed_window_waits_for_the_nine_day_net(tmp_path, store):
    """Clean, aged, window missed: no immediate run; due at marker + 9 days (Wednesday 12:00),
    before the next window (Sunday 13.12.), so the source never turns stale."""
    mark(store, TUESDAY - timedelta(days=8))
    due = crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path))
    assert due == timedelta(days=1).total_seconds()


def test_nine_day_net_after_upgrade_or_window_switch(tmp_path, store):
    """Review example: finished under the old scheduler on 06.12. 10:00, window code (Sunday 05)
    live from 13.12. 06:00 (window just over): due 15.12. 10:00, not 20.12. 05:00."""
    from smeargle import status

    s = windowed(tmp_path, 6, 5)
    srcs = crawler._all_sources(True)
    finished = datetime(2026, 12, 6, 10, tzinfo=UTC)
    mark(store, finished, srcs)
    live = datetime(2026, 12, 13, 6, tzinfo=UTC)
    net = datetime(2026, 12, 15, 10, tzinfo=UTC)
    assert crawler._next_due(store, srcs, live, s) == (net - live).total_seconds()
    # run_once agrees: skipped just before the net, run at the net (window closed)
    src = "decision:Widerspruch"
    assert crawler._source_fresh(store, src, net - timedelta(seconds=1), s, window_open=False)
    assert not crawler._source_fresh(store, src, net, s, window_open=False)
    # and /status is still ok at that moment
    assert status.compute(store, net)["sources"][src]["state"] == "ok"


def test_failed_source_is_retried_by_backoff_outside_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=8))
    store.set_meta(crawler.FAIL_STREAK_PREFIX + SOURCES[0], "1")
    store.set_meta(f"last_run:{SOURCES[0]}", (TUESDAY - timedelta(hours=2)).isoformat())
    assert crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path)) <= 0
    store.set_meta(f"last_run:{SOURCES[0]}", (TUESDAY - timedelta(minutes=20)).isoformat())
    assert 2300 < crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path)) <= 2400


def test_interrupted_refresh_resumes_outside_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=8))
    store.set_meta(crawler.ATTEMPT_OPEN_PREFIX + SOURCES[0], (TUESDAY - timedelta(days=2)).isoformat())
    assert crawler._next_due(store, SOURCES, TUESDAY, windowed(tmp_path)) <= 3600


def test_slack_of_two_days(tmp_path, store):
    s = windowed(tmp_path)
    mark(store, W - timedelta(days=2, hours=1))
    assert crawler._next_due(store, SOURCES, W, s) <= 0
    mark(store, W - timedelta(days=1, hours=23))
    assert crawler._next_due(store, SOURCES, W, s) == timedelta(days=7).total_seconds()


def test_gap_between_refreshes_stays_below_stale_days(tmp_path, store):
    """For every finish time across a full week (10-minute steps), the next refresh is due at
    least 2 and at most 9 days later: a normally running schedule never turns /status stale."""
    s = windowed(tmp_path)
    for step in range(7 * 24 * 6):
        finished = W + timedelta(minutes=10 * step)
        mark(store, finished)
        gap = timedelta(seconds=crawler._next_due(store, SOURCES, finished, s))
        assert timedelta(days=2) <= gap <= timedelta(days=9), finished
        assert gap < timedelta(days=Settings.stale_days)


def test_without_window_schedule_is_unchanged(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=9))
    assert crawler._next_due(store, SOURCES, TUESDAY, plain(tmp_path)) <= 0
    assert crawler._next_due(store, SOURCES, TUESDAY) <= 0
    mark(store, TUESDAY - timedelta(days=2))
    assert crawler._next_due(store, SOURCES, TUESDAY, plain(tmp_path)) == timedelta(days=5).total_seconds()


# ---- loop -----------------------------------------------------------------------------------


def _recording_run(calls):
    def run(*a, **k):
        calls.append(k)
        return IngestReport()
    return run


def test_loop_never_run_source_starts_immediately_outside_the_window(tmp_path, store):
    calls = []
    loop_once(windowed(tmp_path), store, TUESDAY, _recording_run(calls))
    assert len(calls) == 1
    assert calls[0]["window_open"] is False and calls[0]["skip_fresh"] is True


def test_loop_due_source_runs_inside_the_window(tmp_path, store):
    mark(store, W - timedelta(days=6))
    calls = []
    loop_once(windowed(tmp_path), store, W + timedelta(minutes=10), _recording_run(calls))
    assert len(calls) == 1
    assert calls[0]["window_open"] is True and calls[0]["skip_fresh"] is True


def test_loop_sleeps_until_the_window_opens(tmp_path, store):
    mark(store, W - timedelta(days=6))
    calls = []
    assert loop_once(windowed(tmp_path), store, W - timedelta(minutes=30), _recording_run(calls)) == 1800
    assert calls == []
    # far from the window: the 1 h slice still bounds the sleep
    assert loop_once(windowed(tmp_path), store, TUESDAY, _recording_run(calls)) == 3600
    assert calls == []


def test_loop_missed_window_does_not_run_at_once(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=8))
    calls = []
    loop_once(windowed(tmp_path), store, TUESDAY, _recording_run(calls))
    assert calls == []


def test_loop_runs_settled_source_at_the_nine_day_net(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=9))
    calls = []
    loop_once(windowed(tmp_path), store, TUESDAY, _recording_run(calls))
    assert len(calls) == 1 and calls[0]["window_open"] is False


def test_loop_failed_source_retried_outside_the_window(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=8))
    store.set_meta(crawler.FAIL_STREAK_PREFIX + SOURCES[0], "1")
    store.set_meta(f"last_run:{SOURCES[0]}", (TUESDAY - timedelta(hours=2)).isoformat())
    calls = []
    loop_once(windowed(tmp_path), store, TUESDAY, _recording_run(calls))
    assert len(calls) == 1 and calls[0]["window_open"] is False


def test_loop_without_window_is_unchanged(tmp_path, store):
    mark(store, TUESDAY - timedelta(days=9))
    calls = []
    loop_once(plain(tmp_path), store, TUESDAY, _recording_run(calls))
    assert len(calls) == 1
    assert "window_open" not in calls[0]


# ---- loop with a clock that advances during the pass (review finding 1) ---------------------

W5 = datetime(2026, 12, 13, 5, tzinfo=UTC)  # Sunday 05:00 UTC: window (6, 5)


def moving_loop(store, start, durations, sleeps_max=2):
    """run_loop with a fake clock; pass i takes durations[i] (later passes the last value).
    A window pass refreshes every source it would run (clean marker at its start); a pass
    outside the window refreshes nothing (the failing source, open attempt, fails again)."""
    clock = [start]
    calls, sleeps = [], []

    def run(settings, st, client, **k):
        t0 = clock[0]
        calls.append((t0, k["window_open"]))
        if k["window_open"]:
            for src in SOURCES:
                if (st.get_meta(crawler.ATTEMPT_OPEN_PREFIX + src) is None
                        and not crawler._source_fresh(st, src, t0, settings, window_open=True)):
                    mark(st, t0, [src])
        clock[0] = t0 + durations[min(len(calls) - 1, len(durations) - 1)]
        return IngestReport()

    def sleep(sec):
        sleeps.append((clock[0], sec))
        clock[0] += timedelta(seconds=sec)
        if len(sleeps) >= sleeps_max:
            raise KeyboardInterrupt

    return run, sleep, clock, calls, sleeps


def _failing_retry(store, last_attempt):
    """SOURCES[0]: open attempt, streak 1, last attempt `last_attempt` (due one hour later)."""
    store.set_meta(crawler.ATTEMPT_OPEN_PREFIX + SOURCES[0], last_attempt.isoformat())
    store.set_meta(crawler.FAIL_STREAK_PREFIX + SOURCES[0], "1")
    store.set_meta(f"last_run:{SOURCES[0]}", last_attempt.isoformat())


@pytest.mark.parametrize("start,minutes", [
    (W5 - timedelta(minutes=1), 2),   # pass 04:59 -> 05:01: straddles the window start
    (W5 - timedelta(hours=1), 180),   # pass 04:00 -> 07:00: the whole window passes during it
])
def test_window_opening_during_a_pass_is_not_missed(tmp_path, store, start, minutes):
    mark(store, W5 - timedelta(days=7), SOURCES[1:])  # settled, from the last window
    _failing_retry(store, start - timedelta(hours=1))
    run, sleep, clock, calls, sleeps = moving_loop(store, start, [timedelta(minutes=minutes),
                                                                    timedelta(minutes=2)])
    crawler.run_loop(windowed(tmp_path, 6, 5), store, FakeClient, run=run, sleep=sleep,
                     now=lambda: clock[0])
    assert calls[0] == (start, False)
    # the window opened while the pass ran: the next pass follows at once, as a window pass
    assert calls[1][1] is True
    assert calls[1][0] - (start + timedelta(minutes=minutes)) <= timedelta(seconds=1)
    # the settled sources were refreshed: next refresh about a week later, not two
    for src in SOURCES[1:]:
        assert store.get_meta(crawler.SOURCE_FINISHED_PREFIX + src) == calls[1][0].isoformat()


def test_source_falling_due_inside_the_window_during_a_pass_is_not_missed(tmp_path, store):
    """Window pass 05:00 -> 05:40; another source reaches marker + 2 d at 05:30."""
    mark(store, W5 - timedelta(days=7), SOURCES[:-1])
    young = SOURCES[-1]
    mark(store, W5 + timedelta(minutes=30) - timedelta(days=2), [young])
    run, sleep, clock, calls, sleeps = moving_loop(store, W5, [timedelta(minutes=40),
                                                                 timedelta(minutes=2)])
    crawler.run_loop(windowed(tmp_path, 6, 5), store, FakeClient, run=run, sleep=sleep,
                     now=lambda: clock[0])
    assert calls[0] == (W5, True)
    assert len(calls) >= 2 and calls[1][1] is True
    assert calls[1][0] - (W5 + timedelta(minutes=40)) <= timedelta(seconds=1)
    assert store.get_meta(crawler.SOURCE_FINISHED_PREFIX + young) == calls[1][0].isoformat()


def test_catch_up_pass_happens_once(tmp_path, store):
    """After the catch-up window pass nothing is due: the loop sleeps normally."""
    mark(store, W5 - timedelta(days=7), SOURCES[1:])
    _failing_retry(store, W5 - timedelta(hours=1, minutes=1))
    run, sleep, clock, calls, sleeps = moving_loop(store, W5 - timedelta(minutes=1),
                                                      [timedelta(minutes=2)], sleeps_max=3)
    crawler.run_loop(windowed(tmp_path, 6, 5), store, FakeClient, run=run, sleep=sleep,
                     now=lambda: clock[0])
    assert [c[1] for c in calls[:2]] == [False, True]
    assert sleeps[0][1] <= 1.0
    assert sleeps[1][1] == 3600.0  # failing source: next retry slice; no third catch-up


# ---- run_once / skip_fresh (real clock: run_once judges ages with datetime.now) -------------


@pytest.fixture
def ingest_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(crawler, "ingest_loeschung",
                        lambda *a, **k: calls.append("loeschung") or IngestReport(unchanged=1))
    monkeypatch.setattr(crawler, "ingest_guidelines",
                        lambda c, st: calls.append("guideline") or IngestReport(unchanged=3))
    return calls


def _now():
    return datetime.now(UTC)


def test_due_source_is_not_skipped_inside_the_window(tmp_path, store, ingest_calls):
    mark(store, _now() - timedelta(days=6))
    crawler.run_once(windowed(tmp_path), store, FakeClient(), skip_fresh=True, window_open=True)
    assert ingest_calls == ["loeschung", "guideline"]
    for src in SOURCES:  # refreshed: clean marker, no open attempt
        assert store.get_meta(crawler.ATTEMPT_OPEN_PREFIX + src) is None
    assert crawler._next_due(store, SOURCES, _now(), windowed(tmp_path)) > 1.99 * 86400


def test_aged_clean_source_is_skipped_outside_the_window(tmp_path, store, ingest_calls):
    mark(store, _now() - timedelta(days=8))
    crawler.run_once(windowed(tmp_path), store, FakeClient(), skip_fresh=True, window_open=False)
    assert ingest_calls == []
    for src in SOURCES:  # skipped, not turned into an error or an open attempt
        assert store.get_meta(crawler.ATTEMPT_OPEN_PREFIX + src) is None
        assert store.errors_last_run(src) == 0


def test_young_source_is_skipped_inside_the_window(tmp_path, store, ingest_calls):
    mark(store, _now() - timedelta(days=1, hours=23))
    crawler.run_once(windowed(tmp_path), store, FakeClient(), skip_fresh=True, window_open=True)
    assert ingest_calls == []


def test_failed_source_runs_outside_the_window_others_skipped(tmp_path, store, ingest_calls):
    mark(store, _now() - timedelta(days=8))
    store.set_meta(crawler.FAIL_STREAK_PREFIX + LOESCHUNG_SOURCE, "2")
    crawler.run_once(windowed(tmp_path), store, FakeClient(), skip_fresh=True, window_open=False)
    assert ingest_calls == ["loeschung"]


def test_interrupted_refresh_resumes_after_restart(tmp_path, store, ingest_calls, monkeypatch):
    s = windowed(tmp_path)
    mark(store, _now() - timedelta(days=7))

    def interrupted(*a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(crawler, "ingest_loeschung", interrupted)
    with pytest.raises(KeyboardInterrupt):
        crawler.run_once(s, store, FakeClient(), skip_fresh=True, window_open=True)
    assert store.get_meta(crawler.ATTEMPT_OPEN_PREFIX + LOESCHUNG_SOURCE) is not None
    # after the restart the window is closed: the open attempt is retried now, not next week
    assert crawler._next_due(store, [LOESCHUNG_SOURCE], _now(), s) <= 0
    monkeypatch.setattr(crawler, "ingest_loeschung",
                        lambda *a, **k: ingest_calls.append("loeschung") or IngestReport(unchanged=1))
    crawler.run_once(s, store, FakeClient(), skip_fresh=True, window_open=False)
    # the whole interrupted window pass resumes, also the sources it had not reached yet
    assert ingest_calls == ["loeschung", "guideline"]
    for src in SOURCES:
        assert store.get_meta(crawler.ATTEMPT_OPEN_PREFIX + src) is None


def test_abort_in_window_turns_due_sources_into_retries(tmp_path, store, ingest_calls):
    from smeargle.fetch import FetchError

    s = windowed(tmp_path)
    mark(store, _now() - timedelta(days=6))
    crawler.run_once(s, store, FakeClient(start_exc=FetchError("down")), skip_fresh=True, window_open=True)
    crawler._update_streaks(store, SOURCES, _now(), s)
    # retried by backoff (about an hour after the failed attempt), not a week later
    assert crawler._next_due(store, SOURCES, _now(), s) <= 3600
