# 02 — KVCache & AI-Infra (Q&A) — THE DIFFERENTIATOR

Go deep here. This is where XSKY (MeshFusion / 星飞推理存储) wants to see real understanding. Always connect to "what the storage sees" and "how I would test it".

---

## Q1. What is KVCache (KV 缓存) and how do you size it?

**Model answer.** In transformer attention each token attends to all previous tokens via Key and Value tensors. Recomputing K/V for the whole context at every decode step is wasteful, so we cache them — the **KVCache**. Per token we store, for every layer and every KV head, a key vector and a value vector. The size is roughly:

```
KVCache_bytes ≈ 2 (K and V) × num_layers × num_kv_heads × head_dim × seq_len × dtype_bytes × batch
```

For a 70B-class model with long context this is tens of GB per request — it grows linearly with sequence length and with the number of concurrent sequences, which is exactly why long-context + multi-turn hits the **memory wall (显存墙)** and why offloading to a storage tier matters. GQA/MQA reduce kv_heads to shrink it; quantization (FP8/INT8 KV) shrinks dtype.

**Key points to hit**
- KV per layer per kv-head per token; the 2×layers×kv_heads×head_dim×seq_len×dtype formula.
- Linear in seq_len and batch ⇒ explodes with long context/multi-turn.
- GQA/MQA and KV quantization reduce it.
- This is the motivation for tiering/offload.

**How to test it**
- Validate measured GPU memory vs the formula across model/context configs; this calibrates the access/pressure model and capacity sizing for the store.

---

## Q2. Prefill vs decode (预填充 vs 解码) — what does each stress in storage?

**Model answer.** **Prefill** processes the entire prompt in parallel in one shot: it is **compute-bound (GPU FLOPs)**, builds the full KVCache for the prompt, and dominates **TTFT**. From the storage view prefill is a **bursty large write** of many KV pages (and, with prefix caching, a **large prefix read** to avoid recompute). **Decode** generates one token at a time, each step reading the whole KVCache and appending one token's KV: it is **memory-bandwidth-bound**, drives **TPOT/ITL**, and from the storage view is small incremental appends plus continuous KV reads. So: prefill stresses write bandwidth and prefix-read latency (TTFT); decode stresses read bandwidth/latency and sustained small ops. PD disaggregation exists precisely because these two have opposite resource profiles.

**Key points to hit**
- Prefill: compute-bound, builds KV, bursty large write + prefix read, → TTFT.
- Decode: bandwidth-bound, appends KV, → TPOT/ITL.
- Storage stress differs: write/prefix-read vs sustained read.
- Motivates PD disaggregation.

**How to test it**
- Separate benchmarks: prefill-heavy (long prompts, high arrival) measuring write GB/s + prefix-read P99→TTFT; decode-heavy (long generations) measuring read bandwidth and append latency→TPOT.

---

## Q3. Why offload KVCache to external storage at all? What's the value?

**Model answer.** HBM is tiny and expensive. Three wins from offloading to a DRAM/NVMe tier: (1) **Capacity** — hold far more KV than HBM, enabling longer context and bigger batch without OOM. (2) **Reuse** — persist KV so a shared system prompt or a multi-turn session's prefix is computed once and reused across requests, sessions, even instances (prefix caching), cutting prefill compute and TTFT. (3) **Cost** — MeshFusion's L3 stores KV at roughly 1/100 of HBM cost while delivering >90% of DRAM performance, so you trade a tiny latency increase for huge capacity/cost gains. Net effect cited by XSKY: QPS up 2–5×, end-to-end latency down ~50%. The catch is that the store must be fast and tail-stable, because a slow KV fetch directly inflates TTFT.

**Key points to hit**
- HBM scarce/expensive; offload buys capacity, reuse, cost.
- Prefix reuse across request/session/instance cuts prefill + TTFT.
- ~1/100 HBM cost, >90% DRAM perf; QPS 2–5×, e2e latency −50%.
- Constraint: tail latency of fetch feeds TTFT.

**How to test it**
- A/B with and without external KV tier: measure TTFT, QPS, GPU utilization, and prefix hit ratio; prove the store's P99 read is low enough not to regress TTFT.

---

## Q4. Describe the KVCache storage ACCESS MODEL (访问模型).

