"""Narrow Kraken Spot REST contract. Keep wire decimals and check raw order identity."""

import re
from decimal import Decimal

from .guard import Blocked
from .orders import OrderState, State, check_limit, decimal, reconcile

SYMBOL = "BTC/EUR"


def txid(value):
    # Kraken also accepts numeric user references. Never pass one to CancelOrder.
    if not isinstance(value, str) or not re.fullmatch(
        r"O[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{6}", value
    ):
        raise ValueError("Expected a single Kraken order ID")
    return value


def result(response):
    if response["error"] != [] or not isinstance(response["result"], dict):
        raise ValueError("Unverified Kraken response")
    return response["result"]


def balances(exchange):
    """Compare both balances and holds, never treating a missing asset as zero."""
    market = exchange.market(SYMBOL)
    orders = result(exchange.privatePostOpenOrders())["open"]
    if not isinstance(orders, dict) or orders:
        raise Blocked("Expected no open Kraken orders on the account.")
    data = result(exchange.privatePostBalanceEx())
    snapshot = {}
    for symbol, asset in (("BTC", market["baseId"]), ("EUR", market["quoteId"])):
        row = data[asset]
        if decimal(row.get("credit", 0)) or decimal(row.get("credit_used", 0)):
            raise Blocked("Credit balances not supported.")
        total, held = decimal(row["balance"]), decimal(row.get("hold_trade", 0))
        if held > total:
            raise Blocked("Inconsistent balance or hold.")
        # Canonical strings preserve exact amounts without JSON float conversion.
        snapshot[symbol] = {
            "total": format(total.normalize(), "f"),
            "held": format(held.normalize(), "f"),
        }
    return snapshot


def check(exchange, cfg, order, snapshot=None):
    """Fail closed on absent limits, balance fields or any precision change."""
    market = exchange.market(SYMBOL)
    raw = market["info"]
    if (
        market["spot"] is not True
        or market["active"] is not True
        or market["symbol"] != SYMBOL
        or raw["status"] != "online"
    ):
        raise ValueError("Not an active Kraken spot market")
    price, amount = order["price"], order["amount"]
    if (
        not price
        or not amount
        or price % decimal(raw["tick_size"])
        or decimal(exchange.price_to_precision(SYMBOL, str(price))) != price
        or decimal(exchange.amount_to_precision(SYMBOL, str(amount))) != amount
        or amount < decimal(raw["ordermin"])
        or price * amount < decimal(raw["costmin"])
    ):
        raise ValueError("Outside Kraken precision or minimums")
    if snapshot is None:
        snapshot = balances(exchange)

    def free(asset):
        row = snapshot[asset]
        return decimal(row["total"]) - decimal(row["held"])

    side = order["side"]
    base = free("BTC") if side == "sell" else Decimal(0)
    quote = free("EUR") if side == "buy" else Decimal(0)
    return check_limit(
        market,
        SYMBOL,
        side,
        price,
        amount,
        base,
        quote,
        cfg.fee_buffer,
        cfg.max_order_eur,
        str(order["client_id"]),
    )


def add(exchange, order, *, validate):
    """Use CCXT's signed REST endpoint, not its lossy acknowledgement parser."""
    request = dict(
        pair=exchange.market(SYMBOL)["id"],
        type=order["side"],
        ordertype="limit",
        volume=format(order["amount"], "f"),
        price=format(order["price"], "f"),
        cl_ord_id=str(order["client_id"]),
        timeinforce="GTC",
        oflags="fciq",
        validate="true" if validate else "false",
    )
    data = result(exchange.privatePostAddOrder(request))
    if validate:
        if data.get("txid") or not data["descr"]["order"]:
            raise ValueError("Unexpected validation result")
        return
    ids = data["txid"]
    if not isinstance(ids, list) or len(ids) != 1:
        raise ValueError("Missing or ambiguous order ID")
    return txid(ids[0])


def read(exchange, order, remote):
    """Only a matching order query can advance the last verified state."""
    remote = txid(remote)
    data = result(exchange.privatePostQueryOrders({"txid": remote}))
    if set(data) != {remote}:
        raise ValueError("Unexpected order count")
    row = data[remote]
    terms = row["descr"]
    market = exchange.market(SYMBOL)
    if (
        row["cl_ord_id"] != str(order["client_id"])
        or terms["pair"] not in (market["id"], market["altname"], SYMBOL)
        or terms["ordertype"] != "limit"
        or terms["type"] != order["side"]
        or decimal(terms["price"]) != order["price"]
        or terms["leverage"] != "none"
    ):
        raise ValueError("Order terms changed")
    old = OrderState(
        str(order["client_id"]),
        order["amount"],
        order["remote_id"],
        order["filled"],
        State(order["verified_state"]),
    )
    state = reconcile(
        old,
        dict(
            id=remote,
            clientOrderId=row["cl_ord_id"],
            status=row["status"],
            amount=row["vol"],
            filled=row["vol_exec"],
        ),
    )
    if state.state == State.UNKNOWN:
        raise ValueError("Inconsistent fill or status")
    return state
