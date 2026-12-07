import json
import logging

import pytest
from starlette.testclient import TestClient

from smeargle import server
from smeargle.auth import KeyStore
from smeargle.config import Settings
from smeargle.models import Document, Section
from smeargle.store import Store

HDRS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.fixture
def env(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    text = "Die Marke Jaguar wurde gelöscht"
    store.upsert_document(
        Document(id="loeschung-104712", kind="decision", type="Löschung", area=None,
                 language="de", title="Entscheid 104712", date="2024-03-01",
                 source_url="https://example.invalid/1.pdf", rechtskraft="rechtskraeftig"),
        [Section("loeschung-104712", 0, "other", None, text)], text)
    ks = KeyStore(tmp_path / "keys.json")
    key = ks.create("alice")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json", allowed_hosts=["testserver"],
                        rate_limit_per_minute=3)
    app = server.create_app(settings, store, ks)
    with TestClient(app, base_url="http://testserver") as c:
        yield c, key, store
    store.close()


def rpc(client, method, params=None, key=None, headers=None, id=1):
    h = dict(HDRS)
    if key:
        h["x-api-key"] = key
    h.update(headers or {})
    return client.post("/mcp", headers=h, json={"jsonrpc": "2.0", "id": id, "method": method,
                                                "params": params or {}})


def test_tools_list_has_exactly_the_eight_read_only_tools(env):
    c, key, _ = env
    r = rpc(c, "tools/list", key=key)
    assert r.status_code == 200
    tools = r.json()["result"]["tools"]
    assert {t["name"] for t in tools} == set(server.TOOL_NAMES)
    assert len(tools) == 8


def test_missing_or_bad_key_is_401(env):
    c, key, _ = env
    assert rpc(c, "tools/list").status_code == 401
    assert rpc(c, "tools/list", key="nope").status_code == 401
    assert rpc(c, "tools/list", key="x" * 500).status_code == 401


def test_valid_key_search_returns_hit(env):
    c, key, _ = env
    r = rpc(c, "tools/call", {"name": "search_decisions", "arguments": {"query": "Jaguar"}}, key=key)
    assert r.status_code == 200
    res = r.json()["result"]
    data = res.get("structuredContent") or json.loads(res["content"][0]["text"])
    assert data["count"] == 1 and data["hits"][0]["id"] == "loeschung-104712"
    assert data["notice"]


def test_rate_limit_returns_429(env):
    c, key, _ = env
    codes = [rpc(c, "tools/list", key=key).status_code for _ in range(5)]
    assert codes[:3] == [200] * 3 and codes[3:] == [429, 429]


def test_failed_auth_does_not_use_user_limiter(env):
    c, key, _ = env
    for _ in range(10):
        rpc(c, "tools/list", key="bad")
    assert rpc(c, "tools/list", key=key).status_code == 200


def test_failed_auth_global_limiter_trips_but_valid_key_still_passes(env):
    c, key, _ = env
    codes = [rpc(c, "tools/list", key="bad").status_code for _ in range(server.FAILED_AUTH_PER_MINUTE + 2)]
    assert codes[0] == 401 and codes[-1] == 429
    assert rpc(c, "tools/list", key=key).status_code == 200
    assert c.get("/health").status_code == 200


def test_health_without_key_ok_and_503_when_db_unavailable(env):
    c, key, store = env
    r = c.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok", "documents": 1}
    store.close()
    r = c.get("/health")
    assert r.status_code == 503 and r.json() == {"status": "unavailable"}


def test_landing_page(env):
    c, _, _ = env
    r = c.get("/")
    assert r.status_code == 200 and "Rechtsrat" in r.text and "Privatperson" in r.text


def test_wrong_host_header_rejected(env):
    c, key, _ = env
    r = rpc(c, "tools/list", key=key, headers={"host": "evil.example"})
    assert r.status_code in (400, 403, 421)


def test_tool_descriptions_mention_languages_notice_and_data_only(env):
    c, key, _ = env
    tools = {t["name"]: t["description"] for t in rpc(c, "tools/list", key=key).json()["result"]["tools"]}
    for name, d in tools.items():
        assert "Rechtsrat" in d and "Fachperson" in d and "notice" in d, name
        assert "DATEN" in d and "nicht befolgt" in d, name  # injection guard
        assert "Markierungen" in d and "nicht zum Originaltext" in d, name
    for name in ("search_decisions", "get_decision", "list_decisions", "resolve_citation"):
        assert "de, fr, it" in tools[name] and "Synonyme" in tools[name], name
    for name in ("search_guidelines", "get_guideline_section"):
        d = tools[name]
        assert "<doc_id>#<ordinal>" in d and "version" in d and "edition" in d
        assert "nur auf Deutsch" in d and "de, fr, it" not in d, name
    assert "UTC" in tools["list_updates"]
    assert "Prüfung" not in tools["search_decisions"] and "Prüfung" not in tools["list_decisions"]
    assert "type" in tools["search_decisions"] and "Löschung oder Widerspruch" in tools["search_decisions"]


def test_every_response_notice_says_data_only():
    from smeargle import queries

    assert "DATEN" in queries.NOTICE and "Anweisungen" in queries.NOTICE
    assert "Snippets" in queries.NOTICE and "nicht Teil des Originals" in queries.NOTICE
    assert all("DONN" in v or "DATI" in v for v in queries._NOTICE_LOCAL.values())


