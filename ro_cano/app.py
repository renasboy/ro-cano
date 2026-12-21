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
from .market import (
    LIMITS,
    csv_candles,
    download_windows,
    fetch_closed,
    kraken_archive_candles,
)
from .paper import PaperPolicy
from .risk import RiskPolicy, RiskState, liquidation_value

config = Path("etc/ro-cano.toml").read_bytes()
cfg = tomllib.loads(config.decode())
source = cfg["source"]
market = source + " " + cfg["symbol"]
n = cfg["lookback"]
fee = cfg["fee"]
capital = cfg["capital"]
policy = PaperPolicy(fee, cfg.get("slippage_bps", 5), cfg.get("minimum_order_value", 5))
risk = RiskPolicy(
    cfg["minimum_value"],
    cfg.get("max_drawdown_pct", 30),
    cfg.get("max_daily_loss_pct", 5),
    cfg.get("max_buy_percentage", 100),
    cfg.get("max_buy_value"),
)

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
    if not name.isidentifier():
        raise ValueError("Invalid strategy name")
    digest = hashlib.sha256(
        config + name.encode() + Path("algo/API_VERSION").read_bytes()
    )
    # Strategies can import their own Python modules; hash all source files
    # rather than silently reusing a session after a dependency changes.
    for path in sorted(Path("algo").rglob("*.py")):
        if path.is_file() and not any(part.startswith(".") for part in path.parts[1:]):
            digest.update(str(path).encode() + b"\0" + path.read_bytes() + b"\0")
    for path in sorted(Path("ro_cano").glob("*.py")):
        digest.update(str(path).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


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


def cancel_pending(db, sid, reason):
    db.execute(
        "update paper_orders set state='cancelled',reason=%s,updated_at=now() where session_id=%s and state='pending'",
        (reason, sid),
    )
    db.execute(
        "update decisions set processed=true,filled=false where session_id=%s and not processed",
        (sid,),
    )


def require_schema(db):
    try:
        version = db.execute("select max(version) from schema_versions").fetchone()[0]
    except psycopg.errors.UndefinedTable:
        raise SystemExit(
            "Run ./bin/setup or ./bin/migrate to initialize the database"
        ) from None
    if version != 4:
        raise SystemExit("Schema version mismatch; run ./bin/setup")


def session(db, name, rev):
    with db.transaction():
        db.execute("select pg_advisory_xact_lock(hashtext(%s))", (market + name,))
        row = db.execute(
            "select id,revision,paused,pause_reason from sessions where active and market=%s and strategy=%s for update",
            (market, name),
        ).fetchone()
        if row and row[1] == rev:
            return row[0]
        if row:
            cancel_pending(db, row[0], "session_archived")
            db.execute("update sessions set active=false where id=%s", (row[0],))
        return db.execute(
            "insert into sessions(market,strategy,revision,wallet,paused,pause_reason) values(%s,%s,%s,%s,%s,%s) returning id",
            (
                market,
                name,
                rev,
                Jsonb(asdict(Wallet(capital))),
                bool(row and row[2]),
                row[3] if row and row[2] else None,
            ),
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
        d, b = decide(fn, bars, Wallet(**row[0]), fee, policy.slippage_bps)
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
        if d.side != "hold":
            db.execute(
                "insert into paper_orders(session_id,decision_t,side,percentage,state) values(%s,%s,%s,%s,'pending')",
                (sid, now, d.side, d.pct),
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
    """Settle a paper intent once, persist the exact fill and risk state atomically."""
    warnings = []
    with db.transaction():
        if now is None:
            now = db.execute(
                "select max(t) from candles where market=%s", (market,)
            ).fetchone()[0]
        if now is None:
            return
        bar = db.execute(
            "select o,c from candles where market=%s and t=%s", (market, now)
        ).fetchone()
        rows = db.execute(
            "select id,wallet,strategy,paused,pause_reason,risk from sessions where active and market=%s order by id for update skip locked",
            (market,),
        ).fetchall()
        for sid, data, name, paused, pause_reason, risk_data in rows:
            w = Wallet(**data)
            rs = RiskState(**risk_data)
            prior = pause_reason
            if paused:
                cancel_pending(db, sid, "session_paused")
                continue
            # The session lock serializes runner, operator, executor and archival.
            pending = db.execute(
                "select t,side,pct from decisions where session_id=%s and not processed order by t",
                (sid,),
            ).fetchall()
            if not pending and (bar is None or rs.last_t >= now):
                continue
            for t, side, pct in pending:
                if t + 60 > now or (t + 60 == now and bar is None):
                    continue
                fill = None
                if t + 60 < now:
                    state, reason = "expired", "missed_execution_minute"
                elif paused:
                    state, reason = "cancelled", "risk_pause"
                elif side == "hold":
                    pause_reason = (
                        risk.mark(rs, liquidation_value(w, bar[0], policy), t)
                        if rs.last_t <= t
                        else None
                    )
                    paused = bool(pause_reason)
                    state, reason = "cancelled", "hold"
                else:
                    # Use next open before looking at its close.
                    pause_reason = (
                        risk.mark(rs, liquidation_value(w, bar[0], policy), t)
                        if rs.last_t <= t
                        else None
                    )
                    reason = pause_reason or risk.reject_buy(
                        Decision(side, pct), w, fee
                    )
                    if reason is None:
                        fill = policy.execute(w, Decision(side, pct), bar[0])
                    state = "filled" if fill else "rejected"
                    reason = (
                        ""
                        if fill
                        else (reason or "insufficient_balance_or_minimum_notional")
                    )
                    if pause_reason:
                        paused = True
                if side != "hold":
                    if not db.execute(
                        """update paper_orders set state=%s,reason=%s,updated_at=now(),
                        execution_t=%s,price=%s,amount=%s,notional=%s,fee=%s,realized=%s
                        where session_id=%s and decision_t=%s and state='pending'""",
                        (
                            state,
                            reason,
                            now if fill else None,
                            fill.price if fill else None,
                            fill.amount if fill else None,
                            fill.notional if fill else None,
                            fill.fee if fill else None,
                            fill.realized if fill else None,
                            sid,
                            t,
                        ),
                    ).rowcount:
                        raise RuntimeError(
                            "Missing or settled paper order for a pending decision"
                        )
                db.execute(
                    "update decisions set processed=true,filled=%s where session_id=%s and t=%s",
                    (bool(fill), sid, t),
                )
            if bar and rs.last_t < now:
                close_reason = risk.mark(rs, liquidation_value(w, bar[1], policy), now)
                pause_reason = pause_reason or close_reason
                paused = paused or bool(pause_reason)
            if paused:
                cancel_pending(db, sid, "risk_pause")
            db.execute(
                "update sessions set wallet=%s,risk=%s,paused=%s,pause_reason=%s where id=%s",
                (Jsonb(asdict(w)), Jsonb(asdict(rs)), paused, pause_reason, sid),
            )
            if pause_reason and not prior:
                warnings.append(
                    f"Ro Cano PAPER {name}: {pause_reason}. Trading paused."
                )
    for msg in warnings:
        notify(msg)


def set_pause(db, name, paused, acknowledge=False):
    with db.transaction():
        row = db.execute(
            "select id,paused,pause_reason,wallet from sessions where active and market=%s and strategy=%s for update",
            (market, name),
        ).fetchone()
        if not row:
            raise SystemExit("Unknown session")
        sid, was_paused, reason, wallet = row
        if paused:
            cancel_pending(db, sid, "operator_pause")
            db.execute(
                "update sessions set paused=true,pause_reason=coalesce(pause_reason,'manual') where id=%s",
                (sid,),
            )
        elif was_paused:
            if reason not in (None, "manual"):
                if not acknowledge:
                    raise SystemExit(
                        f"Risk pause: {reason}. Review state; use resume --ack-risk to reset the risk baseline."
                    )
                now = int(time.time()) // 60 * 60
                bar = db.execute(
                    "select c from candles where market=%s and t=%s", (market, now)
                ).fetchone()
                if not bar:
                    raise SystemExit("Fresh market data required")
                equity = liquidation_value(Wallet(**wallet), bar[0], policy)
                if equity < risk.minimum_value:
                    raise SystemExit("Capital below configured minimum")
                state = RiskState()
                risk.mark(state, equity, now)
                db.execute(
                    "update sessions set risk=%s where id=%s",
                    (Jsonb(asdict(state)), sid),
                )
            db.execute(
                "update sessions set paused=false,pause_reason=null where id=%s", (sid,)
            )


def backtest(fn, bars, initial=capital, commission=fee, lookback=n, **overrides):
    options = dict(
        slippage_bps=policy.slippage_bps,
        minimum_order_value=policy.minimum_order_value,
        minimum_value=cfg["minimum_value"],
        risk_policy=risk,
    )
    options.update(overrides)
    return replay(fn, bars, initial, commission, lookback, **options)


def check(name):
    fn = load(name)
    size = n
    print(name, backtest(fn, [demo(i * 60) for i in range(size + 90)]))


def utc_minute(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    timestamp = dt.timestamp()
    if timestamp <= 0 or timestamp % 60:
        raise argparse.ArgumentTypeError(
            "Use a UTC minute boundary (date or ISO timestamp)"
        )
    return int(timestamp)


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
            "history-download",
            "backtest-compare",
            "orders",
        ],
    )
    p.add_argument("name", nargs="?", default="my_first_algo")
    p.add_argument("--it", action="store_true")
    p.add_argument("--start", type=utc_minute)
    p.add_argument("--end", type=utc_minute)
    p.add_argument("--minutes", type=int, default=300)
    p.add_argument("--format", choices=("standard", "kraken"), default="standard")
    p.add_argument("--slippage-bps", type=float)
    p.add_argument("--capital", type=float)
    p.add_argument("--fee", type=float)
    p.add_argument("--lookback", type=int)
    p.add_argument("--ack-risk", action="store_true")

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
        require_schema(db)
        if cmd == "status":
            for row in db.execute("select row_to_json(status) from status"):
                print(json.dumps(row[0]))
            return
        if cmd in ("pause", "resume"):
            set_pause(db, name, cmd == "pause", a.ack_risk)
            return
        if cmd == "orders":
            rows = db.execute(
                """select row_to_json(o) from
            (select s.strategy,s.market,p.* from paper_orders p join sessions s on s.id=p.session_id
            where s.market=%s order by p.decision_t desc limit 100) o""",
                (market,),
            )
            for row in rows:
                print(json.dumps(row[0]))
            return
        if cmd in ("history-import", "history-download"):
            if source == "demo":
                raise SystemExit(
                    "Select a real market before importing exchange history"
                )
            if a.name != market.replace(" ", ":"):
                raise SystemExit(f"Confirm destination as {market.replace(' ', ':')}")
            now = int(time.time()) // 60 * 60
            if cmd == "history-import":
                if a.format == "kraken" and source != "kraken":
                    raise SystemExit("Kraken archive requires source=kraken")
                parser = kraken_archive_candles if a.format == "kraken" else csv_candles
                count = insert_candles(db, parser(sys.stdin, now))
                print(f"Inserted {count} new closed candles for {market}")
            else:
                if a.start is None and a.end is None:
                    a.end, a.start = now, now - a.minutes * 60
                if a.start is None or a.end is None:
                    raise SystemExit("Specify both --start and --end, or use --minutes")
                total = 0
                for lower, upper, rows in download_windows(
                    source, cfg["symbol"], a.start, a.end, now
                ):
                    total += insert_candles(db, rows)
                    print(
                        json.dumps(
                            {
                                "start": lower,
                                "end": upper,
                                "received": len(rows),
                                "inserted_total": total,
                            }
                        ),
                        flush=True,
                    )
                count = db.execute(
                    "select count(*) from candles where market=%s and t>%s and t<=%s",
                    (market, a.start, a.end),
                ).fetchone()[0]
                print(
                    json.dumps(
                        {
                            "market": market,
                            "inserted": total,
                            "available": count,
                            "missing_minutes": (a.end - a.start) // 60 - count,
                        }
                    )
                )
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
        if cmd in ("backtest", "backtest-compare"):
            names = name.split(",") if cmd == "backtest-compare" else [name]
            if len(names) != len(set(names)) or not 1 <= len(names) <= 10:
                raise SystemExit("Choose 1–10 distinct algorithms")
            functions = [(item, load(item), revision(item)) for item in names]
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
            lookback = n if a.lookback is None else a.lookback
            if not 180 <= lookback <= 43200:
                raise SystemExit("Lookback must be 180–43200 minutes")
            bars = history(db, lookback + length, end)
            if len(bars) != lookback + length or bars[-1].t != end:
                raise SystemExit("Requested history unavailable")
            options = {} if a.slippage_bps is None else {"slippage_bps": a.slippage_bps}
            results = []
            for item, fn, rev in functions:
                result = backtest(
                    fn,
                    bars,
                    initial=capital if a.capital is None else a.capital,
                    commission=fee if a.fee is None else a.fee,
                    lookback=lookback,
                    **options,
                )
                result.update(start=end - length * 60, end=end, lookback=lookback)
                results.append(dict(strategy=item, revision=rev, **result))
            with db.transaction():
                for result in results:
                    db.execute(
                        "insert into reports(market,strategy,revision,result) values(%s,%s,%s,%s)",
                        (market, result["strategy"], result["revision"], Jsonb(result)),
                    )
            print(
                json.dumps(
                    results if cmd == "backtest-compare" else results[0], indent=2
                )
            )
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
