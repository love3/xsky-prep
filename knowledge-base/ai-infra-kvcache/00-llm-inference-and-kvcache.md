# 00 - LLM Inference and KVCache

> Goal: understand exactly what KVCache is, why it exists, how big it gets, and
> the metrics (TTFT/TPOT) that storage performance ultimately moves. This is the
> foundation for treating KVCache as a storage workload (file 01).

## 1. The transformer attention recap (just enough)

A decoder-only LLM (GPT/Llama family) generates text one token at a time. Each
transformer layer computes self-attention. For each token, the model projects
the hidden state into three vectors: **Q (query)**, **K (key)**, **V (value)**.

Attention for the current token = softmax(Q . K^T / sqrt(d)) . V, computed
against the **K and V of all previous tokens** in the sequence.

Key fact: K and V of past tokens do not change as new tokens are generated. So
instead of recomputing them every step (O(n^2) waste), we **cache** them. That
cache is the **KVCache (KV 缓存)**.

```
token_0  token_1  token_2  ... token_n   (the prompt + generated so far)
  |        |        |            |
  K0,V0    K1,V1    K2,V2  ...   Kn,Vn    <-- stored per layer, per attention head
  \________________________________/
            this is the KVCache
```

Without KVCache: generating token n+1 reprocesses all n tokens -> O(n^2) total.
With KVCache: each new token only computes its own K,V and attends to the stored
ones -> O(n) incremental. KVCache trades memory for compute. The memory cost is
the whole problem.

## 2. Two phases of inference: PREFILL and DECODE

A request is processed in two distinct phases with very different resource
profiles. Knowing this cold is interview-critical.

| Aspect | PREFILL (预填充) | DECODE (解码) |
|--------|------------------|----------------|
| What happens | Process the entire input prompt at once | Generate output tokens one at a time |
| KVCache action | **Builds** K,V for all input tokens (bulk write) | **Reads** all prior K,V + **appends** one token's K,V |
| Bottleneck | Compute-bound (big matmuls, GPU FLOPs) | Memory-bandwidth-bound (must read all KV each step) |
| Parallelism | All prompt tokens in parallel | Strictly sequential (token t needs token t-1) |
| Latency metric | Dominates **TTFT** (time to first token) | Determines **TPOT / ITL** (time per output token / inter-token latency) |
| Duration | One big step | Many small steps (one per output token) |

```
Request lifecycle:
  [prompt arrives]
       |
       v
  PREFILL: read prompt (P tokens) ----> compute K,V for all P tokens ---> first token
       |                                  (KVCache now holds P entries)
       |  <----------------- TTFT ----------------->
       v
  DECODE: loop {
            read full KVCache (grows each step)
            compute next token
            append its K,V to KVCache
          } until EOS or max_tokens
       |  <-- TPOT --><-- TPOT --><-- TPOT -->
```

Why storage cares:
- **Prefill** is where KVCache is bulk-produced. If we can **fetch** an already
  computed prefix's KV from storage instead of recomputing it, we shrink prefill
  work and cut TTFT. This is the single biggest storage lever (prefix caching,
  file 01).
- **Decode** is bandwidth-bound and tail-latency sensitive. If KVCache lives in
  external storage, the read path must sustain low, stable latency or TPOT
  suffers.

## 3. KVCache sizing math (memorize this)

Size of KVCache for one sequence:

```
kv_bytes = 2 * num_layers * num_kv_heads * head_dim * seq_len * dtype_bytes
           ^
           K and V (two tensors)
```

- `2`            : one for K, one for V
- `num_layers`   : transformer layers (e.g. 80 for a 70B model)
- `num_kv_heads` : KV heads. With GQA (Grouped-Query Attention) this is smaller
                   than the number of query heads. (MHA: kv_heads = query_heads;
                   MQA: kv_heads = 1; GQA: in between.)
- `head_dim`     : dimension per head (e.g. 128)
- `seq_len`      : number of tokens cached (prompt + generated)
- `dtype_bytes`  : 2 for FP16/BF16, 1 for FP8/INT8

Total memory also scales with **batch size** (concurrent sequences): multiply by
the number of active sequences.

### Worked example: a Llama-70B-class model, 128K context

Assume (typical 70B config):
- num_layers = 80
- num_kv_heads = 8   (GQA: 64 query heads -> 8 KV heads)
- head_dim = 128
- dtype = BF16 -> 2 bytes
- seq_len = 128 * 1024 = 131072 tokens

Per-token, per-sequence bytes (the part independent of seq_len):
```
per_token = 2 * 80 * 8 * 128 * 2
          = 2 * 80 * 8 * 256
          = 327,680 bytes  ~= 320 KiB per token
```

Full 128K context for ONE sequence:
```
kv_bytes = 327,680 * 131,072
         = 42,949,672,960 bytes
         ~= 40 GiB  for a single 128K-token sequence
```

That is ~40 GiB of KVCache for **one** long-context request. An 80GB H100 can
hold maybe one such sequence after weights. Now imagine batching 50 concurrent
users, or multi-turn agents that keep growing context -> hundreds of GiB to TiB.
That is the **memory wall**.

Sanity check with a smaller/typical case (7B model, 8K context, MHA):
```
2 * 32 layers * 32 kv_heads * 128 * 8192 * 2 bytes
= 2 * 32 * 32 * 128 * 8192 * 2
~= 4.3 GiB per sequence
```

### Quick reference table (per-token KV size, BF16)

