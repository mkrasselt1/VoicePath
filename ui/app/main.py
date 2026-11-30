"""VoicePath Web-UI."""
import copy
import hashlib
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager, closing
from datetime import datetime

import pyotp
import segno
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile

from . import bridge, db, flowgraph
from . import security as sec
from . import vpschema as S

BASE = os.path.dirname(os.path.abspath(__file__))
MAX_BODY = 6_000_000
ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("UI_HOSTS", "").split(",") if h.strip()}


@asynccontextmanager
async def lifespan(_app):
    db.init()
    with closing(db.connect()) as c:
        try:
            bridge.publish_config(c)
        except (S.Invalid, OSError) as e:
            print(f"WARNUNG: Konfiguration nicht übergeben: {e}")
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE, "templates"))
templates.env.filters["dt"] = lambda ts: datetime.fromtimestamp(float(ts)).strftime("%d.%m.%Y %H:%M:%S") if ts else "–"
templates.env.filters["dur"] = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}" if s not in (None, "") else "–"
templates.env.globals.update(NODE_TYPES=S.NODE_TYPES, DAYS=S.DAYS, DAY_LABELS=S.DAY_LABELS)

MESSAGES = {
    "saved": "Gespeichert.", "deleted": "Gelöscht.", "toggled": "Status geändert.",
    "uploaded": "Ansage gespeichert. Sie ist in wenigen Sekunden aktiv.",
    "published": "Ablauf veröffentlicht. Er ist in wenigen Sekunden aktiv.",
    "discarded": "Entwurf verworfen.", "pw": "Passwort geändert.",
    "trunk": "Übergeben. Der Apply-Dienst übernimmt die Zugangsdaten in wenigen Sekunden.",
    "register": "Neue Anmeldung beim Anbieter angestoßen.",
}
ERRORS = {
    "wav": "Die Datei konnte nicht übernommen werden (nur Audio bis 4 Minuten).",
    "inuse": "Nicht möglich: Wird noch verwendet bzw. ist geschützt.",
    "name": "Name ungültig oder bereits vergeben.",
    "code": "Code falsch. Bitte erneut versuchen.",
    "number": "Rufnummer ungültig oder gesperrt (nur deutsche Festnetz-/Mobilnummern, keine Sonderrufnummern).",
    "address": "Adresse ungültig: E-Mail im Format name@firma.de, SMS nur an deutsche Mobil-/Festnetznummern.",
    "kind": "Art ungültig.",
    "limit": "Höchstzahl erreicht.",
    "publish": "Gespeichert, aber die Konfiguration konnte nicht veröffentlicht werden (siehe Übersicht).",
}

SEC_HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                "media-src 'self'; connect-src 'self'; form-action 'self'; "
                                "frame-ancestors 'none'; base-uri 'none'"),
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",  # no-referrer liesse Chrome "Origin: null" senden
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class Redirect(Exception):
    def __init__(self, url):
        self.url = url


class Forbidden(Exception):
    pass


@app.exception_handler(Redirect)
async def _redirect(_request, exc):
    return RedirectResponse(exc.url, status_code=303)


@app.exception_handler(Forbidden)
async def _forbidden(_request, _exc):
    return PlainTextResponse("Zugriff verweigert", status_code=403)


@app.middleware("http")
async def guard(request: Request, call_next):
    host = request.headers.get("host", "").lower()
    if ALLOWED_HOSTS and host.rsplit(":", 1)[0].strip("[]") not in ALLOWED_HOSTS:
        return PlainTextResponse("Unbekannter Host", status_code=400)
    if request.method not in ("GET", "HEAD", "POST"):
        return PlainTextResponse("Methode nicht erlaubt", status_code=405)
    if request.method == "POST":
        cl = request.headers.get("content-length", "")
        if not cl.isdigit():
            return PlainTextResponse("Länge erforderlich", status_code=411)
        if int(cl) > MAX_BODY:
            return PlainTextResponse("Anfrage zu groß", status_code=413)
        if request.headers.get("origin") != f"https://{host}":
            return PlainTextResponse("Ungültige Herkunft", status_code=403)
    resp = await call_next(request)
    for k, v in SEC_HEADERS.items():
        resp.headers[k] = v
    if request.url.path == "/prompts":
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=(), payment=()"
    if not request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- Hilfen
def client_ip(request):
    return request.client.host if request.client else "?"


def current(request, c, role=None, pending=False):
    s = sec.load_session(c, request.cookies.get(sec.COOKIE))
    if s is None:
        raise Redirect("/login")
    if pending:
        return s
    if not s["mfa_ok"]:
        raise Redirect("/login/mfa" if s["mfa_enabled"] else "/mfa/setup")
    if s["must_change_pw"] and request.url.path != "/account":
        raise Redirect("/account")
    if role == "admin" and s["role"] != "admin":
        raise Forbidden()
    return s


async def post_form(request, c, role=None, pending=False):
    s = current(request, c, role=role, pending=pending)
    form = await request.form()
    tok = form.get("csrf")
    if not isinstance(tok, str) or not secrets.compare_digest(tok, s["csrf"]):
        raise Forbidden()
    return s, form


def fs(form, key, maxlen=200):
    v = form.get(key, "")
    return v.strip()[:maxlen] if isinstance(v, str) else ""


def fint(form, key, what):
    v = fs(form, key, 10)
    if not v.lstrip("-").isdigit():
        raise S.Invalid(f"{what}: Zahl erwartet")
    return int(v)


def audit(c, request, who, action, detail=""):
    c.execute("INSERT INTO audit(ts,username,ip,action,detail) VALUES(?,?,?,?,?)",
              (time.time(), who, client_ip(request), action, str(detail)[:500]))


def render(request, name, s=None, status_code=200, **ctx):
    ctx.setdefault("msg", MESSAGES.get(request.query_params.get("ok", "")))
    ctx.setdefault("error", ERRORS.get(request.query_params.get("err", "")))
    ctx.update(user=s, csrf=s["csrf"] if s else "")
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def publish(c):
    """Übergibt die Konfiguration. Fehler werden als Text zurückgegeben."""
    try:
        bridge.publish_config(c)
        return None
    except S.Invalid as e:
        return str(e)


def dest_ids(c):
    return {r["id"] for r in c.execute("SELECT id FROM destinations")}


def list_ids(c):
    return {r["id"] for r in c.execute("SELECT id FROM number_lists")}


def list_names(c):
    return {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM number_lists")}


def flow_uses_list(flow, lid):
    """True, wenn eine Bedingung oder eine Regel einer Weiche die Liste benutzt."""
    for n in flow.get("nodes", []):
        tests = [n] + [r for r in n.get("rules", []) if isinstance(r, dict)] if n.get("type") == "switch" else [n]
        if any(t.get("kind") == "caller_list" and t.get("list") == lid for t in tests):
            return True
    return False


def recip_ids(c):
    return {r["id"] for r in c.execute("SELECT id FROM recipients")}


def lookups(c):
    agents = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM agents")}
    groups = {r["id"]: r["name"] for r in c.execute("SELECT id,name FROM groups")}
    prompts = {r["slug"]: r["label"] for r in c.execute("SELECT slug,label FROM prompts")}
    return agents, groups, prompts


# ---------------------------------------------------------------- Anmeldung
@app.get("/login")
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request):
    form = await request.form()
    username = fs(form, "username", 64).lower()
    pw = form.get("password", "")
    pw = pw[:256] if isinstance(pw, str) else ""
    ip = client_ip(request)
    with closing(db.connect()) as c:
        if sec.login_blocked(c, username, ip):
            audit(c, request, username, "login_gesperrt")
            return render(request, "login.html", error="Zu viele Fehlversuche. Bitte 15 Minuten warten.",
                          status_code=429)
        u = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        ok = sec.verify_password(u["pw_hash"] if u else None, pw) and u is not None and not u["disabled"]
        sec.record_attempt(c, username, ip, ok)
        if not ok:
            audit(c, request, username, "login_fehlgeschlagen")
            return render(request, "login.html", error="Benutzername oder Passwort falsch.", status_code=401)
        sec.drop_token(c, request.cookies.get(sec.COOKIE))
        token = sec.create_session(c, u["id"], ip, mfa_ok=False)
    resp = RedirectResponse("/login/mfa" if u["mfa_enabled"] else "/mfa/setup", status_code=303)
    sec.set_cookie(resp, token)
    return resp


