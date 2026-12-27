import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ccxt
import psycopg
from psycopg.rows import dict_row

from ro_cano import account

CFG = account.Config("personal", "kraken", "BTC/EUR", "test-key", "test-secret")
ORDER = dict(
    id="order-1",
    symbol="BTC/EUR",
    type="limit",
    side="buy",
    price="100.05",
    amount="1",
    filled="0.25",
    status="open",
    clientOrderId="client-1",
)


class Accounts(unittest.TestCase):
    def test_config_and_balance_scope(self):
        self.assertNotIn("test-secret", repr(CFG))
        for venue, symbol in (("demo", "BTC/EUR"), ("kraken", "BTC/EUR:EUR")):
            with self.assertRaises(ValueError):
                account.Config("me", venue, symbol, "key", "secret")
        fake = Mock()
        fake.fetch_balance.return_value = {
            "BTC": {"free": "0.001"},
            "USD": {"free": 300},
        }
        self.assertEqual(
            account.balances(fake, CFG),
            {
                "BTC": {"free": Decimal("0.001"), "used": None, "total": None},
                "EUR": {"free": None, "used": None, "total": None},
            },
        )
        fake.fetch_balance.return_value = {"BTC": {"free": "NaN"}}
        with self.assertRaises(ValueError):
            account.balances(fake, CFG)

    def test_private_client(self):
        for venue in account.VENUES:
            cfg = account.Config("personal", venue, "BTC/EUR", "key", "secret")
            exchange = Mock()
            exchange.has = {"fetchBalance": True, "fetchOrder": True}
            exchange.market.return_value = {"spot": True, "symbol": "BTC/EUR"}
            with patch.object(ccxt, venue, return_value=exchange) as factory:
                self.assertIs(account.connect(cfg), exchange)
                self.assertTrue(factory.call_args.args[0]["enableRateLimit"])
                exchange.market.return_value["spot"] = False
                with self.assertRaises(account.AccountError):
                    account.connect(cfg)
                exchange.create_order.assert_not_called()
                exchange.cancel_order.assert_not_called()

    def test_real_ccxt_parsers_offline(self):
        for venue in account.VENUES:
            exchange = getattr(ccxt, venue)()
            mid = "XXBTZEUR" if venue == "kraken" else "BTC-EUR"
            exchange.set_markets(
                [
                    dict(
                        id=mid,
                        symbol="BTC/EUR",
                        spot=True,
                        active=True,
                        base="BTC",
                        quote="EUR",
                        baseId="XBT" if venue == "kraken" else "BTC",
                        quoteId="EUR",
                        type="spot",
                    )
                ]
            )
            raw = {
                "kraken": dict(
                    id="order-1",
                    status="open",
                    vol="1",
                    vol_exec=".25",
                    descr=dict(pair=mid, ordertype="limit", type="buy", price="100"),
                ),
                "bitvavo": dict(
                    orderId="order-1",
                    market=mid,
                    orderType="limit",
                    side="buy",
                    status="partiallyFilled",
                    amount="1",
                    filledAmount=".25",
                    price="100",
                ),
                "coinbase": dict(
                    order_id="order-1",
                    product_id=mid,
                    order_type="LIMIT",
                    side="BUY",
                    status="OPEN",
                    filled_size="0.25",
                    order_configuration=dict(
                        limit_limit_gtc=dict(base_size="1", limit_price="100")
                    ),
                ),
            }
            response = exchange.parse_order(raw[venue], exchange.market("BTC/EUR"))
            cfg = account.Config("personal", venue, "BTC/EUR", "key", "secret")
            row = account.normalized(cfg, "order-1", response)
            self.assertEqual(row["filled"], Decimal("0.25"))
            self.assertEqual(row["verified_state"], "partial")

    def test_inconsistent_reports(self):
        old = account.normalized(CFG, "order-1", ORDER)
        for changes in (
            {"type": "market"},
            {"symbol": "BTC/USD"},
            {"id": "other"},
            {"clientOrderId": "other"},
            {"side": "sell"},
            {"price": "101"},
            {"amount": 2},
            {"filled": ".1"},
            {"filled": 2},
            {"filled": "NaN"},
            {"status": "closed"},
            {"status": "unrecognized"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                account.normalized(CFG, "order-1", ORDER | changes, old)
        cancelled = account.normalized(
            CFG, "order-1", ORDER | {"status": "canceled"}, old
        )
        self.assertEqual(cancelled["verified_state"], "cancelled")
        self.assertEqual(cancelled["filled"], old["filled"])
        with self.assertRaises(ValueError):
            account.normalized(
                CFG, "order-1", ORDER, cancelled | {"issue": "unavailable"}
            )

    def test_credentials_not_in_errors(self):
        output = io.StringIO()
        data = 'account="mine"\nvenue="kraken"\nsymbol="BTC/EUR"\napi_key="test-key"\nsecret="test-secret"'
        with (
            patch("sys.argv", ["account", "check"]),
            patch("sys.stdin", io.StringIO(data)),
            patch("psycopg.connect"),
            patch(
                "ro_cano.account.connect", side_effect=ccxt.AuthenticationError(data)
            ),
            redirect_stderr(output),
        ):
            self.assertEqual(account.main(), 1)
        self.assertNotIn("test-key", output.getvalue())
        self.assertNotIn("test-secret", output.getvalue())

    @unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
    def test_observations(self):
        with psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        ) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            db.execute("create temp table schema_versions(version int primary key)")
            db.execute(Path("deploy/migrations/005.sql").read_text())
            exchange = Mock()
            exchange.fetch_order.side_effect = [
                ccxt.OrderNotFound("private"),
                ORDER,
                ccxt.RequestTimeout("private"),
                ORDER | {"filled": ".1"},
                ORDER | {"filled": ".5"},
                ORDER | {"filled": ".5", "status": "canceled"},
            ]
            with self.assertRaises(account.AccountError):
                account.observe(db, exchange, CFG, "order-1")
            self.assertEqual(
                db.execute("select count(*) n from account_latest").fetchone()["n"], 0
            )
            for i, status in enumerate(
                ("partial", "unknown", "unknown", "partial", "cancelled"), 1
            ):
                row = account.show(account.observe(db, exchange, CFG, "order-1"))
                self.assertEqual(row["state"], status)
                self.assertEqual(row["revision"], i)
                self.assertEqual(row["filled"], Decimal(".25" if i < 4 else ".5"))
            self.assertEqual(
                db.execute("select count(*) n from account_observations").fetchone()[
                    "n"
                ],
                5,
            )
            with (
                patch("ro_cano.account.connect", return_value=exchange),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(
                    account.run(db, SimpleNamespace(command="sync"), CFG), 0
                )
            self.assertEqual(exchange.fetch_order.call_count, 6)
            self.assertNotIn(
                "private",
                str(db.execute("select * from account_observations").fetchall()),
            )

    @unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
    def test_concurrent_reads(self):
        with psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        ) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            db.execute("create temp table schema_versions(version int primary key)")
            db.execute(Path("deploy/migrations/005.sql").read_text())
            exchange = Mock()
            exchange.fetch_order.return_value = ORDER

            def concurrent(*args):
                account.observe(db, exchange, CFG, "order-1")
                return ORDER | {"filled": "0.10"}

            with self.assertRaisesRegex(account.AccountError, "Concurrent"):
                account.observe(db, Mock(fetch_order=concurrent), CFG, "order-1")
            self.assertEqual(
                db.execute("select filled from account_latest").fetchone()["filled"],
                Decimal(".25"),
            )
