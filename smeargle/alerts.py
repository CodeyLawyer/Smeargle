"""E-mail alerts for the operator (stdlib smtplib only).

Transport: STARTTLS on 587 or implicit TLS on 465, certificate verification on, timeouts, no
login before the channel is encrypted; port 25 and every other port are refused. SMTP is a
different network path from the crawl (which only goes through PoliteClient): the only host
ever contacted here is the configured SMEARGLE_SMTP_HOST.

Policy: at most one mail per event key per 20 hours (meta `alert:sent:<key>`), one 'resolved'
mail when a previously alerted source is ok again (meta `alert:open:<source>`, error-level
events only). Nothing here may stop a crawl: `process` never raises. The password is never
logged; mail texts contain sources, keys and fixed phrases only (no decision texts, no party
names, no exception texts, no secrets).

Environment: SMEARGLE_SMTP_HOST, _PORT (587 default, or 465), _USER, _PASSWORD, _FROM,
_FROM_NAME, _TO (comma separated; falls back to CRAWLER_CONTACT if that is a mail address),
optional SMEARGLE_STATUS_URL (only printed in the mail as a hint).
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from smeargle import status
from smeargle.events import CRAWLER, DRIFT_PENDING_PREFIX, ERROR, Event

log = logging.getLogger("smeargle.alerts")

ALLOWED_PORTS = (465, 587)
TIMEOUT = 30.0
DEDUP_WINDOW = timedelta(hours=20)
DEGRADED_WINDOW = timedelta(days=7)  # `degraded:*` (single documents failing) at most weekly
SENT_PREFIX = "alert:sent:"
OPEN_PREFIX = "alert:open:"
SUBJECT_PREFIX = "[Smeargle]"
DOC_HINT = "deploy/DEPLOY.md, Abschnitt «Überwachung und Alarme»"

_ADDRESS = re.compile(r"^[^@\s<>,;:\"'()\[\]\\]+@[^@\s<>,;:\"'()\[\]\\]+\.[^@\s<>,;:\"'()\[\]\\]+$")
_ANGLE = re.compile(r"^[^<>]*<([^<>\s]+)>$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class AlertConfigError(Exception):
    """The mail settings are missing or unsafe. The text never contains values of secrets."""


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    sender: str
    recipients: tuple[str, ...]
    sender_name: str = "Smeargle"
    user: str | None = None
    password: str | None = None

    def __repr__(self) -> str:  # never print the password
        return (f"SmtpConfig(host={self.host!r}, port={self.port}, sender={self.sender!r}, "
                f"recipients={len(self.recipients)}, password=***)")


def _flat(text: str, limit: int = 200) -> str:
    """Header-safe single line: control characters (CR, LF, ...) become spaces, bounded."""
    out = " ".join(_CONTROL.sub(" ", text).split())
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def _address(raw: str, label: str) -> str:
    value = _CONTROL.sub("", raw).strip()  # CR/LF are removed, not turned into a new header
    m = _ANGLE.match(value)
    if m:
        value = m.group(1)
    if not _ADDRESS.match(value):
        raise AlertConfigError(f"{label} is not a plain mail address")
    return value


def config_from_env(env: Mapping[str, str]) -> SmtpConfig | None:
    """None if mail is not configured at all (no SMEARGLE_SMTP_HOST); AlertConfigError if it is
    configured badly (missing parts, port other than 587/465, unsafe addresses)."""

    def get(name: str) -> str:
        return (env.get(f"SMEARGLE_SMTP_{name}") or "").strip()

    host = _CONTROL.sub("", get("HOST"))
    if not host:
        return None
    sender_raw = get("FROM")
    to_raw = get("TO")
    if not to_raw:
        contact = (env.get("CRAWLER_CONTACT") or "").strip()
        if contact.lower().startswith("mailto:"):
            contact = contact[len("mailto:"):]
        if "@" in contact and not contact.lower().startswith(("http://", "https://")):
            to_raw = contact
    missing = [n for n, v in (("SMEARGLE_SMTP_FROM", sender_raw), ("SMEARGLE_SMTP_TO", to_raw)) if not v]
    if missing:
        raise AlertConfigError("missing: " + ", ".join(missing))
    user, password = get("USER") or None, env.get("SMEARGLE_SMTP_PASSWORD") or None
    if bool(user) != bool(password):
        raise AlertConfigError("SMEARGLE_SMTP_USER and SMEARGLE_SMTP_PASSWORD go together")
    port_text = get("PORT") or "587"
    if not port_text.isdigit() or int(port_text) not in ALLOWED_PORTS:
        raise AlertConfigError("SMEARGLE_SMTP_PORT must be 587 (STARTTLS) or 465 (TLS); port 25 is refused")
    recipients = tuple(
        _address(a, "SMEARGLE_SMTP_TO") for a in to_raw.split(",") if a.strip()
    )
    if not recipients:
        raise AlertConfigError("missing: SMEARGLE_SMTP_TO")
    return SmtpConfig(
        host=host, port=int(port_text), sender=_address(sender_raw, "SMEARGLE_SMTP_FROM"),
        recipients=recipients, sender_name=_flat(get("FROM_NAME") or "Smeargle", 60) or "Smeargle",
        user=user, password=password,
    )


def build_message(cfg: SmtpConfig, subject: str, body: str) -> EmailMessage:
    subject = _flat(subject)
    if not subject.startswith(SUBJECT_PREFIX):
        subject = f"{SUBJECT_PREFIX} {subject}"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg.sender_name, cfg.sender))
    msg["To"] = ", ".join(cfg.recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg.sender.rpartition("@")[2] or None)
    msg.set_content(body)
    return msg


def send_message(cfg: SmtpConfig, msg: EmailMessage, timeout: float = TIMEOUT) -> None:
    """Deliver one prepared message; raises smtplib/OS/SSL errors and AlertConfigError."""
    if cfg.port not in ALLOWED_PORTS:
        raise AlertConfigError("port must be 587 or 465")
    context = ssl.create_default_context()  # certificate and host name are verified
    if cfg.port == 465:
        connection = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=timeout, context=context)
    else:
        connection = smtplib.SMTP(cfg.host, cfg.port, timeout=timeout)
    with connection as server:
        if cfg.port != 465:
            server.starttls(context=context)  # raises if unsupported: never login in clear text
        if cfg.user and cfg.password:
            server.login(cfg.user, cfg.password)
        server.send_message(msg)


def _describe(exc: BaseException, cfg: SmtpConfig | None) -> str:
    """Error text for logs and console, without the password."""
    text = f"{type(exc).__name__}: {exc}"
    if cfg is not None and cfg.password:
        text = text.replace(cfg.password, "***")
    return text


# ---- texts ------------------------------------------------------------------------------------

_STEPS = (
    ("robots_changed", "robots.txt: Änderung von Hand lesen (Diff), danach "
                       "`docker compose exec crawler python -m smeargle.crawler --ack-robots`."),
    ("robots_unavailable", "robots.txt des IGE nicht abrufbar: Erreichbarkeit und mögliche Sperre "
                           "prüfen; der Crawler pausiert von selbst und versucht es später wieder."),
    ("structure_drift", "Seitenstruktur: die IGE-Seite im Browser ansehen und den Parser anpassen "
                        "(smeargle/parse_lists.py bzw. smeargle/ph_search.py)."),
    ("empty_list", "Leere Liste: die IGE-Seite im Browser ansehen; vermutlich Seitenaufbau oder "
                   "Adresse geändert, Parser bzw. URL anpassen."),
    ("guideline_fetch_failed", "Richtlinien-PDF: URL beim IGE prüfen (neue Ausgabe?) und "
                               "GUIDELINE_SOURCES in smeargle/ingest.py anpassen."),
    ("guideline_edition_changed", "Richtlinien-Ausgabe: neue Ausgabe beim IGE prüfen und "
                                  "GUIDELINE_SOURCES samt edition anpassen."),
    ("stale", "Veraltete Quelle: `docker compose logs --tail 200 crawler` prüfen."),
    ("source_failed", "Quelle fehlgeschlagen: `docker compose logs --tail 200 crawler` prüfen."),
    ("source_errors", "Fehler im Lauf: `docker compose logs --tail 200 crawler` prüfen."),
    ("run_aborted", "Lauf abgebrochen: `docker compose logs --tail 200 crawler` prüfen."),
    ("start_failed", "Start fehlgeschlagen: `docker compose logs --tail 200 crawler` prüfen."),
)


def _steps_for(keys: list[str]) -> list[str]:
    out: list[str] = []
    for prefix, text in _STEPS:
        if any(k == prefix or k.startswith(prefix + ":") for k in keys) and text not in out:
            out.append(text)
    return out


def _status_hint(env: Mapping[str, str]) -> str:
    url = _CONTROL.sub("", (env.get("SMEARGLE_STATUS_URL") or "").strip())
    if not url.lower().startswith(("https://", "http://")):
        url = "https://<Host des Servers>/status"
    return (f"Status ohne Schlüssel abrufbar: {url} (HTTP 200 = in Ordnung, 503 = Alarm; "
            "nur Zustände, keine Texte).")


def _sources_block(result: dict) -> list[str]:
    return [f"- {name}: {v['state']}" for name, v in result["sources"].items()]


def render_alert(events: list[Event], result: dict, env: Mapping[str, str]) -> tuple[str, str]:
    errors = sum(1 for e in events if e.level == ERROR)
    sources = sorted({e.source for e in events})
    subject = (f"Alarm: {len(events)} Ereignis(se)"
               f"{f', {errors} Fehler' if errors else ''} ({', '.join(sources)})")
    lines = ["Der Smeargle-Crawler meldet folgende Ereignisse:", ""]
    for e in events:
        level = "FEHLER" if e.level == ERROR else "WARNUNG"
        lines.append(f"- [{level}] {e.source} ({e.key}): {_flat(e.message, 500)}")
    lines += ["", "Stand der Quellen:", *_sources_block(result), "", _status_hint(env), "",
              f"Was zu tun ist: siehe {DOC_HINT}.", "Erste Schritte:"]
    steps = _steps_for([e.key for e in events]) or ["Logs des Crawlers prüfen."]
    lines += [f"- {s}" for s in steps]
    lines += ["", "-- ", "Automatisch erzeugt von Smeargle. Pro Ereignis höchstens eine Mail "
              "alle 20 Stunden. Keine Entscheidtexte, keine Zugangsdaten in dieser Mail."]
    return subject, "\n".join(lines) + "\n"


def render_resolved(sources: list[str], result: dict, env: Mapping[str, str]) -> tuple[str, str]:
    lines = ["Folgende Quellen bzw. Zustände sind wieder in Ordnung (Problem behoben):", ""]
    lines += [f"- {s}" for s in sources]
    lines += ["", "Stand der Quellen:", *_sources_block(result), "", _status_hint(env), "",
              "-- ", "Automatisch erzeugt von Smeargle. Diese Meldung kommt einmalig."]
    return f"Entwarnung: {', '.join(sources)} wieder in Ordnung", "\n".join(lines) + "\n"


# ---- policy -----------------------------------------------------------------------------------


_ts = status.parse_ts  # one ISO parser for the whole package


def _source_alerted(store, source: str, now: datetime) -> bool:
    stamp = _ts(store.get_meta(OPEN_PREFIX + source))
    return stamp is not None and stamp <= now and now - stamp < DEDUP_WINDOW


def _recently_sent(store, key: str, now: datetime) -> bool:
    sent = _ts(store.get_meta(SENT_PREFIX + key))
    # a time stamp in the future (clock set back) is not trusted: better one mail too many
    window = DEGRADED_WINDOW if key.startswith("degraded:") else DEDUP_WINDOW
    return sent is not None and sent <= now and now - sent < window


def process(store, events: list[Event], *, env: Mapping[str, str], now: datetime | None = None,
            stale_days: float = status.STALE_DAYS_DEFAULT) -> bool:
    """Send what is due after a run: an alert mail for events not mailed within 20 h, and one
    resolved mail for sources that are ok again. True if at least one mail went out. Never raises."""
    try:
        return _process(store, events, env, now or datetime.now(timezone.utc), stale_days)
    except Exception as exc:  # noqa: BLE001 - monitoring must never break the crawler
        log.error("alert processing failed: %s", type(exc).__name__)
        return False


def _process(store, events, env, now, stale_days) -> bool:
    open_sources = store.meta_with_prefix(OPEN_PREFIX)
    if not events and not open_sources:
        return False
    try:
        cfg = config_from_env(env)
    except AlertConfigError as exc:
        log.warning("alert mail skipped, mail settings unusable: %s", exc)
        return False
    if cfg is None:
        log.warning("alert mail skipped: SMEARGLE_SMTP_HOST, _FROM and _TO are not configured "
                    "(%d event(s), %d open alert(s))", len(events), len(open_sources))
        return False
    result = status.compute(store, now, stale_days)
    sent_any = False

    # per key at most once per window; error events also per source, so that alternating keys
    # of one outage (source_failed, empty_list, source_errors) do not mail again within 20 h
    due = [
        e for e in events
        if not _recently_sent(store, e.key, now)
        and not (e.level == ERROR and _source_alerted(store, e.source, now))
    ]
    for e in events:  # drift already mailed within the window counts as delivered
        if e not in due and e.key.startswith("structure_drift:"):
            store.delete_meta(DRIFT_PENDING_PREFIX + e.source)
    if due:
        subject, body = render_alert(due, result, env)
        if _deliver(cfg, subject, body):
            sent_any = True
            for e in due:
                store.set_meta(SENT_PREFIX + e.key, now.isoformat())
                if e.key.startswith("structure_drift:"):
                    store.delete_meta(DRIFT_PENDING_PREFIX + e.source)  # delivered
                if e.level == ERROR:
                    store.set_meta(OPEN_PREFIX + e.source, now.isoformat())

    current = {e.source for e in events}
    resolved = []
    for src in sorted(open_sources):
        if src in current:
            continue
        if src == CRAWLER:
            healthy = not status.robots_blocked(store)
        else:
            healthy = result["sources"].get(src, {}).get("state") == "ok"
        if healthy:
            resolved.append(src)
    if resolved:
        subject, body = render_resolved(resolved, result, env)
        if _deliver(cfg, subject, body):
            sent_any = True
            for src in resolved:
                store.delete_meta(OPEN_PREFIX + src)
    return sent_any


def _deliver(cfg: SmtpConfig, subject: str, body: str) -> bool:
    try:
        send_message(cfg, build_message(cfg, subject, body))
    except (smtplib.SMTPException, OSError, ssl.SSLError, AlertConfigError) as exc:
        log.error("alert mail not sent: %s", _describe(exc, cfg))
        return False
    log.info("alert mail sent: %s", _flat(subject, 120))
    return True


def send_test_mail(env: Mapping[str, str], out=print) -> int:
    """`python -m smeargle.crawler --test-mail`: exit code 0 sent, 1 not configured or failed."""
    try:
        cfg = config_from_env(env)
    except AlertConfigError as exc:
        out(f"test mail not sent: {exc}")
        return 1
    if cfg is None:
        out("test mail not sent: SMEARGLE_SMTP_HOST, _FROM and _TO are not configured")
        return 1
    body = ("Dies ist eine Testmail des Smeargle-Crawlers. Wenn sie ankommt, funktionieren die "
            f"Alarmmails.\n\nWas bei einem Alarm zu tun ist: siehe {DOC_HINT}.\n")
    try:
        send_message(cfg, build_message(cfg, "Testmail", body))
    except (smtplib.SMTPException, OSError, ssl.SSLError, AlertConfigError) as exc:
        out(f"test mail not sent: {_describe(exc, cfg)}")
        return 1
    out(f"test mail sent to {len(cfg.recipients)} recipient(s)")
    return 0
