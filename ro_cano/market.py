"""Public market data only. No account credentials or private APIs."""

import csv
from functools import cache
from math import isfinite

from .engine import Candle

# CCXT limits per fetch. Kraken has a rolling recent-history limit.
LIMITS = {"kraken": 720, "bitvavo": 1440, "coinbase": 300}


@cache
def client(source):
    if source not in LIMITS:
        raise ValueError(f"Unknown public exchange: {source}")
    import ccxt

    return getattr(ccxt, source)({"enableRateLimit": True, "timeout": 15000})


def candle(t, values):
    """Validate a UTC minute-close timestamp and OHLCV values."""
    if isinstance(t, bool) or not isinstance(t, int) or t <= 0 or t % 60:
        raise ValueError("Timestamp must be a positive UTC minute boundary")
    o, h, low, c, v = map(float, values)
    if not all(map(isfinite, (o, h, low, c, v))):
        raise ValueError("Non-finite candle")
    if min(o, h, low, c) <= 0 or v < 0 or low > min(o, c) or h < max(o, c):
        raise ValueError("Invalid OHLCV")
    return Candle(t, o, h, low, c, v)


def fetch_closed(source, symbol, now, *, last=None):
    """CCXT timestamps denote the OPEN of a candle. Store its CLOSE."""
    limit = LIMITS[source]
    options = {}
    if last is not None:
        # Keep two overlapping minutes and room for the still-open candle.
        needed = (now - last) // 60 + 3
        if needed < limit:
            limit = needed
            options["since"] = (last - 120) * 1000
            if source != "kraken":
                options["params"] = {"until": now * 1000}
    rows = client(source).fetch_ohlcv(symbol, "1m", limit=limit, **options)
    return normalize_closed(rows, now)


def normalize_closed(rows, now):
    closed = {}
    for stamp, *values in rows:
        if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp % 60000:
            raise ValueError("Invalid exchange timestamp")
        t = stamp // 1000 + 60
        if t <= now:
            b = candle(t, values)
            if t in closed and closed[t] != b:
                raise ValueError("Conflicting candles from exchange")
            closed[t] = b
    return sorted(closed.values(), key=lambda b: b.t)


def csv_candles(stream, now):
    """Read strictly increasing, minute-close Unix seconds in UTC."""
    reader = csv.reader(stream)
    if next(reader, None) != ["close_time", "open", "high", "low", "close", "volume"]:
        raise ValueError("Expected close_time,open,high,low,close,volume header")
    prev = 0
    for line, row in enumerate(reader, 2):
        try:
            t = int(row[0])
            if not prev < t <= now:
                raise ValueError("timestamps must increase and be closed")
            b = candle(t, row[1:])
        except (ValueError, TypeError, IndexError, OverflowError) as e:
            raise ValueError(f"CSV line {line}: {e}") from e
        prev = t
        yield b


def download_windows(source, symbol, start, end, now):
    """Yield (start, end, bars) pages for closed minutes in (start, end].

    Explicit bounded windows never advance based on the last returned candle,
    so empty or sparse pages cannot loop forever or silently skip a date range.
    """
    if source not in LIMITS:
        raise ValueError("Select a supported public exchange")
    if not (0 < start < end <= now and start % 60 == end % 60 == 0):
        raise ValueError("Use increasing, closed UTC minute boundaries")
    if end - start > 366 * 86400:
        raise ValueError("Download at most 366 days at a time")
    if source == "kraken":
        if start < now - (LIMITS[source] - 1) * 60:
            raise ValueError(
                "Kraken REST returns recent history only. Import official OHLCVT archive instead."
            )
        rows = fetch_closed(source, symbol, now)
        yield start, end, [b for b in rows if start < b.t <= end]
        return
    # Reserve one slot for exchanges with inclusive end bounds.
    step = (LIMITS[source] - 1) * 60
    exchange = client(source)
    for lower in range(start, end, step):
        upper = min(lower + step, end)
        limit = (upper - lower) // 60 + 1
        raw = exchange.fetch_ohlcv(
            symbol,
            "1m",
            since=lower * 1000,
            limit=limit,
            params={"until": upper * 1000},
        )
        bars = normalize_closed(raw, upper)
        yield lower, upper, [b for b in bars if lower < b.t <= upper]


def kraken_archive_candles(stream, now):
    """Headerless Kraken OHLCVT 1-minute CSV: opening seconds, OHLCV, trade count."""
    prev = 0
    for line, row in enumerate(csv.reader(stream), 1):
        try:
            if len(row) != 7:
                raise ValueError("expected timestamp,open,high,low,close,volume,trades")
            t = int(row[0]) + 60
            if int(row[6]) < 0 or not prev < t <= now:
                raise ValueError("invalid trade count or candle timestamp")
            b = candle(t, row[1:6])
        except (ValueError, TypeError, IndexError, OverflowError) as e:
            raise ValueError(f"Kraken archive line {line}: {e}") from e
        prev = t
        yield b
