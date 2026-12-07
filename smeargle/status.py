"""Crawler status for the public /status endpoint and the alert mails.

Reads only (Store.get_meta); safe on the read-only store of the server. The result contains
states and time stamps, never texts. States per source: ok, pending (never run yet, only
tolerated for the first 48 h after the database was created), stale (no successful completion
for more than `stale_days`), degraded (the last run read the list but single documents failed:
stays 200), error (the last run had list-level errors), blocked (robots.txt changed or
unavailable: the crawler sends no requests until the operator acts).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from smeargle import queries
from smeargle.events import DRIFT_PENDING_PREFIX

STALE_DAYS_DEFAULT = 10
PENDING_GRACE = timedelta(hours=48)

# meta keys (written by the crawler, read here)
LAST_FINISHED_KEY = "crawler:last_finished"
SOURCE_FINISHED_PREFIX = "crawler:source_finished:"
FAIL_STREAK_PREFIX = "crawler:fail_streak:"
DEGRADED_PREFIX = "crawler:degraded:"  # consecutive runs with per-document errors only
BLOCKED_KEY = "crawler:blocked"  # "robots_changed" | "robots_unavailable"; cleared by a clean run
CREATED_KEY = "db:created_at"  # stamped once by the writable Store


def source_names() -> list[str]:
    return ["decision:Löschung", "decision:Widerspruch",
            *(f"guideline:{a}" for a in queries.AREAS)]


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _int(value: str | None) -> int:
    return int(value) if value and value.isdigit() else 0


def robots_blocked(store) -> bool:
    return bool(store.meta_with_prefix("robots_changed:")) or bool(store.get_meta(BLOCKED_KEY))


def compute(store, now: datetime | None = None, stale_days: float = STALE_DAYS_DEFAULT) -> dict:
    now = now or datetime.now(timezone.utc)
    stale_after = timedelta(days=stale_days)
    created = parse_ts(store.get_meta(CREATED_KEY))
    in_grace = created is not None and now - created <= PENDING_GRACE
    blocked = robots_blocked(store)
    sources: dict[str, dict] = {}
    ok = not blocked
    for name in source_names():
        last_run = store.get_meta(f"last_run:{name}")
        marker = store.get_meta(SOURCE_FINISHED_PREFIX + name)
        run_ts, done_ts = parse_ts(last_run), parse_ts(marker)
        errors = store.errors_last_run(name)
        if (store.get_meta(f"backfill:{name}") is not None and run_ts is not None
                and (done_ts is None or run_ts > done_ts)):
            reference = run_ts  # a running backfill counts as progress
        else:
            reference = done_ts or run_ts
        if blocked:
            state = "blocked"
        elif run_ts is None and done_ts is None:
            state = "pending"
            if not in_grace:
                ok = False
        elif errors and _int(store.get_meta(DEGRADED_PREFIX + name)) > 0:
            state = "degraded"  # only single documents failed; the list was read: no alarm
        elif errors:
            state, ok = "error", False
        elif reference is None or now - min(reference, now) > stale_after:
            state, ok = "stale", False
        else:
            state = "ok"
        if blocked:
            ok = False
        sources[name] = {
            "state": state,
            "last_run": last_run,
            "last_success": marker,
            "consecutive_failures": _int(store.get_meta(FAIL_STREAK_PREFIX + name)),
        }
    return {
        "ok": ok,
        "crawler_last_finished": store.get_meta(LAST_FINISHED_KEY),
        "warnings": len(store.meta_with_prefix(DRIFT_PENDING_PREFIX)),  # a count, never text
        "sources": sources,
    }
