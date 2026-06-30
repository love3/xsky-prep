# Test Automation, CI/CD, and the AI-Agent-Native Workflow

The senior storage test engineer doesn't just run tests — they **build the test
platform**: frameworks, orchestration, fault-injection automation, metric
collection, report generation, and CI/CD gating. The XSKY JD also stresses an
**AI-agent-native** workflow: delegating CRUD/boilerplate/tests/docs to AI agents
while the senior engineer decomposes work and owns the hard judgment. This file
covers both.

## Test platform architecture

```
   +---------------------------- Test Platform --------------------------+
   |                                                                     |
   |  pytest framework  --->  orchestration  --->  target deployment     |
   |  (cases, fixtures)       (suites, deps)        (k8s/StatefulSets)    |
   |        |                      |                      |              |
   |  fault injection        workload gen           metric collection    |
   |  (Chaos Mesh, tc,       (fio, warp,            (Prometheus query    |
   |   cgroup, kill)          db_bench, memtier)     API, log scrape)     |
   |        \                      |                      /              |
   |         +------------ assertions / invariants -------+              |
   |                              |                                      |
   |                     report generation (HTML/JUnit + trends)         |
   +---------------------------------------------------------------------+
                                  |
                          CI/CD (gating, scheduling)
```

## pytest patterns for storage testing

### Fixtures — manage the cluster lifecycle
```python
import pytest

@pytest.fixture(scope="session")
def storage_cluster():
    """Deploy a fresh cluster once per session; tear down after."""
    cluster = deploy_cluster(profile="ec42-3node")
    cluster.wait_healthy(timeout=600)
    yield cluster
    cluster.collect_logs()          # always grab logs for post-mortem
    cluster.destroy()

@pytest.fixture
def s3_bucket(storage_cluster):
    name = f"test-{uuid4().hex[:8]}"
    storage_cluster.s3.create_bucket(name)
    yield name
    storage_cluster.s3.delete_bucket(name, force=True)  # clean isolation
```

- Scope fixtures right: `session` for the expensive cluster, `function` for
  per-test isolation (buckets/keys).
- Always tear down + collect artifacts even on failure (`yield` + cleanup, or
  `request.addfinalizer`).

### Parametrization — cover the matrix cheaply
```python
@pytest.mark.parametrize("obj_size", ["4KiB", "1MiB", "64MiB"])
@pytest.mark.parametrize("pool_type", ["replicated", "ec42"])
def test_write_read_integrity(storage_cluster, pool_type, obj_size):
    data = random_bytes(obj_size)
    key = storage_cluster.put(pool_type, data)
    assert sha256(storage_cluster.get(pool_type, key)) == sha256(data)
```

### Markers — slice the suite
```python
@pytest.mark.smoke          # fast gate on every PR
@pytest.mark.regression     # nightly
@pytest.mark.stress         # load
@pytest.mark.soak           # long-running stability
@pytest.mark.chaos          # fault injection
@pytest.mark.destructive    # kills nodes; isolate from others
def test_osd_failure_recovery(storage_cluster): ...
```
```bash
pytest -m "smoke" --maxfail=1            # PR gate
pytest -m "chaos and not destructive"    # selective
pytest -n 8 -m regression                # parallel (pytest-xdist)
```

### The invariant-assertion pattern (storage-specific)
Every fault test = **steady workload + injected fault + invariant check**:
```python
def test_node_kill_no_data_loss(storage_cluster, chaos):
    writer = BackgroundWriter(storage_cluster, checksum_log=True)
    writer.start()
    chaos.kill_pod(app="osd", mode="one", duration="60s")
    storage_cluster.wait_healthy(timeout=900)     # converges back
    writer.stop()
    # Invariants:
    assert writer.client_errors == 0              # no client-visible errors
    assert storage_cluster.verify_all_checksums() # zero corruption
    assert storage_cluster.object_count == writer.acked_count  # no loss
```

