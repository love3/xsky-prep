"""Client that drives the cluster and records an operation history for checking.

A logical monotonic clock timestamps each op's invocation and response so the
linearizability checker can reason about real-time order under concurrency.
"""
from __future__ import annotations

import threading

from .cluster import Cluster
from .linearizability import Op


class History:
    def __init__(self):
        self._ops: list[Op] = []
        self._t = 0
        self._oid = 0
        self._lock = threading.Lock()

    def tick(self) -> int:
        with self._lock:
            self._t += 1
            return self._t

    def add(self, kind, value, inv, resp) -> None:
        with self._lock:
            self._ops.append(Op(self._oid, kind, value, inv, resp))
            self._oid += 1

    @property
    def ops(self) -> list[Op]:
        return list(self._ops)


class RegisterClient:
    """Single-key register on top of the cluster, recording into a History."""

    def __init__(self, cluster: Cluster, key: str, history: History,
                 pin_node: int | None = None):
        self.c = cluster
        self.key = key
        self.h = history
        self.pin = pin_node

    def put(self, value: int) -> bool:
        inv = self.h.tick()
        ok = self.c.put(self.key, str(value).encode())
        resp = self.h.tick()
        if ok:                       # only record acknowledged writes
            self.h.add("put", value, inv, resp)
        return ok

    def get(self):
        inv = self.h.tick()
        ok, raw = self.c.get(self.key, from_node=self.pin)
        resp = self.h.tick()
        if ok:
            val = int(raw) if raw is not None else None
            self.h.add("get", val, inv, resp)
            return val
        return None
