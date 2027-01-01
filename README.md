# Ro Cano · v1.5.2

A paper trading lab for one-minute BTC/EUR strategies. Run one or more
strategies, replay a period and inspect decisions in Grafana. Optional read-only
account checks are separate from paper trading. The optional Kraken execution tool is
manual and disabled by default. No strategy can trade live.

The default feed is **Kraken BTC/EUR**, using its public API. The price is
real; the orders and balances are simulated. No exchange account or key is
needed. For a fully offline market simulation, use the [demo walkthrough](docs/acceptance.md).

## First run on Debian amd64

Install Git, OpenSSL, Docker Engine and the modern Docker Compose plugin.
Use an account that can run Docker. Builds and pulls need internet access.
Run from your chosen installation directory with umask 022.

```sh
git clone https://github.com/renasboy/ro-cano.git
cd ro-cano
./bin/setup
./bin/ro-cano feed
./bin/ro-cano status
```

Setup clones the companion repository into ignored algo/, checks its Git tree,
generates .env, builds the worker, lints and runs unit tests before starting
Postgres, Grafana, listener, runner and executor. Allow a minute for the first
closed candle. The feed command prints the latest price and age, not a quote
from an open candle. A fresh worker may still be waiting for enough history.

Daily commands reuse the running `runner` container. Use `./bin/ro-cano status`
for the latest strategy decisions, `./bin/ro-cano orders my_first_algo` for
paper orders, and `./bin/maintenance health` to check the services and feed.

For optional [Telegram notifications](docs/telegram.md), run
`./bin/telegram guide`. The guide covers BotFather, chat discovery, test
messages, paper order and failure alerts, and the optional health timer.

To switch feeds after setup, use **one** of these commands:

```sh
./bin/ro-cano feed bitvavo
./bin/ro-cano feed coinbase
./bin/ro-cano feed kraken
./bin/ro-cano feed demo  # synthetic prices only
```

