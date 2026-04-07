#!/usr/bin/env bash
# run_paper.sh - Inicia o bot em modo PAPER (sem ordens reais)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${PROJECT_ROOT}"

# Garante venv
if [ ! -d "venv" ]; then
    echo "[run_paper] Criando venv..."
    python3 -m venv venv
fi

source venv/bin/activate
pip install -q -r requirements.txt

# Força modo paper — sobrescreve qualquer .env
export LIVE_MODE=false
unset LIVE_MODE_CONFIRMED

echo ""
echo "========================================================"
echo "  BOT TENDENCIA — PAPER MODE"
echo "  Symbol: ${SYMBOL:-ETH}"
echo "  Trade size: ${TRADE_SIZE_USD:-50} USD"
echo "========================================================"
echo ""

python -m src.main
