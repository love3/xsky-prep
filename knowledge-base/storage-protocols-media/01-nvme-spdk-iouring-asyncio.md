# The High-Performance Local IO Stack

How a single node moves data between an application and NVMe SSDs as fast as the
hardware allows. This is where the **KVCache L3 NVMe tier** lives, and where most
of your fio benchmarking and queue-depth sweeps happen.

## 1. The stack, top to bottom

```
 Application (vLLM / KVCache engine / test harness)
        |
   +----+---------------------------+
   |    |                           |
 sync  async (libaio / io_uring)  user-space (SPDK)
 syscalls   |                       |
        VFS / page cache            | (bypasses kernel)
            |                       |
        block layer (bio, scheduler)|
            |                       |
        NVMe driver (kernel)    NVMe driver (user, polled)
            |                       |
        +---PCIe / NVMe queues------+
                   |
                NVMe SSD
```

Two ways to go fast: **(a)** use the kernel efficiently (io_uring, direct IO),
or **(b)** bypass the kernel entirely (SPDK, polled-mode user-space driver).

## 2. NVMe fundamentals: queues are everything

NVMe replaced the single-queue AHCI/SATA model with **up to 64K queues, each up to
64K deep**, processed in parallel. This is the structural reason NVMe does millions
of IOPS.

```
        Submission Queue (SQ)        Completion Queue (CQ)
 host -> [cmd][cmd][cmd]...  --->  device
                              <---  [cpl][cpl]...  -> host
   doorbell register tells device new commands are ready
```

- **Queue pair (QP):** one SQ + one CQ, typically one per CPU core → no lock
  contention, NUMA-local.
- **Queue depth (QD):** number of outstanding (in-flight) commands. Higher QD
  hides latency and saturates the device, up to a point.
- **Little's Law preview:** `outstanding IO = throughput × latency`. To hit a
  device's max IOPS you need enough QD to cover its service latency.

| QD | Behavior |
|----|----------|
| 1 | Latency-bound; measures raw round-trip; low IOPS |
| 4–32 | Climbing toward saturation |
| 64–256 | Usually near max IOPS for NVMe; latency rises |
| too high | Queueing delay dominates → tail latency explodes, no throughput gain |

## 3. NVMe-oF (NVMe over Fabrics)

Extends the NVMe queue model across a network (TCP, RDMA/RoCE/IB, FC). Same deep
multi-queue semantics, so a remote NVMe namespace behaves much like a local one.
- **NVMe/TCP:** works on any Ethernet, higher latency.
- **NVMe/RDMA (RoCE or IB):** kernel-bypass on the wire, lowest latency — the
  fabric of choice for AI-Infra. See `02-rdma-gds-networking.md`.

## 4. Sync vs async IO

| Model | API | Outstanding IO | Cost |
|-------|-----|----------------|------|
| Sync | `read()`/`write()`/`pread()` | 1 per thread | Need many threads for parallelism; context-switch heavy |
| POSIX AIO | `aio_read` | many | Often thread-pool emulated in glibc; weak |
| libaio | `io_submit`/`io_getevents` | many | Real kernel async, but only for `O_DIRECT`; quirky |
| io_uring | submission/completion rings | many | Modern, batched, low syscall overhead, buffered+direct |
| SPDK | user-space poll | many | No syscalls/interrupts at all; burns a core polling |

## 5. libaio

The classic Linux async path used by `fio --ioengine=libaio`. Key facts:
- Truly async **only with `O_DIRECT`**; on buffered IO it can silently block.
- One syscall to submit a batch (`io_submit`), one to reap (`io_getevents`).
- Still requires a syscall per batch and uses interrupts for completion.

## 6. io_uring — the modern async syscall ring

Two shared ring buffers (SQ ring, CQ ring) between user space and kernel, so you
can submit and complete IO **with few or zero syscalls**.

