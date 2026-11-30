"""
Schnittstelle zwischen UI und Asterisk – ausschließlich über Dateien:
  schreibt: control/desired/config.json, control/prompts/*.wav
  liest:    control/status/status.json, Trace-/Security-Log, Voicemail-Spool
"""
import configparser
import gzip
import io
import json
import os
import re
import secrets
import time
import wave

from . import vpschema as S

CONTROL = os.environ.get("VP_CONTROL", "/var/lib/voicepath/control")
DESIRED = os.path.join(CONTROL, "desired", "config.json")
PROMPT_DIR = os.path.join(CONTROL, "prompts")
STATUS = os.path.join(CONTROL, "status", "status.json")
LOGS = os.environ.get("VP_LOGS", "/var/log/asterisk")
TRACE = os.path.join(LOGS, "vp-trace.log")
SECURITY_LOG = os.path.join(LOGS, "security")
VM_BASE = os.environ.get("VP_VOICEMAIL", "/var/spool/asterisk/voicemail/hotline/100")
VM_FOLDERS = ("INBOX", "Old")
RE_LINKEDID = re.compile(r"[0-9]{6,12}\.[0-9]{1,9}")
RE_MSG = re.compile(r"msg[0-9]{4}")
MAX_WAV = 4_000_000


def _atomic_write(path, data, mode=0o660):
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


# ---------------------------------------------------------------- Konfiguration
def published_flow(c):
    r = c.execute("SELECT version, json FROM flow_versions ORDER BY version DESC LIMIT 1").fetchone()
    return r["version"], json.loads(r["json"])


def flow_version(c, version):
    r = c.execute("SELECT json FROM flow_versions WHERE version=?", (version,)).fetchone()
    return json.loads(r["json"]) if r else None


def build_config(c, flow=None, version=None):
    if flow is None:
        version, flow = published_flow(c)
    settings = {r["key"]: int(r["value"]) for r in c.execute("SELECT key,value FROM settings")
                if r["key"] in S.SETTINGS}
    groups = []
    for g in c.execute("SELECT id,name FROM groups ORDER BY id"):
        members = [r["agent_id"] for r in c.execute("SELECT agent_id FROM group_members WHERE group_id=?", (g["id"],))]
        groups.append({"id": g["id"], "name": g["name"], "members": members})
    raw_ai = {r["key"]: r["value"] for r in c.execute("SELECT key,value FROM settings WHERE key LIKE 'ai_%'")}
    ai = {"vm_enabled": raw_ai.get("ai_vm_enabled") == "1",
          "vm_tags": [t for t in raw_ai.get("ai_vm_tags", "").split(",") if t],
          "vm_instructions": raw_ai.get("ai_vm_instructions", ""),
          "disclosure": raw_ai.get("ai_disclosure") or S.DEFAULT_DISCLOSURE}
    return {
        "ai": ai,
        "version": version,
        "settings": settings,
        "phones": [dict(ext=r["ext"], name=r["name"], md5_cred=r["md5_cred"])
                   for r in c.execute("SELECT * FROM phones ORDER BY ext")],
        "agents": [dict(id=r["id"], name=r["name"], ext=r["ext"], mobile=r["mobile"], active=bool(r["active"]))
                   for r in c.execute("SELECT * FROM agents ORDER BY id")],
        "groups": groups,
        "prompts": [r["slug"] for r in c.execute("SELECT slug FROM prompts ORDER BY slug")],
        "destinations": [dict(id=r["id"], name=r["name"], number=r["number"])
                         for r in c.execute("SELECT * FROM destinations ORDER BY id")],
        "lists": [dict(id=r["id"], name=r["name"],
                       numbers=[e["number"] for e in c.execute(
                           "SELECT number FROM number_list_entries WHERE list_id=? ORDER BY number", (r["id"],))])
                  for r in c.execute("SELECT id,name FROM number_lists ORDER BY id")],
        "recipients": [dict(id=r["id"], name=r["name"], kind=r["kind"], address=r["address"])
                       for r in c.execute("SELECT * FROM recipients ORDER BY id")],
        "flow": flow,
    }


