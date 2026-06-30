# Stability, Soak & Recovery Testing

Short benchmarks miss the failures that matter most in production: the slow memory
leak that OOMs on day 4, the fd leak that exhausts handles, the compaction stall
that degrades P99 over a week, and the failover that takes 10x longer than the SLA.
This file covers **long-stability (长稳/soak)**, **recovery (RTO/RPO, MTTR)**, and
**regression gates**.

## 1. Why short tests aren't enough

```
 throughput
   |‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾‾  <- 10-min test looks perfect
   |                    \____ 
   |                         \______   <- 3-day soak reveals slow decay
   +----------------------------------> time
        leak / fragmentation / compaction debt accumulates
```
Defects that only appear over time: memory leaks, fd/socket leaks, log/space
growth, fragmentation, GC/compaction debt, metadata index bloat, time-based bugs
(cert expiry, counter wrap, log rotation), and slow performance regression.

## 2. Soak / long-stability (长稳) testing

Run a **production-like workload at sustained load for days**, watching for drift.

### What to track over a multi-day run
| Signal | Metric | Healthy | Leak/degradation symptom |
|--------|--------|---------|--------------------------|
| Memory | RSS per process, anon mem | flat/bounded | monotonic climb → OOM |
| File descriptors | `/proc/<pid>/fd` count | bounded | steady climb → "too many open files" |
| Sockets | `ss -s`, TIME_WAIT | bounded | accumulation |
| Threads | thread count | bounded | runaway growth |
| Disk space | used %, log dirs | stable | growth (logs, orphans, tmp) |
| Latency | P50/P99/P999 | flat | slow upward creep |
| Throughput | ops/s | flat | slow decline |
| Errors | error rate | ~0 | rising |
| GC/compaction | pause time, stall count | bounded | growing stalls |
| Fragmentation | alloc/free ratio | stable | rising |

