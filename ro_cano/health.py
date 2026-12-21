"""Runner readiness without waiting for historical candle warmup."""

import os

import psycopg

from .app import market, require_schema, revision


def ready():
    name = os.environ.get("STRATEGY", "my_first_algo")
    with psycopg.connect("", connect_timeout=3, autocommit=True) as db:
        require_schema(db)
        return bool(
            db.execute(
                "select 1 from sessions where active and market=%s and strategy=%s and revision=%s",
                (market, name, revision(name)),
            ).fetchone()
        )


if __name__ == "__main__":
    raise SystemExit(0 if ready() else 1)
