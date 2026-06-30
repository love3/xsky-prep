# Bottleneck Analysis

A number tells you *how slow*; bottleneck analysis tells you *why*. This is the
skill that separates a senior test engineer from a benchmark-runner: a systematic
method (USE + drill-down) and fluency with Linux observability tools.

## 1. The systematic method (USE + drill-down)

```
 1. State the symptom precisely (low IOPS? high P99? throughput plateau?)
 2. USE pass across resources: which is Utilized/Saturated/has Errors?
        CPU | Memory | Disk | Network | locks/queues
 3. Pick the saturated/errored resource -> drill down with targeted tools
 4. Form a hypothesis -> change ONE thing -> re-measure
 5. Confirm causality (does fixing it move the metric?) -> repeat
```

Golden rule: **follow saturation, not utilization alone.** A resource at 100%
utilization that is *not* saturated (no growing queue) may be fine; a resource at
60% with a growing queue and errors is the bottleneck.

## 2. Quick triage dashboard (first 60 seconds)

```bash
# one-shot situational awareness
uptime                       # load average vs core count
vmstat 1 5                   # r (run queue), b (blocked), si/so (swap), wa (io wait)
mpstat -P ALL 1 3            # per-CPU %usr %sys %soft %iowait %idle
iostat -xz 1 3               # per-disk %util, await, aqu-sz, r/w throughput
sar -n DEV 1 3               # per-NIC rx/tx, %ifutil
free -h                      # memory + cache
ss -s                        # socket summary (retrans hints via ss -ti)
```

Decision tree:
```
 high %iowait + disk %util~100 + await high  -> DISK bound
 high %sys or %soft + low idle                -> CPU/kernel/IRQ bound
 NIC near line rate OR retrans/drops rising   -> NETWORK bound
 swap activity (si/so) / low free + paging     -> MEMORY bound
 low util everywhere but slow                  -> LOCK/queue/backpressure/remote
```

## 3. CPU

| Mode | Tool field | Meaning | Storage cause |
|------|-----------|---------|---------------|
| %usr | mpstat | user code | checksums, compression, app logic |
| %sys | mpstat | kernel | syscalls, copies, context switches |
| %soft | mpstat | softirq | network RX/TX processing, high pps |
| %iowait | mpstat | idle waiting on IO | disk-bound (not "CPU busy") |
| run queue | vmstat `r` | threads waiting for CPU | CPU saturation |

```bash
mpstat -P ALL 1            # find a single hot core (IRQ/softirq pinned?)
perf top                   # which functions burn CPU live
perf record -g -- sleep 10; perf report   # call-graph profile
```
- **Single hot core at 100% %soft** → network IRQ not spread (set RSS/RPS, IRQ
  affinity). Common in high-pps storage nodes.
- **High %sys with many context switches** (`vmstat cs`) → too many threads / sync
  IO; consider async (io_uring) — see storage stack file.
- **High %usr in crc/zlib** → checksum/compression is the cost; expected, but size
  CPU accordingly.

## 4. Memory, page cache, NUMA

```bash
free -h
cat /proc/meminfo | grep -E 'Dirty|Writeback|Cached'
numastat -m                 # per-NUMA-node memory
numactl --hardware          # node topology + distances
```
- **Page cache vs working set:** if the dataset fits in cache, you're benchmarking
  DRAM. For device tests use `--direct=1` (fio) and size dataset > RAM.
- **Dirty page buildup** (`Dirty`/`Writeback` high) → writeback can't keep up;
  bursty write latency. Tune `vm.dirty_ratio`/`dirty_background_ratio` or fix the
  device.
- **NUMA:** remote-node memory/IO adds latency. Pin workers to the NUMA node of the
  NVMe/NIC (`numactl --cpunodebind=0 --membind=0`). Check `numastat` for
  cross-node traffic. Critical for high-IOPS NVMe and RDMA.
- **Memory bandwidth** can be the ceiling on copy-heavy paths; measure with
  `perf stat -e ...` or Intel MLC. Zero-copy (RDMA/GDS) exists to avoid this.

## 5. Disk

```bash
iostat -xz 1
```
Key columns:
| Column | Meaning | Red flag |
|--------|---------|----------|
| `%util` | time device had IO in flight | ~100% (busy, but NVMe can be 100% and fine) |
| `r/s w/s` | IOPS | vs expected |
| `rkB/s wkB/s` | bandwidth | vs device spec |
| `await` | avg latency incl queue (ms) | rising = saturated |
| `r_await/w_await` | per-direction latency | writes slow? |
| `aqu-sz` | avg queue depth | high + high await = saturation |

