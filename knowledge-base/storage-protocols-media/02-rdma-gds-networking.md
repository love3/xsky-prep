# RDMA, GPUDirect Storage & the Network as a Bottleneck

For AI-Infra distributed storage the **network is part of the storage device**.
RDMA and GPUDirect collapse the data path so NVMe bytes reach GPU memory with
minimal CPU involvement. This file covers the mechanics, the XSKY usrbio / 
Shared-Everything angle, and how to baseline and fault-inject the fabric.

## 1. Why the network is a storage bottleneck

In a disaggregated/Shared-Everything cluster, a read may traverse:
```
 GPU node ----network----> storage node ----NVMe----> SSD
   (compute)                  (data)
```
The fabric's **bandwidth**, **latency**, and **congestion behavior** can dominate
end-to-end P99 more than the SSD itself. Four failure modes to know:

| Phenomenon | What happens | Symptom in tests |
|-----------|--------------|------------------|
| Bandwidth ceiling | Link saturates (e.g. 100/200/400 GbE) | Throughput plateaus below SSD aggregate |
| Latency floor | Switch hops + serialization | P50 can't go below fabric RTT |
| Incast | Many senders → one receiver, buffer overflow | Sudden tail-latency spikes, drops |
| Congestion | Shared links, no flow control | Retransmits, jitter, PFC pauses |

## 2. RDMA fundamentals

RDMA (Remote Direct Memory Access) lets one machine's NIC read/write another
machine's memory **without involving the remote CPU or OS kernel** on the data path.

```
 Traditional TCP:  app -> socket -> kernel TCP -> NIC -> wire ->
                   NIC -> kernel TCP -> socket -> app   (copies + CPU + IRQ)

 RDMA:             app posts WR -> NIC --(DMA from registered mem)--> wire ->
                   remote NIC --(DMA to registered mem)--> done
                   (kernel bypass, zero-copy, remote CPU untouched for one-sided)
```

### Verbs (the RDMA API)
- **Queue Pair (QP):** send queue + receive queue (analogous to NVMe QP).
- **Completion Queue (CQ):** completions polled by the app.
- **Memory Region (MR):** memory registered/pinned so the NIC can DMA it; yields
  local + remote keys (lkey/rkey).
- **Work Request (WR):** posted to a QP (SEND, RECV, RDMA READ, RDMA WRITE).

### One-sided vs two-sided
| Type | Ops | Remote CPU involved? |
|------|-----|----------------------|
| Two-sided | SEND / RECV | Yes (must post RECV) |
| One-sided | RDMA READ / RDMA WRITE | **No** — initiator does it all with the rkey |

One-sided RDMA READ/WRITE is the magic: a storage client can pull/push bytes from
a server's registered buffer with zero remote CPU cost — ideal for a data service.

### Transport types
| Type | Reliability | Connection | Use |
|------|-------------|-----------|-----|
| RC (Reliable Connected) | reliable, ordered | 1:1 QP | Storage, RDMA READ/WRITE |
| UC (Unreliable Connected) | unreliable | 1:1 | rare |
| UD (Unreliable Datagram) | unreliable, datagram | 1:many | discovery, some MPI/NCCL patterns |

Storage data paths use **RC** (you need reliability + one-sided ops).

## 3. InfiniBand vs RoCE

| | InfiniBand (IB) | RoCE v2 |
|---|-----------------|---------|
| Fabric | Dedicated IB switches + HCAs | Standard Ethernet + RDMA NICs |
| Flow control | Credit-based, lossless by design | Needs PFC (Priority Flow Control) / ECN for lossless |
| Cost/ops | Higher, specialized | Reuses Ethernet skills/gear |
| Latency | Lowest | Very low, slightly behind IB |
| Risk | Mature | Misconfigured PFC/ECN → pause storms, head-of-line blocking |

**Test-critical:** RoCE correctness depends on a **lossless Ethernet** config
(PFC + ECN + sufficient buffers). A huge fraction of "RDMA is slow/unstable" issues
are PFC/ECN misconfig causing pause frames or drops under incast. Always check
`ethtool -S`, PFC counters, and ECN marks when RoCE tail latency misbehaves.

## 4. GPUDirect RDMA and GPUDirect Storage (GDS)

