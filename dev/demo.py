"""
VoicePath – lokale Demo der Web-UI (Windows, macOS, Linux).

Startet nur die Web-UI mit Beispieldaten auf https://localhost:8443.
Asterisk und KI-Dienst laufen dabei NICHT. „Deploy“ legt die Konfiguration
nur im Demo-Ordner ab. Anrufe, Voicemails und KI-Gespräche sind erfundene
Beispiele, damit Anrufliste, „Weg ansehen“ und KI-Protokoll etwas zeigen.

    python -m venv .venv
    .venv\\Scripts\\pip install -r ui/requirements.txt cryptography    (Linux/macOS: .venv/bin/pip)
    .venv\\Scripts\\python dev/demo.py

Optionen: --port 8443   --reset (Demo-Daten neu anlegen)

Nur für den eigenen Rechner gedacht: Die Demo lauscht ausschließlich auf
127.0.0.1, benutzt ein Wegwerf-Zertifikat und ein bekanntes Passwort.
"""
import argparse
import datetime
import io
import json
import os
import shutil
import sys
import threading
import time
import wave

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER, PASSWORD = "admin", "Demo-Passwort-123"


def setup_env(data):
    for d in ("control/desired", "control/prompts", "control/status", "logs", "vm/INBOX", "vm/Old",
              "ai/calls", "ai/vm", "ai/status", "ai/ttsreq", "ai/ttsres", "ai/rec", "ai/recjob", "rec", "tls"):
        os.makedirs(os.path.join(data, d), exist_ok=True)
    os.environ.update(VP_DB=os.path.join(data, "ui.db"), VP_CONTROL=os.path.join(data, "control"),
                      VP_LOGS=os.path.join(data, "logs"), VP_VOICEMAIL=os.path.join(data, "vm"),
                      VP_AI_DIR=os.path.join(data, "ai"), VP_REC_DIR=os.path.join(data, "rec"),
                      UI_HOSTS="localhost,127.0.0.1")
    sys.path.insert(0, os.path.join(REPO, "ui"))


