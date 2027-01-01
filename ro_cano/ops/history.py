"""Public history recovery, separate from the paper strategy fingerprint.

Only the listener starts the background task. It has its own connection and
exchange client. Never hold a database transaction across a network request.
"""

import argparse
import json
import os
import sys
import time
import tomllib
from decimal import Decimal
from functools import cache
from pathlib import Path
from threading import Thread

import psycopg

from .. import app, market

MAX_MINUTES = 1440
MAX_REQUESTS = 120
NANOSECOND = 1_000_000_000


def auto_enabled():
    path = Path("etc/history.toml")
    if not path.exists():
        return True
    config = tomllib.loads(path.read_text(encoding="utf-8"))
    if config.keys() != {"auto_repair"} or type(config["auto_repair"]) is not bool:
        raise ValueError("Set only auto_repair = true or false in etc/history.toml")
    return config["auto_repair"]


@cache
def exchange(source):
    # Do not share CCXT's mutable rate limiter or response state with polling.
    import ccxt

    return getattr(ccxt, source)({"enableRateLimit": True, "timeout": 15000})


def kraken_trades(client, symbol, start, end, request):
    """Build only complete, traded minutes from the public tape in [start,end).

    Use the exchange cursor unchanged. Its inclusive pages may overlap.
    Reaching a trade at or beyond the right boundary proves the last minute
    has ended; an empty page or a stalled cursor does not.
    """
    client.load_markets()
    pair = client.market(symbol)["id"]
    cursor = str(start * NANOSECOND - 1)
    seen = {}
    previous = None
    bars = {}
    while True:
        response = request(
            client.publicGetTrades, {"pair": pair, "since": cursor, "count": 1000}
        )
        result = response.get("result", {})
        if (
            response.get("error")
            or not isinstance(result, dict)
            or result.keys() != {pair, "last"}
        ):
            raise ValueError("Unexpected Kraken trade response or market")
        new = 0
        if not isinstance(result[pair], list) or len(result[pair]) > 1000:
            raise ValueError("Invalid Kraken trade page")
        for row in result[pair]:
            if (
                len(row) < 7
                or type(row[6]) not in (int, str)
                or not str(row[6]).isdigit()
            ):
                raise ValueError("Missing Kraken trade ID")
            trade_id = int(row[6])
            price, amount, stamp = (Decimal(str(v)) for v in row[:3])
            if not all(x.is_finite() and x > 0 for x in (price, amount, stamp)):
                raise ValueError("Invalid Kraken trade")
            trade = (stamp, price, amount)
            if trade_id in seen:
                if seen[trade_id] != trade:
                    raise ValueError("Conflicting Kraken trade ID")
                continue
            if previous is not None and stamp < previous:
                raise ValueError("Unordered Kraken trades")
            previous = stamp
            if stamp >= end:
                return [market.candle(t, values) for t, values in bars.items()]
            if stamp < start:
                continue
            new += 1
            seen[trade_id] = trade
            t = (int(stamp) // 60 + 1) * 60
            if t not in bars:
                bars[t] = [price, price, price, price, amount]
            else:
                bar = bars[t]
                bar[1] = max(bar[1], price)
                bar[2] = min(bar[2], price)
                bar[3] = price
                bar[4] += amount
        next_cursor = str(result["last"])
        if not new or not next_cursor.isdigit() or int(next_cursor) <= int(cursor):
            raise ValueError("Incomplete Kraken trade history; no partial candle saved")
        cursor = next_cursor


class Requests:
    """Budget across all gaps, including repeated trade pages."""

    def __init__(self):
        self.count = 0

    def __call__(self, fetch, *args, **kwargs):
        if self.count >= MAX_REQUESTS:
            raise ValueError("History request budget reached; use a smaller window")
        if self.count:
            time.sleep(1.2)
        self.count += 1
        return fetch(*args, **kwargs)


def download(source, symbol, start, end, now, request):
    """Recover missing closes in (start, end] from one public market only."""
    client = exchange(source)
    if source == "kraken":
        # Reserve one slot for the current minute. Older history must come
        # from trade ticks rather than a misleading OHLC 'since' parameter.
        boundary = min(end, max(start, now - (market.LIMITS[source] - 1) * 60))
        if boundary > start:
            yield kraken_trades(client, symbol, start, boundary, request)
        if boundary < end:
            rows = request(
                client.fetch_ohlcv, symbol, "1m", limit=market.LIMITS[source]
            )
            yield [
                b for b in market.normalize_closed(rows, now) if boundary < b.t <= end
            ]
        return
    step = (market.LIMITS[source] - 1) * 60
    for lower in range(start, end, step):
        upper = min(lower + step, end)
        rows = request(
            client.fetch_ohlcv,
            symbol,
            "1m",
            since=lower * 1000,
            limit=(upper - lower) // 60 + 1,
            params={"until": upper * 1000},
        )
        yield [b for b in market.normalize_closed(rows, upper) if lower < b.t <= upper]


def gaps(db, start, end):
    """Return missing intervals, newest first. Never scan the full ledger."""
    rows = db.execute(
        """with missing as (
             select t, t - row_number() over (order by t)*60 as block
             from generate_series(%s::bigint+60,%s::bigint,60) as expected(t)
             where not exists (select from candles c where c.market=%s and c.t=expected.t)
           )
           select min(t)-60,max(t) from missing group by block order by max(t) desc""",
        (start, end, app.market),
    ).fetchall()
    return [(lo, hi) for lo, hi in rows]


def coverage(db, now, minutes=None, end=None):
    """Report actual worker demand, including windows learned at runtime."""
    latest = db.execute(
        "select max(t) from candles where market=%s", (app.market,)
    ).fetchone()[0]
    workers = db.execute(
        """select strategy, coalesce(history_required, (paper_settings->>'lookback')::int)
           from sessions where active and market=%s and not paused
           and worker_seen_at > clock_timestamp()-interval '90 seconds'
           order by strategy""",
        (app.market,),
    ).fetchall()
    needs = {name: n for name, n in workers if n}
    if not needs:
        roster = app.selected(os.environ.get("STRATEGY", "my_first_algo"))
        needs = {name: settings.lookback for name, settings in roster.items()}
    if end is None:
        end = min(latest or now, now)
    window = minutes if minutes is not None else min(MAX_MINUTES, max(needs.values()))
    start = end - window * 60
    if not 0 < start < end <= now or end % 60 or window > MAX_MINUTES:
        raise ValueError("Select 1–1440 closed minutes ending on a UTC minute boundary")
    missing = gaps(db, start, end)
    contiguous = (end - missing[0][1]) // 60 if missing else window
    current = latest is not None and end == latest and now - latest <= 180
    return {
        "market": app.market,
        "start_exclusive": start,
        "end_inclusive": end,
        "latest_close": latest,
        "fresh": current,
        "checked_minutes": window,
        "missing_minutes": sum((hi - lo) // 60 for lo, hi in missing),
        "gaps": [{"first_close": lo + 60, "last_close": hi} for lo, hi in missing],
        "contiguous_minutes": contiguous,
        "workers": {
            name: {
                "required": n,
                "remaining_minutes_if_uninterrupted": max(0, n - contiguous)
                if current and (missing or window >= n)
                else None,
            }
            for name, n in needs.items()
        },
    }


def repair(db, report, now):
    if app.source == "demo":
        raise ValueError("Synthetic demo history is not repaired from exchanges")
    if not report["gaps"]:
        return 0
    key = "ro-cano-repair:" + app.market
    locked = db.execute("select pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()[
        0
    ]
    if not locked:
        raise ValueError("A history repair is already running for this market")
    try:
        inserted = 0
        request = Requests()
        for gap in report["gaps"]:
            start, end = gap["first_close"] - 60, gap["last_close"]
            for bars in download(
                app.source, app.cfg["symbol"], start, end, now, request
            ):
                inserted += app.insert_candles(db, bars)
        return inserted
    finally:
        db.execute("select pg_advisory_unlock(hashtext(%s))", (key,))


def background():
    """Never delay normal listener polling, even during a slow backfill."""
    while True:
        time.sleep(30)
        try:
            if not auto_enabled():
                continue
            now = int(time.time()) // 60 * 60
            with psycopg.connect("", autocommit=True, connect_timeout=3) as db:
                app.require_schema(db)
                info = coverage(db, now)
                if info["fresh"] and info["gaps"]:
                    print(
                        f"{app.market}: repairing {info['missing_minutes']} missing minutes",
                        flush=True,
                    )
                    inserted = repair(db, info, now)
                    print(
                        f"{app.market}: restored {inserted} closed candles", flush=True
                    )
            # Don't chase an untraded minute on every poll. Release the
            # connection before resting, including when a gap remains.
            if info["fresh"] and info["gaps"]:
                time.sleep(900)
        except Exception as error:
            print(
                f"History repair deferred ({type(error).__name__}); normal polling continues",
                file=sys.stderr,
            )
            time.sleep(300)


def main():
    if sys.argv[1:] == ["listener"]:
        if app.source != "demo":
            Thread(target=background, daemon=True, name="history-repair").start()
        app.main()
        return
    parser = argparse.ArgumentParser(
        description="Inspect or restore missing public candles"
    )
    parser.add_argument("command", choices=["history-gaps", "history-repair"])
    parser.add_argument("market", nargs="?")
    parser.add_argument("--minutes", type=int)
    parser.add_argument("--end", type=app.utc_minute)
    args = parser.parse_args()
    if args.command == "history-repair" and args.market != app.market.replace(" ", ":"):
        parser.error(f"Confirm destination as {app.market.replace(' ', ':')}")
    if args.command == "history-gaps" and args.market:
        parser.error("history-gaps uses the configured market")
    if args.minutes is not None and not 1 <= args.minutes <= MAX_MINUTES:
        parser.error("Use --minutes between 1 and 1440")
    now = int(time.time()) // 60 * 60
    with psycopg.connect("", autocommit=True) as db:
        app.require_schema(db)
        try:
            report = coverage(db, now, args.minutes, args.end)
            if args.command == "history-repair":
                inserted = repair(db, report, now)
                report = coverage(
                    db, now, report["checked_minutes"], report["end_inclusive"]
                )
                report["inserted"] = inserted
            print(json.dumps(report, indent=2))
        except ValueError as error:
            sys.exit(str(error))
        except Exception as error:
            sys.exit(
                f"History check failed ({type(error).__name__}). Retry or inspect listener logs."
            )


if __name__ == "__main__":
    main()
