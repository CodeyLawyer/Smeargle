"""Tests for the polite HTTP client. No network: everything goes through MockTransport."""
from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import httpx
import pytest

from smeargle.config import Settings
from smeargle.fetch import (
    FetchError,
    PoliteClient,
    RobotsChanged,
    RobotsDisallowed,
    RobotsUnavailable,
)

ROBOTS = "User-agent: *\nCrawl-delay: 5\nDisallow: /private/\n"


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        crawler_contact="test@example.invalid",
        key_file=tmp_path / "keys.json",
    )


class Server:
    """Records requests; robots body can be swapped; unknown URLs fail loudly."""

    def __init__(self, robots: dict[str, tuple[int, str]] | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.robots = robots if robots is not None else {"www.ige.ch": (200, ROBOTS)}
        self.pages: dict[str, httpx.Response] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        if request.url.path == "/robots.txt":
            if host not in self.robots:
                raise AssertionError(f"unexpected robots host {host}")
            status, body = self.robots[host]
            return httpx.Response(status, text=body)
        key = str(request.url)
        if key in self.pages:
            return self.pages[key]
        return httpx.Response(200, text="ok")

    def non_robots(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path != "/robots.txt"]


def make(settings, server, ft=None, **kw):
    ft = ft or FakeTime()
    client = PoliteClient(
        settings,
        transport=httpx.MockTransport(server),
        sleep=ft.sleep,
        clock=ft.clock,
        **kw,
    )
    return client, ft


def test_user_agent_contains_contact(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/de/x")
    ua = server.requests[-1].headers["user-agent"]
    assert ua == "SmeargleBot/0.1 (+contact: test@example.invalid)"
    assert server.requests[0].headers["user-agent"] == ua


def test_enforces_five_second_gap(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    ft.now += 2.0
    client.get("https://www.ige.ch/b")
    assert ft.sleeps, "expected a sleep before second request"
    # the first sleep follows the robots fetch from start(); the last one the 2 s pause
    assert ft.sleeps[-1] == pytest.approx(3.0)


def test_no_sleep_when_gap_already_elapsed(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    ft.now += 10
    client.get("https://www.ige.ch/a")
    assert ft.sleeps == []


@pytest.mark.parametrize("delay", [0.0, 1.0, -3.0])
def test_smaller_delay_still_gives_five_seconds(settings, delay):
    s = dataclasses.replace(settings, crawl_delay_seconds=delay)
    server = Server()
    client, ft = make(s, server)
    client.start()
    client.get("https://www.ige.ch/a")
    client.get("https://www.ige.ch/b")
    assert sum(ft.sleeps) >= 5.0 - 1e-9


@pytest.mark.parametrize("delay", [math.nan, math.inf, -math.inf])
def test_non_finite_delay_rejected(settings, delay):
    s = dataclasses.replace(settings, crawl_delay_seconds=delay)
    with pytest.raises(ValueError):
        PoliteClient(s, transport=httpx.MockTransport(Server()))


def test_larger_delay_is_respected(settings):
    s = dataclasses.replace(settings, crawl_delay_seconds=8.0)
    server = Server()
    client, ft = make(s, server)
    client.start()
    client.get("https://www.ige.ch/a")
    client.get("https://www.ige.ch/b")
    assert sum(ft.sleeps) >= 8.0 - 1e-9


def test_gap_is_per_host(settings):
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (200, ROBOTS)})
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    ft.sleeps.clear()
    client.get("https://ph.ige.ch/a")
    # robots fetch of ph.ige.ch is first request to that host, no waiting needed;
    # the page request follows the robots fetch and needs the 5 s gap.
    assert sum(ft.sleeps) == pytest.approx(5.0)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.ige.ch/datensatzsammlung",
        "https://www.ige.ch/datensatzsammlung/x",
        "https://www.ige.ch/de/x/my-ip-search/",
        "https://www.ige.ch/de/x?tx_indexedsearch[a]=1",
        "https://www.ige.ch/index.php?eID=x",
        "https://www.ige.ch/fileadmin/user_upload/no-index/a.pdf",
        "https://www.ige.ch/fileadmin/_migrated/content_uploads/a.pdf",
        "https://www.ige.ch/fileadmin/_migrated/media/a.pdf",
        "https://www.ige.ch/fileadmin/_migrated/pics/a.png",
        "https://www.ige.ch/fileadmin/_migrated/RTE/a.png",
        "https://www.ige.ch/private/x",  # from robots.txt
        "https://www.ige.ch/%64atensatzsammlung",  # percent-encoded bypass attempt
    ],
)
def test_disallowed_path_raises_without_request(settings, url):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed) as exc:
        client.get(url)
    assert url in str(exc.value)
    assert server.non_robots() == []


