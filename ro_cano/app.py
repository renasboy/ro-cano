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

import psycopg
from psycopg.types.json import Jsonb

from .engine import (
    Candle,
    Decision,
    InsufficientHistory,
    Wallet,
    decide,
    demo,
    load,
    minimum_lookback,
    replay,
)
from .market import (
    LIMITS,
    csv_candles,
    download_windows,
    fetch_closed,
    kraken_archive_candles,
)
from .ops import telegram
from .profiles import Profile, profiles, with_minimum
from .risk import RiskState, liquidation_value


def load_config(directory):
    cfg = tomllib.loads((directory / "ro-cano.toml").read_text())
    local = directory / "feed.toml"
    if local.exists():
        override = tomllib.loads(local.read_text())
        if set(override) != {"source"} or override["source"] not in ("demo", *LIMITS):
            raise ValueError("Check source in etc/feed.toml")
        cfg.update(override)
    return cfg


cfg = load_config(Path("etc"))
source = cfg["source"]
market = source + " " + cfg["symbol"]
runner_file = Path("etc/runners.toml")
default, configured = profiles(
    cfg, tomllib.loads(runner_file.read_text()) if runner_file.exists() else None
)
n = default.lookback
if (
    source not in ("demo", *LIMITS)
    or not isinstance(cfg["symbol"], str)
    or not cfg["symbol"]
    or type(cfg["retention_days"]) is not int
):
    raise ValueError("Check etc/ro-cano.toml")


def selected(name):
    return configured or {name: profile(name)}


def profile(name):
    if name in configured:
        return configured[name]
    return with_minimum(name, default, cfg["retention_days"])


def revision(name):
    if not name.isidentifier():
        raise ValueError("Invalid strategy name")
    digest = hashlib.sha256(
        market.encode()
        + b"\0"
        + name.encode()
        + b"\0"
        + Path("algo/API_VERSION").read_bytes()
    )
    # Only the effective settings of this strategy can change its revision.
    digest.update(json.dumps(profile(name).stored(), sort_keys=True).encode())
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


def feed_status(db, now):
    """Report the selected market separately from worker heartbeats."""
    count, first, last, close = db.execute(
        """select count(*), min(t), max(t),
           (select c from candles where market=%s order by t desc limit 1)
           from candles where market=%s""",
        (market, market),
    ).fetchone()
    age = now - last if last is not None else None
    return {
        "market": market,
        "source": source,
        "kind": "synthetic" if source == "demo" else "public",
        "count": count,
        "first": first,
        "last": last,
        "last_close_utc": datetime.fromtimestamp(last, UTC).isoformat()
        if last
        else None,
        "close": close,
        "age_seconds": age,
        "fresh": age is not None and 0 <= age <= 180,
        "missing_minutes": (last - first) // 60 + 1 - count if count else 0,
    }


def ingest(db, now):
    last = db.execute(
        "select max(t) from candles where market=%s", (market,)
    ).fetchone()[0]
    if source == "demo":
        roster = selected(os.environ.get("STRATEGY", "my_first_algo"))
        warmup = max(p.lookback for p in roster.values())
        rows = (
            demo(t)
            for t in range(
                max(now - 60 * (warmup + 360), (last or 0) + 60), now + 1, 60
            )
        )
    else:
        # Fetch a full recent window on startup or after a long outage.
        # Once caught up, poll for the missing minutes and a small overlap.
        if last == now:
            return 0
        if last is not None and last > now:
            raise ValueError(f"{market}: future candle; check the system clock")
        rows = fetch_closed(source, cfg["symbol"], now, last=last)
        if not rows or rows[-1].t < now - 180:
            print(f"{market}: no recent closed candles", file=sys.stderr)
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
    if version != 10:
        raise SystemExit("Schema version mismatch; run ./bin/setup")


def archive(db, sid):
    cancel_pending(db, sid, "session_archived")
    db.execute("update sessions set active=false where id=%s", (sid,))


def session(db, name, rev):
    with db.transaction():
        db.execute("select pg_advisory_xact_lock(hashtext(%s))", (market,))
        row = db.execute(
            "select id,revision,paused,pause_reason,paper_settings from sessions where active and market=%s and strategy=%s for update",
            (market, name),
        ).fetchone()
        settings = profile(name)
        if row and row[1] == rev and row[4] == settings.stored():
            return row[0]
        if row:
            archive(db, row[0])
        return db.execute(
            "insert into sessions(market,strategy,revision,wallet,paused,pause_reason,paper_settings) values(%s,%s,%s,%s,%s,%s,%s) returning id",
            (
                market,
                name,
                rev,
                Jsonb(asdict(Wallet(settings.capital))),
                bool(row and row[2]),
                row[3] if row and row[2] else None,
                Jsonb(settings.stored()),
            ),
        ).fetchone()[0]