**Model answer.** What the store actually sees:
- **Writes**: produced during prefill, bursty and concurrent; physically many small per-layer KV pages (KB-scale) per token-block. A good store **aggregates these into large sequential/append writes** to cut write amplification. Write volume scales with prompt length × concurrency.
- **Reads**: **prefix lookups keyed by a token-block hash chain** — "do we already have KV for this block of tokens?" — followed by **large sequential reads** of the matched prefix into GPU memory (ideally via GPU Direct Storage / kernel-bypass). Plus **prefetch** on session hot-start to hide latency.
- **Metadata**: high-QPS small index lookups on the block-hash → location map; plus eviction/lifecycle churn.
- **Locality**: heavy reuse of shared prefixes and multi-turn sessions (Zipfian hot set) over a long cold tail of unique contexts.

**Key points to hit**
- Write: bursty, small pages, aggregate to sequential append.
- Read: block-hash prefix lookup + large sequential fetch + prefetch, into GPU memory.
- Metadata: high-QPS hash index.
- Locality: Zipfian hot prefixes + cold tail.

**How to test it**
- Build a replayer that emits this exact pattern (block-hash keyed pages, bursty prefill writes, prefix reads, prefetch) rather than a generic fio stream — see Q19.

---

## Q5. Describe the KVCache storage PRESSURE MODEL (压力模型).

**Model answer.** The pressure dimensions that break a KV store and that I must cover:
- **Long context (长上下文)**: very large per-request KV → large sequential transfers, capacity and bandwidth pressure, eviction churn.
- **Multi-turn (多轮会话)**: repeated, growing prefix reads/writes; extremely hit-ratio sensitive; tests prefix correctness over a session lifecycle.
- **High concurrency (高并发)**: many simultaneous sessions → queue buildup, contention, tail-latency blowup; this is where P99/P999 matters most.
- **Multi-model (多模型)**: different layer counts/head dims → different page sizes and access granularity in one cluster.
- **Multi-tenant (多租户)**: isolation, QoS, noisy-neighbor; one tenant's burst must not wreck another's TTFT.
- **Hot/cold tiering (冷热分层)**: eviction policy correctness, prefetch timing, promotion/demotion under churn.

**Key points to hit**
- Six dimensions: long-context, multi-turn, concurrency, multi-model, multi-tenant, hot/cold.
- Each maps to a concrete failure mode (capacity, hit-ratio, tail, page-size, isolation, eviction).
- Tail latency is the headline SLO under concurrency.

**How to test it**
- Build a parameterized matrix across these six dimensions; for each, define the SLO (hit ratio, P99, GB/s) and the breaking-point you search for.

---

## Q6. Explain prefix caching (前缀缓存) and prefix hit ratio. What reduces the hit ratio?

**Model answer.** Prefix caching reuses already-computed KV for a shared leading token sequence. Tokens are chunked into fixed-size blocks; each block is keyed by a **rolling/chain hash of all tokens up to it** (so block N's key depends on blocks 0..N), giving a content-addressed, prefix-aware key. If an incoming request shares a prefix (same system prompt, same conversation history), the matching blocks are fetched instead of recomputed — directly cutting prefill and TTFT. **Hit ratio** is the headline efficiency metric. What kills it: prompt diversity (few shared prefixes), **eviction** of hot prefixes under capacity pressure, **context truncation/compaction** (LMCache's insight: truncating context can roughly halve the prefix hit ratio because the hash chain breaks), small block size losing matches, and per-request unique tokens early in the prompt (a single different token at position 0 invalidates the whole chain).

**Key points to hit**
- Block-hash chain keying = content-addressed, prefix-aware.
- Hit ratio is the efficiency KPI; tied to TTFT savings.
- Hit-ratio killers: diversity, eviction, truncation/compaction (LMCache: can halve it), block size, early-token divergence.

**How to test it**
- Drive workloads with controlled prefix overlap (shared system prompt %, multi-turn depth), measure hit ratio vs TTFT; then inject truncation/eviction and quantify the hit-ratio drop. Verify a hit returns correct KV (oracle), not just "found".

---

## Q7. What is PD disaggregation (PD 分离) and what does it mean for storage?

**Model answer.** Prefill and decode have opposite resource profiles (compute-bound vs bandwidth-bound), so co-locating them causes interference — a long prefill stalls ongoing decodes (head-of-line), hurting TPOT. **PD disaggregation** runs prefill workers and decode workers on separate GPU pools. The catch: the KVCache built by the prefill node must be **transferred to the decode node** — over RDMA, or through a shared KV store like MeshFusion/Mooncake. This makes the KV store a first-class data-plane component: it must move tens of GB/s with low, stable latency, ideally GPU-to-GPU/GPU-to-storage with kernel-bypass. So PD disaggregation turns KVCache movement into a storage/network benchmark.

