import io
import json
import os
import sys
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import psycopg

from ro_cano import app, health
from ro_cano.profiles import Profile, profiles

FIRST, SECOND = "my_first_algo", "boring_but_safe"
T = 1800000000
BASE = dict(lookback=180, fee=0.004, capital=1000, minimum_value=5, retention_days=30)


def roster():
    return profiles(
        BASE,
        {
            "runners": {
                FIRST: {"max_buy_percentage": 25},
                SECOND: {
                    "capital": 2000,
                    "lookback": 240,
                    "fee": 0.01,
                    "slippage_bps": 50,
                },
            }
        },
    )[1]


class Profiles(unittest.TestCase):
    def test_examples_and_default_selection(self):
        doc = {"runners": {FIRST: {"lookback": 180}, SECOND: {"lookback": 10080}}}
        base, selected = profiles(BASE, doc)
        self.assertEqual(selected[FIRST].capital, 1000)
        self.assertEqual(selected[SECOND].lookback, 10080)
        self.assertEqual(Profile.restore(selected[SECOND].stored()), selected[SECOND])
        self.assertEqual(profiles(BASE, None), (base, {}))
        with patch.object(app, "configured", {}):
            self.assertEqual(app.selected("custom"), {"custom": app.default})

    def test_reject_invalid_or_shared_settings(self):
        for config in (
            {},
            {"runners": {}},
            {"runners": {"bad-name": {}}},
            {"runners": {f"a{i}": {} for i in range(11)}},
            {"runners": {"one": {"fee": True}}},
            {"runners": {"one": {"capital": float("inf")}}},
            {"runners": {"one": {"lookback": 179}}},
            {"runners": {"one": {"source": "demo"}}},
            {"runners": {"one": {"mode": "live"}}},
            {"runners": {"one": {"max_buy_percentage": 0}}},
            {"runners": {"one": {"fee": 1}}},
            {"runners": {"one": {"capital": -1}}},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                profiles(BASE, config)

    def test_only_changed_profile_changes_revision(self):
        names = roster()
        with patch.object(app, "configured", names):
            before = {name: app.revision(name) for name in names}
            names[SECOND] = names[FIRST]
            self.assertEqual(before[FIRST], app.revision(FIRST))
            self.assertNotEqual(before[SECOND], app.revision(SECOND))


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class RunnersDB(unittest.TestCase):
    def setUp(self):
        self.db = psycopg.connect(os.environ["TEST_DSN"], autocommit=True)
        self.addCleanup(self.db.close)
        self.db.execute("create temp table probe(x int)")
        self.db.execute("set search_path to pg_temp")
        for path in ("schema.sql", "migrations/004.sql", "migrations/009.sql"):
            self.db.execute(Path("deploy", path).read_text())
        self.names = roster()
        for key, value in (
            ("configured", self.names),
            ("source", "demo"),
            ("market", "demo BTC/EUR"),
        ):
            ctx = patch.object(app, key, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.ids = app.register(self.db, FIRST)
        self.assertEqual(app.ingest(self.db, T), 601)

    def current(self):
        return {
            name: (sid, wallet, paused)
            for name, sid, wallet, paused in self.db.execute(
                "select strategy,id,wallet,paused from status"
            )
        }

    def tick(self, t, fn=lambda b: b.buy()):
        for sid in self.ids.values():
            app.run(self.db, sid, fn, t)

    def test_same_candles_independent_fill_policy_and_wallets(self):
        self.tick(T)
        self.tick(T)
        self.assertEqual(
            self.db.execute("select count(*) from decisions").fetchone()[0], 2
        )
        app.ingest(self.db, T + 60)
        app.execute(self.db)
        app.execute(self.db)
        result = self.current()
        self.assertEqual(result[FIRST][1]["cash"], 1000)
        self.assertEqual(result[SECOND][1]["cash"], 1000)
        self.assertGreater(result[SECOND][1]["units"], 0)
        self.assertEqual(result[FIRST][1]["units"], 0)
        orders = dict(self.db.execute("select session_id,state from paper_orders"))
        self.assertEqual(
            orders, {self.ids[FIRST]: "rejected", self.ids[SECOND]: "filled"}
        )
        fee = self.db.execute(
            "select fee from paper_orders where state='filled'"
        ).fetchone()[0]
        self.assertAlmostEqual(fee, 1000 / 1.01 * 0.01)

    def test_pause_resume_and_restart(self):
        self.tick(T, lambda b: b.buy(20))
        app.set_pause(self.db, FIRST, True)
        app.ingest(self.db, T + 60)
        app.execute(self.db)
        before = self.current()
        self.assertTrue(before[FIRST][2])
        self.assertEqual(before[FIRST][1]["cash"], 1000)
        self.assertEqual(before[SECOND][1]["cash"], 1600)
        self.assertEqual(app.register(self.db, FIRST), self.ids)
        self.assertEqual(self.current(), before)
        self.tick(T + 60, lambda b: b.buy(20))
        app.ingest(self.db, T + 120)
        app.execute(self.db)
        after = self.current()
        self.assertEqual(after[FIRST], before[FIRST])
        self.assertEqual(after[SECOND][1]["cash"], 1280)
        app.set_pause(self.db, FIRST, False)
        self.assertFalse(self.current()[FIRST][2])

    def test_reconfigure_only_one_and_remove(self):
        self.tick(T, lambda b: b.buy(20))
        self.names[SECOND] = self.names[FIRST]
        new = app.register(self.db, FIRST)
        self.assertEqual(self.ids[FIRST], new[FIRST])
        self.assertNotEqual(self.ids[SECOND], new[SECOND])
        self.assertEqual(self.current()[SECOND][1]["cash"], 1000)
        self.assertEqual(
            dict(self.db.execute("select session_id,state from paper_orders")),
            {self.ids[FIRST]: "pending", self.ids[SECOND]: "cancelled"},
        )
        del self.names[FIRST]
        self.assertEqual(app.register(self.db, FIRST), {SECOND: new[SECOND]})
        self.assertFalse(app.run(self.db, self.ids[FIRST], lambda b: b.buy(), T))
        self.assertEqual(
            self.db.execute("select count(*) from sessions").fetchone()[0], 3
        )
        self.assertEqual(
            self.db.execute(
                "select count(*) from paper_orders where state='pending'"
            ).fetchone()[0],
            0,
        )

    def test_registration_failure_keeps_existing_sessions(self):
        before = self.current()
        self.names["missing_example"] = self.names.pop(FIRST)
        with self.assertRaises(FileNotFoundError):
            app.register(self.db, SECOND)
        self.assertEqual(self.current(), before)

    def test_one_failed_fill_does_not_roll_back_other(self):
        self.tick(T, lambda b: b.buy(20))
        self.db.execute(
            "delete from paper_orders where session_id=%s", (self.ids[FIRST],)
        )
        app.ingest(self.db, T + 60)
        with redirect_stderr(io.StringIO()) as errors:
            app.execute(self.db)
        self.assertIn("Missing or settled", errors.getvalue())
        self.assertEqual(self.current()[FIRST][1]["cash"], 1000)
        self.assertEqual(self.current()[SECOND][1]["cash"], 1600)

    def test_shorter_warmup_and_missing_candles(self):
        self.db.execute("delete from candles where t=%s", (T - 200 * 60,))
        self.tick(T)
        self.assertEqual(
            self.db.execute("select session_id from decisions").fetchall(),
            [(self.ids[FIRST],)],
        )

    def test_replay_common_window_and_different_settings(self):
        def simulate(b):
            return b.buy(20)

        with (
            patch.object(app, "load", return_value=simulate),
            patch.object(psycopg, "connect", return_value=self.db),
            patch.object(app, "require_schema"),
            patch.object(
                sys,
                "argv",
                ["app", "backtest-compare", FIRST + "," + SECOND, "--minutes", "30"],
            ),
            redirect_stdout(io.StringIO()) as output,
        ):
            app.main()
        a, b = json.loads(output.getvalue())
        self.assertEqual((a["start"], a["end"]), (b["start"], b["end"]))
        self.assertEqual((a["lookback"], b["lookback"]), (180, 240))
        self.assertEqual((a["capital"], b["capital"]), (1000, 2000))
        self.assertEqual((a["fee"], b["fee"]), (0.004, 0.01))
        self.assertEqual((a["slippage_bps"], b["slippage_bps"]), (5, 50))

    def test_health_checks_every_worker_even_if_paused(self):
        with (
            patch.object(psycopg, "connect", return_value=nullcontext(self.db)),
            patch.object(app, "require_schema"),
        ):
            app.set_pause(self.db, FIRST, True)
            self.tick(T)
            self.assertTrue(health.ready())
            self.db.execute(
                "update sessions set worker_seen_at=now()-interval '2 minutes' where strategy=%s",
                (SECOND,),
            )
            self.assertFalse(health.ready())
            app.run(self.db, self.ids[SECOND], lambda b: b.hold(), T)
            self.assertTrue(health.ready())

    def test_one_risk_pause_does_not_stop_peer(self):
        self.tick(T, lambda b: b.buy(20))
        app.insert_candles(self.db, [app.Candle(T + 60, 80000, 80000, 40000, 40000, 1)])
        self.db.execute(
            "update sessions set paper_settings=jsonb_set(paper_settings,'{risk,max_daily_loss_pct}','25') where strategy=%s",
            (SECOND,),
        )
        with patch.object(app, "notify") as notify:
            app.execute(self.db)
            notify.assert_called_once()
        self.assertTrue(self.current()[FIRST][2])
        self.assertFalse(self.current()[SECOND][2])
        with self.assertRaises(SystemExit):
            app.set_pause(self.db, FIRST, False)

    def test_pause_survives_settings_change(self):
        app.set_pause(self.db, SECOND, True)
        self.names[SECOND] = self.names[FIRST]
        new = app.register(self.db, FIRST)
        self.assertNotEqual(new[SECOND], self.ids[SECOND])
        self.assertTrue(self.current()[SECOND][2])
        self.assertFalse(self.current()[FIRST][2])

    def test_old_session_never_uses_new_settings(self):
        self.tick(T, lambda b: b.buy(20))
        self.db.execute(
            "update sessions set paper_settings=null where strategy=%s", (FIRST,)
        )
        app.ingest(self.db, T + 60)
        app.execute(self.db)
        self.assertEqual(self.current()[FIRST][1]["cash"], 1000)
        new = app.register(self.db, FIRST)
        self.assertNotEqual(new[FIRST], self.ids[FIRST])
        self.assertEqual(
            self.db.execute(
                "select state from paper_orders where session_id=%s", (self.ids[FIRST],)
            ).fetchone()[0],
            "cancelled",
        )

    def test_orders_filter_only_requested_strategy(self):
        self.tick(T)
        with (
            patch.object(psycopg, "connect", return_value=nullcontext(self.db)),
            patch.object(app, "require_schema"),
            patch.object(sys, "argv", ["app", "orders", SECOND]),
            redirect_stdout(io.StringIO()) as output,
        ):
            app.main()
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([row["strategy"] for row in rows], [SECOND])

    def test_pause_must_name_a_strategy(self):
        with (
            patch.object(sys, "argv", ["app", "pause"]),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            app.main()
        self.assertFalse(self.current()[FIRST][2])
        self.assertFalse(self.current()[SECOND][2])
