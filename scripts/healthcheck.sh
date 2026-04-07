#!/usr/bin/env bash
# healthcheck.sh - Verifica saúde do serviço bot-tendencia
set -euo pipefail

SERVICE="${SYSTEMD_SERVICE_NAME:-bot-tendencia}"
DB_PATH="${SQLITE_PATH:-data/telemetry.db}"
MAX_STALE_SECONDS=60

echo "=== Healthcheck: ${SERVICE} ==="

# ── 1. Status do serviço systemd ──────────────────────────────────────────
if command -v systemctl &>/dev/null; then
    if systemctl is-active --quiet "${SERVICE}"; then
        echo "[OK] Serviço systemd ativo: ${SERVICE}"
    else
        echo "[FAIL] Serviço systemd não está rodando: ${SERVICE}"
        systemctl status "${SERVICE}" --no-pager -l 2>/dev/null || true
        exit 1
    fi
else
    echo "[SKIP] systemctl não disponível"
fi

# ── 2. Processo Python vivo ───────────────────────────────────────────────
if pgrep -f "src.main" > /dev/null 2>&1; then
    echo "[OK] Processo Python bot ativo"
else
    echo "[WARN] Processo Python bot não encontrado via pgrep"
fi

# ── 3. DB de telemetria existe e tem atividade recente ────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [ -f "${PROJECT_ROOT}/${DB_PATH}" ]; then
    MODIFIED=$(stat -c %Y "${PROJECT_ROOT}/${DB_PATH}" 2>/dev/null || stat -f %m "${PROJECT_ROOT}/${DB_PATH}" 2>/dev/null || echo 0)
    NOW=$(date +%s)
    AGE=$((NOW - MODIFIED))
    if [ "${AGE}" -le "${MAX_STALE_SECONDS}" ]; then
        echo "[OK] DB de telemetria atualizado há ${AGE}s"
    else
        echo "[WARN] DB de telemetria não atualizado há ${AGE}s (limite=${MAX_STALE_SECONDS}s)"
    fi
else
    echo "[WARN] DB de telemetria não encontrado: ${PROJECT_ROOT}/${DB_PATH}"
fi

# ── 4. Kill switch ativado? ────────────────────────────────────────────────
KS_FILE="${KILL_SWITCH_FILE:-KILL_SWITCH}"
if [ -f "${PROJECT_ROOT}/${KS_FILE}" ]; then
    echo "[CRITICAL] KILL SWITCH ATIVO: ${KS_FILE} existe!"
    exit 2
else
    echo "[OK] Kill switch inativo"
fi

echo ""
echo "=== Healthcheck completo ==="
