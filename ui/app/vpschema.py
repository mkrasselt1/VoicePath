"""
VoicePath – gemeinsames Datenschema (nur Standardbibliothek).

Wird von der Web-UI UND vom Apply-Dienst im Asterisk-Teil benutzt. Alles,
was später in die Asterisk-Konfiguration gelangt, muss hier streng geprüft
werden. Prüfungen immer mit fullmatch (ein "$" ließe ein Zeilenende durch).
"""
import ipaddress
import re


class Invalid(ValueError):
    pass


def need(cond, msg):
    if not cond:
        raise Invalid(msg)


RE_EXT = re.compile(r"2[0-9][0-9]")
RE_MOBILE = re.compile(r"0[0-9]{6,16}")
RE_NAME = re.compile(r"[A-Za-z0-9ÄÖÜäöüß][A-Za-z0-9ÄÖÜäöüß .\-]{0,39}")
RE_LABEL = re.compile(r"[^\x00-\x1f\x7f]{1,60}")
RE_MD5 = re.compile(r"[0-9a-f]{32}")
RE_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
RE_NODE = re.compile(r"n[0-9]{1,6}")
RE_TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
RE_USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")
RE_TAG = re.compile(r"[a-z0-9]{1,24}")
RE_PREFIX = re.compile(r"\+[0-9]{2,15}")
RE_CALLER = re.compile(r"\+[0-9]{6,15}")  # Eintrag einer Rufnummern-Liste (E.164, wie VP_CID_SHOW)
RE_DID = re.compile(r"\+?[0-9]{1,16}")  # angerufene Nummer: +4930123456, 030123456 oder Durchwahl
RE_DID_ID = re.compile(r"e[0-9]{1,3}")
RE_TEXT = re.compile(r"[^\x00-\x08\x0b-\x1f\x7f]{1,4000}")  # Freitext für die KI, nie in Asterisk-Konfiguration
# E-Mail-Empfänger: bewusst enger als RFC 5322 (keine Anführungszeichen, Kommentare, IP-Literale)
RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@(?=.{4,190}\Z)([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}")
RECIPIENT_KINDS = {"email": "E-Mail", "sms": "SMS"}

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_LABELS = {"mon": "Mo", "tue": "Di", "wed": "Mi", "thu": "Do", "fri": "Fr", "sat": "Sa", "sun": "So"}

CONFIRM_PROMPT = "agent-bestaetigen"
DEFAULT_DISCLOSURE = "Hinweis: Sie sprechen mit einem automatischen Sprachassistenten."

SETTINGS = {
    # key: (Beschriftung, min, max, Standard)
    "max_trunk_channels": ("Gebuchte Sprachkanäle beim Anbieter", 1, 200, 10),
    "max_calls_per_caller": ("Max. gleichzeitige Anrufe pro Anrufernummer", 1, 10, 2),
    "max_out_per_phone": ("Max. Außengespräche pro Tischtelefon", 1, 10, 2),
    "confirm_timeout": ("Sekunden für Taste 1 am Handy", 2, 15, 5),
    "allow_international": ("Auslandsgespräche erlauben (0 = nein, 1 = ja)", 0, 1, 0),
    "fallback_group": ("Mensch-Fallback: Rufgruppe (0 = direkt Voicemail)", 0, 999999, 1),
    "fallback_ring_time": ("Mensch-Fallback: Sekunden klingeln, danach Voicemail", 10, 300, 60),
    "max_flow_out": ("Max. gleichzeitige Anrufe nach draußen aus dem Ablauf", 1, 50, 4),
    "rec_retention_days": ("Aufnahmen (Knoten „Aufnahme“) automatisch löschen nach Tagen", 1, 365, 30),
}

NODE_TYPES = {
    "announcement": "Ansage",
    "ringgroup": "Rufgruppe",
    "timecheck": "Zeitsteuerung",
    "menu": "Tastenauswahl",
    "tag": "Tag setzen",
    "condition": "Bedingung",
    "switch": "Weiche (mehrere Ausgänge)",
    "record": "Aufnahme",
    "dial_out": "Anruf nach draußen",
    "connect": "Verbinden",
    "reject": "Ablehnen",
    "ai_say": "Sprachausgabe (TTS)",
    "ai_intake": "KI-Aufnahme",
    "ai_route": "KI-Entscheidung",
    "ai_agent": "KI-Gespräch",
    "voicemail": "Voicemail",
    "hangup": "Auflegen",
}
AI_TYPES = ("ai_say", "ai_intake", "ai_route", "ai_agent")
AI_PORTS = {
    "ai_say": [("done", "weiter")],
    "ai_intake": [("done", "erfasst"), ("human", "will Mensch"), ("fail", "Fehler/Abbruch")],
    "ai_agent": [("done", "beendet"), ("human", "an Mensch"), ("fail", "Fehler/Abbruch")],
}
AI_FALLBACK = {"ai_say": "done", "ai_intake": "fail", "ai_agent": "fail", "ai_route": "unclear"}


def open_to_fallback(node_type, key):
    """Offener Ausgang führt zum Mensch-Fallback statt zum Auflegen?
    Gilt für den Eingang und alle KI-Ausgänge außer "KI-Gespräch beendet"."""
    if node_type == "entry":
        return True
    return node_type in AI_TYPES and node_type != "ai_say" and not (node_type == "ai_agent" and key == "done")


def port_branch(key):
    """Port-Schlüssel -> Ausgangsname, den der KI-Dienst zurückmeldet (nur a-z0-9)."""
    return "c" + key[4:] if key.startswith("cat:") else key

CONDITION_KINDS = {
    "tag": "Anruf hat Tag",
    "caller_prefix": "Anrufernummer beginnt mit",
    "anonymous": "Anrufer ist anonym (Nummer unterdrückt)",
    "caller_list": "Anrufer steht auf Rufnummern-Liste",
    "group_available": "Rufgruppe hat angemeldete Agenten",
}
# Angerufenen-Seite eines Anrufs nach draußen: Diese Knoten laufen beim Angerufenen,
# bevor er mit dem Anrufer verbunden wird (Asterisk: Dial U()).
CALLEE_TYPES = ("announcement", "ai_say", "menu", "timecheck", "condition", "switch", "tag", "record",
                "connect", "reject")
CLI_MODES = {"caller": "Nummer des Anrufers (CLIP no screening)", "own": "Unsere Hauptnummer"}
RECORD_MODES = {
    "call": "Gespräch mit dem Agenten aufzeichnen",
    "message": "Anrufer spricht eine Nachricht, danach weiter im Ablauf",
}

LIMITS = {"dids": 20, "nodes": 200, "agents": 300, "phones": 200, "groups": 50, "rules": 14, "prompts": 200,
          "lists": 50, "list_numbers": 2000, "recipients": 50, "notify": 10}


def as_int(v, lo, hi, what):
    need(type(v) is int and lo <= v <= hi, f"{what}: Zahl zwischen {lo} und {hi} erwartet")
    return v


def as_str(v, rx, what, optional=False):
    if optional and v in ("", None):
        return ""
    need(isinstance(v, str) and rx.fullmatch(v) is not None, f"{what} ungültig")
    return v


# Ziele, die nie automatisch angerufen werden dürfen (Gebührenbetrug):
# Ausland, Premium-/Sonderdienste, Auskunft, Massenverkehr, Einwahl
BLOCKED_PREFIXES = ("00", "0900", "0137", "0138", "0180", "0181", "019", "012", "0700", "0118")


def callable_number(s):
    return RE_MOBILE.fullmatch(s or "") is not None and not s.startswith(BLOCKED_PREFIXES)


def normalize_caller(raw):
    """Anrufernummer für Rufnummern-Listen: '030 123-45' / '0049…' / '+49…' -> '+4930…'.
    Gleiche Regeln wie vp-normalize-cid in extensions.conf. Gibt None zurück, wenn ungültig."""
    s = re.sub(r"[\s/().-]", "", raw or "")
    if s.startswith("00"):
        s = "+" + s[2:]
    elif s.startswith("0"):
        s = "+49" + s[1:]
    return s if RE_CALLER.fullmatch(s) else None


def normalize_mobile(raw):
    """'+49 170 / 123-45' -> '017012345'. Gibt None zurück, wenn ungültig oder gesperrt."""
    s = re.sub(r"[\s/().-]", "", raw or "")
    if s.startswith("+49"):
        s = "0" + s[3:]
    elif s.startswith("0049"):
        s = "0" + s[4:]
    return s if callable_number(s) else None


def normalize_recipient(kind, raw):
    """Adresse eines Empfängers prüfen und vereinheitlichen. None = ungültig."""
    if kind == "email":
        a = (raw or "").strip()
        return a if RE_EMAIL.fullmatch(a) and ".." not in a else None
    if kind == "sms":
        return normalize_mobile(raw)
    return None


def validate_recipient(r, rid):
    name = as_str(r.get("name"), RE_NAME, "Empfänger: Name")
    kind = r.get("kind")
    need(isinstance(kind, str) and kind in RECIPIENT_KINDS, f"{name}: Art ungültig")
    addr = r.get("address")
    need(isinstance(addr, str) and normalize_recipient(kind, addr) == addr,
         f"{name}: {'E-Mail-Adresse' if kind == 'email' else 'Mobilnummer'} ungültig")
    return {"id": rid, "name": name, "kind": kind, "address": addr}


def node_ports(node):
    """Ausgänge eines Knotens: Liste (Schlüssel, Beschriftung, Ziel-ID oder "" = Auflegen)."""
    t = node.get("type")
    g = node.get
    if t in ("announcement", "tag", "record"):
        return [("next", "weiter", g("next", ""))]
    if t == "ringgroup":
        return [("next", "keine Annahme", g("next", ""))]
    if t == "timecheck":
        return [("match", "Zeit passt", g("match", "")), ("nomatch", "sonst", g("nomatch", ""))]
    if t == "condition":
        return [("match", "ja", g("match", "")), ("nomatch", "nein", g("nomatch", ""))]
    if t == "switch":
        out = g("out", {}) or {}
        out = out if isinstance(out, dict) else {}
        rules = [r for r in g("rules", []) or [] if isinstance(r, dict)]
        return [(f"r{i + 1}", (r.get("label") or f"Regel {i + 1}"), out.get(f"r{i + 1}", "")) for i, r in enumerate(rules)] \
            + [("else", "sonst", out.get("else", ""))]
    if t == "dial_out":
        return [("callee", "Angerufener", g("callee", "")), ("next", "nicht verbunden", g("next", ""))]
    if t in AI_TYPES:
        out = g("out", {}) or {}
        if t == "ai_route":
            keys = [(f"cat:{c['key']}", c["key"]) for c in g("categories", []) if isinstance(c, dict) and "key" in c]
            keys.append(("unclear", "unklar/Fehler"))
        else:
            keys = AI_PORTS[t]
        return [(k, label, out.get(k, "") if isinstance(out, dict) else "") for k, label in keys]
    if t == "menu":
        opts = g("options", {}) or {}
        return [(f"opt:{k}", f"Taste {k}", opts[k]) for k in sorted(opts)] + [("default", "keine Eingabe", g("default", ""))]
    return []


def node_targets(node):
    """Ausgehende Kanten: Liste (Ziel-ID oder "", Beschriftung)."""
    return [(tgt, label) for _, label, tgt in node_ports(node)]


def validate_test(n, lbl, groups, lists=frozenset()):
    """Ein Test (Bedingung oder Regel einer Weiche): kind + Parameter + negate."""
    kind = n.get("kind")
    need(isinstance(kind, str) and kind in CONDITION_KINDS, f"{lbl}: Art der Bedingung fehlt")
    need(type(n.get("negate", False)) is bool, f"{lbl}: Umkehrung ungültig")
    out = {"kind": kind, "negate": n.get("negate", False)}
    if kind == "tag":
        out["tag"] = as_str(n.get("tag"), RE_TAG, f"{lbl}: Tag (nur a-z, 0-9)")
    elif kind == "caller_prefix":
        pre = n.get("prefixes", [])
        need(isinstance(pre, list) and 1 <= len(pre) <= 20, f"{lbl}: 1 bis 20 Vorwahlen nötig")
        out["prefixes"] = [as_str(p, RE_PREFIX, f"{lbl}: Vorwahl im Format +49171") for p in pre]
    elif kind == "group_available":
        g = n.get("group")
        need(type(g) is int and g in groups, f"{lbl}: Rufgruppe fehlt oder existiert nicht")
        out["group"] = g
    elif kind == "caller_list":
        li = n.get("list")
        need(type(li) is int and li in lists, f"{lbl}: Rufnummern-Liste fehlt oder existiert nicht")
        out["list"] = li
    return out


def validate_node(n, prompts, groups, dests=frozenset(), lists=frozenset(), recips=frozenset()):
    need(isinstance(n, dict), "Knoten ungültig")
    out = {
        "id": as_str(n.get("id"), RE_NODE, "Knoten-ID"),
        "type": n.get("type"),
        "label": as_str(n.get("label"), RE_LABEL, "Bezeichnung"),
    }
    t = out["type"]
    need(isinstance(t, str) and t in NODE_TYPES, "Unbekannter Knotentyp")
    lbl = out["label"]
    out["x"] = as_int(n.get("x", 0), 0, 20000, f"{lbl}: Position")
    out["y"] = as_int(n.get("y", 0), 0, 20000, f"{lbl}: Position")

    def ref(key):
        return as_str(n.get(key, ""), RE_NODE, f"{lbl}: Ziel", optional=True)

    def prompt(key, optional):
        p = as_str(n.get(key, ""), RE_SLUG, f"{lbl}: Ansage", optional=optional)
        need(p == "" or p in prompts, f"{lbl}: Ansage „{p}“ existiert nicht")
        return p

    if t == "announcement":
        out.update(prompt=prompt("prompt", False), next=ref("next"))
    elif t == "ringgroup":
        g = n.get("group")
        need(type(g) is int and g in groups, f"{lbl}: Rufgruppe fehlt oder existiert nicht")
        out.update(
            group=g,
            ring_time=as_int(n.get("ring_time", 30), 10, 180, f"{lbl}: Klingeldauer"),
            rounds=as_int(n.get("rounds", 1), 1, 10, f"{lbl}: Runden"),
            between_prompt=prompt("between_prompt", True),
            next=ref("next"),
        )
    elif t == "timecheck":
        rules = n.get("rules", [])
        need(isinstance(rules, list) and 1 <= len(rules) <= LIMITS["rules"],
             f"{lbl}: 1 bis {LIMITS['rules']} Zeitregeln nötig")
        clean = []
        for r in rules:
            need(isinstance(r, dict), f"{lbl}: Zeitregel ungültig")
            days = r.get("days")
            need(isinstance(days, list) and days and all(d in DAYS for d in days), f"{lbl}: Wochentage ungültig")
            f = as_str(r.get("from"), RE_TIME, f"{lbl}: Uhrzeit von")
            to = as_str(r.get("to"), RE_TIME, f"{lbl}: Uhrzeit bis")
            need(f != to, f"{lbl}: Von und Bis dürfen nicht gleich sein")
            clean.append({"days": [d for d in DAYS if d in days], "from": f, "to": to})
        out.update(rules=clean, match=ref("match"), nomatch=ref("nomatch"))
    elif t == "menu":
        opts = n.get("options", {})
        need(isinstance(opts, dict) and len(opts) <= 10, f"{lbl}: Tastenbelegung ungültig")
        clean = {}
        for k, v in opts.items():
            need(isinstance(k, str) and len(k) == 1 and k in "0123456789", f"{lbl}: Taste ungültig")
            clean[k] = as_str(v, RE_NODE, f"{lbl}: Ziel für Taste {k}", optional=True)
        out.update(
            prompt=prompt("prompt", False),
            options=clean,
            timeout=as_int(n.get("timeout", 5), 2, 20, f"{lbl}: Wartezeit"),
            tries=as_int(n.get("tries", 2), 1, 5, f"{lbl}: Versuche"),
            default=ref("default"),
        )
    elif t == "tag":
        tags = n.get("tags", [])
        need(isinstance(tags, list) and 1 <= len(tags) <= 5, f"{lbl}: 1 bis 5 Tags nötig")
        out.update(tags=sorted({as_str(x, RE_TAG, f"{lbl}: Tag (nur a-z, 0-9)") for x in tags}), next=ref("next"))
    elif t == "condition":
        out.update(validate_test(n, lbl, groups, lists), match=ref("match"), nomatch=ref("nomatch"))
    elif t == "switch":
        rules = n.get("rules", [])
        need(isinstance(rules, list) and 1 <= len(rules) <= 12, f"{lbl}: 1 bis 12 Regeln nötig")
        clean = []
        for i, r in enumerate(rules):
            need(isinstance(r, dict), f"{lbl}: Regel ungültig")
            rl = as_str(r.get("label") or f"Regel {i + 1}", RE_LABEL, f"{lbl}: Name der Regel")
            need(len(rl) <= 30, f"{lbl}: Name der Regel zu lang")
            clean.append({"label": rl, **validate_test(r, f"{lbl}/{rl}", groups, lists)})
        o = n.get("out", {})
        need(isinstance(o, dict), f"{lbl}: Ausgänge ungültig")
        keys = [f"r{i + 1}" for i in range(len(clean))] + ["else"]
        need(set(o) <= set(keys), f"{lbl}: unbekannter Ausgang")
        out.update(rules=clean, out={k: as_str(o.get(k, ""), RE_NODE, f"{lbl}: Ziel", optional=True) for k in keys})
    elif t == "dial_out":
        d = n.get("destination")
        need(type(d) is int and d in dests, f"{lbl}: Ziel nach draußen fehlt oder existiert nicht")
        cli = n.get("cli", "caller")
        need(isinstance(cli, str) and (cli in CLI_MODES or (cli.startswith("did:") and RE_DID_ID.fullmatch(cli[4:]) is not None)),
             f"{lbl}: gesendete Rufnummer ungültig")
        out.update(destination=d, cli=cli, callee=ref("callee"), next=ref("next"),
                   ring_time=as_int(n.get("ring_time", 30), 10, 120, f"{lbl}: Klingeldauer"))
    elif t in ("connect", "reject"):
        pass
    elif t == "record":
        mode = n.get("mode")
        need(isinstance(mode, str) and mode in RECORD_MODES, f"{lbl}: Art der Aufnahme fehlt")
        # Beim Gesprächsmitschnitt ist ein Hinweis Pflicht (Einwilligung, § 201 StGB).
        # Eine Nachricht darf ohne Ansage starten (automatische Anrufe reden sofort los).
        out.update(mode=mode, prompt=prompt("prompt", mode == "message"), next=ref("next"),
                   max_seconds=as_int(n.get("max_seconds", 60), 5, 600, f"{lbl}: Höchstdauer"),
                   silence=as_int(n.get("silence", 3), 0, 30, f"{lbl}: Stille bis Ende"))
        # Nachricht nach dem Anruf transkribieren und an feste Empfänger schicken (nur bekannte IDs,
        # Adressen stehen ausschließlich in der Empfängerliste).
        transcribe, notify, attach = n.get("transcribe", False), n.get("notify", []), n.get("attach", True)
        need(type(transcribe) is bool and type(attach) is bool, f"{lbl}: Transkription ungültig")
        need(isinstance(notify, list) and len(notify) <= LIMITS["notify"], f"{lbl}: höchstens {LIMITS['notify']} Empfänger")
        need(all(type(r) is int and r in recips for r in notify), f"{lbl}: Empfänger existiert nicht")
        need(not notify or (mode == "message" and transcribe), f"{lbl}: Versand nur bei transkribierter Nachricht")
        need(not transcribe or mode == "message", f"{lbl}: Transkription nur bei Nachricht")
        out.update(transcribe=transcribe, notify=sorted(set(notify)), attach=attach)
    elif t in AI_TYPES:
        def text(key, what, maxlen):
            v = as_str(n.get(key), RE_TEXT, f"{lbl}: {what}")
            need(len(v) <= maxlen, f"{lbl}: {what} zu lang (max. {maxlen} Zeichen)")
            return v

        def keyed(key, what, lo, hi, textkey):
            items = n.get(key, [])
            need(isinstance(items, list) and lo <= len(items) <= hi, f"{lbl}: {lo} bis {hi} {what} nötig")
            res, seen = [], set()
            for it in items:
                need(isinstance(it, dict), f"{lbl}: {what} ungültig")
                k = as_str(it.get("key"), RE_TAG, f"{lbl}: Kurzname (nur a-z, 0-9)")
                need(k not in seen, f"{lbl}: Kurzname {k} doppelt")
                seen.add(k)
                d = as_str(it.get(textkey), RE_TEXT, f"{lbl}: Beschreibung zu {k}")
                need(len(d) <= 300, f"{lbl}: Beschreibung zu {k} zu lang")
                res.append({"key": k, textkey: d})
            return res

        tags = n.get("tags", [])
        need(isinstance(tags, list) and len(tags) <= 10, f"{lbl}: höchstens 10 erlaubte Tags")
        out["tags"] = sorted({as_str(x, RE_TAG, f"{lbl}: Tag (nur a-z, 0-9)") for x in tags})
        if t == "ai_say":
            # Fester Text, keine KI-Entscheidung: kein KI-Hinweis nötig, keine Tags
            out.update(text=text("text", "Text", 600), tags=[])
        elif t == "ai_intake":
            out.update(intro=text("intro", "Begrüßung", 600), fields=keyed("fields", "Felder", 1, 10, "question"),
                       max_turns=as_int(n.get("max_turns", 10), 2, 20, f"{lbl}: Gesprächsrunden"))
        elif t == "ai_route":
            out.update(question=text("question", "Frage", 600),
                       categories=keyed("categories", "Kategorien", 2, 8, "description"))
        else:
            out.update(intro=text("intro", "Begrüßung", 600), instructions=text("instructions", "Anweisungen", 4000),
                       max_turns=as_int(n.get("max_turns", 12), 2, 30, f"{lbl}: Gesprächsrunden"),
                       max_seconds=as_int(n.get("max_seconds", 300), 30, 900, f"{lbl}: Höchstdauer"))
        raw_out = n.get("out", {})
        need(isinstance(raw_out, dict), f"{lbl}: Ausgänge ungültig")
        out["out"] = {k: as_str(raw_out.get(k, ""), RE_NODE, f"{lbl}: Ziel", optional=True)
                      for k, _, _ in node_ports({**out, "out": {}})}
    elif t == "voicemail":
        out.update(prompt=prompt("prompt", True))
    return out


def did_canonical(num):
    """030123456 / 004930123456 -> +4930123456. Kurze Durchwahlen bleiben, wie sie sind."""
    if num.startswith("00"):
        return "+" + num[2:]
    if re.fullmatch(r"0[1-9][0-9]{4,}", num):
        return "+49" + num[1:]
    return num


def did_variants(num):
    """Alle Schreibweisen, in denen der Anbieter die angerufene Nummer schicken könnte.
    Die erste ist die Hauptschreibweise (Extension im Dialplan)."""
    c = did_canonical(num)
    if c.startswith("+49"):
        return [c, c[1:], "00" + c[1:], "0" + c[3:]]
    if c.startswith("+"):
        return [c, c[1:], "00" + c[1:]]
    return [c]


def validate_dids(dids, idset):
    need(isinstance(dids, list) and len(dids) <= LIMITS["dids"], "Zu viele Rufnummern-Eingänge")
    out, ids, seen = [], set(), {}
    for d in dids:
        need(isinstance(d, dict), "Rufnummern-Eingang ungültig")
        did_id = as_str(d.get("id"), RE_DID_ID, "Eingangs-ID")
        need(did_id not in ids, "Doppelte Eingangs-ID")
        ids.add(did_id)
        raw = d.get("number")
        need(isinstance(raw, str), "Rufnummer fehlt")
        num = as_str(re.sub(r"[\s/()-]", "", raw), RE_DID, f"Rufnummer {raw[:20]!r}")
        label = as_str(d.get("label") or num, RE_LABEL, "Bezeichnung")
        for v in did_variants(num):
            need(v not in seen, f"Rufnummer {did_canonical(num)} hat schon einen Eingang"
                 + ("" if did_canonical(seen.get(v, "")) == did_canonical(num) else f" (gleich wie {seen.get(v)})"))
            seen[v] = num
        nxt = as_str(d.get("next", ""), RE_NODE, f"{label}: Ziel", optional=True)
        need(nxt == "" or nxt in idset, f"{label}: Ziel {nxt} existiert nicht")
        out.append({"id": did_id, "number": did_canonical(num), "label": label, "next": nxt,
                    "x": as_int(d.get("x", 40), 0, 20000, f"{label}: Position"),
                    "y": as_int(d.get("y", 40), 0, 20000, f"{label}: Position")})
    return out


def flow_lanes(flow):
    """(Anrufer-Knoten, Angerufenen-Knoten): erreichbar vom Eingang bzw. vom Ausgang „Angerufener“."""
    by_id = {n["id"]: n for n in flow.get("nodes", [])}

    def walk(starts, skip_callee):
        seen, todo = set(), [s for s in starts if s in by_id]
        while todo:
            cur = todo.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for key, _, tgt in node_ports(by_id[cur]):
                if skip_callee and by_id[cur]["type"] == "dial_out" and key == "callee":
                    continue
                if tgt in by_id:
                    todo.append(tgt)
        return seen

    caller = walk([flow.get("entry", "")] + [d.get("next", "") for d in flow.get("dids", [])], True)
    callee = walk([n.get("callee", "") for n in by_id.values() if n["type"] == "dial_out"], False)
    return caller, callee


def validate_flow(flow, prompts, groups, dests=frozenset(), lists=frozenset(), recips=frozenset()):
    need(isinstance(flow, dict), "Ablauf ungültig")
    nodes = flow.get("nodes", [])
    need(isinstance(nodes, list) and len(nodes) <= LIMITS["nodes"], "Zu viele Knoten")
    clean = [validate_node(n, prompts, groups, dests, lists, recips) for n in nodes]
    ids = [n["id"] for n in clean]
    need(len(set(ids)) == len(ids), "Doppelte Knoten-ID")
    idset = set(ids)
    for n in clean:
        for tgt, _ in node_targets(n):
            need(tgt == "" or tgt in idset, f"{n['label']}: Ziel {tgt} existiert nicht")
    entry = as_str(flow.get("entry", ""), RE_NODE, "Eingang", optional=True)
    need(entry == "" or entry in idset, "Eingangsknoten existiert nicht")
    exy = flow.get("entry_xy", [40, 40])
    need(isinstance(exy, list) and len(exy) == 2, "Position des Eingangs ungültig")
    exy = [as_int(v, 0, 20000, "Position des Eingangs") for v in exy]
    res = {"entry": entry, "entry_xy": exy, "nodes": clean, "dids": validate_dids(flow.get("dids", []), idset)}
    for n in clean:
        if n["type"] == "dial_out" and n["cli"].startswith("did:"):
            d = next((x for x in res["dids"] if x["id"] == n["cli"][4:]), None)
            need(d is not None and d["number"].startswith("+"), f"{n['label']}: gesendete Nummer muss ein Eingang mit voller Rufnummer sein")
    caller, callee = flow_lanes(res)
    for n in clean:
        lbl = n["label"]
        need(not (n["id"] in caller and n["id"] in callee),
             f"{lbl}: wird von Anrufer- und Angerufenen-Seite zugleich benutzt. Bitte getrennte Knoten verwenden.")
        if n["id"] in callee:
            need(n["type"] in CALLEE_TYPES, f"{lbl}: {NODE_TYPES[n['type']]} ist beim Angerufenen nicht möglich")
        elif n["type"] in ("connect", "reject"):
            need(n["id"] not in caller, f"{lbl}: „{NODE_TYPES[n['type']]}“ gibt es nur auf der Angerufenen-Seite")
    return res


def validate_config(data):
    """Prüft die komplette veröffentlichte Konfiguration (config.json)."""
    need(isinstance(data, dict), "Konfiguration ungültig")
    s = data.get("settings", {})
    need(isinstance(s, dict), "Einstellungen ungültig")
    settings = {k: as_int(s.get(k, d), lo, hi, label) for k, (label, lo, hi, d) in SETTINGS.items()}

    phones_in = data.get("phones", [])
    need(isinstance(phones_in, list) and len(phones_in) <= LIMITS["phones"], "Telefone ungültig")
    phones, exts = [], set()
    for p in phones_in:
        need(isinstance(p, dict), "Telefon ungültig")
        ext = as_str(p.get("ext"), RE_EXT, "Durchwahl")
        need(ext not in exts, f"Durchwahl {ext} doppelt")
        exts.add(ext)
        phones.append({"ext": ext, "name": as_str(p.get("name"), RE_NAME, f"Telefon {ext}: Name"),
                       "md5_cred": as_str(p.get("md5_cred"), RE_MD5, f"Telefon {ext}: Zugangsdaten")})

    agents_in = data.get("agents", [])
    need(isinstance(agents_in, list) and len(agents_in) <= LIMITS["agents"], "Agenten ungültig")
    agents, aids = [], set()
    for a in agents_in:
        need(isinstance(a, dict), "Agent ungültig")
        aid = as_int(a.get("id"), 1, 999999, "Agent-ID")
        need(aid not in aids, "Agent-ID doppelt")
        aids.add(aid)
        name = as_str(a.get("name"), RE_NAME, "Agent: Name")
        ext = as_str(a.get("ext", ""), RE_EXT, f"{name}: Durchwahl", optional=True)
        need(ext == "" or ext in exts, f"{name}: Telefon {ext} existiert nicht")
        mobile = as_str(a.get("mobile", ""), RE_MOBILE, f"{name}: Mobilnummer", optional=True)
        need(mobile == "" or callable_number(mobile), f"{name}: Rufnummer ist gesperrt (Ausland/Sonderrufnummer)")
        need(ext or mobile, f"{name}: Telefon oder Mobilnummer nötig")
        need(type(a.get("active")) is bool, f"{name}: Status ungültig")
        agents.append({"id": aid, "name": name, "ext": ext, "mobile": mobile, "active": a["active"]})

    groups_in = data.get("groups", [])
    need(isinstance(groups_in, list) and len(groups_in) <= LIMITS["groups"], "Gruppen ungültig")
    groups, gids = [], set()
    for g in groups_in:
        need(isinstance(g, dict), "Gruppe ungültig")
        gid = as_int(g.get("id"), 1, 999999, "Gruppen-ID")
        need(gid not in gids, "Gruppen-ID doppelt")
        gids.add(gid)
        members = g.get("members", [])
        need(isinstance(members, list) and all(type(m) is int and m in aids for m in members),
             "Gruppenmitglieder ungültig")
        groups.append({"id": gid, "name": as_str(g.get("name"), RE_NAME, "Gruppenname"),
                       "members": sorted(set(members))})

    prompts_in = data.get("prompts", [])
    need(isinstance(prompts_in, list) and len(prompts_in) <= LIMITS["prompts"], "Ansagen ungültig")
    prompts = [as_str(p, RE_SLUG, "Ansagen-Name") for p in prompts_in]
    need(len(set(prompts)) == len(prompts), "Ansagen-Name doppelt")

    dest_in = data.get("destinations", [])
    need(isinstance(dest_in, list) and len(dest_in) <= 100, "Ziele ungültig")
    dests, dids_seen = [], set()
    for d in dest_in:
        need(isinstance(d, dict), "Ziel ungültig")
        did_ = as_int(d.get("id"), 1, 999999, "Ziel-ID")
        need(did_ not in dids_seen, "Ziel-ID doppelt")
        dids_seen.add(did_)
        name = as_str(d.get("name"), RE_NAME, "Ziel: Name")
        num = as_str(d.get("number"), RE_MOBILE, f"{name}: Rufnummer")
        need(callable_number(num), f"{name}: Rufnummer ist gesperrt (Ausland/Sonderrufnummer)")
        dests.append({"id": did_, "name": name, "number": num})

    lists_in = data.get("lists", [])
    need(isinstance(lists_in, list) and len(lists_in) <= LIMITS["lists"], "Rufnummern-Listen ungültig")
    lists, lids = [], set()
    for li in lists_in:
        need(isinstance(li, dict), "Rufnummern-Liste ungültig")
        lid = as_int(li.get("id"), 1, 999999, "Listen-ID")
        need(lid not in lids, "Listen-ID doppelt")
        lids.add(lid)
        name = as_str(li.get("name"), RE_NAME, "Liste: Name")
        nums = li.get("numbers", [])
        need(isinstance(nums, list) and len(nums) <= LIMITS["list_numbers"], f"{name}: zu viele Nummern")
        lists.append({"id": lid, "name": name,
                      "numbers": sorted({as_str(x, RE_CALLER, f"{name}: Rufnummer im Format +4930…") for x in nums})})

    rec_in = data.get("recipients", [])
    need(isinstance(rec_in, list) and len(rec_in) <= LIMITS["recipients"], "Empfänger ungültig")
    recips, rids = [], set()
    for r in rec_in:
        need(isinstance(r, dict), "Empfänger ungültig")
        rid = as_int(r.get("id"), 1, 999999, "Empfänger-ID")
        need(rid not in rids, "Empfänger-ID doppelt")
        rids.add(rid)
        recips.append(validate_recipient(r, rid))

    ai_in = data.get("ai", {})
    need(isinstance(ai_in, dict), "KI-Einstellungen ungültig")
    vm_tags = ai_in.get("vm_tags", [])
    need(isinstance(vm_tags, list) and len(vm_tags) <= 20, "Voicemail-Tags ungültig")
    disclosure = as_str(ai_in.get("disclosure", DEFAULT_DISCLOSURE), RE_TEXT, "KI-Hinweis")
    need(len(disclosure) <= 300, "KI-Hinweis zu lang")
    vm_instr = as_str(ai_in.get("vm_instructions", ""), RE_TEXT, "Voicemail-Anweisungen", optional=True)
    need(len(vm_instr) <= 2000, "Voicemail-Anweisungen zu lang")
    need(type(ai_in.get("vm_enabled", False)) is bool, "Voicemail-Auswertung ungültig")
    ai = {"vm_enabled": ai_in.get("vm_enabled", False), "vm_tags": sorted({as_str(x, RE_TAG, "Tag") for x in vm_tags}),
          "vm_instructions": vm_instr, "disclosure": disclosure}

    if "fallback_group" not in s and settings["fallback_group"] not in gids:
        settings["fallback_group"] = 0  # Standardwert, aber Gruppe 1 gibt es nicht
    need(settings["fallback_group"] == 0 or settings["fallback_group"] in gids,
         "Mensch-Fallback: Rufgruppe existiert nicht")

    return {
        "ai": ai,
        "version": as_int(data.get("version", 0), 0, 10**9, "Version"),
        "settings": settings,
        "phones": phones,
        "agents": agents,
        "groups": groups,
        "prompts": prompts,
        "destinations": dests,
        "lists": lists,
        "recipients": recips,
        "flow": validate_flow(data.get("flow", {}), set(prompts), gids, dids_seen, lids, rids),
    }


# ---------------------------------------------------------------- SIP-Anbieter (Trunk oder Einzelkonto)
# Gilt in der UI (Formular) UND im Apply-Dienst, der daraus trunk.conf erzeugt. Jeder Wert landet
# als "schlüssel=wert" in pjsip.conf: kein Zeilenumbruch, kein ";" (Kommentar), kein "\\".
TRUNK_MODES = {"trunk": "Trunk (Anlagenanschluss)", "account": "Einzelkonto (eine Rufnummer)"}
RE_HOST = re.compile(r"(?=.{1,253}\Z)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
RE_SIPUSER = re.compile(r"[A-Za-z0-9._+\-]{1,64}")
RE_AUTHUSER = re.compile(r"[A-Za-z0-9._+\-]{1,64}(@[A-Za-z0-9.\-]{1,190})?")  # Telekom: E-Mail-Adresse
# Druckbares ASCII ohne Leerzeichen, ";" und "\\"
RE_SECRET = re.compile(r"[\x21-\x3a\x3c-\x5b\x5d-\x7e]{6,128}")
RE_E164 = re.compile(r"\+49[0-9]{6,13}")
TRUNK_MAX_NETS = 20


def parse_nets(value, what="Anbieter-Netze"):
    """Komma-/Leerzeichen-getrennte IPv4-Netze. Leer ist erlaubt (dann automatisch, siehe Apply-Dienst)."""
    if isinstance(value, str):
        value = [p for p in re.split(r"[,\s]+", value) if p]
    need(isinstance(value, list) and len(value) <= TRUNK_MAX_NETS, f"{what}: höchstens {TRUNK_MAX_NETS} Einträge")
    out = []
    for part in value:
        need(isinstance(part, str) and re.fullmatch(r"[0-9./]{7,18}", part) is not None,
             f"{what}: „{str(part)[:20]}“ ist kein IPv4-Netz")
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise Invalid(f"{what}: „{part}“ ist kein gültiges Netz")
        need(net.version == 4 and net.prefixlen >= 8, f"{what}: Netz {net} nicht erlaubt (nur IPv4, mind. /8)")
        if str(net) not in out:
            out.append(str(net))
    return out


TRUNK_MAX_ACCOUNTS = 10


def validate_account(d, password_required=True):
    """Prüft ein SIP-Konto (Trunk oder Einzelkonto). Gibt ein bereinigtes Wörterbuch zurück."""
    need(isinstance(d, dict), "Zugangsdaten ungültig")
    mode = d.get("mode", "trunk")
    need(isinstance(mode, str) and mode in TRUNK_MODES, "Art des Anschlusses ungültig")
    out = {
        "id": as_int(d.get("id"), 1, 99, "Konto-Nummer"),
        "name": as_str(d.get("name"), RE_NAME, "Name des Kontos"),
        "mode": mode,
        "registrar": as_str(d.get("registrar"), RE_HOST, "SIP-Server"),
        "proxy": as_str(d.get("proxy", ""), RE_HOST, "Outbound-Proxy", optional=True),
        "user": as_str(d.get("user"), RE_SIPUSER, "Benutzername/SIP-ID (nur Buchstaben, Ziffern, . _ + -)"),
        "auth_user": as_str(d.get("auth_user", ""), RE_AUTHUSER, "Anmeldename", optional=True),
        "own_number": as_str(d.get("own_number"), RE_E164, "Eigene Rufnummer (Format +49…)"),
        "provider_nets": parse_nets(d.get("provider_nets", [])),
    }
    pw = d.get("password", "")
    if pw in ("", None) and not password_required:
        out["password"] = ""
    else:
        out["password"] = as_str(pw, RE_SECRET, "Passwort (6–128 Zeichen, ohne Leerzeichen, ; und \\)")
    return out


def validate_trunks(d, password_required=True):
    """Alle SIP-Konten: {"accounts": [...], "main": id, "external_address": ""}.
    "main" ist das Hauptkonto: darüber gehen Tischtelefone, Handys der Agenten und Notrufe raus."""
    need(isinstance(d, dict), "SIP-Konten ungültig")
    acc_in = d.get("accounts", [])
    need(isinstance(acc_in, list) and len(acc_in) <= TRUNK_MAX_ACCOUNTS,
         f"Höchstens {TRUNK_MAX_ACCOUNTS} SIP-Konten")
    accounts, ids, numbers, logins = [], set(), set(), set()
    for a in acc_in:
        acc = validate_account(a, password_required)
        need(acc["id"] not in ids, "Konto-Nummer doppelt")
        need(acc["own_number"] not in numbers, f"Rufnummer {acc['own_number']} gehört schon zu einem anderen Konto")
        login = (acc["registrar"].lower(), acc["user"])
        need(login not in logins, f"{acc['name']}: dieses Konto ist schon eingetragen")
        ids.add(acc["id"])
        numbers.add(acc["own_number"])
        logins.add(login)
        accounts.append(acc)
    main = d.get("main", accounts[0]["id"] if accounts else 0)
    need(type(main) is int and (main in ids or (main == 0 and not accounts)), "Hauptkonto ungültig")
    return {"accounts": sorted(accounts, key=lambda x: x["id"]), "main": main,
            "external_address": as_str(d.get("external_address", ""), RE_HOST, "Externe Adresse", optional=True)}
