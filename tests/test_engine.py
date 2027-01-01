import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import psycopg

from ro_cano import app
from ro_cano.engine import Bot, Candle, Decision, Wallet, demo, load, replay


class Engine(unittest.TestCase):
    def test_examples(self):
        for name in ("my_first_algo", "boring_but_safe"):
            replay(load(name), [demo(i * 60) for i in range(10170)], 1000, 0.004, 10080)
            fn = load(name)
            b = SimpleNamespace(
                rsi=19,
                has_position=False,
                macd_trend="breakup",
                week=SimpleNamespace(mean=2),
                price=1,
                break_even_price=0.5,
                buy=lambda **kw: "buy",
                sell=lambda **kw: "sell",
                hold=lambda: "hold",
            )
            self.assertEqual(fn(b), "buy")
            b.rsi, b.has_position, b.macd_trend = 81, True, "breakdown"
            self.assertEqual(fn(b), "sell")
            b.rsi = 15
            self.assertEqual(fn(b), "hold")

    def test_accounting(self):
        w = Wallet()
        w.fill(Decision("buy", 100), 100, 0.01)
        self.assertEqual(w.cash, 0)
        self.assertAlmostEqual(w.units, 1000 / 101)
        w.fill(Decision("sell", 50), 100, 0.01)
        self.assertAlmostEqual(w.cost, 500)
        w.fill(Decision("sell", 100), 100, 0.01)
        self.assertAlmostEqual(w.cash, 1000 * 99 / 101)
        for pct in (0, -1, 101, float("nan")):
            with self.assertRaises(ValueError):
                Decision("buy", pct).validate()

    def test_history(self):
        bars = [demo(i * 60) for i in range(182)]
        b = Bot(bars, Wallet(), 0.004)
        self.assertEqual(b.price_ago(hours=1), bars[-61].close)
        with self.assertRaises(ValueError):
            b.week
        with self.assertRaises(ValueError):
            replay(load("my_first_algo"), bars[:90] + bars[91:], 100, 0.004)
        prices = []
        replay(lambda b: prices.append(b.price), bars, 100, 0.004)
        self.assertEqual(prices, [bars[-3].close, bars[-2].close])

    @unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
    @patch.object(app, "source", "demo")
    @patch.object(app, "market", "demo BTC/EUR")
    def test_db(self):
        with psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            from pathlib import Path

            db.execute(Path("deploy/schema.sql").read_text())
            for _ in range(2):
                for migration in ("004", "005", "006", "007", "008", "009", "010"):
                    db.execute(
                        Path(f"deploy/migrations/{migration}.sql")
                        .read_text()
                        .replace(
                            "public.require_execution_guard",
                            "pg_temp.require_execution_guard",
                        )
                    )
            app.require_schema(db)
            t = 1800000000
            app.ingest(db, t)
            app.ingest(db, t)
            s = app.session(db, "example", "a")
            for _ in range(2):
                app.run(db, s, lambda b: b.buy(), t)
            self.assertEqual(
                db.execute("select count(*) from decisions").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("select state from paper_orders").fetchone()[0], "pending"
            )
            app.execute(db)
            self.assertFalse(
                db.execute("select processed from decisions").fetchone()[0]
            )
            app.ingest(db, t + 60)
            app.execute(db)
            app.execute(db)
            self.assertEqual(app.session(db, "example", "a"), s)
            order = db.execute(
                "select state,amount,price,fee from paper_orders"
            ).fetchone()
            self.assertEqual(order[0], "filled")
            self.assertGreater(order[1], 0)
            self.assertGreater(order[2], 0)
            self.assertGreater(order[3], 0)
            self.assertEqual(
                db.execute("select count(*) from paper_orders").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("select wallet from status").fetchone()[0]["cash"], 500
            )
            self.assertNotEqual(app.session(db, "example", "b"), s)
            self.assertEqual(db.execute("select count(*) from status").fetchone()[0], 1)
            sid = app.session(db, "example", "b")
            app.run(db, sid, lambda b: b.buy(), t + 60)
            app.execute(db, t + 180)
            self.assertEqual(
                db.execute(
                    "select processed,filled from decisions where session_id=%s", (sid,)
                ).fetchone(),
                (True, False),
            )
            self.assertEqual(
                db.execute("select wallet from status").fetchone()[0]["cash"], 1000
            )
            self.assertEqual(
                db.execute(
                    "select state from paper_orders where session_id=%s", (sid,)
                ).fetchone()[0],
                "expired",
            )
            app.ingest(db, t + 180)
            app.run(db, sid, lambda b: b.buy(), t + 180)
            app.set_pause(db, "example", True)
            app.execute(db, t + 240)
            self.assertEqual(
                db.execute(
                    "select state from paper_orders where session_id=%s and decision_t=%s",
                    (sid, t + 180),
                ).fetchone()[0],
                "cancelled",
            )
            self.assertEqual(
                db.execute("select pause_reason from status").fetchone()[0], "manual"
            )
            app.set_pause(db, "example", False)
            self.assertFalse(db.execute("select paused from status").fetchone()[0])
            original = db.execute("select count(*) from candles").fetchone()[0]

            def invalid_rows():
                for minute in range(1001):
                    yield demo(t + 240 + 60 * minute)
                raise ValueError("bad input")

            with self.assertRaises(ValueError):
                app.insert_candles(db, invalid_rows())
            self.assertEqual(
                db.execute("select count(*) from candles").fetchone()[0], original
            )
            self.assertEqual(app.insert_candles(db, [demo(t)]), 0)
            app.ingest(db, t + 240)
            app.run(db, sid, lambda b: b.buy(100), t + 240)
            app.insert_candles(db, [Candle(t + 300, 80000, 80000, 40000, 40000, 1)])
            app.execute(db, t + 300)
            paused, reason, stored = db.execute(
                "select paused,pause_reason,risk from status"
            ).fetchone()
            self.assertTrue(paused)
            self.assertIn(reason, ("drawdown_limit", "daily_loss_limit"))
            self.assertGreater(stored["peak"], stored["last_equity"])
            self.assertEqual(
                db.execute(
                    "select state from paper_orders where session_id=%s and decision_t=%s",
                    (sid, t + 240),
                ).fetchone()[0],
                "filled",
            )
            with self.assertRaises(SystemExit):
                app.set_pause(db, "example", False)
