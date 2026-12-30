"""Persistent 5-category regression tests for Round 57:
1. PipelineStatusBar auto-centers the active nav tab and active causal rail stage
   (welcome / verdict / action / ledger) inside horizontal overflow containers on
   390px/narrow mobile viewports via pure `utils/railFocus.js` (strict desktop no-op,
   zero vertical scroll jank).
2. UnifiedKnowledgeCenter formats all 3 defect pattern display slots (Supervisor HITL
   verified cases, YMS governance cases, and YMS recent analyses) through shared
   `formatDefectPatternLabel` with safe Chinese status fallback, and `labels.js`
   supports case-insensitive & arbitrary `+`-joined composite patterns.
3. App.jsx::handleApproveDecision completes optimistic state sync by updating row
   `status` alongside `hitl_status` and incrementing `approved_hold_lots`,
   `approved_hold_wafers`, `verified_cases_count`, and `pitfall_cases_count` in
   `ledgerSummary` before `fetchTelemetryAndLists()` reconciles with SQLite.

Covers all 5 pre-release categories:
1. Happy Path: Wiring checks across PipelineStatusBar, UnifiedKnowledgeCenter, and App.jsx.
2. Boundary & Empty State: Node ESM execution of `railFocus.js` (desktop no-op, mobile
   Stage 1/3/4 scroll clamping, null DOM safety) and `formatDefectPatternLabel` (empty,
   case-insensitive, exact composite, arbitrary `+` composite).
3. Negative & Hygiene: Zero raw `{c.defect_pattern}` / `{a.final_pattern}` / `|| a.status`
   leaks in UnifiedKnowledgeCenter, zero vertical `scrollTop`/`scrollIntoView` side effects
   in `railFocus.js`, and synced README/eval_benchmark baseline >= 375.
4. Frontend-Backend Contract: Live `SCEN-19` approval -> `GET /api/supervisor/knowledge/cases`
   feeds `defect_pattern` into `formatDefectPatternLabel` (Node ESM) returning Chinese-annotated label.
5. Write -> Read-Back Closure: End-to-end `SCEN-19` stream -> approve -> read back
   `/api/supervisor/incidents?summary=true`, confirming persisted `status`, `hitl_status`,
   `approved_hold_lots`, `approved_hold_wafers`, and `verified_cases_count` deltas match
   the optimistic sync contract in `App.jsx`.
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


# ---------------- Category 1: Happy Path — Mobile Rail Focus, KB Labels & Optimistic Sync ----------------


def test_round57_happy_path_mobile_rail_focus_kb_labels_and_optimistic_sync() -> None:
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    assert 'import { centerChildInHorizontalRail } from "../utils/railFocus.js";' in top_rail
    assert "navRailRef" in top_rail and "navButtonRefs" in top_rail
    assert "causalRailRef" in top_rail and "stageButtonRefs" in top_rail
    assert "centerChildInHorizontalRail(navRailRef.current, navButtonRefs.current[activeTab])" in top_rail
    assert "centerChildInHorizontalRail(causalRailRef.current, stageButtonRefs.current[activeStage])" in top_rail
    assert "stageButtonRefs.current.ledger = el;" in top_rail
    assert 'window.addEventListener("resize", syncHorizontalRails)' in top_rail

    kb = _read_frontend("components/UnifiedKnowledgeCenter.jsx")
    assert "formatDefectPatternLabel" in kb
    assert "{c.scenario_id} · {formatDefectPatternLabel(c.defect_pattern)}" in kb
    assert "{formatDefectPatternLabel(c.defect_pattern)} · {c.root_tool || \"未知机台\"}" in kb
    assert "{a.wafer_id} · {formatDefectPatternLabel(a.final_pattern)}" in kb

    app_jsx = _read_frontend("App.jsx")
    assert "holdLotsIncrement" in app_jsx
    assert "holdWafersIncrement" in app_jsx
    assert "status: nextStatus," in app_jsx
    assert "approved_hold_lots:" in app_jsx
    assert "approved_hold_wafers:" in app_jsx
    assert "verified_cases_count:" in app_jsx
    assert "pitfall_cases_count:" in app_jsx


# ---------------- Category 2: Boundary & Empty State — Node ESM Rail Math & Composite Labels ----------------


def test_round57_boundary_rail_focus_math_and_composite_defect_labels_via_node_esm() -> None:
    rail_url = (FRONTEND_SRC / "utils" / "railFocus.js").resolve().as_uri()
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import {{ computeCenteredHorizontalScrollLeft, centerChildInHorizontalRail }} from {json.dumps(rail_url)};
import {{ formatDefectPatternLabel }} from {json.dumps(lbl_url)};

// Desktop no-op (no horizontal overflow)
const desktopNoOp = computeCenteredHorizontalScrollLeft({{
  scrollLeft: 0, clientWidth: 1200, scrollWidth: 1200, containerLeft: 16, itemLeft: 620, itemWidth: 280,
}});

// Mobile 390px: rail viewport 366px, total 700px; Stage 3 starts at x=350 (width 170)
const mobileStage3 = computeCenteredHorizontalScrollLeft({{
  scrollLeft: 0, clientWidth: 366, scrollWidth: 700, containerLeft: 12, itemLeft: 350, itemWidth: 170,
}});

// Mobile 390px: Stage 4 ledger at far right clamps to maxScroll (700 - 366 = 334)
const mobileStage4 = computeCenteredHorizontalScrollLeft({{
  scrollLeft: 0, clientWidth: 366, scrollWidth: 700, containerLeft: 12, itemLeft: 525, itemWidth: 185,
}});

// Mobile 390px: Stage 1 at left clamps to 0
const mobileStage1 = computeCenteredHorizontalScrollLeft({{
  scrollLeft: 250, clientWidth: 366, scrollWidth: 700, containerLeft: 12, itemLeft: -238, itemWidth: 165,
}});

// DOM helper updates scrollLeft without touching scrollTop
const mockContainer = {{
  scrollLeft: 0,
  scrollTop: 42,
  clientWidth: 366,
  scrollWidth: 700,
  getBoundingClientRect: () => ({{ left: 12 }}),
}};
const mockChild = {{
  getBoundingClientRect: () => ({{ left: 350, width: 170 }}),
}};
const domMoved = centerChildInHorizontalRail(mockContainer, mockChild);
const nullSafe = centerChildInHorizontalRail(null, null);

console.log(JSON.stringify({{
  desktopNoOp,
  mobileStage3,
  mobileStage4,
  mobileStage1,
  domMoved,
  domScrollLeft: mockContainer.scrollLeft,
  domScrollTop: mockContainer.scrollTop,
  nullSafe,
  lblEmpty: formatDefectPatternLabel(""),
  lblNull: formatDefectPatternLabel(null),
  lblNoneUpper: formatDefectPatternLabel("None"),
  lblCaseInsensitive: formatDefectPatternLabel("edge-ring"),
  lblExactComposite: formatDefectPatternLabel("Edge-Ring+Scratch"),
  lblSpacedComposite: formatDefectPatternLabel("Edge-Ring + Scratch"),
  lblReversedComposite: formatDefectPatternLabel("Scratch + Edge-Ring"),
  lblOtherComposite: formatDefectPatternLabel("Center+Donut"),
}}));
"""
    res = _run_node_esm(script)
    assert res["desktopNoOp"] is None
    assert res["mobileStage3"] == 240
    assert res["mobileStage4"] == 334
    assert res["mobileStage1"] == 0
    assert res["domMoved"] is True
    assert res["domScrollLeft"] == 240
    assert res["domScrollTop"] == 42
    assert res["nullSafe"] is False

    assert res["lblEmpty"] == "正常无缺陷"
    assert res["lblNull"] == "正常无缺陷"
    assert res["lblNoneUpper"] == "正常无缺陷"
    assert res["lblCaseInsensitive"] == "Edge-Ring (边缘环状)"
    assert res["lblExactComposite"] == "Edge-Ring + Scratch (复合双源)"
    assert res["lblSpacedComposite"] == "Edge-Ring + Scratch (复合双源)"
    assert res["lblReversedComposite"] == "Scratch (机械划伤) + Edge-Ring (边缘环状)"
    assert res["lblOtherComposite"] == "Center (中心圆斑) + Donut (环形圆斑)"


