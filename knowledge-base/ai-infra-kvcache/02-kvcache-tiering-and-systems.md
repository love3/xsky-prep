# 02 - KVCache Tiering, PD Disaggregation, and the Systems (Mooncake, LMCache, MeshFusion)

> Goal: understand the multi-tier memory hierarchy for KVCache, the promotion/
> eviction/prefetch mechanics, PD disaggregation, the open-source systems
> (Mooncake, LMCache) and their integration with vLLM/SGLang, and the XSKY
> MeshFusion design in depth - plus how a tester validates all of it.

## 1. The KVCache memory hierarchy (分级存储)

```
        capacity small / cost high / latency low
   ┌──────────────────────────────────────────────┐
   │ L1: GPU HBM        ~ns-us, ~80GB/GPU, $$$$     │  active sequences' KV
   ├──────────────────────────────────────────────┤
   │ L2: Host DRAM      ~100ns-us, ~TB/node, $$$    │  warm KV, recently used
   ├──────────────────────────────────────────────┤
   │ L3: External NVMe / distributed store          │  cold + shared + persistent KV
   │     (MeshFusion, Mooncake Store, LMCache disk)  │  ~100us, ~PB, $ (1/100 HBM)
   └──────────────────────────────────────────────┘
        capacity large / cost low / latency higher
```

XSKY framing: L3 is "external memory (外置显存 / persistent memory)" for
inference - roughly **1/100 the cost of HBM/DRAM** while delivering **>90% of
DRAM performance** on the KVCache access pattern. That price/perf is the whole
business case: keep far more context "warm" than HBM could ever hold.

### Promotion, eviction, prefetch

- **Promotion (晋升):** on access, move/copy a block up toward HBM/DRAM (e.g. on a
  prefix-cache hit, fetch L3 -> DRAM -> HBM).
- **Eviction (淘汰):** when a tier is full, evict by **LRU** (least recently used)
  or **LFU** (least frequently used), or a hybrid. Evicted-but-valuable blocks
  get **demoted** to a lower tier rather than dropped, if they may be reused.
- **Prefetch (预取):** proactively pull likely-needed blocks up before they are
  requested - critical for **session hot-start**: resuming a long-context
  conversation in **seconds** by streaming its KV chain L3 -> HBM ahead of decode.

Testing focus: prove correctness (the right block ends up in the right tier and
reads return correct data), measure hit ratio per tier, and confirm
promotion/prefetch latency is small enough to matter.

## 2. PD disaggregation (PD 分离)

Prefill and decode have opposite resource profiles (file 00). Co-locating them on
one instance causes interference: a long prefill stalls others' decode steps
(head-of-line blocking), hurting TPOT. **PD disaggregation** runs them on
separate instance pools:

```
   ┌──────────────┐   KVCache transfer over RDMA   ┌──────────────┐
   │ PREFILL pool │ ─────────────────────────────► │ DECODE pool  │
   │ compute-heavy│   (move the computed K,V)       │ bw-heavy     │
   └──────────────┘                                 └──────────────┘
         ▲                                                 │
         │ pull cached prefix from KV store (L3)           │ append new KV
         └─────────────────────────────────────────────────┘
                         shared KVCache store
```

Benefits: each pool is sized/tuned independently; TTFT and TPOT no longer fight.
Cost: KVCache must be **transferred** between instances - a storage/networking
problem. The KV store (or a direct RDMA path) is the transfer medium. Testers
measure transfer latency, bandwidth, and its TTFT contribution, plus correctness
of the handoff under failure.

## 3. Mooncake (KVCache-centric disaggregated architecture)

Mooncake is Moonshot AI's (Kimi) serving architecture. Two parts to know:

- **KVCache-centric design:** the architecture is organized around moving and
  reusing KVCache, with PD disaggregation as a first-class concept.
- **Conductor (global scheduler):** schedules requests across prefill/decode
  pools to maximize KVCache reuse and balance load (cache-aware scheduling -
  route a request to where its prefix already lives).
- **Mooncake Store:** a distributed KV cache **storage engine**:
  - Simple object API: **Put / Get** keyed by block hash.
  - **Configurable replicas** for availability of hot KV.
  - **Multi-layer offload**: RAM -> SSD, with **async persistence to a backing
    DFS**.
  - **Eviction tuned for inference** (favor keeping reusable shared prefixes).

```
   request ─► Conductor (cache-aware schedule) ─► Prefill ─► Decode
                                  │                  │          │
                                  └──── lookup/Put/Get ─────────┘
                                          Mooncake Store
                                   RAM ─► SSD ─► async ─► DFS
```

## 4. LMCache (open-source KV offload layer)

LMCache is an open-source KVCache layer for **vLLM and SGLang**. What to know:

- **Purpose:** prefix reuse + PD disaggregation + KV offload to CPU/DRAM/disk/
  remote, so KV computed once can be reused anywhere.