**Key points to hit**
- Prefill/decode opposite profiles ⇒ interference ⇒ separate pools.
- KV must transfer P→D (RDMA or shared KV store).
- Store becomes a high-bandwidth, tail-stable data-plane element.

**How to test it**
- Measure KV transfer bandwidth and P99 latency P→D; test under concurrency; verify decode TPOT isn't degraded by transfer tail; compare RDMA direct vs shared-store path.

---

## Q8. Explain the L1/L2/L3 tiering (冷热分层) with eviction and prefetch.

**Model answer.** KVCache lives in a hierarchy: **L1 = HBM** on the GPU (smallest, fastest, hottest active KV), **L2 = host DRAM** (warm, recently used), **L3 = NVMe/MeshFusion** (large, persistent, cold + shared prefixes, ~1/100 HBM cost, >90% DRAM perf). A scheduler promotes/demotes blocks. **Eviction** policy (LRU/LFU/cost-aware) decides what leaves a tier under pressure — evicting a hot shared prefix is expensive because it must be recomputed or refetched. **Prefetch** hides L3 latency: on session hot-start, proactively pull the session's prefix from L3 to L2/L1 before decode needs it. The store's job is to make L3 fast and predictable enough that the tier boundary is invisible.

**Key points to hit**
- L1 HBM / L2 DRAM / L3 NVMe(MeshFusion); promote/demote.
- Eviction policy correctness; evicting hot prefix is costly.
- Prefetch hides L3 latency on hot-start.
- L3 must be tail-stable to hide the boundary.

**How to test it**
- Drive capacity over each tier's size, verify eviction picks cold blocks (not hot prefixes), measure post-eviction hit-ratio and TTFT impact.
- Prefetch test: cold session start, measure prefetch latency and whether it lands before first decode read; verify correctness of prefetched KV.

---

## Q9. What are Mooncake and LMCache, and how does MeshFusion relate?

**Model answer.** **Mooncake** (Kimi/Moonshot) is a KVCache-centric disaggregated architecture: a **KVCache Store** (pooled DRAM/SSD across the cluster) plus a **Conductor** scheduler that does prefix-aware, KV-aware request scheduling and PD disaggregation. **LMCache** is an open-source KV layer for vLLM/SGLang that offloads/shares KV across DRAM/disk/remote and across instances; a known insight is that context truncation can roughly halve prefix hit ratio. **MeshFusion** is XSKY's L3 persistent KVCache store ("星飞推理存储") — it integrates with these ecosystems (Mooncake / HiCache / LMCache as connectors, vLLM/SGLang as engines) and provides the Shared-Everything, RDMA/kernel-bypass, GPU-Direct backend underneath them. So MeshFusion is the storage layer; Mooncake/LMCache are the orchestration/connector layers it plugs into.

**Key points to hit**
- Mooncake = KVCache Store + Conductor scheduler, PD-disaggregated, prefix-aware.
- LMCache = open-source KV offload/share for vLLM/SGLang; truncation halves hit ratio.
- MeshFusion = L3 persistent store integrating Mooncake/HiCache/LMCache + vLLM/SGLang.
- Layering: engine → connector(LMCache/Mooncake) → MeshFusion L3.

**How to test it**
- Integration tests through each connector path; verify KV written by vLLM via LMCache lands in MeshFusion and is correctly read back across instances; measure end-to-end hit ratio and TTFT through the full stack.

---

## Q10. How does MeshFusion cut write amplification and stabilize P99?

**Model answer.** Two mechanisms. **Write amplification (写放大)**: KVCache writes are many small per-layer pages; written naively each costs a sub-page device write, amplifying media writes and latency. MeshFusion **aggregates small KV page writes into large sequential/append writes**, so it writes the device the way SSDs like (big sequential), cutting WA and SSD wear. **P99 stability**: Shared-Everything placement means no single owner node becomes a hotspot under skew; RDMA + kernel-bypass (usrbio) + GPU Direct Storage removes CPU-copy and syscall jitter from the path; and the sequential write pattern avoids compaction/GC spikes. The result is the cited ~40GB/s at ~100us with stable P95/P99 — and stable tail is what actually protects TTFT.

