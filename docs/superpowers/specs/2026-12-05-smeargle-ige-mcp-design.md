# Project Smeargle: MCP server for IGE/IPI decisions and guidelines (Design)

Stand: 05.12.2026. Status: Entwurf zur Freigabe. Kennzeichnung: **[Entscheid]** = vom Betreiber entschieden, **[Annahme]** = Annahme des Autors, **[Recherche]** = auf ige.ch gelesen, nicht rechtlich beurteilt, **[offen]** = ungeklärt.

## 1. Zweck

Ein read-only MCP-Server (Streamable HTTP), der IP- und Markenrechtsspezialisten (als Zielgruppe, nicht für ein bestimmtes Unternehmen) erlaubt, Entscheidungen und Richtlinien des Eidg. Instituts für Geistiges Eigentum (IGE) über einen KI-Agenten zu durchsuchen. **[Entscheid]** Gesucht wird nach **Inhalten und Argumentationen** (z. B. Gleichartigkeit von Waren, Gebrauch in abweichender Form), nicht nach Zeichen oder Aktenzeichen.

Es gibt keine IGE-API und keinen Bulk-Feed für Entscheide. **[Recherche]** IGE-Entscheide sind nicht in opencaselaw.ch. Referenzdesign: opencaselaw.ch (Suche, Entscheid abrufen, Zitat auflösen) und ein bestehendes Projekt (MCP, SQLite-Volltext, Crawler-Container).

## 2. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele**
- Volltextsuche über Abschnitte (Sachverhalt, Erwägungen, Dispositiv) von IGE-Marken-Entscheiden in DE/FR/IT. **[Entscheid]**
- Zugang zu den IGE-Richtlinien für Marken, Patente und Designs. **[Entscheid]**
- Jeder Treffer liefert Quelle, Original-Link, Sprache und Hinweis «kein Rechtsrat, Original prüfen».

**Nicht-Ziele (v1)**
- Kein Markenregister, keine Bildähnlichkeitssuche (kommt in v2, siehe 9). **[Entscheid]**
- Keine Entscheide von Gerichten (BGer, BVGer, BPatGer, kantonal): das IGE publiziert sie nicht, und opencaselaw.ch deckt sie laut Betreiber ab. **[Recherche/Annahme]**
- Keine Entscheide zu Patenten, Designs oder Urheberrecht: auf ige.ch nicht gefunden. **[Recherche]**
- Keine Übersetzung durch den Server (überlässt der Agent). **[Entscheid]**
- Keine Embeddings in v1 (siehe 5). **[Entscheid]**
- sic! online (legalis.ch): nicht in v1, weil Zugang und Nutzungsbedingungen unklar sind. **[Entscheid]**

**Anti-Ziele (wäre ein Misserfolg, auch wenn es technisch läuft)**
- Der Server erfindet oder verändert Entscheide oder Zitate. Es werden nur extrahierte Originaltexte ausgegeben.
- Der Server hält IGE-Seiten schneller oder öfter ab, als robots.txt erlaubt.
- Zugangsdaten stehen im Code, in Prompts oder in Git.
- Der Index enthält Inhalte, die das IGE nicht veröffentlicht hat.

## 3. Quellen v1

| Quelle | Format | Stand der Recherche |
|---|---|---|
| Löschungsverfahren wegen Nichtgebrauchs (Seiten DE/FR/IT, eine gemeinsame Liste «seit 1.1.2017»; PDFs unter `/fileadmin/user_upload/schuetzen/marken/{d,f,i}/loeschungsverfahren/`) | HTML-Liste + PDF | **[Recherche]** Die Ordner `/d/ /f/ /i/` sind kein verlässlicher Sprachindikator; gleiche Datei kann unter verschiedenen Ordnern liegen. Einträge können doppelt erscheinen (z. B. Nr. 104712) und den Vermerk «noch nicht rechtskräftig» tragen. Anzahl nicht verifiziert (Schätzung ~110–120, unbestätigt). |
| Prüfungshilfe `ph.ige.ch` (Markenprüfung: Leitentscheide, Prüfungsregeln; Widerspruchsentscheide seit 2008) | Web-Oberfläche, keine API | **[Recherche]** Widerspruchssuche hat Sprachfilter (alle/DE/FR/IT), Markenprüfung nicht. Zugriffsweg (Formular/Export/Detailseiten), Volumen und Format der Entscheide sind **[offen]** und müssen vor der Ingestion geklärt werden. `ph.ige.ch/robots.txt` liefert 404 (keine ausdrücklichen Regeln, ersetzt keine Erlaubnis). |
| Richtlinien Marken (Ausgabe 2026), Patente (Sachprüfung; Teile 1–4), Designs (Teile 1–3) | PDF | **[Recherche]** URLs bekannt, Textlayer und ältere Versionen **[offen]**. |

