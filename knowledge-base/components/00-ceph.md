# Ceph (XSKY's heritage) — RADOS, CRUSH, OSD/MON/MGR

Ceph is the foundation of XSKY's distributed storage lineage. Even where XSKY
ships its own engine, the concepts (CRUSH placement, PGs, scrub/recovery,
BlueStore) are exactly what an interviewer probes. Know the data path and the
failure/recovery behavior cold.

## The big picture

```
        S3/Swift        Block (krbd/      POSIX file
        clients         librbd/iSCSI)     (kernel/FUSE)
           |                 |                 |
        +--RGW--+         +--RBD--+        +--CephFS--+   (+ MDS for metadata)
           \                 |                 /
            \                |                /
             +------------ librados ---------+
                            |
                          RADOS  (Reliable Autonomic Distributed Object Store)
              +-------------+-------------+-------------+
              |             |             |             |
            OSD.0         OSD.1         OSD.2   ...   OSD.N      (data, one per disk)
              \             |             /
               +--- MON (cluster map / Paxos) ---+
                            |
                          MGR (metrics, mgr modules, balancer)
```

- **RADOS**: the object store everything sits on. Stores named objects in pools.
- **OSD** (Object Storage Daemon): one per disk (typically), stores objects,
  handles replication, recovery, scrubbing. The workhorse.
- **MON** (Monitor): maintains authoritative **cluster maps** (monmap, osdmap,
  crushmap, pgmap) using **Paxos** for consensus. Odd number (3/5) for quorum.
- **MGR** (Manager): metrics, dashboard, balancer, pg_autoscaler. Runs alongside
  MONs. Not in the IO path.
- **MDS** (Metadata Server): only for CephFS, serves POSIX metadata.

## CRUSH — placement without a lookup table (核心)

CRUSH (Controlled Replication Under Scalable Hashing) computes object placement
**deterministically** from the cluster map. No central metadata server tracks
"object X is on disk Y" — clients compute it. This is why Ceph scales.

Data path of a write:

```
object name --hash--> PG id  (pg = hash(oid) mod pg_num, within a pool)
PG id  --CRUSH(crushmap, rules)--> ordered OSD set [primary, replica, replica]
client writes to PRIMARY OSD; primary replicates to others; ACK after all commit
```

Key ideas:
- **Placement Group (PG)**: a bucket of objects. PGs are the unit of
  replication, peering, recovery, and scrubbing. Objects → PGs → OSDs (two-level
  indirection so the map stays small).
- **CRUSH map + rules**: encode the failure domain hierarchy
  (root → datacenter → rack → host → osd) and a rule like "pick 3 OSDs in
  different hosts." This gives **failure-domain-aware** placement.
- **Primary OSD** for a PG coordinates writes and serves reads (by default).

### pg_num sizing

Rough target: **~100 PGs per OSD** across all pools (replicas counted).

```
pg_num ≈ (target_PGs_per_OSD * num_OSDs) / replica_count   (round to power of 2)
```

Too few PGs → unbalanced data + hot OSDs. Too many → high peering/CPU/memory
overhead. `pg_autoscaler` (MGR module) can manage this automatically.

## Pools: replication vs erasure coding

| | Replicated pool | Erasure-coded (EC) pool |
|---|---|---|
| Redundancy | N full copies (size=3) | k data + m parity chunks (e.g. 4+2) |
| Usable capacity | 1/N (33% at size 3) | k/(k+m) (67% at 4+2) |
| Write cost | write N copies | compute parity, write k+m chunks |
| Read cost | read 1 copy | read k chunks (reassemble) |
| Failure tolerance | N-1 OSDs | m OSDs |
| Best for | block (RBD), hot data, low latency | object/archive, cost-sensitive, large objects |
| Partial writes | cheap | expensive (read-modify-write) |

```bash
# Replicated pool
ceph osd pool create rbd_pool 128 128 replicated
ceph osd pool set rbd_pool size 3
ceph osd pool set rbd_pool min_size 2     # refuse writes below this -> protects consistency

# Erasure coded pool
ceph osd erasure-code-profile set ec42 k=4 m=2 crush-failure-domain=host
ceph osd pool create ec_pool 128 128 erasure ec42
```

`min_size` is a critical correctness knob: if `acting` set drops below
`min_size`, the PG goes read-only (or inactive) rather than risk accepting
writes it cannot safely make durable.

