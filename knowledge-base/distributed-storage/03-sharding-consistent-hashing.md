# 03 - Sharding and Consistent Hashing

> Goal: understand how data is partitioned across nodes, why consistent hashing +
> virtual nodes win, how rebalancing works on scale-in/out, how hotspots/skew
> arise, how requests get routed, and how to test all of it.

## 1. Why partition (sharding)

One node can't hold or serve all the data. **Sharding (分片)** splits the keyspace
across many nodes so capacity and throughput scale horizontally. The core
challenge: map each key to a node such that (a) load is balanced, (b) lookups are
cheap, and (c) adding/removing nodes moves as little data as possible.

## 2. Partitioning strategies

| Strategy | How | Pros | Cons |
|----------|-----|------|------|
| **Range** | Keys split into contiguous ranges (a-f -> N1, g-m -> N2) | Efficient range scans; ordered | Hotspots on sequential keys (e.g. timestamps); manual/auto split needed |
| **Hash** | node = hash(key) mod N | Even spread, no range hotspot | **mod N reshards almost everything when N changes**; no range scans |
| **Consistent hashing** | Hash keys AND nodes onto a ring | Minimal data movement on scale; even with vnodes | More complex; range scans lost |
| **Directory/lookup** | A metadata service maps key -> shard | Flexible placement | Lookup hop; metadata service is a dependency |

The fatal flaw of `hash(key) mod N`: change N (add/remove a node) and almost
every key remaps -> a near-total reshuffle. Consistent hashing fixes this.

## 3. Consistent hashing

Map both **keys** and **nodes** onto the same circular hash space (the **ring**,
e.g. 0 .. 2^32-1). A key is owned by the **first node clockwise** from the key's
hash.

```
        0 / 2^32
          ┌───── N_A
   key3 ● │
          │        ● key1  -> goes clockwise to N_B
     N_C ─┤
          │  N_B ──┘
   key2 ● │
          └─────
  key -> first node clockwise. Adding/removing a node only affects keys
  between it and its predecessor -> ~1/N of keys move, not all of them.
```

Adding a node N_D: it takes over only the arc between its predecessor and itself
- roughly K/N keys move from one neighbor. Removing a node: its keys go to the
next node clockwise. **Only ~1/N of data moves**, vs nearly all with mod N.

### Problem: uneven distribution with few nodes

With only a handful of nodes randomly placed, arc sizes vary widely -> imbalance.
And when a node leaves, **all** its load dumps on one neighbor.

### Solution: virtual nodes (虚拟节点 / vnodes)

Each physical node is placed at **many** points on the ring (e.g. 100-256
tokens). Now:
- Load is statistically even (each physical node owns many small arcs scattered
  around the ring).
- When a node leaves, its many arcs spread across **many** remaining nodes (no
  single hot successor).
- Heterogeneous capacity: give bigger nodes more vnodes.

```
physical N_A -> vnodes a1, a2, ... a128 scattered on ring
physical N_B -> vnodes b1, b2, ... b128 scattered on ring
remove N_A -> a1..a128's keys spread to whatever vnode is next clockwise (mixed)
```

This is what Dynamo, Cassandra, Ceph (CRUSH is a related but richer placement),
and many others use.

## 4. Rebalancing on scale in/out

- **Scale out (add node):** new node (its vnodes) claims arcs from existing nodes;
  the data in those arcs is **migrated** to it. Goal: move only the minimal
  ~1/N_new fraction, in the background, throttled to protect foreground IO.
- **Scale in (remove node):** its arcs reassign to successors; data migrates off
  before (graceful) or is reconstructed from replicas/EC (failure).
- **Migration must be correct under concurrent writes:** during move, writes to a
  migrating key must land consistently (dual-write, hand-off barrier, or
  versioned cut-over). This is a prime bug area.

Note: with **replication**, the ring determines the **N successor** nodes that
hold replicas of a key (walk clockwise, skipping same-failure-domain vnodes).
Rebalancing must preserve replica placement and failure-domain spread.

## 5. Hotspots and skew

Even with good hashing, **access** can be skewed (a few hot keys), which hashing
alone can't fix (it balances *keys*, not *request rate*):

- **Key skew:** one celebrity key / one hot KVCache prefix gets most requests.
  Mitigations: replicate hot keys to more nodes; split a hot key; client-side
  caching; request coalescing.
- **Range hotspot:** sequential keys (timestamps, auto-increment IDs) all land in
  one range shard. Mitigation: salt/hash the prefix, or use hash partitioning.
- **Relevance to KVCache (file 01):** shared prefixes are intensely hot. In a
  shared-everything store this is less about partition ownership and more about
  per-node load balance and replication of hot blocks - but the test for hotspot
  detection and mitigation is the same idea.

## 6. Request routing

How a client finds the node for a key:

- **Client-side (smart client):** client knows the ring/topology and routes
  directly (one hop). Fast; needs topology distribution (gossip or a config
  service).
- **Proxy/coordinator:** any node can receive a request and forward it (Cassandra
  coordinator, Redis Cluster MOVED redirects). Simple client, extra hop.
- **Lookup service:** a metadata/placement service resolves key -> node.
- Topology changes (rebalance) must propagate so routing doesn't send to a node
  that no longer owns the key (stale-routing handling: redirect or forward).

## 7. Worked example: ring math and movement

