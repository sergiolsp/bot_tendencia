"""
Testes do RiskManager: daily loss, cooldown, chase, spread, feed stale.
"""
import os
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

os.environ.setdefault("LIVE_MODE", "false")
os.environ.setdefault("SYMBOL", "ETH")
os.environ.setdefault("TRADE_SIZE_USD", "50")

from src.config import Config
from src.risk_manager import RiskManager
from src.state import BotPhase, BotState, SignalClass, SignalSnapshot


def make_signal(cls=SignalClass.LONG, score_long=3.5, score_short=0.0, mid=2000.0):
    return SignalSnapshot(
        signal_class=cls,
        score_long=score_long,
        score_short=score_short,
        mid=mid,
    )


def make_risk(state=None, feed_alive=True, hl_bid=2000.0, hl_ask=2001.0):
    if state is None:
        state = BotState()
        state.position_reconciled = True

    feed = MagicMock()
    feed.is_alive.return_value = feed_alive
    feed.staleness_ms.return_value = 100 if feed_alive else 5000

    hl = MagicMock()
    hl.is_book_alive.return_value = True
    hl.book_staleness_ms.return_value = 100
    hl.cached_bid_ask.return_value = (hl_bid, hl_ask)

    return RiskManager(state, feed, hl), state, feed, hl


class TestDailyLoss(unittest.TestCase):
    def test_blocked_at_daily_loss(self):
        rm, state, _, _ = make_risk()
        state.daily_pnl_usd = -(Config.MAX_DAILY_LOSS_USD + 1)
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("daily_loss", d.reason)

    def test_allowed_under_daily_loss(self):
        rm, state, _, _ = make_risk()
        state.daily_pnl_usd = -1.0
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertTrue(d.allowed)


class TestCooldown(unittest.TestCase):
    def test_blocked_in_cooldown(self):
        rm, state, _, _ = make_risk()
        state.cooldown_until = time.time() + 100
        state.phase = BotPhase.COOLDOWN
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("cooldown", d.reason)

    def test_allowed_after_cooldown(self):
        rm, state, _, _ = make_risk()
        state.cooldown_until = time.time() - 1
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertTrue(d.allowed)


class TestFeedStale(unittest.TestCase):
    def test_blocked_stale_binance(self):
        rm, _, _, _ = make_risk(feed_alive=False)
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("binance_feed_stale", d.reason)

    def test_blocked_stale_hl(self):
        rm, _, _, hl = make_risk()
        hl.is_book_alive.return_value = False
        hl.book_staleness_ms.return_value = 9999
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("hl_feed_stale", d.reason)


class TestChase(unittest.TestCase):
    def test_blocked_chase(self):
        chase_limit = Config.MAX_CHASE_BPS
        # HL já andou muito desde o sinal
        hl_mid = 2010.0
        signal_mid = 2000.0
        rm, _, _, hl = make_risk(hl_bid=hl_mid - 0.5, hl_ask=hl_mid + 0.5)
        sig = make_signal(mid=signal_mid)
        d = rm.can_enter(sig)
        # move = 10/2000 * 10000 = 50 bps >> MAX_CHASE_BPS
        self.assertFalse(d.allowed)
        self.assertIn("chase", d.reason)

    def test_allowed_no_chase(self):
        rm, _, _, _ = make_risk(hl_bid=2000.0, hl_ask=2001.0)
        sig = make_signal(mid=2000.5)
        d = rm.can_enter(sig)
        self.assertTrue(d.allowed)


class TestConsecutiveLosses(unittest.TestCase):
    def test_blocked_too_many_losses(self):
        rm, state, _, _ = make_risk()
        state.consecutive_losses = Config.MAX_CONSECUTIVE_LOSSES
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("consecutive_losses", d.reason)


class TestSinglePosition(unittest.TestCase):
    def test_blocked_with_open_position(self):
        from src.state import OpenTrade
        rm, state, _, _ = make_risk()
        state.open_trade = OpenTrade(side="long")
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("position_already_open", d.reason)


class TestNeutralSignal(unittest.TestCase):
    def test_blocked_neutral(self):
        rm, _, _, _ = make_risk()
        sig = make_signal(cls=SignalClass.NEUTRAL)
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("neutral", d.reason)


class TestSpread(unittest.TestCase):
    def test_blocked_wide_spread(self):
        # spread = (2020 - 1980) / 2000 * 10000 = 200 bps > MAX_SPREAD_BPS_HL (8)
        rm, _, _, _ = make_risk(hl_bid=1980.0, hl_ask=2020.0)
        sig = make_signal()
        d = rm.can_enter(sig)
        self.assertFalse(d.allowed)
        self.assertIn("spread", d.reason)


class TestTPSL(unittest.TestCase):
    def test_tp_sl_long(self):
        rm, _, _, _ = make_risk()
        tp, sl, timeout = rm.compute_tp_sl("long", 2000.0)
        self.assertGreater(tp, 2000.0)
        self.assertLess(sl, 2000.0)
        self.assertGreater(timeout, time.time())

    def test_tp_sl_short(self):
        rm, _, _, _ = make_risk()
        tp, sl, timeout = rm.compute_tp_sl("short", 2000.0)
        self.assertLess(tp, 2000.0)
        self.assertGreater(sl, 2000.0)

    def test_tp_bps_correct(self):
        rm, _, _, _ = make_risk()
        entry = 2000.0
        tp, sl, _ = rm.compute_tp_sl("long", entry)
        expected_tp = entry * (1 + Config.TP_BPS / 10_000)
        self.assertAlmostEqual(tp, expected_tp, places=6)


class TestRecordTradeResult(unittest.TestCase):
    def test_loss_increments_consecutive(self):
        rm, state, _, _ = make_risk()
        rm.record_trade_result(-5.0)
        self.assertEqual(state.consecutive_losses, 1)
        self.assertLess(state.daily_pnl_usd, 0)

    def test_win_resets_consecutive(self):
        rm, state, _, _ = make_risk()
        state.consecutive_losses = 2
        rm.record_trade_result(5.0)
        self.assertEqual(state.consecutive_losses, 0)

    def test_loss_sets_cooldown(self):
        rm, state, _, _ = make_risk()
        rm.record_trade_result(-1.0)
        self.assertTrue(state.is_in_cooldown())


if __name__ == "__main__":
    unittest.main(verbosity=2)
