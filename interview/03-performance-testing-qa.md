# 03 — Performance Testing (Q&A)

Senior, testing-oriented. Measurement rigor over raw numbers.

---

## Q1. Define IOPS, throughput/bandwidth, latency, QPS — and how they relate.

**Model answer.** **IOPS** is IO operations per second, sensitive to IO size and queue depth. **Throughput/bandwidth (吞吐/带宽)** is bytes/s; for a uniform pattern bandwidth ≈ IOPS × IO size. **Latency (时延)** is per-op completion time, reported as a distribution (P50/P99/P999), not an average. **QPS** is requests/s at the service layer (KV lookups, S3 ops) — one request may map to many IOs. The key relationship: small IO → high IOPS, low bandwidth, latency-bound; large IO → low IOPS, high bandwidth, throughput-bound. You can't optimize all at once — a benchmark must state which regime it targets and at what concurrency.

**Key points to hit**
- IOPS vs bandwidth (= IOPS × IO size); latency as distribution; QPS at service layer.
- Small IO = IOPS/latency bound; large IO = bandwidth bound.
- Always state IO size, queue depth, concurrency.

---

## Q2. Why do P99/P999/tail latency (长尾) matter more than average?

**Model answer.** Averages hide the experience of real users and are dominated by the bulk while SLAs live in the tail. In fan-out systems (a request issues many sub-ops) the request inherits the slowest sub-op, so even a small fraction of slow ops dominates user-perceived latency — the "tail at scale". For storage, the tail is exactly where queueing, GC/compaction, recovery, lock contention, and network jitter show up. So I gate releases on P99/P999 and report the full CDF; a great average with a bad P999 is a failing system for an inference TTFT SLO.

**Key points to hit**
- Average hides SLA-relevant tail; fan-out amplifies tail.
- Tail = GC/compaction/queue/recovery/lock/jitter moments.
- Gate on P99/P999, report CDF.

---

## Q3. Explain coordinated omission (协调遗漏). How do you avoid it?

**Model answer.** Coordinated omission is a measurement bug in closed-loop load generators: the tool sends the next request only after the previous one returns, so when the system stalls the tool *stops sending* during the stall and never records the requests that *would* have been delayed — drastically understating tail latency. The fix is to measure against the *intended* send time (latency = completion − intended start, not − actual start), or use an **open-loop** generator that sends at a fixed rate regardless of completions (e.g., wrk2, fio with a target rate, YCSB with intended-time correction). Many famous "P99 = 2ms" numbers are wrong because of this.

**Key points to hit**
- Closed-loop stops sending during stalls ⇒ hides tail.
- Fix: measure from intended start time; or open-loop fixed-rate gen.
- Tools that correct: wrk2, fio rate-limited, YCSB intended-time.

**How to test it**
- Compare closed-loop vs open-loop P99 on a system with periodic stalls (e.g., compaction); the gap is the coordinated omission you must report against.

---

## Q4. Open-loop vs closed-loop load — when to use which?

**Model answer.** **Closed-loop**: a fixed number of clients each wait for a response before the next request; throughput self-limits to what the system can do — models a fixed concurrency / connection pool. **Open-loop**: requests arrive at a rate independent of completions (Poisson/fixed) — models real internet/serving arrivals and exposes queueing and coordinated omission. Use closed-loop to find max throughput and saturation behavior; use open-loop to validate latency SLOs at a target arrival rate (the realistic question "at X QPS, what's my P99?"). For a KVCache/serving store I lean open-loop because arrivals are externally driven.

**Key points to hit**
- Closed-loop = fixed concurrency, self-limiting, finds saturation.
- Open-loop = arrival-driven, exposes queueing + tail.
- KV/serving ⇒ open-loop for SLO validation.

---

## Q5. State Little's Law and use it.

