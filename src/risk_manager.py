"""
risk_manager.py - Todas as validações de risco antes de entrar ou sair.
Centraliza checks, bloqueios, cooldown e limites.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Optional

from src.binance_feed import BinanceFeed
from src.config import Config
from src.hyperliquid_client import HyperliquidClient
from src.state import BotState, SignalClass, SignalSnapshot

log = logging.getLogger(__name__)


@dataclass
class EntryDecision:
    allowed: bool
    reason: str = ""


class RiskManager:
    def __init__(
        self,
        state: BotState,
        feed: BinanceFeed,
        hl: HyperliquidClient,
    ) -> None:
        self._state = state
        self._feed = feed
        self._hl = hl

    # ─────────────────────────────────────────────────────────────────────────
    # Check principal de entrada
    # ─────────────────────────────────────────────────────────────────────────

    def can_enter(self, signal: SignalSnapshot) -> EntryDecision:
        """
        Executa todos os checks em ordem de custo (baratos primeiro).
        Retorna no primeiro bloqueio encontrado.
        """
        checks = [
            self._check_kill_switch,
            self._check_halted,
            self._check_daily_loss,
            self._check_cooldown,
            self._check_consecutive_losses,
            self._check_trades_per_minute,
            self._check_min_time_between,
            self._check_single_position,
            self._check_binance_feed_alive,
            self._check_hl_feed_alive,
            self._check_signal_neutral,
            self._check_hl_spread,
            self._check_chase,
        ]

        for fn in checks:
            decision = fn(signal)
            if not decision.allowed:
                return decision

        return EntryDecision(allowed=True, reason="ok")

    # ─────────────────────────────────────────────────────────────────────────
    # Checks individuais
    # ─────────────────────────────────────────────────────────────────────────

    def _check_kill_switch(self, _: SignalSnapshot) -> EntryDecision:
        import os
        ks_file = Config.KILL_SWITCH_FILE
        if self._state.kill_switch_active:
            return EntryDecision(False, "kill_switch_active")
        if os.path.exists(ks_file):
            self._state.kill_switch_active = True
            log.critical("KILL SWITCH ativado via arquivo %s", ks_file)
            return EntryDecision(False, f"kill_switch_file:{ks_file}")
        return EntryDecision(True)

    def _check_halted(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.halted():
            return EntryDecision(False, f"bot_halted:{self._state.halt_reason}")
        return EntryDecision(True)

    def _check_daily_loss(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.daily_pnl_usd <= -abs(Config.MAX_DAILY_LOSS_USD):
            msg = (
                f"daily_loss_limit | pnl={self._state.daily_pnl_usd:.2f} "
                f"limit={Config.MAX_DAILY_LOSS_USD}"
            )
            log.warning(msg)
            return EntryDecision(False, msg)
        return EntryDecision(True)

    def _check_cooldown(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.is_in_cooldown():
            secs = self._state.seconds_in_cooldown()
            return EntryDecision(False, f"cooldown:{secs:.1f}s_remaining")
        return EntryDecision(True)

    def _check_consecutive_losses(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.consecutive_losses >= Config.MAX_CONSECUTIVE_LOSSES:
            return EntryDecision(
                False,
                f"consecutive_losses:{self._state.consecutive_losses}>={Config.MAX_CONSECUTIVE_LOSSES}",
            )
        return EntryDecision(True)

    def _check_trades_per_minute(self, _: SignalSnapshot) -> EntryDecision:
        count = self._state.trades_in_last_minute()
        if count >= Config.MAX_TRADES_PER_MINUTE:
            return EntryDecision(False, f"max_trades_per_minute:{count}")
        return EntryDecision(True)

    def _check_min_time_between(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.last_entry_ts > 0:
            elapsed_ms = (time.time() - self._state.last_entry_ts) * 1000
            if elapsed_ms < Config.MIN_TIME_BETWEEN_ENTRIES_MS:
                remaining = Config.MIN_TIME_BETWEEN_ENTRIES_MS - elapsed_ms
                return EntryDecision(False, f"min_time_between:{remaining:.0f}ms_remaining")
        return EntryDecision(True)

    def _check_single_position(self, _: SignalSnapshot) -> EntryDecision:
        if self._state.has_open_position():
            return EntryDecision(False, "position_already_open")
        if not self._state.position_reconciled:
            return EntryDecision(False, "position_not_reconciled")
        return EntryDecision(True)

    def _check_binance_feed_alive(self, _: SignalSnapshot) -> EntryDecision:
        if not self._feed.is_alive():
            stale = self._feed.staleness_ms()
            return EntryDecision(False, f"binance_feed_stale:{stale:.0f}ms")
        return EntryDecision(True)

    def _check_hl_feed_alive(self, _: SignalSnapshot) -> EntryDecision:
        if not self._hl.is_book_alive():
            stale = self._hl.book_staleness_ms()
            return EntryDecision(False, f"hl_feed_stale:{stale:.0f}ms")
        return EntryDecision(True)

    def _check_signal_neutral(self, signal: SignalSnapshot) -> EntryDecision:
        if signal.signal_class == SignalClass.NEUTRAL:
            return EntryDecision(False, "signal_neutral")
        return EntryDecision(True)

    def _check_hl_spread(self, _: SignalSnapshot) -> EntryDecision:
        bid, ask = self._hl.cached_bid_ask()
        if bid <= 0 or ask <= 0:
            return EntryDecision(False, "hl_no_book")
        mid = (bid + ask) / 2
        spread_bps = (ask - bid) / mid * 10_000
        if spread_bps > Config.MAX_SPREAD_BPS_HL:
            return EntryDecision(False, f"hl_spread_too_wide:{spread_bps:.1f}bps")
        return EntryDecision(True)

    def _check_chase(self, signal: SignalSnapshot) -> EntryDecision:
        """
        Verifica se a HL já andou demais desde o momento do sinal.
        Compara mid da Binance no sinal com mid atual da HL.
        """
        bid, ask = self._hl.cached_bid_ask()
        if bid <= 0 or ask <= 0:
            return EntryDecision(True)   # sem dados, deixa passar (spread check já bloqueou)

        hl_mid = (bid + ask) / 2
        signal_mid = signal.mid

        if signal_mid <= 0:
            return EntryDecision(True)

        move_bps = abs(hl_mid - signal_mid) / signal_mid * 10_000
        if move_bps > Config.MAX_CHASE_BPS:
            return EntryDecision(
                False, f"chase_too_late:{move_bps:.1f}bps>{Config.MAX_CHASE_BPS}bps"
            )
        return EntryDecision(True)

    # ─────────────────────────────────────────────────────────────────────────
    # Parâmetros de saída
    # ─────────────────────────────────────────────────────────────────────────

    def compute_tp_sl(
        self, side: str, entry_px: float
    ) -> tuple[float, float, float]:
        """Retorna (tp_px, sl_px, timeout_ts)."""
        tp_bps = Config.TP_BPS / 10_000
        sl_bps = Config.SL_BPS / 10_000

        if side == "long":
            tp_px = entry_px * (1 + tp_bps)
            sl_px = entry_px * (1 - sl_bps)
        else:
            tp_px = entry_px * (1 - tp_bps)
            sl_px = entry_px * (1 + sl_bps)

        timeout_ts = time.time() + Config.MAX_HOLD_MS / 1000
        return tp_px, sl_px, timeout_ts

    # ─────────────────────────────────────────────────────────────────────────
    # Post-trade
    # ─────────────────────────────────────────────────────────────────────────

    def record_trade_result(self, net_pnl: float) -> None:
        self._state.daily_pnl_usd += net_pnl
        self._state.trades_total += 1
        self._state.record_trade_ts()
        self._state.last_entry_ts = 0.0

        if net_pnl < 0:
            self._state.consecutive_losses += 1
            if self._state.consecutive_losses >= Config.MAX_CONSECUTIVE_LOSSES:
                log.warning(
                    "MAX CONSECUTIVE LOSSES atingido (%d). Entrando em cooldown.",
                    self._state.consecutive_losses,
                )
            self._state.enter_cooldown(Config.COOLDOWN_AFTER_LOSS_MS)
        else:
            self._state.consecutive_losses = 0

        log.info(
            "Trade registrado | net_pnl=%.4f daily_pnl=%.4f consecutive_losses=%d",
            net_pnl,
            self._state.daily_pnl_usd,
            self._state.consecutive_losses,
        )

    def check_signal_still_valid(
        self, original: SignalSnapshot, current: Optional[SignalSnapshot]
    ) -> bool:
        """Verifica se o sinal ainda existe antes de enviar ordem."""
        if current is None:
            return False
        return current.signal_class == original.signal_class
