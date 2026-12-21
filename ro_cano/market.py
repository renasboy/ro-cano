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


def fetch_closed(source, symbol, now):
    """CCXT timestamps denote the OPEN of a candle. Store its CLOSE."""
    rows = client(source).fetch_ohlcv(symbol, "1m", limit=LIMITS[source])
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
