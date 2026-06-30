# XSKY Senior Storage Test Engineer - Interview Knowledge Base

A practical, testing-oriented knowledge base for a Senior Storage Test Engineer
role at XSKY (星辰天合), focused on AI-Infra high-performance distributed storage
(KVCache stores like MeshFusion / 星飞推理存储) and distributed storage internals.

The material is written for someone who already has a storage testing background
but needs to (1) master KVCache / AI-Infra storage and (2) sharpen distributed
storage internals to a senior level. Every file ends with a "How to TEST this"
section and "Interview soundbites".

## Subfolders (7)

| # | Folder | One-line description |
|---|--------|----------------------|
| 1 | `ai-infra-kvcache/` | LLM inference, KVCache as a storage workload, tiering, Mooncake/LMCache, XSKY MeshFusion, and how to test a KVCache store. **Start here.** |
| 2 | `distributed-storage/` | Replication & erasure coding, consensus (Raft/Paxos), consistency & CAP, sharding/consistent hashing, LSM/WAL storage engines, and how to test each. |
| 3 | `storage-protocols-media/` | Object/block/file semantics & protocols (S3, iSCSI/NVMe-oF, POSIX/NFS), the high-perf IO stack (NVMe, SPDK, io_uring, async/zero-copy), and RDMA/GPUDirect Storage networking. |
| 4 | `performance-testing/` | Metrics & statistics (P99/P999, coordinated omission, Little's Law, USE), workload modeling (IO-size mix, Zipfian hotspot), tools (fio/COSBench/warp/YCSB), and bottleneck analysis. |
| 5 | `reliability-chaos-testing/` | Fault injection & chaos (node/network/disk/corruption/upgrade/active-standby), data-integrity & linearizability validation, and stability/soak + recovery (RTO/RPO). |
| 6 | `components/` | The systems you must test intelligently: Ceph, RocksDB, Redis, etcd, MinIO/S3, MySQL/PostgreSQL, HDFS. |
| 7 | `observability-automation/` | Linux/networking for storage, containers & Kubernetes (CSI/StatefulSets), the three pillars (logs/metrics/trace), and test-automation + CI/CD (incl. the AI-agent-native workflow). |

All seven folders are complete. The `demos/` folder contains three runnable test
projects (S3 object-storage suite, KVCache benchmark, chaos/reliability framework)
and `interview/` contains the mock Q&A bank.

## Suggested learning order

1. **`ai-infra-kvcache/`** - this is the differentiator for the role. Understand
   what KVCache is, why it is a storage problem, and how MeshFusion solves it.
2. **`distributed-storage/`** - the internals a senior storage tester must know to
   design correctness, consistency, and failover tests for any DFS (including the
   KVCache store's persistence layer).
3. **`storage-protocols-media/`** - the transport/media layer (RDMA, NVMe, GDS)
   that the data path rides on.
4. **`performance-testing/`** + **`reliability-chaos-testing/`** - the test
   craft: how to measure and how to break.
5. **`components/`** + **`observability-automation/`** - supporting depth.

## How to use this for interview prep

- Read each file top to bottom once for understanding.
- Re-read only the "How to TEST this" and "Interview soundbites" sections the day
  before the interview.
- Be ready to whiteboard: KVCache sizing math, prefill/decode, prefix-cache hit
  ratio, Raft leader election, quorum R+W>N, and LSM write amplification.