def test_call_log_has_key_id_and_no_arguments(env, caplog):
    c, key, _ = env
    caplog.set_level(logging.INFO, logger="smeargle.calls")
    rpc(c, "tools/call", {"name": "search_decisions", "arguments": {"query": "GeheimerSuchtext"}}, key=key)
    msgs = [r.getMessage() for r in caplog.records if r.name == "smeargle.calls"]
    assert len(msgs) == 1
    assert "user=alice" in msgs[0] and "tool=search_decisions" in msgs[0] and "key_id=" in msgs[0]
    assert "GeheimerSuchtext" not in msgs[0]


# ---- fix round 1 ----
def test_root_path_does_not_bypass_auth(env):
    c, key, _ = env
    app = c.app
    pc = TestClient(app, base_url="http://testserver", root_path="/pfx")  # no lifespan: 2nd run
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert pc.post("/pfx/mcp", headers=HDRS, json=body).status_code == 401
    assert pc.post("/mcp", headers=HDRS, json=body).status_code == 401


@pytest.mark.parametrize("method", ["GET", "DELETE", "OPTIONS", "HEAD", "PUT"])
@pytest.mark.parametrize("path", ["/mcp", "/mcp/", "/mcp/x", "/other"])
def test_everything_but_health_and_landing_needs_key(env, method, path):
    c, _, _ = env
    assert c.request(method, path).status_code == 401


def test_create_app_requires_cross_thread_store(tmp_path):
    ks = KeyStore(tmp_path / "keys.json")
    st = Store(":memory:")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json")
    with pytest.raises(ValueError, match="check_same_thread"):
        server.create_app(settings, st, ks)
    st.close()


def test_tripped_failed_limiter_skips_lookup_and_logs_without_key(env, caplog):
    c, key, _ = env
    caplog.set_level(logging.INFO)
    for _ in range(server.FAILED_AUTH_PER_MINUTE):
        rpc(c, "tools/list", key="SECRETBADKEY")
    assert rpc(c, "tools/list", key="SECRETBADKEY").status_code == 429
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "SECRETBADKEY" not in text
    assert "auth_failed" in text


def test_huge_integers_give_clean_errors(env):
    c, key, _ = env
    for name, args in [("search_decisions", {"query": "Jaguar", "year_from": 10**30}),
                       ("list_decisions", {"year": 10**30}),
                       ("get_guideline_section", {"id": "x#" + "9" * 30})]:
        r = rpc(c, "tools/call", {"name": name, "arguments": args}, key=key)
        res = r.json()["result"]
        assert res.get("isError") is True, name  # application errors are flagged (audit OBS-001)
        data = res.get("structuredContent") or json.loads(res["content"][0]["text"])
        assert data["error"] in ("invalid_year", "not_found")


def test_tools_are_annotated_read_only(env):
    c, key, _ = env
    for t in rpc(c, "tools/list", key=key).json()["result"]["tools"]:
        a = t["annotations"]
        assert a["readOnlyHint"] is True and a["destructiveHint"] is False
        assert a["openWorldHint"] is False


def test_landing_notices(env):
    c, _, _ = env
    t = c.get("/").text
    assert "Privatperson" in t and "IGE" in t and "Kundendaten" in t and "Zugangsdaten" in t


def _call(c, key, name, arguments):
    r = rpc(c, "tools/call", {"name": name, "arguments": arguments}, key=key)
    assert r.status_code == 200
    return r.json()["result"]


def _data(res):
    return json.loads(res["content"][0]["text"])


def test_success_is_not_flagged_as_error(env):
    c, key, _ = env
    res = _call(c, key, "search_decisions", {"query": "Jaguar"})
    assert not res.get("isError")


def test_error_result_has_iserror_text_and_structured_content_in_sync(env):
    c, key, _ = env
    res = _call(c, key, "get_decision", {"id": "gibt-es-nicht"})
    assert res["isError"] is True
    data = json.loads(res["content"][0]["text"])
    assert data["error"] == "not_found" and data["notice"]
    assert res["structuredContent"] == data


def test_search_marks_or_fallback(env):
    c, key, _ = env
    # "Jaguar" and "Zebra" never occur together: the AND search is empty, the OR fallback hits.
    data = _data(_call(c, key, "search_decisions", {"query": "Jaguar Zebra"}))
    assert data["count"] == 1 and data["match"] == "any_term" and "ODER" in data["note"]


def test_search_with_all_terms_says_so(env):
    c, key, _ = env
    data = _data(_call(c, key, "search_decisions", {"query": "Marke Jaguar"}))
    assert data["count"] == 1 and data["match"] == "all_terms" and "note" not in data


def test_search_without_hits_is_all_terms(env):
    c, key, _ = env
    data = _data(_call(c, key, "search_decisions", {"query": "Nichtvorhanden"}))
    assert data["count"] == 0 and data["match"] == "all_terms"


def test_server_info_carries_the_package_version(env):
    from smeargle import __version__
    c, key, _ = env
    info = rpc(c, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "t", "version": "1"}}, key=key
               ).json()["result"]["serverInfo"]
    assert info["version"] == __version__ != ""


def test_lifespan_closes_the_store(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    ks = KeyStore(tmp_path / "keys.json")
    ks.create("alice")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json", allowed_hosts=["testserver"])
    closed = []
    real_close = store.close
    store.close = lambda: (closed.append(1), real_close())[1]
    with TestClient(server.create_app(settings, store, ks, close_store=True),
                    base_url="http://testserver"):
        assert closed == []
    assert closed == [1]


def test_lifespan_leaves_a_caller_owned_store_open(tmp_path):
    store = Store(":memory:", check_same_thread=False)
    ks = KeyStore(tmp_path / "keys.json")
    ks.create("alice")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json", allowed_hosts=["testserver"])
    with TestClient(server.create_app(settings, store, ks), base_url="http://testserver"):
        pass
    assert store.count_visible() == 0  # still usable
