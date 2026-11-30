# Sicherheits-Log VoicePath

Nach jedem Feature wird gezielt nach Lücken und Angriffswegen gesucht. Die Funde und Maßnahmen stehen hier.

## Feature 1 – Asterisk-Basis (Trunk, Hotline, Parallelruf, Bestätigung)

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | SIP-Scanner/Brute-Force aus dem Internet | hoch | Kein Port-Forward. PJSIP-ACL nur LAN + Anbieter-Netze. Proxmox-Firewall DROP. `contact_permit` nur LAN |
| 2 | Toll Fraud über gekapertes Tischtelefon | hoch | Sperrliste 0900/0137/0138/118/019. Ausland standardmäßig aus. Max. 2 Außengespräche pro Telefon |
| 3 | Dialplan-Injection über `${EXTEN}` (`.`/`!` lassen `&`, `/` zu) | hoch | `FILTER` auf reine Ziffern vor jedem `Dial`, sonst Abweisung |
| 4 | Manipulierte Anrufernummer | mittel | `FILTER(+0-9)`. PAI nur statisch `OWN_NUMBER` |
| 5 | Kanal-Blockade durch Anruf-Flut | mittel | Max. 2 gleichzeitige Anrufe pro Nummer, danach Besetzt und Protokolleintrag |
| 6 | Versionserkennung | niedrig | `user_agent=PBX` |
| 7 | AMI/ARI/HTTP | hoch | aus, `bindaddr=127.0.0.1`. `res_ari` nicht geladen |
| 8 | Call-Files, System(), SHELL(), AGI, `#exec` | hoch | `pbx_spool`, `app_system`, `func_shell`, `res_agi` nicht geladen. `execincludes=no`, `live_dangerously=no` |

## Feature 2 – Web-UI, Ablauf-Editor, Anruf-Weg, LXC-Installation

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Kompromittierte UI schreibt bösartige Asterisk-Konfiguration | hoch | UI schreibt nur JSON/WAV. Der Apply-Dienst (anderer Benutzer) prüft mit `vpschema` (nur `fullmatch`, Typen, Grenzen, Verweise) und erzeugt erst dann die Konfiguration. Ungültige Daten: alte Konfiguration bleibt aktiv |
| 2 | **Gefunden:** Agent-„Mobilnummer“ 0900…/00… → jeder Hotline-Anruf ruft eine Premiumnummer | hoch | Sperrliste (`00`, `0900`, `0137`, `0138`, `0180`, `0181`, `019`, `012`, `0700`, `0118`) im gemeinsamen Schema, also in UI **und** Apply. Test vorhanden |
| 3 | Zeilenumbruch-Injection in Konfigurationswerte | hoch | Alle Prüfungen mit `fullmatch` (`$` würde `\n` durchlassen). Namen ohne `[ ] ; " =`. Test vorhanden |
| 4 | Symlink-Angriff über das Ansagen-Verzeichnis | mittel | Apply liest mit `O_NOFOLLOW`, prüft auf normale Datei, Größenlimit |
| 5 | Bösartige Audiodateien (Parser-Lücken) | mittel | Server nimmt nur PCM-WAV 8 kHz/mono/16 Bit an und schreibt sie neu. Die Umwandlung anderer Formate passiert im Browser |
| 6 | Passwort-Brute-Force / Credential Stuffing | hoch | argon2id. Sperre nach 5 Fehlversuchen pro Benutzer bzw. 20 pro IP in 15 min. Pflicht-2FA (TOTP, Schutz gegen Wiederverwendung, max. 5 Versuche pro Sitzung) |
| 7 | Session-Diebstahl/-Fixation | hoch | `__Host-`-Cookie, `Secure`, `HttpOnly`, `SameSite=Strict`. Token nur als SHA-256 in der DB. Neue Sitzung nach 2FA. Leerlauf 60 min, max. 12 h. Passwortwechsel beendet andere Sitzungen |
| 8 | CSRF | hoch | Synchronizer-Token pro Sitzung **und** Origin-Prüfung bei jedem POST. Andere Methoden → 405 |
| 9 | XSS (Anrufernummern/Namen von außen) | hoch | Jinja-Autoescape, strikte CSP (`script-src 'self'`, kein Inline-JS), Graph als serverseitiges SVG, Trace-Felder doppelt gefiltert (Dialplan + Regex) |
| 10 | DNS-Rebinding / Host-Header | mittel | Host-Allowlist (`UI_HOSTS`) |
| 11 | Path Traversal (Voicemail, Ansagen, Knoten) | hoch | Nur Regex-geprüfte IDs. Keine Pfade aus Benutzereingaben. Symlinks bei Voicemail abgelehnt |
| 12 | Clickjacking, Sniffing, Referrer-Leak | niedrig | `frame-ancestors 'none'`, `X-Frame-Options`, `nosniff`, `no-referrer`, HSTS |
| 13 | Große/Chunked-Anfragen (DoS) | mittel | POST nur mit Content-Length ≤ 6 MB. `limit-concurrency`. **Gefunden:** Übersicht las bei jedem Auto-Refresh bis 30 MB Protokoll, jetzt nur die aktuelle Datei |
| 14 | Rechteausweitung im Container | hoch | Drei getrennte Dienste/Benutzer. systemd-Härtung (`ProtectSystem=strict`, keine Capabilities außer Port 443 für die UI, `NoNewPrivileges`, Syscall-Filter). UI hat keinen Zugriff auf `/etc/asterisk` und die SIP-Zugangsdaten (seit Feature 11: darf sie ändern, aber nicht lesen). Apply hat kein Netzwerk (`AF_UNIX` only) |
| 15 | Secrets im Klartext | mittel | SIP-Daten nur in `/etc/voicepath/voicepath.env` (root, 600), seit Feature 11 in `/var/lib/voicepath/trunk` (asterisk, 600). Telefon-Passwörter nur als MD5-Digest (SIP-bedingt). UI-Passwörter argon2id. Helper überträgt Secrets per Datei (077, danach `shred`), nicht über die Kommandozeile |
| 16 | Erreichbarkeit/Angriffsfläche des Containers | hoch | Unprivilegierter LXC. Proxmox-Firewall außerhalb des Containers (policy DROP). SSH aus. Automatische Sicherheitsupdates |
| 17 | Rollenmissbrauch | mittel | `dispo` darf nur Übersicht, Anrufe, Voicemail und Agenten an/ab. Alles andere nur `admin`. Letzter Admin kann nicht gesperrt werden. Alle Änderungen im Audit-Log |