def test_blocklist_applies_even_if_robots_allows_all(settings):
    server = Server({"www.ige.ch": (200, "User-agent: *\nDisallow:\n")})
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch/datensatzsammlung")


def test_robots_rules_apply_for_our_agent_token(settings):
    robots = "User-agent: SmeargleBot\nDisallow: /blocked/\n\nUser-agent: *\nDisallow:\n"
    server = Server({"www.ige.ch": (200, robots)})
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch/blocked/a")
    client.get("https://www.ige.ch/fine")


@pytest.mark.parametrize("status", [500, 502, 503])
def test_robots_5xx_raises_unavailable(settings, status):
    server = Server({"www.ige.ch": (status, "")})
    client, _ = make(settings, server, allow_missing_robots=True)
    with pytest.raises(RobotsUnavailable):
        client.start()


def test_robots_network_error_raises_unavailable(settings):
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    ft = FakeTime()
    client = PoliteClient(
        settings, transport=httpx.MockTransport(handler), sleep=ft.sleep, clock=ft.clock
    )
    with pytest.raises(RobotsUnavailable):
        client.start()


def test_robots_timeout_raises_unavailable(settings):
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    ft = FakeTime()
    client = PoliteClient(
        settings,
        transport=httpx.MockTransport(handler),
        sleep=ft.sleep,
        clock=ft.clock,
        allow_missing_robots=True,
    )
    with pytest.raises(RobotsUnavailable):
        client.start()


def test_robots_404_allows_only_with_explicit_flag(settings):
    server = Server({"www.ige.ch": (404, ""), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server)
    with pytest.raises(RobotsUnavailable):
        client.start()

    # www.ige.ch ok, ph.ige.ch 404 -> unavailable by default
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsUnavailable):
        client.get("https://ph.ige.ch/a")

    # explicit True for all hosts
    client, _ = make(settings, server, allow_missing_robots=True)
    client.start()
    assert client.get("https://ph.ige.ch/a").status_code == 200


def test_allow_missing_robots_set_is_per_host(settings):
    server = Server({"www.ige.ch": (404, ""), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server, allow_missing_robots={"ph.ige.ch"})
    with pytest.raises(RobotsUnavailable):
        client.start()
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server, allow_missing_robots={"ph.ige.ch"})
    client.start()
    assert client.get("https://ph.ige.ch/a").status_code == 200


def test_blocklist_still_applies_when_robots_missing(settings):
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server, allow_missing_robots=True)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://ph.ige.ch/datensatzsammlung")


def test_robots_redirect_to_other_host_not_followed(settings):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(301, headers={"location": "https://evil.example/robots.txt"})
        raise AssertionError("must not be reached")

    ft = FakeTime()
    client = PoliteClient(
        settings, transport=httpx.MockTransport(handler), sleep=ft.sleep, clock=ft.clock
    )
    with pytest.raises(RobotsUnavailable):
        client.start()


