import io
import unittest
from unittest.mock import patch

from ro_cano.engine import Bot, Candle, Wallet, demo
from ro_cano.market import LIMITS, candle, csv_candles, fetch_closed


class Market(unittest.TestCase):
    def test_public_feed(self):
        for source, limit in LIMITS.items():
            with self.subTest(source=source), patch("ro_cano.market.client") as client:
                fetch = client.return_value.fetch_ohlcv
                fetch.return_value = [
                    [120000, 10, 11, 9, 10, 2],
                    [0, 10, 11, 9, 10, 2],
                    [60000, 10, 11, 9, 10, 2],
                    [60000, 10, 11, 9, 10, 2],
                ]
                self.assertEqual(
                    [x.t for x in fetch_closed(source, "BTC/EUR", 120)], [60, 120]
                )
                client.assert_called_once_with(source)
                fetch.assert_called_once_with("BTC/EUR", "1m", limit=limit)

    def test_candle_validation(self):
        for t, values in (
            (61, [10, 11, 9, 10, 1]),
            (60, [10, 9, 8, 10, 1]),
            (60, [10, 11, 9, 10, -1]),
            (60, [10, 11, 9, float("nan"), 1]),
            (60, [0, 11, 0, 10, 1]),
        ):
            with self.subTest(t=t, values=values), self.assertRaises(ValueError):
                candle(t, values)

    def test_csv_rows(self):
        header = "close_time,open,high,low,close,volume\n"
        self.assertEqual(
            list(
                csv_candles(
                    io.StringIO(header + "60,10,11,9,10,2\n120,10,12,10,11,0\n"), 120
                )
            ),
            [Candle(60, 10, 11, 9, 10, 2), Candle(120, 10, 12, 10, 11, 0)],
        )
        for body in (
            "120,10,11,9,10,2\n60,10,11,9,10,2",
            "180,10,11,9,10,2",
            "60,10,11",
        ):
            with self.assertRaisesRegex(ValueError, "CSV line"):
                list(csv_candles(io.StringIO(header + body), 120))

    def test_new_helpers(self):
        bars = [Candle(i * 60, i, i + 1, i - 1, i, 2) for i in range(10, 190)]
        bot = Bot(bars, Wallet(), 0.004)
        self.assertEqual(bot.wilder_rsi(), 100)
        self.assertEqual(bot.highest(minutes=10), 189)
        self.assertEqual(bot.lowest(minutes=10), 180)
        self.assertEqual(bot.average(minutes=10), 184.5)
        self.assertAlmostEqual(bot.change_percentage(minutes=1), (189 / 188 - 1) * 100)
        self.assertAlmostEqual(bot.vwap(10), 184.5)
        self.assertEqual(bot.obv(10), 20)
        with self.assertRaises(ValueError):
            bot.month
        flat = [Candle(b.t, 100, 100, 100, 100, 0) for b in bars]
        bot = Bot(flat, Wallet(), 0.004)
        self.assertEqual(bot.wilder_rsi(), 50)
        with self.assertRaises(ValueError):
            bot.vwap()
        bot = Bot([demo(t * 60) for t in range(180)], Wallet(), 0.004)
        self.assertTrue(0 <= bot.wilder_rsi() <= 100)
