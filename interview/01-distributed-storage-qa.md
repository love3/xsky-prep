# 01 — Distributed Storage Fundamentals (Q&A)

Senior, testing-oriented. Each answer ends with how to test it.

---

## Q1. Replication vs Erasure Coding (副本 vs 纠删码) — trade-offs and when to use which?

**Model answer.** Replication keeps N full copies; reads are cheap and fast, recovery is a simple copy, but storage overhead is N× (3 copies = 200% overhead). Erasure coding splits data into k data + m parity chunks (e.g., 4+2), tolerating m failures at only (k+m)/k overhead (1.5× for 4+2). EC saves capacity but costs CPU for encode/decode, has higher write latency and read amplification on degraded reads, and recovery is expensive (must read k chunks to rebuild one). Rule of thumb: replication for hot, latency-sensitive, small IO and metadata; EC for warm/cold, large-object, capacity-driven data (object/archive). Many systems do replicate-then-EC (write to replicas, background convert to EC).

**Key points to hit**
- Overhead math: 3-replica = 3×; k+m EC = (k+m)/k.
- EC: CPU cost, write latency, degraded read amplification, costly rebuild.
- Replication for hot/small/metadata; EC for cold/large/capacity.
- Failure tolerance: replicas tolerate N-1; EC tolerates m.

**How to test it**
- Functional: kill m nodes/disks for EC, verify reads still succeed (degraded read), data intact.
- Recovery: measure rebuild time and its IO impact on foreground traffic.
- Perf: compare replica vs EC for the same workload on latency P99 and CPU; verify write amplification difference.
- Negative: kill m+1, confirm correct unavailability (not silent data loss).

---

## Q2. Explain quorum (法定人数) and why R + W > N matters.

**Model answer.** With N replicas, a write succeeds on W and a read consults R replicas. If R + W > N, the read set and write set always overlap by at least one replica, guaranteeing a read sees the latest committed write — strong consistency. If R + W ≤ N you get eventual consistency with lower latency. W=N gives durable writes but no availability under any failure; W=1 is fast but weak. Common choices: N=3, W=2, R=2 (overlap of 1, tolerate 1 failure). Quorum also underlies leader election and commit in Raft/Paxos (majority = floor(N/2)+1).

**Key points to hit**
- R + W > N ⇒ overlap ⇒ strong read-your-write.
- Tunable consistency vs latency/availability.
- Majority quorum for consensus = floor(N/2)+1; needs odd N to avoid ties.

**How to test it**
- Set N=3,W=2,R=2; partition one replica, confirm reads still return latest.
- Set R+W≤N, show stale reads are possible (and that this is expected).
- Verify behavior when only minority alive: writes/strong-reads should fail, not lie.

---

## Q3. Walk through Raft: leader election, log replication, commit, failover, membership change.

**Model answer.** Raft has three roles: leader, follower, candidate, and monotonic terms. **Election**: a follower that hears no heartbeat within its randomized election timeout becomes candidate, bumps term, requests votes; a candidate with a majority becomes leader. Randomized timeouts prevent split votes. **Log replication**: clients send to the leader, which appends to its log and sends AppendEntries to followers. **Commit**: once an entry is replicated on a majority, the leader marks it committed and applies to the state machine; followers apply once they learn the commit index. Raft guarantees the leader has all committed entries (election restriction: voters reject candidates with less up-to-date logs). **Failover**: leader crash → followers time out → new election; new leader's log is authoritative, conflicting follower entries are overwritten. **Membership change**: done safely via joint consensus or single-server add/remove to avoid two disjoint majorities.

**Key points to hit**
- Terms, randomized election timeout, majority vote.
- Log matching property; commit = replicated on majority then applied.
- Election restriction guarantees safety; leader completeness.
- Membership change via joint consensus / one-at-a-time.

**How to test it**
- Kill the leader, measure election time (RTO) and confirm no committed entry is lost.
- Partition leader into minority; confirm it steps down and the majority elects a new leader; no split-brain double-commit.
- Slow/drop AppendEntries (netem) and verify followers catch up via log repair.
- Membership change under load; jepsen-style linearizability check across the change.

---

## Q4. Raft vs Paxos / Multi-Paxos — why is Raft popular?

