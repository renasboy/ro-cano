# Run multiple paper strategies

By default the runner uses the single strategy named by `STRATEGY` in
`.env`, or `my_first_algo` if unset. To run both examples on the same
BTC/EUR candles, copy the example after setup. Do not overwrite an existing
configuration.

```sh
test -e etc/runners.toml || cp etc/runners.example.toml etc/runners.toml
./bin/ro-cano check --all
docker compose up -d --force-recreate --no-deps listener runner executor
./bin/ro-cano status
```

For a new installation, copy the file before `./bin/setup` instead.
Setup validates all strategies before starting the services. The optional
file takes precedence over `STRATEGY`. It is ignored by Git. Back it up
with your configuration and keep credentials outside the checkout.

## Configuration

Each section names an existing Python module in `algo/`. Use one to ten
distinct names, without the .py suffix. The examples below use simulated
balances, not an allocation of real funds.

```toml
[runners.my_first_algo]
capital = 1000.0
lookback = 180
max_buy_percentage = 50

[runners.boring_but_safe]
capital = 2000.0
lookback = 10080
slippage_bps = 10
```

Unspecified fields inherit the defaults from `etc/ro-cano.toml`. Other
overrides: `fee`, `minimum_order_value`, `minimum_value`, `max_drawdown_pct`,
`max_daily_loss_pct` and `max_buy_value`. Conditions and limitations are
described in [operations](operations.md). The source, symbol and retention
period are shared. Demo history is seeded for the longest configured lookback.
The weekly example requires 10,080 closed minutes. A missing bar can delay
one strategy without delaying a peer that needs less history.

### History and order sizes

Omit `lookback` in `etc/runners.toml` for normal use. The global setting
in `etc/ro-cano.toml` is the starting window (180 by default). A per-runner
value sets a different starting window, not a ceiling. Existing strategies
with a literal `MIN_LOOKBACK` still work. New ones do not need it.

When a helper raises `Insufficient history`, the worker requests the required
number of consecutive closed candles from the database. It retries the same
close immediately if the candles are available. If not, it waits, keeps its
heartbeat and writes no decision, order or wallet change. The worker remembers
the larger window until restart. A missing minute breaks the sequence.
Grafana's **Strategy overview** shows the worker's last available and
required counts. `./bin/ro-cano status` also reports `history_available`,
`history_required` and `history_t` (the checked close, UTC epoch seconds).
The worker logs the required and available counts. `feed` reports the
configured starting windows, not the workers' in-memory sizes. `check --all`
shows the warmup used in a synthetic replay.

This works for engine helpers such as `bot.sma`, not arbitrary indexing of
`bot.bars` or custom errors. The runner only retries the engine's history
exception. It limits a window to 43,200 candles, subject to retention, and
stops after 32 attempts if a strategy keeps asking for more. A default backtest
can grow its warmup without shortening the scored interval. An explicit CLI
`--lookback` fixes the backtest window.

The following settings can be set globally in `etc/ro-cano.toml` or per
runner in `etc/runners.toml`. Each accepts a percentage greater than zero
and at most 100. The paper session saves the effective settings for use by
the worker. Backtests report them alongside the results.

| Setting | Default | Applies to |
|---|---:|---|
| `default_buy_percentage` | 50 | `bot.buy()` without an explicit percentage, as a share of available cash including fees |
| `default_sell_percentage` | 100 | `bot.sell()` without an explicit percentage, as a share of held units |
| `entry_group_sell_percentage` | 50 | Only the five exceptional sells in the entry groups of each port |

An explicit `bot.buy(90)` still requests 90 percent. `max_buy_percentage`
defaults to 100 unless overridden globally or per runner. It is a separate
risk limit: it rejects a larger request rather than reducing
it. Both ports specify every buy. A partial exit leaves units in the wallet.
The ports branch on the last fill, so a subsequent buy may occur while
units remain. If the strategy requires a complete exit, use
`default_sell_percentage = 100`. A sell signal advances the cycle even
if the executor rejects it.

