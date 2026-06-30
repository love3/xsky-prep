# Linux & Networking for Storage Testers

Distributed storage performance and bugs live in the kernel IO path, the page
cache, NUMA topology, cgroup limits, and the network stack. A senior storage
tester reads `/proc` and `/sys`, drives `iostat`/`perf`/`blktrace`, and tunes TCP
and (often) RDMA. This file is the practical toolkit.

## The Linux block IO stack (data path)

```
   application (read/write/pwrite, O_DIRECT?)
        |
   VFS / page cache  <-- buffered IO caches here; O_DIRECT bypasses it
        |
   filesystem (xfs/ext4)  OR  raw block device (BlueStore uses raw!)
        |
   block layer / IO scheduler (none/mq-deadline/bfq/kyber)  <-- multi-queue (blk-mq)
        |
   device driver (NVMe/SCSI)
        |
   physical device (NVMe SSD / SAS HDD)
```

Key implication for storage testing: systems like Ceph BlueStore write to **raw
devices with O_DIRECT**, deliberately bypassing the page cache. So a benchmark
that benefits from page cache is *not* representative — control caching
explicitly.

### Buffered vs Direct IO

| | Buffered (page cache) | Direct (O_DIRECT) |
|---|---|---|
| Path | through page cache | bypasses page cache |
| Speed (repeat reads) | fast (cache hits) | always hits device |
| Durability | needs fsync to persist | still needs fsync for metadata |
| Use in storage SW | clients | storage engines (predictable, no double-cache) |

```bash
# Force cold cache before a read benchmark
sync; echo 3 > /proc/sys/vm/drop_caches
# fio direct vs buffered
fio --name=t --filename=/dev/nvme1n1 --direct=1 --rw=randread --bs=4k \
    --iodepth=64 --numjobs=4 --runtime=60 --time_based --group_reporting
```

### IO schedulers (blk-mq era)

| Scheduler | Best for |
|-----------|----------|
| `none` | fast NVMe/SSD (let device queue handle it) — common default for NVMe |
| `mq-deadline` | mixed, latency bounds, HDD/SATA SSD |
| `bfq` | desktop/interactive fairness |
| `kyber` | latency-targeted, fast multi-queue devices |

```bash
cat /sys/block/nvme0n1/queue/scheduler        # [none] mq-deadline kyber bfq
echo mq-deadline > /sys/block/sda/queue/scheduler
cat /sys/block/sda/queue/nr_requests          # queue depth
cat /sys/block/nvme0n1/queue/rotational       # 0 = SSD/NVMe
```

## /proc and /sys you actually use

```bash
/proc/diskstats                 # raw per-device IO counters (iostat reads this)
/proc/meminfo                   # MemFree, Cached, Dirty, Writeback
/proc/<pid>/io                  # per-process read/write bytes
/proc/<pid>/limits              # effective ulimits
/proc/sys/vm/dirty_ratio        # when writeback kicks in (write burst behavior)
/proc/sys/vm/swappiness         # set low for storage/DB hosts
/sys/block/<dev>/queue/...      # scheduler, nr_requests, max_sectors_kb, read_ahead_kb
/sys/devices/system/node/       # NUMA node topology
```

`vm.dirty_ratio` / `dirty_background_ratio` control how much dirty page cache
accumulates before forced writeback — a frequent cause of periodic latency
stalls under heavy buffered writes.

## File descriptors & ulimits (storage daemons need many)

OSDs, gateways, and DBs open thousands of files/sockets. `EMFILE: too many open
files` is a classic production incident.

```bash
ulimit -n                       # current soft limit
cat /proc/<pid>/limits | grep "open files"
ls /proc/<pid>/fd | wc -l       # actual fds in use
# Raise persistently (systemd unit):  LimitNOFILE=1048576
# or /etc/security/limits.conf:  ceph soft nofile 1048576
```
Test angle: drive a workload that opens many connections/files and assert the
service doesn't hit the limit; verify limits are actually applied (containers
have their own).

## NUMA (Non-Uniform Memory Access)

On multi-socket servers, memory attached to a remote socket is slower. High-perf
storage pins daemons/IRQs/NIC queues to the NUMA node local to the device.

