"""One process and connection per paper strategy, supervised by the runner."""

import json
import signal
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime

import psycopg

from . import app


def report_failure(db, name, sid, error):
    # No secrets, exception text or bot token in the worker-to-executor signal.
    payload = json.dumps(
        dict(
            strategy=name,
            session_id=sid,
            market=app.market,
            time=datetime.now(UTC).isoformat(),
            error=type(error).__name__,
        )
    )
    try:
        db.execute("select pg_notify('ro_cano_paper_failures', %s)", (payload,))
    except Exception:
        print("Could not signal paper decision failure", file=sys.stderr)


def worker(name, sid, expected):
    if app.revision(name) != expected:
        raise SystemExit("Strategy or settings changed. Restart the runner.")
    fn = app.load(name)
    window = app.HistoryWindow()
    failed = False
    with psycopg.connect("", autocommit=True) as db:
        app.require_schema(db)
        while True:
            try:
                now = int(time.time()) // 60 * 60
                result = app.run(db, sid, fn, now, window)
                if result is False:
                    return
                if result is True:
                    failed = False
            except psycopg.OperationalError:
                raise
            except Exception as error:
                if not failed:
                    report_failure(db, name, sid, error)
                    failed = True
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
