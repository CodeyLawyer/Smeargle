# Smeargle: Deployment auf dem Edge-Host

Stand: 06.12.2026. Konventionen: Host-Betriebsdokumentation (Ressourcen, Netz, Probing, Datenregister). Der gemeinsame Edge-Host (Caddy) wird von diesem Repo **nicht** verändert; Site-Datei und Datenregister-Zeile unten sind Vorlagen für den Betreiber. **Seit 06.12.2026 läuft Smeargle auf dem Host** (Testphase, nur der Betreiber hat einen Key; Hostname in dieser Doku als Platzhalter `mcp.example.org`); der Edge-Host ist nachgezogen: Site-Datei `sites/smeargle.caddy`, Einträge in der Host-Betriebsdokumentation, externe Probe und Deploy-Sammelskript.

## Bestandteile

| Datei | Zweck |
|---|---|
| `Dockerfile` | Ziele `server`, `crawler`, `test` (nur CI). Python 3.12-slim, nicht-root (uid 10001), `HEALTHCHECK` auf `/health`, keine Secrets im Image |
| `compose.yaml` | Projekt `smeargle`; `server` (256m, 0.5 CPU, Netz `edge`, Alias `smeargle`) und `crawler` (768m, 0.5 CPU, kein Port, nicht auf `edge`) |
| `.env.server.example`, `.env.crawler.example` | Vorlagen; echte `.env.server` / `.env.crawler` nur auf dem Host, `chmod 600`, nie committen. `CRAWLER_CONTACT` steht nur in der Crawler-Datei |
| `deploy/deploy.sh` | Deploy-Vertrag des Edge-Hosts: Preflight, Rollback auf das laufende Image (Image-ID), `git pull --ff-only`, Image (`IMAGE_SOURCE=load` Standard, `pull`, `build` nur als Notbehelf), Start mit `--no-build`, Warten auf healthy (90 s, Healthcheck alle 15 s), Rollback bei jedem Fehler nach dem Start (trap), alte Revisions-Tags werden bis auf aktuell, Rollback und 2 weitere gelöscht |
| `deploy/edge/smeargle.caddy.example` | Site-Datei für den Edge (Rate-Limit-Zonen `smeargle_...`) |

Der Server-Einstieg ist `python -m smeargle.server` (Port aus `PORT`, Standard 8000; `X-Forwarded-For` wird vom Edge übernommen, kein Uvicorn-Access-Log, damit keine Query-Strings protokolliert werden; Zugriffslog macht Caddy).

## Ressourcen

- Server 256m / 0.5 CPU, Crawler 768m / 0.5 CPU (die Summe der Limits ist auf dem Host ohnehin höher als der physische Speicher; vor dem Start `docker stats --no-stream` prüfen).
- **Plattenbudget: 2 GB** für das Volume `smeargle_smeargle-data` (SQLite-Index inkl. Volltext). Plattenstand des Hosts vor dem Start und nach dem ersten Voll-Crawl prüfen (`docker system df -v`) und das Budget bei Überschreitung neu entscheiden.
- **Images werden in CI gebaut, nicht auf dem Host** (Spezifikation Abschnitt 6, Build-Cache). Der CI-Job `image` lädt die Images (`smeargle:latest`, `smeargle-crawler:latest`) als Workflow-Artefakt `smeargle-images` (`smeargle-images.tar.gz`, 7 Tage) hoch. Ablauf: Artefakt von GitHub laden (`gh run download --name smeargle-images`), auf den Host kopieren, dann
  `IMAGE_SOURCE=load IMAGE_FILE=~/smeargle-images.tar.gz deploy/deploy.sh`.
  `IMAGE_SOURCE=build` bleibt ein ausdrücklicher Notbehelf (Build auf dem Host). Das Revisions-Tag (`smeargle:<rev>`) stammt vom Checkout auf dem Host: vorher denselben Commit auschecken (`git pull`), den die CI gebaut hat.
- **Pinning (offen):** Abhängigkeiten (`mcp`, `uvicorn`, `httpx`, ...) und das Basis-Image sind nicht gepinnt. Der Code nutzt die mcp-2.x-API; ein Constraints-/Lock-File ist als Folgearbeit vorgemerkt.

## Daten-Volume beim Server (rw, aber nur lesend geöffnet)

Ein Read-only-Mount (`:ro`) des Daten-Volumes ist **nicht machbar**: SQLite im WAL-Modus schreibt auch für Leser in die `-shm`-Datei. Stattdessen mountet der Server das Volume read-write, öffnet die Datenbank aber selbst nur lesend (`Store(read_only=True)`: SQLite `mode=ro`, `query_only`, kein Schema, keine Migration, kein Schreibzugriff beim Start). Das Schema legt der Crawler an; der Server wartet beim ersten Start bis `DB_WAIT_SECONDS` (Standard 60) darauf und beendet sich sonst mit Exit-Code 2 und Meldung. Restrisiko: Ein kompromittierter Server-Prozess könnte Dateien im Volume löschen oder füllen (das Plattenbudget wird nicht technisch erzwungen). Der Schlüsselordner ist nur beim Server und nur `:ro` gemountet; der Crawler sieht keine Keys.

