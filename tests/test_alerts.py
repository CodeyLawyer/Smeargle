import logging
import smtplib
import ssl
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from smeargle import alerts, crawler, status
from smeargle.config import Settings
from smeargle.events import ERROR, WARNING, Event
from smeargle.fetch import RobotsChanged
from smeargle.store import Store

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
PASSWORD = "S3cretPassw0rd-do-not-log"

ENV = {
    "SMEARGLE_SMTP_HOST": "smtp.example.org",
    "SMEARGLE_SMTP_PORT": "587",
    "SMEARGLE_SMTP_USER": "mailer",
    "SMEARGLE_SMTP_PASSWORD": PASSWORD,
    "SMEARGLE_SMTP_FROM": "smeargle@example.org",
    "SMEARGLE_SMTP_FROM_NAME": "Smeargle",
    "SMEARGLE_SMTP_TO": "ops@example.org, second@example.org",
}


class FakeSMTP:
    instances: list = []
    fail_starttls = False
    fail_login = False
    fail_send = False
    fail_connect = False

    def __init__(self, host, port, timeout=None, context=None, **kw):
        if FakeSMTP.fail_connect:
            raise OSError("connection refused")
        self.kind = "smtp"
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.calls: list = []
        self.sent: list = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        self.calls.append("starttls")
        self.starttls_context = context
        if FakeSMTP.fail_starttls:
            raise smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")

    def login(self, user, password):
        self.calls.append("login")
        self.login_args = (user, password)
        if FakeSMTP.fail_login:
            raise smtplib.SMTPAuthenticationError(535, b"auth failed")

    def send_message(self, msg, *a, **k):
        self.calls.append("send")
        if FakeSMTP.fail_send:
            raise smtplib.SMTPRecipientsRefused({})
        self.sent.append(msg)


class FakeSMTPSSL(FakeSMTP):
    def __init__(self, host, port, timeout=None, context=None, **kw):
        super().__init__(host, port, timeout=timeout, context=context)
        self.kind = "ssl"


@pytest.fixture(autouse=True)
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.fail_starttls = FakeSMTP.fail_login = FakeSMTP.fail_send = FakeSMTP.fail_connect = False
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTPSSL)
    return FakeSMTP


@pytest.fixture
def store():
    s = Store(":memory:")
    s.set_meta(status.CREATED_KEY, (NOW - timedelta(days=90)).isoformat())
    yield s
    s.close()


def mails():
    return [m for i in FakeSMTP.instances for m in i.sent]


def ev(key="robots_changed", level=ERROR, source="crawler", msg="robots.txt geändert"):
    return Event(key, level, source, msg)


def process(store, events, env=ENV, now=NOW):
    return alerts.process(store, events, env=env, now=now, stale_days=10)


# ---- configuration ----------------------------------------------------------------------------


def test_config_from_env():
    cfg = alerts.config_from_env(ENV)
    assert (cfg.host, cfg.port, cfg.user) == ("smtp.example.org", 587, "mailer")
    assert cfg.recipients == ("ops@example.org", "second@example.org")
    assert cfg.sender == "smeargle@example.org" and cfg.sender_name == "Smeargle"


def test_config_repr_hides_password():
    assert PASSWORD not in repr(alerts.config_from_env(ENV))


def test_unconfigured_returns_none():
    assert alerts.config_from_env({}) is None
    assert alerts.config_from_env({"SMEARGLE_SMTP_HOST": "  "}) is None


def test_recipient_falls_back_to_crawler_contact_mail_address():
    env = {k: v for k, v in ENV.items() if k != "SMEARGLE_SMTP_TO"}
    cfg = alerts.config_from_env({**env, "CRAWLER_CONTACT": "operator@example.org"})
    assert cfg.recipients == ("operator@example.org",)
    with pytest.raises(alerts.AlertConfigError):
        alerts.config_from_env({**env, "CRAWLER_CONTACT": "https://example.org/contact"})


