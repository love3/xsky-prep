"""Object-storage performance benchmark: throughput, IOPS, P99/P999 latency.

Scenarios (mirror the JD): sequential write, random read, mixed small/large IO,
and hotspot (Zipfian) read. Emits a console + markdown + html + json report.

    python bench/run_bench.py --ops 2000 --concurrency 16 --objects 500

In light mode numbers are illustrative (in-process mock). Run against MinIO
(S3T_MODE=docker) for realistic latency/throughput.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from storagebench import BenchResult, Counters, Histogram, Zipf, console_table, write_report

from s3test.client import s3_environment
from s3test.config import get_settings

SMALL = 4 * 1024
LARGE = 1 * 1024 * 1024


def _payload(n: int) -> bytes:
    return bytes((i % 251) for i in range(n))


def _run_pool(fn, n_ops: int, concurrency: int) -> tuple[Histogram, Counters, float]:
    hist, ctr = Histogram(), Counters()
    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(max_workers=concurrency) as ex:
        for nbytes in ex.map(lambda i: fn(i, hist, ctr), range(n_ops)):
            pass
    return hist, ctr, time.perf_counter() - t0


def preload(s3, bucket, n_objects, size=SMALL):
    body = _payload(size)
    for i in range(n_objects):
        s3.put_object(Bucket=bucket, Key=f"bench/{i}", Body=body)


def bench_write(s3, bucket, ops, concurrency):
    body = _payload(SMALL)

    def op(i, hist, ctr):
        with hist.time():
            s3.put_object(Bucket=bucket, Key=f"bench/w{i}", Body=body)
        ctr.add(nbytes=SMALL)
    h, c, d = _run_pool(op, ops, concurrency)
    return BenchResult("write_4KB", d, c, h.stats())


def bench_read(s3, bucket, ops, concurrency, n_objects):
    def op(i, hist, ctr):
        with hist.time():
            data = s3.get_object(Bucket=bucket, Key=f"bench/{i % n_objects}")["Body"].read()
        ctr.add(nbytes=len(data))
    h, c, d = _run_pool(op, ops, concurrency)
    return BenchResult("read_4KB", d, c, h.stats())


def bench_hotspot_read(s3, bucket, ops, concurrency, n_objects):
    zipf = Zipf(n_objects, theta=1.1, seed=7)

    def op(i, hist, ctr):
        k = zipf.sample()
        with hist.time():
            data = s3.get_object(Bucket=bucket, Key=f"bench/{k}")["Body"].read()
        ctr.add(nbytes=len(data))
        ctr.bump("hot_key" if k < n_objects * 0.1 else "cold_key")
    h, c, d = _run_pool(op, ops, concurrency)
    return BenchResult("read_hotspot_zipf", d, c, h.stats())


def bench_mixed_io(s3, bucket, ops, concurrency):
    small, large = _payload(SMALL), _payload(LARGE)

    def op(i, hist, ctr):
        big = (i % 5 == 0)  # 20% large, 80% small
        body = large if big else small
        with hist.time():
            s3.put_object(Bucket=bucket, Key=f"bench/m{i}", Body=body)
        ctr.add(nbytes=len(body))
        ctr.bump("large_io" if big else "small_io")
    h, c, d = _run_pool(op, ops, concurrency)
    return BenchResult("write_mixed_small_large", d, c, h.stats())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ops", type=int, default=1000)
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--objects", type=int, default=300)
    ap.add_argument("--out", default="./_reports")
    args = ap.parse_args()

    settings = get_settings()
    print(f"=== S3 benchmark | mode={settings.mode} | ops={args.ops} "
          f"concurrency={args.concurrency} objects={args.objects} ===")

    with s3_environment(settings) as s3:
        preload(s3, settings.bucket, args.objects)
        results = [
            bench_write(s3, settings.bucket, args.ops, args.concurrency),
            bench_read(s3, settings.bucket, args.ops, args.concurrency, args.objects),
            bench_hotspot_read(s3, settings.bucket, args.ops, args.concurrency, args.objects),
            bench_mixed_io(s3, settings.bucket, args.ops // 2, args.concurrency),
        ]

    rows = [r.summary() for r in results]
    print(console_table(rows, "Object storage performance"))
    paths = write_report(args.out, "s3_benchmark", {"Performance scenarios": rows},
                         meta={"mode": settings.mode, "ops": args.ops,
                               "concurrency": args.concurrency, "objects": args.objects})
    print(f"\nReport: {paths['md']}\n        {paths['html']}")
    if settings.is_light:
        print("\nNOTE: light mode uses an in-process mock; numbers are illustrative. "
              "Use S3T_MODE=docker against MinIO for realistic perf.")


if __name__ == "__main__":
    main()
