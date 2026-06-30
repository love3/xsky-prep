"""S3 client factory + an environment context that transparently mocks in light mode.

Usage:
    with s3_environment(get_settings()) as s3:
        s3.put_object(...)
"""
from __future__ import annotations

import contextlib

import boto3
from botocore.config import Config

from .config import Settings


def make_client(settings: Settings):
    # In light mode moto patches botocore, so endpoint_url must be None.
    endpoint = None if settings.is_light else settings.endpoint_url
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.access_key if not settings.is_light else "testing",
        aws_secret_access_key=settings.secret_key if not settings.is_light else "testing",
        region_name=settings.region,
        config=Config(signature_version="s3v4", retries={"max_attempts": 3, "mode": "standard"},
                      max_pool_connections=64),
    )


def ensure_bucket(s3, bucket: str, versioning: bool = False) -> None:
    existing = {b["Name"] for b in s3.list_buckets().get("Buckets", [])}
    if bucket not in existing:
        s3.create_bucket(Bucket=bucket)
    if versioning:
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})


@contextlib.contextmanager
def s3_environment(settings: Settings, versioning: bool = False):
    """Yield a ready S3 client. Enters moto mock in light mode."""
    if settings.is_light:
        from moto import mock_aws
        with mock_aws():
            s3 = make_client(settings)
            ensure_bucket(s3, settings.bucket, versioning)
            yield s3
    else:
        s3 = make_client(settings)
        ensure_bucket(s3, settings.bucket, versioning)
        yield s3
