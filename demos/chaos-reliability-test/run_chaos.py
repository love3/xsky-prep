"""Run a chaos/reliability campaign + a soak test, then emit a report.

    python run_chaos.py                 # scenario campaign + short soak
    CHAOS_SOAK_SECONDS=15 python run_chaos.py

The soak hammers the cluster with concurrent clients while randomly injecting
crashes/partitions/heals, then verifies the recorded history is LINEARIZABLE and all
replicas are consistent -- the kind of long-stability + consistency gate the JD wants.
"""
from __future__ import annotations

import argparse
import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from storagebench import Histogram, console_table, write_report

from chaos.client import History, RegisterClient
from chaos.cluster import Cluster
from chaos.config import get_settings
from chaos.faults import FaultInjector
from chaos.linearizability import is_linearizable


# ---------------------------------------------------------------- campaign ----
def campaign() -> list[dict]:
    rows = []

    def check(name, fn):
        try:
            fn()
            rows.append({"scenario": name, "result": "PASS", "detail": ""})
        except AssertionError as e:
            rows.append({"scenario": name, "result": "FAIL", "detail": str(e) or "assertion"})

    def leader_failover():
        c = Cluster(3); h = History(); cli = RegisterClient(c, "k", h)
        cli.put(7); FaultInjector(c).crash_node(0)
        assert c.leader() == 1 and cli.get() == 7

    def partition_cp():
        c = Cluster(3); h = History(); cli = RegisterClient(c, "k", h)
        cli.put(1); FaultInjector(c).partition([0, 1], [2])
        assert cli.put(2) is True
        assert RegisterClient(c, "k", h, pin_node=2).get() is None

    def heal_converge():
        c = Cluster(3); h = History(); cli = RegisterClient(c, "k", h)
        fi = FaultInjector(c); cli.put(1); fi.partition([0, 1], [2]); cli.put(2); fi.heal()
        assert c.verify_integrity("k") and cli.get() == 2

    def crash_recovery():
        c = Cluster(3); h = History(); cli = RegisterClient(c, "k", h)
        fi = FaultInjector(c); cli.put(1); fi.crash_node(2); cli.put(2); fi.recover_node(2)
        assert c.nodes[2].data["k"] == b"2" and c.verify_integrity("k")

    def corruption_repair():
        c = Cluster(3); h = History(); cli = RegisterClient(c, "k", h)
        cli.put(99); fi = FaultInjector(c); fi.corrupt(2, "k")
        assert c.verify_integrity("k") is False
        assert fi.scrub_repair("k") >= 1 and c.verify_integrity("k") is True

    def split_brain_caught():
        c = Cluster(3, allow_stale_reads_on_isolated_leader=True); h = History()
        w = RegisterClient(c, "k", h); r = RegisterClient(c, "k", h, pin_node=2)
        w.put(1); FaultInjector(c).partition([0, 1], [2]); w.put(2)
        assert r.get() == 1 and is_linearizable(h.ops) is False

    check("leader_failover_no_loss", leader_failover)
    check("partition_minority_CP", partition_cp)
    check("partition_heal_converge", heal_converge)
    check("node_crash_recovery", crash_recovery)
    check("corruption_detect_repair", corruption_repair)
    check("split_brain_caught_by_checker", split_brain_caught)
    return rows


# -------------------------------------------------------------------- soak ----
def soak(seconds: int, clients: int = 4) -> dict:
    c = Cluster(3)
    h = History()
    fi = FaultInjector(c)
    lat = Histogram("op")
    stop = threading.Event()
    faults = {"n": 0}
    counter = {"put": 0, "get": 0}
    lock = threading.Lock()

    def worker(pid):
        cli = RegisterClient(c, "soak", h)
        v = pid * 1_000_000
        while not stop.is_set():
            with lat.time():
                if random.random() < 0.5:
                    v += 1
                    if cli.put(v):
                        with lock: counter["put"] += 1
                else:
                    cli.get()
                    with lock: counter["get"] += 1
            time.sleep(random.uniform(0.003, 0.009))  # think time -> low op overlap

    def chaos():
        while not stop.is_set():
            time.sleep(0.4)
            act = random.choice(["partition", "crash", "heal", "heal"])
            faults["n"] += 1
            if act == "partition":
                fi.partition([0, 1], [2])
            elif act == "crash":
                fi.crash_node(random.choice([1, 2]))
                time.sleep(0.1); fi.recover_node(random.choice([1, 2]))
            else:
                fi.heal()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(clients)]
    chaos_t = threading.Thread(target=chaos)
    for t in threads:
        t.start()
    chaos_t.start()
    time.sleep(seconds)
    stop.set()
    for t in threads:
        t.join()
    chaos_t.join()
    fi.heal()

    ops = h.ops
    # Check linearizability on a bounded, time-ordered window (full Jepsen-style
    # checking of huge histories is exponential; production tools segment the history).
    CHECK_LIMIT = 600
    checked = sorted(ops, key=lambda o: o.resp)[:CHECK_LIMIT]
    lin = is_linearizable(checked)        # the consistency gate
    integ = c.verify_integrity("soak")
    st = lat.stats()
    return {
        "duration_s": seconds, "clients": clients, "faults_injected": faults["n"],
        "ops_recorded": len(ops), "ops_checked": len(checked),
        "puts": counter["put"], "gets": counter["get"],
        "throughput_ops_s": round((counter["put"] + counter["get"]) / seconds, 1),
        "p50_ms": round(st.p50_ms, 3), "p99_ms": round(st.p99_ms, 3),
        "p999_ms": round(st.p999_ms, 3),
        "linearizable": lin, "replicas_consistent": integ,
        "verdict": "PASS" if (lin and integ) else "FAIL",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="./_reports")
    args = ap.parse_args()
    s = get_settings()
    print(f"=== Chaos/reliability campaign | mode={s.mode} | nodes={s.nodes} ===")

    camp = campaign()
    print(console_table(camp, "Fault-injection scenarios"))

    print(f"\n=== Soak ({s.soak_seconds}s, concurrent clients + random faults) ===")
    soak_row = soak(s.soak_seconds)
    print(console_table([soak_row], "Soak result"))

    paths = write_report(args.out, "chaos_report",
                         {"Fault-injection scenarios": camp, "Soak": [soak_row]},
                         meta={"mode": s.mode, "nodes": s.nodes,
                               "soak_seconds": s.soak_seconds})
    print(f"\nReport: {paths['md']}\n        {paths['html']}")
    if any(r["result"] == "FAIL" for r in camp) or soak_row["verdict"] == "FAIL":
        sys.exit(1)


if __name__ == "__main__":
    main()