## Feature 3 – Node-RED-artiger Editor, Tags, Bedingungen

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Manipulierter Ablauf über die JSON-Schnittstelle `/flow/save` | hoch | CSRF-Token im Header **und** Origin-Prüfung, nur `application/json`, vollständige Schemaprüfung. Test: Injection in Knotenziele, Tags und Vorwahlen wird abgewiesen |
| 2 | JSON-Bomben (tiefe Verschachtelung, Größe) | mittel | Body ≤ 6 MB. `RecursionError` → 400. Max. 200 Knoten, Positionen 0–20000 |
| 3 | DOM-XSS im Editor | hoch | Editor baut das DOM nur mit `createElement`/`textContent`, ohne `innerHTML`. Daten als `application/json` mit `tojson`-Maskierung. CSP ohne `unsafe-inline`/`unsafe-eval`. Browsertest prüft auf JS-Fehler |
| 4 | Tags/Vorwahlen als Dialplan-Code | hoch | Tags nur `[a-z0-9]`, Vorwahlen nur `+\d`. Daraus werden nur Variablennamen/Vergleiche erzeugt |
| 5 | **Gefunden (Browsertest):** `Referrer-Policy: no-referrer` ließ Chrome bei Formularen `Origin: null` senden, die Origin-Prüfung hätte jede Anmeldung blockiert | mittel | `same-origin`: Nach außen geht weiterhin nichts, eigene Anfragen tragen die Herkunft |
| 6 | Bedingung „Anrufernummer beginnt mit“ als Berechtigung | mittel | **Hinweis:** Anrufernummern lassen sich fälschen. Nur für Komfort-Routing nutzen, nie als Zugangskontrolle |

