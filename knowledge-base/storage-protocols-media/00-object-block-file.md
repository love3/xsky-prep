# Object vs Block vs File Storage

The three storage paradigms you will test at XSKY. They differ in **data model**,
**access semantics**, **consistency guarantees**, and **protocols** — which means
they need different **test oracles** (how you decide "this result is correct").

## 1. The three data models at a glance

| Dimension | Object | Block | File |
|-----------|--------|-------|------|
| Unit | Object (blob + metadata) in a flat bucket | Fixed-size block / LBA (logical block address) | File in a hierarchical namespace |
| Address | Key (string), e.g. `bucket/prefix/key` | Offset on a volume (LUN) | Path + offset |
| Mutability | Immutable-ish (replace whole object; ranged GET but usually no in-place partial write) | In-place random read/write of any block | In-place random read/write at any offset |
| Metadata | Rich, user-defined + system | Minimal (size, block size) | POSIX attrs (mode, owner, mtime, ACL) |
| Scale | Billions of objects, flat | Limited LUNs, large each | Millions–billions of files, tree |
| Protocol | S3, Swift | iSCSI, NVMe-oF, FC | POSIX, NFS, SMB/CIFS |
| XSKY product | XEOS (object) | XEBS (block) | XGFS (file) |
| Typical consumer | Apps, backups, data lakes, **KVCache tiering** | VMs, databases, latency-sensitive | HPC, AI training datasets, home dirs |

```
OBJECT (flat keyspace)            BLOCK (linear LBA)          FILE (tree)
  bucket/                          |0|1|2|3|...|N|              /
   ├── a/img1.jpg                  random R/W per block         ├── data/
   ├── a/img2.jpg                  no namespace                 │   └── ds1/
   └── logs/2024.log               app imposes structure        └── home/user/
   GET/PUT/DELETE by key           read(lba,len)/write          open/read/write/close
```

## 2. Access semantics (what operations exist)

### Object (S3)
- Whole-object PUT/GET/DELETE; **multipart upload** for large objects.
- No in-place partial write — you replace the object (or upload-part-copy).
- Ranged GET allows partial reads (`Range: bytes=0-1023`).
- Rich metadata + tagging; **versioning**; lifecycle policies.

### Block
- `read(LBA, length)` / `write(LBA, length)`; flush/FUA for durability.
- No semantics about "files" — the filesystem on top provides that.
- Cares about block size alignment (512B/4K), queue depth, ordering.

### File (POSIX)
- `open/read/write/seek/close`, `rename` (atomic), `flock`, `fsync`.
- Strong POSIX consistency expectations; byte-range locking.
- NFS relaxes some of this (close-to-open consistency, attribute caching).

## 3. Consistency models — the test-critical part

| Model | Meaning | Where you see it |
|-------|---------|------------------|
| Strong / read-after-write | A successful write is immediately visible to all subsequent reads | Modern S3 (AWS since 2020), most block, POSIX local |
| Eventual | Reads may return stale data for a window after write | Legacy object stores, cross-region replication |
| Read-after-write for new objects only | New PUT visible immediately, but overwrite/DELETE eventual | Older S3 behavior |
| Close-to-open | Changes flushed at close, visible at next open | NFS |
| Monotonic reads | Once you read v2, you never see v1 again | Caches, replicas |

**Why a tester cares:** your validation logic must match the *promised* model.
If XEOS promises strong consistency, a read immediately after a successful PUT
that returns old data (or 404) is a **bug**. If the system only promises
eventual, your test must poll with a bounded timeout, not assert immediately.

```
Strong consistency oracle:           Eventual consistency oracle:
  PUT k=v2  -> 200                      PUT k=v2 -> 200
  GET k     -> MUST be v2               loop until deadline:
  (else FAIL)                             GET k; if v2 -> PASS
                                        if deadline exceeded -> FAIL (SLA breach)
```

## 4. S3 API essentials (the object protocol you will test most)

### Core verbs
| Operation | HTTP | Notes / test angles |
|-----------|------|---------------------|
| PutObject | `PUT /bucket/key` | Body = object; returns ETag. Test idempotency, max size, special chars in key. |
| GetObject | `GET /bucket/key` | Supports `Range`. Test partial reads, missing key = 404. |
| DeleteObject | `DELETE /bucket/key` | Idempotent: deleting missing key still 204. |
| HeadObject | `HEAD /bucket/key` | Metadata only (size, ETag, content-type). |
| ListObjectsV2 | `GET /bucket?list-type=2` | Pagination via `continuation-token`; `max-keys`, `prefix`, `delimiter`. |
| CopyObject | `PUT` with `x-amz-copy-source` | Server-side copy. |

