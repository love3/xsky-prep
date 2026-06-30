"""Functional tests for object storage: CRUD, multipart, listing/pagination,
versioning, metadata, range reads, idempotency, concurrency.

Mirrors the JD's functional coverage: read/write, batch access, concurrent access,
metadata, lifecycle, idempotency, version compatibility.
"""
import concurrent.futures as cf
import hashlib
import io
import uuid

import pytest


def _key(prefix="obj"):
    return f"{prefix}/{uuid.uuid4().hex}"


def test_put_get_delete_roundtrip(s3, bucket):
    key, body = _key(), b"hello-xsky"
    s3.put_object(Bucket=bucket, Key=key, Body=body)
    got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    assert got == body
    s3.delete_object(Bucket=bucket, Key=key)
    with pytest.raises(s3.exceptions.NoSuchKey):
        s3.get_object(Bucket=bucket, Key=key)


def test_data_integrity_checksum(s3, bucket):
    key = _key()
    body = bytes(b % 256 for b in range(100_000))
    md5 = hashlib.md5(body).hexdigest()
    s3.put_object(Bucket=bucket, Key=key, Body=body)
    got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    assert hashlib.md5(got).hexdigest() == md5  # no corruption


def test_metadata_and_content_type(s3, bucket):
    key = _key()
    s3.put_object(Bucket=bucket, Key=key, Body=b"x", ContentType="application/json",
                  Metadata={"owner": "qa", "tier": "hot"})
    head = s3.head_object(Bucket=bucket, Key=key)
    assert head["ContentType"] == "application/json"
    assert head["Metadata"]["owner"] == "qa"


def test_range_read(s3, bucket):
    key = _key()
    s3.put_object(Bucket=bucket, Key=key, Body=b"0123456789")
    part = s3.get_object(Bucket=bucket, Key=key, Range="bytes=2-5")["Body"].read()
    assert part == b"2345"


def test_multipart_upload(s3, bucket):
    key = _key("mpu")
    part_size = 5 * 1024 * 1024  # 5 MiB minimum part size
    data = bytes((i % 251) for i in range(part_size * 2 + 1024))
    up = s3.create_multipart_upload(Bucket=bucket, Key=key)
    uid = up["UploadId"]
    parts, offset, num = [], 0, 1
    while offset < len(data):
        chunk = data[offset:offset + part_size]
        r = s3.upload_part(Bucket=bucket, Key=key, PartNumber=num, UploadId=uid, Body=chunk)
        parts.append({"ETag": r["ETag"], "PartNumber": num})
        offset += part_size
        num += 1
    s3.complete_multipart_upload(Bucket=bucket, Key=key, UploadId=uid,
                                 MultipartUpload={"Parts": parts})
    got = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    assert got == data


def test_list_pagination(s3, bucket):
    prefix = f"page-{uuid.uuid4().hex[:8]}/"
    for i in range(25):
        s3.put_object(Bucket=bucket, Key=f"{prefix}{i:03d}", Body=b"x")
    paginator = s3.get_paginator("list_objects_v2")
    seen = 0
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix, PaginationConfig={"PageSize": 10}):
        seen += len(page.get("Contents", []))
    assert seen == 25


def test_versioning_keeps_history(s3, versioned_bucket):
    key = _key("v")
    s3.put_object(Bucket=versioned_bucket, Key=key, Body=b"v1")
    s3.put_object(Bucket=versioned_bucket, Key=key, Body=b"v2")
    versions = s3.list_object_versions(Bucket=versioned_bucket, Prefix=key)["Versions"]
    assert len(versions) >= 2
    # latest read returns newest
    assert s3.get_object(Bucket=versioned_bucket, Key=key)["Body"].read() == b"v2"


def test_idempotent_put_overwrites(s3, bucket):
    key = _key()
    for _ in range(3):  # repeated identical PUTs must converge to one object
        s3.put_object(Bucket=bucket, Key=key, Body=b"same")
    assert s3.get_object(Bucket=bucket, Key=key)["Body"].read() == b"same"


def test_idempotent_delete(s3, bucket):
    key = _key()
    s3.put_object(Bucket=bucket, Key=key, Body=b"x")
    s3.delete_object(Bucket=bucket, Key=key)
    # deleting a missing key is a no-op (idempotent), not an error
    s3.delete_object(Bucket=bucket, Key=key)


def test_concurrent_writes_distinct_keys(s3, bucket):
    prefix = f"conc-{uuid.uuid4().hex[:8]}/"

    def put(i):
        s3.put_object(Bucket=bucket, Key=f"{prefix}{i}", Body=f"v{i}".encode())
        return i

    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        done = list(ex.map(put, range(64)))
    assert len(done) == 64
    listed = s3.list_objects_v2(Bucket=bucket, Prefix=prefix).get("KeyCount", 0)
    assert listed == 64
