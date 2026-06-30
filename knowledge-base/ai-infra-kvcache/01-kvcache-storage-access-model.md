# 01 - KVCache Storage Access Model and Pressure Model

> This is THE core file for the role. The job explicitly asks you to abstract an
> AI serving workload into a **storage access model (存储访问模型)** and a
> **pressure model (压力模型)**. This file shows how KVCache maps to storage IO,
> the write/read patterns, write amplification and its mitigation, and a
> scenario-to-IO mapping table you can turn directly into test parameters.

## 1. From KVCache to storage objects

vLLM/SGLang store KVCache as fixed-size **blocks/pages** (e.g. 16 tokens per
block). When KVCache is offloaded out of HBM/DRAM into an external store
(MeshFusion, Mooncake Store, LMCache backend), each block becomes a stored
**object/chunk**, addressed by a content key.

```
sequence tokens:  [t0 t1 ... t15][t16 ... t31][t32 ... t47] ...
                   block 0         block 1       block 2
                      |               |             |
        key0 = hash(block0 tokens)    |             |
        key1 = hash(block0+block1)    |   (prefix chain hashing)
        key2 = hash(block0+1+2)  -----+-------------+
                      |
                      v
            external KV store object:  value = K,V tensors for that block
```

Key properties:
- **Content-addressed by token-block hash, chained with the prefix.** Block N's
  key includes the hashes of blocks 0..N-1. This is what makes a block reusable
  only when the entire preceding context matches (attention is causal/positional;
  a block's K,V is only valid given the same prefix).
- **Object size** = block_size_tokens * per_token_kv_bytes. For a 70B GQA model
  (~320 KiB/token) and block_size=16, one block object ~= 5 MiB. For a 7B MHA
  model (~512 KiB/token) it's ~8 MiB. (Smaller block sizes -> smaller objects,
  more of them, more metadata.)
- **Immutable once written.** A block's K,V never changes; it is written once and
  read many times. This is a cache/write-once-read-many pattern, not random
  update - important for the storage engine choice and consistency model.

## 2. Write pattern (写入模式)

Writes happen when computed KVCache is **offloaded** from HBM/DRAM to the store:
after prefill, on eviction from upper tiers, or proactively for persistence.

Characteristics as seen by storage:
- **Bursty.** A single long-context prefill produces many blocks at once (a 128K
  context = 8192 blocks of 16 tokens). Offload happens in a burst.
- **Many small-ish objects.** Each block is a few MiB; a request emits thousands.
  At the page granularity inside a block, the underlying I/O can look like many
  small random writes if not aggregated.
- **Append-oriented, write-once.** Blocks are never updated in place.
- **High concurrency.** Many sessions offload simultaneously under continuous
  batching.

The danger: naive handling = **lots of small random writes** -> high **write
amplification (写放大)**, SSD wear, unstable P99 write latency.

### The "aggregate small -> sequential large" optimization (关键优化)

MeshFusion's headline KVCache optimization: **aggregate many small, random
KVCache page writes into fewer large, sequential writes** before hitting the
media.

```
Without aggregation:                 With aggregation (MeshFusion):
  page page page page ...              [ ====== big sequential blob ====== ]
  small random 4-64KiB writes          buffer + coalesce in memory,
  -> high write amplification          flush as large sequential writes
  -> SSD GC pressure                   -> low write amplification
  -> P99 write latency jitter          -> stable P95/P99, better SSD endurance
```

Why it works: NVMe SSDs and distributed storage layers (and the FTL/GC inside
SSDs) strongly prefer large sequential writes; coalescing turns a write-amplifying
random pattern into a sequential one, cutting WA close to 1.0 and keeping tail
latency flat under high concurrency.

As a tester you must **measure** this: compare bytes-written-to-media vs
bytes-written-by-app (the write amplification factor) with and without the
aggregation path, and confirm P95/P99 write latency stays stable as concurrency
climbs.

## 3. Read pattern (读取模式)

Reads happen on **prefix lookup** (was this block computed before?) and on
**prefetch / session resume**.

Characteristics:
- **Lookup-then-fetch.** First a metadata lookup by block-hash key (does it
  exist?), then a bulk read of the matching blocks' K,V into GPU memory.
- **Large sequential-ish reads on a hit.** Resuming a long context fetches a long
  contiguous chain of blocks -> high-bandwidth streaming reads, ideally straight
  into GPU memory via GPU Direct Storage.
