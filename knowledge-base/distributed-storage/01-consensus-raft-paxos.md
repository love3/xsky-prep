# 01 - Consensus: Raft and Paxos

> Goal: understand how a distributed system agrees on a single sequence of
> operations despite failures - Raft in depth, Paxos basics, how etcd uses Raft,
> the failure modes, and how to test consensus.

## 1. The consensus problem

Multiple nodes must agree on the **same value / same ordered log of operations**
even though nodes crash and messages are lost/delayed/reordered. Consensus is how
a replicated state machine keeps every replica applying the same commands in the
same order -> strong consistency. It is the backbone of metadata services,
configuration stores, lock services, and the control plane of distributed
storage.

Safety guarantees a consensus protocol must keep:
- **Agreement:** no two nodes commit different values at the same log position.
- **Validity:** a committed value was actually proposed.
- **Only a majority is needed** to make progress; a minority partition cannot
  commit (prevents split-brain). With 2f+1 nodes you tolerate f failures.

## 2. Raft (designed for understandability)

Raft decomposes consensus into three subproblems: **leader election**, **log
replication**, and **safety**. There is always at most one leader per term; all
client writes go through the leader.

### Node states

```
        times out, starts election
  ┌──────────────────────────────────┐
  ▼                                   │
FOLLOWER ──timeout──► CANDIDATE ──wins majority──► LEADER
  ▲                       │                          │
  │  discovers higher     │ discovers current leader │ discovers higher term
  └───────term───────────┴──────────────────────────┘
```

### Terms

Time is divided into **terms** (numbered, monotonically increasing). Each term
has at most one leader. Term acts as a logical clock: every RPC carries a term;
a node seeing a higher term steps down to follower. Stale leaders (lower term)
are rejected.

### Leader election

1. Followers expect periodic **heartbeats** (AppendEntries) from the leader.
2. If a follower's **election timeout** (randomized, e.g. 150-300ms) elapses with
   no heartbeat, it becomes a **candidate**, increments its term, votes for
   itself, and requests votes (RequestVote RPC).
3. A node grants its vote if it hasn't voted this term AND the candidate's log is
   **at least as up-to-date** as its own (this is a safety rule - see below).
4. Candidate that gets a **majority** becomes leader and starts sending
   heartbeats. Randomized timeouts make split votes rare; a split vote just
   triggers a new term.

### Log replication

```
leader log:  [1:x=1][1:y=2][2:x=5][2:z=9]   (term:command)
                                  ^ commitIndex advances once replicated to majority
followers:   leader sends AppendEntries(prevLogIndex, prevLogTerm, entries[])
             follower accepts only if prevLogIndex/Term match (consistency check)
             -> logs are forced to match the leader's, conflicting entries truncated
```

- Client command -> leader appends to its log -> replicates via AppendEntries.
- Once an entry is stored on a **majority**, the leader marks it **committed**,
  advances **commitIndex**, applies it to its state machine, and returns to the
  client. Followers apply up to the leader's commitIndex.
- **Log Matching Property:** if two logs have an entry with the same index+term,
  all preceding entries are identical. The prevLogIndex/prevLogTerm check
  enforces this; mismatches cause the follower to reject and the leader to back
  up and retransmit.

### Safety: why elections can't lose committed data

- **Election restriction:** a candidate can only win if its log is at least as
  up-to-date as a majority (compare lastLogTerm, then lastLogIndex). This
  guarantees the new leader already contains all committed entries -> committed
  data is never lost.
- A leader only counts an entry committed **in its current term** via majority
  (the subtle "don't commit entries from previous terms by counting replicas"
  rule), avoiding a known overwrite anomaly.

### Membership change

Changing the cluster set (add/remove nodes) is dangerous because two different
majorities could form. Raft uses **joint consensus** (transition through a
combined old+new configuration that requires majorities of BOTH) or, more
commonly in practice, **single-server changes** (add/remove one node at a time,
which can never create two disjoint majorities). Configuration changes go through
the log like normal entries.

## 3. Paxos (the original, harder)

- **Basic Paxos** agrees on a single value. Roles: proposers, acceptors,
  learners. Two phases:
  1. **Prepare(n):** proposer picks proposal number n, asks acceptors to promise
     not to accept anything lower; acceptors reply with any value already
     accepted.
  2. **Accept(n, v):** proposer sends value v (the highest-numbered already-
     accepted value if any, else its own); a majority accepting it commits v.
- **Multi-Paxos** chains basic Paxos for a log (a stable leader skips Phase 1),
  which is essentially what Raft formalizes more understandably.
- Paxos is famously subtle (dueling proposers can livelock without a leader).
  Raft was created to be easier to implement correctly; most modern systems use
  Raft or a Multi-Paxos variant.

| | Raft | Paxos |
|--|------|-------|
| Mental model | strong leader, ordered log | peer proposers, per-slot agreement |
| Understandability | high (designed for it) | low (notoriously) |
| Leader | always one per term | optional (Multi-Paxos for efficiency) |
| Used by | etcd, Consul, TiKV, CockroachDB, many | Chubby (Google), Spanner-ish, Megastore |

## 4. How etcd uses Raft

