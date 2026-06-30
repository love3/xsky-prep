# Data Integrity & Consistency Validation

Availability is necessary but not sufficient: a storage system that stays *up* but
silently corrupts or loses data is worse than one that crashes loudly. This file is
about **proving correctness** — especially under failure — with checksums,
scrubbing, read-after-write, and linearizability checking.

## 1. The two correctness questions

```
 INTEGRITY:    Are the bytes I read identical to the bytes I wrote?
               (no corruption, no bit-rot, no truncation, no torn writes)
 CONSISTENCY:  Do concurrent operations behave as if on a single correct copy,
               per the promised model (linearizable / eventual / ...)?
```
Integrity is per-object; consistency is about ordering/visibility across ops and
replicas. You need oracles for both.

## 2. End-to-end checksums (the integrity backbone)

The principle: compute a checksum **as close to the producer as possible** and
verify **as close to the consumer as possible**, so corruption anywhere in between
(network, memory, disk, firmware) is caught.

```
 client                          storage                       client
 data -> CRC32C -+--> [PUT, store data + checksum] --> [GET] --+-> verify CRC
                 |                                              |
       checksum travels & is stored with data       recompute & compare
```

| Checksum | Speed | Collision resistance | Use |
|----------|-------|----------------------|-----|
| CRC32C | very fast (HW offload) | detects random/transmission errors | per-block/inline integrity |
| MD5 | fast | broken for adversarial, fine for accidental | S3 ETag, content-MD5 |
| SHA-256 | slower | cryptographic | dedup keys, tamper-evidence |
| xxHash | extremely fast | non-crypto | internal fast checks |

### S3 integrity in practice
```python
import hashlib, boto3
s3 = boto3.client("s3", endpoint_url="http://127.0.0.1:9000",
                  aws_access_key_id="minio", aws_secret_access_key="minio123")
data = b"payload" * 100000
# Ask the server to store/verify a CRC32C end to end
import base64, crcmod
crc = crcmod.predefined.Crc('crc-32c'); crc.update(data)
s3.put_object(Bucket="t", Key="k", Body=data,
              ChecksumCRC32C=base64.b64encode(crc.digest()).decode())
obj = s3.get_object(Bucket="t", Key="k", ChecksumMode="ENABLED")
got = obj["Body"].read()
assert got == data                                  # byte equality
assert hashlib.md5(got).hexdigest() == hashlib.md5(data).hexdigest()
```
**Pitfall:** don't assert `ETag == md5(data)` for multipart objects (it's
`md5(concat(part md5s))-N`). Use the explicit `x-amz-checksum-*` headers for true
end-to-end integrity.

### fio integrity for block
```bash
fio --name=verify --filename=/dev/nvme1n1 --ioengine=io_uring --direct=1 \
    --rw=randwrite --bs=4k --size=2G --verify=crc32c --verify_backlog=1024 \
    --do_verify=1 --verify_fatal=1
```

## 3. Scrubbing (catching bit-rot at rest)

Data at rest decays (媒体老化 / bit-rot) and firmware bugs corrupt silently.
**Scrubbing** periodically reads all data, recomputes checksums, and repairs from
redundancy (replica/EC) on mismatch.

```
 scrubber loop:
   for each chunk:
     read data + stored checksum
     recompute checksum
     if mismatch -> mark bad -> reconstruct from replica/EC -> rewrite -> log
```
- **Test it:** inject corruption (dd a few bytes into a backing extent), then
  trigger/await a scrub and assert: (a) the error is detected, (b) the object
  self-heals from redundancy, (c) the repaired copy passes checksum, (d) it's
  logged/alerted. This is a core XSKY reliability property.

## 4. Read-after-write (RAW) checks

The simplest, most powerful functional oracle:
```
 write k=v  (record success)
 read k     -> assert == v   (if strong consistency promised)
            -> poll until == v within SLA (if eventual)
```
Extend to **read-after-overwrite**, **read-after-delete** (expect 404/204), and
**read-during-failure** (inject a fault between write-ack and read; the ack must be
durable — RPO=0 means an acked write survives).