def test_robots_change_mid_run_raises(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    server.robots["www.ige.ch"] = (200, ROBOTS + "Disallow: /new/\n")
    ft.now += 31 * 60
    with pytest.raises(RobotsChanged):
        client.get("https://www.ige.ch/b")


def test_robots_not_refetched_within_30_minutes(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    server.robots["www.ige.ch"] = (200, "changed")
    ft.now += 29 * 60
    client.get("https://www.ige.ch/a")
    robots_calls = [r for r in server.requests if r.url.path == "/robots.txt"]
    assert len(robots_calls) == 1


def test_robots_unchanged_refetch_ok(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    ft.now += 31 * 60
    assert client.get("https://www.ige.ch/a").status_code == 200
    robots_calls = [r for r in server.requests if r.url.path == "/robots.txt"]
    assert len(robots_calls) == 2


def test_exceptions_share_base():
    for exc in (RobotsUnavailable, RobotsDisallowed, RobotsChanged):
        assert issubclass(exc, FetchError)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://www.ige.ch/a",
        "file:///etc/passwd",
        "https://example.com/a",
        "https://ige.ch.evil.example/a",
        "https://notige.ch/a",
        "not a url",
    ],
)
def test_rejects_non_ige_urls(settings, url):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    n = len(server.requests)
    with pytest.raises(ValueError):
        client.get(url)
    assert len(server.requests) == n


def test_follows_redirect_within_ige(settings):
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (200, ROBOTS)})
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        302, headers={"location": "https://ph.ige.ch/b"}
    )
    server.pages["https://ph.ige.ch/b"] = httpx.Response(200, text="target")
    client, _ = make(settings, server)
    client.start()
    r = client.get("https://www.ige.ch/a")
    assert r.text == "target"


def test_redirect_to_foreign_host_refused(settings):
    server = Server()
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        302, headers={"location": "https://example.com/x"}
    )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(ValueError):
        client.get("https://www.ige.ch/a")
    assert all(r.url.host.endswith("ige.ch") for r in server.requests)


def test_redirect_target_is_blocklist_checked(settings):
    server = Server()
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        302, headers={"location": "/datensatzsammlung"}
    )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch/a")
    assert [str(r.url) for r in server.non_robots()] == ["https://www.ige.ch/a"]


def test_too_many_redirects(settings):
    server = Server()
    for i in range(6):
        server.pages[f"https://www.ige.ch/r{i}"] = httpx.Response(
            302, headers={"location": f"/r{i + 1}"}
        )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(FetchError):
        client.get("https://www.ige.ch/r0")
    assert len(server.non_robots()) <= 4


def test_oversize_response_raises(settings):
    server = Server()
    server.pages["https://www.ige.ch/big"] = httpx.Response(
        200, content=b"x" * (50 * 1024 * 1024 + 1)
    )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(FetchError):
        client.get("https://www.ige.ch/big")


def test_timeouts_configured(settings):
    client, _ = make(settings, Server())
    t = client._http.timeout
    assert t.connect == 10.0 and t.read == 30.0


# ---- fix round 1: normalisation bypasses, port/userinfo, robots crawl-delay ----


class CountingHandler:
    def __init__(self):
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        raise AssertionError("no request expected")


@pytest.mark.parametrize(
    "path",
    [
        "/x/../datensatzsammlung",
        "/./datensatzsammlung",
        "//datensatzsammlung",
        "/fileadmin//_migrated/media/a",
        "/%2e/datensatzsammlung",
        "/%2e%2e/datensatzsammlung",
        "/x/%2E%2E/datensatzsammlung",
        "/x%2fy",
        "/x%5cy",
        "/x\y",
        "/DatensatzSammlung",
        "/FILEADMIN/_MIGRATED/MEDIA/x",
        "/fileadmin/user_upload/no-index/../no-index/a.pdf",
        "/a/b/../../fileadmin/_migrated/pics/x.png",
    ],
)
def test_normalisation_bypasses_blocked_before_request(settings, path):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    n = len(server.requests)
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch" + path)
    assert len(server.requests) == n


