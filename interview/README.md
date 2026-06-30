# XSKY Senior Storage Test Engineer — Interview Question Bank

Target role: Senior/Staff Storage Test Engineer (存储测试工程师 高级资深岗) at XSKY (星辰天合), focused on AI-Infra high-performance distributed storage and KVCache acceleration. Assumes 5+ years of distributed file/block/object storage testing.

This bank is written to be spoken. Each answer is what you should actually say in the room, at senior depth, testing-oriented. Interview may be in Chinese, so key terms include the Chinese in parentheses.

---

## How to use this bank

1. Read this README first — it is your interview-day cheat sheet.
2. Drill `02-kvcache-aiinfra-qa.md` hardest. It is the differentiator for this role and where XSKY (MeshFusion / 星飞推理存储) wants depth.
3. For every technical answer, end with "and here is how I would test it" — this is a test engineer interview, not a dev interview.
4. Use STAR for behavioral and the clarify→model→matrix→metrics→fault→tooling→report framework for open scenario design.

### File index

| File | Topic | Count |
|---|---|---|
| `01-distributed-storage-qa.md` | Distributed storage fundamentals (replication/EC, Raft, consistency, LSM, CRUSH) + how to test each | 20 |
| `02-kvcache-aiinfra-qa.md` | KVCache + AI-Infra, MeshFusion, access/pressure model, test design (THE differentiator) | 20 |
| `03-performance-testing-qa.md` | Perf metrics, tail latency, coordinated omission, Little's Law, fio, bottleneck analysis | 20 |
| `04-reliability-chaos-qa.md` | Chaos principles, fault injection, RTO/RPO, integrity/linearizability, soak | 18 |
| `05-components-linux-k8s-qa.md` | Ceph, RocksDB, Redis, etcd, MinIO/S3, Linux perf tools, K8s/CSI, observability | 18 |
| `06-test-design-and-scenario-qa.md` | Open-ended senior test-architect scenario design | 12 |
| `07-behavioral-and-ai-agent-qa.md` | STAR behavioral + AI-Agent-native working style | 14 |

---

## Cheat sheet: top concepts (say these confidently)

- LLM inference has two phases. **Prefill (预填充)** is compute-bound, processes the whole prompt in parallel, builds the KVCache, and dominates **TTFT (首 token 时延)**. **Decode (解码)** is memory-bandwidth-bound, generates one token at a time appending to KVCache, and drives **TPOT/ITL (每 token 时延)**.
- **KVCache (KV 缓存)** is the stored Key/Value tensors per layer per token so attention does not recompute the prompt. It grows linearly with sequence length and explodes with long context + multi-turn — this is the **memory wall (显存墙)**.
- Offloading KVCache to a fast external tier (HBM → DRAM → NVMe = **L1/L2/L3 分层**) lets you reuse KV across requests, sessions, and instances (**prefix caching 前缀缓存**), raise batch size, and cut recompute. MeshFusion is that L3 store at ~1/100 HBM cost and >90% DRAM performance.
- A KVCache store is a **write-heavy-then-read-by-prefix** system: bursty large prefill writes of many small pages aggregated into sequential large writes, then prefix-keyed reads with prefetch. P99 stability matters more than peak throughput because tail latency directly inflates TTFT.
- Distributed storage primitives: **replication vs erasure coding (副本 vs 纠删码)**, **quorum (法定人数)**, **Raft/Paxos**, **consistent hashing (一致性哈希)**, **LSM-Tree + WAL**, **linearizability (线性一致性)**, **CAP/PACELC**, **CRUSH/PG (Ceph)**.

---

## The KVCache storage access & pressure model (one page)

```
                 LLM SERVING (vLLM / SGLang)
   request ──► [PREFILL]  build KV for all prompt tokens (parallel)
                  │   compute-bound, dominates TTFT
                  ▼
            KVCache pages (per layer, per block of tokens)
                  │
         ┌────────┴─────────┐
         │  L1 HBM (GPU)     │  hot, tiny, fastest
         │  L2 DRAM (host)   │  warm
         │  L3 NVMe (MeshFusion) cold/persistent, big, ~1/100 cost
         └────────┬─────────┘
                  ▼
   request ──► [DECODE] read prefix KV + append new KV per token
                      memory-bandwidth-bound, drives TPOT
```