etcd is a strongly-consistent key-value store (powers Kubernetes' control plane).
- Each etcd member runs the Raft protocol; one is the **leader**.
- Every write (Put/Delete/txn) is proposed by the leader, replicated to a
  **majority** of members, then committed and applied to etcd's MVCC store.
- **Reads:** linearizable reads use a **ReadIndex** (confirm leadership via a
  heartbeat round before serving) so a stale ex-leader can't serve stale data;
  serializable reads skip that for lower latency (may be slightly stale).
- Cluster size is odd (3 or 5) so a majority is well-defined; tolerates 1 of 3 or
  2 of 5 failures. Membership changes go through Raft config changes.

## 5. Failure modes to understand

- **Leader crash:** followers time out, elect a new leader; brief unavailability
  (election time). In-flight uncommitted writes may be lost (client must retry).
- **Network partition:** majority side keeps a leader and makes progress; minority
  side cannot elect/commit -> no split-brain. The old leader on the minority side
  steps down (can't get heartbeat acks / sees higher term on rejoin).
- **Split vote:** randomized timeouts resolve it in a new term.
- **Slow/lagging follower:** leader keeps retrying AppendEntries; doesn't block
  commit (only needs majority).
- **Clock issues:** Raft safety doesn't depend on synchronized clocks (only
  timeouts for liveness), unlike e.g. Spanner's TrueTime.
- **Disk corruption / lost log:** a node that loses its persisted log/term can
  violate safety if it re-votes - persistence of currentTerm, votedFor, and log
  before responding is mandatory.

## 6.5 Quorum sizing and why odd cluster sizes

With `2f+1` nodes you tolerate `f` failures and still form a majority:

| Nodes | Majority | Failures tolerated |
|-------|----------|--------------------|
| 3 | 2 | 1 |
| 5 | 3 | 2 |
| 7 | 4 | 3 |
| 4 | 3 | 1 (same as 3, but more cost) |

Even sizes are wasteful: 4 nodes tolerate only 1 failure (same as 3) yet need a
larger majority. Hence clusters are sized 3, 5, 7. Larger clusters = more fault
tolerance but slower commits (bigger quorum to wait for) - a real latency/
durability tradeoff to test.

**Learner / non-voting members:** some systems add read-only learners (etcd
learners, Raft non-voting members) that replicate the log but don't count toward
quorum - used to add a node safely before promoting it, or to scale reads. Test
that promoting/demoting them never creates a bad quorum.

## 6.6 Leases and read optimizations

Serving linearizable reads naively requires a full log round. Optimizations:
- **ReadIndex:** leader confirms it's still leader (one heartbeat round) then
  serves from local state at the committed index - linearizable without an
  appended log entry.
- **Leader lease:** leader holds a time-bounded lease; within it, it serves reads
  locally without even a heartbeat. Faster, but **depends on bounded clock drift**
  - a clock-skew bug here can serve stale data, so it's a specific test target.

## How to TEST consensus

- **Leader failover time:** kill the leader under load; measure time until a new
  leader serves writes (election + ReadIndex). Assert it's within SLO; repeat
  many times for distribution (tail matters).
- **Split-brain prevention:** partition the cluster into majority + minority;
  assert minority refuses writes and never serves a committed-looking write;
  assert exactly one leader makes progress; heal and assert convergence.
- **Partition behavior matrix:** symmetric partition, asymmetric (one-way) loss,
  leader isolated, follower isolated - assert correct progress only on the
  majority side and clean step-down of the stranded leader.
- **Linearizability:** run a concurrent client workload across faults and feed the
  history to a **linearizability checker** (e.g. Jepsen / Knossos / Porcupine);
  assert no anomalies (stale reads, lost writes, reordering). See file 02.
- **Committed-write durability:** acknowledge a write, then crash a majority
  (rolling); assert the write survives because the new leader's log contained it
  (election restriction).
- **Membership change safety:** add/remove nodes during load and during a
  partition; assert no two leaders / no disjoint majorities form.
- **Persistence crash test:** kill a node mid-fsync of term/vote/log; restart;
  assert it never double-votes in a term (no safety violation).
- **What breaks:** double-leader if persistence is skipped; lost committed writes
  if election restriction is wrong; livelock under repeated split votes (bad
  timeout config); stale reads if leases/ReadIndex are misimplemented; unbounded
  unavailability if heartbeats are too slow.
- **Metrics/SLOs:** election/failover time p50/p99, write commit latency, read
  linearizability (zero anomalies), unavailability window per fault, leader
  flapping rate.

## Interview soundbites

- "Raft splits consensus into leader election, log replication, and safety; one
  leader per term, terms act as a logical clock, and only a majority is needed to
  commit - so a minority partition can't cause split-brain."
- "An entry is committed once it's on a majority; the election restriction
  guarantees a new leader already holds all committed entries, so a failover never
  loses committed data."
- "currentTerm, votedFor, and the log must be persisted before responding - skip
  that and a restarted node can double-vote and elect two leaders; I crash nodes
  mid-fsync to test it."
- "etcd uses Raft with ReadIndex for linearizable reads so a stale ex-leader
  can't serve old data; that's a specific thing I test by isolating the leader."
- "Paxos agrees per-slot and is hard to get right (dueling proposers livelock);
  Raft is the understandable strong-leader formulation most systems actually
  ship."
- "I validate consensus with a linearizability checker over a fault-injected
  history (Jepsen-style), measuring failover-time distribution and asserting zero
  anomalies and zero lost committed writes."
