"""robots.txt: an own matcher (RFC 9309) and the digest gate between runs.

Why an own matcher: `urllib.robotparser` ignores `*` and `$` in rules on Python 3.12 (the
production image) but honours them on 3.14, so compliance would depend on the interpreter.
This matcher behaves the same everywhere. Semantics (RFC 9309):

- groups by `User-agent`; the group with the longest matching product token wins, groups of
  equal token are merged, `*` is the fallback;
- `*` matches any character sequence, a trailing `$` anchors the end, everything else is a
  literal prefix match on path plus query;
- the rule with the longest pattern wins; on a tie `Allow` beats `Disallow`;
- an empty `Disallow` allows everything; no matching rule means allowed.

Between runs, a digest of every host's robots.txt is kept in the store (meta). A different
digest aborts the run until the operator acknowledges it (`--ack-robots`).
"""
from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

DIGEST_PREFIX = "robots_digest:"
BODY_PREFIX = "robots_body:"
CHANGED_PREFIX = "robots_changed:"
_MAX_SUMMARY_LINES = 30
_MAX_ROBOTS_CHARS = 512 * 1024  # RFC 9309: parse at least 500 KiB
_MAX_PATTERN = 4096
_MAX_RULES = 10_000


class RobotsRules:
    def __init__(self, text: str, agent: str) -> None:
        self._rules: list[tuple[int, bool, tuple[str, ...], bool]] = []
        text = text[:_MAX_ROBOTS_CHARS]
        token = agent.lower()
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, _, value = line.partition(":")
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if in_rules:
                    groups.append((agents, rules))
                    agents, rules, in_rules = [], [], False
                agents.append(value.lower())
            elif field in ("allow", "disallow"):
                in_rules = True
                rules.append((field == "allow", value))
        if agents or rules:
            groups.append((agents, rules))

        def product(value: str) -> str:
            """Product token of a User-agent value: leading [A-Za-z_-]+, lowercase."""
            m = re.match(r"[A-Za-z_-]+", value)
            return m.group(0).lower() if m else ""

        selected: list[tuple[bool, str]] = []
        for names, grp_rules in groups:
            if any(product(n) == token for n in names if n != "*"):
                selected.extend(grp_rules)
        if not selected and not any(
            product(n) == token for names, _ in groups for n in names if n != "*"
        ):
            for names, grp_rules in groups:
                if "*" in names:
                    selected.extend(grp_rules)
        for allow, pattern in selected:
            if not pattern:
                continue  # empty Disallow = allow all; empty Allow = no rule
            pattern = re.sub(r"\*+", "*", pattern)[:_MAX_PATTERN]
            segs, anchored = _compile(pattern)
            self._rules.append((len(pattern), allow, segs, anchored))
            if len(self._rules) >= _MAX_RULES:
                break

    def allowed(self, url_or_path: str) -> bool:
        target = _target(url_or_path)
        if target == "/robots.txt":
            return True
        best_len, best_allow = -1, True
        for length, allow, segs, anchored in self._rules:
            if _match(segs, anchored, target) and (
                length > best_len or (length == best_len and allow and not best_allow)
            ):
                best_len, best_allow = length, allow
        return best_allow


def _target(url_or_path: str) -> str:
    parts = urlsplit(url_or_path)
    path = parts.path or "/"
    return unquote(path + (f"?{parts.query}" if parts.query else ""))


def _compile(pattern: str) -> tuple[tuple[str, ...], bool]:
    """Split the RAW pattern at literal `*` and an end `$`, then percent-decode each literal
    segment: %2A and %24 stay literals and never act as wildcard or anchor."""
    anchored = pattern.endswith("$")
    if anchored:
        pattern = pattern[:-1]
    return tuple(unquote(seg) for seg in pattern.split("*")), anchored


def _match(segs: tuple[str, ...], anchored: bool, target: str) -> bool:
    """Glob match (prefix semantics) without regex backtracking: leftmost placement of each
    literal segment is optimal, so this is linear-ish in the target."""
    if len(segs) == 1:
        return target == segs[0] if anchored else target.startswith(segs[0])
    if not target.startswith(segs[0]):
        return False
    pos = len(segs[0])
    for seg in segs[1:-1]:
        i = target.find(seg, pos)
        if i < 0:
            return False
        pos = i + len(seg)
    last = segs[-1]
    if anchored:
        return len(target) - len(last) >= pos and target.endswith(last)
    return target.find(last, pos) >= 0


# ---- digest gate between runs ----------------------------------------------------------------


def digest_of(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def diff_summary(old: bytes, new: bytes) -> list[str]:
    """Changed lines only ('+ line' added, '- line' removed), capped."""
    a = old.decode("utf-8", errors="replace").splitlines()
    b = new.decode("utf-8", errors="replace").splitlines()
    out = [
        f"{d[0]} {d[1:].strip()}"
        for d in difflib.ndiff(a, b)
        if d[:1] in ("+", "-")
    ]
    if len(out) > _MAX_SUMMARY_LINES:
        extra = len(out) - _MAX_SUMMARY_LINES
        out = out[:_MAX_SUMMARY_LINES] + [f"... ({extra} more changed lines)"]
    return out


def make_gate(store, exc_type: type[Exception]) -> Callable[[str, str, bytes], None]:
    """Callback for PoliteClient: first sight of a host stores digest and body; a different
    digest records `robots_changed:<host>` and raises `exc_type` (until acknowledged)."""

    def gate(host: str, digest: str, body: bytes) -> None:
        stored = store.get_meta(DIGEST_PREFIX + host)
        if stored is None:
            store.set_meta(DIGEST_PREFIX + host, digest)
            store.set_meta(BODY_PREFIX + host, body.decode("utf-8", errors="replace"))
            return
        if stored == digest:
            return
        old = (store.get_meta(BODY_PREFIX + host) or "").encode("utf-8")
        summary = diff_summary(old, body)
        if store.get_meta(CHANGED_PREFIX + host) is None:
            store.set_meta(CHANGED_PREFIX + host, datetime.now(timezone.utc).isoformat())
        raise exc_type(
            f"robots.txt of {host} changed since the last acknowledged run "
            f"({len(summary)} changed lines); review and acknowledge with "
            "'python -m smeargle.crawler --ack-robots'"
        )

    return gate


def summarise(store, host: str, body: bytes) -> list[str]:
    """What acknowledging `body` for `host` would change (stores nothing)."""
    stored = store.get_meta(DIGEST_PREFIX + host)
    if stored is None:
        return ["first digest stored"]
    if stored == digest_of(body):
        return ["unchanged"]
    old = (store.get_meta(BODY_PREFIX + host) or "").encode("utf-8")
    return diff_summary(old, body) or ["changed (whitespace or comments only)"]


def acknowledge(store, host: str, body: bytes) -> list[str]:
    """Store the new digest/body for `host`; return a short summary of what changed."""
    digest = digest_of(body)
    lines = summarise(store, host, body)
    store.set_meta(DIGEST_PREFIX + host, digest)
    store.set_meta(BODY_PREFIX + host, body.decode("utf-8", errors="replace"))
    store.delete_meta(CHANGED_PREFIX + host)
    return lines
