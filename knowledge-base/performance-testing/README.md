# Performance Testing

How to measure distributed-storage performance **correctly** and turn raw numbers
into defensible conclusions. The recurring theme: averages lie, tails matter, and
the load model you choose decides what your numbers even mean.

## Files

| File | Topic | One-liner |
|------|-------|-----------|
| [00-metrics-and-statistics.md](./00-metrics-and-statistics.md) | Latency percentiles, throughput/IOPS/BW/QPS, TTFT, coordinated omission, Little's Law, USE, open vs closed loop | The statistics you must get right or every result is suspect. |
| [01-workload-modeling.md](./01-workload-modeling.md) | RW ratio, IO size mix, access distribution (Zipfian/hotspot), hot/cold, concurrency, object count, ramp; abstracting LLM/KVCache into parameters; JD→test matrix | Build a workload that resembles production, not a synthetic fantasy. |
| [02-tools-fio-cosbench-ycsb.md](./02-tools-fio-cosbench-ycsb.md) | fio, COSBench/warp/s3-benchmark, YCSB, redis-benchmark/memtier, wrk/wrk2, vdbench | The toolbox, with runnable commands and how to read output. |
| [03-bottleneck-analysis.md](./03-bottleneck-analysis.md) | CPU/mem/disk/network/locks/queues, Linux tools, USE + drill-down method, walkthroughs | Systematically find *why* it's slow. |

## The workflow

```
 1. Define SLO/question  ->  2. Model workload (01)  ->  3. Pick tool (02)
        ^                                                       |
        |                                                       v
 6. Conclude + regression gate <- 5. Analyze bottleneck (03) <- 4. Run + collect metrics (00)
```

## Golden rules

1. **Report percentiles (P50/P99/P999), not just mean.** Tail latency is the SLA.
2. **Beware coordinated omission** — use open-loop tools (wrk2) or HdrHistogram.
3. **State the load model** (open vs closed loop) and concurrency with every number.
4. **One variable at a time**; sweep it (QD, object size, client count).
5. **Warm up / precondition**, then measure steady state; discard the ramp.
6. **Always capture system metrics alongside** (USE) so a number has an explanation.

## AI-Infra hooks

- KVCache cares about **TTFT** and **P99 read latency** of the NVMe tier.
- Hotspot / Zipfian access models matter for cache-tier eviction testing.
- Cross-ref the data path in `../storage-protocols-media/`.