```bash
numactl --hardware                 # nodes, distances
numastat -p <pid>                  # local vs remote memory hits
lscpu | grep NUMA
# Pin a process to node 0 CPUs + memory:
numactl --cpunodebind=0 --membind=0 ./storage_daemon
```
Test angle: compare throughput with vs without NUMA pinning; cross-NUMA NIC/disk
access can cost 20-40% on tail latency.

## cgroups (resource isolation — also how k8s limits work)

cgroups v2 controls CPU, memory, and **block IO** limits. Critical because
container limits and "noisy neighbor" tests rely on them.

```bash
# v2: limit block IO bandwidth for a cgroup
echo "259:0 rbps=10485760 wbps=10485760" > /sys/fs/cgroup/mygrp/io.max
echo "2G" > /sys/fs/cgroup/mygrp/memory.max
cat /sys/fs/cgroup/mygrp/io.stat
# memory pressure / OOM events:
cat /sys/fs/cgroup/mygrp/memory.events     # oom_kill count
```
Test angle: throttle IO/memory via cgroups to simulate constrained nodes and
verify the storage system degrades gracefully (backpressure, not crash).

## Core diagnostic tools (memorize these)

| Tool | What it shows | Storage use |
|------|---------------|-------------|
| `iostat -x 1` | per-device IOPS, throughput, await, %util, aqu-sz | disk saturation, latency |
| `sar` | historical CPU/mem/disk/net | post-mortem trends |
| `vmstat 1` | run queue, swap, IO wait, blocks in/out | overall health, swapping |
| `mpstat -P ALL 1` | per-CPU utilization, %iowait, %soft | IRQ/softirq imbalance |
| `top`/`htop` | per-process CPU/mem | hot daemons |
| `pidstat -d 1` | per-process disk IO | which process does the IO |
| `perf top`/`perf record` | CPU hotspots, on-CPU profiling | find hot functions |
| `blktrace`/`blkparse` | block-layer event trace | deep IO latency breakdown |
| `iotop` | per-process IO live | quick culprit |
| `ss -tanp` | sockets, states, queues | connection counts, Recv-Q/Send-Q |
| `ethtool` | NIC speed, ring, offloads, stats | NIC errors, link, drops |
| `tc` | traffic control / netem | inject latency/loss/bandwidth limits |
| `nstat`/`netstat -s` | TCP retransmits, drops | network health |

### Reading `iostat -x`
```
Device  r/s   w/s  rkB/s  wkB/s  await  r_await w_await aqu-sz %util
nvme0n1 5000  2000 80000  32000  0.45   0.40    0.55    3.2    62.0
```
- `await` = average IO latency (ms). Rising `await` with high `%util` = device
  saturated. `aqu-sz` = average queue depth (depth needed to saturate).
- For NVMe, `%util` can hit 100% without true saturation (parallel queues) —
  trust latency + IOPS more than %util.

### blktrace example
```bash
blktrace -d /dev/nvme0n1 -o - | blkparse -i -    # live block events
# Shows Q (queued) -> D (dispatched) -> C (completed) with timestamps
# => isolates where latency is added (queueing vs device service time)
```

## Networking for storage

Distributed storage IS network IO. Replication, recovery, and client traffic all
cross the wire.

### TCP tuning knobs
```bash
# Big-buffer, high-bandwidth-delay-product tuning
sysctl -w net.core.rmem_max=134217728
sysctl -w net.core.wmem_max=134217728
sysctl -w net.ipv4.tcp_rmem="4096 87380 134217728"
sysctl -w net.ipv4.tcp_wmem="4096 65536 134217728"
sysctl -w net.ipv4.tcp_congestion_control=bbr   # vs cubic
sysctl -w net.core.somaxconn=65535              # accept backlog
sysctl -w net.ipv4.tcp_tw_reuse=1
```
- **Bandwidth-Delay Product (BDP)** = bandwidth x RTT = the in-flight data the
  socket buffer must hold to saturate the link. Undersized buffers cap
  throughput on high-latency/high-bandwidth links.