```bash
# deeper: per-IO tracing
blktrace -d /dev/nvme1n1 -o - | blkparse -i -    # full IO lifecycle
biolatency-bpfcc 5 1            # latency histogram (bcc/eBPF)
biosnoop-bpfcc                  # per-IO snoop with pid
```
- **Note on NVMe:** `%util` is misleading for multi-queue devices (it's based on
  any IO in flight). Trust `await` + `aqu-sz` + IOPS vs spec instead.
- **High `await`, low IOPS** → device or path saturated, or single-queue limited.
- **w_await >> r_await** → write path issue (GC, journaling, sync).

## 6. Network

```bash
sar -n DEV 1                 # per-NIC throughput + %ifutil
sar -n EDEV 1                # NIC errors/drops
ss -ti                       # per-socket: retrans, rtt, cwnd
netstat -s | grep -iE 'retrans|drop|prune|overflow'
ethtool -S eth0 | grep -iE 'drop|err|pause|pfc'   # NIC + RoCE health
```
- **Near line rate** → bandwidth-bound; scale out or use larger IO.
- **Retransmits / drops rising** → congestion/incast; check switch + PFC.
- **RoCE pause frames** → lossless misconfig (see RDMA file).
- **incast**: many→one; watch receiver drops and tail spikes as senders scale.

## 7. Lock contention, queues, backpressure

These are the "everything looks idle but it's slow" cases:
```bash
perf record -g -- sleep 10; perf report   # look for spinlock/mutex in stacks
perf lock record / report                  # kernel lock contention
# offcpu analysis: where threads block (eBPF)
offcputime-bpfcc -p <pid> 10
```
- **Lock contention:** CPU not maxed, latency high, threads blocked on a mutex /
  hot shard. Common with **hot keys** (Zipfian) → one shard's lock serializes.
- **Queue buildup / backpressure:** offered load > service rate → queues grow →
  latency climbs unboundedly (open-loop reveals this; closed-loop hides it via
  self-throttle). Little's Law: measured concurrency > configured = queueing
  downstream.
- **Tail-latency amplification:** a request fanning out to N backends inherits the
  worst of N; fix the slow backend or add hedged/speculative requests.

```
 backpressure picture:
   offered ----> [ queue grows ] ----> service (saturated)
   latency = time in queue + service; queue time dominates at saturation
```

## 8. Worked walkthrough A: "S3 GET throughput plateaus below NIC line rate"

```
 Symptom: warp GET tops out at 6 GB/s; NIC is 100 GbE (~12 GB/s).
 USE pass:
   CPU: mpstat shows core 3 at 100% %soft, others idle  <-- suspect
   Disk: await low, NVMe not saturated
   Net:  sar -n DEV shows 6 GB/s, well under line rate
 Drill: all RX IRQs landing on one core (no RSS spread).
 Hypothesis: single-core softirq is the ceiling.
 Fix: spread IRQs (set_irq_affinity / enable RSS+RPS), re-run.
 Result: throughput climbs to ~11 GB/s, %soft spread across cores. Confirmed.
```

## 9. Worked walkthrough B: "KVCache read P99 spikes under load"

```
 Symptom: P50 fine (200us), P99 jumps to 8ms at high concurrency.
 USE pass:
   Disk: iostat await rises with aqu-sz climbing  <-- saturation
   biolatency histogram: bimodal - a slow mode at ~8ms
   Net: clean. CPU: fine.
 Drill: blktrace shows the slow IOs queue behind a burst of writes.
 Hypothesis: write bursts (KV population) head-of-line block reads.
 Fix: prioritize reads / separate read+write queues / coalesce writes
      (sequentialize small page writes, see storage stack file).
 Result: P99 drops to ~600us; read/write isolation holds the tail. Confirmed.
```

## 10. Worked walkthrough C: "Throughput drops on a multi-socket box"

```
 Symptom: same workload, lower IOPS on a 2-socket server than 1-socket.
 USE pass: CPU not maxed, disk not saturated.
 Drill: numastat shows heavy cross-node memory traffic; NVMe on node0,
        worker threads scheduled on node1.
 Fix: numactl --cpunodebind=0 --membind=0 to colocate with the NVMe/NIC.
 Result: IOPS back up; cross-node traffic ~0. NUMA locality was the issue.
```

