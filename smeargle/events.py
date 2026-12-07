"""Monitoring events collected during a crawl run (input for the alert mails).

An event carries a stable `key` (used for de-duplication), a level, the source it concerns
("crawler" for run-wide conditions) and a short German message. Messages are written by the
code from fixed phrases and counts only: no document texts, no party names, no exception texts.
"""
from __future__ import annotations

from dataclasses import dataclass

WARNING = "warning"
ERROR = "error"
DRIFT_PENDING_PREFIX = "drift_pending:"  # meta: drift warning recorded, not yet delivered
CRAWLER = "crawler"  # pseudo source for run-wide conditions (robots.txt, start failure)


@dataclass(frozen=True)
class Event:
    key: str
    level: str
    source: str
    message: str


def dedupe(events: list[Event]) -> list[Event]:
    """First event per key wins; order is kept."""
    seen: set[str] = set()
    out: list[Event] = []
    for e in events:
        if e.key not in seen:
            seen.add(e.key)
            out.append(e)
    return out
