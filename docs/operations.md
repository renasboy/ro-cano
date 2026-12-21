# Operator notes

## First checks

Run `docker compose ps`, `docker compose logs --tail=80 listener runner executor`
and `./bin/ro-cano status`. Grafana and PostgreSQL use named volumes. Stop with
`docker compose down`, restart with `docker compose up -d`. Avoid down -v.
Keep .env private. Changing the generated passwords after initialization does
not change stored accounts. Use `docker compose exec -T db pg_dump -U postgres -Fc ro_cano > backup.dump`
outside the checkout and store backups privately. Check free disk before long runs.

## Data

Set source = "kraken" and lookback = 180 in etc/ro-cano.toml for my_first_algo.
Then run `docker compose up -d --force-recreate listener runner executor`.
Kraken uses CCXT public OHLCV only. It can supply roughly 720 recent minutes,
so a weekly window requires a week of collection. Use 10080 for the weekly
example and synthetic data for immediate testing. Historical import is pending.
The feed polls every 20 seconds and uses UTC host time. Keep the host clock synced.
Only change symbol for actual exchange feeds. Demo is a generated curve.

Pause or resume with `./bin/ro-cano pause my_first_algo` and
`./bin/ro-cano resume my_first_algo`. These affect one paper session.
Status shows the latest decision, not a process health check. Look at its timestamp.
A short gap at startup is normal. After changing strategy names old sessions may
still show in status. Only the configured runner makes new decisions.

Replay retained candles with `./bin/ro-cano backtest my_first_algo --minutes 120`
or `./bin/ro-cano backtest my_first_algo --start 2026-10-01 --end 2026-10-05`.
Dates are UTC boundaries. Include extra warmup history before the first date.
Limit 366 days. Start small on a low-memory host. A full year at 10080 bars
per decision is expensive. Example demo seed gives 360 minutes after warmup.
Drawdown uses peak equity. Buy-and-hold includes entry fee. Neither result
deducts a final liquidation fee for unsold units. Reports remain in PostgreSQL.

Optional Telegram alerts use TELEGRAM_TOKEN and TELEGRAM_CHAT in .env.
Recreate executor after editing. Only the executor receives them. Falling
below minimum_value in combined cash and marked units net of sale fee pauses
the session even if Telegram fails. Delivery is best effort. Never give these
containers exchange credentials.

## www.demofinance.com

No remote configuration is changed. The default SSH tunnel is sufficient.
For an existing host Nginx TLS virtual server, first review current Grafana
security patches and restrict access to trusted users at the proxy. Set
ROOT_URL=https://www.demofinance.com/grafana/ in .env, recreate Grafana with
`docker compose up -d --force-recreate grafana`, include deploy/grafana.nginx
inside the matching server block and check with nginx -t before reload.
The root path is untouched. Database has no published port. Management stays
on the CLI over SSH. No web management endpoint is installed.

## Updates

From a GitHub installation, run `./bin/update --check`. The timer only
fetches and compares. Review both diffs and choose a trusted 40-character strategy
commit from origin/main. Run `./bin/update --paper COMMIT` with a running runner.
A clean algo checkout is required. The script tests an isolated archive without
network or database credentials, lints the installed framework and candidate,
then recreates the runner only if its file or helper contract changed.
Logs append to update.log or RO_CANO_LOG. Set host logrotate for that file.
A failed preflight keeps the checkout. Failed session registration triggers a
file rollback. Inspect wallets afterward because a new session may exist.
For manual rollback repeat with a prior reachable SHA. Keep both example files
for smoke tests. Do not run simultaneous local edits. Framework upgrades require
manual review and rebuild. The script does not install framework changes.
The environment trusts installed Python code. Validation is no security audit.

## Timers

Edit User and WorkingDirectory plus ExecStart in deploy/ro-cano@.service
for the actual Docker user and checkout. That account must already have Docker
access. Adjust OnCalendar in the two .timer files as desired, then install.

```sh
sudo install -m 644 deploy/ro-cano@* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ro-cano@cleanup.timer ro-cano@update.timer
systemctl list-timers 'ro-cano*'
journalctl -u ro-cano@update.service
```

Cleanup removes candles older than retention_days across feeds. Default 1825
days. Sessions, reports and decisions are retained. The timers are optional.