## Ro Cano che ritorna

This strategy requires the matching framework and algorithm checkout. Back up
before upgrading. The changed shared revision archives previous sessions and
cancels pending paper orders. New wallets start at the configured capital.

```sh
git pull --ff-only
git -C algo pull --ff-only
```

Add the following to `etc/runners.toml`, keeping existing sections. If the file
does not exist, include the first block to keep the default example active.

```toml
[runners.my_first_algo]

[runners.ro_cano_che_ritorna]
default_sell_percentage = 100
entry_group_sell_percentage = 50
```

```sh
./bin/setup
./bin/ro-cano feed
./bin/ro-cano status
./bin/ro-cano orders ro_cano_che_ritorna
```

The two sizing fields are optional. Both ports currently need 1,170 minutes
(SMA450 at a 720-minute offset). If Kraken has
only bootstrapped 720 minutes, wait for the remaining 450. Gaps interrupt
warmup. A 300-minute backtest needs 1,470 consecutive closes. Check the
**Latest decisions** panel for the strategy, session, requested percentage,
rule ID and indicators. A filled order is shown separately. See the [strategy guide](https://github.com/renasboy/ro-cano-algos/blob/main/ro_cano_che_ritorna.md).

## Maddog

Maddog is a separate paper strategy, not an update to Ro Cano che ritorna.
To keep current sessions running, do not pull into the mounted checkout
yet. The shared revision hashes all strategy Python files. The first runner
restart after adding the module archives existing wallets and cancels pending
orders, even if Maddog is not enabled. Open inventory is neither sold nor
carried into the new wallets.

When ready, [back up](maintenance.md), pull both repositories as above and
append this block to the existing `etc/runners.toml`:

```toml
[runners.maddog]
default_sell_percentage = 100
entry_group_sell_percentage = 50
```

Run `./bin/setup`, then `./bin/ro-cano status` and
`./bin/ro-cano orders maddog`. With 1,470 consecutive closes you can compare
the two strategies over the same 300 scored minutes:

```sh
./bin/ro-cano backtest-compare maddog,ro_cano_che_ritorna --minutes 300
```

See the [Maddog guide](https://github.com/renasboy/ro-cano-algos/blob/main/maddog.md)
for rule IDs, entry vetoes and exit priority.

## Inspect and control one strategy

```sh
./bin/ro-cano status
./bin/ro-cano orders my_first_algo
./bin/ro-cano pause my_first_algo
./bin/ro-cano resume my_first_algo
./bin/ro-cano backtest-compare my_first_algo,boring_but_safe --minutes 300
```

For the optional browser controls see the [private paper console](console.md).
Status shows each wallet, pause reason, stored settings and last worker
heartbeat. The heartbeat is not evidence that fresh market data is available.
Check the latest candle with `history-status`. A pause cancels only the named
strategy's pending paper order. A risk pause still needs explicit acknowledgement.
Backtests use each strategy's settings and the same scored minutes. To compare
with a common starting capital, pass `--capital` explicitly. A strategy not
listed in the file uses the global defaults for a standalone backtest.

## Restart and changes

An unchanged revision reuses the wallet, risk state and pause. Editing just
one override and recreating the services starts a fresh wallet for that
strategy; an existing pause carries over. Changing Python files or the
framework can change all revisions because the code is shared. Removing a
strategy archives its session and cancels pending paper orders on the current
market. Adding it back starts a new session. Remove the optional file and
recreate the services to return to the single-strategy configuration.

Git-based strategy comparison and activation are single-runner only. While
the file exists, `bin/update` permits upstream checks and framework preflight,
not checkout changes or promotion. Use `backtest-compare` for local comparisons.
Review any shared code change before restarting every worker. Processes share
the same container and database role. They are not a security sandbox for
untrusted strategies. No runner can activate real trading.
