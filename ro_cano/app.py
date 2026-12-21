import argparse
import hashlib
import json
import os
import sys
import time
import tomllib
import traceback
from dataclasses import asdict, astuple
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import psycopg
from psycopg.types.json import Jsonb

from .engine import Candle, Decision, Wallet, decide, demo, load, replay
from .market import LIMITS, csv_candles, fetch_closed

config = Path("etc/ro-cano.toml").read_bytes()
cfg = tomllib.loads(config.decode())
source = cfg["source"]
market = source + " " + cfg["symbol"]
n = cfg["lookback"]
fee = cfg["fee"]
capital = cfg["capital"]
if (
    source not in ("demo", *LIMITS)
    or not 180 <= n <= 43200
    or not 0 <= fee < 1
    or not 0 < capital < float("inf")
    or not 0 < cfg["minimum_value"] < float("inf")
    or not isinstance(n, int)
    or not isinstance(cfg["symbol"], str)
    or not cfg["symbol"]
    or cfg["retention_days"] < max(8, n / 1440 + 1)
):
    raise ValueError("Check etc/ro-cano.toml")


def revision(name):
    return hashlib.sha256(
        config
        + Path(f"algo/{name}.py").read_bytes()
        + Path("algo/API_VERSION").read_bytes()
        + Path("ro_cano/app.py").read_bytes()
        + Path("ro_cano/market.py").read_bytes()
        + Path("ro_cano/engine.py").read_bytes()
    ).hexdigest()


def insert_candles(db, rows):
    """Insert batches within a transaction. Existing closed candles are immutable."""
    count = 0
    with db.transaction(), db.cursor() as cur:
        batch = []
        for b in rows:
            batch.append((market, *astuple(b)))
            if len(batch) == 1000:
                cur.executemany(
                    "insert into candles values(%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                    batch,
                )
                count += cur.rowcount
                batch.clear()
        if batch:
            cur.executemany(
                "insert into candles values(%s,%s,%s,%s,%s,%s,%s) on conflict do nothing",
                batch,
            )
            count += cur.rowcount
    return count


def ingest(db, now):
    if source == "demo":
        last = db.execute(
            "select max(t) from candles where market=%s", (market,)
        ).fetchone()[0]
        rows = (
            demo(t)
            for t in range(max(now - 60 * (n + 360), (last or 0) + 60), now + 1, 60)
        )
    else:
        rows = fetch_closed(source, cfg["symbol"], now)
    return insert_candles(db, rows)


def history(db, limit, end):
    return [
        Candle(*r)
        for r in reversed(
            db.execute(
                "select t,o,h,l,c,v from candles where market=%s and t<=%s order by t desc limit %s",
                (market, end, limit),
            ).fetchall()
        )
    ]


def session(db, name, rev):
    with db.transaction():
        db.execute("select pg_advisory_xact_lock(hashtext(%s))", (market + name,))
        row = db.execute(
            "select id,revision,paused from sessions where active and market=%s and strategy=%s for update",
            (market, name),
        ).fetchone()
        if row and row[1] == rev:
            return row[0]
        if row:
            db.execute("update sessions set active=false where id=%s", (row[0],))
        return db.execute(
            "insert into sessions(market,strategy,revision,wallet,paused) values(%s,%s,%s,%s,%s) returning id",
            (market, name, rev, Jsonb(asdict(Wallet(capital))), bool(row and row[2])),
        ).fetchone()[0]


def run(db, sid, fn, now):
    with db.transaction():
        row = db.execute(
            "select wallet from sessions where id=%s and active and not paused for update",
            (sid,),
        ).fetchone()
        if (
            not row
            or db.execute(
                "select 1 from decisions where session_id=%s and (t>=%s or not processed) limit 1",
                (sid, now),
            ).fetchone()
        ):
            return
        bars = history(db, n, now)
        if len(bars) != n or bars[-1].t != now or bars[0].t != now - 60 * (n - 1):
            print("Waiting for contiguous closed candles", market)
            return
        d, b = decide(fn, bars, Wallet(**row[0]), fee)
        db.execute(
            "insert into decisions(session_id,t,side,pct,reason,rsi,histogram,equity) values(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                sid,
                now,
                d.side,
                d.pct,
                d.reason,
                b.rsi,
                b.macd_histogram,
                b.balance.total_value,
            ),
        )
        print(sid, now, d)


def notify(message):
    print(message)
    token = os.getenv("TELEGRAM_TOKEN")
    if token:
        try:
            with urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage",
                urlencode(
                    dict(chat_id=os.environ["TELEGRAM_CHAT"], text=message)
                ).encode(),
                timeout=8,
            ) as r:
                r.read()
        except Exception:
            print("Telegram delivery failed", file=sys.stderr)


