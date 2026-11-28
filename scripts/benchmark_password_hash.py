#!/usr/bin/env python3
"""Measure the configured Argon2id password-hash profile under concurrent load.

This is a local/staging capacity probe, not a production benchmark. It mirrors the
application's Argon2id parameters and bounded semaphore, then reports per-operation
latencies and process RSS before/after the run.
"""

from __future__ import annotations

import argparse
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher, Type


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def rss_bytes() -> int:
    """Read current Linux process RSS without adding a benchmark dependency."""
    with open("/proc/self/status", encoding="utf-8") as status:
        for line in status:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    return 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument("--workers", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--memory-cost-kib", type=int, default=19456)
    parser.add_argument("--time-cost", type=int, default=2)
    parser.add_argument("--parallelism", type=int, default=1)
    args = parser.parse_args()
    if args.samples < 1 or args.workers < 1 or args.concurrency < 1:
        parser.error("samples, workers, and concurrency must be positive")

    hasher = PasswordHasher(
        time_cost=args.time_cost,
        memory_cost=args.memory_cost_kib,
        parallelism=args.parallelism,
        hash_len=32,
        salt_len=16,
        type=Type.ID,
    )
    semaphore = threading.BoundedSemaphore(args.concurrency)
    rss_before = rss_bytes()

    def one(_: int) -> float:
        started = time.perf_counter()
        with semaphore:
            hasher.hash("Madar!Secure2026")
        return (time.perf_counter() - started) * 1000

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        latencies = list(pool.map(one, range(args.samples)))
    elapsed_ms = (time.perf_counter() - started) * 1000
    rss_after = rss_bytes()

    print(f"samples={args.samples} workers={args.workers} semaphore={args.concurrency}")
    print(
        "profile="
        f"argon2id memory_cost_kib={args.memory_cost_kib} "
        f"time_cost={args.time_cost} parallelism={args.parallelism}"
    )
    print(
        f"p50_ms={statistics.median(latencies):.2f} "
        f"p95_ms={percentile(latencies, 0.95):.2f} "
        f"p99_ms={percentile(latencies, 0.99):.2f}"
    )
    print(f"elapsed_ms={elapsed_ms:.2f}")
    print(
        f"rss_before_mib={rss_before / 1024 / 1024:.2f} rss_after_mib={rss_after / 1024 / 1024:.2f}"
    )
    print(f"rss_delta_mib={(rss_after - rss_before) / 1024 / 1024:.2f}")


if __name__ == "__main__":
    main()
