"""Crawler run: one pass over all sources, and the weekly loop around it."""
from __future__ import annotations

import logging
import os
import re
import signal
import sys
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from smeargle.config import Settings, db_path
from smeargle import alerts, robots, status
from smeargle.events import CRAWLER, DRIFT_PENDING_PREFIX, ERROR, WARNING, Event, dedupe
from smeargle.fetch import (
    FetchError,
    PoliteClient,
    RobotsChanged,
    RobotsChangedSinceAck,
    RobotsUnavailable,
)
from smeargle.ingest import (
    GUIDELINE_SOURCES,
    LOESCHUNG_SOURCE,
    WIDERSPRUCH_SOURCE,
    IngestReport,
    RunAborted,
    ingest_guidelines,
    ingest_loeschung,
    ingest_widerspruch,
)
from smeargle.store import Store

log = logging.getLogger("smeargle.crawler")

_CTRL = re.compile(r"[\x00-\x1f\x7f]")
LOG_ERRORS_MAX = 10


def _one_line(text: str, width: int) -> str:
    out = " ".join(_CTRL.sub(" ", str(text)).split())
    return out if len(out) <= width else out[: width - 1].rstrip() + "…"


def _digest(errors: list[str], shown: int = 2, width: int = 150) -> str:
    """The first errors of a run as one bounded line for an alert event; the rest only counted."""
    out = " | ".join(_one_line(e, width) for e in errors[:shown])
    return out + (f" (+{len(errors) - shown} weitere)" if len(errors) > shown else "")


def _log_errors(name: str, errors: list[str]) -> None:
    """Every source run says what failed (alert mails only carry a digest)."""
    for e in errors[:LOG_ERRORS_MAX]:
        log.warning("source %s: %s", name, _one_line(e, 300))
    if len(errors) > LOG_ERRORS_MAX:
        log.warning("source %s: %d further errors not logged", name, len(errors) - LOG_ERRORS_MAX)

LOESCHUNG_LIST_URL = (
    "https://www.ige.ch/de/etwas-schuetzen/marken/nach-der-eintragung/"
    "gebrauch-der-marke/loeschungsverfahren-wegen-nichtgebrauchs"
)
# ph.ige.ch serves no robots.txt (404); the client tolerates that for this host only.
PH_HOST = "ph.ige.ch"
LAST_FINISHED_KEY = status.LAST_FINISHED_KEY
SOURCE_FINISHED_PREFIX = status.SOURCE_FINISHED_PREFIX
BLOCKED_KEY = status.BLOCKED_KEY
INTERVAL = timedelta(days=7)
# with a fixed window (CRAWL_WEEKDAY): minimum age before a refresh. Due at the first window at or
# after marker + 2 days, so the gap between two refreshes is at most 7 + 2 = 9 days, below
# STALE_DAYS (10): a normally running schedule never turns /status stale, a missed window does
REFRESH_AGE = timedelta(days=2)
# safety net: a settled source is due at the latest this long after its marker, at any time
MAX_REFRESH_GAP = INTERVAL + REFRESH_AGE
# set for every source a pass is about to run, cleared with its finished marker: a source with
# an open attempt (failed, aborted or interrupted pass) is retried, not left for the next window
ATTEMPT_OPEN_PREFIX = "crawler:attempt_open:"
_MAX_SLEEP_SECONDS = 3600.0  # sleep in slices so a stop signal is handled promptly


def _robots_kind(exc: Exception) -> str:
    return "robots_unavailable" if isinstance(exc, RobotsUnavailable) else "robots_changed"


_ROBOTS_MESSAGES = {
    "robots_changed": "robots.txt des IGE hat sich geändert; der Crawler pausiert bis zur Bestätigung",
    "robots_unavailable": "robots.txt des IGE ist nicht abrufbar; der Crawler sendet keine Anfragen",
}


class _RobotsGuard:
    """Client wrapper: a robots problem raises RunAborted (not a FetchError, so ingest does
    not swallow it and writes no baseline); afterwards no request is sent in this run."""

    def __init__(self, client) -> None:
        self._client = client
        self.aborted: str | None = None
        self.kind: str | None = None  # robots_changed | robots_unavailable

    def _call(self, name: str, *args, **kwargs):
        if self.aborted is not None:
            raise RunAborted(self.aborted)
        try:
            return getattr(self._client, name)(*args, **kwargs)
        except (RobotsChanged, RobotsUnavailable) as e:
            self.kind = _robots_kind(e)
            self.aborted = f"robots.txt problem during run ({type(e).__name__}): {e}"
            raise RunAborted(self.aborted) from e

    def get(self, url):
        return self._call("get", url)

    def post(self, url, data, headers=None):
        return self._call("post", url, data, headers=headers)


