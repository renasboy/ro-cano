# Decisions · December 2026

1. Keep framework and editable algorithms in separate repositories. Ignore the
   nested algo/ checkout, pair the first release via algorithms.lock and reject
   incompatible helper APIs. Drop legacy compatibility until explicitly requested.
2. Use one PostgreSQL database for market history, wallets and pending decisions.
   One indexed series per market at one minute is about 526k rows/year. Measure
   before adding partitions, extensions or a separate queue. No old data migration.
3. Default to a deterministic paper demo. Exchange keys and real orders are out
   of scope for 0.1.0. Test actual exchange contracts before enabling live orders.
4. Use completed minutes. Both replay and paper execution fill at the following
   open. This assumption ignores latency, queue priority, partial fills, spread
   and slippage. Float calculations suit the demo only. Require decimal money
   and exchange-specific precision before any live implementation.
5. Keep Grafana read-only against trading data. CLI handles management. Do not
   expose a control API on the public host. Keep the homepage untouched.
6. Keep the familiar non-developer workflow. A new source/config/engine hash
   starts a fresh paper wallet and retains previous sessions. Never carry this
   reset rule over to live holdings.

## 0.2.0

7. Keep the public exchange adapter independent of the strategy helper. Use
   immutable closed-minute data with explicit source/symbol, strict timestamp
   validation and atomic history import. Retain the simple RSI API and expose
   Wilder RSI explicitly to avoid changing existing strategy signals.
8. Expire stale pending decisions in the paper executor. Include framework
   code in the session revision so execution changes are visible in Grafana.

## 0.3.0

9. Use explicit time windows for public historical downloads with bounded
   pagination and per-page commits. Use Kraken's official archive parser for
   data beyond its recent REST limit.
10. Share a paper-fill policy between paper execution and replay. Use adverse
    configurable slippage and minimum notional. Keep an estimate of liquidation
    value separate from marked equity. Use read-only historical windows.
11. Implement a decimal, offline spot limit-order planning and reconciliation
    contract. Do not wire private APIs until durable order intents and
    exchange-specific tests are ready.

## 0.4.0

12. Keep paper order intents and fills in PostgreSQL with the wallet update
    and decision settlement in one transaction. Add schema migrations before
    startup using the database admin connection; runtime workers do not own
    the schema. Do not fabricate old fill details.
13. Persist risk state and pause reasons by session. Risk checks use estimated
    liquidation equity and conservative UTC-day baselines. Only the operator
    can acknowledge a risk pause. Never liquidate automatically.
14. Automatically activate only validated trusted paper strategies when
    configured. Test framework candidates in a separate archive and image.
    Keep framework/schema activation under explicit operator review for preview.

## 0.5.0

15. Keep private exchange access opt-in and separate from paper trading. Use
    a temporary container with no strategy mounts, credentials on stdin and
    a dedicated PostgreSQL role. No exchange keys in the shared environment.
16. Start with explicit observation of existing limit orders rather than
    submission. Preserve the last verified state on uncertainty. Use an
    append-only revision key to reject competing writes without holding a
    database transaction during remote requests. Do not infer settlement,
    permissions or absence of open orders from this ledger.

## 0.6.0

17. Rehearse uncertain delivery without introducing a live order path.
    Commit a claim before simulated submission, keep the mock receipt in a
    separate transaction and reconcile by the original client ID only.
    A missing receipt is never an instruction to submit again.
18. Isolate each drill in a synthetic wallet. Derive balances and reservations
    from the initial funds, verified state and unique trade rows rather than
    repeatedly applying cumulative totals. Use PostgreSQL numeric values and
    a fixed test fee in quote currency. Do not mix drills with the paper
    executor or infer real exchange settlement from the simulator.

## 0.7.0

19. Compare Git strategy revisions using a single read-only snapshot and
    sequential isolated replays. Keep review reports local and separate
    from the existing backtest ledger. A comparison is not approval.
20. Require explicit selection of a content-addressed report to promote a
    reviewed paper revision. Recheck the registered baseline, framework,
    image and candidate. Keep direct and scheduled paper updates separate.
    No automatic performance ranking, Git tagging or live activation.

## 0.8.0

21. Limit the first manual execution adapter to Kraken BTC/EUR spot. Keep it
    off by default, use a separate credential file and never promote a strategy
    to live execution. A preview validates exact terms rather than resizing.
22. Commit a single-use claim before an external write. Allow one unresolved
    order per installation. Do not retry an uncertain submission or cancellation.
    Verify cumulative fills by order ID and client ID without inferring fees.

## 0.9.0

23. Require a time-limited, account-bound approval plus a new validated
    preview and per-order confirmation. Stop invalidates unclaimed previews
    without touching the exchange. Keep cancellation and recovery independent.
24. Count gross claimed notional across the installation by UTC day. Recheck
    both balance snapshots and block on open orders. Do not equate this with
    a portfolio reconciliation or promise an atomic exchange snapshot.

## 0.10.0

25. Keep one public candle feed and one paper executor, with a separate
    process, settings snapshot and wallet per strategy. Settle by session
    so an invalid order cannot roll back a different wallet's fill.
26. Keep single-strategy mode as the default. Do not allow a single-strategy
    Git review to activate a shared checkout across multiple runners.

## 0.11.0

27. Use an opt-in console published on loopback only, with a temporary access
    code and a dedicated database role. Keep it outside the worker fingerprint
    so an interface upgrade alone doesn't discard a wallet.
28. Limit controls to manual pause and resume. Lock the target session and
    check the latest decision before applying either action. Risk acknowledgement
    stays in the CLI. Never expose the account or execution ledgers.

## 0.12.0

29. Export one PostgreSQL snapshot for the full database dump and table counts.
    Only rehearse a restore in a fresh isolated cluster. Never replay a
    historical execution approval or replace the running database.
30. Check the paper services from the host. Log incidents locally by default,
    and optionally send state changes via the executor's existing bot.
31. Limit rollback to reviewed single-runner paper code. Verify the registered
    revision after recovery. Never rewind a wallet or ledger implicitly.

## 0.13.0

32. Optimize only measured replay work. Keep per-decision indicator caches,
    bounded slices and the original EMA seed rather than a running approximation.
33. Compare deterministic outputs separately from timing. Use read-only catalog
    sizes for storage and avoid changing retention or indexes without evidence.

## 1.0.0

34. Release the paper workflow without another engine change. Keep the
    v0.13.0 revision stable so the first operator can test existing sessions.
35. Record read-only evidence for the two-example demo. Check the execution
    guard through its own role, not the paper worker. This is a point-in-time
    check, not an authorization to trade or a substitute for recovery drills.

## 1.1.0

36. Default to public Kraken BTC/EUR. Keep the synthetic feed explicit.
    Select one feed for the three paper services. No keys, no automatic
    fallback and no transfer of balances between markets.
37. Plot filled paper orders from the ledger, not strategy signals. Use
    the execution candle's close timestamp and the simulated fill price.
    A dashboard filter must never change the listener or the executor.
