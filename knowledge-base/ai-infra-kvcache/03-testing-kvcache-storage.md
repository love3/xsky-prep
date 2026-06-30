# 03 - Testing a KVCache Store: A Concrete Test Plan

> Goal: a complete, senior-level test plan for a KVCache store like MeshFusion -
> functional, performance, and reliability - with the metrics/SLOs to assert and
> a worked test matrix you could hand to a team.

## 0. Test strategy and the System Under Test (SUT)

```
   Load source                    SUT                         Observability
 ┌───────────────┐        ┌─────────────────────┐        ┌──────────────────┐
 │ real: vLLM/   │  KV    │ KVCache store        │        │ store metrics    │
 │ SGLang + LMC/ │ ─────► │ (MeshFusion)         │ ─────► │ tier hit ratios  │
 │ Mooncake conn │ blocks │  metadata + tiers    │        │ p99/p999 lat     │
 ├───────────────┤  Put/  │  L1/L2/L3, replicas, │        │ write amp, GC    │
 │ synthetic:    │  Get/  │  aggregation, GDS    │        │ throughput GB/s  │
 │ KV-aware gen  │ lookup │                      │        │ NIC/PCIe/SSD     │
 └───────────────┘        └─────────────────────┘        └──────────────────┘
```

Two load sources, both required:
- **Real stack** (vLLM/SGLang + connector): proves end-to-end correctness and the
  real IO shape; lets you measure TTFT/TPOT/QPS the business cares about.
- **Synthetic KV-aware generator**: lets you control object size, key-reuse skew,
  burst, concurrency precisely and push to limits the real stack can't easily
  reach. Must be validated against real traces (file 01).

Define SLOs up front, per workload. Test = assert SLOs + find the breaking point.

## 1. Functional tests (correctness first)

| Area | Test | Pass criteria |
|------|------|---------------|
| **Put/Get** | Put a block, Get it back | Byte-identical K,V; correct key |
| **Block reuse / prefix hit** | Two requests share a prefix; second should hit | Second request reuses cached blocks; generated tokens identical to no-cache run |
| **Hash/key integrity** | Different prefixes that collide in a weak hash | No false-positive reuse; mismatched prefix never returns wrong block |
| **Eviction correctness** | Fill cache > capacity; force eviction | LRU/LFU victim is the expected one; hot/shared prefixes retained (inference-tuned) |
| **Tier demotion/promotion** | Force block L1->L2->L3 and back | Data correct at every tier; serving result unchanged |
| **Replica** | Write with N replicas | All replicas byte-identical; Get served from any replica |
| **Persistence** | Async persist to DFS, restart store | Persisted blocks survive full restart and read back correct |
| **Recovery** | Crash mid-write (before/after ack) | Acked writes durable; un-acked writes either fully present or fully absent (no torn block) |
| **Truncation behavior** | Enable sliding-window context truncation | Hit ratio drops as expected; no incorrect reuse from stale chain |
| **Protocol parity** | Write via fast KV path, read via S3/POSIX | Same bytes via both interfaces |
| **Connector parity** | LMCache vs Mooncake vs native | Same correctness across connectors |

Correctness rule for a cache: a cache may legally **miss** (return "not found")
but must **never** return wrong data. Most of your functional energy goes to
proving "never wrong," especially across eviction, tiering, truncation, and
hash-collision edges.

## 2. Performance tests

Metrics that matter (assert percentiles, not just averages):

| Metric | Definition | Why |
|--------|------------|-----|
| **Read latency p50/p99/p999** | Block fetch latency | Bounds TTFT benefit; tail matters for SLO |
| **Write latency p99** | Offload write latency | Must stay stable under bursty concurrency |
| **Throughput GB/s** | Sustained read/write bandwidth | vs ~40 GB/s claim; prefetch capacity |
| **Lookup throughput (ops/s)** | Metadata lookups served | Often the hidden bottleneck at high QPS |
| **Prefix-cache hit ratio** | hits / lookups | Drives the whole value proposition |
| **TTFT improvement** | with-cache vs recompute | The end-to-end payoff |
| **Prefetch / resume latency** | Time to warm a long-context session | Target: seconds for 128K |
| **Write amplification (WA)** | media_bytes / app_bytes | Validates aggregation; SSD endurance |

### Core performance scenarios

1. **Read tail under concurrency:** sweep concurrency 1 -> 10k; plot read
   p50/p99/p999. Find the knee; assert p99 holds < SLO up to target concurrency.
2. **Write stability under burst:** drive bursty prefill offload; assert write
   p99 stays flat and WA stays near 1.0 (aggregation working).
3. **Hit ratio under realistic mix:** trace-driven multi-turn + RAG workload;
   measure hit ratio; then toggle truncation and quantify the drop.
4. **Throughput / bandwidth:** sustained sequential prefetch into GPU mem (GDS);
   compare against the ~40 GB/s claim; measure GDS on vs off.
