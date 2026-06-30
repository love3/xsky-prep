# Metrics & Statistics That Matter

A performance number without the right statistics behind it is noise. This file is
the rigor layer: what to measure, why tails dominate, and the traps (coordinated
omission, closed-loop bias) that make benchmarks lie.

## 1. The metric vocabulary

| Metric | Definition | Unit | When it's the headline |
|--------|-----------|------|------------------------|
| Latency | Time for one op to complete | µs/ms | Interactive, KVCache reads |
| IOPS | IO operations per second | ops/s | Small-IO block/NVMe |
| Throughput / Bandwidth | Bytes moved per second | MiB/s, GiB/s | Large-IO, streaming |
| QPS / RPS | Queries/requests per second | /s | Object ops, KV gets |
| TTFT | Time to first token (LLM serving) | ms | KVCache hit/miss impact |
| Concurrency | In-flight ops | count | Context for all of the above |
| Utilization | Fraction of a resource busy | % | USE method |

**IOPS vs throughput:** `throughput = IOPS × IO_size`. A device can be IOPS-bound
(small IO) or bandwidth-bound (large IO). Always say which regime you're in.

## 2. Why the tail matters (percentiles vs mean)

The **mean hides the tail**. Users and SLAs feel P99/P999, not the average.

```
 Latency distribution (typical storage):
   |####################              <- bulk near P50
   |          #########
   |               ####
   |                  ##   <- long tail: P99, P999 way out here
   +------------------------------------> latency
   P50=0.4ms  P90=0.7ms  P99=4ms  P999=30ms
```

- A request that touches **N** services sees the tail amplified: if each backend
  has P99=10ms and a request fans out to 10, the chance at least one is slow is
  high — **tail amplification**. With 100 fan-out, you essentially always hit a
  P99 backend. This is why distributed storage obsesses over P999.
- **Mean** can be dominated by a few huge outliers OR mask them; it's not robust.

| Percentile | "1 in N requests is worse" | Why care |
|-----------|----------------------------|----------|
| P50 (median) | 2 | typical experience |
| P90 | 10 | most users |
| P99 | 100 | SLA line for many services |
| P999 | 1000 | fan-out / high-QPS services feel this constantly |

## 3. Coordinated omission — the #1 benchmark lie

**Coordinated omission (CO)** happens when a load generator waits for a slow
response before sending the next request, so during a stall it **fails to send (and
measure) the requests that would also have been slow**. Result: the tail looks far
better than reality.

```
 Intended: send a request every 1ms (open loop)
 Reality with a closed-loop tool during a 100ms stall:
   t=0 send req (takes 100ms) ...stall... only 1 sample recorded
   but 100 requests "should" have been sent in that window, each ~progressively
   late -> those 99 late samples are silently omitted -> P99 looks great (a lie)
```

Fixes:
- **Open-loop load generators** (`wrk2`, schedule by wall-clock, not by completion).
- **HdrHistogram** with CO correction (records the requests that *should* have been
  sent during a stall, back-filled by expected interval).
- Report the **intended rate** and whether the generator is open or closed loop.

## 4. Open-loop vs closed-loop load models

| | Closed loop | Open loop |
|---|-------------|-----------|
| Model | Fixed N clients, each sends next op after previous completes | Requests arrive at a target rate regardless of completions |
| Concurrency | Bounded by N (self-throttling) | Unbounded queue can build (realistic) |
| Hides | Tail (CO), backpressure effects | nothing — shows queue blowup |
| Tools | fio (iodepth), ycsb (threads), redis-benchmark | wrk2, vegeta, locust (rate mode) |
| Use | Device saturation, max IOPS | SLA at a target QPS, tail under load |

**Rule of thumb:** to find **max throughput / saturation**, closed loop with a QD
sweep is fine. To answer **"does P99 stay under X ms at Y QPS"**, you need open loop.

## 5. Little's Law (L = λW)

```
   L  =  λ  ×  W
   |     |     |
   |     |     +-- average latency (W, seconds)
   |     +-------- arrival/throughput rate (λ, ops/s)
   +-------------- average concurrency / in-flight ops (L)
```