def finish_login(c, request, s):
    """Nach erfolgreicher 2FA: neue Sitzung (gegen Session-Fixation)."""
    sec.drop_hash(c, s["token_hash"])
    token = sec.create_session(c, s["user_id"], client_ip(request), mfa_ok=True)
    audit(c, request, s["username"], "login")
    resp = RedirectResponse("/", status_code=303)
    sec.set_cookie(resp, token)
    return resp


@app.get("/login/mfa")
def mfa_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, pending=True)
        if s["mfa_ok"]:
            raise Redirect("/")
        if not s["mfa_enabled"]:
            raise Redirect("/mfa/setup")
        return render(request, "mfa.html", s)


@app.post("/login/mfa")
async def mfa_post(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, pending=True)
        if s["mfa_ok"] or not s["mfa_enabled"]:
            raise Redirect("/")
        u = c.execute("SELECT totp_secret, totp_last_step FROM users WHERE id=?", (s["user_id"],)).fetchone()
        step = sec.verify_totp(u["totp_secret"], fs(form, "code", 10), u["totp_last_step"])
        if step is None:
            audit(c, request, s["username"], "2fa_fehlgeschlagen")
            if sec.mfa_failed(c, s["token_hash"]) >= sec.MAX_MFA_FAILS:
                sec.drop_hash(c, s["token_hash"])
                resp = RedirectResponse("/login", status_code=303)
                sec.clear_cookie(resp)
                return resp
            return render(request, "mfa.html", s, error="Code falsch.", status_code=401)
        c.execute("UPDATE users SET totp_last_step=? WHERE id=?", (step, s["user_id"]))
        return finish_login(c, request, s)


@app.get("/mfa/setup")
def mfa_setup_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, pending=True)
        if s["mfa_ok"] or s["mfa_enabled"]:
            raise Redirect("/")
        secret = s["pending_totp"]
        if not secret:
            secret = pyotp.random_base32()
            c.execute("UPDATE sessions SET pending_totp=? WHERE token_hash=?", (secret, s["token_hash"]))
        uri = pyotp.TOTP(secret).provisioning_uri(name=s["username"], issuer_name="VoicePath")
        qr = segno.make(uri, error="m").svg_data_uri(scale=5, dark="#000", light="#fff")
        return render(request, "mfa_setup.html", s, qr=qr, secret=secret)


@app.post("/mfa/setup")
async def mfa_setup_post(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, pending=True)
        if s["mfa_ok"] or s["mfa_enabled"] or not s["pending_totp"]:
            raise Redirect("/")
        step = sec.verify_totp(s["pending_totp"], fs(form, "code", 10), 0)
        if step is None:
            if sec.mfa_failed(c, s["token_hash"]) >= sec.MAX_MFA_FAILS:
                sec.drop_hash(c, s["token_hash"])
                raise Redirect("/login")
            raise Redirect("/mfa/setup?err=code")
        c.execute("UPDATE users SET totp_secret=?, totp_last_step=?, mfa_enabled=1 WHERE id=?",
                  (s["pending_totp"], step, s["user_id"]))
        audit(c, request, s["username"], "2fa_eingerichtet")
        return finish_login(c, request, s)


@app.post("/logout")
async def logout(request: Request):
    with closing(db.connect()) as c:
        s, _ = await post_form(request, c, pending=True)
        sec.drop_hash(c, s["token_hash"])
        audit(c, request, s["username"], "logout")
    resp = RedirectResponse("/login", status_code=303)
    sec.clear_cookie(resp)
    return resp


# ---------------------------------------------------------------- Übersicht
@app.get("/")
def dashboard(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c)
        agents_map, _, prompts = lookups(c)
        agents = c.execute("SELECT * FROM agents ORDER BY name").fetchall()
        calls = bridge.call_list(agents_map, limit=10, max_files=1)
        vms = bridge.voicemails()
        missing = [label for slug, label in prompts.items() if not bridge.prompt_exists(slug)]
        return render(request, "dashboard.html", s, agents=agents, st=bridge.read_status(), calls=calls,
                      vm_new=sum(1 for m in vms if m["folder"] == "INBOX"), missing=missing,
                      draft_dirty=draft_dirty(c), ai_live=bridge.ai_live())


# ---------------------------------------------------------------- Agenten
@app.get("/agents")
def agents_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c)
        edit = None
        eid = request.query_params.get("edit", "")
        if eid.isdigit() and s["role"] == "admin":
            edit = c.execute("SELECT * FROM agents WHERE id=?", (int(eid),)).fetchone()
        return render(request, "agents.html", s, agents=c.execute("SELECT * FROM agents ORDER BY name").fetchall(),
                      phones=c.execute("SELECT * FROM phones ORDER BY ext").fetchall(), edit=edit,
                      groups=agent_groups(c))


def agent_groups(c):
    out = {}
    for r in c.execute("SELECT gm.agent_id, g.name FROM group_members gm JOIN groups g ON g.id=gm.group_id"):
        out.setdefault(r["agent_id"], []).append(r["name"])
    return out


@app.post("/agents/toggle")
async def agents_toggle(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c)
        aid = fs(form, "id", 10)
        row = c.execute("SELECT * FROM agents WHERE id=?", (int(aid),)).fetchone() if aid.isdigit() else None
        if row:
            c.execute("UPDATE agents SET active=? WHERE id=?", (0 if row["active"] else 1, row["id"]))
            publish(c)
            audit(c, request, s["username"], "agent_abgemeldet" if row["active"] else "agent_angemeldet", row["name"])
        raise Redirect(("/" if fs(form, "back", 10) == "home" else "/agents") + "?ok=toggled")