## Test categories and pipelines

| Pipeline | Trigger | Goal | Duration |
|----------|---------|------|----------|
| Smoke | every PR | basic correctness gate | minutes |
| Regression | nightly | broad functional coverage | ~1-2h |
| Stress | nightly/weekly | behavior at saturation | hours |
| Soak/stability | weekly | memory leaks, slow degradation | days |
| Chaos/fault | nightly | fault tolerance + recovery | hours |
| Performance | per release | throughput/latency vs baseline | hours |
| Data-consistency | continuous | integrity invariants under churn | continuous |

### Data-consistency check jobs
Continuously write with known checksums, periodically read-back-and-verify,
run scrub, and diff replica counts. Any mismatch fails loudly with the offending
key + node. This is the single most important storage test class.

### Fault-injection automation
Wrap Chaos Mesh / `tc` / cgroup / `kill` behind a uniform API so tests declare
faults, not mechanics:
```python
chaos.network_partition(target="etcd", duration="60s")
chaos.io_latency(target="osd", path="/var/lib/osd", delay="100ms")
chaos.disk_full(target="osd", fill_to="98%")
chaos.cpu_stress(target="rgw", workers=4)
```

### Metric collection + automated report
- Pull from Prometheus query API during/after each test; attach P50/P99/P999,
  throughput, recovery time, error counts to the test result.
- Generate JUnit XML (CI consumption) + an HTML report with graphs and a
  baseline diff; flag regressions (e.g., P99 +20% vs last release).
```python
metrics = prom.range_query(
  'histogram_quantile(0.99, sum(rate(op_latency_seconds_bucket[1m])) by (le))',
  start=t0, end=t1)
report.add(test_id, p99=max(metrics), recovery_s=recovery_time,
           baseline=baseline.p99, regressed=max(metrics) > 1.2*baseline.p99)
```

## CI/CD for test execution and gating

```
   PR opened ---> [Smoke + lint + unit]  (gate: must pass to merge)
   merge to main -> [Regression] nightly
   nightly cron -> [Stress + Chaos + Perf] -> report -> dashboard + alerts
   release tag -> [Full suite + perf baseline compare] -> gate release
```

### GitHub Actions example
```yaml
name: storage-tests
on: [pull_request]
jobs:
  smoke:
    runs-on: [self-hosted, k8s]
    steps:
      - uses: actions/checkout@v4
      - run: make deploy-test-cluster PROFILE=ci
      - run: pytest -m smoke --junitxml=report.xml --maxfail=1
      - uses: actions/upload-artifact@v4
        if: always()
        with: { name: logs, path: artifacts/ }   # logs even on failure
      - run: make destroy-test-cluster
        if: always()
```

### GitLab CI / Jenkins equivalents
- **GitLab CI**: `.gitlab-ci.yml` stages (build → smoke → regression), `rules:`
  for triggers, artifacts + JUnit reports built in.
- **Jenkins**: declarative `Jenkinsfile` pipeline, parallel stages, agents/labels
  for hardware-specific runners (NVMe/RDMA nodes), shared libraries for reuse.

Gating principles:
- **Fast feedback on PRs** (smoke only); heavy suites async/nightly.
- **Flaky-test quarantine** — distributed tests are inherently racy; track flake
  rate, retry-with-tagging, never let flakes silently mask real failures.
- **Artifacts always uploaded** (logs, cores, metrics) so failures are debuggable
  without a re-run.
- **Hermetic, isolated environments** per run (fresh namespace/cluster) so tests
  don't contaminate each other.

## The AI-agent-native workflow (JD emphasis)

The JD wants a senior engineer who **multiplies output via AI agents**: delegate
mechanical work, keep human judgment for design and risk.

### What to delegate to agents vs keep human