**Model answer.** Little's Law: **L = λ × W** — average number in system = arrival rate × average time in system. In storage terms, concurrency (outstanding requests / queue depth) = throughput × latency. It's powerful for sanity checks and design: if I want 1,000,000 IOPS at 100us latency, required concurrency = 1e6 × 1e-4 = 100 outstanding IOs — if my client only drives QD=32 I'll never reach that throughput regardless of the device. It also explains saturation: as utilization → 1, latency blows up, so to hold a latency SLO you cap throughput below the knee.

**Key points to hit**
- L = λW; concurrency = throughput × latency.
- Use to size queue depth / detect under-driving.
- Near saturation latency explodes ⇒ run below the knee for SLO.

**How to test it**
- Verify measured QD ≈ throughput × latency; if not, the generator is the bottleneck, not the system.

---

## Q6. How do you design a performance test (warmup, steady state, ramp, duration)?

**Model answer.** Phases: (1) **Preconditioning/warmup (预热)** — fill caches, age SSDs to steady state (fresh SSDs and empty LSMs give misleadingly fast numbers); for storage this is essential. (2) **Ramp** — increase load stepwise to find the throughput-vs-latency curve and the knee. (3) **Steady state (稳态)** — hold a fixed load long enough for a stable measurement (after warmup transients), measure the CDF. (4) **Duration** — long enough to capture periodic effects (compaction cycles, GC, checkpointing) — often tens of minutes to hours. I fix one variable at a time, pin the environment (CPU governor, NUMA, IRQ affinity), record full metrics + system counters, and repeat for variance. Output is a baseline curve, not a single number.

**Key points to hit**
- Precondition/age SSD + warmup caches before measuring.
- Ramp to find knee; steady-state CDF; duration covers periodic effects.
- Pin environment; control variables; repeat; output a curve + CDF.

---

## Q7. Walk through a fio job and how you read its output.

**Model answer.** fio is the workhorse. I describe the workload precisely and use libaio/io_uring with direct IO to bypass page cache. Example for a 4K random-read latency test and a large sequential write throughput test:

```ini
[global]
ioengine=io_uring
direct=1
runtime=300
time_based=1
ramp_time=30          # warmup, excluded from stats
group_reporting=1

[randread-4k-qd32]
rw=randread
bs=4k
iodepth=32
numjobs=4
filename=/dev/nvme0n1

[seqwrite-1m-qd8]
rw=write
bs=1M
iodepth=8
numjobs=1
```

Reading output: I look at IOPS and BW per job, then the **clat/lat percentiles** (clat = device completion latency; lat = total incl. submit) — specifically p99/p99.9/p99.99, not just mean; the latency histogram; and whether `iodepth` was actually achieved. I cross-check with iostat (`%util`, `aqu-sz`, `await`) to see if the device is saturated and whether latency is device or queueing. `direct=1` matters — without it you measure page cache, not the device.

**Key points to hit**
- direct=1 + io_uring/libaio; ramp_time excluded; time_based.
- Read clat percentiles (p99/p99.9), BW, achieved iodepth.
- Cross-check iostat %util/await/aqu-sz to attribute latency.
- bs/iodepth/numjobs define the regime.

---

## Q8. How do you benchmark an object store (warp / COSBench)?

