"""End to end: crawler.run_once (real ingests, real PoliteClient, only the HTTP transport is a
stub) -> file DB -> Store(read_only=True) -> queries -> MCP tool call through the ASGI app."""
import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from smeargle import crawler, queries, server
from smeargle.auth import KeyStore
from smeargle.config import Settings, db_path
from smeargle.fetch import PoliteClient
from smeargle.ingest import GUIDELINE_SOURCES
from smeargle.store import Store

FIX = Path(__file__).parent / "fixtures"
ROBOTS = "User-agent: *\nDisallow: /datensatzsammlung\n"
HDRS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def mark_not_final(html: str) -> tuple[str, str]:
    """Mark the first entry that has no marker as 'noch nicht rechtskräftig'; return html, id."""
    from smeargle.parse_lists import parse_loeschung_list

    entries = parse_loeschung_list(html, crawler.LOESCHUNG_LIST_URL)
    numbers = [e.number for e in entries]
    entry = next(e for e in entries if e.rechtskraft is None and numbers.count(e.number) == 1)
    i = html.index(entry.url.rsplit("/", 1)[-1])
    j = html.index("</a>", i) + len("</a>")
    return html[:j] + " noch nicht rechtskräftig" + html[j:], f"loeschung-{entry.number}"


class Network:
    def __init__(self, list_html: str) -> None:
        self.list_html = list_html
        self.gl_pdf = (FIX / "richtlinien_marken_2026_auszug.pdf").read_bytes()
        self.decision_pdf = (FIX / "entscheid_de.pdf").read_bytes()
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS)
        if url == crawler.LOESCHUNG_LIST_URL:
            return httpx.Response(200, text=self.list_html)
        if url in {g.url for g in GUIDELINE_SOURCES}:
            return httpx.Response(200, content=self.gl_pdf)
        if "/loeschungsverfahren/" in request.url.path and request.url.path.endswith(".pdf"):
            return httpx.Response(200, content=self.decision_pdf)
        return httpx.Response(404)


def make_settings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="ops@example.org",
                    key_file=tmp_path / "keys.json", allowed_hosts=["testserver"])


def client_for(settings, net, store):
    from smeargle import robots
    from smeargle.fetch import RobotsChangedSinceAck
    return PoliteClient(settings, transport=httpx.MockTransport(net), sleep=lambda s: None,
                        robots_gate=robots.make_gate(store, RobotsChangedSinceAck))


def call(c, key, name, arguments=None):
    r = c.post("/mcp", headers={**HDRS, "x-api-key": key}, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}}})
    assert r.status_code == 200
    res = r.json()["result"]
    return res.get("structuredContent") or json.loads(res["content"][0]["text"])


@pytest.fixture
def chain(tmp_path):
    settings = make_settings(tmp_path)
    html = (FIX / "loeschungsliste_de.html").read_text(encoding="utf-8")
    net = Network(html)
    writer = Store(db_path(tmp_path))
    yield settings, net, writer, tmp_path
    writer.close()


def test_crawler_to_readonly_server_chain(chain):
    settings, net, writer, tmp_path = chain
    rep = crawler.run_once(settings, writer, client_for(settings, net, writer))
    assert rep.new >= 1

    reader = Store(db_path(tmp_path), read_only=True, check_same_thread=False)
    try:
        ks = KeyStore(tmp_path / "keys.json")
        key = ks.create("alice")
        with TestClient(server.create_app(settings, reader, ks), base_url="http://testserver") as c:
            hits = call(c, key, "search_decisions", {"query": "Marke"})
            assert hits["count"] >= 1 and hits["notice"]
            doc_id = hits["hits"][0]["id"]
            got = call(c, key, "get_decision", {"id": doc_id})
            assert got["text"] and got["source_url"].startswith("https://www.ige.ch/")
            gl = call(c, key, "search_guidelines", {"query": "Richtlinien", "area": "marken"})
            assert gl["count"] >= 1
            # first ingest is baseline, not news
            assert call(c, key, "list_updates")["updates"] == []
            ov = call(c, key, "sources_overview")
            by = {s["source"]: s for s in ov["sources"]}
            assert by["decision:Löschung"]["baseline"] is True
            assert by["decision:Löschung"]["errors_last_run"] == 0

            # second run: Rechtskraft changes for one entry -> status_changed
            net.list_html, changed_id = mark_not_final(net.list_html)
            crawler.run_once(settings, writer, client_for(settings, net, writer))
            ups = call(c, key, "list_updates")["updates"]
            assert [(u["id"], u["change"]) for u in ups] == [(changed_id, "status_changed")]
    finally:
        reader.close()


def test_empty_list_page_is_an_error_not_a_finished_source(chain):
    settings, net, writer, tmp_path = chain
    net.list_html = "<html><body><p>Seite wurde umgebaut</p></body></html>"
    rep = crawler.run_once(settings, writer, client_for(settings, net, writer))
    assert any("0 entries" in e for e in rep.errors)
    assert writer.errors_last_run("decision:Löschung") == 1
    assert writer.get_meta(crawler.SOURCE_FINISHED_PREFIX + "decision:Löschung") is None
    assert not writer.has_baseline("decision:Löschung")
    ov = queries.sources_overview(writer)
    by = {s["source"]: s for s in ov["sources"]}
    assert by["decision:Löschung"]["errors_last_run"] == 1
