# Replay performance and storage

After setup, run the benchmark on a trusted checkout. It runs without a network
or database, reads the two bundled strategy files and writes no reports.

```sh
./bin/maintenance benchmark
./bin/maintenance benchmark --minutes 10080 --repeat 1
./bin/maintenance storage
```

For a local Linux virtual environment use `python -m ro_cano.ops.benchmark`.
The benchmark accepts 1–10,080 scored minutes and 1–5 repetitions. It uses
a fixed synthetic sequence starting at Unix time 1800000000, one minute per
bar. The RSI example uses 180 warmup bars; the weekly example and an indicator
probe use 10,080. All three score the same closing minutes. The probe reads
the indicators and holds. These are fixed test settings (1000 starting cash,
0.004 fee, other replay defaults), not an installation's runner configuration.

The median wall and process CPU times cover replay only, excluding input
generation, loading and JSON serialization. Peak RSS is for the entire Linux
process in KiB, not a per-strategy allocation. Compare the report digests on
the same runtime and strategy tree. An inconsistent result between repetitions
fails the run. There is no pass/fail threshold for elapsed time.

## Comparison with v0.12.0

Python 3.12.16 on the same host, pinned strategy tree
`9a10e05fc6188e554ac1e68ef9c05cc872fd1bc3`. The unmodified benchmark ran
against the v0.12.0 checkout and again against the new engine. Medians of
three 1,440-minute runs, in milliseconds:

| Scenario | v0.12.0 wall | v0.13.0 wall | v0.12.0 CPU | v0.13.0 CPU |
| --- | ---: | ---: | ---: | ---: |
| `my_first_algo` | 375.2 | 14.1 | 375.1 | 14.1 |
| `boring_but_safe` | 584.3 | 112.3 | 582.8 | 112.3 |
| All indicators, hold | 395.0 | 181.9 | 391.7 | 181.9 |

Peak RSS was 18,944 versus 18,812 KiB. That difference is too small to
claim a memory improvement. These are measurements, not guarantees. They
exclude database reads, process startup, Docker and market latency. The
fingerprint of every replay report matched. A separate week-long check also
matched the indicator values, decision side, percentage, reason and balances
at each step for both examples.

The profile showed repeated per-candle lookups on contiguous slices and
eager calculations for unused indicators. Contiguous windows now clamp both
ends before slicing. MACD, ATR and Bollinger bands are calculated on first
use and cached for that decision only. MACD still starts from the same
180 closes. Bollinger bands share one mean and one population deviation.
The live paper runner still records RSI and the MACD histogram.

## Disk use

`storage` reads PostgreSQL size metadata for the five paper tables only. It
requires a running runner and database. Heap and index bytes are components
of total bytes, not additional costs. Total includes auxiliary storage such as
TOAST and free-space maps. It excludes other databases, WAL, the private
ledgers, Grafana and backups.

A disposable PostgreSQL 16.2 sample after VACUUM ANALYZE used the same storage
before and after the change. It used synthetic data, the 180-minute example
and test-only loss ceilings of 100% to keep the full day of decisions.
Production defaults were not changed.

| Table | Rows | Heap bytes | Index bytes | Total bytes |
| --- | ---: | ---: | ---: | ---: |
| candles | 11,520 | 1,073,152 | 483,328 | 1,597,440 |
| decisions | 1,440 | 155,648 | 65,536 | 262,144 |
| paper_orders | 51 | 8,192 | 32,768 | 81,920 |

The three tables totaled 1,941,504 bytes (1.85 MiB). This small sample is
not an annual capacity estimate. No new indexes, retention changes or
database migrations were needed. The engine is part of the strategy revision:
upgrading archives prior sessions and starts new paper wallets. See the
[upgrade notes](../README.md) before restarting.
