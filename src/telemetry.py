"""
telemetry.py - Logs estruturados, persistência SQLite, métricas de ciclo e trade.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from src.config import Config
from src.state import BotState, OpenTrade, SignalSnapshot


def setup_logging(level: str = "INFO") -> None:
    numeric = getattr(logging, level.upper(), logging.INFO)
    fmt = "%(asctime)s.%(msecs)03d %(levelname)-8s %(name)-25s %(message)s"
    datefmt = "%Y-%m-%dT%H:%M:%S"
    logging.basicConfig(level=numeric, format=fmt, datefmt=datefmt)
    # Silenciar libs barulhentas
    for noisy in ("websockets", "websocket", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


log = logging.getLogger(__name__)

_CREATE_CYCLES = """
CREATE TABLE IF NOT EXISTS cycles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               REAL,
    ts_binance       REAL,
    bid_bn           REAL,
    ask_bn           REAL,
    bid_hl           REAL,
    ask_hl           REAL,
    mid_bn           REAL,
    mid_hl           REAL,
    microprice       REAL,
    microprice_off_bps REAL,
    imbalance_top    REAL,
    mid_delta        REAL,
    mid_slope        REAL,
    trade_delta      REAL,
    score_long       REAL,
    score_short      REAL,
    signal_class     TEXT,
    can_enter        INTEGER,
    block_reason     TEXT,
    phase            TEXT
)
"""

_CREATE_TRADES = """
CREATE TABLE IF NOT EXISTS trades (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id                TEXT,
    side                    TEXT,
    size_usd                REAL,
    entry_signal_json       TEXT,
    entry_time              REAL,
    entry_px_expected       REAL,
    entry_px_filled         REAL,
    entry_slippage_bps      REAL,
    exit_time               REAL,
    exit_reason             TEXT,
    exit_px                 REAL,
    hold_ms                 REAL,
    gross_pnl               REAL,
    fees_estimated          REAL,
    net_pnl_estimated       REAL,
    max_favorable_excursion REAL,
    max_adverse_excursion   REAL,
    binance_move_bps        REAL,
    hl_move_bps             REAL,
    latency_decision_ms     REAL,
    latency_send_ms         REAL,
    latency_fill_ms         REAL,
    mode                    TEXT
)
"""

_CREATE_ERRORS = """
CREATE TABLE IF NOT EXISTS errors (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      REAL,
    kind    TEXT,
    msg     TEXT,
    detail  TEXT
)
"""


class Telemetry:
    def __init__(self) -> None:
        db_path = Path(Config.SQLITE_PATH)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()
        log.info("Telemetry inicializada | db=%s", db_path)

    def _init_db(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(_CREATE_CYCLES + _CREATE_TRADES + _CREATE_ERRORS)
        self._conn.commit()

    @contextmanager
    def _cursor(self):
        cur = self._conn.cursor()
        try:
            yield cur
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    # ── Ciclo ─────────────────────────────────────────────────────────────────
    def log_cycle(
        self,
        state: BotState,
        signal: Optional[SignalSnapshot],
        bid_hl: float,
        ask_hl: float,
        can_enter: bool,
        block_reason: str,
    ) -> None:
        s = signal
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO cycles
                   (ts, ts_binance, bid_bn, ask_bn, bid_hl, ask_hl,
                    mid_bn, mid_hl, microprice, microprice_off_bps,
                    imbalance_top, mid_delta, mid_slope, trade_delta,
                    score_long, score_short, signal_class,
                    can_enter, block_reason, phase)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    time.time(),
                    s.ts if s else 0,
                    0, 0,          # bid/ask bn — preenchido pelo feed externo
                    bid_hl, ask_hl,
                    s.mid if s else 0,
                    (bid_hl + ask_hl) / 2 if bid_hl > 0 else 0,
                    s.microprice if s else 0,
                    s.microprice_offset_bps if s else 0,
                    s.imbalance_top if s else 0,
                    s.short_term_mid_delta if s else 0,
                    s.short_term_mid_slope if s else 0,
                    s.trade_delta if s else 0,
                    s.score_long if s else 0,
                    s.score_short if s else 0,
                    s.signal_class.value if s else "neutral",
                    int(can_enter),
                    block_reason,
                    state.phase.value,
                ),
            )

    def log_cycle_raw(self, row: dict) -> None:
        """Versão com dict completo incluindo bid/ask Binance."""
        cols = ", ".join(row.keys())
        placeholders = ", ".join(["?" for _ in row])
        with self._cursor() as cur:
            cur.execute(
                f"INSERT INTO cycles ({cols}) VALUES ({placeholders})",
                list(row.values()),
            )

    # ── Trade ─────────────────────────────────────────────────────────────────
    def log_trade(
        self,
        trade: OpenTrade,
        exit_time: float,
        exit_reason: str,
        exit_px: float,
        gross_pnl: float,
        fees_estimated: float,
        binance_move_bps: float,
        hl_move_bps: float,
        latency_decision_ms: float = 0,
        latency_send_ms: float = 0,
        latency_fill_ms: float = 0,
    ) -> None:
        hold_ms = (exit_time - trade.entry_time) * 1000
        net_pnl = gross_pnl - fees_estimated
        signal_json = ""
        if trade.entry_signal:
            signal_json = json.dumps(
                {
                    "imbalance_top": trade.entry_signal.imbalance_top,
                    "microprice_offset_bps": trade.entry_signal.microprice_offset_bps,
                    "mid_delta": trade.entry_signal.short_term_mid_delta,
                    "mid_slope": trade.entry_signal.short_term_mid_slope,
                    "trade_delta": trade.entry_signal.trade_delta,
                    "score_long": trade.entry_signal.score_long,
                    "score_short": trade.entry_signal.score_short,
                }
            )

        mode = "live" if Config.LIVE_MODE else "paper"
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO trades
                   (trade_id, side, size_usd, entry_signal_json, entry_time,
                    entry_px_expected, entry_px_filled, entry_slippage_bps,
                    exit_time, exit_reason, exit_px, hold_ms,
                    gross_pnl, fees_estimated, net_pnl_estimated,
                    max_favorable_excursion, max_adverse_excursion,
                    binance_move_bps, hl_move_bps,
                    latency_decision_ms, latency_send_ms, latency_fill_ms, mode)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    trade.trade_id, trade.side, trade.size_usd, signal_json,
                    trade.entry_time, trade.entry_px_expected,
                    trade.entry_px_filled, trade.entry_slippage_bps,
                    exit_time, exit_reason, exit_px, hold_ms,
                    gross_pnl, fees_estimated, net_pnl,
                    trade.max_favorable_excursion, trade.max_adverse_excursion,
                    binance_move_bps, hl_move_bps,
                    latency_decision_ms, latency_send_ms, latency_fill_ms,
                    mode,
                ),
            )
        log.info(
            "TRADE FECHADO | id=%s side=%s pnl=%.4f usd reason=%s hold=%.0fms",
            trade.trade_id, trade.side, net_pnl, exit_reason, hold_ms,
        )

    # ── Erros ─────────────────────────────────────────────────────────────────
    def log_error(self, kind: str, msg: str, detail: Any = None) -> None:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO errors (ts, kind, msg, detail) VALUES (?,?,?,?)",
                (time.time(), kind, msg, str(detail) if detail else ""),
            )
        log.error("ERROR | kind=%s msg=%s", kind, msg)

    def close(self) -> None:
        self._conn.close()