| Delegate to AI agents | Keep with the senior engineer |
|-----------------------|-------------------------------|
| CRUD/boilerplate test scaffolding | Test *strategy* & risk-based prioritization |
| Parametrization expansion, fixtures | Designing fault scenarios & invariants |
| Log/metric parsing, report formatting | Interpreting ambiguous failures, RCA |
| Docs, runbooks, changelogs | Deciding release gates / acceptance |
| Repetitive API client wrappers | Reviewing agent output for correctness |
| First-pass triage of failures | Architecture & cross-team tradeoffs |

### How a senior engineer decomposes work for agents
1. **Specify the invariant and interface precisely** — agents need a crisp
   contract ("write N objects, kill primary OSD, assert zero checksum mismatch
   and HEALTH_OK within 15min"). Vague prompts produce vague tests.
2. **Slice into verifiable units** — one fixture, one parametrized case, one
   report module per task, each with its own acceptance check.
3. **Give the agent the guardrails**: existing fixtures, coding standards, the
   metrics API, example assertions — so output matches the platform.
4. **Always review for correctness and false confidence** — AI-written assertions
   can pass for the wrong reason (e.g., asserting a service is "up" when it's
   silently dropping writes). The human owns "does this actually prove the
   invariant?"
5. **Close the loop**: have agents generate the test, run it, read failures, and
   propose fixes — but a human approves merges and gating changes.

### Practical pattern
```
Senior engineer:  decompose epic -> write precise task specs + invariants
   |-> Agent A: generate pytest fixtures + parametrized CRUD/integrity tests
   |-> Agent B: build fault-injection wrappers + chaos manifests
   |-> Agent C: write report generator + Prometheus query module
   |-> Agent D: draft docs/runbooks from the test specs
Senior engineer:  review correctness of invariants -> wire into CI -> own gates
```

The mindset: AI handles breadth and boilerplate; the senior engineer ensures the
tests **actually catch real storage failures** and that automation is trustworthy.

## How to TEST the test platform itself
- **Fault-injection a known bug** (regression fixture) and confirm the suite
  catches it — a suite that never fails is suspect.
- **Determinism**: re-run a passing test 50x; track flake rate; quarantine
  flakers.
- **Report accuracy**: verify P99 in the report matches a manual Prometheus query.
- **Artifact completeness**: force a failure and confirm logs/metrics/cores were
  captured.

## Common pitfalls
- Tests that assert "service is up" but not "data is correct" — green and broken.
- No teardown/isolation → cross-test contamination, ghost failures.
- Treating distributed test flakiness as noise instead of investigating (often a
  real race/timing bug).
- Heavy suites on every PR → slow feedback → people bypass CI.
- No baseline comparison → silent performance regressions ship.
- Over-trusting AI-generated assertions without reviewing whether they prove the
  invariant.
- Storing artifacts only on success → failures are un-debuggable.

## Interview soundbites
- "Every fault test follows the same shape: steady workload + injected fault +
  invariant assertion — and the invariant is usually 'zero checksum mismatches
  and the cluster reconverges to healthy', not just 'the service is up'."
- "I structure pytest with session-scoped cluster fixtures, per-test isolation,
  parametrized size/pool matrices, and markers so PRs run smoke in minutes while
  stress/chaos/soak run nightly."
- "CI gates PRs on a fast smoke suite, runs heavy chaos/perf nightly, always
  uploads logs and metrics as artifacts, and compares performance against a
  baseline to catch silent regressions."
- "Distributed tests are inherently racy, so I track flake rate and quarantine
  flakers rather than let retries mask real timing bugs."
- "In an AI-agent-native workflow I delegate the boilerplate — fixtures, CRUD
  cases, report formatting, docs — but I keep the test strategy, fault-scenario
  design, and the correctness review, because an agent will happily write an
  assertion that passes for the wrong reason."
- "Decomposing work for agents means handing them a precise invariant and
  interface plus the existing guardrails, then reviewing whether the generated
  test actually proves the property — that human judgment is the senior part of
  the job."
