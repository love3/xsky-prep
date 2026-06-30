# 00 - Replication and Erasure Coding

> Goal: understand the two ways distributed storage achieves durability and
> availability - full replication and erasure coding - the quorum math, the
> read/write paths, the durability-vs-cost tradeoff, rebuild, and how to test all
> of it.

## 1. Why redundancy

Disks, nodes, racks, and networks fail. To not lose data and to stay available,
storage keeps **redundant copies** so any single (or k-th) failure is survivable.
Two families:

- **Replication (多副本):** store N identical full copies.
- **Erasure coding (纠删码, EC):** split data into k chunks, compute m parity
  chunks; any k of the k+m chunks reconstruct the data.

## 2. Replication

```
object X  ──►  replica on node A
          ──►  replica on node B
          ──►  replica on node C      (3-replica, "3x")
```

- **Storage overhead:** N copies = N times the raw bytes (3x replication = 200%
  overhead). Expensive on capacity.
- **Durability:** survives N-1 simultaneous copy losses.
- **Read:** can read from any replica (or nearest/least-loaded) -> great read
  scalability and low latency.
- **Write:** must update all (or a write quorum of) replicas -> write cost grows
  with N.
- **Recovery/rebuild:** copy a surviving replica to a new node - simple, fast,
  cheap on CPU, but moves a full copy's worth of data.

Best for: hot data, small objects, latency-sensitive reads, metadata. KVCache
hot blocks and Mooncake Store's "configurable replicas" use replication for
availability of hot KV.

## 3. Erasure coding

`EC(k, m)`: data split into k data chunks + m parity chunks = k+m total, spread
across k+m failure domains. Any k chunks reconstruct.

```
data ──split──► [d1][d2][d3][d4]  +  encode ──► [p1][p2]    (EC 4+2)
                 \___________________ k+m=6 chunks, spread over 6 nodes ___/
   survive any 2 chunk losses; reconstruct from any 4
```

- **Storage overhead:** (k+m)/k. EC(4,2) = 1.5x (50% overhead) vs 3x replication
  for similar fault tolerance (2 failures). Much cheaper on capacity.
- **Durability:** survives m simultaneous chunk losses.
- **Read:** if all k data chunks present -> direct read (no decode). On a missing
  chunk -> **degraded read**: fetch k chunks and decode (CPU + extra network).
- **Write:** must compute parity (encode) and write k+m chunks -> higher write
  latency/CPU; **partial updates are expensive** (read-modify-write of a stripe),
  so EC favors large, immutable, write-once objects.
- **Rebuild:** to reconstruct one lost chunk, read k chunks and decode -> high
  network + CPU amplification (read k to rebuild 1). Rebuild is the EC pain point.

Best for: warm/cold data, large objects, capacity efficiency (object stores,
backup, archive). KVCache's cold L3 tier / DFS backing layer often uses EC.

## 4. Replication vs EC - the tradeoff table

| Dimension | 3x Replication | EC(4,2) |
|-----------|----------------|---------|
| Storage overhead | 200% | 50% |
| Fault tolerance | 2 losses | 2 losses |
| Read (healthy) | cheapest (1 copy) | read k chunks, no decode |
| Read (degraded) | other replica, cheap | decode: read k + CPU |
| Write cost | N writes, no compute | encode + k+m writes |
| Small/partial update | cheap | expensive (stripe RMW) |
| Rebuild cost | copy 1 full replica | read k, decode (amplified) |
| Best for | hot, small, latency | cold, large, capacity |

Rule of thumb: replication for hot/small/latency-sensitive; EC for cold/large/
capacity-sensitive. Many systems tier: replicate hot, EC cold (and migrate).

## 5. Quorum: R / W / N

A quorum system tunes consistency/availability via three numbers:

- **N** = number of replicas
- **W** = replicas that must ack a **write** before it's considered successful
- **R** = replicas that must respond to a **read**

**Strong consistency (read-your-writes) condition: R + W > N.** This guarantees
the read set and write set overlap in at least one replica that has the latest
value.

```
N=3:
  W=3, R=1  -> write-all/read-one: fast reads, slow/fragile writes (any node down blocks write)
  W=1, R=3  -> fast writes, slow reads
  W=2, R=2  -> balanced; R+W=4 > 3 -> strong; tolerates 1 node down for both
  W=1, R=1  -> R+W=2 <= 3 -> eventual consistency, may read stale
```

Also `W > N/2` ensures two writes can't both succeed on disjoint majorities
(prevents conflicting committed writes). Most strongly-consistent systems use
majority quorums (W = R = floor(N/2)+1).

Worked: N=5, W=3, R=3 -> R+W=6 > 5 strong, tolerates 2 failures for both reads
and writes. N=5, W=3, R=1 -> R+W=4 <= 5, fast reads but may be stale.

## 6. Write and read paths (replicated, with a coordinator)

```
WRITE (W=2, N=3):
  client ─► coordinator ─► replica A (ack) ┐
                         ─► replica B (ack) ┼─► 2 acks >= W ─► success to client
                         ─► replica C (...) ┘ (C catches up async)

READ (R=2, N=3):
  client ─► coordinator ─► read A (v5), read B (v5) ─► return newest (v5)
            (version/timestamp or vector clock decides "newest";
             read-repair updates any stale replica found)
```

