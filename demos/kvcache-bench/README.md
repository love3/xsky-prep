# Demo 2 — KVCache Workload Simulator & Benchmark (the XSKY differentiator)

Simulates **LLM inference KVCache** workloads against a **tiered cache
(L1 HBM → L2 DRAM → L3 NVMe)** and measures what a storage test engineer cares about:
**cache hit ratio, TTFT, P99/P999 latency, bytes moved per tier, and write
coalescing**. This is the model behind XSKY **MeshFusion** (KVCache L3 store).

> The JD's core ask is *"abstract the upper business flow into a storage access model
> and pressure model."* This demo does exactly that: it turns serving scenarios
> (long-context, multi-turn, hotspot, multi-tenant) into a KVCache read/write stream
> and benchmarks the storage tiers under them.

## What it models (and what's real)

- **KVCache sizing math** (`per_token = 2·layers·kv_heads·head_dim·dtype`): e.g.
  llama2-70b = 320 KiB/token → **40 GiB for a 128K context** (the memory wall).
- **Prefill vs decode**: prefill looks up prompt blocks (reuse on hit, "compute"+store
  on miss); decode appends new KV blocks (writes).
- **Prefix caching**: block keys are prefix-chained content hashes, so shared prompts
  (system prompts, RAG docs, multi-turn history) reuse cached KV across requests.
- **Tiering**: L1 (in-proc LRU) → L2 (dict / **real Redis** in docker) → L3 (**local
  files = NVMe pool / MeshFusion**), with promotion, LRU eviction/demotion, prefetch.
- **Write coalescing**: L3 aggregates many small block "pages" into one sequential
  write (MeshFusion's key optimization) — measured as `L3_agg_factor`.
- **Real vs modeled**: storage latency (L2/L3 IO) is **really measured**; GPU compute
  and HBM access are **modeled** constants (we have no GPU). That is precisely the
  slice a storage tester owns.

## Run (light mode — no infra)

```bash
cd demos/kvcache-bench
python3 -m venv ../../.venv && source ../../.venv/bin/activate
pip install -e ../common && pip install -r requirements.txt

bash scripts/run_light.sh
# or:
python run_sim.py --sizing                       # KVCache footprint math
python run_sim.py --scenario all --concurrency 16
KVC_AGGREGATE=0 python run_sim.py --scenario hotspot_shared_prompt   # see write coalescing off
```

Example result (hit ratio rises with reuse; TTFT falls):

```
long_context           hit=2%    ttft_p99=3200ms   (no reuse, heavy prefill writes)
multi_turn             hit=70%   ttft_p99=150ms    (within-session prefix reuse)
hotspot_shared_prompt  hit=82%   ttft_p99=290ms    (shared RAG prompt reused)
multi_tenant           hit=40%   ttft_p99=260ms
```

## Run against real Redis (docker mode)

```bash
docker compose up -d
KVC_MODE=docker python run_sim.py            # L2 = real Redis (measures real RTT)
```

## Layout

```
kvcache/model.py       # KVCache sizing math + prefix-chained block hashing
kvcache/config.py      # APP_MODE + tier capacities + modeled latencies + aggregate toggle
kvcache/tiers.py       # L1 LRU mem / L2 dict|Redis / L3 file tier (+ write coalescing)
kvcache/cache.py       # TieredKVCache: get/put, promotion, eviction, prefetch, metrics
kvcache/workload.py    # scenario -> sessions of requests (the access/pressure model)
kvcache/simulator.py   # replay workload, model prefill/decode, collect TTFT + hit ratio
run_sim.py             # CLI: sizing + scenarios -> report
tests/test_kvcache.py  # reuse, eviction, promotion, prefetch, integrity, coalescing
```

## Interview talking points

- I can **derive the KVCache footprint** and explain why it overflows HBM → tiering.
- I **abstracted serving scenarios into a storage access/pressure model** and built a
  parameterized benchmark (the exact JD requirement).
- Hit ratio is the headline KVCache metric; I show how **multi-turn and shared-prefix**
  workloads drive it up, and how **long-context** stresses write throughput.
- I measure **write coalescing** (`agg_factor`) to validate MeshFusion's small-page →
  sequential-write optimization, and **P99/P999 TTFT** for SLO stability.
- Test angles covered: reuse correctness, eviction/promotion, prefetch hot-start,
  end-to-end integrity, and behavior under cache pressure.
