"""
Testes de BotState: cooldown, contadores, posição.
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

os.environ.setdefault("LIVE_MODE", "false")
os.environ.setdefault("SYMBOL", "ETH")

from src.state import BotPhase, BotState, OpenTrade


class TestBotState(unittest.TestCase):
    def setUp(self):
        self.state = BotState()

    def test_no_position_by_default(self):
        self.assertFalse(self.state.has_open_position())

    def test_has_position_when_trade_set(self):
        self.state.open_trade = OpenTrade(side="long")
        self.assertTrue(self.state.has_open_position())

    def test_cooldown(self):
        self.assertFalse(self.state.is_in_cooldown())
        self.state.enter_cooldown(5000)
        self.assertTrue(self.state.is_in_cooldown())
        self.assertGreater(self.state.seconds_in_cooldown(), 4.0)

    def test_cooldown_expired(self):
        self.state.cooldown_until = time.time() - 1
        self.assertFalse(self.state.is_in_cooldown())

    def test_trades_in_last_minute(self):
        self.assertEqual(self.state.trades_in_last_minute(), 0)
        self.state.record_trade_ts()
        self.state.record_trade_ts()
        self.assertEqual(self.state.trades_in_last_minute(), 2)

    def test_old_trades_removed(self):
        self.state.trades_last_minute = [time.time() - 70]  # 70s atrás
        self.assertEqual(self.state.trades_in_last_minute(), 0)

    def test_not_halted_by_default(self):
        self.assertFalse(self.state.halted())

    def test_halted_with_kill_switch(self):
        self.state.kill_switch_active = True
        self.assertTrue(self.state.halted())

    def test_halted_with_phase(self):
        self.state.phase = BotPhase.HALTED
        self.assertTrue(self.state.halted())

    def test_reset_signal_tracking(self):
        self.state.signal_first_seen_ts = time.time()
        self.state.signal_confirmed = True
        self.state.reset_signal_tracking()
        self.assertEqual(self.state.signal_first_seen_ts, 0.0)
        self.assertFalse(self.state.signal_confirmed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
