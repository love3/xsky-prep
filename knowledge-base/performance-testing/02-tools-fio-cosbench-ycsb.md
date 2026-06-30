# The Benchmarking Toolbox

Which tool for which job, with runnable commands and how to read the output. The
right tool depends on the layer (block/file vs object vs KV) and the question
(saturation vs SLA-at-load).

## 1. Tool selection map

```
 Layer / target        Tool(s)
 ----------------------------------------------------
 raw block / file      fio, vdbench
 object (S3)           warp (MinIO), COSBench, s3-benchmark, s5cmd (functional)
 KV / database         YCSB, redis-benchmark, memtier_benchmark
 HTTP / open-loop SLA  wrk2, vegeta
 ----------------------------------------------------
 question -> tool style
   max IOPS/BW (saturation)   -> fio/vdbench/warp (closed loop, sweep)
   P99 at target QPS (SLA)    -> wrk2 / memtier with rate / open loop
```

## 2. fio — the block/file workhorse

### Key knobs
| Knob | Meaning |
|------|---------|
| `--ioengine` | `io_uring`, `libaio`, `psync`, `sync`, `spdk` |
| `--rw` | `read/write/randread/randwrite/rw/randrw` |
| `--bs` / `--bssplit` | block size / size distribution |
| `--iodepth` | per-job queue depth (async engines) |
| `--numjobs` | parallel jobs (threads/procs) |
| `--direct=1` | bypass page cache (O_DIRECT) — almost always want this |
| `--rwmixread` | % reads in mixed mode |
| `--size` / `--runtime --time_based` | data span / time-bounded |
| `--verify` | data integrity check (crc32c/md5) |
| `--group_reporting` | aggregate across jobs |

### Example: 4K random read saturation (job file)
```ini
; randread.fio
[global]
ioengine=io_uring
direct=1
rw=randread
bs=4k
iodepth=64
numjobs=4
runtime=60
time_based=1
group_reporting=1
percentile_list=50:90:99:99.9:99.99
[dev]
filename=/dev/nvme1n1
```
```bash
fio randread.fio --output-format=json --output=randread.json
```

### Example: mixed 70/30, mixed size
```bash
fio --name=prod --ioengine=io_uring --direct=1 --rw=randrw --rwmixread=70 \
    --bssplit=4k/80:1m/20 --iodepth=32 --numjobs=8 --filename=/data/testfile \
    --size=20G --runtime=120 --time_based --group_reporting
```

### Reading fio output
```
 read: IOPS=512k, BW=2000MiB/s
   clat (usec): min=20, max=9000, avg=120.5, stdev=80
   clat percentiles (usec):
      | 50.00th=[  110], 99.00th=[  300], 99.90th=[ 1200], 99.99th=[ 4096]
```
- `clat` = completion latency (the real device/path latency you report).
- `slat` = submission latency (kernel queueing); large slat = host-side bottleneck.
- Check the **iodepth distribution** to confirm the QD was actually achieved.
- `--output-format=json` for machine parsing / regression gates.

### fio client/server (multi-node aggregate)
```bash
# on each storage-client node:
fio --server
# from controller:
fio --client=host1 --client=host2 prod.fio --group_reporting
```

## 3. Object benchmarks

### warp (MinIO) — your S3 demo's primary perf tool
```bash
# Mixed S3 workload against MinIO
warp mixed --host=127.0.0.1:9000 --access-key=minio --secret-key=minio123 \
  --objects=100000 --obj.size=1MiB --concurrent=64 --duration=5m \
  --get-distrib=45 --put-distrib=15 --stat-distrib=30 --delete-distrib=10
# Pure GET throughput
warp get --host=127.0.0.1:9000 --access-key=minio --secret-key=minio123 \
  --objects=100000 --obj.size=1MiB --concurrent=128 --duration=3m
# Analyze a saved result
warp analyze warp-get-*.csv.zst
```
warp reports throughput, ops/s, and latency percentiles per operation type — read
the P99 per op, not just aggregate.

