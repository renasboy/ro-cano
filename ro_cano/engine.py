"""One causal decision per closed minute. All money is simulated."""

import ast
import runpy
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property, lru_cache
from math import isfinite, sin
from pathlib import Path
from statistics import fmean, pstdev
from types import SimpleNamespace

from .indicators import Market
from .paper import OrderSizing, PaperPolicy
from .risk import RiskPolicy, RiskState, liquidation_value


@dataclass(frozen=True)
class Candle:
    t: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def demo(t):
    def value(x):
        return 80000 + 1400 * sin(x / 540) + 600 * sin(x / 213) + 3000 * sin(x / 6000)

    a, b = value(t - 60), value(t)
    return Candle(t, a, max(a, b) + 5, min(a, b) - 5, b, 1.0)


def minimum_lookback(name):
    """Read the optional declaration without executing strategy code in the listener."""
    if not name.isidentifier():
        raise ValueError("Invalid strategy name")
    path = Path(f"algo/{name}.py").resolve()
    if not path.is_file():
        return 180  # load() still requires a module before running the strategy.
    # Same-length edits can share a timestamp on a container mount. Parse
    # precisely the bytes used as the cache key, not a second file read.
    return _declared_minimum(path, path.read_bytes())


@lru_cache(maxsize=10)  # At most ten configured runners.
def _declared_minimum(path, source):
    tree = ast.parse(source, filename=str(path))
    minimum = None
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(t, ast.Name) and t.id == "MIN_LOOKBACK" for t in targets):
            continue
        if (
            minimum is not None
            or not isinstance(node.value, ast.Constant)
            or type(node.value.value) is not int
            or not 180 <= node.value.value <= 43200
        ):
            raise ValueError(
                f"{path.name}: declare MIN_LOOKBACK once as an integer from 180 to 43200"
            )
        minimum = node.value.value
    return minimum or 180


@lru_cache(maxsize=4)
def _strategy_code(path, source):
    """Start an evidence record at each condition, without evaluating it twice."""
    tree = ast.parse(source, filename=str(path))
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name != "decide":
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.If):
                begin = ast.copy_location(
                    ast.Call(
                        func=ast.Attribute(
                            ast.Name("bot", ast.Load()), "_begin_rule", ast.Load()
                        ),
                        args=[],
                        keywords=[],
                    ),
                    node.test,
                )
                node.test = ast.copy_location(
                    ast.BoolOp(ast.And(), [begin, node.test]), node.test
                )
    return compile(
        ast.fix_missing_locations(tree), str(path), "exec", dont_inherit=True
    )


def load(name):
    if not name.isidentifier() or Path("algo/API_VERSION").read_text().strip() != "1":
        raise ValueError(
            "Invalid strategy or API version / Strategia o versione API non valida"
        )
    path = Path(f"algo/{name}.py")
    source = path.read_bytes()
    if b"bot.market" in source:
        namespace = {"__file__": str(path), "__name__": "<run_path>"}
        exec(_strategy_code(path, source), namespace)
    else:
        namespace = runpy.run_path(str(path))
    fn = namespace["decide"]
    if not callable(fn):
        raise TypeError("decide")
    return fn


class InsufficientHistory(ValueError):
    """Only this error requests more bars. Never retry arbitrary strategy errors."""

    def __init__(self, required, available):
        self.required = required
        self.available = available
        super().__init__(
            f"Insufficient history: need {required} closed candles, have {available}"
        )


def ema(values, n):
    if n < 1:
        raise ValueError("Expected a positive period")
    if n > len(values):
        raise InsufficientHistory(n, len(values))
    out = [fmean(values[:n])]
    for x in values[n:]:
        out.append(out[-1] + (x - out[-1]) * 2 / (n + 1))
    return out


@dataclass(frozen=True)
class Decision:
    side: str
    pct: float = 0
    reason: str = ""

    def validate(self):
        if self.side not in ("buy", "sell", "hold") or not isinstance(self.reason, str):
            raise ValueError("Invalid decision / Decisione non valida")
        if not (self.pct == 0 if self.side == "hold" else 0 < self.pct <= 100):
            raise ValueError("Invalid percentage / Percentuale non valida")
        return self


