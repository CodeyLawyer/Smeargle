"""API keys (hash-only storage), per-user rate limiting and a call log without payloads.

Why SHA-256 and not bcrypt/argon2: keys are generated here from 32 bytes of
CSPRNG output (256 bit entropy). Slow password hashes only help against
guessing low-entropy secrets; for random keys a fast hash is sufficient and keeps
per-request verification cheap.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

if os.name == "nt":
    import msvcrt
else:
    import fcntl

_log = logging.getLogger(__name__)

KEY_BYTES = 32
MAX_KEY_LENGTH = 128
MAX_USER_LENGTH = 64
_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
_USER_RE = re.compile(r"[A-Za-z0-9._@-]+")
_UNSAFE_LOG_RE = re.compile(r"[^A-Za-z0-9._@:-]")


class KeyRecord(NamedTuple):
    user: str
    key_id: str


class KeyStoreError(RuntimeError):
    """The key file is unreadable or invalid (fail closed)."""


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


class KeyStore:
    """One active key per user; only SHA-256 hashes are persisted.

    The file is re-read when its (mtime, size, inode) signature changes, so keys
    created or revoked by scripts/keys.py take effect without a server restart.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._entries: list[dict[str, str]] = []
        self._error: str | None = None
        self._sig: tuple[int, int, int, int] | None = None
        self._loaded = False

    # -- file handling (callers hold the lock) --------------------------------
    def _signature(self) -> tuple[int, int, int, int] | None:
        try:
            st = self._path.stat()
        except FileNotFoundError:
            return None
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)

    def _refresh(self) -> None:
        sig = self._signature()
        if self._loaded and sig == self._sig:
            return
        self._loaded, self._sig = True, sig
        self._entries, self._error = [], None
        if sig is None:
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            raw = data["keys"]
            if not isinstance(raw, list):
                raise ValueError("keys is not a list")
            entries = []
            for e in raw:
                if not all(isinstance(e.get(k), str) for k in ("id", "user", "hash", "created")):
                    raise ValueError("bad entry")
                entries.append({k: e[k] for k in ("id", "user", "hash", "created")})
            self._entries = entries
        except OSError as exc:  # possibly transient: fail closed now, retry next call
            self._loaded = False
            self._error = f"key file unreadable ({type(exc).__name__})"
        except Exception as exc:  # fail closed; never log file content
            self._error = f"key file invalid ({type(exc).__name__})"
            _log.error("API key file %s is invalid; rejecting all keys", self._path.name)

    def _require_valid(self) -> None:
        if self._error:
            raise KeyStoreError(self._error)

    @contextmanager
    def _writer_lock(self) -> Iterator[None]:
        """Exclusive inter-process lock for read-modify-write (released on process exit)."""
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self._path.with_name(self._path.name + ".lock")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                deadline = time.monotonic() + 15
                while True:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise
                        time.sleep(0.02)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _write(self, entries: list[dict[str, str]]) -> None:
        tmp = self._path.with_name(f"{self._path.name}.{secrets.token_hex(8)}.tmp")
        payload = json.dumps({"version": 1, "keys": entries}, indent=2).encode("utf-8")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise
        self._entries = entries
        self._sig = self._signature()
        self._loaded = True

    # -- public API ----------------------------------------------------------
    def create(self, user: str) -> str:
        """Create a key for `user` and return the plaintext (only chance to see it)."""
        if (
            not isinstance(user, str)
            or not 0 < len(user) <= MAX_USER_LENGTH
            or not _USER_RE.fullmatch(user)
        ):
            raise ValueError(
                f"invalid user name: 1-{MAX_USER_LENGTH} chars of [A-Za-z0-9._@-] required"
            )
        with self._lock, self._writer_lock():
            self._loaded = False  # always re-read inside the file lock
            self._refresh()
            self._require_valid()
            if any(e["user"] == user for e in self._entries):
                raise ValueError(f"user {user!r} already has an active key; revoke it first")
            key = secrets.token_urlsafe(KEY_BYTES)
            ids = {e["id"] for e in self._entries}
            key_id = secrets.token_hex(4)
            while key_id in ids:
                key_id = secrets.token_hex(4)
            entry = {
                "id": key_id,
                "user": user,
                "hash": _hash(key),
                "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            self._write([*self._entries, entry])
            return key

    def lookup(self, key: str | None) -> KeyRecord | None:
        """Return (user, key_id) for a valid key, else None. Never raises."""
        if (
            not isinstance(key, str)
            or not 0 < len(key) <= MAX_KEY_LENGTH
            or not _KEY_RE.fullmatch(key)
        ):
            return None
        try:
            candidate = _hash(key)
            with self._lock:
                self._refresh()
                if self._error:
                    return None
                found: KeyRecord | None = None
                for e in self._entries:  # visit all entries, no early return
                    if hmac.compare_digest(e["hash"], candidate) and found is None:
                        found = KeyRecord(e["user"], e["id"])
                return found
        except Exception:
            return None

    def verify(self, key: str | None) -> str | None:
        """Return the user for a valid key, else None. Never raises."""
        rec = self.lookup(key)
        return rec.user if rec else None

    def revoke(self, user: str) -> None:
        """Remove the user's key. Raises KeyError if the user has no active key."""
        with self._lock, self._writer_lock():
            self._loaded = False
            self._refresh()
            self._require_valid()
            remaining = [e for e in self._entries if e["user"] != user]
            if len(remaining) == len(self._entries):
                raise KeyError(user)
            self._write(remaining)

    def list_users(self) -> list[str]:
        with self._lock:
            self._refresh()
            self._require_valid()
            return sorted(e["user"] for e in self._entries)


class RateLimiter:
    """Sliding-window limiter per user; idle users are dropped so memory stays bounded."""

    WINDOW = 60.0

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        if type(per_minute) is not int or per_minute <= 0:
            raise ValueError("per_minute must be a positive integer")
        self._limit = per_minute
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}
        self._last_sweep = clock()

    def _sweep(self, now: float) -> None:
        cutoff = now - self.WINDOW
        for user in [u for u, q in self._hits.items() if not q or q[-1] <= cutoff]:
            del self._hits[user]
        self._last_sweep = now

    def allow(self, user: str) -> bool:
        with self._lock:
            now = self._clock()
            if now - self._last_sweep >= self.WINDOW:
                self._sweep(now)
            q = self._hits.setdefault(user, deque())
            cutoff = now - self.WINDOW
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self._limit:
                return False
            q.append(now)
            return True

    def tracked_users(self) -> int:
        with self._lock:
            return len(self._hits)


def _clean(value: object) -> str:
    return _UNSAFE_LOG_RE.sub("_", str(value))[:MAX_USER_LENGTH]


def log_call(
    logger: logging.Logger, user: str, tool: str, key_id: str | None = None
) -> None:
    """Log who called which tool. Deliberately takes no arguments/queries."""
    if key_id is None:
        logger.info("tool_call user=%s tool=%s", _clean(user), _clean(tool))
    else:
        logger.info(
            "tool_call user=%s tool=%s key_id=%s", _clean(user), _clean(tool), _clean(key_id)
        )
