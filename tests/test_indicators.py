"""Small hand-calculated candle examples and closed-minute alignment."""

import unittest
from dataclasses import replace
from math import sqrt

from ro_cano.engine import Bot, Candle, InsufficientHistory, Wallet, decide, demo


def bot(bars):
    return Bot(bars, Wallet(), 0.004)


class Indicators(unittest.TestCase):
    def setUp(self):
        self.bars = [demo(i * 60) for i in range(240)]
        self.b = bot(self.bars)

    def test_ranges_use_wicks_not_closing_extremes(self):
        bars = self.bars[:-3] + [
            Candle(237 * 60, 10, 11, 9, 10, 2),
            Candle(238 * 60, 14, 15, 13, 14, 4),
            Candle(239 * 60, 12, 13, 11, 12, 9),
        ]
        b = bot(bars)
        self.assertEqual((b.highest_high(2), b.lowest_low(2)), (15, 11))
        band = b.donchian(2)
        self.assertEqual((band.upper, band.middle, band.lower), (15, 13, 11))
        self.assertEqual(b.donchian(2, minutes_ago=1).lower, 9)
        self.assertEqual(b.stochastic_k(2), 25)
        self.assertEqual(b.williams_r(2), -75)
        # Gap from 10 to the high of 15, then from 14 to the low of 11.
        self.assertEqual(b.average_true_range(2), 4)
        self.assertEqual(b.volume, 9)
        self.assertEqual(b.volume_ago(1), 4)
        self.assertEqual(b.average_volume(2), 6.5)
        self.assertEqual(b.relative_volume(2), 3)
        self.assertAlmostEqual(b.mfi(2), 100 * 56 / (56 + 108))
        self.assertAlmostEqual(b.cci(3), 0)
        self.assertAlmostEqual(b.cci(2), -1 / 0.015)
        self.assertAlmostEqual(b.roc(2), 20)
        self.assertEqual(b.momentum(2), 2)
        self.assertEqual(b.obv(2), -5)
        self.assertAlmostEqual(b.vwap(2), (56 + 108) / 13)

    def test_custom_bands_and_defaults(self):
        bars = self.bars[:-3] + [
            Candle(i * 60, p, p, p, p, 1) for i, p in enumerate([8, 10, 12], start=237)
        ]
        band = bot(bars).bollinger_bands(3, 1.5)
        self.assertAlmostEqual(band.middle, 10)
        self.assertAlmostEqual(band.upper, 10 + 1.5 * sqrt(8 / 3))
        self.assertAlmostEqual(band.lower, 10 - 1.5 * sqrt(8 / 3))
        self.assertEqual(self.b.atr, self.b.average_true_range())
        self.assertEqual(self.b.bollinger.upper, self.b.bollinger_bands().upper)
        self.assertEqual(self.b.bollinger.lower, self.b.bollinger_bands().lower)
        self.assertEqual(self.b.get_rsi(), self.b.rsi)
        macd = self.b.macd_at()
        self.assertEqual(
            (macd.value, macd.signal, macd.histogram, macd.trend),
            (self.b.macd, self.b.macd_signal, self.b.macd_histogram, self.b.macd_trend),
        )

    def test_crosses_are_events_not_states(self):
        b = bot(
            self.bars[:-6]
            + [
                Candle(i * 60, p, p, p, p, 1)
                for i, p in enumerate([10, 10, 12, 14, 14, 11], start=234)
            ]
        )
        self.assertTrue(b.sma_crossed_above(1, 2, minutes_ago=3))
        self.assertFalse(b.sma_crossed_above(1, 2, minutes_ago=2))
        self.assertFalse(b.sma_crossed_below(1, 2, minutes_ago=1))
        self.assertTrue(b.sma_crossed_below(1, 2))
        self.assertFalse(b.sma_crossed_above(2, 2))

    def test_flat_and_zero_volume(self):
        flat = bot([Candle(i * 60, 10, 10, 10, 10, 0) for i in range(180)])
        self.assertEqual(flat.stochastic_k(), 50)
        self.assertEqual(flat.williams_r(), -50)
        self.assertEqual(flat.mfi(), 50)
        self.assertEqual(flat.cci(), 0)
        self.assertEqual(flat.average_true_range(), 0)
        with self.assertRaisesRegex(ValueError, "zero"):
            flat.relative_volume()
        self.assertFalse(flat.sma_crossed_above(5, 20))

    def test_offsets_match_an_earlier_decision(self):
        bars = [replace(bar, volume=i % 9 + 1) for i, bar in enumerate(self.bars)]
        b = bot(bars)
        past = bot(bars[:-5])
        for method in (
            "get_rsi",
            "ema",
            "wma",
            "average_true_range",
            "bollinger_bands",
            "highest_high",
            "lowest_low",
            "donchian",
            "stochastic_k",
            "williams_r",
            "cci",
            "mfi",
            "relative_volume",
            "average_volume",
            "vwap",
            "obv",
            "roc",
            "momentum",
        ):
            with self.subTest(method=method):
                self.assertEqual(
                    getattr(b, method)(20, minutes_ago=5), getattr(past, method)(20)
                )
        self.assertEqual(b.macd_at(5), past.macd_at())
        self.assertEqual(b.volume_ago(5), past.volume)
        self.assertEqual(
            b.sma_crossed_above(5, 20, minutes_ago=5), past.sma_crossed_above(5, 20)
        )

    def test_exact_history_and_bad_arguments(self):
        for method in (
            "average_true_range",
            "get_rsi",
            "mfi",
            "relative_volume",
            "obv",
            "roc",
            "momentum",
        ):
            with self.subTest(method=method):
                fn = getattr(self.b, method)
                with self.assertRaises(InsufficientHistory) as error:
                    fn(200, minutes_ago=40)
                self.assertEqual(error.exception.required, 241)
                fn(200, minutes_ago=39)
        with self.assertRaises(InsufficientHistory) as error:
            self.b.sma_crossed_below(5, 240)
        self.assertEqual(error.exception.required, 241)
        for period in (0, -1, True, 2.5):
            with self.assertRaises(ValueError):
                self.b.mfi(period)
            with self.assertRaises(ValueError):
                self.b.get_rsi(period)
        for offset in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                self.b.donchian(20, minutes_ago=offset)
        for width in (0, -1, float("nan"), True):
            with self.assertRaises(ValueError):
                self.b.bollinger_bands(20, width)

    def test_author_can_use_indicators_in_a_rule(self):
        def strategy(bot):
            m = bot.market
            m.previous_high = bot.highest_high(20, minutes_ago=1)
            m.volume_ratio = bot.relative_volume(20)
            if bot.price > m.previous_high and m.volume_ratio > 2:
                return bot.hold(reason="Range and volume")
            return bot.hold()

        last = self.bars[-1]
        high = max(bar.high for bar in self.bars[-21:-1]) + 1
        bars = self.bars[:-1] + [replace(last, high=high, close=high, volume=3)]
        order, _ = decide(strategy, bars, Wallet(), 0.004)
        self.assertEqual(order.reason, "Range and volume")