- **Latency-critical.** A prefix-cache read sits on the TTFT critical path; it
  must beat the cost of recomputing prefill to be worth it. (LMCache insight:
  fetching KV from remote storage primarily benefits **prefill delay / TTFT**.)
- **Hot/cold skew.** Shared prefixes (system prompts, popular RAG documents,
  common multi-turn histories) are read by many requests -> a small set of very
  hot objects; the long tail is cold.

### Prefix caching (前缀缓存) and hit ratio

Prefix caching reuses KV for shared prompt prefixes across requests, sessions,
and even instances. The cache is keyed at block granularity by the chained
token-block hash.

```
reqA: [SYSTEM PROMPT][user question A]   <- SYSTEM PROMPT blocks computed, stored
reqB: [SYSTEM PROMPT][user question B]   <- SYSTEM PROMPT blocks reused (hit!)
                                            only "user question B" needs prefill
```

Hit-ratio determinants:
- Prefix sharing in the workload (RAG, agents, chat all share a lot).
- Eviction policy and cache capacity (file 02).
- **Context truncation halves hit ratio (LMCache finding):** when the serving
  layer truncates/slides the context window, the block-hash chain changes and
  previously cached blocks no longer match. Testers must include truncation
  scenarios; a store that looks great at 90% hit ratio can collapse to ~45% once
  truncation kicks in.

## 4. Hot / cold distribution and tiering pressure

KVCache access is heavily skewed:
- **Hot:** shared system prompts, popular RAG chunks, active sessions' recent
  blocks. Should live in fast tiers (HBM/DRAM) or be quickly promotable.
- **Cold:** old sessions, rarely reused prefixes. Should be demoted to L3
  external storage or evicted.

This skew is what makes tiering (file 02) effective and is the basis of the
**pressure model**: you must drive both a hot working set (to test promotion and
cache hits) and a cold flood (to test eviction, demotion, and miss handling).

## 5. Abstracting a serving workload into a STORAGE ACCESS MODEL

This is the explicit JD skill. The method:

1. **Pick the serving scenario** (long-context, multi-turn, high-concurrency,
   multi-model, multi-tenant, hotspot, hot/cold tiering).
2. **Derive object size** from model config: `block_size_tokens *
   per_token_kv_bytes` (use the file 00 formula). Confirm GQA/MQA.
3. **Derive write volume & pattern:** new tokens/sec * per_token_kv_bytes ->
   bytes/sec; burstiness from prefill batch; concurrency from active sequences.
4. **Derive read volume & pattern:** prefix-hit ratio * fetched-block bytes;
   prefetch on resume = large sequential bursts.
5. **Derive metadata ops:** lookups/sec = blocks/sec offered for reuse (often the
   hidden bottleneck - one lookup per block per request).
6. **Derive the working-set size and skew** (hot fraction) -> drives tier sizing
   and eviction pressure.
7. **Translate to a load-gen config** (object size, R/W mix, queue depth,
   concurrency, key-reuse distribution, burst profile) for fio/vdbench or a
   KV-store-aware harness.

### STORAGE ACCESS MODEL template

```
Object:        block = 16 tokens; size = 16 * per_token_kv_bytes
Write:         offload of new prefill/decoded blocks; bursty; write-once; coalesced
Read:          prefix lookup (metadata) + bulk fetch (sequential, to GPU mem)
Metadata:      lookup per candidate block; hit/miss decision on TTFT path
Key dist:      Zipfian/hot-set for shared prefixes; long cold tail
Concurrency:   = active sequences (continuous batching), changes per iteration
SLO targets:   read p99/p999 latency (bounds TTFT benefit), write p99 stability
```

### PRESSURE MODEL (压力模型) template

The pressure model defines how you push the system toward and past its limits:

```
Dimension          Knob                              Failure you are hunting
-----------------  --------------------------------  ----------------------------
Concurrency        # parallel sessions / QPS         tail-latency blowup, queueing
Capacity           working set vs tier size          eviction storms, miss cliff
Context length     tokens per session                object-count explosion, GC
Burst              prefill batch arrival rate         write-amp spikes, P99 jitter
Hot-set skew       Zipf alpha / shared-prefix ratio  hotspot node imbalance
Truncation         sliding-window on/off             hit-ratio collapse
Churn              session create/destroy rate        metadata/index pressure
Mix               read:write ratio over time         tier promotion/demotion thrash
```

## 6. Scenario -> Storage IO characteristics -> Test parameters (master table)

