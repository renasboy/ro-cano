"""One frozen candle window, two isolated paper replays and a pinned review."""

import argparse
import hashlib
import json
import os
import sys
import time
from dataclasses import astuple
from pathlib import Path

import psycopg

from . import app
from .market import candle

MAX_MINUTES = 10080


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def running(db, name):
    """Refuse a stale checkout or an unregistered runner."""
    revision = app.revision(name)
    if not db.execute(
        "select 1 from status where market=%s and strategy=%s and revision=%s",
        (app.market, name, revision),
    ).fetchone():
        raise ValueError("Running paper revision does not match the mounted files")
    return dict(strategy=name, revision=revision, market=app.market)


def snapshot(db, name, minutes, end=None):
    if not 1 <= minutes <= MAX_MINUTES:
        raise ValueError("Use 1–10080 replay minutes")
    now = int(time.time()) // 60 * 60
    if end is None:
        end = db.execute(
            "select max(t) from candles where market=%s and t<=%s", (app.market, now)
        ).fetchone()[0]
    if not end or end > now or end % 60:
        raise ValueError("No closed history at the requested end")
    active = running(db, name)
    # Export an available history buffer, never execute a strategy here.
    # Both isolated replays may extend their warmup within the same snapshot.
    floor = app.profile(name).lookback
    limit = min(43200, (app.cfg["retention_days"] - 1) * 1440)
    bars = app.history(db, minutes + limit, end)
    available = app.contiguous_count(bars, end)
    if available < floor + minutes:
        raise ValueError(
            "Need contiguous history, including warmup. Check history-status."
        )
    bars = bars[-available:]
    warmup = available - minutes
    return dict(
        active=active,
        end=end,
        start=end - minutes * 60,
        lookback=warmup,
        bars=[astuple(b) for b in bars],
    )


def evaluate(raw, name):
    """This process receives only a snapshot, config and one strategy archive."""
    data = json.loads(raw)
    bars = [candle(t, values) for t, *values in data["bars"]]
    settings = app.profile(data["active"]["strategy"])
    if (
        data["active"]["market"] != app.market
        or not settings.lookback <= data["lookback"] <= 43200
        or len(bars) != data["lookback"] + (data["end"] - data["start"]) // 60
        or bars[-1].t != data["end"]
    ):
        raise ValueError("Snapshot and configuration disagree")
    revision = app.revision(name)
    minutes = (data["end"] - data["start"]) // 60

    def read(warmup):
        if warmup > data["lookback"]:
            raise ValueError(
                f"Insufficient history in snapshot: need {warmup} warmup candles, have {data['lookback']}"
            )
        return bars[-(minutes + warmup) :]

    _, warmup, metrics = app.replay_with_history(app.load(name), settings, read)
    return dict(
        strategy=name,
        revision=revision,
        lookback=warmup,
        snapshot=hashlib.sha256(raw).hexdigest(),
        metrics=metrics,
    )


def report(raw, baseline, candidate, framework, image, old, target):
    data = json.loads(raw)
    active = data["active"]
    digest = hashlib.sha256(raw).hexdigest()
    if (
        baseline["strategy"] != active["strategy"]
        or baseline["revision"] != active["revision"]
        or any(result["snapshot"] != digest for result in (baseline, candidate))
    ):
        raise ValueError("Replays do not match the active revision and frozen window")
    for field in (
        "capital",
        "fee",
        "slippage_bps",
        "minimum_value",
        "minimum_order_value",
        "max_buy_percentage",
        "default_buy_percentage",
        "default_sell_percentage",
        "entry_group_sell_percentage",
        "max_buy_value",
        "max_daily_loss_pct",
        "max_drawdown_pct",
    ):
        if baseline["metrics"][field] != candidate["metrics"][field]:
            raise ValueError("Different simulation settings")
    delta = {
        key: round(candidate["metrics"][key] - baseline["metrics"][key], 4)
        for key in ("net_return_pct", "drawdown_pct", "fees_paid", "fills")
    }
    return dict(
        mode="paper",
        framework=framework,
        image=image,
        market=active["market"],
        start=data["start"],
        end=data["end"],
        lookback=data["lookback"],
        baseline=dict(commit=old, **baseline),
        candidate=dict(commit=target, **candidate),
        delta=delta,
        promotable=(
            candidate["strategy"] == active["strategy"]
            and target != old
            and candidate["revision"] != active["revision"]
            and not candidate["metrics"]["paused"]
        ),
    )


def approve(record, active, framework, image, old):
    """Only approve the reviewed commit pair on the same running image."""
    baseline = record["baseline"]
    candidate = record["candidate"]
    if (
        record["mode"] != "paper"
        or record["framework"] != framework
        or record["image"] != image
        or baseline["commit"] != old
        or record["market"] != active["market"]
        or baseline["strategy"] != active["strategy"]
        or baseline["revision"] != active["revision"]
    ):
        raise ValueError("Review is stale. Compare again.")
    if (
        not record["promotable"]
        or candidate["strategy"] != active["strategy"]
        or candidate["commit"] == old
        or candidate["revision"] == active["revision"]
        or candidate["metrics"]["paused"]
    ):
        raise ValueError("Review is comparison-only or the candidate hit a risk limit")
    return candidate["commit"], candidate["revision"]


def main():
    parser = argparse.ArgumentParser(description="Review a paper strategy revision")
    commands = parser.add_subparsers(dest="cmd", required=True)
    export = commands.add_parser("snapshot")
    export.add_argument("--minutes", type=int, default=300)
    export.add_argument("--end", type=app.utc_minute)
    for cmd in ("evaluate", "fingerprint"):
        commands.add_parser(cmd).add_argument("strategy")
    for cmd in ("report", "approve"):
        command = commands.add_parser(cmd)
        for arg in ("framework", "image", "old"):
            command.add_argument(arg)
        if cmd == "report":
            command.add_argument("target")
    args = parser.parse_args()
    if app.configured:
        raise ValueError(
            "Git reviews require single-runner mode. Use backtest-compare."
        )
    if args.cmd == "evaluate":
        print(encode(evaluate(sys.stdin.buffer.read(), args.strategy)))
    elif args.cmd == "fingerprint":
        print(app.revision(args.strategy))
    elif args.cmd == "report":
        path = Path("/review")
        result = report(
            (path / "snapshot").read_bytes(),
            json.loads((path / "baseline").read_bytes()),
            json.loads((path / "candidate").read_bytes()),
            args.framework,
            args.image,
            args.old,
            args.target,
        )
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        name = os.environ.get("STRATEGY", "my_first_algo")
        with psycopg.connect("", autocommit=True) as db:
            db.execute("set default_transaction_read_only = on")
            app.require_schema(db)
            if args.cmd == "snapshot":
                print(encode(snapshot(db, name, args.minutes, args.end)))
            else:
                print(
                    *approve(
                        json.load(sys.stdin),
                        running(db, name),
                        args.framework,
                        args.image,
                        args.old,
                    )
                )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError) as exc:
        sys.exit(f"Paper review failed: {exc}")
