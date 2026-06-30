# Workload Modeling

A benchmark is only as useful as how well it resembles reality. This file is about
turning a real (or anticipated) workload — including **LLM serving / KVCache** —
into a parameterized, reproducible test, and mapping XSKY JD scenarios to a matrix.

## 1. The workload parameter set

Every storage workload can be described by these knobs:

| Parameter | Meaning | Typical values |
|-----------|---------|----------------|
| Read/Write ratio | % reads vs writes | 100/0, 70/30, 50/50, 0/100 |
| IO size | request size (block) or object size | 4K, 64K, 1M; objects 1KB–GB |
| IO size distribution | fixed vs mixed | "80% 4K + 20% 1M" |
| Access pattern | sequential vs random | seq, rand, mixed |
| Access distribution | which keys/offsets are touched | uniform, Zipfian, hotspot |
| Hot/cold ratio | working-set skew | 90/10, 80/20 |
| Concurrency / queue depth | in-flight ops | QD 1→256, threads 1→1000s |
| Object/chunk count | namespace size | 1M, 100M, 1B objects |
| Think time | client pause between ops | 0 (stress) → realistic |
| Ramp-up | gradual load increase | 30–300s |
| Duration | steady-state run length | minutes → days (soak) |

## 2. Read/write ratio and IO size

- **Read-heavy** (e.g. 95/5): serving, KVCache reads, content delivery.
- **Write-heavy**: ingest, logging, KVCache population.
- **Mixed**: most real systems. Test the actual ratio, not just 100% read.

**IO size mix** is critical and often modeled wrong:
```
 Real object store: tiny metadata-ish objects + huge media objects
   distribution example:
     70% of objects   < 64 KB     (dominate op count / metadata load)
     25% of objects   64KB–10MB
      5% of objects   > 10 MB      (dominate bytes / bandwidth)
```
A "1MB fixed size" test misses both the small-object metadata pressure and the
large-object bandwidth/multipart behavior.

## 3. Access distribution: uniform vs Zipfian vs hotspot

```
 Uniform: every key equally likely (rare in reality)
   prob |‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾|
        +------------------> key

 Zipfian: a few keys get most accesses (real caches, web, LLM prompts)
   prob |#                  freq(rank) ~ 1 / rank^s
        |##
        |####
        |########__________
        +------------------> key (by popularity rank)
```

- **Zipfian (s≈0.99)** is the realistic model for caches and content access; it
  creates **hotspots** that stress cache-tier eviction, hot-shard load balancing,
  and lock contention on popular keys.
- **Hotspot model:** explicit "X% of accesses hit Y% of keys" (e.g. 90/10).
- **Why testers care:** a uniform test will show a cache tier as useless (no
  locality) and hide hot-key contention. A Zipfian test reveals real cache hit
  ratios and the hot-shard problem.

## 4. Hot/cold data and tiering (KVCache angle)

KVCache tiering (DRAM → NVMe L3 → capacity) lives or dies on locality:
```
 working set:  [ HOT 10% ] -------- [ COLD 90% ]
 DRAM tier:    fits hot                |
 NVMe L3:      catches warm/evicted ---+
 capacity:     cold/overflow
```
- Model the **reuse distance** (how soon a key is touched again) — this determines
  hit ratio per tier.
- Test promotion/demotion: does a key that goes hot get promoted to NVMe? Does cold
  data get demoted without thrashing? Measure **hit ratio per tier** and **P99 on
  hit vs miss**.

## 5. Concurrency, think time, ramp-up

- **Concurrency**: number of clients/threads × queue depth. Drives Little's Law.
- **Think time**: real clients pause; zero think time = pure stress test (max
  throughput) but unrealistic latency. Add think time for SLA-at-load tests.
- **Ramp-up**: avoid a thundering-herd cold start; ramp load, then measure steady
  state. Discard the ramp window from latency stats.

## 6. Massive-object / massive-chunk capacity tests

