"""Config for the KVCache benchmark.

APP_MODE selects the L2 backend, the tiering logic never changes:
    light  -> L2 is an in-process dict (zero infra). L1=memory, L3=local files.
    docker -> L2 is real Redis (measures real network round-trip latency).

L3 (the MeshFusion analogue) is always local files = a stand-in for an NVMe pool.
Tier access latencies for L1/compute are MODELED; L2/L3 latency is REALLY measured.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass
class Settings:
    mode: str = os.environ.get("KVC_MODE", "light")          # light | docker
    model: str = os.environ.get("KVC_MODEL", "llama2-70b")

    # storage payload actually written per block (kept small so the demo is light;
    # the *theoretical* KV size is reported separately from model math).
    block_payload_bytes: int = int(os.environ.get("KVC_BLOCK_BYTES", 16384))

    # tier capacities (number of blocks)
    l1_capacity: int = int(os.environ.get("KVC_L1_CAP", 256))     # HBM (small, fast)
    l2_capacity: int = int(os.environ.get("KVC_L2_CAP", 4096))    # DRAM
    l3_capacity: int = int(os.environ.get("KVC_L3_CAP", 100000))  # NVMe pool (large)

    # MODELED latencies (ms) added to TTFT for compute and the HBM tier
    compute_ms_per_block: float = float(os.environ.get("KVC_COMPUTE_MS", 6.0))
    l1_latency_ms: float = float(os.environ.get("KVC_L1_MS", 0.02))

    # L3 write aggregation (the MeshFusion small-page -> sequential optimization)
    aggregate_l3_writes: bool = os.environ.get("KVC_AGGREGATE", "1") == "1"

    redis_url: str = os.environ.get("KVC_REDIS_URL", "redis://localhost:6379/0")
    l3_dir: str = os.environ.get("KVC_L3_DIR", "./_l3")

    @property
    def is_light(self) -> bool:
        return self.mode == "light"


def get_settings() -> Settings:
    return Settings()