## Feature 4 – KI über die OpenAI-kompatible Schnittstelle

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Prompt-Injection durch Anrufer („Ignoriere alle Regeln …“) | hoch | Das Modell steuert nichts direkt: Ausgang nur aus der Kategorien-/Statusliste des Knotens, Tags nur aus der erlaubten Liste, Felder nur konfigurierte Schlüssel (≤ 200 Zeichen), Antworttext ≤ 500 Zeichen. Asterisk prüft Ausgang und Tags erneut (`FILTER`, `DIALPLAN_EXISTS`). Test mit „bösem Modell“ vorhanden |
| 2 | Datenabfluss durch Umbiegen der KI-Endpunkte | hoch | URLs/Schlüssel nur in `/etc/voicepath/ai.env` (root 600). UI und Asterisk haben keinen Zugriff (`InaccessiblePaths`). `http` nur für private Adressen, sonst `https`. Keine Weiterleitungen, keine Zugangsdaten in der URL |
| 3 | Fremde Prozesse sprechen den AudioSocket an | mittel | Bindung nur an 127.0.0.1, Peer-Prüfung. Jede Sitzung braucht eine passende Anfrage-Datei. **Gefunden:** Anfrage-/Ergebnisdateien lagen in der Gruppe der UI, jetzt eigene Gruppe `vpaiio` (nur Asterisk + KI). Gefälschte Anfragen werden abgewiesen (Test) |
| 4 | Kosten-DoS durch wiederholte Anrufe | mittel | **Neu:** max. 10 KI-Sitzungen pro Nummer und Stunde, max. 6 gleichzeitig, Runden-/Zeitlimits pro Knoten. Empfehlung: zusätzlich Budget-Limit beim Anbieter |
| 5 | Übergroße oder bösartige Antworten des Anbieters | mittel | Antwortgrößen begrenzt (Chat 200 KB, Audio 30 MB). Eigener, strenger WAV-Parser. JSON-Typprüfung |
| 6 | Falschaussagen der KI | mittel | Feste Regeln im Systemprompt (keine Preise/Zeiten, bei Gefahr 112, auf Wunsch Mensch). KI-Hinweis wird immer gesprochen (KI-Verordnung Art. 50). „KI-Gespräch“ ist der riskanteste Knoten und sollte nur für allgemeine Auskünfte dienen |
| 7 | Personenbezogene Daten (Stimme, Standort, Kennzeichen) | hoch | Gespräche mit Menschen werden nur über den Knoten „Aufnahme“ aufgezeichnet (siehe Feature 7). KI-Protokolle nur unter `/var/lib/voicepath/ai`, automatische Löschung nach 90 Tagen, keine Inhalte im Systemjournal. Bei Cloud-Anbietern: Vertrag zur Auftragsverarbeitung nötig |
| 8 | Rechte des KI-Dienstes | mittel | Eigener Benutzer `vpai`, schreibt nur in `/var/lib/voicepath/ai`, keine Capabilities, Syscall-Filter, `MemoryDenyWriteExecute` |

**Restrisiken / offen**
- Ausgehender Verkehr des Containers ist nicht auf die KI-Endpunkte beschränkt (Proxmox `policy_out: ACCEPT`). Bei Cloud-KI sollten die OUT-Regeln auf Anbieter und Updates begrenzt werden.
- Prompt-Injection lässt sich nicht vollständig ausschließen. Die Wirkung ist aber auf erlaubte Ausgänge, Tags und gesprochenen Text begrenzt.
- AudioSocket und Asterisk-Interaktion sind nur mit einem Nachbau getestet, nicht gegen ein echtes Asterisk.

## Feature 5 – Mensch-Fallback und lokale Demo

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Fallback-Gruppe/-Zeit als Dialplan-Code | hoch | Beides nur ganze Zahlen aus dem Schema (Gruppe muss existieren, 10–300 s). Die UI prüft das, der Apply-Dienst prüft es erneut |
| 2 | Endlosschleife oder Rekursion über den Fallback | mittel | `vp-fallback` betritt den Ablauf nie wieder und läuft dank `VP_FB` höchstens einmal je Anruf. Danach nur noch Voicemail oder Auflegen |
| 3 | Fallback umgeht das Kanalbudget bzw. ruft teure Ziele | mittel | Wählt über dasselbe `vp-build` wie Rufgruppen: Handys nur bei freien Kanälen, nur geprüfte Inlandsnummern |
| 4 | Fallback-Gruppe wird gelöscht → keine gültige Konfiguration mehr | mittel | Löschen wird abgelehnt, solange sie eingestellt ist. Ältere Installationen ohne Gruppe 1 bekommen den Wert 0 (direkt Voicemail) |
| 5 | Hängender KI-Anbieter hält Anrufer fest | mittel | **Neu:** Zeitlimit je KI-Anfrage (`AI_HTTP_TIMEOUT`, 3–60 s, Standard 15 s), danach Fehler-Ausgang bzw. Fallback |
| 6 | Demo mit bekanntem Passwort wird erreichbar | mittel | Bindung nur an 127.0.0.1, Host-Allowlist `localhost`, nicht im Installationspaket (`dev/` wird weder vom Proxmox-Script noch von `setup.sh` kopiert) |
| 7 | Demo überschreibt bzw. löscht echte Daten (`--data`, `--reset`) | hoch | **Gefunden beim Bau:** `--reset` hätte jeden angegebenen Ordner gelöscht. Jetzt nur Ordner mit Markierungsdatei `.voicepath-demo`, sonst Abbruch ohne Änderung (getestet) |

