import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from smeargle.auth import KeyStore, KeyStoreError, RateLimiter, log_call

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def store(tmp_path):
    return KeyStore(tmp_path / "keys.json")


def test_created_key_verifies_and_file_holds_only_hash(store, tmp_path):
    key = store.create("alice")
    assert len(key) >= 43  # >= 32 bytes of randomness, url-safe base64
    assert store.verify(key) == "alice"
    assert key not in (tmp_path / "keys.json").read_text(encoding="utf-8")
    entries = json.loads((tmp_path / "keys.json").read_text(encoding="utf-8"))["keys"]
    assert set(entries[0]) >= {"id", "user", "hash", "created"}


def test_keys_are_unique(store):
    assert store.create("a") != store.create("b")


@pytest.mark.parametrize(
    "bad", [None, "", " ", 123, b"bytes", "x" * 5000, "a b", "\n", "../../etc", "ü" * 40]
)
def test_none_empty_malformed_key_rejected(store, bad):
    store.create("alice")
    assert store.verify(bad) is None


def test_whitespace_padded_key_rejected(store):
    key = store.create("alice")
    assert store.verify(" " + key) is None
    assert store.verify(key + "\n") is None
    assert store.verify(key[:-1]) is None


def test_revoked_key_rejected(store):
    key = store.create("alice")
    store.revoke("alice")
    assert store.verify(key) is None
    assert store.list_users() == []


def test_revoke_unknown_user_raises(store):
    with pytest.raises(KeyError):
        store.revoke("nobody")


def test_duplicate_active_user_refused_but_allowed_after_revoke(store):
    old = store.create("alice")
    with pytest.raises(ValueError):
        store.create("alice")
    store.revoke("alice")
    new = store.create("alice")
    assert store.verify(old) is None
    assert store.verify(new) == "alice"


@pytest.mark.parametrize("bad", ["", "x" * 65, "a\nb", "a b", "a\x00", "ä", "a/b", None, 5])
def test_invalid_user_name_rejected(store, bad):
    with pytest.raises(ValueError):
        store.create(bad)


def test_list_users_never_shows_hashes(store, tmp_path):
    store.create("bob")
    store.create("alice")
    assert store.list_users() == ["alice", "bob"]
    h = json.loads((tmp_path / "keys.json").read_text(encoding="utf-8"))["keys"][0]["hash"]
    assert h not in repr(store.list_users())


def test_missing_file_is_empty_store(tmp_path):
    s = KeyStore(tmp_path / "nope" / "keys.json")
    assert s.verify("whatever") is None
    assert s.list_users() == []


def test_atomic_write_leaves_no_temp_file(store, tmp_path):
    store.create("alice")
    store.create("bob")
    store.revoke("bob")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keys.json", "keys.json.lock"]


def test_corrupted_file_fails_closed(tmp_path, caplog):
    p = tmp_path / "keys.json"
    p.write_text("{not json", encoding="utf-8")
    s = KeyStore(p)
    with caplog.at_level(logging.DEBUG):
        assert s.verify("a" * 43) is None
    assert "a" * 43 not in caplog.text
    with pytest.raises(KeyStoreError):
        s.create("alice")
    with pytest.raises(KeyStoreError):
        s.list_users()
    assert p.read_text(encoding="utf-8") == "{not json"  # never overwritten


@pytest.mark.parametrize(
    "content",
    ['{"keys": "x"}', '{"keys": [{"user": "a"}]}', "[]", '{"keys":[{"user":1,"hash":2}]}'],
)
def test_wrong_schema_fails_closed(tmp_path, content):
    p = tmp_path / "keys.json"
    p.write_text(content, encoding="utf-8")
    assert KeyStore(p).verify("a" * 43) is None


def test_mtime_reload_picks_up_external_changes(tmp_path):
    p = tmp_path / "keys.json"
    server = KeyStore(p)
    admin = KeyStore(p)  # separate process stand-in (the CLI)
    assert server.verify("x" * 43) is None
    key = admin.create("alice")
    assert server.verify(key) == "alice"
    admin.revoke("alice")
    assert server.verify(key) is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_key_file_created_with_mode_600(store, tmp_path):
    store.create("alice")
    assert (tmp_path / "keys.json").stat().st_mode & 0o777 == 0o600
    store.create("bob")
    assert (tmp_path / "keys.json").stat().st_mode & 0o777 == 0o600


def test_rate_limiter_blocks_after_limit_and_recovers():
    now = [0.0]
    rl = RateLimiter(3, clock=lambda: now[0])
    assert [rl.allow("u") for _ in range(3)] == [True, True, True]
    assert rl.allow("u") is False
    assert rl.allow("other") is True  # per user
    now[0] = 30.0
    assert rl.allow("u") is False
    now[0] = 60.5
    assert rl.allow("u") is True


@pytest.mark.parametrize("n", [0, -1])
def test_rate_limiter_rejects_non_positive(n):
    with pytest.raises(ValueError):
        RateLimiter(n)


def test_rate_limiter_memory_bounded():
    now = [0.0]
    rl = RateLimiter(5, clock=lambda: now[0])
    for i in range(1000):
        rl.allow(f"user{i}")
    assert rl.tracked_users() == 1000
    now[0] = 200.0
    rl.allow("fresh")
    assert rl.tracked_users() == 1


def test_log_has_user_and_tool_never_arguments(caplog):
    logger = logging.getLogger("smeargle.test")
    with caplog.at_level(logging.INFO, logger="smeargle.test"):
        log_call(logger, "alice", "search_decisions")
    assert "alice" in caplog.text and "search_decisions" in caplog.text
    # signature has no place for arguments; guard the contract
    with pytest.raises(TypeError):
        log_call(logger, "alice", "t", query="TOPSECRETQUERY")  # type: ignore[call-arg]
    assert "TOPSECRETQUERY" not in caplog.text


