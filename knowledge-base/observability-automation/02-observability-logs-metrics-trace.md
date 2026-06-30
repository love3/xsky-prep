# Observability — Logs, Metrics, Traces (problem localization)

The XSKY JD explicitly asks for the ability to **localize complex storage
problems** by combining logs, metrics, and traces. Observability is not
"collecting data" — it's being able to answer *new* questions about your system
without shipping new code. This file covers the three pillars, the Prometheus
model, RED/USE methods, and a worked localization example.

## The three pillars

```
   METRICS                LOGS                    TRACES
   "how much / how fast"  "what happened, exactly" "where did the time go"
   aggregated numbers     discrete events          one request across services
   cheap, always-on       rich, high volume        sampled, causal
   -> detect & alert      -> root-cause detail     -> localize across hops
        \                      |                       /
         +----- correlate via shared IDs (trace_id, request_id, time) -----+
```

No single pillar is enough. Metrics tell you *something* is wrong (P99 up);
traces tell you *where* (which service/hop); logs tell you *why* (the exact error
on that node). Correlation (shared `trace_id`/`request_id` + aligned timestamps)
is what makes localization fast.

## Pillar 1 — Structured logging

Log **structured** (JSON/key-value), not free text, so you can filter and
aggregate.

```json
{"ts":"2024-05-01T10:21:33.512Z","level":"WARN","service":"osd.5",
 "pg":"3.1a","op":"write","latency_ms":812,"trace_id":"a1b2c3",
 "msg":"slow op","client":"10.0.0.7"}
```

Good practice:
- Consistent fields: `ts, level, service, trace_id, request_id`.
- Levels used meaningfully (ERROR = actionable, WARN = degraded, INFO = lifecycle,
  DEBUG = diagnostic).
- Include correlation IDs so a log line links to its trace.
- Centralize: Loki / ELK (Elasticsearch+Logstash+Kibana) / OpenSearch. Query by
  trace_id or label.

```bash
# Loki/LogQL example: slow ops on osd.5 in last 15m
{service="osd.5"} | json | latency_ms > 500
```

## Pillar 2 — Metrics (Prometheus model)

Prometheus **scrapes** `/metrics` endpoints (pull model), stores time series
keyed by metric name + labels.

### The four metric types

| Type | Meaning | Example | Query note |
|------|---------|---------|------------|
| **Counter** | monotonically increasing | `requests_total`, `bytes_written_total` | use `rate()` |
| **Gauge** | goes up and down | `memory_used_bytes`, `pg_active` | use directly / `avg` |
| **Histogram** | bucketed distribution | `op_latency_seconds_bucket` | `histogram_quantile()` for P99 |
| **Summary** | client-side quantiles | `op_latency{quantile="0.99"}` | can't aggregate across instances |

Histogram vs Summary (common interview point): histograms bucket on the server
side so you can **aggregate across instances** and compute quantiles at query
time (`histogram_quantile`); summaries compute quantiles in the client and
**cannot be meaningfully averaged** across instances. Prefer histograms for
latency in distributed systems.

### PromQL basics

```promql
# request rate per second over 5m
rate(http_requests_total[5m])

# error ratio
sum(rate(http_requests_total{code=~"5.."}[5m]))
  / sum(rate(http_requests_total[5m]))

# P99 latency from a histogram
histogram_quantile(0.99, sum(rate(op_latency_seconds_bucket[5m])) by (le))

# per-OSD latency, top offenders
topk(5, histogram_quantile(0.99,
  sum(rate(osd_op_latency_seconds_bucket[5m])) by (le, osd)))

# etcd leader instability
increase(etcd_server_leader_changes_seen_total[10m]) > 0
```

`rate()` vs `increase()`: `rate` = per-second average over the window;
`increase` = total over the window. Always `rate()` a counter before aggregating.

### Grafana
Dashboards over PromQL. For storage: cluster health, IOPS/throughput,
latency percentiles (P50/P99/P999), per-OSD/per-node breakdown, recovery/backfill
progress, disk/network saturation. Variables (`$osd`, `$pool`) for drill-down.

## Pillar 3 — Distributed tracing (OpenTelemetry)

A **trace** follows one request across services as a tree of **spans**.

```
trace_id=a1b2c3
[ S3 PUT request                                              ] 120ms
   [ RGW handle ........                            ]  90ms
      [ RADOS write op .................. ]          75ms
         [ primary OSD apply ..... ]                 60ms
            [ replicate to OSD.2 ..]                 40ms  <- the slow hop!
            [ rocksdb commit . ]                     12ms
```

- **Span**: a timed operation with `trace_id`, `span_id`, `parent_span_id`,
  attributes (tags), and events.
- **Context propagation**: the `trace_id` is passed across service boundaries
  (HTTP headers / RPC metadata) so spans stitch into one trace.
- **OpenTelemetry (OTel)**: vendor-neutral SDK + collector to generate/export
  spans (and metrics/logs). Backends: Jaeger, Tempo, Zipkin.
- **Sampling**: trace a fraction (head sampling) or keep interesting ones
  (tail sampling) to control overhead.

For storage, tracing pinpoints *which hop* (gateway → primary OSD → replica →
RocksDB) adds latency — invaluable when P99 spikes but per-node metrics all look
"kind of busy."

## Two methods for "what do I even look at"

### RED (for request-driven services / gateways)
- **R**ate — requests/sec
- **E**rrors — failed requests/sec
- **D**uration — latency distribution (P50/P99/P999)

### USE (for resources: disks, CPU, NICs, memory)
- **U**tilization — % busy
- **S**aturation — queued work (run queue, IO queue depth, retransmits)
- **E**rrors — error counts (disk errors, NIC drops, OOM)