**Restrisiko:** Wer die KI absichtlich scheitern lässt, landet schneller beim Menschen. Das ist so gewollt.

## Feature 6 – Mehrere Rufnummern, neues Menü

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Rufnummer eines Eingangs als Dialplan-Code (`030,1,System(…)`, Zeilenumbrüche) | hoch | Nur `+` und ASCII-Ziffern, max. 16 Stellen, geprüft in UI **und** Apply-Dienst. Daraus entstehen nur Extension-Namen. Test vorhanden |
| 2 | **Gefunden:** `\d` in Python-Regex akzeptiert auch Unicode-Ziffern (z. B. arabisch-indische `٣`). Das betraf alle Prüfungen (Mobilnummern, Durchwahlen, Knoten-IDs, PIN) | mittel | Überall durch `[0-9]` ersetzt. Keine Injection möglich (keine Sonderzeichen), aber ungültige Konfiguration und Umgehung der Sperrlisten-Logik wären denkbar gewesen. Test mit Unicode-Ziffern vorhanden |
| 3 | Gefälschter `To`-Header wählt einen anderen Eingang | niedrig | Nur Anrufe vom Anbieter (ACL/identify) erreichen `from-trunk`. Der Header wird auf `+0-9` gefiltert. Eingänge sind Routing, keine Berechtigung |
| 4 | Mehrdeutige Schreibweisen (030… und +4930… als zwei Eingänge) | niedrig | Alle Schreibweisen werden berechnet, Überschneidungen werden abgelehnt |
| 5 | Menü: Skript im Kopfbereich, Abmelden per GET | niedrig | Menüs mit `details`/`summary` und externem `app.js` (CSP unverändert, kein Inline-JS). Abmelden bleibt POST mit CSRF-Token. Der aktuelle Pfad wird nur verglichen und von Jinja maskiert |

Hinweis zur Entwicklung: Ein Ersetzen per `sed` über die Shell ging beim Bau schief und hätte vier Dateien beschädigt. Das wurde vor jedem Test bemerkt, vollständig wiederhergestellt und mit allen Testläufen bestätigt.

## Feature 7 – Ansagen aufnehmen/per TTS, Sprachausgabe- und Aufnahme-Knoten, neue Bedingungen

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Mikrofonzugriff durch eingeschleustes Skript | mittel | `Permissions-Policy: microphone=(self)` nur auf `/prompts`, überall sonst `microphone=()`. CSP unverändert ohne Inline-Skript. Test prüft beide Header |
| 2 | Hochgeladene/aufgenommene Audiodaten als Angriffsweg | mittel | Umwandlung im Browser, Server nimmt weiterhin nur WAV 8 kHz/mono/16 Bit an und schreibt es neu |
| 3 | TTS: UI soll Endpunkt/Schlüssel nicht kennen | hoch | UI legt nur Text ab (`ai/ttsreq`, 600 Zeichen, Steuerzeichen verboten), der KI-Dienst prüft erneut und liefert WAV in `ai/ttsres`. IDs sind 128-Bit-Zufall, nur `[0-9a-f]{32}` wird gelesen. Pfad-Tricks getestet |
| 4 | TTS-Kosten-DoS | mittel | 40 Anfragen/Stunde je Benutzer (UI) und 60/Stunde gesamt (`AI_MAX_TTS_PER_HOUR`, KI-Dienst). Nur Admins. Der Knoten „Sprachausgabe“ nutzt den Cache je Text |
| 5 | Heimliche Gesprächsaufzeichnung | hoch | Mitschnitt nur über den Knoten „Aufnahme“, dessen Hinweis-Ansage im Schema Pflicht ist. Aufnahme nur, solange mit dem Agenten verbunden (`MixMonitor b`). Hinweis im Editor und README zu § 201 StGB/Einwilligung der Mitarbeiter |
| 6 | Zugriff auf Aufnahmen | hoch | Dateiname nur aus Anruf-ID (Ziffern/Punkt) und Knoten-ID, beides per Regex geprüft. Kein Symlink-Folgen. Jedes Anhören steht im Protokoll. Löschen nur `admin`. Automatische Löschung nach Frist (1–365 Tage), der Apply-Dienst löscht nur Dateien mit passendem Namensmuster |
| 7a | Nachricht ohne Ansage (für automatische Auftragsanrufe) | mittel | Nur im Modus „Nachricht“ erlaubt, der Mitschnitt mit Agenten braucht weiter den Pflicht-Hinweis (Schema-Test). Anrufernummern lassen sich fälschen: Die Bedingung dient nur dem Routing, die Aufnahme wird nicht automatisch als echt angesehen |
| 7 | Bedingung „umkehren“ als Code | niedrig | Nur echtes `true`/`false` erlaubt, erzeugt nur andere Sprungziele |
| 8 | **Gefunden:** Die Route `/prompts/tts/{id}.wav` wurde von `/prompts/tts/{id}` verdeckt; `hidden` wirkte bei Formularen mit `display`-Regel nicht | niedrig | Reihenfolge korrigiert; `[hidden]` gilt jetzt immer. Beides funktional, ohne Sicherheitsfolgen (leere ID wird abgewiesen) |

