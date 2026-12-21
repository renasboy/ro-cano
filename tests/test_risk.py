import unittest

from ro_cano.engine import Candle, Decision, Wallet, replay
from ro_cano.risk import RiskPolicy, RiskState


class Risk(unittest.TestCase):
    def test_drawdown_and_day_rollover(self):
        r = RiskPolicy(5, 30, 5)
        s = RiskState()
        self.assertIsNone(r.mark(s, 100, 86340))
        self.assertIsNone(r.mark(s, 97, 86400))
        self.assertEqual(s.day_start, 100)
        self.assertEqual(r.mark(s, 95, 86460), "daily_loss_limit")
        self.assertEqual(r.mark(s, 70, 86460), "drawdown_limit")
        self.assertEqual(r.mark(s, 4, 86460), "capital_exhausted")
        with self.assertRaises(ValueError):
            r.mark(s, 100, 60)

    def test_buy_limits(self):
        r = RiskPolicy(max_buy_percentage=50, max_buy_value=300)
        self.assertEqual(
            r.reject_buy(Decision("buy", 51), Wallet(), 0.01), "buy_percentage_limit"
        )
        self.assertEqual(
            r.reject_buy(Decision("buy", 50), Wallet(), 0.01), "buy_value_limit"
        )
        self.assertIsNone(r.reject_buy(Decision("buy", 20), Wallet(), 0.01))
        self.assertIsNone(r.reject_buy(Decision("sell", 100), Wallet(), 0.01))

    def test_replay_pauses_and_keeps_position(self):
        bars = [Candle(t * 60, 100, 100, 100, 100, 1) for t in range(1, 181)]
        bars.extend(
            [Candle(181 * 60, 100, 100, 80, 80, 1), Candle(182 * 60, 80, 90, 80, 90, 1)]
        )
        r = RiskPolicy(max_daily_loss_pct=5)
        result = replay(lambda b: b.buy(100), bars, 1000, 0, 180, risk_policy=r)
        self.assertEqual(result["fills"], 1)
        self.assertTrue(result["paused"])
        self.assertEqual(result["pause_reason"], "daily_loss_limit")
        self.assertEqual(result["equity"], 900)
        self.assertEqual(result["exposure_pct"], 100)
