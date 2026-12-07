# Akzeptanztest: Ablauf

Zweck: Eine Liste echter Fachfragen zeigt, ob die Stichwortsuche (SQLite FTS5, BM25) zu viel verpasst. Der Anteil der Fragen ohne Treffer ist das Kriterium dafür, ob Embeddings ergänzt werden (Spezifikation Abschnitt 5). Der Akzeptanztest gilt erst als bestanden, wenn der Betreiber `questions.md` geprüft und ergänzt hat.

## 1. Index bauen (lokal, nicht im Repo)

Mit dem Crawler-Code, ausschliesslich über `PoliteClient` (5 s Abstand, robots.txt-Prüfung). `CRAWLER_CONTACT` muss in der Umgebung gesetzt sein (nie in eine Datei schreiben).

- Voller Index: `SMEARGLE_DATA_DIR=<ordner> python -m smeargle.crawler` (läuft mehrere Stunden, Widerspruch inkl.).
- Kleiner Index für Entwurf und schnelle Läufe: Richtlinien (3 PDFs) plus begrenzte Löschentscheide, z. B. aus Python:

```python
from smeargle.config import Settings, db_path
from smeargle.crawler import _RobotsGuard, LOESCHUNG_LIST_URL, PH_HOST
from smeargle.fetch import PoliteClient
from smeargle.ingest import ingest_guidelines, ingest_loeschung
from smeargle.store import Store
import os
settings = Settings.from_env(os.environ)
store = Store(db_path("<ordner>"))
client = PoliteClient(settings, allow_missing_robots={PH_HOST}); client.start()
guard = _RobotsGuard(client)
ingest_guidelines(guard, store)
ingest_loeschung(guard, store, list_url=LOESCHUNG_LIST_URL, max_new=40)
```

Indexdateien (`*.db`) gehören nicht ins Repo (`.gitignore`); sie enthalten Volltexte.

## 2. Runner ausführen

```
python scripts/acceptance.py --db <ordner-oder-smeargle.db> [--questions docs/acceptance/questions.md]
                             [--limit 10] [--max-miss-share 0.25] [--filter-language]
```

- Format der Fragendatei: Kopf von `scripts/acceptance.py` und `questions.md` (Tabelle mit Nr, Sprache, Typ, Frage, Suchanfrage, Erwartet).
- `Erwartet` = `id=...` (Entscheid-ID, Abschnitts-ID `richtlinie-marken-1#<n>` oder Dokument-ID ohne `#`) und/oder `kw=<Stichwort>` (Titel, Abschnittsüberschrift oder Snippet der Top-N). Treffer, wenn irgendein Eintrag in den Top-N passt. Leere Erwartung: Frage wird übersprungen.
- Abschnitts-IDs der Richtlinien sind an die Textversion gebunden und können sich bei einer neuen Ausgabe verschieben; für stabile Erwartungen deshalb Stichwörter (`kw=`) oder die Dokument-ID bevorzugen.
- Ausgabe: je Frage `JA (Rang n von m)` oder `NEIN`, am Ende der Anteil ohne Treffer. Es werden nur IDs, Ränge und Zahlen ausgegeben, nie Entscheidtext.
- Exit-Code: 0 = Anteil ohne Treffer <= Schwelle, 1 = darüber, 2 = Eingabefehler (Datei, Index, Format).

## 3. Auswerten (Kriterium für Embeddings)

1. Fragen prüfen und ergänzen (Betreiber): realistische Fragen, Erwartung aus dem Original abgeleitet, nicht aus dem Suchergebnis (sonst ist der Test zirkulär).
2. Mit dem vollen Index laufen lassen (der kleine Entwurfsindex deckt nur einen Teil des Korpus ab; Fragen mit `id=` auf nicht indexierte Entscheide zählen dort als Fehlschlag).
3. **Schwelle:** `--max-miss-share` ist ein Platzhalter (0.25), den der Betreiber festlegt. Liegt der Anteil ohne Treffer darüber, ist das der Anlass, Embeddings zu prüfen; darunter genügt die Stichwortsuche (v1).
4. Vor dem Entscheid die Fehlschläge einzeln ansehen: Fehlt die Anfrage (Synonym, andere Sprache; der Agent formuliert mehrsprachig) oder fehlt der Index (Dokument nicht indexiert, Abschnittsbildung)? Nur der erste Fall spricht für Embeddings.
5. Ergebnis (Datum, Indexstand aus `sources_overview`, Anteil, Schwelle) hier unten festhalten.

## Erste-Lauf-Prüfung der Richtlinien-PDFs: Stand Rauschen

Behoben (05.12.2026): Deckblatt und Inhaltsverzeichnis werden nicht mehr indexiert (`drop_front_matter`, Rohtext bleibt unverändert); Seitenrand-Kopfzeilen wie «Teil 6 – Widerspruchsverfahren» (>= 5 Seiten, kein Satzzeichen am Ende) und alleinstehende Aufzählungszeichen («−», «-») werden entfernt. Der Abkürzungsverzeichnis-Abschnitt (Abschnitt 0) bleibt als Inhalt.

Offen (nach jedem neuen Ausgabestand von Hand prüfen): einzelne Kopfzeilen können durchrutschen (Marken: 1 Zeile «Teil n – ...»); zweizeilige Überschriften werden nach der ersten Zeile abgeschnitten (Rest steht im Text); überschriftenlose Kurzabschnitte (< 80 Zeichen) werden mit dem vorherigen verschmolzen; Inhaltsverzeichnis wird nur erkannt, wenn mindestens 8 Zeilen mit Seitenzahl im ersten Drittel stehen; Abschnitts-IDs verschieben sich bei neuer Ausgabe.

## Läufe

| Datum | Index | Ausgewertet | Ohne Treffer | Schwelle | Bemerkung |
|---|---|---|---|---|---|
| | | | | | |
