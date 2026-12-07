# Akzeptanzfragen (ENTWURF)

**Status: DRAFT. Betreiber prüft und ergänzt.** Erst danach gilt der Akzeptanztest als bestanden (Spezifikation Abschnitt 10a).

Der Entwurf stammt vom Builder und wurde an einem kleinen lokalen Entwurfsindex geschrieben (3 Richtlinien-PDFs, 41 Löschungsentscheide aus 2018 bis 2020, davon 31 DE und 10 FR, keine IT, keine Widerspruchsentscheide). Die Erwartungen (`id=`) stammen aus einer Volltext-Durchsicht dieser 41 Entscheide (Textsuche im Rohtext, nicht aus den Suchergebnissen), die Richtlinien-Erwartungen aus den Abschnittsüberschriften der Original-PDFs. Sie decken nur diese Auswahl ab: Mit dem vollen Index sind weitere Treffer möglich, und Fragen mit `id=` auf einen Entscheid ausserhalb des Index würden dort fehlen. Bitte Fragen und Erwartungen gegen das Original prüfen, eigene Fragen und IT-Fragen ergänzen (Erwartung leer = übersprungen).

Format (Tabelle; Kopf von `scripts/acceptance.py` und `run.md`): Nr | Sprache | Typ (`decision`, `decision:Löschung`, `guideline:<marken|patente|designs>`) | Frage | Suchanfrage (so, wie ein Agent sie stellen würde) | Erwartet (`id=...; kw=...`, Treffer wenn irgendein Eintrag in den Top-N passt).