## The gateways

### RGW — object storage (S3 / Swift)
- HTTP service (`radosgw`) exposing S3/Swift APIs. Stores object data + bucket
  index in RADOS pools.
- Concerns to test: multipart upload, bucket index sharding (large buckets →
  hot index objects), versioning, lifecycle, multisite replication.

### RBD — block storage
- A "RBD image" = a virtual disk striped into many RADOS objects
  (default 4 MiB objects). Thin-provisioned, supports snapshots, clones (copy-on-write).
- Consumed via `krbd` (kernel), `librbd` (QEMU/VM), iSCSI/NVMe-oF gateways.

### CephFS — POSIX file
- Data in RADOS data pools, metadata served by **MDS** (one or more active,
  with standbys). Supports multiple active MDS (subtree partitioning).
- Concerns: metadata scalability, MDS failover, cap (capability) recall.

## BlueStore — the OSD storage backend

BlueStore writes **directly to a raw block device** (no filesystem under it,
unlike the old FileStore which used XFS + journal). This removes double-write
and gives full control over IO.

```
            BlueStore OSD
   +-------------------------------+
   | RocksDB (metadata: object ->  |  <- omap, allocation, object metadata
   |  extent map, omap, etc.)      |
   +-------------------------------+
   |  WAL  |  DB  |   block (data)  |
   +-------------------------------+
      |       |          |
   fast NVMe  fast    primary HDD/SSD
   (optional separate devices)
```

- Object **data** goes straight to the block device.
- Object **metadata** lives in **RocksDB** (see `01-rocksdb.md`).
- **BlueFS** is a tiny userspace filesystem just to host RocksDB files.
- You can split WAL / DB / data onto different (faster) devices — common tuning:
  put RocksDB WAL+DB on NVMe, data on HDD.
- Checksums (crc32c by default) on every read → detects bit rot, feeds scrub.

## PG states — the tester's vocabulary

A PG's state tells you cluster health. You must read `ceph pg stat` fluently.

| State | Meaning | Tester reaction |
|-------|---------|-----------------|
| `active+clean` | healthy, all replicas present & consistent | good |
| `peering` | OSDs agreeing on PG state | transient; persistent = problem |
| `degraded` | fewer than desired copies exist | recovery should start |
| `undersized` | acting set smaller than pool size | not enough OSDs/failure domains |
| `recovering` | copying objects to restore replica count | watch throttle vs client IO |
| `backfilling` | bulk re-copy after CRUSH/topology change | rebalance in progress |
| `inconsistent` | scrub found mismatched replicas | needs `pg repair` |
| `incomplete` | not enough history to recover safely | data-loss risk; investigate |
| `down` | a needed OSD with latest data is offline | bring OSD back |
| `stale` | no report from primary | primary likely down |

```bash
ceph -s                       # overall health
ceph health detail            # why HEALTH_WARN/ERR
ceph pg stat                  # PG counts by state
ceph pg dump_stuck inactive   # find stuck PGs
ceph pg ls inconsistent       # list PGs needing repair
ceph osd tree                 # CRUSH topology + up/in status
```

## OSD lifecycle: up/down vs in/out

Two independent booleans — a frequent interview gotcha.

```
 up   = daemon is running & reachable
 in   = OSD counts toward data placement (CRUSH includes it)

  up + in   -> normal, holds data
  down + in -> just failed; cluster waits (mon_osd_down_out_interval, default 600s)
               before marking it out
  down + out-> excluded from CRUSH -> triggers backfill/recovery to other OSDs
  up + out  -> running but draining (e.g. you set it out to decommission)
```

The `mon_osd_down_out_interval` (default 10 min) is why a brief reboot does NOT
trigger a full rebalance — important to know when designing failover tests.

## Scrubbing, recovery, backfill

- **Scrub** (light): compares object metadata/size across replicas. Cheap, frequent.
- **Deep scrub**: reads and checksums actual object data. Expensive; detects bit rot.
- **Recovery**: restore missing/outdated objects to bring PG back to full replica
  count after a transient failure (uses PG logs to copy only what changed).
- **Backfill**: bulk copy of an entire PG to a new OSD when there is no useful
  log overlap (e.g. after adding/removing OSDs). Throttled to protect client IO.