### How to detect each
```bash
# Memory + fd trend (sample every 60s into a CSV for the whole run)
while true; do
  ts=$(date +%s)
  rss=$(awk '/VmRSS/{print $2}' /proc/$PID/status)
  fds=$(ls /proc/$PID/fd | wc -l)
  thr=$(ls /proc/$PID/task | wc -l)
  echo "$ts,$rss,$fds,$thr" >> soak.csv
  sleep 60
done
# Then: plot; a rising slope on RSS or fds over days = leak.
```
- **Leak confirmation:** linear regression on RSS vs time with positive slope that
  doesn't plateau after working-set warm-up. Distinguish a leak from legitimate
  cache growth (cache plateaus; a leak doesn't).
- **fd leak:** `lsof -p $PID` to see *what* isn't being closed (sockets? files?).
- **valgrind/ASAN** for dev-build leak detection; **heaptrack**, jemalloc/tcmalloc
  profiling for production-like builds.

### Soak run hygiene
- Use a **fixed, realistic workload** (the production persona from workload
  modeling), not max stress (which hides time-based decay behind noise).
- Sample metrics at a fixed cadence to a time series (Prometheus/CSV).
- Include **periodic chaos** (a node restart every N hours) to test steady recovery.
- Run **≥ 72h** for release gates; longer for major releases.

## 3. Recovery testing: RTO, RPO, MTTR

| Term | Definition | How to measure |
|------|-----------|----------------|
| RTO (Recovery Time Objective) | Max tolerable time to restore service | time from fault → SLO restored |
| RPO (Recovery Point Objective) | Max tolerable data loss (time window) | for storage usually **0** (acked writes never lost) |
| MTTR (Mean Time To Recovery) | Avg time to recover across incidents | average of measured recoveries |
| Failover time | active→standby switch duration | time IO is stalled/errored during 主备切换 |
| Rebuild/rebalance time | time to restore redundancy after disk/node loss | start of rebuild → full redundancy |

```
 timeline of a node failure:
   t0 fault ──► t1 detected ──► t2 failover done ──► t3 rebuild done ──► t4 SLO restored
   |<-- detection -->|<-- failover -->|<------ rebuild ------>|
   RTO ≈ t4 - t0       RPO = data lost in [t0, ack boundary]  (target 0)
```

### Failover / active-standby (主备切换) test
```
 1. Steady load running, measure baseline P99 and error rate.
 2. Kill/partition the active node.
 3. Measure: how long are IOs stalled/erroring? (failover time)
 4. Assert: failover < RTO, no data loss (acked writes survive), no dual-master.
 5. Fail back; assert clean re-sync.
```

### Rebuild / rebalance time and its impact
- Killing a disk/node triggers reconstruction (replica copy or EC rebuild). Two
  things to measure: **time to full redundancy** and **performance impact during
  rebuild** (rebuild competes with client IO → P99 inflation).
- Test the trade-off knob (rebuild throttle): faster rebuild = bigger client-IO
  hit. Verify the system honors its rebuild-priority/QoS setting.

```
 measure during rebuild:
   - client P99 inflation vs baseline (should stay within bound)
   - rebuild bytes/s and ETA
   - does rebuild complete? (no stuck/looping reconstruction)
   - after: redundancy fully restored, integrity sweep passes
```

## 4. Rolling upgrade & version-compatibility testing

```
 rolling upgrade loop (no downtime expected):
   for each node:
     drain/quiesce -> upgrade -> rejoin -> wait healthy -> next
 During: cluster runs MIXED versions (vN + vN+1) simultaneously.
```
Assertions:
- **No downtime:** client SLO holds throughout; 0 failed ops (or within retry SLA).
- **Mixed-version interop:** replication/EC/metadata work across versions (see
  integrity file §7).
- **Rollback safety:** if upgrade aborts, rolling back to vN works and data written
  at vN+1 is handled safely.
- **Data migration during upgrade** (format changes) completes correctly and is
  resumable if interrupted.

## 5. Capacity planning & performance baselines / regression gates

A soak/recovery program is only useful if it **catches regressions automatically**.

### Baselines
- Establish a **performance baseline** per workload persona (P50/P99/IOPS/BW) on
  pinned hardware + dataset. Store it (JSON) as the reference.
- Establish **recovery baselines** (failover time, rebuild time for a given
  capacity) so you can detect when recovery gets slower.

### Regression gate (CI)
```
 new build -> run persona benchmarks -> compare to baseline:
   FAIL if  P99 regresses > X%   (e.g. 10%)
   FAIL if  throughput drops > Y%
   FAIL if  failover time > RTO  or  rebuild time > baseline + margin
   FAIL if  soak shows RSS/fd positive slope (leak)
   FAIL if  any integrity check fails
```
```python
# sketch: gate on P99 regression from saved baseline
import json
base = json.load(open("baseline.json")); cur = json.load(open("current.json"))
assert cur["p99_us"] <= base["p99_us"] * 1.10, \
    f"P99 regressed: {cur['p99_us']} vs base {base['p99_us']}"
assert cur["iops"] >= base["iops"] * 0.95, "throughput regression"
```

### Capacity planning angle
- Use baselines + Little's Law to size: "to serve λ ops/s at P99≤T, we need N nodes
  / M NVMe / X GB cache." Validate by scaling and confirming **linear-ish scaling**
  (multi-node scenario from the JD) — sublinear scaling is itself a regression/bug.

## 6. Metrics to track over a multi-day run (summary dashboard)

```
 +-- per-process: RSS, fd count, thread count, CPU%
 +-- per-disk:    util, await, space used, errors, SMART
 +-- per-node:    load, mem, net throughput + errors
 +-- cluster:     P50/P99/P999 latency, throughput, error rate, hit ratio
 +-- internal:    GC/compaction pause, queue depths, rebuild status
 +-- events:      restarts, failovers, scrub runs, alerts
 Alert on: any monotonic trend (leak), P99 creep, error-rate rise, space growth.
```

## 6b. Worked example: a 72-hour release soak

```
 Setup:
   workload  = production persona (mixed S3 70/30, size mix, Zipf keys)
   load      = sustained at ~60% of saturation (headroom for chaos)
   sampling  = every 60s -> Prometheus (RSS, fd, P99, errors, space)
   chaos     = restart one OSD node every 8h (steady-recovery check)
   oracle    = self-verifying objects; full integrity sweep at end
 What "pass" looks like:
   RSS slope ≈ 0 after warm-up (no leak)        fd/thread count bounded
   P99 flat within ±10% across 72h              error rate ≈ 0
   each 8h node restart recovers < RTO          0 corrupt / 0 lost at end
   disk space stable (no orphan/log growth)
 What a real failure looked like (example):
   RSS climbed ~2 GB/day -> OOM projected at day 9; lsof showed leaked
   connection objects on the replication path -> filed as a leak bug.
```

## 6c. RTO/RPO measurement harness (sketch)

```python
import time
def measure_failover(inject_fault, is_healthy, write_probe, read_probe):
    token = write_probe()                 # write, get ack (must survive => RPO 0)
    t0 = time.time()
    inject_fault()                        # kill active node / partition
    while not is_healthy():               # poll SLO restoration
        time.sleep(0.1)
    rto = time.time() - t0
    assert read_probe(token), "DATA LOSS: acked write not found (RPO>0)"
    return rto                            # compare to RTO SLA
```

## 6d. Leak detection: separating signal from noise

```
 RSS over time, three shapes:
   leak:     /‾/‾/‾/‾  keeps rising, never plateaus           -> BUG
   cache:    /‾‾‾‾‾‾‾  rises then plateaus at warm working set -> OK
   sawtooth: /\/\/\/\  GC/compaction cycles, bounded ceiling   -> OK
```
Confirm a suspected leak with: (1) linear regression slope > 0 after warm-up,
(2) `lsof`/heaptrack to name the leaked object type, (3) reproduce with a smaller
isolated workload, (4) check it's not config-bounded cache. File only after (2).

## 6e. Scaling validation (multi-node JD scenario)

```
 nodes:        1     2     4     8
 throughput:  100k  195k  380k  720k      -> ~0.9x linear (acceptable)
 vs ideal:    100k  200k  400k  800k
 efficiency:  100%  97%   95%   90%
```
Sublinear scaling that *worsens* with node count signals a shared bottleneck
(metadata service, coordinator, cross-node chatter) — itself a regression to file.
Validate scaling as part of the stability/baseline program, not just peak numbers.

## 7. Common pitfalls

- **Calling a 1-hour run "stability"** — leaks and time-based bugs need days.
- **Confusing cache warm-up with a leak** — cache growth plateaus; a leak doesn't.
  Discard warm-up, then look for slope.
- **Max-stress soak** — saturation noise hides slow degradation; use a realistic
  sustained load instead.
- **Measuring only RTO, ignoring RPO** — fast recovery that lost acked writes is a
  data-loss bug.
- **Ignoring performance during rebuild** — redundancy restored but client P99
  blew past SLO the whole time = still a failure.
- **No pinned baseline** — "seems slower" isn't a regression; you need a stored
  reference on identical hardware/dataset.
- **Forgetting mixed-version window** in rolling upgrade — bugs live in the
  transient state, not the end state.
- **Not testing rollback / resumable migration** — upgrades fail; recovery from a
  failed upgrade must work too.

## Interview soundbites

- "Short benchmarks miss the bugs that hurt most in prod — memory/fd leaks,
  fragmentation, compaction debt, slow P99 creep — so I run multi-day soaks at a
  realistic sustained load and trend RSS, fd count, latency, and error rate for a
  positive slope."
- "I distinguish a leak from cache growth by the curve: a cache plateaus after
  warm-up, a leak keeps climbing; I confirm with lsof/heaptrack to see what's not
  being freed."
- "Recovery has two numbers: RTO (time to restore service) and RPO (data lost) —
  for storage RPO must be zero, so I explicitly test that every acked write survives
  the failover, not just that service came back."
- "Rebuild testing measures two things: time to full redundancy and client P99
  impact during rebuild; restoring redundancy while violating the latency SLO the
  whole time is still a failure, and I verify the rebuild-throttle/QoS knob works."
- "Rolling-upgrade bugs live in the mixed-version window, so I assert interop and
  zero-downtime during the rollout, plus a safe rollback and resumable data
  migration — the end state passing isn't enough."
- "Stability work only pays off as automated regression gates: pinned baselines on
  fixed hardware, and CI fails the build on a >10% P99 regression, a slower
  failover/rebuild, a soak leak slope, or any integrity failure."