def register(db, name):
    """Validate all modules first, then switch the entire market roster atomically."""
    names = selected(name)
    revisions = {}
    for strategy in names:
        load(strategy)
        revisions[strategy] = revision(strategy)
    with db.transaction():
        db.execute("select pg_advisory_xact_lock(hashtext(%s))", (market,))
        for sid, strategy in db.execute(
            "select id,strategy from sessions where active and market=%s order by id for update",
            (market,),
        ).fetchall():
            if strategy not in names:
                archive(db, sid)
        return {key: session(db, key, rev) for key, rev in revisions.items()}


def contiguous_count(bars, end):
    """Count only the uninterrupted suffix ending at the requested close."""
    available = 0
    for bar in reversed(bars):
        if bar.t != end - available * 60:
            break
        available += 1
    return available


def more_history(current, error):
    """Grow strictly, subject to the same retention and size limits as profiles."""
    needed = error.required
    if not current < needed <= 43200 or cfg["retention_days"] < needed / 1440 + 1:
        raise ValueError(
            f"{error}; cannot extend the window within the configured limits"
        ) from error
    return needed


class HistoryWindow:
    """One per worker. Remember a shortage even if no decision was written."""

    def __init__(self):
        self.required = 0
        self.waiting_since = None

    def record(self, db, sid, now, available):
        # Record the final window, not intermediate retries. An unchanged
        # shortage is polled every few seconds; avoid rewriting the same row.
        db.execute(
            """update sessions set worker_seen_at=clock_timestamp(),
                history_t=%s, history_available=%s, history_required=%s
               where id=%s and (worker_seen_at is null
                or worker_seen_at < clock_timestamp()-interval '15 seconds'
                or (history_t,history_available,history_required)
                    is distinct from (%s,%s,%s))""",
            (now, available, self.required, sid, now, available, self.required),
        )

    def wait(self, sid, now, available):
        if self.waiting_since != now:
            print(
                f"Session {sid}: Insufficient history for {market}; "
                f"need {self.required} consecutive closed candles, have {available}. Waiting.",
                flush=True,
            )
            self.waiting_since = now


def run(db, sid, fn, now, window=None):
    with db.transaction():
        row = db.execute(
            """select wallet,paper_settings,paused,worker_seen_at is null or
            worker_seen_at < clock_timestamp()-interval '15 seconds'
            from sessions where id=%s and active for update""",
            (sid,),
        ).fetchone()
        if not row or row[1] is None:
            return False
        if (
            row[2]
            or db.execute(
                "select 1 from decisions where session_id=%s and (t>=%s or not processed) limit 1",
                (sid, now),
            ).fetchone()
        ):
            if row[3]:
                db.execute(
                    "update sessions set worker_seen_at=clock_timestamp() where id=%s",
                    (sid,),
                )
            return
        settings = Profile.restore(row[1])
        if window is None:
            window = HistoryWindow()
        window.required = max(settings.lookback, window.required)
        wallet = Wallet(**row[0])
        before = (wallet.cycle_number, wallet.cycle_open)
        # A strategy asking for len(bars) + 1 forever must not keep the
        # transaction locked or force an unbounded series of queries.
        for _ in range(32):
            bars = history(db, window.required, now)
            available = contiguous_count(bars, now)
            if available != window.required:
                window.record(db, sid, now, available)
                window.wait(sid, now, available)
                return
            try:
                d, b = decide(
                    fn,
                    bars,
                    wallet,
                    settings.policy.fee,
                    settings.policy.slippage_bps,
                    sizing=settings.sizing,
                )
                break
            except InsufficientHistory as error:
                window.required = more_history(window.required, error)
        else:
            raise ValueError(
                "Strategy did not settle on a history window after 32 attempts"
            )
        window.record(db, sid, now, available)
        if before != (wallet.cycle_number, wallet.cycle_open):
            db.execute(
                "update sessions set wallet=%s where id=%s",
                (Jsonb(asdict(wallet)), sid),
            )
        db.execute(
            "insert into decisions(session_id,t,side,pct,reason,rsi,histogram,equity,decision_context) values(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                sid,
                now,
                d.side,
                d.pct,
                d.reason,
                b.rsi,
                b.macd_histogram,
                b.balance.total_value,
                Jsonb(b.decision_context()),
            ),
        )
        if d.side != "hold":
            db.execute(
                "insert into paper_orders(session_id,decision_t,side,percentage,state) values(%s,%s,%s,%s,'pending')",
                (sid, now, d.side, d.pct),
            )
        print(sid, now, d)
        return True


def notify(message):
    print(message)


