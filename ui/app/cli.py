"""
Verwaltung auf der Kommandozeile (im Container als Benutzer vpui):
  python -m app.cli ensure-admin            legt 'admin' an, falls es noch keinen Benutzer gibt
  python -m app.cli create-admin <name>
  python -m app.cli reset-password <name>
  python -m app.cli reset-mfa <name>
"""
import sys
import time
from contextlib import closing

from . import db
from . import security as sec
from . import vpschema as S


def _audit(c, action, detail):
    c.execute("INSERT INTO audit(ts,username,ip,action,detail) VALUES(?,?,?,?,?)",
              (time.time(), "cli", "lokal", action, detail))


def main():
    db.init()
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        sys.exit(2)
    cmd = args[0]
    with closing(db.connect()) as c:
        if cmd == "ensure-admin":
            if c.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
                print("Es gibt bereits Benutzer, nichts geändert.")
                return
            args = [cmd, "admin"]
            cmd = "create-admin"
        if len(args) != 2 or not S.RE_USERNAME.fullmatch(args[1].lower()):
            print("Benutzername fehlt oder ist ungültig.")
            sys.exit(2)
        name = args[1].lower()
        u = c.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        pw = sec.new_password()
        if cmd == "create-admin":
            if u:
                print("Benutzer existiert bereits.")
                sys.exit(1)
            c.execute("INSERT INTO users(username,pw_hash,role,must_change_pw,created) VALUES(?,?,'admin',1,?)",
                      (name, sec.hash_password(pw), time.time()))
            _audit(c, "benutzer_angelegt", name)
            print(f"Admin '{name}' angelegt. Einmal-Passwort: {pw}")
        elif cmd == "reset-password" and u:
            c.execute("UPDATE users SET pw_hash=?, must_change_pw=1, disabled=0 WHERE id=?", (sec.hash_password(pw), u["id"]))
            sec.kill_user_sessions(c, u["id"])
            _audit(c, "passwort_zurueckgesetzt", name)
            print(f"Neues Einmal-Passwort für '{name}': {pw}")
        elif cmd == "reset-mfa" and u:
            c.execute("UPDATE users SET mfa_enabled=0, totp_secret=NULL, totp_last_step=0 WHERE id=?", (u["id"],))
            sec.kill_user_sessions(c, u["id"])
            _audit(c, "2fa_zurueckgesetzt", name)
            print(f"2FA für '{name}' zurückgesetzt. Beim nächsten Login neu einrichten.")
        else:
            print("Unbekannter Befehl oder Benutzer.")
            sys.exit(1)


if __name__ == "__main__":
    main()
