# RocksDB — the embedded LSM storage engine

RocksDB is everywhere in storage systems: it backs Ceph BlueStore metadata,
TiKV, many object-store indexes, and countless internal KV stores. As a tester
you must understand the **LSM-tree** tradeoffs (write/read/space amplification),
how compaction stalls happen, and how to benchmark and crash-test it.

## Why LSM instead of B-tree

B-trees update in place → random writes, write amplification from page updates,
and read-modify-write. LSM-trees turn random writes into **sequential** writes by
buffering in memory and flushing sorted runs, then merging them in the
background. Great for write-heavy and flash-friendly workloads; the cost is read
and space amplification that compaction must control.

## Architecture / write path

```
   PUT(k,v)
      |
      v
  +--------+        +-----------------+
  |  WAL   |  and   |    MemTable     |   (in RAM, sorted, e.g. skiplist)
  | (log)  |        +-----------------+
  +--------+               | when full -> becomes immutable
   (durability)            v
                  +-----------------+
                  | Immutable Mem   | --flush--> L0 SSTable files
                  +-----------------+
                                          |
                                  +-----------------+
   Levels (sorted runs on disk):  | L0 | L1 | L2 |...|   (Ln ~10x size of Ln-1)
                                  +-----------------+
                                       ^ compaction merges & drops overwritten/
                                         deleted keys, keeps levels sorted
```

- **WAL (Write-Ahead Log)**: append-only; gives durability before the memtable
  is flushed. On crash, replayed to rebuild memtable.
- **MemTable**: in-memory sorted buffer. Active one takes writes; when it hits
  `write_buffer_size` it becomes immutable and a new one is created.
- **SSTable (Sorted String Table)**: immutable on-disk sorted file with data
  blocks, index block, bloom filter block.
- **Levels**: L0 holds freshly flushed files (may have overlapping key ranges).
  L1..Ln are non-overlapping within a level and each ~10x bigger than the
  previous.

## Read path

```
Get(k): MemTable -> Immutable MemTable -> L0 files (all, may overlap)
        -> L1 (binary search one file) -> ... -> Ln
   each SSTable: bloom filter check -> index -> data block (via block cache)
```

A read may touch many files → **read amplification**. Bloom filters let RocksDB
skip SSTables that definitely don't contain the key. Block cache holds hot
(uncompressed) data/index/filter blocks.

## The three amplifications (核心权衡)

| Amplification | Definition | Driven by | Reduce it by |
|---------------|------------|-----------|--------------|
| Write (WA) | bytes written to disk / bytes written by app | compaction rewriting data across levels | fewer levels, larger memtables, universal/tiered compaction |
| Read (RA) | disk reads / logical read | files to consult per lookup | bloom filters, fewer L0 files, bigger block cache |
| Space (SA) | disk space / live data size | dead/overwritten keys awaiting compaction | more aggressive compaction (leveled), lower SA |

You cannot minimize all three — this is the **RUM conjecture** in practice.
Leveled compaction → low SA & RA, high WA. Universal/tiered → low WA, high SA/RA.

## Compaction styles

- **Leveled** (default): each level non-overlapping; compaction picks a file in
  Ln and merges into Ln+1. Low space amp, predictable reads, higher write amp.
- **Universal/Tiered**: merges similarly-sized runs; lower write amp but higher
  space amp (can need ~2x space transiently) and worse read amp.
- **FIFO**: drops oldest files when size exceeds limit — for TTL/cache-like data.

## Key options you will tune and test

