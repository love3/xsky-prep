"""Pytest fixtures. A session-scoped S3 client targeting moto (light) or MinIO (docker)."""
import uuid

import pytest

from s3test.client import ensure_bucket, s3_environment
from s3test.config import get_settings


@pytest.fixture(scope="session")
def settings():
    return get_settings()


@pytest.fixture(scope="session")
def s3(settings):
    with s3_environment(settings) as client:
        yield client


@pytest.fixture()
def bucket(s3, settings):
    return settings.bucket


@pytest.fixture()
def versioned_bucket(s3):
    """A fresh versioning-enabled bucket per test."""
    name = f"ver-{uuid.uuid4().hex[:12]}"
    ensure_bucket(s3, name, versioning=True)
    return name