@app.post("/agents/save")
async def agents_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        aid = fs(form, "id", 10)
        name = fs(form, "name", 40)
        mobile_raw = fs(form, "mobile", 30)
        ext = fs(form, "ext", 3)
        active = 1 if form.get("active") == "1" else 0
        error = None
        mobile = S.normalize_mobile(mobile_raw) if mobile_raw else ""
        if not S.RE_NAME.fullmatch(name):
            error = "Name: nur Buchstaben, Ziffern, Leerzeichen, Punkt und Bindestrich (max. 40)."
        elif mobile is None:
            error = ("Rufnummer ungültig oder gesperrt (z. B. 0170 1234567). Ausland und Sonderrufnummern "
                     "(0900, 0137, 0180 …) sind aus Sicherheitsgründen nicht erlaubt.")
        elif ext and not c.execute("SELECT 1 FROM phones WHERE ext=?", (ext,)).fetchone():
            error = "Tischtelefon existiert nicht."
        elif not ext and not mobile:
            error = "Bitte Tischtelefon oder Mobilnummer angeben."
        if error:
            return render(request, "agents.html", s, status_code=400, error=error,
                          agents=c.execute("SELECT * FROM agents ORDER BY name").fetchall(),
                          phones=c.execute("SELECT * FROM phones ORDER BY ext").fetchall(),
                          edit={"id": aid, "name": name, "mobile": mobile_raw, "ext": ext, "active": active},
                          groups=agent_groups(c))
        if aid.isdigit():
            c.execute("UPDATE agents SET name=?, ext=?, mobile=?, active=? WHERE id=?", (name, ext, mobile, active, int(aid)))
        else:
            cur = c.execute("INSERT INTO agents(name,ext,mobile,active) VALUES(?,?,?,?)", (name, ext, mobile, active))
            c.execute("INSERT OR IGNORE INTO group_members(group_id,agent_id) SELECT 1, ? WHERE EXISTS "
                      "(SELECT 1 FROM groups WHERE id=1)", (cur.lastrowid,))
        publish(c)
        audit(c, request, s["username"], "agent_gespeichert", f"{name} ext={ext} mobil={mobile}")
        raise Redirect("/agents?ok=saved")


@app.post("/agents/delete")
async def agents_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        aid = fs(form, "id", 10)
        if aid.isdigit():
            row = c.execute("SELECT name FROM agents WHERE id=?", (int(aid),)).fetchone()
            c.execute("DELETE FROM agents WHERE id=?", (int(aid),))
            publish(c)
            audit(c, request, s["username"], "agent_geloescht", row["name"] if row else aid)
        raise Redirect("/agents?ok=deleted")


# ---------------------------------------------------------------- Rufgruppen
@app.get("/groups")
def groups_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        groups = c.execute("SELECT * FROM groups ORDER BY name").fetchall()
        members = {}
        for r in c.execute("SELECT group_id, agent_id FROM group_members"):
            members.setdefault(r["group_id"], set()).add(r["agent_id"])
        return render(request, "groups.html", s, groups=groups, members=members,
                      agents=c.execute("SELECT * FROM agents ORDER BY name").fetchall())


@app.post("/groups/save")
async def groups_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        gid = fs(form, "id", 10)
        name = fs(form, "name", 40)
        if not S.RE_NAME.fullmatch(name):
            raise Redirect("/groups?err=name")
        valid = {r["id"] for r in c.execute("SELECT id FROM agents")}
        members = {int(v) for v in form.getlist("members") if isinstance(v, str) and v.isdigit() and int(v) in valid}
        if gid.isdigit():
            gid = int(gid)
            c.execute("UPDATE groups SET name=? WHERE id=?", (name, gid))
        else:
            gid = c.execute("INSERT INTO groups(name) VALUES(?)", (name,)).lastrowid
        c.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        for m in members:
            c.execute("INSERT INTO group_members(group_id,agent_id) VALUES(?,?)", (gid, m))
        publish(c)
        audit(c, request, s["username"], "gruppe_gespeichert", f"{name}: {sorted(members)}")
        raise Redirect("/groups?ok=saved")


@app.post("/groups/delete")
async def groups_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        gid = fs(form, "id", 10)
        if not gid.isdigit():
            raise Redirect("/groups")
        gid = int(gid)
        used = any(n.get("group") == gid
                   for f in (get_draft(c), bridge.published_flow(c)[1]) for n in f["nodes"])
        if used or str(gid) == db.get_setting(c, "fallback_group"):
            raise Redirect("/groups?err=inuse")
        c.execute("DELETE FROM groups WHERE id=?", (gid,))
        publish(c)
        audit(c, request, s["username"], "gruppe_geloescht", gid)
        raise Redirect("/groups?ok=deleted")


# ---------------------------------------------------------------- Ziele nach draußen
@app.get("/destinations")
def destinations_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        rows = c.execute("SELECT * FROM destinations ORDER BY name").fetchall()
        return render(request, "destinations.html", s, dests=rows)


@app.post("/destinations/save")
async def destinations_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        name, raw = fs(form, "name", 40), fs(form, "number", 40)
        num = S.normalize_mobile(raw)
        if not S.RE_NAME.fullmatch(name):
            raise Redirect("/destinations?err=name")
        if not num:
            raise Redirect("/destinations?err=number")
        did = fs(form, "id", 10)
        if did.isdigit():
            c.execute("UPDATE destinations SET name=?, number=? WHERE id=?", (name, num, int(did)))
        else:
            c.execute("INSERT INTO destinations(name, number) VALUES(?,?)", (name, num))
        publish(c)
        audit(c, request, s["username"], "ziel_gespeichert", f"{name}: {num}")
        raise Redirect("/destinations?ok=saved")


@app.post("/destinations/delete")
async def destinations_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        did = fs(form, "id", 10)
        if not did.isdigit():
            raise Redirect("/destinations")
        used = any(n.get("destination") == int(did)
                   for f in (get_draft(c), bridge.published_flow(c)[1]) for n in f["nodes"])
        if used:
            raise Redirect("/destinations?err=inuse")
        c.execute("DELETE FROM destinations WHERE id=?", (int(did),))
        publish(c)
        audit(c, request, s["username"], "ziel_geloescht", did)
        raise Redirect("/destinations?ok=deleted")


# ---------------------------------------------------------------- Rufnummern-Listen
LIST_LINE = re.compile(r"([+0-9][0-9 /().\-]*)(.*)")
LIST_MAX_TEXT = 200_000


def parse_numbers(text):
    """Eine Nummer pro Zeile, dahinter optional eine Notiz. Gibt (Einträge, ungültige Zeilen) zurück."""
    entries, bad = {}, []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = LIST_LINE.fullmatch(line)
        num = S.normalize_caller(m.group(1)) if m else None
        if not num:
            bad.append(line[:60])
            continue
        note = re.sub(r"[\x00-\x1f\x7f]", "", m.group(2)).strip(" \t-–,;:")[:60]
        entries.setdefault(num, note)
    return entries, bad


def lists_page_ctx(c):
    lists = c.execute("SELECT * FROM number_lists ORDER BY name").fetchall()
    entries = {}
    for r in c.execute("SELECT * FROM number_list_entries ORDER BY number"):
        entries.setdefault(r["list_id"], []).append(r)
    return dict(lists=lists, entries=entries, limit=S.LIMITS["list_numbers"])


@app.get("/lists")
def lists_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        return render(request, "lists.html", s, **lists_page_ctx(c))


