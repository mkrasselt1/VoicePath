"""Tests für die SIP-Konten (Trunk und Einzelkonto, mehrere Konten) in UI und Apply-Dienst.

Start (ohne Asterisk, ohne Netz):  python -m unittest discover -s tests
Braucht die Pakete aus ui/requirements.txt (FastAPI-Testclient über httpx).
"""
import importlib.util
import json
import os
import stat
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="vp-trunk-")
for d in ("control/desired", "control/status", "control/trunk", "control/prompts", "trunk", "out", "ui"):
    os.makedirs(os.path.join(TMP, d), exist_ok=True)
ENV = dict(VP_OPT=REPO, VP_CONTROL=os.path.join(TMP, "control"), VP_TRUNK_DIR=os.path.join(TMP, "trunk"),
           VP_ASTERISK_OUT=os.path.join(TMP, "out"), VP_DB=os.path.join(TMP, "ui", "ui.db"),
           LAN_NET="192.168.1.0/24", VM_PIN="12345678", UI_HOSTS="testserver")
os.environ.update(ENV)
for k in ("SIP_REGISTRAR", "SIP_USER", "SIP_PASSWORD", "OWN_NUMBER", "PROVIDER_NETS", "EXTERNAL_ADDRESS"):
    os.environ.pop(k, None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = load("vpschema_trunk", "ui/app/vpschema.py")
APPLY = load("vpapply_trunk", "asterisk/vp-apply.py")
RX = []
RX_OUT = {}


def fake_rx(cmd):
    RX.append(cmd)
    return RX_OUT.get(cmd, "")


APPLY.rx = fake_rx

TELEKOM = {"id": 1, "name": "Telekom Zentrale", "mode": "account", "registrar": "tel.t-online.de",
           "user": "+4930111111", "auth_user": "max@t-online.de", "password": "Geh$im!123",
           "own_number": "+4930111111", "provider_nets": []}
TRUNK = {"id": 2, "name": "Sipgate Trunk", "mode": "trunk", "registrar": "sipconnect.sipgate.de",
         "proxy": "proxy.example.de", "user": "1234567t0", "password": "abcdefgh",
         "own_number": "+4930222220", "provider_nets": "217.10.64.0/20, 212.9.44.0/24"}


def clean():
    for p in (APPLY.TRUNK_STORE, APPLY.TRUNK_AUTO, APPLY.TRUNK_INBOX, APPLY.TRUNK_STATUS):
        if os.path.lexists(p):
            os.remove(p)
    APPLY.TRUNK_STATE.update(auto_nets={}, applied=None, source="none")
    RX.clear()
    RX_OUT.clear()


def send(req):
    with open(APPLY.TRUNK_INBOX, "w") as f:
        json.dump(req, f)
    APPLY.process_trunk_request()
    return APPLY.TRUNK_STATE["applied"]


class Schema(unittest.TestCase):
    def test_einzelkonto_und_trunk(self):
        t = S.validate_trunks({"accounts": [TELEKOM, TRUNK], "main": 2})
        self.assertEqual(t["accounts"][0]["auth_user"], "max@t-online.de")
        self.assertEqual(t["accounts"][1]["provider_nets"], ["217.10.64.0/20", "212.9.44.0/24"])

    def test_injection_und_formate(self):
        for field, bad in [("password", "abc;def12"), ("password", "abc\\def12"), ("password", "abc def12"),
                           ("password", "abcdefg\nx"), ("registrar", "a.de\n[x]"), ("user", "u;x"),
                           ("auth_user", "a b@x.de"), ("own_number", "030123456"), ("provider_nets", "0.0.0.0/0"),
                           ("provider_nets", "1.2.3.4/32\nx"), ("name", "a;b"), ("mode", ["trunk"]), ("id", "1")]:
            with self.assertRaises(S.Invalid, msg=f"{field}={bad!r}"):
                S.validate_account(dict(TELEKOM, **{field: bad}))

    def test_doppelte_nummer_und_hauptkonto(self):
        with self.assertRaises(S.Invalid):
            S.validate_trunks({"accounts": [TELEKOM, dict(TRUNK, own_number=TELEKOM["own_number"])], "main": 1})
        with self.assertRaises(S.Invalid):
            S.validate_trunks({"accounts": [TELEKOM, dict(TELEKOM, id=3, own_number="+4930999999")], "main": 1})
        with self.assertRaises(S.Invalid):
            S.validate_trunks({"accounts": [TELEKOM], "main": 5})
        self.assertEqual(S.validate_trunks({})["main"], 0)


class Render(unittest.TestCase):
    def setUp(self):
        clean()

    def test_zwei_konten(self):
        t = S.validate_trunks({"accounts": [TELEKOM, TRUNK], "main": 1})
        conf = APPLY.render_trunk(t, ["192.168.1.0/24"], {1: ["80.156.1.1/32"]})
        self.assertIn("[sip1-reg]", conf)
        self.assertIn("[sip2-reg]", conf)
        self.assertIn("username=max@t-online.de", conf)
        self.assertIn("client_uri=sip:+4930111111@tel.t-online.de", conf)
        # Einzelkonto: SIP-ID im From und feste Eingangsnummer, beim Trunk nicht
        sip1 = conf.split("; ---- Konto 1")[1].split("; ---- Konto 2")[0]
        sip2 = conf.split("; ---- Konto 2")[1]
        self.assertIn("from_user=+4930111111", sip1)
        self.assertIn("set_var=VP_ACC_DID=+4930111111", sip1)
        self.assertNotIn("from_user", sip2)
        self.assertNotIn("VP_ACC_DID", sip2)
        self.assertIn("outbound_proxy=sip:proxy.example.de\\;lr", sip2)
        # ACL: LAN, automatische Adresse des Einzelkontos, feste Netze des Trunks
        acl = conf.split("[acl-sip]")[1].split("[transport-udp]")[0]
        for n in ("192.168.1.0/24", "80.156.1.1/32", "217.10.64.0/20", "212.9.44.0/24"):
            self.assertIn(f"permit={n}", acl)

    def test_globals(self):
        t = S.validate_trunks({"accounts": [TELEKOM, TRUNK], "main": 2})
        g = APPLY.render_env_globals(t)
        self.assertIn("TRUNK=sip2\n", g)
        self.assertIn("OWN_NUMBER=+4930222220\n", g)
        self.assertIn("VP_EP_4930111111=sip1\n", g)
        self.assertIn("VP_EPNUM_sip1=+4930111111\n", g)
        self.assertIn("VP_EPDOM_sip2=sipconnect.sipgate.de\n", g)

    def test_ohne_konto(self):
        t = S.validate_trunks({})
        self.assertNotIn("type=registration", APPLY.render_trunk(t, ["192.168.1.0/24"]))
        self.assertIn("TRUNK=none", APPLY.render_env_globals(t))

    def test_startwerte_aus_env(self):
        os.environ.update(SIP_REGISTRAR="sip.anbieter.example", SIP_USER="12345678", SIP_PASSWORD="Platzhalter123",
                          OWN_NUMBER="+4930123456", PROVIDER_NETS="203.0.113.0/24")
        try:
            t = APPLY.load_trunks()
        finally:
            for k in ("SIP_REGISTRAR", "SIP_USER", "SIP_PASSWORD", "OWN_NUMBER", "PROVIDER_NETS"):
                os.environ.pop(k)
        self.assertEqual(APPLY.TRUNK_STATE["source"], "env")
        self.assertEqual(t["main"], 1)
        self.assertEqual(t["accounts"][0]["mode"], "trunk")

    def test_anruf_nach_draussen_waehlt_konto(self):
        flow = S.validate_flow({"entry": "n1", "dids": [], "nodes": [
            {"id": "n1", "type": "dial_out", "label": "Raus", "destination": 1, "cli": "own", "ring_time": 30, "next": "",
             "callee": "", "x": 0, "y": 0}]}, set(), set(), {1})
        fc = APPLY.render_flow(flow)
        self.assertIn("Gosub(vp-out-ep,s,1(own))", fc)
        self.assertIn("@${VP_OUT_EP}", fc)
        self.assertIn("vp-out-pre^s^1(own^${VP_OUT_EP})", fc)


class Auftrag(unittest.TestCase):
    def setUp(self):
        clean()

    def store(self):
        with open(APPLY.TRUNK_STORE) as f:
            return json.load(f)

    def test_anlegen_passwort_behalten_hauptkonto(self):
        res = send({"id": "0123456789abcdef", "action": "save", "account": TELEKOM})
        self.assertTrue(res["ok"], res)
        self.assertFalse(os.path.lexists(APPLY.TRUNK_INBOX))
        self.assertEqual(stat.S_IMODE(os.stat(APPLY.TRUNK_STORE).st_mode), 0o600)
        self.assertEqual(self.store()["main"], 1)
        self.assertIn("module reload res_pjsip.so", RX)
        # zweites Konto, dann erstes ohne Passwort ändern: altes Passwort bleibt
        self.assertTrue(send({"action": "save", "account": S.validate_account(TRUNK)})["ok"])
        self.assertTrue(send({"action": "save", "account": dict(TELEKOM, name="Telekom neu", password="")})["ok"])
        st = self.store()
        self.assertEqual(st["accounts"][0]["password"], TELEKOM["password"])
        self.assertEqual(st["accounts"][0]["name"], "Telekom neu")
        # Hauptkonto nicht löschbar, solange es andere gibt
        self.assertFalse(send({"action": "delete", "account_id": 1})["ok"])
        self.assertTrue(send({"action": "main", "account_id": 2})["ok"])
        self.assertTrue(send({"action": "delete", "account_id": 1})["ok"])
        self.assertEqual([a["id"] for a in self.store()["accounts"]], [2])

    def test_neues_konto_ohne_passwort(self):
        res = send({"action": "save", "account": dict(TELEKOM, password="")})
        self.assertFalse(res["ok"])
        self.assertFalse(os.path.lexists(APPLY.TRUNK_STORE))

    def test_ungueltig_und_symlink(self):
        self.assertFalse(send({"action": "rm -rf"})["ok"])
        self.assertFalse(send({"action": "save", "account": dict(TELEKOM, password="a;b123456")})["ok"])
        secret = os.path.join(TMP, "geheim.json")
        with open(secret, "w") as f:
            json.dump({"action": "save", "account": TELEKOM}, f)
        os.symlink(secret, APPLY.TRUNK_INBOX)
        APPLY.process_trunk_request()
        self.assertFalse(APPLY.TRUNK_STATE["applied"]["ok"])
        self.assertFalse(os.path.lexists(APPLY.TRUNK_INBOX))
        self.assertFalse(os.path.lexists(APPLY.TRUNK_STORE))

    def test_externe_adresse_startet_neu(self):
        send({"action": "save", "account": TELEKOM})
        RX.clear()
        self.assertEqual(send({"action": "external", "external_address": "voip.example.de"})["reload"], "restart")
        self.assertIn("core restart when convenient", RX)

    def test_status_ohne_passwort(self):
        send({"action": "save", "account": TELEKOM})
        send({"action": "save", "account": S.validate_account(TRUNK)})
        APPLY.write_trunk_status({"sip1": "Registered", "sip2": "Rejected"})
        with open(APPLY.TRUNK_STATUS) as f:
            raw = f.read()
        self.assertNotIn(TELEKOM["password"], raw)
        self.assertNotIn(TRUNK["password"], raw)
        st = json.loads(raw)
        self.assertEqual([a["reg_state"] for a in st["accounts"]], ["Registered", "Rejected"])
        self.assertTrue(st["accounts"][0]["password_set"])

    def test_registrierungen_lesen(self):
        line = " sip1-reg/sip:tel.t-online.de                 sip1-auth          Registered        (exp. 245s)"
        m = APPLY.RE_REG_LINE.search(line)
        self.assertEqual(m.groups(), ("sip1", "Registered"))

    def test_automatische_netze(self):
        send({"action": "save", "account": TELEKOM})
        RX_OUT["pjsip show identify sip1"] = ("Identify:  sip1/sip1\n      Match: 217.0.1.2/32\n"
                                              "      Match: 217.0.1.3/255.255.255.255\n      Match: 0.0.0.0/32\n")
        APPLY.refresh_auto_nets(APPLY.load_trunks())
        self.assertEqual(APPLY.TRUNK_STATE["auto_nets"], {1: ["217.0.1.2/32", "217.0.1.3/32"]})
        with open(os.path.join(APPLY.OUT, "trunk.conf")) as f:
            conf = f.read()
        self.assertIn("permit=217.0.1.2/32", conf)
        self.assertNotIn("permit=0.0.0.0", conf)
        self.assertEqual(APPLY.load_auto_nets(), {1: ["217.0.1.2/32", "217.0.1.3/32"]})


try:
    sys.path.insert(0, os.path.join(REPO, "ui"))
    from fastapi.testclient import TestClient
    from app import bridge, db, main
    from app import security as sec
except ImportError:  # UI-Pakete fehlen
    main = None


@unittest.skipIf(main is None, "UI-Pakete nicht installiert")
class Oberflaeche(unittest.TestCase):
    PW = "Admin-Passwort-123"

    @classmethod
    def setUpClass(cls):
        db.init()
        with db.connect() as c:
            c.execute("INSERT INTO users(username,pw_hash,role,mfa_enabled,must_change_pw,created) "
                      "VALUES('admin',?,'admin',1,0,0)", (sec.hash_password(cls.PW),))
            uid = c.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
            cls.token = sec.create_session(c, uid, "testclient", mfa_ok=True)
            cls.csrf = c.execute("SELECT csrf FROM sessions").fetchone()[0]

    def setUp(self):
        clean()
        self.client = TestClient(main.app, base_url="https://testserver")
        self.client.cookies.set(sec.COOKIE, self.token)

    def post(self, url, data):
        return self.client.post(url, data=dict(data, csrf=self.csrf), headers={"Origin": "https://testserver"},
                                follow_redirects=False)

    def form(self, **kw):
        d = {k: TELEKOM[k] for k in ("name", "mode", "registrar", "user", "auth_user", "own_number")}
        d.update(password=TELEKOM["password"], confirm=self.PW, provider_nets="")
        d.update(kw)
        return d

    def test_seite(self):
        r = self.client.get("/trunk?edit=new")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Neues SIP-Konto", r.text)

    def test_falsches_bestaetigungspasswort(self):
        r = self.post("/trunk/save", self.form(confirm="falsch"))
        self.assertEqual(r.status_code, 403)
        self.assertFalse(os.path.lexists(bridge.TRUNK_INBOX))
        self.assertNotIn(TELEKOM["password"], r.text)  # Passwort kommt nicht zurück

    def test_speichern_legt_auftrag_ab(self):
        r = self.post("/trunk/save", self.form())
        self.assertEqual(r.status_code, 303, r.text[:500])
        mode = stat.S_IMODE(os.stat(bridge.TRUNK_INBOX).st_mode)
        self.assertEqual(mode, 0o604)
        with open(bridge.TRUNK_INBOX) as f:
            req = json.load(f)
        self.assertEqual((req["action"], req["account"]["id"]), ("save", 1))
        # zweiter Auftrag, solange der erste noch liegt: abgelehnt statt überschrieben
        r = self.post("/trunk/save", self.form(name="Zweites", own_number="+4930999999", user="x2"))
        self.assertEqual(r.status_code, 400)
        # Apply übernimmt, Status geht ohne Passwort an die Seite
        APPLY.process_trunk_request()
        APPLY.write_trunk_status({"sip1": "Registered"})
        r = self.client.get("/trunk?edit=1")
        self.assertIn("angemeldet", r.text)
        self.assertIn("gespeichert, leer lassen", r.text)
        self.assertNotIn(TELEKOM["password"], r.text)
        with db.connect() as c:
            details = " ".join(r[0] for r in c.execute("SELECT detail FROM audit"))
        self.assertNotIn(TELEKOM["password"], details)

    def test_ohne_csrf(self):
        r = self.client.post("/trunk/save", data=self.form(), headers={"Origin": "https://testserver"})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
