import unittest
from decimal import ROUND_DOWN, Decimal
from types import SimpleNamespace

from ro_cano.engine import Candle, Decision, Wallet, replay
from ro_cano.orders import OrderState, State, plan_limit, reconcile
from ro_cano.paper import PaperPolicy


class FakeExchange:
    def market(self, symbol):
        if symbol != "BTC/EUR":
            raise ValueError(symbol)
        return {
            "spot": True,
            "active": True,
            "limits": {"cost": {"min": 10}, "amount": {"min": 0.001}},
        }

    def price_to_precision(self, symbol, price):
        return str(Decimal(price).quantize(Decimal("0.01")))

    def amount_to_precision(self, symbol, amount):
        return str(Decimal(amount).quantize(Decimal("0.001"), rounding=ROUND_DOWN))


class Execution(unittest.TestCase):
    def test_paper_slippage_and_fee(self):
        w = Wallet(1000)
        policy = PaperPolicy(0.01, 100, 5)
        buy = policy.execute(w, Decision("buy", 100), 100)
        self.assertAlmostEqual(buy.price, 101)
        self.assertAlmostEqual(buy.notional, 1000 / 1.01)
        self.assertEqual(w.cash, 0)
        sell = policy.execute(w, Decision("sell", 100), 100)
        self.assertEqual(w.units, 0)
        self.assertAlmostEqual(sell.price, 99)
        self.assertAlmostEqual(w.cash, buy.amount * 99 * 0.99)
        self.assertAlmostEqual(w.realized_profit, w.cash - 1000)
        self.assertAlmostEqual(w.fees_paid, buy.fee + sell.fee)
        self.assertIsNone(policy.execute(Wallet(4), Decision("buy", 100), 100))

    def test_replay_metrics(self):
        bars = [Candle(i * 60, 100, 100, 100, 100, 1) for i in range(1, 183)]

        def fn(b):
            return b.sell() if b.has_position else b.buy(100)

        result = replay(
            fn, bars, 1000, 0.01, 180, slippage_bps=100, minimum_order_value=5
        )
        w = Wallet(1000)
        p = PaperPolicy(0.01, 100, 5)
        p.execute(w, Decision("buy", 100), 100)
        p.execute(w, Decision("sell", 100), 100)
        self.assertAlmostEqual(result["equity"], round(w.cash, 2))
        self.assertEqual(result["fills"], 2)
        self.assertEqual(result["losing_sells"], 1)
        self.assertEqual(result["exposure_pct"], 50)
        self.assertEqual(result["buy_hold"], result["liquidation_value"])
        self.assertEqual(result["profit_factor"], 0)
        with self.assertRaises(ValueError):
            PaperPolicy(0.01, -1)

    def test_limit_plan(self):
        result = plan_limit(
            FakeExchange(), "BTC/EUR", "buy", 100, 100, 0, 100, 0.01, 100, "id-1"
        )
        self.assertEqual(result.amount, Decimal("0.990"))
        self.assertLessEqual(result.quote_reservation, 100)
        self.assertEqual(result.base_reservation, 0)
        sell = plan_limit(
            FakeExchange(), "BTC/EUR", "sell", 100, 100, 1, 0, 0.01, 30, "id-2"
        )
        self.assertEqual(sell.amount, Decimal("0.300"))
        self.assertEqual(sell.base_reservation, sell.amount)
        for price, cap in ((100.001, 100), (100, 5)):
            with self.assertRaises(ValueError):
                plan_limit(
                    FakeExchange(), "BTC/EUR", "buy", 100, price, 0, 100, 0.01, cap, "x"
                )
        with self.assertRaises(ValueError):
            plan_limit(
                SimpleNamespace(market=lambda _: {"spot": False, "active": True}),
                "BTC/EUR",
                "buy",
                100,
                100,
                0,
                100,
                0.01,
                100,
                "x",
            )

    def test_reconciliation(self):
        s = OrderState("local", Decimal(1))

        def response(status, filled, **kw):
            return (
                dict(
                    id="remote",
                    clientOrderId="local",
                    status=status,
                    amount=1,
                    filled=filled,
                )
                | kw
            )

        unknown = reconcile(s, None)
        self.assertTrue(unknown.unresolved)
        self.assertEqual(unknown.state, State.UNKNOWN)
        self.assertEqual(
            reconcile(s, response("open", 0, clientOrderId=None)).state, State.UNKNOWN
        )
        opened = reconcile(s, response("open", 0))
        self.assertEqual(opened.state, State.OPEN)
        partial = reconcile(opened, response("open", 0.4))
        self.assertEqual(partial.state, State.PARTIAL)
        self.assertEqual(reconcile(partial, response("open", 0.3)).state, State.UNKNOWN)
        cancelled = reconcile(partial, response("canceled", 0.5))
        self.assertFalse(cancelled.unresolved)
        self.assertEqual(cancelled.filled, Decimal(".5"))
        self.assertEqual(reconcile(partial, response("closed", 1)).state, State.FILLED)
        self.assertEqual(
            reconcile(cancelled, response("closed", 1)).state, State.UNKNOWN
        )
