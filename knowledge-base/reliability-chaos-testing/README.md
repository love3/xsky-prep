# Reliability & Chaos Testing

Distributed storage must stay **correct and available while things fail**. This
section is about deliberately breaking the system (chaos engineering), proving data
is never lost or corrupted (integrity/consistency validation), and confirming it
survives the long haul and recovers fast (soak + recovery).

## Files

| File | Topic | One-liner |
|------|-------|-----------|
| [00-fault-injection-and-chaos.md](./00-fault-injection-and-chaos.md) | Chaos principles, fault taxonomy mapped to the JD, injection tools (Chaos Mesh, toxiproxy, tc/netem, iptables, cgroups, dmsetup), campaign design | How to break it on purpose, safely and reproducibly. |
| [01-data-integrity-and-consistency-validation.md](./01-data-integrity-and-consistency-validation.md) | End-to-end checksums, scrubbing, read-after-write, linearizability (Jepsen/Porcupine), idempotency, version compat | How to *prove* correctness under failure. |
| [02-stability-soak-and-recovery.md](./02-stability-soak-and-recovery.md) | Soak/长稳, leak detection, RTO/RPO, failover/rebuild time, MTTR, rolling upgrade, regression gates | How to prove it lasts and recovers. |

## The reliability question stack

```
 Does it stay UP when X fails?        -> availability   (fault injection)
 Does it stay CORRECT when X fails?   -> integrity      (checksums, linearizability)
 How fast does it RECOVER from X?     -> recoverability (RTO/RPO, MTTR)
 Does it last DAYS without degrading? -> stability      (soak/长稳)
```

## Method (every chaos experiment)

```
 1. Steady-state hypothesis  (define "healthy": SLO metrics hold, no data loss)
 2. Define blast radius      (limit scope; start small)
 3. Inject one fault         (reproducible, controlled)
 4. Observe                  (SLO + integrity oracle during AND after)
 5. Stop / rollback          (auto-abort if blast radius exceeded)
 6. Conclude + automate      (regression: this fault must always be survived)
```

## Fault taxonomy ↔ JD scenarios

| Fault | JD term | File |
|-------|---------|------|
| Node failure | 节点故障 | 00 |
| Network jitter/latency | 网络抖动/延迟 | 00 |
| Network partition | 网络分区/脑裂 | 00 |
| Disk failure / slow disk | 磁盘故障/慢盘 | 00 |
| Data corruption / bit-rot | 数据损坏/静默错误 | 00, 01 |
| Scale up/down | 扩缩容 | 00, 02 |
| Rolling upgrade | 滚动升级 | 02 |
| Active/standby switch | 主备切换 | 00, 02 |
| Data migration | 数据迁移 | 00, 02 |

## Demo hook

Your **fault-injection / chaos reliability framework** demo should: declare a
steady-state SLO, inject from the taxonomy above, run an integrity oracle
throughout, and assert recovery within RTO — all automated and repeatable.
