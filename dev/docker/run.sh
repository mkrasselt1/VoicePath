#!/usr/bin/env bash
# =====================================================================
# VoicePath lokal testen: Container mit systemd, darin install/setup.sh.
#   bash dev/docker/run.sh up       Image bauen, Container starten, installieren
#   bash dev/docker/run.sh update   Code aus dem Repo neu installieren (Daten bleiben)
#   bash dev/docker/run.sh shell    Root-Shell im Container
#   bash dev/docker/run.sh logs     Logs aller VoicePath-Dienste folgen
#   bash dev/docker/run.sh down     Container löschen (alle Daten weg)
# Netz: --network host, damit SIP/RTP ohne NAT-Probleme gehen.
# Ports auf dem Rechner: 5060/udp (SIP), 10000-10200/udp (RTP), 8443/tcp (UI).
# Nur zum Testen: der Container ist privilegiert, das ist KEIN Produktivbetrieb.
# =====================================================================
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
NAME="${VP_NAME:-voicepath-dev}"
IMG="voicepath-dev:latest"
UI_PORT="${VP_UI_PORT:-8443}"
ex() { docker exec -i "$NAME" "$@"; }

wait_boot() {
  for _ in $(seq 60); do
    s=$(docker exec "$NAME" systemctl is-system-running 2>/dev/null || true)
    case "$s" in running|degraded) return 0;; esac
    sleep 1
  done
  echo "systemd im Container startet nicht" >&2; exit 1
}

write_env() {
  local ip lan
  ip=$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
  lan=$(ip -4 -o addr show | awk -v ip="$ip" '$4 ~ "^"ip"/" {print $4}')
  lan=$(python3 -c "import ipaddress,sys; print(ipaddress.ip_interface(sys.argv[1]).network)" "$lan")
  ex mkdir -p /etc/voicepath
  if ! ex test -f /etc/voicepath/voicepath.env; then
    # Platzhalter-Trunk: registriert sich nicht, interne Telefone funktionieren trotzdem
    ex sh -c "umask 077; cat > /etc/voicepath/voicepath.env" <<ENV
SIP_REGISTRAR='sip.anbieter.example'
SIP_USER='12345678'
SIP_PASSWORD='Platzhalter123'
OWN_NUMBER='+4930123456'
LAN_NET='$lan'
PROVIDER_NETS='203.0.113.0/24'
EXTERNAL_ADDRESS=''
VM_PIN='12345678'
ENV
  fi
  if ! ex test -f /etc/voicepath/ui.env; then
    ex sh -c "umask 077; cat > /etc/voicepath/ui.env" <<ENV
UI_BIND=0.0.0.0
UI_PORT=$UI_PORT
UI_HOSTS=localhost,127.0.0.1,$(hostname),$ip
VP_DB=/var/lib/voicepath/ui/voicepath.db
VP_CONTROL=/var/lib/voicepath/control
VP_VOICEMAIL=/var/spool/asterisk/voicemail/hotline/100
VP_LOGS=/var/log/asterisk
VP_AI_DIR=/var/lib/voicepath/ai
VP_REC_DIR=/var/spool/asterisk/voicepath-rec
SESSION_IDLE_MINUTES=60
SESSION_MAX_HOURS=12
TZ=Europe/Berlin
ENV
  fi
  # ai.env aus dev/docker übernehmen, falls vorhanden (lokale KI, siehe ai-compose.yml)
  if [ -f "$REPO/dev/docker/ai.env" ] && ! ex test -f /etc/voicepath/ai.env; then
    ex sh -c "umask 077; cat > /etc/voicepath/ai.env" < "$REPO/dev/docker/ai.env"
  fi
}

install() { ex bash /src/install/setup.sh; }

case "${1:-up}" in
  up)
    docker build --network host -t "$IMG" "$REPO/dev/docker"
    if ! docker container inspect "$NAME" >/dev/null 2>&1; then
      docker run -d --name "$NAME" --privileged --network host --cgroupns=private \
        --tmpfs /run --tmpfs /run/lock -v "$REPO":/src:ro "$IMG" >/dev/null
    else
      docker start "$NAME" >/dev/null
    fi
    wait_boot; write_env; install
    echo; echo "Web-UI: https://localhost:$UI_PORT/  (Einmal-Passwort für admin steht oben)";;
  update) wait_boot; install;;
  shell)  docker exec -it "$NAME" bash;;
  logs)   docker exec -it "$NAME" journalctl -f -u voicepath-asterisk -u voicepath-apply -u voicepath-ui -u voicepath-ai;;
  down)   docker rm -f "$NAME";;
  *) echo "Aufruf: $0 up|update|shell|logs|down" >&2; exit 2;;
esac
