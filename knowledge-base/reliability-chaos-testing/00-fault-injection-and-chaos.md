# Fault Injection & Chaos Engineering

Distributed storage is a machine for surviving failure. Chaos engineering makes
failure a **controlled experiment** instead of a 3am incident. This file covers the
principles, a fault taxonomy mapped to the XSKY JD, the injection toolbox, and how
to design a campaign.

## 1. Principles

| Principle | Meaning | Practical rule |
|-----------|---------|----------------|
| Steady-state hypothesis | Define "healthy" as measurable output (SLO, zero data loss) before injecting | Pick metrics: P99, error rate, integrity check pass |
| Blast radius | Limit the scope of an experiment | Start on 1 node / 1 shard / a canary, not the whole cluster |
| Vary real-world events | Inject faults that actually happen | Node down, disk slow, partition — from the taxonomy |
| Run in production-like env | Synthetic envs hide emergent behavior | Mirror scale, data, topology as close as possible |
| Automate + continuous | A survived fault must stay survived | Turn each experiment into a regression gate |
| Minimize/contain harm | Always have a stop button | Auto-abort if blast radius / SLO breach exceeds bound |

```
 steady state ---(inject fault)---> perturbed ---(recovery)---> steady state
      |                                  |                            |
   metrics OK                  SLO may dip but                 metrics back,
   integrity OK                NO data loss/corruption         NO data loss
```

The hypothesis is **"the system maintains steady state despite this fault."** You
are trying to *disprove* it.

## 2. Fault taxonomy (mapped to the JD)

| Fault category | Real cause | What it stresses | JD term |
|----------------|-----------|------------------|---------|
| Node failure (crash/kill/power) | hardware, OOM, panic | failover, quorum, rebuild | 节点故障 |
| Network jitter / latency | congestion, bad NIC | timeouts, tail latency, retries | 网络抖动 |
| Network partition (split) | switch/cable, ISL down | split-brain prevention, quorum | 网络分区 |
| Disk failure | dead SSD/HDD | rebuild, EC reconstruct, redundancy | 磁盘故障 |
| Slow disk (gray failure) | dying drive, GC stall | tail latency, blacklist/eject logic | 慢盘 |
| Data corruption / bit-rot | media, firmware, cosmic | scrub, checksum, self-heal | 静默数据损坏 |
| Scale up / down | capacity ops | rebalance, data movement correctness | 扩缩容 |
| Rolling upgrade | version rollout | mixed-version compat, no downtime | 滚动升级 |
| Active/standby switch | HA failover | switch time, no data loss, no dual-master | 主备切换 |
| Data migration | rebalance, tiering | correctness during move, perf impact | 数据迁移 |
| Resource exhaustion | leak, runaway | OOM, fd exhaustion, disk full | (long-stability) |
| Clock skew | NTP drift | leases, ordering, cert validity | (correctness) |

### Gray failures matter most
The dangerous failures aren't clean crashes — they're **gray**: a slow disk that's
not dead, a NIC dropping 0.5% of packets, a node that's up but GC-stalled. These
break SLOs while health checks say "green." Always include slow/partial faults, not
just kill -9.

## 3. Injection toolbox

### Network: tc / netem (latency, jitter, loss, reorder)
```bash
# Latency + jitter (normal distribution)
sudo tc qdisc add dev eth0 root netem delay 100ms 20ms distribution normal
# Packet loss
sudo tc qdisc change dev eth0 root netem loss 2%
# Duplication / reorder / corruption
sudo tc qdisc change dev eth0 root netem duplicate 1% reorder 25% 50% corrupt 0.1%
# Bandwidth cap (congestion sim) via tbf
sudo tc qdisc add dev eth0 root tbf rate 1gbit burst 32kbit latency 50ms
# Always clean up
sudo tc qdisc del dev eth0 root
```

### Network: iptables (partition / blackhole / one-way)
```bash
# Full partition from a peer
sudo iptables -A INPUT  -s 10.0.0.5 -j DROP
sudo iptables -A OUTPUT -d 10.0.0.5 -j DROP
# Asymmetric (one-way) partition - nasty, exposes timeout/assumption bugs
sudo iptables -A INPUT -s 10.0.0.5 -j DROP    # only block inbound
# Block a specific port (e.g. replication) to isolate a subsystem
sudo iptables -A INPUT -p tcp --dport 7777 -j DROP
# remove with -D ... (or iptables -F to flush, carefully)
```