Sprache jedes Dokuments: Verfahrenssprache des Originals. Keine Übersetzungen publiziert (nicht ausdrücklich bestätigt). **[Recherche]** Sprache wird aus Dokumenttext/Linktext bestimmt, nicht aus dem Ordner. **[Annahme]**

## 4. Rechtliche und Datenschutz-Rahmenbedingungen

- **Urheberrecht [Entscheid/Annahme]:** Der Betreiber geht davon aus, dass Entscheide von Behörden nach Art. 5 URG nicht geschützt sind und der Volltext deshalb ingestiert und weitergegeben werden darf. Das IGE-Impressum enthält allgemein einen Copyright-Hinweis (Reproduktion nur mit schriftlicher Zustimmung der Rechteinhaber) und keine Aussage zu Entscheiden, Scraping oder KI-Nutzung. **[Recherche]** Die Richtlinien sind keine Entscheide; ob Art. 5 URG sie erfasst, ist **[offen]**. Prüfung durch die zuständige Fachstelle empfohlen und als Pflicht-Folgeaufgabe vor öffentlichem Betrieb festgehalten.
- **Crawling:** robots.txt `www.ige.ch`: `Crawl-delay: 5`; gesperrt u. a. `/datensatzsammlung`, `*my-ip-search/`, `*tx_indexedsearch*`, `/index.php?eID=*`, `/fileadmin/user_upload/no-index/`, einige `/fileadmin/_migrated/…`. **[Recherche]** Der Crawler hält mindestens 5 s Abstand **technisch erzwungen** (kein Verlass auf Disziplin), identifiziert sich mit eigenem User-Agent samt Kontakt, prüft robots.txt vor jedem Lauf und bricht bei Änderungen der Regeln ab. Bei unklaren Bedingungen: anhalten und beim Betreiber nachfragen.
- **Personendaten (revDSG) [Entscheid]:** Gespeichert wird nur, was das IGE veröffentlicht hat, unverändert (siehe 10a). Der Betreiber geht davon aus, dass das IGE vor der Publikation anonymisiert; das ist nicht geprüft. Der Server maskiert nichts. Löschbegehren und Fehler werden über das Ausblenden per ID behandelt. Hinweis: Die Gerichtsentscheide-Seite des IGE nennt Datenschutzgründe dafür, Gerichtsentscheide nicht an Dritte weiterzugeben **[Recherche]**; das betrifft andere Dokumente als die Quellen von v1, bleibt aber ein Grund, Löschbegehren ernst zu nehmen. Das Risiko trägt der Betreiber.
- **Haftung/Hinweise:** Der Server nennt den Betreiber (Privatperson, keine Organisation), die Quelle und «kein Rechtsrat».
- **Keine Zugangsdaten** im Code oder in Prompts; alle Secrets in Umgebungsvariablen bzw. Env-Dateien ausserhalb von Git.

## 5. Suche

**[Entscheid]** v1 ist **SQLite FTS5 (BM25)** über Abschnitte, ohne Embeddings. Der Agent formuliert die Suche selbst, auch mehrsprachig und mit Synonymen; die Tool-Beschreibungen weisen ihn dazu an. Sprachfilter pro Dokument. **[Annahme]** Über Sprachgrenzen hinweg findet der Agent nur, wenn er in mehreren Sprachen sucht.

