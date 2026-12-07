# Offene Punkte nach v1

Stand: 05.12.2026. Bewusst nicht umgesetzt (Rulings des Betreibers nach der Schlussreview, Kennungen aus `.superpowers/sdd/2026-12-05-smeargle-ige-mcp/final-review.md`). Erledigte Punkte stehen in `final-fix-report.md`.

## Funktional

- **I3, zurückgezogene Dokumente:** Es gibt kein `last_seen` je Dokument. Entscheide, die das IGE von der Liste nimmt (Löschbegehren, Korrektur), bleiben im Index und werden weiter ausgeliefert. Vorschlag: `last_seen` bei vollständig gelesener Liste, Meldung in `sources_overview` nach zwei Läufen ohne Eintrag, Ausblenden nach Entscheid des Betreibers. Bis dahin: Löschbegehren von Hand mit `scripts/hide.py`.
- **I8, Abschnittsanker in Treffern:** Entscheid-Treffer liefern `section` (`<id>#<n>`), aber weder Abschnittsart, Überschrift noch Textoffset; `get_decision` nimmt keine Abschnitts-ID. Der Offset liesse sich aus den Längen der vorherigen Abschnitte berechnen.
- **I10, Neu-Indexierung ohne Abruf:** Es gibt keinen Offline-Befehl (`--reindex`), der gespeicherte Rohtexte neu in Abschnitte teilt. Änderungen am Splitter wirken nur auf neu geholte Texte. Abschnitts-IDs verschieben sich bei einem Neuaufbau.
- **Höflicher Frühabbruch der Trefferlisten:** Der inkrementelle Lauf liest die Widerspruch-Trefferliste (Deutsch 157 Seiten à 20 Zeilen, dazu Französisch und Italienisch; gemessen am 06.12.2026) immer ganz; ein Abbruch bei lauter bekannten Einträgen würde Last beim IGE sparen.
- **Session-Retry (ph.ige.ch):** Läuft die JSF-Session mitten im Lauf ab, gibt es keinen erneuten Versuch.
- **Rechtskraft `null` bei Löschung** ist mehrdeutig (kein Vermerk in der Liste); Vorschlag: `kein_vermerk` speichern oder in der Tool-Beschreibung erklären.
- **Sprachhinweis der Liste:** `language_label` aus der Löschungsliste wird nicht als Rückfall genutzt, wenn die Spracherkennung `unknown` liefert.
- **Treffer ohne `type`/`area`:** Entscheid-Treffer und `list_updates` tragen nur das ID-Präfix; Nizza-Klassen und Themen aus der Trefferliste werden nicht gespeichert (Filter in v1.1 möglich).
- **Bedingter Abruf (`If-None-Match`/`If-Modified-Since`):** Ein korrigiertes PDF unter gleicher URL wird nicht neu geholt; die drei Richtlinien-PDFs werden wöchentlich vollständig geladen. Ebenso holt der Richtlinienschritt alle Bereiche neu, wenn nur einer veraltet ist.
- **Dauerhaftes Abschalten einer Quelle:** `scripts/hide.py hide-source` blendet nur den aktuellen Bestand aus; neu eingelesene Dokumente bleiben sichtbar. Ein Schalter im Crawler (z. B. `DISABLED_SOURCES`) fehlt.
- **Markenprüfung (Spec «Prüfung»):** nicht Teil von v1, siehe `docs/rulings.md`.
- **Ausgaben-Erkennung der Richtlinien:** Das Deckblatt-Muster (`Bern, 1.1.2026`) ist nur am Marken-Auszug geprüft. Beim ersten echten Lauf kontrollieren, dass Patente und Designs `edition_source = pdf` liefern (sonst gilt der konfigurierte Wert). Neue URLs werden nicht automatisch entdeckt (`deploy/DEPLOY.md`, vor 01.01.2027).

## Betrieb

