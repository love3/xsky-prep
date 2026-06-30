# 02 - Consistency Models, CAP, and PACELC

> Goal: precisely distinguish the consistency models, the client-centric
> guarantees (read-your-writes, monotonic reads), the CAP/PACELC tradeoffs, the
> quorum intuition, and how to test consistency (linearizability checkers,
> Jepsen-style, anomalies to hunt).

## 1. The consistency model spectrum

From strongest (most intuitive, most expensive) to weakest (cheapest, most
surprising):

```
 Linearizable  >  Sequential  >  Causal  >  Eventual
 (strict, real-time)            (cause/effect)  (converges eventually)
   stronger / costlier  ───────────────────►  weaker / cheaper / more available
```

### Linearizability (线性一致性) - strongest single-object guarantee
- Every operation appears to take effect **instantaneously at some point between
  its invocation and response**, consistent with **real-time** ordering.
- Once a write completes, **all** subsequent reads (by anyone) see it or a later
  value. There is a single, real-time-respecting global order.
- This is what "strong consistency" usually means. Cost: coordination on every
  op (consensus or strict quorum), higher latency, vulnerable to partitions.

### Sequential consistency
- All clients see operations in the **same total order**, and each client's own
  ops appear in program order - but that order **need not match real time**. A
  write may not be visible to others immediately even after it returns.
- Weaker than linearizable (drops the real-time constraint).

### Causal consistency
- Operations that are **causally related** (one could have influenced another)
  are seen in the same order by everyone; **concurrent** (independent) ops may be
  seen in different orders. Tracked with vector clocks / dependencies.
- Strong enough to avoid "effect before cause" anomalies while staying available
  under partitions.

### Eventual consistency
- If writes stop, all replicas **eventually converge** to the same value. No
  ordering or recency guarantee in the meantime - reads can be stale or go
  "backward". Cheapest, most available (Dynamo-style, DNS, S3 historically).
- Conflict resolution needed: last-writer-wins (timestamps), vector clocks, or
  CRDTs.

## 2. Client-centric (session) guarantees

Often what users actually need, layered on top:

| Guarantee | Meaning | Anomaly it prevents |
|-----------|---------|---------------------|
| **Read-your-writes (读己之写)** | You always see your own latest write | Write a profile, refresh, see old data |
| **Monotonic reads** | Once you've seen value v, you never see older | Refresh and time goes backward |
| **Monotonic writes** | Your writes apply in the order you issued them | Write A then B, replica applies B then A |
| **Writes-follow-reads** | A write after reading v is ordered after v's write | Reply ordered before the message it answers |

These can be provided even on an eventually-consistent store via session stickiness
or versioning, without full linearizability.

## 3. CAP theorem

In the presence of a **network Partition (P)**, a distributed system must choose
between **Consistency (C)** and **Availability (A)**. You cannot have all three
*during a partition*.

```
            Partition happens
                  │
        ┌─────────┴─────────┐
     keep C                keep A
  (refuse/block ops      (serve possibly-stale
   on minority side)      data on both sides)
   = CP system            = AP system
```

- **CP** (e.g. etcd, ZooKeeper, HBase, consensus stores): on partition, the
  minority side stops serving to preserve consistency. Choose when correctness
  > availability (metadata, locks, config).
- **AP** (e.g. Dynamo, Cassandra default, Riak): keep serving on both sides,
  reconcile later. Choose when availability > strict recency (shopping carts,
  caches).
- **CA** is not meaningful for a distributed system that can partition - P is not
  optional on a real network. CAP is about the partition case only.

## 4. PACELC (the more complete model)

CAP only describes behavior during a partition. **PACELC**: *if Partition (P),
choose A or C; Else (E), choose Latency (L) or Consistency (C).*

```
 if (Partition)  ->  Availability  vs  Consistency
 else            ->  Latency       vs  Consistency
```

- A system like Dynamo/Cassandra: **PA/EL** (available under partition, low
  latency otherwise - both favor availability/latency over consistency).