**Key points to hit**
- Aggregate small pages → large sequential append → low WA, less wear.
- Shared-Everything → no hotspot under skew.
- RDMA + kernel-bypass + GDS → no copy/syscall jitter → stable tail.
- ~40GB/s, ~100us, stable P95/P99; tail protects TTFT.

**How to test it**
- Measure WA (device bytes / app bytes) with and without aggregation.
- Sustained high-concurrency soak watching P95/P99/P999 stability (no sawtooth from GC/compaction).
- Verify RDMA/GDS path vs fallback path latency distribution.

---

## Q11. Which metrics and SLOs define a healthy KVCache store?

**Model answer.** I'd assert these as release gates:
- **TTFT** (and its delta vs no-cache) — the user-facing win.
- **Prefix hit ratio (命中率)** — efficiency; track over session/workload.
- **Read P99/P999 and write P99/P999** — tail stability, because tail feeds TTFT.
- **Bandwidth (GB/s)** for prefill writes and prefix reads (target ~40GB/s class).
- **Prefetch latency** and prefetch hit-before-need rate.
- **Write amplification** — endurance + latency proxy.
- **Eviction/recall correctness** — no false hits, correct KV returned.
- **QPS** at the lookup layer; **integrity after failover**; **GPU utilization** (storage shouldn't starve GPUs).

**Key points to hit**
- TTFT, hit ratio, P99/P999 R/W, GB/s, prefetch latency, WA, QPS, integrity, GPU util.
- Tail latency over average; define thresholds before running.
- Correctness oracle on hits, not just hit counts.

**How to test it**
- Every metric wired to Prometheus/Grafana with a regression baseline; CI fails the build if any SLO regresses beyond tolerance.

---

## Q12. Test design: "design a test for a KVCache store" — give the scenario matrix.

**Model answer.** I'd structure it as workload × pressure × fault, with explicit SLOs:

| Scenario | What it stresses | Key SLO |
|---|---|---|
| Long-context (长上下文) | large sequential R/W, capacity, eviction | GB/s, P99, no OOM |
| Multi-turn (多轮会话) | growing prefix R/W, hit ratio | hit ratio, TTFT |
| High-concurrency (高并发) | queueing, tail | P99/P999, QPS |
| Multi-model (多模型) | varied page sizes | per-model P99 |
| Multi-tenant (多租户) | isolation/QoS, noisy neighbor | per-tenant TTFT, fairness |
| Hotspot (热点) | Zipfian shared prefix | hot-key latency, no hot node |
| Cold/hot tiering (冷热分层) | eviction + prefetch | hit ratio after evict, prefetch latency |

Each cell has a correctness oracle (returned KV matches), a load profile, and a fault overlay (node/disk/network during the run). I'd find the breaking point (knee) for each pressure dimension, then run a 24–72h soak at the target SLO.

**Key points to hit**
- Matrix of the six pressure dimensions + hotspot.
- Each cell: SLO + oracle + load profile + fault overlay.
- Find knee, then soak.

**How to test it**
- Parameterized harness driving the KV replayer; auto-sweep parameters; auto-compare to baseline; generate report.

---

## Q13. How do you abstract a vLLM/SGLang serving workload into a storage benchmark?

**Model answer.** I capture the serving behavior and turn it into a storage-level access trace. Concretely: (1) characterize the request distribution — prompt length, output length, arrival rate, multi-turn depth, shared-prefix ratio (e.g., a common system prompt), model config (layers/kv_heads/head_dim/dtype). (2) Translate to storage ops — each prefill = N KV-page writes keyed by block-hash chain; each prefix match = a prefix read; each decode step = appends + reads. (3) Replace the GPU/model with a **replayer** that issues exactly those keyed page reads/writes at the measured sizes, QPS, and key-distribution (Zipfian for shared prefixes) so the store is exercised without burning GPUs. (4) Validate the abstraction by correlating replayer-measured P99/hit-ratio with real vLLM-driven TTFT on a small reference run. This is exactly JD point 2: "abstract the upper business flow into a storage access and pressure model."

**Key points to hit**
- Characterize: prompt/output len, arrival, multi-turn, shared-prefix %, model dims.
- Map to keyed page R/W with block-hash, Zipfian key dist.
- Build a GPU-free replayer; validate against real vLLM small run.
- This is literally JD requirement #2.

**How to test it**
- Run real vLLM+LMCache to record a KV access trace, derive parameters, feed the replayer; verify the replayer reproduces the same storage-side metrics, then scale the replayer beyond what GPUs allow.

```python
# sketch of a KVCache replayer op model
for req in workload:                       # arrivals (e.g., Poisson)
    blocks = block_hash_chain(req.tokens)  # content-addressed, prefix-aware keys
    hit_len = store.longest_prefix(blocks) # prefix lookup (metadata, high QPS)
    store.read(blocks[:hit_len])           # large sequential prefix read -> GPU mem
    store.write(kv_pages(blocks[hit_len:]))# bursty small pages -> aggregated append
    for _ in range(req.output_len):        # decode
        store.append(one_token_kv)         # small append + KV reads
```

---

## Q14. Why does tail latency (P99/P999) matter more than average for a KV store?

**Model answer.** TTFT is gated by the slowest necessary KV fetch, and a serving system fans out many KV reads per request across layers/blocks — so the request inherits the tail, not the mean (fan-out amplifies tail). A 100us average with a 50ms P999 still produces user-visible TTFT spikes and SLA misses, and under high concurrency the tail is exactly when queueing, eviction, compaction, or recovery hits. So I gate on P99/P999, not average, and I specifically hunt for tail sources: GC/compaction, lock contention, queue buildup, network jitter, slow disks. This is also why MeshFusion's "stable P95/P99" claim is the one I'd scrutinize hardest.

**Key points to hit**
- Fan-out: request inherits the slowest of many KV reads.
- Tail = queueing/GC/compaction/recovery moments.
- Gate on P99/P999; hunt tail sources.

**How to test it**
- Report full latency CDF, not averages; sustain high concurrency and watch P999 over time; correlate tail spikes with compaction/GC/recovery events via trace.

---

## Q15. What's the fusion vs disaggregated deployment trade-off for MeshFusion?

**Model answer.** **Fusion (融合部署)**: the KV store co-locates with the GPU/inference nodes (uses spare local NVMe/DRAM), minimizing data movement and cost — good when nodes have spare capacity and you want lowest latency/footprint. **Disaggregated (分离部署)**: a dedicated storage cluster serves KV to many GPU nodes over RDMA — better for sharing KV across many instances, independent scaling of storage vs compute, and large shared-prefix reuse, at the cost of network dependence. The choice depends on scale, sharing needs, and whether compute and storage should scale independently. As a tester I must validate both topologies and the failure behavior unique to each (local disk loss vs network/storage-cluster loss).

**Key points to hit**
- Fusion: co-located, low movement/cost, local resources.
- Disaggregated: dedicated cluster, cross-instance sharing, independent scaling, network-dependent.
- Choice = scale + sharing + independent scaling.

**How to test it**
- Run the full SLO suite in both topologies; fault-inject the topology-specific failure (local NVMe failure in fusion; storage-node/network failure in disaggregated) and verify graceful behavior.

---

## Q16. What is GPU Direct Storage / kernel-bypass (usrbio) and why does it matter here?

**Model answer.** Normally data goes disk → kernel page cache → user buffer → GPU, with CPU copies and syscalls adding latency and jitter. **GPU Direct Storage (GDS)** DMAs data directly between NVMe/RDMA NIC and GPU memory, bypassing the CPU bounce buffer; **kernel-bypass IO (usrbio / SPDK / io_uring-style)** keeps the data path in user space avoiding syscall overhead. For KVCache this is decisive: prefix KV must land in GPU memory fast and predictably, and removing the copy/syscall path is what gives both high bandwidth (~40GB/s) and low, stable tail (~100us). It's a core reason MeshFusion can claim >90% DRAM performance from an NVMe tier.

**Key points to hit**
- Default path: copy + syscall jitter through page cache.
- GDS: direct DMA NVMe/NIC ↔ GPU memory.
- Kernel-bypass: user-space data path, no syscall overhead.
- Enables high BW + stable tail; underpins >90% DRAM perf claim.

**How to test it**
- Compare GDS/kernel-bypass path vs buffered path on bandwidth and P99/P999; verify correctness of direct-to-GPU transfers; test fallback when GDS unavailable.

---

## Q17. How do you test eviction and prefetch correctness specifically?

**Model answer.** **Eviction**: fill the store past a tier's capacity with a known hot/cold mix; assert the policy evicts cold blocks and retains hot shared prefixes; verify an evicted-then-requested block is correctly recomputed/refetched (no stale/garbage KV), and measure the hit-ratio and TTFT penalty of eviction. Test pathological cases: thrashing (working set > capacity), and eviction of an in-use block (must be pinned/refcounted). **Prefetch**: start cold sessions, assert the predicted prefix is pulled before first decode read (prefetch-hit-before-need rate), measure prefetch latency, and verify no wasted bandwidth on wrong predictions and no correctness issue if the prediction is wrong.

**Key points to hit**
- Eviction: cold evicted not hot; refcount/pin in-use; correct recall; thrash case.
- Prefetch: lands before need, low latency, harmless on misprediction.
- Always a correctness oracle on recalled/prefetched KV.

**How to test it**
- Capacity-pressure workload with labeled hot/cold keys + oracle; instrument evictions and recalls; measure hit-before-need and wasted-prefetch ratios.

---

## Q18. A KV read returns "hit" but the model output is wrong. How do you root-cause?

**Model answer.** First isolate layer: is it a false hit (hash collision / wrong key match), a stale/corrupted KV page, a partial read (truncated transfer), a dtype/layout mismatch (model A's pages read as model B's), or a versioning bug after eviction/migration? My approach: reproduce with a deterministic prompt; add a content checksum to each KV page so the reader verifies what it got vs what was written; compare the block-hash key derivation on writer vs reader (truncation/tokenizer mismatch); check transfer integrity (RDMA/GDS path) for torn/short reads; check multi-model isolation (page size/layout per model). Use logs+metrics+trace to localize whether the bad data originated at write, at storage, or at read/transfer, then drive the fix with the responsible team.

**Key points to hit**
- Candidate causes: false hit, stale/corrupt, partial read, layout/dtype mismatch, version bug.
- Add per-page checksums; verify key derivation writer vs reader.
- Check transfer integrity + multi-model isolation.
- Localize write/store/read via logs+metrics+trace; close the loop.

**How to test it**
- Build a correctness oracle that stores a known KV pattern, then asserts byte-equality on read across eviction/migration/failover and across models/tenants.

---

## Q19. How do you build the KVCache benchmark/replayer tool?

**Model answer.** I'd build a configurable, GPU-free replayer that speaks the store's client API (or LMCache/Mooncake connector) and emits the access model: a workload generator producing requests (prompt/output length distributions, arrival process, multi-turn depth, shared-prefix ratio, model dims), a key engine computing the block-hash chain (so prefix reuse is realistic and Zipfian), and an IO engine issuing aggregated page writes, prefix reads, and prefetch with configurable concurrency. It records full latency CDFs, hit ratio, GB/s, and WA, and supports a fault overlay. I'd validate it against a small real vLLM+LMCache run, then scale it far beyond GPU limits for stress/capacity/soak. Boilerplate (config parsing, metrics export, report) I delegate to an AI agent; I own the workload model and the oracle.

**Key points to hit**
- Components: workload gen, key engine (block-hash/Zipfian), IO engine, metrics, fault overlay.
- GPU-free, connector-compatible, validated against real vLLM.
- Records CDF/hit ratio/GB/s/WA; scales beyond GPU.
- AI agent for boilerplate, human owns model + oracle.

**How to test it (validate the tool)**
- Cross-check replayer storage metrics vs real-serving-driven metrics on a reference config; ensure key distribution and hit ratio match before trusting at scale.

---

## Q20. Capacity planning for a KVCache store — how do you reason and test it?

**Model answer.** Per-request KV ≈ the sizing formula (Q1); aggregate demand ≈ concurrent_sessions × avg_context × growth-from-multi-turn, minus dedup from shared prefixes (hit ratio). The store must hold the working set in L2+L3 to keep hit ratio high; capacity below the working set causes eviction thrash and TTFT regression. So capacity testing means: sweep working-set size vs store capacity, find the knee where hit ratio collapses; measure capacity vs sustained GB/s (does throughput hold as it fills?); test massive object/chunk counts for metadata-index scaling; and verify behavior at near-full (graceful eviction, not failure). I'd express the result as a sizing model: GPUs/QPS supported per TB of L3 at a target hit ratio and SLO.

**Key points to hit**
- Demand = concurrency × context × multi-turn − shared-prefix dedup.
- Working set must fit L2+L3 or hit ratio collapses (thrash).
- Test: capacity-vs-hit-ratio knee, throughput as it fills, metadata scale, near-full graceful behavior.
- Output a sizing model (TB per QPS at SLO).

**How to test it**
- Replayer sweep over working-set/capacity ratios; plot hit ratio + TTFT + GB/s vs fill level; verify metadata index scales to billions of blocks; soak at near-full.