@pytest.mark.parametrize("port", ["25", "2525", "0", "abc", "-1", "465 ", "99999"])
def test_unknown_ports_and_port_25_are_refused(port):
    if port.strip() == "465":
        assert alerts.config_from_env({**ENV, "SMEARGLE_SMTP_PORT": port}).port == 465
        return
    with pytest.raises(alerts.AlertConfigError, match="PORT"):
        alerts.config_from_env({**ENV, "SMEARGLE_SMTP_PORT": port})


def test_default_port_is_587():
    env = {k: v for k, v in ENV.items() if k != "SMEARGLE_SMTP_PORT"}
    assert alerts.config_from_env(env).port == 587


def test_user_and_password_go_together():
    with pytest.raises(alerts.AlertConfigError):
        alerts.config_from_env({**ENV, "SMEARGLE_SMTP_PASSWORD": ""})
    env = {k: v for k, v in ENV.items() if k not in ("SMEARGLE_SMTP_USER", "SMEARGLE_SMTP_PASSWORD")}
    assert alerts.config_from_env(env).user is None


def test_missing_parts_are_named_without_values():
    env = {"SMEARGLE_SMTP_HOST": "smtp.example.org"}
    with pytest.raises(alerts.AlertConfigError) as e:
        alerts.config_from_env(env)
    assert "SMEARGLE_SMTP_FROM" in str(e.value) and "SMEARGLE_SMTP_TO" in str(e.value)


def test_header_injection_in_addresses_is_refused():
    bad = {**ENV, "SMEARGLE_SMTP_TO": "a@example.org\r\nBcc: evil@example.org"}
    with pytest.raises(alerts.AlertConfigError):
        alerts.config_from_env(bad)
    bad = {**ENV, "SMEARGLE_SMTP_FROM": "x@example.org\nBcc: evil@example.org"}
    with pytest.raises(alerts.AlertConfigError):
        alerts.config_from_env(bad)


def test_header_injection_in_name_and_subject_is_neutralised():
    cfg = alerts.config_from_env({**ENV, "SMEARGLE_SMTP_FROM_NAME": "Evil\r\nBcc: evil@example.org"})
    msg = alerts.build_message(cfg, "Hallo\r\nBcc: evil@example.org\nX: y", "body")
    assert msg["Bcc"] is None and msg["X"] is None
    raw = msg.as_bytes().decode()
    head = raw.split("\n\n", 1)[0]
    assert "\nBcc:" not in head and "\r\nBcc:" not in head
    assert "\n" not in msg["Subject"] and "\r" not in msg["Subject"]
    assert msg["Subject"].startswith("[Smeargle]")
    assert "\n" not in msg["From"] and "\r" not in msg["From"]


def test_subject_always_has_prefix_once():
    cfg = alerts.config_from_env(ENV)
    assert alerts.build_message(cfg, "[Smeargle] x", "b")["Subject"] == "[Smeargle] x"
    assert alerts.build_message(cfg, "x", "b")["Subject"] == "[Smeargle] x"


# ---- transport --------------------------------------------------------------------------------


def test_starttls_on_587_before_login_and_send():
    cfg = alerts.config_from_env(ENV)
    alerts.send_message(cfg, alerts.build_message(cfg, "t", "b"))
    [i] = FakeSMTP.instances
    assert i.kind == "smtp" and i.port == 587
    assert i.calls == ["starttls", "login", "send"]
    assert i.timeout and i.timeout <= 60
    assert isinstance(i.starttls_context, ssl.SSLContext)
    assert i.starttls_context.verify_mode == ssl.CERT_REQUIRED and i.starttls_context.check_hostname


