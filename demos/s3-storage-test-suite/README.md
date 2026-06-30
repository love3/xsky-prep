# Demo 1 — S3 / Object Storage Test Suite

A functional + consistency + performance test suite for S3-compatible object storage
(maps to XSKY **XEOS**). Runs with **zero infra** in light mode (in-process `moto`
mock) and against **real MinIO** in docker mode. macOS + Linux.

## What it demonstrates (for the interview)

- **Functional coverage** the JD lists: CRUD, multipart upload, list/pagination,
  versioning, metadata, range reads, **idempotency**, **concurrent access**.
- **Consistency / integrity**: read-after-write, last-writer-wins under concurrent
  overwrite, end-to-end checksum validation (no torn/corrupted objects).
- **Performance**: throughput, IOPS, bandwidth, and **P50/P90/P99/P999 tail latency**
  across sequential write, random read, **Zipfian hotspot read**, and **mixed
  small/large IO** — then a console + markdown + HTML + JSON report.

## Run (light mode — no Docker)

```bash
cd demos/s3-storage-test-suite
python3 -m venv ../../.venv && source ../../.venv/bin/activate   # shared venv
pip install -e ../common && pip install -r requirements.txt

bash scripts/run_light.sh          # tests + benchmark
# or individually:
S3T_MODE=light pytest -q
S3T_MODE=light python bench/run_bench.py --ops 2000 --concurrency 16 --objects 500
```

## Run against real MinIO (docker mode — realistic perf)

```bash
docker compose up -d
S3T_MODE=docker pytest -q
S3T_MODE=docker python bench/run_bench.py --ops 5000 --concurrency 32 --objects 1000
# MinIO console: http://localhost:9001  (minioadmin/minioadmin)
```

Point at any S3-compatible endpoint (XEOS / AWS) with `S3T_MODE=cloud` + `S3T_ENDPOINT`.

## Layout

```
s3test/config.py     # APP_MODE: light(moto) / docker(MinIO) / cloud
s3test/client.py     # boto3 client + s3_environment() context (mocks in light mode)
tests/test_functional.py    # CRUD, multipart, listing, versioning, idempotency, concurrency
tests/test_consistency.py   # read-after-write, LWW, checksum integrity under concurrency
bench/run_bench.py          # perf scenarios -> report (uses ../common/storagebench)
```

## Interview talking points

- The same test logic runs against a mock or real MinIO/XEOS — only `S3T_MODE` changes.
- Tail latency (P99/P999), not the mean, is the storage SLO; the harness reports both.
- Hotspot (Zipfian) and mixed-IO scenarios model real object workloads, not uniform random.
- Integrity is verified with checksums end-to-end — the test fails loudly on corruption.