| Model class | layers | kv_heads | head_dim | per-token KV | 128K-context KV |
|-------------|--------|----------|----------|--------------|------------------|
| 7B (MHA)    | 32     | 32       | 128      | ~512 KiB     | ~64 GiB |
| 13B (MHA)   | 40     | 40       | 128      | ~800 KiB     | ~100 GiB |
| 70B (GQA-8) | 80     | 8        | 128      | ~320 KiB     | ~40 GiB |

GQA dramatically reduces KVCache (8 vs 64 KV heads), which is why modern large
models use it. As a tester, always confirm the model's GQA/MQA config before
predicting KVCache IO volume.

## 4. Continuous batching (连续批处理)

Static batching wastes the GPU: all requests in a batch must finish before new
ones start, and they finish at different times. **Continuous batching** (a.k.a.
in-flight / iteration-level batching, popularized by Orca and vLLM) instead
schedules at the granularity of a single decode step:

```
step t:   [reqA decode][reqB decode][reqC prefill]   <- mixed
step t+1: [reqA decode][reqB done -> evicted][reqD prefill enters]
step t+2: [reqA decode][reqD decode][reqE prefill]
```

Implications for storage / KVCache:
- The set of active sequences (and thus the resident KVCache working set)
  changes every iteration -> bursty, churny allocation and eviction.
- vLLM's **PagedAttention** stores KVCache in fixed-size **blocks/pages** (like
  OS virtual memory) rather than one contiguous buffer per sequence. This
  reduces fragmentation and is the unit that gets cached, shared, evicted, and
  offloaded. The block is the natural "object" for an external KV store
  (file 01).

## 5. The memory wall (显存墙 / HBM capacity wall)

```
                 HBM capacity (fixed, expensive)
                 ┌───────────────────────────────┐
   model weights │██████████████                 │
   KVCache       │              ███████████████  │ <- grows with context * batch
                 └───────────────────────────────┘
                            ^ collision = OOM / preemption / recompute
```

Consequences when KVCache exceeds HBM:
- Requests get **preempted** and their KVCache **recomputed** later (wasted
  compute, latency spikes).
- Max batch size is capped -> low GPU utilization, low QPS.
- Long context becomes impractical to keep "warm".

The escape route (the entire reason this role exists): **tier KVCache out of
HBM** into host DRAM (L2) and external NVMe / distributed storage (L3), and
**reuse** it across requests via prefix caching. That converts an HBM capacity
problem into a storage performance problem -> see file 01 and 02.

## 6. KV quantization / compression (shrinking the IO volume)

Because KVCache dominates memory and IO, a common lever is to store K and V in a
**smaller dtype**: FP8 or INT8 instead of BF16 halves KV bytes (dtype_bytes 2 ->
1), directly halving offload write volume, store capacity, and read bandwidth.
More aggressive schemes quantize to 4-bit or apply per-channel/per-token scaling.

```
BF16 KV  : 2 bytes/elem   (baseline)
FP8 KV   : 1 byte/elem    -> ~50% IO + capacity reduction
INT4 KV  : 0.5 byte/elem  -> ~75% reduction, more accuracy risk
```

Tradeoff: smaller KV = less IO/capacity but potential accuracy loss. LMCache's
`compress` control (file 02) is exactly this. For a tester this adds a dimension:
verify (a) the storage IO volume drops as expected, and (b) generated-token
quality stays within an accuracy bound vs the full-precision baseline - a fast
store that quietly corrupts output quality is a defect.

## How to TEST this (foundational checks)

Even before testing a storage product, a senior tester validates the workload
model itself.

- **KVCache sizing validation:** given a model config, compute expected KV bytes
  per token and per request; instrument the serving stack (vLLM `--num-gpu-blocks`,
  block_size) and confirm measured GPU memory matches the formula within a few
  percent. A wrong model assumption invalidates the whole IO model.
- **Phase separation metrics:** measure TTFT and TPOT independently under load.
  Scenarios: short prompt/long output (decode-heavy) vs long prompt/short output
  (prefill-heavy). These stress different parts of the storage path.
- **Batch scaling curve:** sweep batch size; plot KVCache memory and throughput.
  Find the knee where HBM saturates and preemption/recompute begins (visible as
  TTFT spikes and a throughput plateau).
- **What breaks:** OOM and request preemption when batch * context exceeds HBM;
  TPOT degradation as context grows (more KV to read per step); TTFT cliff when
  prefix cache misses force full recompute.
- **Key metrics:** TTFT (p50/p95/p99), TPOT/ITL, tokens/sec throughput, GPU
  memory utilization, preemption/recompute count, active-sequence count.

## Interview soundbites

- "KVCache trades compute for memory: it caches per-token K and V so each new
  token is O(n) instead of O(n^2) - the memory cost is the entire problem."
- "Prefill is compute-bound and sets TTFT; decode is memory-bandwidth-bound and
  sets TPOT. Storage helps prefill by serving cached prefixes and must keep
  decode reads low-tail."
- "KV size = 2 * layers * kv_heads * head_dim * seq_len * dtype_bytes; a 70B
  GQA model at 128K context is ~40 GiB for a single sequence."
- "GQA/MQA shrink KVCache by cutting KV heads - always check the model's KV-head
  count before estimating IO volume."
- "Continuous batching plus PagedAttention turn KVCache into fixed-size blocks
  that churn every iteration - that block is the object an external KV store
  manages."
- "When KVCache exceeds HBM you hit the memory wall: preemption, recompute,
  capped batch size. Tiering KV to DRAM and external storage turns a capacity
  problem into a storage-performance problem."