Uses:
- **Size queue depth:** to hit λ=1,000,000 IOPS at W=100µs, you need
  L = 1e6 × 100e-6 = **100 in-flight ops**. Below that you can't reach the target.
- **Sanity-check results:** if a tool reports 500k IOPS at QD=1 with 1ms latency,
  that's impossible (L would be 500). Something's wrong (caching, CO, wrong QD).
- **Detect queue buildup:** if measured L > configured concurrency, requests are
  queuing somewhere downstream.

### Worked example
A KVCache NVMe tier must serve **200k reads/s** at **P99 ≤ 500µs**. Mean latency
~150µs. Required average concurrency `L = 200,000 × 150e-6 = 30`. So a client
running QD≈32 per worker, a few workers, should reach it — *if* the device and
fabric can sustain it. If you only run QD=4, you cap at `4 / 150µs ≈ 26k IOPS` and
wrongly conclude the system is slow.

## 6. The USE method (Utilization, Saturation, Errors)

For **every resource** (CPU, memory, disk, network, controllers), check:
- **Utilization:** % time busy.
- **Saturation:** queued/extra work it can't service yet (run queue, await, drops).
- **Errors:** error counts (retransmits, ECC, IO errors).

```
 Resource | Utilization        | Saturation             | Errors
 ---------+--------------------+------------------------+------------------
 CPU      | %busy (mpstat)     | run queue (vmstat r)   | (rare)
 Memory   | used/cached        | swapping, OOM          | ECC
 Disk     | %util (iostat)     | aqu-sz, await          | ioerr
 Network  | BW vs link (sar)   | drops, PFC pause       | retrans, errs
```
USE finds the bottleneck fast: a resource that's saturated with rising errors is
your prime suspect. Detail in `03-bottleneck-analysis.md`.

## 7. Latency histograms (and why not just percentiles)

Percentiles summarize; histograms reveal **multi-modal** behavior (e.g. cache-hit
peak at 50µs + cache-miss peak at 2ms). HdrHistogram stores values across a huge
dynamic range with constant relative error — use it to log full distributions, then
compute any percentile and detect bimodality.

```
 count
  |        #                 cache hits (NVMe tier hit)
  |       ###
  |      #####         #       cache miss (capacity tier)
  |     #######      #####
  +----------------------------> latency (log scale)
     50us            2-5ms
```

## 8. TTFT and KVCache-specific metrics

- **TTFT (time to first token):** dominated by how fast the KVCache (or prompt
  prefill) is available. A KVCache **hit** served from the NVMe tier should cut
  TTFT vs a **miss** that forces recompute or a slow tier.
- Metrics to report for the storage tier: P50/P99 **read** latency, hit ratio,
  bandwidth into GPU memory, and the **TTFT delta** between hit and miss paths.
- Tie to SLA: "P99 KVCache read ≤ X µs sustains TTFT ≤ Y ms at Z concurrent
  sequences."

## 9. Throughput vs latency curve (the knee)

```
 latency
   |                          ___/   <- knee: latency shoots up
   |                      ___/
   |   ______________/
   +--------------------------------> throughput (offered load)
       stable region        saturation
```
Report the **knee**: the max throughput before latency degrades past SLA. A single
"max throughput" number at unbounded latency is meaningless for an SLA.

## 10. Worked example: turning raw numbers into a verdict

A run produces: mean=300µs, P50=180µs, P99=4.2ms, P999=28ms at 180k IOPS, closed
loop QD=32, dataset 2× RAM, direct IO.
```
 Step 1 sanity (Little's Law): L = λW = 180,000 × 300e-6 = 54.
   But configured concurrency = 32 (QD) × workers. If workers=2 -> 64 capacity,
   measured L=54 < 64 -> plausible, not queue-starved. OK.
 Step 2 tail story: P99/P50 = 23x. Bimodal? Pull the histogram.
   -> two modes: 180µs (cache/NVMe hit) and ~4ms (miss/capacity tier). Expected.
 Step 3 SLA check: SLA says P99 ≤ 2ms. 4.2ms FAILS. Mean (300µs) would have
   hidden this -> exactly why we don't report the mean.
 Step 4 caveat: closed loop QD=32 -> coordinated omission risk. Re-run open-loop
   at the target QPS to confirm the 4.2ms isn't actually worse.
 Verdict: FAIL on P99; root-cause the miss-path tail (see bottleneck analysis).
```