### MTU / Jumbo frames
```bash
ip link set dev eth0 mtu 9000          # jumbo frames
ping -M do -s 8972 <peer>              # verify path MTU (8972 + 28 = 9000)
ethtool -k eth0 | grep -E "gso|tso|gro" # offloads
```
Jumbo frames (MTU 9000) reduce per-packet overhead for big storage transfers —
but every hop must support it or you get silent fragmentation/drops.

### Diagnosing network issues
```bash
ethtool -S eth0 | grep -Ei "drop|err|discard"   # NIC drops
ss -ti                                            # per-socket RTT, cwnd, retrans
nstat -az | grep -i retrans                       # TCP retransmits (loss indicator)
mtr <peer>                                         # path latency/loss
iperf3 -c <peer> -P 8                              # raw bandwidth baseline
```

### Injecting network faults (for tests)
```bash
tc qdisc add dev eth0 root netem delay 50ms 10ms loss 1%   # latency+jitter+loss
tc qdisc add dev eth0 root netem rate 100mbit              # bandwidth cap
tc qdisc del dev eth0 root                                  # clean up
```
Use this to test how replication/recovery and client latency behave under a
degraded network — a core distributed-storage test.

### RDMA context (high-performance storage / AI)
- **RDMA** (Remote Direct Memory Access): NIC writes directly to remote memory,
  bypassing the kernel TCP stack → ultra-low latency, low CPU. Flavors: InfiniBand,
  **RoCE** (RDMA over Converged Ethernet), iWARP.
- Used by NVMe-oF (RDMA), and increasingly by distributed storage and AI fabrics
  (KVCache transfer, GPUDirect).
- Tester awareness: RDMA needs lossless fabric (PFC/ECN for RoCE), and standard
  TCP tools don't see it — use `ibstat`, `ib_write_bw`, `perfquery`,
  `rdma link show`.
```bash
ibstat                          # HCA/port state
ib_write_bw / ib_read_bw        # RDMA bandwidth/latency micro-benchmarks
rdma link show
```

## How to TEST with this knowledge
- **Establish a baseline** with `fio` (direct IO) + `iperf3` before any system
  test, so you can attribute regressions to the device vs the software vs network.
- **Cold vs warm cache**: drop caches between runs; report both.
- **Saturation tests**: push IOPS/bandwidth until `await` climbs; record the knee.
- **Fault injection**: `tc netem` (network), cgroup `io.max` (disk throttle),
  device-mapper delay (slow disk) — then assert graceful degradation.
- **Resource-limit tests**: lower `ulimit -n`/cgroup memory and verify clean
  errors/backpressure, not crashes.

## Common pitfalls
- Benchmarking with hot page cache and calling it device performance.
- Trusting `%util=100%` on NVMe as "saturated" (it parallelizes — use latency).
- Forgetting containers have their own ulimits/cgroup limits (host `ulimit` lies).
- Jumbo frames enabled on one host but not the switch/peer → mysterious stalls.
- Ignoring NUMA: NIC and disk on different nodes than the daemon → tail latency.
- Undersized TCP buffers on high-BDP links capping replication throughput.
- Blaming "the network" when it's really disk fsync latency (and vice versa) —
  measure both.

## Interview soundbites
- "Storage engines like BlueStore use O_DIRECT to raw devices, so I never trust a
  page-cache-warm benchmark — I drop caches and use `fio --direct=1` to measure
  the real device."
- "On NVMe I read latency and IOPS, not `%util`, because multi-queue devices show
  100% util long before they're actually saturated; `iostat -x` await and
  `blktrace` tell the real story."
- "Distributed storage is network IO, so I baseline with `iperf3`, watch TCP
  retransmits via `nstat`/`ss -ti`, and size socket buffers to the
  bandwidth-delay product on high-latency links."
- "I inject faults with `tc netem` for the network and cgroup `io.max` or a
  dm-delay target for slow disks, then assert the system applies backpressure
  instead of crashing."
- "NUMA and IRQ pinning matter: a NIC or disk on the wrong NUMA node easily costs
  double-digit tail latency, so I pin daemons with `numactl` and verify with
  `numastat`."
- "For AI-infra fabrics I know RDMA/RoCE bypasses the kernel stack for low latency
  but needs a lossless fabric, and that I benchmark it with `ib_write_bw`, not
  iperf."