## Subdomain (Platzhalter: `mcp.example.org`)

Der Hostname dieser Installation ist ein eigener Hostname; in dieser Doku steht der Platzhalter **`mcp.example.org`**. Die Vorlagen im Repo behalten den Platzhalter `smeargle.example.invalid`, damit sie nirgends versehentlich geladen werden. Auf dem Host steht der echte Name in:

1. `<Edge-Verzeichnis>/sites/smeargle.caddy` (Kopie der Vorlage; die massgebliche Fassung liegt in der Edge-Konfiguration des Hosts),
2. `.env.server` (`ALLOWED_HOSTS`, `PUBLIC_URL`; ein falscher Host liefert 421 durch den DNS-Rebinding-Schutz).

Bei einem anderen Namen (oder einer zweiten Installation) beides ersetzen.

## DNS

DNS-Anbieter: `A`-Record auf die IPv4 des Hosts, **DNS only, nie proxied** (sonst fallen alle Per-IP-Limits auf eine Adresse zusammen). DNS zuerst, dann Site-Datei, sonst versucht Caddy wiederholt, ein Zertifikat zu holen. Landing-Link erst nach Erreichbarkeit.

## Erstinstallation

```
# auf dem Host
git clone <repo> /opt/smeargle && cd /opt/smeargle
docker network inspect edge >/dev/null    # existiert beim Edge-Host
cp .env.server.example .env.server  && chmod 600 .env.server     # ALLOWED_HOSTS/PUBLIC_URL anpassen
cp .env.crawler.example .env.crawler && chmod 600 .env.crawler   # CRAWLER_CONTACT: echte, beobachtete Adresse des Betreibers
mkdir -p keys && chown 10001:10001 keys && chmod 700 keys   # Keys danach als uid 10001 anlegen (siehe Key-Verwaltung)
# 1. Image aus dem CI-Artefakt von Hand laden (siehe Ressourcen); die Key-Verwaltung braucht das Image,
#    deploy.sh braucht dagegen schon keys/keys.json (sonst Henne-Ei):
docker load -i ~/smeargle-images.tar.gz
# 2. Keys anlegen (Abschnitt Key-Verwaltung, `docker run ... smeargle:latest python scripts/keys.py create <nutzer>`)
# 3. Erst jetzt deployen:
IMAGE_SOURCE=load IMAGE_FILE=~/smeargle-images.tar.gz deploy/deploy.sh   # als root: keys/ gehört uid 10001
```

`CRAWLER_CONTACT` muss eine echte Adresse sein: der Crawler lehnt den Platzhalter aus der Vorlage (`operator@example.invalid`, alles auf `.invalid`) und Werte ohne `@`/URL beim Start mit Fehler ab.

Danach Site-Datei kopieren, `caddy validate`, `caddy reload` (nie restart), siehe Kopf von `smeargle.caddy.example`.

## Key-Verwaltung (`scripts/keys.py`)

Ein Key pro Nutzer, auf dem Server nur als Hash in `keys/keys.json` (ausserhalb von Git und Image, `keys/` ist in `.gitignore` und `.dockerignore`). Die Datei muss dem Container-User (uid 10001) gehören, sonst kann der Server sie nicht lesen (er lehnt dann alle Keys ab). Darum **immer als uid 10001 im Image** ausführen, nicht als root auf dem Host (`scripts/keys.py` liegt im Image):

```
docker run --rm --user 10001:10001 --network none --read-only \
  -v /opt/smeargle/keys:/keys -e SMEARGLE_KEY_FILE=/keys/keys.json \
  smeargle:latest python scripts/keys.py create <nutzer>     # oder revoke <nutzer> / list
```

Der Klartext-Key wird einmal ausgegeben und sicher übergeben. Alternative: `scripts/keys.py` als root ausführen und danach `chown 10001:10001 keys/keys.json` (nach **jeder** Änderung). Der Server liest die Datei bei Änderung neu ein (kein Neustart). Ein Key, der im Chat, Ticket oder Log gelandet ist, gilt als kompromittiert: sperren und neu ausstellen. Der Server startet nicht, wenn die Key-Datei fehlt oder ungültig ist (Exit-Code 2).

## Go-live-Prüfungen

1. **Aufruf mit echtem Key über Caddy** (prüft Host-Header und Routing; `/health` und der 401-Pfad prüfen das nicht, ein falsches `ALLOWED_HOSTS` liefert 421). Das Startlog des Servers nennt `allowed_hosts` (`docker compose logs server | grep "allowed_hosts"`).
2. **Key nicht im Edge-Log:** Die Site-Datei löscht `X-Api-Key` aus dem Access-Log. Prüfen mit einem Probe-Key: `curl -s -H "x-api-key: PROBE-KEY-123" https://<host>/mcp -o /dev/null`, dann `docker compose exec caddy grep -c PROBE-KEY-123 /var/log/caddy/smeargle.access.log` muss `0` ergeben; als Positivkontrolle `grep -c '"/mcp"'` > 0. Restrisiko: Caddys Error-Log (Container-Ausgabe) kann bei 502/504 den Request protokollieren.

## robots.txt hat sich geändert (`--ack-robots`)

