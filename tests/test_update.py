"""Host-side updater regression tests with local Git and a fake Docker CLI."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(
    all(shutil.which(x) for x in ("git", "bash", "flock", "timeout", "tar")),
    "requires host Git and shell tools",
)
class Update(unittest.TestCase):
    def test_auto_validation_then_activation(self):
        self.exercise(review=False)

    def test_compare_then_promote(self):
        self.exercise(review=True)

    def exercise(self, review):
        script = Path("bin/update").resolve()
        if not script.exists():
            self.skipTest("requires framework checkout")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            env = dict(
                os.environ,
                GIT_AUTHOR_NAME="Test",
                GIT_AUTHOR_EMAIL="test@example.invalid",
                GIT_COMMITTER_NAME="Test",
                GIT_COMMITTER_EMAIL="test@example.invalid",
                RO_CANO_AUTO_PAPER="true",
                TMPDIR=str(root),
                RO_CANO_LOG=str(root / "update.log"),
            )

            def git(cwd, *args):
                return subprocess.run(
                    ["git", "-C", str(cwd), *args],
                    check=True,
                    capture_output=True,
                    text=True,
                    env=env,
                ).stdout.strip()

            framework = root / "framework"
            framework.mkdir()
            git(framework, "init", "-b", "main")
            (framework / "tracked").write_text("framework")
            git(framework, "add", "tracked")
            git(framework, "commit", "-m", "framework")
            git(framework, "remote", "add", "origin", str(framework))
            (framework / "bin").mkdir()
            shutil.copy2(script, framework / "bin/update")
            (framework / "etc").mkdir()
            (framework / "etc/ro-cano.toml").write_text("source='demo'")

            upstream = root / "strategies"
            upstream.mkdir()
            git(upstream, "init", "-b", "main")
            (upstream / "my_first_algo.py").write_text(
                "def decide(bot): return bot.hold()\n"
            )
            (upstream / "API_VERSION").write_text("1\n")
            git(upstream, "add", ".")
            git(upstream, "commit", "-m", "first")
            subprocess.run(
                ["git", "clone", str(upstream), str(framework / "algo")],
                check=True,
                capture_output=True,
                env=env,
            )
            algo = framework / "algo"
            old = git(algo, "rev-parse", "HEAD")
            (upstream / "my_first_algo.py").write_text(
                "def decide(bot): return bot.buy()\n"
            )
            git(upstream, "commit", "-am", "candidate")
            new = git(upstream, "rev-parse", "HEAD")
            fake = root / "fake"
            fake.mkdir()
            docker = fake / "docker"
            docker.write_text("""#!/bin/sh
case "$*" in
  'compose ps -q runner') echo container ;;
  'inspect --format {{.Image}} container') echo image ;;
  'compose exec -T runner python -c print('* ) echo my_first_algo ;;
  'compose exec -T runner python -m ro_cano.review snapshot'* ) echo "frozen prices" ;;
  'compose exec -T runner python -m ro_cano.review approve '* ) echo "$TARGET $EXPECTED" ;;
  'run '*' -m ro_cano.review evaluate '* ) cat >> "$INPUTS"; echo '{}';;
  'run '*' -m ro_cano.review report '* ) echo '{"mode":"paper"}' ;;
  'run '*' -m ro_cano.review fingerprint '* ) echo "${ACTUAL:-$EXPECTED}" ;;
  'run '* ) [ "$FAIL_VALIDATION" != 1 ] ;;
  'compose up '* ) echo restart >> "$RESTART_LOG" ;;
  'compose exec -T runner python -c '* )
    if [ "${FAIL_START:-0}" = 1 ]; then
      [ "${FAIL_RECOVERY:-0}" != 1 ] && [ "$(git -C algo rev-parse HEAD)" != "$TARGET" ]
    fi ;;
  *) exit 8 ;;
esac
""")
            docker.chmod(0o755)
            # Avoid the real updater's readiness delay in the mocked environment.
            sleep = fake / "sleep"
            sleep.write_text("#!/bin/sh\nexit 0\n")
            sleep.chmod(0o755)
            env.update(
                PATH=f"{fake}:{env['PATH']}",
                RESTART_LOG=str(root / "restarts"),
                FAIL_VALIDATION="1",
                TARGET=new,
                EXPECTED="a" * 64,
                INPUTS=str(root / "inputs"),
            )

            def update(*args):
                return subprocess.run(
                    ["bash", "bin/update", *(args or ("--auto",))],
                    cwd=framework,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )

            checked = update("--check")
            self.assertEqual(checked.returncode, 0)
            self.assertIn("(up-to-date)", checked.stdout)
            self.assertIn("(fast-forward)", checked.stdout)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
            self.assertFalse((root / "restarts").exists())
            failed = update()
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
            self.assertFalse((root / "restarts").exists())
            env["FAIL_VALIDATION"] = "0"
            roster = framework / "etc/runners.toml"
            roster.write_text("[runners.my_first_algo]\n[runners.second]\n")
            for mode in ("--auto", "--paper", "--compare", "--promote"):
                blocked = update(mode, new)
                self.assertNotEqual(blocked.returncode, 0)
                self.assertIn("Multi-runner configuration", blocked.stdout)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
            self.assertFalse((root / "restarts").exists())
            roster.unlink()
            if not review:
                env["FAIL_START"] = "1"
                failure = update()
                self.assertNotEqual(failure.returncode, 0)
                self.assertIn("Restored and verified", failure.stdout)
                self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
                env["FAIL_RECOVERY"] = "1"
                failure = update()
                self.assertNotEqual(failure.returncode, 0)
                self.assertIn("ROLLBACK FAILED", failure.stdout)
                self.assertNotIn("Restored and verified", failure.stdout)
                self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
                self.assertEqual((root / "restarts").read_text(), "restart\n" * 4)
                (root / "restarts").unlink()
                del env["FAIL_START"], env["FAIL_RECOVERY"]
            if review:
                compared = update("--compare", new, "--minutes", "30")
                self.assertEqual(
                    compared.returncode, 0, compared.stdout + compared.stderr
                )
                self.assertEqual(
                    (root / "inputs").read_text(), "frozen prices\nfrozen prices\n"
                )
                self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
                self.assertFalse((root / "restarts").exists())
                (record,) = (framework / ".reviews").glob("*.json")
                original = record.read_bytes()
                record.write_bytes(original + b"bad")
                self.assertNotEqual(update("--promote", record.stem).returncode, 0)
                record.write_bytes(original)
                env["ACTUAL"] = "b" * 64
                self.assertNotEqual(update("--promote", record.stem).returncode, 0)
                self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
                self.assertFalse((root / "restarts").exists())
                del env["ACTUAL"]
                passed = update("--promote", record.stem)
            else:
                passed = update()
            self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), new)
            self.assertEqual((root / "restarts").read_text(), "restart\n")
            self.assertNotEqual(update("--rollback", old).returncode, 0)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), new)
            env["RO_CANO_AUTO_PAPER"] = "false"
            rolled = update("--rollback", old)
            self.assertEqual(rolled.returncode, 0, rolled.stdout + rolled.stderr)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
            self.assertEqual((root / "restarts").read_text(), "restart\n" * 2)
            self.assertNotEqual(update("--rollback", new).returncode, 0)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
