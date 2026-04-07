"""
Testes do motor de sinal: microprice, imbalance, scoring, debounce.
"""
import os
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

# Garante imports do projeto
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Configura env mínima antes de importar módulos
os.environ.setdefault("LIVE_MODE", "false")
os.environ.setdefault("SYMBOL", "ETH")
os.environ.setdefault("TRADE_SIZE_USD", "50")

from src.signal_engine import SignalEngine
from src.state import BookSnapshot, SignalClass


def make_book(bid=2000.0, ask=2001.0, bid_sz=10.0, ask_sz=5.0) -> BookSnapshot:
    return BookSnapshot(bid_px=bid, ask_px=ask, bid_sz=bid_sz, ask_sz=ask_sz)


class TestMicroprice(unittest.TestCase):
    def test_microprice_ask_heavy(self):
        """Com mais tamanho no ask, microprice puxa para o bid."""
        book = make_book(bid=2000.0, ask=2001.0, bid_sz=1.0, ask_sz=9.0)
        mp = SignalEngine._microprice(book)
        mid = SignalEngine._mid(book)
        self.assertLess(mp, mid)

    def test_microprice_bid_heavy(self):
        """Com mais tamanho no bid, microprice puxa para o ask."""
        book = make_book(bid=2000.0, ask=2001.0, bid_sz=9.0, ask_sz=1.0)
        mp = SignalEngine._microprice(book)
        mid = SignalEngine._mid(book)
        self.assertGreater(mp, mid)

    def test_microprice_balanced(self):
        """Com tamanhos iguais, microprice == mid."""
        book = make_book(bid=2000.0, ask=2002.0, bid_sz=5.0, ask_sz=5.0)
        mp = SignalEngine._microprice(book)
        mid = SignalEngine._mid(book)
        self.assertAlmostEqual(mp, mid, places=6)

    def test_microprice_offset_bps_positive(self):
        """microprice > mid → offset positivo → sinal long."""
        book = make_book(bid=2000.0, ask=2001.0, bid_sz=9.0, ask_sz=1.0)
        mid = SignalEngine._mid(book)
        mp = SignalEngine._microprice(book)
        offset = SignalEngine._microprice_offset_bps(mid, mp)
        self.assertGreater(offset, 0)

    def test_microprice_offset_bps_negative(self):
        """microprice < mid → offset negativo → sinal short."""
        book = make_book(bid=2000.0, ask=2001.0, bid_sz=1.0, ask_sz=9.0)
        mid = SignalEngine._mid(book)
        mp = SignalEngine._microprice(book)
        offset = SignalEngine._microprice_offset_bps(mid, mp)
        self.assertLess(offset, 0)


class TestImbalance(unittest.TestCase):
    def test_imbalance_bid_heavy(self):
        book = make_book(bid_sz=8.0, ask_sz=2.0)
        imb = SignalEngine._imbalance_top(book)
        self.assertAlmostEqual(imb, 0.6, places=5)

    def test_imbalance_ask_heavy(self):
        book = make_book(bid_sz=2.0, ask_sz=8.0)
        imb = SignalEngine._imbalance_top(book)
        self.assertAlmostEqual(imb, -0.6, places=5)

    def test_imbalance_balanced(self):
        book = make_book(bid_sz=5.0, ask_sz=5.0)
        imb = SignalEngine._imbalance_top(book)
        self.assertAlmostEqual(imb, 0.0, places=5)

    def test_imbalance_zero_size(self):
        book = make_book(bid_sz=0.0, ask_sz=0.0)
        imb = SignalEngine._imbalance_top(book)
        self.assertEqual(imb, 0.0)


class TestMidDelta(unittest.TestCase):
    def test_positive_delta(self):
        now = time.time()
        window = [
            (now - 0.6, 2000.0),
            (now - 0.3, 2000.5),
            (now, 2001.0),
        ]
        delta = SignalEngine._mid_delta(window, now)
        self.assertGreater(delta, 0)

    def test_negative_delta(self):
        now = time.time()
        window = [
            (now - 0.6, 2001.0),
            (now - 0.3, 2000.5),
            (now, 2000.0),
        ]
        delta = SignalEngine._mid_delta(window, now)
        self.assertLess(delta, 0)

    def test_empty_window(self):
        delta = SignalEngine._mid_delta([], time.time())
        self.assertEqual(delta, 0.0)