- **Batched movement + pipelining:** moves KV in batches and **overlaps compute
  with IO** (load next blocks while current ones compute) to hide transfer
  latency.
- **Control API** (testable surface): `pin` (keep a block resident),
  `lookup` (is this prefix cached and where), `cleanup`, `move` (between tiers/
  instances), `compress` (shrink KV, e.g. quantize). These are exactly the
  operations a tester drives for functional correctness.
- **Key insight:** remote KV fetch mainly helps **prefill delay / TTFT**; and
  **context truncation can halve hit ratio** (file 01) - LMCache is the source of
  that finding.

## 5. vLLM / SGLang integration points

- **vLLM:** PagedAttention provides block-structured KVCache; automatic prefix
  caching; a **connector** interface (KV connector) lets external stores
  (LMCache, Mooncake, MeshFusion) plug in to offload/fetch blocks. The block_size
  and num_gpu_blocks/num_cpu_blocks are the knobs that define IO granularity.
- **SGLang:** RadixAttention organizes prefix cache as a radix tree for efficient
  shared-prefix reuse; HiCache provides hierarchical KV caching across tiers;
  also supports external connectors.
- For the tester: these are the **clients** that generate the workload. You
  validate the store through these connectors (real integration) and through a
  synthetic harness (controlled stress). MeshFusion adapts to **Mooncake,
  HiCache, LMCache** and serves **vLLM, SGLang**, so cross-stack compatibility is
  itself a test dimension.

## 6. XSKY MeshFusion (星飞推理存储) deep dive

MeshFusion is XSKY's flagship L3 KVCache store - "persistent memory for
long-context inference". It sits within the broader **AIMesh** AI data + memory
fabric (alongside **MeshFS** all-flash parallel FS for training, **MeshSpace**
data lake, and the core **XGFS/XEBS/XEOS** file/block/object products).

### Architecture and design points

| Design point | What it means | Why it matters / test angle |
|--------------|---------------|------------------------------|
| **Shared-Everything symmetric (全对称 share-everything)** | Every node can access any data; no fixed owner, no metadata hotspot; **linear scaling** | Test: no single hotspot node under skewed load; linear throughput as nodes added; any-node access correctness |
| **RDMA + kernel-bypass via usrbio** | Data path bypasses kernel; user-space block IO straight over RDMA | Test: latency/bandwidth vs kernel path; CPU overhead; behavior on NIC/queue saturation |
| **GPU Direct Storage (GDS)** | DMA data path **directly into GPU memory**, skipping the CPU bounce buffer | Test: GDS on vs off latency/bandwidth; correctness of data landing in GPU mem; fallback path |
| **S3 / POSIX compatible** | Standard access in addition to the fast KV path | Test: protocol conformance; data written via fast path readable via S3/POSIX |
| **Aggregate small -> sequential writes** | Coalesce random KV page writes into large sequential writes | Test: write amplification near 1.0; P95/P99 write stability (see file 01) |
| **High-concurrency prefetch / hot-start** | Stream a session's KV chain up for **seconds-level long-context resume** | Test: resume latency for 128K+ context; prefetch bandwidth; concurrent resume of many sessions |
| **Stable P95/P99 under high concurrency** | Tail latency held flat as load climbs | Test: percentile curves vs concurrency; find the knee |
| **Fusion vs disaggregated deployment** | **Fusion (融合部署):** reuse idle CPU + local NVMe on GPU servers as the store. **Disaggregated (分离部署):** dedicated storage nodes | Test both topologies: interference with GPU jobs in fusion mode; network dependence in disaggregated mode |
| **Ecosystem adapters** | Adapts to Mooncake, HiCache, LMCache; serves vLLM, SGLang | Test: each connector's functional + perf parity |

### Claimed performance targets (use as SLO baselines to verify)

| Metric | Claim | How you verify |
|--------|-------|----------------|
| Bandwidth | ~40 GB/s | Sustained sequential read into GPU mem (GDS) under prefetch workload |
| Latency | ~100 us | Read latency p50/p99 for block fetch |
| Cost | ~1/100 of HBM/DRAM | $/GB capacity comparison (commercial, not a test) |
| Perf vs DRAM | >90% of DRAM | Compare end-to-end TTFT/throughput L3 vs DRAM-resident |
| QPS | up 2-5x | A/B serving with vs without MeshFusion under same SLO |
| End-to-end latency | -50% | TTFT/overall latency A/B |
| GPU utilization | up | GPU busy% A/B (less idle waiting on KV) |

A senior tester treats every marketing claim as a **hypothesis with an SLO** and
designs the A/B experiment that confirms or refutes it under a realistic,
trace-driven workload - and reports the conditions under which it holds.

### Fusion vs disaggregated deployment (deployment topology)

