# Operator notes

## First checks

Run `docker compose ps`, `docker compose logs --tail=80 listener runner executor`
and `./bin/ro-cano status`. Grafana and PostgreSQL use named volumes. Stop with
`docker compose down`, restart with `docker compose up -d`. Avoid down -v.
Keep .env private. Changing the generated passwords after initialization does
not change stored accounts. See [maintenance](maintenance.md) for private backups,
restore checks, health alerts and rollback. Check free disk before long runs.

### If setup stops at the tests

`bin/setup` builds the image before testing it. If tests fail, it exits before
the database migration and the final Compose startup. Old services may still
be running, even if a one-off command uses the new image and settings.
Inspect the running containers with `docker compose ps -a`. Do not remove
volumes. Fix the test failure, then rerun `./bin/setup` and wait for the Grafana
address. If the runner remains unhealthy, inspect
`docker compose logs --tail=80 runner listener executor` and check
`./bin/maintenance health`. The runner health check measures worker heartbeats
and expected revisions, not prices.

If Docker reports `Health check exceeded timeout (5s)` but maintenance says
`OK`, check the runner's effective timeout. Each probe starts a fresh Python
process and reads the configured strategies. A large roster can take longer
than five seconds. The runner now allows 15 seconds. With the existing image
and unchanged strategy settings, apply the Compose change to the runner only:

```sh
docker compose up -d --wait --wait-timeout 180 --no-build --no-deps --force-recreate runner
./bin/maintenance health
./bin/ro-cano feed
```

This does not require a reset or a new image. An unchanged revision reuses
the existing paper wallet. If the probe still times out, check the last
health log and host resource usage. Do not remove volumes. A worker waiting
for contiguous candles can be healthy; the feed command reports the
starting lookback for each strategy separately. The worker log shows any
larger requirement and how many consecutive minutes are available.

