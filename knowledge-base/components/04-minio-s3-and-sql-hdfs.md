# MinIO/S3, MySQL/PostgreSQL, and HDFS — the rest of the storage zoo

A storage tester at XSKY meets object stores (S3-compatible), relational
databases, and big-data file systems. You don't need to be a DBA, but you must
know each one's **consistency model, durability mechanism, and failure modes**,
and how to test them. This file covers all three at the depth an interview
expects.

---

# Part 1 — MinIO / S3 object storage

S3 is the dominant object-storage API; MinIO is a high-performance,
S3-compatible implementation often used to test and emulate S3 behavior. XSKY's
RGW and object products speak the same API.

## Object semantics (vs file/block)

```
Bucket
  └── object key "a/b/c.bin"  (flat keyspace; "/" is just a convention)
        ├── data (immutable blob; overwrite = new version)
        ├── user metadata (x-amz-meta-*), content-type, etag
        └── version id (if versioning on)
```

- **Immutable objects**: you replace whole objects, not edit in place (no random
  writes within an object — contrast with block/RBD).
- **Flat namespace**: "directories" are key prefixes; `list` with prefix +
  delimiter emulates folders.
- **ETag**: usually MD5 of the object (but for multipart it's a hash-of-hashes
  with a `-N` suffix — a classic gotcha for integrity checks).
- **Strong read-after-write consistency**: modern S3 (and MinIO) give
  read-after-write for new objects and overwrites/deletes (older S3 was
  eventually consistent — know the history).

## Multipart upload

Large objects upload in parts (≥5 MiB each except last), in parallel, then
`CompleteMultipartUpload` stitches them.

```
InitiateMultipartUpload -> uploadId
  UploadPart(1..N)  (parallel, each returns an ETag)
CompleteMultipartUpload(uploadId, [part->etag])  -> object visible
AbortMultipartUpload -> clean up (orphan parts cost storage if forgotten!)
```

Test concerns: retry/resume of a failed part, out-of-order parts, abort cleanup,
ETag format after completion, concurrent completes.

## Erasure coding in MinIO

MinIO stripes each object into **data + parity** shards across drives/nodes
(Reed-Solomon), e.g., 8 data + 4 parity. It can read the object as long as
`data` shards survive; tolerates loss of `parity` drives. **BitRot protection**:
per-shard hashes detect and auto-heal silent corruption on read/scrub.

| Parameter | Effect |
|-----------|--------|
| data shards (k) | usable capacity ∝ k/(k+m) |
| parity shards (m) | drives/nodes you can lose |
| read quorum | need k shards to read |
| write quorum | need k+ (often k+1) to write |

## Versioning, lifecycle, object lock
- **Versioning**: keep old versions; delete creates a delete marker. Enables
  recovery and is the basis of WORM/immutability.
- **Lifecycle**: transition/expire objects by age (tiering to cold storage).
- **Object Lock / retention** (WORM): compliance/governance mode — cannot delete
  before retention expires. Heavily tested for ransomware/compliance features.

## Commands you'll actually run

```bash
# AWS CLI against MinIO/RGW
aws --endpoint-url http://minio:9000 s3 mb s3://test
aws --endpoint-url http://minio:9000 s3 cp big.bin s3://test/  # auto-multipart
aws --endpoint-url http://minio:9000 s3api list-object-versions --bucket test

# MinIO client
mc alias set local http://minio:9000 ACCESS SECRET
mc cp --recursive data/ local/test/
mc admin heal -r local/test          # trigger heal/scrub
mc admin info local                  # cluster/drive status
mc version enable local/test
```