**Restrisiken:** Asterisk ist ebenfalls in der Gruppe `voicepath` und könnte TTS-Anfragen ablegen (begrenzt durch die Stundengrenze). Die UI darf Aufnahmen lesen und löschen; eine kompromittierte UI hätte also Zugriff auf Aufnahmen. Browser-Aufnahme nur per Chromium-Test mit simuliertem Mikrofon geprüft.

## Feature 8 – Weiche, Anruf nach draußen mit Angerufenen-Seite, Aufnahme bis zum Auflegen

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Gebührenbetrug über den Ablauf (Anruf an teure/ausländische Nummern) | hoch | Nur Ziele aus „Ziele nach draußen“; dieselbe Sperrliste wie bei Agenten (Ausland, 0900, 0137, 0180, 019 …), geprüft in UI **und** Apply-Dienst. Im Dialplan steht nur `VP_D_<id>` aus der geprüften Konfiguration. Kanalbudget plus Höchstzahl gleichzeitiger Ablauf-Anrufe (`MAX_FLOW_OUT`). Flutschutz je Anrufernummer greift vorher |
| 2 | Gefälschte Absendernummer (CLI) | mittel | Wählbar nur: Anrufernummer (CLIP no screening, vom Netz kommend), Hauptnummer oder Nummer eines eigenen Eingangs (+…). P-Asserted-Identity ist immer die Hauptnummer. Keine frei eingebbaren Nummern |
| 3 | Angerufenen-Seite als Umweg (Rufgruppe/KI-Gespräch/weitere Anrufe aus dem Dial heraus) | mittel | Erlaubte Knotentypen fest (`CALLEE_TYPES`), Knoten dürfen nicht zu beiden Seiten gehören, „Verbinden/Ablehnen“ nur auf der Angerufenen-Seite. Schleifen auf der Angerufenen-Seite legen beim Angerufenen auf |
| 4 | **Gefunden:** Ungültige Typen im JSON (z. B. Liste statt Text bei Knotentyp/Art) führten zu Python-`TypeError` (Fehler 500 statt 400) | niedrig | Typprüfung vor jedem Listen-/Wörterbuch-Vergleich. Test mit solchen Eingaben vorhanden |
| 5 | Weiche: falsche Ausgänge, zu viele Regeln | niedrig | Höchstens 12 Regeln, nur Ausgänge `r1…rN`/`else`, Namen begrenzt |
| 6 | Aufnahme bis zum Auflegen ohne Hinweis | mittel | Nur im Modus „Nachricht“ (für automatische Anrufe gedacht), höchstens 10 Minuten, Löschfrist und Protokoll wie bisher. Mitschnitt mit Agenten weiter nur mit Hinweis |

**Restrisiken:** Ob der Anbieter die angezeigte Nummer (CLIP no screening) annimmt, ist nicht prüfbar ohne echten Trunk. Die Angerufenen-Seite (Dial `U()`) ist nur im erzeugten Dialplan geprüft, nicht gegen ein echtes Asterisk.

