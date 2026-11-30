#!/usr/bin/env bash
# =====================================================================
# VoicePath – Installation und Update IM Container (Ubuntu 24.04 LXC)
# Wird vom Proxmox-Helper aufgerufen und ist idempotent: mehrfach
# ausführbar, Daten, Benutzer, Zertifikat und .env bleiben erhalten.
# =====================================================================
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
OPT=/opt/voicepath
ETC=/etc/voicepath
VAR=/var/lib/voicepath
ENVF=$ETC/voicepath.env
UIENV=$ETC/ui.env

log() { echo -e "\e[1;34m==>\e[0m $*"; }
die() { echo -e "\e[1;31mFEHLER:\e[0m $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "Bitte als root ausführen."
[ -f "$ENVF" ] || die "$ENVF fehlt (wird vom Proxmox-Helper angelegt). Vorlage: install/voicepath.env.example"

log "Pakete installieren"
export DEBIAN_FRONTEND=noninteractive
# Asterisk liegt in "universe"
if ! grep -rqs "universe" /etc/apt/sources.list /etc/apt/sources.list.d/; then
  sed -i 's/^Components: main.*/Components: main restricted universe/' /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null || true
fi
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold full-upgrade
apt-get install -y -q --no-install-recommends \
  asterisk asterisk-core-sounds-en-gsm python3 python3-venv openssl tzdata ca-certificates \
  unattended-upgrades logrotate
ln -sf /usr/share/zoneinfo/Europe/Berlin /etc/localtime

log "Automatische Sicherheitsupdates aktivieren"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

log "Benutzer und Gruppen"
getent group voicepath >/dev/null || groupadd --system voicepath
# Nur Asterisk und der KI-Dienst tauschen Anfragen/Ergebnisse aus (die Web-UI nicht)
getent group vpaiio >/dev/null || groupadd --system vpaiio
id vpui >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir $VAR/ui --shell /usr/sbin/nologin vpui
id vpai >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir $VAR/ai --shell /usr/sbin/nologin vpai
usermod -aG voicepath vpui
usermod -aG voicepath vpai
usermod -aG vpaiio vpai
usermod -aG vpaiio asterisk
usermod -aG voicepath asterisk

log "Programmdateien nach $OPT"
install -d -m 755 -o root -g root $OPT
rm -rf $OPT/ui $OPT/asterisk $OPT/install $OPT/ai
cp -r "$SRC/ui" "$SRC/asterisk" "$SRC/install" "$SRC/ai" $OPT/
chown -R root:root $OPT
chmod -R u=rwX,go=rX $OPT
[ -x $OPT/venv/bin/python ] || python3 -m venv $OPT/venv
$OPT/venv/bin/pip install -q --upgrade pip
$OPT/venv/bin/pip install -q --no-cache-dir -r $OPT/ui/requirements.txt

log "Verzeichnisse und Rechte"
install -d -m 755 -o root -g root $VAR
install -d -m 2770 -o asterisk -g voicepath $VAR/control $VAR/control/desired $VAR/control/prompts $VAR/control/status
install -d -m 750 -o asterisk -g asterisk $VAR/sounds
# SIP-Anbieter: UI legt Aufträge ab (nur UI schreibt, nur Apply = Besitzer liest/löscht, sonst niemand),
# die übernommenen Zugangsdaten liegen nur beim Apply-Dienst
install -d -m 730 -o asterisk -g vpui $VAR/control/trunk
install -d -m 700 -o asterisk -g asterisk $VAR/trunk
install -d -m 700 -o vpui -g vpui $VAR/ui $VAR/ui/tls
# KI: req = Asterisk schreibt Anfragen, res = KI-Dienst schreibt Ergebnisse, calls/vm/status liest die UI
install -d -m 755 -o root -g root $VAR/ai
install -d -m 2770 -o asterisk -g vpaiio $VAR/ai/req
install -d -m 2750 -o vpai -g vpaiio $VAR/ai/res
install -d -m 2750 -o vpai -g voicepath $VAR/ai/calls $VAR/ai/vm $VAR/ai/status $VAR/ai/rec
# Aufnahme transkribieren/versenden: Asterisk legt Aufträge ab (recjob), Ergebnis/Versandstatus in rec (liest die UI)
install -d -m 2770 -o asterisk -g vpaiio $VAR/ai/recjob
# Ansagen per KI-Sprachausgabe: UI legt Text ab (ttsreq), KI-Dienst liefert WAV (ttsres)
install -d -m 2770 -o vpui -g voicepath $VAR/ai/ttsreq
install -d -m 2750 -o vpai -g voicepath $VAR/ai/ttsres
# /var/spool/asterisk ist im Ubuntu-Paket 750 asterisk:asterisk: UI und KI-Dienst (Gruppe voicepath)
# kämen sonst nicht an Voicemail und Aufnahmen heran
chgrp voicepath /var/spool/asterisk
chmod 750 /var/spool/asterisk
# Aufnahmen des Knotens "Aufnahme": Asterisk schreibt, UI liest/löscht, Apply löscht nach Frist
install -d -m 2770 -o asterisk -g voicepath /var/spool/asterisk/voicepath-rec
install -d -m 2770 -o asterisk -g voicepath /var/spool/asterisk/voicemail
chgrp -R voicepath /var/spool/asterisk/voicemail
chmod -R g+rwX,o-rwx /var/spool/asterisk/voicemail
find /var/spool/asterisk/voicemail -type d -exec chmod g+s {} +
install -d -m 2750 -o asterisk -g voicepath /var/log/asterisk
chgrp -R voicepath /var/log/asterisk
chmod -R g+rX,g-w,o-rwx /var/log/asterisk
find /var/log/asterisk -type d -exec chmod 2750 {} +
install -d -m 750 -o root -g root $ETC
chmod 600 $ENVF

log "Asterisk-Konfiguration"
systemctl disable --now asterisk.service >/dev/null 2>&1 || true
systemctl mask asterisk.service >/dev/null 2>&1 || true
if [ ! -f /etc/asterisk/.voicepath ]; then
  mkdir -p /root/asterisk-config-original
  cp -a /etc/asterisk/. /root/asterisk-config-original/ || true
fi
find /etc/asterisk -mindepth 1 -maxdepth 1 ! -name voicepath -exec rm -rf {} +
cp $OPT/asterisk/config/*.conf /etc/asterisk/
touch /etc/asterisk/.voicepath
chown root:asterisk /etc/asterisk /etc/asterisk/*.conf
chmod 750 /etc/asterisk
chmod 640 /etc/asterisk/*.conf
install -d -m 750 -o asterisk -g asterisk /etc/asterisk/voicepath
rm -f /etc/logrotate.d/asterisk
install -m 644 $OPT/install/logrotate-voicepath /etc/logrotate.d/voicepath

log "Web-UI-Konfiguration"
IP=$(hostname -I | awk '{print $1}')
HN=$(hostname -f 2>/dev/null || hostname)
if [ ! -f "$UIENV" ]; then
  cat > "$UIENV" <<EOF
UI_BIND=0.0.0.0
UI_PORT=443
UI_HOSTS=$HN,$(hostname),$IP
VP_DB=$VAR/ui/voicepath.db
VP_CONTROL=$VAR/control
VP_VOICEMAIL=/var/spool/asterisk/voicemail/hotline/100
VP_LOGS=/var/log/asterisk
VP_AI_DIR=$VAR/ai
VP_REC_DIR=/var/spool/asterisk/voicepath-rec
SESSION_IDLE_MINUTES=60
SESSION_MAX_HOURS=12
TZ=Europe/Berlin
EOF
  chmod 600 "$UIENV"
fi
if [ ! -f $VAR/ui/tls/cert.pem ]; then
  log "Selbstsigniertes TLS-Zertifikat erzeugen ($HN, $IP)"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 825 \
    -subj "/CN=$HN" -addext "subjectAltName=DNS:$HN,DNS:$(hostname),IP:$IP" \
    -keyout $VAR/ui/tls/key.pem -out $VAR/ui/tls/cert.pem 2>/dev/null
  chown vpui:vpui $VAR/ui/tls/*.pem
  chmod 600 $VAR/ui/tls/*.pem
fi

if [ ! -f $ETC/ai.env ]; then
  install -m 600 -o root -g root $OPT/install/ai.env.example $ETC/ai.env
fi
chmod 600 $ETC/ai.env

log "Dienste einrichten"
install -m 644 $OPT/install/systemd/voicepath-asterisk.service /etc/systemd/system/
install -m 644 $OPT/install/systemd/voicepath-apply.service /etc/systemd/system/
install -m 644 $OPT/install/systemd/voicepath-ui.service /etc/systemd/system/
install -m 644 $OPT/install/systemd/voicepath-ai.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable voicepath-asterisk voicepath-apply voicepath-ui voicepath-ai >/dev/null
systemctl restart voicepath-asterisk
systemctl restart voicepath-apply
systemctl restart voicepath-ui
systemctl restart voicepath-ai

log "SSH abschalten (Zugang über 'pct enter' vom Proxmox-Host)"
systemctl disable --now ssh.socket ssh.service >/dev/null 2>&1 || true

log "Erster Admin"
set -a; . "$UIENV"; set +a
cd $OPT/ui
runuser -u vpui -- $OPT/venv/bin/python -m app.cli ensure-admin

sleep 3
systemctl --no-pager --lines=0 status voicepath-asterisk voicepath-apply voicepath-ui voicepath-ai || true
echo
log "Fertig. Web-UI: https://$IP/  (Zertifikat ist selbstsigniert)"