## How to TEST S3/MinIO
- **Integrity**: upload with known checksum, download, compare. Handle multipart
  ETag correctly (don't naively compare MD5).
- **Drive/node failure**: pull drives up to parity count → reads/writes still
  succeed; pull one more → expect failure. Then `heal` and verify recovery.
- **Concurrency/consistency**: parallel writers to same key, parallel
  list-while-writing; verify read-after-write and no torn objects.
- **Multipart edge cases**: abort cleanup, resume, 10000-part limit, tiny last
  part rules.
- **Versioning/Object-Lock**: verify locked objects can't be deleted; deleted
  versions recoverable.
- **Performance**: `warp` / `s3-benchmark` / `cosbench` for GET/PUT/LIST/DELETE
  mixes, object-size sweeps, high concurrency. Watch tail latency on LIST of huge
  buckets (index hot-spotting).

```bash
warp mixed --host minio:9000 --access-key A --secret-key S \
  --obj.size 4MiB --duration 5m --concurrent 64
```

---

# Part 2 — MySQL / PostgreSQL (relational, the storage tester's view)

You won't tune queries, but you must understand **how an RDBMS makes writes
durable and consistent**, because the same ideas (WAL, MVCC, replication) recur
everywhere.

## Storage engine internals

- **B+Tree** indexes (vs LSM): data/index in pages, updated in place; great for
  reads and range scans; clustered index (InnoDB primary key) stores rows in
  PK order.
- **MVCC** (multi-version concurrency control): readers don't block writers.
  - InnoDB: undo logs hold old row versions; a read view sees a consistent
    snapshot (isolation levels: READ COMMITTED, REPEATABLE READ — InnoDB default).
  - PostgreSQL: each row update writes a new tuple; old tuples become dead and
    are reclaimed by **VACUUM** (autovacuum). Bloat if vacuum lags.
- **WAL / redo log** (the durability core):
  - PostgreSQL: **WAL** (write-ahead log) — changes logged before pages flushed.
  - MySQL/InnoDB: **redo log** (crash recovery) + **undo log** (MVCC/rollback) +
    binlog (replication/PITR).
  - Commit = WAL/redo fsynced. Dirty data pages flushed later at checkpoints.

```
   COMMIT
     |--> write WAL/redo record --> fsync   (durable here)
     |--> mark txn committed
   (later) checkpoint flushes dirty pages to data files
   crash recovery: replay WAL/redo from last checkpoint
```

## Replication & HA
- **MySQL**: async or semi-sync binlog replication; GTID for failover; group
  replication for multi-primary. Async = replica lag = potential loss on failover.
- **PostgreSQL**: streaming WAL replication (async or synchronous_commit), hot
  standbys, logical replication. Synchronous = wait for standby fsync (no loss,
  higher latency).

## Isolation levels (quick reference)

| Level | Prevents |
|-------|----------|
| Read Uncommitted | nothing (dirty reads possible) |
| Read Committed | dirty reads |
| Repeatable Read | dirty + non-repeatable reads (InnoDB default; also avoids phantoms via gap locks) |
| Serializable | everything (as if serial; lowest concurrency) |

## How to TEST an RDBMS (durability/consistency)
- **Crash consistency**: load data, `kill -9` mid-transaction, restart → verify
  committed txns survive (WAL replay) and uncommitted ones rolled back. Vary
  `innodb_flush_log_at_trx_commit` (1=durable, 2/0=faster, lossy) /
  `synchronous_commit` and quantify the loss window.
- **Replication lag & failover**: write on primary, measure replica lag
  (`SHOW SLAVE STATUS` / `pg_stat_replication`), fail over, check for lost/late
  data with async vs sync.
- **Isolation correctness**: run concurrent transactions to demonstrate the
  anomalies each level should/shouldn't allow.
- **Benchmark**: `sysbench` (OLTP read/write), `pgbench` (TPC-B-like).
```bash
sysbench oltp_read_write --mysql-host=db --tables=10 --table-size=1000000 \
  --threads=64 --time=300 run
pgbench -i -s 100 testdb && pgbench -c 64 -j 8 -T 300 testdb
```

---

# Part 3 — HDFS (Hadoop Distributed File System)

HDFS is the archetypal big-data distributed file system: write-once, read-many,
optimized for large sequential IO and throughput over latency.

## Architecture

```
            +------------------+        +------------------+
   client ->|   NameNode (NN)  |        | Standby NameNode | (HA via JournalNodes
            | namespace + block|<------>|  (failover)      |  + ZooKeeper)
            |   ->node map (RAM)|        +------------------+
            +------------------+
                   |  (block locations)
                   v
   +-----------+  +-----------+  +-----------+
   | DataNode  |  | DataNode  |  | DataNode  |  ... store actual block replicas
   +-----------+  +-----------+  +-----------+
```

- **NameNode**: holds the **filesystem namespace + block→DataNode map in memory**;
  persists edits to an edit log + fsimage. Single logical metadata authority
  (HA standby exists). NN memory bounds file count → "small files problem."
- **DataNode**: stores fixed-size **blocks** (default 128 MiB) on local disks,
  sends **heartbeats** + **block reports** to NN.
- **Replication**: default **3 copies**, rack-aware placement (1 local, 1
  same-rack, 1 other-rack) for fault tolerance + bandwidth. Newer HDFS also
  supports **erasure coding** for cold data.
- **Write-once, append/read-many**: no random in-file overwrites.

## Failure handling
- DataNode dies → NN notices missed heartbeats → re-replicates its blocks
  elsewhere to restore replication factor.
- Block corruption → checksums (per block) detect it; client retries another
  replica; NN schedules re-replication.
- NameNode failover → standby takes over from shared edit log (JournalNodes);
  automatic via ZKFC + ZooKeeper.

## How to TEST HDFS
```bash
hdfs dfsadmin -report                 # capacity, live/dead DataNodes, under-replicated
hdfs fsck / -files -blocks -locations # health, missing/corrupt/under-replicated blocks
hdfs dfs -put bigfile /data/          # write
hadoop jar hadoop-mapreduce-*-test.jar TestDFSIO -write -nrFiles 10 -fileSize 1GB
hadoop jar ... TestDFSIO -read  -nrFiles 10 -fileSize 1GB
```
- **DataNode failure**: kill a DataNode, run `fsck`, confirm under-replication
  then automatic re-replication back to factor 3; data still readable throughout.
- **NameNode HA**: trigger failover, confirm no namespace loss and clients
  recover.
- **Integrity**: write known data, corrupt a block on a DataNode, read back →
  expect transparent recovery from another replica + checksum error logged.
- **Small-files stress**: create millions of tiny files → watch NN heap pressure
  (demonstrates the metadata-in-RAM limit).

## Common pitfalls (all three)
- **S3**: naive MD5 ETag comparison fails for multipart objects; forgetting to
  abort multipart uploads leaks storage; assuming old S3 eventual-consistency
  behavior.
- **RDBMS**: trusting default flush settings as "durable" (MySQL `=2/0` loses
  data on power loss); ignoring replica lag during failover tests; vacuum/bloat
  in Postgres skewing perf results.
- **HDFS**: the small-files problem (NN memory); assuming low latency (it's
  throughput-oriented); treating it as POSIX (no random writes).

## Interview soundbites
- "Object storage is immutable, flat-namespace, and uses erasure coding for
  durability — I always handle the multipart ETag format and test drive failure
  up to and beyond the parity count, then verify heal."
- "Whether it's an RDBMS redo log, etcd's Raft log, or RocksDB's WAL, the pattern
  is the same: log-before-write + fsync = durability; I test it by killing
  mid-write and verifying only acknowledged/committed data survives."
- "MVCC is the common thread — InnoDB undo logs vs Postgres dead-tuples+VACUUM —
  and it's why readers don't block writers; I test isolation by reproducing the
  anomalies each level allows."
- "Async replication everywhere (MySQL binlog, Postgres streaming, Redis) means a
  failover loss window; I quantify it rather than assume zero loss."
- "HDFS keeps the block map in NameNode RAM with rack-aware 3x replication, so the
  classic failures I test are DataNode loss + re-replication, NameNode HA
  failover, and the small-files metadata-pressure limit."
- "Across S3, SQL, and HDFS the tester's job is the same three questions: what's
  the consistency model, how is durability achieved, and what's the behavior when
  a node/disk dies?"
