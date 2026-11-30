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
# SIP-Anbieter: die UI legt einen Auftrag in control/trunk ab (nur UI schreibt, nur Apply liest und löscht).
# Die geprüften Zugangsdaten liegen danach nur hier (asterisk, 700/600). Ohne diese Datei gelten die
# Startwerte aus /etc/voicepath/voicepath.env.
TRUNK_INBOX = os.path.join(CONTROL, "trunk", "request.json")
TRUNK_STORE = os.path.join(os.environ.get("VP_TRUNK_DIR", "/var/lib/voicepath/trunk"), "trunk.json")
TRUNK_AUTO = os.path.join(os.path.dirname(TRUNK_STORE), "auto-nets.json")
TRUNK_STATUS = os.path.join(CONTROL, "status", "trunk.json")
REC_DIR = os.environ.get("VP_REC_DIR", "/var/spool/asterisk/voicepath-rec")
RE_REC = re.compile(r"[0-9]{6,12}\.[0-9]{1,9}-n[0-9]{1,6}\.wav")
REC_RETENTION = {"days": 30}
MAX_JSON = 2_000_000
MAX_WAV = 4_000_000

_spec = importlib.util.spec_from_file_location("vpschema", os.path.join(OPT, "ui", "app", "vpschema.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)
Invalid, need = S.Invalid, S.need
RE_HOST, RE_SIPUSER, RE_SECRET, RE_E164 = S.RE_HOST, S.RE_SIPUSER, S.RE_SECRET, S.RE_E164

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


def write_if_changed(path, text, mode=0o640):
    try:
        if read_nofollow(path, 10_000_000).decode("utf-8") == text:
            return False
    except (FileNotFoundError, Invalid):
        pass
    write_atomic(path, text, mode)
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
    out = S.parse_nets(env(name, required=required), name)
    need(out or not required, f"{name} ist leer")
    return out


# ---------------------------------------------------------------- SIP-Anbieter (mehrere Konten)
# Jedes Konto wird ein eigener PJSIP-Satz sip<id>-auth/-reg, sip<id> (aor, endpoint, identify).
# Das Hauptkonto steht in TRUNK: darüber gehen Tischtelefone, Agenten-Handys und Notrufe raus.
TRUNK_STATE = {"auto_nets": {}, "applied": None, "source": "none"}


def ep_name(acc):
    return f"sip{acc['id']}"


def empty_trunks():
    return {"accounts": [], "main": 0, "external_address": ""}


def load_trunks():
    """Konten aus der UI-Ablage, sonst Startwerte aus voicepath.env, sonst leer (noch nicht eingerichtet)."""
    if os.path.lexists(TRUNK_STORE):
        TRUNK_STATE["source"] = "ui"
        return S.validate_trunks(json.loads(read_nofollow(TRUNK_STORE, 200_000)))
    if not os.environ.get("SIP_REGISTRAR"):
        TRUNK_STATE["source"] = "none"
        return empty_trunks()
    TRUNK_STATE["source"] = "env"
    return S.validate_trunks({"main": 1, "external_address": env("EXTERNAL_ADDRESS", RE_HOST, required=False),
                              "accounts": [{
                                  "id": 1, "name": "Hauptanschluss",
                                  "mode": os.environ.get("SIP_MODE", "trunk"),
                                  "registrar": env("SIP_REGISTRAR", RE_HOST),
                                  "proxy": env("SIP_PROXY", RE_HOST, required=False),
                                  "user": env("SIP_USER", RE_SIPUSER),
                                  "auth_user": env("SIP_AUTH_USER", S.RE_AUTHUSER, required=False),
                                  "password": env("SIP_PASSWORD", RE_SECRET),
                                  "own_number": env("OWN_NUMBER", RE_E164),
                                  "provider_nets": os.environ.get("PROVIDER_NETS", "")}]})


def load_auto_nets():
    """Zuletzt aufgelöste Anbieter-Adressen je Konto, damit eingehende Anrufe direkt nach dem Start gehen."""
    out = {}
    try:
        data = json.loads(read_nofollow(TRUNK_AUTO, 20_000))
        if isinstance(data, dict):
            for k, v in data.items():
                if re.fullmatch(r"[0-9]{1,2}", k):
                    out[int(k)] = S.parse_nets(v, "Automatische Anbieter-Adressen")
    except (FileNotFoundError, Invalid, ValueError, OSError):
        out = {}
    TRUNK_STATE["auto_nets"] = out
    return out


def account_nets(acc, auto_nets):
    return acc["provider_nets"] or list(auto_nets.get(acc["id"], []))


def render_account(a):
    e, reg, user = ep_name(a), a["registrar"], a["user"]
    proxy = f"outbound_proxy=sip:{a['proxy']}\\;lr\n" if a["proxy"] else ""
    # Einzelkonto: Anbieter erwartet die SIP-ID im From (sonst 403). Beim Trunk bleibt die Absendernummer im From.
    from_user = f"from_user={user}\n" if a["mode"] == "account" else ""
    # Einzelkonto = genau eine Rufnummer: sie ist der Eingang (VP_ACC_DID), egal was im To steht
    acc_did = f"set_var=VP_ACC_DID={a['own_number']}\n" if a["mode"] == "account" else ""
    matches = "\n".join([f"match={reg}"] + [f"match={n}" for n in a["provider_nets"]])
    return f"""
; ---- Konto {a['id']}: {a['name']}
[{e}-auth]
type=auth
auth_type=userpass
username={a["auth_user"] or user}
password={a["password"]}

[{e}-reg]
type=registration
transport=transport-udp
outbound_auth={e}-auth
server_uri=sip:{reg}
client_uri=sip:{user}@{reg}
contact_user={user}
{proxy}retry_interval=60
forbidden_retry_interval=600
expiration=300
line=yes
endpoint={e}

[{e}]
type=aor
contact=sip:{reg}
{proxy}qualify_frequency=60

[{e}]
type=endpoint
transport=transport-udp
context=from-trunk
disallow=all
allow=alaw,ulaw,g722
outbound_auth={e}-auth
aors={e}
from_domain={reg}
{from_user}{proxy}direct_media=no
rtp_symmetric=yes
force_rport=yes
rewrite_contact=yes
dtmf_mode=rfc4733
trust_id_inbound=yes
send_pai=no
send_rpid=no
set_var=VP_ACC_USER={user}
{acc_did}
[{e}]
type=identify
endpoint={e}
{matches}
"""


def render_trunk(t, lan, auto_nets=None):
    """trunk.conf: Transport, ACL (LAN + Anbieter aller Konten) und je Konto ein PJSIP-Satz."""
    auto_nets = auto_nets or {}
    ext = t["external_address"]
    prov = []
    for a in t["accounts"]:
        prov += [n for n in account_nets(a, auto_nets) if n not in prov and n not in lan]
    permits = "\n".join(f"permit={n}" for n in lan + prov)
    local = "\n".join(f"local_net={n}" for n in lan)
    extern = f"external_media_address={ext}\nexternal_signaling_address={ext}\n" if ext else ""
    head = f"""; automatisch erzeugt vom Apply-Dienst – nicht von Hand bearbeiten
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
{extern}"""
    return head + "".join(render_account(a) for a in t["accounts"])


def render_env_globals(t):
    main = next((a for a in t["accounts"] if a["id"] == t["main"]), None)
    g = ["; automatisch erzeugt – nicht von Hand bearbeiten",
         f"OWN_NUMBER={main['own_number'] if main else ''}",
         f"TRUNK={ep_name(main) if main else 'none'}",
         f"TRUNK_DOMAIN={main['registrar'] if main else 'invalid.invalid'}",
         f"VP_SOUNDS={SOUNDS}", f"VP_TRACE={TRACE}", f"VP_AI_DIR={AI_DIR}", f"VP_REC_DIR={REC_DIR}"]
    for a in t["accounts"]:
        e = ep_name(a)
        # Absendernummer -> Konto (Anruf nach draußen), Konto -> eigene Nummer/Domain (P-Asserted-Identity)
        g += [f"VP_EP_{a['own_number'][1:]}={e}", f"VP_EPNUM_{e}={a['own_number']}", f"VP_EPDOM_{e}={a['registrar']}"]
    return "\n".join(g) + "\n"


def render_static(t=None, auto_nets=None):
    """Schreibt trunk.conf, env-globals.conf und die Voicemail-Box. True, wenn sich etwas geändert hat."""
    if t is None:
        t = load_trunks()
        auto_nets = load_auto_nets()
    pin = env("VM_PIN", RE_PIN)
    lan = cidrs("LAN_NET")
    os.makedirs(OUT, exist_ok=True)
    changed = write_if_changed(os.path.join(OUT, "trunk.conf"), render_trunk(t, lan, auto_nets), 0o640)
    changed |= write_if_changed(os.path.join(OUT, "env-globals.conf"), render_env_globals(t))
    write_if_changed(os.path.join(OUT, "voicemail-boxes.conf"), f"100 => {pin},Hotline\n")
    return changed


def _transport_part(path):
    try:
        text = read_nofollow(path, 1_000_000).decode("utf-8")
    except (FileNotFoundError, Invalid):
        return ""
    return text.split("\n; ---- Konto")[0].split("[transport-udp]")[-1]


def reload_trunk(old_transport):
    """Neue trunk.conf aktivieren. Transport-Änderungen (externe Adresse, LAN) verlangen einen Neustart."""
    if old_transport and _transport_part(os.path.join(OUT, "trunk.conf")) != old_transport:
        rx("core restart when convenient")  # wartet, bis keine Gespräche mehr laufen
        return "restart"
    rx("module reload res_pjsip.so")
    rx("module reload res_pjsip_outbound_registration.so")
    rx("dialplan reload")
    return "reload"


def change_trunks(t, req):
    """Wendet einen Auftrag der UI auf die Konten an und gibt die neue (ungeprüfte) Fassung zurück."""
    action = req.get("action")
    accounts = [dict(a) for a in t["accounts"]]
    new = {"accounts": accounts, "main": t["main"], "external_address": t["external_address"]}
    if action == "save":
        acc = S.validate_account(req.get("account"), password_required=False)
        old = next((a for a in accounts if a["id"] == acc["id"]), None)
        if not acc["password"]:  # leer = altes Passwort behalten
            need(old is not None and old["password"], f"{acc['name']}: Passwort fehlt")
            acc["password"] = old["password"]
        if old:
            accounts[accounts.index(old)] = acc
        else:
            accounts.append(acc)
        if not new["main"]:
            new["main"] = acc["id"]
    elif action == "delete":
        aid = req.get("account_id")
        need(any(a["id"] == aid for a in accounts), "Konto existiert nicht")
        need(aid != new["main"] or len(accounts) == 1, "Das Hauptkonto kann erst gelöscht werden, wenn ein anderes Hauptkonto ist")
        new["accounts"] = [a for a in accounts if a["id"] != aid]
        if not new["accounts"]:
            new["main"] = 0
    elif action == "main":
        need(any(a["id"] == req.get("account_id") for a in accounts), "Konto existiert nicht")
        new["main"] = req["account_id"]
    elif action == "external":
        new["external_address"] = req.get("external_address", "")
    else:
        raise Invalid("Auftrag ungültig")
    return new


def process_trunk_request():
    """Auftrag der UI übernehmen. Die Auftragsdatei wird sofort gelöscht (enthält evtl. ein Passwort)."""
    if not os.path.lexists(TRUNK_INBOX):
        return
    res = {"ts": time.time(), "ok": False, "error": "", "id": "", "action": ""}
    try:
        try:
            raw = read_nofollow(TRUNK_INBOX, 20_000)
        finally:
            try:
                os.remove(TRUNK_INBOX)
            except FileNotFoundError:
                pass
        req = json.loads(raw)
        need(isinstance(req, dict), "Auftrag ungültig")
        rid = req.get("id", "")
        res["id"] = rid if isinstance(rid, str) and re.fullmatch(r"[0-9a-f]{16}", rid) else ""
        action = req.get("action")
        need(action in ("save", "delete", "main", "external", "register"), "Auftrag ungültig")
        res["action"] = action
        t = load_trunks()
        if action == "register":
            for a in t["accounts"]:
                if req.get("account_id") in (None, a["id"]):
                    rx(f"pjsip send unregister {ep_name(a)}-reg")
                    rx(f"pjsip send register {ep_name(a)}-reg")
            res["ok"] = True
            return
        new = S.validate_trunks(change_trunks(t, req))
        os.makedirs(os.path.dirname(TRUNK_STORE), exist_ok=True)
        old_transport = _transport_part(os.path.join(OUT, "trunk.conf"))
        write_atomic(TRUNK_STORE, json.dumps(new), 0o600)
        TRUNK_STATE["source"] = "ui"
        # Geänderter SIP-Server oder feste Netze: alte automatische Adressen verwerfen und neu auflösen lassen
        old_by_id = {a["id"]: a for a in t["accounts"]}
        auto = {aid: nets for aid, nets in TRUNK_STATE["auto_nets"].items()
                if aid in old_by_id and any(a["id"] == aid and not a["provider_nets"]
                                            and a["registrar"] == old_by_id[aid]["registrar"] for a in new["accounts"])}
        TRUNK_STATE["auto_nets"] = auto
        save_auto_nets(auto)
        render_static(new, auto)
        res["reload"] = reload_trunk(old_transport)
        res["ok"] = True
    except (Invalid, ValueError, RecursionError, OSError) as e:
        res["error"] = str(e)[:300]
    finally:
        TRUNK_STATE["applied"] = res


def save_auto_nets(auto):
    try:
        write_atomic(TRUNK_AUTO, json.dumps({str(k): v for k, v in auto.items()}), 0o600)
    except OSError:
        pass


RE_IDENT_MATCH = re.compile(r"Match:\s+([0-9]{1,3}(?:\.[0-9]{1,3}){3})(?:/(?:32|255\.255\.255\.255))?\b")


def resolved_ips(acc):
    out = rx(f"pjsip show identify {ep_name(acc)}")
    ips = set()
    for ip in RE_IDENT_MATCH.findall(out):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.version == 4 and not (addr.is_unspecified or addr.is_loopback or addr.is_multicast):
            ips.add(f"{ip}/32")
    return sorted(ips)


def refresh_auto_nets(t):
    """Konten ohne eingetragene Anbieter-Netze: SIP nur von den Adressen erlauben, die Asterisk für den
    SIP-Server auflöst (identify match=<registrar>, inkl. SRV). Der Apply-Dienst selbst hat kein Netz."""
    auto = dict(TRUNK_STATE["auto_nets"])
    for a in t["accounts"]:
        if a["provider_nets"]:
            auto.pop(a["id"], None)
            continue
        ips = resolved_ips(a)
        if ips:
            auto[a["id"]] = ips
    auto = {k: v for k, v in auto.items() if any(a["id"] == k for a in t["accounts"])}
    if auto == TRUNK_STATE["auto_nets"]:
        return
    TRUNK_STATE["auto_nets"] = auto
    save_auto_nets(auto)
    if render_static(t, auto):
        rx("module reload res_pjsip.so")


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
                  f" same => n,Gosub(vp-out-ep,s,1({S.did_canonical(cli) if cli not in ('caller', 'own') else cli}))",
                  f" same => n,Gosub(vp-trace,s,1({i},dialout,{d}))",
                  f" same => n,Dial(PJSIP/${{VP_D_{d}}}@${{VP_OUT_EP}},{n['ring_time']},rb(vp-out-pre^s^1({cli}^${{VP_OUT_EP}})){u})",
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
    reg_states = dict(m.groups() for m in (RE_REG_LINE.search(l) for l in reg.splitlines()) if m)
    st = {
        "ts": time.time(),
        "asterisk_up": bool(ch),
        # Übersicht: angemeldet = alle Konten angemeldet
        "trunk_registered": bool(reg_states) and all(v == "Registered" for v in reg_states.values()),
        "trunk_count": len(reg_states),
        "trunk_ok": sum(1 for v in reg_states.values() if v == "Registered"),
        "active_calls": int(m.group(1)) if m else None,
        "phones_online": online,
        "last_apply": last_apply,
    }
    write_atomic(STATUS, json.dumps(st), 0o640)
    return write_trunk_status(reg_states if ch else {})


RE_REG_LINE = re.compile(r"\b(sip[0-9]{1,2})-reg/\S+\s+\S+\s+(Registered|Unregistered|Rejected|Stopped|Failed)\b")


def trunk_public(t, reg_states):
    """Was die UI sehen darf: alles außer den Passwörtern."""
    accounts = []
    for a in t["accounts"]:
        pub = {k: v for k, v in a.items() if k != "password"}
        pub.update(password_set=bool(a["password"]), reg_state=reg_states.get(ep_name(a), ""),
                   auto_nets=TRUNK_STATE["auto_nets"].get(a["id"], []))
        accounts.append(pub)
    return {"accounts": accounts, "main": t["main"], "external_address": t["external_address"]}


def write_trunk_status(reg_states):
    try:
        t, err = load_trunks(), ""
    except (Invalid, ValueError, OSError) as e:
        t, err = empty_trunks(), str(e)[:300]
    st = trunk_public(t, reg_states)
    st.update(ts=time.time(), source=TRUNK_STATE["source"], load_error=err, applied=TRUNK_STATE["applied"])
    write_atomic(TRUNK_STATUS, json.dumps(st), 0o640)
    return t if not err else None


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
        write_trunk_status({})
    elif cmd == "watch":
        load_auto_nets()
        last_fp, last_apply, next_status = None, None, 0.0
        while True:
            fp = fingerprint()
            if fp != last_fp:
                last_fp = fp
                last_apply = apply(reload=True)
            if os.path.lexists(TRUNK_INBOX):
                process_trunk_request()
                next_status = 0.0
            if time.time() >= next_status:
                t = write_status(last_apply)
                if t is not None:
                    refresh_auto_nets(t)
                clean_recordings()
                next_status = time.time() + 10
            time.sleep(2)
    else:
        print("Aufruf: vp-apply.py init|watch", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
