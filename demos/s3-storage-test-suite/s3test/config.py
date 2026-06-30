"""Config for the object-storage test suite.

APP_MODE selects the target, the test logic never changes:
    light  -> in-process mock S3 (moto), zero infra. Functional/consistency tests
              run anywhere; perf numbers are illustrative only.
    docker -> real MinIO via docker-compose (realistic perf, erasure coding).
    cloud  -> any real S3-compatible endpoint (XEOS / AWS S3 / ...).
"""
from __future__ import annotations

import os
from dataclasses import dataclass

MODE = os.environ.get("S3T_MODE", "light")


@dataclass
class Settings:
    mode: str = MODE
    endpoint_url: str | None = os.environ.get("S3T_ENDPOINT", "http://localhost:9000")
    access_key: str = os.environ.get("S3T_ACCESS_KEY", "minioadmin")
    secret_key: str = os.environ.get("S3T_SECRET_KEY", "minioadmin")
    region: str = os.environ.get("S3T_REGION", "us-east-1")
    bucket: str = os.environ.get("S3T_BUCKET", "testbucket")

    @property
    def is_light(self) -> bool:
        return self.mode == "light"


def get_settings() -> Settings:
    return Settings()
