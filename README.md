# VoicePath

Selbst gehostete Hotline auf Basis von Asterisk für einen Abschleppdienst: Ansage, danach klingeln alle angemeldeten Agenten gleichzeitig, auf dem Tischtelefon und auf der **normalen Handynummer, ohne App**. Den Anrufablauf bearbeitet man in einer Web-UI als Graph. Für jeden Anruf lässt sich nachsehen, welchen Weg er genommen hat.

Anforderungen und offene Fragen: [REQUIREMENTS.md](REQUIREMENTS.md) · Sicherheitsprüfungen: [SECURITY.md](SECURITY.md)

## Oberfläche ausprobieren (lokal, ohne Proxmox)
Die Web-UI läuft mit Beispieldaten auch auf dem eigenen Rechner (Windows, macOS, Linux; Python 3.11 oder neuer):

```powershell
python -m venv .venv
.venv\Scripts\pip install -r ui/requirements.txt cryptography
.venv\Scripts\python dev/demo.py
```
(Linux/macOS: `.venv/bin/pip` bzw. `.venv/bin/python`.) Danach https://localhost:8443 öffnen, die Zertifikatswarnung bestätigen und mit `admin` / `Demo-Passwort-123` anmelden. Den 2FA-Code zeigt das Konsolenfenster alle 30 s an.
Asterisk und KI laufen dabei nicht. Anrufe, Voicemail und KI-Gespräch sind erfundene Beispiele, „Deploy“ schreibt nur in `dev/demo-data/`. Mit `--reset` beginnt man von vorn. Die Demo lauscht nur auf 127.0.0.1 und wird nicht in den Container installiert.

## Kompletter Testaufbau lokal (Docker, mit Asterisk und KI)
Für Tests auf einem Linux-Rechner mit Docker, ohne Proxmox. Der Container ist privilegiert und nur zum Testen gedacht.
```bash
cp dev/docker/ai.env.example dev/docker/ai.env   # lokale KI und Test-Empfänger
bash dev/docker/ai.sh up            # llama.cpp (Qwen2.5-3B) + Speaches (Whisper, Piper), nur CPU, ca. 7 GB
bash dev/docker/notify-sink.sh up   # Test-SMTP :1025 und SMS-Webhook :9099 (docker logs -f vp-smtp / vp-sms)
bash dev/docker/run.sh up           # Ubuntu 24.04 mit systemd, darin install/setup.sh
```
Danach `https://<Rechner-IP>:8443/` öffnen, das Einmal-Passwort für `admin` steht in der Ausgabe. SIP lauscht auf `<Rechner-IP>:5060/udp`, RTP auf 10000–10200/udp; auf dem Rechner darf nichts anderes Port 5060 belegen. Der SIP-Trunk ist ein Platzhalter. Echte Zugangsdaten in der Web-UI unter **System → SIP-Anbieter** eintragen. Code-Änderungen übernehmen: `bash dev/docker/run.sh update`.
Ist `archive.ubuntu.com` nicht erreichbar, nutzt das Image `de.archive.ubuntu.com` (Build-Argument `UBUNTU_MIRROR`).

## Aufbau

```
Proxmox-Host
└─ LXC "voicepath" (Ubuntu 24.04, unprivilegiert, Proxmox-Firewall: DROP + Regeln)
   ├─ voicepath-asterisk   Asterisk, Benutzer asterisk, ohne Root-Rechte
   ├─ voicepath-apply      prüft die UI-Daten streng und erzeugt daraus die Asterisk-Konfiguration
   ├─ voicepath-ui         Web-UI (FastAPI) auf https://<IP>/, Benutzer vpui, ohne Zugriff auf Asterisk-Secrets
   └─ voicepath-ai         KI-Dienst (AudioSocket nur 127.0.0.1), Benutzer vpai, spricht OpenAI-kompatible Endpunkte an

UI ──(nur Daten: config.json, WAV)──▶ /var/lib/voicepath/control ──▶ apply ──▶ /etc/asterisk/voicepath/*.conf
Asterisk ──▶ vp-trace.log (jeder Schritt jedes Anrufs) ──▶ UI: Anrufe → "Weg ansehen"
```

Die Web-UI schreibt **nie** Asterisk-Konfiguration. Sie legt nur Daten ab. Der Apply-Dienst prüft sie mit demselben Schema ([ui/app/vpschema.py](ui/app/vpschema.py)) und erzeugt erst dann Dialplan und PJSIP. Selbst eine kompromittierte UI kann so keinen Dialplan und keine Befehle einschleusen.

