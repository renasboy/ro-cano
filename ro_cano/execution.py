"""One-shot, operator-confirmed execution. Never imported by the paper services."""

import argparse
import hashlib
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID, uuid4

import ccxt
import psycopg
from psycopg.rows import dict_row

from . import kraken_spot as spot
from .account import Config, connect, identifier
from .orders import State, decimal


class Blocked(Exception):
    """Fixed, safe operator messages only."""


def number(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{1,14}(?:\.[0-9]{1,12})?", value
    ):
        raise ValueError("Expected a decimal string")
    return decimal(value)


@dataclass(frozen=True)
class Settings:
    account: str
    api_key: str = field(repr=False)
    secret: str = field(repr=False)
    max_order_eur: Decimal
    fee_buffer: Decimal
    enabled: bool = False

    def __post_init__(self):
        identifier(self.account)
        if (
            type(self.enabled) is not bool
            or not 0 < self.max_order_eur
            or not 0 <= self.fee_buffer < 1
        ):
            raise ValueError("Invalid execution settings")

    @classmethod
    def load(cls, raw):
        data = tomllib.loads(raw)
        for key in ("max_order_eur", "fee_buffer"):
            data[key] = number(data[key])
        return cls(**data)

    @property
    def key_hash(self):
        return hashlib.sha256(self.api_key.encode()).hexdigest()

    def exchange(self):
        client = connect(
            Config(self.account, "kraken", spot.SYMBOL, self.api_key, self.secret)
        )
        client.options["maxRetriesOnFailure"] = 0
        return client


def show(row):
    state = row["verified_state"]
    if row["issue"]:
        state = "unknown"
    elif not row["submitted_at"]:
        state = "preview"
    remaining = row["amount"] - row["filled"]
    if state in ("preview", "filled", "cancelled", "rejected"):
        remaining = Decimal(0)
    return {k: v for k, v in row.items() if k != "key_hash"} | dict(
        venue="kraken",
        symbol=spot.SYMBOL,
        state=state,
        notional_eur=row["price"] * row["amount"],
        base_reserved=remaining if row["side"] == "sell" else Decimal(0),
        quote_reserved=remaining * row["price"] * (1 + row["fee_buffer"])
        if row["side"] == "buy"
        else Decimal(0),
    )


def get(db, key):
    row = db.execute(
        "SELECT * FROM execution_orders WHERE client_id=%s", (key,)
    ).fetchone()
    if not row:
        raise Blocked("Unknown order ID.")
    return row


