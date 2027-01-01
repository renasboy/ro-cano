"""Offline alerts and host-side failure paths. Never contact an exchange or bot."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import psycopg

from ro_cano.ops import __main__ as ops


class Diagnostics(unittest.TestCase):
    def probe(self, latest, *rows):
        db = Mock()
        db.execute.side_effect = [
            Mock(fetchone=Mock(return_value=(latest,))),
            Mock(fetchall=Mock(return_value=rows)),
        ]
        return ops.issues(db, "demo BTC/EUR", {"one": "a", "two": "b"}, 600)

    def test_manual_pause_and_warmup_are_not_incidents(self):
        self.assertEqual(
            self.probe(
                600,
                ("one", "a", True, "manual", True, 60, False),
                ("two", "b", False, None, True, None, False),
            ),
            [],
        )

    def test_detects_risk_stale_worker_lag_and_settlement(self):
        self.assertEqual(
            self.probe(
                600,
                ("one", "a", True, "capital_exhausted", False, 60, True),
                ("two", "old", False, None, True, 60, False),
            ),
            [
                "one: stale worker",
                "one: settlement overdue",
                "one: risk pause",
                "two: revision mismatch",
                "two: decisions behind feed",
            ],
        )

    def test_feed_and_roster(self):
        for latest, issue in (
            (None, "missing candles"),
            (420 - 60, "stale candles"),
            (720, "future candle"),
        ):
            self.assertEqual(
                self.probe(latest, ("extra", "c", False, None, True, None, False)),
                [
                    issue,
                    "unexpected active session",
                    "one: missing session",
                    "two: missing session",
                ],
            )

    def test_paper_storage_is_aggregate_only(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = [
            (name, 8192, 16384, 32768)
            for name in ("candles", "decisions", "paper_orders", "sessions", "reports")
        ]
        self.assertEqual(
            ops.storage(db)["candles"],
            dict(heap_bytes=8192, index_bytes=16384, total_bytes=32768),
        )
        query = db.execute.call_args.args[0]
        self.assertNotIn("execution_orders", query)
        self.assertNotIn("account_observations", query)
        db.execute.return_value.fetchall.return_value = []
        self.assertRaises(ValueError, ops.storage, db)

    def test_transport_requires_acknowledgement_and_config(self):
        with (
            patch.object(ops, "urlopen") as post,
            patch.dict(os.environ, {}, clear=True),
        ):
            self.assertFalse(ops.notify("test"))
            post.assert_not_called()
            os.environ.update(TELEGRAM_TOKEN="fake", TELEGRAM_CHAT="fake")
            for body, result in (
                (b'{"ok":true}', True),
                (b'{"ok":false}', False),
                (b"invalid", False),
            ):
                post.return_value.__enter__.return_value = BytesIO(body)
                self.assertEqual(ops.notify("test"), result)
            post.side_effect = OSError("private")
            self.assertFalse(ops.notify("test"))


@unittest.skipUnless(os.getenv("TEST_DSN"), "requires disposable PostgreSQL")
class DiagnosticsDB(unittest.TestCase):
    def test_worker_and_order_ages(self):
        with psycopg.connect(os.environ["TEST_DSN"], autocommit=True) as db:
            db.execute("create temp table probe(x int)")
            db.execute("set search_path to pg_temp")
            for name in ("schema.sql", "migrations/004.sql", "migrations/009.sql"):
                db.execute(Path("deploy", name).read_text())
            db.execute("insert into candles values('demo',600,1,1,1,1,1)")
            db.execute("""insert into sessions(market,strategy,revision,wallet,worker_seen_at)
                       values('demo','one','a','{}',clock_timestamp())""")
            db.execute("insert into decisions(session_id,t,side) values(1,360,'buy')")
            self.assertEqual(
                ops.issues(db, "demo", {"one": "a"}, 600),
                ["one: settlement overdue", "one: decisions behind feed"],
            )
            db.execute("update decisions set processed=true")
            db.execute("update sessions set paused=true,pause_reason='manual'")
            self.assertEqual(ops.issues(db, "demo", {"one": "a"}, 600), [])
            db.execute("update sessions set worker_seen_at=now()-interval '91 seconds'")
            self.assertEqual(
                ops.issues(db, "demo", {"one": "a"}, 600), ["one: stale worker"]
            )


@unittest.skipUnless(
    Path("bin/maintenance").exists() and shutil.which("flock"), "requires host checkout"
)
class Maintenance(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        for directory in ("bin", "deploy"):
            (self.root / directory).mkdir()
        for file in (
            "bin/maintenance",
            "bin/health",
            "bin/backup",
            "bin/restore-check",
            "deploy/restore-check.sh",
            "deploy/backup-counts.sql",
        ):
            shutil.copy2(file, self.root / file)
        self.env = dict(
            os.environ,
            PATH=f"{self.root}:{os.environ['PATH']}",
            TMPDIR=str(self.root),
            RO_CANO_HEALTH_TELEGRAM="false",
        )
        docker = self.root / "docker"
        docker.write_text("""#!/bin/sh