@app.post("/lists/save")
async def lists_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        name = fs(form, "name", 40)
        raw = form.get("numbers", "")
        raw = raw if isinstance(raw, str) else ""
        lid = fs(form, "id", 10)
        lid = int(lid) if lid.isdigit() else None
        if not S.RE_NAME.fullmatch(name) or c.execute(
                "SELECT 1 FROM number_lists WHERE name=? AND id IS NOT ?", (name, lid)).fetchone():
            raise Redirect("/lists?err=name")
        if lid is not None and not c.execute("SELECT 1 FROM number_lists WHERE id=?", (lid,)).fetchone():
            raise Redirect("/lists")
        entries, bad = parse_numbers(raw[:LIST_MAX_TEXT])
        problem = None
        if len(raw) > LIST_MAX_TEXT or len(entries) > S.LIMITS["list_numbers"]:
            problem = f"Liste „{name}“ nicht gespeichert: höchstens {S.LIMITS['list_numbers']} Nummern je Liste."
        elif bad:
            problem = (f"Liste „{name}“ nicht gespeichert: {len(bad)} Zeile(n) sind keine gültige Rufnummer: "
                       + "; ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))
        if problem:
            return render(request, "lists.html", s, status_code=400, error=problem,
                          draft={"id": lid, "name": name, "numbers": raw[:LIST_MAX_TEXT]}, **lists_page_ctx(c))
        if lid is None:
            lid = c.execute("INSERT INTO number_lists(name) VALUES(?)", (name,)).lastrowid
        else:
            c.execute("UPDATE number_lists SET name=? WHERE id=?", (name, lid))
        c.execute("DELETE FROM number_list_entries WHERE list_id=?", (lid,))
        c.executemany("INSERT INTO number_list_entries(list_id,number,note) VALUES(?,?,?)",
                      [(lid, n, note) for n, note in sorted(entries.items())])
        publish(c)
        audit(c, request, s["username"], "liste_gespeichert", f"{name}: {len(entries)} Nummern")
        raise Redirect("/lists?ok=saved")


@app.post("/lists/delete")
async def lists_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        lid = fs(form, "id", 10)
        if not lid.isdigit():
            raise Redirect("/lists")
        lid = int(lid)
        if any(flow_uses_list(f, lid) for f in (get_draft(c), bridge.published_flow(c)[1])):
            raise Redirect("/lists?err=inuse")
        row = c.execute("SELECT name FROM number_lists WHERE id=?", (lid,)).fetchone()
        c.execute("DELETE FROM number_lists WHERE id=?", (lid,))
        publish(c)
        audit(c, request, s["username"], "liste_geloescht", row["name"] if row else lid)
        raise Redirect("/lists?ok=deleted")


# ---------------------------------------------------------------- Empfänger für Aufnahmen (E-Mail/SMS)
def _recips_in_use(c, rid):
    return any(rid in (n.get("notify") or [])
               for f in (get_draft(c), bridge.published_flow(c)[1]) for n in f["nodes"])


@app.get("/recipients")
def recipients_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        rows = c.execute("SELECT * FROM recipients ORDER BY name").fetchall()
        return render(request, "recipients.html", s, recips=rows, kinds=S.RECIPIENT_KINDS)


@app.post("/recipients/save")
async def recipients_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        name, kind, raw = fs(form, "name", 40), fs(form, "kind", 10), fs(form, "address", 200)
        if not S.RE_NAME.fullmatch(name):
            raise Redirect("/recipients?err=name")
        if kind not in S.RECIPIENT_KINDS:
            raise Redirect("/recipients?err=kind")
        addr = S.normalize_recipient(kind, raw)
        if not addr:
            raise Redirect("/recipients?err=address")
        rid = fs(form, "id", 10)
        if rid.isdigit():
            row = c.execute("SELECT kind FROM recipients WHERE id=?", (int(rid),)).fetchone()
            if not row:
                raise Redirect("/recipients")
            c.execute("UPDATE recipients SET name=?, kind=?, address=? WHERE id=?", (name, kind, addr, int(rid)))
        else:
            if c.execute("SELECT COUNT(*) FROM recipients").fetchone()[0] >= S.LIMITS["recipients"]:
                raise Redirect("/recipients?err=limit")
            c.execute("INSERT INTO recipients(name, kind, address) VALUES(?,?,?)", (name, kind, addr))
        err = publish(c)
        audit(c, request, s["username"], "empfaenger_gespeichert", f"{name}: {S.RECIPIENT_KINDS[kind]} {addr}")
        raise Redirect("/recipients?err=publish" if err else "/recipients?ok=saved")


@app.post("/recipients/delete")
async def recipients_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        rid = fs(form, "id", 10)
        if not rid.isdigit():
            raise Redirect("/recipients")
        if _recips_in_use(c, int(rid)):
            raise Redirect("/recipients?err=inuse")
        c.execute("DELETE FROM recipients WHERE id=?", (int(rid),))
        publish(c)
        audit(c, request, s["username"], "empfaenger_geloescht", rid)
        raise Redirect("/recipients?ok=deleted")


# ---------------------------------------------------------------- Anrufablauf (Graph)
def get_draft(c):
    raw = db.get_setting(c, "flow_draft")
    return json.loads(raw) if raw else copy.deepcopy(bridge.published_flow(c)[1])


def save_draft(c, flow):
    db.set_setting(c, "flow_draft", json.dumps(flow, ensure_ascii=False))


def draft_dirty(c):
    return json.dumps(get_draft(c), sort_keys=True) != json.dumps(bridge.published_flow(c)[1], sort_keys=True)


def find_node(flow, nid):
    return next((n for n in flow["nodes"] if n["id"] == nid), None)


def editor_data(c, flow, s):
    _, groups, prompts = lookups(c)
    return {
        "flow": flowgraph.ensure_positions(copy.deepcopy(flow)),
        "groups": [{"id": k, "name": v} for k, v in sorted(groups.items())],
        "prompts": [{"slug": k, "label": v} for k, v in prompts.items()],
        "types": S.NODE_TYPES,
        "conditions": S.CONDITION_KINDS,
        "calleeTypes": list(S.CALLEE_TYPES),
        "cliModes": S.CLI_MODES,
        "destinations": [{"id": r["id"], "name": r["name"], "number": r["number"]}
                         for r in c.execute("SELECT * FROM destinations ORDER BY name")],
        "lists": [{"id": r["id"], "name": r["name"]}
                  for r in c.execute("SELECT id,name FROM number_lists ORDER BY name")],
        "recordModes": S.RECORD_MODES,
        "recipients": [{"id": r["id"], "name": r["name"], "kind": S.RECIPIENT_KINDS[r["kind"]], "address": r["address"]}
                       for r in c.execute("SELECT * FROM recipients ORDER BY name") if r["kind"] in S.RECIPIENT_KINDS],
        "days": [[d, S.DAY_LABELS[d]] for d in S.DAYS],
        "geo": {"nodeW": flowgraph.NODE_W, "portGap": flowgraph.PORT_GAP,
                "entryW": flowgraph.ENTRY_W, "entryH": flowgraph.ENTRY_H},
    }


@app.get("/flow")
def flow_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        _, groups, prompts = lookups(c)
        version, published = bridge.published_flow(c)
        view = request.query_params.get("view", "draft")
        problem = None
        try:
            S.validate_flow(get_draft(c), set(prompts), set(groups), dest_ids(c), list_ids(c), recip_ids(c))
        except S.Invalid as e:
            problem = str(e)
        versions = c.execute("SELECT version, ts, username FROM flow_versions ORDER BY version DESC LIMIT 20").fetchall()
        ctx = dict(view=view, version=version, dirty=draft_dirty(c), problem=problem, versions=versions)
        if view == "published":
            ctx["graph"] = flowgraph.layout(published, groups, prompts, lists=list_names(c))
        else:
            ctx["editor"] = editor_data(c, get_draft(c), s)
        return render(request, "flow.html", s, **ctx)


@app.get("/flow/node/{nid}")
def flow_node_redirect(nid: str):
    return RedirectResponse("/flow", status_code=303)


@app.post("/flow/save")
async def flow_save(request: Request):
    """Speichert den Entwurf aus dem Editor (JSON). Nur vollständig gültige Abläufe werden angenommen."""
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        tok = request.headers.get("x-csrf-token", "")
        if not secrets.compare_digest(tok, s["csrf"]):
            raise Forbidden()
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"ok": False, "error": "JSON erwartet"}, status_code=415)
        try:
            body = await request.json()
            _, groups, prompts = lookups(c)
            S.need(isinstance(body, dict), "Ungültige Anfrage")
            clean = S.validate_flow(body.get("flow"), set(prompts), set(groups), dest_ids(c), list_ids(c), recip_ids(c))
        except (ValueError, RecursionError) as e:
            msg = str(e) if isinstance(e, S.Invalid) else "Ungültige Daten"
            return JSONResponse({"ok": False, "error": msg}, status_code=400)
        save_draft(c, clean)
        audit(c, request, s["username"], "ablauf_entwurf_gespeichert", f"{len(clean['nodes'])} Knoten")
        return JSONResponse({"ok": True, "dirty": draft_dirty(c)})


