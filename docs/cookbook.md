# Write your first paper strategy

Copy algo/my_first_algo.py to algo/test_one.py. Start with one idea.

```python
def decide(bot):
    if not bot.has_position and bot.rsi < 30:
        return bot.buy(percentage=25, reason="Low RSI")
    if bot.has_position and bot.price > bot.break_even_price:
        return bot.sell()
    return bot.hold()
```

Run `./bin/ro-cano check test_one` then `./bin/ro-cano backtest test_one --minutes 300`.
Put STRATEGY=test_one in .env and run
`docker compose up -d --force-recreate --no-deps runner` to start the paper session.
Repeat after editing. Only run trusted Python. The runner has paper database access.
A successful smoke test does not predict profitability or cover every branch.

## Editing Maddog and Ro Cano che ritorna

Search the strategy file for the rule ID shown in Grafana. For example, to
change a threshold, edit the number in that rule's `if` in `decide(bot)`.
Keep the ID, indentation and order. The first matching rule in a group wins.
Each file defines its own indicators under `INDICATORI` in `decide(bot)`.
`m = bot.market` starts with no predefined averages. To add one, copy a
nearby definition and change the name, period and offset:

```python
m.sma300_55m = bot.sma(300, minutes_ago=55)
m.change_55m_pct = bot.percent_change(m.sma300, m.sma300_55m)
```

The average needs 355 closes. The runner requests more history if needed.
Use the new name in a rule below. With
`bot.trading_cycle` and a reason like `B9001 | description`, the engine records
the values used by the matching condition. Check all uses before deleting a
definition. Changes in one file do not change the other strategy's indicators.

## Helper API 1

One observation per completed UTC minute. A missing minute blocks the runner.
A buy uses available cash including fees; a sell uses held units. When
omitted, the percentages come from `default_buy_percentage` and
`default_sell_percentage` (50 and 100 unless configured). A percentage
in the rule wins. Use a number above zero through 100. Returning None
means hold. Keep functions deterministic.

Use the indicator helper directly. For example, SMA450 at an offset of 720
minutes needs 450 + 720 closes. The helper signals a shortage to the runner.
No extra constant is needed. See [runner settings](runners.md).
In **Latest decisions** find the strategy, the requested percentage and
the reason. A request is not a fill.

| Expression | Meaning |
|---|---|
| bot.price, bot.price_ago(minutes=15), bot.price_ago(hours=1) | Latest close, earlier closes |
| bot.hour.min, bot.day.max, bot.week.mean | Rolling close statistics, each supports min, max and mean |
| bot.sma(20), bot.ema(20), bot.wma(20) | Simple, exponential and linearly weighted averages |
| bot.sma(20, minutes_ago=3) | Mean of 20 closes ending 3 closed minutes ago; requires 23 bars |
| bot.rsi, bot.get_rsi(21) | Simple gain share over 14 or 21 changes, flat returns 50 |
| bot.macd, bot.macd_signal, bot.macd_histogram | EMA 12 minus EMA 26, signal EMA 9, difference. Seeded on last 180 closes |
| bot.macd_histogram_at(3) | Histogram ending 3 minutes ago, using the same trailing 180 closes as at that time |
| bot.macd_trend | breakup or breakdown on histogram zero crossings, otherwise up or down |
| bot.atr, bot.bollinger.upper, bot.bollinger.lower | Mean true range 14, SMA 20 plus/minus two population standard deviations |
| bot.roc(10), bot.momentum(10) | Percentage and absolute change |
| bot.is_rising(15), bot.is_falling(15) | Compare endpoints 15 minutes apart |
| bot.balance.base, bot.balance.quote, bot.balance.total_value | Units, cash and gross marked equity |
| bot.last_action, bot.last_trade_price | Last fill, initially hold and zero |
| bot.seconds_since_last_fill | Seconds since the simulated fill at the next open, zero before the first fill |
| bot.has_position, bot.break_even_price | Positive units and average fee-adjusted exit price |

