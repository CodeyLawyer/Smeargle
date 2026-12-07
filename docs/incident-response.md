# Incident-Plan Smeargle (Entwurf)

Status: Entwurf aus dem Audit vom 06.12.2026 (CH-008). Rechtliche Einordnung und Meldewege
sind durch die zuständige Fachstelle zu prüfen; Kontaktdaten und Zuständigkeiten sind offen
(siehe «Offen»).

## Was ein Vorfall ist
- Ein Key gelangt an Unbefugte (Chat, Ticket, Log, Fund im Repo).
- Auffällige `auth_failed`-Folgen oder `auth_failed_limit_reached` im Server-Log.
- Unerwartete Zugriffe, Datenabfluss oder Manipulation des Index oder des Servers.
- Der Server liefert Inhalte aus nicht-amtlichen Quellen (Crawler-Kompromittierung).

## Sofortmassnahmen (in dieser Reihenfolge)
1. **Key sperren.** Auf dem Server als uid 10001 im Image (siehe `deploy/DEPLOY.md`,
   «Key-Verwaltung»): `scripts/keys.py revoke <nutzer>`. Wirkt ohne Neustart.
2. **Eindämmen**, falls der Server selbst betroffen sein könnte: `docker compose stop server`
   in `/opt/smeargle` (der Crawler und die Daten bleiben unberührt).
3. **Beweise sichern**, bevor etwas gelöscht oder neu gestartet wird: `docker compose logs`
   (Server, Crawler), Caddy-Zugriffslog, Zeitpunkt und Revision (`git log -1`).
4. **Ursache und Umfang klären:** Welche Keys, welcher Zeitraum, welche Tools
   (`smeargle.calls` loggt Nutzer, Tool und `key_id`, nie Argumente).
5. **Neu ausstellen** (`keys.py create <nutzer>`, Übergabe nicht über Chat oder Ticket) und
   erst nach Behebung wieder starten.

## Meldung
- Personendaten betroffen (Daten über Personen aus veröffentlichten Entscheiden gelten hier
  ebenfalls als Personendaten): Die Fachstelle Datenschutz entscheidet über eine Meldung an
  den EDÖB nach revDSG (Verletzung der Datensicherheit mit voraussichtlich hohem Risiko:
  so rasch wie möglich). Diese Einschätzung ist von der Fachstelle zu bestätigen.
- Mindestangaben für die Meldung: Zeitpunkt (Entdeckung und mutmasslicher Beginn), Art der
  Verletzung, betroffene Datenkategorien und ungefähre Anzahl, Folgen, getroffene und
  geplante Massnahmen, Kontaktperson.
- Betroffene Nutzende informieren, wenn ihr Key betroffen war.

## Nachbereitung
Kurzbericht (Ablauf, Ursache, Massnahmen), Eintrag in `docs/open-points.md`, wenn eine
Lücke bleibt.

## Offen
- Ansprechpersonen und Erreichbarkeit der Fachstellen (Datenschutz, Informationssicherheit)
  eintragen.
- Entscheid, wer Zugriff auf den Server und die Logs hat (Stellvertretung).
- Aufbewahrungsdauer der Logs (aktuell nur Container-Logs auf dem Host, kein SIEM).
