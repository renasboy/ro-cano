"""Common paper risk limits; all amounts are in the quote currency."""

from dataclasses import dataclass
from math import isfinite


@dataclass
class RiskState:
    peak: float = 0.0
    day: int = -1
    day_start: float = 0.0
    last_equity: float = 0.0
    last_t: int = 0


@dataclass(frozen=True)
class RiskPolicy:
    minimum_value: float = 0
    max_drawdown_pct: float = 100
    max_daily_loss_pct: float = 100
    max_buy_percentage: float = 100
    max_buy_value: float | None = None

    def __post_init__(self):
        if not (
            0 <= self.minimum_value < float("inf")
            and 0 < self.max_drawdown_pct <= 100
            and 0 < self.max_daily_loss_pct <= 100
            and 0 < self.max_buy_percentage <= 100
            and (self.max_buy_value is None or 0 < self.max_buy_value < float("inf"))
        ):
            raise ValueError("Invalid risk configuration")

    def mark(self, state, equity, t):
        if not isfinite(equity) or equity < 0 or t < state.last_t:
            raise ValueError("Invalid or out-of-order equity mark")
        day = t // 86400
        if state.day != day:
            state.day_start = state.last_equity if state.day >= 0 else equity
            state.day = day
        state.peak = max(state.peak, equity)
        state.last_equity, state.last_t = equity, t
        if equity < self.minimum_value:
            return "capital_exhausted"
        if (
            state.peak
            and (state.peak - equity) * 100 >= state.peak * self.max_drawdown_pct
        ):
            return "drawdown_limit"
        if (
            state.day_start
            and (state.day_start - equity) * 100
            >= state.day_start * self.max_daily_loss_pct
        ):
            return "daily_loss_limit"
        return None

    def reject_buy(self, decision, wallet, fee):
        if decision.side != "buy":
            return None
        if decision.pct > self.max_buy_percentage:
            return "buy_percentage_limit"
        notional = wallet.cash * decision.pct / 100 / (1 + fee)
        if self.max_buy_value is not None and notional > self.max_buy_value:
            return "buy_value_limit"
        return None


def liquidation_value(wallet, mark, paper):
    return wallet.cash + wallet.units * paper.adjusted_price(mark, "sell") * (
        1 - paper.fee
    )
