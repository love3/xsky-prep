"""The three cache tiers: L1 (HBM) / L2 (DRAM) / L3 (NVMe pool).

Each tier is an LRU key->bytes store with a real backend so we measure real
get/put latency for L2 and L3:
    L1: in-process OrderedDict (HBM analogue, fastest)
    L2: in-process dict (light) OR Redis (docker) -- DRAM analogue
    L3: local files (NVMe/distributed analogue == XSKY MeshFusion)
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from pathlib import Path

from .config import Settings


class Tier:
    name: str

    def get(self, key: str) -> bytes | None: ...
    def put(self, key: str, value: bytes) -> list[tuple[str, bytes]]:
        """Store; return list of (key, value) evicted (for demotion)."""
    def contains(self, key: str) -> bool: ...
    def size(self) -> int: ...


class LRUMemTier(Tier):
    """L1 (HBM) and the light-mode L2 (DRAM)."""

    def __init__(self, name: str, capacity: int):
        self.name = name
        self.capacity = capacity
        self._d: "OrderedDict[str, bytes]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return self._d[key]
            return None

    def put(self, key, value):
        evicted = []
        with self._lock:
            self._d[key] = value
            self._d.move_to_end(key)
            while len(self._d) > self.capacity:
                k, v = self._d.popitem(last=False)
                evicted.append((k, v))
        return evicted

    def contains(self, key):
        with self._lock:
            return key in self._d

    def size(self):
        with self._lock:
            return len(self._d)


class RedisTier(Tier):
    """Docker-mode L2 (DRAM) backed by real Redis -> measures real RTT."""

    def __init__(self, name: str, capacity: int, url: str):
        import redis
        self.name = name
        self.capacity = capacity
        self._r = redis.Redis.from_url(url)
        self._r.config_set("maxmemory-policy", "allkeys-lru")  # Redis does LRU itself
        self._prefix = "kvc:"

    def get(self, key):
        return self._r.get(self._prefix + key)

    def put(self, key, value):
        self._r.set(self._prefix + key, value)
        return []  # Redis evicts internally; no explicit demotion in this demo

    def contains(self, key):
        return bool(self._r.exists(self._prefix + key))

    def size(self):
        return self._r.dbsize()


class FileTier(Tier):
    """L3 (NVMe pool / MeshFusion analogue): one file per block under l3_dir.

    Supports write aggregation: dirty blocks are buffered and flushed as a single
    sequential append (cutting write amplification), mirroring MeshFusion's
    "aggregate small random page writes into large sequential writes".
    """

    def __init__(self, name: str, capacity: int, directory: str, aggregate: bool):
        self.name = name
        self.capacity = capacity
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.aggregate = aggregate
        self._lru: "OrderedDict[str, int]" = OrderedDict()  # key -> size
        self._index: dict[str, tuple[str, int, int]] = {}    # key -> (file, offset, len)
        self._buf: list[tuple[str, bytes]] = []
        self._seg = 0
        self._lock = threading.Lock()
        # write-amplification counters
        self.small_writes = 0       # logical block writes
        self.physical_writes = 0    # actual file write() syscalls
        self.bytes_written = 0

    def _path(self, fname: str) -> Path:
        return self.dir / fname

    def get(self, key):
        with self._lock:
            loc = self._index.get(key)
            if not loc:
                return None
            self._lru.move_to_end(key)
        fname, off, length = loc
        with open(self._path(fname), "rb") as f:
            f.seek(off)
            return f.read(length)

    def put(self, key, value):
        with self._lock:
            self.small_writes += 1
            if self.aggregate:
                self._buf.append((key, value))
                if len(self._buf) >= 32:          # flush when buffer fills
                    self._flush_locked()
            else:
                self._flush_one_locked(key, value)
            return self._evict_locked()

    def flush(self):
        with self._lock:
            self._flush_locked()

    def _flush_one_locked(self, key, value):
        fname = f"seg_{self._seg}.bin"; self._seg += 1
        with open(self._path(fname), "wb") as f:
            f.write(value)
        self.physical_writes += 1
        self.bytes_written += len(value)
        self._index[key] = (fname, 0, len(value))
        self._lru[key] = len(value)

    def _flush_locked(self):
        if not self._buf:
            return
        fname = f"seg_{self._seg}.bin"; self._seg += 1
        off = 0
        with open(self._path(fname), "wb") as f:        # ONE sequential write for many blocks
            for key, value in self._buf:
                f.write(value)
                self._index[key] = (fname, off, len(value))
                self._lru[key] = len(value)
                off += len(value)
        self.physical_writes += 1
        self.bytes_written += off
        self._buf.clear()

    def _evict_locked(self):
        evicted = []
        while len(self._lru) > self.capacity:
            k, _ = self._lru.popitem(last=False)
            self._index.pop(k, None)
            evicted.append((k, b""))   # L3 is the last tier; value dropped
        return evicted

    def contains(self, key):
        with self._lock:
            return key in self._index or any(k == key for k, _ in self._buf)

    def size(self):
        with self._lock:
            return len(self._index) + len(self._buf)

    @property
    def agg_factor(self) -> float:
        """Write-coalescing factor = logical block writes / physical write() calls.

        Higher = more small KVCache pages aggregated into each sequential physical
        write (the MeshFusion optimization), i.e. fewer device IOs and lower write
        amplification on the SSD. Naive per-block writes give ~1.0.
        """
        return self.small_writes / self.physical_writes if self.physical_writes else 0.0


def make_l2(settings: Settings) -> Tier:
    if settings.is_light:
        return LRUMemTier("L2-DRAM", settings.l2_capacity)
    return RedisTier("L2-DRAM(redis)", settings.l2_capacity, settings.redis_url)