```ini
# memtable
write_buffer_size = 64MB            # bigger -> fewer flushes, less WA, more RAM/recovery time
max_write_buffer_number = 4         # how many memtables before stalling writes
min_write_buffer_number_to_merge=1

# L0 -> L1 triggers (backpressure!)
level0_file_num_compaction_trigger = 4   # start compaction at 4 L0 files
level0_slowdown_writes_trigger     = 20  # throttle writes
level0_stop_writes_trigger         = 36  # STALL writes (latency cliff)

# level sizing
max_bytes_for_level_base = 256MB
max_bytes_for_level_multiplier = 10
target_file_size_base = 64MB

# parallelism
max_background_jobs = 4             # compaction + flush threads
compaction_style = kCompactionStyleLevel

# read-side
block_cache_size = 8GB
bloom_filter (bits_per_key) = 10   # ~1% false positive
cache_index_and_filter_blocks = true
```

### Column Families (列族)
Independent keyspaces sharing one WAL but with their own memtables/SSTables and
options. Lets you tune hot vs cold data separately (Ceph BlueStore uses several:
e.g., `default`, `omap`, etc.). Atomic writes can span CFs via WriteBatch.

### Block cache, bloom filters, and the read pipeline
- **Block cache**: caches uncompressed data/index/filter blocks in RAM (LRU or
  clock-pro). The single biggest read-latency knob; size it against your hot set.
  `cache_index_and_filter_blocks=true` keeps index/filter blocks in the cache
  budget instead of unbounded RAM — important for many-SSTable databases.
- **Bloom filters**: per-SSTable probabilistic membership; `bits_per_key=10` ≈ 1%
  false positive. They let point lookups skip SSTables that cannot contain the
  key, turning O(levels) reads into ~O(1) for misses. Prefix bloom filters help
  range/seek workloads.
- **OS page cache vs block cache**: with buffered IO you get double caching; many
  deployments use `use_direct_reads=true` to avoid double-caching and make block
  cache behavior predictable (mirrors how BlueStore wants control).

### WriteBatch and atomicity
A `WriteBatch` groups multiple puts/deletes (across column families) into a
single atomic, single-WAL-append operation — all or nothing on crash. This is how
storage engines update an object plus its metadata index consistently.

### Snapshots & checkpoints
- **Snapshot**: in-memory consistent read view at a sequence number; reads ignore
  newer writes; prevents compaction from dropping keys still visible to it.
- **Checkpoint**: point-in-time physical copy of the DB (hard links) for backup.

## Stalls and write backpressure (the #1 perf bug to test)

When ingest outruns compaction, L0 files pile up:

```
writes -> memtables fill -> flush to L0 -> L0 count rises
  at level0_slowdown_writes_trigger  -> writes throttled (latency rises)
  at level0_stop_writes_trigger      -> writes STOP until compaction catches up
also: pending_compaction_bytes too high, or too many memtables -> stall
```

Symptom: P99 write latency suddenly spikes to seconds; throughput collapses
periodically (sawtooth). This is a *configuration/capacity* problem masquerading
as a bug — know how to prove it.

## How to TEST this

### db_bench — the canonical tool
```bash
# Fill, then random read/write mix; report ops/s and latency percentiles
db_bench --benchmarks=fillrandom,readrandom,readwhilewriting \
  --num=50000000 --value_size=1024 --key_size=16 \
  --write_buffer_size=67108864 \
  --max_background_jobs=4 \
  --statistics --histogram --stats_interval_seconds=5 \
  --db=/data/rocksdb_test

# Common benchmark names:
#   fillseq, fillrandom, overwrite, readrandom, readseq,
#   readwhilewriting, seekrandom, updaterandom
```

### Measure amplification
```bash
# Write amp: compare bytes written to device vs bytes ingested
# RocksDB statistics give: COMPACT_WRITE_BYTES, FLUSH_WRITE_BYTES
# WA = (compaction_write + flush_write) / user_write
# Use LOG / "rocksdb.stats" or the statistics dump:
db_bench ... --statistics 2>&1 | grep -E "rocksdb.bytes.written|compact"
# Space amp: sst_files_size / estimate-live-data-size (from sst_dump or properties)
```