| Serving scenario | Storage IO characteristics | Key test parameters |
|------------------|----------------------------|---------------------|
| **Long-context** (128K+) | Huge per-session KV; large sequential prefetch reads; massive offload bursts; high object count per session | seq_len 32K-1M; object size from model; measure prefetch/resume latency, write-amp during offload, total objects/session |
| **Multi-turn / agentic** | Growing context per session; high prefix reuse across turns; repeated read of same prefix chain; truncation risk | turns 5-100; shared-prefix ratio 50-95%; toggle context truncation; measure hit ratio per turn |
| **High-concurrency** | Thousands of small lookups/sec; bursty writes; queue buildup; tail latency stress | QPS 1k-100k; active sessions 100-10k; measure p99/p999 read+write, lookup throughput, queue depth |
| **Multi-model** | Different object sizes per model; mixed working sets; namespace isolation | 2-8 models w/ different layers/kv_heads; per-model object size; measure cross-model interference |
| **Multi-tenant** | QoS isolation; noisy-neighbor; per-tenant quota/eviction fairness | N tenants, skewed load; measure SLO isolation, fairness of eviction, quota enforcement |
| **Hotspot** | Few very hot keys read by many; potential node imbalance in shared-everything | Zipf alpha 0.9-1.2; 1-5% hot keys = 80-95% reads; measure per-node balance, hot-key p99 |
| **Hot/cold tiering** | Promotion of hot, demotion/eviction of cold; prefetch effectiveness | working set 1.2-10x cache size; LRU/LFU; measure promotion latency, demotion rate, miss-after-evict |
| **PD disaggregated** | KV transfer prefill->decode over RDMA; store as transfer medium | separate P/D pools; measure KV transfer latency, bandwidth, TTFT contribution |

## How to TEST this (access-model validation)

- **Workload fidelity:** prove your synthetic load reproduces the real serving
  IO. Capture real vLLM/SGLang offload traces (object sizes, key reuse, burst
  timing) and compare distributions (size histogram, inter-arrival, key-reuse
  Zipf) against your generator. A senior tester does not just run fio with random
  4K; they reproduce the *shape* of KVCache IO.
- **Write amplification:** measure WA = bytes_written_to_media /
  bytes_written_by_app, with and without the aggregation path; assert WA stays
  near 1.0 under bursty high-concurrency offload. Watch SSD GC counters.
- **Aggregation correctness + benefit:** verify coalesced writes still read back
  byte-identical (no data corruption from buffering) AND that P95/P99 write
  latency is flat as concurrency scales 1 -> 1000.
- **Prefix-hit ratio:** drive shared-prefix workloads; measure hit ratio and its
  TTFT benefit; then enable context truncation and confirm/quantify the hit-ratio
  drop (expect roughly halving per LMCache).
- **Read-path tail:** measure read p99/p999 for both small lookups and large
  prefetch reads; confirm prefetch read latency < prefill recompute cost (else
  the cache is net-negative).
- **What breaks:** small-random-write storms -> WA explosion + P99 jitter;
  metadata lookup becoming the bottleneck at high QPS; hot-key imbalance in a
  shared-everything cluster; hit-ratio collapse under truncation; prefetch
  saturating NIC/PCIe and starving decode reads.
- **Metrics/SLOs:** read p99 < target us, read p999 bounded; write p99 stable
  under load; WA <= ~1.x; hit ratio at/above target for the workload; lookup
  throughput >= offered QPS; per-node load balance within X%.

## Interview soundbites

- "KVCache offload is a write-once-read-many, content-addressed block workload:
  blocks are keyed by a chained token-block hash so reuse only happens when the
  whole prefix matches."
- "The signature MeshFusion optimization is aggregating many small random KV page
  writes into large sequential writes - that cuts write amplification toward 1.0
  and keeps P95/P99 flat under high concurrency."
- "Reads split into a metadata lookup plus a bulk prefetch; the prefetch sits on
  the TTFT path and only pays off if it's faster than recomputing prefill."
- "Context truncation can halve prefix-cache hit ratio because it changes the
  block-hash chain, so I always test with sliding-window truncation on."
- "I turn a serving scenario into an access model (object size from model config,
  R/W pattern, key-reuse skew, metadata rate) and a pressure model (concurrency,
  capacity vs working set, burst, churn) before I write a single load-gen line."
- "Access is heavily Zipfian - a few shared prefixes dominate reads - so in a
  shared-everything cluster I test for hot-key node imbalance, not just aggregate
  throughput."