@app.post("/flow/publish")
async def flow_publish(request: Request):
    with closing(db.connect()) as c:
        s, _ = await post_form(request, c, role="admin")
        _, groups, prompts = lookups(c)
        flow = get_draft(c)
        try:
            clean = S.validate_flow(flow, set(prompts), set(groups), dest_ids(c), list_ids(c), recip_ids(c))
            S.need(clean["entry"] or any(d["next"] for d in clean["dids"]), "Bitte einen Eingang mit einem Knoten verbinden.")
            version = bridge.published_flow(c)[0] + 1
            S.validate_config(bridge.build_config(c, clean, version))
        except S.Invalid as e:
            return _publish_error(request, c, s, str(e))
        c.execute("INSERT INTO flow_versions(version,ts,username,json) VALUES(?,?,?,?)",
                  (version, time.time(), s["username"], json.dumps(clean, ensure_ascii=False)))
        save_draft(c, clean)
        err = publish(c)
        audit(c, request, s["username"], "ablauf_veroeffentlicht", f"Version {version}")
        if err:
            return _publish_error(request, c, s, err)
        raise Redirect("/flow?ok=published")


def _publish_error(request, c, s, message):
    _, groups, prompts = lookups(c)
    version, _ = bridge.published_flow(c)
    flow = get_draft(c)
    versions = c.execute("SELECT version, ts, username FROM flow_versions ORDER BY version DESC LIMIT 20").fetchall()
    return render(request, "flow.html", s, status_code=400, error=f"Nicht veröffentlicht: {message}",
                  editor=editor_data(c, flow, s), view="draft", version=version,
                  dirty=True, problem=message, versions=versions)


@app.post("/flow/discard")
async def flow_discard(request: Request):
    with closing(db.connect()) as c:
        s, _ = await post_form(request, c, role="admin")
        save_draft(c, bridge.published_flow(c)[1])
        audit(c, request, s["username"], "ablauf_entwurf_verworfen")
        raise Redirect("/flow?ok=discarded")


@app.post("/flow/restore")
async def flow_restore(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        v = fs(form, "version", 10)
        flow = bridge.flow_version(c, int(v)) if v.isdigit() else None
        if flow:
            save_draft(c, flow)
            audit(c, request, s["username"], "ablauf_version_geladen", v)
        raise Redirect("/flow?ok=saved")


# ---------------------------------------------------------------- Tischtelefone
def md5_cred(ext, pw):
    return hashlib.md5(f"{ext}:asterisk:{pw}".encode()).hexdigest()  # SIP-Digest verlangt MD5


@app.get("/phones")
def phones_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        return render(request, "phones.html", s, phones=c.execute("SELECT * FROM phones ORDER BY ext").fetchall(),
                      online=set(bridge.read_status().get("phones_online") or []))


@app.post("/phones/add")
async def phones_add(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        ext, name = fs(form, "ext", 3), fs(form, "name", 40)
        err = None
        if not S.RE_EXT.fullmatch(ext):
            err = "Durchwahl muss zwischen 200 und 299 liegen."
        elif not S.RE_NAME.fullmatch(name):
            err = "Name ungültig."
        elif c.execute("SELECT 1 FROM phones WHERE ext=?", (ext,)).fetchone():
            err = "Durchwahl existiert bereits."
        if err:
            return render(request, "phones.html", s, status_code=400, error=err,
                          phones=c.execute("SELECT * FROM phones ORDER BY ext").fetchall(), online=set())
        pw = secrets.token_urlsafe(18)
        c.execute("INSERT INTO phones(ext,name,md5_cred) VALUES(?,?,?)", (ext, name, md5_cred(ext, pw)))
        publish(c)
        audit(c, request, s["username"], "telefon_angelegt", ext)
        return render(request, "secret.html", s, kind="phone", ext=ext, secret=pw, host=request.url.hostname)


@app.post("/phones/password")
async def phones_password(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        ext = fs(form, "ext", 3)
        if not c.execute("SELECT 1 FROM phones WHERE ext=?", (ext,)).fetchone():
            raise Redirect("/phones")
        pw = secrets.token_urlsafe(18)
        c.execute("UPDATE phones SET md5_cred=? WHERE ext=?", (md5_cred(ext, pw), ext))
        publish(c)
        audit(c, request, s["username"], "telefon_passwort_neu", ext)
        return render(request, "secret.html", s, kind="phone", ext=ext, secret=pw, host=request.url.hostname)


@app.post("/phones/delete")
async def phones_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        ext = fs(form, "ext", 3)
        if c.execute("SELECT 1 FROM agents WHERE ext=? AND mobile=''", (ext,)).fetchone():
            raise Redirect("/phones?err=inuse")
        c.execute("UPDATE agents SET ext='' WHERE ext=?", (ext,))
        c.execute("DELETE FROM phones WHERE ext=?", (ext,))
        publish(c)
        audit(c, request, s["username"], "telefon_geloescht", ext)
        raise Redirect("/phones?ok=deleted")


# ---------------------------------------------------------------- Ansagen
@app.get("/prompts")
def prompts_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        rows = c.execute("SELECT * FROM prompts ORDER BY system DESC, label").fetchall()
        ai = bridge.ai_status()
        tts_ready = not ai.get("stale") and "TTS" in (ai.get("endpoints") or {})
        return render(request, "prompts.html", s, prompts=rows, tts_ready=tts_ready,
                      exists={r["slug"]: bridge.prompt_exists(r["slug"]) for r in rows})


@app.post("/prompts/add")
async def prompts_add(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        slug, label = fs(form, "slug", 32).lower(), fs(form, "label", 60)
        if not S.RE_SLUG.fullmatch(slug) or not S.RE_LABEL.fullmatch(label):
            raise Redirect("/prompts?err=name")
        if c.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] >= S.LIMITS["prompts"]:
            raise Redirect("/prompts")
        c.execute("INSERT OR IGNORE INTO prompts(slug,label) VALUES(?,?)", (slug, label))
        publish(c)
        audit(c, request, s["username"], "ansage_angelegt", slug)
        raise Redirect("/prompts?ok=saved")


@app.post("/prompts/{slug}/upload")
async def prompts_upload(request: Request, slug: str):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        if not S.RE_SLUG.fullmatch(slug) or not c.execute("SELECT 1 FROM prompts WHERE slug=?", (slug,)).fetchone():
            raise Redirect("/prompts")
        f = form.get("file")
        if not isinstance(f, UploadFile):
            raise Redirect("/prompts?err=wav")
        data = await f.read(bridge.MAX_WAV + 1)
        try:
            bridge.save_prompt(slug, data)
        except S.Invalid:
            raise Redirect("/prompts?err=wav")
        audit(c, request, s["username"], "ansage_hochgeladen", slug)
        raise Redirect("/prompts?ok=uploaded")


@app.post("/prompts/{slug}/delete")
async def prompts_delete(request: Request, slug: str):
    with closing(db.connect()) as c:
        s, _ = await post_form(request, c, role="admin")
        row = c.execute("SELECT * FROM prompts WHERE slug=?", (slug,)).fetchone() if S.RE_SLUG.fullmatch(slug) else None
        if not row:
            raise Redirect("/prompts")
        used = any(slug in (n.get("prompt"), n.get("between_prompt"))
                   for f in (get_draft(c), bridge.published_flow(c)[1]) for n in f["nodes"])
        if used or row["system"]:
            raise Redirect("/prompts?err=inuse")
        c.execute("DELETE FROM prompts WHERE slug=?", (slug,))
        bridge.delete_prompt_file(slug)
        publish(c)
        audit(c, request, s["username"], "ansage_geloescht", slug)
        raise Redirect("/prompts?ok=deleted")


_tts_hits = {}


@app.post("/prompts/tts")
async def prompts_tts(request: Request):
    """Text an den KI-Dienst geben (JSON, CSRF im Header). Antwort: Anfrage-ID zum Abfragen."""
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), s["csrf"]):
            raise Forbidden()
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"ok": False, "error": "JSON erwartet"}, status_code=415)
        now = time.time()
        hits = [t for t in _tts_hits.get(s["username"], []) if now - t < 3600]
        if len(hits) >= 40:  # Kostenbremse je Benutzer
            return JSONResponse({"ok": False, "error": "Zu viele Anfragen, bitte später erneut."}, status_code=429)
        try:
            body = await request.json()
            S.need(isinstance(body, dict) and isinstance(body.get("text"), str), "Text fehlt")
            tid = bridge.tts_request(body["text"])
        except (ValueError, RecursionError) as e:
            return JSONResponse({"ok": False, "error": str(e) if isinstance(e, S.Invalid) else "Ungültige Daten"},
                                status_code=400)
        except OSError:
            return JSONResponse({"ok": False, "error": "KI-Dienst nicht erreichbar (Verzeichnis fehlt)"}, status_code=503)
        _tts_hits[s["username"]] = hits + [now]
        audit(c, request, s["username"], "ansage_tts_angefragt", f"{len(body['text'])} Zeichen")
        return JSONResponse({"ok": True, "id": tid})