For a multi-stage strategy, `cycle = bot.trading_cycle(gate_open)` is optional.
Call it exactly once per decision with a boolean. Reopening starts cycle one,
closing retains the number and a sell signal advances it even if the fill is
rejected. The state belongs to this paper session and is persisted atomically
with the decision. Avoid process globals. For an example see
[Ro Cano che ritorna](https://github.com/renasboy/ro-cano-algos/blob/main/ro_cano_che_ritorna.md).

The runner can extend the starting window up to 43,200 candles, subject to
retention. The weekly example needs 10,080 minutes. Inspect boring_but_safe.py for combined conditions. The name
does not guarantee safety. Compare on unseen dates as well as the training period.

## Additional helpers in 0.2

| Expression | Meaning |
|---|---|
| bot.wilder_rsi(14) | Wilder-smoothed RSI across the available history; bot.rsi retains its original simple formula |
| bot.vwap(60) | Candle typical-price VWAP, weighted by base volume; raises if total volume is zero |
| bot.obv(60) | Signed volume over 60 price changes, starting at zero |
| bot.highest(hours=4), bot.lowest(hours=4), bot.average(hours=4) | Rolling close statistics |
| bot.change_percentage(hours=4) | Percentage change since the specified minute |
| bot.month.mean | Rolling 30-day close statistic (lookback 43200 required) |
| bot.fee | Simulated proportional fee |
| bot.profit_percentage, bot.unrealized_profit | Estimated return and quote-currency profit on current holdings after assumed sell fee |

These are candle-based calculations. VWAP is an approximation using candle
typical prices. Wilder RSI depends on the selected history length. All helper
values exclude future candles.

## Indicators: copy a line into your strategy

One period is one closed minute. The default `minutes_ago=0` ends at the
latest close. With `minutes_ago=1`, the calculation ends one close earlier.
In Maddog or Ro Cano che ritorna, put the assignments under `INDICATORI` and
the `if` in the relevant rule group. These examples show how to read values,
not a new trading strategy.

### Moving averages and crossovers

```python
m.sma5 = bot.sma(5)
m.sma20 = bot.sma(20)
m.cross_up = bot.sma_crossed_above(5, 20)
m.cross_down = bot.sma_crossed_below(5, 20)
```

`m.sma5 > m.sma20` can stay true for many minutes. `m.cross_up` is true only
when SMA5 was at or below SMA20 on the previous close and is strictly above
it now. The reverse applies to `m.cross_down`. The two checks need 21 closes.
Use `bot.sma_crossed_above(5, 20, minutes_ago=1)` to check the previous minute.

### Price range and volume

```python
m.previous_high = bot.highest_high(20, minutes_ago=1)
m.previous_low = bot.lowest_low(20, minutes_ago=1)
m.volume_ratio = bot.relative_volume(20)

if bot.price > m.previous_high and m.volume_ratio > 2:
    # Latest close is above the earlier high, with more than twice the usual volume.
    return bot.hold(reason="Range and volume example")
```

The previous range excludes the latest candle. Without `minutes_ago=1`, its
high includes the latest wick, so the latest close cannot exceed that high.
For a lower break compare `bot.price < m.previous_low`. The example returns
a hold, not an order. The volume ratio already excludes the selected candle
from its baseline: 1.0 means average, 2.0 means twice the average, not 2%.

| Call | What it returns |
|---|---|
| `bot.highest_high(20)`, `bot.lowest_low(20)` | Highest high or lowest low, including wicks. Unlike `bot.highest` and `bot.lowest`, these do not use closes alone. |
| `bot.donchian(20)` | Channel with `.upper`, `.lower` and `.middle` (halfway between them). |
| `bot.bollinger_bands(20, 2)` | `.middle` is SMA20; `.upper` and `.lower` are two population standard deviations away. |
| `bot.average_true_range(14)` | Simple mean of 14 true ranges, including gaps from the previous close. In price units, not percent. Same as `bot.atr` at 14. |
| `bot.volume`, `bot.volume_ago(3)` | Volume in base units on the latest candle or three minutes earlier. |
| `bot.average_volume(20)` | Mean volume of 20 candles including the selected candle. |
| `bot.relative_volume(20)` | Selected volume divided by the mean of the preceding 20. Needs 21 candles. A zero baseline raises `ValueError`, not a history retry. |

### Momentum and earlier values

| Call | What it returns |
|---|---|
| `bot.stochastic_k(14)` | Unsmoothed %K: position of the close in the 14-candle high/low range, 0 to 100. Flat range: 50. |
| `bot.williams_r(14)` | The same position on a -100 to 0 scale. Flat range: -50. |
| `bot.cci(20)` | Commodity Channel Index: typical price minus its mean, divided by 0.015 times mean absolute deviation. Flat series: 0. |
| `bot.mfi(14)` | Money Flow Index, 0 to 100. Uses typical price × volume over 14 changes. No directional flow: 50. |
| `bot.get_rsi(14, minutes_ago=3)` | The same simple RSI as `bot.rsi`, three minutes earlier. This is not Wilder RSI. |
| `bot.macd_at(3)` | MACD three minutes ago. Read `.value`, `.signal`, `.histogram` or `.trend`. Needs 183 closes. |

Typical price is (high + low + close) / 3. For example, compare the current
histogram with the earlier one using `bot.macd_histogram > bot.macd_at(3).histogram`.
You can also use `minutes_ago` with `ema`, `wma`, `roc`, `momentum`, `vwap`,
`obv` and the period-based helpers above. EMA keeps the original seed at the
start of the available history. RSI, ATR, MFI, ROC, momentum and OBV need one
extra candle for the previous value. The runner requests missing history.

## Compare versions and simulated costs (0.3)

`./bin/ro-cano backtest-compare my_first_algo,boring_but_safe --minutes 300 --capital 1000 --slippage-bps 10`

Compare net return, drawdown, fees and actual simulated trades. A higher fee or
slippage sensitivity test can expose a strategy that relies on very small
price movements. Do not select a strategy solely on its in-sample return.
The fee and slippage model is identical in paper trading and replay, unless
you override the parameters for the replay.

Additional helper fields are bot.slippage_bps, bot.fees_paid and
bot.realized_profit. The estimated break-even, position profit and percentage
now account for both sale fee and slippage. No private exchange keys are used.

## Risk limits (0.4)

The executor can reject a buy that exceeds configured buy limits or suspend
the paper session when the drawdown, daily loss or minimum portfolio value
threshold is reached. The order ledger records why a request was rejected or
expired. Backtests use the same risk policy. A risk pause does not sell an
existing holding; it prevents new fills until acknowledged by an operator.

## Compare a Git revision (0.7)

Use `./bin/update --compare --strategy boring_but_safe --minutes 300` with
the default runner. For a change to the same strategy, commit and push it
to the strategy repo and run `./bin/update --compare` on the server. Both
replays see precisely the same candles. Read the [review guide](reviews.md)
before activating a paper revision. Comparison alone does not deploy anything.

## Manual Kraken validation (0.8)

Use the [execution guide](execution.md) for a validation-only preview of
a BTC/EUR spot limit order. Keep `enabled = false` for validation. This
tool is separate from strategy testing and requires its own credentials.
