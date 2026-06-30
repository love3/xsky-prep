"""Functional tests for the tiered KVCache: reuse, eviction, promotion, integrity,
prefix caching, prefetch, and write-amplification reduction."""
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kvcache.cache import TieredKVCache
from kvcache.config import Settings
from kvcache.model import BLOCK_TOKENS
from kvcache.workload import block_keys_for_tokens, payload_for


@pytest.fixture()
def settings(tmp_path):
    return Settings(mode="light", l1_capacity=4, l2_capacity=8, l3_capacity=1000,
                    block_payload_bytes=512, l3_dir=str(tmp_path / "l3"))


@pytest.fixture()
def cache(settings):
    return TieredKVCache(settings)


def test_put_get_roundtrip_and_integrity(cache):
    key = "k0"
    val = payload_for(key, 512)
    cache.put(key, val)
    assert cache.get(key) == val          # exact bytes, no corruption


def test_miss_then_hit(cache):
    assert cache.get("absent") is None
    assert cache.m.misses == 1
    cache.put("absent", payload_for("absent", 512))
    assert cache.get("absent") is not None


def test_prefix_caching_keys_match_for_shared_prefix():
    toks_a = list(range(100))
    toks_b = list(range(100)) + [999, 998]   # shares the first 100 tokens
    ka = [k for k, _ in block_keys_for_tokens("m", toks_a)]
    kb = [k for k, _ in block_keys_for_tokens("m", toks_b)]
    shared = len(toks_a) // BLOCK_TOKENS
    assert ka[:shared] == kb[:shared]          # shared prefix -> identical block keys


def test_lru_eviction_demotes_to_lower_tier(cache):
    # L1 cap=4; insert 6 -> oldest demote to L2, still retrievable
    keys = [f"e{i}" for i in range(6)]
    for k in keys:
        cache.put(k, payload_for(k, 512))
    assert cache.l1.size() <= 4
    for k in keys:                              # everything still reachable via L2/L3
        assert cache.get(k) is not None


def test_promotion_pulls_into_l1(cache):
    # fill L1 past capacity so k0 is demoted, then access it -> promoted back to L1
    for k in [f"p{i}" for i in range(6)]:
        cache.put(k, payload_for(k, 512))
    assert not cache.l1.contains("p0")
    assert cache.get("p0") is not None
    assert cache.l1.contains("p0")


def test_prefetch_loads_into_l1(cache):
    keys = [f"pf{i}" for i in range(10)]
    for k in keys:
        cache.put(k, payload_for(k, 512))
    # drain L1 by touching unrelated keys
    for k in [f"x{i}" for i in range(10)]:
        cache.put(k, payload_for(k, 512))
    res = cache.prefetch(keys)
    assert res["prefetched"] >= 1
    assert cache.l1.contains(keys[-1])


def test_write_aggregation_reduces_amplification(tmp_path):
    agg = Settings(mode="light", l3_dir=str(tmp_path / "agg"), aggregate_l3_writes=True,
                   block_payload_bytes=256)
    naive = Settings(mode="light", l3_dir=str(tmp_path / "naive"), aggregate_l3_writes=False,
                     block_payload_bytes=256)
    ca, cn = TieredKVCache(agg), TieredKVCache(naive)
    for i in range(128):
        k = f"w{i}"
        ca.put(k, payload_for(k, 256))
        cn.put(k, payload_for(k, 256))
    ca.flush(); cn.flush()
    # aggregation coalesces many small writes into few sequential ones
    assert ca.l3.agg_factor > cn.l3.agg_factor
    assert ca.l3.physical_writes < cn.l3.physical_writes
