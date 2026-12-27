"""Correctness checks for replay optimization. Never assert a wall-clock budget."""

import unittest
from statistics import fmean, pstdev
from unittest.mock import patch

from ro_cano import engine
from ro_cano.ops import benchmark


class WindowTests(unittest.TestCase):
    def test_slices_preserve_bounds_and_order(self):
        bars = [engine.demo(i * 60) for i in range(32)]
        for base in (bars, tuple(bars), engine.Window(bars, 2, 30)):
            window = engine.Window(base, 4, 17)
            prices = engine.Window(window, 0, len(window), close=True)
            expected = list(base)[4:17]
            for start in (None, -90, -1, 0, 3, 5, 10, 90):
                for stop in (None, -90, -2, 0, 2, 12, 90):
                    for step in (None, 1, 2, -1, -3):
                        key = slice(start, stop, step)
                        self.assertEqual(window[key], expected[key])
                        self.assertEqual(
                            prices[key], [bar.close for bar in expected[key]]
                        )
            self.assertRaises(IndexError, prices.__getitem__, len(prices))
            self.assertRaises(ValueError, prices.__getitem__, slice(None, None, 0))
            copy = window[:]
            copy.clear()
            self.assertEqual(window[:], expected)

    def test_non_sliceable_sequences(self):
        class OnlyIndex:
            def __getitem__(self, i):
                if not isinstance(i, int):
                    raise TypeError
                return i

        self.assertEqual(engine.Window(OnlyIndex(), 3, 7)[:], [3, 4, 5, 6])

    def test_replay_does_not_expose_future_closes_through_slices(self):
        bars = [engine.demo(i * 60) for i in range(190)]
        seen = []

        def observe(bot):
            seen.append(bot.p[-1000:1000])
            return bot.hold()

        engine.replay(observe, bars, 1000, 0.004)
        self.assertEqual(
            seen, [[b.close for b in bars[i - 180 : i]] for i in range(180, 190)]
        )


class Indicators(unittest.TestCase):
    def test_laziness_and_per_decision_cache(self):
        bars = [engine.demo(i * 60) for i in range(181)]
        with (
            patch.object(engine, "ema", wraps=engine.ema) as ema,
            patch.object(engine, "pstdev", wraps=engine.pstdev) as deviation,
        ):
            b = engine.Bot(bars[:180], engine.Wallet(), 0.004)
            self.assertEqual(b.rsi, b.get_rsi())
            ema.assert_not_called()
            deviation.assert_not_called()
            self.assertNotIn("atr", vars(b))
            _ = b.macd, b.macd_histogram, b.macd_signal, b.macd_trend
            self.assertEqual(ema.call_count, 3)
            self.assertIs(b.bollinger, b.bollinger)
            deviation.assert_called_once()
            _ = b.atr
            self.assertIn("atr", vars(b))
            other = engine.Bot(bars[1:], engine.Wallet(), 0.004)
            self.assertNotEqual(other.macd, b.macd)
            self.assertEqual(ema.call_count, 6)

    def test_indicators_match_original_formulas(self):
        bars = [engine.demo(1800000000 + i * 60) for i in range(10500)]
        for end in (180, 181, 360, 10080, 10120, 10500):
            sample = bars[max(0, end - 10080) : end]
            b = engine.Bot(
                engine.Window(bars, max(0, end - 10080), end), engine.Wallet(), 0.004
            )
            closes = [bar.close for bar in sample[-180:]]
            macd = [
                a - c
                for a, c in zip(engine.ema(closes, 12)[14:], engine.ema(closes, 26))
            ]
            signal = engine.ema(macd, 9)
            h, previous = macd[-1] - signal[-1], macd[-2] - signal[-2]
            trend = (
                "breakup"
                if previous <= 0 < h
                else "breakdown"
                if previous >= 0 > h
                else "up"
                if h > 0
                else "down"
            )
            self.assertEqual(
                (b.macd, b.macd_signal, b.macd_histogram, b.macd_trend),
                (macd[-1], signal[-1], h, trend),
            )
            self.assertEqual(
                b.atr,
                fmean(
                    max(c.high - c.low, abs(c.high - a.close), abs(c.low - a.close))
                    for a, c in zip(sample[-15:], sample[-14:])
                ),
            )
            prices = closes[-20:]
            self.assertEqual(b.bollinger.upper, fmean(prices) + 2 * pstdev(prices))
            self.assertEqual(b.bollinger.lower, fmean(prices) - 2 * pstdev(prices))
            self.assertEqual(b.stats(180).mean, fmean(closes))

    def test_flat_history(self):
        bars = [engine.Candle(i * 60, 10, 10, 10, 10, 0) for i in range(180)]
        b = engine.Bot(bars, engine.Wallet(), 0.004)
        self.assertEqual(
            (b.rsi, b.macd, b.macd_histogram, b.macd_trend, b.atr),
            (50, 0, 0, "down", 0),
        )
        self.assertEqual((b.bollinger.lower, b.bollinger.upper), (10, 10))


class Benchmark(unittest.TestCase):
    def test_bounded_and_repeatable(self):
        for minutes, repeat in ((0, 1), (10081, 1), (1, 0), (1, 6)):
            self.assertRaises(ValueError, benchmark.benchmark, minutes, repeat)
        report = benchmark.benchmark(3, 2)
        self.assertEqual(report["minutes"], 3)
        self.assertEqual(report["repeat"], 2)
        self.assertEqual(
            set(report["cases"]), {"my_first_algo", "boring_but_safe", "all_indicators"}
        )
        for result in report["cases"].values():
            self.assertEqual(len(result["report_sha256"]), 64)
        self.assertGreater(report["peak_rss_kib"], 0)

    def test_detects_nondeterminism(self):
        with patch.object(
            benchmark, "replay", side_effect=[{"fills": 1}, {"fills": 2}]
        ):
            self.assertRaisesRegex(
                ValueError, "inconsistent", benchmark.benchmark, 1, 2
            )