## Installation

Auf dem **Proxmox-Host** als root:

```bash
git clone <repo> voicepath && cd voicepath
bash proxmox/voicepath-lxc.sh
```

Das Script fragt nach Container-ID, Speicher, fester IP, LAN-Netz, Admin-Netz und den SIP-Daten des Anbieters. Danach:
1. Es lädt das Ubuntu-24.04-Template und legt einen unprivilegierten LXC an (`nesting=1`, nötig für die systemd-Härtung).
2. Es schreibt `/etc/pve/firewall/<CTID>.fw`: alles verboten außer SIP/RTP aus LAN und vom Anbieter sowie 443 aus dem Admin-Netz.
   **Die Datacenter-Firewall muss eingeschaltet sein**, sonst greifen die Regeln nicht.
3. Es überträgt die Zugangsdaten nach `/etc/voicepath/voicepath.env` (root, 600) und installiert alles mit [install/setup.sh](install/setup.sh). Die SIP-Daten dort sind nur Startwerte: Sobald in der Web-UI unter **SIP-Anbieter** gespeichert wurde, gelten die Daten aus der UI.
4. Am Ende gibt es das **Einmal-Passwort für `admin`** aus. Beim ersten Login muss man das Passwort ändern und die 2FA einrichten.

Update: `bash proxmox/voicepath-lxc.sh update <CTID>` (legt vorher einen Snapshot an).

Konsole: `pct enter <CTID>`. SSH ist abgeschaltet.

## Erste Schritte in der Web-UI
0. **SIP-Anbieter (System → SIP-Anbieter):** Ein oder mehrere Konten, gemischt aus **Trunk** (Anlagenanschluss mit Rufnummernblock) und **Einzelkonto** (eine Rufnummer mit eigener Anmeldung, z. B. Telekom-Anschluss oder sipgate basic). Je Konto: SIP-Server, optional Outbound-Proxy, Benutzername/SIP-ID, optional abweichender Anmeldename (bei der Telekom meist die E-Mail-Adresse), Passwort, eigene Rufnummer und optional die Anbieter-Netze. Ohne Netze nimmt VoicePath SIP nur von den Adressen an, die Asterisk für den SIP-Server auflöst. Speichern verlangt das eigene Passwort, das SIP-Passwort wird nie wieder angezeigt. Die Seite zeigt je Konto, ob die Anmeldung beim Anbieter klappt.
   - **Eingehend:** Ein Einzelkonto zählt immer als Anruf auf seine eigene Rufnummer, beim Trunk kommt die angerufene Nummer vom Anbieter. Im Anrufablauf bekommt jede Nummer bei Bedarf einen eigenen „Eingang (Nummer)“.
   - **Ausgehend:** Das **Hauptkonto** nehmen Tischtelefone, Agenten-Handys und Notrufe. „Anruf nach draußen“ im Ablauf nimmt das Konto, dem die gewählte Absendernummer gehört; mit „Anrufernummer weitergeben“ das Konto, über das der Anruf kam.
   - **Proxmox-Firewall:** Sie liegt außerhalb des Containers und wird von der UI bewusst nicht verändert. Für ein neues Konto bei einem anderen Anbieter dessen SIP- und RTP-Netze in `/etc/pve/firewall/<CTID>.fw` ergänzen. Ohne Regel klappt es meist trotzdem, weil die Firewall Antworten auf die Registrierung durchlässt, aber der Ton kann in den ersten Sekunden fehlen.
   - Änderungen gelten nach wenigen Sekunden ohne Unterbrechung. Nur die **externe Adresse** (für NAT) braucht einen Asterisk-Neustart, der wartet, bis kein Gespräch mehr läuft.