def execute(db, now=None, sender=None):
    """A bad session must not roll back a peer's fill or hold its lock."""
    if now is None:
        now = db.execute(
            "select max(t) from candles where market=%s", (market,)
        ).fetchone()[0]
    if now is None:
        return
    bar = db.execute(
        "select o,c from candles where market=%s and t=%s", (market, now)
    ).fetchone()
    ids = db.execute(
        "select id,strategy from sessions where active and market=%s and paper_settings is not null order by id",
        (market,),
    ).fetchall()
    if sender:
        sender.failed.intersection_update(sid for sid, _ in ids)
    for sid, name in ids:
        details = dict(
            strategy=name,
            session_id=sid,
            market=market,
            time=datetime.fromtimestamp(now, UTC).isoformat(),
        )
        try:
            events = settle(db, sid, now, bar)
        except Exception as error:
            print(f"Paper settlement failed for session {sid}", file=sys.stderr)
            traceback.print_exc()
            if sender and sid not in sender.failed:
                sender.failed.add(sid)
                sender.submit(
                    "settlement_failed", **details, error=type(error).__name__
                )
            continue
        # The transaction has committed. A skipped lock is not a recovery.
        if events is None:
            continue
        if sender:
            sender.failed.discard(sid)
        for event, values in events:
            if event == "risk_pause":
                notify(f"Ro Cano PAPER {name}: {values['reason']}. Trading paused.")
            if sender:
                sender.submit(event, **details, **values)


def settle(db, sid, now, bar):
    events = []
    with db.transaction():
        row = db.execute(
            """select wallet,strategy,paused,pause_reason,risk,paper_settings
            from sessions where id=%s and active and market=%s for update skip locked""",
            (sid, market),
        ).fetchone()
        if not row:
            return
        data, name, paused, pause_reason, risk_data, saved = row
        settings = Profile.restore(saved)
        policy, risk = settings.policy, settings.risk
        w = Wallet(**data)
        rs = RiskState(**risk_data)
        prior = pause_reason
        if paused:
            cancel_pending(db, sid, "session_paused")
            return
        # The session lock serializes runner, operator, executor and archival.
        pending = db.execute(
            "select t,side,pct from decisions where session_id=%s and not processed order by t",
            (sid,),
        ).fetchall()
        if not pending and (bar is None or rs.last_t >= now):
            return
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
                    Decision(side, pct), w, policy.fee
                )
                if reason is None:
                    fill = policy.execute(w, Decision(side, pct), bar[0], opened_at=t)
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
                order = dict(side=side, percentage=pct)
                if fill:
                    events.append(
                        (
                            f"{side}_filled",
                            {
                                **order,
                                "amount": fill.amount,
                                "price": fill.price,
                                "fee": fill.fee,
                                "notional": fill.notional,
                                "realized": fill.realized,
                            },
                        )
                    )
                elif state in ("rejected", "expired"):
                    events.append((f"order_{state}", {**order, "reason": reason}))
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
            events.append(("risk_pause", dict(reason=pause_reason)))
    return events


def set_pause(db, name, paused, acknowledge=False):
    with db.transaction():
        row = db.execute(
            "select id,paused,pause_reason,wallet,paper_settings from sessions where active and market=%s and strategy=%s for update",
            (market, name),
        ).fetchone()
        if not row:
            raise SystemExit("Unknown session")
        sid, was_paused, reason, wallet, saved = row
        if saved is None:
            raise SystemExit("Upgrade the runner before changing a legacy session")
        settings = Profile.restore(saved)
        policy, risk = settings.policy, settings.risk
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


def backtest(
    fn,
    bars,
    initial=None,
    commission=None,
    lookback=None,
    *,
    settings=default,
    **overrides,
):
    policy, risk = settings.policy, settings.risk
    if initial is None:
        initial = settings.capital
    if commission is None:
        commission = policy.fee
    if lookback is None:
        lookback = settings.lookback
    options = dict(
        slippage_bps=policy.slippage_bps,
        minimum_order_value=policy.minimum_order_value,
        minimum_value=risk.minimum_value,
        risk_policy=risk,
        sizing=settings.sizing,
    )
    options.update(overrides)
    return replay(fn, bars, initial, commission, lookback, **options)


def replay_with_history(fn, settings, read_bars, *, lookback=None, **options):
    """Retry a short warmup without changing the scored interval or using future bars."""
    warmup = settings.lookback if lookback is None else lookback
    for _ in range(32):
        bars = read_bars(warmup)
        try:
            result = backtest(fn, bars, settings=settings, lookback=warmup, **options)
        except InsufficientHistory as error:
            if lookback is not None:
                raise
            warmup = more_history(warmup, error)
        else:
            return bars, warmup, result
    raise ValueError("Strategy did not settle on a history window after 32 attempts")


