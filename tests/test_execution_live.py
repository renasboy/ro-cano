"""Offline only: even the CCXT signing test replaces the HTTP transport."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs
from uuid import uuid4

import ccxt
import psycopg
from psycopg.rows import dict_row

from ro_cano import execution as ex
from ro_cano import kraken_spot as spot

D = Decimal
CFG = ex.Settings("test", "fake-key", "fake-secret", D("100"), D("0.01"), enabled=True)
TX = "OABC12-ABCDE-123456"
ORDER = dict(client_id=uuid4(), side="buy", amount=D("0.001"), price=D("50000.1"))


def reply(**data):
    return dict(error=[], result=data)


def venue():
    client = ccxt.kraken(dict(apiKey="mock", secret="YWJj"))
    client.fetch = Mock(side_effect=AssertionError("No network allowed"))
    client.set_markets(
        [
            dict(
                id="XXBTZEUR",
                altname="XBTEUR",
                symbol="BTC/EUR",
                base="BTC",
                quote="EUR",
                baseId="XXBT",
                quoteId="ZEUR",
                type="spot",
                spot=True,
                active=True,
                precision=dict(price=0.1, amount=0.00000001),
                limits=dict(cost=dict(min=5), amount=dict(min=0.0001)),
                info=dict(
                    status="online", tick_size="0.1", ordermin="0.0001", costmin="5"
                ),
            )
        ]
    )
    client.privatePostBalanceEx = Mock(
        return_value=reply(
            ZEUR=dict(balance="101", hold_trade="10"), XXBT=dict(balance="0.002")
        )
    )
    client.privatePostAddOrder = Mock(return_value=reply(descr=dict(order="validated")))
    client.privatePostQueryOrders = Mock()
    client.privatePostCancelOrder = Mock(return_value=reply(count=1))
    return client


def report(order, status="open", filled="0.0004", **extra):
    row = dict(
        cl_ord_id=str(order["client_id"]),
        status=status,
        vol=str(order["amount"]),
        vol_exec=filled,
        descr=dict(
            pair="XBTEUR",
            ordertype="limit",
            type=order["side"],
            price=str(order["price"]),
            leverage="none",
        ),
    )
    return reply(**{TX: row | extra})


class KrakenContract(unittest.TestCase):
    def test_signed_wire_fields(self):
        client = venue()
        client.privatePostAddOrder = client.private_post_addorder
        client.fetch.side_effect = [
            reply(descr=dict(order="validated")),
            reply(txid=[TX]),
        ]
        self.assertIsNone(spot.add(client, ORDER, validate=True))
        self.assertEqual(spot.add(client, ORDER, validate=False), TX)
        for call, mode in zip(
            client.fetch.call_args_list, ("true", "false"), strict=True
        ):
            self.assertTrue(call.args[0].endswith("/0/private/AddOrder"))
            body = parse_qs(call.args[3])
            self.assertEqual(body["validate"], [mode])
            self.assertEqual(body["cl_ord_id"], [str(ORDER["client_id"])])
            self.assertEqual(body["volume"], ["0.001"])
            self.assertEqual(body["price"], ["50000.1"])
            self.assertEqual(body["ordertype"], ["limit"])
            self.assertNotIn("leverage", body)

    def test_exact_limits_and_free_balances(self):
        client = venue()
        self.assertEqual(spot.check(client, CFG, ORDER).notional, D("50.0001"))
        self.assertEqual(
            spot.check(client, CFG, ORDER | {"side": "sell"}).base_reservation,
            D("0.001"),
        )
        for changes in (
            dict(price=D("50000.11")),
            dict(amount=D("0.001000001")),
            dict(amount=D("0.00001")),
            dict(price=D("4000")),
            dict(price=D("101000")),
            dict(amount=D("0.00182")),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                spot.check(client, CFG, ORDER | changes)
        client.privatePostBalanceEx.return_value = reply(ZEUR=dict(balance="50.1"))
        with self.assertRaises(ValueError):
            spot.check(client, CFG, ORDER)
        client.market(spot.SYMBOL)["active"] = False
        with self.assertRaises(ValueError):
            spot.check(client, CFG, ORDER)
        client.privatePostAddOrder.assert_not_called()

    def test_invalid_identity_and_ack(self):
        client = venue()
        order = ORDER | dict(remote_id=None, filled=D(0), verified_state="pending")
        for change in (
            dict(cl_ord_id=None),
            dict(vol="1"),
            dict(vol_exec="0.002"),
            dict(status="closed"),
            dict(descr=dict(pair="XBTUSD")),
        ):
            client.privatePostQueryOrders.return_value = report(order, **change)
            with self.assertRaises(ValueError):
                spot.read(client, order, TX)
        for value in ("123456", TX + "," + TX, "", "wrong"):
            with self.assertRaises(ValueError):
                spot.txid(value)
        for ids in ([], [TX, TX], [123], [TX]):
            client.privatePostAddOrder.return_value = reply(txid=ids)
            with self.assertRaises(ValueError):
                spot.add(client, order, validate=ids == [TX])

    def test_disabled_default_and_redaction(self):
        raw = 'account="test"\napi_key="fake-key"\nsecret="fake-secret"\nmax_order_eur="100"\nfee_buffer="0.01"'
        self.assertFalse(ex.Settings.load(raw).enabled)
        self.assertNotIn("fake-secret", repr(CFG))
        with self.assertRaises(ValueError):
            ex.Settings.load(raw + '\nenabled="true"')
        out = io.StringIO()
        with (
            patch("sys.argv", ["execution", "preview", "buy", "0.001", "50000"]),
            patch("sys.stdin", io.StringIO(raw)),
            patch("psycopg.connect"),
            patch.object(
                ex.Settings, "exchange", side_effect=ccxt.AuthenticationError(raw)
            ),
            redirect_stderr(out),
        ):
            self.assertEqual(ex.main(), 1)
        self.assertNotIn("fake-key", out.getvalue())
        self.assertNotIn("fake-secret", out.getvalue())


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class ExecutionDB(unittest.TestCase):
    def setUp(self):
        self.db = psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        )
        self.addCleanup(self.db.close)
        self.db.execute("create temp table schema_versions(version int primary key)")
        self.db.execute("set search_path to pg_temp")
        for _ in range(2):
            self.db.execute(Path("deploy/migrations/007.sql").read_text())
        self.client = venue()
        self.row = self.preview()
        self.client.privatePostAddOrder.reset_mock()
        self.client.privatePostAddOrder.return_value = reply(txid=[TX])
        self.client.privatePostQueryOrders.return_value = report(self.row)

    def preview(self):
        return ex.preview(
            self.db, self.client, CFG, "buy", ORDER["amount"], ORDER["price"]
        )

    def submit(self):
        return ex.submit(self.db, self.client, CFG, self.row)

    def test_approval_and_scope(self):
        key = self.row["client_id"]
        args = SimpleNamespace(command="submit", client_id=key, confirm=f"submit {key}")
        enabled = replace(CFG, enabled=True)
        with patch.object(ex.Settings, "exchange", return_value=self.client) as connect:
            for cfg in (
                replace(CFG, enabled=False),
                replace(enabled, account="other"),
                replace(enabled, api_key="another"),
            ):
                with self.assertRaises(ex.Blocked):
                    ex.run(self.db, args, cfg)
            with self.assertRaises(ex.Blocked):
                ex.run(
                    self.db,
                    SimpleNamespace(
                        command="submit", client_id=key, confirm=f"cancel {key}"
                    ),
                    enabled,
                )
            connect.assert_not_called()
            self.client.privatePostAddOrder.assert_not_called()
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(ex.run(self.db, args, enabled), 0)
            self.assertNotIn("key_hash", out.getvalue())
            self.assertIn("partial", out.getvalue())

    def test_stale_preview_and_recheck(self):
        with self.db.transaction(), self.assertRaises(ex.Blocked):
            ex.run(self.db, SimpleNamespace(command="list"))
        self.client.privatePostBalanceEx.return_value = reply(ZEUR=dict(balance="1"))
        with self.assertRaises(ValueError):
            self.submit()
        self.client.privatePostBalanceEx.return_value = reply(ZEUR=dict(balance="200"))
        self.db.execute(
            "update execution_orders set created_at=now()-interval '6 minutes'"
        )
        with self.assertRaises(ex.Blocked):
            self.submit()
        self.client.privatePostAddOrder.assert_not_called()

    def test_lost_ack_and_single_active(self):
        self.client.privatePostAddOrder.return_value = reply(
            descr=dict(order="validated")
        )
        other = self.preview()
        self.client.privatePostAddOrder.reset_mock()
        self.client.privatePostAddOrder.side_effect = ccxt.RequestTimeout("private")
        row = self.submit()
        self.assertEqual(ex.show(row)["state"], "unknown")
        self.assertEqual(ex.show(row)["quote_reserved"], D("50.500101"))
        with self.assertRaises(ex.Blocked):
            self.submit()
        with self.assertRaises(ex.Blocked):
            ex.submit(self.db, self.client, CFG, other)
        self.client.privatePostAddOrder.assert_called_once()
        with self.assertRaises(ex.Blocked):
            ex.refresh(self.db, self.client, row)
        self.client.privatePostQueryOrders.return_value = report(
            row, cl_ord_id="foreign"
        )
        row = ex.refresh(self.db, self.client, row, TX)
        self.assertIsNone(row["remote_id"])
        self.assertEqual(row["issue"], "inconsistent")
        self.client.privatePostQueryOrders.return_value = report(row, "closed", "0.001")
        row = ex.refresh(self.db, self.client, row, TX)
        self.assertEqual(ex.show(row)["state"], "filled")
        self.assertEqual(ex.show(row)["quote_reserved"], 0)
        self.client.privatePostAddOrder.assert_called_once()

    def test_partial_cancel_and_regression(self):
        row = self.submit()
        self.assertEqual(ex.show(row)["quote_reserved"], D("30.3000606"))
        self.client.privatePostQueryOrders.side_effect = [
            report(row),
            report(row, "canceled", "0.0006"),
            report(row, "open", "0.0002"),
        ]
        row = ex.cancel(self.db, self.client, CFG, row)
        self.client.privatePostCancelOrder.assert_called_once_with({"txid": TX})
        self.assertEqual(row["verified_state"], "cancelled")
        self.assertEqual(row["filled"], D("0.0006"))
        self.assertEqual(ex.show(row)["quote_reserved"], 0)
        row = ex.refresh(self.db, self.client, row)
        self.assertEqual(row["issue"], "inconsistent")
        self.assertEqual(row["filled"], D("0.0006"))
        with self.assertRaises(ex.Blocked):
            ex.cancel(self.db, self.client, CFG, row)

    def test_cancel_timeout_and_stale_read(self):
        row = self.submit()
        self.client.privatePostCancelOrder.side_effect = ccxt.RequestTimeout("private")
        pending = ex.cancel(self.db, self.client, CFG, row)
        self.assertEqual(pending["issue"], "awaiting_cancel")
        with self.assertRaises(ex.Blocked):
            ex.refresh(self.db, self.client, row)
        row = ex.refresh(self.db, self.client, pending)
        with self.assertRaises(ex.Blocked):
            ex.cancel(self.db, self.client, CFG, row)
        self.client.privatePostCancelOrder.assert_called_once()

    def test_fill_before_cancel(self):
        row = self.submit()
        self.client.privatePostQueryOrders.return_value = report(row, "closed", "0.001")
        self.assertEqual(
            ex.cancel(self.db, self.client, CFG, row)["verified_state"], "filled"
        )
        self.client.privatePostCancelOrder.assert_not_called()

    def test_competing_claim_and_recovery_from_ledger(self):
        def observe_claim(request):
            self.assertEqual(request["validate"], "false")
            current = ex.get(self.db, self.row["client_id"])
            self.assertEqual(current["issue"], "awaiting_ack")
            with self.assertRaises(ex.Blocked):
                self.submit()
            raise ccxt.RequestTimeout("lost")

        self.client.privatePostAddOrder.side_effect = observe_claim
        self.submit()
        self.client.privatePostAddOrder.assert_called_once()
        persisted = ex.get(self.db, self.row["client_id"])
        self.assertEqual(
            ex.refresh(self.db, self.client, persisted, TX)["verified_state"], "partial"
        )

    def test_failed_read_after_ack_preserves_remote_id(self):
        self.client.privatePostQueryOrders.side_effect = ccxt.RequestTimeout("lost")
        row = self.submit()
        self.assertEqual(row["issue"], "unavailable")
        self.assertEqual(row["remote_id"], TX)
        with self.assertRaises(ex.Blocked):
            ex.cancel(self.db, self.client, CFG, row)
        self.client.privatePostQueryOrders.side_effect = None
        row = ex.refresh(self.db, self.client, row)
        self.assertEqual(row["verified_state"], "partial")
        self.assertIsNone(row["issue"])
        self.client.privatePostAddOrder.assert_called_once()

    def test_cancel_ack_is_not_settlement(self):
        row = self.submit()
        row = ex.cancel(self.db, self.client, CFG, row)
        self.assertEqual(row["verified_state"], "partial")
        self.assertGreater(ex.show(row)["quote_reserved"], 0)
        self.assertIsNotNone(row["cancel_requested_at"])
        with self.assertRaises(ex.Blocked):
            ex.cancel(self.db, self.client, CFG, row)
        self.client.privatePostCancelOrder.assert_called_once()
