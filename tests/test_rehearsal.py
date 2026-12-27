import os
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from ro_cano import rehearsal as sim
from ro_cano.orders import State
from ro_cano.settlement import verify


def order(side="buy", scenario="filled"):
    return dict(
        client_id=uuid4(),
        side=side,
        symbol="BTC/EUR",
        scenario=scenario,
        price=Decimal(100),
        amount=Decimal(1),
        rate=sim.RATE,
        remote_id=None,
        verified_state="pending",
    )


class Settlement(unittest.TestCase):
    def test_exact_fees_and_duplicate_trades(self):
        for side in ("buy", "sell"):
            intent = order(side)
            ack, receipt = sim.simulate(intent)
            self.assertEqual(ack, receipt)
            receipt["trades"].append(receipt["trades"][0])
            state, fills = verify(intent, {}, receipt)
            self.assertEqual(state.state, State.FILLED)
            self.assertEqual(len(fills), 2)
            self.assertEqual(
                sum(f.fee for f in fills.values()),
                Decimal("0.099" if side == "buy" else "0.101"),
            )
            intent.update(remote_id=state.remote_id, verified_state=state.state)
            self.assertEqual(verify(intent, fills, receipt), (state, {}))

    def test_incomplete_or_conflicting_fills(self):
        intent = order()
        _, report = sim.simulate(intent)
        first, second = report["trades"]
        for change in (
            {"trades": [first]},
            {"trades": None},
            {"clientOrderId": None},
            {"side": "sell"},
            {"symbol": "ETH/EUR"},
            {"price": "99"},
            {"trades": [first, second | {"id": first["id"]}]},
            {"trades": [first, second | {"fee": "0"}]},
            {"trades": [first, second | {"order": "other"}]},
            {"trades": [first, second | {"currency": "BTC"}]},
            {"trades": [first, second | {"price": "101", "fee": "0.0606"}]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(intent, {}, report | change)

    def test_partial_cancellation_and_regression(self):
        intent = order(scenario="partial-cancel")
        ack, final = sim.simulate(intent)
        state, fills = verify(intent, {}, ack)
        self.assertEqual(state.state, State.PARTIAL)
        intent.update(remote_id=state.remote_id, verified_state=state.state)
        cancelled, new = verify(intent, fills, final)
        self.assertEqual(cancelled.state, State.CANCELLED)
        self.assertEqual(new, {})
        intent["verified_state"] = cancelled.state
        with self.assertRaises(ValueError):
            verify(intent, fills, ack)
        with self.assertRaises(ValueError):
            verify(
                intent,
                fills,
                final
                | {"trades": [final["trades"][0] | {"price": "98", "fee": "0.0392"}]},
            )

    def test_timeout_and_missing_are_distinct(self):
        ack, receipt = sim.simulate(order(scenario="timeout"))
        self.assertIsNone(ack)
        self.assertEqual(receipt["status"], "closed")
        self.assertEqual(sim.simulate(order(scenario="missing")), (None, None))


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class RehearsalDB(unittest.TestCase):
    def setUp(self):
        self.db = psycopg.connect(
            os.environ["TEST_DSN"], autocommit=True, row_factory=dict_row
        )
        self.addCleanup(self.db.close)
        self.db.execute("create temp table schema_versions(version int primary key)")
        self.db.execute("set search_path to pg_temp")
        self.db.execute(Path("deploy/migrations/006.sql").read_text())

    def test_timeout_and_restart(self):
        key = sim.prepare(self.db, "timeout", "buy")
        self.assertEqual(sim.status(self.db, key)["quote_reserved"], Decimal("100.1"))
        self.assertIsNone(sim.send_once(self.db, key))
        self.assertEqual(sim.status(self.db, key)["state"], "unknown")
        with self.assertRaises(ValueError):
            sim.send_once(self.db, key)
        for _ in range(2):
            row = sim.recover(self.db, key)
            self.assertEqual(row["state"], "filled")
            self.assertEqual(row["fills"], 2)
            self.assertEqual(row["quote_reserved"], 0)
            self.assertEqual(row["quote_free"], Decimal("900.901"))
            self.assertEqual(row["base_free"], 2)

    def test_no_submission_inside_a_transaction(self):
        key = sim.prepare(self.db, "filled", "buy")
        with self.db.transaction(), self.assertRaises(ValueError):
            sim.send_once(self.db, key)
        self.assertEqual(sim.status(self.db, key)["state"], "pending")

    def test_missing_never_releases_or_resends(self):
        key = sim.prepare(self.db, "missing", "sell")
        with self.assertRaises(ValueError):
            sim.recover(self.db, key)
        sim.send_once(self.db, key)
        for _ in range(2):
            row = sim.recover(self.db, key)
            self.assertEqual(row["state"], "unknown")
            self.assertEqual(row["issue"], "unavailable")
            self.assertEqual(row["base_reserved"], 1)
            self.assertEqual(row["base_free"], 0)
            with self.assertRaises(ValueError):
                sim.send_once(self.db, key)

    def test_partial_sell_and_unknown_hold(self):
        key = sim.prepare(self.db, "partial-cancel", "sell")
        ack = sim.send_once(self.db, key)
        row = sim.apply(self.db, key, ack)
        self.assertEqual(row["state"], "partial")
        self.assertEqual(row["base_reserved"], Decimal("0.6"))
        self.assertEqual(row["quote_free"], Decimal("1040.3596"))
        bad = sim.apply(self.db, key, ack | {"filled": "0.2"})
        self.assertEqual(bad["state"], "unknown")
        self.assertEqual(bad["base_reserved"], Decimal("0.6"))
        row = sim.recover(self.db, key)
        self.assertEqual(row["state"], "cancelled")
        self.assertEqual(row["base_free"], Decimal("0.6"))
        self.assertEqual(row["base_reserved"], 0)
        self.assertEqual(row["fills"], 1)

    def test_rejection_and_failed_send(self):
        key = sim.prepare(self.db, "rejected", "buy")
        row = sim.apply(self.db, key, sim.send_once(self.db, key))
        self.assertEqual(row["state"], "rejected")
        self.assertEqual(row["quote_free"], 1000)
        self.assertEqual(row["fills"], 0)
        key = sim.prepare(self.db, "timeout", "buy")
        with (
            patch.object(sim, "simulate", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            sim.send_once(self.db, key)
        self.assertEqual(sim.status(self.db, key)["state"], "unknown")
        with self.assertRaises(ValueError):
            sim.send_once(self.db, key)

    def test_transaction_rollback_and_retry(self):
        key = sim.prepare(self.db, "timeout", "buy")
        sim.send_once(self.db, key)
        self.db.execute("alter table rehearsal_fills add check (trade_id <> 'two')")
        with self.assertRaises(psycopg.errors.CheckViolation):
            sim.recover(self.db, key)
        row = sim.status(self.db, key)
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["fills"], 0)
        self.assertEqual(row["quote_reserved"], Decimal("100.1"))
