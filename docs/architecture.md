# Ro Cano architecture

![Paper services and data flow](images/architecture.svg)

In architecture.svg, the listener writes synthetic or public Kraken, Bitvavo or Coinbase one-minute
OHLCV candles. The key is source, pair and UTC close time. Missing or stale bars
block decisions. The runner supervises one process per [configured strategy](runners.md).
Each worker reads its own contiguous window and wallet. The shared executor
uses the settings stored with that session, not the current configuration.
A unique session and timestamp key blocks duplicate decisions. Each new decision
waits until the executor settles the previous one. The executor locks pending
rows and updates wallet and fill status in a separate transaction per session. Skipped bars or a
pause prevent the pending fill. The runner skips missed decisions after downtime.
Database restart recovery uses the same session if the revision matches.

The optional [paper console](console.md) uses a separate database role and
no strategy mounts. It reads a consistent snapshot of active sessions and
recent orders. Its only writes go through a session-locked function that
checks the displayed decision and allows manual pause or resume only.

![Testing and approval](images/promotion.svg)

In promotion.svg, the single-runner [review workflow](reviews.md) uses one window of
closed candles for two isolated replays. The report pins the framework, image
and strategy pair. Comparison never deploys. Explicit approval checks the
current baseline and candidate again before a paper restart. The dashed path
is future work. No tag or review can place real orders.

The images come from the matching DOT sources. Regenerate with
`for f in docs/images/*.dot; do dot -Tsvg "$f" > "${f%.dot}.svg"; done`.

## Optional account audit

![Read-only reconciliation](images/account-audit.svg)

In account-audit.svg, the account CLI reads the operator's key from standard
input and requests a single existing order. It compares the response with the
latest verified terms and cumulative quantity. A conflicting or failed read
of a tracked order records an unknown state without discarding earlier evidence.
The account container has no strategy mounts. Only its database role can
append observations. The paper services and Grafana cannot read this ledger.
See [account setup and limitations](accounts.md).

## Offline order recovery

![Order planning and reconciliation](images/order-reconciliation.svg)

In order-reconciliation.svg, solid arrows show the [rehearsal](rehearsal.md)
workflow. The mock venue uses a separate database commit. When an acknowledgement
is lost, the client can recover the receipt without sending a second request.
A missing receipt keeps funds reserved. The dashed path is not available from the rehearsal. ro_cano/orders.py offers decimal
limit-order planning using loaded CCXT market precision and minimum/maximum
limits, and reconciliation of known client or exchange order IDs. An uncertain
response remains unresolved, including a timeout, unexpected ID, inconsistent
amount or regressing fill. A cancelled order can contain a partial fill.

The paper executor still uses ro_cano/paper.py. The rehearsal is deliberately
separate. It cannot reach Kraken.

## Manual execution

The [execution CLI](execution.md) is a separate, one-shot Kraken spot tool.
A validated preview binds the account, key fingerprint and exact limit terms
to a UUID. A conditional update commits the submission claim before the
network request. A partial unique index allows at most one unresolved order.
Every refresh checks the original terms and cumulative quantity. A revision
check prevents a stale response from overwriting newer evidence. Only a
verified terminal status releases the local reservation. The trader role has
no access to the paper or audit ledgers. No strategy can call this workflow
through the runner.

The submission guard starts stopped. A short-lived manual approval binds
the account and limits to a new epoch. An operator stop advances the epoch.
The claim locks the guard and checks the daily budget after the remote reads,
then commits before any write to Kraken. Old previews are ineligible even
after re-arming. Cancellation and reconciliation are independent of approval.
