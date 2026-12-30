"""Persistent 5-category regression tests for Round 63 (Perspective A + E + F):
1. Full-stack bilingual defect pattern localization across live conflict events,
   first-screen executive summaries, 3-step conflict pulse, and legacy persisted
   HITL verified cases (`app/arbitration/conflict_detector.py`,
   `frontend/src/utils/labels.js`, `ArbitrationSwimlane.jsx`,
   `UnifiedKnowledgeCenter.jsx`).
2. Stage 3 desktop hold-lot table horizontal fit (`DispatchGanttPanel.jsx`):
   - Compacts 5 column headers (`批次 / 产品`, `来源故障腔`, `等级`, `距今`, `下游 / 风险`),
     horizontal cell padding, and vertical downstream/risk stacking so the rightmost
     header never clips at 1440px desktop while keeping `whitespace-nowrap` lot IDs
     and 390px mobile horizontal scrolling intact.
3. Cross-specialist global context ribbon single Primary CTA discipline
   (`PipelineStatusBar.jsx` Row 2 for YMS / FDC):
   - Demotes `直达止损签批` and `送入总控仲裁排程` in the top context ribbon from
     competing solid fills (`bg-emerald-600`/`bg-indigo-600`) to crisp outlined
     secondary styles matching Stage 2's header bar, preserving single Primary CTA
     focus on both YMS and FDC workbenches.

Covers all 5 pre-release categories:
1. Happy Path: Backend conflict detector bilingual output (preserving raw `defect_hint`),
   frontend shared formatter wiring, compact Stage 3 hold table, and outlined ribbon CTAs.
2. Boundary & Empty States: Node ESM matrix for `formatArbitrationDisplayText` covering
   null/empty, legacy persisted summaries, composite patterns, internal enums, and strict
   idempotency (`f(f(x)) === f(x)`).
3. Negative & Hygiene: Non-mutation of `《OCAP-...》` SOP titles and ordinary English words
   (`Local`, `RandomForest`, `Centerline`), zero solid Primary CTA clutter on the Row 2
   context ribbon, and README / `docs/eval_benchmark.md` baseline sync (`>= 400`).
4. Frontend-Backend Contract: Live SSE streams for `SCEN-19` (`CONFLICT_C_COMPOSITE`) and
   `SCEN-15` (`CONFLICT_B_SUBTHRESHOLD`) produce bilingual conflict & arbitration prose and
   remain idempotent under Node ESM `formatArbitrationDisplayText`.
5. Write -> Read-Back Closure: Stream `SCEN-19` -> HITL approve -> read back both
   `GET /api/supervisor/knowledge/cases` and `GET /api/supervisor/incidents/{incident_id}`,
   verifying persisted case memory and conflict events stay bilingual end-to-end.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.arbitration.conflict_detector import (
    CONFLICT_B_SUBTHRESHOLD,
    CONFLICT_C_COMPOSITE,
    detect_cross_agent_conflict,
)
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"


def _read_frontend(rel: str) -> str:
    return (FRONTEND_SRC / rel).read_text(encoding="utf-8")


def _run_node_esm(script: str, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js runtime not available for ES module execution test")
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        input=json.dumps(payload or {}, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node ESM check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


# ---------------- Category 1: Happy Path — Conflict Bilingual Labels, Compact Hold Table & Outlined Ribbon ----------------


def test_round63_happy_path_conflict_detector_bilingual_and_frontend_wiring() -> None:
    # 1) Backend Conflict-C outputs bilingual summary & follow-up action
    res_c = detect_cross_agent_conflict(
        yms_artifact={
            "status": "anomaly",
            "defect_pattern": "Edge-Ring",
            "secondary_pattern": "Scratch",
            "is_composite": True,
            "suspects": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
        },
        fdc_artifacts={"ETCH-03:CH-B": {"status": "anomaly", "is_anomaly": True, "max_abs_z": 6.8}},
    )
    assert res_c["conflict_type"] == CONFLICT_C_COMPOSITE
    assert "Edge-Ring (边缘环状)" in res_c["summary"]
    assert "Edge-Ring (边缘环状)" in res_c["followup_actions"][0]
    assert "Scratch (机械划伤)" in res_c["followup_actions"][0]

    # 2) Backend Conflict-B outputs bilingual action while keeping machine-readable raw defect_hint
    res_b = detect_cross_agent_conflict(
        yms_artifact={
            "status": "anomaly",
            "defect_pattern": "Edge-Ring",
            "is_composite": False,
            "suspects": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
        },
        fdc_artifacts={"ETCH-03:CH-B": {"status": "normal", "is_anomaly": False, "max_abs_z": 4.1}},
    )
    assert res_b["conflict_type"] == CONFLICT_B_SUBTHRESHOLD
    assert "Edge-Ring (边缘环状)" in res_b["followup_actions"][0]
    assert res_b["fdc_followup_targets"][0]["defect_hint"] == "Edge-Ring"

    # 3) Frontend shared formatter wired into ArbitrationSwimlane & UnifiedKnowledgeCenter
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    assert "formatArbitrationDisplayText" in swimlane
    assert "return formatArbitrationDisplayText(text);" in swimlane
    assert "{sanitizeDisplayText(act)}" in swimlane

    knowledge = _read_frontend("components/UnifiedKnowledgeCenter.jsx")
    assert "formatArbitrationDisplayText" in knowledge
    assert "{formatArbitrationDisplayText(c.executive_summary)}" in knowledge

    # 4) Stage 3 compact hold-lot table headers & vertical risk stacking (preserving nowrap contract)
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    assert ">批次 / 产品</th>" in gantt
    assert ">距今</th>" in gantt
    assert ">下游 / 风险</th>" in gantt
    assert 'className="flex flex-col items-start gap-0.5"' in gantt

    # 5) Row 2 specialist context ribbon uses outlined secondary buttons matching Stage 2 header
    bar = _read_frontend("components/PipelineStatusBar.jsx")
    assert "border border-emerald-400 dark:border-emerald-500/50 bg-emerald-50" in bar
    assert "dark:hover:bg-emerald-500/25 text-emerald-800 dark:text-emerald-200" in bar
    assert "border border-indigo-400 dark:border-indigo-500/50 bg-indigo-50" in bar
    assert "dark:hover:bg-indigo-500/25 text-indigo-800 dark:text-indigo-200" in bar


# ---------------- Category 2: Boundary & Empty States — Node ESM Idempotency Matrix ----------------


def test_round63_boundary_format_arbitration_display_text_idempotency_matrix() -> None:
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatArbitrationDisplayText }} from {json.dumps(lbl_url)};
const cases = JSON.parse(fs.readFileSync(0, "utf-8"));
const out = Object.fromEntries(
  Object.entries(cases).map(([k, v]) => {{
    const once = formatArbitrationDisplayText(v);
    const twice = formatArbitrationDisplayText(once);
    return [k, {{ once, twice, idempotent: once === twice }}];
  }})
);
console.log(JSON.stringify(out));
"""
    payload = {
        "null_val": None,
        "empty_str": "",
        "legacy_summary": (
            "批次 LOT-202612-05（图案：Edge-Ring）跨 Agent 物理加权仲裁完成（C_joint=0.97）："
            "匹配规程《OCAP-ARB-26 复合缺陷跨工序叠加冲突 (Conflict-C: Edge-Ring + Scratch 并发)》待 HITL 签批。"
        ),
        "already_bilingual": (
            "批次 LOT-202612-05（图案：Edge-Ring (边缘环状)）跨 Agent 物理加权仲裁完成。"
        ),
        "composite_plus": "批次 LOT-202612-01（缺陷特征：Edge-Ring+Scratch）触发联合围堵。",
        "legacy_conflict_summary": (
            "检测到复合双源叠加冲突：晶圆呈现叠加图案 Edge-Ring，单一刻蚀工序无法解释机械/跨工序次生缺陷分量。"
        ),
        "legacy_conflict_action": (
            "追问 YMS 拆分复合缺陷（Edge-Ring / Scratch）的等离子体分量与机械/跨工序第二根因"
        ),
        "legacy_subthreshold_action": (
            "携带晶圆缺陷模式（Donut）追问 FDC，对 ETCH-02:CH-A 启用无状态降阈（z_threshold_override=3.5）"
        ),
        "legacy_enum_and_pattern": (
            "CONFLICT_C_COMPOSITE 状态下批次（图案：Near-full）进入 awaiting_hitl 节点。"
        ),
    }
    res = _run_node_esm(script, payload)
    for k, item in res.items():
        assert item["idempotent"] is True, f"formatArbitrationDisplayText not idempotent on {k}: {item}"

    assert res["null_val"]["once"] == ""
    assert res["empty_str"]["once"] == ""
    assert "（图案：Edge-Ring (边缘环状)）" in res["legacy_summary"]["once"]
    # SOP title inside 《...》 must remain intact and un-corrupted
    assert "(Conflict-C: Edge-Ring + Scratch 并发)" in res["legacy_summary"]["once"]
    assert res["already_bilingual"]["once"] == payload["already_bilingual"]
    assert "（缺陷特征：Edge-Ring + Scratch (复合双源)）" in res["composite_plus"]["once"]
    assert "叠加图案 Edge-Ring (边缘环状)，" in res["legacy_conflict_summary"]["once"]
    assert "复合缺陷（Edge-Ring (边缘环状) / Scratch (机械划伤)）" in res["legacy_conflict_action"]["once"]
    assert "缺陷模式（Donut (环形圆斑)）" in res["legacy_subthreshold_action"]["once"]
    assert "CONFLICT_C_COMPOSITE" not in res["legacy_enum_and_pattern"]["once"]
    assert "awaiting_hitl" not in res["legacy_enum_and_pattern"]["once"]
    assert "Near-full (整片失效)" in res["legacy_enum_and_pattern"]["once"]


