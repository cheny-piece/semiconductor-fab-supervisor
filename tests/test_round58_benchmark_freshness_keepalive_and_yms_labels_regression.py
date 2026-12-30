"""Persistent 5-category regression tests for Round 58:
1. `_load_benchmark_summary` prefers the fresher snapshot between default
   `logs/benchmark_summary.json` and tracked `config/benchmark_summary.json`,
   preventing stale ECS `logs/` files (e.g. 2026-12-27 10/10) from shadowing
   the deployed 2026-12-28 12/12 baseline while still honoring fresh local runs
   and explicit `BENCHMARK_SUMMARY_PATH` overrides.
2. Keep-Alive cross-specialist tab jumps (`jump_fdc` / `jump_yms`) no longer
   trigger redundant hidden BFF fetches in `YmsWorkbenchView` or `FdcWorkbenchView`.
3. `YmsWorkbenchView` localizes all visible defect pattern slots (next-action guide,
   core verdict hero, wafer selector, ONNX Top-1 KPI, and ONNX 9-class breakdown)
   through shared `utils/labels.js::formatDefectPatternLabel` while keeping raw
   payload fields intact for escalation.

Covers all 5 pre-release categories:
1. Happy Path: Freshness resolution (stale logs vs newer config, fresher logs vs config)
   and frontend wiring for Keep-Alive guards and `formatDefectPatternLabel`.
2. Boundary & Empty State: Missing/corrupt logs fallback, both-missing None return,
   same-date `eval_profile` tie-breaker, and explicit custom `BENCHMARK_SUMMARY_PATH`.
3. Negative & Hygiene: Zero raw defect pattern leaks in `YmsWorkbenchView`, full 9-class
   WM-811K Node ESM formatting verification, and synced README/eval_benchmark counts >= 380.
4. Frontend-Backend Contract: Live `/api/observability` & `/api/evals/flywheel-summary`
   match `ProtocolAndEvalView.jsx` (`12/12` L3 scenarios, `generated_at >= 2026-12-28`).
5. Write -> Read-Back Closure: End-to-end `SCEN-19` stream -> HITL approve -> read back
   `/api/observability` & `/api/evals/flywheel-summary` confirming SQLite persistence
   and fresh benchmark provenance coexist cleanly.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.main import _load_benchmark_summary
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"


def _read_frontend(rel: str) -> str:
    return (FRONTEND_SRC / rel).read_text(encoding="utf-8")


def _run_node_esm(script: str) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js runtime not available for ES module execution test")
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node ESM check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def _sample_benchmark_payload(
    *,
    generated_at: str,
    scenarios_total: int = 12,
    feasible_or_optimal: str = "12/12",
    eval_profile: str | None = "single_thread_cpsat_five_domain_bff_v2",
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "generated_at": generated_at,
        "l1_ocap_rag": {
            "modes": {
                "hybrid": {
                    "hit_at_1_pct": 96.0,
                    "recall_at_3_pct": 96.0,
                    "hard_negative_reject_pct": 100.0,
                }
            }
        },
        "l2_multi_agent_ablation": {
            "modes": {
                "full_a2a_arbitration": {
                    "top1_accuracy_pct": 100.0,
                    "citation_faithfulness_pct": 100.0,
                    "false_quarantine_count": 0,
                }
            }
        },
        "l3_ortools_dispatch": {
            "scenarios_total": scenarios_total,
            "feasible_or_optimal": feasible_or_optimal,
            "adversarial_intercept_pct": 100.0,
            "hot_lot_delay_reduction_pct": 81.4,
            "p95_solve_ms": 112.26,
        },
        "l4_chaos_and_load": {
            "chaos_safe_degrade_pct": 100.0,
            "error_rate_pct": 0.0,
            "rss_within_budget": True,
        },
    }
    if eval_profile is not None:
        payload["eval_profile"] = eval_profile
    return payload


# ---------------- Category 1: Happy Path — Fresh Benchmark Selection, Keep-Alive Guards & YMS Labels ----------------


def test_round58_happy_path_benchmark_freshness_keepalive_guards_and_yms_labels(tmp_path: Path) -> None:
    logs_path = tmp_path / "logs_bench.json"
    cfg_path = tmp_path / "config_bench.json"

    # Case A: Stale ECS logs (2026-12-27, 10/10) vs newer tracked config (2026-12-28, 12/12)
    logs_path.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2026-12-27", scenarios_total=10, feasible_or_optimal="10/10", eval_profile=None)),
        encoding="utf-8",
    )
    cfg_path.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2026-12-28", scenarios_total=12, feasible_or_optimal="12/12")),
        encoding="utf-8",
    )
    parsed, source, meta = _load_benchmark_summary(
        logs_path,
        fallback_path=cfg_path,
        prefer_primary_override=False,
    )
    assert source == "config/benchmark_summary.json"
    assert parsed is not None
    assert parsed["l3_ortools_dispatch"]["feasible_or_optimal"] == "12/12"
    assert meta is not None and meta["generated_at"] == "2026-12-28" and meta["all_passed"] is True

    # Case B: Fresh local run in logs (2026-12-30) beats older config (2026-12-28)
    logs_path.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2026-12-30", scenarios_total=12, feasible_or_optimal="12/12")),
        encoding="utf-8",
    )
    parsed2, source2, meta2 = _load_benchmark_summary(
        logs_path,
        fallback_path=cfg_path,
        prefer_primary_override=False,
    )
    assert source2 == "logs/benchmark_summary.json"
    assert parsed2 is not None and meta2 is not None and meta2["generated_at"] == "2026-12-30"

    # Frontend wiring checks
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")
    fdc_src = _read_frontend("components/FdcWorkbenchView.jsx")
    assert 'import { formatDefectPatternLabel } from "../utils/labels.js";' in yms_src
    assert 'if (activeContext?.syncSource === "jump_fdc") return;' in yms_src
    assert 'if (activeContext?.syncSource === "jump_yms") return;' in fdc_src
    assert "formatDefectPatternLabel(report.defect_pattern)" in yms_src
    assert "formatDefectPatternLabel(classifyData.top1_label)" in yms_src
    assert "formatDefectPatternLabel(cls)" in yms_src
    assert "formatDefectPatternLabel(patRaw)" in yms_src


# ---------------- Category 2: Boundary & Empty States — Fallback, Corrupt JSON, Tie-Breaker & Custom Override ----------------


def test_round58_boundary_benchmark_loader_edge_cases(tmp_path: Path) -> None:
    missing_logs = tmp_path / "missing_logs.json"
    missing_cfg = tmp_path / "missing_cfg.json"
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2026-12-28")),
        encoding="utf-8",
    )

    # 1. Both missing -> clean (None, None, None)
    assert _load_benchmark_summary(missing_logs, fallback_path=missing_cfg, prefer_primary_override=False) == (
        None,
        None,
        None,
    )

    # 2. Missing logs -> falls back to config
    _, src_fb, meta_fb = _load_benchmark_summary(missing_logs, fallback_path=cfg_path, prefer_primary_override=False)
    assert src_fb == "config/benchmark_summary.json"
    assert meta_fb is not None and meta_fb["all_passed"] is True

    # 3. Corrupt JSON in logs -> falls back to config without raising
    corrupt_logs = tmp_path / "corrupt_logs.json"
    corrupt_logs.write_text("{broken json", encoding="utf-8")
    _, src_corrupt, _ = _load_benchmark_summary(corrupt_logs, fallback_path=cfg_path, prefer_primary_override=False)
    assert src_corrupt == "config/benchmark_summary.json"

    # 4. Same date tie-breaker: config has eval_profile while logs lacks it -> prefers config
    same_date_logs = tmp_path / "same_date_logs.json"
    same_date_logs.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2026-12-28", eval_profile=None)),
        encoding="utf-8",
    )
    os.utime(same_date_logs, (1_700_000_000, 1_700_000_000))
    os.utime(cfg_path, (1_700_000_100, 1_700_000_100))
    _, src_tie, _ = _load_benchmark_summary(same_date_logs, fallback_path=cfg_path, prefer_primary_override=False)
    assert src_tie == "config/benchmark_summary.json"

    # 5. Explicit custom BENCHMARK_SUMMARY_PATH override always honors primary even if older date
    custom_path = tmp_path / "custom_override.json"
    custom_path.write_text(
        json.dumps(_sample_benchmark_payload(generated_at="2025-01-01")),
        encoding="utf-8",
    )
    _, src_custom, meta_custom = _load_benchmark_summary(custom_path, fallback_path=cfg_path)
    assert src_custom == "logs/benchmark_summary.json"
    assert meta_custom is not None and meta_custom["generated_at"] == "2025-01-01"


# ---------------- Category 3: Negative & Hygiene — Zero Raw Pattern Leaks, Full WM-811K Matrix & Docs Sync ----------------


def test_round58_negative_hygiene_zero_raw_yms_patterns_and_docs_sync() -> None:
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")

    # No raw unformatted defect pattern display leaks in YmsWorkbenchView
    assert "已锁定「${report.defect_pattern}」" not in yms_src
    assert "{report.defect_pattern}\n" not in yms_src
    assert "{classifyData.top1_label} (" not in yms_src
    assert "Top-1: {classifyData.top1_label}" not in yms_src
    # Escalation payload MUST keep raw report.defect_pattern untouched for backend matching
    assert "pattern: report?.defect_pattern || undefined" in yms_src

    # Verify all 9 WM-811K classes format cleanly with Chinese annotations via Node ESM
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    out = _run_node_esm(
        f"""
