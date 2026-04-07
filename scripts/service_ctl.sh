#!/usr/bin/env bash
# service_ctl.sh - Controle do serviço systemd do bot
SERVICE="${SYSTEMD_SERVICE_NAME:-bot-tendencia}"

usage() {
    echo "Usage: $0 {start|stop|restart|status|logs|tail}"
    exit 1
}

case "${1:-}" in
    start)
        sudo systemctl start "${SERVICE}"
        echo "Serviço ${SERVICE} iniciado."
        ;;
    stop)
        sudo systemctl stop "${SERVICE}"
        echo "Serviço ${SERVICE} parado."
        ;;
    restart)
        sudo systemctl restart "${SERVICE}"
        echo "Serviço ${SERVICE} reiniciado."
        ;;
    status)
        sudo systemctl status "${SERVICE}" --no-pager -l
        ;;
    logs)
        sudo journalctl -u "${SERVICE}" --no-pager -n 200
        ;;
    tail)
        sudo journalctl -u "${SERVICE}" -f
        ;;
    *)
        usage
        ;;
esac
