"""Serving simulator: replay a workload against the TieredKVCache and collect metrics.

Models prefill (lookup each prompt block; reuse on hit, "compute"+store on miss) and
decode (append new KV blocks = writes). TTFT = real storage time to load/store blocks
+ modeled GPU compute for the missed (recomputed) blocks. Storage latency is REAL;
GPU compute is modeled (we have no GPU). That is exactly the slice a storage tester owns.
"""
from __future__ import annotations

import concurrent.futures as cf
import threading
import time
from dataclasses import dataclass, field

from storagebench import BenchResult, Counters, Histogram

from .cache import TieredKVCache
from .config import Settings
from .model import BLOCK_TOKENS
from .workload import Request, block_keys_for_tokens, payload_for


@dataclass
class SimMetrics:
    ttft: Histogram = field(default_factory=lambda: Histogram("TTFT"))
    decode_block_write: Histogram = field(default_factory=lambda: Histogram("decode_write"))
    requests: int = 0
    prefill_blocks: int = 0
    prefill_misses: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)


def _process_request(cache: TieredKVCache, req: Request, s: Settings, m: SimMetrics):
    blocks = block_keys_for_tokens(req.model, req.prompt_tokens)
    misses = 0
    t0 = time.perf_counter()
    for key, _ in blocks:
        v = cache.get(key)
        if v is None:
            # cache miss -> GPU recomputes this block, then we store its KV
            cache.put(key, payload_for(key, s.block_payload_bytes))
            misses += 1
    prefill_io_ms = (time.perf_counter() - t0) * 1000
    ttft_ms = prefill_io_ms + misses * s.compute_ms_per_block + s.l1_latency_ms
    m.ttft.record(ttft_ms / 1000.0)

    # decode: append new KV blocks (writes); reuse running prefix as the key chain
    running = list(req.prompt_tokens)
    new_blocks = max(1, req.decode_tokens // BLOCK_TOKENS)
    for b in range(new_blocks):
        running += list(range(b, b + BLOCK_TOKENS))
        key = block_keys_for_tokens(req.model, running)[-1][0]
        with m.decode_block_write.time():
            cache.put(key, payload_for(key, s.block_payload_bytes))

    with m._lock:
        m.requests += 1
        m.prefill_blocks += len(blocks)
        m.prefill_misses += misses


def run_scenario(cache: TieredKVCache, sessions: dict[str, list[Request]],
                 settings: Settings, concurrency: int = 16) -> tuple[SimMetrics, float]:
    """Run sessions concurrently; requests WITHIN a session run in order (turns)."""
    m = SimMetrics()

    def run_session(reqs):
        for req in reqs:
            _process_request(cache, req, settings, m)

    t0 = time.perf_counter()
    with cf.ThreadPoolExecutor(max_workers=concurrency) as ex:
        list(ex.map(run_session, sessions.values()))
    cache.flush()
    return m, time.perf_counter() - t0


def result_rows(name: str, cache: TieredKVCache, m: SimMetrics, duration: float) -> dict:
    ttft = m.ttft.stats()
    cm = cache.m.summary()
    return {
        "scenario": name,
        "requests": m.requests,
        "req_per_s": round(m.requests / duration, 1) if duration else 0,
        "hit_ratio": cm["hit_ratio"],
        "l1/l2/l3 hits": f"{cm['l1_hits']}/{cm['l2_hits']}/{cm['l3_hits']}",
        "misses": cm["misses"],
        "ttft_p50_ms": round(ttft.p50_ms, 2),
        "ttft_p99_ms": round(ttft.p99_ms, 2),
        "ttft_p999_ms": round(ttft.p999_ms, 2),
        "MB_read_l3": cm["MB_from_l3"],
        "MB_written": cm["MB_written"],
        "L3_agg_factor": round(cache.l3.agg_factor, 2),
    }