**Model answer.** Both achieve consensus over a replicated log with majority quorums and equivalent safety. Classic Paxos is described per-decree and is notoriously hard to implement; Multi-Paxos adds a stable leader for a log but the literature leaves many gaps (leader election, membership, log compaction). Raft was designed for understandability: strong leader, append-only log with the log-matching property, clearly specified election and membership change. In practice Raft (etcd, TiKV, Consul) wins for engineering tractability; Paxos variants (Google Chubby/Spanner) exist where teams have the expertise. Both rely on a majority being alive; neither tolerates a true minority-only partition for progress.

**Key points to hit**
- Equivalent safety, majority quorum, replicated log.
- Raft = understandability + complete spec (election, membership, compaction).
- Paxos/Multi-Paxos powerful but underspecified for engineers.

**How to test it**
- Same consensus test suite for either: leader loss, partition, message reorder/loss, verify linearizable log.

---

## Q5. Define the main consistency models and what linearizability (线性一致性) means.

**Model answer.** From strong to weak: **Linearizability** — every operation appears to take effect atomically at a single point between its invocation and response, consistent with real-time order; it is the gold standard for a single object. **Sequential consistency** — a global order exists consistent with each process's program order but not necessarily real time. **Causal consistency** — operations causally related are seen in order; concurrent ones may differ. **Eventual consistency** — replicas converge if writes stop. Linearizability composes (a system of linearizable objects is linearizable) which is why it is the testable target. It is stronger than serializability (which is about transactions) — combined you get strict serializability.

**Key points to hit**
- Linearizable = atomic + real-time order, per object.
- Sequential < linearizable (drops real-time).
- Causal preserves cause/effect; eventual only converges.
- Linearizability ≠ serializability (object vs transaction).

**How to test it**
- Run concurrent ops with recorded invocation/response times, then check the history is linearizable (Jepsen/Knossos, Porcupine). Inject partitions during the run.

---

## Q6. Explain CAP and PACELC. Where do storage systems land?

**Model answer.** CAP says under a network **P**artition you must choose **C**onsistency or **A**vailability. It is about partition behavior only. **PACELC** extends it: if Partition, choose A or C; **E**lse (normal operation) choose **L**atency or **C**onsistency. So a system is e.g. PC/EC (etcd, Spanner: consistent even at latency cost) or PA/EL (Dynamo/Cassandra: available + low latency, eventual). For a KVCache store, freshness matters less than latency, so you can lean PA/EL with idempotent, content-addressed pages; for metadata/config you want PC/EC (etcd-style). Senior framing: CAP is not "pick 2 always" — C vs A is only forced during a partition; the everyday trade-off is the EL/EC half.

**Key points to hit**
- CAP only bites during partition; PACELC adds the normal-case L vs C trade-off.
- Examples: etcd/Spanner PC-EC; Dynamo/Cassandra PA-EL.
- Map to product: metadata strong, bulk/KV pages latency-optimized.

**How to test it**
- Partition the cluster; verify the system honors its declared mode (CP rejects minority writes; AP serves but may be stale). Confirm recovery/convergence after heal.

---

## Q7. Consistent hashing (一致性哈希) and rebalancing — why and how?

**Model answer.** Naive hash(key) % N remaps almost everything when N changes. Consistent hashing maps nodes and keys onto a ring; a key goes to the next node clockwise, so adding/removing a node only moves keys between neighbors — about 1/N of data. **Virtual nodes (虚拟节点)** give each physical node many ring positions to smooth load and make rebalancing proportional to capacity. Variants: rendezvous hashing, jump hash; Ceph uses CRUSH instead. The cost is rebalancing IO on scale events and managing replica placement (next R distinct nodes). Hotspots can still occur if a single key is hot regardless of placement.

**Key points to hit**
- Avoids full remap; ~1/N moves on membership change.
- Virtual nodes for balance + weighted capacity.
- Replicas = next R distinct physical nodes; rebalance traffic on scale.
- Per-key hotspot is orthogonal (needs caching/sharding the key).

**How to test it**
- Scale out/in, measure fraction of keys moved (should be ~1/N) and rebalance duration + foreground impact.
- Check distribution skew with/without vnodes (max/min load ratio).
- Verify no data loss/availability gap during migration; linearizability across rebalance.

---

## Q8. LSM-Tree vs B-Tree — amplifications and compaction.