5. **TTFT A/B:** same serving workload with and without the store; measure TTFT
   p50/p99 and QPS at fixed SLO (target: -50% latency, 2-5x QPS).
6. **Scaling:** add nodes (shared-everything); assert near-linear throughput and
   no hotspot under Zipfian keys.

## 3. Reliability / chaos tests

| Fault | Injection | Expected behavior |
|-------|-----------|-------------------|
| **Node loss (with replica)** | Kill a store node mid-serving | Continued service from replicas; bounded latency spike; no wrong data |
| **Node loss (no replica)** | Kill node holding unique blocks | Graceful miss -> recompute; no crash, correct tokens |
| **Cache miss storm** | Flush/cold-start under live QPS | System degrades gracefully (recompute path), recovers hit ratio; no cascading overload |
| **Eviction under pressure** | Working set >> capacity, sustained | Stable eviction, no OOM, hit ratio degrades predictably, no thrash collapse |
| **Network degradation** | Inject RDMA latency/loss/partition | Disaggregated mode: bounded degradation, correct retries |
| **NIC/PCIe saturation** | Max prefetch + decode reads together | Fair sharing; decode reads not starved beyond SLO |
| **Mid-transfer failure (PD)** | Fail KV handoff prefill->decode | Correct retry/recompute, no corruption |
| **Disk full / SSD GC spike** | Fill media; trigger GC | Backpressure, no data loss, bounded latency impact |
| **Restart / power loss** | Hard kill whole store | Async-persisted data survives; no torn blocks; fast recovery |

Reliability assertions combine **availability** (does service continue), **tail
latency during fault** (how bad is the spike), **recovery time** (how fast back
to SLO), and above all **correctness** (never wrong tokens).

## 4. Worked example test matrix

Target SUT: MeshFusion-like L3 KV store, 70B GQA model, block_size=16
(~5 MiB objects), 8-node shared-everything cluster, RDMA + GDS.

| ID | Type | Scenario | Workload params | Inject | SLO / assertion |
|----|------|----------|-----------------|--------|-----------------|
| F-01 | Func | Put/Get integrity | 1M random blocks | none | 100% byte-identical |
| F-02 | Func | Prefix reuse correctness | 90% shared system prompt | none | reused; tokens == no-cache baseline |
| F-03 | Func | Eviction victim | WS=2x cap, LRU | none | expected victims; hot prefix retained |
| F-04 | Func | Tier round-trip | force L1->L3->L1 | tier fill | correct at every tier |
| F-05 | Func | Persistence/restart | async persist | hard restart | persisted blocks correct, no torn |
| F-06 | Func | Truncation safety | sliding window on | none | no wrong reuse; hit ratio drops |
| P-01 | Perf | Read tail vs concurrency | conc 1->10k, fetch | none | p99 < 200us to target conc |
| P-02 | Perf | Write stability + WA | bursty offload, conc 1->1k | none | write p99 flat; WA <= 1.2 |
| P-03 | Perf | Hit ratio realistic | multi-turn+RAG trace | none | hit ratio >= target |
| P-04 | Perf | Truncation hit drop | P-03 + truncation | none | quantify (~halving expected) |
| P-05 | Perf | Bandwidth/GDS | sequential prefetch | GDS on/off | approach 40 GB/s; GDS faster |
| P-06 | Perf | Resume latency | 128K context resume, conc 100 | none | seconds-level resume |
| P-07 | Perf | TTFT A/B | real vLLM, with/without store | none | TTFT -50%, QPS 2-5x at SLO |
| P-08 | Perf | Linear scaling | nodes 2->8, Zipf keys | none | near-linear; per-node balance +/-X% |
| R-01 | Rel | Node loss w/ replica | live QPS | kill 1 node | service continues; bounded spike |
| R-02 | Rel | Node loss no replica | live QPS | kill 1 node | graceful miss->recompute; correct |
| R-03 | Rel | Miss storm | cold start under load | flush cache | graceful recovery; no overload cascade |
| R-04 | Rel | Eviction pressure | WS=10x cap, sustained | none | no OOM; predictable degradation |
| R-05 | Rel | Network degrade | disaggregated | +latency/loss | bounded degradation; correct retries |
| R-06 | Rel | PD transfer fault | PD disagg | fail handoff | retry/recompute; no corruption |
| R-07 | Rel | Power loss | full cluster | hard kill | persisted survive; fast recovery |

## 5. Test environment, tooling, and automation

A senior tester owns the harness, not just the cases.

### Environment topology

```
 ┌─────────────────────────────────────────────────────────────┐
 │ GPU servers (vLLM/SGLang + connector)   RDMA fabric  100/400G │
 │   model: 70B GQA, block_size=16                               │
 ├─────────────────────────────────────────────────────────────┤
 │ KVCache store cluster (MeshFusion): 8 nodes, NVMe, GDS-capable │
 ├─────────────────────────────────────────────────────────────┤
 │ Load orchestrator + metrics (Prometheus/Grafana) + trace store │
 └─────────────────────────────────────────────────────────────┘
```

