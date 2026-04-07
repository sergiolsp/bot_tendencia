#!/usr/bin/env bash
# deploy.sh - Publica o bot na VM AWS existente via SSH/rsync
# Uso: bash deploy.sh <HOST> <SSH_USER> <SSH_KEY> <APP_DIR>
set -euo pipefail

HOST="${1:-}"
SSH_USER="${2:-ubuntu}"
SSH_KEY="${3:-~/.ssh/id_rsa}"
APP_DIR="${4:-/opt/bot_tendencia}"

if [ -z "${HOST}" ]; then
    echo "Uso: $0 <HOST> <SSH_USER> <SSH_KEY> <APP_DIR>"
    echo "Exemplo: $0 1.2.3.4 ubuntu ~/.ssh/key.pem /opt/bot_tendencia"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

SSH_OPTS="-i ${SSH_KEY} -o StrictHostKeyChecking=no -o ConnectTimeout=15"

echo ""
echo "========================================================"
echo "  DEPLOY: bot_tendencia"
echo "  Host   : ${SSH_USER}@${HOST}"
echo "  App dir: ${APP_DIR}"
echo "========================================================"
echo ""

# ── 1. Cria diretório remoto ──────────────────────────────────────────────
echo "[1/7] Criando diretório remoto..."
ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "sudo mkdir -p ${APP_DIR} && sudo chown ${SSH_USER}:${SSH_USER} ${APP_DIR}"

# ── 2. Sincroniza código (exclui venv, logs, data, .env) ─────────────────
echo "[2/7] Sincronizando código..."
rsync -av --delete \
    -e "ssh ${SSH_OPTS}" \
    --exclude='.git/' \
    --exclude='venv/' \
    --exclude='logs/' \
    --exclude='data/' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    --exclude='.env' \
    --exclude='*.db' \
    --exclude='KILL_SWITCH' \
    --exclude='.terraform/' \
    --exclude='terraform.tfvars' \
    "${PROJECT_ROOT}/" \
    "${SSH_USER}@${HOST}:${APP_DIR}/"

# ── 3. Copia .env se existir ──────────────────────────────────────────────
if [ -f "${PROJECT_ROOT}/.env" ]; then
    echo "[3/7] Copiando .env..."
    scp ${SSH_OPTS} "${PROJECT_ROOT}/.env" "${SSH_USER}@${HOST}:${APP_DIR}/.env"
    ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "chmod 600 ${APP_DIR}/.env"
else
    echo "[3/7] .env local não encontrado. Pulando. (Configure manualmente na VM)"
fi

# ── 4. Instala dependências ────────────────────────────────────────────────
echo "[4/7] Instalando dependências Python..."
ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "
    cd ${APP_DIR}
    python3 -m venv venv
    source venv/bin/activate
    pip install --upgrade pip -q
    pip install -r requirements.txt -q
    mkdir -p logs data
"

# ── 5. Instala serviço systemd ────────────────────────────────────────────
echo "[5/7] Instalando serviço systemd..."
scp ${SSH_OPTS} \
    "${PROJECT_ROOT}/infra/deploy/bot-tendencia.service" \
    "${SSH_USER}@${HOST}:/tmp/bot-tendencia.service"

ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "
    sudo mv /tmp/bot-tendencia.service /etc/systemd/system/bot-tendencia.service
    sudo systemctl daemon-reload
    sudo systemctl enable bot-tendencia
"

# ── 6. Torna scripts executáveis ─────────────────────────────────────────
echo "[6/7] Corrigindo permissões de scripts..."
ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "
    chmod +x ${APP_DIR}/scripts/*.sh
    chmod +x ${APP_DIR}/infra/deploy/*.sh
"

# ── 7. Reinicia serviço ───────────────────────────────────────────────────
echo "[7/7] Reiniciando serviço..."
ssh ${SSH_OPTS} "${SSH_USER}@${HOST}" "
    sudo systemctl restart bot-tendencia
    sleep 3
    sudo systemctl status bot-tendencia --no-pager -l
"

echo ""
echo "========================================================"
echo "  Deploy concluído!"
echo "  Logs: ssh ${SSH_USER}@${HOST} 'sudo journalctl -u bot-tendencia -f'"
echo "========================================================"