```bash
ceph pg deep-scrub <pgid>     # force deep scrub
ceph pg repair <pgid>         # fix inconsistent PG (uses primary as authority - careful!)

# Throttles you will tune/test:
ceph config set osd osd_max_backfills 1
ceph config set osd osd_recovery_max_active 3
ceph config set osd osd_recovery_op_priority 1   # lower = favor client IO
```

> Pitfall: `pg repair` for replicated pools copies the **primary's** version to
> replicas. If the primary is the corrupt one, you can propagate corruption.
> With BlueStore checksums, Ceph usually knows which copy is good; still,
> understand it before recommending repair in a test report.

## How to TEST this

### 1. OSD failure & recovery (durability)
```bash
# Baseline
ceph -s; rados -p test bench 60 write --no-cleanup

# Inject fault: stop one OSD
systemctl stop ceph-osd@5
# Observe: PGs go degraded -> recovering; after down_out_interval -> backfill
watch -n2 'ceph pg stat; ceph -s | grep -E "degraded|misplaced"'

# Verify: no client IO errors during, cluster returns to active+clean
rados -p test bench 60 rand    # reads still succeed
```
Assertions to automate: cluster reaches `HEALTH_OK`, all PGs `active+clean`,
object count and checksums unchanged, client error count == 0.

### 2. min_size / write availability
Take pool `size=3 min_size=2`. Stop 2 OSDs holding a PG → that PG should refuse
writes (blocks/IO error) but **not** corrupt. Verify writes resume when one OSD
returns. This proves the consistency-over-availability tradeoff.

### 3. Rebalance under load
Add or remove an OSD while running a steady workload. Measure client P99 latency
during backfill, then tune `osd_max_backfills` / recovery priority and show the
latency impact. This is a classic "tune recovery vs client IO" exercise.

### 4. Scrub repair
Corrupt one replica object directly on disk (BlueStore: harder; on a test build
flip a byte), run `deep-scrub`, confirm PG goes `inconsistent`, then `pg repair`
and confirm `active+clean` and correct data. Validates data-integrity pipeline.

### 5. Data integrity end-to-end
Write N objects with known md5, kill/recover nodes, then read all back and
compare hashes. The only acceptable result is zero mismatches.

### Load/bench tools
```bash
rados bench -p test 60 write -b 4M -t 16     # RADOS-level throughput
rbd bench --io-type write --io-size 4K --io-threads 16 --io-total 10G img
fio --ioengine=rbd --pool=rbd --rbdname=img --rw=randwrite --bs=4k --iodepth=32 ...
s3-benchmark / warp                          # RGW/S3 object workloads
cosbench                                      # object storage benchmarking
```

## Common pitfalls
- Confusing **down/out** with **up/in** — the 600s grace before rebalance.
- Setting `min_size=1` "to keep writes flowing" — invites split-brain/data loss.
- Too many or too few PGs → imbalance or peering storms.
- Assuming reads always hit the primary — recent Ceph can serve balanced/replica
  reads; verify config before reasoning about consistency.
- Running `pg repair` reflexively without understanding the authority source.
- Deep scrub schedules colliding with peak load → latency spikes blamed on bugs.
- EC pools with small/partial writes → read-modify-write amplification; don't use
  EC for latency-sensitive block workloads.

## Interview soundbites
- "CRUSH lets clients *compute* placement from the cluster map, so there's no
  central metadata bottleneck — objects map to PGs, PGs map to OSDs via failure-
  domain-aware rules."
- "PGs are the unit of replication, peering, recovery and scrubbing; I read PG
  states (`degraded`, `backfilling`, `inconsistent`, `incomplete`) to diagnose a
  cluster before touching anything."
- "`min_size` encodes Ceph's consistency-over-availability choice: below it, PGs
  go read-only rather than accept writes they can't make durable — I test that
  the cluster correctly *refuses* writes, not just that it accepts them."
- "OSD `down` doesn't immediately rebalance; `mon_osd_down_out_interval` gives a
  grace window, which is exactly why I distinguish transient-reboot tests from
  decommission tests."
- "BlueStore writes data to the raw device and keeps metadata in RocksDB, with
  per-object checksums that make deep-scrub a real bit-rot detector."
- "For recovery testing I always measure client P99 *during* backfill and tune
  `osd_max_backfills`/recovery priority — durability is free, but recovery speed
  vs client latency is the real tradeoff."
