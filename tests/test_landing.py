"""Landing page (GET /): public instruction page from smeargle/web/index.html."""
import html
import re
import subprocess
import sys
import zipfile
from importlib import resources
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from smeargle import server
from smeargle.auth import KeyStore
from smeargle.config import Settings
from smeargle.store import Store

CSP = ("default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
       "form-action 'none'; frame-ancestors 'none'")
ROOT = Path(__file__).resolve().parent.parent


def _client(tmp_path, public_url="https://ip.example.test"):
    store = Store(":memory:", check_same_thread=False)
    ks = KeyStore(tmp_path / "keys.json")
    settings = Settings(data_dir=tmp_path, crawler_contact="x@example.invalid",
                        key_file=tmp_path / "keys.json", allowed_hosts=["testserver"],
                        public_url=public_url)
    return TestClient(server.create_app(settings, store, ks), base_url="http://testserver")


@pytest.fixture
def page(tmp_path):
    with _client(tmp_path) as c:
        yield c.get("/")


def test_landing_public_html(page):
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")


def test_mcp_url_substituted(page):
    assert "__MCP_URL__" not in page.text
    assert "https://ip.example.test/mcp" in page.text


def test_trailing_slash_in_public_url(tmp_path):
    with _client(tmp_path, "https://ip.example.test/") as c:
        t = c.get("/").text
    assert "https://ip.example.test/mcp" in t and "test//mcp" not in t


def test_unset_public_url_gives_local_default(tmp_path):
    with _client(tmp_path, None) as c:
        t = c.get("/").text
    assert "__MCP_URL__" not in t and "http://localhost:8000/mcp" in t


def test_special_chars_in_public_url_are_escaped(tmp_path):
    evil = 'https://x.test/"><script>alert(1)</script>'
    with _client(tmp_path, evil) as c:
        t = c.get("/").text
    assert "<script" not in t
    assert html.escape(evil + "/mcp") in t


def test_headers(page):
    assert page.headers["content-security-policy"] == CSP
    assert page.headers["cache-control"] == "no-cache"


def test_all_tools_listed_and_no_foreign_names(page):
    m = re.search(r'<table[^>]*id="tools".*?</table>', page.text, re.S)
    assert m, "tools table with id=tools missing"
    listed = set(re.findall(r"<code>([a-z_]+)</code>", m.group(0)))
    assert listed == set(server.TOOL_NAMES)
    for name in server.TOOL_NAMES:
        assert name in page.text


def test_mandatory_notices(page):
    t = page.text
    assert "Kein Rechtsrat" in t or "kein Rechtsrat" in t
    for s in ("Privatperson", "x-api-key", "Zugangsdaten", "Kundendaten", "IGE",
              "Markenprüfung", "Rechtskraft"):
        assert s in t, s


def test_style_and_security_constraints(page):
    t = page.text
    assert "ß" not in t
    assert 'lang="de-CH"' in t and 'name="robots" content="noindex"' in t
    assert "<title>Smeargle – Anleitung</title>" in t
    for bad in ("<script", "src=", "<link", "@import", "url(", "<img", "<iframe"):
        assert bad not in t.lower(), bad
    hrefs = re.findall(r'href="([^"]*)"', t)
    assert hrefs and all(h.startswith("/") for h in hrefs), hrefs
    assert "DEIN_API_KEY" in t


def test_package_data_layout():
    res = resources.files("smeargle").joinpath("web/index.html")
    assert res.is_file() and "__MCP_URL__" in res.read_text(encoding="utf-8")


def test_wheel_contains_page(tmp_path):
    """The built wheel (what `pip install --no-deps .` installs in the image) ships the page."""
    if not (ROOT / "smeargle").is_dir():
        # CI test image: no source tree, the package is the installed wheel, and
        # test_package_data_layout already proves the page is inside it.
        pytest.skip("no source tree (test image)")
    src = tmp_path / "src"
    src.mkdir()
    for name in ("pyproject.toml",):
        (src / name).write_bytes((ROOT / name).read_bytes())
    import shutil
    shutil.copytree(ROOT / "smeargle", src / "smeargle",
                    ignore=shutil.ignore_patterns("__pycache__"))
    out = tmp_path / "out"
    r = subprocess.run(
        [sys.executable, "-I", "-m", "pip", "wheel", "--no-deps", "-q", "-w", str(out), str(src)],
        capture_output=True, text=True, cwd=tmp_path)
    err = r.stderr.lower()
    if r.returncode != 0 and ("no matching distribution" in err or "connection" in err
                              or "could not find a version" in err):
        pytest.skip("build backend (setuptools) not reachable: offline")
    assert r.returncode == 0, r.stderr[-500:]
    wheel = next(out.glob("smeargle-*.whl"))
    assert "smeargle/web/index.html" in zipfile.ZipFile(wheel).namelist()


def test_missing_file_falls_back_to_text(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_load_landing", lambda: None)
    with _client(tmp_path) as c:
        r = c.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    assert "/mcp" in r.text


def test_page_read_once_at_startup(tmp_path, monkeypatch):
    calls = []
    real = server._load_landing
    monkeypatch.setattr(server, "_load_landing", lambda: calls.append(1) or real())
    with _client(tmp_path) as c:
        c.get("/"); c.get("/")
    assert len(calls) == 1


def test_other_routes_still_need_key(tmp_path):
    with _client(tmp_path) as c:
        assert c.get("/").status_code == 200
        assert c.get("/mcp").status_code == 401
