# 04 — Reliability & Chaos Engineering (Q&A)

Senior, testing-oriented. Fault injection, RTO/RPO, integrity, soak.

---

## Q1. What are the principles of chaos engineering (混沌工程)?

**Model answer.** Chaos engineering is controlled experimentation to build confidence the system withstands turbulence. Principles: (1) define **steady-state** behavior as measurable SLOs (throughput, P99, error rate) — your hypothesis is "these hold during the fault". (2) Inject **realistic faults** (node loss, partition, disk failure) drawn from real-world events. (3) Run in production-like conditions, ideally with a **blast-radius limit** and an abort/rollback. (4) **Automate and run continuously** so regressions in resilience are caught. (5) Minimize blast radius first, then expand. The mindset shift for a tester: don't just verify it works, verify it *fails safely* and *recovers* within RTO/RPO, with no data loss or corruption.

**Key points to hit**
- Hypothesis on steady-state SLO; realistic faults; blast radius + abort.
- Automate + run continuously.
- Verify fails-safe + recovers within RTO/RPO + no data loss.

---

## Q2. Design fault injection for node failure (节点故障).

**Model answer.** I distinguish clean stop (graceful shutdown) from crash (`kill -9` / power loss) — they exercise different paths (graceful drains, crash relies on WAL/recovery). I inject at different roles (leader vs follower, metadata vs data node) and at different moments (idle, mid-write, mid-recovery, mid-rebalance). Expected behavior: ongoing requests retry/failover transparently or fail cleanly (no corruption), the cluster detects the failure within the heartbeat window, re-replicates to restore redundancy, and SLOs recover. I measure failover time (RTO), data loss (RPO), and re-replication time + its impact on foreground traffic. Then the node rejoins and must reconcile without serving stale data.

**Key points to hit**
- Graceful vs crash (kill -9 / power) — different code paths.
- Vary role (leader/follower/metadata) and timing (idle/mid-write/mid-recovery).
- Measure RTO, RPO, re-replication time + foreground impact.
- Rejoin reconciliation correctness.

**How to inject**
- `kill -9`, `systemctl stop`, VM/power off, container kill, Chaos Mesh PodKill.

---

## Q3. Design fault injection for network partition (网络分区) and jitter (抖动).

**Model answer.** Partition: split the cluster into groups that can't talk, including the classic minority/majority split and asymmetric partitions (A sees B but B can't see A) which expose worse bugs. Jitter: add latency, loss, reorder, duplication, bandwidth limits. Expected behavior depends on the consistency model: a CP system keeps the majority available and blocks the minority (no split-brain, no double-leader); an AP system stays available and converges after heal. I verify: no split-brain (two leaders/two writable primaries), no committed data lost, and clean convergence + linearizability after heal. Asymmetric and partial partitions are where I find the nastiest consensus bugs.

**Key points to hit**
- Full, minority/majority, and asymmetric partitions; jitter (latency/loss/reorder).
- CP: majority lives, minority blocks, no split-brain; AP: stays up, converges.
- Verify no split-brain, no lost commit, linearizable after heal.

**How to inject**
- `tc qdisc` / `netem` (delay/loss/reorder), iptables DROP, toxiproxy, Chaos Mesh NetworkChaos.

```bash
# 100ms +/-20ms jitter, 1% loss, 0.5% reorder on eth0
tc qdisc add dev eth0 root netem delay 100ms 20ms loss 1% reorder 99.5%
# full partition: drop traffic to a peer
iptables -A INPUT -s 10.0.0.5 -j DROP
```

---

## Q4. Design fault injection for disk failure (磁盘故障) and slow disk.

