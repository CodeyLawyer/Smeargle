"""Capture a handful of real IGE documents as test fixtures.

Uses ONLY PoliteClient (robots.txt, 5 s gap, User-Agent, blocklist). Settings come
from the environment (CRAWLER_CONTACT is required). Existing files are not
refetched unless --force is given. Budget: robots.txt + at most 6 documents.

Usage: CRAWLER_CONTACT=<contact> python scripts/capture_fixtures.py [--force] [--step list|pdfs|all]
"""
from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path
from urllib.parse import urljoin

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from smeargle.config import Settings  # noqa: E402
from smeargle.fetch import PoliteClient  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
LIST_URL = (
    "https://www.ige.ch/de/etwas-schuetzen/marken/nach-der-eintragung/gebrauch-der-marke/"
    "loeschungsverfahren-wegen-nichtgebrauchs"
)
LIST_FILE = "loeschungsliste_de.html"
# Filled in after inspecting the list page (decision PDFs by language of the text).
TARGETS_FILE = Path(__file__).with_name("fixture_targets.txt")
EXCERPT_PAGES = 5


def should_fetch(path: Path, force: bool) -> bool:
    """Skip existing non-empty files unless forced."""
    return force or not path.exists() or path.stat().st_size == 0


def fetch_to(client: PoliteClient, url: str, path: Path, force: bool) -> bool:
    if not should_fetch(path, force):
        print(f"skip (exists): {path.name}")
        return False
    response = client.get(url)
    if response.status_code != 200:
        raise SystemExit(f"HTTP {response.status_code} for {url}; stopping")
    path.write_bytes(response.content)
    print(f"fetched {url} -> {path.name} ({len(response.content)} bytes)")
    return True


def trim_pdf(data: bytes, pages: int) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    for index in range(len(writer.pages) - 1, pages - 1, -1):
        del writer.pages[index]
    writer.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def make_empty_pdf() -> bytes:
    """Artificial negative fixture: one blank page, no text layer."""
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def read_targets() -> list[tuple[str, str]]:
    """Lines of 'filename<TAB>url'; '#' comments allowed."""
    targets: list[tuple[str, str]] = []
    for line in TARGETS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, url = line.split("\t", 1)
            targets.append((name, urljoin(LIST_URL, url)))
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="refetch existing files")
    parser.add_argument("--step", choices=("list", "pdfs", "all"), default="all")
    args = parser.parse_args(argv)

    settings = Settings.from_env(os.environ)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    client = PoliteClient(settings)
    client.start()
    if args.step in ("list", "all"):
        fetch_to(client, LIST_URL, FIXTURES / LIST_FILE, args.force)
    if args.step in ("pdfs", "all"):
        for name, url in read_targets():
            if name.startswith("richtlinien_marken_2026_auszug"):
                path = FIXTURES / name
                if not should_fetch(path, args.force):
                    print(f"skip (exists): {name}")
                    continue
                response = client.get(url)
                if response.status_code != 200:
                    raise SystemExit(f"HTTP {response.status_code} for {url}; stopping")
                path.write_bytes(trim_pdf(response.content, EXCERPT_PAGES))
                print(f"fetched {url} -> {name} (excerpt, {path.stat().st_size} bytes)")
            else:
                fetch_to(client, url, FIXTURES / name, args.force)
    empty = FIXTURES / "artificial_empty.pdf"
    if should_fetch(empty, args.force):
        empty.write_bytes(make_empty_pdf())
        print(f"generated (artificial, no network): {empty.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