def _guideline_sources() -> list[str]:
    return [f"guideline:{a}" for a in dict.fromkeys(s.area for s in GUIDELINE_SOURCES)]


def _all_sources(with_widerspruch: bool) -> list[str]:
    return [LOESCHUNG_SOURCE, *_guideline_sources(), *([WIDERSPRUCH_SOURCE] if with_widerspruch else [])]


def _merge(total: IngestReport, part: IngestReport) -> None:
    total.new += part.new
    total.changed += part.changed
    total.unchanged += part.unchanged
    total.no_text += part.no_text
    total.errors.extend(part.errors)
    total.events.extend(part.events)


def _in_window(t: datetime, weekday: int, hour: int) -> bool:
    """True inside the weekly window: `hour`:00:00 to `hour`:59:59 UTC on `weekday` (0=Monday)."""
    t = t.astimezone(timezone.utc)
    return t.weekday() == weekday and t.hour == hour


def _next_window_start(t: datetime, weekday: int, hour: int) -> datetime:
    """The first window start (UTC) at or after `t`."""
    t = t.astimezone(timezone.utc)
    start = t.replace(hour=hour, minute=0, second=0, microsecond=0) + timedelta(
        days=(weekday - t.weekday()) % 7)
    return start if start >= t else start + timedelta(days=7)


def _window(settings: Settings | None) -> tuple[int, int] | None:
    if settings is None or settings.crawl_weekday is None:
        return None
    return settings.crawl_weekday, settings.crawl_hour


def _settled(store: Store, src: str) -> bool:
    """No open attempt and no failure streak: a windowed source waits for the window."""
    streak = store.get_meta(FAIL_STREAK_PREFIX + src) or "0"
    return store.get_meta(ATTEMPT_OPEN_PREFIX + src) is None and not (streak.isdigit() and int(streak))


def _source_fresh(store: Store, src: str, now: datetime, settings: Settings | None = None,
                  window_open: bool | None = None) -> bool:
    """Fresh = skipped by a pass. Without a window: finished less than 7 days ago. With a window:
    finished less than REFRESH_AGE (2 days) ago, or a settled source while the window is closed
    (`window_open`: decided once at the start of the pass; None = judged at `now`)."""
    ts = _parse_ts(store.get_meta(SOURCE_FINISHED_PREFIX + src))
    if ts is None:
        return False
    if ts > now:
        ts = now  # clock set back: treat as now
    window = _window(settings)
    if window is None:
        return now - ts < INTERVAL
    if now - ts < REFRESH_AGE:
        return True
    if now - ts >= MAX_REFRESH_GAP:
        return False  # safety net: never stale because of the window
    if window_open is None:
        window_open = _in_window(now, *window)
    return not window_open and _settled(store, src)


def _settled_due(store: Store, src: str, t: datetime, window: tuple[int, int]) -> datetime | None:
    """With a window: when a finished source that is young or settled is due, i.e. the first
    window moment at or after max(marker + 2 d, t), at the latest marker + 9 d (safety net,
    also after a missed window, an upgrade or a changed window). None: retry case or no marker."""
    marker = _parse_ts(store.get_meta(SOURCE_FINISHED_PREFIX + src))
    if marker is None:
        return None
    m = min(marker, t)
    if not (t - m < REFRESH_AGE or _settled(store, src)):
        return None
    x = max(m + REFRESH_AGE, t)
    return min(x if _in_window(x, *window) else _next_window_start(x, *window), m + MAX_REFRESH_GAP)


def status_events(store: Store, now: datetime, stale_days: float) -> list[Event]:
    """One `stale:<source>` error event per source without a successful completion for more
    than `stale_days` (the state shown by /status)."""
    result = status.compute(store, now, stale_days)
    return [
        Event(f"stale:{src}", ERROR, src,
              f"Seit mehr als {stale_days:g} Tagen kein erfolgreicher Abschluss")
        for src, v in result["sources"].items() if v["state"] == "stale"
    ]


