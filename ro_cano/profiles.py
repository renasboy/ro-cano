"""Independent, immutable paper settings on a shared one-minute market feed."""

import re
from dataclasses import asdict, dataclass, replace
from math import isfinite

from .engine import minimum_lookback
from .paper import OrderSizing, PaperPolicy
from .risk import RiskPolicy

SIZING_FIELDS = frozenset(OrderSizing.__dataclass_fields__)
FIELDS = SIZING_FIELDS | {
    "capital",
    "lookback",
    "fee",
    "slippage_bps",
    "minimum_order_value",
    "minimum_value",
    "max_drawdown_pct",
    "max_daily_loss_pct",
    "max_buy_percentage",
    "max_buy_value",
}


@dataclass(frozen=True)
class Profile:
    capital: float
    lookback: int
    policy: PaperPolicy
    risk: RiskPolicy
    sizing: OrderSizing = OrderSizing()

    @classmethod
    def from_settings(cls, settings, retention):
        if any(
            type(v) not in (float, int) or not isfinite(v) for v in settings.values()
        ):
            raise ValueError("Paper settings must be finite numbers")
        n, capital = settings["lookback"], settings["capital"]
        if (
            type(n) is not int
            or not 180 <= n <= 43200
            or retention < max(8, n / 1440 + 1)
            or capital <= 0
            or settings["minimum_value"] <= 0
        ):
            raise ValueError("Invalid capital, lookback, minimum value or retention")
        return cls(
            capital,
            n,
            PaperPolicy(
                settings["fee"],
                settings.get("slippage_bps", 5),
                settings.get("minimum_order_value", 5),
            ),
            RiskPolicy(
                settings["minimum_value"],
                settings.get("max_drawdown_pct", 30),
                settings.get("max_daily_loss_pct", 5),
                settings.get("max_buy_percentage", 100),
                settings.get("max_buy_value"),
            ),
            OrderSizing(**{k: settings[k] for k in SIZING_FIELDS if k in settings}),
        )

    def stored(self):
        return asdict(self)

    @classmethod
    def restore(cls, saved):
        return cls(
            saved["capital"],
            saved["lookback"],
            PaperPolicy(**saved["policy"]),
            RiskPolicy(**saved["risk"]),
            OrderSizing(**saved.get("sizing", {})),
        )


def with_minimum(name, profile, retention, *, explicit=False):
    minimum = minimum_lookback(name)
    if profile.lookback >= minimum:
        return profile
    if explicit:
        raise ValueError(
            f"{name} requires at least {minimum} closed minutes; increase or omit lookback"
        )
    if retention < max(8, minimum / 1440 + 1):
        raise ValueError(
            f"Insufficient retention for {name} lookback of {minimum} minutes"
        )
    return replace(profile, lookback=minimum)


def profiles(cfg, document):
    """Only per-wallet settings may be overridden, never the source or credentials."""
    defaults = {k: v for k, v in cfg.items() if k in FIELDS}
    base = Profile.from_settings(defaults, cfg["retention_days"])
    if document is None:
        return base, {}
    if set(document) != {"runners"} or not isinstance(document["runners"], dict):
        raise ValueError("Expected [runners.NAME] sections")
    runners = document["runners"]
    if not 1 <= len(runners) <= 10:
        raise ValueError("Select 1–10 paper strategies")
    result = {}
    for name, overrides in runners.items():
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name) or not isinstance(
            overrides, dict
        ):
            raise ValueError("Expected a Python strategy name and a settings table")
        if overrides.keys() - FIELDS:
            raise ValueError(f"Unknown or shared settings in runners.{name}")
        profile = Profile.from_settings(defaults | overrides, cfg["retention_days"])
        result[name] = with_minimum(
            name, profile, cfg["retention_days"], explicit="lookback" in overrides
        )
    return base, result
