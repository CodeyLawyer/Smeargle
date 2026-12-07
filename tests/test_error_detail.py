"""Error texts of a source run reach the log and the alert event (the first crawl ended with
'Lauf mit 1 Fehler(n)' and no way to see which error)."""
import logging

from smeargle import crawler
from smeargle.events import ERROR, WARNING
from smeargle.ingest import WIDERSPRUCH_SOURCE, IngestReport
from tests.test_fix_i2 import ListClient, run, store  # noqa: F401  (store is a fixture)

W = WIDERSPRUCH_SOURCE


def fatal_hook(errors):
    def hook(client, st):
        return IngestReport(errors=list(errors))
    return hook


def event(rep, key):
    return next(e for e in rep.events if e.key == key)


def test_digest_shows_first_errors_and_count():
    errs = [f"hit list de: boom {i}" for i in range(5)]
    d = crawler._digest(errs)
    assert "boom 0" in d and "boom 1" in d and "boom 2" not in d
    assert d.endswith("(+3 weitere)")
    assert crawler._digest(errs[:2]).endswith("boom 1")  # nothing hidden: no suffix


def test_digest_keeps_the_status_after_a_long_url():
    d = crawler._digest(["https://www.ige.ch/fileadmin/user_upload/schuetzen/designs/d/Designrichtlinien_Teile_1-3_DE.pdf: HTTP 404"])
    assert d.endswith("HTTP 404")


def test_digest_is_one_bounded_line():
    d = crawler._digest(["a\r\nb\x00c " + "x" * 500])
    assert "\n" not in d and "\r" not in d and "\x00" not in d
    assert len(d) < 220


def test_error_event_names_the_error(tmp_path, store):  # noqa: F811
    rep = run(tmp_path, store, ListClient(), hook=fatal_hook(["hit list fr: HTTP 503"]))
    e = event(rep, f"source_errors:{W}")
    assert e.level == ERROR and "hit list fr: HTTP 503" in e.message
    assert e.message.startswith("Lauf mit 1 Fehler(n) beendet")


def test_errors_are_logged_with_source(tmp_path, store, caplog):  # noqa: F811
    with caplog.at_level(logging.WARNING, logger="smeargle.crawler"):
        run(tmp_path, store, ListClient(), hook=fatal_hook(["hit list fr: HTTP 503", "https://x/1.pdf: HTTP 404"]))
    text = caplog.text
    assert W in text and "hit list fr: HTTP 503" in text and "https://x/1.pdf: HTTP 404" in text


def test_log_is_capped(tmp_path, store, caplog):  # noqa: F811
    errs = [f"https://x/{i}.pdf: HTTP 404" for i in range(40)]
    with caplog.at_level(logging.WARNING, logger="smeargle.crawler"):
        run(tmp_path, store, ListClient(), hook=fatal_hook(errs))
    shown = [r for r in caplog.records if r.getMessage().startswith(f"source {W}: ")]
    assert len(shown) == 11  # the first ten plus at most one summary line
    assert "30 further errors not logged" in caplog.text


def test_degraded_event_names_a_sample(tmp_path, store):  # noqa: F811
    rep = None
    for _ in range(crawler.DEGRADED_WARN_RUNS):
        def hook(client, st):
            return IngestReport(errors=["https://x/1.pdf: HTTP 404"], new=1, documents_only=True)
        rep = run(tmp_path, store, ListClient(), hook=hook)
    e = event(rep, f"degraded:{W}")
    assert e.level == WARNING and "https://x/1.pdf: HTTP 404" in e.message
