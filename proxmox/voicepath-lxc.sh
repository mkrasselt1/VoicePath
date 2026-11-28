#!/usr/bin/env bash
# =====================================================================
# VoicePath – Proxmox-Helper
# Legt einen unprivilegierten LXC (Ubuntu 24.04) an, setzt die
# Proxmox-Firewall für den Container und installiert VoicePath.
#
#   Neu:     bash proxmox/voicepath-lxc.sh
#   Update:  bash proxmox/voicepath-lxc.sh update <CTID>
#
# Auf dem Proxmox-Host als root im Projektordner ausführen.
# =====================================================================
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"

msg() { echo -e "\e[1;34m==>\e[0m $*"; }
die() { echo -e "\e[1;31mFEHLER:\e[0m $*" >&2; exit 1; }
command -v pct >/dev/null || die "Bitte auf dem Proxmox-Host ausführen."
[ "$(id -u)" = 0 ] || die "Bitte als root ausführen."

ask() { # ask VAR "Frage" "Standard" "Regex"
  local __var=$1 prompt=$2 def=${3-} rx=${4-.*} val
  while true; do
    read -r -p "$prompt${def:+ [$def]}: " val
    val=${val:-$def}
    [[ $val =~ ^($rx)$ ]] && break
    echo "  Ungültige Eingabe."
  done
  printf -v "$__var" '%s' "$val"
}
ask_secret() { # Passwort: 8-128 Zeichen, keine ' " \ ` $ ; und Leerzeichen
  local __var=$1 prompt=$2 val
  while true; do
    read -r -s -p "$prompt: " val; echo
    if [ ${#val} -ge 8 ] && [ ${#val} -le 128 ]; then
      case $val in
        *[\'\"\\\`\$\;[:space:]]*) ;;
        *) break ;;
      esac
    fi
    echo "  Ungültig (8-128 Zeichen, keine ' \" \\ \` \$ ; Leerzeichen)."
  done
  printf -v "$__var" '%s' "$val"
}

push_code() {
  local ct=$1 tmp
  tmp=$(mktemp -d)
  tar -C "$REPO" --exclude='__pycache__' -czf "$tmp/voicepath.tgz" asterisk ui install ai
  pct exec "$ct" -- rm -rf /root/voicepath-src
  pct exec "$ct" -- mkdir -p /root/voicepath-src
  pct push "$ct" "$tmp/voicepath.tgz" /root/voicepath-src/voicepath.tgz
  pct exec "$ct" -- tar -C /root/voicepath-src -xzf /root/voicepath-src/voicepath.tgz
  rm -rf "$tmp"
}

if [ "${1-}" = "update" ]; then
  CTID=${2:?"Aufruf: $0 update <CTID>"}
  pct status "$CTID" >/dev/null || die "Container $CTID nicht gefunden."
  msg "Update von VoicePath in CT $CTID"
  pct snapshot "$CTID" "vor-update-$(date +%Y%m%d-%H%M)" >/dev/null 2>&1 && msg "Snapshot angelegt" || msg "Kein Snapshot möglich (Speicher unterstützt es nicht)"
  push_code "$CTID"
  pct exec "$CTID" -- bash /root/voicepath-src/install/setup.sh
  exit 0
fi

RX_CIDR='([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}'
RX_CIDRS="$RX_CIDR(,$RX_CIDR)*"
RX_IP='([0-9]{1,3}\.){3}[0-9]{1,3}'
RX_HOST='[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?'

echo
echo "VoicePath – neuer LXC-Container"
echo "--------------------------------"
ask CTID     "Container-ID"            "$(pvesh get /cluster/nextid)" '[0-9]{3,9}'
pct status "$CTID" >/dev/null 2>&1 && die "CT $CTID existiert bereits."
ask HN       "Hostname"                "voicepath" '[a-z0-9-]{1,63}'
ask STORAGE  "Storage für das Root-Dateisystem" "local-lvm" '[A-Za-z0-9_-]+'
ask TSTORE   "Storage für Templates"   "local" '[A-Za-z0-9_-]+'
ask DISK     "Festplatte (GB)"         "8" '[0-9]{1,4}'
ask CORES    "CPU-Kerne"               "2" '[0-9]{1,2}'
ask RAM      "RAM (MB)"                "2048" '[0-9]{3,6}'
ask BRIDGE   "Netzwerk-Bridge"         "vmbr0" '[A-Za-z0-9_.-]+'
ask VLAN     "VLAN-Tag (leer = keiner)" "" '([0-9]{1,4})?'
ask IPCIDR   "Feste IP des Containers mit Präfix (z. B. 192.168.1.50/24)" "" "$RX_CIDR"
ask GW       "Gateway"                 "" "$RX_IP"
ask LAN_NET  "LAN-Netz der Tischtelefone/Disponenten" "" "$RX_CIDR"
ask ADMIN_NET "Netz(e), aus denen die Web-UI erreichbar sein soll (Komma-getrennt)" "$LAN_NET" "$RX_CIDRS"
echo
echo "SIP-Anbieter (aus dem Kundenportal):"
ask SIP_REGISTRAR "SIP-Server/Registrar" "" "$RX_HOST"
ask SIP_USER  "SIP-Benutzer"           "" '[A-Za-z0-9._+-]{1,64}'
ask_secret SIP_PASSWORD "SIP-Passwort (Eingabe unsichtbar)"
ask OWN_NUMBER "Hotline-Rufnummer im Format +49..." "" '\+49[0-9]{6,13}'
ask PROVIDER_NETS "IP-Netz(e) des Anbieters für SIP (Komma-getrennt, beim Anbieter erfragen)" "" "$RX_CIDRS"
ask PROVIDER_MEDIA "IP-Netz(e) des Anbieters für Sprache/RTP" "$PROVIDER_NETS" "$RX_CIDRS"
ask EXTERNAL_ADDRESS "Öffentliche IP/DynDNS (leer = automatisch)" "" "($RX_HOST)?"
VM_PIN=$(tr -dc 0-9 </dev/urandom | head -c 8)

msg "Template suchen"
pveam update >/dev/null
TEMPLATE=$(pveam available --section system | awk '/ubuntu-24.04-standard/ {print $2}' | sort -V | tail -1)
[ -n "$TEMPLATE" ] || die "Kein Ubuntu-24.04-Template gefunden."
pveam list "$TSTORE" | grep -q "$TEMPLATE" || pveam download "$TSTORE" "$TEMPLATE"

NET="name=eth0,bridge=$BRIDGE,firewall=1,ip=$IPCIDR,gw=$GW"
[ -n "$VLAN" ] && NET="$NET,tag=$VLAN"
IP=${IPCIDR%/*}

msg "Container $CTID anlegen (unprivilegiert)"
pct create "$CTID" "$TSTORE:vztmpl/$TEMPLATE" \
  --hostname "$HN" --unprivileged 1 --features nesting=1 \
  --cores "$CORES" --memory "$RAM" --swap 512 --rootfs "$STORAGE:$DISK" \
  --net0 "$NET" --onboot 1 --ostype ubuntu --timezone Europe/Berlin --tags voicepath \
  --description "VoicePath Hotline (Asterisk + Web-UI) – https://$IP/"

msg "Proxmox-Firewall für CT $CTID"
FW=/etc/pve/firewall/$CTID.fw
{
  echo "[OPTIONS]"
  echo "enable: 1"
  echo "policy_in: DROP"
  echo "policy_out: ACCEPT"
  echo "log_level_in: info"
  echo
  echo "[RULES]"
  echo "IN ACCEPT -source $LAN_NET -p udp -dport 5060 # SIP Telefone"
  echo "IN ACCEPT -source $LAN_NET -p udp -dport 10000:10200 # RTP Telefone"
  IFS=, read -ra NETS <<<"$PROVIDER_NETS"
  for n in "${NETS[@]}"; do echo "IN ACCEPT -source $n -p udp -dport 5060 # SIP Anbieter"; done
  IFS=, read -ra NETS <<<"$PROVIDER_MEDIA"
  for n in "${NETS[@]}"; do echo "IN ACCEPT -source $n -p udp -dport 10000:10200 # RTP Anbieter"; done
  IFS=, read -ra NETS <<<"$ADMIN_NET"
  for n in "${NETS[@]}"; do echo "IN ACCEPT -source $n -p tcp -dport 443 # Web-UI"; done
  echo "IN ACCEPT -source $LAN_NET -p icmp"
} > "$FW"
if ! grep -qs '^enable: 1' /etc/pve/firewall/cluster.fw; then
  echo -e "\e[1;33mHINWEIS:\e[0m Die Datacenter-Firewall ist aus. Die Regeln für CT $CTID greifen erst, wenn sie unter"
  echo "  Datacenter → Firewall → Options eingeschaltet ist. Vorher Regeln für den Host-Zugang (8006/22) prüfen!"
fi

msg "Container starten"
pct start "$CTID"
for _ in $(seq 1 30); do
  pct exec "$CTID" -- getent hosts archive.ubuntu.com >/dev/null 2>&1 && break
  sleep 2
done

msg "Zugangsdaten übertragen (nur root im Container lesbar)"
OLDUMASK=$(umask); umask 077
TMPENV=$(mktemp)
cat > "$TMPENV" <<EOF
SIP_REGISTRAR='$SIP_REGISTRAR'
SIP_USER='$SIP_USER'
SIP_PASSWORD='$SIP_PASSWORD'
OWN_NUMBER='$OWN_NUMBER'
LAN_NET='$LAN_NET'
PROVIDER_NETS='$PROVIDER_NETS'
EXTERNAL_ADDRESS='$EXTERNAL_ADDRESS'
VM_PIN='$VM_PIN'
EOF
umask "$OLDUMASK"
pct exec "$CTID" -- install -d -m 750 /etc/voicepath
pct push "$CTID" "$TMPENV" /etc/voicepath/voicepath.env --perms 600 --user 0 --group 0
shred -u "$TMPENV" 2>/dev/null || rm -f "$TMPENV"
unset SIP_PASSWORD

msg "VoicePath installieren (dauert einige Minuten)"
push_code "$CTID"
pct exec "$CTID" -- bash /root/voicepath-src/install/setup.sh

echo
msg "Fertig."
echo "  Web-UI:        https://$IP/   (selbstsigniertes Zertifikat)"
echo "  Login:         admin + Einmal-Passwort von oben, danach Passwort ändern und 2FA einrichten"
echo "  Voicemail-PIN: $VM_PIN  (Abfrage am Tischtelefon mit *98)"
echo "  Konsole:       pct enter $CTID   (SSH ist abgeschaltet)"
echo "  Update:        bash proxmox/voicepath-lxc.sh update $CTID"
