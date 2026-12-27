"""Read-only evidence for the two-runner paper demo. Not a live readiness check."""

import json
import sys
import time
import tomllib
from pathlib import Path

import psycopg

from .__main__ import issues

EXAMPLES = {"my_first_algo", "boring_but_safe"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_guard(state):
    require(
        isinstance(state, dict)
        and state.get("armed") is False
        and state.get("unresolved") is False
        and "armed_until" in state
        and state["armed_until"] is None,
        "Expected a stopped execution guard with no unresolved order.",
    )


def evidence(db, market, expected, now):
    require(market == "demo BTC/EUR", "Use the synthetic BTC/EUR demo only.")
    require(expected.keys() == EXAMPLES, "Configure both examples in etc/runners.toml.")
    problems = issues(db, market, expected, now)
    require(not problems, "Paper health: " + "; ".join(problems))
    sessions = {}
    intervals = set()
    for name, revision in sorted(expected.items()):
        row = db.execute(
            """SELECT id, paused, t FROM status
               WHERE strategy=%s AND revision=%s AND market=%s""",
            (name, revision, market),
        ).fetchone()
        require(row and row[2] is not None, f"{name}: wait for the first decision.")
        report = db.execute(
            """SELECT result->'start',result->'end',result->'lookback'
               FROM reports WHERE strategy=%s AND revision=%s AND market=%s
               ORDER BY created DESC, ctid DESC LIMIT 1""",
            (name, revision, market),
        ).fetchone()
        require(
            report
            and all(type(value) is int for value in report)
            and report[0] < report[1] <= now
            and (report[1] - report[0]) % 60 == 0,
            f"{name}: run backtest-compare for the current revisions.",
        )
        start, end, warmup = report
        intervals.add((start, end))
        sessions[name] = dict(
            id=row[0],
            paused=row[1],
            last_decision=row[2],
            revision=revision,
            replay_lookback=warmup,
        )
    require(len(intervals) == 1, "Replay windows differ. Run backtest-compare again.")
    start, end = intervals.pop()
    return dict(market=market, sessions=sessions, replay=dict(start=start, end=end))


def main():
    from .. import app

    check_guard(json.load(sys.stdin))
    expected = {name: app.revision(name) for name in app.configured}
    now = int(time.time())
    with psycopg.connect(
        "", connect_timeout=3, autocommit=True, options="-c statement_timeout=4000"
    ) as db:
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            app.require_schema(db)
            result = evidence(db, app.market, expected, now)
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    print(
        json.dumps(
            dict(
                version=version,
                checked_at=now,
                execution_guard="stopped",
                framework_commit=sys.argv[1],
                algorithms_commit=sys.argv[2],
                **result,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc))
    except psycopg.Error:
        sys.exit("Paper database check failed. Check setup and service health.")