```
 user app                         kernel
  SQ ring  --- entries (SQE) -->  io_uring
  CQ ring  <-- completions(CQE)-- io_uring
  io_uring_enter() only when needed; SQPOLL mode = kernel polls SQ, ~0 syscalls
```
Advantages: batching, polled mode (`IORING_SETUP_IOPOLL` for NVMe), registered
buffers/files (avoid per-IO setup), supports buffered AND direct IO, networking
too. This is why `--ioengine=io_uring` often beats `libaio` at high IOPS.

```c
// Minimal io_uring read sketch (liburing)
struct io_uring ring; io_uring_queue_init(256, &ring, 0);
struct io_uring_sqe *sqe = io_uring_get_sqe(&ring);
io_uring_prep_read(sqe, fd, buf, len, offset);
io_uring_submit(&ring);
struct io_uring_cqe *cqe; io_uring_wait_cqe(&ring, &cqe);
// cqe->res = bytes read or -errno
io_uring_cqe_seen(&ring, cqe);
```

## 7. SPDK — user-space, polled-mode driver

SPDK (Storage Performance Development Kit) takes the NVMe device away from the
kernel (binds it to `vfio-pci`/`uio`) and drives it entirely from user space,
**polling** completion queues instead of taking interrupts.

```
 Normal:   app -> syscall -> kernel NVMe driver -> interrupt -> ...
 SPDK:     app (user) -> NVMe queue doorbell -> poll CQ (no syscall, no IRQ)
```
- **Pros:** no syscall/context-switch/interrupt overhead, lock-free per-core
  queues, predictable low latency, huge IOPS. Ideal for a dedicated NVMe storage
  service like a KVCache tier.
- **Cons:** burns a full CPU core polling; bypasses kernel features (no page
  cache, no normal filesystem); harder to operate/observe.
- **Where XSKY uses it:** high-performance NVMe data path; you may test SPDK-based
  targets and need `perf`/SPDK's own tools rather than kernel iostat.

## 8. Zero-copy techniques

Copying data CPU-to-CPU wastes memory bandwidth and cycles. Zero-copy avoids it.

| Technique | What it avoids | Use |
|-----------|----------------|-----|
| `sendfile()` | user-space copy for file→socket | Serving objects over network |
| `splice()`/`vmsplice()` | copies via pipe buffers | Pipelines |
| `mmap()` | read/write syscall copy | Memory-map a file, fault pages in |
| RDMA | CPU + kernel on remote copy | NIC writes directly to remote RAM |
| **GPUDirect Storage** | the bounce through host DRAM | NVMe ↔ GPU memory directly |

For AI-Infra the holy grail is **NVMe → GPU memory with no host-DRAM bounce**
(GDS / XSKY usrbio) — covered in the networking file.

## 9. Direct IO vs page cache (buffered)

```
 Buffered:  app -> page cache (DRAM copy) -> device
            + fast re-reads, read-ahead, write coalescing
            - double buffering, unpredictable latency, cache pollution

 O_DIRECT:  app buffer ----------------------> device (DMA)
            + no cache copy, predictable, app controls caching
            - must align (buffer, offset, length to 512/4K), no read-ahead
```

- **Test implication:** if you forget `O_DIRECT` (`fio --direct=1`), you may be
  benchmarking DRAM, not the SSD. A "200 GB/s" 4K read result is page cache, not
  the device.
- KVCache tiering often wants direct IO for the NVMe tier to keep latency
  predictable and avoid evicting useful pages.

## 10. Aggregating small writes into sequential (KVCache angle)

LLM KVCache produces many **small page-sized writes**. Small random writes are the
worst case for SSD (write amplification, low effective bandwidth). The MeshFusion
strategy: **buffer/coalesce small page writes and flush as large sequential IO**.

```
 small random 4K writes            coalesced
  [4K][4K][4K][4K]...   ====>   [-------- 1 MiB sequential --------]
  low BW, high WAF              high BW, low WAF, SSD-friendly
```
- **Test angles:** measure effective bandwidth and write amplification with and
  without coalescing; verify ordering/durability is preserved; ensure the buffer
  flush respects fsync/crash semantics (data must not be lost on power-fail after
  ack). Compare P99 latency of the coalesced path vs naive.

## 11. How to TEST / benchmark (fio)