def publish_config(c):
    """Prüft die komplette Konfiguration und übergibt sie an den Apply-Dienst."""
    cfg = S.validate_config(build_config(c))  # wirft S.Invalid
    _atomic_write(DESIRED, json.dumps(cfg, ensure_ascii=False, indent=1).encode("utf-8"))
    return cfg


def read_status():
    try:
        with open(STATUS, "rb") as f:
            data = f.read(200_000)
        st = json.loads(data)
        st["stale"] = time.time() - float(st.get("ts", 0)) > 60
        return st
    except (OSError, ValueError):
        return {"stale": True}


# ---------------------------------------------------------------- SIP-Anbieter
# Die UI kennt das gespeicherte Passwort nicht: Sie legt nur einen Auftrag ab, den der Apply-Dienst
# prüft, übernimmt und sofort löscht. Zurück kommt nur control/status/trunk.json (ohne Passwort).
TRUNK_INBOX = os.path.join(CONTROL, "trunk", "request.json")
TRUNK_STATUS = os.path.join(CONTROL, "status", "trunk.json")


def trunk_status():
    st = _read_json(TRUNK_STATUS, 100_000) or {}
    st["stale"] = time.time() - float(st.get("ts", 0) or 0) > 60
    st["pending"] = os.path.lexists(TRUNK_INBOX)
    return st


def trunk_request(action, account=None, aid=None, external_address=None):
    """Legt einen Auftrag für den Apply-Dienst ab. Gibt die Auftrags-ID zurück."""
    S.need(action in ("save", "delete", "main", "external", "register"), "Auftrag ungültig")
    rid = secrets.token_hex(8)
    req = {"id": rid, "action": action}
    if action == "save":
        req["account"] = S.validate_account(account, password_required=False)
    elif action in ("delete", "main"):
        req["account_id"] = S.as_int(aid, 1, 99, "Konto-Nummer")
    elif action == "register" and aid is not None:
        req["account_id"] = S.as_int(aid, 1, 99, "Konto-Nummer")
    elif action == "external":
        req["external_address"] = S.as_str(external_address, S.RE_HOST, "Externe Adresse", optional=True)
    data = json.dumps(req).encode("utf-8")
    # Verzeichnis 0730 asterisk:vpui: nur die UI schreibt hinein, nur der Apply-Dienst (Besitzer) liest.
    # Die Datei braucht deshalb Lesen für "andere" (= asterisk); andere Benutzer kommen nicht ins Verzeichnis.
    tmp = f"{TRUNK_INBOX}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o604)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, TRUNK_INBOX)
    return rid


# ---------------------------------------------------------------- Ansagen
def prompt_path(slug):
    S.as_str(slug, S.RE_SLUG, "Ansage")
    return os.path.join(PROMPT_DIR, slug + ".wav")


def prompt_exists(slug):
    return os.path.isfile(prompt_path(slug))


def save_prompt(slug, data):
    """Nimmt nur PCM-WAV 8 kHz/mono/16 Bit an und schreibt die Datei neu (normalisiert)."""
    S.need(len(data) <= MAX_WAV, "Datei zu groß")
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            fmt = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype())
            S.need(fmt == (1, 2, 8000, "NONE"), "Format muss WAV 8 kHz, mono, 16 Bit sein")
            n = w.getnframes()
            S.need(0 < n <= 8000 * 240, "Die Ansage darf höchstens 4 Minuten lang sein")
            frames = w.readframes(n)
    except (wave.Error, EOFError):
        raise S.Invalid("Keine gültige WAV-Datei")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as o:
        o.setnchannels(1)
        o.setsampwidth(2)
        o.setframerate(8000)
        o.writeframes(frames)
    _atomic_write(prompt_path(slug), buf.getvalue())


# Text-zu-Sprache für Ansagen: Die UI kennt weder Endpunkt noch Schlüssel. Sie legt nur
# den Text ab, der KI-Dienst erzeugt das WAV (8 kHz) und legt es in ttsres ab.
RE_TTS_ID = re.compile(r"[0-9a-f]{32}")
TTS_MAX_CHARS = 600