Key mechanisms to know:
- **Read repair:** when a read sees divergent replicas, write the newest back to
  the stale ones.
- **Hinted handoff:** if a target replica is down, a temporary node holds the
  write and forwards it when the target returns.
- **Anti-entropy:** background process (e.g. Merkle-tree comparison) reconciles
  replicas.
- **Versioning:** timestamps, version numbers, or vector clocks decide which copy
  is newest / detect conflicts.

## 7. Durability math (intuition)

Durability depends on copies, failure domains, and **rebuild speed** (the
window during which a second failure is fatal). Faster rebuild = higher effective
durability. Spreading chunks/replicas across independent **failure domains**
(disk, node, rack, AZ) is what makes "N failures" mean independent failures, not
correlated ones. A test that kills two replicas in the same rack tests a
different thing than two in different racks.

## 8. Local vs geo / sync vs async replication

| Axis | Synchronous | Asynchronous |
|------|-------------|--------------|
| Ack timing | after replica(s) durable | after primary durable, replicate later |
| Data loss on primary failure | none (within quorum) | possible (un-replicated tail = RPO > 0) |
| Latency | higher (network round trip) | lower |
| Use | intra-DC, strong consistency | cross-region, DR |

Two recovery objectives to quote precisely:
- **RPO (Recovery Point Objective):** how much data you can lose (async -> RPO>0).
- **RTO (Recovery Time Objective):** how long to restore service.

Sync replication gives RPO=0 but costs latency and is partition-sensitive; async
gives low latency but RPO>0. KVCache async persistence to a backing DFS (Mooncake
Store, MeshFusion) is deliberately async - the cache can tolerate losing the most
recent un-persisted blocks (they're recomputable), trading RPO for speed.

## 9. EC stripe layout and partial-write hazard

```
stripe:  [d1|d2|d3|d4|p1|p2]   each cell on a distinct node/domain
update d2 only:
   read old d2 + old parity -> recompute p1,p2 -> write d2,p1,p2  (read-modify-write)
   if crash mid-update -> "RAID write hole": parity inconsistent with data
```

Mitigations: full-stripe writes only (append/immutable workloads like KVCache),
stripe-level journaling/WAL, or versioned stripes. This is why EC favors
write-once large objects and why partial-update + crash is a must-test path.

## How to TEST this

- **Consistency after writes (quorum):** with R+W>N, write then immediately read
  from a different coordinator/replica set; assert latest value. Then set
  R+W<=N and demonstrate stale reads are possible (negative test confirming the
  model).
- **Write durability:** kill replicas right after a W-quorum ack; restart;
  assert the acked value survives on >= the surviving set; assert un-acked
  writes are atomic (all-or-nothing, no torn object).
- **Replica equality:** after writes + read-repair/anti-entropy, assert all N
  replicas byte-identical (checksum compare).
- **Degraded read (EC):** remove 1..m chunks; assert reads still return correct
  data via decode; measure the latency/CPU penalty of degraded reads.
- **Rebuild time & correctness:** kill a node/disk; measure time to fully rebuild
  its data onto a spare; assert reconstructed data is byte-identical; measure
  rebuild's impact on foreground latency (rebuild throttling). For EC, measure
  the read-k-to-rebuild-1 amplification.
- **Durability under failures:** kill m chunks (EC) or N-1 replicas
  simultaneously; assert no data loss; kill m+1 / N and assert correct
  unavailability (fails safe, not silent corruption).
- **Failure-domain placement:** assert replicas/chunks are placed across distinct
  domains (no two copies on one node/rack); kill a whole domain and verify
  survival.
- **What breaks:** correlated failures within one domain; second failure during
  rebuild window; partial stripe updates corrupting EC parity; read-repair
  storms; rebuild starving foreground IO; version/clock skew picking the wrong
  "newest".
- **Metrics/SLOs:** rebuild time and throughput, degraded-read latency, write/
  read latency vs W/R settings, data-loss events (must be zero within fault
  budget), replica divergence rate.

## Interview soundbites

- "Replication is capacity-expensive (3x = 200% overhead) but cheap to read and
  rebuild; erasure coding is capacity-cheap (EC 4+2 = 50%) but pays CPU/network
  on writes, degraded reads, and especially rebuild - so replicate hot/small, EC
  cold/large."
- "Strong consistency in a quorum system needs R + W > N so the read and write
  sets overlap; W > N/2 also prevents two conflicting writes committing on
  disjoint majorities."
- "EC's rebuild is the pain point: reconstructing one lost chunk reads k chunks
  and decodes - that read amplification is exactly what I stress and time."
- "Acked writes must survive; un-acked writes must be all-or-nothing - I kill
  replicas right after the W-quorum ack to test both."
- "Fault tolerance only counts across independent failure domains, so I test
  killing a whole rack/AZ, not just two disks on one node, and I verify placement
  spreads copies."
- "The second failure during the rebuild window is the real durability risk, so I
  measure rebuild time and treat shrinking it as a durability improvement."