### Latency baseline (QD=1)
```bash
fio --name=lat --filename=/dev/nvme1n1 --ioengine=io_uring --direct=1 \
    --rw=randread --bs=4k --iodepth=1 --numjobs=1 --runtime=60 --time_based \
    --percentile_list=50:90:99:99.9:99.99
```

### Max IOPS (QD sweep)
```bash
for qd in 1 4 8 16 32 64 128 256; do
  fio --name=qd$qd --filename=/dev/nvme1n1 --ioengine=io_uring --direct=1 \
      --rw=randread --bs=4k --iodepth=$qd --numjobs=4 --group_reporting \
      --runtime=30 --time_based --output-format=json --output=qd$qd.json
done
# Plot IOPS vs QD and latency vs QD: find the knee (saturation point)
```

### Engine comparison (io_uring vs libaio)
```bash
fio --name=u --ioengine=io_uring --direct=1 --rw=randread --bs=4k \
    --iodepth=64 --numjobs=4 --filename=/dev/nvme1n1 --runtime=30 --time_based
fio --name=a --ioengine=libaio --direct=1 --rw=randread --bs=4k \
    --iodepth=64 --numjobs=4 --filename=/dev/nvme1n1 --runtime=30 --time_based
```

### KVCache-like write pattern + coalescing comparison
```bash
# Naive small random writes
fio --name=small --ioengine=io_uring --direct=1 --rw=randwrite --bs=4k \
    --iodepth=32 --numjobs=8 --size=10G --runtime=60 --time_based
# Sequential large writes (post-coalescing target profile)
fio --name=seq --ioengine=io_uring --direct=1 --rw=write --bs=1M \
    --iodepth=8 --numjobs=2 --size=10G --runtime=60 --time_based
```

### Reading fio output (key fields)
| Field | Meaning |
|-------|---------|
| `IOPS` | operations/sec |
| `BW` | bandwidth (MiB/s) |
| `clat`/`slat`/`lat` | completion / submission / total latency |
| `clat percentiles` | the P50/P99/P99.9 you report |
| `iodepth` distribution | whether QD was actually achieved |

## 12. Common pitfalls

- **Benchmarking the page cache** by forgetting `--direct=1` → unrealistically high
  numbers, especially for reads of a small file.
- **QD too low** to saturate NVMe → you report low IOPS and blame the device.
- **`numjobs` × `iodepth` confusion:** effective concurrency is the product; with
  `group_reporting` you must reason about both.
- **libaio silently blocking** because the file wasn't opened `O_DIRECT`.
- **Pre-conditioning skipped:** fresh/empty SSD or unallocated regions give fake
  numbers; precondition (full-drive sequential write, then random) for steady state.
- **Measuring a cold device** that's still doing GC/thermal throttling — warm up.
- **Comparing SPDK to kernel results with kernel tools** (iostat won't see SPDK IO).

## Interview soundbites

- "NVMe's whole advantage is the deep multi-queue model — one queue pair per core,
  thousands deep — so to measure real device IOPS I sweep queue depth and find the
  saturation knee, not just run QD=1."
- "io_uring beats libaio at high IOPS because it's a shared ring buffer that batches
  submissions and can run with near-zero syscalls (SQPOLL), and it works for
  buffered and direct IO; libaio is only truly async with O_DIRECT."
- "SPDK trades a CPU core for polled user-space NVMe with no syscalls or interrupts —
  great for a dedicated KVCache NVMe service, but it bypasses the page cache and
  kernel observability, so I test and profile it with SPDK's own tooling."
- "The number one fio mistake is forgetting `--direct=1` and benchmarking DRAM;
  a 4K read at hundreds of GB/s is the page cache, not the SSD."
- "KVCache produces tiny page writes, which are SSD-hostile; coalescing them into
  large sequential flushes cuts write amplification and raises bandwidth — I test
  that this preserves durability and ordering across a simulated power-fail."
- "Little's Law ties it together: outstanding IO = throughput × latency, so I size
  queue depth to cover device service time and then watch where tail latency
  explodes from queueing."