@dataclass
class Wallet:
    cash: float = 1000.0
    units: float = 0.0
    cost: float = 0.0
    last_action: str = "hold"
    last_trade_price: float = 0.0
    fees_paid: float = 0.0
    realized_profit: float = 0.0
    last_fill_t: int | None = None
    cycle_number: int = 0
    cycle_open: bool = False

    def fill(self, d, price, fee):
        d.validate()
        if not 0 <= fee < 1 or not isfinite(price) or price <= 0:
            raise ValueError("price/fee")
        fraction = d.pct / 100
        if d.side == "buy" and self.cash > 0:
            gross = self.cash * fraction
            self.units += gross / (price * (1 + fee))
            self.cash -= gross
            self.cost += gross
        elif d.side == "sell" and self.units > 0:
            self.cash += self.units * fraction * price * (1 - fee)
            self.units *= 1 - fraction
            self.cost *= 1 - fraction
        else:
            return False
        self.last_action = d.side
        self.last_trade_price = price
        return True


class Window(Sequence):
    """Read-only O(1) window over a stored time series."""

    def __init__(self, base, start, stop, close=False):
        self.base, self.start, self.stop, self.close = base, start, stop, close

    def __len__(self):
        return self.stop - self.start

    def __getitem__(self, index):
        if isinstance(index, slice):
            start, stop, step = index.indices(len(self))
            # Clamp before translating to the backing series. A replay window
            # must never cross its right edge, even for an oversized slice.
            if step == 1 and isinstance(self.base, (list, tuple, Window)):
                values = self.base[self.start + start : self.start + stop]
                if self.close:
                    return [bar.close for bar in values]
                return values if isinstance(values, list) else list(values)
            return [self[i] for i in range(start, stop, step)]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        b = self.base[self.start + index]
        return b.close if self.close else b


