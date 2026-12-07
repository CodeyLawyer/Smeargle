# Test fixtures (real IGE documents)

Retrieved with `scripts/capture_fixtures.py` (only `PoliteClient`: robots.txt, 5 s gap, own User-Agent). Retrieval date for all fetched files: 05.12.2026. Not refetched unless `--force`.

| File | Source URL | Retrieved |
|---|---|---|
| loeschungsliste_de.html | https://www.ige.ch/de/etwas-schuetzen/marken/nach-der-eintragung/gebrauch-der-marke/loeschungsverfahren-wegen-nichtgebrauchs | 05.12.2026 |
| entscheid_de.pdf (Nr. 100041, 7 pages, German) | https://www.ige.ch/fileadmin/user_upload/schuetzen/marken/d/loeschungsverfahren/Entscheid_Loeschungsverfahren_Nr._100041.pdf | 05.12.2026 |
| entscheid_fr.pdf (Nr. 100002, 12.06.2018, 6 pages, French) | https://www.ige.ch/fileadmin/user_upload/schuetzen/marken/f/loeschungsverfahren/Loe_Entscheid_Nr._100002_12.06.2018_Franzoesisch.pdf | 05.12.2026 |
| entscheid_it.pdf (Nr. 102235, 07.10.2022, 6 pages, Italian) | https://www.ige.ch/fileadmin/user_upload/schuetzen/marken/i/loeschungsverfahren/Loe_Entscheid_Nr._102235_07.10.2022_Italienisch_.pdf | 05.12.2026 |
| richtlinien_marken_2026_auszug.pdf (first 5 pages only: title page and table of contents, trimmed with pypdf; full PDF not stored) | https://www.ige.ch/fileadmin/user_upload/schuetzen/marken/d/richtlinien_marken/Richtlinien_Marken_D_2026.pdf | 05.12.2026 |
| artificial_empty.pdf | ARTIFICIAL: generated locally (one blank page, no text layer), not an IGE document. Negative fixture for "no extractable text". | 05.12.2026 |

Notes:
- The three Löschung decision PDFs are **real decisions as published by the IGE and contain personal data** (names and addresses of parties and representatives). They are committed to the public GitHub repository (and therefore also in the CI test image; the public repository starts with a fresh history). This is listed on the legal gate (`docs/legal-gate.md`) for confirmation by Datenschutz/Recht. Do not republish. Whether this is permissible in a public repository is to be confirmed by the competent specialist unit (Fachstelle).
- The list HTML is the raw response; the decision PDFs are unmodified.
- Copyright/terms questions for decisions and guidelines are open (see design spec, section 12); fixtures are for internal tests only.

## Widerspruchsentscheide (ph.ige.ch), Task 16: synthetic only (the Löschung PDFs above are real)

Decisions of ph.ige.ch are not anonymised and contain personal data. The repository therefore contains **no real Widerspruch decision PDF and no real Widerspruch party names**:

| File | Content |
|---|---|
| widerspruch_trefferliste_de.html | Hand-built hit-list page (search form + 4 rows + paginator), modelled on the structure of the real JSF/PrimeFaces response. Marks are placeholders (MARKE-ALPHA, Marke Beta, ...), decision numbers 9001xx, link ids and hashes invented. |
| widerspruch_seite2.xml | Same for the paginator's partial response (2 rows, new ViewState). |
| (no file) | Decision PDFs for the tests are generated on the fly with `tests/pdfmaker.py` from synthetic German/French/Italian sentences (see `tests/test_ingest_widerspruch.py`). The empty-text case reuses `artificial_empty.pdf`. |

Live responses used to learn the structure (05.12.2026) were kept outside the repository.