def run_once(
    settings: Settings,
    store: Store,
    client,
    *,
    widerspruch: Callable | None = None,
    skip_fresh: bool = False,
    window_open: bool | None = None,
) -> IngestReport:
    """One crawl pass; the events of the run are in `report.events`. `window_open`: the
    loop's decision at the start of the pass (only with CRAWL_WEEKDAY; see _source_fresh)."""
    report = _run_once(settings, store, client, widerspruch=widerspruch, skip_fresh=skip_fresh,
                       window_open=window_open)
    try:
        report.events.extend(status_events(store, datetime.now(timezone.utc), settings.stale_days))
    except Exception:  # noqa: BLE001 - monitoring must never break a crawl
        log.exception("computing stale events failed")
    for src, message in store.meta_with_prefix(DRIFT_PENDING_PREFIX).items():
        report.events.append(Event(f"structure_drift:{src}", WARNING, src, message))
    report.events[:] = dedupe(report.events)
    for e in report.events:
        log.log(logging.ERROR if e.level == ERROR else logging.WARNING,
                "event level=%s source=%s key=%s: %s", e.level, e.source, e.key, e.message)
    try:  # mail the operator; never lets a mail problem touch the crawl
        alerts.process(store, report.events, env=os.environ, stale_days=settings.stale_days)
    except Exception as e:  # noqa: BLE001
        log.error("alert processing failed: %s", type(e).__name__)
    return report


