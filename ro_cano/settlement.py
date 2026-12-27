"""Verify a complete simulated order report before posting any new fills."""

from dataclasses import dataclass
from decimal import Decimal

from .orders import OrderState, State, decimal, reconcile


@dataclass(frozen=True)
class Trade:
    amount: Decimal
    price: Decimal
    fee: Decimal


def verify(order, booked, report):
    """Return a verified state and only new fills, or reject the whole report.

    The simulator uses a fixed quote-currency fee rate. Never infer trade
    details from a cumulative quantity or trust a changed trade identifier.
    """
    prior = OrderState(
        str(order["client_id"]),
        order["amount"],
        order["remote_id"],
        sum((trade.amount for trade in booked.values()), Decimal(0)),
        State(order["verified_state"]),
    )
    state = reconcile(prior, report)
    if state.state == State.UNKNOWN or (
        report.get("symbol") != order["symbol"]
        or report.get("side") != order["side"]
        or report.get("type") != "limit"
        or decimal(report["price"]) != order["price"]
        or report.get("clientOrderId") != prior.client_id
        or not isinstance(report["id"], str)
        or not isinstance(report["trades"], list)
    ):
        raise ValueError("Inconsistent report")
    trades = {}
    for item in report["trades"]:
        key = item["id"]
        if not isinstance(key, str) or not key or item["order"] != state.remote_id:
            raise ValueError("Invalid trade identity")
        trade = Trade(*(decimal(item[k]) for k in ("amount", "price", "fee")))
        if (
            not trade.amount
            or not trade.price
            or (order["side"] == "buy" and trade.price > order["price"])
            or (order["side"] == "sell" and trade.price < order["price"])
            or item["currency"] != order["symbol"].split("/")[1]
            or trade.fee != trade.price * trade.amount * order["rate"]
            or (key in trades and trade != trades[key])
        ):
            raise ValueError("Invalid or contradictory fill")
        trades[key] = trade
    if (
        any(trades.get(k) != trade for k, trade in booked.items())
        or sum(t.amount for t in trades.values()) != state.filled
    ):
        raise ValueError("Unverified cumulative fills")
    return state, {k: v for k, v in trades.items() if k not in booked}
