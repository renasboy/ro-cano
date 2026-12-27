# Order recovery rehearsals

Run these drills after `./bin/setup`. They use a temporary container and
the existing PostgreSQL server. No keys, exchange requests, algorithm files
or new background services. Each drill gets a new synthetic BTC/EUR wallet,
independent of the running strategy, paper ledger and account audit.

## Recover a lost acknowledgement

```sh
./bin/ro-cano rehearse timeout --stop-after-send
./bin/ro-cano rehearsals
./bin/ro-cano recover CLIENT_ID
./bin/ro-cano recover CLIENT_ID
```

Replace CLIENT_ID with the UUID printed in the first command. The first
command deliberately stops after the simulated venue accepts the order.
The last line should show `unknown`, `awaiting_receipt`, zero recorded fills
and 100.1 EUR reserved. You can close the terminal and recover later.

Both recoveries should return `filled`, two fills, 0.099 EUR in fees,
900.901 EUR free, 2 BTC free and no reservation. The second recovery does
not add another fill or charge another fee. It only refreshes the timestamp.
For a single-command demonstration omit `--stop-after-send`:

```sh
./bin/ro-cano rehearse timeout
```

Output is one JSON object per stage. Decimal balances are strings to retain
their precision. `rehearsals` lists the latest 50 runs. Grafana's **Order
recovery rehearsals** panel shows the latest 25. No bank or exchange balances
are shown there.

## Other scenarios

| Command after `./bin/ro-cano` | Expected result |
| --- | --- |
| `rehearse filled` | Acknowledgement received, two fills booked once. |
| `rehearse partial-cancel --side sell` | 0.4 BTC filled, 0.6 BTC reserved until the cancellation is verified, then released. |
| `rehearse rejected` | No fill, the full reservation is released. |
| `rehearse missing` | No acknowledgement or receipt. State stays unknown and 100.1 EUR stays reserved. Exit code 2 is intentional. |

Use `--side buy` (default) or `--side sell` in any scenario. Exit code 0
means the scenario ran as intended, including a deliberate interruption;
1 indicates an operational error, and 2 an unresolved lookup. A new
`rehearse` creates a **different** wallet. Use `recover` to revisit an
existing one. A missing receipt is not evidence that an order was rejected.
There is no automatic resubmission or forced release.

## What is tested

The fixture starts with 1 BTC and 1,000 EUR. The synthetic limit is 100 EUR
for 1 BTC, with a fixed 0.1% quote-currency fee. Simulated fills improve the
limit to 99 EUR on buys or 101 EUR on sells. These are test inputs, not
exchange prices or forecasts.

1. The intent and reservation are persisted before the mock submission.
   Only one caller can change a pending intent to awaiting a receipt.
2. The mock venue commits a separate receipt. A lost acknowledgement leaves
   the order unresolved even if the receipt exists. A recovery reads by
   client ID only and cannot send an order.
3. Reconciliation locks the intent and checks identifiers, side, quantity,
   limit, cumulative fills and fee currency. It rejects missing or changed
   trades. New fills and verified state commit together or roll back together.
4. The status view derives the free and reserved funds from starting balances
   and unique fills. An inconclusive read retains the last verified state.

The simulated venue and the order ledger use the same PostgreSQL instance,
with separate commits. This tests recovery logic, **not** real exchange
delivery guarantees, network outages or the loss of the database itself.
No account permissions, strategy performance or trading readiness are
inferred. The mock assumes complete trade snapshots and quote fees; real
venues need separate tests for incomplete pages, fee currencies and IDs.
Rehearsal history is retained independently of candle cleanup.