## 5. Idempotency testing

Retries are inevitable in distributed systems; operations must be **idempotent** or
exactly-once where promised.

| Op | Expected on retry |
|----|-------------------|
| PUT same key+body | same result, one object (no dup) |
| DELETE missing key | success (204), not error |
| Multipart complete (retry) | same final object, no corruption |
| Idempotent client token | duplicate request collapses to one effect |

```
 Test: send op, kill client mid-ack, retry the same op.
 Assert: end state identical to single execution (no double-write, no dup, no
         partial). Replay the same request N times -> state converges to one.
```

## 6. Consistency / linearizability checking

For concurrent operations, you can't eyeball correctness. The technique:
1. **Record a history**: every op with its **invocation** and **completion**
   wall-clock timestamps, plus arguments and observed return value.
2. **Check** whether some sequential ordering of the ops, consistent with the
   real-time order of non-overlapping ops, explains all the returns.

```
 history (time ->):
   P1:  |--- write(x,1) ---|
   P2:        |------ read(x) -> ? ------|
   P3:                  |- write(x,2) -|

 Linearizable iff there's a single point in each op's interval s.t. a sequential
 schedule matches all returns AND respects real-time (an op that finished before
 another started must be ordered before it).
```

### Tools / concepts
| Tool | What |
|------|------|
| Jepsen | Framework: drive a distributed system, inject partitions, record history, check |
| Knossos | Linearizability checker (Clojure) used by Jepsen |
| Porcupine | Fast linearizability checker (Go) — practical for CI |
| Elle | Transactional consistency (anomaly) checker from Jepsen |

### Porcupine-style model (Go sketch)
```go
// Define a model: state + step(state, input, output) -> (ok, newState)
model := porcupine.Model{
  Init: func() interface{} { return map[string]string{} },
  Step: func(st, in, out interface{}) (bool, interface{}) {
    // for write: always ok, update state
    // for read: ok iff out == st[key]
  },
}
ok := porcupine.CheckOperations(model, recordedHistory)  // true == linearizable
```
- Practical approach for your demos: instrument the KVCache/S3 client to log
  `{op, key, value, t_invoke, t_complete}` to a history file, inject a partition
  with toxiproxy/iptables during the run, then feed the history to Porcupine with a
  register/key-value model and assert linearizable (or the weaker model the system
  actually promises).

### Weaker models you may need to check
- **Eventual consistency:** assert convergence within a bounded window (all
  replicas agree on the final value after quiescence).
- **Read-your-writes / monotonic reads:** session-level checks.
- **Causal:** respect happens-before; harder, usually Elle/bespoke.

Match the checker to the **promised** model — checking linearizability against an
eventually-consistent system will (correctly) "fail" but isn't a bug.

## 7. Version compatibility testing

Storage clusters run mixed versions during rolling upgrades and serve old clients.
- **On-disk/on-wire format compatibility:** data written by vN must be readable by
  vN+1 (and often vice versa for rollback).
- **Protocol compatibility:** old S3 SDK ↔ new server; new client ↔ old server.
- **Mixed-version cluster:** during rolling upgrade, nodes at vN and vN+1 coexist —
  replication/EC/metadata must interoperate.

```
 Matrix:
   write(vN) -> read(vN+1)   must pass
   write(vN+1) -> read(vN)   must pass (or be a documented one-way)
   client(old) -> server(new) and client(new) -> server(old)
   rollback vN+1 -> vN: data written at vN+1 still usable or safely handled
```

## 8. Worked approach: object store (XEOS / MinIO demo)

```
 1. Generate dataset: M objects, size mix, each with known content + CRC32C.
 2. Steady-state load (warp) running; integrity oracle armed.
 3. Inject fault (node kill / partition / disk slow) mid-run.
 4. Continuously: PUT new objects (with checksums), GET random objects, verify CRC.
 5. After recovery: full sweep - GET every object, verify byte-for-byte + CRC.
 6. Assert: 0 corrupt, 0 lost (every acked PUT readable = RPO 0), list count exact,
    no orphaned multipart uploads.
 7. Linearizability (optional): on a few hot keys, record history, check w/ Porcupine.
```