### Network proxy: toxiproxy (programmable, app-level)
```bash
# Run toxiproxy, route client through it, then add "toxics" via API/CLI
toxiproxy-cli create redis -l 127.0.0.1:16379 -u 127.0.0.1:6379
toxiproxy-cli toxic add redis -t latency -a latency=500 -a jitter=100
toxiproxy-cli toxic add redis -t timeout -a timeout=3000   # cut connection
toxiproxy-cli toxic add redis -t bandwidth -a rate=1000     # KB/s cap
toxiproxy-cli toxic remove redis -n <toxic-name>
```
Great for your demos: inject latency/timeouts between the KVCache client and Redis,
or between an S3 client and MinIO, deterministically.

### Process / node: kill, stop, pause
```bash
kill -9 <pid>        # hard crash (SIGKILL) - tests crash recovery
kill -STOP <pid>     # freeze process (gray failure / GC-stall sim); kill -CONT resumes
# whole node: power off VM, `reboot -f`, or cut its network (iptables) for "node down"
```
`kill -STOP` is underused and powerful — it simulates a hung/stalled node that's
"up" but unresponsive, exposing health-check and timeout assumptions.

### CPU / memory pressure: stress-ng, cgroups
```bash
stress-ng --cpu 8 --vm 4 --vm-bytes 2G --timeout 120s     # CPU + mem pressure
# Constrain a service via cgroup v2 to simulate starvation
echo 200000 100000 > /sys/fs/cgroup/mygrp/cpu.max          # 2 cores worth
echo 2G > /sys/fs/cgroup/mygrp/memory.max                  # mem cap -> OOM test
```

### Disk faults: dmsetup, dm-flakey, dm-delay, blkdiscard, fault injection
```bash
# dm-delay: add latency to a device (slow-disk sim)
echo "0 $(blockdev --getsz /dev/nvme1n1) delay /dev/nvme1n1 0 50" \
  | dmsetup create slowdisk      # 50ms read delay
# dm-flakey: periodically drop/error IO (intermittent disk fault)
echo "0 $SZ flakey /dev/nvme1n1 0 5 5" | dmsetup create flaky   # up5s/down5s
# dm-dust / dm-error: return errors for specific sectors (bad-sector sim)
# blkdiscard: wipe a region (data loss sim - DESTRUCTIVE)
sudo blkdiscard /dev/nvme2n1
# Linux fault injection framework for block IO errors:
echo 1 > /sys/block/nvme1n1/io-timeout   # (driver-specific knobs vary)
dmsetup remove slowdisk                  # cleanup
```

### Data corruption / bit-rot
```bash
# Flip bytes in a backing file or raw device region (then verify scrub catches it)
dd if=/dev/urandom of=/dev/nvme2n1 bs=1 count=64 seek=1048576 conv=notrunc
# Better: target a known object's backing extent, then read & expect checksum error
```

### Clock skew
```bash
sudo date -s "+5 minutes"          # jump clock (lease/cert/ordering tests)
sudo timedatectl set-ntp false     # stop NTP first
# In containers: libfaketime, or Chaos Mesh TimeChaos
```

### Kubernetes-native: Chaos Mesh
Declarative CRDs for pod-kill, network-delay/partition, IO-fault (via fuse/chaosfs),
stress, time skew, kernel fault. Example NetworkChaos:
```yaml
apiVersion: chaos-mesh.org/v1alpha1
kind: NetworkChaos
metadata: { name: partition-storage }
spec:
  action: partition
  mode: all
  selector: { labelSelectors: { app: xeos-osd } }
  direction: both
  duration: "60s"
```
And IOChaos for disk latency/fault on a path, PodChaos for kill/failure. Ideal when
the system under test runs on k8s; ties experiments to a controller with automatic
revert after `duration`.

## 4. Tool selection guide

| Need | Tool |
|------|------|
| Latency/loss/jitter on a host | tc/netem |
| Partition / blackhole / asymmetric | iptables |
| App-level, scriptable, per-connection | toxiproxy |
| Slow/flaky/error disk | dmsetup (dm-delay/flakey/dust) |
| Destructive data loss / corruption | blkdiscard / dd (careful!) |
| CPU/mem starvation, OOM | stress-ng, cgroups |
| Hung-but-up node | kill -STOP |
| Hard crash | kill -9 / power off |
| Clock skew | date / libfaketime / Chaos Mesh TimeChaos |
| k8s-native, declarative, auto-revert | Chaos Mesh |

## 5. Designing a fault-injection campaign

```
 For each fault F in taxonomy:
   1. steady-state hypothesis: "SLO holds; zero data loss/corruption"
   2. preconditions: load running (workload model), integrity oracle armed
   3. inject F (single, bounded blast radius), record start time
   4. observe DURING: SLO dip magnitude, error spike, does it self-heal?
   5. remove F, observe recovery: time to steady state (-> RTO)
   6. observe AFTER: run full integrity/consistency check (-> RPO, no corruption)
   7. record: survived? recovery time? data loss? -> regression gate
 Then: combinations (e.g. disk slow + node down), and scale (N faults).
```

