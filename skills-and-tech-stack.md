# XSKY Senior Storage Test Engineer — Key Skills & Tech Stack

A structured analysis of the JD (`JD.md`), mapped to what to learn and demonstrate.
The role is **testing high-performance distributed storage for AI Infra**, with a
strong emphasis on **KVCache acceleration for LLM inference** (XSKY's MeshFusion /
AIMesh line). This file is the "map"; the `knowledge-base/`, `demos/`, and
`interview/` folders are the territory.

---

## 0. What XSKY actually builds (context for the interview)

XSKY (星辰天合) is a leading distributed storage vendor. Relevant product line:

| Product | What it is | Why it matters here |
| --- | --- | --- |
| **AIMesh** | AI data orchestration + GPU data-supply platform ("data & memory fabric") | The umbrella for the AI-Infra storage strategy |
| **MeshFusion (星飞推理存储)** | "Persistent memory" **L3 KVCache store** for long-context inference | The flagship; KVCache offload to NVMe at ~1/100 HBM cost, >90% DRAM perf |
| **MeshFS (星飞极速文件)** | All-flash parallel file system for AI training | Shared-Everything + RDMA training data network |
| **XGFS / XEBS / XEOS** | Distributed file / block / object storage | The "classic" enterprise storage you'll also test |
| **MeshSpace** | EB-scale unified data lake | AI data lifecycle management |

Key MeshFusion design points (be ready to discuss): Shared-Everything symmetric
architecture (no hotspot), RDMA + kernel-bypass (usrbio) data path direct to GPU
memory, GPU Direct Storage (GDS), **aggregating KVCache's small random "page" writes
into sequential large writes** to cut write amplification, stable P95/P99 under high
concurrency, prefetch for session "hot start", and adapters for **Mooncake / HiCache
/ LMCache** and **vLLM / SGLang**.

---

## 1. Skill pillars (ranked by importance for this role)

### 🔴 Pillar A — AI-Infra storage & KVCache (the differentiator)
This is what separates this role from a generic storage QA job. Master it.
- LLM inference flow: **prefill vs decode**, TTFT vs TPOT/ITL, continuous batching.
- **KVCache**: what it is, why size = `2 · layers · kv_heads · head_dim · seq_len ·
  dtype`, why it explodes with long context and multi-turn (the "memory wall").
- **Prefix caching / KV reuse** across requests, sessions, and instances.
- **PD disaggregation** (separate prefill/decode, transfer KV between them).
- **Tiering L1 (HBM) → L2 (DRAM) → L3 (NVMe/distributed)**; promotion/eviction.
- **Storage access & pressure model** of KVCache: write pattern (many small pages,
  append-heavy, bursty during prefill), read pattern (prefix lookup by block hash,
  prefetch on resume), object/chunk granularity, hot/cold distribution.
