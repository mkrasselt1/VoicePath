# Anforderungen VoicePath

Hotline bzw. Quasi-Callcenter für einen Abschleppdienst mit Außendienst.

## Telefonie
| # | Anforderung | Status |
|---|---|---|
| T1 | Business-SIP-Trunk mit Flatrate (Festnetz + deutsches Mobilfunknetz), ca. 10 Sprachkanäle, evtl. mehr | Anbieter wählen (siehe unten) |
| T2 | Hotline-Ansage, danach Parallelruf: alle Agenten der Rufgruppe gleichzeitig auf Festnetz **und** Mobilnummer | umgesetzt |
| T3 | Mobil-Agenten über die normale Mobilfunknummer, **keine App** | umgesetzt (Ruf über den Trunk) |
| T4 | Mailbox-Falle vermeiden: Am Handy erst mit Taste 1 annehmen | umgesetzt |
| T5 | Anrufernummer an die Handys durchreichen (CLIP no screening) | umgesetzt, Anbieter muss es freischalten |
| T6 | Kanalbudget beachten: Jedes klingelnde Handy belegt einen Kanal | umgesetzt (Handys nur bei freien Kanälen) |
| T7 | Eigene Infrastruktur (Proxmox), keine zusätzlichen Cloud-Dienste | umgesetzt (LXC) |

## Verwaltung / Web-UI
| # | Anforderung | Status |
|---|---|---|
| U1 | Anrufablauf als Graph **sehen und bearbeiten** (Ansage, Rufgruppe, Zeitsteuerung, Tastenauswahl, Voicemail, Auflegen) | umgesetzt, mit Entwurf/Veröffentlichen/Versionen |
| U2 | Für **jeden Anruf** im Protokoll nachsehen, welchen Weg er genommen hat | umgesetzt (Zeitverlauf + hervorgehobener Weg im Graph der damaligen Version) |
| U3 | Agenten an-/abmelden, Rufgruppen, Tischtelefone, Ansagen, Einstellungen | umgesetzt |
| U4 | Voicemail im Browser anhören/löschen | umgesetzt |
| U5 | Benutzer mit Rollen (admin, dispo), Pflicht-2FA | umgesetzt |
| U6 | Oberfläche ohne Proxmox ausprobieren | umgesetzt (`dev/demo.py`, Beispieldaten, nur localhost) |
| U7 | **Mehrere Rufnummern** mit je eigenem Eingang im Ablauf (z. B. Pannenhotline, Büro) | umgesetzt (Knoten „Eingang (Nummer)“, alle Schreibweisen, „alle anderen Nummern“ als Standard) |
| U9 | Ansagen im Browser aufnehmen oder per KI-Sprachausgabe aus Text erzeugen | umgesetzt (Seite Ansagen) |
| U10 | Knoten „Sprachausgabe (TTS)“: Text live sprechen lassen | umgesetzt |
| U11 | Knoten „Aufnahme“: Nachricht des Anrufers aufnehmen oder Gespräch mit dem Agenten mitschneiden | umgesetzt (Pflicht-Hinweis, Löschfrist, Anhören wird protokolliert) |
| U12 | Bedingungen: „hat Tag nicht“, „ist anonym“, allgemein umkehrbar | umgesetzt |
| U8 | Übersichtlicheres Menü | umgesetzt (Hauptpunkte direkt, Verwaltung gruppiert in Team / Ablauf / System, Konto-Menü, Symbole, Handy-Ansicht) |

## KI, Tags, Editor (angefragt am 10.11.2026)
| # | Anforderung | Status |
|---|---|---|
| K1 | Anbindung externer KI-Modelle über die OpenAI-kompatible Schnittstelle (Chat, Transkription/STT, Sprachausgabe/TTS), Cloud **oder** lokal konfigurierbar | umgesetzt: Knoten KI-Aufnahme, KI-Entscheidung, KI-Gespräch und Voicemail-Auswertung |
| K2 | Anrufe abhängig von Bedingungen mit **Tags** versehen (z. B. Kategorie, außerhalb Geschäftszeit, verpasst, KI-Einstufung), Tags in der Anrufliste filterbar | umgesetzt (Knoten „Tag setzen“, „Bedingung“, KI-Tags, automatische Status-Tags) |
| K3 | **Node-RED-artiger Editor**: Knoten per Drag & Drop aus einer Palette, mit Linien verbinden, Eigenschaften-Panel, „Deploy“ | umgesetzt, ersetzt den alten Editor |
| K4 | Pflicht nach KI-Verordnung (Art. 50): Anrufer müssen erfahren, dass sie mit einer KI sprechen | umgesetzt (Hinweis wird immer gesprochen, Text unter „KI“ einstellbar) |
| K5 | Datenschutz: Bei externen Anbietern gehen Sprache und Inhalte der Anrufer nach außen | technisch umgesetzt (KI-Hinweis, Löschfrist, Gespräche mit Menschen nur über den Knoten „Aufnahme“ mit Pflicht-Hinweis). AV-Vertrag und Datenschutzerklärung liegen beim Betreiber der jeweiligen Installation, das README weist darauf hin |
| K6 | Gewählt: alle vier KI-Einsätze (Aufnahme → Mensch, KI-Entscheidung, Auswertung nach dem Anruf, freies KI-Gespräch) | umgesetzt |
| K7 | **Mensch-Fallback:** Bei KI-Fehlern, offenen KI-Ausgängen, fehlendem Ablauf oder Schleifen geht der Anruf an eine Rufgruppe, danach Voicemail, nie einfach Auflegen | umgesetzt (Einstellungen, Tag `fallback`) |
| K8 | Latenz der KI | akzeptiert (Auftraggeber hat mit einem ähnlichen Aufbau gute Erfahrungen gemacht) |

