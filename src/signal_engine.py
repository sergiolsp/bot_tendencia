"""
signal_engine.py - Cálculo de features microestruturais e classificação de sinal.
Conservador por design: exige confluência mínima e debounce.
"""
from __future__ import annotations

import logging
import time
from typing import Optional

from src.binance_feed import BinanceFeed
from src.config import Config
from src.state import BookSnapshot, SignalClass, SignalSnapshot

log = logging.getLogger(__name__)

# Janela em ms para cálculo de delta de mid
MID_DELTA_WINDOW_MS = 500
MID_SLOPE_WINDOW_MS = 800
TRADE_DELTA_WINDOW_MS = 1000


class SignalEngine:
    """
    Calcula todas as features a partir do BinanceFeed e retorna um SignalSnapshot.
    O debounce e confirmação são gerenciados em conjunction com BotState (main.py).
    """

    def __init__(self, feed: BinanceFeed) -> None:
        self._feed = feed

    # ─────────────────────────────────────────────────────────────────────────
    # Ponto de entrada principal
    # ─────────────────────────────────────────────────────────────────────────

    def compute(self) -> Optional[SignalSnapshot]:
        """
        Computa todas as features e retorna SignalSnapshot.
        Retorna None se o feed estiver stale ou book inválido.
        """
        book = self._feed.get_book()
        if not self._book_valid(book):
            return None

        now = time.time()

        # ── features ─────────────────────────────────────────────────────────
        mid = self._mid(book)
        microprice = self._microprice(book)
        microprice_offset_bps = self._microprice_offset_bps(mid, microprice)
        imbalance_top = self._imbalance_top(book)
        spread_bps = book.spread_bps

        mid_window = self._feed.get_mid_window()
        mid_delta = self._mid_delta(mid_window, now)
        mid_slope = self._mid_slope(mid_window, now)

        trade_window = self._feed.get_recent_trades()
        trade_delta = self._trade_delta(trade_window, now)

        # ── scoring ──────────────────────────────────────────────────────────
        score_long = self._score_long(
            imbalance_top, microprice_offset_bps, mid_delta, mid_slope, trade_delta
        )
        score_short = self._score_short(
            imbalance_top, microprice_offset_bps, mid_delta, mid_slope, trade_delta
        )
        signal_class = self._classify(score_long, score_short)

        snap = SignalSnapshot(
            ts=now,
            mid=mid,
            microprice=microprice,
            microprice_offset_bps=microprice_offset_bps,
            imbalance_top=imbalance_top,
            short_term_mid_delta=mid_delta,
            short_term_mid_slope=mid_slope,
            trade_delta=trade_delta,
            spread_bps=spread_bps,
            score_long=score_long,
            score_short=score_short,
            signal_class=signal_class,
        )
        return snap

    # ─────────────────────────────────────────────────────────────────────────
    # Features individuais
    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _book_valid(book: BookSnapshot) -> bool:
        return (
            book.bid_px > 0
            and book.ask_px > 0
            and book.bid_sz > 0
            and book.ask_sz > 0
            and book.ask_px > book.bid_px
        )

    @staticmethod
    def _mid(book: BookSnapshot) -> float:
        return (book.bid_px + book.ask_px) / 2

    @staticmethod
    def _microprice(book: BookSnapshot) -> float:
        total_sz = book.bid_sz + book.ask_sz
        if total_sz == 0:
            return (book.bid_px + book.ask_px) / 2
        return (
            book.ask_px * book.bid_sz + book.bid_px * book.ask_sz
        ) / total_sz

    @staticmethod
    def _microprice_offset_bps(mid: float, microprice: float) -> float:
        if mid == 0:
            return 0.0
        return (microprice - mid) / mid * 10_000

    @staticmethod
    def _imbalance_top(book: BookSnapshot) -> float:
        total = book.bid_sz + book.ask_sz
        if total == 0:
            return 0.0
        return (book.bid_sz - book.ask_sz) / total

    @staticmethod
    def _mid_delta(
        mid_window: list[tuple[float, float]], now: float
    ) -> float:
        """Diferença entre mid atual e mid de ~MID_DELTA_WINDOW_MS atrás, em bps."""
        if len(mid_window) < 2:
            return 0.0

        cutoff = now - MID_DELTA_WINDOW_MS / 1000
        current_mid = mid_window[-1][1]

        # procura entrada mais antiga dentro da janela
        past_mid = None
        for ts, m in mid_window:
            if ts >= cutoff:
                past_mid = m
                break

        if past_mid is None or past_mid == 0:
            return 0.0

        return (current_mid - past_mid) / past_mid * 10_000   # em bps

    @staticmethod
    def _mid_slope(
        mid_window: list[tuple[float, float]], now: float
    ) -> float:
        """Inclinação linear simples (bps/ms) sobre a janela curta."""
        cutoff = now - MID_SLOPE_WINDOW_MS / 1000
        window = [(ts, m) for ts, m in mid_window if ts >= cutoff]

        if len(window) < 3:
            return 0.0

        ts0, m0 = window[0]
        ts1, m1 = window[-1]
        dt = ts1 - ts0
        if dt == 0 or m0 == 0:
            return 0.0

        # inclinação em bps/s
        return (m1 - m0) / m0 * 10_000 / dt

    @staticmethod
    def _trade_delta(trades: list[dict], now: float) -> float:
        """
        Volume comprador menos vendedor normalizado pela soma,
        na janela TRADE_DELTA_WINDOW_MS.
        """
        cutoff = now - TRADE_DELTA_WINDOW_MS / 1000
        recent = [t for t in trades if t["ts"] >= cutoff]

        if not recent:
            return 0.0

        buy_vol = sum(t["qty"] for t in recent if t["side"] == "buy")
        sell_vol = sum(t["qty"] for t in recent if t["side"] == "sell")
        total = buy_vol + sell_vol

        if total == 0:
            return 0.0
        return (buy_vol - sell_vol) / total

    # ─────────────────────────────────────────────────────────────────────────
    # Scoring
    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _score_long(
        imbalance: float,
        micro_off_bps: float,
        mid_delta: float,
        mid_slope: float,
        trade_delta: float,
    ) -> float:
        score = 0.0
        cfg = Config

        # Cada condição vale 1 ponto (ou fração)
        if imbalance >= cfg.IMBALANCE_THRESHOLD:
            score += 1.0
        elif imbalance >= cfg.IMBALANCE_THRESHOLD * 0.6:
            score += 0.5

        if micro_off_bps >= cfg.MICROPRICE_OFFSET_THRESHOLD_BPS:
            score += 1.0
        elif micro_off_bps >= cfg.MICROPRICE_OFFSET_THRESHOLD_BPS * 0.6:
            score += 0.5

        if mid_delta >= cfg.MID_DELTA_THRESHOLD_BPS:
            score += 1.0
        elif mid_delta >= cfg.MID_DELTA_THRESHOLD_BPS * 0.5:
            score += 0.5

        if mid_slope >= cfg.MID_SLOPE_THRESHOLD:
            score += 0.5

        if trade_delta >= cfg.TRADE_DELTA_THRESHOLD:
            score += 1.0
        elif trade_delta >= cfg.TRADE_DELTA_THRESHOLD * 0.5:
            score += 0.5

        return score

    @staticmethod
    def _score_short(
        imbalance: float,
        micro_off_bps: float,
        mid_delta: float,
        mid_slope: float,
        trade_delta: float,
    ) -> float:
        score = 0.0
        cfg = Config

        if imbalance <= -cfg.IMBALANCE_THRESHOLD:
            score += 1.0
        elif imbalance <= -cfg.IMBALANCE_THRESHOLD * 0.6:
            score += 0.5

        if micro_off_bps <= -cfg.MICROPRICE_OFFSET_THRESHOLD_BPS:
            score += 1.0
        elif micro_off_bps <= -cfg.MICROPRICE_OFFSET_THRESHOLD_BPS * 0.6:
            score += 0.5

        if mid_delta <= -cfg.MID_DELTA_THRESHOLD_BPS:
            score += 1.0
        elif mid_delta <= -cfg.MID_DELTA_THRESHOLD_BPS * 0.5:
            score += 0.5

        if mid_slope <= -cfg.MID_SLOPE_THRESHOLD:
            score += 0.5

        if trade_delta <= -cfg.TRADE_DELTA_THRESHOLD:
            score += 1.0
        elif trade_delta <= -cfg.TRADE_DELTA_THRESHOLD * 0.5:
            score += 0.5

        return score

    @staticmethod
    def _classify(score_long: float, score_short: float) -> SignalClass:
        cfg = Config
        long_ok = score_long >= cfg.LONG_SCORE_THRESHOLD
        short_ok = score_short >= cfg.SHORT_SCORE_THRESHOLD

        if long_ok and short_ok:
            # conflito: nenhum sinal claro
            return SignalClass.NEUTRAL
        if long_ok and score_long > score_short:
            return SignalClass.LONG
        if short_ok and score_short > score_long:
            return SignalClass.SHORT
        return SignalClass.NEUTRAL