ACCESS MODEL (访问模型) — what the storage actually sees:
- WRITE: bursty during prefill; many small per-layer KV pages (KB-scale) that the store should aggregate/append into large sequential writes; write QPS spikes with concurrency and prompt length.
- READ: prefix lookup keyed by block hash (token-block hash chain); large sequential reads of matched prefix; prefetch on session hot-start; read amplification if blocks are scattered.
- METADATA: hash-keyed index lookups (does this prefix exist? where?), high QPS, small ops; lifecycle/eviction churn.
- LOCALITY: strong reuse across multi-turn sessions and shared system prompts (Zipfian hotspot); cold tail of unique long contexts.

PRESSURE MODEL (压力模型) — what stresses it:
- Long context (长上下文): huge per-request KV, large sequential transfers, capacity pressure.
- Multi-turn (多轮会话): repeated growing prefix reads/writes, hit-ratio sensitive.
- High concurrency (高并发): many sessions, queue buildup, tail latency.
- Multi-model / multi-tenant (多模型/多租户): different page sizes, isolation/QoS, noisy neighbor.
- Hot/cold tiering (冷热分层): eviction + prefetch correctness and timing.

KEY SLOs to assert: TTFT, prefix hit ratio (命中率), P99/P999 read & write latency, bandwidth (GB/s), prefetch latency, write amplification (写放大), eviction/recall correctness, integrity after failover.

---

## Test-design framework (use for every open scenario)

1. **Clarify (澄清)** — SLO targets, scale, workload mix, deployment (fusion vs disaggregated), failure tolerance, RTO/RPO.
2. **Model the workload (建模)** — abstract the upper business flow into a storage access + pressure model (IO size mix, QPS, read/write ratio, key distribution / Zipfian, concurrency).
3. **Test matrix (测试矩阵)** — functional × performance × scale × concurrency × fault, with parameter dimensions.
4. **Metrics / SLO (指标)** — define pass/fail thresholds before running; tail latency, hit ratio, throughput, integrity.
5. **Fault matrix (故障矩阵)** — node/network/disk/corruption/upgrade/scale/migration, with injection method and expected behavior + RTO/RPO.
6. **Tooling (工具)** — fio, warp/COSBench, YCSB, custom KV replayer; Chaos Mesh, tc/netem, dmsetup; metrics via Prometheus/Grafana, trace.
7. **Report (报告)** — baseline vs result, regression gate, root-cause with logs+metrics+trace, recommendation.

---

## Key metric definitions (be precise)

- **IOPS** — IO operations per second; sensitive to IO size and queue depth.
- **Throughput / Bandwidth (吞吐/带宽)** — bytes/s; = IOPS × IO size for a given pattern.
- **Latency (时延)** — per-op completion time; report P50/P99/P999, not just average.
- **QPS** — requests/s at the service layer (e.g., KV lookups, S3 ops).
- **TTFT (首 token 时延)** — time to first token; gated by prefill + prefix fetch.
- **TPOT / ITL** — time per output token / inter-token latency; gated by decode + KV read bandwidth.
- **Tail latency (长尾)** — P99/P999; what users actually feel; dominated by queueing, GC, compaction, recovery.
- **Coordinated omission (协调遗漏)** — load generators that wait for a slow response stop sending, hiding the true latency distribution; fix with open-loop / intended-time accounting.
- **Write amplification (写放大)** — bytes written to media / bytes written by app; LSM compaction and small-page KV writes inflate it.
- **RTO/RPO** — recovery time / recovery point objective; how fast you recover and how much data you may lose.

---

## STAR method note

For behavioral questions use **Situation → Task → Action → Result (情境-任务-行动-结果)**. Keep S/T to one or two sentences, spend most time on Action (what *you* did and decided), and always quantify the Result (numbers, time saved, bugs caught, SLO met). For a senior role, emphasize judgment, trade-offs, and influence across teams — not just execution.
