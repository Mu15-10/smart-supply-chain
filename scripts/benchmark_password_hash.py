#!/usr/bin/env python3
"""Measure the configured Argon2id password-hash profile under concurrent load.

This is a local/staging capacity probe, not a production benchmark. It mirrors the
application's Argon2id parameters and bounded semaphore, then reports per-operation
latencies and process RSS before/after the run.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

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


def endpoint_benchmark(samples: int) -> None:
    """Run an in-process HTTP smoke load; use a deployed URL for capacity evidence."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from app import main
    from fastapi.testclient import TestClient

    client = TestClient(main.app)
    if main.rds:
        main.rds.flushdb()
    suffix = f"{time.time_ns()}"
    email = f"endpoint-benchmark-{suffix}@example.com"
    password = "Madar!Benchmark2026"
    registered = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": password,
            "display_name": "endpoint benchmark",
            "tenant_code": f"endpoint-{suffix}",
            "tenant_name": "endpoint benchmark",
        },
    )
    if registered.status_code != 201:
        raise RuntimeError(f"benchmark registration failed: {registered.text}")
    if main.rds:
        main.rds.delete(main.limiter_key("login-global", "all"))
    login = client.post("/auth/login", json={"email": email, "password": password})
    if login.status_code != 200:
        raise RuntimeError(f"benchmark login failed: {login.text}")
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    latencies: list[float] = []
    errors: list[int] = []
    started = threading.Event()

    def bad_login(index: int) -> None:
        started.wait()
        response = client.post(
            "/auth/login",
            json={"email": email, "password": "wrong-password"},
            headers={"X-Forwarded-For": f"198.51.100.{(index % 200) + 1}"},
        )
        if response.status_code not in {401, 429, 503}:
            errors.append(response.status_code)

    def poll(path: str) -> None:
        started.wait()
        begin = time.perf_counter()
        response = client.get(path, headers=headers)
        latencies.append((time.perf_counter() - begin) * 1000)
        if response.status_code != 200:
            errors.append(response.status_code)

    with ThreadPoolExecutor(max_workers=max(samples, 4)) as pool:
        futures = [pool.submit(bad_login, index) for index in range(samples)]
        futures += [pool.submit(poll, "/health/live") for _ in range(20)]
        futures += [pool.submit(poll, "/inventory") for _ in range(20)]
        started.set()
        for future in futures:
            future.result()
    print(f"mode=endpoint samples={samples} login_workers={samples}")
    print(
        f"endpoint_p50_ms={statistics.median(latencies):.2f} endpoint_p95_ms={percentile(latencies, 0.95):.2f}"
    )
    print(f"endpoint_requests={len(latencies)} unexpected_statuses={errors}")
    print(
        "note=in-process TestClient smoke benchmark; not production capacity evidence"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("hash", "endpoint"), default="hash")
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument("--workers", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--memory-cost-kib", type=int, default=19456)
    parser.add_argument("--time-cost", type=int, default=2)
    parser.add_argument("--parallelism", type=int, default=1)
    args = parser.parse_args()
    if args.samples < 1 or args.workers < 1 or args.concurrency < 1:
        parser.error("samples, workers, and concurrency must be positive")
    if args.mode == "endpoint":
        endpoint_benchmark(args.samples)
        return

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
