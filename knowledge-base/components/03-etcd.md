# etcd — Raft-backed, strongly consistent KV

etcd is the strongly-consistent coordination store behind Kubernetes and many
distributed systems. Where Redis is a fast cache, etcd is the **source of truth**
for cluster configuration, membership, and locks. Testers must understand Raft,
MVCC revisions, watches/leases, and the failure modes around **quorum** and
**slow disks**.

## What etcd guarantees

- **Linearizable** reads & writes by default (a write that returns OK is visible
  to all subsequent reads).
- **Sequential consistency** for watches.
- Durability via Raft log + periodic snapshots, fsynced to disk.
- Small data (default ~2-8 GB DB limit) — it is config storage, not bulk storage.

## Raft in one diagram (核心)

```
      +-----------+        AppendEntries (log replication + heartbeat)
      |  LEADER    | ----------------------------------------------+
      +-----------+                                                |
        ^   |  (client writes go to leader)                        v
        |   v                                              +-----------+
   votes|  commit when MAJORITY persisted              -->|  FOLLOWER |
        |                                                  +-----------+
      +-----------+                                        +-----------+
      | FOLLOWER  |  election timeout -> becomes CANDIDATE | FOLLOWER |
      +-----------+                                        +-----------+

 A write is COMMITTED once a MAJORITY (quorum) has it in their log on disk.
```

- One **leader** at a time per term; followers replicate its log.
- A log entry is **committed** when a **majority** persist it → that's why you
  need an **odd** number of members.
- Leader failure → election timeout → candidate requests votes → new leader.

### Quorum math (memorize)

| Members | Quorum (majority) | Failures tolerated |
|---------|-------------------|--------------------|
| 1 | 1 | 0 |
| 3 | 2 | 1 |
| 5 | 3 | 2 |
| 7 | 4 | 3 |

Even numbers give no extra fault tolerance but more election cost — always run
3 or 5. Lose quorum → cluster is **read-only/unavailable for writes** (it chooses
consistency over availability, CP in CAP).

## MVCC and revisions

etcd keeps a **multi-version** key space. Every modification bumps a global,
monotonically increasing **revision**.

- `revision`: cluster-wide logical clock, +1 per write txn.
- `create_revision`, `mod_revision`, `version` (per key).
- You can read a key **at a past revision** (time travel) until it's compacted.
- **Compaction** discards history older than a revision to reclaim space (does
  NOT shrink the file by itself — see `defrag`).

```bash
etcdctl put foo bar          # rev increases
etcdctl get foo -w json      # see create_revision / mod_revision / version
etcdctl get foo --rev=5      # read historical value
etcdctl compaction 100       # drop history before rev 100
etcdctl defrag               # actually reclaim disk space (per-member, blocks that member)
```

## Watch, Lease, Txn — the primitives that make it useful

### Watch
Stream of changes from a given revision — clients react to config changes
without polling. Watches are reliable from the requested revision (until
compacted). Used by Kubernetes controllers/informers.

```bash
etcdctl watch foo                  # live changes
etcdctl watch --rev=10 foo         # replay from revision 10
etcdctl watch --prefix /configs/   # all keys under prefix
```

### Lease (TTL) — ephemeral keys / heartbeats
A key bound to a lease disappears when the lease expires unless the client keeps
it alive. Basis for service registration and **leader election / locks**.

```bash
LID=$(etcdctl lease grant 10 | awk '{print $2}')
etcdctl put /svc/node1 up --lease=$LID
etcdctl lease keep-alive $LID      # heartbeat; stop -> key auto-deleted
```

### Txn (compare-and-swap)
Atomic if/then/else on revisions/values — the building block for distributed
locks and optimistic concurrency.

```bash
etcdctl txn <<'EOF'
mod("lock") = "0"
put lock "held"

put lock-wait "1"
EOF
```

## Linearizable vs serializable reads

| | Linearizable (default) | Serializable |
|---|---|---|
| How | leader confirms it's still leader (quorum read / ReadIndex) before answering | any member answers from local state |
| Sees | latest committed write | possibly stale (follower lag) |
| Cost | extra round-trip / leader involvement | cheap, local |
| Use | correctness-critical reads | high-throughput, staleness OK |

```bash
etcdctl get foo                       # linearizable
etcdctl get foo --consistency=s       # serializable (may be stale)
```

This distinction is a favorite interview question: serializable reads can return
stale data from a lagging follower; linearizable reads pay a round-trip to
guarantee freshness.

## Failure modes (what breaks etcd)

1. **Quorum loss**: lose majority (e.g., 2 of 3 nodes) → no leader can be
   elected → cluster refuses writes; reads may be limited. Recovery: restore a
   member or rebuild from snapshot.
2. **Slow disk = leadership instability** (the classic): Raft must **fsync**
   every log entry before commit. If disk `fsync` latency spikes, the leader
   can't commit/heartbeat in time → followers time out → **leader elections
   churn** → latency spikes and write unavailability. etcd is brutally sensitive
   to disk and network latency.
3. **DB size limit / NOSPACE**: hitting `quota-backend-bytes` (default ~2GB) puts
   the cluster into a read-only **alarm** state until you compact + defrag +
   disarm the alarm.
4. **Network partition**: minority side cannot make progress (CP); majority side
   continues. The old leader on the minority side steps down.

```bash
etcdctl endpoint health            # per-endpoint health
etcdctl endpoint status -w table   # leader, raft index, db size, errors
etcdctl alarm list                 # NOSPACE / CORRUPT alarms
etcdctl member list -w table       # membership
```