def _run_once(
    settings: Settings,
    store: Store,
    client,
    *,
    widerspruch: Callable | None = None,
    skip_fresh: bool = False,
    window_open: bool | None = None,
) -> IngestReport:
    """One crawl pass. Robots problems abort the run and are recorded, not raised.
    `crawler:last_finished` is set only if the run was not aborted."""
    report = IngestReport()
    all_sources = _all_sources(widerspruch is not None)

    def fresh(src: str, now: datetime) -> bool:
        return _source_fresh(store, src, now, settings, window_open)

    def abort(msg: str, sources: list[str] | None = None, event: Event | None = None) -> IngestReport:
        log.error("run aborted: %s", msg)
        report.errors.append(msg)
        report.events.append(event or Event("run_aborted", ERROR, CRAWLER, "Lauf abgebrochen"))
        now = datetime.now(timezone.utc)
        for src in (all_sources if sources is None else sources):
            if skip_fresh and fresh(src, now):
                continue  # a transient abort must not turn a freshly finished source into an error
            store.record_run(src, errors=1)
        return report

    now_ts = datetime.now(timezone.utc)
    for src in all_sources:  # cleared by the finished marker; survives a crash or restart
        if not (skip_fresh and fresh(src, now_ts)):
            store.set_meta(ATTEMPT_OPEN_PREFIX + src, now_ts.isoformat())

    def robots_event(kind: str) -> Event:
        store.set_meta(BLOCKED_KEY, kind)
        return Event(kind, ERROR, CRAWLER, _ROBOTS_MESSAGES[kind])

    try:
        client.start()
    except (RobotsUnavailable, RobotsChanged) as e:
        return abort(f"robots.txt check failed, run aborted: {e}",
                     event=robots_event(_robots_kind(e)))
    except FetchError as e:
        return abort(f"start failed, run aborted: {e}",
                     event=Event("start_failed", ERROR, CRAWLER, "Start des Laufs fehlgeschlagen"))

    guard = _RobotsGuard(client)

    def guideline_errors(part: IngestReport) -> None:
        for area in dict.fromkeys(s.area for s in GUIDELINE_SOURCES):
            urls = [s.url for s in GUIDELINE_SOURCES if s.area == area]
            n = sum(1 for e in part.errors if any(e.startswith(u) for u in urls))
            if n:
                store.record_run(f"guideline:{area}", errors=n)
                if not any(ev.source == f"guideline:{area}" and ev.level == ERROR for ev in part.events):
                    part.events.append(Event(
                        f"source_errors:guideline:{area}", ERROR, f"guideline:{area}",
                        f"Lauf mit {n} Fehler(n) beendet: "
                        + _digest([e for e in part.errors if any(e.startswith(u) for u in urls)])))

    steps: list[tuple[str, Callable[[], IngestReport]]] = [
        (LOESCHUNG_SOURCE, lambda: ingest_loeschung(guard, store, list_url=LOESCHUNG_LIST_URL)),
        ("guideline", lambda: ingest_guidelines(guard, store)),
    ]
    if widerspruch is not None:
        steps.append((WIDERSPRUCH_SOURCE, lambda: widerspruch(guard, store)))

    completed = 0
    for idx, (name, step) in enumerate(steps):
        affected = _guideline_sources() if name == "guideline" else [name]
        if skip_fresh and all(fresh(src, now_ts) for src in affected):
            log.info("source %s finished recently, skipped", name)
            for src in affected:  # an error count left by an earlier abort is obsolete
                if store.errors_last_run(src) and store.get_meta(DEGRADED_PREFIX + src) is None:
                    store.set_meta(f"errors_last_run:{src}", "0")
            completed += 1
            continue
        try:
            part = step()
        except RunAborted as e:
            # sources that already finished in this run are not marked as errored
            pending: list[str] = []
            for n, _ in steps[idx:]:
                pending.extend(_guideline_sources() if n == "guideline" else [n])
            return abort(
                f"{name}: {e}; remaining sources skipped", pending,
                robots_event(guard.kind) if guard.kind else None,
            )
        except Exception as e:  # noqa: BLE001 - one source must not stop the others
            log.exception("source %s failed", name)
            part = IngestReport(errors=[f"{name}: {type(e).__name__}: {e}"])
            for src in affected:
                store.record_run(src, errors=1)
                store.delete_meta(DEGRADED_PREFIX + src)
                part.events.append(Event(
                    f"source_failed:{src}", ERROR, src,
                    f"Abruf fehlgeschlagen (Ausnahme {type(e).__name__})"))
        else:
            _log_errors(name, part.errors)
            if not (part.errors and not (part.new or part.changed or part.unchanged)):
                completed += 1
            if name == "guideline":
                guideline_errors(part)
                for src in affected:
                    area = src.partition(":")[2]
                    urls = [g.url for g in GUIDELINE_SOURCES if g.area == area]
                    if not any(e.startswith(u) for e in part.errors for u in urls):
                        _mark_finished(store, src, now_ts)
            else:
                if part.errors and part.documents_only:
                    # list read completely, only single documents failed: degraded, not an alarm
                    store.record_run(name, errors=len(part.errors))
                    _mark_finished(store, name, now_ts)
                    streak = _bump_degraded(store, name)
                    if streak >= DEGRADED_WARN_RUNS:
                        part.events.append(Event(
                            f"degraded:{name}", WARNING, name,
                            f"Seit {streak} Läufen schlagen einzelne Dokumente fehl "
                            f"({len(part.errors)} im letzten Lauf): {_digest(part.errors)}"))
                elif part.errors:
                    store.delete_meta(DEGRADED_PREFIX + name)
                    store.record_run(name, errors=len(part.errors))
                    if not any(e.source == name and e.level == ERROR for e in part.events):
                        part.events.append(Event(
                            f"source_errors:{name}", ERROR, name,
                            f"Lauf mit {len(part.errors)} Fehler(n) beendet: {_digest(part.errors)}"))
                else:
                    store.delete_meta(DEGRADED_PREFIX + name)
                    _mark_finished(store, name, now_ts)
        _merge(report, part)
    if guard.aborted is None:  # robots.txt was readable and unchanged for the whole run
        store.delete_meta(BLOCKED_KEY)
    if completed:  # total outage (every source failed) is retried like an aborted run
        store.set_meta(LAST_FINISHED_KEY, datetime.now(timezone.utc).isoformat())
    log.info("run done: new=%d changed=%d unchanged=%d no_text=%d errors=%d",
             report.new, report.changed, report.unchanged, report.no_text, len(report.errors))
    return report


DEGRADED_PREFIX = status.DEGRADED_PREFIX
DEGRADED_WARN_RUNS = 3  # consecutive degraded runs before ONE warning mail (then weekly at most)


def _bump_degraded(store: Store, src: str) -> int:
    raw = store.get_meta(DEGRADED_PREFIX + src) or "0"
    n = (int(raw) if raw.isdigit() else 0) + 1
    store.set_meta(DEGRADED_PREFIX + src, str(n))
    return n


def _mark_finished(store: Store, src: str, now: datetime) -> None:
    """Per-source completion marker: only without errors and without an open backfill."""
    if store.get_meta(f"backfill:{src}") is None:
        store.set_meta(SOURCE_FINISHED_PREFIX + src, now.isoformat())
        store.delete_meta(ATTEMPT_OPEN_PREFIX + src)


_parse_ts = status.parse_ts


