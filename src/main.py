"""
main.py - Loop principal do bot de tendência.
Bootstrap, orquestração, graceful shutdown.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Optional

# Garante que o root do projeto está no path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.binance_feed import BinanceFeed
from src.config import Config
from src.execution_engine import ExecutionEngine
from src.hyperliquid_client import HyperliquidClient
from src.risk_manager import RiskManager
from src.signal_engine import SignalEngine
from src.state import BotPhase, BotState, SignalClass
from src.telemetry import Telemetry, setup_logging

log = logging.getLogger(__name__)

# ── Frequências de ciclo ──────────────────────────────────────────────────────
CYCLE_INTERVAL_S = 0.05          # 50ms por ciclo principal
HL_POLL_INTERVAL_S = 0.2         # poll do book HL a cada 200ms
RECONCILE_INTERVAL_S = 30.0      # reconciliação a cada 30s


class Bot:
    def __init__(self) -> None:
        self._state = BotState()
        self._tel = Telemetry()
        self._feed = BinanceFeed()
        self._hl = HyperliquidClient()
        self._signal_engine = SignalEngine(self._feed)
        self._risk = RiskManager(self._state, self._feed, self._hl)
        self._exec = ExecutionEngine(
            self._state, self._feed, self._hl, self._risk,
            self._signal_engine, self._tel,
        )

        self._running = False
        self._last_hl_poll: float = 0.0
        self._last_reconcile: float = 0.0
        self._startup_ts: float = 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # Bootstrap
    # ─────────────────────────────────────────────────────────────────────────

    async def start(self) -> None:
        self._startup_ts = time.time()
        log.info("=" * 65)
        log.info("BOT TENDENCIA iniciando | symbol=%s mode=%s",
                 Config.SYMBOL, "LIVE" if Config.LIVE_MODE else "PAPER")
        log.info("Config: %s", Config.summary())
        log.info("=" * 65)

        Config.validate()

        Path(Config.DATA_DIR).mkdir(parents=True, exist_ok=True)
        Path("logs").mkdir(parents=True, exist_ok=True)

        # Instala handlers de shutdown
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._handle_shutdown)
            except (NotImplementedError, OSError):
                # Windows não suporta add_signal_handler
                signal.signal(sig, lambda *_: self._handle_shutdown())

        self._running = True

        # Inicializa HL client
        await self._hl.initialize()
        # Primeiro poll de book e reconciliação
        await self._hl.fetch_best_bid_ask()
        await self._exec.reconcile()
        self._last_reconcile = time.time()

        log.info("Bootstrap completo. Iniciando tasks...")

        await asyncio.gather(
            self._run_feed(),
            self._run_hl_poller(),
            self._run_main_loop(),
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Tasks concorrentes
    # ─────────────────────────────────────────────────────────────────────────

    async def _run_feed(self) -> None:
        """Task dedicada ao websocket da Binance."""
        try:
            await self._feed.start()
        except Exception as exc:
            log.critical("Feed Binance crashed: %s", exc, exc_info=True)
            self._running = False

    async def _run_hl_poller(self) -> None:
        """Poll periódico do book da Hyperliquid."""
        while self._running:
            try:
                await self._hl.fetch_best_bid_ask()
                self._state.hl_feed_last_ts = time.time()
            except Exception as exc:
                log.warning("HL poll falhou: %s", exc)
                self._state.reconnects_hl += 1
            await asyncio.sleep(HL_POLL_INTERVAL_S)

    async def _run_main_loop(self) -> None:
        """Loop de decisão principal."""
        # Aguarda feed Binance ter dados
        log.info("Aguardando feed Binance...")
        for _ in range(100):
            if self._feed.is_alive():
                break
            await asyncio.sleep(0.1)

        if not self._feed.is_alive():
            log.error("Feed Binance não ficou vivo após 10s. Abortando.")
            self._running = False
            return

        log.info("Feed Binance ativo. Loop de decisão iniciado.")

        while self._running:
            cycle_start = time.time()
            try:
                await self._cycle()
            except Exception as exc:
                self._state.errors_total += 1
                log.error("Erro no ciclo: %s", exc, exc_info=True)
                self._tel.log_error("cycle_error", str(exc))

            elapsed = time.time() - cycle_start
            sleep_time = max(0, CYCLE_INTERVAL_S - elapsed)
            await asyncio.sleep(sleep_time)

        await self._shutdown()

    # ─────────────────────────────────────────────────────────────────────────
    # Ciclo de decisão
    # ─────────────────────────────────────────────────────────────────────────

    async def _cycle(self) -> None:
        self._state.cycles_total += 1

        # ── Kill switch via arquivo ────────────────────────────────────────────
        if os.path.exists(Config.KILL_SWITCH_FILE):
            if not self._state.kill_switch_active:
                log.critical("KILL SWITCH detectado. Parando bot.")
                self._state.kill_switch_active = True
                self._state.halt_reason = "kill_switch_file"
                if self._state.has_open_position():
                    await self._exec.close_position(
                        __import__("src.state", fromlist=["ExitReason"]).ExitReason.MANUAL
                    )
                self._running = False
            return

        # ── Reconciliação periódica ────────────────────────────────────────────
        if time.time() - self._last_reconcile >= RECONCILE_INTERVAL_S:
            await self._exec.reconcile()
            self._last_reconcile = time.time()

        # ── Cooldown: só avança se idle ────────────────────────────────────────
        if self._state.phase == BotPhase.COOLDOWN:
            if not self._state.is_in_cooldown():
                self._state.phase = BotPhase.IDLE
                log.debug("Cooldown encerrado.")
            return

        # ── Monitorar posição aberta ───────────────────────────────────────────
        if self._state.phase == BotPhase.IN_POSITION:
            await self._exec.monitor_position()
            return

        # ── Fase IDLE: avaliar entrada ─────────────────────────────────────────
        if self._state.phase != BotPhase.IDLE:
            return

        signal = self._signal_engine.compute()
        if signal is None:
            return

        bid_hl, ask_hl = self._hl.cached_bid_ask()
        can_enter_decision = self._risk.can_enter(signal)
        can_enter = can_enter_decision.allowed
        block_reason = can_enter_decision.reason

        # Log de ciclo (amostragem a cada 10 ciclos para não encher o DB)
        if self._state.cycles_total % 10 == 0:
            self._tel.log_cycle(
                state=self._state,
                signal=signal,
                bid_hl=bid_hl,
                ask_hl=ask_hl,
                can_enter=can_enter,
                block_reason=block_reason,
            )

        if not can_enter:
            if block_reason not in ("signal_neutral", "ok"):
                log.debug("Entrada bloqueada: %s", block_reason)
            return

        # ── Confirmação de sinal (debounce) ────────────────────────────────────
        if not self._confirm_signal(signal):
            return

        # Revalida sinal antes de executar
        fresh_signal = self._signal_engine.compute()
        if fresh_signal is None or fresh_signal.signal_class != signal.signal_class:
            log.debug("Sinal mudou antes da execução. Cancelando entrada.")
            self._state.reset_signal_tracking()
            return

        # Última validação de risco com sinal fresco
        final_decision = self._risk.can_enter(fresh_signal)
        if not final_decision.allowed:
            log.debug("Entrada bloqueada na validação final: %s", final_decision.reason)
            self._state.reset_signal_tracking()
            return

        log.info(
            "SINAL CONFIRMADO | class=%s score_long=%.2f score_short=%.2f",
            signal.signal_class.value,
            signal.score_long,
            signal.score_short,
        )

        success = await self._exec.open_position(fresh_signal)
        if success:
            self._state.reset_signal_tracking()
        else:
            log.warning("open_position retornou False. Resetando sinal.")
            self._state.reset_signal_tracking()

    def _confirm_signal(self, signal) -> bool:
        """
        Debounce: sinal precisa persistir por SIGNAL_CONFIRMATION_MS
        com a mesma classe antes de acionar entrada.
        """
        now = time.time()
        last = self._state.last_signal

        # Sinal mudou de classe: reinicia contagem
        if last is None or last.signal_class != signal.signal_class:
            self._state.last_signal = signal
            self._state.signal_first_seen_ts = now
            self._state.signal_confirmed = False
            return False

        # Tempo mínimo de confirmação
        elapsed_ms = (now - self._state.signal_first_seen_ts) * 1000
        if elapsed_ms >= Config.SIGNAL_CONFIRMATION_MS:
            if not self._state.signal_confirmed:
                self._state.signal_confirmed = True
                log.debug(
                    "Sinal confirmado após %.0fms | class=%s",
                    elapsed_ms, signal.signal_class.value,
                )
            return True

        self._state.last_signal = signal
        return False

    # ─────────────────────────────────────────────────────────────────────────
    # Shutdown
    # ─────────────────────────────────────────────────────────────────────────

    def _handle_shutdown(self) -> None:
        log.info("Sinal de shutdown recebido.")
        self._running = False

    async def _shutdown(self) -> None:
        log.info("Iniciando graceful shutdown...")

        if self._state.has_open_position():
            log.warning("Posição aberta no shutdown! Fechando...")
            from src.state import ExitReason
            await self._exec.close_position(ExitReason.MANUAL)

        # Reconciliação final
        await self._exec.reconcile()

        self._feed.stop()
        await self._hl.close()
        self._tel.close()

        uptime = time.time() - self._startup_ts
        log.info(
            "Bot encerrado | uptime=%.0fs trades=%d errors=%d daily_pnl=%.4f",
            uptime,
            self._state.trades_total,
            self._state.errors_total,
            self._state.daily_pnl_usd,
        )


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    setup_logging(Config.LOG_LEVEL)

    # Cria diretório de dados se necessário
    Path(Config.DATA_DIR).mkdir(parents=True, exist_ok=True)

    bot = Bot()
    try:
        asyncio.run(bot.start())
    except KeyboardInterrupt:
        log.info("KeyboardInterrupt. Encerrando.")
    except Exception as exc:
        log.critical("Erro fatal: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
