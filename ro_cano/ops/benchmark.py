"""Offline replay benchmark. Synthetic data only; no database or report writes."""

import argparse
import hashlib
import json
import platform
import resource
import time
import tomllib
from pathlib import Path
from statistics import median

from ro_cano.engine import demo, load, replay

START = 1_800_000_000


def indicators(bot):
    # Force the optional indicators without changing the order ledger.
    _ = (
        bot.rsi,
        bot.macd,
        bot.macd_signal,
        bot.macd_histogram,
        bot.macd_trend,
        bot.atr,
        bot.bollinger.upper,
        bot.bollinger.lower,
    )
    return bot.hold()


def benchmark(minutes=1440, repeat=3):
    if not 1 <= minutes <= 10080 or not 1 <= repeat <= 5:
        raise ValueError("Choose 1–10080 minutes and 1–5 repetitions")
    cases = (
        ("my_first_algo", 180, load("my_first_algo")),
        ("boring_but_safe", 10080, load("boring_but_safe")),
        ("all_indicators", 10080, indicators),
    )
    bars = [demo(START + i * 60) for i in range(10080 + minutes)]
    results = {}
    for name, lookback, fn in cases:
        sample = bars[-(lookback + minutes) :]
        wall, cpu = [], []
        digest = None
        for _ in range(repeat):
            start_cpu = time.process_time_ns()
            start = time.perf_counter_ns()
            report = replay(fn, sample, 1000, 0.004, lookback)
            wall.append(time.perf_counter_ns() - start)
            cpu.append(time.process_time_ns() - start_cpu)
            current = hashlib.sha256(
                json.dumps(report, sort_keys=True, allow_nan=False).encode()
            ).hexdigest()
            if digest is not None and current != digest:
                raise ValueError(f"{name} produced inconsistent replay results")
            digest = current
        results[name] = dict(
            lookback=lookback,
            median_wall_ms=round(median(wall) / 1e6, 3),
            median_cpu_ms=round(median(cpu) / 1e6, 3),
            report_sha256=digest,
        )
    return dict(
        version=tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"],
        python=platform.python_version(),
        minutes=minutes,
        repeat=repeat,
        end=bars[-1].t,
        cases=results,
        # Linux reports KiB. This is the entire process, not a per-run delta.
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minutes", type=int, default=1440)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.minutes <= 10080 or not 1 <= args.repeat <= 5:
        parser.error("Choose 1–10080 minutes and 1–5 repetitions")
    print(json.dumps(benchmark(args.minutes, args.repeat), indent=2))


if __name__ == "__main__":
    main()