class TestTradeDelta(unittest.TestCase):
    def _make_trades(self, buy_qty, sell_qty, window_ms=500):
        now = time.time()
        trades = []
        if buy_qty > 0:
            trades.append({"ts": now - window_ms / 2000, "qty": buy_qty, "side": "buy", "px": 2000})
        if sell_qty > 0:
            trades.append({"ts": now - window_ms / 2000, "qty": sell_qty, "side": "sell", "px": 2000})
        return trades

    def test_buy_dominated(self):
        trades = self._make_trades(buy_qty=8.0, sell_qty=2.0)
        delta = SignalEngine._trade_delta(trades, time.time())
        self.assertAlmostEqual(delta, 0.6, places=5)

    def test_sell_dominated(self):
        trades = self._make_trades(buy_qty=2.0, sell_qty=8.0)
        delta = SignalEngine._trade_delta(trades, time.time())
        self.assertAlmostEqual(delta, -0.6, places=5)

    def test_empty(self):
        delta = SignalEngine._trade_delta([], time.time())
        self.assertEqual(delta, 0.0)


class TestScoring(unittest.TestCase):
    def test_score_long_all_signals(self):
        score = SignalEngine._score_long(
            imbalance=0.20,
            micro_off_bps=0.8,
            mid_delta=0.8,
            mid_slope=0.001,
            trade_delta=0.3,
        )
        self.assertGreaterEqual(score, 3.0)

    def test_score_short_all_signals(self):
        score = SignalEngine._score_short(
            imbalance=-0.20,
            micro_off_bps=-0.8,
            mid_delta=-0.8,
            mid_slope=-0.001,
            trade_delta=-0.3,
        )
        self.assertGreaterEqual(score, 3.0)

    def test_score_long_no_signals(self):
        score = SignalEngine._score_long(
            imbalance=0.0,
            micro_off_bps=0.0,
            mid_delta=0.0,
            mid_slope=0.0,
            trade_delta=0.0,
        )
        self.assertEqual(score, 0.0)

    def test_classify_long(self):
        cls = SignalEngine._classify(score_long=3.5, score_short=0.5)
        self.assertEqual(cls, SignalClass.LONG)

    def test_classify_short(self):
        cls = SignalEngine._classify(score_long=0.5, score_short=3.5)
        self.assertEqual(cls, SignalClass.SHORT)

    def test_classify_conflict(self):
        cls = SignalEngine._classify(score_long=3.5, score_short=3.5)
        self.assertEqual(cls, SignalClass.NEUTRAL)

    def test_classify_neutral(self):
        cls = SignalEngine._classify(score_long=1.0, score_short=1.0)
        self.assertEqual(cls, SignalClass.NEUTRAL)


class TestSignalEngineIntegration(unittest.TestCase):
    def _make_feed(self, bid=2000.0, ask=2001.0, bid_sz=8.0, ask_sz=2.0):
        feed = MagicMock()
        feed.get_book.return_value = BookSnapshot(
            bid_px=bid, ask_px=ask, bid_sz=bid_sz, ask_sz=ask_sz
        )
        now = time.time()
        feed.get_mid_window.return_value = [
            (now - 0.7, bid - 0.5),
            (now - 0.4, bid - 0.2),
            (now, (bid + ask) / 2),
        ]
        feed.get_recent_trades.return_value = [
            {"ts": now - 0.4, "qty": 5.0, "side": "buy", "px": bid},
        ]
        return feed

    def test_returns_snapshot(self):
        feed = self._make_feed()
        engine = SignalEngine(feed)
        snap = engine.compute()
        self.assertIsNotNone(snap)
        self.assertIn(snap.signal_class, list(SignalClass))

    def test_returns_none_on_invalid_book(self):
        feed = MagicMock()
        feed.get_book.return_value = BookSnapshot()   # bid_px=0
        engine = SignalEngine(feed)
        snap = engine.compute()
        self.assertIsNone(snap)


if __name__ == "__main__":
    unittest.main(verbosity=2)