set -eu
if [ "$2" = "${BLOCK:-}" ]; then
    trap '' TERM INT
    touch blocked
    sleep 30
fi
case "$*" in
 'compose ps --services --status running') printf '%s\\n' db runner listener ${EXECUTOR-executor} ;;
 'compose exec -T runner python -m ro_cano.ops health') echo "${PROBE:-OK}" ;;
 'compose exec -T executor python -m ro_cano.ops notify') cat >> notifications; [ "${FAIL:-0}" != 1 ] ;;
 'compose exec -T db psql '*)
    read -r line; read -r line; echo '00000001-00000001-1'
    cat >/dev/null
    for i in $(seq 12); do echo "table$i|1"; done ;;
 'compose exec -T db pg_dump '* ) echo "dump"; [ "${FAIL:-0}" != 1 ] ;;
 'run --rm -i --pull never --network none --read-only --user postgres '* )
    cat >/dev/null; touch launched; cat backup/counts
    if [ "${FAIL:-0}" = 1 ]; then echo unexpected; fi ;;
 *) exit 9 ;;
esac
""")
        docker.chmod(0o755)

    def invoke(self, *args, ok=True):
        result = subprocess.run(
            ["bin/maintenance", *args],
            cwd=self.root,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_backup_integrity_and_isolation(self):
        self.invoke("backup", "backup")
        path = self.root / "backup"
        self.assertEqual(path.stat().st_mode & 0o777, 0o700)
        self.assertEqual((path / "database.dump").stat().st_mode & 0o777, 0o600)
        self.invoke("backup", "backup", ok=False)
        self.invoke("restore-check", "backup", "production", ok=False)
        self.invoke("restore-check", "backup")
        (self.root / "launched").unlink()
        self.env["FAIL"] = "1"
        self.invoke("restore-check", "backup", ok=False)
        (self.root / "launched").unlink()
        self.invoke("backup", "failed", ok=False)
        self.assertFalse((self.root / "failed/SHA256SUMS").exists())
        (path / "database.dump").write_bytes(b"corrupt")
        self.assertIn("checksum", self.invoke("restore-check", "backup", ok=False))
        self.assertFalse((self.root / "launched").exists())

    def test_interrupt_releases_health_lock(self):
        for step in ("ps", "exec"):
            with self.subTest(step=step):
                blocked = self.root / "blocked"
                blocked.unlink(missing_ok=True)
                worker = subprocess.Popen(
                    ["bin/maintenance", "health"],
                    cwd=self.root,
                    env=dict(self.env, BLOCK=step),
                    start_new_session=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                try:
                    deadline = time.monotonic() + 4
                    while not blocked.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(blocked.exists())
                    worker.send_signal(signal.SIGINT)
                    _, stderr = worker.communicate(timeout=5)
                    self.assertEqual(worker.returncode, 130, stderr)
                    self.assertIn("Checking Compose services", stderr)
                    if step == "exec":
                        self.assertIn("Checking paper health in runner", stderr)
                    self.assertIn("health: OK", self.invoke("health"))
                finally:
                    if worker.poll() is None:
                        worker.kill()
                        worker.communicate(timeout=5)

    def test_local_and_deduplicated_health_alerts(self):
        self.invoke("health")
        self.env["EXECUTOR"] = ""
        self.assertIn("executor not running", self.invoke("health", ok=False))
        self.assertFalse((self.root / "notifications").exists())
        del self.env["EXECUTOR"]
        self.env.update(RO_CANO_HEALTH_TELEGRAM="true", PROBE="stale candles", FAIL="1")
        self.assertIn("will retry", self.invoke("health", ok=False))
        self.assertFalse((self.root / ".health-state").exists())
        self.env["FAIL"] = "0"
        self.invoke("health", ok=False)
        self.invoke("health", ok=False)
        self.env["PROBE"] = "OK"
        self.invoke("health")
        self.invoke("health")
        self.assertEqual(
            (self.root / "notifications").read_text().splitlines(),
            ["Ro Cano paper alert: stale candles"] * 2
            + ["Ro Cano paper health recovered"],
        )
