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

# Dados (fila de clipes) e configuração pertencem ao usuário gravo:
# o painel web grava /etc/gravo/config.toml.
mkdir -p /var/lib/gravo /etc/gravo
chown -R gravo:gravo /var/lib/gravo /etc/gravo
chmod 700 /etc/gravo

# Código em /opt/gravo/edge
mkdir -p /opt/gravo
if [[ "$EDGE_DIR" != "/opt/gravo/edge" ]]; then
  rm -rf /opt/gravo/edge
  cp -r "$EDGE_DIR" /opt/gravo/edge
fi

cp /opt/gravo/edge/deploy/gravo-edge.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable gravo-edge
systemctl restart gravo-edge
IP=$(hostname -I | awk '{print $1}')
echo
echo "Pronto. Abra o painel no navegador (celular ou computador na mesma rede):"
echo "   http://${IP}:8080"
echo "Configure a câmera por lá. Logs: journalctl -u gravo-edge -f"
