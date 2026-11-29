#!/usr/bin/env python3
"""
VoicePath Apply-Dienst (läuft als Benutzer asterisk).

Sicherheitsgrenze: Die Web-UI schreibt nur DATEN (config.json, WAV-Dateien)
nach /var/lib/voicepath/control. Erst dieser Dienst prüft sie streng mit
vpschema und erzeugt daraus die Asterisk-Konfiguration. Selbst eine
kompromittierte UI kann deshalb keinen Dialplan und keine Befehle einschleusen.

  vp-apply.py init    vor dem Asterisk-Start: alles einmal erzeugen
  vp-apply.py watch   Dauerbetrieb: Änderungen übernehmen, Status schreiben
"""
import importlib.util
import io
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
import time
import wave

OPT = os.environ.get("VP_OPT", "/opt/voicepath")
CONTROL = os.environ.get("VP_CONTROL", "/var/lib/voicepath/control")
DESIRED = os.path.join(CONTROL, "desired", "config.json")
PROMPTS_IN = os.path.join(CONTROL, "prompts")
STATUS = os.path.join(CONTROL, "status", "status.json")
OUT = os.environ.get("VP_ASTERISK_OUT", "/etc/asterisk/voicepath")
SOUNDS = os.environ.get("VP_SOUNDS", "/var/lib/voicepath/sounds")
TRACE = os.environ.get("VP_TRACE", "/var/log/asterisk/vp-trace.log")
AI_DIR = os.environ.get("VP_AI_DIR", "/var/lib/voicepath/ai")
REC_DIR = os.environ.get("VP_REC_DIR", "/var/spool/asterisk/voicepath-rec")
RE_REC = re.compile(r"[0-9]{6,12}\.[0-9]{1,9}-n[0-9]{1,6}\.wav")
REC_RETENTION = {"days": 30}
MAX_JSON = 2_000_000
MAX_WAV = 4_000_000