- **I11, Backup-Skript und Cron:** Nur ein dokumentierter Befehl (`deploy/DEPLOY.md`, Abschnitt Backup); `deploy/backup.sh` mit Rotation, `integrity_check` und Cron fehlen, ebenso Restore-Übung und Anbindung an den Backup-Pull des Hosts.
- **Abhängigkeiten, Lockfile:** Versionsgrenzen sind gesetzt (siehe Audit-Abschnitt unten); ein Lockfile mit Hashes fehlt weiter (Constraints-Datei aus dem Linux-Build erzeugen, nicht aus der lokalen Python-3.14-Umgebung).
- **Basis-Image per Digest pinnen** (`python:3.12-slim`).
- **`/health` und Crawler-Frische:** `/health` wartet auf die globale Store-Sperre (ein Burst langsamer Abfragen kann den Healthcheck überschreiten). Die Crawler-Frische ist seit dem Monitoring über `/status` (200/503, `STALE_DAYS`) und Alarmmails abgedeckt (`deploy/DEPLOY.md`, «Überwachung und Alarme»); `/health` bleibt bewusst unabhängig vom Crawler.
- **Monitoring, Entscheid `degraded`:** Fehler nur einzelner Dokumente (Liste vollständig gelesen) sind kein Alarm (`/status` 200, Zustand `degraded`); eine Warnung erst nach 3 Läufen in Folge, danach höchstens wöchentlich. Listenebene, Totalausfall und robots.txt bleiben `error`/`blocked`. Drift-Referenz wird nach jedem Lauf mit vollständig gelesener Liste aktualisiert; unzugestellte Drift-Warnungen bleiben als `drift_pending` bestehen. Schleichende Drift wird nicht erkannt (Annahme).
- **Monitoring, offen:** (1) Die Zeile der externen Probe für `/status` und der SMTP-Zugang sind Handarbeit des Betreibers (Edge-Konfiguration und `.env.crawler` werden hier nicht verändert); `--test-mail` auf dem Server noch nie gelaufen. (2) Ein gemeinsamer SMTP-Token mit anderen Anwendungen auf dem Host koppelt deren Rotation; ein eigener Token ist sauberer. (3) Richtlinien-Ereignisse (Warnungen) werden nicht nachgeholt, wenn die Mail wegen eines SMTP-Fehlers ausfiel (nur Log); Drift-Warnungen bleiben dagegen pending. (4) Die Schwelle von 50 % für `structure_drift` und die 20-Stunden-Frist sind Annahmen. (5) `/status` ist öffentlich (nur Zustände); Einschränkung per Caddy-Matcher nicht eingerichtet. (6) Ein toter Crawler-Container schickt keine Mail; nur die Probe auf `/status` erkennt ihn.
- **PDF-Extraktion ohne Zeit-/Speichergrenze:** Extraktion im Subprozess mit Timeout; Spitzen-RSS der drei Richtlinien-PDFs beim ersten Lauf messen (`docker stats`).
- **Schema-Version beim Lesen:** Der Server prüft `meta.schema_version` nicht (ein neuerer Server könnte gegen eine ältere Datenbank starten).
- **Deploy-Kleinigkeiten:** Revisions-Label-Prüfung (N2), `/tmp`-tmpfs 64m evtl. 128–256m, Log-Befehle aus dem Edge-Verzeichnis mit `exec -T`, veraltetes `crawler:rollback`, führende Nullen in `HEALTH_TIMEOUT`/`KEEP_REVISIONS`, Verbindungsleck bei fehlgeschlagenem `query_only`-Pragma, `upload-artifact` mit `compression-level 0`, CI-Rauchtest des Server-Images.
- **Lokale Tests unter Python 3.12:** CI läuft mit 3.12 und 3.14; lokal wurde nur mit 3.14 getestet.
- **Retry-Backoff:** Eine Quelle mit dauerhaftem Fehler wird mit Backoff (1 h, 2 h, ... höchstens 24 h) erneut versucht; die Werte sind Annahmen und im Betrieb zu beobachten.
- **Crawl-Fenster, Richtlinienbereiche (Review-Befund 3, Stand 06.12.2026):** Die Bereiche teilen sich einen Schritt: Wiederholt sich ein Bereich, werden die übrigen («settled») ausserhalb des Fensters mitgeholt; scheitert dabei ein solcher Bereich, hat er keinen offenen Versuch und wird erst im nächsten Fenster wiederholt.
- **Crawl-Fenster, unterbrochenes `--force` (Review-Befund 4):** Ein unterbrochener oder teilweise gescheiterter `--force`-Lauf lässt `crawler:attempt_open` auch bei jungen Quellen stehen; sie werden nach 2 Tagen ausserhalb des Fensters per Backoff neu geholt.

## Erkenntnisse aus dem Erst-Crawl (06.12.2026)

Erst-Crawl Widerspruch: Start 09:38 UTC, Ende 16:24 UTC (ca. 7 h, 4421 Entscheide, 5 s Abstand). Der Retry-Lauf (alles bekannt) dauert rund 21 Minuten, weil die Trefferlisten vollständig gelesen werden.

