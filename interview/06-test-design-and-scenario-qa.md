# 06 — Open-Ended Test Design & Scenarios (Q&A)

Senior test-architect thinking. Every answer uses the framework:
**Clarify → Model workload → Test matrix → Metrics/SLO → Fault matrix → Tooling → Report.**

---

## Q1. Design the full test plan for the MeshFusion KVCache store.

**Model answer.**

**Clarify.** SLO targets (TTFT delta, hit ratio, P99 read/write, GB/s), scale (GPUs/instances served, TB of L3), deployment (fusion vs disaggregated), models/tenants, RTO/RPO, integration path (vLLM/SGLang via LMCache/Mooncake).

**Model workload.** Abstract serving into the KV access/pressure model: bursty small-page prefill writes (aggregated to sequential append), block-hash-keyed prefix reads (Zipfian reuse + cold tail), decode appends, prefetch on hot-start. Parameters: prompt/output length dist, arrival rate, multi-turn depth, shared-prefix %, model dims.

**Test matrix.** Functional (write/read/lookup/eviction/prefetch correctness with byte-equal oracle, idempotent block-hash writes, lifecycle) × Performance (BW 40GB/s, latency ~100us, scale-out linearity) × Pressure (the six dimensions: long-context, multi-turn, concurrency, multi-model, multi-tenant, hot/cold) × Integration (each connector path).

**Metrics/SLO.** TTFT, hit ratio, P99/P999 R/W, GB/s, prefetch latency, WA, QPS, GPU utilization, integrity after fault. Thresholds defined up front; tail over average.

**Fault matrix.** Node (data/metadata role), RDMA network partition/jitter, NVMe slow/error, corruption (no false hits), rolling upgrade, scale in/out, L3 node loss — each asserting RTO/RPO + byte-equal recall + bounded tail during rebuild.

**Tooling.** GPU-free KV replayer (validated vs real vLLM small run), Prometheus/Grafana, Chaos Mesh + tc/netem + dmsetup, integrity/linearizability checker. Soak 24–72h with chaos overlay.

**Report.** Baseline curves + CDFs, SLO pass/fail, measured RTO/RPO per fault, regression diff, root-cause for any miss via logs+metrics+trace, capacity/sizing model output, release recommendation.

