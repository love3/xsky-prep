"""TieredKVCache: L1 (HBM) -> L2 (DRAM) -> L3 (NVMe) with promotion / eviction /
prefetch, plus per-tier metrics (hit ratio, latency, bytes moved, write amplification).

This is the object under test. A storage test engineer validates: correctness of
reuse/eviction, hit ratio under workloads, tail latency per tier, write amplification,
and behavior under pressure.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from storagebench import Histogram

from .config import Settings
from .tiers import FileTier, LRUMemTier, make_l2


@dataclass
class CacheMetrics:
    hits_l1: int = 0
    hits_l2: int = 0
    hits_l3: int = 0
    misses: int = 0
    bytes_from_l2: int = 0
    bytes_from_l3: int = 0
    bytes_written: int = 0
    lat_l1: Histogram = field(default_factory=lambda: Histogram("L1"))
    lat_l2: Histogram = field(default_factory=lambda: Histogram("L2"))
    lat_l3: Histogram = field(default_factory=lambda: Histogram("L3"))

    @property
    def gets(self) -> int:
        return self.hits_l1 + self.hits_l2 + self.hits_l3 + self.misses

    @property
    def hit_ratio(self) -> float:
        h = self.hits_l1 + self.hits_l2 + self.hits_l3
        return h / self.gets if self.gets else 0.0

    def summary(self) -> dict:
        return {
            "gets": self.gets, "hit_ratio": round(self.hit_ratio, 4),
            "l1_hits": self.hits_l1, "l2_hits": self.hits_l2,
            "l3_hits": self.hits_l3, "misses": self.misses,
            "MB_from_l2": round(self.bytes_from_l2 / 1e6, 2),
            "MB_from_l3": round(self.bytes_from_l3 / 1e6, 2),
            "MB_written": round(self.bytes_written / 1e6, 2),
        }


class TieredKVCache:
    def __init__(self, settings: Settings):
        self.s = settings
        self.l1 = LRUMemTier("L1-HBM", settings.l1_capacity)
        self.l2 = make_l2(settings)
        self.l3 = FileTier("L3-NVMe", settings.l3_capacity, settings.l3_dir,
                           settings.aggregate_l3_writes)
        self.m = CacheMetrics()
        self._l1_ms = settings.l1_latency_ms / 1000.0
        self._lock = threading.Lock()

    # ---- read path with promotion ----
    def get(self, key: str) -> bytes | None:
        # L1
        t = time.perf_counter()
        v = self.l1.get(key)
        self.m.lat_l1.record(self._l1_ms)
        if v is not None:
            with self._lock:
                self.m.hits_l1 += 1
            return v

        # L2
        t = time.perf_counter()
        v = self.l2.get(key)
        self.m.lat_l2.record(time.perf_counter() - t)
        if v is not None:
            with self._lock:
                self.m.hits_l2 += 1
                self.m.bytes_from_l2 += len(v)
            self._promote(key, v, to_l2=False)   # pull up to L1
            return v

        # L3
        t = time.perf_counter()
        v = self.l3.get(key)
        self.m.lat_l3.record(time.perf_counter() - t)
        if v is not None:
            with self._lock:
                self.m.hits_l3 += 1
                self.m.bytes_from_l3 += len(v)
            self._promote(key, v, to_l2=True)     # pull up to L2 + L1
            return v

        with self._lock:
            self.m.misses += 1
        return None

    # ---- write path (new KV block) ----
    def put(self, key: str, value: bytes) -> None:
        with self._lock:
            self.m.bytes_written += len(value)
        demoted = self.l1.put(key, value)
        for k, val in demoted:           # L1 evictions cascade to L2
            self.l2.put(k, val)
        # also persist to L3 (durability tier). MeshFusion aggregates these.
        self.l3.put(key, value)

    def _promote(self, key, value, to_l2: bool):
        if to_l2:
            for k, v in self.l2.put(key, value):
                self.l3.put(k, v)
        for k, v in self.l1.put(key, value):
            self.l2.put(k, v)

    # ---- prefetch (session hot-start): bulk-load known prefix blocks ----
    def prefetch(self, keys: list[str]) -> dict:
        t0 = time.perf_counter()
        loaded = 0
        for k in keys:
            if not self.l1.contains(k):
                v = self.l3.get(k) or self.l2.get(k)
                if v is not None:
                    self.l1.put(k, v)
                    loaded += 1
        return {"prefetched": loaded, "latency_ms": (time.perf_counter() - t0) * 1000}

    def flush(self):
        self.l3.flush()

    def tier_sizes(self) -> dict:
        return {"L1": self.l1.size(), "L2": self.l2.size(), "L3": self.l3.size()}
