# Spike: Zugriff auf Widerspruchsentscheide in `ph.ige.ch` (Task 6)

Stand: 05.12.2026. Kein Produktcode. Alle Abrufe nur über `smeargle.fetch.PoliteClient` (`allow_missing_robots=True`, 5 s Abstand, Kontakt per Umgebungsvariable). Dieses Dokument ist ein Zwischenergebnis; Aussagen sind vor Verwendung durch die zuständige Fachstelle zu prüfen.

## GATE-Verdikt: UNCLEAR (technisch: Zugriff machbar, siehe «Ergebnis POST-Spike»; Rechts-/Datenschutzfragen offen)

Der Zugriff ist **nicht eindeutig zulässig** und technisch **nicht ohne Weiteres mit dem bestehenden Client möglich**. Gründe:

1. Die Oberfläche ist eine zustandsbehaftete JSF/PrimeFaces-Anwendung. Treffer und Detailansichten entstehen nur nach POST (Formular mit `javax.faces.ViewState`). Auf der per GET erreichbaren Seite gibt es keine Links auf Entscheide.
2. Der einzige dokumentierte «Export» ist ein PDF der Trefferliste (per POST ausgelöst), kein Export einzelner Entscheide oder ganzer Bestände.
3. Die Rechtlichen Hinweise des IGE verlangen für die «Reproduktion jeglicher Elemente» die vorgängige schriftliche Zustimmung. Das ist für eine Volltext-Ingestion nicht geklärt (deckt sich mit Rechtsprüfung, Spec Abschnitt 12 Punkt 1).
4. Ob die Entscheide überhaupt als direkte Dokumente (HTML/PDF) mit stabilen URLs vorliegen, konnte ich **nicht feststellen**; dazu wäre mindestens ein POST nötig gewesen (siehe unten, bewusst nicht ausgeführt).

Ein Weg über undokumentierte interne Endpunkte wurde **nicht** begangen. Gemäss Gate: hier anhalten, Betreiber fragen. Tasks 7 bis 14 laufen weiter, Task 16 entfällt vorerst.

## Was abgerufen wurde

Insgesamt 6 Seiten (alle GET) plus die robots.txt-Prüfungen des Clients:

| Nr. | URL | Ergebnis |
|---|---|---|
| 1 | https://ph.ige.ch/ | 200, XHTML-Formular (JSF), Startseite der Prüfungshilfe |
| 2 | https://ph.ige.ch/static/ph/help/de/wi.xhtml | 200, Hilfe/Hinweise Widerspruch (von Seite 1 verlinkt) |
| 3 | https://ph.ige.ch/static/ph/help/de/mp.xhtml | 200, Hilfe/Hinweise Markenprüfung (von Seite 1 verlinkt) |
| 4 | https://ph.ige.ch/robots.txt | 404 (explizit abgerufen, Recheck) |
| 5 | https://www.ige.ch/de | 200, nur um den Link «Rechtliche Hinweise» zu finden |
| 6 | https://www.ige.ch/de/rechtliche-hinweise | 200, Nutzungsbedingungen/Copyright |

Zusätzlich lädt `PoliteClient.start()` bei jedem Skriptlauf `robots.txt` von `www.ige.ch` (5 Läufe), bei Läufen mit `ph.ige.ch` zusätzlich dessen robots.txt (404, vom Client toleriert). Der Status der robots.txt von `www.ige.ch` wurde nicht separat protokolliert; der Client hat sie akzeptiert (200, oder 404 mit `allow_missing_robots`). Es wurde **kein POST** gesendet und **keine Suche** ausgelöst.

## Antworten auf die Fragen

**Stabile Detail-URLs?** Nicht festgestellt. Die Startseite verlinkt nur auf Hilfeseiten. Das Formular postet an `/ph/index.xhtml` (`method="post"`, `action="/ph/index.xhtml"`, Feld `javax.faces.ViewState`). Im HTML der Startseite gibt es keine Entscheid-Links und keine Detail-URL-Muster. Ob Treffer nach einer Suche verlinkbar sind, ist offen.

