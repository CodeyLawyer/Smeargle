import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _service(text, name):
    m = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S)", text, re.M | re.S)
    assert m, name
    return m.group(1)


def test_compose_follows_edge_conventions():
    c = _read("compose.yaml")
    assert re.search(r"^name: smeargle$", c, re.M)
    assert re.search(r"^networks:\n(?:.*\n)*?  edge:\n    external: true", c, re.M)
    assert not re.search(r"^\s*ports:", c, re.M)
    for key in ("restart: unless-stopped", "read_only: true", "cap_drop: [ALL]",
                "no-new-privileges:true"):
        assert key in c
    for svc in ("server", "crawler"):
        body = _service(c, svc)
        assert "mem_limit:" in body and "cpus:" in body
    assert "mem_limit: 256m" in _service(c, "server")
    assert "mem_limit: 768m" in _service(c, "crawler")


def test_compose_separates_server_and_crawler_secrets():
    c = _read("compose.yaml")
    server, crawler = _service(c, "server"), _service(c, "crawler")
    assert "env_file: .env.server" in server and "env_file: .env.crawler" in crawler
    assert "keys" in server and ":ro" in server
    assert "keys" not in crawler
    assert "edge" in server and "edge" not in crawler
    assert "--loop" in crawler
    assert "smeargle.crawler" in crawler


def test_compose_has_no_secret_values():
    c = _read("compose.yaml")
    assert not re.search(r"^\s*environment:", c, re.M)
    assert "CRAWLER_CONTACT" not in c
    assert not re.search(r"(password|token|api_key)\s*[:=]\s*\S", c, re.I)


def test_env_examples_are_placeholders_only():
    server = _read(".env.server.example")
    crawler = _read(".env.crawler.example")
    assert "CRAWLER_CONTACT" not in server
    assert re.search(r"^CRAWLER_CONTACT=\S*$", crawler, re.M)
    assert ".invalid" in crawler
    assert "SMEARGLE_KEY_FILE=/keys/keys.json" in server


def test_dockerfile_hardening():
    d = _read("Dockerfile")
    assert "FROM python:3.12-slim" in d
    assert re.search(r"AS server", d) and re.search(r"AS crawler", d)
    assert re.search(r"^USER \S+", d, re.M) and "USER root" not in d.split("AS server")[1]
    assert "HEALTHCHECK" in d and "/health" in d and "curl" not in d
    assert not re.search(r"^(ENV|ARG)\s+\S*(KEY|TOKEN|PASSWORD|CONTACT)", d, re.M | re.I)


def test_deploy_script_has_rollback_and_health_wait():
    s = _read("deploy/deploy.sh")
    assert s.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in s
    for needle in ("docker network inspect edge", "docker compose config", "image inspect",
                   "docker tag", "up -d --no-build", "Health.Status", "rollback"):
        assert needle in s, needle
    assert s.index("rollback") < s.index("up -d --no-build") or "rollback()" in s
    assert "git pull --ff-only" in s and "SKIP_PULL" in s
    assert "IMAGE_SOURCE" in s


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_deploy_script_syntax():
    r = subprocess.run(["bash", "-n", str(ROOT / "deploy/deploy.sh")], capture_output=True)
    assert r.returncode == 0, r.stderr


def test_caddy_example_names_own_rate_limit_zone_prefix():
    c = _read("deploy/edge/smeargle.caddy.example")
    zones = re.findall(r"^\s*zone\s+(\S+)", c, re.M)
    assert zones and all(z.startswith("smeargle_") for z in zones)
    assert "reverse_proxy smeargle:8000" in c
    assert "invalid" in c


def test_deploy_doc_covers_required_topics():
    d = _read("deploy/DEPLOY.md")
    for needle in ("smeargle.example.invalid", "DNS only", "scripts/keys.py", "Datenregister-Zeile",
                   "revDSG", "2 GB", "ausserhalb", "Widerspruch", "600"):
        assert needle in d, needle


def test_ci_builds_both_targets_without_push():
    ci = _read(".github/workflows/ci.yml")
    assert "pytest -q" in ci
    assert "target: server" in ci and "target: crawler" in ci
    assert "push: false" in ci


def test_caddy_example_redacts_api_key_and_limits_body():
    c = _read("deploy/edge/smeargle.caddy.example")
    assert "format filter" in c and "wrap json" in c
    assert "request>headers>X-Api-Key delete" in c
    assert "request_body" in c and "max_size" in c
    assert "response_header_timeout" in c and "dial_timeout" in c