1. **Telefone:** Tischtelefone anlegen. Das SIP-Passwort wird nur einmal angezeigt.
2. **Agenten:** Name, Mobilnummer und/oder Tischtelefon. Agenten werden an- und abgemeldet (auch durch Dispo-Benutzer).
3. **Rufgruppen:** Wer bei welcher Gruppe klingelt, z. B. „Tag“ und „Bereitschaft Nacht“.
4. **Ansagen:** Begrüßung, Wartehinweis, Voicemail-Hinweis und die **Handy-Bestätigung** („Hotline-Anruf, bitte 1 drücken“) hochladen. Jedes Audioformat geht, der Browser wandelt in Telefonqualität um.
5. **Anrufablauf (Editor wie Node-RED):** Knoten aus der Palette auf die Fläche ziehen, vom Punkt rechts eine Linie auf den nächsten Knoten ziehen, rechts die Eigenschaften einstellen. **Entwurf speichern**, dann **Deploy**. Alte Versionen lassen sich wieder laden.
   **Mehrere Rufnummern:** „Eingang (Nummer)“ aus der Palette ziehen, die angerufene Nummer eintragen (`+4930…`, `030…` oder `0049…`, alle Schreibweisen werden erkannt) und mit dem ersten Knoten verbinden. So bekommt z. B. die Pannenhotline einen anderen Ablauf als das Büro. Anrufe auf Nummern ohne eigenen Eingang starten bei „Alle anderen Nummern“. Die Nummern können auf einem Trunk liegen oder als einzelne Konten unter **SIP-Anbieter** eingetragen sein.
   Knoten: Ansage, Rufgruppe, Zeitsteuerung, Tastenauswahl, Tag setzen, Bedingung (Tag vorhanden / Nummer beginnt mit / Anrufer anonym / auf Rufnummern-Liste / Gruppe besetzt), KI-Aufnahme, KI-Entscheidung, KI-Gespräch, Voicemail, Auflegen. Ein offener Ausgang bedeutet Auflegen, außer bei KI-Knoten: Dort führt er zum **Mensch-Fallback** (im Editor orange markiert).
6. **Anrufe:** Jeder Anruf mit Zeitverlauf (wer klingelte, wer nahm ab, wessen Mailbox ging ran), dem hervorgehobenen Weg im Graph, den Tags und gegebenenfalls dem KI-Gespräch. Über die Tags lässt sich filtern.

## Ansagen
Unter **Ablauf → Ansagen** gibt es drei Wege zu einer Ansage:
- **Datei hochladen:** jedes Format, das der Browser abspielen kann.
- **Im Browser aufnehmen:** Mikrofon freigeben, sprechen, Stopp, anhören, übernehmen. Stille am Anfang und Ende wird abgeschnitten, die Lautstärke angeglichen. Das Mikrofon ist nur auf dieser Seite erlaubt.
- **Text sprechen lassen (KI):** Text eingeben, „Erzeugen“, anhören, übernehmen. Braucht `AI_TTS_*` in `ai.env`. Die UI kennt weder Endpunkt noch Schlüssel, sie gibt nur den Text an den KI-Dienst.

## Weiche
Mehrere Regeln, je Regel ein Ausgang, dazu „sonst“. Die erste zutreffende Regel gewinnt. Regeln: Tag vorhanden, Anrufernummer beginnt mit, Anrufer anonym, Anrufer steht auf Rufnummern-Liste, Rufgruppe hat angemeldete Agenten; jede Regel lässt sich umkehren.

Beispiel direkt hinter dem Eingang: Regel 1 „Anonym“ → Ausgang 1, Regel 2 „Auftragssystem“ (Liste „Auftragssysteme“) → Ausgang 2, z. B. Aufnahme ohne Ansage bis zum Auflegen, sonst normaler Ablauf.

## Rufnummern-Listen
Unter **Team → Rufnummern-Listen** legt ein Admin Listen bekannter Anrufer an, z. B. „Auftragssysteme“ oder „Stammkunden“. Eine Nummer pro Zeile, dahinter optional eine Notiz; jede Schreibweise wird zu `+49…` umgewandelt, ungültige Zeilen werden angezeigt und nichts wird gespeichert. Es zählt nur die ganze Nummer. Änderungen gelten nach wenigen Sekunden, ohne neues Deploy. Eine Liste, die der Ablauf benutzt, lässt sich nicht löschen. Höchstens 50 Listen mit je 2.000 Nummern.