## 11. Saturation, errors, and the meaning of "max"

A "max throughput" headline is only valid with its **latency and error context**:
```
 offered QPS:  10k    50k    100k   150k   180k   200k
 P99 (ms):     0.5    0.6    0.9    1.4    4.2    timeouts
 error %:      0      0      0      0      0.1    8%
 -> usable max (P99 ≤ 2ms, err≈0) is ~150k, NOT 200k.
```
Report the **max throughput that still meets the SLA** (the knee), not the point
where the system is melting down with timeouts. "200k IOPS" with 8% errors is a
failure, not a record.

## 11b. Percentile math you must not get wrong

| Mistake | Reality |
|---------|---------|
| `avg(P99_hostA, P99_hostB)` | Meaningless — merge histograms, recompute P99 |
| "P99 = 99% of max latency" | No — P99 = value below which 99% of samples fall |
| Comparing P99 from runs with different sample counts | Tail confidence differs; equalize duration/ops |
| Reading P999 from 10k samples | Only ~10 samples above it — noise, not signal |

Rule: percentiles are computed from a **distribution**, so you combine
distributions (histograms), never the summary statistics.

## 11c. Cheat sheet: which metric for which audience

```
 Device/QA engineer   -> IOPS, BW, clat percentiles, QD knee
 SRE / SLA owner      -> P99/P999 at target QPS, error rate, availability
 Capacity planner     -> throughput-per-node, scaling factor, headroom
 LLM/AI-Infra owner   -> TTFT, KVCache hit ratio, P99 read on the tier
```

## 11d. Statistical confidence and run repeatability

A single run is an anecdote. To call a number trustworthy:
- **Repeat** the run ≥ 3 times; report median and spread (e.g. min/max or
  coefficient of variation). High variance (CV > ~10%) means an uncontrolled
  variable — find it before reporting.
- **Equalize sample counts** when comparing tails; the deeper percentile you quote,
  the more samples you need (P999 → ≥100k ops).
- **Discard warm-up** explicitly and state the steady-state window.
- For an A/B (build vs baseline), prefer comparing the **full latency
  distributions** (merged histograms), not just two P99 points.

```
 trustworthy report = median of N runs
                    + spread (variance/CV)
                    + load model + concurrency + IO size
                    + P50/P99/P999 (from merged histogram)
                    + error rate + system metrics (USE)
```

## 12. Common pitfalls

- **Reporting mean latency** for an SLA — always wrong; report P99/P999.
- **Closed-loop tool + CO** → flattering tail. Use wrk2/HdrHistogram for SLA work.
- **Averaging percentiles across runs/hosts** — you cannot average P99s; merge the
  underlying histograms instead.
- **Too few samples in the tail** — P999 needs ≥ ~100k samples to be meaningful.
- **Ignoring warm-up** — include only steady state; mark and discard ramp.
- **No concurrency/load-model stated** — a number without (QD, open/closed, QPS) is
  uninterpretable.
- **Mixing IOPS-bound and BW-bound regimes** in one chart without noting IO size.

## Interview soundbites

- "I never report a mean for an SLA — P99/P999 is what users and fan-out services
  actually feel, and tail amplification means a 100-way request almost always hits
  someone's P99."
- "Coordinated omission is the classic benchmark lie: a closed-loop client stops
  sending during a stall and silently drops the samples that would've been slow, so
  for SLA questions I use open-loop wrk2 with HdrHistogram CO correction."
- "Little's Law is my sanity check and my sizing tool — L = λW tells me the queue
  depth needed to hit a target IOPS, and flags impossible results like 500k IOPS at
  QD=1."
- "Open-loop vs closed-loop changes the meaning of the number: closed loop for
  device saturation, open loop to answer 'does P99 hold at this QPS'."
- "You can't average P99s across hosts; I merge HdrHistograms and recompute, and I
  make sure the tail has enough samples — P999 needs ~100k+ ops."
- "For KVCache I report the TTFT delta between a tier hit and a miss alongside the
  tier's P99 read latency, because that delta is the business value of the cache."
