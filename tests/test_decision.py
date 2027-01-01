"""One-minute paper replay. No Docker or database needed."""

import json
import unittest
from dataclasses import asdict
from unittest.mock import Mock, patch

from ro_cano import app
from ro_cano.engine import Wallet, decide, demo
from ro_cano.ops import decision


class DecisionReplay(unittest.TestCase):
    def setUp(self):
        self.bars = [demo(i * 60) for i in range(1, 181)]
        self.wallet = Wallet(
            cash=410, units=0.005, cost=450, last_action="buy", cycle_number=2
        )
        self.inputs = dict(
            t=self.bars[-1].t,
            session=5,
            market="kraken BTC/EUR",
            revision="original",
            minutes=180,
            settings=app.default.stored(),
            wallet=asdict(self.wallet),
            digest=decision.digest(self.bars),
        )

        def algo(bot):
            bot.trading_cycle(True, spread_200_300=-0.01)
            bot.market.sma3 = bot.sma(3)
            return bot.sell(50, reason="A01 | Exit")

        self.algo = algo
        result, bot = decide(
            algo,
            self.bars,
            self.wallet,
            app.default.policy.fee,
            app.default.policy.slippage_bps,
        )
        self.data = dict(
            inputs=self.inputs,
            bars=[asdict(b) for b in self.bars],
            strategy="my_first_algo",
            recorded=decision.describe(
                result.side,
                result.pct,
                result.reason,
                bot.rsi,
                bot.macd_histogram,
                bot.decision_context().get("gate_percentages"),
            ),
        )

    def test_exact_and_revised(self):
        initial = json.dumps(self.data)
        with patch.object(decision, "load", return_value=self.algo):
            self.assertEqual(decision.compare(self.data)["changes"], {})

        def revised(bot):
            self.assertTrue(bot.has_position)
            self.assertEqual(bot.balance.quote, 410)
            bot.trading_cycle(True, spread_200_300=-0.02)
            bot.market.sma3 = bot.sma(3)
            return bot.sell(100, reason="A02 | Exit")

        with patch.object(decision, "load", return_value=revised):
            diff = decision.compare(self.data)["changes"]
        self.assertEqual(diff["percentage"], dict(recorded=50, candidate=100))
        self.assertEqual(diff["rule"], dict(recorded="A01", candidate="A02"))
        self.assertEqual(
            diff["indicator: spread_200_300"], dict(recorded=-0.01, candidate=-0.02)
        )
        self.assertEqual(json.dumps(self.data), initial)

    def test_no_extra_history_or_modified_candles(self):
        with patch.object(decision, "load", return_value=lambda b: b.sma(181)) as load:
            with self.assertRaisesRegex(ValueError, "needs 181"):
                decision.compare(self.data)
            self.data["bars"][1]["volume"] = 2
            with self.assertRaisesRegex(ValueError, "digest changed"):
                decision.compare(self.data)
            self.data["bars"].pop()
            with self.assertRaisesRegex(ValueError, "missing"):
                decision.compare(self.data)
            load.assert_called_once()

    def test_no_guessing_old_inputs_or_overwriting_other_decision(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = (
            "kraken BTC/EUR",
            "one",
            "x",
            "hold",
            0,
            "",
            0,
            0,
            None,
            None,
        )
        with self.assertRaisesRegex(ValueError, "No original inputs"):
            decision.export(db, 5, 60)
        db.execute.return_value.rowcount = 0
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            decision.store(db, self.inputs)
        self.assertIn("insert into paper_replays", db.execute.call_args.args[0])