### Matrix example (campaign)
| Fault | Blast | Inject | Expected | Pass criteria |
|-------|-------|--------|----------|---------------|
| OSD node kill | 1 of N | kill -9 | rebuild starts, IO continues | P99<2× SLO, 0 data loss, rebuild < RTO |
| Slow disk | 1 disk | dm-delay 100ms | disk ejected/blacklisted | tail recovers, no stuck IO |
| Partition | 1 node | iptables | no split-brain, quorum holds | no dual-master, consistent after heal |
| Bit-rot | 1 object | dd flip | scrub detects + self-heals | checksum error caught, repaired |
| Rolling upgrade | per node | upgrade loop | no downtime, mixed-version OK | SLO holds, 0 errors |

### Combine with steady-state + integrity oracle (your demo)
```
 [load gen: warp/memtier] --> [SUT: MinIO / Redis cluster] 
        |                            ^
        |                            | inject (toxiproxy/tc/kill)
        v                            |
 [integrity oracle: checksums, RAW checks, linearizability log]
        |
        v
 assert: SLO held (or degraded within bound) AND integrity intact AND recovered<RTO
```

## 5b. Safe teardown pattern (always clean up)

```bash
#!/usr/bin/env bash
set -euo pipefail
cleanup() {
  sudo tc qdisc del dev eth0 root 2>/dev/null || true
  sudo iptables -D INPUT  -s 10.0.0.5 -j DROP 2>/dev/null || true
  sudo iptables -D OUTPUT -d 10.0.0.5 -j DROP 2>/dev/null || true
  sudo dmsetup remove slowdisk 2>/dev/null || true
}
trap cleanup EXIT          # runs even on error / Ctrl-C
# ... inject fault, observe, assert ...
```
Leftover impairments are the #1 cause of "flaky" follow-on tests; the trap makes
every experiment idempotent.

## 5c. Combining faults (compound experiments)

Real incidents are rarely a single fault. After single-fault coverage, combine:
```
 slow disk + node down      -> rebuild onto already-degraded capacity
 partition + rolling upgrade -> mixed version AND split brain risk
 incast + disk GC stall      -> tail amplification stacked
```
Escalate gradually; a compound experiment that breaks steady state is a high-value
finding. Keep blast radius bounded even when combining.

## 6. Common pitfalls

- **No steady-state baseline** → you can't tell if the fault actually mattered.
- **Blast radius too big** on first run → you take down the test cluster and learn
  nothing specific.
- **Only clean crashes (kill -9)**; skipping gray failures (slow disk, kill -STOP,
  partial loss) — gray failures are where real bugs hide.
- **Forgetting cleanup** → leftover tc/iptables/dmsetup rules poison later runs.
  Always tear down (`tc qdisc del`, `iptables -D`, `dmsetup remove`), ideally in a
  trap/finally.
- **netem doesn't impair hardware-offloaded RDMA** → inject at switch or on the
  fallback path for true RDMA.
- **No integrity check after recovery** → "it came back up" is not "no data was
  lost." Always verify data, not just liveness.
- **Asymmetric partitions ignored** — one-way drops expose timeout assumptions that
  symmetric partitions don't.
- **Not automating** → a one-off manual chaos test rots; make it a regression gate.

## Interview soundbites

- "Chaos engineering is a controlled experiment: I state a steady-state hypothesis
  in measurable SLO terms, bound the blast radius, inject one real-world fault, and
  try to *disprove* that the system stays healthy — then verify integrity, not just
  liveness, on recovery."
- "The faults that find bugs are gray, not clean — a slow disk via dm-delay, a hung
  node via kill -STOP, an asymmetric partition via one-way iptables drops — because
  health checks say green while SLOs break."
- "My toolbox maps to the layer: tc/netem for latency-loss, iptables for partitions,
  toxiproxy for scriptable per-connection faults, dmsetup dm-delay/flakey for disk,
  cgroups/stress-ng for starvation, and Chaos Mesh when it's on k8s with auto-revert."
- "I always pair injection with an integrity oracle running throughout, so I can
  assert zero data loss/corruption and bound the recovery time as an RTO check."
- "Cleanup is part of correctness — leftover tc or dmsetup rules silently poison the
  next run, so teardown lives in a trap/finally and every experiment is idempotent."
- "Every survived fault becomes an automated regression gate; a reliability property
  that isn't continuously re-tested quietly regresses."