Konflikt mit T7 (keine zusätzlichen Cloud-Dienste): Die OpenAI-kompatible Schnittstelle kann auf einen Cloud-Anbieter **oder** auf lokale Modelle im Homelab zeigen (z. B. Ollama, faster-whisper, Piper).

## Nächste Ausbaustufe (angefragt am 11.11.2026, noch offen)
| # | Anforderung | Status |
|---|---|---|
| N1 | Mehrere Voicemail-Boxen, je Box festlegen, welche Benutzer sie sehen | offen |
| N2 | Knoten „Anruf nach draußen“ an bekannte Ziele, wählbare angezeigte Nummer (CLIP no screening), **Angerufenen-Seite** mit eigenen Knoten vor dem Verbinden | umgesetzt (Ziele nach draußen, gestrichelte Angerufenen-Seite, Verbinden/Ablehnen) |
| N2a | Knoten „Weiche“ mit mehreren Ausgängen | umgesetzt |
| N2b | Automatische Auftragsanrufe von bekannten Nummern ohne Begrüßung bis zum Auflegen aufnehmen | umgesetzt (Aufnahme ohne Ansage, Stille 0; bekannte Nummern über Team → Rufnummern-Listen und die Regel „Anrufer steht auf Rufnummern-Liste“) |
| N8 | Knoten „SMS senden“ und „E-Mail senden“ über konfigurierbare Endpunkte | teilweise: Aufnahme „Nachricht“ wird nach dem Anruf transkribiert und per E-Mail (SMTP, MP3 im Anhang) oder SMS (Webhook) an feste Empfänger geschickt. Eigene Knoten fehlen noch (brauchen N5) |
| N3 | Zwei eingehende Anrufe verbinden (Warteschleife parken, aus anderem Ablauf abholen) | offen |
| N4 | Mehrere SIP-Anbieter/Trunks | umgesetzt: bis zu 10 Konten (Trunk oder Einzelkonto) in der Web-UI unter System → SIP-Anbieter, mit Anmeldestatus |
| N5 | Ablauf läuft nach dem Auflegen weiter (z. B. Agenten aktiv anrufen und Aufnahme/Zusammenfassung vorspielen) | offen |
| N6 | Live-Ansicht: laufende Anrufe als farbige Marker im Graph, „Anruf übernehmen“ mit Ansage für beide Seiten | offen |
| N7 | KI ruft Fahrer an und beantwortet Fragen zum Auftrag | offen (siehe Fragen im Gesprächsverlauf) |

## Betrieb
| # | Anforderung | Status |
|---|---|---|
| B1 | Installation per Proxmox-Helper-Script als LXC-Container | umgesetzt (`proxmox/voicepath-lxc.sh`) |
| B2 | Update per Script, vorher Snapshot | umgesetzt |
| B3 | Ausfallsicherheit bei Strom-/Internetausfall im Homelab | **offen:** beim Anbieter eine Umleitung bei Nichterreichbarkeit auf ein Handy einrichten |

## Sicherheit
| # | Anforderung | Status |
|---|---|---|
| S1 | Maximale Sicherheit, da Infrastruktur | laufend |
| S2 | Nach **jedem Feature** gezielte Prüfung auf Lücken und Angriffswege, Ergebnis in SECURITY.md | Pflicht, wird eingehalten |

## Offene Fragen
- Wie viele Agenten klingeln höchstens gleichzeitig?
- Wie viele Anrufer sind höchstens gleichzeitig in der Leitung?
- Daraus folgen die Kanalzahl und ob eine Mobil-Flat nötig ist. Faustregel: 1 Anrufer + n Handys = n+1 Kanäle. Für mehrere parallele Anrufer eher 20–30 Kanäle einplanen.
- Bestehende Rufnummern portieren oder neue Nummern?

## Anbieter-Recherche (netto, Preislisten teils älter, vor Abschluss prüfen)
| Anbieter | Angebot |
|---|---|
| easybell Business 10 | 10 Kanäle, 10 Durchwahlen, 0 € Bereitstellung, keine Laufzeit; 0,98 ct/min Festnetz, 9,8 ct/min Mobil; Fair-Flat-Pakete optional; Mobil-Flat ca. +5 €/Kanal |
| Telepark (Passau) | SIP-Trunk 10: 50 €/Monat; Deutschland-Flat je 2 Kanäle zubuchbar |
| swb (Bremen) | Festnetz-Flat 4,95 €/Kanal, Mobil-Flat 9,95 €/Kanal, Kanäle 3–10 je 5,99 € |
| TeleData | Vorteils-Flat (DE/AT/CH-Festnetz + DE-Mobil) 15 €/Kanal |

Faustregel: 10 Kanäle mit Festnetz- und Mobil-Flat kosten ca. 100–200 €/Monat; die Mobil-Flat treibt den Preis.
Beim Anbieter abfragen: **CLIP no screening**, die **IP-Netze für SIP und RTP** (für die Firewall), Registrierung statt fester IP.
