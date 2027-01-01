"""Offline notification tests; never use a real chat, token, or service."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from ro_cano import app, workers
from ro_cano.ops import __main__ as ops
from ro_cano.ops import telegram as tg


class Telegram(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "notifications.toml"
        shutil.copy("etc/notifications.example.toml", self.root)
        self.enterContext(patch.object(tg, "CONFIG", self.config))
        self.enterContext(
            patch.dict(
                os.environ,
                {"TELEGRAM_TOKEN": "123:dummy", "TELEGRAM_CHAT": "345"},
                clear=True,
            )
        )
        self.post = self.enterContext(
            patch.object(tg, "build_opener")
        ).return_value.open

    def settings(self, extra=""):
        self.config.write_text("[telegram]\nenabled = true\nchat_id = -456\n" + extra)

    def cli(self, *args):
        output = StringIO()
        with patch("sys.argv", ["telegram", *args]), redirect_stdout(output):
            tg.main()
        return output.getvalue()

    def reply(self, result):
        self.post.return_value.__enter__.return_value = BytesIO(
            json.dumps(dict(ok=True, result=result)).encode()
        )

    def test_chat_discovery_is_read_only_and_does_not_print_messages(self):
        self.reply(
            [
                {
                    "message": {
                        "chat": {"type": "private", "id": 456},
                        "text": "private words",
                    }
                },
                {
                    "message": {
                        "chat": {"type": "group", "id": -456},
                        "text": "match this",
                    }
                },
                {
                    "message": {
                        "chat": {"type": "group", "id": -456},
                        "text": "match this",
                    }
                },
            ]
        )
        self.assertEqual(
            self.cli("chat-id", "--match", "match this", "--wait", "3"), "group: -456\n"
        )
        self.assertEqual(
            parse_qs(self.post.call_args.args[1].decode()),
            {"timeout": ["3"], "limit": ["100"]},
        )
        self.reply([])
        with self.assertRaisesRegex(SystemExit, "No matching chat"):
            self.cli("chat-id")

    def test_configuration_and_test_message(self):
        self.settings('[events]\nbuy_filled=false\n[messages]\ntest="Ciao Mario!"')
        self.assertNotIn("buy_filled", self.cli("check", "--offline"))
        self.post.assert_not_called()
        self.reply({"username": "fakebot"})
        self.assertIn("@fakebot", self.cli("check"))
        self.reply({"message_id": 1})
        self.assertIn("accepted", self.cli("test"))
        self.assertEqual(
            parse_qs(self.post.call_args.args[1].decode()),
            {"chat_id": ["-456"], "text": ["Ciao Mario!"]},
        )
        self.reply({"message_id": 2})
        self.cli("test", "--message", "Hello!")
        self.assertIn(b"text=Hello%21", self.post.call_args.args[1])

    def test_bad_settings_and_transport_never_echo_secrets(self):
        for extra in (
            'token="private"',
            "[events]\nunknown=true",
            '[events]\nhealth_alert="true"',
            '[messages]\nbuy_filled="{price.__class__}"',
            '[messages]\nhealth_alert="{price}"',
            '[messages]\nhealth_alert="{status:100000000}"',
            '[messages]\nhealth_alert="{"',
        ):
            self.settings(extra)
            with self.assertRaises(tg.Problem):
                tg.settings()
        self.settings()
        self.post.side_effect = OSError("123:dummy")
        with self.assertRaises(SystemExit) as error:
            self.cli("test")
        self.assertNotIn("dummy", str(error.exception))

    def test_disabled_and_legacy(self):
        self.assertIsNone(tg.settings().render("buy_filled"))
        shutil.copy(self.root / "notifications.example.toml", self.config)
        with self.assertRaisesRegex(SystemExit, "disabled"):
            self.cli("test")
        self.post.assert_not_called()

    def test_health_templates_are_independent(self):
        self.settings(
            '[events]\nhealth_recovered=false\n[messages]\nhealth_alert="Problem: {status}"'
        )
        with patch.object(tg, "send") as send:
            ops.health_notification("stale candles")
            ops.health_notification("OK")
            send.assert_called_once_with("-456", "Problem: stale candles")

    def test_sender_respects_switches_and_queues_only_enabled_events(self):
        self.settings(
            '[events]\nbuy_filled=false\n[messages]\nsell_filled="{strategy} {amount} @ {price}"'
        )
        with patch.object(tg, "Thread"):
            sender = tg.Sender()
        sender.submit("buy_filled", strategy="maddog", amount=1, price=42)
        sender.submit("sell_filled", strategy="maddog", amount=1, price=42)
        self.assertEqual(sender.queue.get_nowait(), ("-456", "maddog 1 @ 42"))
        self.assertTrue(sender.queue.empty())
        self.config.write_text("invalid TOML")
        with patch("sys.stderr", new=StringIO()):
            sender.submit("sell_filled")
        self.assertTrue(sender.queue.empty())

    def test_repeated_worker_errors_are_suppressed_until_a_decision_commits(self):
        db = Mock()
        db.__enter__ = Mock(return_value=db)
        db.__exit__ = Mock(return_value=False)
        outcomes = [
            ValueError(),
            ValueError(),
            None,
            ValueError(),
            True,
            ValueError(),
            False,
        ]
        with (
            patch.object(workers.psycopg, "connect", return_value=db),
            patch.object(app, "require_schema"),
            patch.object(app, "load"),
            patch.object(app, "revision", return_value="rev"),
            patch.object(app, "run", side_effect=outcomes),
            patch.object(workers.time, "sleep"),
            patch.object(workers.traceback, "print_exc"),
            patch("sys.stderr", new=StringIO()),
        ):
            workers.worker("maddog", 7, "rev")
        self.assertEqual(db.execute.call_count, 2)

    def test_worker_event_hides_exception_details(self):
        db = Mock()
        workers.report_failure(db, "maddog", 17, ValueError("private message"))
        payload = db.execute.call_args.args[1][0]
        self.assertNotIn("private message", payload)
        sender = Mock()
        tg.Sender.on_failure(sender, Mock(payload=payload))
        self.assertEqual(sender.submit.call_args.args, ("strategy_failed",))
        self.assertEqual(sender.submit.call_args.kwargs["error"], "ValueError")


class Settlement(unittest.TestCase):
    def run_tick(self, side="buy", pct=50, t=60, commit=True, wallet=None):
        db = Mock()
        sender = Mock(failed=set())

        @contextmanager
        def transaction():
            yield
            sender.submit.assert_not_called()
            if not commit:
                raise RuntimeError("rolled back")

        db.transaction.side_effect = transaction
        account = wallet or app.Wallet()
        db.execute.side_effect = [
            Mock(fetchone=Mock(return_value=(100, 100))),
            Mock(fetchall=Mock(return_value=[(7, "maddog")])),
            Mock(
                fetchone=Mock(
                    return_value=(
                        vars(account),
                        "maddog",
                        False,
                        None,
                        {},
                        app.default.stored(),
                    )
                )
            ),
            Mock(fetchall=Mock(return_value=[(t, side, pct)])),
            Mock(rowcount=1),
            Mock(rowcount=1),
            Mock(rowcount=1),
        ]
        with (
            patch.object(app.traceback, "print_exc"),
            patch("sys.stderr", new=StringIO()),
        ):
            app.execute(db, 120, sender)
        return sender.submit

    def test_order_events_follow_commits_only(self):
        for expected, params in (
            ("buy_filled", {}),
            ("sell_filled", dict(side="sell", wallet=app.Wallet(units=2, cost=180))),
            ("order_rejected", dict(side="sell")),
            ("order_expired", dict(t=0)),
            ("settlement_failed", dict(commit=False)),
        ):
            with self.subTest(expected):
                send = self.run_tick(**params)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(send.call_args.args, (expected,))
                self.assertEqual(send.call_args.kwargs["session_id"], 7)
        self.run_tick(side="hold", pct=0).assert_not_called()


@unittest.skipUnless(Path("bin/telegram").exists(), "requires host checkout")
class Host(unittest.TestCase):
    def test_setup_idempotent_and_cli_forwarding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in ("bin/telegram", "etc/notifications.example.toml"):
                (root / path).parent.mkdir()
                shutil.copy(path, root / path)
            env = root / ".env"
            env.write_text("TELEGRAM_TOKEN=keep")
            docker = root / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> calls\n')
            docker.chmod(0o755)

            def run(*args):
                return subprocess.check_output(
                    ["bin/telegram", *args],
                    cwd=root,
                    text=True,
                    env=dict(os.environ, PATH=f"{root}:{os.environ['PATH']}"),
                )

            self.assertIn("@BotFather", run("setup"))
            config = root / "etc/notifications.toml"
            config.write_text("keep")
            run("setup")
            self.assertEqual(config.read_text(), "keep")
            self.assertEqual(env.read_text(), "TELEGRAM_TOKEN=keep\nTELEGRAM_CHAT=\n")
            run("test", "--message", "hello world")
            self.assertEqual(
                (root / "calls").read_text().splitlines(),
                [
                    "compose",
                    "exec",
                    "-T",
                    "executor",
                    "python",
                    "-m",
                    "ro_cano.ops.telegram",
                    "test",
                    "--message",
                    "hello world",
                ],
            )

    def test_install_timer_uses_deployment_user_and_preserves_existing_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in (
                "bin/telegram",
                "deploy/ro-cano@.service",
                "deploy/ro-cano@health.timer",
            ):
                (root / path).parent.mkdir(exist_ok=True)
                shutil.copy(path, root / path)
            units = root / "units"
            units.mkdir()
            install = root / "bin/telegram"
            install.write_text(
                install.read_text().replace("/etc/systemd/system", str(units))
            )
            for name, body in {
                "id": 'if [ "$1" = -u ]; then echo 1001; else echo paperuser; fi',
                "sudo": 'exec "$@"',
                "systemctl": 'echo "$*" >> calls',
            }.items():
                command = root / name
                command.write_text("#!/bin/sh\n" + body + "\n")
                command.chmod(0o755)

            def run():
                return subprocess.run(
                    ["bin/telegram", "install-timer"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    env=dict(os.environ, PATH=f"{root}:{os.environ['PATH']}"),
                )

            self.assertEqual(run().returncode, 0)
            service = units / "ro-cano@health.service"
            self.assertIn("User=paperuser", service.read_text())
            self.assertIn(f"ExecStart={root}/bin/maintenance %i", service.read_text())
            self.assertIn(
                "enable --now ro-cano@health.timer", (root / "calls").read_text()
            )
            self.assertEqual(run().returncode, 0)
            service.write_text("local customization")
            self.assertNotEqual(run().returncode, 0)
            self.assertEqual(service.read_text(), "local customization")