## Anruf nach draußen und die Angerufenen-Seite
- **Ziele:** Unter **Ablauf → Ziele nach draußen** legt ein Admin die erlaubten Nummern an. Erlaubt sind nur deutsche Festnetz- und Mobilnummern, Ausland und Sonderrufnummern sind gesperrt. Der Knoten kann nur diese Ziele anrufen.
- **Angezeigte Nummer:** Nummer des Anrufers (CLIP no screening), unsere Hauptnummer oder die Nummer eines eigenen Eingangs. Als netzseitige Nummer (P-Asserted-Identity) geht immer die Hauptnummer mit; ob die angezeigte Nummer durchkommt, entscheidet der Anbieter.
- **Zwei Seiten:** Der Knoten hat zwei Ausgänge. „Nicht verbunden“ gehört zum Anrufer. „Angerufener“ (gestrichelt, lila) startet die **Angerufenen-Seite**: Diese Knoten laufen beim Angerufenen, bevor beide verbunden werden, z. B. Sprachausgabe „Hier ist die Pannenhotline …“, Ansage, Tastenauswahl „1 = annehmen“, Aufnahme. Sie endet mit **Verbinden**, **Ablehnen** oder offen (= verbinden). Der Anrufer hört solange Freizeichen. Bei „Ablehnen“, besetzt oder keiner Annahme geht der Anrufer über „nicht verbunden“ weiter.
- **Erlaubt auf der Angerufenen-Seite:** Ansage, Sprachausgabe, Tastenauswahl, Zeitsteuerung, Bedingung, Weiche, Tag, Aufnahme, Verbinden, Ablehnen. Ein Knoten darf nicht zu beiden Seiten gehören; der Editor markiert Fehler rot.
- **Grenzen:** Kanalbudget wie bei Rufgruppen, dazu höchstens „Max. gleichzeitige Anrufe nach draußen aus dem Ablauf“ (Einstellungen, Standard 4).

## Aufnahme-Knoten
- **Nachricht:** Der Anrufer spricht nach der Ansage (Ende nach einstellbarer Stille, per Taste oder nach der Höchstdauer), danach geht der Ablauf weiter, z. B. zur Rufgruppe. Die Ansage ist optional: Ohne Ansage beginnt die Aufnahme sofort.
- **Automatische Auftragsanrufe** (Systeme, die nach dem Annehmen sofort losreden): Asterisk nimmt jeden Anruf sofort an, solche Ansagen gingen sonst während Begrüßung und Klingeln verloren. Ablauf dafür, direkt hinter dem Eingang: „Weiche“ oder „Bedingung: Anrufernummer beginnt mit …“ (bekannte Nummern der Systeme) → „Aufnahme: Nachricht“ **ohne Ansage**, Stille **0** → „Tag setzen: auftrag“. Mit Stille 0 wird bis zum Auflegen aufgenommen (höchstens 10 Minuten), Tastentöne beenden die Aufnahme nicht. Begrüßung und Klingeln werden für diese Nummern übersprungen. Die Aufnahme steht beim Anruf, über das Tag findet man alle Auftragsanrufe.
- **Transkript senden** (nur „Nachricht“): Im Knoten „Nach dem Anruf transkribieren“ anhaken und Empfänger auswählen. Ist die Aufnahme beendet (spätestens 20 s nach dem Auflegen), macht der KI-Dienst daraus Transkript, Zusammenfassung und die Felder Standort, Kennzeichen und Rückruf. Die E-Mail enthält alles und auf Wunsch die Aufnahme als MP3, die SMS Anrufer, Uhrzeit und Zusammenfassung. Klappt der Versand nicht, versucht er es bis zu 6-mal (Abstand wachsend bis 1 h). Transkript und Versandstatus stehen beim Anruf unter „Aufnahmen“. Ohne Spracherkennung geht die Nachricht trotzdem raus, nur ohne Text. Aufnahmen unter 1 s (sofort aufgelegt) werden nicht verschickt.
  Einrichtung: Empfänger unter **Ablauf → Empfänger** anlegen (nur diese Adressen sind erlaubt), Zugangsdaten in `/etc/voicepath/ai.env` unter `NOTIFY_*` (SMTP und SMS-Webhook, Beispiele in der Vorlage), dann `systemctl restart voicepath-ai`. Die Seite **KI** zeigt, ob E-Mail und SMS eingerichtet sind.
  Typischer Aufbau für Auftragsanrufe: Weiche (Nummer des Systems) → „Aufnahme: Nachricht“ ohne Ansage, Stille 0, Transkript an Dispo per E-Mail und Bereitschaft per SMS → „Tag setzen: auftrag“.
- **Gespräch mitschneiden:** Ab diesem Knoten wird das spätere Gespräch mit dem Agenten aufgezeichnet, nur solange verbunden.

Aufnahmen stehen beim Anruf unter „Aufnahmen“. Jedes Anhören wird protokolliert, gelöscht wird automatisch nach der Frist unter Einstellungen (Standard 30 Tage).
**Rechtlich:** Ein Gesprächsmitschnitt braucht die Einwilligung aller Beteiligten (§ 201 StGB, DSGVO), also auch der Mitarbeiter (ggf. Betriebsrat). Die Hinweis-Ansage ist deshalb Pflicht. Ob und wie aufgezeichnet wird, verantwortet der Betreiber.

