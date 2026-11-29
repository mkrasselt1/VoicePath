"""SQLite-Datenbank der Web-UI."""
import json
import os
import sqlite3
import time
from contextlib import closing

from . import vpschema as S

DB_PATH = os.environ.get("VP_DB", "/var/lib/voicepath/ui/voicepath.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  pw_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('admin','dispo')),
  totp_secret TEXT,
  totp_last_step INTEGER NOT NULL DEFAULT 0,
  mfa_enabled INTEGER NOT NULL DEFAULT 0,
  disabled INTEGER NOT NULL DEFAULT 0,
  must_change_pw INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL,
  mfa_ok INTEGER NOT NULL DEFAULT 0,
  mfa_fails INTEGER NOT NULL DEFAULT 0,
  pending_totp TEXT,
  created REAL NOT NULL,
  last_seen REAL NOT NULL,
  ip TEXT
);
CREATE TABLE IF NOT EXISTS login_attempts (ts REAL NOT NULL, username TEXT, ip TEXT, ok INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS idx_login_ts ON login_attempts(ts);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, username TEXT, ip TEXT, action TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS phones (ext TEXT PRIMARY KEY, name TEXT NOT NULL, md5_cred TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, ext TEXT NOT NULL DEFAULT '', mobile TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS group_members (
  group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
  agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  PRIMARY KEY (group_id, agent_id)
);
CREATE TABLE IF NOT EXISTS destinations (id INTEGER PRIMARY KEY, name TEXT NOT NULL, number TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS number_lists (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS number_list_entries (
  list_id INTEGER NOT NULL REFERENCES number_lists(id) ON DELETE CASCADE,
  number TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (list_id, number)
);
CREATE TABLE IF NOT EXISTS recipients (id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, address TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prompts (slug TEXT PRIMARY KEY, label TEXT NOT NULL, system INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS flow_versions (
  version INTEGER PRIMARY KEY, ts REAL NOT NULL, username TEXT, json TEXT NOT NULL
);
"""

DEFAULT_PROMPTS = [
    (S.CONFIRM_PROMPT, "Bestätigung am Handy („Hotline-Anruf, bitte 1 drücken“)", 1),
    ("hotline-ansage", "Begrüßung", 0),
    ("bitte-warten", "Bitte warten", 0),
    ("niemand-erreichbar", "Niemand erreichbar, bitte Nachricht hinterlassen", 0),
]

DEFAULT_FLOW = {
    "entry": "n1",
    "nodes": [
        {"id": "n1", "type": "announcement", "label": "Begrüßung", "prompt": "hotline-ansage", "next": "n2"},
        {"id": "n2", "type": "ringgroup", "label": "Alle Agenten", "group": 1, "ring_time": 30, "rounds": 3,
         "between_prompt": "bitte-warten", "next": "n3"},
        {"id": "n3", "type": "voicemail", "label": "Nachricht aufnehmen", "prompt": "niemand-erreichbar"},
    ],
}


def connect():
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=5000")
    return c


def get_setting(c, key, default=None):
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(c, key, value):
    c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, str(value)))


def init():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with closing(connect()) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(SCHEMA)
        fresh = c.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 0
        if fresh:
            c.execute("INSERT INTO groups(id,name) VALUES(1,'Alle Agenten')")
        for k, (_, _, _, d) in S.SETTINGS.items():
            if k == "fallback_group" and not c.execute("SELECT 1 FROM groups WHERE id=?", (d,)).fetchone():
                d = 0  # ältere Installation ohne Gruppe 1
            c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, str(d)))
        for slug, label, system in DEFAULT_PROMPTS:
            c.execute("INSERT OR IGNORE INTO prompts(slug,label,system) VALUES(?,?,?)", (slug, label, system))
        if c.execute("SELECT COUNT(*) FROM flow_versions").fetchone()[0] == 0:
            c.execute("INSERT INTO flow_versions(version,ts,username,json) VALUES(1,?,?,?)",
                      (time.time(), "system", json.dumps(DEFAULT_FLOW)))
            set_setting(c, "flow_draft", json.dumps(DEFAULT_FLOW))