**Model answer.** For S3-compatible object stores I use **warp** (MinIO's tool) or **COSBench**. I model the real workload: object size distribution (small metadata-heavy vs large multipart), operation mix (PUT/GET/LIST/DELETE/HEAD), concurrency, and bucket/prefix layout (LIST cost depends on prefix fan-out). Key object-store-specific concerns: multipart upload throughput, LIST/pagination performance at millions of objects, and metadata/index scaling. I measure ops/s, bandwidth, and latency percentiles per op type, and I test at high object counts because object stores often degrade on LIST and metadata, not on raw GET/PUT.

```bash
warp mixed --host=node:9000 --access-key=... --secret-key=... \
  --objects=1000000 --obj.size=4KiB --duration=10m --concurrent=128
warp get --obj.size=64MiB --concurrent=64 --duration=5m   # large-object BW
```

**Key points to hit**
- warp/COSBench; model size dist + op mix + concurrency + prefix layout.
- Object-store pain: multipart, LIST at scale, metadata index.
- Per-op latency percentiles; test at massive object counts.

---

## Q9. How do you model a realistic workload (IO size mix, Zipfian hotspot, hot/cold)?

**Model answer.** Real workloads are mixtures, not a single bs. I characterize from production traces/metrics: IO size distribution (e.g., 70% 4K, 20% 64K, 10% 1M), read/write ratio, sequential vs random fraction, and the **key access distribution** — usually **Zipfian (齐夫分布)**, meaning a few keys get most accesses (hotspot) over a long cold tail. I parameterize the generator with the Zipf θ to control skew, set a hot/cold ratio for tiering tests, and replay the size mix. The goal is that the benchmark's access and pressure model matches production so results predict real behavior — for KVCache that means shared-prefix Zipfian reuse plus the long cold tail of unique contexts.

**Key points to hit**
- Mixtures: IO size dist, R/W ratio, seq/rand, key distribution.
- Zipfian skew (θ) for hotspot; hot/cold ratio for tiering.
- Match production so results are predictive.

**How to test it**
- YCSB Zipfian for KV/DB; custom replayer for KVCache; validate generated distribution against the production trace before trusting results.

---

## Q10. How do you find a bottleneck (CPU/mem/disk/net/lock/queue)?

**Model answer.** I use the USE method (Utilization, Saturation, Errors) per resource and Linux tools to localize:
- **CPU**: `top`/`mpstat` for util and steal; `perf top` for hot functions; high sys% → syscalls/locks.
- **Memory**: `free`/`vmstat` for paging; cache vs anon; OOM/reclaim.
- **Disk**: `iostat -x` (`%util`, `await`, `aqu-sz`), `blktrace`/`biolatency` for per-IO latency.
- **Network**: `sar -n DEV`, `ethtool -S`, `ss` for retransmits/drops; for RDMA check NIC counters.
- **Lock/queue**: `perf lock`, off-CPU profiling, mutex contention; growing queue depth (aqu-sz) or app-level queue = saturation.

The method: confirm the load generator isn't the limit (Little's Law), then walk the path from client → network → service → device, find which resource is saturated (util→100% or queue growing), and confirm with a flame graph. The tail often comes from lock contention or queue buildup, not raw device speed.

**Key points to hit**
- USE method per resource; rule out the generator first.
- Tools: iostat/perf/vmstat/sar/blktrace/bpftrace; flame graphs.
- Saturation = util→1 or queue growing; tail often lock/queue.

---

## Q11. Which Linux tools and what each tells you (perf toolbox)?

**Model answer.**
- `iostat -x 1` — per-device IOPS, BW, await, %util, aqu-sz → disk saturation/latency.
- `mpstat -P ALL` / `top` — per-core CPU, sys vs user, iowait.
- `vmstat 1` — run queue, paging, context switches.
- `sar -n DEV/EDEV` — network throughput, drops, errors.
- `perf top` / `perf record` + flame graph — on-CPU hot paths.
- `bpftrace` / BCC (`biolatency`, `biosnoop`, `runqlat`) — per-IO latency histograms, off-CPU, run-queue latency.
- `blktrace`/`blkparse` — block-layer IO tracing.
- `ss -i` — TCP retransmits/RTT; `numastat` — NUMA misses.

I pick by hypothesis: latency tail → biolatency/blktrace; CPU → perf; network → sar/ss; jitter → runqlat (scheduler).

**Key points to hit**
- Map each tool to a resource/question.
- bpftrace/BCC for per-IO latency and off-CPU/scheduler tails.
- Hypothesis-driven tool choice.

---

## Q12. How do you build a performance baseline and a regression gate?