def _close(client) -> None:
    close = getattr(client, "close", None)
    if close:
        try:
            close()
        except Exception:  # noqa: BLE001
            log.warning("closing client failed")


RETRY_AFTER = timedelta(hours=1)
MAX_RETRY_BACKOFF = timedelta(hours=24)
FAIL_STREAK_PREFIX = status.FAIL_STREAK_PREFIX


def _backoff(streak: int) -> timedelta:
    """1 h after the first failure, doubling, at most 24 h (a permanently broken source must
    not re-read big lists every hour)."""
    return min(RETRY_AFTER * (2 ** max(0, streak - 1)), MAX_RETRY_BACKOFF)


def _next_due(store: Store, sources: list[str], t: datetime, settings: Settings | None = None) -> float:
    """Seconds until the earliest source needs a run (<= 0: now). Fresh sources wait for
    their 7-day expiry, a source without a fresh marker is retried about an hour after its
    last attempt (with backoff after repeated failures), never attempted ones run now.
    With a window (CRAWL_WEEKDAY): a finished source that is young or settled is due as
    computed by _settled_due."""
    window = _window(settings)
    due: list[datetime] = []
    for src in sources:
        marker = _parse_ts(store.get_meta(SOURCE_FINISHED_PREFIX + src))
        if window is not None:
            d = _settled_due(store, src, t, window)
            if d is not None:
                due.append(d)
                continue
        elif marker is not None and _source_fresh(store, src, t):
            due.append(min(marker, t) + INTERVAL)
            continue
        last = _parse_ts(store.last_run(src))
        if last is None:
            return 0.0
        streak_raw = store.get_meta(FAIL_STREAK_PREFIX + src) or "0"
        streak = int(streak_raw) if streak_raw.isdigit() else 0
        due.append(min(last, t) + _backoff(streak))
    return (min(due) - t).total_seconds() if due else 0.0


def _update_streaks(store: Store, sources: list[str], t: datetime, settings: Settings | None = None) -> None:
    for src in sources:
        # window_open=False: a settled source the pass skipped (e.g. degraded) is no failure
        if _source_fresh(store, src, t, settings, window_open=False):
            store.delete_meta(FAIL_STREAK_PREFIX + src)
        elif store.errors_last_run(src):
            raw = store.get_meta(FAIL_STREAK_PREFIX + src) or "0"
            store.set_meta(FAIL_STREAK_PREFIX + src, str((int(raw) if raw.isdigit() else 0) + 1))


def run_loop(
    settings: Settings,
    store: Store,
    client_factory: Callable[[], object],
    *,
    run: Callable = run_once,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    widerspruch: Callable | None = None,
    force: bool = False,
) -> None:
    """Per-source schedule (state: meta `crawler:source_finished:<source>`): every source is
    refreshed every 7 days; a source that is not fresh (failed, aborted, open backfill) is
    retried about an hour after its last attempt, with backoff up to 24 h after repeated
    failures. Fresh sources are skipped. A new client per run; any failure is logged and
    retried after one slice. `force` re-runs every source in the first pass only. Ends on
    KeyboardInterrupt (signals are mapped by main).

    With CRAWL_WEEKDAY the weekly refresh of a cleanly finished source happens only in the
    window (CRAWL_HOUR UTC on that weekday); sources never finished, failed or interrupted are
    retried as above at any time. Whether the window is open is decided once per pass; if a
    young or settled source fell due while a pass ran (the window opened during it, or a source
    reached its due moment in the window), the next pass follows at once, as a window pass
    when that moment was in the window."""
    forced = force
    window = _window(settings)
    catch_up = False  # the next pass is a window pass even if the window has closed meanwhile
    try:
        while True:
            wait = 0.0
            try:
                t = now()
                sources = _all_sources(widerspruch is not None)
                wait = _next_due(store, sources, t, settings)
                if wait <= 0 or forced or catch_up:
                    extra = {} if window is None else {"window_open": catch_up or _in_window(t, *window)}
                    catch_up = False
                    t0 = t
                    client = client_factory()
                    try:
                        run(settings, store, client, widerspruch=widerspruch, skip_fresh=not forced,
                            **extra)
                    finally:
                        _close(client)
                    forced = False
                    t = now()
                    _update_streaks(store, sources, t, settings)
                    wait = _next_due(store, sources, t, settings)
                    # due moments (from the pass start) that passed while the pass ran
                    missed = [] if window is None else [
                        d for d in (_settled_due(store, src, t0, window) for src in sources)
                        if d is not None and d <= t]
                    if missed:
                        catch_up = any(_in_window(d, *window) for d in missed)
                        wait = 0.0
                    elif wait <= 0:  # nothing became fresh and no attempt time known: one slice
                        wait = RETRY_AFTER.total_seconds()
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("crawler run failed, retrying in one hour")
                wait = _MAX_SLEEP_SECONDS
            sleep(max(1.0, min(wait, _MAX_SLEEP_SECONDS)))
    except KeyboardInterrupt:
        log.info("stop requested, leaving loop")