- Reference systems: **Mooncake (Store + Conductor), LMCache, vLLM, SGLang**.
- How to **abstract a serving workload into a storage benchmark** (the JD's core ask).

### 🔴 Pillar B — Distributed storage internals
You test it, so you must understand how it works.
- **Replication** (multi-replica) vs **erasure coding**; quorum reads/writes.
- **Consensus**: Raft / Paxos — leader election, log replication, commit, failover.
- **Consistency models**: linearizability, sequential, eventual; read-after-write;
  CAP / PACELC trade-offs.
- **Sharding / partitioning**, **consistent hashing**, rebalancing on scale in/out.
- **Storage engines**: **LSM-Tree** (memtable, SSTable, compaction, write/read/space
  amplification), **B-Tree**, **WAL**, **MVCC**.
- Data placement, CRUSH (Ceph), metadata services, object/chunk lifecycle.

### 🟠 Pillar C — High-performance IO & media
- **Object / block / file** storage semantics and protocols (S3, iSCSI/NVMe-oF, POSIX/NFS).
- **NVMe / NVMe-oF**, **SPDK**, **io_uring**, async IO, **zero-copy**.
- **RDMA / InfiniBand / RoCE**, **GPU Direct Storage (GDS)**, **NCCL** (context only).
- IO path: page cache, direct IO, queue depth, block/chunk sizing, write amplification.

### 🔴 Pillar D — Performance / capacity / stability test methodology
- Metrics: **latency (P50/P90/P99/P999), throughput, IOPS, bandwidth**, QPS, TTFT.
- Workload modeling: read/write ratio, **IO size mix (small/large)**, **hotspot
  (Zipfian)**, hot/cold mix, concurrency/queue depth sweeps, massive objects/chunks.
- Tools: **fio**, **COSBench/warp** (object), **vdbench**, **wrk/redis-benchmark**,
  **YCSB**; how to read their output and build your own harness.
- Bottleneck analysis: CPU, memory, disk, network, **lock contention**, **queue
  buildup**, tail-latency amplification, coordinated omission.
- Capacity tests (massive objects/chunks), **long-stability (soak)** tests, baselines.

### 🔴 Pillar E — Reliability / fault injection / chaos
- Fault types: **node failure, network jitter/partition, disk failure, data
  corruption, scale up/down, rolling upgrade, active/standby switch, data migration**.
- Techniques: chaos engineering, fault injection points, blast radius, steady-state
  hypothesis; tools (Chaos Mesh, toxiproxy, tc/netem, blkdiscard, fault libs).
- **Data integrity / consistency validation** (checksums, linearizability checkers).
- Recovery objectives: RTO/RPO, failover time, rebuild/rebalance time.

### 🟠 Pillar F — Components you must know
- **Ceph** (RADOS, CRUSH, RGW/RBD/CephFS, PG, OSD/MON) — XSKY's heritage.
- **RocksDB** (LSM engine, options/tuning), **Redis** (data structures, persistence,
  cluster), **etcd** (Raft, MVCC, watch, lease), **MinIO/S3**, **MySQL/PostgreSQL**,
  **HDFS**.

### 🟠 Pillar G — Platform / automation / observability
- **Linux** (proc/sys, perf, ebpf basics, iostat/sar/blktrace, numa), **networking**.
- **Containers + Kubernetes** (operators, StatefulSets, CSI, resource limits).
- **Python / Shell / Go / C++** automation (Python is the workhorse for test code).
- **Observability**: logs, **metrics (Prometheus/Grafana)**, **tracing**, alerting;
  problem localization from logs+metrics+trace; **CI/CD**.
- **Test platform engineering**: orchestration, regression, stress, consistency
  checks, fault injection, metric collection, automated reporting.

### 🟢 Pillar H — AI-Agent-native working style (cultural fit)
The JD explicitly wants engineers who **delegate CRUD/boilerplate/tests/docs to AI
Agents** and focus on architecture, decomposition, and decisions. Be ready to
describe how you use AI agents to 10x test coverage and automation (this very repo,
largely AI-generated under direction, is a concrete example).

---

## 2. Tech-stack checklist (quick self-audit)

```
AI Infra:   LLM inference · prefill/decode · KVCache · prefix cache · PD disagg ·
            tiering L1/L2/L3 · TTFT/TPOT · vLLM · SGLang · Mooncake · LMCache
Distributed: replication · EC · Raft/Paxos · quorum · consistent hashing · sharding ·
            linearizability · CAP/PACELC · LSM-Tree · WAL · MVCC · CRUSH
IO/Media:   object/block/file · S3 · NVMe/NVMe-oF · SPDK · io_uring · RDMA/IB/RoCE ·
            GDS · zero-copy · direct IO · queue depth
Perf test:  latency P99/P999 · IOPS · throughput · bandwidth · QPS · fio · COSBench ·
            warp · YCSB · Zipfian · coordinated omission · bottleneck analysis
Reliability: fault injection · chaos · partition · failover · corruption · soak ·
            RTO/RPO · data-integrity/linearizability checks
Components: Ceph · RocksDB · Redis · etcd · MinIO · MySQL · PostgreSQL · HDFS
Platform:   Linux · networking · Docker · Kubernetes · CSI · Prometheus/Grafana ·
            tracing · CI/CD · Python/Shell/Go/C++
```

---

## 3. How this repo maps to the skills

| Skill pillar | Knowledge base | Demo project |
| --- | --- | --- |
| A. KVCache / AI-Infra | `knowledge-base/ai-infra-kvcache/` | `demos/kvcache-bench/` |
| B. Distributed storage | `knowledge-base/distributed-storage/` | `demos/chaos-reliability-test/` |
| C. IO & media | `knowledge-base/storage-protocols-media/` | (concepts across demos) |
| D. Performance testing | `knowledge-base/performance-testing/` | `demos/s3-storage-test-suite/`, all |
| E. Reliability / chaos | `knowledge-base/reliability-chaos-testing/` | `demos/chaos-reliability-test/` |
| F. Components | `knowledge-base/components/` | MinIO / Redis / etcd in demos |
| G. Platform / automation | `knowledge-base/observability-automation/` | `demos/common/` (metrics+report) |
| H. AI-Agent style | (this doc + interview) | the whole repo's authoring approach |

Start with `knowledge-base/ai-infra-kvcache/` (the differentiator), then B, D, E.
```