## KI (OpenAI-kompatible Schnittstelle)
Im Container `/etc/voicepath/ai.env` ausfüllen (Vorlage mit Beispielen für OpenAI und lokale Modelle), dann `systemctl restart voicepath-ai`. Den Status zeigt die Seite **KI**.

| Knoten | Was passiert | Ausgänge |
|---|---|---|
| Sprachausgabe (TTS) | Spricht einen festen Text live (kein KI-Hinweis nötig, Texte werden zwischengespeichert). Fällt die Sprachausgabe aus, geht es ohne Ansage weiter | weiter |
| KI-Aufnahme | KI fragt die eingestellten Angaben ab (z. B. Standort, Kennzeichen, Problem). Agenten sehen die Daten live in der Übersicht, während es klingelt | erfasst / will Mensch / Fehler |
| KI-Entscheidung | Anrufer schildert frei sein Anliegen, die KI ordnet es einer Kategorie zu | eine je Kategorie / unklar |
| KI-Gespräch | Freies Gespräch nach Anweisungen, mit Zeit- und Rundenlimit | beendet / an Mensch / Fehler |

Außerdem können Voicemails automatisch transkribiert, zusammengefasst und getaggt werden (Seite **KI**).
Jedes KI-Gespräch beginnt mit dem Pflichthinweis nach KI-Verordnung. Ohne KI-Konfiguration, bei Ausfall oder Zeitüberschreitung (`AI_HTTP_TIMEOUT`, Standard 15 s je Anfrage) nehmen KI-Knoten sofort den Fehler-Ausgang.

### Mensch-Fallback
Unter **Einstellungen** wählt man eine Fallback-Rufgruppe und die Klingeldauer. Dorthin geht ein Anruf, wenn
- ein KI-Ausgang nicht verbunden ist (Fehler, will Mensch, unklar, Kategorien; nur „KI-Gespräch beendet“ legt auf),
- der KI-Dienst ausfällt oder hängt und der Fehler-Ausgang offen ist,
- kein Ablauf veröffentlicht ist oder der Ablauf in einer Endlosschleife hängt.

Nimmt dort niemand ab, folgt die Voicemail. In der Anrufliste tragen solche Anrufe das Tag `fallback`. Die Fallback-Gruppe lässt sich nicht löschen, solange sie eingestellt ist.

### Datenschutz
Wer Cloud-KI nutzt, schickt Stimme und Angaben der Anrufer an den Anbieter. Für Vertrag zur Auftragsverarbeitung, Datenschutzerklärung und Hinweis in der Ansage ist **der Betreiber der jeweiligen Installation** verantwortlich. VoicePath liefert nur die technischen Mittel: KI-Hinweis, Löschfrist, lokale Modelle als Alternative.
Latenz: Pro Gesprächsrunde vergehen etwa 1–3 s (Spracherkennung, Modell, Sprachausgabe). Lokale Modelle ohne GPU sind deutlich langsamer.

## Wichtig für den Betrieb
- **Mailbox der Agenten-Handys:** Am besten abschalten oder die Rufumleitung zur Mailbox auf 30 s oder mehr stellen. Sonst ist die Mailbox schneller als der Agent. Die Taste-1-Bestätigung verhindert zwar, dass eine Mailbox den Anruf „annimmt“, das Handy fällt für die laufende Runde aber aus.
- **Ausfall:** Beim Anbieter eine **Umleitung bei Nichterreichbarkeit** auf ein Bereitschaftshandy einrichten. Fällt im Homelab Strom oder Internet aus, landen Anrufe trotzdem bei einem Menschen.
- **Kanäle:** Jedes klingelnde Handy belegt einen Kanal. `Einstellungen → Gebuchte Sprachkanäle` muss zur Buchung passen.
- **Zertifikat:** Die UI nutzt ein selbstsigniertes Zertifikat (`/var/lib/voicepath/ui/tls/`). Besser: das Zertifikat auf den Dispo-Rechnern importieren oder durch eines der eigenen CA ersetzen. Warnungen nicht dauerhaft wegklicken.
- **Aufbewahrung:** Anrufprotokolle werden 13 Wochen aufbewahrt ([install/logrotate-voicepath](install/logrotate-voicepath)). Das ist für den Datenschutz relevant.

