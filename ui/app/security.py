"""Anmeldung, Sitzungen, 2FA, Rate-Limits."""
import hashlib
import hmac
import os
import secrets
import time

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

PH = PasswordHasher()
DUMMY_HASH = PH.hash(secrets.token_urlsafe(24))
IDLE = int(os.environ.get("SESSION_IDLE_MINUTES", "60")) * 60
ABSOLUTE = int(os.environ.get("SESSION_MAX_HOURS", "12")) * 3600
COOKIE = "__Host-vp_session"
WINDOW = 900
MAX_FAILS_USER = 5
MAX_FAILS_IP = 20
MAX_MFA_FAILS = 5


def hash_password(pw):
    return PH.hash(pw)


def verify_password(stored, pw):
    """Läuft immer gleich lange, auch wenn der Benutzer nicht existiert."""
    try:
        ok = PH.verify(stored or DUMMY_HASH, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return bool(ok and stored)


def password_problem(pw, username):
    if len(pw) < 12:
        return "Das Passwort muss mindestens 12 Zeichen haben."
    if len(pw) > 256:
        return "Das Passwort darf höchstens 256 Zeichen haben."
    if username and username.lower() in pw.lower():
        return "Das Passwort darf den Benutzernamen nicht enthalten."
    return None


def new_password():
    return secrets.token_urlsafe(15)


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(c, user_id, ip, mfa_ok):
    token = secrets.token_urlsafe(32)
    now = time.time()
    c.execute("INSERT INTO sessions(token_hash,user_id,csrf,mfa_ok,created,last_seen,ip) VALUES(?,?,?,?,?,?,?)",
              (_h(token), user_id, secrets.token_urlsafe(32), int(mfa_ok), now, now, ip))
    c.execute("DELETE FROM sessions WHERE last_seen < ?", (now - IDLE,))
    return token


def load_session(c, token):
    if not token or len(token) > 100:
        return None
    row = c.execute(
        "SELECT s.*, u.username, u.role, u.disabled, u.mfa_enabled, u.must_change_pw "
        "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=?", (_h(token),)).fetchone()
    if not row:
        return None
    now = time.time()
    if row["disabled"] or now - row["last_seen"] > IDLE or now - row["created"] > ABSOLUTE:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
        return None
    c.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now, row["token_hash"]))
    return row


def drop_token(c, token):
    if token and len(token) <= 100:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (_h(token),))


def drop_hash(c, token_hash):
    c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))


def kill_user_sessions(c, user_id, except_hash=None):
    c.execute("DELETE FROM sessions WHERE user_id=? AND token_hash IS NOT ?", (user_id, except_hash))


def set_cookie(resp, token):
    resp.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", path="/", max_age=ABSOLUTE)


def clear_cookie(resp):
    resp.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def login_blocked(c, username, ip):
    since = time.time() - WINDOW
    u = c.execute("SELECT COUNT(*) FROM login_attempts WHERE ok=0 AND username=? AND ts>?", (username, since)).fetchone()[0]
    i = c.execute("SELECT COUNT(*) FROM login_attempts WHERE ok=0 AND ip=? AND ts>?", (ip, since)).fetchone()[0]
    return u >= MAX_FAILS_USER or i >= MAX_FAILS_IP


def record_attempt(c, username, ip, ok):
    now = time.time()
    c.execute("INSERT INTO login_attempts(ts,username,ip,ok) VALUES(?,?,?,?)", (now, username, ip, int(ok)))
    c.execute("DELETE FROM login_attempts WHERE ts < ?", (now - 86400,))


def mfa_failed(c, token_hash):
    c.execute("UPDATE sessions SET mfa_fails = mfa_fails + 1 WHERE token_hash=?", (token_hash,))
    r = c.execute("SELECT mfa_fails FROM sessions WHERE token_hash=?", (token_hash,)).fetchone()
    return r["mfa_fails"] if r else MAX_MFA_FAILS


def verify_totp(secret, code, last_step):
    """Gibt den benutzten Zeitschritt zurück (Schutz gegen Wiederverwendung) oder None."""
    code = (code or "").replace(" ", "")
    if not secret or len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    totp = pyotp.TOTP(secret)
    cur = int(time.time() // 30)
    for step in (cur - 1, cur, cur + 1):
        if step > last_step and hmac.compare_digest(totp.at(step * 30), code):
            return step
    return None
