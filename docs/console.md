# Private paper console

Run `./bin/setup` first. The console is optional. It doesn't start with the
runner or Grafana, and it's not part of the public website.

```sh
./bin/ro-cano console
```

Open **http://127.0.0.1:3400/** on the same machine and paste the access code
printed in the terminal. Use that exact address, not `localhost`. For a remote
installation, keep the console running on the server and open a second terminal
on your computer:

```sh
ssh -N -L 127.0.0.1:3400:127.0.0.1:3400 user@server
```

Use the same URL on your computer. Don't forward the port publicly, add a
reverse proxy, or share the access code. Use a trusted host and Docker network.
The browser holds the code in memory, not in the URL, cookies or local storage.
**Lock** clears the current page. Stop the console with Ctrl+C to invalidate
the code for everyone. This does not stop or pause a runner.

## Inspect and control

- Each card shows an active paper session with stored settings, latest decision,
  balances, last candle and worker heartbeat. Expand the card for the five
  most recent paper orders. Equity is from the last decision, not a live quote.
  A worker can be online while paused or waiting for market data. A session on
  a previous market can remain active without a recent heartbeat.
- Confirm **Pause** to cancel pending orders for that session and mark unfinished
  decisions processed. Other wallets are unaffected. A fill committed before the
  pause takes the session lock is not reversed. **Resume** permits new decisions
  only. It doesn't reopen cancelled orders.
- If a session was replaced, a newer decision arrived, or the pause state
  changed, the console can reject the action. Refresh and review the current
  state. If the connection drops during a change, check `./bin/ro-cano status`
  before retrying. Risk pauses require a separate [CLI review](runners.md).
- To check isolation, start the [two examples](runners.md), pause one and leave
  the other running. Verify both wallets and the order history, restart the
  runner, and check that the pause survives. Resume only the manually paused one.

## Access boundaries

Setup generates `CONSOLE_PASSWORD` for the PostgreSQL role `paper_console`.
It's not the browser code. The role reads two views and can call one function
that locks an active paper session before changing its pause state. It has no
direct table access, no exchange credentials and no mounted strategy files.
It cannot submit orders, change settings, reset risk limits or manage accounts.
The interface is for a trusted operator, not a multi-user service.

The console is a separate package so that installing v0.11.0 over v0.10.0
doesn't change the paper revision or replace wallets. The core schema stays
at 009. `bin/migrate` also installs `deploy/console-role.sql`. On an upgrade,
use `./bin/setup` to add missing credentials and recreate the database container
before applying grants. Keep the existing database volume and .env together.
