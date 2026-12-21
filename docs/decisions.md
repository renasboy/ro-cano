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
