# AI-Infra KVCache Storage - Index

This is the core knowledge area for the XSKY Senior Storage Test Engineer role.
It explains LLM inference, why KVCache becomes a storage workload, how it is
tiered and disaggregated, the systems that matter (Mooncake, LMCache, vLLM,
SGLang), the XSKY MeshFusion (星飞推理存储) design, and how to test a KVCache store.

## Reading order

| Order | File | What you learn |
|-------|------|----------------|
| 1 | `00-llm-inference-and-kvcache.md` | LLM inference flow, prefill vs decode, KVCache definition and sizing math, TTFT/TPOT, continuous batching, the memory wall. |
| 2 | `01-kvcache-storage-access-model.md` | **The job's core skill:** how KVCache maps to a storage access model and pressure model; write/read patterns, write amplification, aggregate-small-to-sequential, scenario-to-IO mapping table. |
| 3 | `02-kvcache-tiering-and-systems.md` | L1/L2/L3 tiering, promotion/eviction/prefetch, PD disaggregation, Mooncake Store + Conductor, LMCache, vLLM/SGLang integration, XSKY MeshFusion deep dive, and how to validate it. |
| 4 | `03-testing-kvcache-storage.md` | A concrete test plan: functional, performance, reliability; metrics/SLOs; a worked test matrix. |

## One-paragraph mental model

LLM serving spends HBM (GPU memory) storing the attention **KVCache** for every
token in every active sequence. Context windows and multi-turn agentic sessions
make this explode past HBM capacity (the "memory wall"). The fix is to treat
KVCache as data that can be **reused** (prefix caching), **moved** (PD
disaggregation), and **tiered** out of HBM into host DRAM and then into external
NVMe / distributed storage (L3). XSKY MeshFusion is exactly that L3: a
shared-everything, RDMA + GPU Direct Storage KVCache store that gives near-DRAM
performance at roughly 1/100 the cost, so long-context inference can resume in
seconds and serve 2-5x more QPS. Your job as a tester is to model that serving
workload as a storage access/pressure model and prove the store is correct, fast
at P99/P999, and resilient under failure.
