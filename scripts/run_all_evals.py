"""Unified L1~L4 four-dimensional evaluation runner with optional config/benchmark_summary.json sync."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from scripts import eval_dispatch_ortools, eval_multi_agent_ablation, eval_ocap_rag, load_and_chaos_test

ROOT = Path(__file__).resolve().parents[1]
LOGS_SUMMARY_PATH = ROOT / "logs" / "benchmark_summary.json"
CONFIG_SUMMARY_PATH = ROOT / "config" / "benchmark_summary.json"


def run_all_evals(*, sync_config: bool = False) -> dict[str, Any]:
    l1 = eval_ocap_rag.run_eval()
    l2 = eval_multi_agent_ablation.run_eval()
    l3 = eval_dispatch_ortools.run_eval()
    l4 = load_and_chaos_test.run_eval()

    summary: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "eval_profile": "single_thread_cpsat_five_domain_bff_v2",
        "l1_ocap_rag": l1,
        "l2_multi_agent_ablation": l2,
        "l3_ortools_dispatch": l3,
        "l4_chaos_and_load": l4,
    }
    LOGS_SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOGS_SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if sync_config:
        CONFIG_SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run all L1~L4 Fab Supervisor evaluations.")
    parser.add_argument(
        "--sync-config",
        action="store_true",
        help="Also overwrite tracked config/benchmark_summary.json with the fresh L1~L4 snapshot.",
    )
    args = parser.parse_args()
    out = run_all_evals(sync_config=args.sync_config)
    print(f"Completed L1~L4 evals ({out['generated_at']}, profile={out['eval_profile']}).")
    print(f"L1 Hybrid Hit@1={out['l1_ocap_rag']['modes']['hybrid']['hit_at_1_pct']}%")
    print(f"L2 Full A2A Top-1={out['l2_multi_agent_ablation']['modes']['full_a2a_arbitration']['top1_accuracy']}")
    print(
        f"L3 CP-SAT Hot Delay Drop=-{out['l3_ortools_dispatch']['hot_lot_delay_reduction_pct']}% | "
        f"P95={out['l3_ortools_dispatch']['p95_solve_ms']} ms"
    )
    print(
        f"L4 Chaos={out['l4_chaos_and_load']['chaos_outage_cases']} | "
        f"Err={out['l4_chaos_and_load']['error_rate_pct']}% | "
        f"BFF+CP-SAT P95={out['l4_chaos_and_load']['bff_cpsat_mixed_load']['p95_latency_ms']} ms | "
        f"RSS={out['l4_chaos_and_load']['peak_rss_mb']} MB"
    )


if __name__ == "__main__":
    main()