| Nr | Sprache | Typ | Frage | Suchanfrage | Erwartet |
|----|---------|-----|-------|-------------|----------|
| 1 | de | decision:Löschung | Wann gilt die Benutzung durch einen Lizenznehmer oder eine Konzerngesellschaft als rechtserhaltend? | Benutzung Lizenznehmer Zustimmung Markeninhaber rechtserhaltend | id=loeschung-100629; id=loeschung-100079; id=loeschung-100028 |
| 2 | de | decision:Löschung | Ist ein Löschungsantrag wegen Nichtgebrauchs rechtsmissbräuchlich, wenn die Antragstellerin ein Eigeninteresse verfolgt? | rechtsmissbräuchlich Löschungsantrag Treu und Glauben | id=loeschung-100018; id=loeschung-100019; id=loeschung-100023 |
| 3 | de | decision:Löschung | Wann ist die Benutzung in abweichender Form noch rechtserhaltend (Art. 11 Abs. 2 MSchG)? | Benutzung abweichende Form Unterscheidungskraft nicht beeinflusst | id=loeschung-100629; id=loeschung-100018; id=loeschung-100076; id=loeschung-100079; id=loeschung-100096; id=loeschung-100024; id=loeschung-100025; id=loeschung-100028 |
| 4 | de | decision:Löschung | Wie wird der Gebrauch nur für einen Teil der eingetragenen Waren und Dienstleistungen behandelt? | teilweise Löschung Teilgebrauch Waren Dienstleistungen | id=loeschung-100029; id=loeschung-100859 |
| 5 | de | decision:Löschung | Gilt die Vorbereitung der Markenbenutzung (Vorbereitungshandlungen) schon als ernsthafter Gebrauch? | Vorbereitungshandlungen ernsthafter Gebrauch | id=loeschung-100026; id=loeschung-100076; id=loeschung-100096 |
| 6 | de | decision:Löschung | Welche Rolle spielen Insolvenz oder Konkurs als wichtiger Grund für den Nichtgebrauch? | wichtige Gründe Nichtgebrauch Konkurs | id=loeschung-100088; id=loeschung-100077 |
| 7 | de | decision:Löschung | Wie wirkt sich eine internationale Registrierung mit Schutzverweigerung auf die Fünfjahresfrist des Gebrauchs aus? | internationale Registrierung Schutzverweigerung Widerspruchsverfahren Frist Gebrauch | id=loeschung-100752; id=loeschung-100932; id=loeschung-100374; id=loeschung-100879; id=loeschung-100485 |
| 8 | de | decision | Genügt die Benutzung für Exportzwecke (Ware nur für das Ausland) als Gebrauch in der Schweiz? | Export Ausland Gebrauch Schweiz Marke | id=loeschung-100076; id=loeschung-100485; id=loeschung-100001; id=loeschung-100028 |
| 9 | de | decision:Löschung | Darf der Gebrauch durch einen Dritten mit Zustimmung des Inhabers (Vertrieb, Franchise) geltend gemacht werden? | Gebrauch durch Dritten Zustimmung Inhaber Vertriebsvertrag Franchisevertrag | id=loeschung-100079; id=loeschung-100390 |
| 10 | fr | decision:Löschung | Qu'est-ce qui constitue un juste motif de non-usage ? | juste motif défaut d'usage | kw=juste motif; id=loeschung-100099; id=loeschung-100730 |
| 11 | fr | decision:Löschung | Comment traite-t-on une demande de radiation partielle pour défaut d'usage ? | radiation partielle défaut d'usage | id=loeschung-100099; id=loeschung-100102; id=loeschung-100859 |
| 12 | fr | decision:Löschung | Une demande de radiation peut-elle constituer un abus de droit ? | abus de droit demande de radiation | id=loeschung-100026; kw=abus de droit |
| 13 | fr | decision:Löschung | L'usage par un tiers avec le consentement du titulaire vaut-il usage ? | usage par un tiers consentement du titulaire | id=loeschung-100390 |
| 14 | it | decision | Quali sono i motivi legittimi per il mancato uso di un marchio? | mancato uso della marca motivi legittimi | |
| 15 | de | guideline:marken | Wie ist der Nichtgebrauch glaubhaft zu machen (Richtlinien, Löschungsverfahren)? | Glaubhaftmachung Nichtgebrauch | kw=Glaubhaftmachung des Nichtgebrauchs |
| 16 | de | guideline:marken | Was gilt als wichtiger Grund für den Nichtgebrauch? | wichtige Gründe Nichtgebrauch | kw=Wichtige Gründe für den Nichtgebrauch |
| 17 | de | guideline:marken | Wie wird die Zeichenähnlichkeit bei der Verwechslungsgefahr beurteilt? | Zeichenähnlichkeit Verwechslungsgefahr | kw=Zeichenähnlichkeit |
| 18 | fr | guideline:marken | Comment apprécier la similitude des signes (risque de confusion) ? Richtlinien sind nur auf Deutsch indexiert. | risque de confusion similitude des signes | kw=Zeichenähnlichkeit; kw=Verwechslungsgefahr |
| 19 | de | guideline:patente | Wann wird ein Bericht über den Stand der Technik erstellt? | Bericht Stand der Technik | kw=Stand der Technik |
| 20 | de | guideline:designs | Welche Regeln gelten für das Hinterlegungsdatum eines Designs? | Hinterlegungsdatum Design | kw=Hinterlegungsdatum |

Hinweise zum Entwurf:

- Frage 14 (IT) ist ohne Erwartung, weil der Entwurfsindex keine italienischen Entscheide enthält; bitte mit dem vollen Index ergänzen.
- Frage 18 prüft bewusst die Sprachgrenze (FR-Anfrage gegen DE-Richtlinien). Ein Fehlschlag hier spricht nicht für Embeddings, wenn der Agent mehrsprachig sucht (Spezifikation Abschnitt 5); er zeigt nur die Grenze der reinen Stichwortsuche.
- Es fehlen noch: Widerspruchsentscheide (Verwechslungsgefahr, Warengleichartigkeit), Fragen zu Patent- und Designsachen mit mehr Tiefe, Zitierfragen (`resolve_citation`), neuere Entscheide (Entwurfsindex nur 2018 bis 2020).
- Keine Parteinamen oder Personendaten in dieser Datei; nur IDs, Stichwörter und Themen.