- **Fehlertexte (behoben, `c5b1440`):** Ein Lauf mit Fehlern meldete nur «Lauf mit N Fehler(n)»; die Texte standen nirgends. Jetzt im Log (erste 10) und als Digest im Alarm-Ereignis.
- **Zeilenzahl-Prüfung (behoben):** Die deutsche Trefferliste meldet 3139 Treffer, liefert aber 3138 verlinkte Zeilen. Ursache (am 06.12.2026 an Zeile 93 gemessen): ein Treffer (Entscheid-Nr. 104429) steht ohne Dokumentlink in der Liste, es gibt nichts zu holen. Die strenge Prüfung machte daraus einen dauerhaften Fehler. Jetzt: Zeilen ohne Link werden gezählt und geloggt (bis `int(Treffer × 0,001)`), eine Restabweichung innerhalb derselben Grenze ist nur `degraded`, grössere bleibt ein Fehler; die Meldung nennt die fehlenden Zeilenindizes.
- **Offen, Zeilen ohne Link:** Sie werden nicht gespeichert und erst beim Erscheinen eines Links geholt. Es gibt keine Übersicht, welche Nummern betroffen sind (nur Logzeile `hit list: N hits without document link`). Vorschlag: Nummern in `/status` oder `sources_overview` ausweisen.
- **Offen, ungeklärter erster Fehler:** Der erste Lauf (16:24 UTC) endete mit `errors=1 no_text=1`; der Fehlertext wurde damals nicht geloggt. Es ist nicht belegt, ob es dieselbe Zeilenzahl-Abweichung war.
- **Offen, `alert:open` nach `degraded`:** In der Datenbank blieb `alert:open:decision:Widerspruch` stehen, obwohl die Quelle nach dem Retry `degraded` war. Ob eine «behoben»-Mail ausgelöst wird, ist ungeprüft.
- **Offen, Crawler-Log im Leerlauf:** Nach Neustart schreibt der Crawler bis zum nächsten Lauf nichts. Eine Zeile «next run due at …» würde die Fehlersuche vereinfachen.
- **Betrieb:** `deploy/deploy.sh` hatte Modus 100644 und lief auf dem Host nicht direkt (behoben, 100755). Der CI-Testimage enthält keinen Quellbaum; der Wheel-Test wird dort übersprungen, das Paketdaten-Gate ist `test_package_data_layout` gegen das installierte Paket.

## Audit mit mcp-audit-skill (06.12.2026)

Lauf gegen Revision `3fc6a43` (Skill v3.4.0; 75 von 120 Checks anwendbar: 22 bestanden, 14 fail, 36 partial, 3 nicht prüfbar). Bericht und Belege liegen lokal in `audits/` (nicht im Repo). Der Katalog ist generisch; viele Befunde sind bewusste Entscheide. Bewertungen sind zu prüfen.

**Behoben (Branch `fix/audit-findings`):**
- DEP-001, SDK-006: Abhängigkeiten mit Ober- und Untergrenze; `starlette`, `anyio`, `mcp-types` deklariert; `pytest` in CI und Test-Image begrenzt.
- OBS-001: Anwendungsfehler kommen mit `isError: true` (Text und `structuredContent` gleich).
- ARCH-003: Antworten der Suche tragen `match` (`all_terms` oder `any_term`) und bei der ODER-Erweiterung einen Hinweis. Nicht erfasst: `list_decisions(query=...)` erweitert weiter still.
- SEC-016: Der Server bindet standardmässig an `127.0.0.1`; das Image setzt `SMEARGLE_HOST=0.0.0.0`.
- IDENT-002, ARCH-016: `serverInfo.version` aus den Paketmetadaten (`smeargle.__version__`).
- SDK-001: Lifespan schliesst den Store beim Beenden.
- IDENT-007: CI startet das Server-Image (`scripts/smoke_image.sh`: `/health`, 401 ohne Key, 8 Tools, Version). Erster Lauf in der CI steht aus, lokal gibt es kein Docker.
- OPS-005: `docker save | gzip` mit `shell: bash` (pipefail).
- CH-008: Entwurf `docs/incident-response.md`; Ansprechpersonen und Meldeweg offen (Fachstelle).

**Offen, bewusst nicht jetzt:**
- CH-002, CH-001: Rechtsgrundlage und Datenresidenz der Fixtures (GitHub, USA): Fachstelle (`docs/legal-gate.md`).
- OPS-006: Actions und Gate-Werkzeuge nicht per SHA gepinnt.
- SEC-013: SMTP-Token liegt im Klartext in `.env.crawler` (Dateirechte 600 prüfen, Docker-Secrets erwägen).
- ARCH-013: Die Naht `build_app`/`main` ist nur teilweise getestet (Auth-Mutation bleibt grün); Test mit echtem Start ergänzen.
- SCALE-010: `GET /mcp` öffnet einen SSE-Stream mit Ping (SDK-Verhalten im Stateless-Modus); Abschalten oder zeitlich begrenzen prüfen (Caddy-Timeout).
- SCALE-008: Ohne Versions-Header werden `Mcp-Method`/`Mcp-Name` nicht geprüft (Legacy-Pfad).
- SEC-018, SDK-002: Eingabevalidierung im Tool-Body statt im Schema, kein `outputSchema`.
- SEC-022, SEC-023, SEC-021, SEC-019, ARCH-005: Namensraum der Tools, DLP, Egress-Kontrolle, Bewertung «Lethal Trifecta», Secret-Scanner in der CI.
- ARCH-011, ARCH-012, OPS-002..004, OPS-010: README, CHANGELOG, LICENSE, Phase und Roadmap, Gegenproben dokumentieren; Aussage in diesem Dokument (Zeile zu `deploy.sh`) gegen `deploy/DEPLOY.md` abgleichen.
- OBS-003/005/006, IDENT-006: Log-Korrelation, SIEM und Aufbewahrung, Tracing, Live-Artefakt.
