# Smeargle (IGE-MCP) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ein read-only MCP-Server, der IGE-Marken-Entscheide (Löschung, Widerspruch) und IGE-Richtlinien (Marken, Patente, Designs) in DE/FR/IT per Volltext durchsuchbar macht, mit wöchentlichem, höflichem Crawler und Key pro Nutzer.

**Architecture:** Zwei Container aus einem Image-Paket: `server` (MCP über Streamable HTTP, liest) und `crawler` (wöchentlicher Lauf, schreibt), geteiltes Volume mit einer SQLite-Datei (FTS5 über Abschnitte, Rohtext und Versionen bleiben erhalten). Vorbild: ein bestehendes MCP-Projekt mit SQLite-Volltext und Crawler-Container; Betriebskonventionen: Host-Betriebsdokumentation.

**Tech Stack (Annahme, Builder darf begründet abweichen):** Python 3.12, `mcp` (offizielles Python-SDK, Streamable HTTP), `httpx`, `beautifulsoup4`, `pypdf`, `langdetect` oder gleichwertig, SQLite FTS5, `pytest`, Docker.

**Spec:** `docs/superpowers/specs/2026-12-05-smeargle-ige-mcp-design.md` (freigegeben 05.12.2026). Referenzen: Host-Betriebsdokumentation und ein bestehendes MCP-Projekt (`server.py`, `crawler.py`, `store.py`); dessen `.env`-Dateien nicht lesen.

## Global Constraints