**Vorbereitung für später [Entscheid]:** Abschnitte sind die eigene Einheit mit stabilen IDs; der extrahierte Rohtext wird aufbewahrt, damit Vektoren später ohne erneutes Abrufen berechnet werden können. Embeddings werden nur ergänzt, wenn eine Liste echter Beispielfragen zeigt, dass die Stichwortsuche zu viel verpasst. Eine solche Liste (Fragen, die ein Spezialist stellen würde, mit erwartbaren Treffern) wird in v1 als Akzeptanztest aufgebaut. **[Annahme]** Ressourcen sind knapp (siehe 6), ein Modell wird nach Messung entschieden.

## 6. Hosting und Betrieb

**[Entscheid]** Läuft auf dem Server des Betreibers (geteilt mit rund 10 Containern; Docker-Build-Cache gross, Plattenplatz knapp) **[Recherche in der Host-Betriebsdokumentation, Stand 05.12.2026]**. Konventionen des gemeinsamen Edge-Hosts (Caddy), die der Server erfüllen muss:

- Eigenes Compose-Projekt (`name:` explizit), tritt dem externen Netz `edge` bei, publiziert keine Ports.
- `mem_limit`, `cpus`, `restart: unless-stopped`, Log-Rotation, nicht-root, `read_only`, `tmpfs /tmp`, `cap_drop ALL`, `no-new-privileges`.
- `GET /health` (200 JSON, prüft echte Abhängigkeiten, keine Auth).
- Site-Datei `sites/<name>.caddy` im Edge, DNS-Eintrag beim DNS-Anbieter «DNS only», Rate-Limit-Zonen mit Präfix, Landing-Link erst nach Erreichbarkeit.
- Deploy-Skript im eigenen Repo nach dem Deploy-Vertrag des Edge-Hosts (Preflight, Rollback-Image, Start, Healthcheck), Anbindung an das Release-Skript des Hosts, CI mit Tests, Images in CI bauen und nicht auf dem Host (Build-Cache).
- Daten-Register-Eintrag (revDSG), Backup mit Kopie ausserhalb des Hosts.
- Eigenes **Git-Repo ab Tag 1**. **[Annahme]** (Das Vorbildprojekt ist die Gegenbeispiel-Lücke.)
- Zwei Container: Server (MCP) und Crawler/Indexer (Loop oder Timer, kein Port), geteiltes Volume mit dem SQLite-Index. **[Annahme]** nach dem Vorbildprojekt.

Hostname, Projektname und Compose-Name legt der Builder fest, im Einklang mit der Host-Betriebsdokumentation **[offen: Subdomain wählt der Betreiber]**.

## 7. Aktualisierung

**[Entscheid]** Wöchentlicher Lauf. Der Crawler prüft die Listen auf neue oder geänderte Entscheide (inkl. Rechtskraft-Status), holt nur Neues, hält 5 s Abstand, identifiziert sich, behandelt Duplikate. Richtlinien werden bei neuer Version neu eingelesen (Versionen werden aufbewahrt). `list_updates` zeigt Neues; die erste Ingestion einer Quelle ist Baseline, nicht «News» (wie im Vorbildprojekt). Der Zustand des Index ist über `sources_overview` sichtbar.

## 8. Zugang und Tools

**Zugang [Entscheid]:** Ein API-Key pro Nutzer (Header `x-api-key`), auf dem Server nur als Hash in einer Datei/einem Volume ausserhalb von Git. Ein Verwaltungsskript legt Keys an, sperrt sie und listet sie. Die Prüfung steckt hinter einer einzigen Schnittstelle, damit ein späterer Wechsel (gemeinsamer Key, offen, OAuth) ein Modulaustausch ist. Rate-Limit pro Key. Logs enthalten Key-ID und Tool-Namen, **keine** Suchtexte. **[Annahme]**

**Tools (nur lesend) [Entscheid]:**