Use RED on the service layer (RGW/S3, RBD), USE on every resource (OSD disks,
NUMA nodes, NICs). Together they cover "is the service bad?" and "which resource
is the cause?"

## Alerting
- Alert on **symptoms** (SLO breaches: P99 > X, error ratio > Y) not just causes;
  add cause-based alerts (etcd no leader, disk near full) as helpers.
- Avoid alert fatigue: use `for:` durations, severity tiers, and runbooks.

```yaml
# Prometheus alerting rule
- alert: StorageP99LatencyHigh
  expr: histogram_quantile(0.99,
          sum(rate(osd_op_latency_seconds_bucket[5m])) by (le)) > 0.5
  for: 10m
  labels: { severity: critical }
  annotations:
    summary: "OSD op P99 latency > 500ms for 10m"
    runbook: "https://wiki/runbooks/osd-latency"
```

## Worked localization example: "P99 write latency spiked at 10:20"

This is the kind of walk-through the JD wants you to narrate.

```
1) METRICS (detect + scope)
   - Grafana: cluster P99 write latency 12ms -> 800ms at 10:20. (RED: Duration up)
   - Error rate flat (not an error storm). Throughput slightly DOWN.
   - Drill by label: topk by osd -> osd.5 dominates the P99.
   - USE on osd.5's disk: iostat-equivalent metric await 0.4ms -> 40ms,
     queue depth high, %util pinned. Saturation/latency on ONE disk.

2) TRACES (localize the hop)
   - Pull a slow trace (trace_id from a slow-op log or exemplar on the histogram).
   - Span tree shows: RGW fast, primary OSD fast, but "replicate to osd.5" span
     = 750ms. Confirms the replica write to osd.5 is the slow hop, not the client
     or the network gateway.

3) LOGS (root cause)
   - Query logs {service="osd.5"} around 10:20:
     -> "slow op", "bluestore rocksdb stall", and kernel log "nvme: I/O timeout".
   - RocksDB metric: actual-delayed-write-rate > 0 AND device errors rising.
   => A failing/slow NVMe on osd.5 caused RocksDB compaction stalls, slowing
      every PG whose write must commit on osd.5.

4) CONFIRM + FIX
   - Correlate: smartctl/NIC clean, disk reallocated-sectors climbing.
   - Action: set osd.5 out -> backfill elsewhere -> P99 returns to 12ms.
   - Regression guard: add alert on per-disk await + rocksdb delayed-write-rate.
```

The point: **metrics scope it, traces localize the hop, logs explain why** — and
correlation IDs + aligned clocks make the hops above take minutes not hours.

## Storage SLIs/SLOs worth tracking

An **SLI** is a measured indicator; an **SLO** is the target. For storage these
are the ones interviewers expect you to name:

| SLI | Definition | Typical SLO shape |
|-----|------------|-------------------|
| Availability | successful ops / total ops | 99.9%+ over 30d |
| Read/Write latency | P99 / P999 of op latency | P99 < X ms |
| Durability | objects not lost / total | 11+ nines (design-level) |
| Recovery time | time to reconverge after node loss | < N minutes |
| Data integrity | scrub mismatch rate | zero |

Error budget = 1 - SLO; burn-rate alerts (fast + slow window) catch both sudden
outages and slow erosion without flapping.

## Exemplars: bridging metrics to traces

Prometheus **exemplars** attach a sample `trace_id` to a histogram bucket
observation. In Grafana you click the P99 spike on the latency panel and jump
straight to an example slow trace — this is the fastest metrics→traces hop and
exactly how the worked example below starts.

## How to TEST observability itself
- **Inject a known fault** (Chaos Mesh IOChaos latency on one OSD) and assert the
  dashboards/alerts actually fire and point to the right node — observability is
  a feature you test, too.
- **Verify metric correctness**: counters never decrease (except restart),
  histogram buckets cover the real range (no everything-in-`+Inf`), P99 math is
  right.
- **Trace completeness**: a request crossing N services produces a connected
  trace with N spans and a single trace_id.
- **Log/trace correlation**: every error log carries a trace_id that resolves to
  a real trace.
- **Alert SLO**: confirm alerts fire within the `for:` window and clear on
  recovery (no flapping).

## Common pitfalls
- Averaging summaries across instances (mathematically wrong) — use histograms.
- Alerting on causes only → miss novel failures; or on raw values without `for:`
  → alert storms.
- Unaligned clocks across nodes → traces/logs don't line up (run NTP/chrony).
- Cardinality explosion: putting unbounded labels (object key, request id) on
  metrics → Prometheus OOM. IDs belong in logs/traces, not metric labels.
- Sampling traces so aggressively the slow request is never captured (use tail
  sampling or exemplars to keep the slow ones).
- Dashboards that show only averages — they hide the P99/P999 that users feel.

## Interview soundbites
- "Metrics tell me something's wrong, traces tell me where, logs tell me why —
  correlation via trace_id and synced clocks is what turns a multi-hour hunt into
  minutes."
- "I use RED for the service layer and USE for every resource, so I can move from
  'P99 is up' to 'osd.5's disk is saturated' systematically."
- "Latency must be a histogram, not a summary, because histograms aggregate
  across instances and let me compute P99 at query time with
  `histogram_quantile`."
- "My go-to localization is: scope the regression by metric labels, pull a slow
  trace to find the slow span/hop, then read that node's logs for the root cause —
  I can narrate that for an OSD/RocksDB stall end to end."
- "I keep high-cardinality identifiers out of metric labels and in logs/traces,
  otherwise Prometheus cardinality explodes."
- "Observability is itself under test: I inject a known fault with Chaos Mesh and
  assert the right alert fires and points at the right node."
