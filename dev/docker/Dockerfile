# VoicePath-Testaufbau: Ubuntu 24.04 mit systemd, wie im Proxmox-LXC.
# Die Installation selbst macht das echte install/setup.sh (siehe run.sh).
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive container=docker
# Paketspiegel einstellbar (archive.ubuntu.com ist nicht überall erreichbar)
ARG UBUNTU_MIRROR=http://de.archive.ubuntu.com/ubuntu
RUN sed -i -E "s#http://(archive|security)\.ubuntu\.com/ubuntu/?#${UBUNTU_MIRROR}#" /etc/apt/sources.list.d/ubuntu.sources
RUN apt-get update -q \
 && apt-get install -y -q --no-install-recommends \
      systemd systemd-sysv dbus ca-certificates iproute2 procps less \
      asterisk asterisk-core-sounds-en-gsm python3 python3-venv openssl tzdata \
      unattended-upgrades logrotate \
 && rm -rf /var/lib/apt/lists/*
# Dienste, die im Container nichts zu suchen haben (Netz gehört dem Host)
RUN systemctl mask systemd-networkd.service systemd-networkd.socket systemd-resolved.service \
      systemd-timesyncd.service systemd-firstboot.service getty.target console-getty.service \
      systemd-logind.service apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