## 11. Tool cheat-sheet

| Layer | Tools |
|-------|-------|
| Overview | `top`/`htop`, `uptime`, `dstat` |
| CPU | `mpstat`, `perf top/record`, `pidstat` |
| Memory/NUMA | `free`, `vmstat`, `numastat`, `numactl`, `/proc/meminfo` |
| Disk | `iostat -xz`, `blktrace`, `biolatency`, `biosnoop` |
| Network | `sar -n DEV/EDEV`, `ss -ti`, `netstat -s`, `ethtool -S`, `nicstat` |
| Latency/blocking | `perf`, `bpftrace`, `offcputime`, `funclatency` |
| Locks | `perf lock`, `bpftrace` |

### bpftrace one-liners
```bash
# block IO latency histogram
bpftrace -e 'tracepoint:block:block_rq_complete { @us = hist(args->...); }'
# syscall read latency for a pid
bpftrace -e 'tracepoint:syscalls:sys_enter_read /pid==PID/ { @t[tid]=nsecs; }
             tracepoint:syscalls:sys_exit_read /@t[tid]/ {
               @ns=hist(nsecs-@t[tid]); delete(@t[tid]); }'
```

## 11b. Worked walkthrough D: "RDMA storage P99 tail under incast"

```
 Symptom: aggregate BW fine, but P99 read latency spikes when 64 clients hit 1 node.
 USE pass: CPU ok, NVMe await ok, NIC BW under line rate.
 Drill: ethtool -S shows rising rx_discards and PFC pause frames on the target NIC.
 Hypothesis: incast -> switch/NIC buffer overflow -> PFC pauses -> tail spikes.
 Fix: tune ECN/PFC thresholds, enable DCQCN, or cap per-client concurrency.
 Result: pause frames drop, P99 recovers. Root cause was fabric, not storage.
```
(See `../storage-protocols-media/02-rdma-gds-networking.md` for the network side.)

## 11c. The "it's slow but everything looks idle" playbook

```
 1. offcputime-bpfcc -> where are threads blocking? (lock? IO? network recv?)
 2. perf lock / mutex contention -> hot-key or shard lock?
 3. check downstream: is a remote node / dependency the real bottleneck?
 4. Little's Law: measured concurrency > configured? -> queueing somewhere
 5. check timeouts/retries inflating latency without saturating any resource
```

## 12. Common pitfalls

- **Trusting NVMe `%util`** — multi-queue makes it ~100% easily; use await/aqu-sz.
- **Confusing %iowait with CPU-bound** — iowait is *idle waiting on IO*, a disk
  signal, not CPU saturation.
- **Looking only at averages in iostat** — a 1s average hides sub-second bursts;
  use blktrace/biolatency for the real distribution.
- **Ignoring NUMA** on multi-socket boxes → mysterious throughput loss.
- **Single hot core hidden by aggregate CPU%** — always `mpstat -P ALL`.
- **Changing multiple knobs** to "fix" it → can't prove causality.
- **Stopping at the first saturated resource** when there are two — re-measure
  after each fix.

## Interview soundbites

- "I run USE across CPU, memory, disk, network, and locks, then follow *saturation*
  not utilization — a resource at 60% with a growing queue is the bottleneck, one
  at 100% with no queue often isn't."
- "For NVMe I distrust iostat %util because multi-queue pins it near 100%; I read
  await, aqu-sz, and IOPS-vs-spec, and I use biolatency/blktrace for the real
  distribution."
- "A classic storage-node ceiling is a single core at 100% softirq because RX IRQs
  aren't spread — `mpstat -P ALL` finds it and RSS/IRQ affinity fixes it."
- "When P99 spikes but P50 is fine, I look for head-of-line blocking — write bursts
  queuing in front of reads — and fix it with read/write isolation or write
  coalescing."
- "On multi-socket boxes I always check numastat; colocating worker threads with
  the NVMe and NIC node via numactl often recovers lost throughput for free."
- "Backpressure only shows up under open-loop load — closed-loop tools
  self-throttle and hide the queue blowup — and Little's Law tells me when measured
  concurrency exceeds what I configured, meaning something downstream is queuing."
