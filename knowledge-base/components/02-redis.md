# Redis — in-memory KV, caching, and the L2 KVCache angle

Redis is the canonical in-memory data store: extremely low latency, rich data
structures, optional persistence, and several HA topologies. In AI-Infra it
shows up as a **metadata cache** and as an **L2 KVCache backing store** (offload
of transformer KV tensors / embeddings beyond GPU/host memory). A tester must
know its consistency/persistence guarantees and how it fails over.

## Single-threaded core (the defining fact)

The command-execution path is **single-threaded** (one command at a time, no
locks needed for data structures). Since Redis 6, **IO threads** parallelize
socket read/write and since 7.x there are background threads for things like
lazy-free, but the *data operations* are still serialized.

Implications:
- Each command is atomic; no data races inside a structure.
- A single slow command (`KEYS *`, big `SORT`, large `SUNIONSTORE`) blocks
  *everyone* → tail-latency killer.
- One core bounds throughput per instance → scale by sharding (Cluster) or
  read replicas.

```
   clients --> [event loop: epoll] --> single command executor --> in-memory data
                       |                          |
                  IO threads (6+)            background threads (lazyfree, fsync)
```

## Data structures and when they bite

| Type | Use | Test/perf concern |
|------|-----|-------------------|
| String | cache values, counters, KVCache blobs | large values block; check `maxmemory` |
| Hash | objects/fields | ziplist→hashtable encoding transitions |
| List | queues | big LRANGE is O(N) |
| Set / ZSet | membership, ranking, leaderboards | ZADD/ZRANGEBYSCORE cost |
| Stream | append log / pub-sub w/ persistence | consumer groups, trimming |
| Bitmap/HLL | counters, cardinality | memory vs accuracy |

Encodings (listpack/ziplist vs hashtable/skiplist) change memory & latency; test
near the conversion thresholds (`hash-max-listpack-entries`, etc.).

## Persistence: RDB vs AOF

| | RDB (snapshot) | AOF (append-only file) |
|---|---|---|
| What | periodic point-in-time fork+dump | log of write commands |
| Durability | lose data since last snapshot | up to last fsync (see policy) |
| Restart speed | fast (compact binary) | slower (replay log) |
| File size | small | larger; needs rewrite/compaction |
| fork cost | CoW fork → memory spike, latency blip | rewrite also forks |

AOF fsync policy (`appendfsync`):
- `always` — fsync every write: safest, slowest.
- `everysec` — fsync ~1/sec: default; lose ≤1s on crash.
- `no` — let OS flush: fastest, least durable.

Modern Redis can combine both (RDB preamble + AOF tail) for fast load + good
durability. **Key point for testers**: Redis is *not* a durable database by
default — replication is async and persistence is best-effort. Don't assume a
write that returned OK survives a power loss unless `appendfsync always`.

```bash
# inspect/trigger
redis-cli config get save appendonly appendfsync
redis-cli bgsave            # background RDB
redis-cli bgrewriteaof      # compact AOF
redis-cli info persistence  # rdb_last_save_time, aof_last_bgrewrite_status, loading
```

## Eviction & memory pressure (caching semantics)

When `maxmemory` is reached, the eviction policy decides what to drop:

| Policy | Behavior |
|--------|----------|
| `noeviction` | reject writes with error (default) |
| `allkeys-lru` | evict least-recently-used across all keys |
| `allkeys-lfu` | evict least-frequently-used (better for skewed access) |
| `volatile-lru/lfu/ttl/random` | only among keys with a TTL set |
| `allkeys-random` | random victim |

Redis uses **approximate** LRU/LFU (samples N keys, not a global order) —
`maxmemory-samples` trades accuracy vs CPU. LFU uses a probabilistic counter
with decay; good for cache hit-rate under hotspots (relevant for KVCache reuse).

```bash
redis-cli config set maxmemory 4gb
redis-cli config set maxmemory-policy allkeys-lfu
redis-cli info memory       # used_memory, maxmemory, evicted_keys, mem_fragmentation_ratio
```

## Replication & HA topologies

### Async replication
- Primary streams a replication stream to replicas; **asynchronous** → a primary
  can ACK a client then crash before the replica sees the write → data loss
  window. `WAIT n timeout` asks for N replica acks (semi-sync-ish) but isn't full
  synchronous durability.

### Sentinel (主从 + 自动故障转移)
- Separate Sentinel processes monitor a primary + replicas, reach quorum on
  "primary is down" (`+odown`), elect & promote a replica, reconfigure others,
  and tell clients the new primary. Topology stays single-primary.

```
 [Sentinel x3] -- monitor --> [Primary] --async repl--> [Replica][Replica]
       \__ quorum agrees primary down -> promote a replica -> clients updated
```

### Redis Cluster (sharding)
- **16384 hash slots**; each key maps via `CRC16(key) mod 16384`; slots are
  distributed across primaries, each with replicas. No central proxy — clients
  are slot-aware and follow `MOVED`/`ASK` redirects.
- Multi-key ops must share a slot → use **hash tags** `{user1}:profile`.
- Failover: replicas of a failed primary election promote one; needs majority of
  primaries reachable to keep serving.

```
slot 0..5460   -> Primary A (+replica A')
slot 5461..10922 -> Primary B (+replica B')
slot 10923..16383 -> Primary C (+replica C')
key -> CRC16 mod 16384 -> slot -> owning primary
```

## Latency sources (what to hunt)
- Slow O(N) commands blocking the single thread (`KEYS`, `SMEMBERS` huge set).
- Fork pauses during RDB/AOF rewrite (large dataset, no THP tuning).
- `appendfsync always` disk latency on the write path.
- Network RTT / Nagle; lack of pipelining.
- Memory fragmentation / swap (NEVER let Redis swap).
- Expired-key sweep and big-key deletion (use `UNLINK`/lazyfree).