@app.get("/prompts/tts/{tid}.wav")
def prompts_tts_audio(request: Request, tid: str):
    with closing(db.connect()) as c:
        current(request, c, role="admin")
    try:
        data = bridge.tts_wav(tid)
    except S.Invalid:
        return PlainTextResponse("Nicht gefunden", status_code=404)
    return Response(data, media_type="audio/wav")


@app.get("/prompts/tts/{tid}")
def prompts_tts_state(request: Request, tid: str):
    with closing(db.connect()) as c:
        current(request, c, role="admin")
    try:
        return JSONResponse(bridge.tts_state(tid))
    except S.Invalid as e:
        return JSONResponse({"state": "error", "error": str(e)}, status_code=400)


@app.post("/prompts/{slug}/tts-apply")
async def prompts_tts_apply(request: Request, slug: str):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        if not S.RE_SLUG.fullmatch(slug) or not c.execute("SELECT 1 FROM prompts WHERE slug=?", (slug,)).fetchone():
            raise Redirect("/prompts")
        try:
            bridge.save_prompt(slug, bridge.tts_wav(fs(form, "id", 40)))
        except S.Invalid:
            raise Redirect("/prompts?err=wav")
        audit(c, request, s["username"], "ansage_tts_uebernommen", slug)
        raise Redirect("/prompts?ok=uploaded")


@app.get("/prompts/{slug}.wav")
def prompts_audio(request: Request, slug: str):
    with closing(db.connect()) as c:
        current(request, c, role="admin")
    if not S.RE_SLUG.fullmatch(slug) or not bridge.prompt_exists(slug):
        return PlainTextResponse("Nicht gefunden", status_code=404)
    return FileResponse(bridge.prompt_path(slug), media_type="audio/wav")


# ---------------------------------------------------------------- SIP-Anbieter (mehrere Konten)
ACCOUNT_FIELDS = ("name", "mode", "registrar", "proxy", "user", "auth_user", "own_number", "provider_nets")
REG_STATES = {"Registered": ("angemeldet", "good"), "Unregistered": ("nicht angemeldet", "bad"),
              "Rejected": ("abgelehnt (Zugangsdaten prüfen)", "bad"), "Stopped": ("gestoppt", "bad"),
              "Failed": ("fehlgeschlagen", "bad")}


def reg_label(st, acc):
    if st.get("stale"):
        return ("Apply-Dienst antwortet nicht", "bad")
    return REG_STATES.get(acc.get("reg_state", ""), ("unbekannt (Asterisk läuft nicht?)", "bad"))


def account_values(acc):
    v = {k: acc.get(k, "") for k in ACCOUNT_FIELDS}
    v["provider_nets"] = ", ".join(acc.get("provider_nets") or [])
    v["mode"] = v["mode"] or "trunk"
    return v


def trunk_ctx(st, edit=None, values=None):
    accounts = st.get("accounts") or []
    for a in accounts:
        a["reg"] = reg_label(st, a)
    editing = None
    if edit == "new":
        editing = {"id": "", "password_set": False}
        values = values or {"mode": "account", "name": "", "provider_nets": ""}
    elif edit is not None:
        editing = next((a for a in accounts if str(a["id"]) == str(edit)), None)
        if editing and values is None:
            values = account_values(editing)
    return {"st": st, "accounts": accounts, "editing": editing, "values": values or {}, "modes": S.TRUNK_MODES,
            "max_accounts": S.TRUNK_MAX_ACCOUNTS}


def next_account_id(st):
    used = {a["id"] for a in st.get("accounts") or []}
    return next((i for i in range(1, 100) if i not in used), None)


def reauth(c, request, s, form):
    """Zugangsdaten ändern ist heikel: aktuelles Passwort erneut verlangen (zählt wie Anmeldeversuche)."""
    confirm = form.get("confirm", "")
    if not isinstance(confirm, str):
        raise Forbidden()
    ip = client_ip(request)
    if sec.login_blocked(c, s["username"], ip):
        audit(c, request, s["username"], "sip_anbieter_gesperrt")
        return "Zu viele Fehlversuche. Bitte 15 Minuten warten."
    u = c.execute("SELECT pw_hash FROM users WHERE id=?", (s["user_id"],)).fetchone()
    if not sec.verify_password(u["pw_hash"] if u else None, confirm[:256]):
        sec.record_attempt(c, s["username"], ip, False)
        audit(c, request, s["username"], "sip_anbieter_passwort_falsch")
        return "Ihr Passwort zur Bestätigung ist falsch."
    return None


def trunk_send(st, *args, **kw):
    """Auftrag ablegen. Ein noch nicht übernommener Auftrag wird nicht überschrieben."""
    S.need(not st.get("pending"), "Die vorige Änderung wird noch übernommen. Bitte einen Moment warten.")
    try:
        return bridge.trunk_request(*args, **kw)
    except OSError:
        raise S.Invalid("Der Auftrag konnte nicht abgelegt werden (Rechte von control/trunk prüfen).")


@app.get("/trunk")
def trunk_page(request: Request, edit: str = ""):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        return render(request, "trunk.html", s, **trunk_ctx(bridge.trunk_status(), edit or None))


