#!/usr/bin/env bash
# run_live.sh - Inicia o bot em modo LIVE (ordens reais na Hyperliquid)
# ATENÇÃO: este script envia ordens REAIS. Confirme todas as variáveis antes.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${PROJECT_ROOT}"

# ── Verificações de segurança ──────────────────────────────────────────────

if [ ! -f ".env" ]; then
    echo "[ERRO] Arquivo .env não encontrado em ${PROJECT_ROOT}/.env"
    echo "Copie .env.example para .env e configure as variáveis."
    exit 1
fi

# Carrega .env
set -o allexport
source .env
set +o allexport

if [ "${LIVE_MODE:-false}" != "true" ]; then
    echo "[ERRO] LIVE_MODE não está definido como 'true' no .env"
    exit 1
fi

if [ "${LIVE_MODE_CONFIRMED:-}" != "yes_i_know" ]; then
    echo "[ERRO] LIVE_MODE_CONFIRMED não está definido como 'yes_i_know' no .env"
    echo "Adicione ao .env:  LIVE_MODE_CONFIRMED=yes_i_know"
    exit 1
fi

if [ -z "${HL_PRIVATE_KEY:-}" ]; then
    echo "[ERRO] HL_PRIVATE_KEY não definida"
    exit 1
fi

if [ -z "${HL_ACCOUNT_ADDRESS:-}" ]; then
    echo "[ERRO] HL_ACCOUNT_ADDRESS não definida"
    exit 1
fi

# ── Aviso final ────────────────────────────────────────────────────────────
echo ""
echo "========================================================"
echo "  BOT TENDENCIA — ⚠️  LIVE MODE — ORDENS REAIS"
echo "  Symbol  : ${SYMBOL:-ETH}"
echo "  Size USD: ${TRADE_SIZE_USD:-50}"
echo "  Max loss: ${MAX_DAILY_LOSS_USD:-20} USD/dia"
echo "========================================================"
echo ""
echo "Iniciando em 5 segundos... Ctrl+C para cancelar."
sleep 5

# Garante venv
if [ ! -d "venv" ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install -q -r requirements.txt

python -m src.main
