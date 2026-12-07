"""Polite HTTP client: the only component allowed to talk to ige.ch.

Deliberately not a general fetcher: only http(s) URLs on ige.ch hosts, robots.txt
per host, an always-on blocklist, and a technically enforced gap between requests.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from collections.abc import Callable
from urllib.parse import unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from smeargle.config import MIN_CRAWL_DELAY_SECONDS, Settings
from smeargle.robots import RobotsRules

USER_AGENT_TOKEN = "SmeargleBot"
USER_AGENT_VERSION = "0.1"
START_HOST = "www.ige.ch"
ROBOTS_RECHECK_SECONDS = 30 * 60
MAX_REDIRECTS = 3
MAX_RESPONSE_BYTES = 50 * 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

_BLOCK_PREFIXES = (
    "/datensatzsammlung",
    "/fileadmin/user_upload/no-index/",
    "/fileadmin/_migrated/content_uploads",
    "/fileadmin/_migrated/media",
    "/fileadmin/_migrated/pics",
    "/fileadmin/_migrated/rte",
)
_BLOCK_CONTAINS = ("my-ip-search/", "tx_indexedsearch")
def _has_eid_param(query: str) -> bool:
    return any(p.split("=", 1)[0].strip() == "eid" for p in re.split(r"[&;]", query))


# Extra request headers a caller may add (the JSF/PrimeFaces partial-request markers).
ALLOWED_EXTRA_HEADERS = frozenset({"faces-request", "x-requested-with", "accept"})


class FetchError(Exception):
    """Base class for fetch errors."""


class RobotsUnavailable(FetchError):
    """robots.txt could not be loaded in an acceptable way."""


class RobotsDisallowed(FetchError):
    def __init__(self, url: str) -> None:
        super().__init__(f"URL disallowed by robots rules or blocklist: {url}")
        self.url = url


class RobotsChanged(FetchError):
    """robots.txt changed during a run."""


class RobotsChangedSinceAck(RobotsChanged):
    """robots.txt differs from the copy the operator last acknowledged (between runs)."""


_SUSPICIOUS_RAW_PATH = re.compile(r"//|\\|%2e|%2f|%5c", re.IGNORECASE)
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _canonical_path(path: str) -> str:
    """Percent-decode, collapse slashes, resolve dot segments, lowercase."""
    path = unquote(path).replace("\\", "/").lower()
    out: list[str] = []
    for seg in path.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if out:
                out.pop()
            continue
        out.append(seg)
    trailing = "/" if path.endswith("/") and out else ""
    return "/" + "/".join(out) + trailing


def _blocked_by_builtin_list(url: str) -> bool:
    parts = urlsplit(url)
    path = _canonical_path(parts.path)
    query = unquote(parts.query).lower()
    if any(path.startswith(p) for p in _BLOCK_PREFIXES):
        return True
    if any(s in path or s in query for s in _BLOCK_CONTAINS):
        return True
    # robots: Disallow /index.php?eID=*; eID may stand anywhere among the query parameters
    return path.endswith("/index.php") and _has_eid_param(query)


def _normalise(url: str) -> str:
    """Return the URL exactly as httpx will send it; refuse ambiguous paths.

    All checks (blocklist, robots) must run on this form.
    """
    raw_path = urlsplit(url).path
    if _SUSPICIOUS_RAW_PATH.search(raw_path):
        raise RobotsDisallowed(url)
    try:
        normalised = str(httpx.URL(url))
    except httpx.InvalidURL:
        raise ValueError(f"invalid URL: {url!r}") from None
    if _SUSPICIOUS_RAW_PATH.search(urlsplit(normalised).path):
        raise RobotsDisallowed(url)
    return normalised


def _validate_url(url: str) -> str:
    """Return the lowercase hostname, or raise ValueError."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise ValueError(f"invalid URL: {url!r}") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError(f"only http(s) URLs are allowed: {url!r}")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise ValueError(f"userinfo in URL not allowed: {url!r}")
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        raise ValueError(f"non-default port not allowed: {url!r}")
    if host != "ige.ch" and not host.endswith(".ige.ch"):
        raise ValueError(f"host not allowed (must be on ige.ch): {url!r}")
    return host


class _RobotsState:
    def __init__(
        self, rules: RobotsRules, digest: str, checked_at: float, delay: float
    ) -> None:
        self.rules = rules
        self.delay = delay
        self.digest = digest
        self.checked_at = checked_at


class PoliteClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        allow_missing_robots: set[str] | bool = False,
        robots_gate: Callable[[str, str, bytes], None] | None = None,
    ) -> None:
        delay = float(settings.crawl_delay_seconds)
        if not math.isfinite(delay):
            raise ValueError("crawl_delay_seconds must be a finite number")
        self._delay = max(delay, MIN_CRAWL_DELAY_SECONDS)
        self._sleep = sleep
        self._clock = clock
        self._robots_gate = robots_gate
        if isinstance(allow_missing_robots, bool):
            self._allow_missing_all = allow_missing_robots
            self._allow_missing_hosts: set[str] = set()
        else:
            self._allow_missing_all = False
            self._allow_missing_hosts = {h.lower() for h in allow_missing_robots}
        self._user_agent = (
            f"{USER_AGENT_TOKEN}/{USER_AGENT_VERSION} (+contact: {settings.crawler_contact})"
        )
        self._http = httpx.Client(
            transport=transport,
            headers={"User-Agent": self._user_agent},
            timeout=TIMEOUT,
            follow_redirects=False,
        )
        self._last_end: dict[str, float] = {}
        self._robots: dict[str, _RobotsState] = {}

    # -- public API --------------------------------------------------------

    def start(self) -> None:
        """Load and check robots.txt for www.ige.ch and remember its hash."""
        self._load_robots(START_HOST)

    def close(self) -> None:
        self._http.close()

    def fetch_robots(self, host: str) -> bytes:
        """robots.txt body of an ige.ch host, with the usual status handling (no gate, no
        state). Used by `--ack-robots`; nothing else is fetched."""
        _validate_url(f"https://{host}/")
        return self._fetch_robots_body(host)

    def get(self, url: str) -> httpx.Response:
        return self._request("GET", url, None)

    def post(
        self, url: str, data: dict[str, str], headers: dict[str, str] | None = None
    ) -> httpx.Response:
        """Form POST (urlencoded). A redirect after the POST is followed with GET.
        `headers` are extra request headers (e.g. the JSF partial-request markers of a UI's
        own Ajax call); only Faces-Request, X-Requested-With and Accept are accepted,
        anything else (Host, Cookie, User-Agent, Content-*, ...) raises ValueError."""
        for name in headers or {}:
            if name.lower() not in ALLOWED_EXTRA_HEADERS:
                raise ValueError(f"header not allowed on POST: {name!r}")
        for name, value in (headers or {}).items():
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in f"{name}{value}"):
                raise ValueError(f"control character in POST header {name!r}")
        return self._request("POST", url, dict(data), dict(headers) if headers else None)

    # -- internals ---------------------------------------------------------

    def _request(
        self,
        method: str,
        url: str,
        data: dict[str, str] | None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            host = _validate_url(current)
            current = _normalise(current)
            self._check_allowed(current, host)
            response = self._send(current, host, method=method, data=data, headers=headers)
            if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
                current = urljoin(current, response.headers["location"])
                method, data, headers = "GET", None, None
                continue
            return response
        raise FetchError(f"too many redirects (max {MAX_REDIRECTS}) for {url}")

    def _check_allowed(self, url: str, host: str) -> None:
        if _blocked_by_builtin_list(url):
            raise RobotsDisallowed(url)
        self._ensure_robots(host)
        # Own RFC 9309 matcher (wildcards, longest match) plus the built-in blocklist above:
        # both must allow.
        if not self._robots[host].rules.allowed(url):
            raise RobotsDisallowed(url)

    def _ensure_robots(self, host: str) -> None:
        state = self._robots.get(host)
        if state is None:
            self._load_robots(host)
        elif self._clock() - state.checked_at >= ROBOTS_RECHECK_SECONDS:
            self._load_robots(host)

    def _fetch_robots_body(self, host: str) -> bytes:
        url = f"https://{host}/robots.txt"
        try:
            response = self._send(url, host)
        except httpx.HTTPError as exc:
            raise RobotsUnavailable(f"robots.txt request failed for {host}: {exc!r}") from exc
        except FetchError as exc:
            raise RobotsUnavailable(f"robots.txt unusable for {host}: {exc}") from exc

        status = response.status_code
        if status == 200:
            return response.content
        if status == 404 and (self._allow_missing_all or host in self._allow_missing_hosts):
            return b""
        raise RobotsUnavailable(f"robots.txt for {host} returned HTTP {status}")

    def _load_robots(self, host: str) -> None:
        body = self._fetch_robots_body(host)
        digest = hashlib.sha256(body).hexdigest()
        previous = self._robots.get(host)
        if previous is not None and previous.digest != digest:
            raise RobotsChanged(f"robots.txt of {host} changed during the run")
        if self._robots_gate is not None:
            self._robots_gate(host, digest, body)

        text = body.decode("utf-8", errors="replace")
        # the stdlib parser is used for the delay directives only (it is not trusted for rules)
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        robots_delay = 0.0
        crawl_delay = parser.crawl_delay(USER_AGENT_TOKEN)
        if crawl_delay is not None:
            robots_delay = float(crawl_delay)
        rate = parser.request_rate(USER_AGENT_TOKEN)
        if rate is not None and rate.requests:
            robots_delay = max(robots_delay, rate.seconds / rate.requests)
        if not math.isfinite(robots_delay):
            robots_delay = 0.0
        self._robots[host] = _RobotsState(
            RobotsRules(text, USER_AGENT_TOKEN), digest, self._clock(), robots_delay
        )

    def _send(
        self,
        url: str,
        host: str,
        *,
        method: str = "GET",
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """One request with enforced per-host gap and size limit; no redirects."""
        last_end = self._last_end.get(host)
        if last_end is not None:
            state = self._robots.get(host)
            delay = max(self._delay, state.delay) if state else self._delay
            wait = delay - (self._clock() - last_end)
            if wait > 0:
                self._sleep(wait)
        try:
            request = self._http.build_request(method, url, data=data, headers=headers)
            raw = self._http.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                for chunk in raw.iter_bytes():
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise FetchError(f"response too large (> {MAX_RESPONSE_BYTES} bytes): {url}")
                    chunks.append(chunk)
            finally:
                raw.close()
        finally:
            self._last_end[host] = self._clock()
        headers = [
            (k, v)
            for k, v in raw.headers.multi_items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")
        ]
        return httpx.Response(
            raw.status_code, headers=headers, content=b"".join(chunks), request=request
        )