def make_cert(data):
    key_p, crt_p = os.path.join(data, "tls", "key.pem"), os.path.join(data, "tls", "cert.pem")
    if os.path.exists(key_p) and os.path.exists(crt_p):
        return key_p, crt_p
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        sys.exit("Bitte zuerst installieren:  pip install cryptography")
    import ipaddress
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    with open(key_p, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    with open(crt_p, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return key_p, crt_p


DEMO_FLOW = {
    "entry": "n1", "entry_xy": [40, 230],
    "dids": [{"id": "e1", "number": "+4930123456", "label": "Pannenhotline", "next": "n1", "x": 40, "y": 110},
             {"id": "e2", "number": "+4930123459", "label": "Büro", "next": "n3", "x": 40, "y": 30},
             {"id": "e3", "number": "+4930123460", "label": "Werkstatt-Linie", "next": "n8", "x": 40, "y": 520}],
    "nodes": [
        {"id": "n1", "type": "announcement", "label": "Begrüßung", "x": 290, "y": 200, "prompt": "hotline-ansage",
         "next": "n2"},
        {"id": "n2", "type": "timecheck", "label": "Geschäftszeit?", "x": 550, "y": 200, "match": "n3", "nomatch": "n4",
         "rules": [{"days": ["mon", "tue", "wed", "thu", "fri"], "from": "07:00", "to": "18:00"}]},
        {"id": "n3", "type": "ringgroup", "label": "Disposition", "x": 830, "y": 80, "group": 1, "ring_time": 30,
         "rounds": 2, "between_prompt": "bitte-warten", "next": "n7"},
        {"id": "n4", "type": "tag", "label": "Nachtanruf", "x": 830, "y": 330, "tags": ["nacht"], "next": "n5"},
        {"id": "n5", "type": "ai_intake", "label": "KI nimmt Daten auf", "x": 1090, "y": 330,
         "intro": "Ich nehme kurz Ihre Daten auf, danach verbinde ich Sie mit dem Bereitschaftsdienst.",
         "fields": [{"key": "standort", "question": "Wo steht das Fahrzeug?"},
                    {"key": "kennzeichen", "question": "Wie lautet das Kennzeichen?"},
                    {"key": "problem", "question": "Was ist passiert?"}],
         "tags": ["panne", "unfall", "dringend"], "max_turns": 10,
         "out": {"done": "n6", "human": "n6", "fail": ""}},
        {"id": "n6", "type": "ringgroup", "label": "Bereitschaft Nacht", "x": 1370, "y": 330, "group": 2,
         "ring_time": 30, "rounds": 3, "between_prompt": "bitte-warten", "next": "n7"},
        {"id": "n8", "type": "switch", "label": "Wer ruft an?", "x": 290, "y": 520,
         "rules": [{"label": "Anonym", "kind": "anonymous", "negate": False},
                   {"label": "Auftragssystem", "kind": "caller_list", "list": 1, "negate": False},
                   {"label": "Mobilfunk", "kind": "caller_prefix", "prefixes": ["+4915", "+4916", "+4917"], "negate": False}],
         "out": {"r1": "n3", "r2": "n14", "r3": "n9", "else": "n3"}},
        {"id": "n14", "type": "record", "label": "Auftrag aufnehmen", "x": 550, "y": 760, "mode": "message",
         "prompt": "", "max_seconds": 600, "silence": 0, "next": ""},
        {"id": "n9", "type": "dial_out", "label": "Werkstatt anrufen", "x": 550, "y": 520, "destination": 1,
         "cli": "caller", "ring_time": 30, "callee": "n10", "next": "n3"},
        {"id": "n10", "type": "ai_say", "label": "Hinweis an Werkstatt", "x": 830, "y": 560, "tags": [],
         "text": "Hier ist die Pannenhotline mit einem Kundenanruf.", "out": {"done": "n11"}},
        {"id": "n11", "type": "menu", "label": "1 = annehmen", "x": 1090, "y": 560, "prompt": "agent-bestaetigen",
         "options": {"1": "n12", "2": "n13"}, "timeout": 5, "tries": 2, "default": "n13"},
        {"id": "n12", "type": "connect", "label": "Verbinden", "x": 1370, "y": 520},
        {"id": "n13", "type": "reject", "label": "Ablehnen", "x": 1370, "y": 640},
        {"id": "n7", "type": "voicemail", "label": "Nachricht aufnehmen", "x": 1650, "y": 200,
         "prompt": "niemand-erreichbar"},
    ],
}


def silence_wav(seconds=2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 8000 * seconds)
    return buf.getvalue()


def seed(data):
    from contextlib import closing
    import pyotp
    from app import bridge, db, security as sec

    db.init()
    with closing(db.connect()) as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (USER,)).fetchone():
            return c.execute("SELECT totp_secret FROM users WHERE username=?", (USER,)).fetchone()[0]
        secret = pyotp.random_base32()
        c.execute("INSERT INTO users(username,pw_hash,role,must_change_pw,mfa_enabled,totp_secret,created) "
                  "VALUES(?,?,'admin',0,1,?,?)", (USER, sec.hash_password(PASSWORD), secret, time.time()))
        c.execute("INSERT INTO phones(ext,name,md5_cred) VALUES('201','Dispo 1',?)", ("0" * 32,))
        for aid, name, ext, mob, act in [(1, "Max Dispo", "201", "", 1), (2, "Erika Fahrerin", "", "01701234567", 1),
                                         (3, "Jonas Fahrer", "", "01717654321", 1), (4, "Lea Urlaub", "", "01729999999", 0)]:
            c.execute("INSERT INTO agents(id,name,ext,mobile,active) VALUES(?,?,?,?,?)", (aid, name, ext, mob, act))
        c.execute("UPDATE groups SET name='Disposition' WHERE id=1")
        c.execute("INSERT INTO destinations(id,name,number) VALUES(1,'Partnerwerkstatt Müller','0301234567')")
        c.execute("INSERT INTO recipients(id,name,kind,address) VALUES(1,'Disposition','email','dispo@example.org')")
        c.execute("INSERT INTO recipients(id,name,kind,address) VALUES(2,'Bereitschaftshandy','sms','01701234567')")
        c.execute("INSERT INTO groups(id,name) VALUES(2,'Bereitschaft Nacht')")
        c.execute("INSERT INTO number_lists(id,name) VALUES(1,'Auftragssysteme'),(2,'Stammkunden')")
        c.executemany("INSERT INTO number_list_entries(list_id,number,note) VALUES(?,?,?)",
                      [(1, "+4930555100", "Auftragssystem ADAC"), (1, "+4989555200", "Auftragssystem Versicherung"),
                       (2, "+491701112233", "Autohaus Schmidt")])
        for g, a in [(1, 1), (1, 2), (1, 3), (2, 2), (2, 3), (2, 4)]:
            c.execute("INSERT INTO group_members(group_id,agent_id) VALUES(?,?)", (g, a))
        c.execute("INSERT INTO flow_versions(version,ts,username,json) VALUES(2,?,?,?)",
                  (time.time() - 86400, USER, json.dumps(DEMO_FLOW, ensure_ascii=False)))
        db.set_setting(c, "flow_draft", json.dumps(DEMO_FLOW, ensure_ascii=False))
        db.set_setting(c, "ai_vm_enabled", "1")
        db.set_setting(c, "ai_vm_tags", "panne,unfall,rueckruf")
        bridge.publish_config(c)

    # Erfundene Anrufe für Anrufliste und „Weg ansehen“
    now = int(time.time())
    calls = []

    def call(start, lid, caller, events, did="+4930123456", entry="e1"):
        calls.extend([f"{start}|{lid}|call|start|{caller}", f"{start}|{lid}|call|did|{did}",
                      f"{start}|{lid}|call|flow|2", f"{start}|{lid}|call|entry|{entry}"])
        calls.extend(f"{start + dt}|{lid}|{src}|{ev}|{det}" for dt, src, ev, det in events)

    t1, t2, t3, t4 = now - 7200, now - 5400, now - 1800, now - 600
    call(t1, f"{t1}.11", "+4915112345678", [
        (0, "n1", "enter", "announcement"), (6, "n2", "enter", "timecheck"), (6, "n2", "match", ""),
        (6, "n3", "enter", "ringgroup"), (6, "n3", "ring", "1"), (7, "agent2", "ringmobile", ""),
        (7, "agent3", "ringmobile", ""), (16, "agent3", "declined", "mobile"), (19, "agent2", "answered", "mobile"),
        (260, "call", "end", "16")])
    call(t2, f"{t2}.12", "+4917298765432", [
        (0, "n3", "enter", "ringgroup"), (0, "n3", "ring", "1"), (30, "n3", "ring", "2"), (62, "n3", "noanswer", ""),
        (62, "n7", "enter", "voicemail"), (66, "n7", "voicemail", ""), (104, "call", "end", "16")],
         did="030123459", entry="e2")
    call(t3, f"{t3}.13", "+4916055511122", [
        (0, "n1", "enter", "announcement"), (6, "n2", "enter", "timecheck"), (6, "n2", "nomatch", ""),
        (6, "n4", "enter", "tag"), (6, "n4", "tag", "nacht"), (6, "n5", "enter", "aiintake"), (6, "n5", "ai", "start"),
        (48, "n5", "tag", "panne"), (48, "n5", "aiout", "done"), (48, "n6", "enter", "ringgroup"),
        (48, "n6", "ring", "1"), (49, "agent3", "ringmobile", ""), (58, "agent3", "answered", "mobile"),
        (300, "call", "end", "16")])
    call(t4, f"{t4}.14", "+4915700000001", [
        (0, "n1", "enter", "announcement"), (6, "n2", "enter", "timecheck"), (6, "n2", "nomatch", ""),
        (6, "n4", "enter", "tag"), (6, "n4", "tag", "nacht"), (6, "n5", "enter", "aiintake"), (6, "n5", "ai", "start"),
        (21, "n5", "aiout", "fail"), (21, "call", "fallback", "1"), (21, "call", "fallbackring", ""),
        (81, "call", "fallbackvm", ""), (84, "call", "voicemail", ""), (120, "call", "end", "16")])
    with open(os.path.join(data, "logs", "vp-trace.log"), "w", encoding="utf-8") as f:
        f.write("\n".join(calls) + "\n")

    ai_log = {"linkedid": f"{t3}.13", "caller": "+4916055511122", "updated": t3 + 48, "nodes": [{
        "node": "n5", "type": "ai_intake", "label": "KI nimmt Daten auf", "started": t3 + 6, "result": "done",
        "ended": t3 + 48, "tags": ["panne"],
        "fields": {"standort": "A9 Richtung München, Parkplatz Fürholzen", "kennzeichen": "M-AB 1234",
                   "problem": "Motor geht aus, springt nicht mehr an"},
        "turns": [
            {"who": "bot", "text": "Hinweis: Sie sprechen mit einem automatischen Sprachassistenten. Ich nehme kurz "
                                   "Ihre Daten auf, danach verbinde ich Sie mit dem Bereitschaftsdienst.", "ts": t3 + 7},
            {"who": "bot", "text": "Wo steht das Fahrzeug?", "ts": t3 + 12},
            {"who": "caller", "text": "Auf der A9 Richtung München, Parkplatz Fürholzen.", "ts": t3 + 18},
            {"who": "bot", "text": "Danke. Wie lautet das Kennzeichen?", "ts": t3 + 21},
            {"who": "caller", "text": "M AB 1234.", "ts": t3 + 26},
            {"who": "bot", "text": "Was ist passiert?", "ts": t3 + 29},
            {"who": "caller", "text": "Der Motor ist einfach ausgegangen und springt nicht mehr an.", "ts": t3 + 37},
            {"who": "bot", "text": "Danke, ich verbinde Sie jetzt.", "ts": t3 + 45}]}]}
    with open(os.path.join(data, "ai", "calls", f"{t3}.13.json"), "w", encoding="utf-8") as f:
        json.dump(ai_log, f, ensure_ascii=False)

    # Erfundene Voicemail mit KI-Auswertung
    vm = os.path.join(data, "vm", "INBOX")
    with open(os.path.join(vm, "msg0000.txt"), "w", encoding="utf-8") as f:
        f.write(f"[message]\ncallerid=\"+4917298765432\" <+4917298765432>\norigtime={t2 + 66}\nduration=34\n")
    with open(os.path.join(vm, "msg0000.wav"), "wb") as f:
        f.write(silence_wav())
    with open(os.path.join(data, "ai", "vm", f"{t2 + 66}-msg0000.json"), "w", encoding="utf-8") as f:
        json.dump({"msg": "msg0000", "origtime": t2 + 66, "ts": t2 + 130, "tags": ["rueckruf"],
                   "transcript": "Hallo, hier Müller, ich wollte fragen, wann mein Auto abgeholt wird. "
                                 "Bitte rufen Sie mich zurück unter 0172 9876543.",
                   "summary": "Herr Müller fragt nach dem Abholtermin und bittet um Rückruf.",
                   "fields": {"rueckruf": "0172 9876543"}}, f, ensure_ascii=False)
    with open(os.path.join(data, "rec", f"{t3}.13-n5.wav"), "wb") as f:
        f.write(silence_wav(3))
    with open(os.path.join(data, "ai", "rec", f"{t3}.13-n5.json"), "w", encoding="utf-8") as f:
        json.dump({"lid": f"{t3}.13", "node": "n5", "caller": "+4915112345678", "start": t3, "stt_tries": 0,
                   "transcript": "Auftrag 4711, Pannenfahrzeug auf der A2 Höhe Parkplatz Lappwald, Kennzeichen BS-AB 123, "
                                 "Rückruf bitte an 0151 12345678.",
                   "summary": "Auftrag 4711: Panne auf der A2 am Parkplatz Lappwald.",
                   "fields": {"standort": "A2, Parkplatz Lappwald", "kennzeichen": "BS-AB 123", "rueckruf": "0151 12345678"},
                   "sent": [{"rid": 1, "name": "Disposition", "kind": "email", "ok": True, "final": False, "tries": 0,
                             "error": "", "ts": t3 + 140},
                            {"rid": 2, "name": "Bereitschaftshandy", "kind": "sms", "ok": False, "final": False, "tries": 1,
                             "error": "Webhook: HTTP 503", "next_try": t3 + 260}]}, f, ensure_ascii=False)
    for slug in ("hotline-ansage", "bitte-warten"):
        with open(os.path.join(data, "control", "prompts", slug + ".wav"), "wb") as f:
            f.write(silence_wav())
    return secret


def fake_status(data):
    """Hält die Statusdateien frisch, die sonst Asterisk/Apply und der KI-Dienst schreiben."""
    while True:
        now = time.time()
        st = {"ts": now, "asterisk_up": True, "trunk_registered": True, "active_calls": 0, "phones_online": ["201"],
              "last_apply": {"ts": now, "ok": True, "errors": []}}
        ai = {"ts": now, "enabled": True, "config_error": "", "active": 0, "calls_total": 2,
              "last_error": "Demo: ReadTimeout beim Chat-Endpunkt (Anruf ging an den Mensch-Fallback)",
              "endpoints": {"CHAT": {"host": "api.example.com", "model": "demo-chat"},
                            "STT": {"host": "api.example.com", "model": "demo-stt"},
                            "TTS": {"host": "api.example.com", "model": "demo-tts"}}}
        for path, obj in ((os.path.join(data, "control", "status", "status.json"), st),
                          (os.path.join(data, "ai", "status", "status.json"), ai)):
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f)
            os.replace(tmp, path)
        time.sleep(20)


