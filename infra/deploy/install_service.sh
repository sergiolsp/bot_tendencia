#!/usr/bin/env bash
# install_service.sh - Instala dependências e serviço systemd na VM local
# Execute DIRETAMENTE na VM (não via SSH)
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/bot_tendencia}"
SERVICE_NAME="${SYSTEMD_SERVICE_NAME:-bot-tendencia}"
PYTHON="${PYTHON:-python3}"

echo "========================================================"
echo "  INSTALL SERVICE: ${SERVICE_NAME}"
echo "  App dir: ${APP_DIR}"
echo "========================================================"

# ── Sistema ────────────────────────────────────────────────────────────────
echo "[1/5] Verificando Python..."
${PYTHON} --version

# ── Venv ──────────────────────────────────────────────────────────────────
echo "[2/5] Criando venv..."
cd "${APP_DIR}"
${PYTHON} -m venv venv
source venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q

# ── Diretórios ─────────────────────────────────────────────────────────────
echo "[3/5] Criando diretórios..."
mkdir -p logs data

# ── Serviço ─────────────────────────────────────────────────────────────────
echo "[4/5] Instalando serviço systemd..."
SERVICE_FILE="${APP_DIR}/infra/deploy/bot-tendencia.service"

if [ ! -f "${SERVICE_FILE}" ]; then
    echo "ERRO: Arquivo de serviço não encontrado: ${SERVICE_FILE}"
    exit 1
fi

# Substitui APP_DIR no template do serviço
sed "s|APP_DIR_PLACEHOLDER|${APP_DIR}|g" "${SERVICE_FILE}" \
    > /tmp/${SERVICE_NAME}.service

sudo mv /tmp/${SERVICE_NAME}.service /etc/systemd/system/${SERVICE_NAME}.service
sudo systemctl daemon-reload
sudo systemctl enable "${SERVICE_NAME}"

echo "[5/5] Serviço instalado e habilitado."
echo ""
echo "Comandos:"
echo "  sudo systemctl start ${SERVICE_NAME}"
echo "  sudo systemctl status ${SERVICE_NAME}"
echo "  sudo journalctl -u ${SERVICE_NAME} -f"