def tts_dirs():
    base = os.environ.get("VP_AI_DIR", "/var/lib/voicepath/ai")
    return os.path.join(base, "ttsreq"), os.path.join(base, "ttsres")


def tts_request(text):
    text = " ".join((text or "").split())
    S.need(0 < len(text) <= TTS_MAX_CHARS and S.RE_TEXT.fullmatch(text) is not None,
           f"Text fehlt oder ist länger als {TTS_MAX_CHARS} Zeichen")
    req, _ = tts_dirs()
    tid = secrets.token_hex(16)
    _atomic_write(os.path.join(req, tid + ".json"), json.dumps({"text": text}, ensure_ascii=False).encode("utf-8"))
    return tid


def tts_state(tid):
    S.need(RE_TTS_ID.fullmatch(tid or "") is not None, "Anfrage ungültig")
    req, res = tts_dirs()
    if os.path.isfile(os.path.join(res, tid + ".wav")):
        return {"state": "done"}
    err = _read_json(os.path.join(res, tid + ".err"), 4096)
    if err is not None:
        return {"state": "error", "error": str(err.get("error", "Fehler"))[:200]}
    if os.path.exists(os.path.join(req, tid + ".json")):
        return {"state": "pending"}
    return {"state": "pending"}


def tts_wav(tid):
    S.need(RE_TTS_ID.fullmatch(tid or "") is not None, "Anfrage ungültig")
    p = os.path.join(tts_dirs()[1], tid + ".wav")
    S.need(os.path.isfile(p) and not os.path.islink(p), "Noch nicht fertig")
    with open(p, "rb") as f:
        data = f.read(MAX_WAV + 1)
    S.need(len(data) <= MAX_WAV, "Datei zu groß")
    return data


def delete_prompt_file(slug):
    try:
        os.remove(prompt_path(slug))
    except FileNotFoundError:
        pass


# ---------------------------------------------------------------- Anruf-Protokoll (Trace)
RE_TRACE = re.compile(r"([0-9]{9,11})\|([0-9]{6,12}\.[0-9]{1,9})\|([a-z0-9]{1,24})\|([a-z0-9]{1,24})\|([0-9A-Za-z+:.]{0,80})")
TRACE_FILES = 14
TRACE_MAX_BYTES = 30_000_000


def _trace_lines(max_files=TRACE_FILES):
    """Liefert Zeilen aus vp-trace.log und rotierten Dateien (neueste zuletzt)."""
    files = ([TRACE, TRACE + ".1"] + [f"{TRACE}.{i}.gz" for i in range(2, TRACE_FILES + 1)])[:max_files]
    chunks, total = [], 0
    for path in files:
        try:
            opener = gzip.open if path.endswith(".gz") else open
            with opener(path, "rb") as f:
                data = f.read(TRACE_MAX_BYTES - total + 1)
        except OSError:
            continue
        total += len(data)
        chunks.append(data.decode("utf-8", "replace"))
        if total >= TRACE_MAX_BYTES:
            break
    for chunk in reversed(chunks):
        yield from chunk.splitlines()


def read_trace(max_files=TRACE_FILES):
    calls = {}
    for line in _trace_lines(max_files):
        m = RE_TRACE.fullmatch(line.strip())
        if not m:
            continue
        ts, lid, src, ev, detail = m.groups()
        calls.setdefault(lid, []).append((int(ts), src, ev, detail))
    return calls


HANGUP_CAUSES = {"16": "normal", "17": "besetzt", "18": "keine Reaktion", "19": "keine Annahme",
                 "21": "abgelehnt", "27": "Ziel gestört", "34": "keine Leitung frei", "38": "Netz gestört"}


