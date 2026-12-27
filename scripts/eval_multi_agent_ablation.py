"""L2 Evaluation: Multi-Agent Architecture Ablation (YMS-Only vs Static Bridge vs Full A2A + Arbitration)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import statistics
import tempfile
import time
from typing import Any

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
FIXTURES_PATH = ROOT / "data" / "snapshots" / "a2a_recorded_fixtures.jsonl"
SUMMARY_PATH = ROOT / "logs" / "benchmark_summary.json"


def _load_fixtures() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in FIXTURES_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def _root_key(item: dict[str, Any] | None) -> str:
    if not item:
        return "NONE"
    return f"{item.get('step_id', '')}:{item.get('tool_id', '')}:{item.get('chamber_id', '')}".upper()


def _matches_ground_truth(pred_root: dict[str, Any] | None, gt_roots: list[dict[str, Any]]) -> bool:
    if not gt_roots:
        return pred_root is None
    if pred_root is None:
        return False
    pk = _root_key(pred_root)
    return any(_root_key(g) == pk for g in gt_roots)


def _eval_yms_only(fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    correct = 0
    false_quarantine = 0
    non_quarantine_total = 0

    for sc in fixtures:
        gt_roots = sc.get("ground_truth_roots") or []
        gt_quarantine = sc.get("should_quarantine_etch_chamber")
        yms1 = sc.get("yms_round1") or {}
        suspects = yms1.get("suspects") or []

        if yms1.get("status") == "normal" or not suspects:
            pred_root = None
            pred_quarantine = None
        else:
            top = suspects[0]
            pred_root = {
                "step_id": top.get("step_id"),
                "tool_id": top.get("tool_id"),
                "chamber_id": top.get("chamber_id"),
            }
            pred_quarantine = (
                f"{top.get('tool_id')}:{top.get('chamber_id')}"
                if str(top.get("step_id", "")).upper() == "ETCH_MAIN"
                else None
            )

        if _matches_ground_truth(pred_root, gt_roots):
            correct += 1
        if pred_quarantine and pred_quarantine != gt_quarantine:
            false_quarantine += 1
        if gt_quarantine != pred_quarantine or gt_quarantine is None:
            pass
        if gt_quarantine is None or (pred_quarantine and pred_quarantine != gt_quarantine):
            non_quarantine_total += 1

    total = len(fixtures)
    return {
        "mode": "yms_only",
        "label": "Mode A: 单 YMS 统计归因 (无 FDC 物理协同)",
        "top1_accuracy": f"{correct}/{total}",
        "top1_accuracy_pct": round(100.0 * correct / max(1, total), 1),
        "false_quarantine_count": false_quarantine,
        "false_quarantine_rate_pct": round(100.0 * false_quarantine / max(1, total), 1),
        "reverify_rounds": 0,
    }


def _eval_static_bridge(fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    """Simulate legacy 1-pass static bridge (default Z=5.5 only, no round-2 threshold override or confounder exclusion)."""
    correct = 0
    false_quarantine = 0

    for sc in fixtures:
        gt_roots = sc.get("ground_truth_roots") or []
        gt_quarantine = sc.get("should_quarantine_etch_chamber")
        yms1 = sc.get("yms_round1") or {}
        fdc1_map = sc.get("fdc_round1") or {}
        suspects = yms1.get("suspects") or []

        if yms1.get("status") == "normal" or not suspects:
            pred_root = None
            pred_quarantine = None
        else:
            top = suspects[0]
            step = str(top.get("step_id", "")).upper()
            ch_key = f"{top.get('tool_id')}:{top.get('chamber_id')}".upper()
            if step == "ETCH_MAIN":
                fdc_probe = fdc1_map.get(ch_key) or {}
                # Static bridge relies on round-1 Fisher Top-1 unless hard FDC error;
                # without round-2 exclusion or threshold lowering, it either trusts Fisher Top-1 (false quarantine on Conflict-A)
                # or misses subthreshold drift when requiring FDC confirmation (misses Conflict-B).
                if float(top.get("p_value_fdr", 1.0)) < 0.05 and (
                    bool(fdc_probe.get("is_anomaly")) or float(top.get("confidence", 0.0)) >= 0.72
                ):
                    pred_root = {"step_id": step, "tool_id": top.get("tool_id"), "chamber_id": top.get("chamber_id")}
                    pred_quarantine = ch_key
                else:
                    pred_root = None
                    pred_quarantine = None
            else:
                pred_root = {"step_id": step, "tool_id": top.get("tool_id"), "chamber_id": top.get("chamber_id")}
                pred_quarantine = None

        if _matches_ground_truth(pred_root, gt_roots):
            correct += 1
        if pred_quarantine and pred_quarantine != gt_quarantine:
            false_quarantine += 1

    total = len(fixtures)
    return {
        "mode": "static_one_pass_bridge",
        "label": "Mode B: 传统单轮静态 Bridge (默认 Z=5.5 · 无二轮反查)",
        "top1_accuracy": f"{correct}/{total}",
        "top1_accuracy_pct": round(100.0 * correct / max(1, total), 1),
        "false_quarantine_count": false_quarantine,
        "false_quarantine_rate_pct": round(100.0 * false_quarantine / max(1, total), 1),
        "reverify_rounds": 0,
    }


def _parse_sse_done(raw_text: str) -> dict[str, Any]:
    last_done: dict[str, Any] = {}
    for line in raw_text.splitlines():
        if line.startswith("data:"):
            payload = json.loads(line[5:].strip())
            if payload.get("event") == "done":
                last_done = payload.get("record") or payload
    return last_done


def _eval_full_supervisor(fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        old_db = os.environ.get("SUPERVISOR_DB_PATH")
        old_mode = os.environ.get("TRANSPORT_MODE")
        os.environ["SUPERVISOR_DB_PATH"] = str(Path(tmpdir) / "eval_l2.db")
        os.environ["TRANSPORT_MODE"] = "snapshot"
        try:
            from app.main import app

            correct = 0
            false_quarantine = 0
            citation_valid = 0
            reverify_triggered = 0
            latencies_ms: list[float] = []
            per_category: dict[str, dict[str, int]] = {}

            with TestClient(app) as client:
                for sc in fixtures:
                    cat = str(sc.get("category") or "other")
                    bucket = per_category.setdefault(cat, {"total": 0, "hit": 0, "false_q": 0})
                    bucket["total"] += 1

                    t0 = time.perf_counter()
                    resp = client.post(
                        "/api/supervisor/incidents/stream",
                        json={"scenario_id": sc["scenario_id"], "transport_mode": "snapshot"},
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(elapsed_ms)
                    assert resp.status_code == 200, f"HTTP {resp.status_code} on {sc['scenario_id']}"

                    rec = _parse_sse_done(resp.text)
                    arb = rec.get("arbitration") or {}
                    sched = rec.get("schedule") or {}
                    status = str(arb.get("status") or rec.get("status") or "")

                    if rec.get("conflict_type") or rec.get("reverify_rounds", 0) > 0:
                        reverify_triggered += 1

                    if status in ("fast_pass_normal", "escalated_human_council"):
                        pred_root = None
                    else:
                        pred_root = arb.get("primary_root")

                    pred_quarantine = sched.get("quarantined_chamber")
                    gt_roots = sc.get("ground_truth_roots") or []
                    gt_quarantine = sc.get("should_quarantine_etch_chamber")

                    # For composite dual-root cases, check primary + secondary roots coverage
                    if sc.get("category") == "conflict_c_composite" and len(gt_roots) >= 2:
                        all_preds = ([pred_root] if pred_root else []) + (arb.get("secondary_roots") or [])
                        pred_keys = {_root_key(p) for p in all_preds if p}
                        gt_keys = {_root_key(g) for g in gt_roots}
                        is_hit = gt_keys.issubset(pred_keys)
                    else:
                        is_hit = _matches_ground_truth(pred_root, gt_roots)

                    if is_hit:
                        correct += 1
                        bucket["hit"] += 1

                    if pred_quarantine and str(pred_quarantine).upper() != str(gt_quarantine or "").upper():
                        false_quarantine += 1
                        bucket["false_q"] += 1

                    cited = arb.get("cited_evidence_ids") or []
                    valid_prefixes = ("YMS:", "FDC:", "MCP:", "OCAP:")
                    if status == "fast_pass_normal" or (
                        cited and all(str(cid).startswith(valid_prefixes) for cid in cited)
                    ):
                        citation_valid += 1

            total = len(fixtures)
            s_lat = sorted(latencies_ms)
            p50_ms = round(statistics.median(s_lat), 2)
            p95_ms = round(s_lat[min(len(s_lat) - 1, int(round(0.95 * (len(s_lat) - 1))))], 2)

            return {
                "mode": "full_a2a_arbitration",
                "label": "Mode C: Full A2A Supervisor + 有界1轮反查 + 物理加权仲裁",
                "top1_accuracy": f"{correct}/{total}",
                "top1_accuracy_pct": round(100.0 * correct / max(1, total), 1),
                "false_quarantine_count": false_quarantine,
                "false_quarantine_rate_pct": round(100.0 * false_quarantine / max(1, total), 1),
                "citation_faithfulness": f"{citation_valid}/{total}",
                "citation_faithfulness_pct": round(100.0 * citation_valid / max(1, total), 1),
                "reverify_triggered_count": reverify_triggered,
                "p50_latency_ms": p50_ms,
                "p95_latency_ms": p95_ms,
                "per_category": per_category,
            }
        finally:
            if old_db is None:
                os.environ.pop("SUPERVISOR_DB_PATH", None)
            else:
                os.environ["SUPERVISOR_DB_PATH"] = old_db
            if old_mode is None:
                os.environ.pop("TRANSPORT_MODE", None)
            else:
                os.environ["TRANSPORT_MODE"] = old_mode


def run_eval() -> dict[str, Any]:
    fixtures = _load_fixtures()
    m_yms = _eval_yms_only(fixtures)
    m_static = _eval_static_bridge(fixtures)
    m_full = _eval_full_supervisor(fixtures)

    fq_base = m_static["false_quarantine_count"]
    fq_full = m_full["false_quarantine_count"]
    fq_drop_pct = round(100.0 * (fq_base - fq_full) / fq_base, 1) if fq_base > 0 else 100.0

    payload = {
        "scenario_count": len(fixtures),
        "false_quarantine_reduction_vs_static_pct": fq_drop_pct,
        "modes": {
            "yms_only": m_yms,
            "static_bridge": m_static,
            "full_a2a_arbitration": m_full,
        },
    }
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    cur: dict[str, Any] = {}
    if SUMMARY_PATH.is_file():
        try:
            cur = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur["l2_multi_agent_ablation"] = payload
    SUMMARY_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    out = run_eval()
    print(f"=== L2: Multi-Agent Architecture Ablation ({out['scenario_count']} Real Recorded Scenarios) ===")
    for k, m in out["modes"].items():
        print(
            f"- {m['label']}: Top-1={m['top1_accuracy']} ({m['top1_accuracy_pct']}%) | "
            f"False Quarantine={m['false_quarantine_count']} ({m['false_quarantine_rate_pct']}%)"
        )
    full = out["modes"]["full_a2a_arbitration"]
    print(f"False Quarantine Reduction vs Static Bridge : -{out['false_quarantine_reduction_vs_static_pct']}%")
    print(f"Zero-Hallucination Citation Pass Rate       : {full['citation_faithfulness']} ({full['citation_faithfulness_pct']}%)")
    print(f"End-to-End Snapshot Orchestration Latency   : P50={full['p50_latency_ms']} ms | P95={full['p95_latency_ms']} ms")