The setup tests run offline with a read-only filesystem and a temporary
in-memory `/tmp`. The image has no host tools, dashboard files or test
database. Tests that require these are skipped intentionally, not counted
as passes. For the full suite, follow the [local development instructions](../README.md#local-development)
in a checkout with the pinned strategies and a separate disposable PostgreSQL
database. Never point `TEST_DSN` at the running installation.

## Container image footprint

Grafana uses the official Alpine-based slim image and PostgreSQL uses Alpine
to reduce disk and download footprint. Grafana still includes its frontend and
server binaries. The slim image omits bundled plugins. On first startup it
installs the pinned standalone PostgreSQL data-source plugin (internet access
required) before provisioning dashboards. Other suggested plugins are disabled
by default. Set GRAFANA_DISABLED_PLUGINS in .env to a customized comma-separated
list if you want to enable additional plugins. See the official
[Grafana image variants](https://grafana.com/docs/grafana/latest/setup-grafana/configure-docker/#slim-images).
 The listener, runner and executor share one Python
Debian slim image with pinned dependencies. Python stays on Debian slim for
predictable compatibility with the native dependency wheels. Docker stores
identical image layers once. Image size does not measure runtime RAM use.

### Grafana-only update

```sh
git pull --ff-only
docker compose pull grafana
docker compose up -d --no-deps grafana
docker compose logs --tail=80 grafana
```

Leave existing named volumes intact. Check the dashboards and PostgreSQL
data source after startup. Previously installed plugins may still occupy
space in the Grafana volume; they are not deleted by the image change.

### Clean reinstall from the previous Debian database image

The initial Ro Cano installation is disposable. If you have already run the
previous PostgreSQL Debian image, initialize a new Alpine database. The commands
below **permanently delete all Ro Cano market data, paper sessions, backtests
and Grafana customizations**, keeping the checkout and .env. They affect only
this Compose project. Do not use them later on an installation you wish to
preserve. Back up or logically export and restore valuable data first.

```sh
git pull --ff-only
docker compose down --volumes
./bin/setup
docker compose images
docker system df
```

Check login and dashboards. If no other containers use the old images, you
can optionally remove them with:

```sh
docker image rm grafana/grafana:13.2.3-ubuntu grafana/grafana:13.2.3 postgres:17-bookworm
```

Skip the reset on a fresh installation. Do not globally prune Docker volumes.
Changing a live PostgreSQL installation between glibc and musl requires a
tested logical restore because of locale and collation compatibility.

## Data

The listener polls public one-minute candles. It makes outbound HTTPS requests,
but does not log in, send orders or need API credentials. The executor uses
only the local paper ledger. The separate manual execution tool is not part
of this workflow.

After setup, choose a feed with `./bin/ro-cano feed kraken`, replacing `kraken`
with `bitvavo`, `coinbase` or `demo` as desired. The command checks the paper
strategies, writes a local `etc/feed.toml` and recreates listener, runner and
executor. This override takes precedence over `source` in `etc/ro-cano.toml`.
Back up the override. To remove it, delete that file and recreate the three
services with `docker compose up -d --force-recreate --no-deps listener runner executor`.
The pair is still configured by `symbol` in `etc/ro-cano.toml`.
Check that the exchange lists the pair. If a restart fails, check the selected
source and rerun the command. Do not mix workers on different feeds.

Each market has its own candles and sessions. Switching exchanges does not
transfer a wallet or a pending order. An earlier session may remain listed
with an old heartbeat. On return, a matching revision can resume it, and
missed execution minutes expire. Check the market and session ID before
interpreting the ledger.

```sh
./bin/ro-cano feed
docker compose logs --tail=40 listener
./bin/ro-cano orders my_first_algo
```

With no argument, `feed` reads the configured market's PostgreSQL data using
the running `runner` container. It does not confirm the listener uses that image.
Paper commands (including status, orders, pause/resume, cleanup, history and
backtests) start a separate process there, not a new container. If the runner
is stopped, inspect `docker compose ps -a` and `docker compose logs --tail=40 runner`.
Large replays share resources with the worker. Offline checks, the console and
rehearsals still use separate containers for isolation.
Check `kind`, `close`, `last_close_utc`, `age_seconds` and `fresh`. A close
older than three minutes or a future timestamp is flagged. Recheck after a
minute to confirm the timestamp advances. If it does not, inspect listener
logs, DNS, outbound HTTPS, pair availability and clock synchronization.
Exchange failures never substitute demo prices.

| Feed | Recent candle request limit |
|---|---:|
| Kraken | 720 (CCXT request limit; ignore the open candle) |
| Bitvavo | 1440 |
| Coinbase Advanced | 300 (CCXT limit) |

Sources: [Kraken OHLC API](https://docs.kraken.com/api-reference/market-data/get-ohlc-data),
[Bitvavo candles](https://docs.bitvavo.com/docs/rest-api/get-candlestick-data/),
[Coinbase public candles](https://docs.cdp.coinbase.com/api-reference/advanced-trade-api/rest-api/public/get-public-product-candles).
CCXT provides open timestamps; storage uses close timestamps. Open candles are
ignored. Some markets omit minutes without trades. Gaps stop trading; no
fabricated volume or price interpolation. The listener checks every 20 seconds. It skips a
minute already stored and requests a short overlap on subsequent polls.
Keep the host clock synced. Demo is synthetic and stored separately.

Run `./bin/ro-cano history-status` to see bounds, count and missing minutes.
Unix timestamps are UTC seconds. Grafana's Market data coverage panel shows
freshness by feed. The default strategy expects 180
contiguous closes. For Coinbase,
use `--minutes 90` for the first backtest, or wait for more data. The weekly
strategy needs 10080 contiguous candles, not just the first public response.
For monthly helpers use 43200 and at least 31 days of retention.

### History recovery

On public feeds the listener checks for missing closes in the latest window
needed by active, unpaused workers. It waits for a fresh feed and uses a
separate connection and exchange client. After a repair attempt it waits
about 15 minutes before trying again, or about five minutes after an error.
Check `docker compose logs --tail=80 listener` for progress. To disable only
automatic recovery, set `auto_repair = false` in `etc/history.toml` (see
`etc/history.example.toml`). Demo data is never repaired from an exchange.

```sh
./bin/ro-cano history-gaps
./bin/ro-cano history-repair kraken:BTC/EUR --minutes 1170
```

The first command is read-only. It reports gaps in UTC close timestamps,
consecutive minutes and the estimated wait for each worker if no repair
occurs. The estimate is unknown if the feed is stale or the checked window
is too short to tell. The second command is optional. Confirm the configured
market exactly, and wait for any active repair to finish. It reports the
number inserted and remaining gaps. Neither command resets paper sessions.

Both commands default to the largest reported need (or the configured
starting window before a worker reports), up to 1440 minutes. Use
`--minutes 1` through `--minutes 1440` and optionally `--end 2027-01-01T12:00:00Z`
to inspect or repair a specific window. The default end is the latest
stored close, or the current minute boundary if the database is empty.
For much longer windows use the archive import below.

Bitvavo and Coinbase use public candle pages. Kraken uses recent candles
and, for older gaps, [public trades](https://docs.kraken.com/api-reference/market-data/get-recent-trades).
Trades are grouped by UTC minute, deduplicated by exchange ID, and saved
only once a trade at or beyond the interval end confirms completion. No
trade means no reconstructed candle. Existing rows are never overwritten.
A repair stops after 120 page requests or on a failed response. Earlier
completed pages may already be saved. If needed, retry a smaller range.
The runner still requires contiguous history and makes decisions only on
current closes, not on recovered historical minutes.

### Read the price chart

Select the market at the top of the Ro Cano dashboard. The selector only
shows stored feeds, not a list of exchanges to activate. The newest worker
heartbeat sorts first. A synthetic feed is labeled explicitly. Use **Paper
session** to isolate one strategy and wallet, or **All sessions** to see
historical fills on the selected market. The price line is independent of
the session selection. If a saved link points to a different market, switch
it manually.

The blue line shows one-minute closes. Green buys and red sells are **only
filled paper orders**. The dot uses the ledger's `execution_t` and `price`.
The simulation uses the next candle's open with modeled slippage; the
timestamp is that candle's close, when the result becomes available. A dot
can therefore sit above or below the close line. Compare it with the paper
ledger, not the decision timestamp. Holds, pending, expired, cancelled or
rejected orders, backtests, rehearsals and real orders never add dots.
A single filled buy is enough. If a filled order seems missing, select its
market and paper session (or All sessions), include the execution time in the
chart range, and check that its legend series is visible. The dashboard styles
the buy and sell queries separately; Explore can use different colors.

### Why is an algo not trading?

**Strategy overview** shows all active sessions for the selected market,
even if the dashboard time range or session filter excludes them. Compare:

- **State** checks the worker heartbeat, pauses, history and decision
  freshness. A heartbeat older than 90 seconds is stale. An active worker
  can still be waiting for history. A stale feed or decision more than
  three minutes behind the feed needs investigation.
- **Have / need** is the number of consecutive candles available and the
  number requested at the worker's last history check, not the database
  total. A missing minute breaks the sequence. A blank means the worker
  hasn't reported a check yet. A `720 / 1170` worker will not write a
  decision until it has enough. The history time is the last checked close.
- **Wait (min)** estimates the remaining minutes if a new close arrives
  every minute and no gaps are filled. A repair can shorten this. It is
  blank for paused or stale workers or without a current history check.
- **Decision** and **Age** refer to the latest signal and the elapsed time
  since its candle closed. **Last order** is independent: a later hold does
  not erase a previous fill, cancellation, expiry or rejection. Scroll
  right for the order reason, heartbeat, pause reason and wallet metrics.

**Latest decisions** shows up to 100 decisions in the selected time range
and session. Click a timestamp in either table to open **Paper decision**.
The detail page uses the market, session ID and exact candle time; it does
not substitute a newer decision on refresh. The timestamp is the signal
time, not the fill time. The page shows the requested size, close, RSI,
MACD histogram and the linked order's state, reason and fill details.
A hold has no order. A buy or sell can be rejected in paper mode, for
example if there's no position to sell or the order is below the minimum.

**Recorded rule and values** shows the strategy's recorded explanation
and the named indicator values used by a matching rule, where available.
New decisions also record the position and previous fill before the signal,
plus the cycle, gate status and gate percentages for strategies that use
them. A plain `bot.hold()` can have no reason. The dashboard shows that
explicitly; it does not invent a failed condition or rerun the strategy.
For an explicit reason use `bot.hold(reason="Entry gate closed")`.
Older decisions retain their original evidence; they have no new context.
The close may be blank if the candle has been removed by retention.

### Historical data import

Export or convert trusted data for the exact exchange and symbol to UTF-8 CSV.
The header is literal and timestamps are **minute CLOSE in UTC Unix seconds**,
not the usual exchange opening timestamp in milliseconds. Use ascending order.
Example two rows (illustrative data only, do not mix these with real history):

```csv
close_time,open,high,low,close,volume
1767225660,80000,80100,79900,80050,0.12
1767225720,80050,80150,80020,80110,0.15
```

Select the market as above, then import into that market
with explicit confirmation of the destination (here Kraken BTC/EUR).

```sh
./bin/ro-cano history-import kraken:BTC/EUR < /path/to/verified-candles.csv
./bin/ro-cano history-status
```

The importer streams batches in a transaction. Invalid input rolls back the
whole import. Existing candles are preserved, and missing minutes remain
missing. Import only trusted verified downloads for that market.
Do not import demo data into a real market. A previous pending paper
decision expires if its next candle's execution minute is missed, including
during a listener outage.

### Historical download

Bitvavo and Coinbase support bounded paginated public requests. After selecting
the matching market, run for example:

```sh
./bin/ro-cano history-download bitvavo:BTC/EUR --start 2026-10-01 --end 2026-10-08
./bin/ro-cano history-download bitvavo:BTC/EUR --minutes 300
./bin/ro-cano history-status
```

Use dates or ISO timestamps with minute resolution. Dates without a timezone
are interpreted in UTC. Imports cover candles whose close is after start and at
or before end. Each successful page commits separately, so retrying the same
range after a network error is safe. The final JSON reports missing minutes.
No missing candles are invented, including no-trade intervals.

Kraken's OHLC endpoint is limited to the latest 720 candles. For recent data use
`./bin/ro-cano history-download kraken:BTC/EUR --minutes 300`. For older
history, download the official [Kraken OHLCVT archive](https://support.kraken.com/articles/360047124832-downloadable-historical-ohlcvt-open-high-low-close-volume-trades-data)
to your workstation (full archives are very large). Extract the exact BTC/EUR
one-minute CSV, confirm its symbol and interval from the archive filename, and
transfer it to your server. Import the original headerless seven-column CSV
with the dedicated parser. It converts OPEN seconds to CLOSE seconds:

```sh
./bin/ro-cano history-import kraken:BTC/EUR --format kraken < /path/to/one-minute.csv
```

Do not load other intervals or pairs. Earlier data may contain gaps that block
a backtest. The parser does not fetch the multi-gigabyte ZIP archive itself.
Public API connectivity and archive files still need checking on your server.

### Compare paper performance

Choose **Paper performance & cycles** in Grafana. Pick the market and time
range. The upper table compares every active paper session, including paused
ones, independent of the session filter. Backtests never enter these figures.
The lower table shows up to 500 position cycles, newest first. Select a
session to narrow just that table, including an archived session.

```sh
./bin/ro-cano performance --minutes 1440
./bin/ro-cano cycles --minutes 1440 --session 10
```

Both commands are read-only and use the runner. The default is six hours
ending at the latest stored close. Use `--end 2027-01-01T12:00:00Z` to
choose a historical end. The selected range can be up to 31 days.

**Shared period.** Start at the first whole minute in the selected range,
or the latest first decision among participating sessions if later. Stop at
the last available close at or before the selected end. A session with no
decisions yet has no results. A missing minute suppresses the entire
comparison rather than silently skipping a drawdown. Choose a shorter
range if there is no overlap or a gap. Paused sessions retain their
holdings and are still marked to market.

**Performance.** Starting and ending equity are cash plus held units at
the minute close, not hypothetical liquidation values. The return is the
change divided by starting equity. Drawdown is the largest drop from a
previous peak within this period, using all minute closes. Exposure is
the fraction of minutes holding units after the simulated fill. The
report reconstructs balances from each session's initial capital and
filled orders, not from its current wallet. Fees and realized P/L count
fills whose execution candles closed after the start and through the end.
The change in unrealized P/L is the change in equity less realized P/L.
End unrealized is the remaining position's value less its cost basis.
Fees are already included; do not subtract them again. Quote amounts are
rounded for display.

**Position cycles.** A first buy opens a position. Additional buys and
partial sales belong to it until a filled 100% sale. This is independent
of a strategy's internal rule cycle. Rejected, cancelled, pending and
expired orders do not count. The cycle table uses full cycle totals
through the selected end, even if the opening buy predates the range.
Time is measured from the simulated first fill at the execution candle's
open to the full exit or selected end. An archived open cycle stops at its
last decision. The table shows the state as of that end, not today's state.

### Replay a decision

From **Latest decisions**, click the time. In **Replay this decision**
copy the command and run it from your Ro Cano installation. For example:

```sh
./bin/ro-cano replay 10 1798808700
./bin/ro-cano replay 10 1798808700 --candidate-dir /path/to/another/algo
./bin/ro-cano replay 10 1798808700 --strategy maddog
```

The two numbers are the session ID and the selected candle **close** in
Unix seconds, not the fill time. The default candidate is the strategy
of that session in the local checkout. Use a separate, trusted directory
with API_VERSION and Python modules to try a revision without editing
running strategies. An alternate module name is optional. Do not mount
directories with secrets. Only run code you trust.

The runner exports a read-only snapshot. An isolated, network-disabled
container evaluates just that decision with the original wallet, sizing,
fee, slippage and number of closed candles. It gets no database credentials.
A missing or changed candle, a pre-1.4 decision or a candidate requesting
more history stops the comparison. No orders are created or settled.
The runner saves only the latest comparison per decision. Refresh Grafana
to see changes. The JSON also includes the two decisions and candidate
module SHA-256. A match means the recorded outputs agree, not that the
code is identical. Indicators are limited to recorded RSI, histogram,
gate values and values in the rule evidence. A hold with no reason does
not reveal which condition failed.

## Paper execution and backtesting

Pause or resume with `./bin/ro-cano pause my_first_algo` and
`./bin/ro-cano resume my_first_algo`. These affect one paper session.
Status shows the latest decision, not a process health check. Look at its timestamp.
A short gap at startup is normal. The runner archives deselected sessions for the
current market. See [multiple paper strategies](runners.md) for per-strategy
configuration, worker health and restart behavior.

Replay retained candles and compare strategies on identical data.

```sh
./bin/ro-cano backtest my_first_algo --minutes 120
./bin/ro-cano backtest-compare my_first_algo,boring_but_safe --minutes 300 --capital 1000
./bin/ro-cano backtest my_first_algo --start 2026-10-01 --end 2026-10-05 --lookback 180 --fee 0.004 --slippage-bps 10
```

The optional lookback, capital, commission and slippage overrides apply only
to the backtest. Defaults come from each strategy profile or the server configuration. Reports
record parameters, algorithm revision, date range and results in PostgreSQL.
Without `--lookback`, the replay requests more warmup as needed, keeping the
scored dates fixed. An explicit `--lookback` fixes the number of warmup candles.
Include sufficient history before the first date. Limit 366 days and
ten distinct strategies per comparison. Start with a small range, especially
for strategies repeatedly computing long indicators. Demo seed supplies 360
minutes after warmup. The replay uses a read-only historical window and never
exposes the next candle to a strategy.

Paper and backtest share one fill policy. It applies adverse price slippage to
the next open and deducts simulated quote-currency fees. The defaults are 5
basis points (0.05%) slippage per fill and a minimum quote notional of 5.
Override them by adding keys from etc/paper.example.toml to etc/ro-cano.toml.
The buy percentage includes fees within available cash; sells reduce the
position by the requested percentage. A minimum-sized order is rejected
without changing balances. This is a market-fill approximation. It does not
simulate order queues, variable spread, partial fills or exchange-specific
precision. No live orders.

Equity is marked at the latest close, before hypothetical liquidation costs.
Liquidation value estimates the result after selling all remaining units
including fee and slippage. Net return and buy-and-hold both use liquidation
value. Drawdown uses peak marked equity. Sell wins and losses use
proportional cost basis, so a partial sale is one observation. Profit factor
is null if there are no losing sells. Exposure is the percentage of bars with
units held after the simulated fill. Results are not evidence of future profit.

Optional [Telegram notifications](telegram.md) use `TELEGRAM_TOKEN` in
`.env` and `etc/notifications.toml` for the chat, events and messages.
Use `./bin/telegram guide` to get started. Only the executor receives the
token. Risk pauses still take effect if delivery fails. Never give these
containers exchange credentials.

## www.demofinance.com

No remote configuration is changed. The default SSH tunnel is sufficient.
For an existing host Nginx TLS virtual server, first review current Grafana
security patches and restrict access to trusted users at the proxy. Set
ROOT_URL=https://www.demofinance.com/grafana/ in .env, recreate Grafana with
`docker compose up -d --force-recreate grafana`, include deploy/grafana.nginx
inside the matching server block and check with nginx -t before reload.
The root path is untouched. Database has no published port. Keep management off the public site. Use the CLI over SSH or the
[private paper console](console.md) over a separate loopback SSH tunnel.

## Paper order ledger and risk controls

Setup applies deploy/migrations/004.sql through 010.sql using the database administrator
inside the database container, then starts the application. This migration
adds the paper order ledger, risk state and schema version without deleting data.
Migration 005 adds the [private account audit](accounts.md) ledger.
Migration 006 adds separate [order recovery rehearsals](rehearsal.md).
Migration 007 adds the isolated [manual Kraken execution ledger](execution.md)
and the trader role. Setup adds EXECUTION_PASSWORD to .env if missing.
This is a database password, not a Kraken credential. Do not remove the
database volume or revert to an old schema after a submission.
Migration 008 adds a stopped-by-default submission guard. Old previews cannot
be submitted. Existing orders can still be synchronized.
Migration 009 adds per-session settings and worker heartbeats.
Migration 010 adds the last history check to sessions and optional context
to decisions. It does not backfill history. This revision changes the
worker and engine source, so the first setup archives the old paper sessions,
cancels their pending orders and starts fresh paper wallets. It does not
delete candles or prior paper records.
Setup also installs the restricted paper console views and controls. The new
CONSOLE_PASSWORD is a database password, not a browser access code.
Old completed decisions do not acquire invented historic fill information.
PostgreSQL and Grafana volumes remain intact for ordinary upgrades.

```sh
./bin/ro-cano orders
./bin/ro-cano status
```

Each buy/sell decision creates a durable pending paper order. For example, a
signal at the 13:05 close can show as pending in `orders` before the 13:06 close.
Once the next candle is available, the executor uses its open (13:05) plus
slippage for the simulated fill. The chart plots the fill at the candle's
close timestamp (13:06). No exchange acknowledgment is involved.

The executor locks the session and settles the order and wallet in one
transaction, recording the fill price, amount, fee and realized profit.
Missed minutes expire. A pause or session archive cancels pending intents.
Holds do not create orders. Grafana shows order states and the pause reason.

Copy desired keys from etc/risk.example.toml to etc/ro-cano.toml. The default
paper risk thresholds are 30% peak liquidation-value drawdown, 5% UTC daily
loss, 100% maximum buy percentage, and no separate maximum buy notional.
minimum_value also pauses depleted portfolios. Buy limits reject an oversized
request and keep sell requests eligible. A drawdown or daily loss breach
pauses all new trades in that paper session, including sells. It does not
liquidate existing holdings. Risk marks use estimated liquidation value,
including sale fees and slippage, at execution open and observed candle
closes. The daily baseline is the previous observed equity at a UTC day
boundary. Missing candles are never synthesized. The simulated wallet may
continue losing value after a pause.

Telegram optionally alerts on a risk pause. The reason is persisted even
when sending fails. A manual pause cancels pending paper orders immediately.
A manually paused strategy may be resumed normally. A risk pause needs
explicit acknowledgement and fresh market data:

```sh
./bin/ro-cano resume my_first_algo --ack-risk
```

This resets the loss baseline to the current estimated equity, with holdings
preserved. An exhausted wallet below minimum_value cannot resume. Backtests
apply the same risk rules without an automatic resume. Risk thresholds are
included in each new report.

## Replay performance

Use the [offline benchmark and storage report](performance.md) to compare
synthetic replay results and check current paper-table sizes.

## Updates

Git strategy comparisons and activation require single-runner mode. With
`etc/runners.toml` present, use `backtest-compare` and manual review instead.
From a GitHub installation, run `./bin/update --check` to fetch and compare
both repositories. For a review before activation see [paper comparisons](reviews.md).
The separate direct path validates a trusted commit and applies it without a
paired replay:

```sh
./bin/update --paper COMMIT
```

A clean algo checkout is required. The script tests an isolated archive without
network or database credentials, lints the installed framework and candidate,
then recreates the runner if Python source or the helper contract changed.
The runner readiness check validates its registered strategy revision even
when historical data is still warming up. Logs append to update.log or
RO_CANO_LOG. Set host logrotate for that file.

The scheduled job uses `./bin/update --auto`. Default behavior is check-only.
To opt in to validated automatic paper updates, copy etc/updater.env.example
to /etc/ro-cano/updater.env and set RO_CANO_AUTO_PAPER=true. Adjust the log
path for your installation. Only fast-forward paper revisions from origin/main
are then eligible. Candidate tests and readiness checks must pass. If validation
fails, the active strategy files are unchanged. If activation fails, the script
attempts to restore the previous runner and verify its registered revision.
Review wallet sessions because a candidate can already have created a new one.
For manual strategy rollback use `./bin/update --rollback PRIOR_SHA` with
automatic mode disabled. See the [rollback drill](maintenance.md#update-and-rollback-rehearsal).

Framework preflight is available separately:

```sh
./bin/update --framework-check
```

It creates a temporary Git archive, builds a uniquely tagged candidate image,
validates Compose and runs isolated lint, unit tests and selected-strategy replay.
It never changes the running checkout or deployment. The local operator
configuration is included when the template has not changed. The default
paired strategy tree must match; explicitly set
RO_CANO_ALLOW_COMPATIBLE_ALGOS=true to validate a reviewed alternative tree.
Preflight does not run database integration or apply migrations. Framework
activation requires manual review and `git pull --ff-only` then `./bin/setup`.
This restriction keeps schema migrations and infrastructure changes under
operator control while the project is in preview. An unchanged Git tree
does not imply a deployed container is current. No automatic live promotion.
Validation is not a security audit. Run only trusted Git code.

## Timers

For just the five-minute health timer, use `./bin/telegram install-timer`
(see [Telegram setup](telegram.md#health-checks-and-systemd)). For manual
installation, edit User and WorkingDirectory plus ExecStart in deploy/ro-cano@.service
for the actual Docker user and checkout. That account must already have Docker
access. Adjust OnCalendar in the .timer files as desired, then install.

```sh
sudo install -m 644 deploy/ro-cano@* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ro-cano@cleanup.timer ro-cano@update.timer
# Optional: local health alerts every five minutes
sudo systemctl enable --now ro-cano@health.timer
systemctl list-timers 'ro-cano*'
journalctl -u ro-cano@update.service
```

Cleanup removes candles older than retention_days across feeds. Default 1825
days. Sessions, reports and decisions are retained. The timers are optional.