def test_normal_path_still_allowed_and_dot_segments_normalised(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    assert client.get("https://www.ige.ch/de/seite/").status_code == 200
    client.get("https://www.ige.ch/de/a/../b")
    assert server.requests[-1].url.path == "/de/b"


def test_robots_rule_applies_to_normalised_path(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch/ok/../private/x")


def test_redirect_hop_with_bypass_refused(settings):
    server = Server()
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        302, headers={"location": "/x/../datensatzsammlung"}
    )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get("https://www.ige.ch/a")
    assert [str(r.url) for r in server.non_robots()] == ["https://www.ige.ch/a"]


@pytest.mark.parametrize(
    "url",
    [
        "https://www.ige.ch:8443/x",
        "http://www.ige.ch:443/x",
        "https://x@www.ige.ch/",
        "https://u:p@www.ige.ch/",
        "https://www.ige.ch@evil.example/",
        "https://ige.ch./x",
        "https://evilige.ch/",
    ],
)
def test_rejects_port_userinfo_and_lookalikes(settings, url):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    n = len(server.requests)
    with pytest.raises(ValueError):
        client.get(url)
    assert len(server.requests) == n


def test_default_ports_accepted(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    assert client.get("https://www.ige.ch:443/a").status_code == 200


def test_robots_crawl_delay_is_floor_when_larger(settings):
    robots = "User-agent: *\nCrawl-delay: 12\n"
    server = Server({"www.ige.ch": (200, robots)})
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    assert ft.sleeps[-1] >= 12.0 - 1e-9


def test_robots_crawl_delay_smaller_does_not_lower_floor(settings):
    server = Server({"www.ige.ch": (200, "User-agent: *\nCrawl-delay: 1\n")})
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    assert ft.sleeps[-1] >= 5.0 - 1e-9


# -- POST ---------------------------------------------------------------------


def test_post_sends_method_and_form_body(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    resp = client.post("https://www.ige.ch/form", {"a": "1", "b": "x y"})
    req = server.non_robots()[-1]
    assert resp.status_code == 200
    assert req.method == "POST"
    assert req.headers["content-type"] == "application/x-www-form-urlencoded"
    assert req.content == b"a=1&b=x+y"
    assert req.headers["user-agent"].startswith("SmeargleBot/")


def test_post_enforces_gap(settings):
    server = Server()
    client, ft = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    ft.now += 1.0
    client.post("https://www.ige.ch/b", {"k": "v"})
    assert ft.sleeps[-1] == pytest.approx(4.0)


def test_post_foreign_host_rejected(settings):
    server = Server()
    client, _ = make(settings, server)
    with pytest.raises(ValueError):
        client.post("https://example.com/x", {"k": "v"})
    assert server.requests == []


def test_post_blocklist_applies(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.post("https://www.ige.ch/datensatzsammlung/x", {"k": "v"})
    with pytest.raises(RobotsDisallowed):
        client.post("https://www.ige.ch/private/x", {"k": "v"})
    assert server.non_robots() == []


def test_cookie_is_sent_back(settings):
    server = Server()
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        200, headers={"set-cookie": "JSESSIONID=abc123; Path=/"}, text="ok"
    )
    client, _ = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/a")
    client.post("https://www.ige.ch/b", {"k": "v"})
    assert "JSESSIONID=abc123" in server.non_robots()[-1].headers.get("cookie", "")


def test_cookie_not_sent_to_other_host_scope(settings):
    server = Server(robots={"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (404, "")})
    server.pages["https://www.ige.ch/a"] = httpx.Response(
        200, headers={"set-cookie": "S=1; Path=/"}, text="ok"
    )
    client, _ = make(settings, server, allow_missing_robots={"ph.ige.ch"})
    client.start()
    client.get("https://www.ige.ch/a")
    client.get("https://ph.ige.ch/")
    assert "cookie" not in server.non_robots()[-1].headers


def test_post_redirect_followed_by_get(settings):
    server = Server()
    server.pages["https://www.ige.ch/p"] = httpx.Response(
        302, headers={"location": "/r"}
    )
    client, _ = make(settings, server)
    client.start()
    resp = client.post("https://www.ige.ch/p", {"k": "v"})
    reqs = server.non_robots()
    assert [r.method for r in reqs] == ["POST", "GET"]
    assert reqs[1].content == b""
    assert resp.status_code == 200


def test_post_too_many_redirects(settings):
    server = Server()
    for name, nxt in (("p", "r1"), ("r1", "r2"), ("r2", "r3"), ("r3", "r4")):
        server.pages[f"https://www.ige.ch/{name}"] = httpx.Response(
            302, headers={"location": f"/{nxt}"}
        )
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(FetchError, match="too many redirects"):
        client.post("https://www.ige.ch/p", {"k": "v"})
    assert len(server.non_robots()) == 4


def test_post_allowed_extra_headers_are_sent(settings):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    client.post(
        "https://www.ige.ch/form", {"a": "1"},
        headers={"faces-request": "partial/ajax", "X-Requested-With": "XMLHttpRequest",
                 "Accept": "application/xml"},
    )
    req = server.non_robots()[-1]
    assert req.headers["faces-request"] == "partial/ajax"
    assert req.headers["x-requested-with"] == "XMLHttpRequest"
    assert req.headers["user-agent"].startswith("SmeargleBot/")


@pytest.mark.parametrize("name", ["Host", "Cookie", "User-Agent", "Content-Length", "authorization",
                                  "Transfer-Encoding", "X-Other"])
def test_post_other_headers_are_refused_before_any_request(settings, name):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    n = len(server.requests)
    with pytest.raises(ValueError):
        client.post("https://www.ige.ch/form", {"a": "1"}, headers={name: "x"})
    assert len(server.requests) == n


@pytest.mark.parametrize("bad", ["a\r\nX: y", "a\nb", "a\x00b"])
def test_post_rejects_control_chars_in_header_values(settings, bad):
    server = Server()
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(ValueError):
        client.post("https://www.ige.ch/form", {"a": "1"}, headers={"Accept": bad})


# ---- wildcard-aware robots (same on every Python version) ---------------------------------


def test_wildcard_rules_are_honoured_by_the_client(settings):
    robots = (
        "User-agent: *\nDisallow: /*loeschungsverfahren*\nDisallow: /index.php?eID=*\n"
        "Disallow: /*.zip$\n"
    )
    server = Server({"www.ige.ch": (200, robots)})
    client, _ = make(settings, server)
    client.start()
    for url in (
        "https://www.ige.ch/de/x/loeschungsverfahren/a.pdf",
        "https://www.ige.ch/index.php?eID=tx_y",
        "https://www.ige.ch/files/a.zip",
    ):
        with pytest.raises(RobotsDisallowed):
            client.get(url)
    assert server.non_robots() == []
    client.get("https://www.ige.ch/files/a.zip?x=1")  # '$' anchors the end only
    client.get("https://www.ige.ch/de/ok")


def test_robots_gate_called_and_can_abort(settings):
    seen = []

    def gate(host, digest, body):
        seen.append((host, body))
        raise RobotsChanged("nope")

    server = Server()
    client, _ = make(settings, server, robots_gate=gate)
    with pytest.raises(RobotsChanged):
        client.start()
    assert seen and seen[0][0] == "www.ige.ch" and seen[0][1] == ROBOTS.encode()
    assert server.non_robots() == []


def test_fetch_robots_fetches_only_robots(settings):
    server = Server({"www.ige.ch": (200, ROBOTS), "ph.ige.ch": (404, "")})
    client, _ = make(settings, server, allow_missing_robots={"ph.ige.ch"})
    assert client.fetch_robots("www.ige.ch") == ROBOTS.encode()
    assert client.fetch_robots("ph.ige.ch") == b""
    assert server.non_robots() == []
    with pytest.raises(ValueError):
        client.fetch_robots("evil.example")


@pytest.mark.parametrize("url", [
    "https://www.ige.ch/index.php?eID=tx_x",
    "https://www.ige.ch/index.php?foo=1&eID=tx_x",
    "https://www.ige.ch/index.php?foo=1&EID=tx_x&bar=2",
    "https://www.ige.ch/index.php?a=1;eid=x",
    "https://www.ige.ch/index.php?%65ID=x",
])
def test_eid_blocked_anywhere_in_query(settings, url):
    server = Server({"www.ige.ch": (200, "User-agent: *\nDisallow:\n")})
    client, _ = make(settings, server)
    client.start()
    with pytest.raises(RobotsDisallowed):
        client.get(url)
    assert server.non_robots() == []


def test_eid_lookalikes_are_not_blocked(settings):
    server = Server({"www.ige.ch": (200, "User-agent: *\nDisallow:\n")})
    client, _ = make(settings, server)
    client.start()
    client.get("https://www.ige.ch/index.php?id=3&video=1")
    client.get("https://www.ige.ch/de/seite?eID=1")  # not index.php: robots decides, allowed here