The JD calls out **massive objects/chunks (海量对象/分片)**. Scale stresses the
**metadata/index** path, not the data path:
```
 1 billion small objects:
   - listing performance (pagination at scale)
   - index memory footprint, lookup latency at high cardinality
   - rebalance/recovery time grows with object count
   - delete/GC throughput, orphan cleanup
```
Test by generating huge object counts (small bodies) and measuring metadata op
latency, list throughput, and how recovery/rebalance time scales with count.

## 7. Abstracting an LLM serving / KVCache workload into parameters

```
 LLM serving reality                ->   storage workload parameters
 -----------------------------------------------------------------------
 prompt reuse (shared prefixes)     ->   Zipfian/hotspot read distribution
 KVCache block size (per layer/seq) ->   IO size (often page-ish, small)
 prefill writes KV, decode reads KV ->   write burst then read-heavy reuse
 many concurrent sequences          ->   high concurrency / queue depth
 sequence length variance           ->   IO size + object count distribution
 cache eviction under memory pressure-> hot/cold ratio + reuse distance
 SLA: TTFT                          ->   P99 read latency target on the tier
 small KV page writes               ->   small random write -> coalescing test
```
So a KVCache simulator (your demo against Redis) should expose: number of
sequences, prefix-reuse skew (Zipf s), block size, read/write phase mix,
concurrency, and working-set size relative to each tier's capacity — then report
hit ratio, P99 get/set, and TTFT-proxy.

## 8. Mapping JD scenarios to a test matrix

| JD scenario (Chinese) | Workload knobs | Tool | Key metric |
|-----------------------|----------------|------|-----------|
| High concurrency (高并发) | concurrency↑, QD sweep, open-loop rate | fio/warp/wrk2 | P99 at target QPS |
| Massive objects/chunks (海量对象/分片) | object count 1M→1B, small bodies | warp/COSBench | list latency, metadata IOPS, recovery time |
| Hotspot (热点) | Zipf s≈1.0 access | YCSB/warp custom | hot-key P99, load balance |
| Hot/cold (冷热数据) | 80/20 working set, reuse distance | KVCache sim/YCSB | tier hit ratio, P99 hit vs miss |
| Small/large IO mix (大小IO混合) | bs mix 4K+1M | fio bssplit | BW + IOPS both |
| Single-node (单节点) | one node, QD sweep | fio | device saturation knee |
| Multi-node scale (多节点扩展) | clients 1→N nodes | warp/distributed fio | linear scaling? aggregate BW |
| Read/write mix | rwmix 70/30 etc | fio/ycsb | per-op P99 |

### fio mixed-size example (small/large IO mix)
```bash
fio --name=mix --ioengine=io_uring --direct=1 --rw=randrw --rwmixread=70 \
    --bssplit=4k/80:1m/20 --iodepth=32 --numjobs=8 --filename=/dev/nvme1n1 \
    --runtime=120 --time_based --group_reporting \
    --percentile_list=50:90:99:99.9
```

### YCSB Zipfian hotspot example (KV)
```bash
# workloadc = read-only; requestdistribution=zipfian creates a hotspot
./bin/ycsb run redis -P workloads/workloadc \
  -p redis.host=127.0.0.1 -p redis.port=6379 \
  -p recordcount=10000000 -p operationcount=5000000 \
  -p requestdistribution=zipfian -threads 64
```

## 9. Building the matrix systematically

```
 dimensions (pick the 2-3 that matter for the question):
   IO size      x  access dist  x  concurrency
   4K,64K,1M       uniform,zipf     QD 1,8,32,128

 -> full factorial is large; use:
   - one-factor-at-a-time around a realistic baseline, OR
   - a few representative "personas" (KVCache-read, ingest, mixed-prod)
```
Define a **baseline persona** that mirrors production, then sweep one knob at a
time to attribute changes. Pin everything else (build, hardware, dataset) for
comparability.

## 10. Worked example: a KVCache read persona