## 9. Worked approach: KV cache (Redis demo)

```
 1. Populate keys with value = f(key) so any read is self-verifying.
 2. Run mixed get/set load (memtier) with skewed keys.
 3. Inject latency/timeout/partition between client and Redis (toxiproxy).
 4. Record op history {op,key,val,t0,t1} for a key subset.
 5. On reconnect/heal: verify every key's value == f(key) (integrity),
    feed history to Porcupine for the promised model (consistency).
 6. Idempotency: replay SETs after simulated client crash; assert single effect.
```

## 9b. Self-verifying data: the cheap-at-scale trick

To validate millions of objects/keys after a chaos run without storing a checksum
table, make the **content derivable from the key**:
```python
import hashlib
def value_for(key: str, size: int) -> bytes:
    seed = hashlib.sha256(key.encode()).digest()
    # deterministic pseudo-random body of `size` bytes
    out = bytearray()
    while len(out) < size:
        seed = hashlib.sha256(seed).digest(); out += seed
    return bytes(out[:size])

def verify(key, data):           # O(1) memory, no lookup table
    return data == value_for(key, len(data))
```
Now any read self-verifies, so a full post-recovery sweep needs only the key list.

## 9c. Decision: which validation for which fault

| Fault | Primary oracle |
|-------|----------------|
| Disk bit-rot | scrub + end-to-end checksum |
| Node crash mid-write | RAW + durability (RPO=0) check |
| Network partition | linearizability / convergence check |
| Retry storm | idempotency check |
| Rolling upgrade | version-compat matrix + integrity sweep |
| Rebalance/migration | full integrity sweep + count reconciliation |

## 10. Common pitfalls

- **Liveness mistaken for correctness** — "it came back up" ≠ "no data lost."
  Always run an integrity sweep after recovery.
- **Asserting linearizability on an eventually-consistent system** — false alarms;
  match the checker to the promised model.
- **Multipart ETag ≠ md5(object)** breaking integrity assertions.
- **Clock-based history with unsynced clocks** — linearizability checking needs a
  consistent timeline; use a single client's monotonic clock per op, or NTP-tight
  hosts, and record true invoke/complete bounds.
- **Self-verifying value not used** — if value isn't derivable from key, you can't
  cheaply verify millions of objects after a chaos run.
- **Ignoring durability (RPO=0) semantics** — an op that returned success before a
  crash MUST survive; test the write→ack→crash→read path explicitly.
- **No orphan/space-leak check** after fault during multipart — aborted uploads
  leak capacity.

## Interview soundbites

- "Integrity and consistency are different questions: integrity is 'are the bytes I
  read the bytes I wrote' (end-to-end checksums, scrub), consistency is 'do
  concurrent ops behave like a single correct copy' (linearizability) — I build a
  separate oracle for each."
- "End-to-end checksums must be computed at the producer and verified at the
  consumer so corruption in network, memory, disk, or firmware is all caught; for
  S3 I use the explicit checksum headers, never the multipart ETag."
- "For consistency I record a history of {op, args, return, invoke/complete time}
  and feed it to a linearizability checker like Porcupine — and I always check
  against the *promised* model, since flagging an eventually-consistent system as
  non-linearizable is a tester error, not a bug."
- "Scrubbing is how you catch bit-rot at rest, so I test it directly: corrupt a few
  bytes in a backing extent and assert the scrub detects it, self-heals from
  redundancy, and the repaired copy passes checksum."
- "RPO=0 means an acked write survives a crash, so I explicitly test the
  write→ack→kill→read path; liveness recovery alone proves nothing about data."
- "Idempotency is non-negotiable under retries — I replay the same operation after a
  simulated client crash and assert the end state equals a single execution: no
  duplicate object, no torn multipart."