**Model answer.** Disk faults come in flavors: total failure (device disappears), IO errors (EIO on read/write), and the nastiest — a **slow/dying disk** that still works but at 10× latency (a tail-latency killer that's hard to detect). I inject each: pull/offline the device, return IO errors, and inject latency/errors via `dmsetup` (dm-flakey/dm-delay/dm-error) or fault-injection frameworks. Expected: the system detects the bad disk, marks it out, rebuilds redundancy from replicas/EC, and — critically for the slow-disk case — detects and ejects the slow device rather than letting it drag down P99. I measure rebuild time, foreground impact, and whether the slow-disk detection actually fires.

**Key points to hit**
- Total failure vs IO errors vs slow/dying disk (latency outlier).
- Slow disk is the hard one — must be detected and ejected.
- Verify detect → mark out → rebuild; measure rebuild + impact.

**How to inject**
- `dmsetup` dm-error/dm-delay/dm-flakey, `echo offline > /sys/block/.../state`, NVMe error injection, Chaos Mesh IOChaos (delay/errno via fuse), fail_make_request.

```bash
# inject 50ms delay on a device via device-mapper
echo "0 $(blockdev --getsz /dev/nvme0n1) delay /dev/nvme0n1 0 50" | dmsetup create slowdisk
```

---

## Q5. Design fault injection for data corruption (数据损坏).

**Model answer.** Corruption can be on-media bit rot, torn/partial writes (crash mid-write), misdirected writes (right data, wrong location), or in-flight corruption. I inject by flipping bytes on disk directly, truncating files, using dm-flakey to corrupt, or crashing mid-write to create torn writes. Expected behavior: end-to-end checksums detect the corruption on read, the system does **not** serve bad data, and it self-heals from a replica or EC parity; background scrub catches latent corruption. I verify detection (not silent acceptance), correct attribution, and successful repair — and I confirm metadata corruption is also caught, since that's often more catastrophic than data corruption.

**Key points to hit**
- Bit rot, torn/partial, misdirected, in-flight corruption.
- Must detect (checksum), not serve bad data, self-heal from replica/EC.
- Scrub catches latent; test metadata corruption too.

**How to inject**
- `dd` byte-flip on disk, truncate, dm-flakey corrupt_bio, crash mid-write.

---

## Q6. Test a rolling upgrade (滚动升级) with zero data loss.

**Model answer.** Rolling upgrade replaces nodes one (or a batch) at a time while the service stays up. I test: (1) **availability** — SLOs hold throughout (one node down at a time within redundancy); (2) **mixed-version compatibility** — old and new versions coexist (wire protocol, on-disk format, RPC) without breaking; (3) **data integrity** — continuous write-verify across the upgrade, zero loss; (4) **rollback** — abort mid-upgrade and downgrade safely; (5) **upgrade under load + fault** — what if a node fails during the upgrade. I run an active workload with a correctness oracle and linearizability check throughout, and verify no client sees errors beyond the retry budget. The mixed-version window is where most upgrade bugs live.

**Key points to hit**
- Availability throughout; mixed-version compat (protocol + on-disk format).
- Continuous write-verify oracle; zero data loss; linearizability.
- Rollback/abort path; upgrade under load + concurrent fault.
- Mixed-version window is the risk.

**How to test it**
- Automated rolling-upgrade harness driving load + oracle + linearizability checker; assert SLO and integrity each step; test forward and rollback.

---

## Q7. Test active/standby switchover (主备切换).

**Model answer.** I test both planned (graceful failover) and unplanned (primary crash) switchovers. Verify: the standby is promoted within RTO; no committed data is lost (RPO per sync/async mode); clients reconnect/redirect (and in-flight requests retry or fail cleanly, no duplicates — idempotency); no split-brain (old primary, if it returns, must not keep serving writes — fencing/STONITH); and after failback the roles reconcile cleanly. I measure switchover time, error window, and data loss. The dangerous case is the old primary coming back thinking it's still primary — I specifically test fencing.

**Key points to hit**
- Planned + unplanned; promote within RTO; RPO per replication mode.
- Client reconnect + idempotent retries; no split-brain (fencing/STONITH).
- Measure switchover time + error window + loss; test failback.

**How to test it**
- Kill primary under load, measure RTO/RPO; then revive old primary and assert it's fenced; run linearizability across the switch.

---

## Q8. Test scale-out / scale-in (扩缩容).

**Model answer.** Scale-out adds nodes triggering rebalance; scale-in removes them triggering data evacuation. I test: data availability and SLOs hold during rebalance (it's a background load competing with foreground IO); the right amount of data moves (~1/N for consistent hashing); rebalance completes in bounded time; no data loss when a node is removed (data fully evacuated first); and correctness under fault during rebalance (a node fails mid-rebalance). I measure rebalance duration, foreground P99 degradation, and load balance after. Scale-in must not start removing redundancy faster than it can re-establish it. I also verify idempotency/linearizability across the topology change.

**Key points to hit**
- Rebalance/evacuate as background load vs foreground SLO.
- ~1/N data moves; bounded time; no loss on removal.
- Fault during rebalance; linearizability across topology change.
- Measure rebalance time + foreground impact + final balance.

**How to test it**
- Add/remove nodes under active load + oracle; measure moved-data fraction, duration, P99 impact; inject node failure mid-rebalance.

---

## Q9. Test data migration (数据迁移).

**Model answer.** Migration (between pools/tiers/clusters/versions) must be online and lossless. I verify: source and destination consistency (every object migrated, checksums match, counts match), no data loss or duplication, idempotent/resumable on interruption (kill mid-migration, resume, still correct), throttling so it doesn't starve foreground IO, and correct cutover (reads/writes follow the data without a gap or split). I run a continuous write-verify workload during migration and a full integrity reconciliation after. The resumability-after-failure case is the one to hammer.

**Key points to hit**
- Lossless + no duplication; checksum + count reconciliation.
- Resumable/idempotent on interruption; throttled vs foreground.
- Correct cutover, no gap/split; verify during + after.

**How to test it**
- Migrate under load with oracle; kill mid-migration and resume; reconcile source vs dest by checksum/count.

---

## Q10. How do you verify data integrity and linearizability (一致性校验)?

**Model answer.** Two layers. **Integrity**: write known values or checksums, then on read assert byte-equality; do full-dataset reconciliation (counts + checksums) after faults/migration; rely on the system's end-to-end checksums and scrub. **Linearizability**: record every operation's invocation/response timestamps and arguments during a concurrent run (especially across faults), then feed the history to a checker (Jepsen/Knossos, Porcupine) that searches for a valid linearization; a failure means a consistency violation. I run these *during* fault injection (partition, failover) because that's when consistency bugs surface, not in quiescence. This is the core correctness oracle for the whole reliability suite.

**Key points to hit**
- Integrity: known-value/checksum oracle + full reconciliation.
- Linearizability: record history + checker (Jepsen/Porcupine), run during faults.
- Faults are when violations appear — test under chaos, not quiescence.

---

## Q11. Define RTO and RPO and how you measure failover time.

**Model answer.** **RTO (恢复时间目标)** = how long until service is restored after a failure; **RPO (恢复点目标)** = how much data you may lose (the time window of unacknowledged/unreplicated writes). I measure RTO by timestamping from fault injection to the moment SLOs are met again (first successful request, or full-throughput recovery — I report both detection time and full-recovery time). I measure RPO by running a sequenced write workload, recording the last acknowledged write before failure and the first available after, and counting the gap — for synchronous replication this must be zero. The contract is: actual RTO/RPO ≤ declared, under each fault type.

**Key points to hit**
- RTO = time to restore; RPO = data-loss window.
- Measure RTO from injection → SLO restored (detection + full recovery).
- Measure RPO via sequenced writes; sync ⇒ RPO=0.
- Assert actual ≤ declared per fault type.

---

## Q12. What is soak / long-stability testing (长稳测试) and what does it catch?

**Model answer.** Soak runs a representative workload continuously for days to weeks to catch slow-burn issues that short tests miss: memory leaks, fd/handle leaks, disk-space leaks (un-GC'd versions/tombstones), fragmentation, metadata bloat, performance drift (P99 creeping up over time), counter overflows, log/disk filling, and cumulative effects of repeated compaction/eviction. I monitor RSS, fd counts, disk usage, and the full latency CDF over time, alerting on any monotonic trend. I'll also overlay periodic faults (chaos + soak) to test recovery repeatability over time. The classic find is "P99 is fine for an hour then degrades after 12 hours" — only soak reveals it.

**Key points to hit**
- Days–weeks continuous; catches leaks (mem/fd/disk), fragmentation, drift, bloat.
- Monitor RSS/fd/disk/CDF for monotonic trends.
- Overlay periodic faults to test recovery repeatability.

**How to test it**
- Long-running harness + trend dashboards + leak detectors (RSS/fd over time); automated alert on drift; analyze with heap profiling if a leak appears.

---

## Q13. Explain split-brain (脑裂) and how you test against it.

**Model answer.** Split-brain is when a partition makes two sides each believe they're authoritative — two leaders, two writable primaries — causing divergent, conflicting writes that can't be cleanly merged. Prevention: majority quorum (only the majority can elect a leader/commit), epoch/term fencing (stale leaders are rejected), leases, and fencing tokens / STONITH for the standby case. I test by partitioning to create the split, attempting writes on both sides, and verifying only the legitimate side accepts them; then I heal and verify no divergence and a clean single authority. Asymmetric partitions and a returning stale primary are the key cases.

**Key points to hit**
- Two authorities under partition ⇒ divergent writes.
- Prevent: majority quorum, term/epoch fencing, leases, STONITH.
- Test: partition, write both sides, only legit accepts; heal cleanly.

---

## Q14. A node rejoins after a partition — what do you test?

**Model answer.** This is a classic correctness hotspot. I verify: the rejoining node does **not** serve stale reads before it has caught up (it must sync first or be marked not-ready); it reconciles its log/data with the current authority (discarding uncommitted/divergent entries, applying what it missed) — in Raft it truncates conflicting suffix and replays from the leader; any writes it accepted while isolated (if it wrongly thought it was leader) are correctly discarded; re-replication restores redundancy; and the cluster ends linearizable with no duplicate or lost data. I run a linearizability check spanning the partition + heal, and assert the rejoined node's view matches the authority byte-for-byte.

**Key points to hit**
- No stale reads pre-catchup (not-ready until synced).
- Reconcile/truncate divergent log; discard wrongly-accepted writes.
- Re-replicate redundancy; end linearizable, no dup/loss.
- Linearizability check spanning partition→heal.

**How to test it**
- Partition a node, write on both sides, heal, then verify the rejoined node serves only reconciled data and the global history is linearizable.

---

## Q15. How do you choose where and when to inject faults (fault matrix)?

**Model answer.** I build a fault matrix: fault type (node/network/disk/corruption/upgrade/scale/migration) × target (role: leader/follower/metadata/data; tier: L1/L2/L3) × timing (idle / mid-write / mid-read / mid-recovery / mid-rebalance / mid-upgrade) × intensity (single vs cascading/multiple). Timing matters most — a fault during recovery or rebalance (fault-on-fault) exposes the worst bugs because the system is already in a degraded state. I prioritize by risk × likelihood, always run with the integrity/linearizability oracle active, and automate the matrix so it runs continuously. Cascading faults (second failure before the first heals) test whether redundancy assumptions hold.

**Key points to hit**
- Matrix: type × target(role/tier) × timing × intensity.
- Timing is key; fault-during-recovery/rebalance finds the worst bugs.
- Cascading/fault-on-fault tests redundancy assumptions.
- Oracle always on; automate + run continuously.

---

## Q16. What tools do you use for fault injection and why?

**Model answer.**
- **Chaos Mesh / Litmus** (K8s-native) — declarative PodKill, NetworkChaos, IOChaos, StressChaos, time skew; good for orchestrated, repeatable experiments with blast-radius control.
- **tc/netem + iptables** — network latency/loss/reorder/partition at the kernel level; precise and lightweight.
- **toxiproxy** — application-level proxy to inject latency/timeouts/partial-failures on connections; great for protocol-level chaos.
- **dmsetup (dm-flakey/dm-delay/dm-error)** + NVMe error injection — disk-level errors/latency/corruption.
- **kill -9 / power / systemctl** — process and node crashes.
- **Kernel fault injection** (fail_make_request, failslab) — allocator/IO error paths.

I pick by the layer I'm targeting and prefer declarative, repeatable, auto-abortable tools so experiments are safe and reproducible in CI.

**Key points to hit**
- Chaos Mesh (orchestrated), tc/netem+iptables (network), toxiproxy (protocol), dmsetup/NVMe (disk), kill/power (node).
- Choose by layer; prefer declarative + repeatable + auto-abort.

---

## Q17. How do you test reliability without a measurable steady-state oracle — i.e., is "it didn't crash" enough?

**Model answer.** No — "it didn't crash" is the weakest possible signal. Every reliability test needs a concrete oracle: an SLO (steady-state throughput/P99/error-rate that must hold or recover) plus a correctness oracle (integrity checksums + linearizability). A system can survive a fault while silently losing or corrupting data, or recovering far slower than its RTO — all of which "no crash" misses. So I define before the experiment: what steady-state must hold, what RTO/RPO bounds apply, and what integrity invariant must never break; the test passes only if all three hold. This rigor is what separates senior reliability testing from smoke testing.

**Key points to hit**
- "No crash" is insufficient — silent loss/corruption/slow-recovery slip through.
- Define SLO steady-state + RTO/RPO + integrity/linearizability invariant up front.
- Pass = all three hold during/after the fault.

---

## Q18. Design an end-to-end reliability test campaign for the KVCache store.

**Model answer.** I'd combine soak + chaos + integrity. Baseline: define steady-state (TTFT/hit-ratio/P99/GB/s) and RTO/RPO targets. Then run a multi-day soak at target load with the KV correctness oracle (stored KV must read back byte-equal), overlaying the fault matrix on a schedule: node kill (data + metadata roles), network partition/jitter (RDMA path), NVMe slow/error injection, corruption, rolling upgrade, scale-out/in, and tier-failure (lose an L3 node). For each fault I assert: SLOs recover within RTO, no KV loss/corruption (RPO), no false prefix hits after recovery, and tail stays bounded during rebuild. I monitor leaks/drift over the whole run and produce a resilience report with measured RTO/RPO per fault. I'd automate the whole campaign and gate releases on it.

**Key points to hit**
- Soak + scheduled fault matrix + KV correctness oracle.
- KV-specific asserts: no false hits, byte-equal recall, bounded tail during rebuild.
- Measure RTO/RPO per fault; monitor leaks/drift; automate + gate.

**How to test it / build it**
- Orchestrate with Chaos Mesh + the KV replayer + Prometheus/Grafana + linearizability/integrity checker; AI agent scaffolds the experiment definitions and report, human designs the fault matrix and invariants.
