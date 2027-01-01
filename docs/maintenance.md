# Maintenance and recovery drills

Run these commands from a trusted checkout after `./bin/setup`. The paper
services can keep running during a backup. A restore check never replaces the
running database, and a strategy rollback never rewinds the database.

## Backup and verify

Choose a **new directory** outside the repository on private storage. Its
parent must exist. Use the same directory for the restore test.

```sh
umask 077
mkdir -p "$HOME/ro-cano-backups"
backup="$HOME/ro-cano-backups/$(date -u +%Y%m%dT%H%M%SZ)"
./bin/maintenance backup "$backup"
./bin/maintenance restore-check "$backup"
```

The backup holds a read-only PostgreSQL snapshot while `pg_dump` writes
`database.dump` and the exporter counts the 12 application tables. The last
file written is `SHA256SUMS`, covering the archive and `counts`. An interrupted
run can leave an incomplete directory. Do not reuse it. Check disk space first:
the read transaction holds old row versions until the dump and counts finish.

The archive contains **private database data**, including the audit and manual
execution ledgers. Encrypt off-host copies and restrict access. Checksums
detect damage, not tampering. Restore only trusted archives. The dump does not
include PostgreSQL role passwords, .env, private credential files, strategy
checkouts, local settings or Grafana's volume. Keep the required configuration,
revision IDs and credentials separately. Never commit backups or secrets.

The rehearsal checks both hashes before starting a fresh PostgreSQL 17 container
with no network, published ports, source credentials or persistent storage.
It requires the local `postgres:17-alpine` image and enough memory for the
restored cluster and temporary files. It restores in one transaction without
owners or grants, checks schema 009, the application views and ledger
invariants, clears the copied execution approval, and compares counts.
The container is discarded on exit. This verifies data and structure, not
role provisioning, all row values or a complete disaster recovery. Do not
start a trader against a restored snapshot. A historical ledger can be missing
later orders and is not authoritative for an exchange.

## Start fresh without losing prices

This is **optional**, never part of setup or automatic maintenance. After
a successful `./bin/setup`, back up first if you need the paper history.
Do not run a deployment, backtest or another maintenance task at the same time.

```sh
./bin/maintenance reset-paper --confirm
./bin/ro-cano status
./bin/ro-cano feed
```

This permanently clears **all markets'** paper sessions, including wallets,
pauses, orders, decisions and backtest reports. It does not sell positions.
The listener keeps collecting prices. Candles, account observations, manual
execution and rehearsal ledgers, schema versions, Grafana and settings are
untouched. Session IDs keep increasing to prevent reuse of old links.

The command validates the strategies, stops only the runner and executor and
clears the four paper tables in one transaction without cascading. New wallets
start at their configured capital. If the reset fails after stopping services,
inspect the error before restarting. If it reports a committed reset but the
restart fails, fix the configuration and run
`docker compose up -d --no-deps runner executor` instead of resetting again.

Do **not** use `cleanup` for this: it prunes candles under the retention rule.
Do not remove the database volume.

## Health alerts

```sh
./bin/maintenance health
```

The command prints the current step to stderr. Each Docker call has its own
15-second limit and a two-second grace period before forced termination.
Ctrl+C stops the host check without stopping the services. If an earlier
check was suspended with Ctrl+Z, use `jobs -l` in the same shell and end
only that stopped job (e.g. `kill -KILL %1` for job 1). Do not remove the lock file.

The command exits nonzero and reports problems locally if Compose is
unavailable, a required service is down, or the database probe fails.
The probe compares the active roster and revision with the running configuration,
checks the 90-second heartbeat, and reports missing, future or stale candles.
It flags decisions more than three minutes behind the feed and unfinished
decisions older than three minutes. A risk pause raises an alert. A manual
pause does not, and a new runner without a first decision can still be warming
up. The check is not a guarantee of progress or exchange availability.

For recurring checks install the [optional timer](operations.md#timers) and
enable `ro-cano@health.timer`. It runs every five minutes. Inspect
`journalctl -u ro-cano@health.service`. Stop the timer during planned outages.

To also send changes to Telegram, configure the existing executor bot and set
`RO_CANO_HEALTH_TELEGRAM=true` in the maintenance environment. Alert labels
include strategy names, not wallets, balances or credentials. The host records
the last successfully sent state in `.health-state`, suppresses duplicate
messages, retries failed sends on the next check and sends one recovery notice.
Delivery depends on the executor being reachable; use local logs for a host,
Docker or executor outage. Do not enable this if you want local-only alerts.

## Update and rollback rehearsal

Use a disposable checkout with a single paper strategy and no live credentials.
Record the current strategy SHA, run the check and review both upstreams.

```sh
prior=$(git -C algo rev-parse HEAD)
./bin/update --check
./bin/update --paper CANDIDATE_SHA
./bin/maintenance health
RO_CANO_AUTO_PAPER=false ./bin/update --rollback "$prior"
./bin/maintenance health
./bin/ro-cano status
```

Replace `CANDIDATE_SHA` with a reviewed full commit ID from the trusted upstream.
The check fetches both histories and reports up-to-date, fast-forward,
local-ahead or diverged. It does not activate anything. Rollback requires a
clean checkout, a prior ancestor reachable from upstream main, and automatic
mode off. Disable any scheduled automatic update before rolling back, or the
timer may apply the newer strategy again. Multi-runner Git activation remains
blocked. Framework and database changes are not rolled back by this command.

The updater tests the target offline and checks the registered paper revision
after a restart. If activation fails it tries to restore and verify the prior
runner, but still exits nonzero. On `ROLLBACK FAILED`, inspect the checkout,
container logs and session state. A reverted checkout is not proof of a healthy
runner. A revision switch can archive a session and create a fresh wallet;
review the ledger instead of assuming balances were restored.
