"""
config.py - Leitura, validação e defaults de todas as variáveis de ambiente.
Falha rápido se variável crítica estiver ausente no modo live.
"""
import os
import sys
import logging
from pathlib import Path
from dotenv import load_dotenv

# Carrega .env se existir
_env_path = Path(__file__).parent.parent / ".env"
if _env_path.exists():
    load_dotenv(dotenv_path=_env_path)

log = logging.getLogger(__name__)


def _get(key: str, default=None, required: bool = False):
    val = os.environ.get(key, default)
    if required and (val is None or val == ""):
        raise EnvironmentError(f"Variável de ambiente obrigatória ausente: {key}")
    return val


def _get_bool(key: str, default: bool = False) -> bool:
    val = os.environ.get(key, str(default)).strip().lower()
    return val in ("1", "true", "yes", "on")


def _get_int(key: str, default: int = 0) -> int:
    return int(os.environ.get(key, str(default)))


def _get_float(key: str, default: float = 0.0) -> float:
    return float(os.environ.get(key, str(default)))


class Config:
    # ── Ambiente ──────────────────────────────────────────────────────────────
    APP_ENV: str = _get("APP_ENV", "development")
    LIVE_MODE: bool = _get_bool("LIVE_MODE", False)

    # ── Ativo ─────────────────────────────────────────────────────────────────
    SYMBOL: str = _get("SYMBOL", "ETH")            # ETH ou BTC
    TRADE_SIZE_USD: float = _get_float("TRADE_SIZE_USD", 50.0)

    # ── Binance ───────────────────────────────────────────────────────────────
    BINANCE_WS_BASE: str = _get("BINANCE_WS_BASE", "wss://stream.binance.com:9443/stream")
    BINANCE_SYMBOL: str = f"{SYMBOL.lower()}usdt"  # ethusdt / btcusdt

    # ── Hyperliquid ───────────────────────────────────────────────────────────
    HL_API_URL: str = _get("HL_API_URL", "https://api.hyperliquid.xyz")
    HL_PRIVATE_KEY: str = _get("HL_PRIVATE_KEY", "")
    HL_ACCOUNT_ADDRESS: str = _get("HL_ACCOUNT_ADDRESS", "")

    # ── Parâmetros de sinal ───────────────────────────────────────────────────
    LONG_SCORE_THRESHOLD: float = _get_float("LONG_SCORE_THRESHOLD", 3.0)
    SHORT_SCORE_THRESHOLD: float = _get_float("SHORT_SCORE_THRESHOLD", 3.0)
    IMBALANCE_THRESHOLD: float = _get_float("IMBALANCE_THRESHOLD", 0.15)
    MICROPRICE_OFFSET_THRESHOLD_BPS: float = _get_float("MICROPRICE_OFFSET_THRESHOLD_BPS", 0.5)
    MID_DELTA_THRESHOLD_BPS: float = _get_float("MID_DELTA_THRESHOLD_BPS", 0.5)
    MID_SLOPE_THRESHOLD: float = _get_float("MID_SLOPE_THRESHOLD", 0.0002)
    TRADE_DELTA_THRESHOLD: float = _get_float("TRADE_DELTA_THRESHOLD", 0.2)
    SIGNAL_CONFIRMATION_MS: int = _get_int("SIGNAL_CONFIRMATION_MS", 300)

    # ── Parâmetros de saída ───────────────────────────────────────────────────
    TP_BPS: float = _get_float("TP_BPS", 6.0)
    SL_BPS: float = _get_float("SL_BPS", 4.0)
    MAX_HOLD_MS: int = _get_int("MAX_HOLD_MS", 5000)

    # ── Gestão de risco ───────────────────────────────────────────────────────
    MAX_CHASE_BPS: float = _get_float("MAX_CHASE_BPS", 3.0)
    MAX_DAILY_LOSS_USD: float = _get_float("MAX_DAILY_LOSS_USD", 20.0)
    MAX_CONSECUTIVE_LOSSES: int = _get_int("MAX_CONSECUTIVE_LOSSES", 3)
    COOLDOWN_AFTER_LOSS_MS: int = _get_int("COOLDOWN_AFTER_LOSS_MS", 10000)
    MAX_TRADES_PER_MINUTE: int = _get_int("MAX_TRADES_PER_MINUTE", 4)
    MIN_TIME_BETWEEN_ENTRIES_MS: int = _get_int("MIN_TIME_BETWEEN_ENTRIES_MS", 2000)
    MAX_STALE_FEED_MS_BINANCE: int = _get_int("MAX_STALE_FEED_MS_BINANCE", 3000)
    MAX_STALE_FEED_MS_HL: int = _get_int("MAX_STALE_FEED_MS_HL", 5000)
    MAX_SLIPPAGE_BPS_ENTRY: float = _get_float("MAX_SLIPPAGE_BPS_ENTRY", 5.0)
    MAX_SPREAD_BPS_HL: float = _get_float("MAX_SPREAD_BPS_HL", 8.0)

    # ── Infra / logs ─────────────────────────────────────────────────────────
    LOG_LEVEL: str = _get("LOG_LEVEL", "INFO")
    SQLITE_PATH: str = _get("SQLITE_PATH", "data/telemetry.db")
    DATA_DIR: str = _get("DATA_DIR", "data")
    KILL_SWITCH_FILE: str = _get("KILL_SWITCH_FILE", "KILL_SWITCH")

    # ── Systemd ───────────────────────────────────────────────────────────────
    SYSTEMD_SERVICE_NAME: str = _get("SYSTEMD_SERVICE_NAME", "bot-tendencia")

    @classmethod
    def validate(cls) -> None:
        """Valida configuração. No modo live, exige variáveis críticas."""
        if cls.LIVE_MODE:
            log.warning("=" * 60)
            log.warning("LIVE MODE ATIVADO — ordens reais serão enviadas!")
            log.warning("=" * 60)

            if not cls.HL_PRIVATE_KEY:
                raise EnvironmentError("HL_PRIVATE_KEY obrigatório no modo live.")
            if not cls.HL_ACCOUNT_ADDRESS:
                raise EnvironmentError("HL_ACCOUNT_ADDRESS obrigatório no modo live.")
            if cls.TRADE_SIZE_USD <= 0:
                raise ValueError("TRADE_SIZE_USD deve ser > 0.")
            if cls.MAX_DAILY_LOSS_USD <= 0:
                raise ValueError("MAX_DAILY_LOSS_USD deve ser > 0.")

            # Confirmação extra anti-acidente
            confirm = os.environ.get("LIVE_MODE_CONFIRMED", "").strip().lower()
            if confirm != "yes_i_know":
                raise EnvironmentError(
                    "Para ativar LIVE_MODE, defina também: "
                    "LIVE_MODE_CONFIRMED=yes_i_know"
                )

        if cls.TP_BPS <= 0 or cls.SL_BPS <= 0:
            raise ValueError("TP_BPS e SL_BPS devem ser > 0.")
        if cls.TRADE_SIZE_USD < 1:
            raise ValueError("TRADE_SIZE_USD deve ser >= 1.")

        log.info(
            "Config validada | env=%s live=%s symbol=%s size_usd=%.2f",
            cls.APP_ENV, cls.LIVE_MODE, cls.SYMBOL, cls.TRADE_SIZE_USD,
        )

    @classmethod
    def summary(cls) -> dict:
        return {
            "app_env": cls.APP_ENV,
            "live_mode": cls.LIVE_MODE,
            "symbol": cls.SYMBOL,
            "trade_size_usd": cls.TRADE_SIZE_USD,
            "tp_bps": cls.TP_BPS,
            "sl_bps": cls.SL_BPS,
            "max_hold_ms": cls.MAX_HOLD_MS,
            "max_daily_loss_usd": cls.MAX_DAILY_LOSS_USD,
        }