def summarize(lid, events, agent_names):
    s = {"id": lid, "start": events[0][0], "end": None, "caller": "", "did": "", "direction": "Hotline",
         "flow_version": None, "path": [], "answered_by": None, "answered_kind": None, "answered_ts": None,
         "outcome": "Aufgelegt", "cause": None, "tags": [], "sys_tags": [], "entry": "default"}
    voicemail = flood = fallback = recorded = False
    for ts, src, ev, detail in events:
        if src == "call":
            if ev == "start":
                s["caller"] = detail
            elif ev == "did":
                s["did"] = detail
            elif ev == "flow" and detail.isdigit():
                s["flow_version"] = int(detail)
            elif ev == "out":
                s["direction"] = "Ausgehend"
                s["caller"] = detail
            elif ev == "outdenied":
                s["direction"] = "Ausgehend"
                s["caller"] = detail
                s["outcome"] = "Gesperrt"
            elif ev == "flood":
                flood = True
            elif ev == "fallback":
                fallback = True
            elif ev == "entry" and (detail == "default" or S.RE_DID_ID.fullmatch(detail)):
                s["entry"] = detail
            elif ev == "voicemail":
                voicemail = True
            elif ev == "end":
                s["end"] = ts
                s["cause"] = detail
        elif ev == "enter" and S.RE_NODE.fullmatch(src):
            s["path"].append(src)
        elif ev == "voicemail":
            voicemail = True
        elif ev == "record":
            recorded = True
        elif ev == "tag" and S.RE_TAG.fullmatch(detail) and detail not in s["tags"]:
            s["tags"].append(detail)
        elif src.startswith("agent") and ev == "answered" and s["answered_by"] is None:
            aid = src[5:]
            s["answered_by"] = agent_names.get(int(aid), f"Agent {aid}") if aid.isdigit() else src
            s["answered_kind"] = "Handy" if detail == "mobile" else "Tischtelefon"
            s["answered_ts"] = ts
    if s["answered_by"]:
        s["outcome"] = f"Angenommen: {s['answered_by']}"
    elif voicemail:
        s["outcome"] = "Voicemail"
    elif flood:
        s["outcome"] = "Abgewiesen (Flutschutz)"
    elif s["direction"] == "Ausgehend" and s["outcome"] != "Gesperrt":
        s["outcome"] = "Ausgehend"
    elif s["direction"] == "Hotline":
        s["outcome"] = "Verpasst"
    if s["answered_ts"] and s["end"]:
        s["talk"] = max(0, s["end"] - s["answered_ts"])
    s["sys_tags"] = [{"Verpasst": "verpasst", "Voicemail": "voicemail", "Gesperrt": "gesperrt",
                      "Abgewiesen (Flutschutz)": "flutschutz", "Ausgehend": "ausgehend"}.get(s["outcome"], "angenommen"
                     if s["answered_by"] else "aufgelegt")]
    if fallback:
        s["sys_tags"].append("fallback")
    if recorded:
        s["sys_tags"].append("aufnahme")
    return s


def call_list(agent_names, limit=300, max_files=TRACE_FILES, tag=None):
    calls = read_trace(max_files)
    out = [summarize(lid, ev, agent_names) for lid, ev in calls.items()]
    if tag:
        out = [c for c in out if tag in c["tags"] or tag in c["sys_tags"]]
    out.sort(key=lambda x: x["start"], reverse=True)
    return out[:limit]


def call_detail(lid, agent_names, node_labels):
    events = read_trace().get(lid)
    if not events:
        return None, []
    timeline = []
    t0 = events[0][0]
    for ts, src, ev, detail in events:
        timeline.append({"ts": ts, "offset": ts - t0, "text": _describe(src, ev, detail, agent_names, node_labels)})
    return summarize(lid, events, agent_names), timeline