Key metrics to watch (Prometheus):
- `etcd_disk_wal_fsync_duration_seconds` (P99 should be < ~10ms)
- `etcd_disk_backend_commit_duration_seconds`
- `etcd_server_leader_changes_seen_total` (rising = instability!)
- `etcd_server_has_leader` (0 = no leader = outage)
- `etcd_network_peer_round_trip_time_seconds`
- `etcd_mvcc_db_total_size_in_bytes`

## etcd vs ZooKeeper vs Redis (when to use what)

| | etcd | ZooKeeper | Redis |
|---|---|---|---|
| Consistency | strong (Raft, linearizable) | strong (ZAB) | eventual (async repl) |
| API | KV + watch + lease + txn (gRPC) | znodes + watches | rich data structures |
| Durability | fsync per Raft entry | fsync per txn | best-effort (RDB/AOF) |
| Use | k8s config, membership, locks | Hadoop/Kafka coordination | cache, fast KV |
| Data size | small (config) | small | up to RAM |

The interview point: choose **etcd/ZooKeeper for correctness-critical small
metadata** (who's the leader, cluster config), **Redis for speed where staleness
is OK**. Never use Redis as the source of truth for membership/locks if you can't
tolerate the async loss window.

## Tunables that change failover behavior

```bash
--heartbeat-interval=100        # ms; leader -> follower heartbeat
--election-timeout=1000         # ms; followers start election after this silence
--snapshot-count=10000          # entries before a snapshot (caps WAL replay time)
--quota-backend-bytes=8589934592   # 8GB DB quota (raise default ~2GB carefully)
--auto-compaction-mode=periodic --auto-compaction-retention=1h
```

Rule of thumb: `election-timeout` should be >> peer RTT (>= 10x heartbeat). On
high-latency or busy links, too-tight timeouts cause spurious elections — a tuning
bug testers must distinguish from real failures.

## How to TEST this

### Leader failover
```bash
# Identify leader
etcdctl endpoint status -w table | grep true
# Kill it
systemctl stop etcd   # on leader node
# Measure: time to new leader (etcd_server_has_leader returns to 1),
#          write unavailability window, leader_changes_seen_total +1
```
Assert: a new leader within election timeout (~1s defaults), writes resume,
no committed data lost.

### Quorum loss / recovery
On a 3-node cluster stop 2 nodes → confirm remaining node **rejects writes**
(no quorum). Restart one → quorum restored, writes resume. Then practice
**disaster recovery from snapshot**:
```bash
etcdctl snapshot save backup.db
etcdctl snapshot status backup.db -w table
# rebuild a new cluster from snapshot:
etcdutl snapshot restore backup.db --data-dir /var/lib/etcd-new ...
```

### Slow-disk injection (the most insightful test)
Use `tc`/`cgroups`/`fio` or a fault tool to inject fsync latency on the leader's
disk and watch leader elections churn and write P99 explode. This demonstrates
why etcd needs dedicated SSDs.
```bash
# e.g., with a device-mapper delay target or chaos tool, add 50ms write latency
# then: watch etcd_server_leader_changes_seen_total climb
```

### Linearizability verification
Run **Jepsen** (or a homegrown linearizability checker) with concurrent
clients + network partitions and verify the history is linearizable. This is the
gold-standard correctness test for a consensus store.

### Performance benchmarking
```bash
# Built-in benchmark tool (from etcd repo)
benchmark put --target-leader --conns=100 --clients=1000 \
  --total=100000 --key-size=64 --val-size=256
benchmark range foo --total=100000 --consistency=l   # linearizable reads
benchmark range foo --total=100000 --consistency=s   # serializable reads (faster)
```
Compare linearizable vs serializable read throughput to quantify the consistency
cost.

### Watch / lease correctness
Register keys with leases, kill the client, verify keys expire after TTL. Start a
watcher at an old revision and confirm it replays all events (until compaction).

## Common pitfalls
- Running etcd on shared/slow disks → election storms blamed on "network."
  Disk fsync latency is usually the culprit.
- Even-numbered clusters (4 nodes) — no extra fault tolerance, just more cost.
- Forgetting `defrag` after compaction → DB never shrinks → NOSPACE alarm.
- Treating etcd as a general data store → it's for small, critical metadata.
- Assuming all reads are fresh — serializable reads can be stale.
- Not setting `quota-backend-bytes` and `auto-compaction` → silent growth to
  read-only.
- Co-locating etcd with noisy neighbors that steal IO/CPU.

## Interview soundbites
- "etcd is CP: a write commits only when a majority persist it to disk, so on
  quorum loss it refuses writes rather than risk inconsistency."
- "The number-one etcd failure I test for is slow-disk-induced election churn —
  Raft fsyncs every entry, so fsync latency directly causes leader changes and
  write stalls; I watch `wal_fsync_duration` and `leader_changes_seen_total`."
- "Reads default to linearizable via a ReadIndex/quorum check; serializable reads
  are local and faster but can be stale — I benchmark both to show the tradeoff."
- "MVCC revisions give time-travel reads and reliable watches, but you must
  compact and defrag or you hit the backend quota and go read-only."
- "Leases plus CAS transactions are how you build leader election and locks on
  etcd — I test that lease keys actually expire when a client dies."
- "For correctness I'd run a linearizability checker (Jepsen-style) under
  partitions, not just functional CRUD tests."
