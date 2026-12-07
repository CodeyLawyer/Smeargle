"""Offline tests for scripts/capture_fixtures.py (no network)."""
from __future__ import annotations

import importlib.util
import io
from pathlib import Path

from pypdf import PdfReader

_SPEC = importlib.util.spec_from_file_location(
    "capture_fixtures", Path(__file__).resolve().parent.parent / "scripts" / "capture_fixtures.py"
)
cf = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cf)


def test_should_fetch_skips_existing_unless_forced(tmp_path):
    f = tmp_path / "a.pdf"
    assert cf.should_fetch(f, False)
    f.write_bytes(b"x")
    assert not cf.should_fetch(f, False)
    assert cf.should_fetch(f, True)
    f.write_bytes(b"")
    assert cf.should_fetch(f, False)


def test_empty_pdf_has_no_text():
    reader = PdfReader(io.BytesIO(cf.make_empty_pdf()))
    assert len(reader.pages) == 1
    assert (reader.pages[0].extract_text() or "").strip() == ""


def test_trim_pdf_keeps_first_pages():
    from pypdf import PdfWriter

    w = PdfWriter()
    for _ in range(4):
        w.add_blank_page(width=100, height=100)
    buf = io.BytesIO()
    w.write(buf)
    assert len(PdfReader(io.BytesIO(cf.trim_pdf(buf.getvalue(), 2))).pages) == 2