```
 Fusion deployment:                     Disaggregated deployment:
 ┌───────────────────────────┐          ┌──────────┐   RDMA   ┌──────────────┐
 │ GPU server                │          │ GPU srv  │ <======> │ Storage nodes │
 │  GPUs + idle CPU + local  │          │ (compute)│          │ (MeshFusion)  │
 │  NVMe = MeshFusion store  │          └──────────┘          └──────────────┘
 └───────────────────────────┘          dedicated, scales independently
 cheap (no extra hw), but shares         clean isolation, but depends on
 CPU/NVMe/PCIe with serving              network; extra hardware
```

Test implications: in **fusion** mode, validate that KV-store IO does not starve
GPU serving (PCIe/CPU contention) and vice versa; in **disaggregated** mode,
validate behavior under network degradation and that scaling storage nodes
independently gives linear gains.

### Where MeshFusion sits in the XSKY product map

```
                AIMesh (AI data + memory fabric)
   ┌───────────────┬──────────────────┬───────────────────┐
   │ MeshFusion    │ MeshFS           │ MeshSpace          │
   │ 星飞推理存储   │ all-flash        │ data lake          │
   │ L3 KVCache    │ parallel FS for  │ (analytics/        │
   │ inference     │ training         │  governance)       │
   └───────────────┴──────────────────┴───────────────────┘
            built on core XSKY storage:
            XGFS (file) / XEBS (block) / XEOS (object)
```

Reading the stack as a tester: training reads/writes go to **MeshFS** (high
sequential bandwidth, checkpoint IO); inference KVCache goes to **MeshFusion**
(low-latency random-ish block IO, prefix reuse); both ride the same fabric and
core engines. A given test campaign should be clear which product and which IO
profile it targets - training checkpoint throughput is a different test from
KVCache p99 read latency.

## How to TEST this (tiering, systems, MeshFusion)

- **Tiering correctness:** write a block, force it through L1->L2->L3 demotion
  (fill upper tiers), then read it back and assert byte-identical and that the
  serving result (generated tokens) is unchanged. Correctness must hold across
  every tier transition.
- **Eviction policy:** drive a working set larger than cache; assert LRU/LFU
  evicts the expected victims; confirm hot/shared prefixes survive (inference-
  tuned eviction); measure miss-after-evict cost.
- **Hit ratio per tier:** instrument hits at L1/L2/L3 and misses; validate the
  prefetch raises L1/L2 hit ratio for resume scenarios.
- **Prefetch / hot-start:** measure long-context (128K) session resume latency
  (target: seconds); scale to many concurrent resumes; confirm prefetch bandwidth
  approaches the ~40 GB/s claim and doesn't starve decode.
- **PD disaggregation:** measure KV transfer latency/bandwidth prefill->decode;
  inject failure mid-transfer and assert correct retry/recompute, no corruption.
- **Connector parity:** run the same workload through LMCache, Mooncake, and
  native connectors; compare hit ratio, latency, correctness.
- **Failover:** kill a store node mid-serving; with replicas, assert continued
  service and bounded latency spike; without, assert graceful miss + recompute
  (no crash, no wrong tokens). Verify async-persisted KV survives full restart.
- **What breaks:** tier-transition data races (block read while being demoted);
  eviction storms collapsing hit ratio; prefetch saturating NIC/PCIe; fusion-mode
  contention degrading GPU utilization; stale/incorrect block returned after a
  hash collision or truncation; transfer corruption in PD handoff.
- **Metrics/SLOs:** per-tier hit ratio, promotion/eviction rates, resume latency,
  KV transfer latency/bandwidth, end-to-end TTFT improvement, GPU util delta,
  failover time and correctness.

## Interview soundbites

- "KVCache tiers as L1 HBM, L2 DRAM, L3 external store; MeshFusion is the L3 -
  external memory at ~1/100 the cost of HBM with >90% of DRAM performance, so you
  keep far more context warm."
- "PD disaggregation splits compute-bound prefill from bandwidth-bound decode so
  they stop interfering, but it turns KVCache into data you must transfer over
  RDMA - that's a storage and network correctness test."
- "Mooncake is KVCache-centric: Conductor schedules cache-aware, and Mooncake
  Store is a Put/Get engine with replicas, RAM->SSD->DFS offload, and inference-
  tuned eviction. LMCache is the open-source offload layer for vLLM/SGLang with a
  pin/lookup/move/compress control API."
- "MeshFusion is shared-everything symmetric, so there's no metadata hotspot and
  it scales linearly - which means my hotspot tests target per-node balance under
  Zipfian keys, not just aggregate throughput."
- "The data path is RDMA + kernel-bypass (usrbio) plus GPU Direct Storage so data
  DMAs straight into GPU memory; I test GDS on/off for latency, bandwidth, and
  correct landing in GPU mem, plus the fallback path."
- "I treat every claim - 40 GB/s, ~100us, 2-5x QPS, -50% latency - as an SLO
  hypothesis and build the trace-driven A/B experiment that proves the conditions
  under which it holds."