## Feature 9 – Rufnummern-Listen als Anruffilter

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Listeneintrag als Dialplan-Code (`+49,1,System(…)`, Zeilenumbrüche, `_`-Muster) | hoch | Einträge nur `+` und ASCII-Ziffern (6–15), `fullmatch` in UI **und** Apply-Dienst. Jede Nummer wird nur ein Extension-Name in `[vp-list-<id>]`, Listen-ID ist eine geprüfte Zahl. Ein führendes `+` kann kein Muster (`_`) sein |
| 2 | Notizen zu Nummern | niedrig | Bleiben in der UI-Datenbank und gehen nicht in `config.json`. Steuerzeichen werden entfernt, 60 Zeichen, Jinja-Autoescape |
| 3 | Gefälschte Anrufernummer, um als „Auftragssystem“ zu gelten | mittel | Wie bei „Anrufernummer beginnt mit“: Die Liste dient nur dem Routing und ist keine Berechtigung. Was hinter dem Ausgang hängt (z. B. Aufnahme ohne Ansage), darf nichts freischalten. Anonyme Anrufer treffen nie (`anonym` ist keine Extension) |
| 4 | Große Listen als DoS (Dialplan-Reload, Speicher) | niedrig | Höchstens 50 Listen mit je 2.000 Nummern, Text höchstens 200 KB. Nur Admins, jede Änderung im Protokoll |
| 5 | Liste löschen, die der Ablauf noch braucht | niedrig | Löschen gesperrt, solange Entwurf oder veröffentlichter Ablauf sie benutzt. Fehlende Liste lässt Schema-Prüfung und Deploy scheitern, alte Konfiguration bleibt aktiv |

Gegen Asterisk 22.5 geprüft: Liste lädt, Weiche nimmt für gelistete, anonyme und unbekannte Anrufer jeweils den richtigen Zweig.

## Nachtest gegen Asterisk 22.5 (lokal)

| # | Angriffsweg / Fehler | Risiko | Maßnahme |
|---|---|---|---|
| 1 | **Gefunden:** `contact_deny`/`contact_permit` standen in der AOR-Vorlage. Asterisk 22 lehnt die AOR dann ganz ab: Tischtelefone konnten sich nicht anmelden, und die Kontakt-Beschränkung auf das LAN (Feature 1, Nr. 1) war nie aktiv | mittel | Beide Optionen stehen jetzt in der Endpoint-Vorlage, wo Asterisk sie erwartet. Die PJSIP-ACL und die Proxmox-Firewall galten weiterhin |
| 2 | **Gefunden:** `FILE(…,,,al)` erkennt das Zeilenformat aus der Datei und schreibt nichts, wenn `vp-trace.log` fehlt oder leer ist (nach Installation und nach jeder Rotation). Der Anruf-Weg blieb leer | niedrig | Format fest auf Unix (`FILE(…,,,al,u)`). Gegen Asterisk 22.5 mit fehlender und leerer Datei geprüft |

## Feature 10 – Aufnahme transkribieren und per E-Mail/SMS senden

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | Aufnahmen an fremde Adressen schicken (Datenabfluss) | hoch | Adressen nur in der Empfängerliste (nur `admin`, Audit-Log). Der Knoten speichert nur Empfänger-IDs, Asterisk schreibt nur geprüfte IDs in den Auftrag. Eine kompromittierte UI könnte Empfänger anlegen, hat aber ohnehin Lesezugriff auf alle Aufnahmen, das Risiko wächst also nicht |
| 2 | Header-Injection in E-Mails (Adresse, Betreff mit Anrufernummer/Knotenname) | hoch | E-Mail-Adressen streng per `fullmatch` (keine Anführungszeichen, Leerzeichen, Zeilenumbrüche, IP-Literale), auch im Apply- und KI-Dienst erneut geprüft. Anrufernummer im Auftrag nur `+0-9`/`anonym`, Texte ohne Steuerzeichen. Versand mit `email.message.EmailMessage`. Test vorhanden |
| 3 | Manipulierter Auftrag in `ai/recjob` | mittel | Format per `fullmatch`, Anruf-ID und Knoten müssen zum Dateinamen passen, sonst wird er verworfen. Gelesen mit `O_NOFOLLOW` und Größenlimit. Verzeichnis nur `asterisk`/`vpaiio` (2770). Test vorhanden |
| 4 | SMTP-/Webhook-Zugangsdaten | hoch | Nur in `/etc/voicepath/ai.env` (root, 600), nicht in der UI. UI zeigt nur Hostnamen. SMTP immer mit Zertifikatsprüfung (STARTTLS/SSL), ohne TLS nur zu privaten Adressen. Webhook nur https, http nur im eigenen Netz, keine Weiterleitungen, ein Header ohne Steuerzeichen. Test vorhanden |
| 5 | Prompt-Injection über die Sprachnachricht | mittel | Das Modell liefert nur Zusammenfassung und drei feste Felder, Länge begrenzt, ohne Steuerzeichen. Es bestimmt weder Empfänger noch Versand. Hinweis in jeder E-Mail, dass der Text von einer KI stammt |
| 6 | Kosten/Spam durch viele Anrufe (SMS-Gebühren) | mittel | Nur Knoten, die ausdrücklich versenden; Anruflimit pro Nummer greift vorher. SMS höchstens 480 Zeichen, je Empfänger höchstens 6 Versuche mit wachsendem Abstand bis 1 h. **Rest:** kein eigenes Tageslimit für SMS, beim Anbieter ein Budget setzen |
| 7 | Große Dateien | niedrig | WAV höchstens 12 MB (10 min), MP3 mit 32 kbit/s (ca. 2,4 MB); STT-Antwort höchstens 1 MB, Transkript höchstens 20 000 Zeichen |
| 8 | Neue Abhängigkeit `lameenc` (C-Erweiterung, MP3) | niedrig | Feste Version, läuft im gehärteten KI-Dienst. Fehlt sie, wird WAV angehängt |

