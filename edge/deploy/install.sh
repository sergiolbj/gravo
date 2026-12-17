#!/usr/bin/env bash
# Instala o agente Gravô? num Raspberry Pi (Raspberry Pi OS Lite, Bookworm).
# Uso: sudo ./deploy/install.sh   (a partir da pasta edge/)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Rode com sudo." >&2
  exit 1
fi

EDGE_DIR="$(cd "$(dirname "$0")/.." && pwd)"

apt-get update
apt-get install -y ffmpeg python3-gpiozero python3-requests

id gravo >/dev/null 2>&1 || useradd --system --groups gpio,video --home /var/lib/gravo gravo

# Buffer em RAM (256 MB) para não gastar o cartão SD.
mkdir -p /mnt/gravo-buffer
if ! grep -q "/mnt/gravo-buffer" /etc/fstab; then
  echo "tmpfs /mnt/gravo-buffer tmpfs rw,nosuid,nodev,size=256m,uid=$(id -u gravo),gid=$(id -g gravo),mode=0750 0 0" >> /etc/fstab
fi
systemctl daemon-reload
mount /mnt/gravo-buffer 2>/dev/null || true

mkdir -p /var/lib/gravo /etc/gravo
chown -R gravo:gravo /var/lib/gravo

# Código em /opt/gravo/edge
mkdir -p /opt/gravo
if [[ "$EDGE_DIR" != "/opt/gravo/edge" ]]; then
  rm -rf /opt/gravo/edge
  cp -r "$EDGE_DIR" /opt/gravo/edge
fi

if [[ ! -f /etc/gravo/config.toml ]]; then
  cp /opt/gravo/edge/config.example.toml /etc/gravo/config.toml
  echo ">> Edite /etc/gravo/config.toml (URL RTSP da câmera) e rode:"
  echo "   sudo systemctl restart gravo-edge"
fi
chmod 640 /etc/gravo/config.toml
chown root:gravo /etc/gravo/config.toml

cp /opt/gravo/edge/deploy/gravo-edge.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now gravo-edge
echo "Pronto. Logs: journalctl -u gravo-edge -f"
