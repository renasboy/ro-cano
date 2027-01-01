"""Common fill policy for the paper executor and historical simulation."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Fill:
    side: str
    price: float
    amount: float
    notional: float
    fee: float
    realized: float


@dataclass(frozen=True)
class OrderSizing:
    """Defaults for omitted order sizes, not risk limits or overrides."""

    default_buy_percentage: float = 50
    default_sell_percentage: float = 100
    entry_group_sell_percentage: float = 50

    def __post_init__(self):
        for name, value in vars(self).items():
            if type(value) not in (int, float) or not 0 < value <= 100:
                raise ValueError(f"{name} must be greater than 0 and at most 100")


@dataclass(frozen=True)
class PaperPolicy:
    fee: float
    slippage_bps: float = 0
    minimum_order_value: float = 0

    def __post_init__(self):
        if not (
            0 <= self.fee < 1
            and 0 <= self.slippage_bps < 10000
            and 0 <= self.minimum_order_value < float("inf")
        ):
            raise ValueError("Invalid paper execution policy")

    def adjusted_price(self, price, side):
        if not isfinite(price) or price <= 0 or side not in ("buy", "sell"):
            raise ValueError("Invalid execution price or side")
        return price * (1 + self.slippage_bps / 10000 * (1 if side == "buy" else -1))

    def execute(self, wallet, decision, price, *, opened_at=None):
        decision.validate()
        if decision.side == "hold":
            return None
        side = decision.side
        price = self.adjusted_price(price, side)
        fraction = decision.pct / 100
        if side == "buy":
            notional = wallet.cash * fraction / (1 + self.fee)
            amount = notional / price
            realized = 0.0
        else:
            amount = wallet.units * fraction
            notional = amount * price
            realized = notional * (1 - self.fee) - wallet.cost * fraction
        if notional <= 0 or notional < self.minimum_order_value:
            return None
        if not wallet.fill(decision, price, self.fee):
            return None
        wallet.last_fill_t = opened_at
        fill = Fill(side, price, amount, notional, notional * self.fee, realized)
        wallet.fees_paid += fill.fee
        wallet.realized_profit += realized
        return fill
