"""Read-only paper reports with the same calculations as Grafana."""

import argparse
import json
from datetime import datetime
from decimal import Decimal

import psycopg
from psycopg.rows import dict_row

from .. import app


def serialize(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError("Unsupported report value")


def report(db, command, minutes, end, session):
    if end is None:
        end = db.execute(
            "select max(t) as last_t from candles where market=%s", (app.market,)
        ).fetchone()["last_t"]
    if end is None:
        raise ValueError("No market candles available")
    start = end - minutes * 60
    if command == "performance":
        sql = "select * from paper_performance(%s,%s,%s) order by strategy"
        params = (app.market, start, end)
    else:
        sql = """select * from paper_cycles(%s,%s,%s)
          where (%s::bigint is null or session_id=%s) order by opened_at desc,session_id limit 500"""
        params = (app.market, start, end, session, session)
    return dict(
        market=app.market,
        requested_from=start,
        requested_to=end,
        report=command,
        rows=db.execute(sql, params).fetchall(),
    )


def main():
    parser = argparse.ArgumentParser(
        description="Read-only paper reports, not backtests"
    )
    parser.add_argument("command", choices=["performance", "cycles"])
    parser.add_argument("--minutes", default=360, type=int)
    parser.add_argument("--end", type=app.utc_minute)
    parser.add_argument("--session", type=int)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 31 * 1440:
        parser.error("Use --minutes between 1 and 44640")
    if args.session is not None and (args.command != "cycles" or args.session <= 0):
        parser.error("Use --session with cycles only")
    with psycopg.connect("", row_factory=dict_row) as db:
        db.execute("set transaction isolation level repeatable read, read only")
        db.execute("set local time zone 'UTC'")
        db.execute("set local statement_timeout='30s'")
        try:
            result = report(db, args.command, args.minutes, args.end, args.session)
        except (ValueError, psycopg.Error) as error:
            parser.exit(1, f"Paper report unavailable: {error}\n")
        print(json.dumps(result, default=serialize, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
