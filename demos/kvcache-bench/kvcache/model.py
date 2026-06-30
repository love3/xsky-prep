"""LLM + KVCache sizing math and token-block hashing.

KVCache size per token = 2 (K and V) * num_layers * num_kv_heads * head_dim * dtype_bytes.
This grows linearly with context length and batch -> the "memory wall" that pushes
KVCache off HBM into L2 DRAM and L3 external storage (XSKY MeshFusion's domain).

Worked example (Llama-2-70B-ish): 80 layers, 8 KV heads (GQA), head_dim 128, fp16:
    per token = 2*80*8*128*2 = 327,680 B = 320 KiB
    128K context = 320 KiB * 131072 ~= 40 GiB of KVCache for ONE sequence.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelConfig:
    name: str
    num_layers: int
    num_kv_heads: int          # KV heads (GQA/MQA reduce this vs attention heads)
    head_dim: int
    dtype_bytes: int = 2       # fp16/bf16

    def kv_bytes_per_token(self) -> int:
        return 2 * self.num_layers * self.num_kv_heads * self.head_dim * self.dtype_bytes

    def kv_bytes_per_block(self, block_tokens: int) -> int:
        return self.kv_bytes_per_token() * block_tokens

    def kv_bytes_for_context(self, seq_len: int) -> int:
        return self.kv_bytes_per_token() * seq_len


# A few representative configs.
MODELS = {
    "llama3-8b":  ModelConfig("llama3-8b", num_layers=32, num_kv_heads=8, head_dim=128),
    "llama2-70b": ModelConfig("llama2-70b", num_layers=80, num_kv_heads=8, head_dim=128),
    "qwen2-72b":  ModelConfig("qwen2-72b", num_layers=80, num_kv_heads=8, head_dim=128),
}

BLOCK_TOKENS = 16  # vLLM-style page/block size


def block_key(model: str, prefix_hash: str, token_block: tuple[int, ...]) -> str:
    """Prefix-chained content hash: identical prefixes -> identical keys (prefix caching).

    The key of block N depends on the running hash of blocks 0..N-1 plus this block's
    tokens, so two requests that share a prompt prefix produce the SAME keys and reuse
    the cached KV. Diverging even one earlier token changes all downstream keys.
    """
    h = hashlib.sha1()
    h.update(model.encode())
    h.update(prefix_hash.encode())
    h.update(",".join(map(str, token_block)).encode())
    return h.hexdigest()[:24]


def human_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024:
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} PiB"
