"""Consistency & concurrency-correctness tests.

S3 today is strongly read-after-write consistent; these tests assert that and probe
last-writer-wins under concurrent overwrites with end-to-end integrity checks.
"""
import concurrent.futures as cf
import hashlib
import uuid


def test_read_after_write(s3, bucket):
    key = f"raw/{uuid.uuid4().hex}"
    for i in range(50):
        body = f"value-{i}".encode()
        s3.put_object(Bucket=bucket, Key=key, Body=body)
        # immediate read must observe the just-written value (strong consistency)
        assert s3.get_object(Bucket=bucket, Key=key)["Body"].read() == body


def test_concurrent_overwrite_converges_to_a_written_value(s3, bucket):
    key = f"low/{uuid.uuid4().hex}"
    candidates = {f"w{i}".encode() for i in range(32)}

    def put(b):
        s3.put_object(Bucket=bucket, Key=key, Body=b)

    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(put, candidates))
    final = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    # final value must be exactly one of the writers' values (no torn/merged writes)
    assert final in candidates


def test_large_object_integrity_under_concurrency(s3, bucket):
    prefix = f"integ-{uuid.uuid4().hex[:8]}/"
    payloads = {f"{prefix}{i}": bytes((j * (i + 1)) % 256 for j in range(50_000))
                for i in range(20)}
    digests = {k: hashlib.sha256(v).hexdigest() for k, v in payloads.items()}

    def put(item):
        k, v = item
        s3.put_object(Bucket=bucket, Key=k, Body=v)

    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        list(ex.map(put, payloads.items()))

    # verify every object reads back byte-identical
    for k, want in digests.items():
        got = s3.get_object(Bucket=bucket, Key=k)["Body"].read()
        assert hashlib.sha256(got).hexdigest() == want, f"corruption on {k}"
