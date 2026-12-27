"""Verification does not arm a guard, touch wallets or rewrite reports."""

import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg

from ro_cano.ops import acceptance

EXPECTED = {"my_first_algo": "a", "boring_but_safe": "b"}
MARKET = "demo BTC/EUR"
STOPPED = {"armed": False, "armed_until": None, "unresolved": False}


class Verification(unittest.TestCase):
    def test_guard_must_be_explicitly_stopped(self):
        acceptance.check_guard(STOPPED)
        for state in (
            {},
            None,
            STOPPED | {"armed": True},
            STOPPED | {"unresolved": True},
            STOPPED | {"armed_until": "expired"},
            {"armed": False, "unresolved": False},
        ):
            with self.assertRaisesRegex(ValueError, "stopped"):
                acceptance.check_guard(state)

    def test_requires_demo_and_two_examples(self):
        db = Mock()
        with self.assertRaisesRegex(ValueError, "synthetic"):
            acceptance.evidence(db, "kraken BTC/EUR", EXPECTED, 600)
        with self.assertRaisesRegex(ValueError, "both examples"):
            acceptance.evidence(db, MARKET, {"one": "a"}, 600)
        db.execute.assert_not_called()

    def test_health_failure_blocks_verification(self):
        db = Mock()
        with patch.object(acceptance, "issues", return_value=["stale candles"]):
            with self.assertRaisesRegex(ValueError, "stale candles"):
                acceptance.evidence(db, MARKET, EXPECTED, 600)
        db.execute.assert_not_called()

    def test_missing_and_mismatched_results(self):
        db = Mock()
        with patch.object(acceptance, "issues", return_value=[]):
            for report in (None, (0, 900, 180), (0, 61, 180), (0, 60, None)):
                db.execute.return_value.fetchone.side_effect = [(1, False, 300), report]
                with self.assertRaisesRegex(ValueError, "backtest-compare"):
                    acceptance.evidence(db, MARKET, EXPECTED, 600)
            db.execute.return_value.fetchone.side_effect = [
                (1, False, 300),
                (0, 300, 10080),
                (2, True, 300),
                (60, 300, 180),
            ]
            with self.assertRaisesRegex(ValueError, "windows differ"):
                acceptance.evidence(db, MARKET, EXPECTED, 600)


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class VerificationDB(unittest.TestCase):
    def test_snapshot_is_read_only_and_revision_bound(self):
        with psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            for name in ("schema.sql", "migrations/004.sql", "migrations/009.sql"):
                db.execute(Path("deploy", name).read_text())
            db.execute("insert into candles values(%s,600,1,1,1,1,1)", (MARKET,))
            for i, (strategy, revision) in enumerate(EXPECTED.items(), 1):
                db.execute(
                    """insert into sessions(strategy,revision,market,wallet,worker_seen_at)
                    values(%s,%s,%s,'{}',now())""",
                    (strategy, revision, MARKET),
                )
                db.execute(
                    "insert into decisions(session_id,t,side) values(%s,600,'hold')",
                    (i,),
                )
                db.execute(
                    """insert into reports(market,strategy,revision,result)
                    values(%s,%s,%s,'{"start":300,"end":600,"lookback":180}')""",
                    (MARKET, strategy, revision),
                )
            with db.transaction():
                db.execute("set transaction read only")
                result = acceptance.evidence(db, MARKET, EXPECTED, 600)
                self.assertEqual(result["replay"], {"start": 300, "end": 600})
                self.assertEqual(set(result["sessions"]), set(EXPECTED))
            db.execute("update reports set revision='old'")
            with self.assertRaisesRegex(ValueError, "backtest-compare"):
                acceptance.evidence(db, MARKET, EXPECTED, 600)
            db.execute("update sessions set worker_seen_at=null")
            with self.assertRaisesRegex(ValueError, "stale worker"):
                acceptance.evidence(db, MARKET, EXPECTED, 600)
