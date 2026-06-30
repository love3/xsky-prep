"""Reliability + consistency tests under fault injection.

Covers the JD's reliability scenarios: leader failover, network partition,
node crash/recovery, data corruption + repair, and a linearizability check that
CATCHES an injected split-brain stale-read bug.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chaos.client import History, RegisterClient
from chaos.cluster import Cluster
from chaos.faults import FaultInjector
from chaos.linearizability import (example_linearizable, example_non_linearizable,
                                   is_linearizable)


def test_linearizability_checker_self_test():
    assert is_linearizable(example_linearizable()) is True
    assert is_linearizable(example_non_linearizable()) is False


def test_quorum_write_and_read():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    assert cli.put(42) is True
    assert cli.get() == 42


def test_leader_failover_no_data_loss():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    cli.put(7)
    assert c.leader() == 0
    FaultInjector(c).crash_node(0)          # kill the leader
    assert c.leader() == 1                   # a new leader takes over (still quorum)
    assert cli.get() == 7                    # acked write survives failover


def test_partition_minority_cannot_commit_majority_can():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    cli.put(1)
    fi = FaultInjector(c)
    fi.partition([0, 1], [2])               # majority {0,1}, minority {2}
    assert cli.put(2) is True                # majority side commits
    # a client pinned to the isolated minority node cannot read (CP, no quorum)
    minority = RegisterClient(c, "k", h, pin_node=2)
    assert minority.get() is None


def test_partition_heals_and_converges():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    cli.put(1)
    fi = FaultInjector(c)
    fi.partition([0, 1], [2])
    cli.put(2)
    fi.heal()
    assert c.verify_integrity("k")           # all replicas converged
    assert cli.get() == 2


def test_node_crash_recovery_catches_up():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    fi = FaultInjector(c)
    cli.put(1)
    fi.crash_node(2)
    cli.put(2)                               # written while node 2 is down
    fi.recover_node(2)                       # rejoin -> catch-up
    assert c.nodes[2].data["k"] == b"2"
    assert c.verify_integrity("k")


def test_data_corruption_detected_and_repaired():
    c = Cluster(3)
    h = History()
    cli = RegisterClient(c, "k", h)
    cli.put(99)
    fi = FaultInjector(c)
    fi.corrupt(2, "k")
    assert c.verify_integrity("k") is False  # scrub detects mismatch
    assert fi.scrub_repair("k") >= 1
    assert c.verify_integrity("k") is True    # read-repair fixed it


def test_split_brain_stale_read_is_caught():
    # Buggy cluster: an isolated old node still serves stale reads (split-brain).
    buggy = Cluster(3, allow_stale_reads_on_isolated_leader=True)
    h = History()
    writer = RegisterClient(buggy, "k", h)
    reader = RegisterClient(buggy, "k", h, pin_node=2)
    writer.put(1)
    FaultInjector(buggy).partition([0, 1], [2])
    writer.put(2)                            # committed on majority
    assert reader.get() == 1                  # BUG: stale read from isolated node
    assert is_linearizable(h.ops) is False    # checker catches the anomaly

    # Correct cluster: isolated node refuses the read -> history stays linearizable.
    good = Cluster(3, allow_stale_reads_on_isolated_leader=False)
    h2 = History()
    w2 = RegisterClient(good, "k", h2)
    r2 = RegisterClient(good, "k", h2, pin_node=2)
    w2.put(1)
    FaultInjector(good).partition([0, 1], [2])
    w2.put(2)
    assert r2.get() is None
    assert is_linearizable(h2.ops) is True
