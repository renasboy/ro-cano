import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import asdict
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg

from ro_cano import app, health
from ro_cano.engine import InsufficientHistory, Wallet, decide, demo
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

    def test_default_sizes_and_explicit_rules(self):
        base, selected = profiles(
            BASE,
            {
                "runners": {
                    FIRST: {
                        "default_buy_percentage": 12.5,
                        "default_sell_percentage": 60,
                    },
                    SECOND: {"default_buy_percentage": 30},
                }
            },
        )
        settings = selected[FIRST]
        self.assertEqual(Profile.restore(settings.stored()), settings)
        legacy = base.stored()
        del legacy["sizing"]
        self.assertEqual(Profile.restore(legacy), base)
        self.assertEqual(selected[SECOND].sizing.default_sell_percentage, 100)
        bars = [demo(i * 60) for i in range(182)]
        _, bot = decide(
            lambda b: b.buy(), bars, Wallet(), 0.004, sizing=settings.sizing
        )
        self.assertEqual((bot.buy().pct, bot.sell().pct), (12.5, 60))
        self.assertEqual((bot.buy(90).pct, bot.sell(80).pct), (90, 80))
        self.assertEqual(bot.hold().pct, 0)
        for key in (
            "default_buy_percentage",
            "default_sell_percentage",
            "entry_group_sell_percentage",
        ):
            for value in (0, -1, 101, True, float("nan")):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    profiles(BASE, {"runners": {FIRST: {key: value}}})

    def test_minimum_without_importing_strategy(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("ro_cano.engine.Path", side_effect=lambda file: Path(tmp, file)),
        ):
            module = Path(tmp, "algo", "sample.py")
            module.parent.mkdir()
            module.write_text(
                "MIN_LOOKBACK = 1170\nraise AssertionError('not a runner')\n"
            )

            def configured(**settings):
                return profiles(BASE, {"runners": {"sample": settings}})[1]["sample"]

            self.assertEqual(configured().lookback, 1170)
            self.assertEqual(configured(lookback=1500).lookback, 1500)
            with self.assertRaisesRegex(ValueError, "1170"):
                configured(lookback=900)
            module.write_text("MIN_LOOKBACK = 1200\n")
            self.assertEqual(configured().lookback, 1200)
            # Exercise the collision deterministically, even on high-resolution filesystems.
            original = module.stat()
            for value in ("True", "1300"):
                module.write_text(f"MIN_LOOKBACK = {value}\n")
                os.utime(module, ns=(original.st_atime_ns, original.st_mtime_ns))
                self.assertEqual(module.stat().st_size, original.st_size)
                if value == "True":
                    with self.assertRaisesRegex(ValueError, "MIN_LOOKBACK"):
                        configured()
                else:
                    self.assertEqual(configured().lookback, 1300)
            for value in ("100", "50000", "1000 + 170"):
                module.write_text(f"MIN_LOOKBACK = {value}\n")
                with self.assertRaisesRegex(ValueError, "MIN_LOOKBACK"):
                    configured()

    def test_session_snapshot_and_replay_use_same_sizes(self):
        settings = profiles(
            BASE,
            {
                "runners": {
                    FIRST: {
                        "default_buy_percentage": 22.5,
                        "default_sell_percentage": 65,
                    }
                }
            },
        )[1][FIRST]
        bars = [demo(i * 60) for i in range(182)]

        def strategy(bot):
            return bot.sell() if bot.has_position else bot.buy()

        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [
            (asdict(Wallet()), settings.stored(), False, False),
            None,
        ]
        with (
            patch.object(app, "history", return_value=bars[:180]),
            redirect_stdout(io.StringIO()),
        ):
            app.run(db, 3, strategy, bars[179].t)
        decision, order = [
            c.args[1]
            for c in db.execute.call_args_list
            if c.args[0].startswith("insert into")
        ]
        self.assertEqual((decision[2:4], order[2:4]), (("buy", 22.5), ("buy", 22.5)))
        with patch("ro_cano.engine.decide", wraps=decide) as traced:
            result = app.backtest(strategy, bars, settings=settings)
        self.assertEqual((result["buys"], result["sells"]), (1, 1))
        self.assertEqual(
            (result["default_buy_percentage"], result["default_sell_percentage"]),
            (22.5, 65),
        )
        self.assertTrue(
            all(c.kwargs["sizing"] == settings.sizing for c in traced.call_args_list)
        )

    def test_single_strategy_demo_seeds_configured_floor(self):
        if not Path("algo/maddog.py").is_file():
            self.skipTest("requires the optional strategy")
        db = MagicMock()
        db.execute.return_value.fetchone.return_value = (None,)
        with (
            patch.object(app, "configured", {}),
            patch.object(app, "source", "demo"),
            patch.dict(os.environ, STRATEGY="maddog"),
            patch.object(
                app, "insert_candles", side_effect=lambda db, rows: len(list(rows))
            ),
        ):
            self.assertEqual(app.selected("maddog")["maddog"].lookback, 180)
            self.assertEqual(app.ingest(db, T), 180 + 360 + 1)

    def test_worker_waits_for_contiguous_history_then_retries(self):
        bars = [demo(i * 60) for i in range(1250)]
        settings = Profile.from_settings(BASE, 30)
        window = app.HistoryWindow()
        db = MagicMock()
        db.execute.return_value.fetchone.side_effect = [
            entry
            for _ in range(3)
            for entry in ((asdict(Wallet()), settings.stored(), False, True), None)
        ]
        calls = []

        def strategy(bot):
            calls.append(len(bot.bars))
            bot.trading_cycle(True)
            bot.sma(450, minutes_ago=800)
            return bot.buy(90)

        def history(db, n, now):
            return [bar for bar in bars if bar.t <= now][-n:]

        with (
            patch.object(app, "history", side_effect=history),
            redirect_stdout(io.StringIO()) as log,
        ):
            app.run(db, 3, strategy, bars[-2].t, window)
            self.assertEqual(calls, [180])
            self.assertEqual(window.required, 1250)
            self.assertIn(
                "need 1250 consecutive closed candles, have 1249", log.getvalue()
            )
            original = bars[50]
            bars[50] = demo(-60)
            app.run(db, 3, strategy, bars[-1].t, window)
            self.assertEqual(calls, [180])
            self.assertIn("have 1199", log.getvalue())
            self.assertEqual(
                db.execute.call_args.args[1][:4], (bars[-1].t, 1199, 1250, 3)
            )
            self.assertFalse(
                any(
                    "insert into" in call.args[0] or "set wallet" in call.args[0]
                    for call in db.execute.call_args_list
                )
            )
            bars[50] = original
            app.run(db, 3, strategy, bars[-1].t, window)
        self.assertEqual(calls, [180, 1250])
        checks = [
            call.args[1][:3]
            for call in db.execute.call_args_list
            if "history_t=" in call.args[0]
        ]
        self.assertEqual(
            checks,
            [
                (bars[-2].t, 1249, 1250),
                (bars[-1].t, 1199, 1250),
                (bars[-1].t, 1250, 1250),
            ],
        )
        self.assertEqual(
            sum(
                "insert into decisions" in c.args[0] for c in db.execute.call_args_list
            ),
            1,
        )
        self.assertEqual(
            sum(
                "insert into paper_orders" in c.args[0]
                for c in db.execute.call_args_list
            ),
            1,
        )
        self.assertEqual(
            sum("set wallet" in c.args[0] for c in db.execute.call_args_list), 1
        )
        self.assertEqual(
            sum("worker_seen_at=" in c.args[0] for c in db.execute.call_args_list), 3
        )

    def test_decision_context_does_not_infer_a_rule_for_a_hold(self):
        def strategy(bot):
            bot.trading_cycle(False, spread_200_300=-0.015)
            return bot.hold()

        wallet = Wallet(last_action="buy", units=1, cost=100, last_fill_t=60)
        decision, bot = decide(
            strategy, [demo(i * 60) for i in range(180)], wallet, 0.004
        )
        self.assertEqual(decision.reason, "")
        self.assertEqual(
            bot.decision_context(),
            dict(
                last_action="buy",
                has_position=True,
                seconds_since_last_fill=178 * 60,
                cycle=wallet.cycle_number,
                gate_open=False,
                gate_percentages={"spread_200_300": -0.015},
            ),
        )

    def test_history_retry_does_not_hide_unrelated_errors(self):
        def strategy(bot):
            raise ValueError("Insufficient history from unrelated code")

        with self.assertRaisesRegex(ValueError, "unrelated code"):
            app.replay_with_history(
                strategy, app.default, lambda n: [demo(i * 60) for i in range(n + 1)]
            )
        with self.assertRaisesRegex(ValueError, "configured limits"):
            app.more_history(180, InsufficientHistory(43201, 180))

    def test_replay_expands_warmup_but_preserves_scored_minutes(self):
        bars = [demo(i * 60) for i in range(1250 + 90)]

        def strategy(bot):
            bot.sma(450, minutes_ago=800)
            return bot.hold()

        with patch.object(app, "history", side_effect=lambda db, n, end: bars[-n:]):
            result, warmup, metrics = app.replay_from_db(
                None, strategy, app.default, bars[-1].t, 90
            )
            self.assertEqual((warmup, len(result)), (1250, 1340))
            self.assertEqual(metrics["fills"], 0)
            with self.assertRaisesRegex(
                ValueError, "need 1250 closed candles, have 1170"
            ):
                app.replay_from_db(
                    None, strategy, app.default, bars[-1].t, 90, lookback=1170
                )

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
        for path in (
            "schema.sql",
            "migrations/004.sql",
            "migrations/009.sql",
            "migrations/010.sql",
        ):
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