def preview(db, client, cfg, side, amount, price):
    order = dict(client_id=uuid4(), side=side, amount=amount, price=price)
    spot.check(client, cfg, order)
    spot.add(client, order, validate=True)
    return db.execute(
        """INSERT INTO execution_orders (client_id,account,key_hash,side,price,amount,fee_buffer)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
        (
            order["client_id"],
            cfg.account,
            cfg.key_hash,
            side,
            price,
            amount,
            cfg.fee_buffer,
        ),
    ).fetchone()


def update(db, row, assignments, *values, condition=""):
    """Compare-and-set: never hold a transaction over I/O or overwrite newer evidence."""
    saved = db.execute(
        f"""UPDATE execution_orders SET {assignments},revision=revision+1,updated_at=clock_timestamp()
            WHERE client_id=%s AND revision=%s {condition} RETURNING *""",
        (*values, row["client_id"], row["revision"]),
    ).fetchone()
    if not saved:
        raise Blocked(
            "Order changed or preview expired. Inspect the ledger; do not resend."
        )
    return saved


def refresh(db, client, row, remote=None):
    if not row["submitted_at"]:
        raise Blocked("A preview cannot be synchronized.")
    if row["remote_id"] and remote and row["remote_id"] != remote:
        raise Blocked("Different order ID; refusing to replace the known ID.")
    remote = remote or row["remote_id"]
    if not remote:
        raise Blocked(
            "No acknowledgement. Check Kraken by client ID and sync with --remote-id. Do not resend."
        )
    spot.txid(remote)
    try:
        state = spot.read(client, row, remote)
    except ccxt.BaseError:
        return update(db, row, "issue='unavailable'")
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return update(db, row, "issue='inconsistent'")
    return update(
        db,
        row,
        "remote_id=%s,verified_state=%s,filled=%s,issue=NULL",
        state.remote_id,
        state.state.value,
        state.filled,
    )


def submit(db, client, cfg, row):
    if not cfg.enabled:
        raise Blocked("Execution is disabled.")
    if row["submitted_at"]:
        raise Blocked("Already attempted. Only sync is allowed.")
    if row["fee_buffer"] != cfg.fee_buffer:
        raise Blocked("Fee buffer changed. Create a new preview.")
    spot.check(client, cfg, row)
    try:
        row = update(
            db,
            row,
            "submitted_at=clock_timestamp(),issue='awaiting_ack'",
            condition="AND submitted_at IS NULL AND created_at > clock_timestamp()-interval '5 minutes'",
        )
    except psycopg.errors.UniqueViolation:
        raise Blocked(
            "Another order is unresolved. Inspect the ledger first."
        ) from None
    # From here a failed process or a lost response must NEVER permit another send.
    try:
        remote = spot.add(client, row, validate=False)
    except Exception:
        return row
    row = update(db, row, "remote_id=%s,issue='awaiting_read'", remote)
    return refresh(db, client, row)


def cancel(db, client, cfg, row):
    if not cfg.enabled:
        raise Blocked("Execution is disabled.")
    if (
        row["cancel_requested_at"]
        or row["issue"]
        or row["verified_state"] not in (State.OPEN, State.PARTIAL)
    ):
        raise Blocked(
            "Requires a verified open order with no previous cancellation attempt."
        )
    row = refresh(db, client, row)
    if row["issue"] or row["verified_state"] not in (State.OPEN, State.PARTIAL):
        return row
    row = update(
        db,
        row,
        "cancel_requested_at=clock_timestamp(),issue='awaiting_cancel'",
        condition="AND cancel_requested_at IS NULL",
    )
    try:
        client.privatePostCancelOrder({"txid": spot.txid(row["remote_id"])})
    except Exception:
        return row
    # Neither a cancellation receipt nor an error proves how much traded.
    return refresh(db, client, row)


def emit(row):
    print(json.dumps(show(row), default=str), flush=True)


def run(db, args, cfg=None):
    if (
        not db.autocommit
        or db.info.transaction_status != psycopg.pq.TransactionStatus.IDLE
    ):
        raise Blocked("Execution requires independent commits.")
    if args.command == "list":
        for row in db.execute(
            "SELECT * FROM execution_orders ORDER BY created_at DESC LIMIT 50"
        ):
            emit(row)
        return 0
    if args.command == "preview":
        row = preview(db, cfg.exchange(), cfg, args.side, args.amount, args.price)
    else:
        row = get(db, args.client_id)
        if args.command == "show":
            emit(row)
            return 0
        if row["account"] != cfg.account or row["key_hash"] != cfg.key_hash:
            raise Blocked("Account or API key differs from the preview.")
        if args.command == "sync":
            row = refresh(db, cfg.exchange(), row, args.remote_id)
        else:
            if not cfg.enabled or args.confirm != f"{args.command} {args.client_id}":
                raise Blocked(
                    "Real execution requires enabled=true and exact confirmation."
                )
            if args.command == "submit":
                row = submit(db, cfg.exchange(), cfg, row)
            elif args.command == "cancel":
                row = cancel(db, cfg.exchange(), cfg, row)
            else:
                raise Blocked("Unknown command.")
    emit(row)
    if row["issue"]:
        print(
            "Unresolved. Check Kraken and sync this ID. Do not resend.", file=sys.stderr
        )
        return 2
    if args.command == "cancel" and row["verified_state"] in (
        State.OPEN,
        State.PARTIAL,
    ):
        print(
            "Cancellation not verified. Check Kraken and sync this ID.", file=sys.stderr
        )
        return 2
    return 0


def main():
    parser = argparse.ArgumentParser(description="Manual Kraken BTC/EUR spot orders")
    commands = parser.add_subparsers(dest="command", required=True)
    preview_cmd = commands.add_parser("preview")
    preview_cmd.add_argument("side", choices=("buy", "sell"))
    preview_cmd.add_argument("amount", type=number)
    preview_cmd.add_argument("price", type=number)
    commands.add_parser("list")
    for command in ("show", "sync", "submit", "cancel"):
        sub = commands.add_parser(command)
        sub.add_argument("client_id", type=UUID)
        if command == "sync":
            sub.add_argument("--remote-id", type=spot.txid)
        elif command != "show":
            sub.add_argument("--confirm", required=True)
    args = parser.parse_args()
    try:
        cfg = None
        if args.command not in ("list", "show"):
            raw = sys.stdin.read(65537)
            if len(raw) > 65536:
                raise ValueError("Oversized configuration")
            cfg = Settings.load(raw)
        with psycopg.connect("", autocommit=True, row_factory=dict_row) as db:
            return run(db, args, cfg)
    except Blocked as exc:
        print(exc, file=sys.stderr)
    except psycopg.Error:
        print(
            "Ledger error. Check migration 007 and inspect the order before any further action.",
            file=sys.stderr,
        )
    except Exception:
        # Remote errors may contain secrets or account data.
        print(
            "Check configuration, Kraken access, balance, price, amount and limits. See docs/execution.md.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