def fake_tts(data):
    """Ersetzt in der Demo die KI-Sprachausgabe: statt Sprache eine kurze Tonfolge (Platzhalter)."""
    import math
    import re
    req, res = os.path.join(data, "ai", "ttsreq"), os.path.join(data, "ai", "ttsres")
    while True:
        time.sleep(1)
        for n in os.listdir(req):
            if not re.fullmatch(r"[0-9a-f]{32}\.json", n):
                continue
            path = os.path.join(req, n)
            try:
                text = json.load(open(path, encoding="utf-8"))["text"]
            except (OSError, ValueError, KeyError):
                text = ""
            os.remove(path)
            frames = bytearray()
            for i, ch in enumerate(text[:60]):  # je Zeichen ein kurzer Ton, Pausen bei Leerzeichen
                f = 0 if ch == " " else 300 + (ord(ch) % 20) * 25
                for k in range(640):
                    v = int(6000 * math.sin(2 * math.pi * f * k / 8000)) if f else 0
                    frames += v.to_bytes(2, "little", signed=True)
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(bytes(frames) or b"\x00\x00" * 800)
            with open(os.path.join(res, n[:-5] + ".wav"), "wb") as f:
                f.write(buf.getvalue())


def show_codes(secret):
    import pyotp
    totp, last = pyotp.TOTP(secret), None
    while True:
        code = totp.now()
        if code != last:
            print(f"  2FA-Code für die Anmeldung: {code}   (neu alle 30 s)", flush=True)
            last = code
        time.sleep(2)