@app.post("/trunk/save")
async def trunk_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        values = {k: fs(form, k, 260) for k in ACCOUNT_FIELDS}
        pw = form.get("password", "")
        if not isinstance(pw, str):
            raise Forbidden()
        st = bridge.trunk_status()
        raw_id = fs(form, "id", 3)
        edit = raw_id or "new"

        def fail(msg, code=400):
            return render(request, "trunk.html", s, status_code=code, error=msg, **trunk_ctx(st, edit, values))

        if raw_id:
            existing = next((a for a in st.get("accounts") or [] if str(a["id"]) == raw_id), None)
            if not existing:
                return fail("Konto existiert nicht (mehr).", 404)
            aid = existing["id"]
            if not pw and not existing.get("password_set"):
                return fail("Bitte das SIP-Passwort eingeben.")
        else:
            aid = next_account_id(st)
            if aid is None or len(st.get("accounts") or []) >= S.TRUNK_MAX_ACCOUNTS:
                return fail(f"Höchstens {S.TRUNK_MAX_ACCOUNTS} SIP-Konten.")
            if not pw:
                return fail("Bitte das SIP-Passwort eingeben.")
        err = reauth(c, request, s, form)
        if err:
            return fail(err, 403)
        try:
            acc = S.validate_account(dict(values, id=aid, password=pw[:200]), password_required=False)
            others = [a for a in st.get("accounts") or [] if a["id"] != aid]
            S.need(all(a["own_number"] != acc["own_number"] for a in others),
                   f"Rufnummer {acc['own_number']} gehört schon zu einem anderen Konto")
            trunk_send(st, "save", account=acc)
        except S.Invalid as e:
            return fail(str(e))
        detail = {k: v for k, v in acc.items() if k != "password"}
        detail["passwort_neu"] = bool(pw)
        audit(c, request, s["username"], "sip_konto_gespeichert", json.dumps(detail, ensure_ascii=False))
        raise Redirect("/trunk?ok=trunk")


async def _trunk_simple(request, action, audit_action):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        st = bridge.trunk_status()
        raw = fs(form, "id", 3)
        try:
            if action == "external":
                ext = fs(form, "external_address", 253)
                trunk_send(st, "external", external_address=ext)
                detail = ext
            else:
                aid = int(raw) if raw.isdigit() else None
                S.need(aid is not None or action == "register", "Konto ungültig")
                S.need(aid is None or any(a["id"] == aid for a in st.get("accounts") or []), "Konto existiert nicht")
                if action == "delete":
                    S.need(aid != st.get("main") or len(st.get("accounts") or []) == 1,
                           "Erst ein anderes Konto zum Hauptkonto machen, dann löschen.")
                trunk_send(st, action, aid=aid)
                detail = raw
        except S.Invalid as e:
            return render(request, "trunk.html", s, status_code=400, error=str(e), **trunk_ctx(st))
        audit(c, request, s["username"], audit_action, detail)
        raise Redirect("/trunk?ok=" + ("register" if action == "register" else "trunk"))


@app.post("/trunk/delete")
async def trunk_delete(request: Request):
    return await _trunk_simple(request, "delete", "sip_konto_geloescht")


@app.post("/trunk/main")
async def trunk_main(request: Request):
    return await _trunk_simple(request, "main", "sip_hauptkonto")


@app.post("/trunk/external")
async def trunk_external(request: Request):
    return await _trunk_simple(request, "external", "sip_externe_adresse")


@app.post("/trunk/register")
async def trunk_register(request: Request):
    return await _trunk_simple(request, "register", "sip_neu_anmelden")


# ---------------------------------------------------------------- Einstellungen
@app.get("/settings")
def settings_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        values = {k: db.get_setting(c, k) for k in S.SETTINGS}
        return render(request, "settings.html", s, spec=S.SETTINGS, values=values, groups=lookups(c)[1])


@app.post("/settings")
async def settings_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        try:
            new = {k: S.as_int(fint(form, k, label), lo, hi, label) for k, (label, lo, hi, _) in S.SETTINGS.items()}
            fb = new["fallback_group"]
            S.need(fb == 0 or c.execute("SELECT 1 FROM groups WHERE id=?", (fb,)).fetchone(),
                   "Mensch-Fallback: Rufgruppe existiert nicht")
        except S.Invalid as e:
            values = {k: fs(form, k, 10) for k in S.SETTINGS}
            return render(request, "settings.html", s, status_code=400, error=str(e), spec=S.SETTINGS, values=values,
                          groups=lookups(c)[1])
        for k, v in new.items():
            db.set_setting(c, k, v)
        publish(c)
        audit(c, request, s["username"], "einstellungen_geaendert", json.dumps(new))
        raise Redirect("/settings?ok=saved")


# ---------------------------------------------------------------- Anrufe
@app.get("/calls")
def calls_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c)
        agents, _, _ = lookups(c)
        tag = request.query_params.get("tag", "")
        tag = tag if S.RE_TAG.fullmatch(tag) else ""
        calls = bridge.call_list(agents)
        all_tags = sorted({t for k in calls for t in k["tags"] + k["sys_tags"]})
        if tag:
            calls = [k for k in calls if tag in k["tags"] or tag in k["sys_tags"]]
        return render(request, "calls.html", s, calls=calls, tag=tag, all_tags=all_tags)


@app.get("/calls/{lid}")
def call_page(request: Request, lid: str):
    with closing(db.connect()) as c:
        s = current(request, c)
        if len(lid) > 30 or not all(ch in "0123456789." for ch in lid):
            raise Redirect("/calls")
        agents, groups, prompts = lookups(c)
        summ, timeline = bridge.call_detail(lid, agents, {})
        if not summ:
            raise Redirect("/calls")
        version = summ.get("flow_version")
        flow = bridge.flow_version(c, version) if version else None
        labels = {}
        if flow:
            labels = {n["id"]: n.get("label", n["id"]) for n in flow["nodes"]}
            labels.update({d["id"]: f'{d["label"]} ({d["number"]})' for d in flow.get("dids", [])})
            summ, timeline = bridge.call_detail(lid, agents, labels)
        graph = None
        if flow and summ["path"]:
            entry = "entry" if summ["entry"] == "default" else summ["entry"]
            graph = flowgraph.layout(flow, groups, prompts, visited=set(summ["path"]) | {entry},
                                     taken=flowgraph.path_edges(summ["path"], entry), lists=list_names(c))
        recs = bridge.recordings(lid)
        for r in recs:
            r["label"] = labels.get(r["node"], r["node"]) if flow else r["node"]
            r["result"] = bridge.rec_result(lid, r["node"])
        return render(request, "call.html", s, call=summ, timeline=timeline, graph=graph, version=version,
                      ai=bridge.ai_call(lid), recordings=recs)


@app.get("/calls/{lid}/rec/{node}.wav")
def call_recording(request: Request, lid: str, node: str):
    with closing(db.connect()) as c:
        s = current(request, c)
        try:
            path = bridge.rec_path(lid, node)
        except S.Invalid:
            return PlainTextResponse("Nicht gefunden", status_code=404)
        if not os.path.isfile(path) or os.path.islink(path):
            return PlainTextResponse("Nicht gefunden", status_code=404)
        # Wer Aufnahmen anhört, steht im Protokoll (nur einmal je Abruf, Range-Anfragen ausgenommen)
        if not request.headers.get("range", "").startswith("bytes=") or request.headers.get("range") == "bytes=0-":
            audit(c, request, s["username"], "aufnahme_angehoert", f"{lid}/{node}")
    return FileResponse(path, media_type="audio/wav")