**Key points to hit**
- Abstract serving → KV access/pressure model (JD requirement #2).
- Functional × perf × six-pressure × integration matrix with byte-equal oracle.
- Tail-focused SLOs; fault matrix with RTO/RPO + no-false-hit; soak+chaos.
- GPU-free replayer validated against real vLLM; automated report + gate.

---

## Q2. Design tests for an S3 object store at EB / billions-of-objects scale.

**Model answer.**

**Clarify.** Object size distribution, op mix, target ops/s and bandwidth, durability (replica/EC), consistency guarantees, multi-tenant/bucket count, lifecycle policies.

**Model workload.** Bimodal sizes (many small + some large multipart), PUT/GET/LIST/DELETE/HEAD mix, Zipfian hot objects + cold archive tail, deep prefix hierarchies for LIST cost, billions of objects per bucket.

**Test matrix.** Functional (multipart upload/abort/cleanup, versioning, lifecycle expiration, conditional/idempotent PUT, range GET), Perf (per-op latency percentiles, large-object BW, small-object ops/s), **Scale/capacity** (billions of objects: metadata index memory, LIST pagination latency, balance/skew, rebalance + recovery time as count grows), Concurrency (high client fan-out).

**Metrics/SLO.** Ops/s per type, P99 per op, LIST latency at N objects, BW, durability (no loss under EC failures), metadata memory/object.

**Fault matrix.** Node/disk failure with EC degraded reads + rebuild time at scale, network partition, corruption + scrub, rolling upgrade, scale-out rebalance of huge object counts, capacity near-full graceful degradation.

**Tooling.** warp/COSBench for load + mass-ingest tool for object population; iostat/perf; Chaos Mesh.

**Report.** Capacity model (objects/node at SLO), LIST-at-scale curve, EC rebuild-time-vs-fill, durability proof, regression gate.

**Key points to hit**
- Object-store pain at scale = metadata index, LIST pagination, rebalance/recovery time, not raw GET/PUT.
- EC degraded read + rebuild-at-fill; multipart/versioning/lifecycle functional.
- Capacity model output; near-full graceful behavior.

---

## Q3. Design a long-context, multi-turn KVCache stress test.

**Model answer.**

**Clarify.** Max context length, turns per session, concurrent sessions, shared-prefix ratio, model config, tier capacities (L2/L3), target TTFT/hit ratio.

**Model workload.** Sessions that grow turn-by-turn: each turn re-reads the accumulated prefix (large sequential read) and appends new KV; long contexts produce very large per-request KV; shared system prompts give Zipfian reuse; working-set sized to exceed L2 to force L3 + eviction.

**Test matrix.** Sweep context length (e.g., 4K→256K tokens) × turns (1→50) × concurrency (10→10k sessions) × shared-prefix % × working-set/capacity ratio. For each, measure hit ratio, TTFT, P99 read, GB/s. Include the **truncation/compaction** case (LMCache insight: confirm and quantify the hit-ratio drop, ~halving). Include eviction-thrash (working set > capacity).

**Metrics/SLO.** Hit ratio vs turn depth (should stay high if prefix reuse works), TTFT vs context length, P99 read under concurrency, eviction-induced TTFT penalty, byte-equal recall correctness.

**Fault matrix.** Node loss mid-session (does the session's KV survive/recompute?), eviction under capacity pressure, slow NVMe affecting prefix read tail.

**Tooling.** KV replayer with session state machine + block-hash chain; validated against real multi-turn vLLM run.

**Report.** Hit-ratio/TTFT surfaces over the sweep; the truncation-impact quantification; eviction knee; correctness pass.

**Key points to hit**
- Session state machine: growing prefix reuse, multi-turn depth.
- Sweep context × turns × concurrency × prefix% × capacity ratio.
- Quantify truncation halving hit ratio; eviction thrash knee; byte-equal oracle.

---

## Q4. Test a rolling upgrade with zero data loss.

**Model answer.**

**Clarify.** Upgrade unit (node/batch), supported version-skew, on-disk format change?, rollback supported?, max tolerable error window.

**Model workload.** Continuous mixed read/write with a sequenced write-verify oracle and a linearizability recorder running throughout.

**Test matrix.** Per upgrade step assert: availability (SLO holds, one unit down within redundancy), mixed-version compatibility (wire protocol + on-disk format coexist), zero data loss (oracle), client error within retry budget. Plus: rollback mid-upgrade; upgrade under high load; upgrade with a concurrent node failure (fault-on-upgrade); format-migration correctness if applicable.

**Metrics/SLO.** Data loss = 0, linearizable history, SLO degradation bounded per step, error window ≤ target, rollback succeeds.

**Fault matrix.** Kill a node during the upgrade; partition during mixed-version window; crash mid-format-migration → resume.

**Tooling.** Automated rolling-upgrade harness + oracle + linearizability checker + chaos overlay.

**Report.** Per-step SLO + integrity, mixed-version compatibility matrix, rollback result, fault-on-upgrade behavior.

**Key points to hit**
- Mixed-version window is the risk; test protocol + on-disk format coexistence.
- Continuous write-verify + linearizability across the whole upgrade.
- Rollback + fault-during-upgrade; zero loss is the gate.

---

## Q5. Test consistent-hashing rebalance on scale-out.

**Model answer.**

**Clarify.** Hashing scheme (ring + vnodes?), replica count, rebalance throttling, expected data movement, SLO during rebalance.

**Model workload.** Active read/write at steady load with a key-tagged oracle so I can track which keys moved and verify their data after.

**Test matrix.** Add 1 node, add many nodes, remove a node (evacuation), and add-during-load. Measure: fraction of keys moved (should ≈ 1/N for add — assert it, catching a bad hash that remaps too much), rebalance duration, load balance after (skew with/without vnodes), foreground P99 degradation during rebalance (throttling effectiveness), and zero data loss/availability gap.

**Metrics/SLO.** Moved-fraction ≈ 1/N, post-rebalance skew bounded, foreground P99 within tolerance, no loss, linearizable across the change.

**Fault matrix.** Node failure mid-rebalance (fault-on-rebalance), partition during rebalance, remove node before evacuation completes (must refuse/handle).

**Tooling.** Custom workload + key-movement tracker; iostat for rebalance IO; chaos for fault-on-rebalance.

**Report.** Moved-fraction vs ideal, rebalance time + foreground impact, balance histogram, correctness across topology change.

**Key points to hit**
- Assert ~1/N movement (detect bad hashing); vnode balance.
- Rebalance is background load vs foreground SLO (throttling test).
- Fault-on-rebalance + evacuation-before-removal; linearizability across change.

---

## Q6. Build an automated regression + stress + chaos platform.

**Model answer.**

**Clarify.** Products covered, release cadence, environments (bare-metal/k8s), existing CI, who consumes reports.

**Architecture.**
```
 CI/CD (per release) ──► Orchestrator ──► Provision env (k8s/bare-metal, pinned config)
                                  │
        ┌──────────┬──────────────┼───────────────┬───────────────┐
   Functional   Perf/baseline   Stress/soak    Chaos/fault     Integrity/linz
   (matrix)     (fio/warp/KV)   (long-run)     (Chaos Mesh)    (oracle/checker)
                                  │
                          Metrics+trace+logs (Prometheus/Grafana/OTel/Loki)
                                  │
                  Result store (time-series) ──► Auto-diff vs baseline
                                  │
                          Report (pass/fail, CDFs, RTO/RPO, regressions) ──► gate
```

**Design principles.** Declarative test definitions (data-driven matrices), reproducible pinned environments, every run captures full observability joined by trace IDs, automatic baseline comparison with statistical tolerance (not single-run), and a release gate. Self-service: a natural-language/agent interface to compose new test scenarios. Use **AI agents** to generate harness boilerplate, test cases, and reports; humans own the workload models, oracles, fault matrices, and thresholds.

**Metrics/SLO.** Coverage %, regression-detection rate, time-to-result per release, flake rate (must be low to be trustworthy).

**Report.** Per-release dashboard + gate decision + root-cause links.

**Key points to hit**
- Five test pillars (functional/perf/stress/chaos/integrity) under one orchestrator.
- Pinned reproducible env + full observability joined by IDs + auto baseline diff + gate.
- Declarative/data-driven; AI agents for boilerplate, humans own models/oracles/thresholds.
- Track flake rate — an untrustworthy gate is worse than none.

---

## Q7. A customer reports intermittent TTFT spikes in production. Design the investigation.

**Model answer.**

**Clarify.** Spike frequency/magnitude, correlation with load/time, which model/tenant, deployment topology, recent changes.

**Approach (localize layer first).** Use metrics to find when spikes happen and correlate: is it compute (GPU), network (RDMA), or storage (KV fetch)? Pull distributed traces for spiking requests to find the slow span. If it's the KV-read span, drill storage: P99 read at those timestamps, hit-ratio dips (eviction?), queue buildup (concurrency burst?), compaction/GC events (LSM stall?), slow disk (one bad NVMe dragging tail?), or RDMA jitter. Reproduce in the lab with the KV replayer at the suspected workload + overlay the suspected trigger (eviction/compaction/slow-disk).

**Likely culprits (ranked).** Eviction of hot prefix under capacity pressure → hit-ratio dip → recompute; compaction/GC tail; a single slow/dying NVMe; concurrency-burst queueing; cross-tenant noisy neighbor.

**Report.** Root cause with the metric→trace→log evidence chain, a reproducer, and a fix recommendation (capacity bump, compaction tuning, slow-disk ejection, QoS isolation), plus a regression test so it can't recur.

**Key points to hit**
- Localize compute/network/storage via metrics+trace before guessing.
- KV-specific tail sources: eviction/hit-ratio dip, compaction/GC, slow disk, queueing, noisy neighbor.
- Reproduce in lab; deliver evidence chain + fix + regression test.

---

## Q8. Design a multi-tenant QoS / isolation test for a shared KVCache store.

**Model answer.**

**Clarify.** Tenancy model, QoS guarantees (per-tenant BW/IOPS/latency SLO?), fairness policy, priority tiers.

**Model workload.** Multiple tenants with different profiles; a "victim" tenant at a fixed latency-sensitive rate and an "aggressor" tenant generating bursts/floods.

**Test matrix.** Aggressor floods (large writes, scan, high QPS) while measuring the victim's TTFT/P99 — does isolation hold? Vary: noisy-neighbor write flood, capacity hog (one tenant evicting another's hot prefixes), metadata QPS flood, and priority inversion. Verify per-tenant SLO enforcement, fair sharing, and that one tenant cannot evict another's data (cache isolation / quota).

**Metrics/SLO.** Victim P99/TTFT under aggression vs alone (degradation bounded), per-tenant hit ratio (no cross-tenant eviction), fairness index, quota enforcement.

**Fault matrix.** Aggressor + node failure simultaneously; tenant quota exhaustion.

**Tooling.** Multi-tenant replayer; per-tenant metrics labels.

**Report.** Isolation degradation matrix, fairness/quota verdict.

**Key points to hit**
- Victim vs aggressor; measure isolation degradation.
- Cross-tenant eviction (cache isolation/quota) is the subtle KV-specific risk.
- Per-tenant SLO + fairness + quota enforcement.

---

## Q9. Design a test to verify the "Shared-Everything = linear scale, no hotspot" claim.

**Model answer.**

**Clarify.** Scale range (nodes), interconnect (RDMA fabric), workload, balance metric definition.

**Model workload.** Uniform load (to test linearity) and skewed Zipfian load (to test no-hotspot), at fixed per-node offered load.

**Test matrix.** Scale node count (2→N), plot aggregate throughput and P99 vs nodes — assert near-linear throughput and bounded tail (efficiency = throughput(N)/(N×throughput(1))). Under Zipfian skew, measure per-node load distribution — assert no single node saturates (max/min load ratio bounded) because any node can serve any data. Compare to a shared-nothing baseline if available.

**Metrics/SLO.** Scaling efficiency (e.g., >85% linear), per-node load skew bounded, P99 stable as nodes grow.

**Fault matrix.** Remove a node at scale — does the rest absorb load without a hotspot?

**Tooling.** Distributed load gen across nodes; per-node resource metrics.

**Report.** Scaling curve + efficiency number, load-balance histogram under skew, P99-vs-scale.

**Key points to hit**
- Linearity (uniform) + no-hotspot (Zipfian skew) are two distinct claims to test.
- Scaling efficiency metric + per-node skew metric.
- Removing a node shouldn't create a hotspot (Shared-Everything property).

---

## Q10. Design a data-integrity test campaign across the whole storage lifecycle.

**Model answer.**

**Clarify.** Durability guarantees (replica/EC), checksum coverage, scrub schedule, supported faults.

**Model workload.** Write known-value/checksummed data, then exercise the full lifecycle: read-back, overwrite/version, migrate, rebalance, failover, upgrade, eviction/GC — verifying byte-equality at every stage.

**Test matrix.** Integrity after: normal R/W, crash mid-write (torn write), node/disk failure + rebuild, EC degraded read + reconstruction, corruption injection (detect + self-heal, no false serve), migration/rebalance reconciliation (count + checksum), rolling upgrade, eviction/recall. Plus linearizability under concurrent ops during faults.

**Metrics/SLO.** Zero undetected corruption, zero silent loss, 100% byte-equal recall, scrub detects 100% of injected corruption, linearizable histories.

**Fault matrix.** All of the above are the faults; emphasize fault-on-fault (corruption during rebuild).

**Tooling.** Checksum/known-value oracle, full-dataset reconciliation tool, scrub triggers, Jepsen/Porcupine-style checker, dmsetup/dd for corruption.

**Report.** Integrity verdict per lifecycle stage, corruption detection/repair rate, linearizability results.

**Key points to hit**
- Byte-equal oracle across every lifecycle stage, not just R/W.
- Corruption must be detected + self-healed, never silently served.
- Reconciliation after migration/rebalance; linearizability under fault; fault-on-fault.

---

## Q11. How would you decide what NOT to test / prioritize a limited test budget?

**Model answer.** Senior judgment is as much about scope as coverage. I prioritize by **risk = impact × likelihood × detectability**: data-loss/corruption and consistency bugs are highest impact (never cut), then SLO-critical paths (TTFT/P99 for the KV store), then common failure modes (single node/disk — likely), then rare cascading faults. I weigh what changed this release (regression risk concentrates in changed code/format), customer-reported pain, and what's hard to detect in the field (silent corruption, slow drift — worth proactive testing). I deliberately deprioritize low-impact, low-likelihood, easily-caught-elsewhere cases, and I make the trade-off explicit in the test plan with rationale so it's a decision, not an omission. I also lean on AI agents to expand cheap coverage (boilerplate matrices) so the budget goes to the hard, high-judgment tests.

**Key points to hit**
- Risk = impact × likelihood × detectability; never cut data-loss/consistency.
- Weight changed-code/format, customer pain, hard-to-detect-in-field.
- Make the trade-off explicit; use AI agents to cheaply broaden coverage.

---

## Q12. Design a test that proves the KVCache store actually improves end-to-end inference (not just storage micro-benchmarks).

**Model answer.**

**Clarify.** Reference model(s), serving engine (vLLM/SGLang), workload (chat/long-context/RAG), baseline = no external KV.

**Model workload.** Realistic serving trace (shared system prompt, multi-turn, mixed context lengths) replayed through the real engine.

**Test matrix.** A/B: (A) engine with HBM/DRAM only vs (B) engine + MeshFusion L3. Measure end-to-end: **TTFT, TPOT, QPS at fixed SLO, GPU utilization, and cost-per-token**. Sweep concurrency and context length to find where the external tier helps most (long-context/high-reuse) and any regime where it hurts (low reuse + slow fetch). Correlate storage-side metrics (hit ratio, P99 read) with the e2e gains to prove causation, and verify output **correctness is identical** (the cache must not change model outputs).

**Metrics/SLO.** TTFT −50% / QPS 2–5× (validate XSKY's claims), GPU util up, identical output correctness, hit ratio explaining the gain.

**Fault matrix.** Store degraded (slow/partial) — does e2e gracefully fall back to recompute without errors?

**Tooling.** Real vLLM/SGLang + LMCache/Mooncake connector + production-like trace; e2e + storage metrics joined.

**Report.** A/B e2e deltas with confidence, the regime map (when it helps/hurts), correctness proof, causation via correlated storage metrics.

**Key points to hit**
- A/B with vs without external KV on real engine; e2e metrics (TTFT/TPOT/QPS/GPU/cost).
- Validate the 2–5× QPS / −50% latency claims and prove identical output correctness.
- Correlate storage hit-ratio/P99 to e2e gain (causation); test graceful fallback when store degraded.