class Bot:
    def __init__(self, bars, wallet, fee, slippage_bps=0, *, sizing=OrderSizing()):
        self.sizing = sizing
        self.bars = bars
        self.p = p = Window(bars, 0, len(bars), close=True)
        self.price = p[-1]
        self.seconds_since_last_fill = (
            bars[-1].t - wallet.last_fill_t if wallet.last_fill_t is not None else 0
        )
        self._cycle_number = wallet.cycle_number
        self._cycle_open = wallet.cycle_open
        self._cycle_requested = False
        self.last_action = wallet.last_action
        self.last_trade_price = wallet.last_trade_price
        self.fee = fee
        self.slippage_bps = slippage_bps
        sale_factor = (1 - fee) * (1 - slippage_bps / 10000)
        self.fees_paid = wallet.fees_paid
        self.realized_profit = wallet.realized_profit
        self.profit_percentage = (
            (self.price * sale_factor / (wallet.cost / wallet.units) - 1) * 100
            if wallet.units
            else 0
        )
        self.unrealized_profit = wallet.units * self.price * sale_factor - wallet.cost
        self.balance = SimpleNamespace(
            base=wallet.units,
            quote=wallet.cash,
            total_value=wallet.cash + wallet.units * self.price,
        )
        self.has_position = wallet.units > 0
        self.break_even_price = (
            wallet.cost / wallet.units / sale_factor if wallet.units else 0
        )
        self.rsi = self.get_rsi()

    @cached_property
    def _macd(self):
        return self._macd_at(0)

    def _macd_at(self, minutes_ago):
        # Keep the original 180-close seed for each decision. A running EMA
        # would give different results when the left edge of the window moves.
        s = self._closed_window(180, minutes_ago)
        m = [a - b for a, b in zip(ema(s, 12)[14:], ema(s, 26))]
        signal = ema(m, 9)
        h = m[-1] - signal[-1]
        prev = m[-2] - signal[-2]
        trend = (
            "breakup"
            if prev <= 0 < h
            else "breakdown"
            if prev >= 0 > h
            else "up"
            if h > 0
            else "down"
        )
        return SimpleNamespace(value=m[-1], signal=signal[-1], histogram=h, trend=trend)

    @property
    def macd(self):
        return self._macd.value

    @property
    def macd_signal(self):
        return self._macd.signal

    @property
    def macd_histogram(self):
        return self._macd.histogram

    def macd_at(self, minutes_ago=0):
        """MACD line, signal, histogram and trend at a closed minute."""
        return self._macd_at(minutes_ago)

    def macd_histogram_at(self, minutes_ago=0):
        """EMA(12) minus EMA(26), less the EMA(9) of that difference."""
        if minutes_ago == 0 and type(minutes_ago) is int:
            return self.macd_histogram
        return self._macd_at(minutes_ago).histogram

    @property
    def macd_trend(self):
        return self._macd.trend

    def average_true_range(self, n=14, *, minutes_ago=0):
        """Simple mean of n true ranges, including gaps from the previous close."""
        bars = self._closed_window(n, minutes_ago, candles=True, previous=True)
        return fmean(
            max(b.high - b.low, abs(b.high - a.close), abs(b.low - a.close))
            for a, b in zip(bars, bars[1:])
        )

    @cached_property
    def atr(self):
        return self.average_true_range()

    def bollinger_bands(self, n=20, deviations=2, *, minutes_ago=0):
        """Closing-price bands around the SMA, in population standard deviations."""
        if (
            type(deviations) not in (int, float)
            or not isfinite(deviations)
            or deviations <= 0
        ):
            raise ValueError("Expected a positive number of standard deviations")
        prices = self._closed_window(n, minutes_ago)
        mean = fmean(prices)
        width = deviations * pstdev(prices)
        return SimpleNamespace(upper=mean + width, middle=mean, lower=mean - width)

    @cached_property
    def bollinger(self):
        return self.bollinger_bands()

    def window(self, n):
        if not 1 <= n:
            raise ValueError("Expected a positive period")
        if n > len(self.p):
            raise InsufficientHistory(n, len(self.p))
        return self.p[-n:]

    def get_rsi(self, n=14, *, minutes_ago=0):
        s = self._closed_window(n, minutes_ago, previous=True)
        changes = [b - a for a, b in zip(s, s[1:])]
        total = sum(map(abs, changes))
        return 100 * sum(max(0, x) for x in changes) / total if total else 50

    def wilder_rsi(self, n=14):
        """Wilder smoothing, seeded at the beginning of the available history."""
        if not isinstance(n, int) or n < 1:
            raise ValueError("Expected a positive period")
        if n >= len(self.p):
            raise InsufficientHistory(n + 1, len(self.p))
        changes = [b - a for a, b in zip(self.p, self.p[1:])]
        gain = fmean(max(v, 0) for v in changes[:n])
        loss = fmean(max(-v, 0) for v in changes[:n])
        for v in changes[n:]:
            gain = (gain * (n - 1) + max(v, 0)) / n
            loss = (loss * (n - 1) + max(-v, 0)) / n
        return 100 * gain / (gain + loss) if gain + loss else 50

    def highest(self, minutes=0, hours=0, days=0):
        return max(self.window(minutes + 60 * hours + 1440 * days))

    def lowest(self, minutes=0, hours=0, days=0):
        return min(self.window(minutes + 60 * hours + 1440 * days))

    def average(self, minutes=0, hours=0, days=0):
        return fmean(self.window(minutes + 60 * hours + 1440 * days))

    def change_percentage(self, minutes=0, hours=0, days=0):
        return (self.price / self.price_ago(minutes, hours, days) - 1) * 100

    @property
    def volume(self):
        """Base units traded in the latest closed candle."""
        return self.bars[-1].volume

    def volume_ago(self, minutes_ago):
        return self._closed_window(1, minutes_ago, candles=True)[0].volume

    def average_volume(self, n=20, *, minutes_ago=0):
        bars = self._closed_window(n, minutes_ago, candles=True)
        return fmean(bar.volume for bar in bars)

    def relative_volume(self, n=20, *, minutes_ago=0):
        """Selected candle's volume divided by the mean of the preceding n candles."""
        bars = self._closed_window(n, minutes_ago, candles=True, previous=True)
        baseline = fmean(b.volume for b in bars[:-1])
        if baseline <= 0:
            raise ValueError(
                "Relative volume unavailable: previous average volume is zero"
            )
        return bars[-1].volume / baseline

    def mfi(self, n=14, *, minutes_ago=0):
        """Money Flow Index. Equal typical prices count toward neither direction."""
        bars = self._closed_window(n, minutes_ago, candles=True, previous=True)
        positive = negative = 0.0
        previous = (bars[0].high + bars[0].low + bars[0].close) / 3
        for bar in bars[1:]:
            typical = (bar.high + bar.low + bar.close) / 3
            if typical > previous:
                positive += typical * bar.volume
            elif typical < previous:
                negative += typical * bar.volume
            previous = typical
        total = positive + negative
        return 100 * positive / total if total else 50.0

    def vwap(self, n=60, *, minutes_ago=0):
        bars = self._closed_window(n, minutes_ago, candles=True)
        volume = sum(b.volume for b in bars)
        if volume <= 0:
            raise ValueError("Volume unavailable / Volume non disponibile")
        return sum((b.high + b.low + b.close) / 3 * b.volume for b in bars) / volume

    def obv(self, n=60, *, minutes_ago=0):
        bars = self._closed_window(n, minutes_ago, candles=True, previous=True)
        return sum(
            b.volume * ((b.close > a.close) - (b.close < a.close))
            for a, b in zip(bars, bars[1:])
        )

    @property
    def month(self):
        return self.stats(43200)

    def _closed_window(self, n, minutes_ago, *, candles=False, previous=False):
        if (
            type(n) is not int
            or type(minutes_ago) is not int
            or n < 1
            or minutes_ago < 0
        ):
            raise ValueError(
                "Expected a positive period and a nonnegative minute offset"
            )
        # A change or true range needs the close immediately before the period.
        if previous:
            n += 1
        end = len(self.p) - minutes_ago
        if end < n:
            raise InsufficientHistory(n + minutes_ago, len(self.p))
        series = self.bars if candles else self.p
        return series[end - n : end]

    @staticmethod
    def percent_change(value, reference):
        """Signed percentage difference. An absent fill has a zero reference."""
        return (value / reference - 1) * 100 if reference else 0

    def sma(self, n, *, minutes_ago=0):
        """Mean of n closes ending minutes_ago closed minutes before now."""
        return fmean(self._closed_window(n, minutes_ago))

    def ema(self, n, *, minutes_ago=0):
        """Use the same initial SMA seed for current and earlier EMA values."""
        self._closed_window(n, minutes_ago)
        prices = self.p[: len(self.p) - minutes_ago] if minutes_ago else self.p
        return ema(prices, n)[-1]

    def wma(self, n, *, minutes_ago=0):
        prices = self._closed_window(n, minutes_ago)
        return sum(i * x for i, x in enumerate(prices, 1)) * 2 / (n * (n + 1))

    def sma_crossed_above(self, fast, slow, *, minutes_ago=0):
        """Was at or below on the preceding close, strictly above on this close."""
        first = self.sma(fast, minutes_ago=minutes_ago)
        second = self.sma(slow, minutes_ago=minutes_ago)
        prev_first = self.sma(fast, minutes_ago=minutes_ago + 1)
        prev_second = self.sma(slow, minutes_ago=minutes_ago + 1)
        return prev_first <= prev_second and first > second

    def sma_crossed_below(self, fast, slow, *, minutes_ago=0):
        return self.sma_crossed_above(slow, fast, minutes_ago=minutes_ago)

    def highest_high(self, n=20, *, minutes_ago=0):
        return max(
            bar.high for bar in self._closed_window(n, minutes_ago, candles=True)
        )

    def lowest_low(self, n=20, *, minutes_ago=0):
        return min(bar.low for bar in self._closed_window(n, minutes_ago, candles=True))

    def donchian(self, n=20, *, minutes_ago=0):
        """Channel including the selected candle. Use minutes_ago=1 for the prior range."""
        bars = self._closed_window(n, minutes_ago, candles=True)
        upper = max(bar.high for bar in bars)
        lower = min(bar.low for bar in bars)
        return SimpleNamespace(upper=upper, middle=(upper + lower) / 2, lower=lower)

    def stochastic_k(self, n=14, *, minutes_ago=0):
        """Unsmoothed %K: position of the close in the high/low range, from 0 to 100."""
        channel = self.donchian(n, minutes_ago=minutes_ago)
        width = channel.upper - channel.lower
        if not width:
            return 50.0
        return 100 * (self.price_ago(minutes_ago) - channel.lower) / width

    def williams_r(self, n=14, *, minutes_ago=0):
        """Williams %R, from -100 to 0, on the same range as stochastic %K."""
        return self.stochastic_k(n, minutes_ago=minutes_ago) - 100

    def cci(self, n=20, *, minutes_ago=0):
        """Commodity Channel Index from typical prices and mean absolute deviation."""
        bars = self._closed_window(n, minutes_ago, candles=True)
        prices = [(b.high + b.low + b.close) / 3 for b in bars]
        mean = fmean(prices)
        deviation = fmean(abs(price - mean) for price in prices)
        return (prices[-1] - mean) / (0.015 * deviation) if deviation else 0.0

    def price_ago(self, minutes=0, hours=0, days=0):
        return self.window(minutes + 60 * hours + 1440 * days + 1)[0]

    def roc(self, n, *, minutes_ago=0):
        prices = self._closed_window(n, minutes_ago, previous=True)
        return (prices[-1] / prices[0] - 1) * 100

    def momentum(self, n, *, minutes_ago=0):
        prices = self._closed_window(n, minutes_ago, previous=True)
        return prices[-1] - prices[0]

    def is_rising(self, minutes):
        return self.momentum(minutes) > 0

    def is_falling(self, minutes):
        return self.momentum(minutes) < 0

    def stats(self, n):
        p = self.window(n)
        return SimpleNamespace(min=min(p), mean=fmean(p), max=max(p))

    @property
    def hour(self):
        return self.stats(60)

    @property
    def day(self):
        return self.stats(1440)

    @property
    def week(self):
        return self.stats(10080)

    def trading_cycle(self, gate_open, **gate_percentages):
        """Start at one on reopening; keep the phase while closed.

        A sell signal advances the phase, even if execution is rejected.
        Call once per decision. Nothing is committed until validation succeeds.
        """
        if self._cycle_requested or type(gate_open) is not bool:
            raise ValueError("Call trading_cycle once with a boolean")
        self._cycle_requested = True
        self._gate_percentages = gate_percentages
        if gate_open and not self._cycle_open:
            self._cycle_number = 1
        self._cycle_open = gate_open
        return self._cycle_number

    @cached_property
    def market(self):
        """Named values defined by this strategy for the current minute."""
        return Market()

    def decision_context(self):
        """Snapshot the inputs to this decision, not the wallet after settlement."""
        result = {
            "last_action": self.last_action,
            "has_position": self.has_position,
        }
        if self.last_action in ("buy", "sell"):
            result["seconds_since_last_fill"] = self.seconds_since_last_fill
        if self._cycle_requested:
            result["cycle"] = self._cycle_number
            result["gate_open"] = self._cycle_open
            result["gate_percentages"] = {
                name: value
                for name, value in self._gate_percentages.items()
                if type(value) in (float, int) and -float("inf") < value < float("inf")
            }
        return result

    def _begin_rule(self):
        if "market" in self.__dict__:
            self.market.reset()
        return True

    def _reason(self, reason, side):
        if (
            not self._cycle_requested
            or "market" not in self.__dict__
            or not isinstance(reason, str)
        ):
            return reason
        rule, sep, note = reason.partition(" | ")
        if not sep:
            return reason
        context = [
            f"age={self.seconds_since_last_fill}s",
            f"close={self.price:.8g}",
            f"fill={self.last_trade_price:.8g}",
        ]
        context.extend(
            f"{key}={value:.6f}%" for key, value in self._gate_percentages.items()
        )
        context.append(self.market.evidence())
        result = f"{rule} | cycle {self._cycle_number} | {note} | " + ", ".join(context)
        if side == "hold":
            return result + " | entry blocked: conflicting side"
        if side == "sell" and self.last_action != "buy":
            return result + " | sell in entry group"
        return result

    def buy(self, percentage=None, reason=""):
        if percentage is None:
            percentage = self.sizing.default_buy_percentage
        return Decision("buy", percentage, self._reason(reason, "buy"))

    def sell(self, percentage=None, reason="", *, overrides=None):
        if percentage is None:
            percentage = self.sizing.default_sell_percentage
        reason = self._reason(reason, "sell")
        if overrides is not None and overrides.side == "sell":
            reason += " | overrides " + overrides.reason.partition(" | ")[0]
        return Decision("sell", percentage, reason)

    def hold(self, reason=""):
        return Decision("hold", 0, self._reason(reason, "hold"))