This saves the choice in ignored `etc/feed.toml` and recreates only the three
paper services. See [market selection and troubleshooting](docs/operations.md#data).
The Grafana **Market** selector changes the view only. In the first chart,
green dots are filled paper buys and red dots are filled paper sells. No
dots are expected while the strategy holds. **Strategy overview** shows
worker status and candle counts. Click a timestamp in **Latest decisions**
to inspect the recorded rule, indicators and order outcome. See
[how to read Grafana](docs/operations.md#read-the-price-chart).

Open http://localhost:3300/grafana/ with admin and the value printed by
`grep '^GRAFANA_PASSWORD=' .env`. For a remote server use an SSH tunnel
(`ssh -L 3300:127.0.0.1:3300 user@server`). Do not share .env. Keep a backup.
For the existing HTTPS site follow [operations](docs/operations.md).

For optional local controls, run `./bin/ro-cano console` and follow the
[private console guide](docs/console.md). No exchange keys are needed.

## Grafana links on 1.5.2

If already running 1.5.0 or 1.5.1, pull the update, restart only Grafana and
reload the dashboard. The dashboard files are mounted directly.

```sh
git pull --ff-only
docker compose restart grafana
```

This updates the dashboards without restarting paper services. For a full
upgrade, including the image version, use the setup steps below.

## Upgrade to 1.5.0

Back up first. You can upgrade directly from 1.3.0; setup applies both
the replay and reporting additions. No strategy settings need to change.

```sh
git pull --ff-only
./bin/setup
./bin/ro-cano performance --minutes 1440
```

Open **Paper performance & cycles** in Grafana. See [comparison and
position cycles](docs/operations.md#compare-paper-performance) and the
[roadmap](docs/roadmap.md). Existing fills can be compared immediately;
exact decision replay requires new decisions recorded after setup.

## Upgrade to 1.4.0

Back up, pull and run `./bin/setup` as below. The additive replay migration
keeps existing wallets for unchanged strategies and settings. New decisions
have [replay inputs](docs/operations.md#replay-a-decision); older decisions
remain visible but cannot be replayed exactly. Click a decision time in
Grafana and run the displayed command on the host.

## Upgrade to 1.3.0

Back up first. If upgrading from 1.1.0, read the [1.2.0 notes](#upgrade-to-120)
before pulling. With unchanged engine, strategies and settings, 1.3.0 does
not start new paper sessions. Run these commands from the checkout:

```sh
git pull --ff-only
./bin/setup
./bin/ro-cano history-gaps
```

The listener now tries to fill missing public history automatically when the
feed is fresh. On Kraken it can build older minutes from public trades. No keys
or manual import are needed for this attempt. Check **Have / need** and
**Wait (min)** in Grafana. A gap that cannot be verified still blocks a strategy
that needs it. See [history recovery](docs/operations.md#history-recovery)
for limits, manual repair and how to opt out.

## Upgrade to 1.2.0

This release includes the on-demand history window, strategy-owned
indicators, Telegram alerts and the Grafana strategy and decision views.
If you are already running the same engine and strategy files, the version
bump alone does not change paper sessions.

### Upgrading from 1.1.0

Back up the database and settings. Review local edits to `etc/ro-cano.toml`
before pulling; the template now selects Kraken and a 180-minute lookback
for `my_first_algo`. Preserve any custom lookbacks. For the weekly example
use 10080, or the [two-runner configuration](docs/runners.md). To retain
demo mode, create `etc/feed.toml` with `source = "demo"` before setup.
If your engine or strategy revision changes, expect a new wallet; old sessions,
orders and candles remain in the database. A switch back to a matching
market and revision can resume that market's wallet. Setup applies migration
010 for history progress and decision context. Refresh Grafana after setup.
For an older session, select its ID under **Paper session** and choose a
time range covering its decisions.

```sh
git pull --ff-only
./bin/setup
./bin/ro-cano feed
./bin/ro-cano status
```

## Upgrade notes for older installations

Review local changes first. If you installed the previous PostgreSQL Debian
image, use the [clean reinstall instructions](docs/operations.md#clean-reinstall-from-the-previous-debian-database-image)
for the disposable preview. Otherwise normal upgrades preserve the named volumes.
An upgrade that changes the paper revision starts a fresh session and retains prior
sessions. The v0.13.0 engine changed the revision. **Upgrading from v0.13.0 to v1.0.0
preserves the paper wallets and pauses** if the strategies and settings stay unchanged.
Setup applies migrations 004–010 and the restricted
console role before starting services.

algorithms.lock pins the initial strategy tree. For a deliberately reviewed paper
strategy update, use RO_CANO_ALLOW_COMPATIBLE_ALGOS=true ./bin/setup to
validate the selected pair. Use docker compose up -d for ordinary restarts.

## Guides

- [Private paper console](docs/console.md)
- [Multiple paper strategies](docs/runners.md)
- [Cookbook](docs/cookbook.md) · [Ricettario italiano](docs/ricettario.md)
- [Architecture and workflow](docs/architecture.md)
- [Compare and approve paper revisions](docs/reviews.md)
- [Offline order recovery rehearsals](docs/rehearsal.md)
- [Manual Kraken execution and recovery](docs/execution.md)
- [Optional read-only account checks](docs/accounts.md)
- [Replay benchmark and storage measurements](docs/performance.md)
- [Backup, restore drills, health and rollback](docs/maintenance.md)
- [Operations, troubleshooting and maintenance](docs/operations.md)
- [1.0 paper acceptance: two strategies, restart and recovery](docs/acceptance.md)
- [Roadmap](docs/roadmap.md)
- [Decision log](docs/decisions.md) · [Changelog](CHANGELOG.md)

## Local development

Use Python 3.12 and `uv sync --frozen` with algo/ cloned.
Run `uv run ruff check ro_cano tests algo` and
`uv run python -m unittest discover -s tests -v`. Set TEST_DSN to an empty
disposable PostgreSQL database to include integration coverage.
Regenerate the Docker requirements with
`uv export --frozen --no-emit-project --no-header --format requirements-txt > requirements.txt`.