### COSBench
XML-configured object benchmark (workstage model: prepare → main → cleanup).
Good for complex multi-stage object scenarios and reporting. Heavier to set up;
warp is faster for quick perf, COSBench for elaborate matrices.

### s3-benchmark / s5cmd
- `s3-benchmark`: simple single-binary throughput numbers.
- `s5cmd`: very fast S3 client; great for functional + bulk data setup.

## 4. YCSB — KV / database

Standard core workloads:
| Workload | Mix | Tests |
|----------|-----|-------|
| A | 50/50 read/update | update-heavy |
| B | 95/5 read/update | read-mostly |
| C | 100% read | read-only |
| D | read latest (insert + read recent) | recency |
| E | scan-heavy | range scans |
| F | read-modify-write | RMW |

```bash
# Load then run workload B against Redis with Zipfian distribution
./bin/ycsb load redis -P workloads/workloadb \
  -p redis.host=127.0.0.1 -p recordcount=10000000 -threads 32
./bin/ycsb run redis -P workloads/workloadb \
  -p redis.host=127.0.0.1 -p operationcount=5000000 \
  -p requestdistribution=zipfian -threads 64
```
Output: throughput (ops/sec) and per-op latency (avg, 95th, 99th). YCSB is
**closed-loop** (threads) — for strict SLA tail use an open-loop tool.

## 5. redis-benchmark / memtier (KVCache simulator demo)

```bash
# redis-benchmark: quick, closed loop
redis-benchmark -h 127.0.0.1 -p 6379 -t get,set -n 1000000 -c 64 -d 1024 -P 16

# memtier_benchmark: richer, supports ratios, key patterns, pipelining
memtier_benchmark -s 127.0.0.1 -p 6379 --ratio=1:9 --data-size=4096 \
  --key-pattern=G:G --key-maximum=10000000 -c 50 -t 8 --pipeline=16 \
  --test-time=120 --hide-histogram=false
```
`--key-pattern=G:G` uses a Gaussian (skewed) key distribution to approximate
hotspots; ratio 1:9 ≈ write:read. memtier prints full percentiles.

## 6. wrk / wrk2 — open-loop HTTP / S3-over-HTTP SLA

`wrk2` fixes coordinated omission by maintaining a **constant request rate**:
```bash
# 50k req/s constant rate, measure true tail with CO correction
wrk2 -t8 -c200 -R50000 -d60s --latency http://127.0.0.1:9000/test/obj
```
The `--latency` output gives a CO-corrected percentile spectrum — use this to
answer "does P99 hold at 50k QPS".

## 7. vdbench

Oracle's storage benchmark (block + file), strong for **data validation** and
complex file-system workloads (file sizes, dir depth, create/delete). Heavier
config but excellent for file-storage (XGFS-style) matrices and integrity checks.

## 8. Choosing and reading results — a checklist

```
 Before running:
   [ ] right layer/tool?            [ ] --direct / no client cache?
   [ ] open vs closed loop matches question?
   [ ] dataset > cache?             [ ] warm-up / ramp configured?
 After running:
   [ ] report P50/P99/P999, not mean
   [ ] state concurrency + load model + IO size
   [ ] confirm target QD/rate actually achieved
   [ ] capture system metrics (USE) alongside (see 03-bottleneck)
   [ ] JSON output saved for regression comparison
```

## 8b. Parsing fio JSON in a regression gate

```python
import json
r = json.load(open("randread.json"))["jobs"][0]["read"]
iops = r["iops"]
p99  = r["clat_ns"]["percentile"]["99.000000"] / 1000.0   # -> microseconds
print(f"IOPS={iops:.0f} P99={p99:.1f}us")
# gate: compare against a stored baseline
base = json.load(open("baseline.json"))
assert p99 <= base["p99_us"] * 1.10, f"P99 regression: {p99} vs {base['p99_us']}"
assert iops >= base["iops"] * 0.95, "throughput regression"
```

