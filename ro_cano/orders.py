"""Spot-order planning and reconciliation contracts.

No create_order, cancel_order or private client calls are made here.
The live executor must persist a client ID and reserve balances before submission.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum


def decimal(value):
    try:
        d = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid exchange decimal") from exc
    if not d.is_finite() or d < 0:
        raise ValueError("Non-finite or negative exchange value")
    return d


@dataclass(frozen=True)
class LimitOrder:
    client_id: str
    symbol: str
    side: str
    amount: Decimal
    price: Decimal
    notional: Decimal
    quote_reservation: Decimal
    base_reservation: Decimal


def plan_limit(
    exchange,
    symbol,
    side,
    percentage,
    price,
    base_free,
    quote_free,
    fee,
    max_order_value,
    client_id,
):
    """Use loaded CCXT metadata/precision methods; limit only, quote fee reserve.

    No remote calls; reject unverified, inactive or non-spot markets. The
    eventual executor must enforce the same limits with freshly reconciled balances.
    """
    if side not in ("buy", "sell") or not client_id or not isinstance(client_id, str):
        raise ValueError("Invalid order side or client ID")
    market = exchange.market(symbol)
    if market.get("spot") is not True or market.get("active") is not True:
        raise ValueError("Only verified active spot markets are supported")
    pct, p, base, quote, rate, cap = map(
        decimal, (percentage, price, base_free, quote_free, fee, max_order_value)
    )
    if not 0 < pct <= 100 or not 0 < p or not 0 <= rate < 1 or not 0 < cap:
        raise ValueError("Invalid price, percentage, fee or cap")
    rounded_price = decimal(exchange.price_to_precision(symbol, str(p)))
    if rounded_price != p:
        raise ValueError("Choose an exchange-valid limit price explicitly")
    if side == "buy":
        desired = min(quote * pct / 100 / (1 + rate), cap) / p
    else:
        desired = min(base * pct / 100, cap / p)
    amount = decimal(exchange.amount_to_precision(symbol, str(desired)))
    if not 0 < amount <= desired:
        raise ValueError("Rounded amount is zero or exceeds allowance")
    return check_limit(
        market, symbol, side, p, amount, base, quote, rate, cap, client_id
    )


def check_limit(market, symbol, side, p, amount, base, quote, rate, cap, client_id):
    """Check exact, precision-validated terms without resizing an approved order."""
    if side not in ("buy", "sell") or not 0 < p or not 0 < amount or not 0 <= rate < 1:
        raise ValueError("Invalid order terms")
    notional = p * amount
    for field, value in (("price", p), ("amount", amount), ("cost", notional)):
        limits = market.get("limits", {}).get(field) or {}
        for op, key in ((lambda x, y: x < y, "min"), (lambda x, y: x > y, "max")):
            if limits.get(key) is not None and op(value, decimal(limits[key])):
                raise ValueError(f"{field} violates exchange {key}")
    if (
        notional > cap
        or (side == "buy" and notional * (1 + rate) > quote)
        or (side == "sell" and amount > base)
    ):
        raise ValueError("Order exceeds limits or available balance")
    return LimitOrder(
        client_id,
        symbol,
        side,
        amount,
        p,
        notional,
        notional * (1 + rate) if side == "buy" else Decimal(0),
        amount if side == "sell" else Decimal(0),
    )


class State(StrEnum):
    PENDING = "pending"
    OPEN = "open"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class OrderState:
    client_id: str | None
    amount: Decimal
    remote_id: str | None = None
    filled: Decimal = Decimal(0)
    state: State = State.PENDING

    @property
    def unresolved(self):
        return self.state in (State.PENDING, State.OPEN, State.PARTIAL, State.UNKNOWN)


def reconcile(previous, response):
    """Normalize a verified CCXT order read. Uncertain responses block retry.

    A cancelled order can contain fills. Unknown or contradictory reports require
    reconciliation and must never be treated as permission to submit again.
    """
    from dataclasses import replace

    unknown = replace(previous, state=State.UNKNOWN)
    try:
        if not isinstance(response, dict) or not response.get("id"):
            return unknown
        remote_id = str(response["id"])
        client_id = response.get("clientOrderId")
        if (
            (previous.remote_id and remote_id != previous.remote_id)
            or (client_id is not None and client_id != previous.client_id)
            or (not previous.remote_id and client_id != previous.client_id)
        ):
            return unknown
        if decimal(response["amount"]) != previous.amount:
            return unknown
        filled = decimal(response["filled"])
        if not previous.filled <= filled <= previous.amount:
            return unknown
        status = response["status"]
        if status == "open" and filled < previous.amount:
            state = State.PARTIAL if filled else State.OPEN
        elif status == "closed" and filled == previous.amount:
            state = State.FILLED
        elif (
            status in ("canceled", "cancelled", "expired") and filled < previous.amount
        ):
            state = State.CANCELLED
        elif status == "rejected" and not filled:
            state = State.REJECTED
        else:
            return unknown
        if not previous.unresolved and (
            state != previous.state or filled != previous.filled
        ):
            return unknown
        return replace(previous, remote_id=remote_id, filled=filled, state=state)
    except (ValueError, TypeError, KeyError, ArithmeticError):
        return unknown
