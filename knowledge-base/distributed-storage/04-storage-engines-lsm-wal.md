# 04 - Storage Engines: LSM-Tree, WAL, and Amplification

> Goal: understand the local storage engine each node runs - the LSM-tree
> (memtable, WAL, SSTable, compaction, bloom filters), the three amplifications,
> LSM vs B-tree, MVCC, RocksDB as the canonical example, and how to test a
> storage engine.

## 1. Why a storage engine matters

A distributed store is replication/sharding/consensus on top of a **local
engine** that actually persists bytes to disk on each node. The engine determines
write throughput, read latency, space efficiency, and crash consistency. The two
dominant designs are **LSM-trees** (write-optimized) and **B-trees** (read/update-
optimized). KVCache stores, object stores, and modern KV databases overwhelmingly
use LSM-trees (RocksDB).

## 2. The LSM-tree (Log-Structured Merge-tree)

Core idea: never do random in-place writes. **Buffer writes in memory, append a
log for durability, and flush sorted runs to disk that are later merged.**

```
        write
          │
          ▼
   ┌──────────────┐      append (durability)     ┌──────────┐
   │  Memtable    │ ───────────────────────────► │   WAL    │ (on disk, sequential)
   │ (sorted, RAM)│                               └──────────┘
   └──────┬───────┘
          │ full -> flush (sequential write, sorted)
          ▼
   ┌──────────────┐
   │  L0 SSTables │  (immutable, sorted string tables on disk)
   ├──────────────┤
   │  L1 SSTables │  ◄── compaction merges & sorts, drops obsolete/deleted keys
   ├──────────────┤
   │  L2 ...      │
   └──────────────┘
```

### Components

- **WAL (Write-Ahead Log, 预写日志):** every write is first appended to the WAL on
  disk (sequential, fast) before/with updating the memtable. On crash, replay the
  WAL to recover the memtable. This is the crash-consistency guarantee.
- **Memtable:** in-memory sorted structure (skiplist) holding recent writes.
  Serves reads of recent data. When full, becomes immutable and is flushed.
- **SSTable (Sorted String Table):** immutable on-disk file of sorted key->value,
  with a block index and often a bloom filter. Written sequentially.
- **Compaction (压缩/合并):** background process that merges SSTables, removing
  overwritten/deleted (tombstoned) keys and keeping data sorted and tiered. The
  engine's central cost driver.
- **Bloom filter:** per-SSTable probabilistic set membership. A read checks the
  bloom filter first; if it says "definitely not here," skip reading the SSTable
  -> avoids most disk reads for non-existent keys. (False positives possible,
  false negatives impossible.)

### Write path
1. Append to WAL (durable).
2. Insert into memtable.
3. Ack the write.
4. (later) memtable full -> flush to L0 SSTable.
5. (later) compaction merges L0->L1->... 

### Read path
1. Check memtable (newest).
2. Check immutable memtables.
3. Check SSTables newest->oldest; use bloom filter to skip, then block index +
   binary search within a candidate SSTable.
4. First match wins (newest version). A key can exist in several levels; the
   newest shadows older and tombstones (deletes) shadow values.

### Compaction strategies

- **Leveled compaction:** each level is ~10x bigger, non-overlapping key ranges
  within a level. Lower **read** and **space** amplification, higher **write**
  amplification (data rewritten as it moves down levels). Default for read-heavy.
- **Tiered (size-tiered) compaction:** accumulate similar-sized SSTables, merge
  them into a bigger one. Lower **write** amplification, higher **read** and
  **space** amplification (more overlapping files to check, transient duplicate
  space). Better for write-heavy / append-mostly (e.g. KVCache offload).

## 3. The three amplifications (memorize)

| Amplification | Definition | LSM tendency |
|---------------|------------|--------------|
| **Write amplification (WA)** | bytes written to disk / bytes written by app | High (compaction rewrites data repeatedly) |
| **Read amplification (RA)** | disk reads per logical read | Can be high (check many levels/SSTables) - bloom filters mitigate |
| **Space amplification (SA)** | disk space used / logical data size | Obsolete versions + tombstones until compacted |