@app.post("/calls/{lid}/rec/{node}/delete")
async def call_recording_delete(request: Request, lid: str, node: str):
    with closing(db.connect()) as c:
        s, _ = await post_form(request, c, role="admin")
        try:
            bridge.rec_delete(lid, node)
        except S.Invalid:
            raise Redirect("/calls")
        audit(c, request, s["username"], "aufnahme_geloescht", f"{lid}/{node}")
        raise Redirect(f"/calls/{lid}?ok=deleted")


# ---------------------------------------------------------------- Voicemail
@app.get("/voicemail")
def voicemail_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c)
        msgs = bridge.voicemails()
        for m in msgs:
            m["ai"] = bridge.ai_voicemail(m["origtime"], m["msg"])
        return render(request, "voicemail.html", s, messages=msgs)


@app.get("/voicemail/{folder}/{msg}.wav")
def voicemail_audio(request: Request, folder: str, msg: str):
    with closing(db.connect()) as c:
        current(request, c)
    try:
        path = bridge.vm_path(folder, msg, "wav")
    except S.Invalid:
        return PlainTextResponse("Nicht gefunden", status_code=404)
    if not os.path.isfile(path) or os.path.islink(path):
        return PlainTextResponse("Nicht gefunden", status_code=404)
    return FileResponse(path, media_type="audio/wav")


@app.post("/voicemail/delete")
async def voicemail_delete(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c)
        folder, msg = fs(form, "folder", 10), fs(form, "msg", 10)
        try:
            bridge.vm_delete(folder, msg)
        except S.Invalid:
            raise Redirect("/voicemail")
        audit(c, request, s["username"], "voicemail_geloescht", f"{folder}/{msg}")
        raise Redirect("/voicemail?ok=deleted")


# ---------------------------------------------------------------- Benutzer
@app.get("/users")
def users_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        return render(request, "users.html", s, users=c.execute("SELECT * FROM users ORDER BY username").fetchall())


@app.post("/users/add")
async def users_add(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        username, role = fs(form, "username", 32).lower(), fs(form, "role", 10)
        if not S.RE_USERNAME.fullmatch(username) or role not in ("admin", "dispo"):
            raise Redirect("/users?err=name")
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise Redirect("/users?err=name")
        pw = sec.new_password()
        c.execute("INSERT INTO users(username,pw_hash,role,must_change_pw,created) VALUES(?,?,?,1,?)",
                  (username, sec.hash_password(pw), role, time.time()))
        audit(c, request, s["username"], "benutzer_angelegt", f"{username} ({role})")
        return render(request, "secret.html", s, kind="user", username=username, secret=pw)


@app.post("/users/action")
async def users_action(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        uid, action = fs(form, "id", 10), fs(form, "action", 20)
        u = c.execute("SELECT * FROM users WHERE id=?", (int(uid),)).fetchone() if uid.isdigit() else None
        if not u:
            raise Redirect("/users")
        if action == "disable":
            admins = c.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[0]
            if u["id"] == s["user_id"] or (u["role"] == "admin" and admins <= 1):
                raise Redirect("/users?err=inuse")
            c.execute("UPDATE users SET disabled=1 WHERE id=?", (u["id"],))
            sec.kill_user_sessions(c, u["id"])
        elif action == "enable":
            c.execute("UPDATE users SET disabled=0 WHERE id=?", (u["id"],))
        elif action == "reset_mfa":
            c.execute("UPDATE users SET mfa_enabled=0, totp_secret=NULL, totp_last_step=0 WHERE id=?", (u["id"],))
            sec.kill_user_sessions(c, u["id"])
        elif action == "reset_pw":
            pw = sec.new_password()
            c.execute("UPDATE users SET pw_hash=?, must_change_pw=1 WHERE id=?", (sec.hash_password(pw), u["id"]))
            sec.kill_user_sessions(c, u["id"])
            audit(c, request, s["username"], "benutzer_passwort_zurueckgesetzt", u["username"])
            return render(request, "secret.html", s, kind="user", username=u["username"], secret=pw)
        else:
            raise Redirect("/users")
        audit(c, request, s["username"], f"benutzer_{action}", u["username"])
        raise Redirect("/users?ok=saved")


# ---------------------------------------------------------------- Eigenes Konto
@app.get("/account")
def account_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c)
        return render(request, "account.html", s)


@app.post("/account")
async def account_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c)
        old, new, new2 = (form.get(k, "") for k in ("old", "new", "new2"))
        if not all(isinstance(x, str) for x in (old, new, new2)):
            raise Forbidden()
        u = c.execute("SELECT * FROM users WHERE id=?", (s["user_id"],)).fetchone()
        error = None
        if not sec.verify_password(u["pw_hash"], old[:256]):
            error = "Aktuelles Passwort falsch."
        elif new != new2:
            error = "Die neuen Passwörter stimmen nicht überein."
        elif new == old:
            error = "Das neue Passwort muss sich vom alten unterscheiden."
        else:
            error = sec.password_problem(new, u["username"])
        if error:
            audit(c, request, s["username"], "passwort_aenderung_fehlgeschlagen")
            return render(request, "account.html", s, status_code=400, error=error)
        c.execute("UPDATE users SET pw_hash=?, must_change_pw=0 WHERE id=?", (sec.hash_password(new), u["id"]))
        sec.kill_user_sessions(c, u["id"], except_hash=s["token_hash"])
        audit(c, request, s["username"], "passwort_geaendert")
        raise Redirect("/?ok=pw")


# ---------------------------------------------------------------- KI
@app.get("/ai")
def ai_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        vals = {k: db.get_setting(c, k, "") for k in ("ai_vm_enabled", "ai_vm_tags", "ai_vm_instructions", "ai_disclosure")}
        vals["ai_disclosure"] = vals["ai_disclosure"] or S.DEFAULT_DISCLOSURE
        return render(request, "ai.html", s, st=bridge.ai_status(), vals=vals)


@app.post("/ai")
async def ai_save(request: Request):
    with closing(db.connect()) as c:
        s, form = await post_form(request, c, role="admin")
        tags = [t.strip() for t in fs(form, "ai_vm_tags", 600).split(",") if t.strip()]
        disclosure = fs(form, "ai_disclosure", 300)
        instr = form.get("ai_vm_instructions", "")
        instr = instr.strip()[:2000] if isinstance(instr, str) else ""
        old = {k: db.get_setting(c, k, "") for k in ("ai_vm_enabled", "ai_vm_tags", "ai_vm_instructions", "ai_disclosure")}
        new = {"ai_vm_enabled": "1" if form.get("ai_vm_enabled") == "1" else "0", "ai_vm_tags": ",".join(tags),
               "ai_vm_instructions": instr, "ai_disclosure": disclosure}
        for k, v in new.items():
            db.set_setting(c, k, v)
        err = publish(c)  # prüft alles über das gemeinsame Schema
        if err:
            for k, v in old.items():
                db.set_setting(c, k, v)
            vals = dict(new)
            return render(request, "ai.html", s, status_code=400, error=err, st=bridge.ai_status(), vals=vals)
        audit(c, request, s["username"], "ki_einstellungen", json.dumps({k: v for k, v in new.items() if k != "ai_vm_instructions"}))
        raise Redirect("/ai?ok=saved")


# ---------------------------------------------------------------- Protokoll
@app.get("/audit")
def audit_page(request: Request):
    with closing(db.connect()) as c:
        s = current(request, c, role="admin")
        rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 300").fetchall()
        return render(request, "audit.html", s, rows=rows, seclog=bridge.security_log_tail())