**Model answer.** A B-Tree updates in place: good read latency, but random writes and write-amplification from page updates; used by MySQL/InnoDB. An **LSM-Tree (RocksDB, Cassandra)** buffers writes in a memtable + WAL, flushes immutable sorted SSTables, and merges them via **compaction**. This turns random writes into sequential ones (great write throughput, good for SSD), but introduces three amplifications: **write amplification** (data rewritten by compaction), **read amplification** (a read may probe many levels, mitigated by bloom filters + block cache), and **space amplification** (obsolete/overlapping data before compaction). Leveled compaction minimizes space/read amp at higher write amp; tiered/universal minimizes write amp at higher space/read amp. **Compaction stalls/write stalls** happen when ingestion outruns compaction.

**Key points to hit**
- LSM: WAL + memtable + SSTable + compaction; sequential writes.
- Three amps: write, read, space; bloom filters + cache cut read amp.
- Leveled vs tiered trade-off; write stalls when L0 backs up.
- B-Tree: in-place, read-optimized, random write/WA.

**How to test it**
- Heavy write soak, watch for write stalls (RocksDB stall stats), measure WA = bytes written to disk / bytes ingested.
- Read latency P99 under ongoing compaction (compaction is a tail-latency source).
- Compare leveled vs universal on space amp and P99.

---

## Q9. WAL and crash consistency (崩溃一致性) — how do you guarantee durability?

**Model answer.** Write-Ahead Logging records the intent durably (fsync to a log) before applying to the main structure, so after a crash you redo committed and discard uncommitted operations. Durability hinges on actually reaching stable media — beware OS page cache, drive write caches, and `fsync`/`fdatasync` semantics; group commit batches fsyncs for throughput. Crash consistency also needs atomic log records (checksummed, torn-write detection) and idempotent replay. Related: journaling filesystems, RocksDB WAL, database redo logs.

**Key points to hit**
- Log intent + fsync before apply; redo committed, discard partial.
- fsync/fdatasync, drive cache, group commit.
- Checksums + torn-write detection; idempotent replay.

**How to test it**
- Crash injection (kill -9, power-fail simulation, `dmsetup` flakey device) mid-write; on restart verify no committed data lost, no partial corruption.
- Use a write-then-verify checksum log; replay must be idempotent.
- Validate fsync is actually honored (e.g., diskchecker/fsync tests).

---

## Q10. What is MVCC and where does it help?

**Model answer.** Multi-Version Concurrency Control keeps multiple timestamped versions of a record so readers see a consistent snapshot without blocking writers and vice versa. Readers read the version valid at their snapshot; writers create new versions; garbage collection (vacuum/compaction) reclaims old versions. It enables snapshot isolation and high read concurrency (PostgreSQL, RocksDB sequence numbers, TiKV). Costs: version storage/space amplification and GC pressure; long-running readers can pin old versions and bloat.

**Key points to hit**
- Versioned records + snapshot reads; readers don't block writers.
- Snapshot isolation; GC/vacuum reclaims.
- Cost: space amp, GC, long-reader bloat.

**How to test it**
- Concurrent read/write workloads, verify snapshot isolation (no dirty/non-repeatable reads at the chosen level).
- Long-running transaction + heavy writes; watch version bloat and GC behavior.

---

## Q11. Explain Ceph CRUSH and Placement Groups (PG).

**Model answer.** Ceph avoids a central metadata lookup by computing placement with **CRUSH**: object → hash → **PG** → (via CRUSH map + rules over the failure-domain hierarchy) → set of OSDs. PGs are the unit of replication, peering, recovery, and scrub — they coarsen millions of objects into a manageable number of shards. CRUSH gives deterministic, decentralized placement that respects failure domains (host/rack/row) and weights, and moves minimal data on topology change. Too few PGs = imbalance/hot OSDs; too many = peering/memory overhead; pg_num is tuned to ~100 PGs per OSD.

**Key points to hit**
- object → PG → OSDs via CRUSH; no central lookup.
- PG = unit of peering/recovery/scrub.
- Failure-domain-aware, weighted, minimal data movement.
- pg_num tuning (~100/OSD).

**How to test it**
- Mark an OSD down/out, observe PG state transitions (active+clean → degraded → recovering → active+clean) and recovery time.
- Verify failure-domain rules: killing a whole host should not lose data if domain=host.
- Scrub/deep-scrub to catch silent corruption; tune pg_num and measure balance.

---

## Q12. Sharding and hotspots (分片与热点) — how do you avoid and detect them?

