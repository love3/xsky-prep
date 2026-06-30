# Storage Protocols & Media

Index for the storage fundamentals every Senior Storage Test Engineer at XSKY
(星辰天合) must own cold. The focus is **practical and testing-oriented**:
not just "what is object storage" but "how do I break it, measure it, and prove
it correct" — with hooks into AI-Infra / KVCache scenarios (XSKY MeshFusion).

## Files

| File | Topic | Why it matters for testing |
|------|-------|----------------------------|
| [00-object-block-file.md](./00-object-block-file.md) | Object vs Block vs File: data models, consistency, protocols (S3, iSCSI/NVMe-oF, POSIX/NFS/SMB), XSKY XEOS/XGFS/XEBS mapping | You test all three at XSKY. Each has different semantics → different test oracles. |
| [01-nvme-spdk-iouring-asyncio.md](./01-nvme-spdk-iouring-asyncio.md) | High-performance local IO stack: NVMe(-oF), SPDK, io_uring, libaio, zero-copy, direct vs buffered IO | KVCache L3 NVMe tiering lives here. fio engines and queue-depth sweeps are your daily bread. |
| [02-rdma-gds-networking.md](./02-rdma-gds-networking.md) | RDMA verbs, IB vs RoCE, GPUDirect Storage / RDMA, NCCL context, network bottlenecks, XSKY usrbio | RDMA + GDS is the data path for AI-Infra. You must baseline and fault-inject the network. |

## The mental model

```
              Application / LLM serving (vLLM, SGLang)
                          |
        +-----------------+------------------+
        |                 |                  |
     Object (S3)      Block (NVMe-oF)     File (POSIX/NFS)
       XEOS              XEBS               XGFS
        |                 |                  |
        +--------- Distributed cluster ------+
                          |
            Shared-Everything + RDMA fabric
                          |
        DRAM  ->  NVMe (L3 KVCache tier)  ->  HDD/EC capacity
```

## How to use this section

1. Read 00 to fix the **semantics** (what a correct system must do).
2. Read 01 for the **local IO stack** (where latency is won or lost on a node).
3. Read 02 for the **network** (where latency is won or lost between nodes,
   and where GPUs get fed directly).

## Cross-references

- Performance numbers and how to read them: `../performance-testing/`
- Breaking the system on purpose: `../reliability-chaos-testing/`