# ---------------- Category 3: Negative & Hygiene — Non-Mutation, No Ribbon Solid CTA & Docs Sync ----------------


def test_round63_negative_hygiene_no_false_positive_prose_no_ribbon_solid_cta_and_docs_sync() -> None:
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatArbitrationDisplayText }} from {json.dumps(lbl_url)};
const input = JSON.parse(fs.readFileSync(0, "utf-8"));
console.log(JSON.stringify({{ out: formatArbitrationDisplayText(input.text) }}));
"""
    prose = (
        "检查 Local 传感器、RandomForest 基线、Centerline 偏移与《OCAP-ARB-26 (Conflict-C: Edge-Ring + Scratch 并发)》，"
        "证据链 YMS:STAT-01, FDC:SENS-01。"
    )
    res = _run_node_esm(script, {"text": prose})
    assert res["out"] == prose

    bar = _read_frontend("components/PipelineStatusBar.jsx")
    ribbon_match = re.search(
        r"\{/\* Row 2 \(YMS / FDC Specialist Tabs\): Seamless Return Context Ribbon \*/\}(.*)</header>",
        bar,
        flags=re.S,
    )
    assert ribbon_match is not None
    ribbon_block = ribbon_match.group(1)
    assert "bg-emerald-600" not in ribbon_block
    # Only the static badge "全局上下文联动" uses bg-indigo-600; action buttons must NOT be solid bg-indigo-600
    action_btn_classes = re.findall(r"<button\b[\s\S]*?className=\"([^\"]+)\"", ribbon_block)
    assert len(action_btn_classes) >= 3
    for cls in action_btn_classes:
        assert "bg-emerald-600" not in cls
        assert "bg-indigo-600" not in cls

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc_text = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_readme = re.search(r"全部回归测试（(\d+)\s*项）", readme_text)
    m_eval = re.search(r"全量\s*\*\*`(\d+)\s+passed`", eval_doc_text)
    assert m_readme and m_eval
    assert int(m_readme.group(1)) >= 400
    assert int(m_eval.group(1)) >= 400
    assert int(m_readme.group(1)) == int(m_eval.group(1))


# ---------------- Category 4: Frontend-Backend Contract — Live SSE Conflict & Summary Bilingual Alignment ----------------


def test_round63_contract_live_sse_conflict_and_summary_bilingual(api_client: TestClient) -> None:
    collected: Dict[str, str] = {}
    for sid in ("SCEN-19", "SCEN-15"):
        r = api_client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": sid, "transport_mode": "snapshot"},
        )
        assert r.status_code == 200
        events, done = parse_sse_stream(r.text)
        conflict_evts = [e for e in events if e.get("event") == "conflict_detected"]
        assert conflict_evts, f"{sid} should emit conflict_detected"
        c_evt = conflict_evts[0]
        collected[f"{sid}_conflict_summary"] = str(c_evt.get("summary") or "")
        collected[f"{sid}_conflict_action0"] = str((c_evt.get("followup_actions") or [""])[0])
        collected[f"{sid}_exec_summary"] = str((done.get("arbitration") or {}).get("executive_summary") or "")

    assert "Edge-Ring (边缘环状)" in collected["SCEN-19_conflict_summary"]
    assert "Edge-Ring (边缘环状)" in collected["SCEN-19_conflict_action0"]
    assert "Scratch (机械划伤)" in collected["SCEN-19_conflict_action0"]
    assert "Edge-Ring (边缘环状)" in collected["SCEN-19_exec_summary"]
    assert "Edge-Ring (边缘环状)" in collected["SCEN-15_conflict_action0"]
    assert "Edge-Ring (边缘环状)" in collected["SCEN-15_exec_summary"]

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatArbitrationDisplayText }} from {json.dumps(lbl_url)};
const texts = JSON.parse(fs.readFileSync(0, "utf-8"));
const out = Object.fromEntries(
  Object.entries(texts).map(([k, v]) => [k, formatArbitrationDisplayText(v)])
);
console.log(JSON.stringify(out));
"""
    formatted = _run_node_esm(script, collected)
    for k, raw_val in collected.items():
        assert formatted[k] == raw_val, f"Frontend formatter mutated already-bilingual backend text for {k}"


