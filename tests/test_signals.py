"""Minute offsets and durable cycle state for closed-bar paper strategies."""

import ast
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from ro_cano import app
from ro_cano.engine import Bot, Candle, Wallet, decide, demo, load, replay
from ro_cano.paper import OrderSizing, PaperPolicy
from ro_cano.profiles import profiles


class Signals(unittest.TestCase):
    def setUp(self):
        self.bars = [demo(i * 60) for i in range(1171)]
        self.bot = Bot(self.bars, Wallet(), 0.004)

    def test_sma_endpoints_and_macd_alignment(self):
        b = self.bot
        self.assertEqual(b.sma(1, minutes_ago=1), self.bars[-2].close)
        self.assertEqual(b.sma(2), (self.bars[-2].close + self.bars[-1].close) / 2)
        self.assertAlmostEqual(
            b.sma(450, minutes_ago=720),
            sum(c.close for c in self.bars[1:451]) / 450,
        )
        self.assertEqual(b.macd_histogram_at(), b.macd_histogram)
        for offset in (1, 2, 3, 5, 991):
            earlier = Bot(self.bars[:-offset], Wallet(), 0.004)
            self.assertEqual(b.macd_histogram_at(offset), earlier.macd_histogram)
        for offset in (-1, 1.1, False, 992):
            with self.assertRaises(ValueError):
                b.macd_histogram_at(offset)
        for period, offset in ((0, 0), (1, -1), (2, True), (450, 722)):
            with self.assertRaises(ValueError):
                b.sma(period, minutes_ago=offset)

    def test_constant_and_linear_prices(self):
        for slope in (0, 2):
            bars = [
                Candle(i * 60, p, p, p, p, 1)
                for i in range(200)
                for p in [1000 + slope * i]
            ]
            b = Bot(bars, Wallet(), 0.004)
            self.assertAlmostEqual(b.macd, slope * 7)
            self.assertAlmostEqual(b.macd_signal, slope * 7)
            self.assertAlmostEqual(b.macd_histogram_at(5), 0)

    def test_cycle_reopen_and_restart(self):
        w = Wallet()
        for gate, expected, side in (
            (False, 0, "hold"),
            (True, 1, "buy"),
            (True, 1, "sell"),
            (True, 2, "hold"),
            (False, 2, "sell"),
            (False, 3, "hold"),
            (True, 1, "hold"),
        ):

            def signal(bot):
                self.assertEqual(bot.trading_cycle(gate), expected)
                return getattr(bot, side)()

            decide(signal, self.bars, w, 0.004)
            w = Wallet(**asdict(w))
        self.assertEqual(w.cycle_number, 1)
        self.assertTrue(w.cycle_open)
        with self.assertRaises(ValueError):
            decide(
                lambda b: b.buy(0) if b.trading_cycle(False) == 1 else b.hold(),
                self.bars,
                w,
                0.004,
            )
        self.assertTrue(w.cycle_open)

    def test_elapsed_time_uses_only_actual_fills(self):
        wallet = Wallet()
        policy = PaperPolicy(0.004)
        self.assertIsNone(policy.execute(wallet, self.bot.sell(), 100, opened_at=60))
        self.assertIsNone(wallet.last_fill_t)
        policy.execute(wallet, self.bot.buy(), 100, opened_at=self.bars[-2].t)
        self.assertEqual(Bot(self.bars, wallet, 0.004).seconds_since_last_fill, 60)

        def strategy(b):
            if not b.has_position:
                return b.buy()
            self.assertEqual(b.seconds_since_last_fill, 60)
            return b.sell()

        result = replay(strategy, self.bars[:182], 1000, 0.004)
        self.assertEqual(result["fills"], 2)

    def test_market_records_only_the_winning_condition(self):
        source = """
def decide(bot):
    m = bot.market
    m.sma8 = bot.sma(8)
    m.sma3 = bot.sma(3)
    m.sma9 = bot.sma(9)
    bot.trading_cycle(True)
    if m.sma8 < 0:
        return bot.hold()
    if m.sma3 > 0 or m.sma9 > 0:
        return bot.buy(80, reason="B9001 | example")
    return bot.hold()
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "algo")
            path.mkdir()
            (path / "API_VERSION").write_text("1")
            (path / "example.py").write_text(source)
            with patch("ro_cano.engine.Path", lambda name: Path(tmp, name)):
                fn = load("example")
        order, bot = decide(fn, self.bars[:180], Wallet(), 0.004)
        self.assertEqual((order.side, order.pct), ("buy", 80))
        self.assertEqual(
            order.reason.split(" | ")[-1].split(", ")[-1],
            f"sma3={bot.sma(3):.10g}",
        )
        self.assertNotIn("sma8=", order.reason)
        self.assertNotIn("sma9=", order.reason)

    def test_strategy_owns_indicator_names_and_history(self):
        source = """
MIN_LOOKBACK = 350