**Restrisiken:** E-Mail ist zwischen den Mailservern oft nicht Ende-zu-Ende verschlüsselt, Transkript und Aufnahme liegen danach im Postfach außerhalb der Löschfrist. Das gehört in die Datenschutzerklärung des Betreibers. Versand gegen echten SMTP-Server und SMS-Anbieter ist nur mit Test-Doubles geprüft.


## Feature 11 – SIP-Konten in der Web-UI (Trunk und Einzelkonto, mehrere Konten)

Bisher standen die Anbieter-Zugangsdaten nur in `/etc/voicepath/voicepath.env`, die UI kam nicht heran. Jetzt kann ein Admin sie in der UI pflegen. Der Weg: UI legt einen Auftrag in `control/trunk/` ab → Apply-Dienst prüft, speichert in `/var/lib/voicepath/trunk/trunk.json` (asterisk, 700/600), erzeugt `trunk.conf` und löscht den Auftrag. Zurück an die UI geht nur `control/status/trunk.json` ohne Passwörter.

| # | Angriffsweg | Risiko | Maßnahme |
|---|---|---|---|
| 1 | SIP-Passwort fließt zurück in den Browser | hoch | Die UI kennt gespeicherte Passwörter nicht (`InaccessiblePaths` auf `/var/lib/voicepath/trunk`). Status-Datei nur mit `password_set`. Formular zeigt nur „gespeichert“, leeres Feld = unverändert. Kein Passwort im Audit-Log. Tests prüfen Seite, Status-Datei und Audit-Log |
| 2 | Passwort im Auftrag lesbar für andere Dienste | mittel | Auftragsverzeichnis `0730 asterisk:vpui`: nur die UI schreibt hinein, nur der Apply-Dienst (Besitzer) liest. KI-Dienst und Asterisk-Gruppe `voicepath` kommen nicht hinein, zusätzlich `InaccessiblePaths` im KI-Dienst. Der Apply-Dienst löscht den Auftrag sofort nach dem Lesen, auch wenn er ungültig ist |
| 3 | Injection in `pjsip.conf` (Zeilenumbruch, `;`, neue Sektion) | hoch | Alle Felder per `fullmatch` in UI **und** Apply-Dienst (gemeinsames Schema): Hostnamen nur LDH, Benutzer `[A-Za-z0-9._+-]`, Anmeldename zusätzlich `@`, Passwort druckbares ASCII ohne Leerzeichen, `;` und `\`, Netze nur IPv4 ab /8, Name wie bisher. Sektionsnamen entstehen nur aus der Konto-Nummer (`sip1`…`sip99`). Tests mit Injection-Werten |
| 4 | Symlink oder fremde Datei als Auftrag | mittel | Lesen mit `O_NOFOLLOW`, nur normale Dateien, höchstens 20 KB. Test vorhanden |
| 5 | Session-Diebstahl → Zugangsdaten auf einen fremden SIP-Server umbiegen (Gespräche umleiten, mithören) | hoch | Nur `admin` mit 2FA. Speichern verlangt zusätzlich das eigene Passwort, Fehlversuche zählen wie Anmeldeversuche (Sperre nach 5). CSRF-Token und Origin-Prüfung wie überall. Jede Änderung im Protokoll (ohne Passwort) |
| 6 | Leere Anbieter-Netze öffnen SIP fürs Internet | hoch | Leer heißt nicht „alle“: Der Apply-Dienst erlaubt nur die Adressen (/32), die Asterisk für den SIP-Server des Kontos auflöst (`pjsip show identify`), prüft alle 10 s nach und merkt sie sich für den Neustart. Bis dahin gilt nur das LAN. Feste Netze lassen sich je Konto eintragen und haben Vorrang |
| 7 | Gefälschte DNS-Antwort für den SIP-Server | mittel | **Rest:** Wer die DNS-Auflösung des Containers fälscht, kann eine eigene Adresse in die ACL bringen und eingehende Anrufe einspielen (nur `from-trunk`, also nur der Anrufablauf mit seinen Limits). Gegenmittel: Anbieter-Netze fest eintragen, vertrauenswürdigen Resolver benutzen |
| 8 | Falsches Konto bei zwei Konten am selben SIP-Server | niedrig | Eingehende Anrufe werden zuerst über den `line`-Parameter der Registrierung zugeordnet, erst dann über die IP. Schickt der Anbieter `line` nicht zurück, gewinnt das erste Konto; die Eingangsnummer kann dann falsch sein, Rechte ändern sich dadurch nicht |
| 9 | Absendernummer als Hebel, um über ein beliebiges Konto zu telefonieren | mittel | Das Konto wird nur aus geprüften eigenen Nummern abgeleitet (`VP_EP_<Ziffern>` aus der geprüften Konfiguration), Kontonamen im Dialplan per `FILTER(a-z0-9)`. Ziele, Sperrliste und Kanalbudget gelten unverändert für alle Konten |
| 10 | Aufträge überschreiben sich gegenseitig, halbe Konfiguration | niedrig | Ein neuer Auftrag wird abgelehnt, solange der vorige noch liegt. Der Apply-Dienst prüft die **ganze** neue Kontenliste (doppelte Nummern, doppelte Anmeldung, Hauptkonto) und schreibt erst dann. Bei Fehlern bleibt alles wie es war und die UI zeigt den Grund |
| 11 | Unterbrechung laufender Gespräche durch Änderungen | niedrig | Konten werden per `module reload` übernommen. Nur die externe Adresse (Transport) braucht einen Neustart, und der läuft als `core restart when convenient` |
| 12 | Alte Klartext-Daten in `voicepath.env` | niedrig | Sie sind nur noch Startwerte und werden ignoriert, sobald in der UI gespeichert wurde. Wer will, löscht die `SIP_*`-Zeilen danach (setup.sh braucht sie nicht mehr) |

**Restrisiken:** Eine vollständig kompromittierte UI (Code-Ausführung als `vpui`) kann jetzt Aufträge ohne Passwortabfrage ablegen und so die Zugangsdaten auf einen fremden Server umstellen. Die gespeicherten Passwörter kann sie weiterhin nicht lesen. Die Zuordnung per `line`, die Ausgabe von `pjsip show identify` und `core restart when convenient` unter systemd sind nur mit Unit-Tests geprüft, der Nachtest gegen Asterisk 22.5 steht noch aus.

## Restrisiken aus Feature 1–2
- Die Datacenter-Firewall muss in Proxmox aktiv sein, sonst greifen die CT-Regeln nicht. Das Script warnt nur und schaltet sie nicht selbst ein, um den Host-Zugang nicht zu gefährden.
- Das selbstsignierte Zertifikat verleitet zum Wegklicken von Warnungen (MITM im LAN). Besser: eigene CA oder das Zertifikat auf den Clients importieren.
- Python-Pakete sind auf feste Versionen gepinnt, aber ohne Hash-Pinning (`--require-hashes`). Das sollte vor dem Produktivbetrieb nachgezogen werden.
- TOTP-Secrets liegen unverschlüsselt in der UI-Datenbank (Rechte 700, Benutzer vpui).
- Wer einen Benutzernamen kennt, kann ihn per Fehlversuchen für 15 min sperren. Das ist im LAN akzeptiert.
- Anonyme Anrufer laufen nicht durch das Limit pro Nummer und sind nur über die Gesamtkanäle begrenzt.
- `nesting=1` am LXC ist nötig für die systemd-Härtung und vergrößert die Angriffsfläche leicht.
- Der Asterisk-Teil (Dialplan/PJSIP) ist noch nicht gegen ein echtes Asterisk getestet, siehe Testplan im README.