## 8c. Mapping question -> tool -> flags (quick reference)

| Question | Tool | Critical flags |
|----------|------|----------------|
| Max NVMe IOPS | fio | `--direct=1 --ioengine=io_uring`, sweep `--iodepth` |
| Block latency floor | fio | `--iodepth=1 --numjobs=1` |
| S3 GET throughput | warp | `get --concurrent= --obj.size=` |
| S3 mixed prod-like | warp | `mixed --*-distrib= --obj.size mix` |
| KV hotspot tail | YCSB / memtier | `requestdistribution=zipfian` / `--key-pattern=G:G` |
| SLA P99 at fixed QPS | wrk2 | `-R<rate> --latency` (open loop) |
| File create/delete at scale | vdbench | filesystem anchor config |
| Data integrity under load | fio / vdbench | `--verify=crc32c` / data validation |

## 8d. Setting up the demo benchmark stack (MinIO + Redis)

```bash
# MinIO (object) for the S3 test+benchmark suite
docker run -d --name minio -p 9000:9000 -p 9001:9001 \
  -e MINIO_ROOT_USER=minio -e MINIO_ROOT_PASSWORD=minio123 \
  minio/minio server /data --console-address ":9001"
# Redis (KV) for the KVCache workload simulator
docker run -d --name redis -p 6379:6379 redis:7 \
  redis-server --save "" --appendonly no   # cache mode, no persistence

# Smoke: warp against MinIO, memtier against Redis
warp get --host=127.0.0.1:9000 --access-key=minio --secret-key=minio123 \
  --objects=1000 --obj.size=64KiB --concurrent=16 --duration=30s
memtier_benchmark -s 127.0.0.1 -p 6379 --ratio=1:9 --data-size=4096 \
  -c 20 -t 4 --test-time=30
```

## 8e. Reproducibility checklist for any reported number

```
 record alongside every result:
   [ ] tool + version          [ ] exact command / job file
   [ ] build/commit of SUT     [ ] hardware (CPU, NVMe model, NIC, RAM)
   [ ] dataset size + layout   [ ] load model (open/closed) + concurrency
   [ ] warm-up policy          [ ] OS/kernel + tunables (sysctls, governor)
```

## 9. Common pitfalls

- **Using a closed-loop tool (fio/ycsb/redis-benchmark) to claim an SLA tail** —
  coordinated omission flatters P99; use wrk2/memtier-rate for SLA.
- **Forgetting `--direct=1`** in fio → page-cache numbers.
- **warp/COSBench object size fixed** → unrealistic; use a size mix for prod-like.
- **Comparing runs with different builds/datasets/hardware** → not a valid
  regression; pin everything.
- **redis-benchmark default 3 bytes payload** → measures protocol overhead, not
  data movement; set `-d` realistically.
- **Not saving raw output** → can't re-derive percentiles or merge histograms.
- **Ignoring per-operation latency** in mixed object workloads (PUT vs GET differ a
  lot).

## Interview soundbites

- "Tool choice follows the layer and the question: fio/vdbench for block and file,
  warp/COSBench for S3, YCSB/memtier for KV, and wrk2 when I need a CO-corrected
  tail at a fixed request rate."
- "fio's `clat` is the latency I report and `slat` tells me if the host submission
  path is the bottleneck; I always confirm the iodepth distribution actually hit my
  target before trusting the IOPS."
- "For my MinIO S3 suite I drive load with warp and read P99 per operation type,
  because PUT, GET, and STAT have very different tails."
- "redis-benchmark and YCSB are closed-loop, so I never quote their P99 as an SLA;
  for SLA-at-QPS I switch to wrk2 or memtier in rate mode."
- "I model KV hotspots with memtier's skewed key pattern or YCSB Zipfian, because a
  uniform key space hides the hot-key contention that actually breaks tail
  latency."
- "Every result is saved as JSON with its full config so it's a valid regression
  baseline — same build, dataset, and hardware, one variable changed."
