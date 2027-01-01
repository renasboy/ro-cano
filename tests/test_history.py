"""Public history recovery tests. No network or running services."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import psycopg

from ro_cano import app, market
from ro_cano.engine import Candle
from ro_cano.ops import history

T = 1800000000
PAIR = "XXBTZEUR"
SYMBOL = "BTC/EUR"


def trade(timestamp, identifier, price="100", amount="0.2"):
    return [price, amount, timestamp, "b", "l", "", identifier]


def page(rows, cursor):
    return {"error": [], "result": {PAIR: rows, "last": str(cursor)}}


def request(fn, *args, **kwargs):
    return fn(*args, **kwargs)


class History(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.market.return_value = {"id": PAIR}
        self.trades = self.client.publicGetTrades
        self.enterContext(patch.object(history, "exchange", return_value=self.client))
        self.enterContext(patch.object(app, "source", "kraken"))
        self.enterContext(patch.object(app, "market", "kraken BTC/EUR"))

    def test_pagination_boundaries_and_no_fake_candles(self):
        overlap = trade(T + 30, 2, "98", "0.1")
        cursor = (T + 30) * 10**9
        self.trades.side_effect = [
            page([trade(T, 1), overlap], cursor),
            page(
                [
                    overlap,
                    trade(T + 59.99, 3, "105"),
                    trade(T + 120, 4),
                    trade(T + 180, 5),
                ],
                cursor + 160 * 10**9,
            ),
        ]
        rows = history.kraken_trades(self.client, SYMBOL, T, T + 180, request)
        self.assertEqual(
            rows,
            [
                Candle(T + 60, 100, 105, 98, 105, 0.5),
                Candle(T + 180, 100, 100, 100, 100, 0.2),
            ],
        )
        self.assertEqual(
            self.trades.call_args_list,
            [
                call(dict(pair=PAIR, since=str(T * 10**9 - 1), count=1000)),
                call(dict(pair=PAIR, since=str(cursor), count=1000)),
            ],
        )

    def test_stalled_bad_or_incomplete_pages_are_not_used(self):
        cursor = (T + 10) * 10**9
        entry = trade(T + 10, 4)
        for followup in (
            page([entry], cursor),
            page([], cursor + 1),
            page([trade(T + 11, 4)], cursor + 1),
            page([trade(T + 9, 3)], cursor + 1),
            page([trade(T + 11, 5, "nan")], cursor + 1),
            page([trade(T + 12, 6)[:6]], cursor + 1),
            page([trade(T + 12, 6)], cursor),
            {"result": {"wrong": [entry], "last": str(cursor + 1)}},
        ):
            with self.subTest(followup=followup):
                self.trades.side_effect = [page([entry], cursor), followup]
                with self.assertRaises(ValueError):
                    history.kraken_trades(self.client, SYMBOL, T, T + 60, request)

    def test_actual_ccxt_uses_public_trades_without_keys(self):
        client = market.client("kraken")
        self.addCleanup(market.client.cache_clear)
        client.set_markets(
            [
                dict(
                    id=PAIR,
                    symbol=SYMBOL,
                    spot=True,
                    base="BTC",
                    quote="EUR",
                    type="spot",
                )
            ]
        )
        with patch.object(
            client,
            "fetch",
            return_value=page([trade(T, 1), trade(T + 60, 2)], (T + 60) * 10**9),
        ) as http:
            rows = history.kraken_trades(client, SYMBOL, T, T + 60, request)
            self.assertEqual(rows[0].t, T + 60)
            url, method, headers, body = http.call_args.args
            parts = urlsplit(url)
            self.assertEqual((method, parts.path), ("GET", "/0/public/Trades"))
            self.assertEqual(parse_qs(parts.query)["since"], [str(T * 10**9 - 1)])
            self.assertFalse(headers or body)

    def test_recover_450_minutes_for_both_ports(self):
        db = Mock()
        now = T + 1170 * 60
        db.execute.return_value.fetchone.side_effect = [(now,), (True,), (now,)]
        workers = [
            ("my_first_algo", 180),
            ("maddog", 1170),
            ("ro_cano_che_ritorna", 1170),
        ]
        db.execute.return_value.fetchall.side_effect = [
            workers,
            [(T, T + 450 * 60)],
            workers,
            [],
        ]
        before = history.coverage(db, now)
        self.assertEqual(before["contiguous_minutes"], 720)
        self.assertEqual(
            before["workers"]["maddog"]["remaining_minutes_if_uninterrupted"], 450
        )
        self.trades.return_value = page(
            [trade(T + 60 * i, i) for i in range(451)], (T + 450 * 60) * 10**9
        )
        with patch.object(
            app, "insert_candles", side_effect=lambda db, rows: len(rows)
        ) as insert:
            self.assertEqual(history.repair(db, before, now), 450)
            self.assertEqual(
                [x.t for x in insert.call_args.args[1]],
                list(range(T + 60, T + 451 * 60, 60)),
            )
        self.client.fetch_ohlcv.assert_not_called()
        after = history.coverage(db, now)
        self.assertEqual(after["contiguous_minutes"], 1170)
        self.assertEqual(
            after["workers"]["ro_cano_che_ritorna"][
                "remaining_minutes_if_uninterrupted"
            ],
            0,
        )
        self.assertIn("pg_advisory_unlock", db.execute.call_args_list[-4].args[0])

    def test_failure_does_not_save_unfinished_ohlc_or_hold_lock(self):
        db = Mock()
        db.execute.return_value.fetchone.return_value = (True,)
        self.trades.side_effect = [page([trade(T, 1)], T * 10**9 + 100), TimeoutError()]
        report = {"gaps": [{"first_close": T + 60, "last_close": T + 120}]}
        with (
            patch.object(app, "insert_candles") as insert,
            patch.object(history.time, "sleep"),
        ):
            with self.assertRaises(TimeoutError):
                history.repair(db, report, T + 86400)
            insert.assert_not_called()
        self.assertIn("pg_advisory_unlock", db.execute.call_args.args[0])

    def test_bounded_pages_and_unsupported_demo(self):
        for source in ("coinbase", "bitvavo"):
            with self.subTest(source=source):
                self.client.fetch_ohlcv.side_effect = (
                    lambda symbol, period, since, limit, params: [
                        [since, 101, 102, 100, 101, 1],
                        [params["until"], 101, 102, 100, 101, 1],
                    ]
                )
                pages = list(
                    history.download(
                        source, SYMBOL, T, T + 1440 * 60, T + 1440 * 60, request
                    )
                )
                self.assertEqual([len(x) for x in pages], [1] * len(pages))
                self.assertEqual(pages[0][0].t, T + 60)
                self.assertLessEqual(pages[-1][-1].t, T + 1440 * 60)
        with (
            patch.object(app, "source", "demo"),
            self.assertRaisesRegex(ValueError, "demo"),
        ):
            history.repair(Mock(), {}, T)

    def test_auto_settings_and_budget(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(history, "Path", return_value=Path(tmp) / "history.toml"),
        ):
            self.assertTrue(history.auto_enabled())
            (Path(tmp) / "history.toml").write_text("auto_repair = false")
            self.assertFalse(history.auto_enabled())
            (Path(tmp) / "history.toml").write_text("auto_repair = 1")
            with self.assertRaises(ValueError):
                history.auto_enabled()
        budget = history.Requests()
        with (
            patch.object(history, "MAX_REQUESTS", 2),
            patch.object(history.time, "sleep") as sleep,
        ):
            budget(Mock())
            budget(Mock())
            with self.assertRaisesRegex(ValueError, "budget"):
                budget(Mock())
            sleep.assert_called_once_with(1.2)


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class HistoryDB(unittest.TestCase):
    def test_missing_ranges_and_duplicate_inserts(self):
        with (
            psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db,
            patch.object(app, "market", "kraken BTC/EUR"),
        ):
            db.execute(
                "create temp table candles(market text,t bigint,o float8,h float8,l float8,c float8,v float8,primary key(market,t))"
            )
            db.execute("set search_path to pg_temp")
            existing = [
                Candle(t, 100, 101, 99, 100, 1) for t in (T + 60, T + 240, T + 360)
            ]
            self.assertEqual(app.insert_candles(db, existing), 3)
            db.execute(
                "insert into candles values('other BTC/EUR',%s,1,1,1,1,1)", (T + 120,)
            )
            self.assertEqual(
                history.gaps(db, T, T + 360), [(T + 240, T + 300), (T + 60, T + 180)]
            )
            self.assertEqual(
                app.insert_candles(db, [Candle(T + 60, 11, 11, 11, 11, 1)]), 0
            )
            self.assertEqual(
                db.execute("select c from candles where t=%s", (T + 60,)).fetchone()[0],
                100,
            )
