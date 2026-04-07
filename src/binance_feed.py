"""
binance_feed.py - Websocket público da Binance.
Mantém top-of-book, janela de mids e janela de trades agressivos.
Reconexão automática, detecção de feed stale, heartbeat.
"""
from __future__ import annotations

import asyncio
import collections
import logging
import time
from typing import Callable, Deque, Optional

import websockets
import json

from src.config import Config
from src.state import BookSnapshot

log = logging.getLogger(__name__)

# Janelas em memória
MID_WINDOW_SIZE = 200
TRADE_WINDOW_SIZE = 500


class BinanceFeed:
    """
    Conecta aos streams combinados da Binance:
      - <symbol>@bookTicker  → best bid/ask atualizado
      - <symbol>@aggTrade    → trades agressivos (com side)
    """

    def __init__(self, on_update: Optional[Callable] = None) -> None:
        self.symbol = Config.BINANCE_SYMBOL          # ethusdt
        self.on_update = on_update                   # callback opcional

        # ── estado ────────────────────────────────────────────────────────────
        self.book: BookSnapshot = BookSnapshot()
        self.mids: Deque[tuple[float, float]] = collections.deque(
            maxlen=MID_WINDOW_SIZE
        )  # (timestamp, mid)
        self.trades: Deque[dict] = collections.deque(maxlen=TRADE_WINDOW_SIZE)

        # ── controle ──────────────────────────────────────────────────────────
        self._running = False
        self._reconnect_count = 0
        self._last_msg_ts: float = 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # API pública
    # ─────────────────────────────────────────────────────────────────────────

    def is_alive(self) -> bool:
        if self._last_msg_ts == 0:
            return False
        staleness_ms = (time.time() - self._last_msg_ts) * 1000
        return staleness_ms < Config.MAX_STALE_FEED_MS_BINANCE

    def staleness_ms(self) -> float:
        if self._last_msg_ts == 0:
            return float("inf")
        return (time.time() - self._last_msg_ts) * 1000

    def get_book(self) -> BookSnapshot:
        return self.book

    def get_mid_window(self) -> list[tuple[float, float]]:
        return list(self.mids)

    def get_recent_trades(self) -> list[dict]:
        return list(self.trades)

    async def start(self) -> None:
        self._running = True
        await self._connect_loop()

    def stop(self) -> None:
        self._running = False

    # ─────────────────────────────────────────────────────────────────────────
    # Conexão e reconexão
    # ─────────────────────────────────────────────────────────────────────────

    async def _connect_loop(self) -> None:
        base = Config.BINANCE_WS_BASE
        streams = f"{self.symbol}@bookTicker/{self.symbol}@aggTrade"
        url = f"{base}?streams={streams}"

        backoff = 1.0
        while self._running:
            try:
                log.info("Binance WS conectando | url=%s", url)
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    self._reconnect_count += 1
                    backoff = 1.0
                    log.info(
                        "Binance WS conectado | reconexões=%d",
                        self._reconnect_count,
                    )
                    await self._recv_loop(ws)

            except (websockets.ConnectionClosed, ConnectionError, OSError) as exc:
                log.warning("Binance WS desconectado: %s | retry em %.1fs", exc, backoff)
            except Exception as exc:
                log.error("Binance WS erro inesperado: %s", exc, exc_info=True)

            if self._running:
                await asyncio.sleep(min(backoff, 30.0))
                backoff = min(backoff * 2, 30.0)

    async def _recv_loop(self, ws) -> None:
        async for raw in ws:
            if not self._running:
                break
            try:
                msg = json.loads(raw)
                self._dispatch(msg)
            except Exception as exc:
                log.warning("Binance feed parse error: %s", exc)

    # ─────────────────────────────────────────────────────────────────────────
    # Despacho de mensagens
    # ─────────────────────────────────────────────────────────────────────────

    def _dispatch(self, msg: dict) -> None:
        stream = msg.get("stream", "")
        data = msg.get("data", msg)

        receive_ts = time.time()
        self._last_msg_ts = receive_ts

        if "@bookTicker" in stream:
            self._handle_book_ticker(data, receive_ts)
        elif "@aggTrade" in stream:
            self._handle_agg_trade(data, receive_ts)

        if self.on_update:
            self.on_update(self)

    def _handle_book_ticker(self, d: dict, receive_ts: float) -> None:
        bid_px = float(d.get("b", 0))
        bid_sz = float(d.get("B", 0))
        ask_px = float(d.get("a", 0))
        ask_sz = float(d.get("A", 0))

        self.book = BookSnapshot(
            bid_px=bid_px,
            bid_sz=bid_sz,
            ask_px=ask_px,
            ask_sz=ask_sz,
            ts=receive_ts,
        )
        mid = self.book.mid
        if mid > 0:
            self.mids.append((receive_ts, mid))

    def _handle_agg_trade(self, d: dict, receive_ts: float) -> None:
        """
        m = True → vendedor foi o market-maker → comprador agressor → side=buy
        m = False → comprador foi o market-maker → vendedor agressor → side=sell
        """
        is_buyer_maker = d.get("m", True)
        side = "sell" if is_buyer_maker else "buy"
        qty = float(d.get("q", 0))
        px = float(d.get("p", 0))

        self.trades.append(
            {
                "ts": receive_ts,
                "px": px,
                "qty": qty,
                "side": side,
            }
        )
