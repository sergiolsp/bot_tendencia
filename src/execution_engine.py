"""
execution_engine.py - Abertura e encerramento de posições na Hyperliquid.
Reconcilia estado, trata parciais, monitora saídas (TP/SL/timeout/invalidação).
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Optional

from src.binance_feed import BinanceFeed
from src.config import Config
from src.hyperliquid_client import HyperliquidClient
from src.risk_manager import RiskManager
from src.signal_engine import SignalEngine
from src.state import (
    BotPhase,
    BotState,
    ExitReason,
    OpenTrade,
    SignalClass,
    SignalSnapshot,
)
from src.telemetry import Telemetry

log = logging.getLogger(__name__)


@dataclass
class TradeResult:
    exit_reason: ExitReason
    exit_px: float
    gross_pnl: float
    fees_estimated: float
    exit_time: float
    binance_move_bps: float
    hl_move_bps: float
    latency_decision_ms: float = 0
    latency_send_ms: float = 0
    latency_fill_ms: float = 0


class ExecutionEngine:
    """
    Orquestra abertura e saída de trades.
    Paper mode: simula tudo, sem ordem real.
    Live mode: envia ordens reais via HyperliquidClient.
    """

    def __init__(
        self,
        state: BotState,
        feed: BinanceFeed,
        hl: HyperliquidClient,
        risk: RiskManager,
        signal_engine: SignalEngine,
        telemetry: Telemetry,
    ) -> None:
        self._state = state
        self._feed = feed
        self._hl = hl
        self._risk = risk
        self._signal_engine = signal_engine
        self._tel = telemetry

    # ─────────────────────────────────────────────────────────────────────────
    # Abertura de posição
    # ─────────────────────────────────────────────────────────────────────────

    async def open_position(self, signal: SignalSnapshot) -> bool:
        """
        Abre posição com base no sinal.
        Retorna True se entrada foi confirmada.
        """
        decision_ts = time.time()
        side = "long" if signal.signal_class == SignalClass.LONG else "short"

        bid, ask = self._hl.cached_bid_ask()
        if bid <= 0 or ask <= 0:
            log.warning("open_position: book HL inválido")
            return False

        mid_hl = (bid + ask) / 2
        expected_px = ask if side == "long" else bid
        size_contracts = self._hl.usd_to_contracts(Config.TRADE_SIZE_USD, expected_px)

        if size_contracts <= 0:
            log.warning("open_position: size_contracts calculado = 0")
            return False

        self._state.phase = BotPhase.ENTERING

        if Config.LIVE_MODE:
            result = await self._open_live(
                side, size_contracts, expected_px, decision_ts
            )
        else:
            result = await self._open_paper(
                side, size_contracts, expected_px, decision_ts
            )

        if not result:
            self._state.phase = BotPhase.IDLE
            return False

        trade = result
        tp_px, sl_px, timeout_ts = self._risk.compute_tp_sl(side, trade.entry_px_filled)
        trade.tp_px = tp_px
        trade.sl_px = sl_px
        trade.timeout_ts = timeout_ts
        trade.entry_signal = signal
        trade.binance_px_at_signal = signal.mid
        trade.hl_px_at_signal = mid_hl

        self._state.open_trade = trade
        self._state.phase = BotPhase.IN_POSITION
        self._state.last_entry_ts = time.time()

        log.info(
            "POSIÇÃO ABERTA | id=%s side=%s px=%.4f tp=%.4f sl=%.4f timeout=%.0fms mode=%s",
            trade.trade_id,
            side,
            trade.entry_px_filled,
            tp_px,
            sl_px,
            Config.MAX_HOLD_MS,
            "LIVE" if Config.LIVE_MODE else "PAPER",
        )
        return True

    async def _open_live(
        self,
        side: str,
        size_contracts: float,
        expected_px: float,
        decision_ts: float,
    ) -> Optional[OpenTrade]:
        send_ts = time.time()
        try:
            order_side = "buy" if side == "long" else "sell"
            response = await self._hl.send_market_order(order_side, size_contracts)
        except Exception as exc:
            log.error("Erro ao enviar ordem: %s", exc, exc_info=True)
            self._tel.log_error("order_send", str(exc))
            return None

        fill_ts = time.time()
        fill_px = self._hl.extract_fill_price(response)
        order_id = self._hl.extract_order_id(response)

        if fill_px <= 0:
            log.warning("Ordem enviada mas fill_px não detectado. Reconciliando...")
            await asyncio.sleep(0.5)
            pos = await self._hl.fetch_position()
            if not pos:
                log.error("Ordem sem fill confirmado e sem posição. Abortando.")
                return None
            fill_px = pos.get("entry_px", expected_px)

        slippage_bps = abs(fill_px - expected_px) / expected_px * 10_000
        if slippage_bps > Config.MAX_SLIPPAGE_BPS_ENTRY:
            log.warning(
                "Slippage de entrada alto: %.2f bps > %.2f bps. Fechando imediatamente.",
                slippage_bps,
                Config.MAX_SLIPPAGE_BPS_ENTRY,
            )
            await self._emergency_close(side, size_contracts)
            return None

        trade = OpenTrade(
            side=side,
            size_usd=Config.TRADE_SIZE_USD,
            size_contracts=size_contracts,
            entry_px_expected=expected_px,
            entry_px_filled=fill_px,
            entry_slippage_bps=slippage_bps,
            entry_order_id=order_id,
        )

        latency_decision_ms = (send_ts - decision_ts) * 1000
        latency_send_ms = (fill_ts - send_ts) * 1000
        log.debug(
            "Latências | decision→send=%.1fms send→fill=%.1fms",
            latency_decision_ms, latency_send_ms
        )

        return trade

    async def _open_paper(
        self,
        side: str,
        size_contracts: float,
        expected_px: float,
        decision_ts: float,
    ) -> OpenTrade:
        """Simula fill com estimativa de slippage."""
        await asyncio.sleep(0.002)   # simula latência de rede

        book = self._feed.get_book()
        spread = book.ask_px - book.bid_px if book.ask_px > 0 else 0
        # Estimativa conservadora: metade do spread como slippage
        if side == "long":
            fill_px = expected_px + spread * 0.1
        else:
            fill_px = expected_px - spread * 0.1

        slippage_bps = abs(fill_px - expected_px) / expected_px * 10_000 if expected_px > 0 else 0

        return OpenTrade(
            side=side,
            size_usd=Config.TRADE_SIZE_USD,
            size_contracts=size_contracts,
            entry_px_expected=expected_px,
            entry_px_filled=fill_px,
            entry_slippage_bps=slippage_bps,
            entry_order_id="PAPER",
        )

    # ─────────────────────────────────────────────────────────────────────────
    # Monitoramento de posição aberta
    # ─────────────────────────────────────────────────────────────────────────

    async def monitor_position(self) -> Optional[TradeResult]:
        """
        Chamado a cada ciclo quando há posição aberta.
        Verifica TP, SL, timeout, invalidação do sinal.
        Retorna TradeResult se saiu, None se ainda segura.
        """
        trade = self._state.open_trade
        if trade is None:
            return None

        bid, ask = self._hl.cached_bid_ask()
        if bid <= 0 or ask <= 0:
            log.warning("monitor_position: book HL inválido, aguardando...")
            return None

        current_px = (bid + ask) / 2

        # Atualiza excursão máxima
        self._update_excursion(trade, current_px)

        # ── Checagens de saída ────────────────────────────────────────────────
        exit_reason: Optional[ExitReason] = None

        if trade.side == "long":
            if current_px >= trade.tp_px:
                exit_reason = ExitReason.TP
            elif current_px <= trade.sl_px:
                exit_reason = ExitReason.SL
        else:
            if current_px <= trade.tp_px:
                exit_reason = ExitReason.TP
            elif current_px >= trade.sl_px:
                exit_reason = ExitReason.SL

        if exit_reason is None and time.time() >= trade.timeout_ts:
            exit_reason = ExitReason.TIMEOUT

        if exit_reason is None:
            current_signal = self._signal_engine.compute()
            if self._signal_invalidated(trade, current_signal):
                exit_reason = ExitReason.SIGNAL_INVALIDATED

        if exit_reason is None:
            return None   # mantém posição

        return await self.close_position(exit_reason)

    @staticmethod
    def _update_excursion(trade: OpenTrade, current_px: float) -> None:
        entry = trade.entry_px_filled
        if entry <= 0:
            return

        if trade.side == "long":
            favorable = current_px - entry
            adverse = entry - current_px
        else:
            favorable = entry - current_px
            adverse = current_px - entry

        trade.max_favorable_excursion = max(trade.max_favorable_excursion, favorable)
        trade.max_adverse_excursion = max(trade.max_adverse_excursion, adverse)

    @staticmethod
    def _signal_invalidated(
        trade: OpenTrade, current_signal: Optional[SignalSnapshot]
    ) -> bool:
        """Sinal forte oposto aparece antes do timeout."""
        if current_signal is None:
            return False

        if trade.side == "long" and current_signal.signal_class == SignalClass.SHORT:
            if current_signal.score_short >= Config.SHORT_SCORE_THRESHOLD * 1.3:
                return True
        if trade.side == "short" and current_signal.signal_class == SignalClass.LONG:
            if current_signal.score_long >= Config.LONG_SCORE_THRESHOLD * 1.3:
                return True
        return False

    # ─────────────────────────────────────────────────────────────────────────
    # Fechamento
    # ─────────────────────────────────────────────────────────────────────────

    async def close_position(self, reason: ExitReason) -> Optional[TradeResult]:
        trade = self._state.open_trade
        if trade is None:
            log.warning("close_position chamado sem trade aberto.")
            return None

        self._state.phase = BotPhase.EXITING

        bid, ask = self._hl.cached_bid_ask()
        expected_exit_px = bid if trade.side == "long" else ask

        if Config.LIVE_MODE:
            exit_px = await self._close_live(trade, expected_exit_px)
        else:
            exit_px = await self._close_paper(trade, expected_exit_px)

        if exit_px is None:
            log.error("Falha ao fechar posição. Reconciliação necessária.")
            self._state.position_reconciled = False
            self._state.phase = BotPhase.IDLE
            return None

        exit_time = time.time()
        gross_pnl = self._calc_pnl(trade, exit_px)
        fees = self._estimate_fees(trade, exit_px)

        binance_mid_now = self._feed.get_book().mid
        binance_move_bps = (
            (binance_mid_now - trade.binance_px_at_signal) / trade.binance_px_at_signal * 10_000
            if trade.binance_px_at_signal > 0
            else 0
        )
        hl_mid_now = (bid + ask) / 2 if bid > 0 else 0
        hl_move_bps = (
            (hl_mid_now - trade.hl_px_at_signal) / trade.hl_px_at_signal * 10_000
            if trade.hl_px_at_signal > 0
            else 0
        )

        result = TradeResult(
            exit_reason=reason,
            exit_px=exit_px,
            gross_pnl=gross_pnl,
            fees_estimated=fees,
            exit_time=exit_time,
            binance_move_bps=binance_move_bps,
            hl_move_bps=hl_move_bps,
        )

        self._tel.log_trade(
            trade=trade,
            exit_time=exit_time,
            exit_reason=reason.value,
            exit_px=exit_px,
            gross_pnl=gross_pnl,
            fees_estimated=fees,
            binance_move_bps=binance_move_bps,
            hl_move_bps=hl_move_bps,
        )

        net_pnl = gross_pnl - fees
        self._risk.record_trade_result(net_pnl)

        # Limpa estado
        self._state.open_trade = None
        self._state.phase = BotPhase.IDLE
        self._state.reset_signal_tracking()

        log.info(
            "POSIÇÃO FECHADA | id=%s reason=%s exit_px=%.4f pnl=%.4f",
            trade.trade_id, reason.value, exit_px, net_pnl,
        )
        return result

    async def _close_live(
        self, trade: OpenTrade, expected_px: float
    ) -> Optional[float]:
        close_side = "sell" if trade.side == "long" else "buy"
        try:
            response = await self._hl.close_position(close_side, trade.size_contracts)
            fill_px = self._hl.extract_fill_price(response)
            if fill_px <= 0:
                fill_px = expected_px
            return fill_px
        except Exception as exc:
            log.error("Erro ao fechar posição live: %s", exc, exc_info=True)
            self._tel.log_error("close_position", str(exc))
            return None

    @staticmethod
    async def _close_paper(
        trade: OpenTrade, expected_px: float
    ) -> float:
        await asyncio.sleep(0.002)
        return expected_px

    async def _emergency_close(self, side: str, size_contracts: float) -> None:
        """Fecha emergência no live após slippage excessivo na entrada."""
        close_side = "sell" if side == "long" else "buy"
        try:
            await self._hl.close_position(close_side, size_contracts)
            log.warning("Emergency close executado.")
        except Exception as exc:
            log.critical("Emergency close FALHOU: %s", exc, exc_info=True)

    # ─────────────────────────────────────────────────────────────────────────
    # Reconciliação
    # ─────────────────────────────────────────────────────────────────────────

    async def reconcile(self) -> None:
        """
        Compara estado interno com exchange.
        Em caso de divergência, prioriza a exchange.
        """
        try:
            real_pos = await self._hl.fetch_position()
            open_orders = await self._hl.fetch_open_orders()

            has_real_pos = bool(real_pos)
            has_internal_pos = self._state.has_open_position()

            if has_real_pos:
                self._state.real_position_size = real_pos.get("szi", 0)
                self._state.real_position_side = real_pos.get("side", "")
                self._state.real_entry_px = real_pos.get("entry_px", 0)
            else:
                self._state.real_position_size = 0
                self._state.real_position_side = ""
                self._state.real_entry_px = 0

            # ── divergências ──────────────────────────────────────────────────
            if has_real_pos and not has_internal_pos:
                log.critical(
                    "DIVERGÊNCIA: posição real na HL sem estado interno! "
                    "Fechando posição real por segurança."
                )
                self._tel.log_error(
                    "reconcile_divergence",
                    "real_pos_sem_interno",
                    real_pos,
                )
                # fecha posição fantasma
                side = real_pos["side"]
                size = abs(real_pos["szi"])
                close_side = "sell" if side == "long" else "buy"
                await self._hl.close_position(close_side, size)

            elif not has_real_pos and has_internal_pos:
                log.warning(
                    "DIVERGÊNCIA: estado interno mostra posição mas HL está zerada. "
                    "Limpando estado interno."
                )
                self._tel.log_error(
                    "reconcile_divergence",
                    "interno_sem_real_pos",
                    str(self._state.open_trade),
                )
                self._state.open_trade = None
                self._state.phase = BotPhase.IDLE

            # Ordns abertas não esperadas
            if open_orders and not has_internal_pos:
                log.warning("Ordens abertas inesperadas. Cancelando...")
                for o in open_orders:
                    try:
                        await self._hl.cancel_order(o["oid"])
                    except Exception as exc:
                        log.error("Erro ao cancelar ordem %s: %s", o, exc)

            self._state.position_reconciled = True
            self._state.last_reconcile_ts = time.time()

        except Exception as exc:
            log.error("Reconciliação falhou: %s", exc, exc_info=True)
            self._tel.log_error("reconcile_error", str(exc))
            self._state.position_reconciled = False

    # ─────────────────────────────────────────────────────────────────────────
    # Helpers
    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _calc_pnl(trade: OpenTrade, exit_px: float) -> float:
        if trade.entry_px_filled <= 0 or exit_px <= 0:
            return 0.0
        if trade.side == "long":
            return (exit_px - trade.entry_px_filled) * trade.size_contracts
        else:
            return (trade.entry_px_filled - exit_px) * trade.size_contracts

    @staticmethod
    def _estimate_fees(trade: OpenTrade, exit_px: float) -> float:
        # Hyperliquid taker fee ~0.035% por lado
        taker_fee_rate = 0.00035
        entry_notional = trade.entry_px_filled * trade.size_contracts
        exit_notional = exit_px * trade.size_contracts
        return (entry_notional + exit_notional) * taker_fee_rate