```
 Without GPUDirect (bounce path):
   NVMe --DMA--> host DRAM --copy--> GPU memory      (extra copy, CPU, latency)

 GPUDirect RDMA:
   remote NIC --DMA--> GPU memory directly           (no host DRAM bounce)

 GPUDirect Storage (GDS):
   NVMe / NVMe-oF --DMA--> GPU memory directly       (no host DRAM bounce)
```

- **GPUDirect RDMA:** NIC DMAs straight into/out of GPU memory (peer-to-peer over
  PCIe/NVLink). Used by NCCL and by RDMA storage clients feeding GPUs.
- **GPUDirect Storage (GDS):** the `cuFile` API lets a GPU read files/objects from
  (local or fabric) NVMe directly into GPU memory, bypassing the host CPU bounce
  buffer. This is the key to feeding KVCache/weights into GPUs at full speed.

### XSKY usrbio
XSKY's **usrbio** is a user-space block IO interface that delivers data **directly
into GPU memory**, aligning with the GDS model — the goal is NVMe → GPU with no
host-DRAM copy and minimal CPU. Combined with **Shared-Everything + RDMA**, any GPU
node can pull KVCache blobs from any storage node at near-local latency.

```
 +-----------+      RDMA / RoCE / IB fabric      +-----------+
 | GPU node  |<================================>| storage   |
 |  GPU mem  |   usrbio / GDS one-sided READ     |  NVMe L3  |
 +-----------+   data lands in GPU memory        +-----------+
       \__________ no host DRAM bounce ___________/
```

## 5. NCCL (context)

NCCL (NVIDIA Collective Communications Library) does GPU-to-GPU collectives
(all-reduce, all-gather) used in training/inference. It rides GPUDirect RDMA over
IB/RoCE. You won't test NCCL itself as a storage engineer, but you must understand
that **NCCL traffic shares the fabric with storage traffic** — collective bursts
can cause incast/congestion that hurts storage P99, and vice versa. QoS/isolation
between compute and storage traffic is a real test scenario.

## 6. The end-to-end KVCache read path (tie it together)

```
 vLLM needs KVCache block
   -> client issues one-sided RDMA READ (usrbio/GDS)
   -> storage NVMe L3 tier serves bytes
   -> bytes DMA directly into GPU memory
   -> TTFT (time to first token) improves vs recompute or cold tier
```
Latency budget to reason about: `RDMA RTT + NVMe service time + queueing`.
Your job: prove the P95/P99 of this path under realistic concurrency and that it
degrades gracefully under fabric stress.

## 7. How to TEST: baselining the fabric (perftest)

The `perftest` suite (`ib_*`) gives you ground-truth bandwidth/latency independent
of the storage stack — always establish this baseline first.

```bash
# Bandwidth (RDMA WRITE), server then client
# server:
ib_write_bw -d mlx5_0 -i 1 -F
# client:
ib_write_bw -d mlx5_0 -i 1 -F <server_ip> --report_gbits

# Latency (RDMA WRITE)
# server: ib_write_lat -d mlx5_0 -F
# client: ib_write_lat -d mlx5_0 -F <server_ip>

# RDMA READ bandwidth (one-sided read, storage-relevant)
ib_read_bw -d mlx5_0 -F <server_ip> --report_gbits
```
Other tools: `ib_send_bw/lat`, `ib_read_lat`, `qperf`, `nvme connect` + fio for
NVMe-oF, `nccl-tests` for collective bandwidth.

### Verify the RDMA/RoCE environment
```bash
ibstat                    # HCA/port state, link up, rate
ibv_devinfo              # device caps, max QP, MTU
rdma link show           # rdma-core link state
show_gids                # RoCE: GID/RoCEv2 index to use
ethtool -S enp1s0 | grep -iE 'pause|pfc|prio|drop|ecn'   # RoCE health
```

### NVMe-oF over RDMA quick check
```bash
nvme discover -t rdma -a <target_ip> -s 4420
nvme connect -t rdma -a <target_ip> -s 4420 -n <nqn>
fio --name=nof --filename=/dev/nvme2n1 --ioengine=io_uring --direct=1 \
    --rw=randread --bs=4k --iodepth=64 --numjobs=4 --runtime=30 --time_based
```

## 8. How to TEST: network fault injection

