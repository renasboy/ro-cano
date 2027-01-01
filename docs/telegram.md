# Telegram for Ro Cano paper trading

Optional, off by default. Use a dedicated bot and a private chat. A message
can include the market, strategy, paper session, fill and fees. No exchange
credentials or live orders are involved. The executor alone receives the bot
token. The runner and listener do not need it.

## First setup

Run these commands from the checkout as the same user who runs Docker Compose.
On a fresh clone run `./bin/setup` first. It adds blank Telegram entries to
the ignored `.env` and creates the ignored `etc/notifications.toml` from
[the example](../etc/notifications.example.toml) unless a legacy bot is in use.
Neither command overwrites existing settings. To print instructions without
writing files, use `./bin/telegram guide`.

1. Run `./bin/telegram setup`. In Telegram, message [@BotFather](https://t.me/BotFather)
   with `/newbot`, follow the prompts, and save the token in the existing
   `TELEGRAM_TOKEN=` line in `.env`. Leave `TELEGRAM_CHAT=` blank on new
   installations. Keep `.env` private (`chmod 600 .env`). Never paste the
   token into a command, URL, log, or chat.
2. Open the **new bot's** chat and send `/start`. Load the new token and find
   your chat ID:

   ```sh
   ./bin/telegram apply
   ./bin/telegram chat-id --type private
   ```

   `apply` validates TOML and recreates only the executor. Run it after
   changing the token, not after changing TOML. It briefly interrupts settlement;
   avoid restarting during a pending order. The other services are left alone.
   If several IDs appear, send a unique non-secret message to the bot and use
   `./bin/telegram chat-id --match 'my unique message'`. For groups, send a
   command addressed to the bot and use `--type group` or `--type supergroup`.
   Keep the minus sign on group IDs. Discovery uses Telegram's pending updates,
   without acknowledging them, printing message bodies or choosing a recipient.
   If nothing appears, try `--wait 5` (0–8 seconds). A webhook or another
   consumer can prevent discovery. Use a dedicated bot rather than removing
   an existing webhook.
3. Edit the existing `[telegram]` section of `etc/notifications.toml`:

   ```toml
   [telegram]
   enabled = true
   chat_id = 123456789 # replace with your actual ID
   ```

   Leave the file readable by container UID 10001, like `etc/feed.toml`.
   Edit individual switches and messages below it. The executor reads the
   file on each event. No restart is required for these edits.
4. Verify the bot and deliver a test:

   ```sh
   ./bin/telegram check --offline
   ./bin/telegram check
   ./bin/telegram test
   # Or use a one-off message:
   ./bin/telegram test --message 'Ro Cano is ready, Mario!'
   ```

   The offline check validates the file only. The online check calls
   `getMe` without sending a message. The test calls `sendMessage` once,
   requires `enabled = true` and does not create an order. Confirm that
   the intended chat receives it. The commands reuse the running executor.
   For script help: `python3 -m ro_cano.ops.telegram --help` (Python 3.11+
   from the checkout; normal use needs no host Python installation).

## What gets sent

Each key in `[events]` can be set to `true` or `false`. Each corresponding
key in `[messages]` is plain text. Omitted entries use the example defaults.
The `test` message is manual only. For example, edit these existing lines:

```toml
[events]
buy_filled = true
sell_filled = true
order_rejected = false

[messages]
buy_filled = "🟢 PAPER {strategy} bought {amount} at {price} · {market} · #{session_id}"
sell_filled = "🔴 PAPER {strategy} sold {amount} at {price} · result {realized}"
```

| Event | When | Fields |
| --- | --- | --- |
| `buy_filled`, `sell_filled` | After the simulated fill commits | Session + `side`, `percentage`, `amount`, `price`, `notional`, `fee`, `realized` |
| `order_rejected`, `order_expired` | After the final order state commits | Session + `side`, `percentage`, `reason` |
| `risk_pause` | A new automatic pause commits | Session + `reason` |
| `strategy_failed`, `settlement_failed` | First decision or settlement error in a run of failures | Session + `error` (exception type only) |
| `health_alert`, `health_recovered` | A health check sees a changed problem or a return to OK | `status` |
| `test` | Manual test only | None |

Session fields: `strategy`, `session_id`, `market`, `time` (UTC, candle
timestamp for settlement, wall time for a runner error). Amount is in base
units, price, notional, fee and realized result in quote currency. The
percentage is the requested order size. Use literal braces as `{{` and
`}}`. No formatting expressions or markup. Keep text within 2,000 characters.

A signal is not a fill. No messages for holds, pending or cancelled orders,
history warm-up, backtests, or manual pauses. A rejection and risk pause can
both occur on one candle. The runner signals failures through PostgreSQL
without passing exception text or Telegram credentials. Repeated failures
are suppressed until the next successful decision or settlement respectively.
Order and failure notifications are best effort: the executor uses a bounded
in-memory queue and does not replay missed messages after an outage or restart.
Check the paper ledger and logs, not Telegram, for authoritative state.

## Health checks and systemd

Only health alerts need a schedule. Run `./bin/maintenance health` manually
or use the optional timer. Run the installer as the **non-root deployment
user** with Docker access and sudo on a systemd host. It installs an instance
of the maintenance service for this checkout, not the update or cleanup jobs.
It will not overwrite a different existing unit. Review customized units before
enabling them. For manual installation see [timers](operations.md#timers).

```sh
./bin/telegram install-timer
systemctl list-timers 'ro-cano*'
journalctl -u ro-cano@health.service -n 30
# To stop automatic checks:
sudo systemctl disable --now ro-cano@health.timer
```

Every five minutes the host checks Compose, feed, workers and settlement.
The host records the last handled status in `.health-state`, suppresses
duplicates and retries a failed health send on the next check. Disabled
events are skipped. A health check may exit nonzero when it detects a problem.
Telegram delivery needs a reachable executor; rely on local logs for a host,
Docker or executor outage. To stop all Telegram sends set `enabled = false`.

## Upgrades and troubleshooting

This release changes shared Python code. Back up before upgrading: the next
runner registration archives previous paper sessions, cancels pending paper
orders and creates new wallets. Price history is retained. Later TOML edits
do not change the strategy revision. Keep a separate private copy of settings:
the database backup does not include them.

Without `etc/notifications.toml`, older installations can still use
`TELEGRAM_TOKEN` and `TELEGRAM_CHAT` in `.env` for risk pauses and the
legacy `RO_CANO_HEALTH_TELEGRAM=true` host switch for health. To migrate,
run `./bin/telegram setup` and transfer the ID to TOML. An explicit file
takes precedence over the old switches. Check your event choices before
enabling. If a token is exposed, revoke it through BotFather, replace the
value in `.env` and run `./bin/telegram apply`.