def _describe(src, ev, detail, agents, labels):
    def agent():
        aid = src[5:]
        return agents.get(int(aid), f"Agent {aid}") if aid.isdigit() else src

    def node():
        return labels.get(src, src)

    if src == "call":
        return {
            "start": f"Anruf von {detail}",
            "did": f"Gewählte Nummer: {detail}" if detail else "Gewählte Nummer: –",
            "flow": f"Ablauf-Version {detail}",
            "flood": "Abgewiesen: zu viele gleichzeitige Anrufe dieser Nummer",
            "noflow": "Kein Ablauf veröffentlicht",
            "entry": "Eingang: alle anderen Nummern" if detail == "default" else f"Eingang: {labels.get(detail, detail)}",
            "fallback": "Mensch-Fallback ausgelöst",
            "fallbackring": "Mensch-Fallback: Rufgruppe klingelt",
            "fallbackvm": "Mensch-Fallback: niemand erreichbar, weiter zur Voicemail",
            "voicemail": "Voicemail-Aufnahme",
            "flowend": "Ende des Ablaufs, aufgelegt",
            "out": f"Ausgehender Anruf {detail}",
            "outdenied": f"Ausgehender Anruf gesperrt: {detail}",
            "end": f"Gespräch beendet ({HANGUP_CAUSES.get(detail, 'Code ' + detail)})",
        }.get(ev, f"{ev} {detail}")
    if src.startswith("agent"):
        return {
            "ringmobile": f"Handy von {agent()} klingelt",
            "answered": f"{agent()} hat angenommen ({'Handy, Taste 1' if detail == 'mobile' else 'Tischtelefon'})",
            "declined": f"{agent()}: Handy abgehoben, aber keine 1 gedrückt (Mailbox?)",
            "mobileresult": f"Handy von {agent()}: {detail}",
        }.get(ev, f"{agent()}: {ev} {detail}")
    return {
        "enter": f"→ {node()}",
        "ring": f"{node()}: Klingelrunde {detail}",
        "noanswer": f"{node()}: niemand hat angenommen",
        "match": f"{node()}: ja / Bedingung erfüllt",
        "nomatch": f"{node()}: nein / Bedingung nicht erfüllt",
        "tag": f"{node()}: Tag #{detail} gesetzt",
        "key": f"{node()}: Taste {detail} gedrückt",
        "default": f"{node()}: keine gültige Eingabe",
        "voicemail": f"{node()}: Voicemail-Aufnahme",
        "loop": f"{node()}: Endlosschleife erkannt, weiter zum Mensch-Fallback",
        "ai": f"{node()}: KI-Gespräch beginnt" if detail == "start" else f"{node()}: KI {detail}",
        "record": f"{node()}: " + ("Gesprächsaufzeichnung gestartet" if detail == "call" else "Anrufer spricht eine Nachricht"),
        "recorded": f"{node()}: Nachricht aufgenommen" + (f" ({detail})" if detail and detail != "DTMF" else ""),
        "aiout": f"{node()}: KI-Ergebnis „{AI_OUT_LABELS.get(detail, detail[1:] if detail.startswith('c') else detail)}“",
    }.get(ev, f"{node()}: {ev} {detail}")


AI_OUT_LABELS = {"done": "erledigt", "human": "will Mensch", "fail": "Fehler/Abbruch", "unclear": "unklar"}


# ---------------------------------------------------------------- Voicemail
def _vm_meta(path):
    try:
        if os.path.getsize(path) > 16384:
            return {}
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.read(path, encoding="utf-8")
        return dict(cp["message"]) if cp.has_section("message") else {}
    except (OSError, configparser.Error, UnicodeDecodeError):
        return {}


def voicemails():
    out = []
    for folder in VM_FOLDERS:
        d = os.path.join(VM_BASE, folder)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            if not n.endswith(".txt") or not RE_MSG.fullmatch(n[:-4]):
                continue
            msg = n[:-4]
            meta = _vm_meta(os.path.join(d, n))
            ot, du = meta.get("origtime", "0"), meta.get("duration", "0")
            out.append({"folder": folder, "msg": msg, "callerid": meta.get("callerid", "")[:80],
                        "origtime": int(ot) if ot.isdigit() else 0, "duration": int(du) if du.isdigit() else 0,
                        "has_audio": os.path.isfile(os.path.join(d, msg + ".wav"))})
    out.sort(key=lambda m: m["origtime"], reverse=True)
    return out