Use `tc netem` to inject latency/loss/jitter and observe storage P99 response.
(Note: classic `netem` shapes the kernel TCP path; for true RDMA/RoCE you often
inject at the switch, with PFC/ECN tweaks, or impair the NVMe/TCP fallback path.)

```bash
# Add 200us latency + jitter on the storage NIC (TCP/NVMe-TCP path)
sudo tc qdisc add dev eth0 root netem delay 200us 50us distribution normal
# Add 1% packet loss
sudo tc qdisc change dev eth0 root netem loss 1%
# Bandwidth cap to simulate congestion / a busy link
sudo tc qdisc add dev eth0 root tbf rate 10gbit burst 32kbit latency 50ms
# Remove
sudo tc qdisc del dev eth0 root
```

### Incast experiment
```
 N client nodes simultaneously read from 1 storage node:
   - ramp N: 1, 8, 32, 64
   - watch: aggregate BW, P99 latency, NIC drops, PFC pause counters
   - find N where tail latency knee occurs (incast collapse)
```

### Partition / blackhole
```bash
# Drop all traffic to a peer to simulate network partition
sudo iptables -A INPUT  -s <peer_ip> -j DROP
sudo iptables -A OUTPUT -d <peer_ip> -j DROP
# ... observe failover / timeout behavior, then:
sudo iptables -D INPUT  -s <peer_ip> -j DROP
sudo iptables -D OUTPUT -d <peer_ip> -j DROP
```

## 9. Metrics to capture for the fabric

| Metric | Tool | Why |
|--------|------|-----|
| Link rate / state | `ibstat`, `ethtool` | Confirm you're on the fast fabric |
| BW (Gb/s) | `ib_*_bw`, `sar -n DEV` | Ceiling and utilization |
| RTT / latency | `ib_*_lat`, `qperf` | Latency floor |
| Retransmits | `ss -ti`, `netstat -s` | Congestion/loss (TCP paths) |
| PFC pause / ECN marks | `ethtool -S` | RoCE lossless health |
| Drops / discards | `ethtool -S`, switch counters | Incast/buffer overflow |

## 10. Common pitfalls

- **Misconfigured PFC/ECN on RoCE** → pause storms / drops; looks like a storage
  bug, is a network bug. Always check pause counters first.
- **MTU mismatch** between hosts/switch (e.g. one side not jumbo) tanks RDMA BW.
- **Wrong GID index** for RoCEv2 → connection failures or v1/v2 mismatch.
- **Memory registration cost** ignored: pinning/registering MRs is expensive;
  benchmark steady-state, not the registration ramp.
- **netem doesn't impair true RDMA** (hardware offload bypasses the qdisc) — to
  fault-inject real RDMA you act at the switch or impair the fallback path.
- **Forgetting GPUDirect prerequisites** (peer-to-peer/ACS settings, nvidia-fs,
  matching NIC↔GPU PCIe topology) → GDS silently falls back to the bounce path,
  and your "GDS" benchmark is really the slow path. Verify with `gdscheck`.
- **Sharing fabric with NCCL** during a storage test without accounting for
  collective bursts → noisy, non-reproducible P99.

## Interview soundbites

- "In a Shared-Everything AI-Infra cluster the network is part of the storage
  device, so I baseline the fabric with perftest (`ib_read_bw`/`ib_write_lat`)
  before I trust any end-to-end storage number."
- "One-sided RDMA READ/WRITE lets a client move bytes from a server's registered
  memory with zero remote CPU — that's the foundation for a low-CPU storage data
  path, and it's why XSKY usrbio can land data straight in GPU memory."
- "GPUDirect Storage removes the host-DRAM bounce so NVMe bytes DMA directly into
  GPU memory; I always verify GDS is actually engaged with gdscheck, because it
  silently falls back to the slow path on a topology/ACS misconfig."
- "Most 'RDMA is unstable' incidents on RoCE are really PFC/ECN or MTU misconfig
  causing pause storms or drops, so my first move under bad tail latency is to read
  the pause and ECN counters, not the storage logs."
- "Incast is the classic distributed-storage tail killer — many readers, one target,
  buffer overflow — so I ramp client count to find the collapse knee and watch NIC
  drops and PFC pauses, not just average bandwidth."
- "Storage and NCCL collectives share the fabric, so I test QoS isolation: a
  training all-reduce burst should not blow the storage P99 SLA, and I reproduce it
  deterministically by controlling when collectives fire."
