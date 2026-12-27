# Read-only exchange accounts · 0.5.0

Optional, one-shot checks for Kraken, Bitvavo and Coinbase Advanced spot markets.
The default demo needs no account. Neither these commands nor the paper runner
can place, edit or cancel an order. The account ledger is not a trading wallet.

## Before connecting

1. Run `./bin/setup`. The migration creates a separate PostgreSQL role and
   appends AUDIT_PASSWORD to an existing .env if needed. Keep that file private.
2. Create a dedicated **read-only** exchange key restricted to account balance
   and order queries. Disable trading, transfers and withdrawals. Restrict its
   IP if supported. Check permissions on the exchange itself: a successful read
   cannot prove that write permissions are absent.
3. Create the local config outside the checkout. Do not copy real keys into
   `etc/`, `algo/`, Git, .env, command arguments, chat or tickets.

```sh
install -d -m 700 ~/.config/ro-cano
test -e ~/.config/ro-cano/account.toml || \
  install -m 600 etc/account.example.toml ~/.config/ro-cano/account.toml
vi ~/.config/ro-cano/account.toml
./bin/account check
```

Set `account` to a unique local label, `venue` and the spot symbol to the
market you want to inspect. Never reuse an account label for a different
account at the same exchange. `api_key` is the key identifier and `secret`
is the corresponding secret. For a multiline Coinbase key use a TOML
multiline literal string and retain the original line breaks. The wrapper
requires a regular file owned by the caller with mode 0600. The keys are
passed on standard input to a temporary container without checkout mounts.
Docker access is privileged: trust the host, image and operators.

- [Kraken API permissions](https://docs.kraken.com/exchange/guides/rest/api-keys):
  Query Funds plus Query Open Orders & Trades and Query Closed Orders & Trades.
- [Bitvavo order lookup](https://docs.bitvavo.com/docs/rest-api/get-order/):
  use read access to balances and orders.
- [Coinbase Advanced Trade](https://docs.cdp.coinbase.com/coinbase-app/advanced-trade-apis/overview):
  use a key with view access only and the correct portfolio.

The account check shows only the two configured currencies. Missing fields are
null, not zero. It does not store balances. Keep output private. The live
endpoints, authentication and Docker startup still need testing on your server;
the shipped tests exercise sample data, not a funded account.

## Observe an existing order

Use an **existing exchange order ID** for the selected pair, not a client
ID or paper decision. Do not create an order just to test this.

```sh
./bin/account watch ORDER_ID
./bin/account sync
./bin/account list
./bin/account history ORDER_ID
```

- `watch` fetches one existing spot limit order and records a verified first
  observation, or refreshes an already tracked one. Unsupported orders or
  ambiguous first reads are not registered.
- `sync` refreshes only tracked open, partially filled or uncertain orders for
  the configured account and market. This is manual, not a background poller.
  It does not discover untracked orders. Recheck a terminal order with `watch`.
- `list` and `history` read the local ledger without exchange keys. They show
  the latest observation per order or all revisions for the supplied ID across
  accounts. An empty list does not prove that the exchange has no open orders.

Each successful read appends a numbered observation. An unavailable or
inconsistent order read for a tracked order appends an `unknown` result,
retaining the last verified state and cumulative filled quantity. A cancelled
order can still contain a partial fill. A later valid report cannot regress the
filled quantity or reverse an already verified terminal state. A concurrent
writer cannot overwrite a revision. Inspect the exchange directly if a read
fails, and rerun after resolving the discrepancy. A failure before order
lookup, such as a login failure, leaves previous observations unchanged;
always check their timestamps. Failed checks exit nonzero.

This is an audit of **cumulative quantities**, not fills, fees or settlement.
CCXT can normalize numeric values before decimal conversion and may omit the
client order ID. The ledger does not store raw responses, API secrets or
other balances. It is separate from Grafana and paper cleanup. Include it in
private backups and manage retention deliberately. For key rotation, revoke
the old key on the exchange and replace the local file. No runner restart is
needed. The account controls cannot enable live trading.