Pin variables that silently invalidate results: model + GQA config, block_size,
dtype (BF16 vs FP8 KV), connector version, RDMA/GDS enabled, replica count,
compaction/tier config, CPU/NIC/PCIe topology. Record them in every report.

### Instrumentation you must collect

- Store-side: per-tier hit/miss, eviction/promotion counts, write amplification,
  GC activity, queue depths, per-node load balance.
- Path-side: NIC throughput/errors, PCIe bandwidth, GDS bytes, SSD wear/GC.
- Serving-side: TTFT, TPOT, QPS, preemption/recompute counts, GPU util.
- Correctness: golden-token comparison hashes per request.

### Sample synthetic harness (pseudocode)

```python
# KV-aware load generator validated against real vLLM offload traces
cfg = dict(block_bytes=5*MiB, zipf_alpha=1.0, shared_prefix_ratio=0.9,
           concurrency=4096, read_write_ratio=4, truncation=False)

def session(prefix_id):
    blocks = build_prefix_chain(prefix_id, cfg)     # chained hash keys
    for blk in blocks:
        if store.lookup(blk.key):                   # metadata op (TTFT path)
            kv = store.get(blk.key)                  # bulk read, ideally GDS->GPU
            assert kv.checksum == golden[blk.key]    # never-wrong assertion
        else:
            kv = compute_prefill(blk)                # cache miss -> recompute
            store.put(blk.key, kv)                   # write-once, coalesced
    record(ttft, read_p99, write_p99, hit_ratio)

drive(session, qps=cfg_qps, dist=zipf(cfg.zipf_alpha))
assert percentile(read_latencies, 99.9) < SLO.read_p999
assert write_amplification() <= SLO.max_wa
```

### Automation / CI

- Gate merges on a fast functional suite (F-01..F-06) running against a small
  cluster; nightly perf suite (P-*) on full hardware with percentile regression
  detection (fail if p99 regresses > X%); weekly chaos suite (R-*).
- Store every run's full metric series + config fingerprint so regressions are
  bisectable. Treat a p99/hit-ratio/WA regression as a build failure, not a note.

## 6. Reporting

A senior report states, per test: the workload model (access + pressure), the SLO
target, the measured percentiles (not averages), the breaking point and its
symptom, and the conditions under which marketing claims hold. Always attach the
percentile curves and the WA/hit-ratio plots, not just pass/fail.

## How to TEST this (meta-practices)

- **Validate the load generator first** against real traces - distribution match
  on object size, key-reuse (Zipf), burst inter-arrival. An unrealistic load
  gives confident wrong answers.
- **Always measure tail (p99/p999), never just mean** - KVCache reads sit on the
  TTFT critical path; the tail is what users feel.
- **Correctness under every perf/chaos test** - assert generated tokens equal a
  golden baseline; a fast store that returns wrong KV is a defect, not a feature.
- **A/B everything claimed** - with vs without store, GDS on/off, aggregation
  on/off, replica on/off - isolate each variable.
- **What breaks (watch list):** WA explosion under small random writes; metadata
  lookup bottleneck at high QPS; hot-key node imbalance; hit-ratio collapse under
  truncation; prefetch starving decode; torn blocks on crash; tier-transition
  races.
- **Metrics/SLOs to assert:** read p99/p999, write p99 stability, throughput
  GB/s, lookup ops/s, hit ratio (with/without truncation), WA, resume latency,
  TTFT improvement, failover time, recovery time, correctness == golden.

## Interview soundbites

- "A cache may miss but must never return wrong data - most of my functional
  effort proves 'never wrong' across eviction, tiering, truncation, and hash
  edges, with generated tokens checked against a golden baseline."
- "I drive the store two ways: a real vLLM/SGLang stack for end-to-end TTFT/QPS
  truth, and a trace-validated synthetic generator to control skew, burst, and
  concurrency and push past limits."
- "Performance is a percentile story - I assert p99/p999 read latency and write
  p99 stability under concurrency, plus write amplification near 1.0 to prove the
  small-to-sequential aggregation works."
- "I treat vendor claims (40 GB/s, ~100us, 2-5x QPS, -50% latency) as SLO
  hypotheses and build the controlled A/B that states the conditions they hold
  under."
- "My reliability matrix separates availability, tail-during-fault, recovery
  time, and correctness - killing a node with replicas must keep serving, without
  replicas must degrade to recompute, and neither may corrupt tokens."
- "The deliverable is a test matrix mapping each serving scenario to an access
  model, pressure model, injection, and an SLO assertion - not a pile of ad-hoc
  fio runs."
