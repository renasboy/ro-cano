# Ro Cano 1.0 · Paper walkthrough

Use a **disposable installation** with synthetic BTC/EUR candles. No exchange
account or API keys are needed. Do not mount real credentials. The two examples
have separate paper wallets and share a feed. They may hold rather than trade.

## Start the two examples

On a fresh Debian amd64 host, install Git, OpenSSL, Docker Engine and the
Docker Compose plugin. Use a private directory and a trusted Docker network.
Do not start a second copy alongside an existing installation: the Compose
project name, volumes and ports would overlap.

```sh
git clone https://github.com/renasboy/ro-cano.git
cd ro-cano
printf 'source = "demo"\n' > etc/feed.toml  # 1.1+; keep the disposable run offline
cp etc/runners.example.toml etc/runners.toml
./bin/setup
./bin/execution status
./bin/ro-cano check --all
./bin/maintenance health
./bin/ro-cano status
```

Check for `armed: false`, `armed_until: null` and `unresolved: false`. If not
stopped, do not continue. See [execution and recovery](execution.md).
Wait for both strategies to have a decision timestamp (`t`). Allow a minute
for startup. If a runner is missing, see [runner configuration](runners.md).

## Compare and record

```sh
./bin/ro-cano backtest-compare my_first_algo,boring_but_safe --minutes 300
./bin/acceptance
```

Compare the two reports' start and end times. The examples use different
lookbacks (180 and 10,080 candles) but the same five hours of decisions.
The comparison **writes** replay reports. The acceptance command only reads.
It checks that the services are running, the guard is stopped, the demo workers
are healthy and the latest reports for the active revisions share a window.
It prints JSON with the checkout commits, session IDs, revisions, pause flags
and Unix timestamps. Save it privately outside the checkout if needed.

The guard and paper checks happen separately. The checkout commits identify
the files on the host, not a verified image digest. Run setup after changing
code. A manual pause is allowed; a risk pause fails the check. A missing
report or a different window means you should repeat the comparison.
This command expects clean Git checkouts and the two-example demo, not a
custom roster. For other configurations use `./bin/maintenance health`.

## Test the private controls

1. Run `./bin/ro-cano console` and use the [private console guide](console.md).
   Open http://127.0.0.1:3400/ and use the code printed in the terminal.
2. Pause `my_first_algo`. In a second terminal run `./bin/ro-cano status`,
   then `docker compose restart runner`. Allow a minute for the next candle.
3. Check that the paused session kept its ID, settings and wallet. The other
   runner should have a newer decision; it need not have made a trade.
   Run `./bin/acceptance` to record the pause, then resume the paused runner.
4. Open http://localhost:3300/grafana/ as described in the [README](../README.md).
   Compare the latest decisions and any fills against `./bin/ro-cano orders`.
   Use SSH tunnels for a remote host. Never share the access code or .env.

## Recovery and upgrades

Follow the [backup and restore drill](maintenance.md#backup-and-verify) in
a new private directory. Verify the restored table counts without replacing
the running database. Run the [lost acknowledgement rehearsal](rehearsal.md)
once and recover the same client ID twice. Compare fills, fees and balances:
the second recovery must not apply another fill.

```sh
./bin/maintenance benchmark --minutes 300 --repeat 1
./bin/maintenance storage
```

For the historical **0.13.0 → 1.0.0** test only, back up first and record `./bin/ro-cano status`.
Keep the existing roster, strategies, .env and database volume. Run
`git pull --ff-only` and `./bin/setup`. Compare session IDs, revisions,
settings, wallets and pauses. A running strategy can settle a new paper fill
during this interval. Do not replace a single-runner configuration just to
pass the two-runner check. Exercise [update and rollback](maintenance.md#update-and-rollback-rehearsal)
on a separate disposable single-runner copy.

For 1.2.0, follow the [upgrade notes](../README.md#upgrade-to-120) instead.

## What was verified for 1.0.0

- 108 tests passed with Python 3.12 and disposable PostgreSQL 16. The clean
  and 0.13.0 upgrade runs used real paper workers, synthetic candles and
  controlled paper buys. Both preserved the two sessions and the manual
  pause across restart. The console HTTP API rejected unauthenticated access
  and accepted authenticated pause and resume.
- The backup and restore drill matched counts. Repeated recovery preserved
  the two simulated fills and balances. Dashboard queries ran as the
  read-only role.
- Docker was unavailable. The tests used local processes and stand-ins for
  Docker commands. **Still to verify on the target host:** Compose startup
  with PostgreSQL 17, Grafana rendering and browser controls. No exchange
  connection or live order was tested. Keep real execution disabled.