The fundamental LSM tradeoff: you cannot minimize all three at once (the "RUM
conjecture": Read, Update, Memory - pick your tradeoff). Leveled lowers RA/SA at
the cost of WA; tiered does the opposite. **Tuning compaction is tuning which
amplification you pay.** This is directly relevant to KVCache offload, which is
write-heavy and write-once -> tiered-leaning, and where the aggregation layer
(file 01) reduces the app-level write pattern feeding the engine.

## 4. LSM vs B-tree

| | LSM-tree | B-tree |
|--|----------|--------|
| Writes | Sequential, buffered, fast; high WA via compaction | In-place random updates; ~O(log n) random writes |
| Reads | May touch multiple levels (RA); bloom filters help | Direct, predictable O(log n) |
| Space | Obsolete data until compaction (SA) | In-place, lower SA; some fragmentation |
| Write pattern on disk | Sequential (great for SSD/HDD) | Random (worse, esp. HDD) |
| Best for | Write-heavy, ingest, KV, append | Read-heavy, range, transactional in-place |
| Examples | RocksDB, LevelDB, Cassandra, HBase | InnoDB (MySQL), most RDBMS, Btrfs |

## 5. MVCC (Multi-Version Concurrency Control)

Instead of locking on read, keep **multiple versions** of each key (by sequence
number / timestamp). Readers see a consistent **snapshot** (the versions as of
their start), writers create new versions - readers never block writers and vice
versa. LSM-trees naturally fit MVCC: each write is a new keyed version; old
versions are reclaimed during compaction once no snapshot needs them. RocksDB
uses sequence numbers; databases build snapshot isolation / serializable on top.
Tombstones (delete markers) are also just versions, removed at compaction.

## 6. RocksDB - the canonical example

RocksDB (Facebook, fork of LevelDB) is the de-facto embedded LSM engine, used
inside TiKV, CockroachDB, Kafka Streams, Ceph (BlueStore uses RocksDB for
metadata), Mooncake-style stores, and countless KV services. Things to know:

- **Column families:** independent keyspaces sharing a WAL.
- **Configurable compaction** (leveled/universal/FIFO), block cache, bloom
  filters, compression per level.
- **WAL + fsync policy:** controls durability vs latency (sync every write vs
  group commit vs async).
- **Statistics:** exposes WA, compaction bytes, stalls, bloom hit/miss, block
  cache hit rate - the exact counters a tester reads.
- **Write stalls / backpressure:** if flushes/compactions can't keep up with
  ingest, RocksDB throttles or stalls writes (slowdown/stop triggers on too many
  L0 files or pending compaction bytes). A key thing to test.

## 7. Worked amplification example (intuition)

Leveled compaction, L0..L4, ~10x per level. A key written once may be rewritten
as it migrates down each level during compaction:

```
write 1 KB at L0
 -> compacted into L1 (rewrite)
 -> later merged into L2 (rewrite)
 -> ... down to L4
WA ~ sum of rewrites ~ number_of_levels * fan-in factor  (often 10-30x)
```

So a write-heavy workload on leveled compaction can push 10-30 bytes to disk per
1 byte of app data. Tiered compaction cuts that (fewer rewrites) but you then read
more files per lookup (higher RA) and hold transient duplicates (higher SA). For
KVCache offload (write-once, write-heavy) tiered/universal compaction plus the
upstream small-to-sequential aggregation (ai-infra file 01) is the natural choice
to keep WA near 1.

## 8. Crash-consistency contract (precise)

```
write -> append WAL record -> fsync(WAL) -> update memtable -> ACK
                              ^ durability point
crash before fsync : write may be lost, but never half-applied (atomic record)
crash after  fsync : WAL replay on restart reconstructs the memtable
```

Knobs and their meaning:
- `sync=true` per write: RPO=0 per write, slowest.
- group commit: batch many writes' fsync -> throughput up, tiny latency add.
- `WAL disabled` / async: fastest, but a window of acked-in-memory-only writes can
  vanish on crash - only acceptable when the data is recomputable (KVCache!).

A torn/partial WAL record at the tail must be detected (checksum) and discarded
cleanly, not parsed into corruption. That's a mandatory crash test.

## How to TEST a storage engine

- **Amplification measurement:** run a known write workload; read engine stats
  (RocksDB: `rocksdb.compact.write.bytes` vs user bytes) to compute WA; compute SA
  from disk-used vs logical; estimate RA from disk-reads-per-get. Assert within
  expected bounds for the configured compaction strategy; A/B leveled vs tiered.
- **Compaction stalls / backpressure:** push ingest faster than compaction can
  drain; observe write stalls; assert backpressure is graceful (latency rises
  predictably, no crash, no unbounded space growth) and recovers; find the
  sustainable ingest rate.
- **Crash consistency via WAL:** kill the process (and simulate power loss /
  disable fsync caching) at random points; on restart assert all **acked** writes
  are present (WAL replayed) and no torn/partial record corrupts the engine. Vary
  fsync policy and show the durability/latency tradeoff (async may lose the last
  un-synced writes - quantify the window).
- **Read correctness with versions/tombstones:** write, overwrite, delete, then
  read across compactions; assert reads always return the newest version and
  deletes stay deleted (no resurrected tombstoned keys - a classic compaction
  bug).
- **Bloom filter effectiveness:** query many non-existent keys; assert disk reads
  stay low (bloom filters skipping SSTables); measure false-positive rate vs
  configured bits/key.
- **Space reclamation:** write then delete/overwrite a large dataset; assert
  space is reclaimed after compaction within bounds (SA returns to ~1).
- **MVCC / snapshot isolation:** open a snapshot, mutate underneath it, assert the
  snapshot still sees its consistent view; assert old versions are GC'd only after
  the snapshot closes.
- **What breaks:** WA explosion under small random overwrites; write stalls/stop
  under sustained ingest > compaction; space blowup from delayed compaction or
  long-lived snapshots; resurrected deleted keys after a compaction bug; data loss
  on crash with async fsync; bloom misconfiguration causing read storms.
- **Metrics/SLOs:** WA factor, RA (reads/get), SA factor, compaction throughput,
  write-stall frequency/duration, sustainable ingest rate, recovery time after
  crash (WAL replay), zero data loss for acked writes, bloom hit rate, block-cache
  hit rate.

## Interview soundbites

- "An LSM-tree turns random writes into sequential ones: append to a WAL for
  durability, buffer in a memtable, flush sorted SSTables, and merge them in
  background compaction - that's why it's write-optimized."
- "The WAL is the crash-consistency contract: acked writes are in the log, so on
  restart we replay it; I crash the process at random points and disable fsync
  caching to prove acked writes survive and nothing is torn."
- "You can't minimize write, read, and space amplification together - leveled
  compaction lowers read/space at the cost of write, tiered does the reverse - so
  tuning compaction is choosing which amplification you pay."
- "Bloom filters are what keep LSM reads cheap: a negative lookup skips the
  SSTable entirely, so I test non-existent-key storms and verify disk reads stay
  flat."
- "Write stalls are the engine telling you compaction can't keep up with ingest -
  I push past that to confirm graceful backpressure, bounded space, and recovery
  rather than a crash."
- "KVCache offload is write-heavy and write-once, which leans toward tiered
  compaction; combined with the upstream small-to-sequential aggregation, that's
  how you keep write amplification near 1 and tail latency flat."