def test_keys_dir_never_in_git_or_image():
    for f in (".gitignore", ".dockerignore"):
        assert "keys/" in _read(f).splitlines(), f


def test_compose_tmpfs_noexec_and_keys_dir_mode():
    c = _read("compose.yaml")
    assert "/tmp:noexec" in c
    assert "mode 700" in c


def test_dockerfile_installs_dependencies_in_own_layer():
    d = _read("Dockerfile")
    assert "pip install --no-deps ." in d
    assert d.index("tomllib") < d.index("COPY smeargle")


def test_healthcheck_probes_often_enough():
    d = _read("Dockerfile")
    m = re.search(r"HEALTHCHECK --interval=(\d+)s", d)
    assert m and int(m.group(1)) <= 20


def test_deploy_script_robustness():
    s = _read("deploy/deploy.sh")
    assert 'IMAGE_SOURCE="${IMAGE_SOURCE:-load}"' in s
    assert "trap " in s
    assert "{{.Image}}" in s            # rollback target = image of the running container
    assert "HEALTH_TIMEOUT must be" in s
    assert "image ls" in s and "image rm" in s   # prune old revision tags
    assert "not readable" in s


def test_ci_uploads_images_and_limits_permissions():
    ci = _read(".github/workflows/ci.yml")
    assert re.search(r"^permissions:\n  contents: read", ci, re.M)
    assert "docker save" in ci and "upload-artifact" in ci and "retention-days" in ci


def test_public_repo_files_exist():
    for name in ("LICENSE", "NOTICE", "README.md", "SECURITY.md"):
        assert _read(name).strip(), name
    assert "Apache License" in _read("LICENSE")
    assert 'license = "Apache-2.0"' in _read("pyproject.toml")


def test_deploy_doc_fixes():
    d = _read("deploy/DEPLOY.md")
    for needle in ("--user 10001:10001", "IMAGE_SOURCE=load", "Release-Skript", "Deploy-Sammelskript",
                   "Externe Probe", "Backup-Pull", "Konsistenztest", "X-Api-Key",
                   "docker compose stop crawler", "Pinning", "Personal data", "planned"):
        assert needle in d, needle


def test_monitoring_docs_and_env_example_are_consistent():
    root = Path(__file__).resolve().parent.parent
    deploy = (root / "deploy" / "DEPLOY.md").read_text(encoding="utf-8")
    example = (root / ".env.crawler.example").read_text(encoding="utf-8")
    assert "## Überwachung und Alarme" in deploy and "/status" in deploy and "--test-mail" in deploy
    for name in ("HOST", "PORT", "USER", "PASSWORD", "FROM", "FROM_NAME", "TO"):
        var = f"SMEARGLE_SMTP_{name}"
        assert var in deploy
        line = next(ln for ln in example.splitlines() if ln.startswith(var + "="))
        if name in ("HOST", "USER", "PASSWORD", "FROM", "TO"):
            assert line == var + "="  # empty placeholder, never a real value


def test_ci_starts_the_server_image_and_saves_with_pipefail():
    ci = _read(".github/workflows/ci.yml")
    assert "bash scripts/smoke_image.sh smeargle:latest" in ci
    save = ci.split("name: Save images")[1].split("- uses:")[0]
    assert "shell: bash" in save and "docker save" in save  # bash -eo pipefail on the runner
    smoke = _read("scripts/smoke_image.sh")
    assert smoke.startswith("#!/usr/bin/env bash") and "set -euo pipefail" in smoke
    for needle in ("/health", "401", "x-api-key", "serverInfo.version"):
        assert needle in smoke, needle


def test_runtime_dependencies_are_bounded_and_direct_imports_declared():
    import tomllib

    deps = tomllib.loads(_read("pyproject.toml"))["project"]["dependencies"]
    for d in deps:
        assert re.search(r">=[\d.]+,<[\d.]+$", d), f"unbounded dependency: {d}"
    names = {re.split(r"[<>=]", d)[0] for d in deps}
    assert {"mcp", "mcp-types", "starlette", "anyio"} <= names  # imported directly in smeargle/


def test_dockerfile_server_target_sets_the_container_host():
    # The server binds to loopback by default; the image must opt in to all interfaces.
    assert "SMEARGLE_HOST=0.0.0.0" in _read("Dockerfile").split("FROM base AS server")[1]