# ---------------- Category 5: Write -> Read-Back Closure — Persisted Verified Case & Incident Conflict ----------------


def test_round63_write_readback_verified_case_and_conflict_bilingual_closure(api_client: TestClient) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done = parse_sse_stream(r_stream.text)
    inc_id = done["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "approved",
            "expected_version": done["version"],
            "reviewer_note": "Round 63 双语冲突脉络与知识中心闭环验收",
        },
    )
    assert r_app.status_code == 200
    case_id = r_app.json()["case_memory_id"]
    assert case_id

    # Read back verified cases from Knowledge Center endpoint
    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    verified = r_cases.json().get("verified_cases") or []
    matched_case = next((c for c in verified if c.get("case_memory_id") == case_id), None)
    assert matched_case is not None
    assert "Edge-Ring (边缘环状)" in str(matched_case.get("executive_summary") or "")

    # Read back persisted incident detail and verify stored conflict event stays bilingual
    r_inc = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_inc.status_code == 200
    inc_detail = r_inc.json()
    conflict_evts = [e for e in (inc_detail.get("swimlane_events") or []) if e.get("event") == "conflict_detected"]
    assert conflict_evts
    assert "Edge-Ring (边缘环状)" in str(conflict_evts[0].get("summary") or "")
    assert "Scratch (机械划伤)" in str((conflict_evts[0].get("followup_actions") or [""])[0])
