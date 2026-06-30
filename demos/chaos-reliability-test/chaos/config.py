"""Config for the chaos/reliability framework.

light  -> in-process simulated quorum cluster (deterministic, runs anywhere).
docker -> a real 3-node etcd cluster (see docker-compose.yml); a subset of scenarios
          run against it via an etcd client (documented in the README).
"""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Settings:
    mode: str = os.environ.get("CHAOS_MODE", "light")
    nodes: int = int(os.environ.get("CHAOS_NODES", "3"))
    soak_seconds: int = int(os.environ.get("CHAOS_SOAK_SECONDS", "5"))
    etcd_endpoints: str = os.environ.get("CHAOS_ETCD", "localhost:2379,localhost:2380,localhost:2381")

    @property
    def is_light(self) -> bool:
        return self.mode == "light"


def get_settings() -> Settings:
    return Settings()