## Testplan vor dem Livegang
Die UI und die Konfigurationserzeugung sind automatisiert getestet. Folgendes muss **gegen das echte Asterisk und den Anbieter** geprüft werden:
1. `asterisk -rx "pjsip show registrations"` zeigt `Registered`, und `dialplan show vp-inbound` lädt ohne Fehler.
2. Testanruf von außen: Ansage ertönt, Tischtelefon **und** Handy klingeln gleichzeitig.
3. Am Handy abheben und nichts drücken: Nach ca. 10 s legt das Handy auf, die anderen klingeln weiter.
4. Am Handy abheben und 1 drücken: Das Gespräch steht, alle anderen hören auf zu klingeln.
5. Am Handy erscheint die **Nummer des Anrufers** (CLIP no screening).
6. Unter „Anrufe → Weg ansehen“ stimmen Zeitverlauf und hervorgehobener Weg.
7. Zeitsteuerung außerhalb der Zeit prüfen; mit Tastenauswahl jede Taste einmal testen.
8. Vom Tischtelefon `00900…` bzw. `0900…` wählen: gesperrt (Ansage, Eintrag im Protokoll).
9. Von außen auf Port 5060/443 scannen (z. B. `nmap -sU -p5060`): nichts erreichbar.
10. KI: `asterisk -rx "module show like audiosocket"` zeigt `app_audiosocket` geladen. Testanruf durch einen KI-Knoten: KI-Hinweis, Rückfrage, Ergebnis im Anrufprotokoll.
11. Mensch-Fallback: `systemctl stop voicepath-ai`, dann anrufen. Die Fallback-Gruppe muss klingeln (Fehler-Ausgang offen) und der Anruf das Tag `fallback` tragen. Danach `systemctl start voicepath-ai`.
12. Mehrere Rufnummern: Jede Nummer einmal anrufen. Im Zeitverlauf stehen „Gewählte Nummer“ und „Eingang: …“. Steht dort „alle anderen Nummern“, obwohl ein Eingang angelegt ist, schickt der Anbieter die Nummer in einem anderen Format: die angezeigte „Gewählte Nummer“ als Eingang eintragen.
13. Aufnahme: Nachricht aufnehmen und beim Anruf anhören. Mit „Transkript senden“: E-Mail mit MP3 und SMS kommen an, beim Anruf steht „gesendet“. Mitschnitt: Hinweis ertönt, Gespräch mit Agent erscheint unter „Aufnahmen“. `asterisk -rx "module show like mixmonitor"` muss `app_mixmonitor` zeigen.
14. Anruf nach draußen: Ziel anlegen, Knoten mit Angerufenen-Seite (Sprachausgabe + „1 = annehmen“) testen. Beim Ziel muss die gewählte Nummer erscheinen (CLIP no screening beim Anbieter freigeschaltet?). „2“ drücken: Anrufer geht über „nicht verbunden“ weiter.

## Notfall-Befehle (im Container)
```bash
cd /opt/voicepath/ui && set -a && . /etc/voicepath/ui.env && set +a
runuser -u vpui -- /opt/voicepath/venv/bin/python -m app.cli reset-password admin
runuser -u vpui -- /opt/voicepath/venv/bin/python -m app.cli reset-mfa admin
journalctl -u voicepath-asterisk -u voicepath-apply -u voicepath-ui -f
asterisk -rx "pjsip show registrations"
```

## Projektstruktur
| Pfad | Inhalt |
|---|---|
| `proxmox/voicepath-lxc.sh` | Proxmox-Helper (Container, Firewall, Installation, Update) |
| `install/` | Setup im Container, systemd-Units (gehärtet), Logrotate |
| `asterisk/config/` | statische Asterisk-Konfiguration (Dialplan-Bausteine, Härtung) |
| `asterisk/vp-apply.py` | Apply-Dienst: prüfen → Konfiguration erzeugen → neu laden → Status |
| `ui/app/` | Web-UI (FastAPI, Jinja, eigener Node-RED-artiger Editor ohne Fremd-JavaScript) |
| `ai/vpai.py` | KI-Dienst: AudioSocket ↔ STT/Chat/TTS, Voicemail-Auswertung |
| `dev/demo.py` | Lokale Demo der Web-UI mit Beispieldaten (wird nicht installiert) |
| `tests/` | Tests ohne Asterisk und Netz: `python -m unittest discover -s tests` |