| Tool | Zweck |
|---|---|
| `search_decisions(query, language?, type?, year_from?, year_to?, limit?)` | Volltextsuche über Abschnitte mit Snippets; `type` = Widerspruch, Löschung, Prüfung |
| `get_decision(id, offset?, max_chars?)` | Entscheidtext, paginiert, mit Original-Link, Sprache, Rechtskraft-Status |
| `list_decisions(type?, year?, language?, query?)` | Liste nach Metadaten |
| `resolve_citation(text)` | «Entscheid Nr. 104712» u. ä. zu ID |
| `search_guidelines(query, area, language?)` | Suche in Richtlinien (Marken, Patente, Designs) |
| `get_guideline_section(id, offset?, max_chars?)` | Abschnitt einer Richtlinie mit Version |
| `list_updates(since?)` | Neues/Geändertes seit Datum |
| `sources_overview()` | Quellen, Anzahl Dokumente, Stand des Index |

Filter wie Nizza-Klasse oder Widerspruchsnummer nur, wenn sie sich zuverlässig aus den Dokumenten lesen lassen. **[Annahme, ungeprüft]** Jeder Treffer trägt Quelle, Original-Link und Hinweis «kein Rechtsrat». Zitierformat und Entscheid-IDs werden aus den Originalen abgeleitet, nie erfunden.

## 9. v2 (nicht Teil des ersten Plans)

Markenregister mit Bildern **[Entscheid]**: Der Server liefert Daten und Filter (Nizza-Klasse, Wiener Klassifikation, Wortbestandteil, Status) und gibt Zeichenbilder als Bild-Inhalt zurück; **der Agent vergleicht**, der Server hat keine Ähnlichkeitslogik. Quelle voraussichtlich die Swissreg-API (Marken und Patente; Designs nicht enthalten), kostenlos nach Unterzeichnung von Nutzungsbedingungen **[Recherche, Bedingungen nicht gelesen]**; Bildrechte liegen bei den Markeninhabern. Verknüpfung Entscheid ↔ Marke über Nummern, falls zuverlässig extrahierbar **[offen]**. Machbarkeit der Bildübergabe in MCP-Clients ist **[offen]**.

Mögliche spätere Quellen: sic! online (nach Klärung), Newsletter «Juristische Informationen», Aufsichtsverfügungen über Verwertungsgesellschaften.

## 10. Qualitäts- und Prozessvorgaben

- Test-first für jede Aufgabe. Fixtures stammen aus echten Dokumenten (Auswahl wenige, klein, Rechtsfrage der Veröffentlichung beachten); **keine Netzaufrufe in Unit-Tests**. Crawler-Tests laufen gegen gespeicherte Fixtures.
- Akzeptanztest: Liste echter Beispielfragen (siehe 5).
- Ergebnisse des Servers sind vor Verwendung durch Fachpersonen zu prüfen; der Server nennt das in Tool-Beschreibung und Landing-Seite.
- Ein Nutzer-Hinweis, dass keine Kundendaten oder Zugangsdaten in Anfragen gehören.
- Vor Crawling-Beginn wird die Zugriffsprüfung (robots.txt, Bedingungen) erneut gelesen und das Ergebnis im Repo dokumentiert.

## 10a. Festlegungen des Autors (Annahmen, bitte prüfen)

