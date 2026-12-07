import sqlite3

import pytest

from smeargle import server
from smeargle.auth import KeyStore
from smeargle.config import Settings, db_path
from smeargle.store import Store, StoreNotReady


def _env(tmp_path, **extra):
    env = {"SMEARGLE_DATA_DIR": str(tmp_path), "ALLOWED_HOSTS": "testserver",
           "DB_WAIT_SECONDS": "0"}
    env.update(extra)
    return env


def test_server_env_needs_no_crawler_contact(tmp_path):
    s = Settings.from_env(_env(tmp_path), require_contact=False)
    assert s.crawler_contact == ""
    with pytest.raises(ValueError):
        Settings.from_env(_env(tmp_path))


def test_db_path_is_shared_helper(tmp_path):
    assert db_path(tmp_path) == tmp_path / "smeargle.db"


def test_build_app_fails_fast_on_missing_key_file(tmp_path):
    with pytest.raises(server.StartupError, match="key file"):
        server.build_app(_env(tmp_path))


def test_build_app_fails_fast_on_corrupt_key_file(tmp_path):
    (tmp_path / "keys.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(server.StartupError, match="key file"):
        server.build_app(_env(tmp_path))


def test_build_app_fails_on_missing_data_dir(tmp_path):
    with pytest.raises(server.StartupError, match="data"):
        server.build_app(_env(tmp_path / "nope"))


def test_build_app_with_temp_dir(tmp_path):
    KeyStore(tmp_path / "keys.json").create("alice")
    Store(db_path(tmp_path)).close()  # the crawler creates the index
    app = server.build_app(_env(tmp_path))
    assert callable(app)


def test_build_app_logs_allowed_hosts(tmp_path, caplog):
    KeyStore(tmp_path / "keys.json").create("alice")
    Store(db_path(tmp_path)).close()
    with caplog.at_level("INFO", logger="smeargle.server"):
        server.build_app(_env(tmp_path))
    assert "allowed_hosts=testserver" in caplog.text


def test_build_app_fails_without_index_and_does_not_create_it(tmp_path):
    KeyStore(tmp_path / "keys.json").create("alice")
    with pytest.raises(server.StartupError, match="index"):
        server.build_app(_env(tmp_path))
    assert not (tmp_path / "smeargle.db").exists()


def test_read_only_store_does_not_write(tmp_path):
    Store(db_path(tmp_path)).close()
    ro = Store(db_path(tmp_path), read_only=True, check_same_thread=False)
    assert ro.count_visible() == 0
    with pytest.raises(sqlite3.OperationalError):
        ro.conn.execute("INSERT INTO meta(key, value) VALUES('x','y')")
    ro.close()


def test_read_only_store_rejects_missing_schema(tmp_path):
    sqlite3.connect(str(db_path(tmp_path))).close()
    with pytest.raises(StoreNotReady):
        Store(db_path(tmp_path), read_only=True)


def test_store_open_without_legacy_rows_does_not_update(tmp_path):
    s = Store(db_path(tmp_path))
    before = s.conn.total_changes
    s._migrate()
    assert s.conn.total_changes == before
    s.close()


def test_main_returns_2_on_startup_error(tmp_path, monkeypatch, capsys):
    for k, v in _env(tmp_path).items():
        monkeypatch.setenv(k, v)
    assert server.main() == 2
    assert "key file" in capsys.readouterr().err


def test_port_parsing():
    assert server.port_from_env({}) == 8000
    assert server.port_from_env({"PORT": "9001"}) == 9001
    for bad in ("abc", "0", "70000"):
        with pytest.raises(server.StartupError):
            server.port_from_env({"PORT": bad})


def _run_main(monkeypatch, env):
    import uvicorn

    seen = {}
    monkeypatch.setattr(server, "build_app", lambda e: object())
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(server.os, "environ", env)
    assert server.main() == 0
    return seen


def test_listens_on_loopback_by_default(monkeypatch):
    assert _run_main(monkeypatch, {})["host"] == "127.0.0.1"


def test_host_can_be_set_for_the_container(monkeypatch):
    assert _run_main(monkeypatch, {"SMEARGLE_HOST": "0.0.0.0"})["host"] == "0.0.0.0"