def test_ssl_on_465_with_verification_and_no_starttls():
    cfg = alerts.config_from_env({**ENV, "SMEARGLE_SMTP_PORT": "465"})
    alerts.send_message(cfg, alerts.build_message(cfg, "t", "b"))
    [i] = FakeSMTP.instances
    assert i.kind == "ssl" and i.port == 465
    assert "starttls" not in i.calls and i.calls == ["login", "send"]
    assert i.context.verify_mode == ssl.CERT_REQUIRED and i.context.check_hostname


def test_no_auth_over_plaintext_when_starttls_unsupported():
    FakeSMTP.fail_starttls = True
    cfg = alerts.config_from_env(ENV)
    with pytest.raises(smtplib.SMTPException):
        alerts.send_message(cfg, alerts.build_message(cfg, "t", "b"))
    [i] = FakeSMTP.instances
    assert "login" not in i.calls and "send" not in i.calls


def test_no_login_without_credentials():
    env = {k: v for k, v in ENV.items() if k not in ("SMEARGLE_SMTP_USER", "SMEARGLE_SMTP_PASSWORD")}
    cfg = alerts.config_from_env(env)
    alerts.send_message(cfg, alerts.build_message(cfg, "t", "b"))
    assert FakeSMTP.instances[0].calls == ["starttls", "send"]


def test_send_message_refuses_port_25_even_if_config_is_forged():
    cfg = alerts.config_from_env(ENV)
    import dataclasses
    forged = dataclasses.replace(cfg, port=25)
    with pytest.raises(alerts.AlertConfigError):
        alerts.send_message(forged, alerts.build_message(cfg, "t", "b"))
    assert FakeSMTP.instances == []


# ---- process: sending, dedup, resolved ---------------------------------------------------------


def test_event_mail_is_sent_to_all_recipients(store):
    assert process(store, [ev()]) is True
    [m] = mails()
    assert m["Subject"].startswith("[Smeargle]")
    assert "ops@example.org" in m["To"] and "second@example.org" in m["To"]
    assert m["From"] == "Smeargle <smeargle@example.org>"


def test_mail_content_is_german_and_has_hints_and_no_secrets(store, monkeypatch):
    env = {**ENV, "SMEARGLE_STATUS_URL": "https://smeargle.example.org/status"}
    process(store, [ev(), ev("structure_drift:decision:Löschung", WARNING, "decision:Löschung",
                            "Anzahl Listeneinträge von 100 auf 20 gesunken")], env=env)
    body = mails()[0].get_body().get_content()
    assert "https://smeargle.example.org/status" in body
    assert "DEPLOY.md" in body and "Überwachung und Alarme" in body
    assert "decision:Löschung" in body and "robots_changed" in body
    assert "--ack-robots" in body
    assert PASSWORD not in body and PASSWORD not in mails()[0].as_string()
    assert "ops@example.org" not in body  # recipients are not repeated in the text


def test_status_url_hint_without_configured_url(store):
    process(store, [ev()])
    assert "/status" in mails()[0].get_body().get_content()


def test_same_key_is_sent_at_most_once_per_20_hours(store):
    assert process(store, [ev()]) is True
    assert process(store, [ev()], now=NOW + timedelta(hours=19, minutes=59)) is False
    assert len(mails()) == 1
    assert process(store, [ev()], now=NOW + timedelta(hours=20, minutes=1)) is True
    assert len(mails()) == 2


def test_new_key_is_sent_even_if_another_was_sent_recently(store):
    process(store, [ev()])
    process(store, [ev(), ev("source_failed:guideline:marken", ERROR, "guideline:marken", "Abruf fehlgeschlagen")],
            now=NOW + timedelta(hours=1))
    assert len(mails()) == 2
    second = mails()[1].get_body().get_content()
    assert "source_failed:guideline:marken" in second and "robots_changed" not in second  # only what is due


def test_future_sent_timestamp_is_not_trusted(store):
    store.set_meta("alert:sent:robots_changed", (NOW + timedelta(days=30)).isoformat())
    assert process(store, [ev()]) is True  # silence on a bogus stamp would hide an alarm
    assert process(store, [ev()], now=NOW + timedelta(hours=1)) is False


