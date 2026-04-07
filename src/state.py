"""
state.py - Estado interno centralizado do bot.
Único source-of-truth para posição esperada, contadores e saúde.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class BotPhase(str, Enum):
    IDLE = "idle"
    ENTERING = "entering"
    IN_POSITION = "in_position"
    EXITING = "exiting"
    COOLDOWN = "cooldown"
    HALTED = "halted"


class SignalClass(str, Enum):
    LONG = "long_signal"
    SHORT = "short_signal"
    NEUTRAL = "neutral"


class ExitReason(str, Enum):
    TP = "tp"
    SL = "sl"
    TIMEOUT = "timeout"
    SIGNAL_INVALIDATED = "signal_invalidated"
    MANUAL = "manual"
    RECONCILE_FORCE = "reconcile_force"


@dataclass
class BookSnapshot:
    bid_px: float = 0.0
    bid_sz: float = 0.0
    ask_px: float = 0.0
    ask_sz: float = 0.0
    ts: float = field(default_factory=time.time)

    @property
    def mid(self) -> float:
        if self.bid_px > 0 and self.ask_px > 0:
            return (self.bid_px + self.ask_px) / 2
        return 0.0

    @property
    def spread_bps(self) -> float:
        if self.mid > 0:
            return (self.ask_px - self.bid_px) / self.mid * 10_000
        return 0.0


@dataclass
class SignalSnapshot:
    ts: float = field(default_factory=time.time)
    mid: float = 0.0
    microprice: float = 0.0
    microprice_offset_bps: float = 0.0
    imbalance_top: float = 0.0
    short_term_mid_delta: float = 0.0
    short_term_mid_slope: float = 0.0
    trade_delta: float = 0.0
    spread_bps: float = 0.0
    score_long: float = 0.0
    score_short: float = 0.0
    signal_class: SignalClass = SignalClass.NEUTRAL


@dataclass
class OpenTrade:
    trade_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    side: str = ""                    # "long" | "short"
    size_usd: float = 0.0
    size_contracts: float = 0.0
    entry_signal: Optional[SignalSnapshot] = None
    entry_time: float = field(default_factory=time.time)
    entry_px_expected: float = 0.0
    entry_px_filled: float = 0.0
    entry_slippage_bps: float = 0.0
    entry_order_id: str = ""
    tp_px: float = 0.0
    sl_px: float = 0.0
    timeout_ts: float = 0.0
    # métricas de excursão
    max_favorable_excursion: float = 0.0
    max_adverse_excursion: float = 0.0
    binance_px_at_signal: float = 0.0
    hl_px_at_signal: float = 0.0


@dataclass
class BotState:
    # ── fase principal ────────────────────────────────────────────────────────
    phase: BotPhase = BotPhase.IDLE

    # ── posição esperada (interna) ────────────────────────────────────────────
    open_trade: Optional[OpenTrade] = None

    # ── posição real reconciliada ─────────────────────────────────────────────
    real_position_size: float = 0.0      # positivo = long, negativo = short
    real_position_side: str = ""          # "long" | "short" | ""
    real_entry_px: float = 0.0
    position_reconciled: bool = True
    last_reconcile_ts: float = 0.0

    # ── sinal atual ────────────────────────────────────────────────────────────
    last_signal: Optional[SignalSnapshot] = None
    signal_first_seen_ts: float = 0.0
    signal_confirmed: bool = False

    # ── cooldown ─────────────────────────────────────────────────────────────
    cooldown_until: float = 0.0

    # ── contadores de sessão ──────────────────────────────────────────────────
    daily_pnl_usd: float = 0.0
    consecutive_losses: int = 0
    trades_total: int = 0
    trades_last_minute: list[float] = field(default_factory=list)  # timestamps
    last_entry_ts: float = 0.0

    # ── saúde do feed ─────────────────────────────────────────────────────────
    binance_feed_last_ts: float = 0.0
    hl_feed_last_ts: float = 0.0

    # ── kill switch ───────────────────────────────────────────────────────────
    kill_switch_active: bool = False
    halt_reason: str = ""

    # ── métricas de ciclo ─────────────────────────────────────────────────────
    cycles_total: int = 0
    errors_total: int = 0
    reconnects_binance: int = 0
    reconnects_hl: int = 0

    def is_in_cooldown(self) -> bool:
        return time.time() < self.cooldown_until

    def seconds_in_cooldown(self) -> float:
        remaining = self.cooldown_until - time.time()
        return max(0.0, remaining)

    def trades_in_last_minute(self) -> int:
        now = time.time()
        self.trades_last_minute = [t for t in self.trades_last_minute if now - t < 60]
        return len(self.trades_last_minute)

    def record_trade_ts(self) -> None:
        self.trades_last_minute.append(time.time())

    def enter_cooldown(self, ms: int) -> None:
        self.cooldown_until = time.time() + ms / 1000.0
        self.phase = BotPhase.COOLDOWN

    def halted(self) -> bool:
        return self.phase == BotPhase.HALTED or self.kill_switch_active

    def has_open_position(self) -> bool:
        return self.open_trade is not None

    def reset_signal_tracking(self) -> None:
        self.signal_first_seen_ts = 0.0
        self.signal_confirmed = False
