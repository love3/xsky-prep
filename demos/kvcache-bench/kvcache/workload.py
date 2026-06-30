"""Workload generator: turn LLM serving scenarios into KVCache access streams.

This is the JD's core ask: "abstract the upper business flow into a storage access
model and pressure model." Each scenario produces sessions of requests; each request
is a prompt (token blocks) + a number of decode tokens.
"""
from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field

from .model import BLOCK_TOKENS, block_key


@dataclass
class Request:
    req_id: str
    session_id: str
    tenant: str
    model: str
    prompt_tokens: list[int]
    decode_tokens: int


def block_keys_for_tokens(model: str, tokens: list[int]) -> list[tuple[str, tuple[int, ...]]]:
    """Split tokens into blocks and compute prefix-chained keys (prefix caching)."""
    out, prefix_hash = [], "ROOT"
    for i in range(0, len(tokens), BLOCK_TOKENS):
        block = tuple(tokens[i:i + BLOCK_TOKENS])
        key = block_key(model, prefix_hash, block)
        out.append((key, block))
        prefix_hash = key  # chain
    return out


def payload_for(key: str, n: int) -> bytes:
    """Deterministic block payload (content-addressed) for integrity checks."""
    seed = hashlib.sha1(key.encode()).digest()
    return (seed * (n // len(seed) + 1))[:n]


class _Tok:
    def __init__(self, seed=0):
        self._rng = random.Random(seed)

    def seq(self, n: int) -> list[int]:
        return [self._rng.randrange(0, 32000) for _ in range(n)]


def _sys_prompt(tenant: str, length: int) -> list[int]:
    rng = random.Random(hashlib.md5(tenant.encode()).hexdigest())
    return [rng.randrange(0, 32000) for _ in range(length)]


def scenario(name: str, model: str, scale: int = 1) -> dict[str, list[Request]]:
    """Return {session_id: [requests in order]} for a named scenario."""
    tok = _Tok(seed=hash(name) & 0xFFFF)
    sessions: dict[str, list[Request]] = {}

    def add(sid, tenant, prompt, decode):
        sessions.setdefault(sid, []).append(
            Request(f"{sid}-{len(sessions.get(sid, []))}", sid, tenant, model, prompt, decode))

    if name == "long_context":
        # few sessions, each a single huge prompt (8K tokens) -> heavy prefill writes
        for i in range(4 * scale):
            sys = _sys_prompt("global", 256)
            add(f"lc{i}", "t0", sys + tok.seq(8000), decode=128)

    elif name == "multi_turn":
        # many sessions, several turns each -> high within-session prefix reuse
        for i in range(20 * scale):
            sys = _sys_prompt("t0", 128)
            history: list[int] = list(sys)
            for turn in range(5):
                user = tok.seq(200)
                prompt = history + user
                add(f"mt{i}", "t0", prompt, decode=64)
                history = prompt + tok.seq(64)  # assistant reply extends context

    elif name == "hotspot_shared_prompt":
        # a popular RAG/system prompt reused across MANY requests -> cross-request reuse
        shared = _sys_prompt("rag-doc", 1024)
        for i in range(40 * scale):
            add(f"hs{i}", "t0", shared + tok.seq(128), decode=64)

    elif name == "multi_tenant":
        # several tenants, each own system prompt; one hot tenant gets most traffic
        tenants = ["alpha", "beta", "gamma"]
        for i in range(30 * scale):
            tenant = "alpha" if i % 2 == 0 else tenants[i % 3]  # alpha is hot
            sys = _sys_prompt(tenant, 256)
            add(f"{tenant}{i}", tenant, sys + tok.seq(300), decode=64)

    else:
        raise ValueError(f"unknown scenario: {name}")
    return sessions


SCENARIOS = ["long_context", "multi_turn", "hotspot_shared_prompt", "multi_tenant"]