**Direkte Entscheid-Dokumente (HTML/PDF)?** Offen. Hilfe (Widerspruch): «Mittels Schaltfläche „Export“ kann die Trefferliste als PDF exportiert werden.» Das betrifft die Trefferliste, nicht belegbar einzelne Entscheide. Die Startseite enthält Platzhalter-Icons für den Entscheidstatus (success/error/unknown), aber kein Dokument.

**Suche: Formular/POST oder Export?** Formular/POST (JSF/PrimeFaces 6.2.2, ViewState, Ajax). Sucheingaben laut Formular: Begriff, «Suchen in» (Zeichen/Bemerkungen/beides), Sprache, Nizza-Klassen, Entscheid-Status, Entscheid-Nr., Datum von/bis, «nur Leitentscheide», Themen. Ein dokumentierter, nicht-interaktiver Export (z. B. CSV, Sitemap, Feed) wurde nicht gefunden. `PoliteClient` kann nur GET; für POST bräuchte es eine Erweiterung der Komponente, die als einzige mit ige.ch spricht. Das habe ich nicht gebaut.

**Volumen seit 2008?** Keine Zahl auffindbar. Hilfe: «Sie enthält sämtliche seit 2008 erlassenen materiellen Widerspruchsentscheide des IGE.» Eine Anzahl wurde nicht ermittelt (dazu wäre eine Suche nötig); keine Schätzung.

**Sprachfilter?** Ja, in der Widerspruchssuche: «Das Drop-Down-Menu zu „Sprache“ erlaubt die Einschränkung der Suche auf die Sprache, in welcher der Entscheid des IGE erlassen wurde.» Optionen: alle, Deutsch, Französisch, Italienisch. (Markenprüfung hat keinen Sprachfilter, bestätigt die Recherche in der Spec.) Zusätzlich gibt es eine Oberflächensprache de/fr/it (Postback, nicht per URL).

