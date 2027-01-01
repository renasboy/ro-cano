# Paper roadmap

The first hands-on checkpoint is **1.0 in paper mode**. No exchange account
is needed for development or the acceptance run. Follow the [1.0 walkthrough
and release checks](acceptance.md). Live trading is not approved by this milestone.

| Milestone | What to verify |
| --- | --- |
| 0.9 | Manual submission approvals expire. Stop invalidates previews. Recovery works while stopped. |
| 0.10 | [Run two paper strategies](runners.md) on the same candles. Wallets, settings and pauses stay independent across restarts. |
| 0.11 | [Inspect and manage paper runners](console.md) from a private interface. No public controls or exchange keys. |
| 0.12 | [Rehearse backup, restore, update checks, rollback and health alerts](maintenance.md) against a disposable database. |
| 0.13 | [Measure replay time, storage and resource use](performance.md). Tune only measured bottlenecks. |
| 1.0 | Run the complete paper workflow from a clean installation and an upgrade. Document recovery and outstanding live checks. |
| 1.1 | Check [public prices and paper fills](operations.md#data) without exchange keys. Compare a chart marker with its ledger row and confirm that changing the market never mixes prices. |
| 1.2 | Verify dynamic history requirements, paper decision details and optional Telegram alerts. Compare the Python version, lockfile, image tags and release notes. |
| 1.3 | [Recover missing public data](operations.md#history-recovery) for a waiting strategy. Check that the gap closes without duplicating candles, changing a wallet or replaying orders. |
| 1.4 | [Replay one decision](operations.md#replay-a-decision) from Grafana using the recorded wallet, settings and exact candles. Compare a revised algo without placing orders. |
| 1.5 | [Compare paper performance](operations.md#compare-paper-performance) over one shared interval: starting and ending equity, return, realized and unrealized results, fees, drawdown and time in position. Inspect each position from first buy to full exit, including partial sales and open positions. Keep backtests separate. |
| 1.6 (planned) | Run the same strategy on multiple exchanges or pairs at once. Isolate price history, wallets, orders and health by market. Verify a feed outage on one market does not stop another. |

## Acceptance run for 1.0

1. Start a fresh demo with no exchange credentials. Confirm the execution
   guard is stopped and the paper services are healthy.
2. Check two paper strategies, run a replay, and compare the results against
   the same candle window. Inspect the decisions and fills in Grafana.
3. Pause one strategy in the private console, restart services, then confirm the other wallet
   continued independently and the pause survived the restart.
4. Run `bin/maintenance backup` and `restore-check` on a private directory. Verify the counts.
   Start the lost-acknowledgement rehearsal once, then recover the same ID twice
   and check that the fill count and balance do not change on the second read.
5. Run `bin/maintenance benchmark` and `bin/maintenance storage`.
6. Check health, update and rollback on a disposable single-runner copy.
   Record the exact framework and strategy revisions and test results.

Authenticated exchange tests are a separate gate. A passing paper acceptance
run does not approve any real orders. Keep the live path disabled until
credentials, exchange responses, fees and reconciliation have been verified.