def test_failed_send_does_not_record_dedup_and_does_not_raise(store, caplog):
    FakeSMTP.fail_send = True
    caplog.set_level(logging.INFO)
    assert process(store, [ev()]) is False
    assert store.get_meta("alert:sent:robots_changed") is None
    FakeSMTP.fail_send = False
    assert process(store, [ev()], now=NOW + timedelta(minutes=5)) is True


def test_smtp_failures_never_raise_and_never_log_credentials(store, caplog):
    caplog.set_level(logging.DEBUG)
    for flag in ("fail_connect", "fail_login", "fail_starttls", "fail_send"):
        setattr(FakeSMTP, flag, True)
        assert process(store, [ev()]) is False
        setattr(FakeSMTP, flag, False)
    text = "\n".join(r.getMessage() + str(r.args) for r in caplog.records)
    assert PASSWORD not in text and "mailer" not in text
    assert any(r.levelno >= logging.WARNING for r in caplog.records)


def test_unconfigured_skips_with_one_warning(store, caplog):
    caplog.set_level(logging.INFO)
    assert process(store, [ev(), ev("start_failed")], env={}) is False
    warns = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warns) == 1 and "SMEARGLE_SMTP" in warns[0].getMessage()
    assert FakeSMTP.instances == []


def test_unconfigured_without_events_is_silent(store, caplog):
    caplog.set_level(logging.INFO)
    assert process(store, [], env={}) is False
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_misconfigured_port_skips_and_warns(store, caplog):
    caplog.set_level(logging.INFO)
    assert process(store, [ev()], env={**ENV, "SMEARGLE_SMTP_PORT": "25"}) is False
    assert FakeSMTP.instances == []
    assert PASSWORD not in "\n".join(r.getMessage() for r in caplog.records)


def healthy(store, now=NOW):
    for src in status.source_names():
        store.set_meta(f"last_run:{src}", (now - timedelta(hours=1)).isoformat())
        store.set_meta(f"errors_last_run:{src}", "0")
        store.set_meta(status.SOURCE_FINISHED_PREFIX + src, (now - timedelta(hours=1)).isoformat())


def test_resolved_mail_once_when_source_is_ok_again(store):
    src = "guideline:marken"
    process(store, [ev("source_failed:guideline:marken", ERROR, src, "Abruf fehlgeschlagen")])
    assert len(mails()) == 1
    later = NOW + timedelta(hours=2)
    healthy(store, later)
    assert process(store, [], now=later) is True
    assert len(mails()) == 2
    m = mails()[1]
    assert "behoben" in m["Subject"].lower() or "wieder" in m["Subject"].lower()
    assert "guideline:marken" in m.get_body().get_content()
    assert process(store, [], now=later + timedelta(hours=1)) is False  # only once
    assert len(mails()) == 2


def test_no_resolved_mail_while_source_still_failing(store):
    src = "guideline:marken"
    process(store, [ev("source_failed:guideline:marken", ERROR, src, "x")])
    later = NOW + timedelta(hours=2)
    healthy(store, later)
    store.set_meta(f"errors_last_run:{src}", "2")
    assert process(store, [], now=later) is False
    healthy(store, later)
    assert process(store, [ev("source_failed:guideline:marken", ERROR, src, "x")], now=later) is False
    assert len(mails()) == 1


def test_resolved_for_crawler_wide_event_needs_unblocked(store):
    process(store, [ev()])
    later = NOW + timedelta(hours=2)
    healthy(store, later)
    store.set_meta(status.BLOCKED_KEY, "robots_changed")
    assert process(store, [], now=later) is False
    store.delete_meta(status.BLOCKED_KEY)
    assert process(store, [], now=later) is True
    assert len(mails()) == 2