def decide(bot):
    m = bot.market
    m.custom_average = bot.sma(300, minutes_ago=50)
    m.difference = bot.percent_change(bot.price, m.custom_average)
    bot.trading_cycle(True)
    if m.custom_average > 0 and m.difference < 100:
        return bot.buy(80, reason="B9002 | local average")
    return bot.hold()
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "algo")
            path.mkdir()
            (path / "API_VERSION").write_text("1")
            (path / "example.py").write_text(source)
            with patch("ro_cano.engine.Path", lambda name: Path(tmp, name)):
                fn = load("example")
        bars = self.bars[:350]
        order, bot = decide(fn, bars, Wallet(), 0.004)
        self.assertEqual(order.side, "buy")
        mean = sum(c.close for c in bars[:300]) / 300
        self.assertAlmostEqual(bot.market.custom_average, mean)
        self.assertAlmostEqual(bot.market.difference, (bars[-1].close / mean - 1) * 100)
        self.assertIn("custom_average=", order.reason)
        self.assertIn("difference=", order.reason)
        self.assertNotIn("spread_200_300=", order.reason)
        self.assertEqual(bot.percent_change(100, 0), 0)
        self.assertFalse(hasattr(Bot(bars, Wallet(), 0.004).market, "custom_average"))
        with self.assertRaisesRegex(ValueError, "Insufficient history"):
            decide(fn, bars[:-1], Wallet(), 0.004)

    def test_ro_cano_che_ritorna_when_installed(self):
        self.check_strategy(
            "ro_cano_che_ritorna",
            [
                "B0070",
                "S1081",
                "B0460",
                "S1382",
                "B0852",
                "S1129",
                "B1188",
                "S0827",
                "B1464",
            ],
        )

    def test_maddog_when_installed(self):
        self.check_strategy(
            "maddog",
            [
                "B0071",
                "S1082",
                "B0524",
                "S1383",
                "B0856",
                "S1130",
                "B1070",
                "S0828",
                "B1470",
            ],
        )

    def test_configured_sizes_for_both_ports(self):
        names = ("ro_cano_che_ritorna", "maddog")
        if not all(Path(f"algo/{name}.py").is_file() for name in names):
            self.skipTest("requires both ports")
        _, selected = profiles(
            app.cfg,
            {
                "runners": {
                    name: {
                        "default_buy_percentage": 15,
                        "default_sell_percentage": 35,
                        "entry_group_sell_percentage": 20,
                    }
                    for name in names
                }
            },
        )
        bars = [demo(i * 60) for i in range(1216)]
        for name, settings in selected.items():
            with self.subTest(name=name):
                self.assertEqual(settings.lookback, app.cfg["lookback"])
                fn = load(name)
                wallet = Wallet()
                policy = PaperPolicy(0.004, 5, 5)
                for i, side, size in ((1181, "buy", 90), (1215, "sell", 35)):
                    decision, _ = decide(
                        fn, bars[i - 1170 : i], wallet, 0.004, 5, sizing=settings.sizing
                    )
                    self.assertEqual((decision.side, decision.pct), (side, size))
                    policy.execute(
                        wallet, decision, bars[i].open, opened_at=bars[i - 1].t
                    )
                self.assertGreater(wallet.units, 0)  # partial exit
                bot = Bot(self.bars, Wallet(), 0.004, sizing=settings.sizing)
                exception = bot.sell(
                    bot.sizing.entry_group_sell_percentage, reason="B-test | review"
                )
                self.assertEqual((exception.side, exception.pct), ("sell", 20))
                self.assertEqual(OrderSizing().entry_group_sell_percentage, 50)

    def check_strategy(self, name, rule_ids):
        if not Path(f"algo/{name}.py").is_file():
            self.skipTest("requires the optional strategy")
        tree = ast.parse(Path(f"algo/{name}.py").read_text())
        self.assertEqual(
            [
                node.name
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.ClassDef))
            ],
            ["decide"],
        )
        self.assertNotIn(
            "MIN_LOOKBACK",
            {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)},
        )
        fn = load(name)
        _, bot = decide(fn, self.bars, Wallet(), 0.004)
        self.assertEqual(bot.market.sma300_50m, bot.sma(300, minutes_ago=50))
        self.assertEqual(bot.market.sma50, bot.sma(50))
        with self.assertRaisesRegex(
            ValueError, "Insufficient history: need 1170 closed candles, have 1169"
        ):
            decide(fn, self.bars[:1169], Wallet(), 0.004)
        report = replay(
            fn, [demo(i * 60) for i in range(1260)], 1000, 0.004, 1170, slippage_bps=5
        )
        self.assertEqual((report["buys"], report["sells"]), (4, 3))
        # Replay the first five cycles with a fresh engine instance per minute.
        bars = [demo(i * 60) for i in range(1276)]
        wallet = Wallet()
        policy = PaperPolicy(0.004, 5, 5)
        matches = []
        for i in range(1170, 1276):
            order, _ = decide(fn, bars[i - 1170 : i], wallet, 0.004, 5)
            if order.side != "hold" or "entry blocked" in order.reason:
                matches.append((order.reason[:5], order.side, order.pct))
                self.assertIn("cycle ", order.reason)
                self.assertIn("spread_200_300=", order.reason)
                self.assertIn("sma", order.reason)
                policy.execute(wallet, order, bars[i].open, opened_at=bars[i - 1].t)
            wallet = Wallet(**asdict(wallet))
        self.assertEqual([rule for rule, _, _ in matches], rule_ids)
        self.assertEqual(
            [(side, percent) for _, side, percent in matches],
            [
                ("buy", 90),
                ("sell", 100),
                ("buy", 80),
                ("sell", 100),
                ("buy", 80),
                ("sell", 100),
                ("buy", 90),
                ("sell", 100),
                ("hold", 0),
            ],
        )
        self.assertEqual(wallet.cycle_number, 5)
