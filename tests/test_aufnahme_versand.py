"""Tests für „Aufnahme: Nachricht → transkribieren und per E-Mail/SMS senden“.

Start (ohne Asterisk, ohne Netz):  python -m unittest discover -s tests
Braucht httpx (ui/requirements.txt); lameenc ist optional (sonst WAV-Anhang).
"""
import asyncio
import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
import wave

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="vp-test-")
for d in ("ai/recjob", "ai/rec", "ai/status", "control/desired", "rec"):
    os.makedirs(os.path.join(TMP, d), exist_ok=True)
os.environ.update(VP_OPT=REPO, VP_AI_DIR=os.path.join(TMP, "ai"), VP_REC_DIR=os.path.join(TMP, "rec"),
                  VP_CONTROL=os.path.join(TMP, "control"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(REPO, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


S = load("vpschema", "ui/app/vpschema.py")
APPLY = load("vpapply", "asterisk/vp-apply.py")
AI = load("vpai", "ai/vpai.py")

RECIPS = [{"id": 1, "name": "Dispo", "kind": "email", "address": "dispo@example.org"},
          {"id": 2, "name": "Handy", "kind": "sms", "address": "01701234567"}]


def rec_node(**kw):
    n = {"id": "n1", "type": "record", "label": "Auftrag", "mode": "message", "prompt": "", "max_seconds": 600,
         "silence": 0, "next": "", "transcribe": True, "notify": [1, 2], "attach": True}
    n.update(kw)
    return n


def config(node):
    return {"version": 1, "recipients": RECIPS, "flow": {"entry": node["id"], "nodes": [node]}}


def wav(seconds=2.0):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x10\x00" * int(8000 * seconds))
    return buf.getvalue()


class Schema(unittest.TestCase):
    def test_gueltig(self):
        cfg = S.validate_config(config(rec_node()))
        n = cfg["flow"]["nodes"][0]
        self.assertEqual((n["transcribe"], n["notify"], n["attach"]), (True, [1, 2], True))
        self.assertEqual(len(cfg["recipients"]), 2)

    def test_alte_knoten_ohne_felder(self):
        n = rec_node()
        for k in ("transcribe", "notify", "attach"):
            del n[k]
        self.assertEqual(S.validate_config(config(n))["flow"]["nodes"][0]["notify"], [])

    def test_unbekannter_empfaenger(self):
        with self.assertRaises(S.Invalid):
            S.validate_config(config(rec_node(notify=[3])))

    def test_versand_nur_mit_transkript_und_nachricht(self):
        with self.assertRaises(S.Invalid):
            S.validate_config(config(rec_node(transcribe=False)))
        with self.assertRaises(S.Invalid):
            S.validate_config(config(rec_node(mode="call", prompt="", notify=[], transcribe=True)))

    def test_empfaenger_typen(self):
        with self.assertRaises(S.Invalid):  # Zahl als String
            S.validate_config(config(rec_node(notify=["1"])))
        with self.assertRaises(S.Invalid):
            S.validate_config(config(rec_node(notify=[1] * 11)))

    def test_adressen(self):
        ok = ["dispo@example.org", "a.b+c@sub.firma-x.de"]
        bad = ["dispo@example", "a@b@c.de", "x@-a.de", "a..b@c.de", "a@b.de\r\nBcc: x@y.de",
               '"a"@b.de', "a@[127.0.0.1]", "a b@c.de", ""]
        for a in ok:
            self.assertEqual(S.normalize_recipient("email", a), a, a)
        for a in bad:
            self.assertIsNone(S.normalize_recipient("email", a), repr(a))
        self.assertEqual(S.normalize_recipient("sms", "+49 170 123-4567"), "01701234567")
        self.assertIsNone(S.normalize_recipient("sms", "09001234567"))  # Sonderrufnummer
        self.assertIsNone(S.normalize_recipient("sms", "+43 660 1234567"))  # Ausland
        with self.assertRaises(S.Invalid):  # Zeilenumbruch in config.json (Header-Injection)
            S.validate_config({"recipients": [{"id": 1, "name": "X", "kind": "email", "address": "a@b.de\n"}]})
        with self.assertRaises(S.Invalid):  # nicht normalisierte Adresse in config.json
            S.validate_config({"recipients": [{"id": 1, "name": "X", "kind": "sms", "address": "+491701234567"}]})


class Dialplan(unittest.TestCase):
    def test_auftrag_vor_record(self):
        cfg = S.validate_config(config(rec_node()))
        text = APPLY.render_flow(cfg["flow"])
        job = [l for l in text.splitlines() if "recjob" in l]
        self.assertEqual(len(job), 1)
        self.assertIn("${VP_AI_DIR}/recjob/${CHANNEL(linkedid)}-n1)=v1|n1|${CHANNEL(linkedid)}|", job[0])
        self.assertTrue(job[0].endswith("|${EPOCH}|1.2|1)"))
        self.assertLess(text.index("recjob"), text.index("Record("))

    def test_ohne_transkript_kein_auftrag(self):
        cfg = S.validate_config(config(rec_node(transcribe=False, notify=[])))
        self.assertNotIn("recjob", APPLY.render_flow(cfg["flow"]))


class FakeAI:
    def __init__(self, fail_stt=False):
        self.ep = {"STT": {}, "CHAT": {}}
        self.fail_stt = fail_stt

    async def stt(self, data, maxlen=2000, timeout=None):
        if self.fail_stt:
            raise RuntimeError("STT weg")
        return "Auftrag 4711, Panne auf der A2, Kennzeichen BS-AB 123."

    async def chat(self, messages, max_tokens=400):
        return {"summary": "Panne A2", "fields": {"kennzeichen": "BS-AB 123", "evil": "x"}}


class FakeNotifier(AI.Notifier):
    def __init__(self, sms_status=200):
        os.environ.update(NOTIFY_SMTP_HOST="smtp.example.org", NOTIFY_MAIL_FROM="hotline@example.org",
                          NOTIFY_SMS_URL="https://sms.example.org/send", NOTIFY_SMS_HEADER="X-Api-Key: geheim",
                          NOTIFY_SMS_EXTRA='{"from": "Hotline"}')
        super().__init__()
        self.mails, self.sms_req = [], []

        def handler(req):
            self.sms_req.append(req)
            return AI.httpx.Response(sms_status)
        self.client = AI.httpx.AsyncClient(transport=AI.httpx.MockTransport(handler))

    def _mail(self, to, subject, body, attachment):
        self.mails.append((to, subject, body, attachment))


class Worker(unittest.TestCase):
    lid = "1764400000.17"

    def setUp(self):
        for d in ("ai/recjob", "ai/rec", "rec"):
            for f in os.listdir(os.path.join(TMP, d)):
                os.remove(os.path.join(TMP, d, f))
        with open(os.path.join(TMP, "control/desired/config.json"), "w") as f:
            json.dump(config(rec_node()), f)
        AI._cfg["mtime"] = None
        self.job = os.path.join(TMP, "ai/recjob", f"{self.lid}-n1")
        self.wavp = os.path.join(TMP, "rec", f"{self.lid}-n1.wav")
        self.out = os.path.join(TMP, "ai/rec", f"{self.lid}-n1.json")

    def make(self, content=None, age=60):
        with open(self.job, "w") as f:
            f.write(content or f"v1|n1|{self.lid}|+4915112345678|1764400000|1.2|1")
        with open(self.wavp, "wb") as f:
            f.write(wav())
        old = time.time() - age
        os.utime(self.wavp, (old, old))

    def run_once(self, ai, nt):
        asyncio.run(AI.rec_process(ai, nt, self.job, self.lid, "n1"))
        with open(self.out) as f:
            return json.load(f)

    def test_versand_email_und_sms(self):
        self.make()
        nt = FakeNotifier()
        res = self.run_once(FakeAI(), nt)
        self.assertFalse(os.path.exists(self.job), "Auftrag erledigt")
        self.assertEqual(res["summary"], "Panne A2")
        self.assertEqual(res["fields"], {"kennzeichen": "BS-AB 123"})
        self.assertTrue(all(x["ok"] for x in res["sent"]))
        to, subject, body, att = nt.mails[0]
        self.assertEqual(to, "dispo@example.org")
        self.assertIn("+4915112345678", subject)
        self.assertEqual(subject.count("Nachricht"), 1)
        self.assertIn("(Auftrag)", subject)
        self.assertIn("Transkript:", body)
        self.assertIn(att[2], ("mpeg", "wav"))
        req = nt.sms_req[0]
        self.assertEqual(req.headers["x-api-key"], "geheim")
        sent = json.loads(req.content)
        self.assertEqual((sent["to"], sent["from"]), ("+491701234567", "Hotline"))
        self.assertLessEqual(len(sent["text"]), 480)

    def test_betreff_ohne_doppeltes_wort(self):
        _, subject, _ = AI._rec_texts({"start": 1764400000, "caller": "+49151", "lid": self.lid, "summary": "x"},
                                      "Nachricht", "")
        self.assertTrue(subject.startswith("Nachricht von +49151, "))
        self.assertEqual(subject.count("Nachricht"), 1)

    def test_leere_aufnahme_nicht_senden(self):
        self.make()
        with open(self.wavp, "wb") as f:
            f.write(wav(0.5))
        old = time.time() - 60
        os.utime(self.wavp, (old, old))
        nt = FakeNotifier()
        res = self.run_once(FakeAI(), nt)
        self.assertEqual((nt.mails, nt.sms_req), ([], []))
        self.assertTrue(all(x["final"] and not x["ok"] for x in res["sent"]))
        self.assertFalse(os.path.exists(self.job))

    def test_laeuft_noch(self):
        self.make(age=1)
        asyncio.run(AI.rec_process(FakeAI(), FakeNotifier(), self.job, self.lid, "n1"))
        self.assertTrue(os.path.exists(self.job))
        self.assertFalse(os.path.exists(self.out))

    def test_sms_fehler_wird_wiederholt(self):
        self.make()
        nt = FakeNotifier(sms_status=503)
        res = self.run_once(FakeAI(), nt)
        sms = next(x for x in res["sent"] if x["kind"] == "sms")
        self.assertFalse(sms["ok"] or sms["final"])
        self.assertIn("503", sms["error"])
        self.assertTrue(os.path.exists(self.job), "Auftrag bleibt für den nächsten Versuch")
        self.assertEqual(len(nt.mails), 1)
        nt.sms_req.clear()
        self.run_once(FakeAI(), nt)  # Backoff: noch kein neuer Versuch, keine doppelte Mail
        self.assertEqual((len(nt.sms_req), len(nt.mails)), (0, 1))

    def test_ohne_transkript_trotzdem_senden(self):
        self.make()
        nt = FakeNotifier()
        ai = FakeAI(fail_stt=True)
        res = self.run_once(ai, nt)
        self.assertEqual(res["stt_tries"], 1)
        self.assertEqual(nt.mails, [])
        for _ in range(2):
            res["next_try"] = 0
            with open(self.out, "w") as f:
                json.dump(res, f)
            res = self.run_once(ai, nt)
        self.assertEqual(res["transcript"], "")
        self.assertIn("keine Transkription", nt.mails[0][2])

    def test_manipulierter_auftrag(self):
        self.make(content=f"v1|n1|{self.lid}|+49151;Bcc|1764400000|1.2|1")
        asyncio.run(AI.rec_process(FakeAI(), FakeNotifier(), self.job, self.lid, "n1"))
        self.assertFalse(os.path.exists(self.job))
        self.assertFalse(os.path.exists(self.out))

    def test_empfaenger_geloescht(self):
        self.make()
        cfg = config(rec_node(notify=[1]))
        cfg["recipients"] = RECIPS[:1]
        with open(os.path.join(TMP, "control/desired/config.json"), "w") as f:
            json.dump(cfg, f)
        AI._cfg["mtime"] = None
        res = self.run_once(FakeAI(), FakeNotifier())
        gone = next(x for x in res["sent"] if x["rid"] == 2)
        self.assertTrue(gone["final"] and not gone["ok"])
        self.assertFalse(os.path.exists(self.job))


class NotifierConfig(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)

    def test_ohne_tls_nur_im_lan(self):
        os.environ.update(NOTIFY_SMTP_HOST="smtp.example.org", NOTIFY_SMTP_TLS="none", NOTIFY_MAIL_FROM="a@b.de")
        self.assertIsNone(AI.Notifier().smtp)
        os.environ["NOTIFY_SMTP_HOST"] = "192.168.1.5"
        self.assertEqual(AI.Notifier().smtp["tls"], "none")

    def test_webhook_http_nur_im_lan(self):
        for k in [k for k in os.environ if k.startswith("NOTIFY_")]:
            del os.environ[k]
        os.environ["NOTIFY_SMS_URL"] = "http://sms.example.org/x"
        self.assertIsNone(AI.Notifier().sms)
        os.environ["NOTIFY_SMS_URL"] = "http://192.168.1.9:8123/api/webhook/abc"
        self.assertIsNotNone(AI.Notifier().sms)

    def test_header_ohne_zeilenumbruch(self):
        os.environ.update(NOTIFY_SMS_URL="https://sms.example.org/x", NOTIFY_SMS_HEADER="X-Key: a\r\nX-Evil: 1")
        self.assertIsNone(AI.Notifier().sms)


if __name__ == "__main__":
    unittest.main()
