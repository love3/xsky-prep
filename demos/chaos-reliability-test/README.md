# Demo 3 — Fault Injection & Reliability / Consistency Test Framework

A chaos + reliability test framework for a **quorum-replicated distributed KV store**,
with a **real linearizability checker**. Runs fully in-process (light mode, zero infra)
and can target a real **3-node etcd** cluster (docker mode). macOS + Linux.

## What it demonstrates (for the interview)

Covers the JD's reliability scenarios end to end:

- **Leader failover** — kill the leader, verify a new one is elected and **acked writes
  survive** (no data loss).
- **Network partition (CP behavior)** — the minority side cannot commit; the majority
  keeps serving; on **heal**, replicas **converge**.
- **Node crash & recovery** — a node down during writes **catches up** on rejoin.
- **Silent data corruption** — detected by checksum **scrub**, fixed by **read-repair**.
- **Linearizability checking** — a Wing–Gong-style checker that **catches an injected
  split-brain stale-read bug** (and passes the correct system). This is the Jepsen /
  Porcupine idea, implemented and unit-tested.
- **Chaos soak** — concurrent clients hammer the store while crashes/partitions/heals
  are injected at random; afterwards the recorded history must be **linearizable** and
  all replicas **consistent** — a long-stability + correctness gate.

## Run (light mode — no infra)

```bash
cd demos/chaos-reliability-test
python3 -m venv ../../.venv && source ../../.venv/bin/activate
pip install -e ../common && pip install -r requirements.txt

bash scripts/run_light.sh
# or:
pytest -q                                  # 8 reliability/consistency tests
python run_chaos.py                        # scenario campaign + soak (with verdict)
CHAOS_SOAK_SECONDS=15 python run_chaos.py  # longer soak
```

## Run against real etcd (docker mode)

```bash
docker compose up -d            # 3-node etcd (Raft)
# inject real faults, e.g.:  docker pause chaos-etcd2   (node freeze)
#                            docker network disconnect <net> chaos-etcd3 (partition)
```
The simulated cluster + linearizability checker is the primary, deterministic demo;
the etcd cluster lets you validate the same scenarios against a real Raft system.

## Layout

```
chaos/cluster.py          # simulated quorum cluster (leader election, quorum writes, CP)
chaos/faults.py           # crash, partition, heal, corrupt, scrub/read-repair
chaos/client.py           # records an operation History (timestamps) for checking
chaos/linearizability.py  # Wing-Gong register linearizability checker
run_chaos.py              # campaign + concurrent soak with a linearizability gate
tests/test_reliability.py # failover, partition, recovery, corruption, split-brain
```

## Interview talking points

- I don't just assert "it recovered" — I **check linearizability** of the real-time
  history, so a stale/split-brain read **fails the test** deterministically.
- The framework models **CP under partition**: minority can't commit, majority serves,
  heal converges — and I verify each with integrity checks.
- The soak couples **fault injection + concurrency + a consistency gate**, which is how
  you find the bugs that only appear under chaos over time (长稳 + 故障注入).
- Same scenarios map onto real systems (etcd/Ceph): failover time (RTO), data loss
  (RPO), rebuild/rebalance, scrub/read-repair.