def replay_from_db(db, fn, settings, end, length, **options):
    def read(warmup):
        bars = history(db, warmup + length, end)
        if contiguous_count(bars, end) != warmup + length:
            raise ValueError(
                f"Requested history unavailable: need contiguous history of {warmup} warmup + {length} scored closed candles ending at {end}"
            )
        return bars

    return replay_with_history(fn, settings, read, **options)


def check(name):
    def sample(warmup):
        # Fix the scored window at the same non-negative time on every retry.
        end = 43200 + 90
        return [demo(i * 60) for i in range(end - 90 - warmup, end)]

    _, warmup, result = replay_with_history(load(name), profile(name), sample)
    print(name, dict(lookback=warmup, **result))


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
            "feed",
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
    p.add_argument("name", nargs="?")
    p.add_argument("--it", action="store_true")
    p.add_argument(
        "--all", action="store_true", help="Check all configured paper strategies"
    )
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
    cmd, name = a.cmd, a.name or "my_first_algo"
    if cmd == "feed" and a.name:
        p.error("Use bin/ro-cano feed SOURCE to switch, or feed alone to inspect")
    if cmd in ("pause", "resume") and a.name is None:
        p.error("Specify the strategy to pause or resume")
    if a.all and cmd != "check":
        p.error("--all is only supported by check")
    if cmd == "check":
        try:
            for strategy in selected(name) if a.all else [name]:
                check(strategy)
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
            for row in db.execute(
                """select row_to_json(s) from
                (select status.*,sessions.paper_settings,sessions.worker_seen_at,
                        sessions.history_t,sessions.history_available,sessions.history_required
                 from status join sessions using(id) order by status.market,status.strategy) s"""
            ):
                print(json.dumps(row[0]))
            return
        if cmd in ("pause", "resume"):
            if configured and name not in configured:
                raise SystemExit("Select a configured paper strategy")
            set_pause(db, name, cmd == "pause", a.ack_risk)
            return
        if cmd == "orders":
            rows = db.execute(
                """select row_to_json(o) from
            (select s.strategy,s.market,p.* from paper_orders p join sessions s on s.id=p.session_id
            where s.market=%s and (%s::text is null or s.strategy=%s)
            order by p.decision_t desc, p.session_id limit 100) o""",
                (market, a.name, a.name),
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
        if cmd in ("history-status", "feed"):
            info = feed_status(db, int(time.time()))
            if cmd == "feed":
                info["paper_only"] = True
                info["lookback_mode"] = "minimum; workers extend on demand"
                info["lookbacks"] = {
                    key: settings.lookback
                    for key, settings in selected(
                        os.environ.get("STRATEGY", "my_first_algo")
                    ).items()
                }
            print(json.dumps(info))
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
            # Keep the scored window identical while allowing different warmups.
            lookback = (
                max(profile(item).lookback for item in names)
                if a.lookback is None
                else a.lookback
            )
            if not 180 <= lookback <= 43200:
                raise SystemExit("Lookback must be 180–43200 minutes")
            for item in names:
                minimum = minimum_lookback(item)
                if lookback < minimum:
                    raise SystemExit(
                        f"{item} requires at least {minimum} closed minutes"
                    )
            options = {} if a.slippage_bps is None else {"slippage_bps": a.slippage_bps}
            results = []
            for item, fn, rev in functions:
                settings = profile(item)
                _, warmup, result = replay_from_db(
                    db,
                    fn,
                    settings,
                    end,
                    length,
                    initial=a.capital,
                    commission=a.fee,
                    lookback=a.lookback,
                    **options,
                )
                result.update(start=end - length * 60, end=end, lookback=warmup)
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
            from .workers import supervise

            sessions = register(db, name)
            db.close()
            supervise(sessions)
            return
        if cmd == "listener":
            kind = (
                "synthetic" if source == "demo" else "public, no exchange credentials"
            )
            print(f"Paper listener: {market} ({kind})", flush=True)
        if cmd == "executor":
            sender = telegram.Sender()
            db.add_notify_handler(sender.on_failure)
            db.execute("LISTEN ro_cano_paper_failures")
        while True:
            now = int(time.time()) // 60 * 60
            if cmd == "listener":
                try:
                    inserted = ingest(db, now)
                    if inserted:
                        print(f"{market}: stored {inserted} closed candles", flush=True)
                except Exception:
                    print(
                        f"{market}: feed unavailable; retrying without fallback",
                        file=sys.stderr,
                    )
                    traceback.print_exc()
                time.sleep(20)
            else:
                execute(db, now, sender)
                time.sleep(2)


if __name__ == "__main__":
    main()
