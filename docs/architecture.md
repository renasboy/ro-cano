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