def test_warning_events_do_not_open_a_resolved_mail(store):
    process(store, [ev("structure_drift:decision:Löschung", WARNING, "decision:Löschung", "x")])
    later = NOW + timedelta(hours=2)
    healthy(store, later)
    assert process(store, [], now=later) is False
    assert len(mails()) == 1


def test_resolved_mail_failure_keeps_it_pending(store):
    process(store, [ev("source_failed:guideline:marken", ERROR, "guideline:marken", "x")])
    later = NOW + timedelta(hours=2)
    healthy(store, later)
    FakeSMTP.fail_send = True
    assert process(store, [], now=later) is False
    FakeSMTP.fail_send = False
    assert process(store, [], now=later + timedelta(minutes=5)) is True


# ---- through the crawler ----------------------------------------------------------------------


def csettings(tmp_path):
    return Settings(data_dir=tmp_path, crawler_contact="x@example.org", key_file=tmp_path / "k")


class BlockedClient:
    def start(self):
        raise RobotsChanged("changed")


def test_run_once_sends_alert_mail_and_dedups(tmp_path, store, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    rep = crawler.run_once(csettings(tmp_path), store, BlockedClient())
    assert "robots_changed" in {e.key for e in rep.events}
    assert len(mails()) == 1
    crawler.run_once(csettings(tmp_path), store, BlockedClient())
    assert len(mails()) == 1


def test_run_once_unconfigured_does_not_crash_and_warns_once(tmp_path, store, caplog):
    caplog.set_level(logging.INFO)
    rep = crawler.run_once(csettings(tmp_path), store, BlockedClient())
    assert rep.errors
    warns = [r for r in caplog.records if "SMEARGLE_SMTP" in r.getMessage()]
    assert len(warns) == 1 and FakeSMTP.instances == []


def test_run_once_survives_alert_module_crash(tmp_path, store, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaputt")
    monkeypatch.setattr(alerts, "process", boom)
    rep = crawler.run_once(csettings(tmp_path), store, BlockedClient())
    assert rep.errors


def test_mail_never_contains_exception_texts_or_party_names(tmp_path, store, monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)

    def hook(client, st):
        raise RuntimeError("Muster AG gegen Beispiel GmbH")

    class C:
        def start(self):
            pass

        def get(self, url):
            return httpx.Response(404, content=b"")
    crawler.run_once(csettings(tmp_path), store, C(), widerspruch=hook)
    text = mails()[0].as_string() + mails()[0].get_body().get_content()
    assert "Muster" not in text and "Beispiel" not in text and "RuntimeError" in text


# ---- test mail --------------------------------------------------------------------------------


def test_test_mail_ok_returns_zero(capsys):
    assert alerts.send_test_mail(ENV) == 0
    [m] = mails()
    assert m["Subject"].startswith("[Smeargle]") and "test" in m["Subject"].lower()
    assert PASSWORD not in capsys.readouterr().out


def test_test_mail_unconfigured_returns_one(capsys):
    assert alerts.send_test_mail({}) == 1
    assert "SMEARGLE_SMTP" in capsys.readouterr().out


def test_test_mail_smtp_failure_returns_one_without_credentials(capsys):
    FakeSMTP.fail_login = True
    assert alerts.send_test_mail(ENV) == 1
    out = capsys.readouterr()
    assert PASSWORD not in out.out + out.err


def test_test_mail_port_25_returns_one():
    assert alerts.send_test_mail({**ENV, "SMEARGLE_SMTP_PORT": "25"}) == 1
    assert FakeSMTP.instances == []


def test_main_test_mail_exit_codes(monkeypatch):
    assert crawler.main(test_mail=True) == 1  # unconfigured
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    assert crawler.main(test_mail=True) == 0
    assert len(mails()) == 1


def test_alerts_module_makes_no_http_requests():
    import inspect
    src = inspect.getsource(alerts)
    assert "httpx" not in src and "requests" not in src and "ige.ch" not in src
