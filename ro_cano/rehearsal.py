"""Offline recovery drills. No live venue, exchange credentials or strategy imports."""

import argparse
import json
import sys
from decimal import ROUND_DOWN, Decimal
from uuid import UUID, uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .orders import plan_limit
from .settlement import Trade, verify

SCENARIOS = ("timeout", "partial-cancel", "filled", "rejected", "missing")
SYMBOL = "BTC/EUR"
RATE = Decimal("0.001")
BASE = Decimal("1")
QUOTE = Decimal("1000")


class DemoMarket:
    """Fixed synthetic limits; these are not the rules of any real exchange."""

    def market(self, symbol):
        if symbol != SYMBOL:
            raise ValueError("Unknown demo market")
        return {"active": True, "spot": True, "limits": {"cost": {"min": 5}}}

    def price_to_precision(self, symbol, value):
        return Decimal(value).quantize(Decimal("0.01"))

    def amount_to_precision(self, symbol, value):
        return Decimal(value).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)


def prepare(db, scenario, side):
    """One durable client ID and a separate, fully reserved simulation wallet."""
    key = uuid4()
    plan = plan_limit(
        DemoMarket(), SYMBOL, side, 100, 100, BASE, QUOTE, RATE, 100, str(key)
    )
    db.execute(
        """INSERT INTO rehearsal_orders
        (client_id,scenario,symbol,side,price,amount,rate,initial_base,initial_quote)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (key, scenario, plan.symbol, side, plan.price, plan.amount, RATE, BASE, QUOTE),
    )
    return key


def simulate(order):
    """Build a mock acknowledgement and a separate final venue snapshot."""
    scenario = order["scenario"]
    if scenario == "missing":
        return None, None
    remote = "sim-" + str(uuid4())
    price = Decimal(99 if order["side"] == "buy" else 101)
    qty = order["amount"]
    part = qty * Decimal("0.4")

    def trade(key, amount):
        return dict(
            id=key,
            order=remote,
            amount=str(amount),
            price=str(price),
            fee=str(amount * price * order["rate"]),
            currency="EUR",
        )

    report = dict(
        id=remote,
        clientOrderId=str(order["client_id"]),
        symbol=order["symbol"],
        price=str(order["price"]),
        amount=str(qty),
        side=order["side"],
        type="limit",
    )
    if scenario == "rejected":
        final = report | dict(status="rejected", filled="0", trades=[])
    elif scenario == "partial-cancel":
        first = report | dict(
            status="open", filled=str(part), trades=[trade("one", part)]
        )
        return first, first | dict(status="canceled")
    else:
        final = report | dict(
            status="closed",
            filled=str(qty),
            trades=[trade("one", part), trade("two", qty - part)],
        )
    return (None if scenario == "timeout" else final), final


def send_once(db, key):
    """Commit uncertainty before the mock send. Never send on a recovery path."""
    if not db.autocommit or db.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("Rehearsal requires independent commits")
    order = db.execute(
        """UPDATE rehearsal_orders SET issue='awaiting_receipt',updated_at=clock_timestamp()
        WHERE client_id=%s AND verified_state='pending' AND issue IS NULL RETURNING *""",
        (key,),
    ).fetchone()
    if not order:
        raise ValueError("Already attempted or missing; do not resend")
    ack, receipt = simulate(order)
    if receipt is not None:
        db.execute(
            "INSERT INTO rehearsal_receipts VALUES (%s,%s)", (key, Jsonb(receipt))
        )
    return ack


def status(db, key):
    row = db.execute(
        "SELECT * FROM rehearsal_status WHERE client_id=%s", (key,)
    ).fetchone()
    if not row:
        raise ValueError("Unknown rehearsal ID")
    return row


def apply(db, key, report):
    """Serialize reconciliation, committing the state and new trades together."""
    with db.transaction():
        order = db.execute(
            "SELECT * FROM rehearsal_orders WHERE client_id=%s FOR UPDATE", (key,)
        ).fetchone()
        if not order or (order["verified_state"] == "pending" and not order["issue"]):
            raise ValueError("No attempted order for this ID")
        booked = {
            row["trade_id"]: Trade(row["amount"], row["price"], row["fee"])
            for row in db.execute(
                "SELECT * FROM rehearsal_fills WHERE client_id=%s", (key,)
            )
        }
        try:
            state, new = verify(order, booked, report)
        except (ValueError, TypeError, KeyError, ArithmeticError):
            issue = "unavailable" if report is None else "inconsistent"
            db.execute(
                "UPDATE rehearsal_orders SET issue=%s,updated_at=clock_timestamp() WHERE client_id=%s",
                (issue, key),
            )
        else:
            for trade_id, trade in new.items():
                db.execute(
                    "INSERT INTO rehearsal_fills VALUES (%s,%s,%s,%s,%s)",
                    (key, trade_id, trade.amount, trade.price, trade.fee),
                )
            db.execute(
                """UPDATE rehearsal_orders SET remote_id=%s,verified_state=%s,issue=NULL,
                updated_at=clock_timestamp() WHERE client_id=%s""",
                (state.remote_id, state.state.value, key),
            )
        return status(db, key)


def recover(db, key):
    """Lookup by the original client ID only. No fallback submission."""
    receipt = db.execute(
        "SELECT report FROM rehearsal_receipts WHERE client_id=%s", (key,)
    ).fetchone()
    return apply(db, key, receipt["report"] if receipt else None)


def emit(stage, row):
    def serialize(value):
        if isinstance(value, Decimal):
            return format(value.normalize(), "f")
        return str(value)

    print(json.dumps({"stage": stage, **row}, default=serialize), flush=True)


def run(db, args):
    if args.command == "rehearsals":
        for row in db.execute(
            "SELECT * FROM rehearsal_status ORDER BY created_at DESC LIMIT 50"
        ):
            emit("status", row)
        return 0
    if args.command == "recover":
        row = recover(db, args.client_id)
    else:
        key = prepare(db, args.scenario, args.side)
        emit("reserved", status(db, key))
        ack = send_once(db, key)
        if args.stop_after_send:
            emit("interrupted", status(db, key))
            return 0
        if ack:
            row = apply(db, key, ack)
            emit("acknowledged", row)
            if row["state"] not in ("open", "partial"):
                return 2 if row["state"] == "unknown" else 0
        else:
            emit("no_acknowledgement", status(db, key))
        row = recover(db, key)
    emit("reconciled", row)
    return 2 if row["state"] == "unknown" else 0


def main():
    parser = argparse.ArgumentParser(
        description="Simulated order recovery; no real orders"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    drill = commands.add_parser("rehearse")
    drill.add_argument("scenario", choices=SCENARIOS, nargs="?", default="timeout")
    drill.add_argument("--side", choices=("buy", "sell"), default="buy")
    drill.add_argument("--stop-after-send", action="store_true")
    commands.add_parser("recover").add_argument("client_id", type=UUID)
    commands.add_parser("rehearsals")
    args = parser.parse_args()
    try:
        with psycopg.connect("", autocommit=True, row_factory=dict_row) as db:
            return run(db, args)
    except ValueError as exc:
        print(exc, file=sys.stderr)
    except psycopg.Error:
        print(
            "Rehearsal database error. Check setup and migration 006.", file=sys.stderr
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
