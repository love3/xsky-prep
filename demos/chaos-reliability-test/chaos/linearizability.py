"""A linearizability checker for a single-key register (put/get).

Linearizability = there exists a total order of operations that (1) respects
real-time order (if op A returns before op B is invoked, A precedes B) and (2) is a
legal sequential register history (every read returns the most recent write's value).

Algorithm: Wing & Gong style recursive search over "minimal" operations with
memoization. Exponential in the worst case but fine for the short histories produced
by a test (tens of ops). This is the kind of checker Jepsen/Porcupine/Knossos use.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Op:
    oid: int
    kind: str          # 'put' or 'get'
    value: object      # written value (put) or returned value (get)
    inv: int           # invocation time (monotonic)
    resp: int          # response time (monotonic)


def is_linearizable(ops: list[Op], initial=None) -> bool:
    """Iterative DFS with memoization (no recursion-depth limit).

    State machine: explore which not-yet-linearized op goes next. An op is a
    candidate only if it was invoked no later than the earliest response among the
    remaining ops (otherwise it would violate real-time order). Backtrack on dead ends.
    """
    ops = [o for o in ops if o.resp is not None]
    by_id = {o.oid: o for o in ops}

    def candidates(remaining: frozenset[int]) -> list[Op]:
        rem = [by_id[i] for i in remaining]
        min_resp = min(o.resp for o in rem)
        return [o for o in rem if o.inv <= min_resp]

    failed: set = set()                         # (remaining, state) known-unsatisfiable
    start = frozenset(by_id)
    # frame: [remaining, state, candidate_ops_or_None, next_index]
    stack: list = [[start, initial, None, 0]]

    while stack:
        frame = stack[-1]
        remaining, state, cands, idx = frame
        if not remaining:
            return True
        if cands is None:
            cands = candidates(remaining)
            frame[2] = cands
        if idx >= len(cands):
            failed.add((remaining, state))      # exhausted -> dead end, backtrack
            stack.pop()
            continue
        frame[3] = idx + 1
        o = cands[idx]
        if o.kind == "put":
            ok, new_state = True, o.value
        else:
            ok, new_state = (o.value == state), state
        if not ok:
            continue
        child = remaining - {o.oid}
        if child and (child, new_state) in failed:
            continue                            # pruned
        stack.append([child, new_state, None, 0])
    return False


# --- helpers for self-test / demos ---
def example_linearizable() -> list[Op]:
    # put(1) then a concurrent get can return 1; legal
    return [Op(0, "put", 1, 0, 2), Op(1, "get", 1, 1, 3)]


def example_non_linearizable() -> list[Op]:
    # write 2 completes (t=0..1), but a later read (t=2..3) returns the stale 1
    return [Op(0, "put", 1, -2, -1), Op(1, "put", 2, 0, 1), Op(2, "get", 1, 2, 3)]
