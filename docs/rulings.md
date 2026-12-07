# Rulings (Entscheide des Betreibers, Abweichungen von der Spezifikation)

Stand: 05.12.2026. Ledger-artige Liste; neue Einträge unten anfügen. Die Spezifikation bleibt unverändert, hier stehen die Abweichungen.

| Datum | Thema | Ruling | Folge |
|---|---|---|---|
| 05.12.2026 | Markenprüfung (Spec Abschnitte 3, 8, 10a: «Prüfung», ph.ige.ch Leitentscheide und Prüfungsregeln) | **Nicht Teil von v1.** Es gibt keine Quelle `decision:Prüfung` und keinen Crawler dafür. v1 deckt Löschungsentscheide (ige.ch), Widerspruchsentscheide (ph.ige.ch) und die Richtlinien Marken/Patente/Designs ab. | Tool-Beschreibungen und Fehlermeldungen nennen `Prüfung` nicht mehr. `type` akzeptiert nur Löschung und Widerspruch (andere Werte: Fehler `invalid_type` mit der Liste der erlaubten Werte). `sources_overview` nennt die Lücke unter `not_included`. Nachholen wäre ein eigener Task (Quelle, Parser, Baseline, Rechtsprüfung). |
| 05.12.2026 | Widerspruchsentscheide | Volltext unverändert wie vom IGE publiziert, keine Pseudonymisierung. Muss vor dem ersten externen Key über das Freigabe-Gate (`docs/legal-gate.md`, Punkt 2). | Fallback: nur Metadaten und Link. |
| 05.12.2026 | Richtlinien-URLs | Feste URLs, keine automatische Suche nach neuen Ausgaben. Der Crawler liest die Ausgabe vom Deckblatt, warnt im Log bei Änderung und zeigt Abruffehler in `sources_overview`. | URLs vor dem 01.01.2027 von Hand prüfen (`deploy/DEPLOY.md`, Wartung). |