class LockHeld(Exception):
    """Another crawler process holds the lock."""


def acquire_lock(path):
    """Non-blocking exclusive lock; keep the returned file object open while running."""
    f = open(path, "a+b")  # noqa: SIM115 - held for process lifetime
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        f.close()
        raise LockHeld(str(path)) from e
    return f


def _new_client(settings: Settings, store: Store | None = None) -> Callable[[], PoliteClient]:
    """Client factory. With a store, robots.txt digests are kept between runs and a changed
    robots.txt aborts the run until `--ack-robots` (see smeargle.robots)."""
    gate = robots.make_gate(store, RobotsChangedSinceAck) if store is not None else None
    return lambda: PoliteClient(settings, allow_missing_robots={PH_HOST}, robots_gate=gate)


ROBOTS_HOSTS = ("www.ige.ch", PH_HOST)


def ack_robots(store: Store, client, out: Callable[[str], None] = print) -> int:
    """Acknowledge the current robots.txt of each host: store digest and copy, print what
    changed. Fetches only robots.txt, nothing else."""
    bodies: dict[str, bytes] = {}
    for host in ROBOTS_HOSTS:
        try:
            bodies[host] = client.fetch_robots(host)
        except FetchError as e:
            out(f"{host}: could not fetch robots.txt ({e}); nothing stored")
            return 1
    for host, body in bodies.items():  # print first, store afterwards
        out(f"{host}:")
        for line in robots.summarise(store, host, body):
            out(f"  {line}")
    for host, body in bodies.items():
        robots.acknowledge(store, host, body)
    for src in _all_sources(True):  # the next run starts within the hour, not after a backoff
        store.delete_meta(FAIL_STREAK_PREFIX + src)
    store.delete_meta(BLOCKED_KEY)
    out("robots.txt acknowledged; the next run proceeds.")
    return 0


def main(loop: bool = False, force: bool = False, ack: bool = False, test_mail: bool = False) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if test_mail:  # no crawl settings, store or lock needed: only the mail path is exercised
        return alerts.send_test_mail(os.environ)
    try:
        settings = Settings.from_env(os.environ)
    except ValueError as e:
        log.error("configuration error: %s", e)
        return 2
    if settings.crawl_weekday is None and (os.environ.get("CRAWL_HOUR") or "").strip():
        log.warning("CRAWL_HOUR is set but CRAWL_WEEKDAY is empty: no crawl window, CRAWL_HOUR ignored")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if ack:  # small meta writes only, no lock: a running crawler loop may stay up
        store = Store(db_path(settings.data_dir))
        client = _new_client(settings)()
        try:
            return ack_robots(store, client)
        finally:
            _close(client)
            store.close()
    try:
        lock = acquire_lock(settings.data_dir / "crawler.lock")
    except LockHeld:
        log.error("another crawler process is already running (lock held); exiting")
        return 3

    def _term(signum, frame):  # noqa: ARG001
        raise KeyboardInterrupt

    for name in ("SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, _term)

    store = None
    try:
        store = Store(db_path(settings.data_dir))
        if loop:
            run_loop(settings, store, _new_client(settings, store), widerspruch=ingest_widerspruch, force=force)
            return 0
        client = _new_client(settings, store)()
        try:
            rep = run_once(settings, store, client, widerspruch=ingest_widerspruch)
        finally:
            _close(client)
        return 1 if rep.errors else 0
    except KeyboardInterrupt:
        log.info("interrupted")
        return 130
    finally:
        if store is not None:
            store.close()
        lock.close()


if __name__ == "__main__":
    argv = sys.argv[1:]
    sys.exit(main(loop="--loop" in argv, force="--force" in argv, ack="--ack-robots" in argv,
                  test_mail="--test-mail" in argv))