def main():
    ap = argparse.ArgumentParser(description="VoicePath Web-UI lokal mit Beispieldaten starten")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--data", default=os.path.join(REPO, "dev", "demo-data"))
    ap.add_argument("--reset", action="store_true", help="Demo-Daten löschen und neu anlegen")
    a = ap.parse_args()
    data = os.path.abspath(a.data)
    marker = os.path.join(data, ".voicepath-demo")
    # Schutz: Nie einen fremden Datenordner (z. B. eine echte Installation) benutzen oder löschen
    if os.path.isdir(data) and os.listdir(data) and not os.path.exists(marker):
        sys.exit(f"{data} ist kein Demo-Ordner (Markierung fehlt). Abbruch, es wurde nichts verändert.")
    if a.reset and os.path.isdir(data):
        shutil.rmtree(data)
    os.makedirs(data, exist_ok=True)
    open(marker, "a").close()
    setup_env(data)
    key, crt = make_cert(data)
    secret = seed(data)
    threading.Thread(target=fake_status, args=(data,), daemon=True).start()
    threading.Thread(target=fake_tts, args=(data,), daemon=True).start()
    print(f"""
VoicePath-Demo läuft:  https://localhost:{a.port}
  Benutzer: {USER}
  Passwort: {PASSWORD}
  Die Browser-Warnung zum Zertifikat ist hier normal (Wegwerf-Zertifikat der Demo).
  Asterisk und KI laufen nicht; Anrufe, Voicemail und KI-Gespräche sind Beispiele.
  „Text sprechen lassen“ liefert in der Demo nur eine Tonfolge statt echter Sprache.
  Beenden: Strg+C   Neu anfangen: --reset
""", flush=True)
    threading.Thread(target=show_codes, args=(secret,), daemon=True).start()
    import uvicorn
    os.chdir(os.path.join(REPO, "ui"))
    uvicorn.run("app.main:app", host="127.0.0.1", port=a.port, ssl_keyfile=key, ssl_certfile=crt,
                log_level="warning")


if __name__ == "__main__":
    main()
