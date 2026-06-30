# 05 — Components, Linux & Kubernetes (Q&A)

Ceph, RocksDB, Redis, etcd, MinIO/S3, DBs, Linux perf tools, K8s/CSI, observability.

---

## Q1. Ceph: PG states and what OSD "down" vs "out" mean.

**Model answer.** A **PG (placement group)** transitions through states: `active+clean` (all replicas present and consistent), `peering` (OSDs agreeing on state), `degraded` (a replica missing), `undersized` (fewer replicas than configured), `recovering`/`backfilling` (copying data to restore redundancy), `remapped` (temporarily on different OSDs), `incomplete`/`down` (can't proceed — potential data unavailability), `inconsistent` (scrub found a mismatch). An OSD going **down** means it's unreachable (heartbeat lost) but Ceph waits; going **out** means it's removed from the CRUSH mapping, triggering rebalance/recovery to restore replica count elsewhere. The `mon_osd_down_out_interval` gap (default ~10min) avoids churning recovery for transient blips.

**Key points to hit**
- PG states: active+clean → peering/degraded/undersized → recovering/backfilling → remapped; incomplete/inconsistent are bad.
- down = unreachable (transient tolerated); out = removed from mapping → rebalance.
- down_out_interval avoids recovery churn on blips.

**How to test it**
- Stop an OSD, watch down→out transition + PG recovery; measure recovery time and client impact; deep-scrub to detect inconsistency.

---

## Q2. Ceph recovery and scrub — what are they and what do you test?

**Model answer.** **Recovery/backfill** restores replica count after an OSD loss by copying PGs to healthy OSDs; it competes with client IO, so Ceph throttles it (`osd_max_backfills`, recovery sleep) — a key tuning/testing trade-off (fast recovery vs client P99). **Scrub** compares replicas' metadata (light scrub) and **deep-scrub** compares full object data + checksums to catch silent corruption (bit rot); inconsistencies are flagged and repaired (`ceph pg repair`). As a tester I verify recovery completes and restores redundancy, measure its foreground impact, and confirm deep-scrub actually detects injected corruption and repairs from a good replica.

**Key points to hit**
- Recovery/backfill throttled vs client IO (max_backfills/recovery sleep).
- Scrub (metadata) vs deep-scrub (full data + checksum) catches bit rot; pg repair.
- Test recovery time + impact; inject corruption, verify scrub detects + repairs.

---

## Q3. RocksDB: compaction, the three amplifications, and write stalls.

**Model answer.** RocksDB is an LSM: writes hit the **WAL + memtable**, flush to L0 SSTables, and **compaction** merges sorted runs down the levels. Three amplifications: **write** (compaction rewrites data many times), **read** (a key may be searched across levels — mitigated by bloom filters + block cache), **space** (obsolete/overlapping data). Leveled compaction minimizes space/read amp at higher write amp; universal/tiered the reverse. **Write stalls** happen when ingestion outpaces compaction: too many L0 files or pending compaction bytes trigger slowdown/stop writes — a major P99 source. Tuning knobs: `level0_slowdown/stop_writes_trigger`, `max_background_compactions`, compaction style, target file sizes.

**Key points to hit**
- WAL+memtable→L0→compaction; write/read/space amp; bloom+cache cut read amp.
- Leveled vs universal trade-off.
- Write stalls (L0 backup / pending bytes) = P99 killer.

**How to test it**
- Heavy write soak, watch RocksDB stats for stalls + WA; measure read P99 under ongoing compaction; compare compaction styles on space amp vs P99.

---

## Q4. Redis: persistence (RDB vs AOF), eviction, cluster, failover.

**Model answer.** **Persistence**: RDB is periodic point-in-time snapshots (compact, fast restart, but loses writes since last snapshot — RPO gap); AOF logs every write (better durability, `appendfsync everysec/always` trades durability vs perf, larger files, rewrite to compact). Many run both. **Eviction**: when `maxmemory` is hit, policies like `allkeys-lru`, `lfu`, `volatile-ttl`, `noeviction` decide what to drop — relevant to cache-tier behavior. **Cluster**: 16384 hash slots sharded across masters, each with replicas; clients are redirected (MOVED/ASK). **Failover**: replicas detect master failure via gossip, a replica is promoted (Sentinel or cluster auto-failover); split-brain is bounded by majority of masters. As a tester I focus on RPO under each persistence mode and failover correctness.

**Key points to hit**
- RDB (snapshot, RPO gap) vs AOF (per-write, fsync policy) — durability/perf trade-off.
- Eviction policies on maxmemory (LRU/LFU/TTL/noeviction).
- Cluster = 16384 slots + replicas; MOVED/ASK redirects; majority-based failover.

**How to test it**
- Kill master mid-write under each persistence mode, measure data loss (RPO) and failover time; test eviction behavior at maxmemory; partition cluster, verify slot availability + no split-brain writes.

---

## Q5. etcd: raft, linearizable reads, and quorum loss.

**Model answer.** etcd is a Raft-backed consistent KV store for config/coordination. Writes go through Raft (committed on majority). **Reads**: by default linearizable — the leader confirms it's still leader (ReadIndex / quorum check) before serving, so reads never return stale data; serializable reads are faster but may be stale (read from any member). **Quorum loss**: with N members you tolerate floor((N-1)/2) failures; lose the majority and etcd becomes **unavailable for writes and linearizable reads** (it chooses consistency over availability — CP) until quorum is restored or you do disaster recovery from a snapshot. Compaction + defrag manage the MVCC history/space. As a tester I verify linearizable reads under leader change and correct unavailability (not stale serving) on quorum loss.

**Key points to hit**
- Raft writes (majority commit); linearizable reads via ReadIndex; serializable = stale-but-fast.
- Tolerates floor((N-1)/2); quorum loss ⇒ CP unavailability, recover from snapshot.
- MVCC + compaction/defrag for space.

**How to test it**
- Kill leader, verify no stale linearizable read; kill majority (e.g., 2 of 3), confirm writes/linearizable reads block (not lie); restore + verify; test snapshot restore (disaster recovery).

---

## Q6. MinIO / S3 semantics — what should a tester know?

**Model answer.** S3 is an object store with a flat keyspace (prefixes simulate directories), eventual-then-strong consistency (modern S3 is read-after-write consistent for new objects), and operations PUT/GET/DELETE/LIST/HEAD + **multipart upload** for large objects. Key semantics: objects are immutable (overwrite = new version; **versioning** keeps old ones), ETags for integrity/conditional ops (If-Match), no rename (copy+delete), LIST is paginated and can be expensive at scale, and there's no partial in-place update. MinIO adds erasure coding, bucket policies, and is S3-API compatible. Tester concerns: multipart correctness/abort cleanup, LIST consistency + pagination at millions of objects, versioning/lifecycle (expiration) correctness, and conditional/idempotent semantics.

**Key points to hit**
- Flat keyspace + prefixes; immutable objects; versioning; ETag; no rename.
- Multipart upload for large; LIST paginated/expensive at scale.
- Read-after-write for new objects; lifecycle/expiration.

**How to test it**
- Multipart upload + abort + cleanup; LIST at millions of objects (pagination + latency); versioning + lifecycle expiration; conditional PUT idempotency; consistency after PUT.

---

## Q7. MySQL/InnoDB vs PostgreSQL vs HDFS — quick contrasts a storage tester should know.

**Model answer.** **InnoDB (MySQL)**: B+Tree clustered index, redo/undo logs, MVCC, row locking; tuned by buffer pool + flush settings; durability via redo + `innodb_flush_log_at_trx_commit`. **PostgreSQL**: heap + indexes, MVCC with tuple versions requiring **VACUUM** (bloat if neglected), WAL for durability/replication, strong SQL/extensibility. **HDFS**: distributed FS for large files — NameNode holds metadata (a scaling/SPOF concern, mitigated by HA + federation), DataNodes store large blocks (default 128MB) replicated 3×, write-once-read-many, optimized for throughput/batch not low-latency small files (the "small file problem"). The common thread for testing: WAL/redo durability + crash recovery, MVCC/version GC, and metadata scaling.

**Key points to hit**
- InnoDB B+Tree + redo/undo + MVCC; PG heap + WAL + VACUUM bloat.
- HDFS: NameNode metadata (HA/federation), large 128MB blocks ×3, WORM, throughput not small-file.
- Cross-cutting tests: durability/crash recovery, version GC, metadata scaling.

---

## Q8. Linux: iostat fields you actually look at.

**Model answer.** `iostat -x 1` per device: **r/s, w/s** (IOPS), **rkB/s, wkB/s** (bandwidth), **r_await, w_await** (avg latency per read/write incl. queue), **aqu-sz** (avg queue depth — saturation indicator), **%util** (fraction of time the device had IO — near 100% suggests saturation for a single queue device, but misleading for SSDs with parallelism), **rareq-sz/wareq-sz** (avg request size). My read: high await + high aqu-sz = queueing/saturation; high %util alone on an SSD isn't conclusive because SSDs serve many concurrent IOs. I correlate with the workload's IO size to see if I'm IOPS- or bandwidth-bound.

**Key points to hit**
- r/s,w/s (IOPS), kB/s (BW), await (latency+queue), aqu-sz (depth), %util.
- await+aqu-sz high = saturation; %util alone misleading on SSD.
- Cross-check request size for IOPS- vs BW-bound.

---

## Q9. Linux: perf, blktrace, bpftrace — when to use each.

**Model answer.** **perf** for on-CPU profiling — `perf top` for live hotspots, `perf record -g` + flame graph to find where CPU goes (hot functions, lock paths); use when CPU-bound or to understand a code path. **blktrace/blkparse** to trace the block layer — every IO's queue/issue/complete timestamps, to dissect where block-layer latency comes from. **bpftrace/BCC** for ad-hoc kernel observability without recompiling: `biolatency` (per-IO latency histogram), `biosnoop` (per-IO trace), `runqlat` (scheduler run-queue latency — explains jitter), `offcputime` (why a thread is blocked). My flow: perf for CPU hotspots, biolatency/blktrace for IO latency tails, runqlat/offcputime for "where did the time go when not on CPU" — the off-CPU and scheduler tools are how I catch tail-latency causes that perf alone misses.

**Key points to hit**
- perf: on-CPU hotspots + flame graphs + lock paths.
- blktrace: block-layer per-IO timestamps.
- bpftrace/BCC: biolatency/biosnoop (IO tail), runqlat/offcputime (off-CPU/scheduler jitter).

---

## Q10. Containers and Kubernetes: why StatefulSet for storage, and what is CSI?

**Model answer.** **StatefulSet** gives pods stable identity (stable network name, stable per-pod **PersistentVolumeClaim**) and ordered, controlled rollout/scaling — exactly what stateful storage needs (a storage node must keep its data and identity across restarts, unlike a stateless Deployment). **CSI (Container Storage Interface)** is the standard plugin API by which Kubernetes provisions/attaches/mounts external storage (block/file) into pods — it decouples storage vendors from the k8s core, supporting dynamic provisioning, snapshots, resize, and topology. XSKY-style products ship a CSI driver so their block/file/object storage plugs into k8s. Tester concerns: PVC lifecycle (provision/attach/mount/detach/delete), failover (pod reschedules, volume re-attaches to the new node — fencing to avoid double-mount), snapshot/clone/resize correctness.

**Key points to hit**
- StatefulSet: stable identity + per-pod PVC + ordered rollout (vs stateless Deployment).
- CSI: standard provision/attach/mount/snapshot/resize API decoupling vendors.
- Test: PVC lifecycle, pod failover + re-attach (no double-mount), snapshot/clone/resize.

---

## Q11. How do you test a CSI driver / storage in Kubernetes?

**Model answer.** I'd run the **CSI sanity** suite and Kubernetes storage e2e conformance, then add product-specific tests: dynamic provisioning at scale (hundreds of PVCs), attach/detach churn, **node failure failover** (kill the node running a pod, verify the volume detaches and re-attaches to the rescheduled pod with no data loss and no double-mount/fencing violation), volume expansion online, snapshot + restore + clone integrity, and topology/zone constraints. I overlay chaos (kill the CSI controller/node plugin, network partition to the storage backend) and verify graceful behavior + recovery. Data correctness uses a write-verify oracle inside the pod across all these events.

**Key points to hit**
- CSI sanity + k8s storage e2e, then product tests at scale.
- Node-failure failover: detach/re-attach, no loss, fencing (no double-mount).
- Online resize, snapshot/restore/clone integrity, topology.
- Chaos on CSI controller/plugin + backend; write-verify oracle.

---

## Q12. Observability: how do logs + metrics + traces work together to localize a problem?

**Model answer.** The three pillars are complementary. **Metrics** (Prometheus) tell you *something is wrong and when* — a P99 spike, error-rate rise, queue growth — they're cheap, aggregate, and good for alerting/trends. **Traces** (OpenTelemetry/Jaeger) tell you *where in the request path* the time/error is — follow one request across services to the slow span (e.g., the KV-read span). **Logs** tell you *why* — the detailed event/error at that span. My localization flow: metric alert (what + when) → trace (where, which component/span) → logs (why, exact error) → correlate with system counters (iostat/perf) to confirm the resource. Consistent trace IDs across layers and structured logs make this fast; without correlation IDs you're guessing.

**Key points to hit**
- Metrics = what/when (alert, trend); traces = where (span/component); logs = why (detail).
- Flow: metric → trace → log → system counter, joined by trace/correlation IDs.
- Structured logs + consistent IDs make localization fast.

---

## Q13. Redis vs RocksDB vs etcd — when is each the right component, and why does it matter for storage testing?

**Model answer.** **Redis**: in-memory cache/data structure server — ultra-low latency, optional persistence, used as a hot cache or coordination; test eviction, persistence RPO, failover. **RocksDB**: embedded LSM storage engine — the local persistence layer inside many distributed systems (TiKV, Ceph BlueStore uses a RocksDB-based metadata store); test compaction/stalls/WA. **etcd**: consistent, low-throughput config/coordination store — cluster membership, locks, leader election; test linearizability, quorum loss. They sit at different layers: Redis = cache tier, RocksDB = storage engine, etcd = control plane. Knowing this tells me which failure modes and SLOs to test for each — a KVCache store likely uses an LSM-like engine for the index, a fast in-memory hot tier, and a consensus store for cluster metadata.

**Key points to hit**
- Redis = hot cache (latency, eviction, RPO); RocksDB = embedded engine (compaction/WA); etcd = control plane (linearizability, quorum).
- Different layers ⇒ different SLOs/failure modes.
- Map to a KVCache store's likely internals.

---

## Q14. What is the "small file problem" and why does it matter for AI storage?

**Model answer.** Many storage systems are optimized for large sequential IO; huge numbers of tiny files/objects overwhelm metadata (one metadata op per file dominates, index memory grows, LIST/scan slows) — HDFS NameNode is the classic victim. In AI it bites two ways: training datasets of billions of tiny samples (metadata + random small reads stress the FS — what parallel FS like MeshFS targets), and KVCache pages which are individually small — which is exactly why a KV store aggregates small pages into large sequential writes. So "small file/small IO at massive scale" is a first-class test dimension for AI storage: metadata throughput, small-random-read IOPS/latency, and the aggregation path.

**Key points to hit**
- Small files/objects stress metadata + index memory + LIST, not bandwidth.
- AI cases: billions of training samples; small KVCache pages.
- Aggregation (KV) and parallel-FS metadata scaling are the answers; test as a dimension.

**How to test it**
- Mass small-object/file ingest; measure metadata QPS, small-random-read P99, index memory growth; verify aggregation reduces device-level small writes.

---

## Q15. How do you test a distributed lock / coordination via etcd or similar?

**Model answer.** Coordination correctness is subtle. I test: mutual exclusion (only one holder at a time, even under contention and partition), lease/TTL expiry (a holder that dies releases the lock after the lease, no deadlock), fencing tokens (a stale holder whose lease expired must not still act — the classic "process paused by GC then resumes" bug), and behavior under quorum loss (lock service unavailable, not granting two holders). I use a linearizability-style test: many clients acquire/release while injecting partitions and pauses, asserting the mutual-exclusion invariant never breaks and progress resumes after heal.

**Key points to hit**
- Mutual exclusion under contention/partition; lease/TTL release on death.
- Fencing tokens vs stale holder (GC-pause resume bug).
- Quorum loss ⇒ unavailable, never double-grant.

**How to test it**
- Concurrent acquire/release with injected partitions + process pauses (SIGSTOP); assert exclusion invariant + progress after heal.

---

## Q16. Linux page cache vs direct IO — why does it matter for storage testing?

**Model answer.** The page cache buffers file IO in RAM, so reads may hit cache (fast, not measuring the device) and writes may be acked to cache before reaching disk (durability illusion). For storage benchmarking I use **direct IO (`O_DIRECT`, fio `direct=1`)** to bypass the cache and measure the device/system honestly; for durability tests I verify `fsync/fdatasync` actually persists (page cache + drive cache can both lie). But production often *uses* the page cache, so I also test the cached path deliberately to model real behavior. The key is knowing which path I'm measuring and not accidentally benchmarking RAM when I meant to benchmark NVMe.

**Key points to hit**
- Page cache hides device (read hits, write-back ack) — durability/perf illusion.
- direct=1/O_DIRECT to measure device; fsync to test real durability.
- Test both cached and direct paths intentionally; know which you measure.

---

## Q17. How do you choose a programming language/tooling for storage test automation?

**Model answer.** Pragmatic mix. **Python** for orchestration, test framework, data analysis, and glue (fast to write, rich ecosystem — pytest, pandas) — most of the harness. **Go** for high-concurrency load generators and tools that need real parallelism and to reuse the product's Go client libraries (many storage clients are Go). **Shell** for environment setup, CI glue, quick diagnostics. **C/C++/Rust** when I need to read the product's core code or write a low-overhead IO path. I delegate boilerplate (config parsing, CRUD harness, report generation) to AI agents and keep human focus on the workload model, oracle, and concurrency correctness. The JD explicitly wants Python/Shell/Go/C++ capability — I'd lead in Python+Go.

**Key points to hit**
- Python (harness/analysis), Go (concurrent load gen + client reuse), Shell (glue), C/C++/Rust (read core / low-overhead path).
- AI agents for boilerplate; human owns model/oracle/concurrency.

---

## Q18. How do you set up monitoring for a storage test environment?

**Model answer.** I deploy **Prometheus** scraping the product's metrics endpoints plus node-exporter (CPU/mem/disk/net) and exporters for components (RocksDB, etcd, Ceph), with **Grafana** dashboards for the SLOs (latency CDF, IOPS, BW, hit ratio, queue depth, WA) and per-resource USE panels. I add **distributed tracing** (OpenTelemetry/Jaeger) for request-path localization and centralized structured logs (Loki/ELK). Critically I align all of it on a common timeline with trace/correlation IDs so a test result (e.g., a P99 spike at T) can be drilled from metric → trace → log → system counter. Everything is captured per test run and stored alongside the result for baseline/regression comparison.

**Key points to hit**
- Prometheus + node/component exporters; Grafana SLO + USE dashboards.
- Tracing (OTel/Jaeger) + structured logs (Loki/ELK); common timeline + IDs.
- Capture per run, store with results for baseline/regression.