Goal: a reproducible workload that mirrors vLLM serving many concurrent sequences
with shared prompt prefixes against the NVMe KVCache tier.
```
 Inputs (from production telemetry / estimates):
   concurrent sequences      = 256
   prefix reuse              -> Zipf s = 0.9 over 1M cached blocks
   KV block size             = 16 KiB (per layer chunk)
   phase mix                 = prefill writes 20%, decode reads 80%
   working set               = 200 GB; NVMe tier = 256 GB; DRAM cache = 32 GB
   SLA                       = P99 read ≤ 500 µs, TTFT-proxy ≤ 5 ms
 Derived test config:
   memtier/YCSB: ratio 1:4 (set:get), data-size 16384, zipf keys,
                 key-maximum sized so working set (200GB) > DRAM (32GB),
                 concurrency tuned via Little's Law to hit target read QPS.
 Report:
   per-tier hit ratio, P99 get (hit vs miss), bandwidth into consumer,
   TTFT-proxy = time from request to first block available.
```
This persona becomes the **baseline**; sweep one knob (e.g. Zipf s, or working-set
vs cache ratio) to study tier behavior.

## 11. Validating that your model is realistic

A model is worthless if it doesn't resemble production. Cross-check:
| Check | How |
|-------|-----|
| IO size distribution | compare your `bssplit`/obj.size histogram to prod telemetry |
| Access skew | compare measured cache hit ratio to production's |
| RW ratio | match observed read:write from real metrics |
| Concurrency | match observed in-flight ops (Little's Law from prod λ and W) |
| Object count | match namespace cardinality order-of-magnitude |
If your synthetic hit ratio is 99% but prod sees 70%, your access distribution is
too concentrated — fix the model before trusting any tier result.

## 11b. Sequential vs random and the access-pattern axis

Often forgotten alongside size and skew:
```
 sequential: offsets advance contiguously   -> SSD/HDD friendly, high BW
 random:     offsets jump unpredictably      -> low HDD BW, SSD ok but WAF
 strided:    fixed gap (e.g. columnar reads) -> partial locality
```
For KVCache, decode reads of a sequence's blocks are *semi-sequential* per
sequence but *interleaved* across many concurrent sequences — which looks random
at the device. Model both the per-stream pattern and the aggregate.

## 11c. Parameterizing a workload as config (reproducibility)

Make the workload a versioned config, not ad-hoc CLI flags:
```yaml
persona: kvcache-read
rw_ratio: {read: 80, write: 20}
io_size: {dist: fixed, value: 16KiB}
access: {dist: zipfian, s: 0.9, keyspace: 1000000}
working_set_gb: 200
concurrency: 256
think_time_ms: 0
ramp_s: 60
duration_s: 600
```
Check it into the repo so any result is traceable to an exact, replayable workload.

## 12. Common pitfalls

- **Uniform access when reality is Zipfian** → hides cache value and hot-key
  contention; cache hit ratio looks wrong both ways.
- **Fixed IO size** → misses small-object metadata pressure and large-object
  bandwidth/multipart paths.
- **Zero think time treated as a latency-SLA test** → it's a saturation test;
  latency there is meaningless for SLA.
- **Working set fits entirely in cache/DRAM** by accident → you benchmark RAM, not
  the tier you care about. Size the dataset > cache.
- **No ramp / cold caches** at measurement start → bimodal, noisy results.
- **Object count too small** for a "massive object" claim → metadata path never
  stressed.
- **Changing two knobs at once** → can't attribute the result.

## Interview soundbites

- "Real access is Zipfian, not uniform — so I model hotspots explicitly; a uniform
  test makes a cache tier look worthless and hides hot-key contention that breaks
  P99."
- "I abstract LLM serving into storage knobs: prefix reuse becomes a Zipf
  distribution, KV pages become small IO, prefill/decode becomes a write-burst then
  read-heavy reuse phase, and the SLA becomes a P99 read target tied to TTFT."
- "IO size must be a distribution, not a constant — small objects stress the
  metadata/index path while large objects stress bandwidth and multipart, and
  production has both."
- "For 'massive objects' I scale object count to a billion small bodies, because
  scale stresses the index, listing, and recovery-time paths, not the data path."
- "I always size the dataset bigger than the cache, or I'm just benchmarking DRAM;
  and I sweep one knob at a time off a production-like baseline persona."
- "I map every JD scenario — high concurrency, hotspot, hot/cold, mixed IO,
  single/multi-node — to explicit parameters and a metric, so the test matrix is
  traceable back to a real requirement."
