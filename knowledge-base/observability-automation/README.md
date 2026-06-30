# Observability & Automation Knowledge Base

Practical, interview-focused notes for a **Senior Storage Test Engineer** at XSKY
(星辰天合). The components folder (`../components/`) covers *what* you test; this
folder covers *the environment, tooling, and engineering practice* you need to
test distributed storage at scale and to localize complex problems fast.

The XSKY JD emphasizes three things this folder maps to directly:
1. Deep Linux/networking fundamentals for storage.
2. Cloud-native deployment (containers/Kubernetes) of storage systems and tests.
3. Observability (logs + metrics + traces) to localize problems, plus building a
   test-automation platform with an **AI-agent-native** workflow.

## File index

| File | Topic | Why it matters |
|------|-------|----------------|
| `00-linux-networking-for-storage.md` | Linux internals + networking for storage | The IO stack, page cache, schedulers, NUMA, cgroups, TCP/RDMA tuning, core diagnostic tools |
| `01-containers-kubernetes.md` | Docker + Kubernetes for storage testing | PV/PVC/CSI, StatefulSets, deploying storage + test clusters, chaos injection |
| `02-observability-logs-metrics-trace.md` | The three pillars | Prometheus/Grafana, OpenTelemetry tracing, RED/USE, worked problem localization |
| `03-test-automation-and-cicd.md` | Test platform + CI/CD + AI agents | pytest design, stress/soak/consistency pipelines, gating, delegating work to AI agents |

## How these fit together

```
   +-------------------- Test Automation Platform ---------------------+
   |  pytest framework | fault injection | report gen | CI/CD gating   |
   +-------------------------------------------------------------------+
            |                         |                      |
   deploy & control          observe & assert         localize failures
            v                         v                      v
   +----------------+      +-------------------+    +--------------------+
   | Kubernetes/CSI |      | Prometheus/Grafana|    | logs + metrics +   |
   | StatefulSets   |      | OpenTelemetry     |    | traces correlated  |
   | Chaos Mesh     |      | (RED/USE methods) |    | (drill-down)       |
   +----------------+      +-------------------+    +--------------------+
            |                                              |
            +--------------- Linux + Networking base ------+
              (block IO stack, page cache, NUMA, TCP/RDMA)
```

## Recurring testing themes
- **Reproduce, then observe**: every fault test needs a metric/log/trace that
  *proves* what happened, not just pass/fail.
- **Automate the boring, focus humans on the hard**: CRUD/boilerplate to agents,
  failure analysis and test design to the senior engineer.
- **Localize fast**: when P99 spikes, you should drill metrics → traces → logs in
  minutes, not hours.

Read the soundbites at the end of each file first if cramming.
