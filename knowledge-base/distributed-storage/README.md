# Distributed Storage Internals - Index

The internals a senior storage test engineer must know to design correctness,
consistency, durability, and failover tests for any distributed storage system -
including the persistence/replication layer beneath a KVCache store like
MeshFusion (e.g. async persistence to a backing DFS, replica reads, rebuild).

## Reading order

| Order | File | What you learn |
|-------|------|----------------|
| 1 | `00-replication-and-erasure-coding.md` | Multi-replica vs erasure coding, quorum R/W/N, write/read paths, durability vs cost, rebuild; how to test. |
| 2 | `01-consensus-raft-paxos.md` | Raft in depth (election, log replication, terms, commit index, membership), Paxos basics, etcd; failure modes; how to test consensus. |
| 3 | `02-consistency-and-cap.md` | Linearizability vs sequential vs causal vs eventual, read-after-write, monotonic reads, CAP/PACELC, quorum intuition; how to test consistency. |
| 4 | `03-sharding-consistent-hashing.md` | Partitioning, consistent hashing + virtual nodes, rebalancing, hotspot/skew, routing; how to test. |
| 5 | `04-storage-engines-lsm-wal.md` | LSM-Tree (memtable, WAL, SSTable, compaction, bloom filters), amplification, vs B-Tree, MVCC, RocksDB; how to test a storage engine. |

## One-paragraph mental model

A distributed storage system keeps data **durable** (replication or erasure
coding), keeps replicas **consistent** (consensus + a chosen consistency model),
spreads data across nodes (**sharding/consistent hashing**), and stores each
shard locally in an **engine** (usually an LSM-tree with a WAL). Every layer has a
failure mode and a tradeoff (durability vs cost, consistency vs availability vs
latency, balance vs data movement, write vs read vs space amplification). A
senior tester knows the tradeoff each layer makes and the precise fault that
exposes a bug in it.