**Model answer.** A baseline is a versioned, reproducible set of measurements (CDFs and curves) on pinned hardware/config for a defined workload set. I store baseline metrics (P50/P99/P999, IOPS, BW, WA, CPU/op) with their variance. The **regression gate** runs the same suite in CI per release and fails if a metric regresses beyond a tolerance (e.g., P99 +10%, throughput −5%) accounting for run-to-run variance (use multiple runs + statistical test, not a single number). I keep environment pinned (governor, NUMA, kernel, drives preconditioned) so changes reflect the software, not the lab. Trends are dashboarded so slow drift is visible before it becomes a cliff.

**Key points to hit**
- Versioned, reproducible baseline = curves/CDFs + variance.
- CI gate with tolerance + statistical significance, not single run.
- Pin environment; precondition; dashboard trends to catch drift.

**How to test it / build it**
- Automate the suite; store results in a time-series DB; auto-diff vs baseline; AI agent generates the harness/report, human sets thresholds and reviews variance.

---

## Q13. How do you do capacity testing for massive objects/chunks (海量对象/Chunk)?

**Model answer.** Capacity testing is about behavior as the system fills and as object/chunk counts explode, not just "does it fit". I scale to billions of objects/chunks and watch: metadata index growth (memory, lookup P99), LIST/scan latency, balance/skew across nodes, rebalance time as it grows, and graceful behavior near-full (does it slow gracefully or fall off a cliff/error?). For chunk-based systems I watch chunk-map/metadata scaling and recovery time (more chunks = longer rebuild). I express findings as a capacity model: supported objects/chunks per node at a target P99, and the fill-level at which performance degrades.

**Key points to hit**
- Scale object/chunk count to billions; watch metadata index, LIST, skew, rebalance, recovery.
- Near-full graceful degradation vs cliff.
- Output a capacity model (objects/node at SLO).

**How to test it**
- Mass-ingest with warp/custom tool; sample-measure P99 at increasing fill; inject node failure at high fill to measure recovery time scaling.

---

## Q14. What is the latency-vs-throughput knee and how do you find/use it?

**Model answer.** As you push load, latency stays flat until utilization nears 1, then rises sharply — the **knee**. Below the knee you have headroom; past it queueing dominates and latency explodes (consistent with Little's Law and M/M/1 intuition). I find it by ramping load and plotting P99 vs throughput; the operating point for an SLO should sit safely below the knee (e.g., 70–80% of saturation) to keep tail latency bounded under bursts. Reporting only peak throughput is misleading because that peak is past the knee where latency is unacceptable.

**Key points to hit**
- Latency flat then explodes near saturation (the knee).
- Operate below the knee for SLO + burst headroom.
- Peak throughput is past the usable point.

---

## Q15. NUMA, IRQ affinity, CPU governor — why do they matter for storage perf tests?

**Model answer.** On NUMA systems, memory/IO crossing sockets adds latency and jitter; pinning the workload, NIC/NVMe IRQs, and buffers to the local node removes a major tail source. **IRQ affinity** spreads or pins device interrupts to avoid one core becoming the bottleneck. The **CPU governor** (powersave vs performance) and C-states cause latency jitter as cores ramp clock — for a stable P99 measurement I set the performance governor and disable deep C-states. If I don't control these, my P999 reflects the lab's power management, not the product. This is part of pinning the environment for a trustworthy baseline.

**Key points to hit**
- NUMA locality removes cross-socket latency/jitter.
- IRQ affinity avoids single-core interrupt bottleneck.
- performance governor + C-states off for stable tail.
- Uncontrolled = measuring the lab, not the product.

---

## Q16. How do you measure write amplification and SSD endurance impact?

**Model answer.** WA = bytes written to media / bytes written by the application. I capture app bytes from the workload generator and device bytes from `iostat` written sectors or NVMe SMART (`Data Units Written`, `nvme smart-log`), then divide over the same window. I also track host-writes vs NAND-writes where exposed (FTL WA). For a KVCache store I'd compare the small-page-direct path vs the aggregated-append path to prove aggregation cuts WA. Endurance: project drive lifetime = TBW rating / (daily host writes × WA). High WA both shortens SSD life and adds latency (GC), so I treat a WA regression as a release gate.

**Key points to hit**
- WA = device bytes / app bytes; measure via SMART/iostat.
- Aggregation should reduce WA (test it).
- Endurance projection from TBW and WA; WA as a gate.

---

## Q17. How do you test mixed small-IO / large-IO workloads and interference?

**Model answer.** Real systems run small latency-sensitive IO alongside large throughput IO (and background compaction/scrub). The interesting test is **interference**: does a burst of large sequential writes wreck the P99 of small reads (the "noisy neighbor" inside one node)? I run a small-IO latency workload at a fixed rate and overlay increasing large-IO load (and background tasks like compaction/recovery), watching small-IO P99 degrade. This exposes whether the system has IO scheduling/QoS to protect latency-sensitive traffic. For multi-tenant/multi-model KV stores this is directly the QoS/isolation test.

**Key points to hit**
- Mix small latency IO + large throughput IO + background tasks.
- Measure interference: small-IO P99 under large-IO/compaction load.
- Tests IO scheduling/QoS/isolation (multi-tenant relevance).

---

## Q18. How do you ensure a performance result is trustworthy and reproducible?

**Model answer.** Trust comes from controls and repetition: pin hardware/firmware/kernel/config and record them with the result; precondition SSDs and warm caches; control NUMA/IRQ/governor; run open-loop with intended-time accounting to avoid coordinated omission; run multiple iterations and report variance/confidence, not one number; verify the load generator isn't the bottleneck (Little's Law); and store everything (config, raw samples, CDFs) so a result is reproducible by anyone. A single unqualified number ("we got 1M IOPS") is a red flag; a trustworthy result is "this config, this workload, this CDF, ±this variance, generator not saturated."

