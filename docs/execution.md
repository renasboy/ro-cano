# Manual Kraken execution · 0.9.0

**Experimental, disabled by default.** Only Kraken BTC/EUR spot limit orders.
The paper runner, strategy reviews, scheduled updates, rehearsals and
`bin/account` cannot submit orders. This is not a live strategy runner.
No authenticated Kraken or production Docker tests have been run.

## Setup and validation

Run `./bin/setup` to apply migration 008. The one-shot execution container has
no mounts, no logging driver and a separate PostgreSQL role. It reads a private
file on stdin. Keep the existing audit key read-only. Use a separate key for
this tool, restricted to balance queries, open and closed order queries,
order creation/validation and cancellation. Disable withdrawals, transfers and
unneeded permissions. Restrict its IP where supported. Don't share this key
with other programs or put it in .env, Git, chat or command arguments.

```sh
install -d -m 700 ~/.config/ro-cano
test -e ~/.config/ro-cano/execution.toml || \
  install -m 600 etc/execution.example.toml ~/.config/ro-cano/execution.toml
vi ~/.config/ro-cano/execution.toml
./bin/execution list
```

Set a unique account label, credentials, a positive `max_order_eur`,
`max_daily_eur` (at least the per-order cap) and a `fee_buffer` fraction.
Use quoted decimal strings for all three. Existing 0.8 files without a
daily cap can still sync and cancel, but cannot arm. The cap applies to
price × amount, excluding fees. The buffer is added to the buy-side balance
check. Kraken's quote-fee preference is not a guarantee of fee currency.
Leave `enabled = false` for validation. With no file, list, show, status and stop work.

```sh
./bin/execution preview buy AMOUNT PRICE
./bin/execution show CLIENT_ID
```

Substitute your own BTC quantity and EUR price, without exponents. Use
`sell` for the other side. The preview rejects invalid precision, below-minimum
orders, insufficient available funds or a breached cap. It never rounds or
resizes the request. Kraken's AddOrder validation flag is set to true; this is
an authenticated request, not an offline simulation. A valid preview returns
a client UUID, not a Kraken transaction ID. It does not reserve funds or
guarantee execution. Inspect the account, side, quantity, price and notional.

## Stop and approval

```sh
./bin/execution status
./bin/execution stop
```

Both commands work without exchange credentials. The guard starts stopped.
Stop invalidates previous previews, including ones being checked at Kraken,
and blocks new submission claims. It cannot retract a claim already committed,
cancel an exchange order, or stop another program. If a submission was in
progress, check the ledger and Kraken. Sync and explicit cancellation remain
available under their usual rules. On a database or Docker failure, use the
exchange directly rather than assuming a local stop succeeded.

With `enabled = true`, `./bin/execution arm ACCOUNT` requires typing
`arm ACCOUNT` for the configured label. It checks Kraken for open orders
and reads both balances. Approval lasts 15 minutes on the database clock.
It is bound to the account, key fingerprint, fee buffer and both limits.
Create a **new preview after arming**. A preview made while stopped is
validation-only. Re-arming invalidates earlier previews. No approval is
issued while the local ledger has an unresolved order.

The daily limit counts the full EUR notional of every claimed buy or sell in
this database since midnight UTC, including uncertain and cancelled attempts.
It is not a loss limit, a fee limit or a portfolio valuation. It does not
cover orders placed elsewhere. Re-arming does not reset the total.

## Explicit actions

**The following two commands can affect real funds.** They require
`enabled = true` in the private file and a typed confirmation on the controlling
terminal. Keep the flag false unless you intend to use these actions.

- `./bin/execution submit CLIENT_ID` sends the exact preview once. The same
  account and API key must be used within five minutes. The tool rechecks the
  market, limits and balance, then commits the claim before sending.
  It requires a current approval, both BTC and EUR balance entries, unchanged
  totals and holds since preview, and no open orders on the Kraken account.
  These separate reads are not an atomic exchange snapshot. A change after
  the final check is still possible. The order is good until cancelled; it
  can execute immediately. Neither closing the
  terminal nor disabling the flag cancels it.
- `./bin/execution cancel CLIENT_ID` checks the current order before sending
  one cancellation request. It only targets a verified open or partial order
  from this ledger. A cancellation response is not proof of settlement.
  If the order has already filled, no cancellation is sent.

## Recovery

```sh
./bin/execution list
./bin/execution show CLIENT_ID
./bin/execution sync CLIENT_ID
./bin/execution sync CLIENT_ID --remote-id KRAKEN_TXID
```

List shows the latest 50 local records. Show and list need no exchange keys.
Sync is read-only at Kraken and works with execution disabled. If the
acknowledgement never arrived, look up the client ID at Kraken and supply the
matching Kraken transaction ID. The tool checks both IDs, side, pair, limit,
quantity and cumulative fills. A cancelled order may be partially filled.
Missing, contradictory or regressing data never overwrites the last verified
fill. Exit 2 means the result is uncertain or cancellation is not confirmed;
exit 1 means an operation failed. After any interruption or error, check the
ledger and Kraken directly. **Do not resubmit or repeat a cancellation.**

One unresolved order blocks other submissions across this database. An order
with no verifiable receipt can remain blocked indefinitely. There is no
force-release command. If the order is still open after a failed cancellation,
manage it directly at Kraken and sync again. If the original key is unavailable
or no order can be found, resolve the discrepancy with Kraken before any
further execution. Never clear or restore the database to bypass this check.
Keep private backups and reconcile any restored ledger against Kraken first.

The reservation is a local estimate for the remaining amount, not a hold
on exchange funds. No automatic polling, individual fill accounting, actual
fee settlement, automatic cancellation or full portfolio reconciliation is provided. Paper risk controls do not apply here.

Kraken references: [Add Order](https://docs.kraken.com/api-reference/trading/add-order),
[Cancel Order](https://docs.kraken.com/api-reference/trading/cancel-order),
[Query Orders](https://docs.kraken.com/api-reference/account-data/query-orders-info),
[Open Orders](https://docs.kraken.com/api-reference/account-data/get-open-orders),
[Extended Balance](https://docs.kraken.com/api-reference/account-data/get-extended-balance),
[Asset Pairs](https://docs.kraken.com/api-reference/market-data/get-tradable-asset-pairs).
