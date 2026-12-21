# Ro Cano · v0.1.0

A paper trading lab for one-minute BTC/EUR strategies. Edit a single Python
function, replay a period and inspect decisions in Grafana. No private exchange
API, real orders, legacy algorithms or production promotion in this release.

## First run on Debian amd64

Install Git, OpenSSL, Docker Engine and the modern Docker Compose plugin.
Use an account that can run Docker. Builds and pulls need internet access.
Put both bundles in the same folder and run from that folder with umask 022.

```sh
git clone ro-cano.bundle ro-cano
cd ro-cano
./bin/setup
./bin/ro-cano status
./bin/ro-cano backtest my_first_algo --minutes 300
```

Setup clones the companion bundle into ignored algo/, checks its Git tree,
generates .env, builds the worker, lints and runs unit tests before starting
Postgres, Grafana, listener, runner and executor. Allow a minute for data.
Demo prices are synthetic. Expect one new decision per minute. Paper fills
appear once the next candle closes. A hold or an empty chart at startup is normal.

Open http://localhost:3300/grafana/ with admin and the value printed by
`grep '^GRAFANA_PASSWORD=' .env`. For a remote server use an SSH tunnel
(`ssh -L 3300:127.0.0.1:3300 user@server`). Do not share .env. Keep a backup.
For the existing HTTPS site follow [operations](docs/operations.md).

## Install from GitHub instead

```sh
git clone https://github.com/renasboy/ro-cano.git
cd ro-cano
./bin/setup https://github.com/renasboy/ro-cano-algos.git
```

The two install paths use identical tracked files. GitHub and bundle commits
have independent histories. For ongoing development or upstream checks use
fresh GitHub clones. The bundles are standalone snapshots with local tags.
Do not merge the two histories. algorithms.lock pins the companion Git tree
rather than the commit metadata. Use setup for initial installation only.
Once installed use docker compose up -d to restart services.

## Guides

- [Cookbook](docs/cookbook.md) · [Ricettario italiano](docs/ricettario.md)
- [Architecture and workflow](docs/architecture.md)
- [Operations, troubleshooting and maintenance](docs/operations.md)
- [Decision log](docs/decisions.md) · [Changelog](CHANGELOG.md)

For local development use Python 3.12 and `uv sync --frozen` with algo/ cloned.
Run `uv run ruff check ro_cano tests algo` and
`uv run python -m unittest discover -s tests -v`. Set TEST_DSN to an empty
disposable PostgreSQL database to include integration coverage.
Regenerate the Docker requirements with
`uv export --frozen --no-emit-project --no-header --format requirements-txt > requirements.txt`.
