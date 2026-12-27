"""Readiness for every configured paper worker, including paused sessions."""

import os

import psycopg

from . import app


def ready():
    names = app.selected(os.environ.get("STRATEGY", "my_first_algo"))
    expected = {name: app.revision(name) for name in names}
    with psycopg.connect("", connect_timeout=3, autocommit=True) as db:
        app.require_schema(db)
        active = db.execute(
            """select strategy, revision, coalesce(worker_seen_at > clock_timestamp()-interval '90 seconds',false)
            from sessions where active and market=%s""",
            (app.market,),
        ).fetchall()
        return {name: rev for name, rev, seen in active if seen} == expected and len(
            active
        ) == len(expected)


if __name__ == "__main__":
    raise SystemExit(0 if ready() else 1)