def execute(db, now=None):
    warnings = []
    with db.transaction():
        if now is not None:
            db.execute(
                """update decisions d set processed=true,filled=false
                from sessions s where s.id=d.session_id and s.market=%s
                and s.active and not d.processed and d.t+60<%s""",
                (market, now),
            )
        rows = db.execute(
            """select s.id,s.wallet,d.t,d.side,d.pct,c.o,c.c,s.strategy,s.paused
           from sessions s join decisions d on d.session_id=s.id
           join lateral (select o,c,t from candles where market=s.market and t>d.t order by t limit 1) c on true
           where active and s.market=%s and not processed for update of s,d skip locked""",
            (market,),
        ).fetchall()
        for sid, data, t, side, pct, price, close, name, paused in rows:
            w = Wallet(**data)
            exact = db.execute(
                "select 1 from candles where market=%s and t=%s", (market, t + 60)
            ).fetchone()
            fill = bool(
                exact
                and not paused
                and (now is None or t + 60 == now)
                and w.fill(Decision(side, pct), price, fee)
            )
            exhausted = w.cash + w.units * close * (1 - fee) < cfg["minimum_value"]
            db.execute(
                "update sessions set wallet=%s,paused=paused or %s where id=%s",
                (Jsonb(asdict(w)), exhausted, sid),
            )
            db.execute(
                "update decisions set processed=true,filled=%s where session_id=%s and t=%s",
                (fill, sid, t),
            )
            if exhausted and not paused:
                warnings.append(
                    f"Ro Cano PAPER {name} below minimum portfolio value. Paused."
                )
    for msg in warnings:
        notify(msg)


def check(name):
    fn = load(name)
    size = n
    print(
        name, replay(fn, [demo(i * 60) for i in range(size + 90)], capital, fee, size)
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument(
        "cmd",
        choices=[
            "check",
            "listener",
            "runner",
            "executor",
            "status",
            "pause",
            "resume",
            "backtest",
            "cleanup",
            "history-import",
            "history-status",
        ],
    )
    p.add_argument("name", nargs="?", default="my_first_algo")
    p.add_argument("--it", action="store_true")
    p.add_argument(
        "--start",
        type=lambda s: int(
            datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
        ),
    )
    p.add_argument(
        "--end",
        type=lambda s: int(
            datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=UTC).timestamp()
        ),
    )
    p.add_argument("--minutes", type=int, default=300)
    a = p.parse_args()
    cmd, name = a.cmd, a.name
    if cmd == "check":
        try:
            check(name)
        except Exception:
            if a.it:
                print(
                    "Controlla il file, la funzione decide(bot), gli indicatori e la percentuale (1–100).",
                    file=sys.stderr,
                )
            raise
        print("Verifica superata. Solo simulazione." if a.it else "Paper check passed")
        return
    with psycopg.connect("", autocommit=True) as db:
        if cmd == "status":
            for row in db.execute("select row_to_json(status) from status"):
                print(json.dumps(row[0]))
            return
        if cmd in ("pause", "resume"):
            if not db.execute(
                "update sessions set paused=%s where active and market=%s and strategy=%s",
                (cmd == "pause", market, name),
            ).rowcount:
                raise SystemExit("Unknown session")
            return
        if cmd == "history-import":
            if source == "demo":
                raise SystemExit(
                    "Select a real market before importing exchange history"
                )
            if a.name != market.replace(" ", ":"):
                raise SystemExit(f"Confirm destination as {market.replace(' ', ':')}")
            count = insert_candles(
                db, csv_candles(sys.stdin, int(time.time()) // 60 * 60)
            )
            print(f"Inserted {count} new closed candles for {market}")
            return
        if cmd == "history-status":
            row = db.execute(
                """select count(*), min(t), max(t) from candles where market=%s""",
                (market,),
            ).fetchone()
            count, first, last = row
            print(
                json.dumps(
                    {
                        "market": market,
                        "count": count,
                        "first": first,
                        "last": last,
                        "missing_minutes": (last - first) // 60 + 1 - count
                        if count
                        else 0,
                    }
                )
            )
            return
        if cmd == "cleanup":
            print(
                db.execute(
                    "delete from candles where t < %s",
                    (int(time.time()) - 86400 * cfg["retention_days"],),
                ).rowcount
            )
            return
        if cmd == "backtest":
            fn = load(name)
            end = (
                a.end
                or db.execute(
                    "select max(t) from candles where market=%s", (market,)
                ).fetchone()[0]
            )
            if not end:
                raise SystemExit("No candles yet")
            length = (end - a.start) // 60 if a.start is not None else a.minutes
            if not 1 <= length <= 527040:
                raise SystemExit("Choose 1 minute to 366 days")
            bars = history(db, n + length, end)
            if len(bars) != n + length or bars[-1].t != end:
                raise SystemExit("Requested history unavailable")
            result = replay(fn, bars, capital, fee, n)
            result.update(start=end - length * 60, end=end)
            db.execute(
                "insert into reports(market,strategy,revision,result) values(%s,%s,%s,%s)",
                (market, name, revision(name), Jsonb(result)),
            )
            print(result)
            return
        if cmd == "runner":
            fn = load(name)
            sid = session(db, name, revision(name))
        while True:
            now = int(time.time()) // 60 * 60
            if cmd == "listener":
                try:
                    ingest(db, now)
                except Exception:
                    traceback.print_exc()
                time.sleep(20)
            elif cmd == "runner":
                run(db, sid, fn, now)
                time.sleep(3)
            else:
                execute(db, now)
                time.sleep(2)


if __name__ == "__main__":
    main()