**Model answer.** Sharding splits the keyspace across nodes by hash (even spread, no range scans) or range (range scans, but hot ranges). Hotspots come from skewed access (Zipfian), monotonic keys (timestamps all hitting the newest shard), or a single hot key. Mitigations: salting/hashing keys, splitting hot ranges, caching the hot key, adding replicas for hot reads, request coalescing. The hard cases — a single hot key or a hot prefix (very relevant to KVCache shared system prompts) — need a caching layer or replication, not just resharding.

**Key points to hit**
- Hash (balance) vs range (scans, hot tail) sharding.
- Sources: Zipfian, monotonic keys, single hot key.
- Mitigations: salting, split, replicate hot reads, cache, coalesce.
- Single-hot-key needs caching/replication.

**How to test it**
- Drive a Zipfian workload (YCSB), measure per-shard load skew and tail latency on the hot shard.
- Monotonic key insert test (timestamp keys) to expose write hotspot.
- Verify auto-split/rebalance kicks in and relieves the hot shard.

---

## Q13. How do replicas stay consistent during a network partition?

**Model answer.** Depends on the model. A consensus group (Raft) keeps the majority side available and consistent; the minority side cannot commit and serves only stale reads if at all — on heal it catches up via log replication, discarding uncommitted entries. A quorum/Dynamo system on both sides may accept writes (AP), producing conflicts resolved later by version vectors / last-write-wins / CRDTs (read repair, anti-entropy / hinted handoff). The test concern is: no committed data lost, no split-brain double-leader, and convergence after heal.

**Key points to hit**
- CP: majority progresses, minority blocks, heal via log repair.
- AP: both sides write, conflict resolution (vector clocks/CRDT/LWW), anti-entropy.
- Invariants: no lost commit, no split-brain, convergence.

**How to test it**
- Partition with tc/netem or Chaos Mesh; write to both sides (AP) or confirm minority rejects (CP); heal and verify convergence + linearizability history.

---

## Q14. What causes write amplification across the stack, and why care for testing?

**Model answer.** WA stacks up: application small writes < FS block < LSM compaction < SSD FTL page-program/garbage-collection. For a KVCache store, many tiny per-layer KV page writes can each be smaller than the device page, so naive writes multiply media writes, burn SSD endurance, and inflate latency. The mitigation (and exactly what MeshFusion does) is to aggregate/append small pages into large sequential writes. As a tester I measure WA = device-bytes-written / app-bytes-written, track SSD wear (SMART), and treat WA regression as a release gate.

**Key points to hit**
- Layers: app → FS → LSM compaction → SSD FTL/GC.
- Small KV pages amplify; aggregation/append fixes it.
- Endurance + latency impact; WA as a tracked metric/gate.

**How to test it**
- Measure WA via device counters (iostat written bytes, nvme/SMART) vs application bytes.
- Compare small-page-direct vs aggregated path; verify aggregation actually reduces WA and stabilizes P99.

---

## Q15. Replication: synchronous vs asynchronous, and the RPO implication.

**Model answer.** Synchronous replication acks the client only after replicas persist — RPO≈0 (no data loss) but higher latency and availability coupling. Asynchronous acks after the primary persists and ships to replicas in the background — low latency but a window of potential loss (RPO>0) on primary failure. Semi-sync waits for at least one replica. The choice is an RPO vs latency decision; cross-region usually forces async. Tester role: verify the declared RPO actually holds under failover.

**Key points to hit**
- Sync = RPO≈0, higher latency; async = low latency, RPO window.
- Semi-sync middle ground; cross-region async.
- RPO is the testable contract.

**How to test it**
- Inject primary failure mid-stream; count acknowledged-but-lost writes; must match declared RPO (0 for sync).
- Measure failover time (RTO) and latency cost of sync vs async.

---

## Q16. How does a system detect and repair silent data corruption (静默数据损坏 / bit rot)?

**Model answer.** Disks and links can return wrong-but-plausible data (bit rot, misdirected/torn writes). Defenses: end-to-end checksums (per block/object, verified on read), background **scrubbing** (Ceph scrub/deep-scrub, ZFS scrub), and self-healing by reading another replica or reconstructing from EC parity. Metadata should also be checksummed (RocksDB block checksums). For data-at-rest plus in-flight, you want checksum verification at every boundary so corruption is detected, attributed, and repaired before it propagates.