- **Referenz für den Betrieb:** Die Host-Betriebsdokumentation ist die Spezifikation der Host-Konventionen; der Builder darf sie lesen. Vorbild für Aufbau und Tools: ein bestehendes MCP-Projekt (README, `server.py`, `crawler.py`, `store.py`). Dessen `.env`-Dateien werden nicht gelesen oder kopiert.
- **Freigabe-Gate (Rechtsprüfung):** Crawl und Betrieb mit dem Betreiber als einzigem Nutzer sind erlaubt (Entscheid des Betreibers zum Volltext). Vor dem **Ausstellen des ersten Keys an eine externe Person** muss die Rechtsprüfung (Abschnitt 12, Punkt 1) vorliegen. Der Plan enthält dafür eine explizite Checkliste-Aufgabe; Richtlinien lassen sich pro Quelle per Flag ausblenden.
- **Personendaten [Entscheid des Betreibers]:** Texte werden **unverändert** gespeichert, so wie das IGE sie veröffentlicht hat; es gibt keine Maskierung und keine eigene Stichprobenprüfung. Begründung des Betreibers: Das IGE anonymisiert vor der Publikation. Das ist eine Annahme des Betreibers und nicht von uns geprüft. Einzelne Entscheide lassen sich per ID ausblenden (Löschbegehren, Fehler in der Quelle).
- **Widerspruchsentscheide `ph.ige.ch` [Entscheid des Betreibers]:** Ein Spike **vor** dem Bau des Crawlers klärt nur den Zugriffsweg (Detailseiten, Formular, Export, Volumen, Format, Nutzungshinweise) und stoppt bei Unklarheit mit Rückfrage an den Betreiber. Scheitert der Spike, startet v1 mit Löschungsentscheiden und Richtlinien; das Tool-Schema bleibt dasselbe (`type=Widerspruch` liefert dann keine Treffer und `sources_overview` sagt das).
- **Rechtskraft und Dubletten:** Nicht rechtskräftige Entscheide werden indexiert und mit `rechtskraft` markiert (Wert aus dem Listeneintrag; Änderung des Status gilt als Update in `list_updates`). Die ID eines Entscheids ist seine Verfahrens-/Entscheidnummer aus dem Original; erscheint dieselbe Nummer mehrfach (z. B. 104712 mit zwei Daten), gilt der jüngste Eintrag als aktuell, frühere bleiben als Version erhalten. Bei Prüfungs-/Leitentscheiden ohne Nummer wird die ID aus der Quelle abgeleitet und im Fixture belegt.
- **Sprache:** Pro Dokument wird die Hauptsprache aus dem Text erkannt (Linktext als Hinweis), bei Mischsprache gilt die Sprache des Entscheid-Hauptteils. Eine seltene Fehlklassifikation ist akzeptabel; das Sprachfeld darf `unknown` sein, und Filter nach Sprache schliessen `unknown` nicht aus.
- **Last und Budget (Richtwerte, vom Betreiber freigegeben und ausdrücklich nicht strikt; der Builder darf begründet abweichen und misst nach):** Annahme: weniger als etwa 20 Nutzer, wenige parallele Anfragen. Budgets wie im Vorbildprojekt: Server 256 MB / 0,5 CPU, Crawler 768 MB / 0,5 CPU; Plattenbudget für Rohtext, PDFs und Versionen vorläufig höchstens 2 GB (wird nach der ersten Ingestion gemessen und angepasst). Text-Extraktion/OCR läuft im Crawler-Container auf dem Host (nicht im Server) und nur im wöchentlichen Lauf.
- **Beispielfragen:** Der Builder entwirft 15–20 Fragen aus dem Entscheid-Korpus; der Betreiber prüft und ergänzt sie, bevor der Akzeptanztest als bestanden gilt.

## 11. Dem Builder überlassen

Sprache und Frameworks (Python wie im Vorbildprojekt ist naheliegend **[Annahme]**), PDF-Textextraktion und OCR-Entscheid, Chunking-Regeln pro Dokumenttyp, Schema des Index, Ablauf der Key-Verwaltung, Namen der Subdomain/Projekte (mit Betreiber abgestimmt), Aufbau der Beispielfragen, Wahl der Fixtures, Aufteilung in Tasks.

## 12. Offene Punkte (für Betrieb, nicht für den Start)

1. Rechtsprüfung (Art. 5 URG für Entscheide und Richtlinien, automatisierte Auslesung, Weitergabe an Dritte) durch Fachstelle; schriftliche Klärung mit dem IGE.
2. Personendaten (revDSG): Entscheid steht (unverändert speichern, Annahme der IGE-Anonymisierung); offen bleibt nur die Bestätigung durch die zuständige Fachstelle und der Ablauf bei Löschbegehren.
3. Zugriffsweg und Umfang der Widerspruchsentscheide in `ph.ige.ch`: Spike vor dem Crawler-Bau (siehe 10a).
4. Textlayer und Versionen der Richtlinien-PDFs.
5. Verfügbarkeit von Ressourcen auf dem Host (RAM, Platte) unter Last.
6. Bei sic! online: Bedingungen und Zugang, falls später gewünscht.