def decide(fn, bars, wallet, fee, slippage_bps=0, *, sizing=OrderSizing()):
    bot = Bot(bars, wallet, fee, slippage_bps, sizing=sizing)
    result = fn(bot)
    if result is None:
        result = bot.hold()
    if not isinstance(result, Decision):
        raise TypeError("Return bot.buy(), bot.sell() or bot.hold()")
    result.validate()
    if bot._cycle_requested:
        wallet.cycle_open = bot._cycle_open
        wallet.cycle_number = bot._cycle_number + (result.side == "sell")
    return result, bot


def replay(
    fn,
    bars,
    capital,
    fee,
    lookback=180,
    *,
    slippage_bps=0,
    minimum_order_value=0,
    minimum_value=0,
    risk_policy=None,
    sizing=OrderSizing(),
):
    """Replay closed bars; decisions use data through the previous close."""
    if not isinstance(lookback, int) or lookback < 180:
        raise ValueError("Lookback must be at least 180 minutes")
    if not isfinite(capital) or capital <= 0 or not 0 <= minimum_value < float("inf"):
        raise ValueError("Invalid capital or minimum portfolio value")
    if len(bars) <= lookback:
        raise InsufficientHistory(lookback + 1, len(bars))
    if any(b.t - a.t != 60 for a, b in zip(bars, bars[1:])):
        raise ValueError("History gap / Dati mancanti")
    policy = PaperPolicy(fee, slippage_bps, minimum_order_value)
    w = Wallet(capital)
    risk = risk_policy or RiskPolicy(minimum_value)
    rs = RiskState()
    pause_reason = None
    rejected = 0
    count = buys = sells = wins = losses = 0
    gross_profit = gross_loss = 0.0
    peak = capital
    drawdown = 0
    exposure = 0
    paused = False
    for i in range(lookback, len(bars)):
        if not paused:
            d, _ = decide(
                fn, Window(bars, i - lookback, i), w, fee, slippage_bps, sizing=sizing
            )
            pause_reason = risk.mark(
                rs, liquidation_value(w, bars[i].open, policy), bars[i - 1].t
            )
            reason = pause_reason or risk.reject_buy(d, w, fee)
            fill = (
                None
                if reason
                else policy.execute(w, d, bars[i].open, opened_at=bars[i - 1].t)
            )
            rejected += d.side != "hold" and fill is None
            if fill:
                count += 1
                if fill.side == "buy":
                    buys += 1
                else:
                    sells += 1
                    wins += fill.realized > 0
                    losses += fill.realized < 0
                    gross_profit += max(fill.realized, 0)
                    gross_loss += max(-fill.realized, 0)
        equity = w.cash + w.units * bars[i].close
        if not paused:
            close_reason = risk.mark(
                rs, liquidation_value(w, bars[i].close, policy), bars[i].t
            )
            pause_reason = pause_reason or close_reason
            paused = bool(pause_reason)
        exposure += w.units > 0
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    liquidation = w.cash + w.units * policy.adjusted_price(bars[-1].close, "sell") * (
        1 - fee
    )
    baseline = capital / (policy.adjusted_price(bars[lookback].open, "buy") * (1 + fee))
    baseline *= policy.adjusted_price(bars[-1].close, "sell") * (1 - fee)
    return dict(
        equity=round(equity, 2),
        liquidation_value=round(liquidation, 2),
        net_return_pct=round((liquidation / capital - 1) * 100, 4),
        fills=count,
        buys=buys,
        sells=sells,
        profitable_sells=wins,
        losing_sells=losses,
        realized_profit=round(w.realized_profit, 2),
        fees_paid=round(w.fees_paid, 2),
        profit_factor=round(gross_profit / gross_loss, 4) if gross_loss else None,
        exposure_pct=round(100 * exposure / (len(bars) - lookback), 2),
        paused=paused,
        pause_reason=pause_reason,
        rejected_orders=rejected,
        max_drawdown_pct=risk.max_drawdown_pct,
        max_daily_loss_pct=risk.max_daily_loss_pct,
        max_buy_percentage=risk.max_buy_percentage,
        default_buy_percentage=sizing.default_buy_percentage,
        default_sell_percentage=sizing.default_sell_percentage,
        entry_group_sell_percentage=sizing.entry_group_sell_percentage,
        max_buy_value=risk.max_buy_value,
        drawdown_pct=round(100 * drawdown, 2),
        buy_hold=round(baseline, 2),
        capital=capital,
        fee=fee,
        slippage_bps=slippage_bps,
        minimum_order_value=minimum_order_value,
        minimum_value=minimum_value,
    )
