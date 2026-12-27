# Review a strategy without changing the runner

Use this in single-runner mode, without `etc/runners.toml`, with the paper runner up and a
clean nested `algo/` checkout. Run only trusted Python. The review does not
need exchange credentials or a second persistent runner.

## Try it with the examples

```sh
./bin/update --compare --strategy boring_but_safe --minutes 300
```

With the default `my_first_algo` runner this compares two different strategies.
If you run `boring_but_safe`, use `--strategy my_first_algo` instead. Neither
changes the checkout, paper wallet or running containers. The two-name
comparison is informational, not a way to switch strategy names.

## Compare an update

Commit and push the revised strategy to `ro-cano-algos`. The current checkout
stays on its previous revision. Compare the latest commit on `origin/main`,
or pass an exact reachable commit SHA:

```sh
./bin/update --compare
./bin/update --compare COMMIT --minutes 1440 --end 2026-12-01T00:00:00Z
```

Replace COMMIT with the full 40-character strategy SHA and choose a date in
your retained data. Without `--end`, the latest available closed minute is
used. Choose 1–10080 minutes plus the configured warmup. The default 300
minutes works with a fresh demo. A missing minute, an unavailable window or
a mismatched active revision fails the review. Check
`./bin/ro-cano history-status` for coverage.

The updater fetches both repositories and tests the candidate with Ruff,
a smoke replay and the available unit tests. It exports one contiguous
OHLCV window from PostgreSQL using a read-only connection. The two replays
run sequentially in separate, network-disabled containers. Each gets the same
input bytes, installed framework image, settings and a single Git archive.
Neither gets database credentials. The temporary snapshot is removed when
the command finishes. The results are not uploaded or added to Grafana.

## Read the report

The JSON is printed and saved in `.reviews/REVIEW_ID.json` with mode 0600.
The ID is the SHA-256 of the file, not a signature. Keep the directory
private. The report records both commits, the framework commit, installed
image ID, market, input hash, UTC epoch boundaries and strategy revisions.
A later replay can differ if market data was removed or backfilled.

- `baseline` is the current checkout; `candidate` is the proposed checkout.
- `delta` is candidate minus baseline. Net return and drawdown differences
  are in percentage points. Fees are in quote currency. Fills count simulated
  buys and sells. Read both reports, including `paused` and `rejected_orders`.
- `promotable` means the same strategy name has a different commit and
  revision and the candidate did not hit a risk pause. It does **not** mean
  that the candidate performed better. Demo prices are synthetic. Results
  on one window do not establish future performance.

## Explicit paper activation

Only after reviewing the output, pass its full 64-character ID:

```sh
./bin/update --promote REVIEW_ID
./bin/ro-cano status
```

The updater verifies the file hash, current commit pair, runner image,
registered baseline, candidate fingerprint and upstream reachability.
It repeats lint, smoke and unit tests before switching the nested checkout.
A stale or modified review is rejected. A new revision starts a fresh paper
session and retains the old one. A failed readiness check triggers checkout
rollback and a runner restart; inspect session state and the update log.

This is **paper only**. It does not create Git tags, push commits, enable
live orders or change the framework. Existing `--paper` and opt-in
`--auto` are independent of this review path. Leave automatic updates off
if you want manual control. After intentionally adopting a different
strategy tree, review the pair before running
`RO_CANO_ALLOW_COMPATIBLE_ALGOS=true ./bin/setup` on a later upgrade.