```bash
redis-cli --latency           # baseline
redis-cli --latency-history
redis-cli --intrinsic-latency 100   # measure OS/scheduler jitter
redis-cli slowlog get 10
redis-cli --bigkeys           # find oversized keys
```

## Redis as an L2 KVCache backing store (the JD angle)

In LLM inference, attention **KV cache** lives in GPU HBM (L1). To raise reuse
and serve longer contexts, systems offload colder KV blocks to host RAM and then
to a remote KV store (L2) — Redis (or a Redis-protocol store) is a common choice.

Tester concerns specific to this:
- **Throughput of large values** (KV blocks are big) — test pipelining + IO
  threads, value-size sweeps, network (often RDMA/100GbE).
- **Eviction correctness** under LFU — does hot-context reuse actually stay
  resident? Measure hit rate vs working-set size.
- **Latency tail** — P99/P999 matter for token latency; one blocked command hurts.
- **Consistency** — cache miss must fall back correctly; no stale/torn blocks.

## Pipelining and the round-trip problem

Without pipelining each command pays a network round-trip (RTT). Pipelining sends
many commands before reading replies, amortizing RTT and dramatically raising
throughput on the same single thread.

```
no pipeline:  SET -> wait RTT -> reply -> SET -> wait RTT ...   (RTT-bound)
pipeline:     SET SET SET ... -> read all replies               (throughput-bound)
```

- Transactions (`MULTI`/`EXEC`) batch + isolate commands; `WATCH` adds optimistic
  CAS. Lua scripts (`EVAL`) run atomically server-side.
- Pitfall: huge pipelines grow the server output buffer and can spike memory and
  block other clients — size batches sensibly.

## How to TEST this

### Throughput / latency benchmarking
```bash
# Built-in
redis-benchmark -h HOST -p 6379 -n 1000000 -c 50 -t set,get -d 1024 -P 16
#   -P pipelining, -d value size, -c clients, -t tests

# memtier_benchmark (more realistic: ratios, key patterns, TLS, cluster)
memtier_benchmark -s HOST -p 6379 --ratio=1:4 --data-size=4096 \
  --key-pattern=R:R -c 50 -t 4 --pipeline=16 --hide-histogram
```

### Persistence correctness
1. Write known dataset, `BGSAVE` / ensure AOF fsynced.
2. `kill -9` redis, restart, compare key count + sampled values.
3. Repeat with `appendfsync everysec` vs `always` and quantify the loss window
   (kill mid-write, measure how many ACKed writes are gone).

### Failover testing — Sentinel
```bash
# Kill primary, time the promotion
redis-cli -p 26379 sentinel masters
kill -9 <primary_pid>
# measure: time to +odown -> +switch-master; client downtime; any lost writes
redis-cli -p 26379 sentinel get-master-addr-by-name mymaster
```
Assertions: clients reconnect to new primary within SLA; writes after failover
land; quantify the async-replication data-loss window.

### Failover testing — Cluster
```bash
redis-cli --cluster check HOST:7000
redis-cli --cluster info HOST:7000
# fail a primary, confirm replica promotes, slots stay covered (no CLUSTERDOWN)
redis-cli -c -p 7000 cluster nodes | grep master
# resharding under load:
redis-cli --cluster reshard HOST:7000   # move slots, verify no data loss / MOVED handled
```

### Eviction under memory pressure
Set small `maxmemory` + `allkeys-lfu`, drive a Zipfian workload, then measure
`evicted_keys`, hit rate, and that hot keys survive. Validates cache policy.

### Big-key / blocked-event-loop detection
Create a few multi-million-element keys and a giant value, then run a latency
probe in parallel; observe how `DEL` of a big key (vs `UNLINK`) or `KEYS *`
stalls all clients. Validates that operational guardrails (lazyfree, `SCAN`
instead of `KEYS`) are in place.

### Split-brain / partition
Partition primary from majority of Sentinels/Cluster nodes; verify minority side
stops accepting writes (or is demoted) and that converging doesn't lose
committed-to-majority data — surface the async loss window explicitly.

## Common pitfalls
- Treating Redis as durable: async replication + best-effort fsync = real loss
  window. State the guarantee in every test report.
- `redis-benchmark` without `-P` (pipelining) under-measures throughput; with too
  much pipelining over-measures vs real client behavior.
- Benchmarking localhost (no network) then claiming production numbers.
- `KEYS *` in tests/scripts → blocks the server; use `SCAN`.
- Ignoring fork latency on big datasets; not disabling/ tuning Transparent Huge
  Pages causes latency spikes.
- Cluster multi-key ops failing because keys aren't in the same hash slot.
- `noeviction` default surprises: writes start erroring at `maxmemory`.

## Interview soundbites
- "Redis executes commands single-threaded, so correctness is easy but one slow
  O(N) command blocks everyone — tail latency is usually a blocked-event-loop
  story, which I find via `slowlog` and `--latency`."
- "By default Redis is a cache, not a database: replication is async and fsync is
  best-effort, so I always quantify the data-loss window with a kill-mid-write
  test under `everysec` vs `always`."
- "Sentinel keeps a single-primary topology with automatic failover; Cluster
  shards across 16384 hash slots with client-side `MOVED`/`ASK` redirection — I
  test both for promotion time and slot coverage."
- "Eviction is approximate LRU/LFU over sampled keys; for cache-hit-rate work I
  prefer LFU and validate that hot keys survive under a Zipfian load."
- "As an L2 KVCache store the concerns shift to large-value throughput,
  pipelining, and P999 — because a single blocked command shows up directly in
  token latency."
- "I benchmark with memtier for realistic read/write ratios and key patterns,
  not just `redis-benchmark` on localhost."