def vm_path(folder, msg, ext):
    S.need(folder in VM_FOLDERS and RE_MSG.fullmatch(msg or "") is not None, "Nachricht ungültig")
    return os.path.join(VM_BASE, folder, f"{msg}.{ext}")


# ---------------------------------------------------------------- Aufnahmen (Knoten „Aufnahme“)
REC_DIR = os.environ.get("VP_REC_DIR", "/var/spool/asterisk/voicepath-rec")


def rec_path(lid, node):
    S.need(RE_LINKEDID.fullmatch(lid or "") is not None and S.RE_NODE.fullmatch(node or "") is not None,
           "Aufnahme ungültig")
    return os.path.join(REC_DIR, f"{lid}-{node}.wav")


def recordings(lid):
    """Aufnahmen eines Anrufs: [{node, size, mtime}]"""
    out = []
    for e in sorted(set(re.findall(r"n[0-9]{1,6}", " ".join(_rec_names(lid))))):
        p = rec_path(lid, e)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if os.path.isfile(p) and not os.path.islink(p) and st.st_size > 44:
            out.append({"node": e, "size": st.st_size, "mtime": st.st_mtime, "seconds": max(0, (st.st_size - 44) // 16000)})
    return out


def _rec_names(lid):
    if not RE_LINKEDID.fullmatch(lid or ""):
        return []
    try:
        return [f for f in os.listdir(REC_DIR) if f.startswith(lid + "-") and f.endswith(".wav")]
    except OSError:
        return []


def rec_delete(lid, node):
    try:
        os.remove(rec_path(lid, node))
    except FileNotFoundError:
        pass


def vm_delete(folder, msg):
    for ext in ("txt", "wav", "WAV", "gsm"):
        try:
            os.remove(vm_path(folder, msg, ext))
        except FileNotFoundError:
            pass


# ---------------------------------------------------------------- KI-Ergebnisse (vom KI-Dienst geschrieben)
AI_DIR = os.environ.get("VP_AI_DIR", "/var/lib/voicepath/ai")


def _read_json(path, limit=2_000_000):
    try:
        if os.path.islink(path) or os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as f:
            return json.loads(f.read())
    except (OSError, ValueError):
        return None


def ai_status():
    st = _read_json(os.path.join(AI_DIR, "status", "status.json")) or {}
    st["stale"] = time.time() - float(st.get("ts", 0) or 0) > 120
    return st


def ai_call(linkedid):
    if not RE_LINKEDID.fullmatch(linkedid or ""):
        return None
    return _read_json(os.path.join(AI_DIR, "calls", f"{linkedid}.json"))


def ai_live(minutes=15, limit=10):
    """Aktuelle KI-Aufnahmen, damit Agenten die Daten schon beim Klingeln sehen."""
    d, out, now = os.path.join(AI_DIR, "calls"), [], time.time()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    for n in names:
        p = os.path.join(d, n)
        if not n.endswith(".json") or not RE_LINKEDID.fullmatch(n[:-5]):
            continue
        try:
            if now - os.lstat(p).st_mtime > minutes * 60:
                continue
        except OSError:
            continue
        data = _read_json(p)
        if data:
            out.append(data)
    out.sort(key=lambda x: x.get("updated", 0), reverse=True)
    return out[:limit]


def rec_result(lid, node):
    """Transkript und Versandstatus einer Aufnahme (vom KI-Dienst geschrieben)."""
    if not RE_LINKEDID.fullmatch(lid or "") or not S.RE_NODE.fullmatch(node or ""):
        return None
    return _read_json(os.path.join(AI_DIR, "rec", f"{lid}-{node}.json"))


def ai_voicemail(origtime, msg):
    if not RE_MSG.fullmatch(msg or "") or not isinstance(origtime, int):
        return None
    return _read_json(os.path.join(AI_DIR, "vm", f"{origtime}-{msg}.json"))


# ---------------------------------------------------------------- Logs
def security_log_tail(lines=200):
    try:
        with open(SECURITY_LOG, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 300_000))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return data.splitlines()[-lines:]
