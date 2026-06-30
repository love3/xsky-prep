"""Workload generators: hotspot (Zipfian), IO-size mix, hot/cold key selection.

These let tests model real access patterns instead of uniform random -- the JD
explicitly asks for hotspot, hot/cold-mixed, and small/large-IO-mixed scenarios.
"""
from __future__ import annotations

import random
from dataclasses import dataclass


class Zipf:
    """Zipfian key generator for hotspot modeling.

    A small set of keys gets most of the traffic (like real cache/object hotspots).
    theta in (0,1): higher = more skewed. theta=0 approximates uniform.
    """

    def __init__(self, n: int, theta: float = 0.99, seed: int | None = None):
        self.n = n
        self.theta = theta
        self._rng = random.Random(seed)
        # precompute normalization (zeta) and cumulative for sampling
        self._zeta = sum(1.0 / ((i + 1) ** theta) for i in range(n))

    def sample(self) -> int:
        """Return a key index in [0, n) following a Zipf distribution."""
        u = self._rng.random() * self._zeta
        cum = 0.0
        for i in range(self.n):
            cum += 1.0 / ((i + 1) ** self.theta)
            if cum >= u:
                return i
        return self.n - 1


@dataclass
class IOSizeMix:
    """Mixed small/large IO. weights need not sum to 1 (normalized)."""
    sizes_bytes: list[int]
    weights: list[float]
    seed: int | None = None

    def __post_init__(self):
        self._rng = random.Random(self.seed)

    def sample(self) -> int:
        return self._rng.choices(self.sizes_bytes, weights=self.weights, k=1)[0]


class HotCold:
    """Hot/cold key split: a `hot_fraction` of keys gets `hot_traffic` of requests."""

    def __init__(self, n: int, hot_fraction: float = 0.2, hot_traffic: float = 0.8,
                 seed: int | None = None):
        self.n = n
        self.hot_n = max(1, int(n * hot_fraction))
        self.hot_traffic = hot_traffic
        self._rng = random.Random(seed)

    def sample(self) -> int:
        if self._rng.random() < self.hot_traffic:
            return self._rng.randrange(0, self.hot_n)          # hot set
        return self._rng.randrange(self.hot_n, self.n)          # cold set


def rand_bytes(n: int, rng: random.Random | None = None) -> bytes:
    rng = rng or random
    # fast pseudo-random payload; deterministic content for checksum tests
    return bytes((i * 2654435761) & 0xFF for i in range(n)) if n <= 4096 else \
        bytes(rng.getrandbits(8) for _ in range(min(n, 1 << 20)))
