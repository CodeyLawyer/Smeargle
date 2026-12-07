"""ONE-OFF SPIKE (Task 6b, 05.12.2026): kept as a record of how ph.ige.ch was explored. Not part of
the product, not copied into the image, do not reuse for crawling (the crawler is
smeargle.crawler). Uses only PoliteClient; the contact comes from the environment
(CRAWLER_CONTACT), nothing is hard-coded.

Spike helper for ph.ige.ch (Task 6b).

Usage:
  python scripts/spike_ph.py form OUT.html
  python scripts/spike_ph.py get OUT.bin URL
      (fresh client, no session: fetches one URL that a result page itself links)
  python scripts/spike_ph.py post OUT.html key=value [key=value ...]
      (GETs the form first for session + ViewState, then sends ONE POST with the given
       fields plus javax.faces.ViewState; values are taken as typed)
"""
from __future__ import annotations

import os
import re
import sys
from html import unescape
from pathlib import Path

from smeargle.config import Settings
from smeargle.fetch import PoliteClient

HOME = "https://ph.ige.ch/"
ACTION = "https://ph.ige.ch/ph/index.xhtml"


def _viewstate(html: str) -> str:
    m = re.search(r'name="javax\.faces\.ViewState"[^>]*value="([^"]*)"', html)
    if not m:
        raise SystemExit("no ViewState found")
    return unescape(m.group(1))


def main(argv: list[str]) -> None:
    mode, out = argv[0], Path(argv[1])
    client = PoliteClient(Settings.from_env(os.environ), allow_missing_robots={"ph.ige.ch"})
    client.start()
    if mode == "get":
        resp = client.get(argv[2])
        print("GET", resp.status_code, len(resp.content), resp.headers.get("content-type"),
              resp.headers.get("content-disposition"))
        out.write_bytes(resp.content)
        return
    page = client.get(HOME)
    print("GET", page.status_code, len(page.content))
    if mode == "form":
        out.write_bytes(page.content)
        return
    data = {"javax.faces.ViewState": _viewstate(page.text)}
    for pair in argv[2:]:
        k, _, v = pair.partition("=")
        data[k] = v
    resp = client.post(ACTION, data)
    print("POST", resp.status_code, len(resp.content), resp.headers.get("content-type"))
    out.write_bytes(resp.content)


if __name__ == "__main__":
    main(sys.argv[1:])