# ---------------- Category 3: Negative & Hygiene — Zero Raw Pattern/Status Leaks & Synced Docs ----------------


def test_round57_negative_no_raw_kb_patterns_no_vertical_scroll_jank_and_synced_docs() -> None:
    kb = _read_frontend("components/UnifiedKnowledgeCenter.jsx")
    assert "{c.scenario_id} · {c.defect_pattern}" not in kb
    assert "{c.defect_pattern} · {c.root_tool" not in kb
    assert "{a.wafer_id} · {a.final_pattern}" not in kb
    assert "YMS_STATUS_ZH[a.status] || a.status" not in kb

    rail_js = _read_frontend("utils/railFocus.js")
    assert "scrollIntoView" not in rail_js
    assert "scrollTop" not in rail_js

    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm and m_ev
    assert int(m_rm.group(1)) >= 375 and int(m_ev.group(1)) >= 375
    assert int(m_rm.group(1)) == int(m_ev.group(1))


# ---------------- Category 4: Frontend-Backend Contract — Verified Case Pattern Localization ----------------


def test_round57_contract_verified_case_defect_pattern_formats_to_chinese(api_client: TestClient) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done = parse_sse_stream(r_stream.text)
    inc_id = done["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 57 contract check"},
    )
    assert r_app.status_code == 200

    cases_body = api_client.get("/api/supervisor/knowledge/cases").json()
    verified = cases_body.get("verified_cases") or []
    assert len(verified) >= 1
    newest = verified[0]
    assert newest.get("defect_pattern")

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatDefectPatternLabel }} from {json.dumps(lbl_url)};
const {{ pattern }} = JSON.parse(fs.readFileSync(0, "utf-8"));
console.log(JSON.stringify({{ formatted: formatDefectPatternLabel(pattern) }}));
"""
    res = _run_node_esm(script, {"pattern": newest["defect_pattern"]})
    assert "边缘环状" in res["formatted"] or "复合双源" in res["formatted"] or "正常无缺陷" in res["formatted"]


# ---------------- Category 5: Write -> Read-Back Closure — Optimistic Ledger Delta Parity ----------------


def test_round57_write_readback_approval_status_and_hold_lots_delta_parity(api_client: TestClient) -> None:
    before_resp = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()
    before_ledger = before_resp["ledger_summary"]

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done = parse_sse_stream(r_stream.text)
    inc_id = done["incident_id"]

    rec = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    blast = rec.get("blast_radius") or {}
    expected_hold_lots = int(blast.get("affected_lot_count") or len(blast.get("hold_lots") or []))
    expected_hold_wafers = int(blast.get("affected_wafer_count") or expected_hold_lots * 25)
    assert expected_hold_lots > 0 and expected_hold_wafers > 0

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 57 parity check"},
    )
    assert r_app.status_code == 200
    app_body = r_app.json()
    assert app_body.get("case_memory_id")

    after_resp = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()
    after_ledger = after_resp["ledger_summary"]
    rows = after_resp.get("incidents") or []
    matched = [r for r in rows if (r.get("incident_id") or r.get("id")) == inc_id]
    assert len(matched) == 1
    assert matched[0]["status"] == "approved"
    assert matched[0]["hitl_status"] == "approved"

    assert after_ledger["approved_count"] == before_ledger["approved_count"] + 1
    assert after_ledger["approved_hold_lots"] == before_ledger["approved_hold_lots"] + expected_hold_lots
    assert after_ledger["approved_hold_wafers"] == before_ledger["approved_hold_wafers"] + expected_hold_wafers
    assert after_ledger["verified_cases_count"] == before_ledger["verified_cases_count"] + 1
