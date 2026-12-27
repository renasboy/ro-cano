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
from ro_cano import guard
from ro_cano import kraken_spot as spot

D = Decimal
CFG = ex.Settings(
    "test",
    "fake-key",
    "fake-secret",
    D("100"),
    D("0.01"),
    enabled=True,
    max_daily_eur=D("150"),
)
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
    client.privatePostOpenOrders = Mock(return_value=reply(open={}))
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
        client.privatePostBalanceEx.return_value = reply(
            ZEUR=dict(balance="50.1"), XXBT=dict(balance="0.002")
        )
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
            self.db.execute(
                Path("deploy/migrations/008.sql")
                .read_text()
                .replace(
                    "public.require_execution_guard", "pg_temp.require_execution_guard"
                )
            )
        guard.arm(self.db, CFG, 0)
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
        original = self.client.privatePostBalanceEx.return_value
        self.client.privatePostBalanceEx.return_value = reply(
            ZEUR=dict(balance="1"), XXBT=dict(balance="0.002")
        )
        with self.assertRaises(ex.Blocked):
            self.submit()
        self.client.privatePostBalanceEx.return_value = original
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

    def test_stop_without_credentials_and_preview_invalidation(self):
        with (
            patch.object(ex.Settings, "exchange") as connect,
            redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(ex.run(self.db, SimpleNamespace(command="stop")), 0)
            self.assertEqual(ex.run(self.db, SimpleNamespace(command="status")), 0)
            connect.assert_not_called()
        self.assertNotIn("key_hash", out.getvalue())
        self.assertFalse(guard.status(self.db)["armed"])
        with self.assertRaises(ex.Blocked):
            self.submit()
        self.client.privatePostAddOrder.return_value = reply(
            descr=dict(order="validation")
        )
        preview = self.preview()
        self.assertIsNone(preview["guard_epoch"])
        guard.arm(self.db, CFG, guard.status(self.db)["epoch"])
        for row in (self.row, preview):
            with self.assertRaises(ex.Blocked):
                ex.submit(self.db, self.client, CFG, row)
        self.client.privatePostAddOrder.assert_called_once()

    def test_arm_requires_explicit_account_and_daily_cap(self):
        guard.stop(self.db)
        args = SimpleNamespace(command="arm", confirm="arm test")
        with patch.object(ex.Settings, "exchange", return_value=self.client) as connect:
            for cfg in (
                replace(CFG, enabled=False),
                replace(CFG, max_daily_eur=None),
                replace(CFG, account="other"),
            ):
                with self.assertRaises(ex.Blocked):
                    ex.run(self.db, args, cfg)
            connect.assert_not_called()
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(ex.run(self.db, args, CFG), 0)
            self.assertNotIn("fake-key", out.getvalue())
            self.assertNotIn("key_hash", out.getvalue())
        self.assertTrue(guard.status(self.db)["armed"])
        self.client.privatePostAddOrder.assert_not_called()

    def test_stop_during_arm_and_submit_preflight(self):
        original = self.client.privatePostBalanceEx.return_value

        def stop():
            guard.stop(self.db)
            return original

        self.client.privatePostBalanceEx.side_effect = stop
        with self.assertRaises(ex.Blocked):
            self.submit()
        self.assertIsNone(ex.get(self.db, self.row["client_id"])["submitted_at"])
        with patch.object(ex.Settings, "exchange", return_value=self.client):
            with self.assertRaises(ex.Blocked):
                ex.run(self.db, SimpleNamespace(command="arm", confirm="arm test"), CFG)
        self.assertFalse(guard.status(self.db)["armed"])
        self.client.privatePostAddOrder.assert_not_called()

    def test_expired_approval_or_settings_change(self):
        for cfg in (
            replace(CFG, max_daily_eur=D("200")),
            replace(CFG, max_order_eur=D("90")),
        ):
            with self.assertRaises(ex.Blocked):
                ex.submit(self.db, self.client, cfg, self.row)
        self.db.execute(
            "UPDATE execution_guard SET armed_until=clock_timestamp()-interval '1 second'"
        )
        with self.assertRaises(ex.Blocked):
            self.submit()
        self.client.privatePostAddOrder.assert_not_called()

    def test_balance_hold_change_and_foreign_orders(self):
        for data in (
            reply(
                ZEUR=dict(balance="102", hold_trade="11"), XXBT=dict(balance="0.002")
            ),
            reply(
                ZEUR=dict(balance="101", hold_trade="10"), XXBT=dict(balance="0.003")
            ),
        ):
            self.client.privatePostBalanceEx.return_value = data
            with self.assertRaisesRegex(ex.Blocked, "changed"):
                self.submit()
        for value in (None, [], {"another-order": {}}):
            self.client.privatePostOpenOrders.return_value = reply(open=value)
            with self.assertRaises(ex.Blocked):
                self.submit()
        self.client.privatePostAddOrder.assert_not_called()

    def test_cancelled_attempt_counts_until_utc_rollover(self):
        row = self.submit()
        self.client.privatePostQueryOrders.return_value = report(
            row, "canceled", "0.0004"
        )
        ex.cancel(self.db, self.client, CFG, row)
        self.assertEqual(guard.status(self.db)["used_eur"], D("50.0001"))
        self.client.privatePostAddOrder.return_value = reply(
            descr=dict(order="validated")
        )
        next_order = ex.preview(
            self.db, self.client, CFG, "sell", D("0.002"), D("50000")
        )
        self.client.privatePostAddOrder.reset_mock()
        with self.assertRaisesRegex(ex.Blocked, "Daily"):
            ex.submit(self.db, self.client, CFG, next_order)
        self.client.privatePostAddOrder.assert_not_called()
        self.db.execute(
            "UPDATE execution_orders SET submitted_at=now()-interval '1 day' WHERE submitted_at IS NOT NULL"
        )
        self.assertEqual(guard.status(self.db)["used_eur"], 0)

    def test_unknown_blocks_arm_but_stop_allows_recovery(self):
        self.client.privatePostAddOrder.side_effect = ccxt.RequestTimeout("private")
        row = self.submit()
        stopped = guard.stop(self.db)
        self.assertTrue(stopped["unresolved"])
        self.assertEqual(stopped["used_eur"], D("50.0001"))
        with self.assertRaises(ex.Blocked):
            guard.arm(self.db, CFG, stopped["epoch"])
        row = ex.refresh(self.db, self.client, row, TX)
        self.assertEqual(row["verified_state"], "partial")
        self.client.privatePostQueryOrders.return_value = report(
            row, "canceled", "0.0004"
        )
        self.assertEqual(
            ex.cancel(self.db, self.client, CFG, row)["verified_state"], "cancelled"
        )
        self.assertFalse(guard.status(self.db)["armed"])

    def test_legacy_preview_and_migration_rerun(self):
        self.db.execute(
            "UPDATE execution_orders SET guard_epoch=NULL, balance_snapshot=NULL"
        )
        self.db.execute(
            Path("deploy/migrations/008.sql")
            .read_text()
            .replace(
                "public.require_execution_guard", "pg_temp.require_execution_guard"
            )
        )
        self.assertTrue(guard.status(self.db)["armed"])
        with self.assertRaises(ex.Blocked):
            ex.submit(self.db, self.client, CFG, ex.get(self.db, self.row["client_id"]))
        self.client.privatePostAddOrder.assert_not_called()

    def test_old_client_cannot_bypass_stop(self):
        guard.stop(self.db)
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.db.execute(
                "UPDATE execution_orders SET submitted_at=now(),issue='awaiting_ack'"
            )
        self.assertIsNone(ex.get(self.db, self.row["client_id"])["submitted_at"])

    def test_legacy_order_remains_recoverable(self):
        row = self.submit()
        self.db.execute(
            "UPDATE execution_orders SET guard_epoch=NULL, balance_snapshot=NULL"
        )
        guard.stop(self.db)
        self.client.privatePostQueryOrders.return_value = report(row, "closed", "0.001")
        row = ex.refresh(self.db, self.client, ex.get(self.db, row["client_id"]))
        self.assertEqual(row["verified_state"], "filled")
        self.assertFalse(guard.status(self.db)["unresolved"])
