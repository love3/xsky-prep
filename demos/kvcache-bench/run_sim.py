"""Run KVCache serving scenarios against the tiered cache and emit a report.

    python run_sim.py                       # all scenarios, light mode
    python run_sim.py --scenario multi_turn --concurrency 32
    python run_sim.py --sizing              # just print KVCache sizing math
    KVC_MODE=docker python run_sim.py       # L2 on real Redis
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from storagebench import console_table, write_report

from kvcache.cache import TieredKVCache
from kvcache.config import get_settings
from kvcache.model import BLOCK_TOKENS, MODELS, human_bytes
from kvcache.simulator import result_rows, run_scenario
from kvcache.workload import SCENARIOS, scenario


def print_sizing(model_name: str):
    mc = MODELS[model_name]
    print(f"\n=== KVCache sizing: {mc.name} "
          f"(layers={mc.num_layers}, kv_heads={mc.num_kv_heads}, "
          f"head_dim={mc.head_dim}, dtype={mc.dtype_bytes}B) ===")
    per_tok = mc.kv_bytes_per_token()
    rows = [{
        "per_token": human_bytes(per_tok),
        "per_block(16tok)": human_bytes(mc.kv_bytes_per_block(BLOCK_TOKENS)),
        "4K_ctx": human_bytes(mc.kv_bytes_for_context(4096)),
        "32K_ctx": human_bytes(mc.kv_bytes_for_context(32768)),
        "128K_ctx": human_bytes(mc.kv_bytes_for_context(131072)),
        "1M_ctx": human_bytes(mc.kv_bytes_for_context(1_048_576)),
    }]
    print(console_table(rows, "KVCache footprint (one sequence)"))
    print("\n-> long context + multi-turn explode KVCache beyond HBM: the memory wall.")
    print("   This is why KVCache is offloaded to L2 DRAM and L3 NVMe (MeshFusion).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", choices=SCENARIOS + ["all"], default="all")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--scale", type=int, default=1)
    ap.add_argument("--sizing", action="store_true")
    ap.add_argument("--out", default="./_reports")
    args = ap.parse_args()

    settings = get_settings()
    print_sizing(settings.model)
    if args.sizing:
        return

    targets = SCENARIOS if args.scenario == "all" else [args.scenario]
    rows = []
    print(f"\n=== KVCache benchmark | mode={settings.mode} | model={settings.model} "
          f"| concurrency={args.concurrency} | aggregate_l3={settings.aggregate_l3_writes} ===")
    for name in targets:
        shutil.rmtree(settings.l3_dir, ignore_errors=True)   # fresh L3 per scenario
        cache = TieredKVCache(settings)
        sessions = scenario(name, settings.model, args.scale)
        m, dur = run_scenario(cache, sessions, settings, args.concurrency)
        row = result_rows(name, cache, m, dur)
        rows.append(row)
        print(f"[{name:22}] hit={row['hit_ratio']:.2%} "
              f"ttft_p99={row['ttft_p99_ms']}ms l3_agg_factor={row['L3_agg_factor']}")

    print(console_table(rows, "KVCache scenarios"))
    paths = write_report(args.out, "kvcache_benchmark", {"Scenarios": rows},
                         meta={"mode": settings.mode, "model": settings.model,
                               "concurrency": args.concurrency,
                               "aggregate_l3": settings.aggregate_l3_writes})
    print(f"\nReport: {paths['md']}\n        {paths['html']}")


if __name__ == "__main__":
    main()