**Key points to hit**
- Pin + record environment; precondition; control NUMA/IRQ/governor.
- Open-loop + intended-time; multiple runs + variance.
- Rule out generator; store raw data for reproducibility.

---

## Q19. How do you correlate application-level QPS/TTFT with storage-level metrics?

**Model answer.** I instrument both layers and align them on a common timeline with trace IDs. At the service layer I capture QPS, TTFT, TPOT; at the storage layer P99 read/write, hit ratio, GB/s, queue depth. Then I correlate: a TTFT spike should map to a storage read tail or a hit-ratio dip or a queue buildup at the same timestamp. Distributed tracing (OpenTelemetry) lets me follow one request from serving → KV lookup → device. This is how I prove (or disprove) that storage is the cause of an inference SLO miss, and it's how I localize "is it compute, network, or storage?"

**Key points to hit**
- Instrument both layers, align by timeline + trace IDs.
- Map TTFT spikes to storage tail/hit-ratio/queue events.
- Distributed tracing for end-to-end request localization.

---

## Q20. Design a performance test plan for MeshFusion's "40GB/s, 100us, stable P99" claim.

**Model answer.** I'd verify each claim independently and then under stress. **Bandwidth (40GB/s)**: large sequential prefix reads/writes at high concurrency over RDMA/GDS, scaled across nodes, confirming near-linear scale-out (Shared-Everything claim). **Latency (100us)**: small KV page ops at low-to-moderate load, full CDF, GDS vs buffered path. **Stable P99**: sustained high-concurrency soak (hours) watching P95/P99/P999 for sawtooth from GC/compaction/eviction; overlay hotspot (Zipfian shared prefix) to confirm no hot node; overlay fault injection (node/disk/network) to confirm tail stays bounded during recovery. I'd report CDFs and scale curves, gate on P99 stability, and cross-correlate with TTFT on a real vLLM run to prove the storage win translates to the inference win.

**Key points to hit**
- Verify BW, latency, P99-stability separately, then combined under stress.
- Scale-out linearity (Shared-Everything), GDS path, hotspot, fault overlay.
- Soak for tail sawtooth; correlate to real TTFT.
- Report CDFs + curves; gate on tail stability.