def test_log_injection_is_neutralised(caplog):
    logger = logging.getLogger("smeargle.test")
    with caplog.at_level(logging.INFO, logger="smeargle.test"):
        log_call(logger, "bob\nINFO forged line user=admin\r\x1b[31m", "tool\nx")
    assert len(caplog.records) == 1
    msg = caplog.records[0].getMessage()
    assert "\n" not in msg and "\r" not in msg and "\x1b" not in msg


def _cli(args, keyfile):
    env = {**os.environ, "SMEARGLE_KEY_FILE": str(keyfile)}
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "keys.py"), *args],
        capture_output=True, text=True, env=env, cwd=ROOT,
    )


def test_cli_create_list_revoke(tmp_path):
    kf = tmp_path / "k.json"
    r = _cli(["create", "alice"], kf)
    assert r.returncode == 0
    key = r.stdout.strip()
    assert KeyStore(kf).verify(key) == "alice"
    assert key not in r.stderr and "only once" in r.stderr
    assert _cli(["list"], kf).stdout.split() == ["alice"]
    assert _cli(["create", "alice"], kf).returncode != 0
    assert _cli(["revoke", "alice"], kf).returncode == 0
    assert _cli(["revoke", "alice"], kf).returncode != 0
    assert KeyStore(kf).verify(key) is None


# --- fix round 1 -----------------------------------------------------------

def test_rate_limiter_staggered_window_recovery():
    now = [0.0]
    rl = RateLimiter(3, clock=lambda: now[0])
    for t in (0.0, 10.0, 20.0):
        now[0] = t
        assert rl.allow("u")
    now[0] = 30.0
    assert rl.allow("u") is False
    now[0] = 59.9
    assert rl.allow("u") is False
    now[0] = 60.0  # hit from t=0 is exactly 60s old: out of the window
    assert rl.allow("u") is True
    assert rl.allow("u") is False  # 10, 20, 60 occupy the window
    now[0] = 70.0
    assert rl.allow("u") is True


def test_rate_limiter_rejects_bool():
    with pytest.raises(ValueError):
        RateLimiter(True)  # type: ignore[arg-type]


def test_file_deleted_after_load_fails_closed(store, tmp_path):
    key = store.create("alice")
    assert store.verify(key) == "alice"
    (tmp_path / "keys.json").unlink()
    assert store.verify(key) is None
    assert store.list_users() == []


def test_file_corrupted_after_load_fails_closed(store, tmp_path):
    key = store.create("alice")
    assert store.verify(key) == "alice"
    (tmp_path / "keys.json").write_text("garbage-garbage-garbage", encoding="utf-8")
    assert store.verify(key) is None


def test_failed_replace_leaves_no_tmp(store, tmp_path, monkeypatch):
    store.create("alice")

    def boom(*a, **k):
        raise OSError("replace failed")

    monkeypatch.setattr("smeargle.auth.os.replace", boom)
    with pytest.raises(OSError):
        store.create("bob")
    monkeypatch.undo()
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".tmp") == []
    assert store.list_users() == ["alice"]


def test_transient_read_error_is_retried(store, tmp_path, monkeypatch):
    key = store.create("alice")
    (tmp_path / "keys.json").touch()  # force a signature change -> reload
    real = Path.read_text
    calls = {"n": 0}

    def flaky(self, *a, **k):
        if self.name == "keys.json" and calls["n"] == 0:
            calls["n"] += 1
            raise PermissionError("sharing violation")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert store.verify(key) is None  # fails closed during the glitch
    assert store.verify(key) == "alice"  # and recovers without a file change


def test_lookup_returns_user_and_key_id(store):
    key = store.create("alice")
    rec = store.lookup(key)
    assert rec is not None and rec.user == "alice" and rec.key_id
    assert store.lookup("nope") is None
    assert store.verify(key) == "alice"


def test_log_includes_key_id_when_given(caplog):
    logger = logging.getLogger("smeargle.test")
    with caplog.at_level(logging.INFO, logger="smeargle.test"):
        log_call(logger, "alice", "t", key_id="ab12\ncd")
        log_call(logger, "alice", "t")
    first, second = (r.getMessage() for r in caplog.records)
    assert "key_id=ab12_cd" in first
    assert "key_id" not in second


def test_concurrent_cli_creates_all_valid_and_revoke_sticks(tmp_path):
    kf = tmp_path / "k.json"
    KeyStore(kf).create("victim")
    env = {**os.environ, "SMEARGLE_KEY_FILE": str(kf)}
    script = str(ROOT / "scripts" / "keys.py")
    cmds = [["revoke", "victim"]] + [["create", f"u{i}"] for i in range(10)]
    procs = [
        subprocess.Popen([sys.executable, script, *c], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=env, cwd=ROOT)
        for c in cmds
    ]
    outs = [(p.communicate(), p.returncode) for p in procs]
    assert all(rc == 0 for _, rc in outs), outs
    store = KeyStore(kf)
    for (out, _), rc in outs[1:]:
        assert store.verify(out.strip()) is not None
    assert store.list_users() == sorted(f"u{i}" for i in range(10))


def test_cli_errors_are_readable(tmp_path):
    kf = tmp_path / "k.json"
    r = _cli(["revoke", "bob"], kf)
    assert r.returncode == 1 and "user 'bob' has no active key" in r.stderr
    blocker = tmp_path / "file"
    blocker.write_text("x")
    r = _cli(["create", "alice"], blocker / "k.json")
    assert r.returncode == 1 and "Traceback" not in r.stderr
