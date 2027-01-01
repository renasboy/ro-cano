# Changelog

## 1.5.2 · 2027-01-01

- Use the exact decision close in Unix seconds for both timestamp links,
  independent of Grafana's displayed time. Continue accepting older links
  with millisecond timestamps. An unmatched lookup now shows its parameters
  rather than three empty tables. No change to paper trading or storage.

## 1.5.1 · 2027-01-01

- Keep decision, performance and return links under the configured `/grafana/`
  prefix. Links work from both the Grafana home page and a dashboard URL.
  No changes to the engine, paper sessions, or database.

## 1.5.0 · 2027-01-01

- [Compare paper performance](docs/operations.md#compare-paper-performance)
  in Grafana or with `bin/ro-cano performance`. Reconstruct the shared
  interval from filled paper orders and minute closes, with equity, net
  return, realized and unrealized results, fees, drawdown and exposure.
- Inspect full and open position cycles in Grafana or with `bin/ro-cano cycles`.
  Partial sales stay in the same position; rejected orders do not count.
- Add read-only reporting functions in 012. No new wallet, strategy revision
  or change to the worker schema. Multi-market execution remains planned.

## 1.4.0 · 2027-01-01

- [Replay a decision](docs/operations.md#replay-a-decision) against the original
  candle window, pre-decision wallet and settings. Show the latest comparison
  in Grafana. Candidate evaluation is offline and never fills an order.
- Add database instrumentation in 011, compatible with worker schema 10.
  No engine or strategy revision change. Older decisions have no replay inputs.
  Paper reset also clears comparisons.
- Plan performance comparison, trade cycles and multiple markets in the
  [roadmap](docs/roadmap.md).

## 1.3.0 · 2027-01-01

- The listener now checks active paper strategies for missing closed minutes
  and recovers public history in the background. Kraken's older minutes use
  public trades; Bitvavo and Coinbase use paged candles. No API keys, synthetic
  gap filling, price replacement or replay of historical orders.
- Add [history-gaps and history-repair](docs/operations.md#history-recovery)
  and a Grafana wait estimate. The default repair window follows actual strategy
  demand up to 1440 minutes. Use `etc/history.toml` to opt out.
- No migration or strategy changes from 1.2.0. Preserve the same settings and
  strategy revisions to continue existing sessions.

## 1.2.0 · 2027-01-01

This release collects the changes since the original 1.1.0. Updating
only the release metadata does not change the paper revision. Upgrading
from an earlier engine or strategy revision can archive sessions and
start fresh wallets. Back up the database and settings before setup.

### Strategy overview and decision inspection

- Grafana now shows active sessions, worker state, actual contiguous history,
  the latest decision and the latest order for each strategy. Click the
  decision time for the matching rule, recorded indicators and order details.
  The price chart still marks only filled paper orders.
- Migration 010 stores history progress and per-decision context without
  inventing historical values. Back up first. This worker and engine revision
  starts new paper sessions; old sessions, decisions and prices are retained.

### Telegram notifications

- Add [Telegram setup](docs/telegram.md), chat discovery, test delivery,
  per-event templates and an optional health timer installer. Paper fills,
  rejections, expirations and risk pauses notify after commit. Decision
  and settlement failures are reported without sharing tokens with workers.
- Back up first. This release changes the paper revision and starts new
  sessions. Subsequent notification settings do not change the revision.

### Indicator helpers

- Add SMA crossings, candle highs and lows, Donchian channels, customizable
  Bollinger bands and average true range, stochastic %K, Williams %R, CCI,
  MFI, volume and relative volume. Add historical offsets for more helpers.
  See the [cookbook](docs/cookbook.md) and [ricettario](docs/ricettario.md).
  The engine revision changes, so back up before restarting paper sessions.

### History on demand

- Both large strategies now request history through the engine helpers,
  without a duplicate constant or per-runner setting. Workers retry only
  a history shortage, wait for consecutive candles and keep their heartbeat.
  The paper check and backtests can extend warmup without shifting scored dates.
  Pull both repos and back up first. This revision starts fresh paper sessions.

### Strategy-owned indicators

- Maddog and Ro Cano che ritorna now define their own averages, offsets,
  spreads and thresholds inside `decide(bot)`. The engine provides generic
  calculations and records the named values read by the matching rule.
  Pull both repositories together. This revision starts fresh paper sessions
  on restart. Back up first.

### Single-function strategies

- Maddog and Ro Cano che ritorna now keep their rules in one `decide(bot)`
  each. The engine provides `bot.market` and collects decision evidence.
  Pull both repositories before running setup. The changed shared revision
  archives paper sessions, cancels pending paper orders and starts fresh
  wallets. It does not sell or transfer positions. Back up first.

### Runner health timeout

- Allow 15 seconds for the runner's Docker health check, matching the
  maintenance command. The worker, revision and heartbeat checks are
  unchanged. Recreate only the runner to apply this Compose change.

### Lookback cache and paper reset

- Validate strategy history requirements by file content, even when two
  edits share a size and timestamp. No data reset is required.
- Add an optional [paper-only reset](docs/maintenance.md#start-fresh-without-losing-prices)
  that preserves prices and non-paper ledgers. Setup never runs it.

### Strategy settings and decision traces

- Use per-runner sizing defaults for omitted percentages and automatically
  honor the declared minimum history. Both ports retain their explicit buy
  sizes. See [runner settings](docs/runners.md#history-and-order-sizes).
- Show strategy and requested percentage in Grafana's Latest decisions.
  No schema change. Back up, pull both repositories and run `./bin/setup`
  when ready to start fresh paper sessions.

### Maddog paper strategy

- Pin the independent Maddog rewrite and test its rule sequence. See
  [runner setup](docs/runners.md#maddog). No schema or engine changes.
  Adding a Python module changes all shared revisions on restart.

### Paper strategy update

- Add historical SMA and MACD histogram offsets and a durable trading cycle
  with elapsed time since the last simulated fill. No new schema migration.
- Pin the rewritten Ro Cano che ritorna strategy. See [runner setup](docs/runners.md#ro-cano-che-ritorna).
  Rebuild with `./bin/setup`. The new shared revision starts fresh paper wallets.

### Host command fix

- Reuse the running paper runner for CLI commands, including piped history
  imports. Keep isolated checks, the console and rehearsals separate.
- Show each health step, bound stuck Docker calls and handle Ctrl+C without
  stopping services. No image, schema or paper execution changes.

### Setup fix

- Provide temporary in-memory scratch space for offline tests in setup,
  framework preflight and strategy updates. The test image remains read-only.
  A failed test stops setup before services are replaced. No image version,
  paper revision or schema change.

## 1.1.0 · 2027-01-01

- Default to public Kraken BTC/EUR with a 180-minute single-runner lookback.
  Switch to Bitvavo, Coinbase or synthetic demo via `bin/ro-cano feed SOURCE`.
  Inspect freshness without a source argument. No private API or order path.
- Poll only missing minutes plus overlap after the initial fetch. Never
  substitute synthetic candles on a failed public feed.
- Plot green paper buys and red paper sells at their stored execution price
  and minute, with market and session selectors. No new database tables.
- The framework revision changes. Back up before upgrading; old paper
  records remain separate. See the [operator guide](docs/operations.md#data).

## 1.0.0 · 2026-12-27

- Added [paper acceptance](docs/acceptance.md) and a read-only
  `./bin/acceptance` command for the two-example demo. It records both
  checkouts, active revisions, pause state, replay window and stopped guard.
- No paper engine or schema change from 0.13.0. Verified that unchanged
  strategies keep their sessions, wallets and pauses across the upgrade.
- 108 tests passed with disposable PostgreSQL. Clean and upgrade runs
  used local processes, not Docker. Browser and live exchange checks remain open.

## 0.13.0 · 2026-12-27

- Added [offline benchmarks and a paper storage report](docs/performance.md).
- Bounded contiguous slices and deferred unused indicators. Preserved the
  180-close MACD seed and live paper diagnostics. No database changes.
- The engine revision starts new wallets and archives old sessions on upgrade.
- 103 tests passed with disposable PostgreSQL. Matched both examples against
  v0.12.0 for a week of decisions, indicators, balances and final reports.
  Docker deployment was not tested.

## 0.12.0 · 2026-12-27

- Added [maintenance commands](docs/maintenance.md) for snapshot backups,
  checksum verification and disposable restore rehearsals. No in-place restore.
- Added local health alerts, an optional timer and opt-in Telegram notifications
  on changes. Manual pauses are distinct from risk pauses.
- Update checks report Git ancestry. Explicit paper rollback validates a prior
  commit. A failed activation verifies recovery or reports rollback failure.
- 94 tests passed with disposable PostgreSQL. Verified snapshot consistency
  during a concurrent write, restored counts, corruption rejection and health
  recovery. Docker, systemd and Telegram delivery weren't tested live.

## 0.11.0 · 2026-12-27

- Added an opt-in [private paper console](docs/console.md) with a per-start
  access code, loopback publishing, recent orders and per-runner controls.
- A separate database role can read paper views and pause or resume an active
  session. The function refuses stale actions and risk overrides. No changes
  to paper revision hashing or the core schema.
- 87 tests passed with disposable PostgreSQL. Verified role isolation, an
  independent fill and the HTTP workflow with JavaScript and a simulated DOM.
  Docker startup and visual browser rendering were not verified.

## 0.10.0 · 2026-12-27

- Optional [multiple paper runners](docs/runners.md) with one worker per
  strategy, separate settings, wallets, risk state and pause controls.
- Migration 009 stores session settings and heartbeats. Settlement commits
  independently per session. Replays share a scored window, not a warmup.
- Single-strategy Git promotion is blocked for multi-runner configurations.
  The default single-strategy deployment remains available.
- 79 tests passed with disposable PostgreSQL. Verified separate processes,
  pause, fill and restart, plus example replays. Docker startup and live
  exchange access remain unverified. No real orders sent.

## 0.9.0 · 2026-12-27

- Migration 008 adds a stopped-by-default execution guard. A 15-minute
  account approval, fresh preview and per-order confirmation are required.
- Stop invalidates pending previews without exchange credentials. Recovery
  and cancellation remain available. No automatic liquidation or cancellation.
- Recheck BTC and EUR balances, holds and open orders. Count gross claimed
  notional against a daily UTC limit, including uncertain or cancelled orders.
- 63 tests passed with disposable PostgreSQL and mocked exchange calls.
  Verified migration reruns, role isolation and recovery. Docker startup and
  authenticated Kraken requests remain unverified. No real orders sent.

## 0.8.0 · 2026-12-27

- Optional manual Kraken BTC/EUR spot limit execution. Validation by default;
  real submission and cancellation require explicit opt-in and confirmation.
- Migration 007 adds a separate execution role and a single unresolved order
  guard. Reconcile partial fills, cancellation races and lost acknowledgements
  without resending the order. The paper strategy workflow stays separate.
- 53 tests passed with disposable PostgreSQL. Verified upgrade, migration
  reruns, role isolation, recovery across connections and offline CCXT
  request encoding. No real orders, authenticated endpoints or Docker startup
  tested. See [manual execution](docs/execution.md).

## 0.7.0 · 2026-12-27

- Compare separate Git revisions or strategy names on one frozen OHLCV window.
  The candidate is tested without changing the running checkout or paper wallet.
- Save local reports with pinned commit, image, revision and input hashes.
  Explicit paper promotion rechecks the approved candidate and active baseline.
- 40 tests passed locally, including PostgreSQL, stale review rejection and
  updater tests using mocked Docker. No new schema or live execution.
  Actual Docker startup remains to be verified on the server.

## 0.6.0 · 2026-12-27

- Offline order recovery drills for lost acknowledgements, partial fills,
  cancellations, rejection and missing receipts. Optional interruption and
  recovery by client ID across processes.
- Migration 006 adds independent simulated wallets, reservations and a
  deduplicated trade ledger. Grafana shows the latest rehearsals.
- 35 tests passed, including PostgreSQL integration. Verified upgrade from
  schema 005, concurrent claims, repeated recovery, transaction rollback,
  and read-only dashboard queries. Docker startup not tested locally.
- No live submission or change to paper fill policy.

## 0.5.0 · 2026-12-27

- Optional one-shot account checks for Kraken, Bitvavo and Coinbase spot
  markets. Credentials are supplied via stdin, outside the paper environment.
- Additive migration 005: separate, append-only observation ledger for existing
  limit orders. Reconcile cumulative quantity and status without trading.
- Preserve the last verified state through ambiguous reads. Reject regressions,
  conflicting terms and concurrent writes to the same revision.
- 25 tests passed locally, including offline CCXT parsers and PostgreSQL
  integration. Tested migration reruns and role separation. Docker startup and
  authenticated endpoints remain unverified. Live order submission is absent.

## 0.4.0 · 2026-12-21

- Additive schema migration and persistent paper order lifecycle/fill ledger.
- Shared paper and replay risk limits for drawdown, daily loss, minimum
  portfolio value and buy size. Persisted pause reasons and acknowledged resume.
- Grafana order ledger and runner readiness checks.
- Configurable scheduled paper strategy updates and isolated framework
  candidate preflight. Framework activation remains manual.
- Eighteen tests passed, including migrated PostgreSQL integration, duplicate
  settlement, expired and cancelled orders, risk pauses and mocked updater validation.
- Docker deployment, updater container smoke tests and private exchange
  connectivity remain unverified. No live trading.

## 0.3.0 · 2026-12-21

- Deployment follow-up: use the official Alpine-based Grafana image at the same
  version in the slim variant, with only the pinned PostgreSQL data-source
  plugin preinstalled, and the official PostgreSQL 17 Alpine image. Reinitialize the
  disposable preview database when switching from Debian. Keep Python on
  Debian slim for native dependency wheel compatibility.

- Bounded public historical downloads and native Kraken OHLCVT CSV import.
- Shared paper-fill model with simulated slippage, minimum notional, net fees,
  realized profit and a fee/slippage-adjusted break-even price.
- Backtest comparisons, configurable replay parameters and expanded metrics.
- Read-only historical windows avoid copying the entire lookback on every step.
- Decimal spot limit-order planning and order-state reconciliation contracts.
  No live submission or private calls.
- Updated Grafana results and operator, English and Italian strategy guides.
- Fourteen tests passed locally, including PostgreSQL, mocked history paging,
  execution and order-state tests. Docker and real endpoints unverified.

## 0.2.0 · 2026-12-21

- Public CCXT adapters for Kraken, Bitvavo and Coinbase Advanced.
- Strict OHLCV validation, transactional CSV import and data coverage metrics.
- More helpers, including Wilder RSI, VWAP, OBV, monthly statistics and
  fee-adjusted position profit. English and Italian documentation.
- Expiration of stale paper decisions and framework-aware session revision.
- Offline credential-free setup and algorithm validation; updated image selection.
- Eight tests passed locally, including PostgreSQL integration and mocked
  exchange responses. Docker deployment and live public endpoints remain unverified.

## 0.1.0 · 2026-12-21

First paper preview. Paired Python strategies, English and Italian cookbooks,
synthetic and Kraken public candles, PostgreSQL sessions, paper executor,
fee-aware backtests, Grafana dashboard, CLI, optional Telegram low-equity
alert, strategy update preflight, systemd templates and Nginx example.

Pending work includes live trading and approval, extra exchanges, longer
historical imports, automated framework deployment and a management web UI.