**Key points to hit**
- Sources: bit rot, misdirected/torn/lost writes.
- Defenses: end-to-end checksums, scrub, replica/EC self-heal.
- Verify on read + background scrub; attribute and repair.

**How to test it**
- Use `dmsetup` / fault-injection or flip bytes on disk directly, then read: system must detect (checksum mismatch) and self-heal from replica/parity, not serve bad data.
- Run scrub and confirm it finds injected corruption; measure scrub impact on foreground IO.

---

## Q17. Idempotency (幂等性) in storage APIs — why and how to test?

**Model answer.** Networks retry, so the same write may arrive twice; without idempotency you get duplicates or double-applies. Idempotency is achieved with client request IDs / sequence numbers the server dedups, content-addressed writes (same content → same key, e.g., S3 ETag, KVCache block hash), or conditional ops (If-Match/compare-and-swap). For a KVCache store this is natural: a KV page keyed by token-block hash is inherently idempotent. As a tester I verify retries, duplicates, and reordered deliveries produce exactly-once effects.

**Key points to hit**
- Retries/duplicates are inevitable; need dedup.
- Mechanisms: request IDs, content addressing, conditional/CAS.
- KVCache block-hash keying is naturally idempotent.

**How to test it**
- Replay the same write N times (and reorder), assert single effect and stable version.
- Inject network retries (toxiproxy) and verify no duplicate/corruption.

---

## Q18. Metadata service design and why it is often the bottleneck.

**Model answer.** Metadata (namespace, inode/dentry, object index, placement) is small-op, high-QPS, latency-sensitive, and often must be strongly consistent — so it tends to be the scaling bottleneck. Options: a consensus-backed store (etcd/Raft) for config/membership, sharded/distributed metadata (CephFS MDS, HDFS NameNode federation), or computed placement to avoid lookups entirely (CRUSH, consistent hashing). For a KVCache store the "metadata" is the prefix/hash index — high-QPS small lookups — so it must be shardable and cache-friendly.

**Key points to hit**
- Metadata = small, hot, consistent ⇒ bottleneck.
- Strategies: consensus store, sharded MDS, or computed placement.
- KVCache prefix index is the metadata hot path.

**How to test it**
- Metadata-only stress (create/stat/delete/lookup QPS), find the knee; measure P99 under concurrency.
- Scale metadata nodes and confirm near-linear QPS; test failover of the metadata leader.

---

## Q19. Linear scalability and the Shared-Everything (全共享) vs Shared-Nothing design.

**Model answer.** Shared-Nothing partitions data so each node owns a slice — scales well but creates hotspots and rebalancing cost when load is skewed. Shared-Everything (what MeshFusion advertises) lets any node serve any data over a fast fabric (RDMA), so there is no single owner to become a hotspot and capacity/throughput scale more linearly — at the cost of needing a very fast interconnect and careful concurrency control. The tester's job is to prove the scaling claim: does throughput scale near-linearly with nodes, and is load actually balanced with no hot node?

**Key points to hit**
- Shared-Nothing: ownership, hotspots, rebalancing.
- Shared-Everything: any node serves any data over RDMA, no hotspot, linear scale.
- Trade-off: interconnect + concurrency control.

**How to test it**
- Scale-out test: plot throughput and P99 vs node count; assert near-linear with bounded tail.
- Hotspot workload: confirm no single node saturates (load balance metric).

---

## Q20. How would you design a general functional test suite for a distributed storage product?

**Model answer.** Cover the dimensions the JD lists: read/write correctness, **batch and concurrent access**, **metadata** ops, **consistency** (linearizability checks), **lifecycle** (TTL/eviction/GC), **idempotency**, **exception recovery** (crash/partition/disk), and **version compatibility** (rolling upgrade, on-disk format, API). Build it as a matrix: operation × IO size × concurrency × object count × consistency level × fault. Make it data-driven and automated, with a correctness oracle (checksum/known-value writes) and a linearizability checker. Gate releases on it and feed it into CI.

**Key points to hit**
- Dimensions: RW, batch, concurrency, metadata, consistency, lifecycle, idempotency, recovery, compatibility.
- Matrix-driven + automated + correctness oracle.
- Linearizability checker; version/upgrade compatibility.
- CI release gate.

**How to test it / build it**
- Parameterized test framework (pytest/Go), known-value or checksum oracle, fault-injection hooks, metrics capture, HTML/JSON report; delegate boilerplate generation to an AI agent and review the matrix coverage yourself.
