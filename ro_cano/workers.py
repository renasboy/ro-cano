"""One process and connection per paper strategy, supervised by the runner."""

import signal
import subprocess
import sys
import time
import traceback

import psycopg

from . import app


def worker(name, sid, expected):
    if app.revision(name) != expected:
        raise SystemExit("Strategy or settings changed. Restart the runner.")
    fn = app.load(name)
    window = app.HistoryWindow()
    with psycopg.connect("", autocommit=True) as db:
        app.require_schema(db)
        while True:
            try:
                now = int(time.time()) // 60 * 60
                if app.run(db, sid, fn, now, window) is False:
                    return
            except psycopg.OperationalError:
                raise
            except Exception:
                print(f"Paper decision failed for {name}", file=sys.stderr)
                traceback.print_exc()
                time.sleep(15)
            else:
                time.sleep(3)


def supervise(sessions):
    """Restart only failed children. Never re-register an archived session."""
    commands = {
        name: [
            sys.executable,
            "-m",
            "ro_cano.workers",
            name,
            str(sid),
            app.revision(name),
        ]
        for name, sid in sessions.items()
    }
    children = {}

    def terminate(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    try:
        for name, command in commands.items():
            children[name] = subprocess.Popen(command)
        while children:
            time.sleep(5)
            for name, child in list(children.items()):
                code = child.poll()
                if code is None:
                    continue
                if code == 0:
                    del children[name]
                else:
                    print(
                        f"Restarting paper worker {name} after exit {code}",
                        file=sys.stderr,
                    )
                    children[name] = subprocess.Popen(commands[name])
    finally:
        for child in children.values():
            if child.poll() is None:
                child.terminate()
        for child in children.values():
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    worker(sys.argv[1], int(sys.argv[2]), sys.argv[3])