**Nutzungs-/Rechtshinweise?**
- Prüfungshilfe-Hinweise (https://ph.ige.ch/static/ph/help/de/wi.xhtml): «Die Prüfungshilfe stellt keine Rechtsauskunft des IGE dar und ist unpräjudiziell für hängige Widerspruchsverfahren.» Ferner: «Das Institut behält sich das Recht vor, Änderungen oder Aktualisierungen des Inhalts der Datenbank bei Bedarf jederzeit vorzunehmen.» Kontakt: `tm.ph@ipi.ch`, 031 377 77 77 (so auf der Seite angegeben).
- Rechtliche Hinweise (https://www.ige.ch/de/rechtliche-hinweise): «Für die Reproduktion jeglicher Elemente ist die schriftliche Zustimmung der Urheberrechtsträger im Voraus einzuholen.» Und: «Durch das Herunterladen oder Kopieren von Inhalten […] werden keinerlei Rechte bezüglich der Inhalte übertragen.» Gleiche Seite: Haftungsausschluss für Richtigkeit/Aktualität.
- Ob diese allgemeinen Website-Hinweise auf amtliche Entscheide (Art. 5 URG) anwendbar sind, ist eine Rechtsfrage und nicht von mir beurteilt. Eigene `ph.ige.ch`-spezifische Nutzungsbedingungen habe ich nicht gefunden (nicht abschliessend gesucht).

**Rechtskraft-Information?** Nein, ausdrücklich nicht. Disclaimer: «Der Eintrag in der Datenbank sagt Nichts darüber aus, ob ein Entscheid rechtskräftig ist. Es ist – ausser bei den Leitentscheiden – nicht gewährleistet, dass ein oberinstanzlicher Entscheid sichtbar ist.» Das Tool `get_decision` (Spec Abschnitt 8, «Rechtskraft-Status») kann für Widerspruchsentscheide daher voraussichtlich keinen Rechtskraft-Status aus dieser Quelle liefern; mindestens `unbekannt` mit diesem Hinweis. Themen sind nur Entscheiden nach dem 01.07.2014 zugewiesen.

**robots.txt:** `https://ph.ige.ch/robots.txt` liefert weiterhin **404** (Recheck am 05.12.2026). Keine ausdrücklichen Regeln; das ersetzt keine Erlaubnis. Die eingebaute Sperrliste des Clients enthält kein Muster, das `ph.ige.ch/ph/index.xhtml` blockiert.

## Beispiel-URLs

- Einstieg: https://ph.ige.ch/ (Formular, POST an `/ph/index.xhtml`)
- Hilfe Widerspruch: https://ph.ige.ch/static/ph/help/de/wi.xhtml
- Hilfe Markenprüfung: https://ph.ige.ch/static/ph/help/de/mp.xhtml
- Rechtliche Hinweise: https://www.ige.ch/de/rechtliche-hinweise
- Keine Entscheid-/Detail-URL ermittelt.

## Nicht bestimmt (ehrlich)

- Aussehen und Verlinkung der Trefferliste, Detailansicht, Dokumentformat und Stabilität von URLs.
- Anzahl Entscheide, Anteil je Sprache.
- Ob die Server-Seite eine Sitzung/ViewState-Bindung erzwingt, die dauerhaft verlinkbare Adressen verhindert.
- Ob das IGE automatisierte Abrufe der Datenbank toleriert (kein robots.txt, keine Aussage gefunden).
- Anonymisierung der Entscheide (Annahme des Betreibers laut Spec, hier nicht geprüft).

## Rückfragen (an Betreiber)

1. Darf der Spike **einen einzelnen** harmlosen Such-POST über eine minimale, ebenfalls höflich getaktete POST-Funktion des `PoliteClient` ausführen (z. B. eine Suche mit Entscheid-Nr.), nur um Trefferliste, Detailansicht und Dokumentlinks zu sehen? Das würde die Komponente erweitern und ist daher dein Entscheid.
2. Soll das IGE (`tm.ph@ipi.ch`) schriftlich gefragt werden: (a) Export/Bulk-Zugang oder Datenlieferung für Widerspruchsentscheide, (b) Erlaubnis zur automatisierten Auslesung und Wiedergabe von Volltext in einem MCP-Dienst, (c) stabile Detail-URLs, (d) Umgang mit Rechtskraft? Das wäre der sauberste Weg und deckt Rechtsprüfung Punkt 1 ab.
3. Welche Haltung gilt zur Klausel «schriftliche Zustimmung vor Reproduktion» der Rechtlichen Hinweise im Verhältnis zu Art. 5 URG? Bitte von der zuständigen Fachstelle (Recht) prüfen lassen.
4. Falls ein POST-basierter Zugriff im öffentlichen UI erlaubt wird: akzeptierst du, dass das nur über die dokumentierte Weboberfläche (ViewState, kein Reverse Engineering interner Endpunkte) und mit sehr geringem Volumen läuft, und dass der Export nur PDF-Trefferlisten liefert?
5. Soll bei negativem oder ausbleibendem Bescheid v1 wie in der Spec ohne Widerspruchsentscheide starten (`type=Widerspruch` ohne Treffer, `sources_overview` weist das aus)?

Hinweis: Alle Aussagen oben stützen sich ausschliesslich auf die sechs genannten Seiten und sind vor Verwendung zu prüfen.

## Ergebnis POST-Spike (05.12.2026)

Vorgehen: nur dokumentierte Weboberfläche, ein Such-POST, keine Ajax-/Interna-Endpunkte. Werkzeug: `docs/spikes/spike_ph.py` (einmaliger Spike, verschoben aus `scripts/`) (nur `PoliteClient`, Kontakt aus Umgebung, 5 s Abstand). Die Resultate wurden nicht im Repo abgelegt.

### Requests (insgesamt 10)

| Nr. | Request | Ergebnis |
|---|---|---|
| 1-3 | Lauf «form»: robots.txt `www.ige.ch`, robots.txt `ph.ige.ch`, GET `https://ph.ige.ch/` | 200 / 404 (toleriert) / 200, Formular + ViewState |
| 4-7 | Lauf «post»: dieselben drei Abrufe, dann 1 POST `/ph/index.xhtml` (Widerspruch, Sprache Deutsch, Suchbegriff leer, 4 Entscheid-Status-Boxen an, Button `oppositionSearch`) | 200, Trefferliste |
| 8-10 | Lauf «get»: robots.txt x2, 1 GET auf den von der Trefferliste selbst verlinkten Dokument-Link, frischer Client ohne Cookie/ViewState | 200, `application/pdf` |

Hinweis: Beim POST habe ich versehentlich den Namen des Hidden-Felds `tabView_activeIndex` ohne Präfix `phtoolForm:` gesendet (wirkungslos); die Suche lief trotzdem als Widerspruchssuche, da die Opposition-Felder und der Button `phtoolForm:tabView:oppositionSearch` gesetzt waren.

### Befunde

- **Suche:** normaler Formular-POST (kein Ajax) an `/ph/index.xhtml`. Der Suchknopf ist ein Standard-Submit. Nötig: Session-Cookie (JSESSIONID), `javax.faces.ViewState`, `phtoolForm=phtoolForm`, die Feldnamen `phtoolForm:tabView:inputTextOpposition`, `...textOptionOpposition` (REPRESENTATION | COMMENTS | REPRESENTATION_AND_COMMENTS), `...oppositionLanguageSelect` (ALL | GERMAN | FRENCH | ITALIAN), `...oppositionDecisionNumber`, `...oppositionDecisionFrom_input`, `...oppositionDecisionUntil_input`, Status-Checkboxen `...j_idt196:N:oppositionDecisionBox_input` (Index-ID ist generiert, kann sich ändern), Button `...oppositionSearch`. Auch ein leerer Suchbegriff mit Sprache Deutsch liefert Treffer.
- **Trefferliste:** HTML-Tabelle `phtoolForm:tabView:oppositionResults` mit Spalten widersprechendes Zeichen, angegriffenes Zeichen, Status-Icon (success/error/unknown), Bemerkung. Bemerkung: «Entscheid-Nr. <Link> (Datum TT.MM.JJJJ, Sprache)», «Betroffene Klassen», «Themen». Die Entscheid-Nr. ist der Link zum Dokument.
- **Umfang:** Anzeige «Ergebnis: 3.139 Treffer» (Deutsch, alle Status), «Seite 1 von 157», 20 Zeilen pro Seite (Auswahl 20/50). Das ist die Zahl der Treffer dieser einen Suche, keine Gesamtzahl über alle Sprachen.
- **Pagination:** PrimeFaces-Paginator (`oppositionResults_paginator_top`, `href="#"`), also Ajax mit ViewState. Nicht getestet (Stopp-Regel: Ajax nur wenn dokumentiertes UI; hier nicht nötig geprüft). Alternativ naheliegend: Suche in kleine Datums-/Entscheid-Nr.-Bereiche zerlegen, sodass eine Seite reicht. Das ist ungetestet.
- **Dokument-Links:** Format `https://ph.ige.ch/ph/api/data/<numerische id>/<40-stelliger Hex-Hash>`, absolut, im HTML der Trefferliste. Ohne Session und ohne ViewState abrufbar (Test mit frischem Client): 200, `application/pdf`, ca. 480 KB, 10 Seiten, PDF 1.4, Textebene vorhanden (Text extrahierbar). Ob die Links dauerhaft stabil sind, ist nicht belegt (nur einmal abgerufen). Keine separate HTML-Detailansicht gefunden; das Dokument ist die Detailansicht.
- **Anonymisierung: nicht vorhanden.** Das abgerufene PDF nennt Parteien mit Firmennamen und Adressen, Vertreter und Adressen, und als Gegenpartei eine natürliche Person mit Name und Privatadresse. Es handelt sich also um Personendaten (revDSG). Die Annahme «Entscheide sind anonymisiert» aus der Spec trifft auf diese Quelle nicht zu (Stichprobe n=1, ein Entscheid; Annahme: gilt allgemein).
- **Rechtskraft:** weiterhin nicht aus der Quelle ableitbar (siehe oben).
- Aus dem Dokument wurden keine Personendaten übernommen.

### Verdikt

Technisch: **machbar und stabil genug für eine einfache Ingestion**: ein Suchformular-POST (mit Session) liefert Trefferlisten mit direkten, sessionfreien PDF-Links. Es ist kein Reverse Engineering nötig. Die STOPP-Regel (nur fragile Zustandsansichten) greift nicht.

Rechtlich/Datenschutz: **offen, DONE_WITH_CONCERNS**. Die Entscheide enthalten nicht anonymisierte Personendaten, teils von Privatpersonen. Ein Volltext-Index und die Ausgabe über den MCP-Dienst sind ohne Anonymisierung ein revDSG-Thema und eine Frage der Reproduktionsklausel. Prüfung durch Recht/Datenschutz vor Task 16 nötig.

### Empfehlung für Task 16

1. Erst Rechts-/Datenschutzfreigabe einholen (insbesondere Umgang mit Personendaten der Parteien: Schwärzung/Pseudonymisierung vor Speicherung, oder nur Metadaten und Link statt Volltext).
2. Falls freigegeben: Crawler = GET `/` (Session + ViewState), POST Suche je Zeitfenster, Trefferliste parsen (Entscheid-Nr., Datum, Sprache, Klassen, Themen, Link), PDFs per Link laden und Text extrahieren. Nur über `PoliteClient.post/get`, 5 s Abstand (bei ca. 3'000+ Entscheiden ist der Bestandsaufbau eine Frage von Stunden).
3. Pagination vorab klein testen; Feldname `j_idt196` nicht fest verdrahten, sondern aus dem Formular lesen.
4. Pro Entscheid Metadaten + Link speichern; Personennamen vor Indexierung entfernen oder darauf verzichten.

### Rest-Unklarheiten

- Dauerhaftigkeit der PDF-Links und Verhalten bei Änderungen der Datenbank.
- Funktion des Paginators und der Status-/Datumsfilter (nicht getestet).
- Gesamtzahl über alle Sprachen/Status, Anteil je Sprache.
- Ob alle Entscheide ein PDF haben und ob es Dokumente ohne Textebene gibt (n=1).
- Rechtliche Zulässigkeit (Reproduktionsklausel, Art. 5 URG, revDSG für Parteidaten); Prüfung durch die zuständige Fachstelle.

## Nachtrag Task 16 (05.12.2026): Paginator und Sprachfilter getestet

Insgesamt 6 weitere Requests (robots.txt `www.ige.ch`, `ph.ige.ch`, Startseite, Such-POST Deutsch, 2 Paginator-Requests; danach Startseite + Such-POST Französisch). Alles über `PoliteClient`, nur die Abläufe der Weboberfläche.

- **Paginator:** PrimeFaces-DataTable-Ajax (`javax.faces.partial.ajax`, `behavior.event=page`, `<Tabelle>_first`/`_rows`/`_pagination`/`_encodeFeature`, aktuelles ViewState, Header `Faces-Request: partial/ajax`). Antwort: XML-`partial-response` mit den Zeilen der Seite (CDATA) und neuem ViewState. Seiten 2 und 3 lieferten je 20 neue Zeilen ohne Überschneidung.
- **Sprachfilter:** `GERMAN` 3139 Treffer (157 Seiten), `FRENCH` 1176 Treffer (59 Seiten); `ITALIAN` nicht abgefragt (gleicher Mechanismus).
- Zeilen sind nach Datum absteigend sortiert; Trefferzeile enthält Entscheid-Nr. (Link auf das PDF), Datum, Sprache, Klassen, Themen, Zeichen (Text oder Bild).
- Rechtskraft: weiterhin nicht verfügbar; Dokumente erhalten `rechtskraft = "unbekannt"`, `get_decision` liefert dazu einen Hinweis.
