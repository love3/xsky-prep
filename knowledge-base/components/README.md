# Components Knowledge Base (组件知识库)

Practical, interview-focused notes for a **Senior Storage Test Engineer** at XSKY
(星辰天合). The goal is not to be encyclopedic but to let you *test each component
intelligently* and *discuss its internals credibly* in an interview.

XSKY's product heritage is distributed storage (分布式存储) built on and around
Ceph, plus a large supporting cast of databases, caches, and coordination
services used inside an AI-Infra high-performance storage stack. As a tester you
are expected to know what each component guarantees, how it fails, and how to
prove it does (or does not) behave correctly under stress and faults.

## How to use this folder

Read top to bottom if you have time. If you are cramming, read the
"Interview soundbites" section at the end of each file first, then come back for
the "How to TEST this" sections.

Every file follows the same shape:

- Internals you must understand to test it
- Configuration / commands you can actually run
- "How to TEST this" (the tester's angle)
- Common pitfalls
- Interview soundbites (4-6 bullets)

## File index

| File | Component | Storage concept it teaches |
|------|-----------|----------------------------|
| `00-ceph.md` | Ceph / RADOS | Distributed object store, data placement (CRUSH), replication vs erasure coding, consistency & recovery, block/object/file gateways |
| `01-rocksdb.md` | RocksDB | LSM-tree storage engine, write/read/space amplification, compaction, embedded KV used inside metadata layers |
| `02-redis.md` | Redis | In-memory KV, caching semantics, persistence, eviction, replication/failover; L2 KVCache backing store for AI |
| `03-etcd.md` | etcd | Strongly-consistent (Raft) config store, MVCC, watch/lease, quorum and consensus failure modes |
| `04-minio-s3-and-sql-hdfs.md` | MinIO/S3, MySQL/PostgreSQL, HDFS | S3 object semantics & erasure coding; relational MVCC/WAL; big-data block storage |

## Component → storage concept map

```
                         Distributed Storage Concepts
                                     |
   +----------------+----------------+----------------+----------------+
   |                |                |                |                |
 Placement &      Storage          Strong          Caching /       Object /
 durability       engine           consensus       in-memory       file / block
   |                |                |              KV               gateways
 Ceph/CRUSH       RocksDB          etcd            Redis           RGW(S3)/RBD/CephFS
 (replication,    (LSM, BlueStore  (Raft, MVCC,    (LRU/LFU,       MinIO(S3 EC),
  erasure code)    metadata)        leases)         AOF/RDB)        HDFS, SQL
```

## Mental model: where each lives in an AI-Infra storage stack

- **Client/protocol layer**: S3 (RGW, MinIO), NFS/CephFS, block (RBD/iSCSI/NVMe-oF).
- **Distribution layer**: RADOS + CRUSH decide *where* data lands; no central
  metadata bottleneck.
- **Per-node storage engine**: BlueStore + RocksDB store objects and their
  metadata on raw devices.
- **Coordination/metadata**: etcd (or MON for Ceph) keeps cluster maps and
  config consistent via consensus.
- **Acceleration/cache**: Redis (and local NVMe) as KVCache / metadata cache,
  important for AI training and inference data paths (KVCache offload).

## Testing themes that recur across all components

1. **Correctness under faults** — kill a node mid-write, verify no data loss or
   corruption (data integrity / 数据一致性).
2. **Recovery behavior** — how long to re-replicate, does it throttle client IO,
   does it converge.
3. **Performance envelope** — throughput, latency (P50/P99/P999), amplification.
4. **Resource exhaustion** — full disk, OOM, fd limits, network saturation.
5. **Observability** — can you *see* the failure in logs/metrics/traces fast?

Keep asking: "What is the invariant, and how would I write an automated check
that fails loudly when it breaks?"