Useful properties (via API or `ldb`):
- `rocksdb.estimate-live-data-size`
- `rocksdb.total-sst-files-size`
- `rocksdb.num-files-at-levelN`
- `rocksdb.compaction-pending`, `rocksdb.estimate-pending-compaction-bytes`
- `rocksdb.actual-delayed-write-rate` (>0 means throttling/stall!)

### Reproduce a compaction stall
Set `level0_stop_writes_trigger` low (e.g. 8) and `max_background_jobs=1`, then
hammer `fillrandom`. Watch write latency cliff and `actual-delayed-write-rate`.
Then raise background jobs / triggers and show the stall disappears — that's a
clean before/after test report.

### Crash recovery / durability test
```bash
# 1. Write with WAL enabled, record last acknowledged key
# 2. kill -9 the process (simulate power loss) mid-write
# 3. Reopen DB -> WAL replay should recover all ACKed writes
# 4. Assert: every write that returned OK is readable; no corruption
sst_dump --file=/data/rocksdb_test --command=verify   # verify SSTable integrity
ldb --db=/data/rocksdb_test scan --hex | wc -l         # consistency check
```
Test both `sync=true` (fsync per write, durable but slow) and `sync=false`
(WAL buffered, last few writes may be lost on power loss) — clarify the
guarantee being claimed.

### Inspect / debug tools
```bash
ldb --db=/path get/put/scan/dump_wal      # admin/inspect
sst_dump --file=foo.sst --show_properties # per-SSTable stats
# Parse LOG for "Compaction start/end", "Stalling writes", "Flush"
```

### Workload-shape checklist before you trust a number
- Key distribution: uniform vs Zipfian (hot keys) — changes cache hit rate.
- Read/write ratio and whether reads hit existing keys or miss.
- Value size distribution (small KV vs large blobs change WA and block use).
- Working set vs block cache + RAM (cold vs warm).
- Sync semantics and whether WAL is enabled.
- Compaction style and level config matching production.
Report all of these alongside ops/sec and latency, or the result is not
reproducible or comparable.

## Common pitfalls
- Benchmarking with the OS page cache hot → numbers don't reflect cold reads.
  Use `--cache_size`, direct IO, and warm/cold variants.
- `fillseq` looks amazing (sequential) but hides the random-write amplification
  you actually care about — test `fillrandom`/`overwrite`.
- Ignoring `sync` semantics → false durability claims.
- Tiny `write_buffer_size` → flush storms → L0 pileup → stalls.
- Forgetting deletes are **tombstones**: range-delete heavy workloads can blow up
  read amp and space until compaction removes them.
- Block cache shared across CFs hides per-CF behavior.
- Comparing WA across compaction styles without saying which → meaningless.
- Not accounting for compression (Snappy/Zstd) when reasoning about space amp and
  CPU cost — compression trades CPU for less IO and smaller SSTables.
- Forgetting that a single shared WAL means a slow WAL device stalls all column
  families at once.

## Interview soundbites
- "LSM trades in-place updates for sequential writes; the whole game is balancing
  write/read/space amplification with compaction — leveled gives low space amp at
  the cost of write amp, tiered does the opposite."
- "Write stalls aren't usually a bug: L0 hits `slowdown`/`stop` triggers or
  pending-compaction-bytes blows up, so I watch `actual-delayed-write-rate` to
  prove ingest is outrunning compaction."
- "Bloom filters and the block cache are what keep LSM reads sane — without them
  every Get could scan many SSTables across levels."
- "For durability tests I separate `sync=true` from `sync=false`: kill -9
  mid-write and assert every acknowledged write survives WAL replay, with no
  SSTable corruption."
- "In Ceph BlueStore, RocksDB holds the object metadata, so RocksDB tuning
  (WAL/DB on NVMe, column families) directly shapes OSD metadata performance."
- "I benchmark with `db_bench` using `fillrandom`/`readwhilewriting`, not
  `fillseq`, and I report amplification numbers from RocksDB statistics, not just
  ops/sec."