- Crawler: `Crawl-delay: 5` s zwischen Abrufen, **im Code erzwungen**; eigener User-Agent mit Kontakt aus Env `CRAWLER_CONTACT`; robots.txt von `www.ige.ch` vor jedem Lauf lesen; gesperrt: `/datensatzsammlung`, `*my-ip-search/`, `*tx_indexedsearch*`, `/index.php?eID=*`, `/fileadmin/user_upload/no-index/`, `/fileadmin/_migrated/{content_uploads,media,pics,RTE}`; bei unklaren Bedingungen anhalten und den Betreiber fragen.
- Alle Tools nur lesend. Keine Embeddings in v1. Texte unverändert speichern (keine Maskierung); einzelne Dokumente per ID ausblendbar (`hidden`).
- Keine Zugangsdaten in Code, Prompts, Compose-Dateien oder Git; Secrets nur über Env bzw. Env-Dateien (`chmod 600`). Keys nur als Hash auf dem Server. Logs: Key-ID und Tool-Name, **nie Suchtexte**.
- Unit-Tests: **keine Netzaufrufe**; Fixtures stammen aus echten IGE-Dokumenten (wenige, klein). Das Repo bleibt **privat**, bis die Rechtsprüfung (Spec 12.1) vorliegt.
- Jeder Treffer trägt Quelle, Original-Link, Sprache und den Hinweis «kein Rechtsrat, Original prüfen».
- Konventionen des Edge-Hosts: Netz `edge`, keine Ports, `mem_limit`/`cpus` (Richtwerte Server 256m/0.5, Crawler 768m/0.5, Plattenbudget 2 GB, nicht strikt), `read_only`, `cap_drop ALL`, `no-new-privileges`, nicht-root, `GET /health`, `name:` explizit, Images in CI bauen.
- Commits enden mit `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.

## Review Focus

Eingaben, die das Spec nicht ausdrücklich nennt und die im Betrieb am ehesten stören; jede Zeile hat einen Test in der genannten Task.

1. Suchtext mit FTS-Sonderzeichen, Anführungszeichen, leer, sehr lang → kein Fehler, leere oder sinnvolle Treffer (Task 3, 11).
2. `get_decision` mit `offset` hinter dem Ende, negativem `offset`, riesigem `max_chars` → begrenzte, klare Antwort (Task 11).
3. Ausgeblendetes Dokument taucht in keinem Tool auf (Suche, Liste, `resolve_citation`, `get`, `list_updates`, Zähler) (Task 3, 11, 12).
4. Gescanntes PDF ohne Textlayer → als `no_text` erfasst, nicht leer indexiert, im `sources_overview` gezählt (Task 8, 9).
5. robots.txt nicht erreichbar, 5xx, oder Regeln geändert → Crawler holt nichts und meldet Fehler (Task 4, 15). Akzente (é, ä, ç) und Gross-/Kleinschreibung in der Suche (Task 3). Fehlender, falscher oder gesperrter Key (Task 13).

---

## Datei-Struktur

```
pyproject.toml, Dockerfile, compose.yaml, .env.example, .gitignore
smeargle/config.py        Settings aus Env
smeargle/models.py        Document, Section, Hit, ListEntry (dataclasses)
smeargle/store.py         SQLite + FTS5, Versionen, hidden
smeargle/fetch.py         PoliteClient (robots, Delay, UA)
smeargle/parse_lists.py   IGE-Listenseiten -> ListEntry
smeargle/extract.py       PDF-Text, Spracherkennung, Abschnitte
smeargle/ingest.py        Pipelines (Löschung, Richtlinien, später Widerspruch)
smeargle/queries.py       reine Funktionen hinter den Tools
smeargle/auth.py          KeyStore, Rate-Limit
smeargle/server.py        MCP-Server, /health
smeargle/crawler.py       wöchentlicher Lauf
scripts/                  capture_fixtures.py, keys.py
tests/ (+ tests/fixtures/)  docs/ (spikes, acceptance, legal-gate)  deploy/
```

---

### Task 1: Repo-Gerüst, Config, Secret-Wächter

**Files:** Create `pyproject.toml`, `.gitignore`, `.env.example`, `smeargle/__init__.py`, `smeargle/config.py`, `tests/test_config.py`, `tests/test_no_secrets.py`, `.github/workflows/ci.yml`.

**Interfaces:**
- Produces: `Settings` (frozen dataclass: `data_dir: Path`, `crawler_contact: str`, `crawl_delay_seconds: float = 5.0`, `key_file: Path`, `public_url: str|None`, `allowed_hosts: list[str]`, `rate_limit_per_minute: int = 60`) und `Settings.from_env(env: Mapping[str,str]) -> Settings`.

- [ ] **Step 1:** `git init`, `.gitignore` (`.env`, `*.db`, `data/`, `.venv/`), `pyproject.toml` mit Abhängigkeiten.
- [ ] **Step 2: Tests schreiben.** `test_from_env_defaults` (`crawl_delay_seconds == 5.0`), `test_missing_crawler_contact_raises` (`ValueError` mit Text `CRAWLER_CONTACT`), `test_crawl_delay_below_five_rejected` (`CRAWL_DELAY_SECONDS=2` → `ValueError`), `test_no_secrets_in_repo` (durchsucht getrackte Textdateien nach `api_key\s*=\s*['"][A-Za-z0-9_-]{16,}`, `.env` darf nicht getrackt sein).
- [ ] **Step 3:** Ausführen, FAIL erwartet (`pytest -q`).
- [ ] **Step 4:** `Settings.from_env` in `smeargle/config.py` implementieren; CI-Workflow führt `pytest` aus.
- [ ] **Step 5:** `pytest -q` PASS; Commit `chore: scaffold, settings, secret guard`.

### Task 2: Datenmodell und Store-Schema

**Files:** Create `smeargle/models.py`, `smeargle/store.py`, `tests/test_store_schema.py`.

**Interfaces:**
- Produces (`models.py`): `Document(id:str, kind:Literal["decision","guideline"], type:str|None, area:str|None, language:str, title:str, date:str|None, source_url:str, rechtskraft:str|None, status:Literal["ok","no_text"]="ok")`; `Section(doc_id:str, ordinal:int, kind:str, heading:str|None, text:str)` mit `Section.id -> f"{doc_id}#{ordinal}"`; `Hit(section_id, doc_id, title, language, snippet, source_url, score:float)`.
- Produces (`store.py`): `Store(path: Path | ":memory:")`, `Store.upsert_document(doc, sections, raw_text:str) -> Literal["new","changed","unchanged"]` (Inhalts-Hash über `raw_text`; bei `changed` wird die alte Version in `document_versions` aufbewahrt und `version` erhöht).

- [ ] **Step 1: Tests.** `test_upsert_new_then_unchanged` (zweiter Aufruf mit gleichem Text → `"unchanged"`), `test_upsert_changed_keeps_old_version` (Tabelle `document_versions` hat 1 Zeile, `version == 2`), `test_raw_text_is_kept` (Rohtext abrufbar), `test_schema_is_idempotent` (zweimal `Store(path)` öffnen).
- [ ] **Step 2:** FAIL. **Step 3:** Implementieren: Tabellen `documents`, `sections` (+ FTS5 `sections_fts` mit `tokenize='unicode61 remove_diacritics 2'`), `document_versions`, `meta`. **Step 4:** PASS. **Step 5:** Commit.

### Task 3: Suche im Store, `hidden`, Zähler

**Files:** Modify `smeargle/store.py`; Test `tests/test_store_search.py`.

**Interfaces:**
- Produces: `Store.search(query:str, *, kinds:list[str]|None=None, language:str|None=None, type:str|None=None, area:str|None=None, year_from:int|None=None, year_to:int|None=None, limit:int=10) -> list[Hit]`; `Store.set_hidden(doc_id:str, hidden:bool) -> None`; `Store.source_counts() -> dict[str,int]` (Schlüssel `decision:loeschung`, `decision:widerspruch`, `guideline:marken` …, `no_text`); `Store.updates_since(date:str) -> list[Document]`.
- Alle Lesemethoden schliessen `hidden` aus.

- [ ] **Step 1: Tests.** `test_search_finds_accent_insensitive` (Suche `gleichartigkeit` und `Décision`/`decision` findet «Décision»), `test_search_filters_language_and_type`, `test_search_sanitizes_fts_syntax` (Eingaben `'"'`, `'AND OR'`, `'*'`, `''`, 5000 Zeichen → keine Exception), `test_hidden_excluded_everywhere` (Suche, `source_counts`, `updates_since`), `test_limit_is_capped` (`limit=10_000` ergibt höchstens 50), `test_language_unknown_not_excluded_by_filter` (Spec 10a).
- [ ] **Step 2:** FAIL. **Step 3:** Query vor FTS in Phrasen-Tokens umwandeln (nur Wörter, jeweils in Anführungszeichen, mit `OR` oder `AND` nach Entscheid des Implementers, im Test belegt). **Step 4:** PASS. **Step 5:** Commit.

### Task 4: Höflicher HTTP-Client

**Files:** Create `smeargle/fetch.py`, `tests/test_fetch.py`.

**Interfaces:**
- Consumes: `Settings`.
- Produces: `PoliteClient(settings, *, transport=None, sleep=time.sleep, clock=time.monotonic)`; `.start() -> None` (lädt und prüft `robots.txt`, speichert deren Hash); `.get(url:str) -> httpx.Response`; Exceptions `RobotsUnavailable`, `RobotsDisallowed(url)`, `RobotsChanged`.

- [ ] **Step 1: Tests (httpx `MockTransport`, kein Netz).** `test_user_agent_contains_contact`, `test_enforces_five_second_gap` (zwei `get` → injizierter `sleep` wird mit ≥ 5 − Abstand aufgerufen), `test_disallowed_path_raises_without_request` (`/datensatzsammlung`, `/de/x/my-ip-search/`, `/index.php?eID=x`, `/fileadmin/user_upload/no-index/a.pdf`), `test_robots_5xx_or_error_raises_unavailable`, `test_robots_404_allows_only_with_explicit_flag` (Standard: Fehler nur für `www.ige.ch`; für `ph.ige.ch` mit `allow_missing_robots=True`, weil dort 404 gemessen wurde), `test_robots_change_mid_run_raises` (zweiter Abruf von robots mit anderem Hash).
- [ ] **Step 2:** FAIL. **Step 3:** Implementieren mit `urllib.robotparser` plus eigener Regel-Liste aus Global Constraints (beides muss erlauben). **Step 4:** PASS. **Step 5:** Commit.

### Task 5: Fixtures aus echten Dokumenten erfassen

**Files:** Create `scripts/capture_fixtures.py`, `tests/fixtures/` (HTML der Löschungsliste DE, je 1 Entscheid-PDF DE/FR/IT, 1 Auszug einer Richtlinie), `tests/fixtures/README.md` (Herkunft, Abrufdatum).

- [ ] **Step 1:** Skript nutzt ausschliesslich `PoliteClient` (Task 4) und holt nur: die DE-Listenseite `…/loeschungsverfahren-wegen-nichtgebrauchs`, je einen kleinen Entscheid pro Sprache (aus der Liste gewählt), den Anfang der Marken-Richtlinie 2026. Maximal etwa 6 Abrufe.
- [ ] **Step 2:** Ausführen mit `CRAWLER_CONTACT` aus der Umgebung des Betreibers; Ergebnis prüfen (Dateien vorhanden, PDFs mit Text). Gescanntes oder leeres PDF als Negativ-Fixture, falls eines gefunden wird; sonst eines künstlich erzeugen und als solches kennzeichnen.
- [ ] **Step 3:** Commit (`test: add real-document fixtures`). Das Repo bleibt privat.

### Task 6: Spike Widerspruchsentscheide `ph.ige.ch` (stoppt bei Unklarheit)

**Files:** Create `docs/spikes/ph-ige-access.md`.

- [ ] **Step 1:** Mit `PoliteClient(allow_missing_robots=True)` klären, ohne Massen-Abruf (höchstens etwa 15 Seiten): Gibt es Detailseiten mit stabilen URLs? Direkte Entscheid-Dokumente (HTML/PDF)? Ist die Suche ein Formular/POST oder gibt es einen Export? Volumen (Anzahl seit 2008), Sprachfilter, Hinweise zur Nutzung, Rechtskraft-Angaben.
- [ ] **Step 2:** Ergebnis im Dokument festhalten, mit Beispiel-URLs und Rückfrage-Liste. **Gate:** Ist der Zugriff nicht eindeutig zulässig oder nur über undokumentierte interne Endpunkte möglich, hier **anhalten und den Betreiber fragen**; Tasks 7 bis 14 laufen weiter, Task 16 entfällt dann.
- [ ] **Step 3:** Commit.

### Task 7: Parser Löschungsliste

**Files:** Create `smeargle/parse_lists.py`; Test `tests/test_parse_lists.py`.

**Interfaces:**
- Produces: `ListEntry(number:str, date:str|None, language_label:str|None, url:str, rechtskraft:str|None)`; `parse_loeschung_list(html:str, base_url:str) -> list[ListEntry]`; `dedupe_entries(entries) -> list[ListEntry]` (gleiche `number`: jüngstes Datum gewinnt, Spec 10a).

- [ ] **Step 1: Tests gegen das Fixture.** `test_parses_known_entries` (Nummer, Datum, absolute URL für mindestens 3 reale Einträge aus dem Fixture), `test_language_label_from_link_text` («Deutsch»/«Français»/«Italiano»), `test_rechtskraft_marker_detected` («noch nicht rechtskräftig» → `"nicht_rechtskraeftig"`, sonst `None`), `test_dedupe_keeps_latest_date` (synthetische zwei Einträge Nr. 104712), `test_empty_or_garbage_html_returns_empty`.
- [ ] **Step 2–5:** FAIL, implementieren (`beautifulsoup4`), PASS, Commit.

### Task 8: PDF-Text, Sprache, Abschnitte

**Files:** Create `smeargle/extract.py`; Test `tests/test_extract.py`.

**Interfaces:**
- Produces: `extract_pdf_text(data:bytes) -> str` (leer, wenn kein Textlayer), `detect_language(text:str) -> Literal["de","fr","it","unknown"]`, `split_decision(text:str, language:str) -> list[Section]` mit `kind` aus `sachverhalt|erwaegungen|dispositiv|other` (Überschriften je Sprache, z. B. «Erwägungen», «Considérants/En droit», «Considerandi»), `split_guideline(text:str) -> list[Section]` (nach nummerierten Überschriften).

- [ ] **Step 1: Tests.** `test_extract_text_from_fixture_pdfs` (nicht leer, enthält ein bekanntes Wort pro Fixture), `test_no_text_pdf_returns_empty`, `test_detect_language_on_fixtures` (de/fr/it), `test_detect_language_short_or_empty_is_unknown`, `test_split_decision_finds_dispositiv_in_each_language`, `test_split_decision_without_headings_returns_single_other_section` (kein Verlust: Summe der Abschnittstexte enthält den ganzen Text), `test_split_guideline_keeps_heading_text`.
- [ ] **Step 2–5:** FAIL, implementieren (`pypdf`), PASS, Commit.

### Task 9: Ingest Löschungsentscheide

**Files:** Create `smeargle/ingest.py`; Test `tests/test_ingest_loeschung.py`.

**Interfaces:**
- Consumes: `PoliteClient.get`, `parse_loeschung_list`, `dedupe_entries`, `extract_*`, `Store.upsert_document`.
- Produces: `ingest_loeschung(client, store, *, list_url:str, max_new:int|None=None) -> IngestReport` (`IngestReport(new:int, changed:int, unchanged:int, no_text:int, errors:list[str])`). Dokument-ID `loeschung-<number>`; PDF-Abruf nur für neue oder geänderte Einträge (geänderte Rechtskraft zählt als `changed`); die erste Ingestion setzt die Baseline (`meta`-Eintrag, damit `list_updates` sie nicht als News zeigt).

- [ ] **Step 1: Tests mit gefaktem Client** (liefert Fixture-HTML und -PDFs, zählt Aufrufe). `test_first_run_creates_documents_and_baseline`, `test_second_run_fetches_no_pdfs`, `test_status_change_marks_changed`, `test_scanned_pdf_recorded_no_text_not_indexed`, `test_one_failing_pdf_does_not_abort_run` (Fehler in `errors`, Rest läuft), `test_language_from_text_overrides_folder`.
- [ ] **Step 2–5:** FAIL, implementieren, PASS, Commit.

### Task 10: Ingest Richtlinien

**Files:** Modify `smeargle/ingest.py`; Test `tests/test_ingest_guidelines.py`.

**Interfaces:**
- Produces: `GUIDELINE_SOURCES` (Liste mit `area`, `url`, `language="de"`, aus Spec 3) und `ingest_guidelines(client, store) -> IngestReport`. Neue Version nur bei geändertem Text (Hash); ID `richtlinie-<area>-<n>`; ohne Textlayer `status="no_text"`.

- [ ] **Step 1: Tests.** `test_guideline_sections_have_area_and_language`, `test_unchanged_guideline_not_new_version`, `test_changed_guideline_keeps_old_version`, `test_pdf_without_textlayer_is_flagged`.
- [ ] **Step 2–5:** wie oben. Commit.

### Task 11: Abfragefunktionen für Entscheide

**Files:** Create `smeargle/queries.py`; Test `tests/test_queries_decisions.py`.

**Interfaces:**
- Produces: `search_decisions(store, query, language=None, type=None, year_from=None, year_to=None, limit=10) -> dict`, `get_decision(store, id, offset=0, max_chars=8000) -> dict` (Felder: `id, title, language, date, rechtskraft, source_url, text, offset, next_offset, total_chars, notice`), `list_decisions(store, type=None, year=None, language=None, query=None, limit=50) -> dict`, `resolve_citation(store, text) -> dict` (erkennt «Entscheid Nr. 104712», «Décision n° …», «Decisione n° …»; sonst `{"matches": []}`). Jede Antwort enthält `notice` mit dem Hinweis aus den Global Constraints.

- [ ] **Step 1: Tests.** `test_search_returns_snippet_source_and_notice`, `test_get_decision_pages_through_text` (Zusammensetzen der Seiten ergibt den Volltext), `test_get_decision_offset_beyond_end_returns_empty_page`, `test_get_decision_negative_offset_or_zero_max_chars_clamped`, `test_get_unknown_id_returns_not_found_not_exception`, `test_resolve_citation_three_languages`, `test_resolve_citation_unknown_returns_empty`, `test_hidden_decision_invisible_in_all_four`.
- [ ] **Step 2–5:** FAIL, implementieren, PASS, Commit.

### Task 12: Richtlinien-Abfragen, Updates, Quellenübersicht

**Files:** Modify `smeargle/queries.py`; Test `tests/test_queries_other.py`.

**Interfaces:**
- Produces: `search_guidelines(store, query, area, language=None, limit=10) -> dict`, `get_guideline_section(store, id, offset=0, max_chars=8000) -> dict` (mit `version`), `list_updates(store, since=None, limit=50) -> dict` (Baseline zählt nicht), `sources_overview(store) -> dict` (Quellen, Anzahl, `no_text`, Stand des letzten Laufs, Hinweis falls `widerspruch` leer).

- [ ] **Step 1: Tests.** `test_search_guidelines_filters_area`, `test_guideline_section_reports_version`, `test_list_updates_excludes_baseline_includes_status_change`, `test_sources_overview_counts_and_notes_empty_widerspruch`, `test_hidden_guideline_not_listed`.
- [ ] **Step 2–5:** wie oben. Commit.

### Task 13: Keys, Rate-Limit, Log ohne Suchtexte

**Files:** Create `smeargle/auth.py`, `scripts/keys.py`; Test `tests/test_auth.py`.

**Interfaces:**
- Produces: `KeyStore(path:Path)` mit `create(user:str) -> str` (Klartext einmalig, ≥ 32 Byte Zufall), `verify(key:str|None) -> str|None` (User oder `None`, konstante Zeit), `revoke(user:str) -> None`, `list_users() -> list[str]`; `RateLimiter(per_minute:int, clock=time.monotonic)` mit `allow(user:str) -> bool`; `log_call(logger, user:str, tool:str) -> None`. CLI `scripts/keys.py create|revoke|list`.

- [ ] **Step 1: Tests.** `test_created_key_verifies_and_file_holds_only_hash` (Klartext steht nirgends in der Datei), `test_none_empty_malformed_key_rejected`, `test_revoked_key_rejected`, `test_rate_limiter_blocks_after_limit_and_recovers`, `test_log_has_user_and_tool_never_arguments`, `test_key_file_created_with_mode_600` (auf POSIX; unter Windows übersprungen).
- [ ] **Step 2–5:** wie oben. Commit.

### Task 14: MCP-Server

**Files:** Create `smeargle/server.py`; Test `tests/test_server.py`.

**Interfaces:**
- Consumes: `queries.*`, `KeyStore`, `RateLimiter`, `Settings`.
- Produces: `create_app(settings, store, keystore) -> ASGI-App` mit MCP-Endpunkt `/mcp` (Header `x-api-key`), `GET /health` (200 JSON `{"status":"ok","documents":n}`, prüft Zugriff auf die DB, ohne Auth, 503 sonst), Seite `/` mit Hinweis (Betreiber Privatperson, kein Rechtsrat, Quellen). Acht Tools genau nach Spec 8 mit Beschreibungen, die den Agenten anweisen, in DE, FR und IT zu suchen und Synonyme zu versuchen.

- [ ] **Step 1: Tests (In-Process-Client, keine Netzaufrufe).** `test_tools_list_has_exactly_the_eight_read_only_tools`, `test_missing_or_bad_key_is_401`, `test_valid_key_search_returns_hit`, `test_rate_limit_returns_429`, `test_health_without_key_ok_and_503_when_db_unavailable`, `test_wrong_host_header_rejected` (`ALLOWED_HOSTS`), `test_tool_descriptions_mention_languages_and_notice`.
- [ ] **Step 2–5:** wie oben. Commit.

### Task 15: Crawler-Lauf

**Files:** Create `smeargle/crawler.py`; Test `tests/test_crawler.py`.

**Interfaces:**
- Produces: `run_once(settings, store, client) -> IngestReport` (ruft `client.start()`, dann `ingest_loeschung`, `ingest_guidelines`, bei freigegebenem Spike `ingest_widerspruch`), `main(loop:bool)` (Loop: ein Lauf pro 7 Tage, Zustand in `meta`, Neustart-sicher), schreibt Lauf-Ergebnis in `meta` für `sources_overview`.

- [ ] **Step 1: Tests (Fakes).** `test_robots_unavailable_aborts_before_any_fetch`, `test_robots_changed_aborts_and_records_error`, `test_run_records_report_in_meta`, `test_loop_skips_when_last_run_younger_than_seven_days`, `test_error_in_one_source_does_not_stop_the_others`.
- [ ] **Step 2–5:** wie oben. Commit.

### Task 16: Widerspruchsentscheide (nur wenn der Spike aus Task 6 grünes Licht gibt)

**Files:** Modify `smeargle/ingest.py`, `smeargle/parse_lists.py`; Test `tests/test_ingest_widerspruch.py`; neue Fixtures aus `ph.ige.ch` (wenige).

- [ ] **Step 1:** Aufgabe wird erst nach Task 6 mit konkreten Schnittstellen ergänzt (Plan-Update mit dem Betreiber). Ziel: `ingest_widerspruch(client, store, *, max_new=None) -> IngestReport`, IDs `widerspruch-<number>`, Sprache aus dem Filter und dem Text, gleiche Regeln für Baseline, Versionen und `no_text` wie Task 9.

### Task 17: Container, Deploy, Edge-Anbindung

**Files:** Create `Dockerfile`, `compose.yaml`, `deploy/deploy.sh`, `deploy/edge/smeargle.caddy.example`, `deploy/DEPLOY.md`, `tests/test_deploy_files.py`; Modify `.github/workflows/ci.yml` (Image bauen).

- [ ] **Step 1: Tests (Dateiprüfung, kein Docker).** `test_compose_follows_edge_conventions` (explizites `name:`, externes Netz `edge`, keine `ports:`, `mem_limit` und `cpus` für beide Services, `read_only`, `cap_drop: [ALL]`, `no-new-privileges`, `restart: unless-stopped`), `test_compose_has_no_secret_values` (nur `env_file`), `test_deploy_script_has_rollback_and_health_wait`, `test_caddy_example_names_own_rate_limit_zone_prefix` (`smeargle_`).
- [ ] **Step 2–5:** FAIL, Dateien schreiben, PASS. Server-Container: nicht-root, `HEALTHCHECK` auf `/health`; Crawler: eigene Env-Datei, kein Port. `deploy/DEPLOY.md` beschreibt Subdomain-Wahl (**offen: Betreiber**), DNS grau, Volume-Backup, Datenregister-Zeile. **Die Edge-Konfiguration des Hosts wird nicht verändert**; die Site-Datei und die Register-Zeile werden dem Betreiber als Vorlage übergeben. Commit.

### Task 18: Akzeptanz und Freigabe-Gate

**Files:** Create `docs/acceptance/questions.md`, `docs/acceptance/run.md`, `docs/legal-gate.md`, `scripts/acceptance.py`.

- [ ] **Step 1:** `scripts/acceptance.py` liest `docs/acceptance/questions.md` (Frage, Sprache, erwartete Entscheid-IDs oder Stichwörter) und führt `search_decisions`/`search_guidelines` gegen einen echten, lokal gebauten Index; Ausgabe: je Frage Treffer ja/nein. Test `tests/test_acceptance_runner.py` gegen einen kleinen Fixture-Index.
- [ ] **Step 2:** Builder entwirft 15 bis 20 Beispielfragen aus dem echten Korpus (DE, FR, IT gemischt); **Betreiber prüft und ergänzt**; erst danach gilt der Akzeptanztest als bestanden. Entscheid-Kriterium für Embeddings: Anteil der Fragen ohne Treffer (Schwelle vom Betreiber).
- [ ] **Step 3:** `docs/legal-gate.md`: Checkliste vor dem ersten Key an eine externe Person (Rechtsprüfung Art. 5 URG für Entscheide und Richtlinien, schriftliche Klärung mit dem IGE, Haftungs- und Datenschutzhinweis, Repo-Status). Commit.

---

## Selbstprüfung (Autor)

- **Spec-Abdeckung:** Quellen und Spike (T5–T10, T16), Suche FTS und Vorbereitung für Vektoren (Rohtext, Abschnitte, T2–T3), Tools (T11–T12, T14), Zugang (T13), Aktualisierung/Baseline/Versionen (T9, T10, T15), Hosting/Edge-Host (T17), Rechts- und Personendatenpunkte (T18, Global Constraints), Akzeptanzfragen (T18). v2 ist ausdrücklich nicht Teil dieses Plans.
- **Typkonsistenz:** `Store`, `Document`, `Section`, `Hit`, `ListEntry`, `IngestReport`, `PoliteClient`, `KeyStore` werden in den Tasks mit gleichen Namen und Signaturen verwendet; `search_decisions` in Task 11 ruft `Store.search` aus Task 3 mit denselben Parametern auf.
- **Offen für den Betreiber:** Subdomain (T17), Schwelle für Embeddings (T18), Ergänzung der Beispielfragen (T18), Plan-Update für Task 16 nach dem Spike.