### Multipart upload (MPU) — critical for large objects / KVCache blobs
```
CreateMultipartUpload  -> uploadId
UploadPart (n times)   -> each returns ETag (part number + ETag)
CompleteMultipartUpload(list of {partNumber, ETag}) -> final object
  (or AbortMultipartUpload to clean up)
```
- Part size: min 5 MiB (except last), up to 10,000 parts.
- **Test angles:** out-of-order parts, duplicate part numbers, abort cleanup
  (orphaned parts consuming space = a real leak bug), complete with wrong ETag,
  concurrent completes, resume after client crash.

### Conditional & range requests
| Header | Meaning | Test |
|--------|---------|------|
| `If-Match: <etag>` | Do op only if ETag matches | Optimistic concurrency; mismatch -> 412 |
| `If-None-Match: *` | PUT only if object doesn't exist | Create-if-absent semantics |
| `If-Modified-Since` | Conditional GET | Caching correctness |
| `Range: bytes=N-M` | Partial GET | Returns 206; invalid range -> 416 |

### ETag / checksums
- ETag for a single PUT is usually the MD5 of the body.
- ETag for a multipart object is **NOT** the MD5 of the whole object — it is
  `MD5(concat(MD5(part_i)))-<numParts>`. **Pitfall:** tests that assert
  `ETag == md5(file)` break on multipart. Use explicit checksum headers
  (`x-amz-checksum-crc32c/sha256`) for end-to-end integrity instead.

### Versioning
- Enabled bucket: PUT creates a new version, DELETE creates a delete marker.
- Test: GET returns latest; GET with `versionId` returns specific version;
  delete marker hides object but versions still retrievable.

## 5. Block protocols: iSCSI and NVMe-oF

| | iSCSI | NVMe-oF |
|---|-------|---------|
| Transport | SCSI over TCP | NVMe over TCP / RDMA (RoCE/IB) / FC |
| Queues | Single command queue (SCSI) | Many deep queues (NVMe model) — far higher IOPS |
| Latency | Higher, kernel SCSI stack | Lower, lean protocol, RDMA option |
| Use at XSKY | Legacy/compat block | High-perf block (XEBS), AI-Infra |

NVMe-oF inherits NVMe's **multiple queue pairs / deep queue depth** model,
which is why it scales to millions of IOPS — see `01-nvme-spdk-iouring-asyncio.md`.

## 6. File protocols: POSIX / NFS / SMB

- **POSIX:** strongest semantics (atomic rename, fsync durability, byte locks).
- **NFS:** v3 stateless, v4 stateful + delegations; close-to-open consistency;
  attribute caching (`actimeo`) can surprise tests that expect instant visibility.
- **SMB/CIFS:** Windows-centric, oplocks/leases, share modes.
- XGFS provides a distributed POSIX-ish namespace; test metadata ops at scale
  (millions of files, deep directories, rename storms, lock contention).

## 7. How XSKY maps to these

```
XEOS  = object  (S3-compatible)  -> data lakes, backup, KVCache object tier
XEBS  = block   (iSCSI/NVMe-oF)  -> VM disks, databases, low-latency
XGFS  = file    (POSIX/NFS/SMB)  -> AI training data, HPC, shared namespace
MeshFusion = AI-Infra layer: KVCache L3 NVMe tiering, RDMA, GDS on top of these
```

## 8. How to TEST each model (oracles & matrices)

### Object (S3) — against MinIO (your demo) then XEOS
```bash
# Functional smoke with AWS CLI against MinIO
export AWS_ACCESS_KEY_ID=minio AWS_SECRET_ACCESS_KEY=minio123
ENDPOINT=http://127.0.0.1:9000
aws --endpoint-url $ENDPOINT s3 mb s3://test
head -c 10485760 /dev/urandom > obj.bin
aws --endpoint-url $ENDPOINT s3 cp obj.bin s3://test/obj.bin
aws --endpoint-url $ENDPOINT s3api head-object --bucket test --key obj.bin
aws --endpoint-url $ENDPOINT s3 cp s3://test/obj.bin out.bin
cmp obj.bin out.bin && echo "INTEGRITY OK"
```
Test matrix dimensions: object size (1 KiB → multi-GiB), single vs multipart,
key character set (unicode, `/`, very long keys), concurrency, versioning on/off,
conditional headers, list pagination correctness, DELETE idempotency.

