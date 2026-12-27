"""One-shot private reads. No trading methods, strategy imports or wallet writes."""

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field

import ccxt
import psycopg
from psycopg.rows import dict_row

from .orders import OrderState, State, decimal, reconcile

VENUES = ("kraken", "bitvavo", "coinbase")
IDENTITY = "account=%s AND venue=%s AND symbol=%s"
FIELDS = "account,venue,symbol,remote_id,revision,client_id,side,price,amount,filled,verified_state,issue"


class AccountError(Exception):
    """Only fixed, non-sensitive messages may be sent to the CLI."""


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", value):
        raise ValueError("Invalid identifier")
    return value


@dataclass(frozen=True)
class Config:
    account: str
    venue: str
    symbol: str
    api_key: str = field(repr=False)
    secret: str = field(repr=False)

    def __post_init__(self):
        identifier(self.account)
        if self.venue not in VENUES or not re.fullmatch(
            r"[A-Z0-9]+/[A-Z0-9]+", self.symbol
        ):
            raise ValueError("Invalid account market")
        if not all(
            isinstance(s, str) and s.strip() for s in (self.api_key, self.secret)
        ):
            raise ValueError("Missing credentials")

    @property
    def scope(self):
        return self.account, self.venue, self.symbol


def connect(cfg):
    """Separate CCXT instance, never returned by the public market cache."""
    exchange = getattr(ccxt, cfg.venue)(
        dict(apiKey=cfg.api_key, secret=cfg.secret, enableRateLimit=True, timeout=15000)
    )
    exchange.check_required_credentials()
    exchange.load_markets()
    market = exchange.market(cfg.symbol)
    if market.get("spot") is not True or market.get("symbol") != cfg.symbol:
        raise AccountError("Expected a spot market.")
    if not all(exchange.has.get(k) is True for k in ("fetchBalance", "fetchOrder")):
        raise AccountError("Required account reads are unavailable.")
    return exchange


def balances(exchange, cfg):
    """Do not infer missing balances or expose unrelated currencies."""
    data = exchange.fetch_balance()
    result = {}
    for currency in cfg.symbol.split("/"):
        row = data.get(currency) or {}
        result[currency] = {
            k: decimal(row[k]) if row.get(k) is not None else None
            for k in ("free", "used", "total")
        }
    return result


def normalized(cfg, remote_id, data, previous=None):
    """Accept only a verified spot limit order with stable identity and terms."""
    if not isinstance(data, dict) or (
        data.get("id") != remote_id
        or data.get("symbol") != cfg.symbol
        or data.get("type") != "limit"
        or data.get("side") not in ("buy", "sell")
    ):
        raise ValueError("Order identity mismatch")
    price, amount = decimal(data["price"]), decimal(data["amount"])
    if not price or not amount:
        raise ValueError("Invalid order terms")
    client = data.get("clientOrderId") or None
    if client:
        identifier(client)
    if previous:
        if (
            previous["side"] != data["side"]
            or previous["price"] != price
            or previous["amount"] != amount
        ):
            raise ValueError("Changed order terms")
        state = OrderState(
            previous["client_id"],
            amount,
            remote_id,
            previous["filled"],
            State(previous["verified_state"]),
        )
    else:
        state = OrderState(client, amount, remote_id)
    result = reconcile(state, data)
    if result.state == State.UNKNOWN:
        raise ValueError("Inconsistent order")
    return dict(
        account=cfg.account,
        venue=cfg.venue,
        symbol=cfg.symbol,
        remote_id=remote_id,
        revision=1 if not previous else previous["revision"] + 1,
        client_id=state.client_id,
        side=data["side"],
        price=price,
        amount=amount,
        filled=result.filled,
        verified_state=result.state.value,
        issue=None,
    )


