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
  'run '* ) [ "$FAIL_VALIDATION" != 1 ] ;;
  'compose up '* ) echo restart >> "$RESTART_LOG" ;;
  'compose exec -T runner python -c '* ) exit 0 ;;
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
            )

            def update():
                return subprocess.run(
                    ["bash", "bin/update", "--auto"],
                    cwd=framework,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )

            failed = update()
            self.assertNotEqual(failed.returncode, 0, failed.stdout + failed.stderr)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), old)
            self.assertFalse((root / "restarts").exists())
            env["FAIL_VALIDATION"] = "0"
            passed = update()
            self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
            self.assertEqual(git(algo, "rev-parse", "HEAD"), new)
            self.assertEqual((root / "restarts").read_text(), "restart\n")