```python
# Pytest-style oracle: strong read-after-write + checksum
import hashlib, boto3
s3 = boto3.client("s3", endpoint_url="http://127.0.0.1:9000",
                  aws_access_key_id="minio", aws_secret_access_key="minio123")
def test_raw_consistency():
    data = b"x" * (1 << 20)
    s3.put_object(Bucket="test", Key="k", Body=data)
    got = s3.get_object(Bucket="test", Key="k")["Body"].read()
    assert got == data                     # strong RAW
    assert hashlib.md5(got).hexdigest() == hashlib.md5(data).hexdigest()
```

### Block — fio correctness + integrity
```bash
# Data integrity verification using fio's crc32c verify
fio --name=verify --filename=/dev/nvme1n1 --rw=randwrite --bs=4k \
    --size=1G --verify=crc32c --do_verify=1 --verify_fatal=1 --ioengine=libaio
```
Test angles: alignment (512 vs 4K), unmap/discard, flush ordering, power-fail
(simulate with fault injection), multipath failover.

### File (POSIX) — semantic correctness
```bash
# Atomic rename test: reader must never see a partial file
( echo hello > /xgfs/tmp.$$ && mv /xgfs/tmp.$$ /xgfs/final ) &
# concurrent reader sees either old 'final' or new 'final', never partial
```
Test angles: fsync durability after crash, byte-range lock contention,
rename atomicity, NFS close-to-open visibility, metadata ops/sec at scale.

## 8b. KVCache / AI-Infra tie-in across the three models

KVCache can live on any of the three, with different trade-offs:
| Model | KVCache use | Pros | Test focus |
|-------|-------------|------|------------|
| Object (XEOS) | cache blobs keyed by prefix hash | huge capacity, simple keying, cheap | list/lookup at scale, multipart for big blobs, GET latency |
| Block (XEBS/NVMe-oF) | raw NVMe tier under a cache engine | lowest latency, direct IO, GDS/usrbio | P99 read, QD scaling, write coalescing |
| File (XGFS) | mmap'd cache files | POSIX convenience, shared namespace | metadata ops, fsync durability, concurrent access |

MeshFusion's L3 NVMe tier is fundamentally a **block/NVMe** fast path with object-
or file-style addressing on top. The tester's job: prove the chosen model meets the
P95/P99 read SLA that bounds TTFT, and that small KV page writes are coalesced into
sequential IO without losing durability.

## 8c. Quick semantic comparison for test design

```
 Question a test must answer per model:
   Object: Is GET-after-PUT correct per the consistency contract? Multipart
           assembled correctly? Versioning + list pagination exact?
   Block:  Is every written block read back identical (crc verify)? Flush/FUA
           durable across power-fail? Alignment respected?
   File:   Is rename atomic? Is fsync'd data durable across crash? Do byte-range
           locks serialize writers? NFS close-to-open visibility honored?
```

## 9. Common pitfalls

- **Asserting `ETag == md5(file)` for multipart objects.** It will not match.
- **Asserting immediate visibility on an eventually-consistent path.** Poll with
  a bounded SLA instead.
- **Ignoring orphaned multipart uploads.** Aborted/abandoned MPUs silently consume
  capacity — a classic space-leak bug; explicitly list and assert cleanup.
- **Forgetting DELETE idempotency.** Deleting a non-existent object should succeed.
- **NFS attribute caching** making a "stale read" look like a storage bug when it
  is a client cache artifact (`actimeo=0` to isolate).
- **Confusing strong vs eventual** consistency requirements between products.
- **Not testing list pagination boundaries** (exactly `max-keys` objects,
  empty continuation token, deleted-during-list).

## Interview soundbites

- "Object, block, and file differ not just in API but in **consistency contract**,
  so my test oracle changes per model — strong RAW assertion for XEOS, bounded-poll
  for eventually-consistent paths."
- "The multipart ETag is `MD5(concat(part MD5s))-N`, not the object MD5 — so for
  end-to-end integrity I rely on explicit `x-amz-checksum-*` headers, and I always
  test orphaned-upload cleanup as a capacity-leak risk."
- "NVMe-oF beats iSCSI because it carries NVMe's deep multi-queue model over the
  wire; that queue parallelism is exactly what we exploit for the NVMe KVCache tier."
- "For file storage I test the hard POSIX guarantees — atomic rename, fsync
  durability across crash, byte-range locking — because that's where distributed
  implementations actually break."
- "I map XSKY products cleanly: XEOS=object/S3, XEBS=block/NVMe-oF, XGFS=file/POSIX,
  with MeshFusion adding the KVCache NVMe tiering and RDMA/GDS data path on top."
- "Most 'consistency bugs' I find are really test-harness bugs — NFS attribute
  caching or asserting against the wrong consistency model — so I isolate the
  client cache before filing."
