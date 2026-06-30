"""Latency / throughput metrics for storage benchmarks.

Pure-Python (no numpy) so it runs anywhere on macOS and Linux. Records raw
samples and computes percentiles that matter for storage testing: P50/P90/P99/P999.

Tail latency (P99/P999) is the headline metric for storage SLOs -- the mean hides
the queue buildup and GC/compaction stalls that hurt real workloads.
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field


def percentile(sorted_samples: list[float], p: float) -> float:
    """Nearest-rank percentile. p in [0, 100]."""
    if not sorted_samples:
        return 0.0
    if p <= 0:
        return sorted_samples[0]
    if p >= 100:
        return sorted_samples[-1]
    # nearest-rank: ceil(p/100 * N) - 1
    import math
    rank = math.ceil(p / 100.0 * len(sorted_samples)) - 1
    rank = min(max(rank, 0), len(sorted_samples) - 1)
    return sorted_samples[rank]


@dataclass
class LatencyStats:
    name: str
    count: int
    mean_ms: float
    p50_ms: float
    p90_ms: float
    p99_ms: float
    p999_ms: float
    max_ms: float
    min_ms: float

    def as_row(self) -> dict:
        return {
            "metric": self.name, "count": self.count,
            "mean_ms": round(self.mean_ms, 3), "p50_ms": round(self.p50_ms, 3),
            "p90_ms": round(self.p90_ms, 3), "p99_ms": round(self.p99_ms, 3),
            "p999_ms": round(self.p999_ms, 3), "max_ms": round(self.max_ms, 3),
        }


class Histogram:
    """Records latency samples (in seconds), reports stats in milliseconds."""

    def __init__(self, name: str = "latency"):
        self.name = name
        self._samples: list[float] = []  # seconds

    def record(self, seconds: float) -> None:
        self._samples.append(seconds)

    @contextmanager
    def time(self):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.record(time.perf_counter() - t0)

    def merge(self, other: "Histogram") -> None:
        self._samples.extend(other._samples)

    @property
    def count(self) -> int:
        return len(self._samples)

    def stats(self) -> LatencyStats:
        if not self._samples:
            return LatencyStats(self.name, 0, 0, 0, 0, 0, 0, 0, 0)
        s = sorted(self._samples)
        ms = 1000.0
        return LatencyStats(
            name=self.name, count=len(s),
            mean_ms=sum(s) / len(s) * ms,
            p50_ms=percentile(s, 50) * ms, p90_ms=percentile(s, 90) * ms,
            p99_ms=percentile(s, 99) * ms, p999_ms=percentile(s, 99.9) * ms,
            max_ms=s[-1] * ms, min_ms=s[0] * ms,
        )


@dataclass
class Counters:
    ops: int = 0
    errors: int = 0
    bytes_total: int = 0
    extra: dict = field(default_factory=dict)

    def add(self, ops=1, errors=0, nbytes=0):
        self.ops += ops
        self.errors += errors
        self.bytes_total += nbytes

    def bump(self, key: str, n: int = 1):
        self.extra[key] = self.extra.get(key, 0) + n


@dataclass
class BenchResult:
    """A full result row: counters + latency, with derived throughput."""
    name: str
    duration_s: float
    counters: Counters
    latency: LatencyStats

    @property
    def throughput_ops(self) -> float:
        return self.counters.ops / self.duration_s if self.duration_s else 0.0

    @property
    def bandwidth_mb_s(self) -> float:
        return (self.counters.bytes_total / 1e6) / self.duration_s if self.duration_s else 0.0

    @property
    def error_rate(self) -> float:
        return self.counters.errors / self.counters.ops if self.counters.ops else 0.0

    def summary(self) -> dict:
        d = {
            "scenario": self.name,
            "ops": self.counters.ops,
            "duration_s": round(self.duration_s, 2),
            "throughput_ops_s": round(self.throughput_ops, 1),
            "bandwidth_MB_s": round(self.bandwidth_mb_s, 2),
            "error_rate": round(self.error_rate, 5),
            **self.latency.as_row(),
        }
        d.update({f"extra.{k}": v for k, v in self.counters.extra.items()})
        return d