def observe(db, exchange, cfg, remote_id):
    """Read outside a transaction. A competing writer cannot overwrite evidence."""
    identifier(remote_id)
    previous = db.execute(
        f"SELECT * FROM account_latest WHERE {IDENTITY} AND remote_id=%s",
        (*cfg.scope, remote_id),
    ).fetchone()
    try:
        data = exchange.fetch_order(remote_id, cfg.symbol)
    except ccxt.BaseError:
        issue = "unavailable"
    except (ValueError, KeyError, TypeError, ArithmeticError):
        issue = "inconsistent"
    else:
        try:
            row = normalized(cfg, remote_id, data, previous)
            issue = None
        except (ValueError, TypeError, KeyError, ArithmeticError):
            issue = "inconsistent"
    if issue:
        if not previous:
            raise AccountError(f"Order {issue}; not registered.")
        row = previous | {"revision": previous["revision"] + 1, "issue": issue}
    names = FIELDS.split(",")
    placeholders = ",".join(["%s"] * len(names))
    saved = db.execute(
        f"INSERT INTO account_observations ({FIELDS}) VALUES ({placeholders}) "
        "ON CONFLICT DO NOTHING RETURNING *",
        [row[name] for name in names],
    ).fetchone()
    if not saved:
        raise AccountError("Concurrent refresh detected. Run again.")
    return saved


def show(row):
    # A failed read is never a terminal state or permission to place an order.
    return row | {"state": "unknown" if row["issue"] else row["verified_state"]}


def emit(data):
    print(json.dumps(data, default=str, allow_nan=False))


def run(db, args, cfg=None):
    if args.command == "list":
        for row in db.execute("SELECT * FROM account_latest ORDER BY observed_at DESC"):
            emit(show(row))
        return 0
    if args.command == "history":
        for row in db.execute(
            "SELECT * FROM account_observations WHERE remote_id=%s "
            "ORDER BY account,venue,symbol,revision",
            (identifier(args.order_id),),
        ):
            emit(show(row))
        return 0
    exchange = connect(cfg)
    if args.command == "check":
        emit(
            dict(
                account=cfg.account,
                venue=cfg.venue,
                symbol=cfg.symbol,
                balances=balances(exchange, cfg),
            )
        )
        return 0
    if args.command == "watch":
        ids = [args.order_id]
    else:
        ids = [
            row["remote_id"]
            for row in db.execute(
                f"SELECT remote_id FROM account_latest WHERE {IDENTITY} "
                "AND (issue IS NOT NULL OR verified_state IN ('open','partial')) "
                "ORDER BY observed_at",
                cfg.scope,
            )
        ]
    failed = False
    for remote_id in ids:
        result = observe(db, exchange, cfg, remote_id)
        emit(show(result))
        failed |= bool(result["issue"])
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description="Read-only exchange account audit")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "list", "sync"):
        commands.add_parser(name)
    for name in ("watch", "history"):
        commands.add_parser(name).add_argument("order_id")
    args = parser.parse_args()
    try:
        cfg = None
        if args.command not in ("list", "history"):
            raw = sys.stdin.read(65537)
            if len(raw) > 65536:
                raise ValueError("Oversized configuration")
            cfg = Config(**tomllib.loads(raw))
        with psycopg.connect("", autocommit=True, row_factory=dict_row) as db:
            return run(db, args, cfg)
    except AccountError as exc:
        print(exc, file=sys.stderr)
    except ccxt.AuthenticationError:
        print(
            "Authentication failed. Review the read-only key and permissions.",
            file=sys.stderr,
        )
    except ccxt.BaseError:
        print(
            "Exchange read failed. Verify the market and connection.", file=sys.stderr
        )
    except psycopg.Error:
        print(
            "Account database unavailable. Check setup and migration 005.",
            file=sys.stderr,
        )
    except Exception:
        # CCXT and TOML exceptions may contain credentials or raw response data.
        print(
            "Invalid account configuration or response. See docs/accounts.md.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    sys.exit(main())