_spec = importlib.util.spec_from_file_location("vpschema", os.path.join(OPT, "ui", "app", "vpschema.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)
Invalid, need = S.Invalid, S.need

RE_HOST = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
RE_SIPUSER = re.compile(r"[A-Za-z0-9._+\-]{1,64}")
# Ohne ; (Kommentar in Asterisk-Konfig), Anführungszeichen, \ ` $ und Leerzeichen
RE_SECRET = re.compile(r"[A-Za-z0-9!#%&()*+,\-./:<=>?@\[\]^_{|}~]{8,128}")
RE_E164 = re.compile(r"\+49[0-9]{6,13}")
RE_PIN = re.compile(r"[0-9]{6,12}")


# ---------------------------------------------------------------- Dateien
def read_nofollow(path, limit):
    """Liest eine normale Datei, folgt keinen Symlinks (gegen untergeschobene Links)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        need(stat.S_ISREG(os.fstat(fd).st_mode), f"{os.path.basename(path)}: keine normale Datei")
        chunks, total = [], 0
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            total += len(b)
            need(total <= limit, f"{os.path.basename(path)}: zu groß")
            chunks.append(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def write_atomic(path, data, mode=0o640):
    if isinstance(data, str):
        data = data.encode("utf-8")
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def write_if_changed(path, text):
    try:
        if read_nofollow(path, 10_000_000).decode("utf-8") == text:
            return False
    except (FileNotFoundError, Invalid):
        pass
    write_atomic(path, text)
    return True


# ---------------------------------------------------------------- Umgebung (.env)
def env(name, rx=None, required=True):
    v = os.environ.get(name, "")
    if not v:
        need(not required, f"{name} fehlt in /etc/voicepath/voicepath.env")
        return ""
    need(rx is None or rx.fullmatch(v) is not None, f"{name} hat ein ungültiges Format")
    return v


def cidrs(name, required=True):
    out = []
    for part in [p.strip() for p in env(name, required=required).split(",") if p.strip()]:
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise Invalid(f"{name}: „{part}“ ist kein gültiges Netz")
        need(net.version == 4 and net.prefixlen >= 8, f"{name}: Netz {net} nicht erlaubt (nur IPv4, mind. /8)")
        out.append(str(net))
    need(out or not required, f"{name} ist leer")
    return out


def render_static():
    reg = env("SIP_REGISTRAR", RE_HOST)
    user = env("SIP_USER", RE_SIPUSER)
    pw = env("SIP_PASSWORD", RE_SECRET)
    own = env("OWN_NUMBER", RE_E164)
    pin = env("VM_PIN", RE_PIN)
    lan = cidrs("LAN_NET")
    prov = cidrs("PROVIDER_NETS")
    ext = env("EXTERNAL_ADDRESS", RE_HOST, required=False)

    permits = "\n".join(f"permit={n}" for n in lan + prov)
    local = "\n".join(f"local_net={n}" for n in lan)
    extern = f"external_media_address={ext}\nexternal_signaling_address={ext}\n" if ext else ""
    matches = "\n".join([f"match={reg}"] + [f"match={n}" for n in prov])

    trunk = f"""; automatisch erzeugt aus voicepath.env – nicht von Hand bearbeiten
[global]
type=global
user_agent=PBX
endpoint_identifier_order=ip,username

[acl-sip]
type=acl
deny=0.0.0.0/0.0.0.0
{permits}

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060
{local}
{extern}
[trunk-auth]
type=auth
auth_type=userpass
username={user}
password={pw}

[trunk-reg]
type=registration
transport=transport-udp
outbound_auth=trunk-auth
server_uri=sip:{reg}
client_uri=sip:{user}@{reg}
contact_user={user}
retry_interval=60
forbidden_retry_interval=600
expiration=300
line=yes
endpoint=trunk

[trunk]
type=aor
contact=sip:{reg}
qualify_frequency=60

[trunk]
type=endpoint
transport=transport-udp
context=from-trunk
disallow=all
allow=alaw,ulaw,g722
outbound_auth=trunk-auth
aors=trunk
from_domain={reg}
direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes
dtmf_mode=rfc4733
trust_id_inbound=yes
send_pai=no
send_rpid=no

[trunk]
type=identify
endpoint=trunk
{matches}
"""
    env_globals = (
        "; automatisch erzeugt – nicht von Hand bearbeiten\n"
        f"OWN_NUMBER={own}\nTRUNK=trunk\nTRUNK_DOMAIN={reg}\nTRUNK_USER={user}\n"
        f"VP_SOUNDS={SOUNDS}\nVP_TRACE={TRACE}\nVP_AI_DIR={AI_DIR}\nVP_REC_DIR={REC_DIR}\n"
    )
    for d in (OUT,):
        os.makedirs(d, exist_ok=True)
    write_if_changed(os.path.join(OUT, "trunk.conf"), trunk)
    write_if_changed(os.path.join(OUT, "env-globals.conf"), env_globals)
    write_if_changed(os.path.join(OUT, "voicemail-boxes.conf"), f"100 => {pin},Hotline\n")


# ---------------------------------------------------------------- Dynamisch (aus der UI)
def render_phones(phones, lan):
    lines = [
        "; automatisch erzeugt – nicht von Hand bearbeiten",
        "[desk-endpoint](!)", "type=endpoint", "transport=transport-udp", "context=internal",
        "disallow=all", "allow=g722,alaw,ulaw", "direct_media=no", "rtp_symmetric=yes",
        "force_rport=yes", "rewrite_contact=yes", "dtmf_mode=rfc4733",
        # contact_deny/permit gehören zum Endpoint (in der AOR lehnt Asterisk 22 das ganze Objekt ab)
        "contact_deny=0.0.0.0/0.0.0.0", *[f"contact_permit={n}" for n in lan], "",
        "[desk-aor](!)", "type=aor", "max_contacts=1", "remove_existing=yes", "qualify_frequency=30", "",
        "[desk-auth](!)", "type=auth", "auth_type=md5", "realm=asterisk", "",
    ]
    for p in phones:
        e = p["ext"]
        lines += [
            f"[{e}](desk-endpoint)", f"auth={e}-auth", f"aors={e}", f'callerid="{p["name"]}" <{e}>', "",
            f"[{e}](desk-aor)", "",
            f"[{e}-auth](desk-auth)", f"username={e}", f"md5_cred={p['md5_cred']}", "",
        ]
    return "\n".join(lines) + "\n"


def render_globals(cfg):
    g = ["; automatisch erzeugt – nicht von Hand bearbeiten",
         f"VP_FLOW_VERSION={cfg['version']}", f"VP_ENTRY={cfg['flow']['entry']}"]
    g += [f"{k.upper()}={v}" for k, v in cfg["settings"].items()]
    for a in cfg["agents"]:
        g += [f"VP_A_{a['id']}_EXT={a['ext']}", f"VP_A_{a['id']}_MOB={a['mobile']}",
              f"VP_A_{a['id']}_ON={1 if a['active'] else 0}"]
    for grp in cfg["groups"]:
        g.append(f"VP_G_{grp['id']}=" + ":".join(str(m) for m in grp["members"]))
    for d in cfg.get("destinations", []):
        g.append(f"VP_D_{d['id']}={d['number']}")
    return "\n".join(g) + "\n"


def _tests(ctx, rule, target):
    """Dialplan-Zeilen: springt nach ctx,target,1, wenn der Test zutrifft (Umkehrung beachtet vom Aufrufer)."""
    k = rule["kind"]
    if k == "tag":
        return [f' same => n,GotoIf($["${{VP_TAG_{rule["tag"]}}}" = "1"]?{ctx},{target},1)']
    if k == "caller_prefix":
        return [f' same => n,GotoIf($["${{VP_CID_SHOW:0:{len(p)}}}" = "{p}"]?{ctx},{target},1)' for p in rule["prefixes"]]
    if k == "anonymous":
        return [f' same => n,GotoIf($["${{VP_CID_SHOW}}" = "anonym"]?{ctx},{target},1)']
    if k == "caller_list":
        # Liste = eigener Kontext mit einer Extension je Nummer (lists.conf). "anonym" ist nie enthalten.
        return [f' same => n,GotoIf(${{DIALPLAN_EXISTS(vp-list-{rule["list"]},${{VP_CID_SHOW}},1)}}?{ctx},{target},1)']
    return [f" same => n,Gosub(vp-build,s,1({rule['group']}))",
            f' same => n,GotoIf($["${{VP_DIALSTR}}" != ""]?{ctx},{target},1)']


def render_lists(lists):
    """Rufnummern-Listen als Dialplan-Kontexte. Nummern sind von vpschema geprüft (+ und Ziffern)."""
    L = ["; erzeugt von vp-apply.py – nicht von Hand ändern"]
    for li in lists:
        L += ["", f"[vp-list-{li['id']}]"] + [f"exten => {num},1,Return()" for num in li["numbers"]]
    return "\n".join(L) + "\n"


def _ctx(nid):
    return f"vp-n-{nid}"


def _goto(nid):
    return f"Goto({_ctx(nid)},s,1)" if nid else "Goto(vp-end,s,1)"


def render_flow(flow):
    L = ["; automatisch erzeugt aus dem Anrufablauf – nicht von Hand bearbeiten"]
    _, callee = S.flow_lanes(flow)
    for n in flow["nodes"]:
        i, t = n["id"], n["type"]

        def go(tgt, _lane=i in callee):
            # Angerufenen-Seite läuft als Gosub im Dial(U()): offenes Ende = verbinden (Return)
            if _lane and not tgt:
                return "Return()"
            return _goto(tgt)

        L += ["", f"[{_ctx(i)}]", f"exten => s,1,Gosub(vp-enter,s,1({i},{t}))"]
        if t == "announcement":
            L += [f" same => n,Gosub(vp-play,s,1({n['prompt']}))", f" same => n,{go(n['next'])}"]
        elif t == "ringgroup":
            L += [
                " same => n,Set(VP_ROUND=1)",
                f" same => n(ring),Gosub(vp-build,s,1({n['group']}))",
                ' same => n,GotoIf($["${VP_DIALSTR}" = ""]?none)',
                f" same => n,Gosub(vp-trace,s,1({i},ring,${{VP_ROUND}}))",
                f" same => n,Dial(${{VP_DIALSTR}},{n['ring_time']},r)",
                ' same => n,GotoIf($["${DIALSTATUS}" = "ANSWER"]?done)',
                " same => n,Set(VP_ROUND=$[${VP_ROUND} + 1])",
                f" same => n,GotoIf($[${{VP_ROUND}} > {n['rounds']}]?none)",
                f" same => n,Gosub(vp-play,s,1({n['between_prompt']}))",
                " same => n,Goto(ring)",
                f" same => n(none),Gosub(vp-trace,s,1({i},noanswer,))",
                f" same => n,{go(n['next'])}",
                " same => n(done),Hangup()",
            ]
        elif t == "timecheck":
            for r in n["rules"]:
                L.append(f" same => n,GotoIfTime({r['from']}-{r['to']},{'&'.join(r['days'])},*,*?{_ctx(i)},m,1)")
            L += [f" same => n,Gosub(vp-trace,s,1({i},nomatch,))", f" same => n,{go(n['nomatch'])}",
                  f"exten => m,1,Gosub(vp-trace,s,1({i},match,))", f" same => n,{go(n['match'])}"]
        elif t == "menu":
            L += [
                " same => n,Set(VP_TRIES=0)",
                f" same => n,Gosub(vp-prompt-path,s,1({n['prompt']}))",
                " same => n(ask),Set(VP_TRIES=$[${VP_TRIES} + 1])",
                f" same => n,Read(VP_KEY,${{VP_PROMPT}},1,,1,{n['timeout']})",
                ' same => n,GotoIf($["${VP_KEY}" = ""]?retry)',
                f" same => n,GotoIf(${{DIALPLAN_EXISTS({_ctx(i)},k${{VP_KEY}},1)}}?k${{VP_KEY}},1)",
                f" same => n(retry),GotoIf($[${{VP_TRIES}} < {n['tries']}]?ask)",
                f" same => n,Gosub(vp-trace,s,1({i},default,))",
                f" same => n,{go(n['default'])}",
            ]
            for k in sorted(n["options"]):
                L += [f"exten => k{k},1,Gosub(vp-trace,s,1({i},key,{k}))", f" same => n,{go(n['options'][k])}"]
        elif t == "tag":
            for tag in n["tags"]:
                L += [f" same => n,Set(__VP_TAG_{tag}=1)", f" same => n,Gosub(vp-trace,s,1({i},tag,{tag}))"]
            L.append(f" same => n,{go(n['next'])}")
        elif t == "condition":
            # Trifft der Test zu, geht es nach "ja" (m) – bei Umkehrung ("nicht …") nach "nein" (x)
            hit, miss = ("x", "m") if n["negate"] else ("m", "x")
            L += _tests(_ctx(i), n, hit)
            L += [f" same => n,Goto({_ctx(i)},{miss},1)",
                  f"exten => m,1,Gosub(vp-trace,s,1({i},match,))", f" same => n,{go(n['match'])}",
                  f"exten => x,1,Gosub(vp-trace,s,1({i},nomatch,))", f" same => n,{go(n['nomatch'])}"]
        elif t == "switch":
            # Erste zutreffende Regel gewinnt. Umgekehrte Regel: Treffer springt zur nächsten Regel.
            tail = []
            for idx, r in enumerate(n["rules"], 1):
                L.append(f" same => n(c{idx}),NoOp()")
                if r["negate"]:  # Test trifft zu -> Regel trifft NICHT zu -> weiter mit der nächsten Regel
                    L += _tests(_ctx(i), r, f"n{idx}")
                    L.append(f" same => n,Goto({_ctx(i)},r{idx},1)")
                    tail.append(f"exten => n{idx},1,Goto({_ctx(i)},s,c{idx + 1})")
                else:
                    L += _tests(_ctx(i), r, f"r{idx}")
            L.append(f" same => n(c{len(n['rules']) + 1}),Goto({_ctx(i)},else,1)")
            L += tail
            for key, label, tgt in S.node_ports(n):
                L += [f"exten => {key},1,Gosub(vp-trace,s,1({i},rule,{key}))", f" same => n,{go(tgt)}"]
        elif t == "dial_out":
            cli = {"caller": "caller", "own": "own"}.get(n["cli"])
            if cli is None:  # did:eN -> geprüfte eigene Rufnummer des Eingangs
                cli = next(d["number"] for d in flow["dids"] if d["id"] == n["cli"][4:])
            u = f"U({_ctx(n['callee'])}^s^1)" if n["callee"] else ""
            d = n["destination"]
            L += [" same => n,Gosub(vp-out-check,s,1)",
                  ' same => n,GotoIf($["${VP_OUT_OK}" != "1"]?fail)',
                  f" same => n,Gosub(vp-trace,s,1({i},dialout,{d}))",
                  f" same => n,Dial(PJSIP/${{VP_D_{d}}}@${{TRUNK}},{n['ring_time']},rb(vp-out-pre^s^1({cli})){u})",
                  ' same => n,GotoIf($["${DIALSTATUS}" = "ANSWER"]?done)',
                  f" same => n(fail),Gosub(vp-trace,s,1({i},dialfail,${{DIALSTATUS}}))",
                  f" same => n,{go(n['next'])}",
                  " same => n(done),Hangup()"]
        elif t == "connect":
            L += [f" same => n,Gosub(vp-trace,s,1({i},connect,))", " same => n,Return()"]
        elif t == "reject":
            L += [f" same => n,Gosub(vp-trace,s,1({i},reject,))", " same => n,Set(GOSUB_RESULT=ABORT)", " same => n,Return()"]
        elif t == "record":
            # Dateiname nur aus Anruf-ID (Ziffern/Punkt) und Knoten-ID
            f = f"${{VP_REC_DIR}}/${{CHANNEL(linkedid)}}-{i}.wav"
            L.append(f" same => n,Gosub(vp-play,s,1({n['prompt']}))")
            if n["mode"] == "call":
                L += [' same => n,GotoIf($["${VP_REC_ON}" = "1"]?skip)', " same => n,Set(__VP_REC_ON=1)",
                      f" same => n,Gosub(vp-trace,s,1({i},record,call))",
                      f" same => n,MixMonitor({f},b)", f" same => n(skip),{go(n['next'])}"]
            else:
                L.append(f" same => n,Gosub(vp-trace,s,1({i},record,message))")
                if n.get("transcribe"):
                    # Auftrag an den KI-Dienst: nach dem Anruf transkribieren und an die Empfänger schicken.
                    # Nur Knoten-ID, Anruf-ID, gefilterte Anrufernummer, Zeit und geprüfte Empfänger-IDs.
                    rc = ".".join(str(r) for r in n["notify"])
                    L.append(f" same => n,Set(FILE(${{VP_AI_DIR}}/recjob/${{CHANNEL(linkedid)}}-{i})="
                             f"v1|{i}|${{CHANNEL(linkedid)}}|${{FILTER(0-9+a-z,${{VP_CID_SHOW}})}}|${{EPOCH}}|{rc}|{int(n['attach'])})")
                L += [f" same => n,Record({f},{n['silence']},{n['max_seconds']},{'kx' if n['silence'] == 0 else 'k'})",
                      f" same => n,Gosub(vp-trace,s,1({i},recorded,${{RECORD_STATUS}}))",
                      f" same => n,{go(n['next'])}"]
        elif t in S.AI_TYPES:
            # Der KI-Dienst meldet nur einen Ausgangsnamen zurück; erlaubt sind ausschließlich
            # die hier erzeugten Extensions b-<ausgang>, alles andere führt in den Fehler-Ausgang.
            fb = S.AI_FALLBACK[t]
            L += [f" same => n,Gosub(vp-ai,s,1({i}))",
                  f" same => n,GotoIf(${{DIALPLAN_EXISTS({_ctx(i)},b-${{VP_AI_BRANCH}},1)}}?b-${{VP_AI_BRANCH}},1)",
                  f" same => n,Goto(b-{fb},1)"]
            for key, _, tgt in S.node_ports(n):
                br = S.port_branch(key)
                dest = "Goto(vp-fallback,s,1)" if not tgt and S.open_to_fallback(t, key) else go(tgt)
                L += [f"exten => b-{br},1,Gosub(vp-trace,s,1({i},aiout,{br}))", f" same => n,{dest}"]
        elif t == "voicemail":
            L += [f" same => n,Gosub(vp-play,s,1({n['prompt']}))",
                  f" same => n,Gosub(vp-trace,s,1({i},voicemail,))",
                  " same => n,VoiceMail(100@hotline,s)", " same => n,Hangup()"]
        elif t == "hangup":
            L += [" same => n,Hangup()"]
    # Eingänge je angerufener Nummer. Jede Schreibweise (+49…, 49…, 0049…, 0…) ist eine
    # eigene Extension; nur Ziffern und "+", vom Schema geprüft und überschneidungsfrei.
    L += ["", "[vp-did]"]
    for d in flow.get("dids", []):
        if not d["next"]:
            continue  # offener Eingang = wie "alle anderen Nummern"
        main, *alts = S.did_variants(d["number"])
        L += [f"exten => {main},1,Gosub(vp-trace,s,1(call,entry,{d['id']}))", f" same => n,{_goto(d['next'])}"]
        L += [f"exten => {a},1,Goto(vp-did,{main},1)" for a in alts]
    return "\n".join(L) + "\n"


def sync_prompts(slugs, errors):
    """Übernimmt geprüfte Ansagen aus dem UI-Bereich in das Asterisk-Sound-Verzeichnis."""
    for slug in slugs:
        src = os.path.join(PROMPTS_IN, slug + ".wav")
        dst = os.path.join(SOUNDS, slug + ".wav")
        if not os.path.lexists(src):
            continue
        try:
            raw = read_nofollow(src, MAX_WAV)
            with wave.open(io.BytesIO(raw), "rb") as w:
                need((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getcomptype()) == (1, 2, 8000, "NONE"),
                     "Format muss 8 kHz, mono, 16 Bit sein")
                frames_n = w.getnframes()
                need(0 < frames_n <= 8000 * 240, "Länge ungültig")
                frames = w.readframes(frames_n)
            buf = io.BytesIO()
            with wave.open(buf, "wb") as o:  # neu schreiben = Datei normalisieren
                o.setnchannels(1)
                o.setsampwidth(2)
                o.setframerate(8000)
                o.writeframes(frames)
            data = buf.getvalue()
            try:
                if read_nofollow(dst, MAX_WAV) == data:
                    continue
            except (FileNotFoundError, Invalid):
                pass
            write_atomic(dst, data, 0o640)
        except (Invalid, wave.Error, EOFError, OSError) as e:
            errors.append(f"Ansage {slug}: {e}")
    keep = {s + ".wav" for s in slugs}
    for f in os.listdir(SOUNDS):
        if f.endswith(".wav") and f not in keep:
            os.remove(os.path.join(SOUNDS, f))


def clean_recordings():
    """Löschfrist für Aufnahmen. Nur Dateien mit dem erwarteten Namensmuster, keine Links."""
    try:
        names = os.listdir(REC_DIR)
    except OSError:
        return
    limit = time.time() - REC_RETENTION["days"] * 86400
    for f in names:
        p = os.path.join(REC_DIR, f)
        try:
            st = os.lstat(p)
            if RE_REC.fullmatch(f) and stat.S_ISREG(st.st_mode) and st.st_mtime < limit:
                os.remove(p)
        except OSError:
            pass


def empty_config():
    return S.validate_config({})


def apply(reload=True):
    errors = []
    try:
        if os.path.lexists(DESIRED):
            cfg = S.validate_config(json.loads(read_nofollow(DESIRED, MAX_JSON)))
        else:
            cfg = None
    except (Invalid, ValueError, RecursionError, OSError) as e:
        errors.append(f"config.json abgelehnt, alte Konfiguration bleibt aktiv: {e}")
        cfg = None
    if cfg is None and not os.path.exists(os.path.join(OUT, "globals.conf")):
        cfg = empty_config()  # erste Inbetriebnahme: leer und sicher
    changed = False
    if cfg is not None:
        lan = cidrs("LAN_NET")
        changed |= write_if_changed(os.path.join(OUT, "phones.conf"), render_phones(cfg["phones"], lan))
        changed |= write_if_changed(os.path.join(OUT, "globals.conf"), render_globals(cfg))
        REC_RETENTION["days"] = cfg["settings"]["rec_retention_days"]
        changed |= write_if_changed(os.path.join(OUT, "lists.conf"), render_lists(cfg["lists"]))
        changed |= write_if_changed(os.path.join(OUT, "flow.conf"), render_flow(cfg["flow"]))
        sync_prompts(cfg["prompts"], errors)
    if reload and changed:
        rx("module reload res_pjsip.so")
        rx("dialplan reload")
    return {"ts": time.time(), "ok": not errors, "errors": errors,
            "version": cfg["version"] if cfg else None}


# ---------------------------------------------------------------- Status
def rx(cmd):
    try:
        r = subprocess.run(["/usr/sbin/asterisk", "-rx", cmd], capture_output=True, text=True, timeout=10)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def write_status(last_apply):
    reg = rx("pjsip show registrations")
    ch = rx("core show channels count")
    contacts = rx("pjsip show contacts")
    m = re.search(r"([0-9]+) active call", ch)
    online = sorted(set(re.findall(r"Contact:\s+(2[0-9][0-9])/\S+\s+\S+\s+Avail", contacts)))
    st = {
        "ts": time.time(),
        "asterisk_up": bool(ch),
        "trunk_registered": any("trunk-reg/" in l and re.search(r"\bRegistered\b", l) for l in reg.splitlines()),
        "active_calls": int(m.group(1)) if m else None,
        "phones_online": online,
        "last_apply": last_apply,
    }
    write_atomic(STATUS, json.dumps(st), 0o640)


def fingerprint():
    parts = []
    paths = [DESIRED]
    try:
        paths += [os.path.join(PROMPTS_IN, f) for f in sorted(os.listdir(PROMPTS_IN))]
    except FileNotFoundError:
        pass
    for p in paths:
        try:
            st = os.lstat(p)
            parts.append(f"{p}:{st.st_mtime_ns}:{st.st_size}")
        except FileNotFoundError:
            parts.append(f"{p}:-")
    return "|".join(parts)


def main():
    os.umask(0o007)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "init":
        try:
            render_static()
        except Invalid as e:
            print(f"FEHLER: {e}", file=sys.stderr)
            sys.exit(1)
        res = apply(reload=False)
        for e in res["errors"]:
            print(f"WARNUNG: {e}", file=sys.stderr)
        write_atomic(STATUS, json.dumps({"ts": time.time(), "asterisk_up": False, "last_apply": res}), 0o640)
    elif cmd == "watch":
        last_fp, last_apply, next_status = None, None, 0.0
        while True:
            fp = fingerprint()
            if fp != last_fp:
                last_fp = fp
                last_apply = apply(reload=True)
            if time.time() >= next_status:
                write_status(last_apply)
                clean_recordings()
                next_status = time.time() + 10
            time.sleep(2)
    else:
        print("Aufruf: vp-apply.py init|watch", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
