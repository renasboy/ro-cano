# Ro Cano · v1.0.0

A paper trading lab for one-minute BTC/EUR strategies. Run one or more
strategies, replay a period and inspect decisions in Grafana. Optional read-only
account checks are separate from paper trading. The optional Kraken execution tool is
manual and disabled by default. No strategy can trade live.

For the first hands-on test with two strategies, follow the [1.0 paper walkthrough](docs/acceptance.md).
The commands below start a single strategy.

## First run on Debian amd64

Install Git, OpenSSL, Docker Engine and the modern Docker Compose plugin.
Use an account that can run Docker. Builds and pulls need internet access.
Run from your chosen installation directory with umask 022.

```sh
git clone https://github.com/renasboy/ro-cano.git
cd ro-cano
./bin/setup
./bin/ro-cano status
./bin/ro-cano backtest my_first_algo --minutes 300
```

Setup clones the companion repository into ignored algo/, checks its Git tree,
generates .env, builds the worker, lints and runs unit tests before starting
Postgres, Grafana, listener, runner and executor. Allow a minute for data.
Demo prices are synthetic. Expect one new decision per minute. Paper fills
appear once the next candle closes. A hold or an empty chart at startup is normal.

Open http://localhost:3300/grafana/ with admin and the value printed by
`grep '^GRAFANA_PASSWORD=' .env`. For a remote server use an SSH tunnel
(`ssh -L 3300:127.0.0.1:3300 user@server`). Do not share .env. Keep a backup.
For the existing HTTPS site follow [operations](docs/operations.md).

For optional local controls, run `./bin/ro-cano console` and follow the
[private console guide](docs/console.md). No exchange keys are needed.

## Upgrade from 0.1.0–0.13.0

Review local changes first. If you installed the previous PostgreSQL Debian
image, use the [clean reinstall instructions](docs/operations.md#clean-reinstall-from-the-previous-debian-database-image)
for the disposable preview. Otherwise normal upgrades preserve the named volumes.
An upgrade that changes the paper revision starts a fresh session and retains prior
sessions. The v0.13.0 engine changed the revision. **Upgrading from v0.13.0 to v1.0.0
preserves the paper wallets and pauses** if the strategies and settings stay unchanged.
Back up before upgrading. Setup applies migrations 004–009 and the restricted
console role before starting services.

```sh
git pull --ff-only
./bin/setup
./bin/ro-cano history-status
./bin/ro-cano status
```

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

For local development use Python 3.12 and `uv sync --frozen` with algo/ cloned.
Run `uv run ruff check ro_cano tests algo` and
`uv run python -m unittest discover -s tests -v`. Set TEST_DSN to an empty
disposable PostgreSQL database to include integration coverage.
Regenerate the Docker requirements with
`uv export --frozen --no-emit-project --no-header --format requirements-txt > requirements.txt`.