Cluster: 4 physical nodes, 256 vnodes each = 1024 tokens on a 2^32 ring,
~100M keys uniformly hashed.

```
Before:  4 nodes  -> each owns ~25% -> ~25M keys/node
Add 1:   5 nodes  -> each should own ~20%
   data moved = the new node's ~20% share = ~20M keys
   = ~1/N_new of total, pulled fractionally from ALL 4 old nodes
     (because the new node's 256 vnodes scatter around the ring)
Remove 1: its ~20% spreads back across the remaining 4 (~5M each)
```

Contrast with `hash mod N`: going 4 -> 5 changes the divisor, so ~80% of keys
remap. The single measurement "fraction of keys that move on a scale event"
(~1/N vs ~all) is the definitive test that consistent hashing is real.

vnode count tradeoff: more vnodes = smoother balance and finer movement, but more
routing metadata and more migration tasks. Typical 64-256 per node; test the
balance variance at your chosen count.

## 8. Placement beyond the ring (CRUSH note)

Ceph's CRUSH is a richer placement function: it maps an object to OSDs via a
hierarchy (root -> rack -> host -> osd) with weights and failure-domain rules,
deterministically and without a central lookup. It solves the same problems as
consistent hashing (minimal movement, balance, failure-domain spread) but lets
you express topology-aware rules ("3 replicas across 3 racks"). When testing such
systems, the placement function's output is itself something to verify:
deterministic, balanced, domain-compliant, and minimally disruptive on map
changes.

## How to TEST this

- **Distribution / balance:** insert millions of keys; measure per-node (and
  per-vnode) key count and bytes; assert imbalance within a tight bound (e.g.
  +/- few %). Test with realistic key distributions, not just uniform.
- **Rebalance correctness:** add/remove nodes under live read+write load; assert
  no key is lost or duplicated, every key still resolves to the right owner, and
  reads return latest values throughout the move.
- **Data movement volume:** measure bytes actually migrated when adding/removing
  one node; assert it's ~1/N (consistent hashing working), not ~all (proving it's
  not mod-N behavior). Compare vnode counts' effect on smoothness.
- **Rebalance impact:** measure foreground latency during migration; assert
  throttling keeps p99 within SLO; measure total rebalance time.
- **Hotspot detection & mitigation:** drive Zipfian access; identify hot keys/
  nodes; verify the system's mitigation (hot-key replication/splitting) actually
  rebalances request rate, not just key count.
- **Stale routing:** trigger a topology change and immediately route with an old
  map; assert correct redirect/forward (no wrong-node read, no data loss).
- **Failure-domain spread:** assert replicas/vnodes for a key never co-locate in
  one failure domain even after rebalancing.
- **What breaks:** mod-N reshuffle storms; single hot successor when a node dies
  (too few vnodes); lost/duplicated keys during concurrent migration; hot key
  melting one node; stale routing reading the wrong node; rebalance starving
  foreground IO.
- **Metrics/SLOs:** per-node load imbalance %, data moved per scale event (~1/N),
  rebalance duration and foreground p99 impact, hot-key request balance after
  mitigation, zero lost/duplicated keys.

## 9. Migration correctness protocol (the bug-prone part)

Moving a shard/vnode while it serves live traffic needs a safe cut-over:

```
phase 1 SNAPSHOT : copy the shard's data to the new owner (background)
phase 2 CATCH-UP : stream the writes that happened during snapshot (delta)
phase 3 BARRIER  : briefly stop accepting writes for the key range (or dual-write)
phase 4 CUTOVER  : flip routing to the new owner; old owner becomes read-only/drops
phase 5 VERIFY   : checksum old vs new; only then reclaim old copy
```

Failure windows to test explicitly:
- crash during snapshot -> restart resumes/restarts cleanly, no partial owner.
- write during catch-up -> lands on both or is replayed; never lost.
- crash at cutover -> exactly one owner ends up authoritative (no two owners, no
  zero owners); routing converges.
- client using a stale map mid-cutover -> gets redirect/forward, not a silent
  wrong-node write.

## 10. Quick self-check questions

- "Why not hash mod N?" -> resharding storm; ~all keys move on N change.
- "Why vnodes?" -> balance + spread a dead node's load across many survivors.
- "Hashing balanced my keys but one node is hot - why?" -> request skew (hot key),
  not key skew; hashing can't fix access rate.
- "How much data moves when I add the 5th of 4 nodes?" -> ~1/5 (~20%), from all
  existing nodes, not ~all.

## Interview soundbites

- "hash(key) mod N is fatal at scale because changing N remaps almost every key;
  consistent hashing places keys and nodes on a ring so adding/removing a node
  moves only about 1/N of the data."
- "Virtual nodes fix two problems: they smooth load across many small arcs and
  they spread a dead node's load across many survivors instead of dumping it on
  one neighbor."
- "Hashing balances keys, not request rate - hot keys (like shared KVCache
  prefixes) still melt a node, so I test Zipfian access and verify hot-key
  replication/splitting actually rebalances load."
- "The hard correctness case is migration under concurrent writes - I assert no
  lost or duplicated keys and latest-value reads throughout the move, plus correct
  redirects on stale routing."
- "I prove consistent hashing by measuring that a scale event moves ~1/N of bytes,
  not nearly all - that single measurement distinguishes it from mod-N."
- "Rebalancing must be background-throttled; I assert foreground p99 stays within
  SLO during migration and that replica placement keeps failure-domain spread."