Der Crawler merkt sich je Host (www.ige.ch, ph.ige.ch) einen Digest der robots.txt. Ändert sie sich zwischen zwei Läufen, bricht der Lauf ab (Fehler bei allen Quellen, `robots_changed` in `sources_overview`, Log-Meldung mit Hinweis) und wiederholt sich stündlich, ohne Daten zu holen. Vorgehen: robots.txt von Hand lesen (https://www.ige.ch/robots.txt), prüfen, ob neue Regeln unser Verhalten betreffen, dann:

```
docker compose exec crawler python -m smeargle.crawler --ack-robots
```

Der Befehl holt nur die beiden robots.txt, **zeigt zuerst die geänderten Zeilen** (`+`/`-`), speichert danach den neuen Digest, setzt die Retry-Wartezeiten zurück und gibt `robots_changed` frei; der nächste Lauf folgt innerhalb einer Stunde. Beim allerersten Lauf wird der Digest einfach gespeichert. Der Digest gilt für die rohen Bytes: schon eine Kommentar- oder Leerzeilenänderung erfordert eine Bestätigung. Ist die robots.txt dynamisch (jeder Abruf anders), bricht jeder Lauf ab; das beim ersten Deployment prüfen.

## Überwachung und Alarme

Ziel: Ändert das IGE seine Seitenstruktur (bisher relevante Dokumente werden nicht mehr gefunden) oder sperrt den Crawler, erfährst Du es von selbst. Das neue Ziel zu finden ist Handarbeit; der Crawler meldet nur, dass etwas nicht mehr stimmt. Zwei Wege, die sich ergänzen: der Endpunkt `/status` (für die externe Probe) und Alarmmails des Crawlers.

### `/status` (ohne Key)

`GET https://<host>/status` liefert nur Zustände und Zeitstempel, keine Texte und keine Interna:

```json
{"ok": true, "crawler_last_finished": "2026-12-20T03:10:00+00:00",
 "sources": {"decision:Löschung": {"state": "ok", "last_run": "...", "last_success": "...", "consecutive_failures": 0}, "...": {}}}
```

- Quellen: `decision:Löschung`, `decision:Widerspruch`, `guideline:marken`, `guideline:patente`, `guideline:designs`.
- `state`: `ok`; `stale` (kein erfolgreicher Abschluss seit mehr als `STALE_DAYS`, Standard 10 Tage, in `.env.server`); `error` (der letzte Lauf hatte Fehler); `blocked` (robots.txt geändert oder nicht abrufbar, der Crawler pausiert); `degraded` (die Liste wurde vollständig gelesen, nur einzelne Dokumente schlugen fehl: kein Alarm, 200); `pending` (Quelle noch nie gelaufen, siehe unten).
- Zusätzlich `warnings`: Zahl noch nicht zugestellter Drift-Warnungen (nur eine Zahl, kein Text).
- **HTTP 200**, wenn alles `ok` oder `degraded` ist; **HTTP 503**, wenn eine Quelle `stale` oder `error` ist (Fehler auf Listenebene: Liste nicht abrufbar, leer oder unvollständig, Ausnahme, Abbruch) oder der Crawler durch robots.txt blockiert ist. Frische Installation: `pending` gilt in den ersten 48 Stunden nach Anlage der Datenbank als in Ordnung (200), danach als Alarm (503).
- Der Server liest nur aus dem Index (read-only, kein Schreibzugriff). `/health` bleibt unverändert und hängt **nicht** vom Crawler ab: Ein unzufriedener Crawler darf kein Deploy zurückrollen.
- **Der Endpunkt ist absichtlich öffentlich.** Der Edge reicht alle Pfade der Site-Datei (`sites/smeargle.caddy`, `reverse_proxy smeargle:8000`) an den Server weiter, also auch `/status`; die Anwendung verlangt dort keinen Key. Preisgegeben werden nur Zustände (ok/stale/error/blocked), Zeitpunkte des letzten Laufs und Fehlerzähler. Soll er nicht öffentlich sein, in der Site-Datei einen `@status path /status`-Matcher mit `remote_ip` auf die Prüfmaschine einschränken (nicht eingerichtet; die externe Probe läuft auf einer anderen Maschine).

### Externe Probe (seit 06.12.2026 eingetragen)

Im Monitoring der externen Probe neben der `/health`-Zeile (Syntax je nach Probe-Werkzeug):

```
check "https://<host>/health" 200   # Server läuft (Healthcheck, unabhängig vom Crawler)
check "https://<host>/status" 200   # 200 = Crawler läuft; 503 = Alarm (stale, error oder robots.txt blockiert)
```

Die Probe wertet nur den Statuscode aus: 200 heisst in Ordnung, alles andere (insbesondere 503) meldet einen Fehler. Der Hostname ist `mcp.example.org` (Platzhalter, siehe Abschnitt Subdomain). Die Probe findet auch einen toten Crawler-Container (nach `STALE_DAYS` wird die Quelle `stale`); das kann eine Mail des Crawlers selbst nicht.

### Alarmmails

Der Crawler schickt nach jedem Lauf eine Mail an den Betreiber, wenn Ereignisse vorliegen (Tabelle unten). SMTP über die Umgebung der Crawler-Datei `.env.crawler` (Vorlage `.env.crawler.example`, Werte leer):

| Variable | Bedeutung |
|---|---|
| `SMEARGLE_SMTP_HOST` | SMTP-Server; leer = keine Mails (pro Lauf eine Warnung im Log, wenn etwas zu melden wäre) |
| `SMEARGLE_SMTP_PORT` | `587` (STARTTLS, Standard) oder `465` (TLS). Port 25 und alle anderen Ports werden abgelehnt |
| `SMEARGLE_SMTP_USER`, `SMEARGLE_SMTP_PASSWORD` | Anmeldung; nur beide zusammen. Login erst nach der Verschlüsselung, Zertifikat und Hostname werden geprüft |
| `SMEARGLE_SMTP_FROM`, `SMEARGLE_SMTP_FROM_NAME` | Absenderadresse und Anzeigename (Standard «Smeargle») |
| `SMEARGLE_SMTP_TO` | Empfänger, kommagetrennt; leer = `CRAWLER_CONTACT`, sofern das eine Mailadresse ist |
| `SMEARGLE_STATUS_URL` | optional, nur als Hinweis in der Mail (`https://<host>/status`) |

- **Die SMTP-Werte trägt der Betreiber selbst auf dem Server ein**, indem er sie aus den bestehenden Mail-Einstellungen anderer Anwendungen auf dem Host in `/opt/smeargle/.env.crawler` kopiert (Host, Port, Benutzer, Token; Absenderadresse nach Bedarf). Das Passwort wird nie in einen Chat, ein Ticket oder dieses Repo gegeben, nie geloggt und nie in Mails geschrieben.
- **Gemeinsamer SMTP-Token:** Nutzen mehrere Anwendungen auf dem Host denselben SMTP-Zugang beim SMTP-Anbieter und teilt Smeargle diesen Token, betrifft jede Rotation alle Anwendungen gleichzeitig. Sauberer ist ein eigener SMTP-Token für Smeargle.
- Nach einer Änderung von `.env.crawler` den Container neu erzeugen (`docker compose up -d crawler`; `exec` sieht sonst die alten Werte). Danach prüfen: `docker compose exec crawler python -m smeargle.crawler --test-mail` (Exit-Code 0 = Mail abgeschickt, 1 = nicht konfiguriert oder Fehler, ohne Zugangsdaten in der Ausgabe). Ankunft im Postfach kontrollieren.
- **Entscheid (Betreiber): `degraded`.** Schlägt in einem Lauf nur ein Teil der Einzeldokumente fehl (Liste, Index, robots.txt, Seitenwechsel in Ordnung), ist die Quelle `degraded`: `/status` bleibt 200, es gibt keine sofortige Mail, die Quelle gilt als abgeschlossen. Hält das über **3 Läufe in Folge** an, kommt **eine** Warnung (`degraded:<Quelle>`), danach höchstens alle 7 Tage. Fehler auf Listenebene, Totalausfälle und robots.txt-Probleme bleiben `error` bzw. `blocked` (503, sofortige Mail). Ein dauerhaft kaputter Link beim IGE hält die Probe damit nicht dauerhaft rot.
- Regeln: höchstens **eine Mail pro Ereignis (Schlüssel) und 20 Stunden** (und, für Fehler-Ereignisse, pro Quelle: wechselnde Schlüssel desselben Ausfalls lösen innerhalb von 20 Stunden keine zweite Mail aus); einmalig eine **Entwarnung**, wenn eine zuvor gemeldete Quelle wieder `ok` ist (nur nach Fehler-Ereignissen). Mailfehler (Server nicht erreichbar, Login abgelehnt) stehen nur im Log (`docker compose logs crawler | grep "alert mail"`) und brechen den Crawl nie ab. Inhalt: Betreff mit Präfix `[Smeargle]`, betroffene Quellen, Ereignisse, Hinweis auf `/status` und auf diesen Abschnitt; keine Entscheidtexte, keine Parteinamen, keine Zugangsdaten.

### Was ein Alarm bedeutet und erste Schritte

| Ereignis (Schlüssel) | Bedeutung | Erste Schritte |
|---|---|---|
| `robots_changed` | robots.txt des IGE hat sich geändert; der Crawler pausiert (`blocked`) | Änderung lesen, dann `--ack-robots` (Abschnitt «robots.txt hat sich geändert») |
| `robots_unavailable` | robots.txt nicht abrufbar (Fehler, Sperre?) | Erreichbarkeit von www.ige.ch und ph.ige.ch prüfen, ob der Crawler gesperrt wurde (Kontaktadresse im User-Agent, Last); der Crawler versucht es stündlich wieder |
| `structure_drift:<Quelle>` (Warnung) | Zahl der Listeneinträge (Löschung) bzw. Treffer (Widerspruch) ist um mehr als 50 % gegenüber dem letzten erfolgreichen Lauf gefallen | Seite im Browser ansehen; Parser anpassen (`smeargle/parse_lists.py`, `smeargle/ph_search.py`). Der neue Wert gilt danach als Referenz; die Warnung bleibt als `drift_pending` in der Datenbank (Zahl `warnings` in `/status`) und wird bei jedem Lauf wiederholt, bis die Mail zugestellt ist |
| `empty_list:<Quelle>` | Liste/Trefferliste ist leer oder wird nicht mehr erkannt | wie `structure_drift`; die Quelle gilt als fehlerhaft (`error`) |
| `guideline_fetch_failed:<Bereich>` (Warnung) | Richtlinien-PDF nicht abrufbar, oft HTTP 404 (neue Ausgabe, neue URL) | IGE-Seite prüfen, `GUIDELINE_SOURCES` anpassen (vor dem 01.01.2027 ohnehin, siehe Wartung); der alte Text bleibt abrufbar |
| `guideline_edition_changed:<Bereich>` (Warnung) | Ausgabe auf dem Deckblatt hat gewechselt oder ist nicht mehr lesbar | Neue Ausgabe beim IGE prüfen, `edition` und URL nachziehen |
| `stale:<Quelle>` | seit mehr als `STALE_DAYS` kein erfolgreicher Abschluss | `docker compose logs --tail 200 crawler`; Ursache beheben (Fehler, Backoff, offener Backfill) |
| `source_failed` / `source_errors` / `run_aborted` / `start_failed` | Quelle oder Lauf fehlgeschlagen | Logs des Crawlers prüfen; bei dauerhaftem Fehler wie `stale` |

Grenzen: Ist der Crawler-Container selbst tot, schickt er keine Mail; das erkennt die Probe über `/status` (nach `STALE_DAYS`). Jedes Ereignis steht einzeln im Log (`docker compose logs crawler | grep "event level="`: Stufe, Quelle, Schlüssel, Kurztext ohne Personendaten). Eine Drift-Warnung, deren Mail nicht zugestellt werden konnte (SMTP gestört oder nicht konfiguriert), wird bei jedem Lauf wiederholt und als `warnings` in `/status` gezählt, bis sie zugestellt ist. **Annahme:** Schleichende Drift (z. B. zwei Rückgänge um je 40 %) wird nicht erkannt, weil jeweils nur gegen den letzten Lauf verglichen wird.

## Backup

Der Index lässt sich durch einen Crawl neu aufbauen, kostet aber Zeit (Widerspruch-Erstlauf mehrere Stunden), daher Backup:

- Täglich auf dem Host (Cron nach dem Muster der Backup-Skripte anderer Anwendungen auf dem Host): konsistente SQLite-Kopie **ausserhalb des Datenvolumes** (zählt sonst gegen das 2-GB-Budget), im laufenden Betrieb mit der SQLite-Backup-API (online, auch bei gleichzeitigen Schreibzugriffen des Crawlers konsistent). **Den Crawler nicht stoppen**: ein Stopp unterbricht mehrstündige Läufe, und der Lock (`crawler.lock`) gehört nur dem Crawler-Prozess selbst, er behindert die Sicherung nicht. Beispiel (Backup-Ordner `/var/backups/smeargle` für uid 10001 beschreibbar, ausserhalb des Volumes):

  ```
  docker compose run --rm --no-deps -v /var/backups/smeargle:/backup crawler python -c "import sqlite3,time; s=sqlite3.connect('/data/smeargle.db'); n='/backup/smeargle-'+time.strftime('%Y%m%d')+'.db'; d=sqlite3.connect(n); s.backup(d); print(d.execute('PRAGMA integrity_check').fetchone()[0]); d.close()"
  ```

  Ausgabe muss `ok` sein. 14 Tage Aufbewahrung (ältere Dateien löschen). Falls dabei doch etwas gestoppt wurde: `docker compose up -d crawler` (mit `unless-stopped` bleibt ein gestoppter Container sonst gestoppt).
- **Kopie ausserhalb des Hosts** (Backup-Pull auf den PC des Betreibers); `keys/keys.json` gehört in dieselbe Sicherung, aber getrennt und verschlüsselt (enthält nur Hashes, ist aber der Zugriffsnachweis).
- Restore-Übung mindestens einmal durchführen (Archiv entpacken, `PRAGMA integrity_check`, Server starten, `/health`).
- Status: Skript und Cron sind **geplant, noch nicht angelegt** (offen, siehe `docs/open-points.md`).
- **Backups enthalten alle Texte**, auch gelöschte oder ausgeblendete (siehe «Ausblenden und Löschen»); ein Löschbegehren erfasst die Backups erst nach deren Rotation.

## Datenregister-Zeile (Vorlage)

| App | Personal data | Where | Retention | Processors / outbound |
|---|---|---|---|---|
| smeargle | Full text of IGE decisions **as published by the IGE, including any personal data named in them** (no enrichment, no masking); IGE guidelines; per user one API key, stored only as a hash, and the user name; container logs carry user name, tool name and key id (no search texts); the operator contact address (`CRAWLER_CONTACT`) is sent in the User-Agent to ige.ch and ph.ige.ch and is the default recipient of alert mails (SMTP via the owner's mail provider, only states and source names in the mails); `/status` is public and shows states only; access-log IPs via the edge; API keys are redacted from the edge access log by the site file (error log: residual risk on 502/504) | volume `smeargle_smeargle-data` (SQLite), `/opt/smeargle/keys/keys.json`, env files, edge logs, container logs (json-file 10 MB x 3, size-based) | index refreshed weekly; decisions stay while the IGE publishes them; single decisions can be hidden by ID or erased (`scripts/hide.py`, `--purge` deletes document, sections and versions from the index; older backups keep the text until rotated); backups **planned** (14 days, plus pull copy), not yet in place; edge log 720 h | Hosting provider of the server (to be entered by the operator); GitHub (hosting of the **public** source repository, which also holds test fixtures with real, published IGE decisions incl. personal data, see `tests/fixtures/README.md`; GitHub Actions builds the images from it); sources ige.ch, ph.ige.ch (read-only requests). Purpose: internal research, no legal advice |

Zu klären durch die zuständige Fachstelle (revDSG): Rechtsgrundlage und Zweck der Weiterverwendung veröffentlichter Personendaten, Umgang mit Löschungs-/Anonymisierungsbegehren, Aufbewahrungsdauer, GitHub als Auftragsbearbeiter bzw. Hosting-Ort des öffentlichen Quellcode-Repositorys (enthält Test-Fixtures mit echten, vom IGE veröffentlichten Löschungsentscheiden inkl. Personendaten, siehe `tests/fixtures/README.md`).

## Ausblenden und Löschen (Löschbegehren, Rechtsprüfung)

Es gibt **keinen Schalter pro Quelle** (Richtlinien, Widerspruch oder Löschung abschalten). Vorhanden ist `scripts/hide.py`, im Crawler-Container (er hält die schreibende Verbindung; der Server öffnet den Index nur lesend):

```
docker compose exec crawler python scripts/hide.py hide <id> [<id> ...] [--reason "generischer Grund"]
docker compose exec crawler python scripts/hide.py unhide <id> [<id> ...]
docker compose exec crawler python scripts/hide.py hide-source decision:Widerspruch
docker compose exec crawler python scripts/hide.py hide <id> --purge --yes-really --reason "Löschbegehren"
docker compose exec crawler python scripts/hide.py vacuum    # nur der Abschluss-Schritt, falls er beim Löschen scheiterte
docker compose exec crawler python scripts/hide.py list
```

- **Ausblenden ist keine Löschung.** Ein ausgeblendetes Dokument erscheint in keiner Tool-Antwort, bleibt aber mit Text im Index (Tabelle `document_versions`) und in Backups. Ausblenden überlebt neue Crawl-Läufe.
- **`--purge --yes-really` löscht aus dem Index und aus den Datenbankdateien**: Dokument, Abschnitte und alle gespeicherten Versionen werden gelöscht, danach wird der Volltextindex zusammengeführt (`optimize`, sonst bleiben die Wörter im Index), die Datenbank per `VACUUM` neu geschrieben und das WAL abgeschnitten (`wal_checkpoint(TRUNCATE)`, in dieser Reihenfolge; freigegebene Seiten werden überschrieben). Ein Test prüft auf Byte-Ebene, dass ein gelöschtes Wort weder in der Datenbank noch im WAL steht. Scheitert der Abschluss (Datenbank beschäftigt), meldet `hide.py` das; dann `hide.py vacuum` wiederholen, solange der Crawler nichts schreibt. Ein Vermerk (`purged:<id>`, nur Datum) verhindert, dass der Crawler das Dokument wieder holt. **Alle früher erstellten Backups und die Kopie auf dem PC des Betreibers enthalten den Text weiterhin**, bis sie rotiert bzw. von Hand gelöscht sind; Dateisystem-Snapshots und Speicherplatz-Remanenz auf dem Datenträger sind nicht erfasst.
- `hide-source` blendet nur den **aktuellen Bestand** einer Quelle aus (z. B. `decision:Widerspruch`, `guideline:patente`); später eingelesene Dokumente bleiben sichtbar, bis der Befehl erneut läuft. Ein dauerhaftes Abschalten einer Quelle wäre eine Code-Änderung im Crawler (nicht umgesetzt).
- Der Grund (`--reason`) und das Datum landen im Audit-Eintrag `hidden_log:<id>` der Meta-Tabelle. Keine Personendaten in den Grund schreiben. `hide.py` gibt nur Anzahlen und IDs aus, nie Texte.
- `sources_overview` zeigt je Quelle die Zahl ausgeblendeter Dokumente (`hidden`).

## Anbindung an den Edge-Host (Stand 06.12.2026)

Die Listen auf dem Edge-Host sind fest eingetragen. **Erledigt** sind: Deploy-Sammelskript (nur bei Nennung), externe Probe (`/health` und `/status`), Site-Datei `sites/smeargle.caddy` und die Einträge in der Host-Betriebsdokumentation (Application, Ressourcenbudget, Host-Jobs, Probing, Datenregister). **Offen:** Release-Skript (Bezug der CI-Images) und Backup-Pull (erst, wenn ein Backup existiert). Die ursprünglichen Vorlagenzeilen, zur Orientierung:

- Deploy-Sammelskript: `SMEARGLE_DIR="${SMEARGLE_DIR:-/opt/smeargle}"`, in `script_for`: `smeargle) echo "$SMEARGLE_DIR/deploy/deploy.sh" ;;`, in `dir_of`: `smeargle) echo "$SMEARGLE_DIR" ;;`. Nur bei Nennung ausführen, da der Image-Pfad `IMAGE_SOURCE=load IMAGE_FILE=...` braucht.
- Release-Skript: Eintrag `smeargle` (Repo-Pfad, Branch `main`, Server-Aufruf des Deploy-Sammelskripts mit `smeargle`). Der Bezug der CI-Images (`gh run download`) ist ein eigener Schritt, den das Release-Skript bisher nicht kennt.
- Externe Probe: `https://<host>/health` (200 JSON `{"status":"ok",...}`) und `https://<host>/status` (200 = Crawler in Ordnung, 503 = Alarm; siehe «Überwachung und Alarme»).
- Backup-Pull: Zeile erst, wenn ein Backup existiert (`/var/backups/smeargle`).
- Host-Betriebsdokumentation: Einträge in Application, Ressourcenbudget (server 256m/0.5, crawler 768m/0.5), Host-Jobs (Backup), Probing und im Datenregister (oben). Der Konsistenztest des Edge-Hosts schlägt fehl, wenn eine `sites/*.caddy`-Datei oder ein Hostname in der Betriebsdokumentation fehlt: Site-Datei und Dokumentation im selben Änderungsschritt eintragen.

## Erster Lauf: Hinweise

- Der erste Widerspruch-Ingest dauert wegen 5 s Abstand je Anfrage **mehr als 6 Stunden**; der Crawler läuft im Loop weiter, `sources_overview` zeigt den Stand. Die erste Ingestion einer Quelle ist Baseline, nicht «News»: Solange der Erstlauf einer Quelle läuft (`baseline=false` in `sources_overview`), liefert `list_updates` für diese Quelle nichts.
- Die **drei Richtlinien-PDFs** (Marken, Patente, Designs) nach dem ersten Lauf von Hand prüfen (Abschnittsgrenzen, Text vollständig) und die **Ausgabedaten/Versionen** der Editionen mit den Originalen vergleichen; bei Auffälligkeiten den Bestand der Quelle ausblenden (`scripts/hide.py hide-source guideline:<area>`, siehe «Ausblenden und Löschen»; es gibt keinen Schalter pro Quelle).
- Linux-only-Tests (POSIX-Modus 600 der Key-Datei, `fcntl`-Lock des Crawlers) laufen unter Windows nicht aussagekräftig: In CI läuft `pytest` auf Ubuntu und zusätzlich im Image (Ziel `test`, `docker run --rm smeargle-test:ci`).
- Crawler manuell einmal: zuerst `docker compose stop crawler` (der Loop-Container hält den Lock im geteilten Volume, ein zweiter Lauf endet mit Exit-Code 3), dann `docker compose run --rm crawler python -m smeargle.crawler`, danach `docker compose up -d crawler`.

## Festes Crawl-Fenster (`CRAWL_WEEKDAY`, `CRAWL_HOUR`)

Optional in `.env.crawler`. Ohne `CRAWL_WEEKDAY` (leer) wird jede Quelle 7 Tage nach ihrem letzten erfolgreichen Abschluss neu geholt, zu keiner festen Zeit. Mit `CRAWL_WEEKDAY` (0 = Montag … 6 = Sonntag) und `CRAWL_HOUR` (Stunde in **UTC**, Standard 3) erfolgt die wöchentliche Aktualisierung nur in diesem Fenster, z. B. `6` und `5` = sonntags 05:00–05:59 UTC (ein anderer Job auf dem Host läuft sonntags 03:xx UTC; Smeargle soll sich nicht damit überschneiden). Erlaubt sind nur Ziffern (führende Nullen zulässig, kein Vorzeichen); ungültige Werte (Wochentag ausserhalb 0..6, Stunde ausserhalb 0..23) verhindern den Start des Crawlers mit einer Fehlermeldung im Log. Ist nur `CRAWL_HOUR` gesetzt, gilt kein Fenster; der Crawler warnt beim Start im Log.

- Eine sauber abgeschlossene Quelle wird im ersten Fenster geholt, das mindestens 2 Tage nach ihrem Abschluss beginnt. Ein Lauf, der erst Stunden nach Fensterbeginn endet, verschiebt die nächste Woche also nicht, und zwischen zwei Aktualisierungen liegen höchstens 7 + 2 = 9 Tage, weniger als `STALE_DAYS` (10): Im Normalbetrieb wird `/status` nie `stale`. Ob das Fenster offen ist, wird einmal pro Durchgang entschieden; ein langer Lauf schliesst es für die folgenden Quellen nicht. Öffnet sich das Fenster während eines Durchgangs (z. B. Wiederholung 04:59 bis 05:01) oder wird eine Quelle währenddessen im Fenster fällig, folgt sofort danach ein Fenster-Durchgang, auch wenn das Fenster inzwischen zu ist.
- **Ausgenommen** sind der Erstlauf (Quelle noch nie abgeschlossen oder Backfill offen) sowie fehlgeschlagene, abgebrochene oder unterbrochene Läufe: Sie laufen wie bisher sofort bzw. mit dem Backoff (1 h, verdoppelnd bis 24 h), zu jeder Zeit.
- **Neustart mitten in einer Aktualisierung** (Deploy, Container-Neustart): Der unterbrochene Durchgang wird innerhalb einer Stunde fortgesetzt, auch ausserhalb des Fensters (Merker `crawler:attempt_open:<Quelle>`).
- **Sicherheitsnetz 9 Tage:** Eine sauber abgeschlossene Quelle ist spätestens 9 Tage nach ihrem Abschluss fällig, auch ausserhalb des Fensters. Das gilt bei einem **verpassten Fenster** (Crawler oder Host zur Fensterzeit nicht in Betrieb), beim **Einschalten oder Verschieben** des Fensters und beim **Update** auf diese Version mitten in der Woche: Die Quelle wird dann nach 9 Tagen geholt und ist danach wieder im Fenster-Rhythmus. Im Normalbetrieb kommt das Fenster immer zuerst. `/status` meldet `stale` (503, Alarm der Probe) erst, wenn der Crawler länger als `STALE_DAYS` (Standard 10 Tage) ohne erfolgreichen Abschluss bleibt, z. B. bei einem längeren Ausfall oder dauerhaften Fehlern; nach einem Ausfall `/status` prüfen und bei Bedarf einen Lauf von Hand anstossen (siehe «Erster Lauf: Hinweise», «Crawler manuell einmal»).
- Im Regelfall liegt der Abschluss am Fenstertag, das nächste Fenster kommt nach 7 Tagen, und für Wiederholungen bleiben 3 Tage bis zur Stale-Grenze. Ausnahme: Wurde eine Quelle knapp weniger als 2 Tage vor einem Fenster abgeschlossen (z. B. Freitag nach einer Wiederholung), ist sie erst nach rund 9 Tagen dran; scheitert diese Aktualisierung, bleibt etwa ein Tag, danach kommt zur Fehlermail eine zweite (`stale:<Quelle>`).

## Abweichungen von der Spec

Die vollständige Liste steht in `docs/rulings.md`. Wichtigste Abweichung: **Markenprüfung (Spec Abschnitte 3, 8, 10a, «Prüfung») ist nicht Teil von v1.** Es gibt keine Quelle dafür, `type` kennt nur Löschung und Widerspruch, `sources_overview` führt die Lücke unter `not_included`. Die Spezifikation selbst wurde nicht geändert.

## Freigabe-Gate (Recht)

Betrieb mit dem Betreiber als einzigem Nutzer ist erlaubt. **Vor dem ersten Key für eine externe Person** muss die Rechtsprüfung vorliegen (Spezifikation `docs/superpowers/specs/2026-12-05-smeargle-ige-mcp-design.md`, Abschnitte 4, 10a und 12; Checkliste im Plan). Die Prüfung erfolgt durch die zuständige Fachstelle nach Schweizer Recht; dieses Dokument ersetzt sie nicht.

## Wartung

- Update: `IMAGE_SOURCE=load IMAGE_FILE=... deploy/deploy.sh` (Rollback stellt nur das Image zurück, nicht die Daten).
- Logs: `docker compose logs --tail 100 server|crawler` (10 MB x 3).
- Der Crawler hat keinen Healthcheck; Lauf-Stand über `sources_overview` und `/status` (Alarmierung: Abschnitt «Überwachung und Alarme»).
- **Richtlinien-Ausgaben, URLs vor dem 01.01.2027 prüfen:** Die drei PDF-URLs in `smeargle/ingest.py` (`GUIDELINE_SOURCES`) sind fest eingetragen; neue URLs werden nicht automatisch gefunden. Das IGE kündigt für Marken, Patente und Designs neue Ausgaben per 01.01.2027 an. Bis dahin auf den IGE-Seiten (Marken, Patente, Design, «Dokumente und Links») die aktuellen PDF-Links prüfen und `GUIDELINE_SOURCES` samt `edition` anpassen. Der Crawler liest die Ausgabe vom Deckblatt (`Bern, 1.1.2026`), speichert sie (`edition`, `edition_source` = `pdf` oder `config`) und gibt sie in `search_guidelines`, `get_guideline_section` und `sources_overview` aus. Ändert sich das Datum auf dem Deckblatt des geholten PDF, schreibt der Crawler eine Warnung ins Log (`new edition`): `docker compose logs crawler | grep "new edition"`. Schlägt der Abruf fehl (z. B. HTTP 404 nach Ablösung), zeigt `sources_overview` einen Fehler und `last_successful_fetch`; der alte Text bleibt bis dahin abrufbar.

## Landing-Seite (`GET /`)

Die Anleitung liegt in `smeargle/web/index.html` (Paketdaten, in `pyproject.toml` unter `package-data` eingetragen und damit im Wheel und im Image). Sie wird beim Start einmal gelesen; `__MCP_URL__` wird durch `PUBLIC_URL` + `/mcp` ersetzt (ohne `PUBLIC_URL`: `http://localhost:8000/mcp`). Änderungen: Datei bearbeiten, `tests/test_landing.py` laufen lassen, neues Image deployen (Neustart nötig). Fehlt die Datei, antwortet `/` mit einem kurzen Text.
