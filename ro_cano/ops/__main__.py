"""Read-only paper diagnostics and an optional Telegram transport."""

import os
import sys

from . import telegram


def issues(db, market, expected, now):
    """Report stable incident labels rather than changing ages or balances."""
    (latest,) = db.execute(
        "SELECT max(t) FROM candles WHERE market=%s", (market,)
    ).fetchone()
    problems = []
    if latest is None:
        problems.append("missing candles")
    elif latest > now + 60:
        problems.append("future candle")
    elif now - latest > 180:
        problems.append("stale candles")
    rows = db.execute(
        """SELECT s.strategy,s.revision,s.paused,s.pause_reason,
            coalesce(s.worker_seen_at > clock_timestamp()-interval '90 seconds',false),
            (SELECT max(t) FROM decisions WHERE session_id=s.id),
            EXISTS (SELECT FROM decisions WHERE session_id=s.id AND NOT processed AND t<%s)
          FROM sessions s WHERE active AND market=%s ORDER BY strategy""",
        (now - 180, market),
    ).fetchall()
    active = {row[0]: row[1:] for row in rows}
    if active.keys() - expected.keys():
        problems.append("unexpected active session")
    for name in sorted(expected):
        if name not in active:
            problems.append(f"{name}: missing session")
            continue
        revision, paused, reason, seen, decision, waiting = active[name]
        if revision != expected[name]:
            problems.append(f"{name}: revision mismatch")
        if not seen:
            problems.append(f"{name}: stale worker")
        if waiting:
            problems.append(f"{name}: settlement overdue")
        if paused:
            if reason != "manual":
                problems.append(f"{name}: risk pause")
        elif decision is not None and latest is not None and latest - decision > 180:
            problems.append(f"{name}: decisions behind feed")
    return problems


def health():
    import time

    import psycopg

    from .. import app

    names = app.selected(os.environ.get("STRATEGY", "my_first_algo"))
    expected = {name: app.revision(name) for name in names}
    with psycopg.connect(
        "", connect_timeout=3, autocommit=True, options="-c statement_timeout=4000"
    ) as db:
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            app.require_schema(db)
            problems = issues(db, app.market, expected, int(time.time()))
    print("\n".join(problems) if problems else "OK")


def storage(db):
    """Use catalog sizes, without scanning or returning wallet or ledger data."""
    rows = db.execute(
        """SELECT relname, pg_relation_size(oid), pg_indexes_size(oid),
                  pg_total_relation_size(oid)
           FROM pg_class WHERE relnamespace = 'public'::regnamespace
           AND relkind = 'r' AND relname IN ('candles','decisions','paper_orders','sessions','reports')
           ORDER BY relname"""
    ).fetchall()
    if len(rows) != 5:
        raise ValueError("Incomplete paper schema")
    return {
        name: dict(heap_bytes=heap, index_bytes=index, total_bytes=total)
        for name, heap, index, total in rows
    }


def show_storage():
    import json

    import psycopg

    with psycopg.connect(
        "",
        connect_timeout=3,
        autocommit=True,
        options="-c default_transaction_read_only=on -c statement_timeout=4000",
    ) as db:
        print(json.dumps(storage(db), indent=2))


def notify(message):
    try:
        config = telegram.settings()
        if not config.enabled:
            return False
        telegram.send(config.chat, message)
        return True
    except Exception:
        return False


def health_notification(status):
    config = telegram.settings()
    event = "health_recovered" if status == "OK" else "health_alert"
    message = config.render(event, status=status)
    if message:
        telegram.send(config.chat, message)


if __name__ == "__main__":
    if sys.argv[1:] == ["health"]:
        health()
    elif sys.argv[1:] == ["storage"]:
        show_storage()
    elif sys.argv[1:] == ["notify", "health"]:
        try:
            health_notification(sys.stdin.read(2000).strip())
        except Exception:
            sys.exit("Health notification failed; see bin/telegram check")
    elif sys.argv[1:] == ["notify"]:
        sys.exit(0 if notify(sys.stdin.read(2000)) else 1)
    else:
        sys.exit("Expected health, storage or notify")
