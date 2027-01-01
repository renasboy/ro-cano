import os
import unittest
from dataclasses import astuple, replace
from pathlib import Path
from unittest.mock import patch

import psycopg

from ro_cano import app, review
from ro_cano.engine import demo


def sample():
    name = "my_first_algo"
    bars = [demo(1800000000 + t * 60) for t in range(app.n + 90)]
    end = bars[-1].t
    active = dict(strategy=name, revision=app.revision(name), market=app.market)
    raw = review.encode(
        dict(
            active=active,
            start=end - 90 * 60,
            end=end,
            lookback=app.n,
            bars=[astuple(b) for b in bars],
        )
    ).encode()
    return active, raw


class Review(unittest.TestCase):
    @patch.object(app, "default", replace(app.default, lookback=10080))
    @patch.object(app, "n", 10080)
    def test_comparison_uses_the_same_closed_window(self):
        active, raw = sample()
        first = review.evaluate(raw, active["strategy"])
        second = review.evaluate(raw, "boring_but_safe")
        record = review.report(raw, first, second, "framework", "image", "old", "new")
        self.assertEqual(record["start"], record["end"] - 90 * 60)
        self.assertEqual(first["snapshot"], second["snapshot"])
        self.assertEqual(
            record["delta"]["fills"],
            second["metrics"]["fills"] - first["metrics"]["fills"],
        )
        self.assertFalse(record["promotable"])
        with self.assertRaises(ValueError):
            review.approve(record, active, "framework", "image", "old")
        with self.assertRaises(ValueError):
            review.report(raw + b" ", first, second, "framework", "image", "old", "new")

    def test_frozen_history_allows_different_warmups_without_loading_a_strategy(self):
        bars = [demo(1680000000 + i * 60) for i in range(1250 + 90)]
        end = bars[-1].t
        name = "my_first_algo"
        active = dict(strategy=name, revision=app.revision(name), market=app.market)
        with (
            patch.object(review, "running", return_value=active),
            patch.object(app, "history", return_value=bars),
            patch.object(app, "load", side_effect=AssertionError("not in snapshot")),
        ):
            data = review.snapshot(None, name, 90, end)
        raw = review.encode(data).encode()
        self.assertEqual(data["lookback"], 1250)
        self.assertEqual(review.evaluate(raw, name)["lookback"], 180)

        def strategy(bot):
            bot.sma(450, minutes_ago=800)
            return bot.hold()

        with patch.object(app, "load", return_value=strategy):
            self.assertEqual(review.evaluate(raw, name)["lookback"], 1250)
        with patch.object(
            app, "load", return_value=lambda bot: bot.sma(450, minutes_ago=801)
        ):
            with self.assertRaisesRegex(
                ValueError, "need 1251 warmup candles, have 1250"
            ):
                review.evaluate(raw, name)

    def test_pins_and_pauses(self):
        active, raw = sample()
        first = review.evaluate(raw, active["strategy"])
        second = first | {"revision": "new-revision"}
        record = review.report(raw, first, second, "framework", "image", "old", "new")
        self.assertTrue(record["promotable"])
        self.assertEqual(
            review.approve(record, active, "framework", "image", "old"),
            ("new", "new-revision"),
        )
        for change in (
            dict(revision="other"),
            dict(market="different"),
            dict(strategy="other"),
        ):
            with self.assertRaises(ValueError):
                review.approve(record, active | change, "framework", "image", "old")
        for changed in (
            ("x", "image", "old"),
            ("framework", "y", "old"),
            ("framework", "image", "z"),
        ):
            with self.assertRaises(ValueError):
                review.approve(record, active, *changed)
        paused = second | {"metrics": second["metrics"] | {"paused": True}}
        record = review.report(raw, first, paused, "framework", "image", "old", "new")
        self.assertFalse(record["promotable"])
        with self.assertRaises(ValueError):
            review.approve(record, active, "framework", "image", "old")
        wrong = second | {"metrics": second["metrics"] | {"fee": 0.1}}
        with self.assertRaises(ValueError):
            review.report(raw, first, wrong, "framework", "image", "old", "new")

    def test_refuse_future_and_invalid_windows(self):
        for minutes in (-1, 0, review.MAX_MINUTES + 1):
            with self.assertRaises(ValueError):
                review.snapshot(None, "test", minutes)
        with self.assertRaises(ValueError):
            review.snapshot(None, "test", 90, 4000000020)

    @unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
    def test_database_window_and_running_revision(self):
        with psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            db.execute(Path("deploy/schema.sql").read_text())
            db.execute(Path("deploy/migrations/004.sql").read_text())
            db.execute(Path("deploy/migrations/009.sql").read_text())
            name = "my_first_algo"
            t = 1800000000
            app.insert_candles(db, (demo(t - i * 60) for i in range(app.n + 300)))
            app.session(db, name, app.revision(name))
            db.execute("set default_transaction_read_only = on")
            with patch("ro_cano.review.time.time", return_value=t):
                data = review.snapshot(db, name, 300)
                self.assertEqual(data["end"], t)
                self.assertEqual(len(data["bars"]), 300 + app.n)
                self.assertEqual(review.snapshot(db, name, 60, t - 60)["end"], t - 60)
                with self.assertRaises(ValueError):
                    review.snapshot(db, name, 301)
                with self.assertRaises(ValueError):
                    review.snapshot(db, name, 60, t + 60)
                with patch(
                    "ro_cano.app.revision", return_value="not-the-running-revision"
                ):
                    with self.assertRaises(ValueError):
                        review.snapshot(db, name, 60)
            db.execute("set default_transaction_read_only = off")
            db.execute("delete from candles where t=%s", (t - 180,))
            with (
                patch("ro_cano.review.time.time", return_value=t),
                self.assertRaisesRegex(ValueError, "contiguous"),
            ):
                review.snapshot(db, name, 60, t)
