"""One recorded paper decision. Export and store in the runner; evaluate offline."""

import argparse
import hashlib
import json
import re
import struct
import sys
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from .. import app
from ..engine import Candle, InsufficientHistory, Wallet, decide, load
from ..profiles import Profile


def digest(bars):
    """Match paper_candle_digest byte-for-byte, including floating point values."""
    h = hashlib.sha256()
    for b in bars:
        h.update(struct.pack("!q5d", b.t, b.open, b.high, b.low, b.close, b.volume))
    return h.hexdigest()


def verify(inputs, bars):
    n, end = inputs["minutes"], inputs["t"]
    if (
        not 1 <= n <= 43200
        or len(bars) != n
        or any(b.t != end - (n - 1 - i) * 60 for i, b in enumerate(bars))
    ):
        raise ValueError("Original candles are missing or discontinuous; cannot replay")
    if digest(bars) != inputs["digest"]:
        raise ValueError("Original candle digest changed; cannot replay")


def export(db, sid, t):
    row = db.execute(
        """select s.market,s.strategy,s.revision,d.side,d.pct,d.reason,d.rsi,d.histogram,
                  d.decision_context->'replay',d.decision_context->'gate_percentages'
           from decisions d join sessions s on s.id=d.session_id
           where d.session_id=%s and d.t=%s""",
        (sid, t),
    ).fetchone()
    if not row:
        raise ValueError("No decision for this session and close")
    market, name, revision, side, pct, reason, rsi, histogram, inputs, gates = row
    if not inputs:
        raise ValueError(
            "No original inputs recorded. Pick a decision captured since 1.4.0"
        )
    if (inputs["market"], inputs["revision"], inputs["session"], inputs["t"]) != (
        market,
        revision,
        sid,
        t,
    ):
        raise ValueError("Decision and replay inputs do not match")
    bars = [
        Candle(*r)
        for r in db.execute(
            """select t,o,h,l,c,v from candles where market=%s and t between %s and %s order by t""",
            (market, t - (inputs["minutes"] - 1) * 60, t),
        ).fetchall()
    ]
    verify(inputs, bars)
    return dict(
        strategy=name,
        inputs=inputs,
        bars=[vars(b) for b in bars],
        recorded=describe(side, pct, reason, rsi, histogram, gates),
    )


def describe(side, pct, reason, rsi, histogram, gates):
    parts = (reason or "").split(" | ")
    traced = (
        len(parts) >= 4
        and parts[1].startswith("cycle ")
        and parts[3].startswith("age=")
    )
    values = {"RSI (14)": rsi, "MACD histogram": histogram}
    if traced:
        for item in parts[3].split(", "):
            key, sep, value = item.partition("=")
            if sep and key not in ("age", "close", "fill"):
                values[key] = value
    for key, value in (gates or {}).items():
        values[key] = value
    return dict(
        side=side,
        percentage=pct,
        rule=parts[0] if traced else reason,
        reason=reason,
        indicators=values,
    )


def compare(data, candidate=None):
    inputs = data["inputs"]
    bars = [Candle(**b) for b in data["bars"]]
    verify(inputs, bars)
    settings = Profile.restore(inputs["settings"])
    name = candidate or data["strategy"]
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
        raise ValueError("Expected a strategy module name")
    wallet = Wallet(**inputs["wallet"])
    strategy = load(name)
    try:
        decision, bot = decide(
            strategy,
            bars,
            wallet,
            settings.policy.fee,
            settings.policy.slippage_bps,
            sizing=settings.sizing,
        )
    except InsufficientHistory as error:
        raise ValueError(
            f"Candidate needs {error.required} minutes, original window has {len(bars)}. No extra candles supplied"
        ) from error
    original = data["recorded"]
    revised = describe(
        decision.side,
        decision.pct,
        decision.reason,
        bot.rsi,
        bot.macd_histogram,
        bot.decision_context().get("gate_percentages"),
    )
    changes = {}
    for key in ("side", "percentage", "rule", "reason"):
        if original[key] != revised[key]:
            changes[key] = dict(recorded=original[key], candidate=revised[key])
    old, new = original["indicators"], revised["indicators"]
    for key in sorted(old.keys() | new.keys()):
        if old.get(key) != new.get(key):
            changes["indicator: " + key] = dict(
                recorded=old.get(key), candidate=new.get(key)
            )
    return dict(
        session=inputs["session"],
        t=inputs["t"],
        market=inputs["market"],
        minutes=len(bars),
        digest=inputs["digest"],
        strategy=data["strategy"],
        recorded_revision=inputs["revision"],
        candidate=name,
        candidate_source=hashlib.sha256(
            Path(f"algo/{name}.py").read_bytes()
        ).hexdigest(),
        recorded=original,
        replayed=revised,
        changes=changes,
    )


def store(db, result):
    # The offline evaluator cannot access the database. Only this diagnostic
    # table is written, and only for the exact exported decision.
    query = """insert into paper_replays(session_id,t,result)
       select session_id,t,%s from decisions
       where session_id=%s and t=%s and decision_context->'replay'->>'digest'=%s
       on conflict (session_id,t) do update set result=excluded.result,compared_at=clock_timestamp()"""
    if (
        db.execute(
            query, (Jsonb(result), result["session"], result["t"], result["digest"])
        ).rowcount
        != 1
    ):
        raise ValueError("Decision no longer matches replay, comparison not saved")


def main():
    parser = argparse.ArgumentParser(
        description="Compare one paper decision, never settle an order"
    )
    commands = parser.add_subparsers(dest="action", required=True)
    read = commands.add_parser("export")
    read.add_argument("session", type=int)
    read.add_argument("close", type=int, help="UTC close in Unix seconds")
    evaluate = commands.add_parser("compare")
    evaluate.add_argument("--strategy")
    commands.add_parser("store")
    args = parser.parse_args()
    try:
        if args.action == "compare":
            result = compare(json.load(sys.stdin), args.strategy)
        elif args.action == "export":
            with psycopg.connect("") as db:
                db.execute("set transaction isolation level repeatable read, read only")
                app.require_schema(db)
                result = export(db, args.session, args.close)
        else:
            result = json.load(sys.stdin)
            with psycopg.connect("") as db:
                store(db, result)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError, OSError, psycopg.Error) as error:
        sys.exit(f"Replay unavailable: {error}")


if __name__ == "__main__":
    main()
