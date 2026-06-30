# XSKY Senior Storage Test Engineer — Interview Prep Kit

Everything to prepare for the **XSKY (星辰天合) Senior Storage Test Engineer** role:
a skills map, a practical knowledge base, three **runnable** storage-test demo
projects, and a mock-interview question bank with model answers.

The role is **testing high-performance distributed storage for AI Infra**, with a
strong emphasis on **KVCache acceleration for LLM inference** (XSKY's **MeshFusion /
AIMesh** line: L1 HBM → L2 DRAM → L3 NVMe tiering, Shared-Everything + RDMA, and
integration with Mooncake / LMCache / vLLM / SGLang).

- Job description: [`JD.md`](./JD.md)
- **Skills & tech-stack analysis (start here):** [`skills-and-tech-stack.md`](./skills-and-tech-stack.md)

---

## What's inside

| Folder | What it is |
| ------ | ---------- |
| [`skills-and-tech-stack.md`](./skills-and-tech-stack.md) | **Task 1** — the JD decomposed into ranked skill pillars + a tech-stack checklist + how XSKY's products map to the role. |
| [`knowledge-base/`](./knowledge-base) | **Task 2** — 7-area self-learning KB (45 markdown files): AI-Infra/KVCache, distributed storage, protocols/media, performance testing, reliability/chaos, components, observability/automation. Every file has a "How to TEST this" angle + "Interview soundbites". |
| [`demos/`](./demos) | **Task 3** — three runnable test projects (below). |
| [`interview/`](./interview) | **Task 4** — 130+ mock Q&A with senior-level model answers across distributed storage, KVCache/AI-Infra, performance, reliability/chaos, components, test-design scenarios, and behavioral/AI-agent. |

### The three demo projects (`demos/`)

| Demo | Maps to | What it does |
| ---- | ------- | ------------ |
| [`s3-storage-test-suite/`](./demos/s3-storage-test-suite) | XEOS / object storage | Functional + consistency + **perf (P99/P999, IOPS, hotspot, mixed IO)** tests for S3, against in-process `moto` (light) or real **MinIO** (docker). |
| [`kvcache-bench/`](./demos/kvcache-bench) | **MeshFusion / KVCache** | Simulates LLM serving (prefill/decode, prefix reuse, multi-turn, hotspot) against an **L1/L2/L3 tiered cache**; measures **hit ratio, TTFT, write coalescing**. The role's differentiator. |
| [`chaos-reliability-test/`](./demos/chaos-reliability-test) | distributed KV (etcd/Ceph) | **Fault injection** (failover, partition, corruption) + a real **linearizability checker** + a chaos **soak** with a consistency gate. |
| [`common/`](./demos/common) | (shared) | `storagebench` toolkit: latency percentiles, workload generators (Zipf/hot-cold), report generation. |

---

## Prerequisites & platform support (macOS + Linux)

Runs on **macOS (incl. Apple Silicon M-series)** and **Linux**. You need **Python
3.11+**; **Docker** is optional (only for the "docker" mode of each demo). Light
mode needs **no infra** — pure Python.

**macOS (Homebrew):**
```bash
brew install python@3.11 git
brew install --cask docker        # optional, for docker mode (MinIO/Redis/etcd)
```
**Linux (Debian/Ubuntu):**
```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv git
```

All Python deps (boto3, moto, redis, pytest, ...) ship native arm64 + Linux wheels.
The run scripts auto-detect your interpreter (`.venv` → `python3` → `python`), so
they work on macOS where only `python3` exists.

---

## Quick start

One shared virtualenv works for all three demos.

```bash
python3 -m venv .venv && source .venv/bin/activate     # macOS/Linux
pip install -e demos/common                            # shared toolkit

# Demo 1 — object storage (functional + consistency + perf)
cd demos/s3-storage-test-suite && pip install -r requirements.txt
bash scripts/run_light.sh && cd ../..

# Demo 2 — KVCache benchmark (the differentiator)
cd demos/kvcache-bench && pip install -r requirements.txt
bash scripts/run_light.sh && cd ../..

# Demo 3 — chaos / reliability (fault injection + linearizability)
cd demos/chaos-reliability-test && pip install -r requirements.txt
bash scripts/run_light.sh && cd ../..
```

Each demo also has a `docker-compose.yml` (MinIO / Redis / etcd) for a realistic
"docker" mode, and a README with the exact commands + Azure-/XSKY-style mapping.

---

## How it all ties together (one story for the interview)

```
  KVCache serving workload            tiered KVCache store            distributed KV / object store
  (prefill/decode, multi-turn) ─────▶ L1 HBM → L2 DRAM → L3 NVMe ────▶ quorum replication, failover,
  abstracted into an access &         (MeshFusion analogue:            partition tolerance, integrity
  pressure model  [Demo 2]            write coalescing, hit ratio)     [Demo 3]   +  S3 object API [Demo 1]
        \__________________________________  shared metrics/report toolkit  __________________________/
                                              (P99/P999, throughput, reports)
```

Narrative: *"I can take an LLM-serving workload, abstract it into a storage access &
pressure model, build a benchmark for the KVCache tiers (hit ratio, TTFT, P99, write
coalescing), and validate the underlying distributed store's reliability with fault
injection and a linearizability checker — all reproducibly, on a laptop."*

---

## Suggested study order

1. `skills-and-tech-stack.md` → `knowledge-base/ai-infra-kvcache/` (the differentiator).
2. `knowledge-base/distributed-storage/` + `performance-testing/` + `reliability-chaos-testing/`.
3. Run all three demos; read their code; be able to explain every metric.
4. `knowledge-base/components/` + `storage-protocols-media/` + `observability-automation/`.
5. `interview/` — rehearse out loud, especially `02-kvcache-aiinfra-qa.md` and
   `06-test-design-and-scenario-qa.md`.

## Verify everything

```bash
cd demos/s3-storage-test-suite   && pytest -q           # 13 tests
cd ../kvcache-bench              && pytest -q           # 7 tests
cd ../chaos-reliability-test     && pytest -q           # 8 tests
```

> Note: the demos **simulate** the storage systems locally (no GPU/RDMA/NVMe hardware
> needed). They are designed to demonstrate the *test engineering* — workload modeling,
> metrics, fault injection, consistency checking — which is exactly this role.
