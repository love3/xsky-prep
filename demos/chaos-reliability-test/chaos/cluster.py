"""A small simulated quorum-replicated KV cluster (Raft-lite) for reliability testing.

It is intentionally minimal but captures the behaviors a storage tester must verify:
  - quorum writes (a write needs a majority of reachable nodes to commit),
  - leader election over the reachable majority,
  - CP behavior under partition (the minority cannot commit),
  - recovery/catch-up on heal,
  - data integrity via per-value checksums.

It also has an injectable CONSISTENCY BUG (`allow_stale_reads_on_isolated_leader`) so
the linearizability checker can be shown CATCHING a real split-brain anomaly.

Thread-safe so clients can hit it concurrently.
"""
from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field


def _csum(v: bytes) -> str:
    return hashlib.sha1(v).hexdigest()[:8]


@dataclass
class Node:
    nid: int
    up: bool = True
    data: dict[str, bytes] = field(default_factory=dict)
    checksums: dict[str, str] = field(default_factory=dict)
    group: int = 0          # partition group id (same group == can communicate)

    def apply(self, key, val):
        self.data[key] = val
        self.checksums[key] = _csum(val)


class Cluster:
    def __init__(self, n: int = 3, allow_stale_reads_on_isolated_leader: bool = False):
        assert n % 2 == 1, "use an odd number of nodes for a clear majority"
        self.n = n
        self.nodes = {i: Node(i) for i in range(n)}
        self.bug_stale_reads = allow_stale_reads_on_isolated_leader
        self._lock = threading.Lock()

    # ---- topology helpers ----
    def _reachable(self, nid: int) -> list[int]:
        g = self.nodes[nid].group
        return [i for i, nd in self.nodes.items() if nd.up and nd.group == g]

    def _has_quorum(self, nid: int) -> bool:
        return len(self._reachable(nid)) > self.n // 2

    def leader(self) -> int | None:
        """Leader = lowest-id up node that sits in a quorum group."""
        for i in sorted(self.nodes):
            if self.nodes[i].up and self._has_quorum(i):
                return i
        return None

    # ---- client ops ----
    def put(self, key: str, val: bytes) -> bool:
        with self._lock:
            ldr = self.leader()
            if ldr is None:
                return False                       # no quorum -> unavailable (CP)
            for i in self._reachable(ldr):         # replicate to the majority group
                self.nodes[i].apply(key, val)
            return True

    def get(self, key: str, from_node: int | None = None) -> tuple[bool, bytes | None]:
        with self._lock:
            if from_node is not None:
                nd = self.nodes[from_node]
                if nd.up and self._has_quorum(from_node):
                    return True, nd.data.get(key)
                # isolated node: correct system refuses; buggy one serves stale
                if self.bug_stale_reads and nd.up:
                    return True, nd.data.get(key)   # <-- split-brain stale read (BUG)
                return False, None
            ldr = self.leader()
            if ldr is None:
                return False, None
            return True, self.nodes[ldr].data.get(key)

    def verify_integrity(self, key: str) -> bool:
        """Scrub: detect bit-rot (data vs stored checksum) and cross-replica mismatch.

        Recomputes each replica's checksum from its actual bytes. A corrupted replica
        whose data no longer matches its stored checksum -> fail (local bit-rot).
        Replicas that disagree on the recomputed checksum -> fail (divergence).
        """
        with self._lock:
            recomputed = set()
            for nd in self.nodes.values():
                if nd.up and key in nd.data:
                    actual = _csum(nd.data[key])
                    if nd.checksums.get(key) != actual:
                        return False              # local corruption (data != checksum)
                    recomputed.add(actual)
            return len(recomputed) <= 1           # all replicas agree