- A system like Spanner: **PC/EC** (consistent always, paying latency).
- This matters because most of the time there's **no** partition, and the real,
  everyday tradeoff is **latency vs consistency** (every quorum/consensus round
  costs latency). A KVCache store leans toward latency (it's a cache); its
  metadata/persistence layer may lean toward consistency.

## 5. Quorum intuition (link to file 00)

- `R + W > N` -> read and write sets overlap -> strong/linearizable-ish reads
  (with care around concurrent writes and read-repair).
- `R + W <= N` -> may read stale -> eventual.
- Tuning R/W slides a single system along the consistency/latency spectrum
  without changing code. Lower W = faster, less durable/consistent; higher R/W =
  slower, stronger.

## 6. Anomalies to hunt (the tester's catalog)

| Anomaly | Symptom | Likely cause |
|---------|---------|--------------|
| **Stale read** | Read returns old value after a completed newer write | R+W<=N; reading non-leader; missing ReadIndex |
| **Lost write / lost update** | Acked write disappears | Bad failover; un-fsynced log; LWW clobber |
| **Dirty read** | Read uncommitted value | Missing isolation |
| **Non-monotonic read** | Value goes backward across reads | Switching replicas without session guarantee |
| **Read-your-write violation** | Don't see own write | No session stickiness/versioning |
| **Causal violation** | Effect visible before cause | No dependency tracking |
| **Phantom / write skew** | Concurrent txns break an invariant | Weak isolation (snapshot vs serializable) |
| **Split-brain divergence** | Two values committed in a partition | Quorum/consensus bug |

## 7. Transaction isolation levels (related but distinct)

Consistency models above concern *replication recency/ordering of single
objects*. **Isolation levels** concern *concurrent multi-object transactions* on
one logical store. Don't conflate them in an interview.

| Isolation | Prevents | Allows (anomaly) |
|-----------|----------|------------------|
| Read uncommitted | nothing | dirty reads |
| Read committed | dirty reads | non-repeatable reads |
| Repeatable read | non-repeatable reads | phantoms |
| Snapshot isolation (SI) | most, reads from a snapshot | **write skew** |
| Serializable | all | (none) - equivalent to some serial order |

MVCC (file 04) underpins snapshot isolation. "Strict serializable" = serializable
+ linearizable real-time order, the strongest combined guarantee (e.g. Spanner).

## 8. Where each fits in a storage product

```
 metadata / config / locks   -> linearizable (consensus, CP)   etcd/ZK-like
 strongly-consistent data    -> quorum R+W>N or Raft per shard  TiKV/Spanner-like
 object/blob bulk data        -> often read-after-write or eventual + versioning
 cache layer (KVCache)        -> latency-first; correctness via "never wrong"
```

A senior tester maps each subsystem to its *claimed* model and tests exactly that
- holding the cache to linearizability would be wrong; holding the lock service
to mere eventual consistency would be a serious miss.

## How to TEST consistency

- **Linearizability checking:** generate concurrent client histories (with real
  timestamps of invoke/return) under fault injection, then check with a
  **linearizability checker** - Jepsen's **Knossos**, **Porcupine**, or
  **elle** (for transactional anomalies). The checker searches for a valid
  serialization consistent with real-time; if none exists, it reports the
  violating operations.
- **Jepsen-style methodology:** (1) define operations + a model (register, set,
  bank, queue), (2) run a randomized concurrent workload, (3) inject **nemeses**
  (partitions, clock skew, pauses, crashes), (4) collect the history, (5) check
  against the model, (6) inspect any counterexample. This is the gold standard
  for distributed consistency testing.
- **Read-your-writes / monotonic reads:** single client writes then reads
  (possibly hitting different replicas/coordinators); assert never stale, never
  backward. Force replica switching to stress it.
- **Quorum verification:** set R+W>N and assert strong reads; set R+W<=N and
  demonstrate (and bound) stale reads - a positive test that the weak mode behaves
  as documented.
- **Partition behavior (CAP):** partition the cluster; for a CP system assert the
  minority refuses/blocks (no stale serve) and the majority stays consistent;
  for an AP system assert both sides serve and **converge** after heal (and how
  conflicts resolve).
- **Convergence (eventual):** after writes + partitions heal, assert all replicas
  reach the same value; measure convergence time.
- **What breaks:** stale reads from non-leaders / missing ReadIndex; lost updates
  under LWW with clock skew; divergence after partition heal; monotonicity
  violations when load-balancing across replicas; "everything passes because the
  test never created concurrency or faults" (the most common test bug).
- **Metrics/SLOs:** zero linearizability violations within the fault budget,
  bounded staleness in weak mode, convergence time after heal, anomaly count = 0
  for the guarantees the product claims.

## 9. A concrete linearizability example

Three clients, one register x, real-time order matters:

```
 time ─────────────────────────────────────────────►
 C1: write(x=1) |────────|           (returns at t2)
 C2:               read(x) |──| -> ?  (entirely after t2)
 C3:               read(x) |──| -> ?  (entirely after t2)
```

Linearizable requires: since C1's write completed at t2 and both reads start
after t2, **both must return 1** (or a newer committed value). If C2 returns 1 but
C3 returns 0 (the old value), that's a **stale read** anomaly - a linearizability
violation. A checker flags it because no single real-time-consistent order
explains it.

Now overlapping ops (concurrency) are where it gets subtle:

```
 C1: write(x=1) |───────────|
 C2:      read(x) |──|            -> may legally return 0 OR 1 (overlaps the write)
```

When the read overlaps the write, either result is linearizable - the operation
"takes effect" at some instant inside its interval. This is exactly why testers
must generate *overlapping* operations and use a checker rather than eyeballing.

## 10. Practical decision guide

| You need... | Pick | Cost you accept |
|-------------|------|-----------------|
| Locks, leader election, config | Linearizable (consensus) | latency, minority unavailable on partition |
| Bank balance / inventory | Serializable txns | coordination, contention |
| User profile read-after-write | Read-your-writes (session) | session stickiness/versioning |
| Shopping cart, like counts | Eventual + CRDT/LWW | temporary divergence |
| KVCache blocks | "never wrong" cache semantics | misses allowed, latency-first |

## Interview soundbites

- "Linearizability adds a real-time constraint - once a write returns, everyone
  sees it or newer; sequential drops real-time; causal only orders cause/effect;
  eventual just promises convergence if writes stop."
- "CAP is only about the partition case - pick C or A during a partition; PACELC
  adds the everyday truth that even without a partition you trade latency vs
  consistency, which is the cost of every quorum round."
- "A KVCache store can lean PA/EL because it's a cache, but its metadata and
  persistence layer usually needs CP - I test them with different consistency
  expectations."
- "R+W>N gives overlap for strong reads; R+W<=N permits staleness - I write both
  a positive strong-mode test and a negative test that bounds staleness in the
  weak mode."
- "The gold standard is Jepsen: randomized concurrent ops plus nemeses
  (partitions, clock skew, crashes), then a linearizability checker like Porcupine
  finds any serialization violation."
- "The most common consistency-test bug is a test that never creates real
  concurrency or faults - it passes and proves nothing; I design for overlapping
  ops under injected partitions."
