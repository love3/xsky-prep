"""Fault injection against the simulated cluster.

Covers the JD's fault taxonomy: node failure, network partition, disk/data
corruption, scale changes, and recovery. Each method mutates cluster topology/state;
a real system would use tc/netem, iptables, Chaos Mesh, dmsetup, kill -9, etc. The
KB file reliability-chaos-testing/00-fault-injection-and-chaos.md maps each to tools.
"""
from __future__ import annotations

from .cluster import Cluster, _csum


class FaultInjector:
    def __init__(self, cluster: Cluster):
        self.c = cluster
        self.log: list[str] = []

    def _record(self, msg: str):
        self.log.append(msg)

    def crash_node(self, nid: int):
        self.c.nodes[nid].up = False
        self._record(f"crash node {nid}")

    def recover_node(self, nid: int):
        self.c.nodes[nid].up = True
        self.c.nodes[nid].group = 0      # rejoins the main group
        self._record(f"recover node {nid}")
        self.heal()                       # catch-up on rejoin

    def partition(self, group_a: list[int], group_b: list[int]):
        """Split the cluster into two groups that cannot communicate."""
        for i in group_a:
            self.c.nodes[i].group = 0
        for i in group_b:
            self.c.nodes[i].group = 1
        self._record(f"partition {group_a} | {group_b}")

    def heal(self):
        """Heal partitions and catch up stale/recovered nodes from the leader."""
        for nd in self.c.nodes.values():
            nd.group = 0
        ldr = self.c.leader()
        if ldr is not None:
            src = self.c.nodes[ldr]
            for nd in self.c.nodes.values():       # replicate committed state to all
                if nd.up:
                    nd.data = dict(src.data)
                    nd.checksums = dict(src.checksums)
        self._record("heal + catch-up")

    def corrupt(self, nid: int, key: str):
        """Silent data corruption (bit-rot) on one replica."""
        nd = self.c.nodes[nid]
        if key in nd.data:
            nd.data[key] = nd.data[key] + b"\x00CORRUPT"
            # checksum left stale on purpose -> scrub should detect mismatch
            self._record(f"corrupt node {nid} key {key}")

    def scrub_repair(self, key: str) -> int:
        """Read-repair / scrub: re-replicate the leader's good copy. Returns #repaired."""
        ldr = self.c.leader()
        if ldr is None:
            return 0
        good = self.c.nodes[ldr].data.get(key)
        if good is None:
            return 0
        repaired = 0
        for nd in self.c.nodes.values():
            if nd.up and nd.data.get(key) != good:
                nd.apply(key, good)
                repaired += 1
        self._record(f"scrub_repair key {key}: repaired {repaired}")
        return repaired