import {{ formatDefectPatternLabel }} from {json.dumps(lbl_url)};
const classes = ["Edge-Ring", "Edge-Loc", "Scratch", "Center", "Donut", "Loc", "Random", "Near-full", "none"];
const formatted = Object.fromEntries(classes.map((c) => [c, formatDefectPatternLabel(c)]));
console.log(JSON.stringify({{ formatted }}));
"""
    )
    formatted = out["formatted"]
    for cls_name, label in formatted.items():
        assert any("\u4e00" <= ch <= "\u9fff" for ch in label), f"{cls_name} missing Chinese label: {label}"
    assert formatted["Scratch"] == "Scratch (机械划伤)"
    assert formatted["Edge-Ring"] == "Edge-Ring (边缘环状)"

    # README.md and docs/eval_benchmark.md regression baseline stays synced >= 380
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc_text = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_readme = re.search(r"全部回归测试（(\d+)\s*项）", readme_text)
    m_eval = re.search(r"全量\s*\*\*`(\d+)\s+passed`", eval_doc_text)
    assert m_readme and int(m_readme.group(1)) >= 380
    assert m_eval and int(m_eval.group(1)) >= 380


# ---------------- Category 4: Frontend-Backend Contract — Protocol View Dataset & L3 12/12 Parity ----------------


def test_round58_contract_observability_benchmark_matches_protocol_view_l3_count(
    api_client: TestClient,
) -> None:
    proto_src = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert "12 合法三档负载" in proto_src

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()

    meta = obs.get("benchmark_meta") or {}
    summary = obs.get("benchmark_summary") or {}
    l3 = summary.get("l3_ortools_dispatch") or {}

    assert meta.get("all_passed") is True
    assert str(meta.get("generated_at") or "") >= "2026-12-28"
    assert l3.get("scenarios_total") == 12
    assert l3.get("feasible_or_optimal") == "12/12"

    r_sum = api_client.get("/api/evals/flywheel-summary")
    assert r_sum.status_code == 200
    sum_meta = (r_sum.json().get("benchmark_meta") or {})
    assert str(sum_meta.get("generated_at") or "") >= "2026-12-28"
    assert sum_meta.get("all_passed") is True


# ---------------- Category 5: Write -> Read-Back Closure — Live Approval + Fresh Benchmark Coexistence ----------------


def test_round58_write_readback_incident_approval_and_fresh_observability_closure(
    api_client: TestClient,
) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, inc = parse_sse_stream(r_stream.text)
    inc_id = inc["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "approved",
            "expected_version": inc["version"],
            "reviewer_note": "Round 58 写后读闭环验收",
        },
    )
    assert r_app.status_code == 200
    assert r_app.json()["case_memory_id"]

    obs = api_client.get("/api/observability").json()
    assert obs["total_incidents"] >= 1
    assert obs["memory_flywheel"]["verified_cases_count"] >= 1
    assert obs["benchmark_meta"]["all_passed"] is True
    assert obs["benchmark_summary"]["l3_ortools_dispatch"]["feasible_or_optimal"] == "12/12"
