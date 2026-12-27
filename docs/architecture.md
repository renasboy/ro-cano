# Ro Cano architecture

![Paper services and data flow](images/architecture.svg)

In architecture.svg, the listener writes synthetic or public Kraken, Bitvavo or Coinbase one-minute
OHLCV candles. The key is source, pair and UTC close time. Missing or stale bars
block decisions. The runner reads a contiguous window and the current wallet.
A unique session and timestamp key blocks duplicate decisions. Each new decision
waits until the executor settles the previous one. The executor locks pending
rows and updates wallet and fill status in one transaction. Skipped bars or a
pause prevent the pending fill. The runner skips missed decisions after downtime.
Database restart recovery uses the same session if the revision matches.

![Testing and approval](images/promotion.svg)

In promotion.svg solid arrows show the paper workflow. Dashed arrows reserve
future live steps. No tag can place orders today. Author an isolated Python file,
check it on synthetic bars, replay retained data and compare outcomes on a
different period before activating it for paper observation. A deployment tag
must eventually pin both repositories and pass explicit human approval. A live
transition must wait until reconciliation confirms no open order and no position.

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
A missing receipt keeps funds reserved. The dashed path is future work, not
an enabled exchange connection. ro_cano/orders.py offers decimal
limit-order planning using loaded CCXT market precision and minimum/maximum
limits, and reconciliation of known client or exchange order IDs. An uncertain
response remains unresolved, including a timeout, unexpected ID, inconsistent
amount or regressing fill. A cancelled order can contain a partial fill.

The paper executor still uses ro_cano/paper.py. The rehearsal is deliberately
separate. Live execution would require account-specific credentials, durable
shared reservations, actual fee currency handling, exchange contract tests
and explicit approval. No real orders can be placed in 0.6.
