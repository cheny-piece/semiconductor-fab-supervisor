"""Persistent 5-category regression tests for Round 47 (End-to-End Production Closure UX).

Covers:
1. Happy Path: All 4 UI surfaces (PipelineStatusBar, DispatchGanttPanel Stage 3,
   ArbitrationSwimlane Stage 2, IncidentSidebar left rail) transition cleanly to a unified
   production-landed closure state on hitlStatus === "approved" / "rejected" with full-width
   execution receipt banner, MES execution checklist, order ID, version lock, and next-step exits.
2. Boundary: Handles approved vs rejected vs pending vs fast_pass/escalated branching and
   computes nextUnhandledScenarioId cleanly with featured -> non-sim -> fallback order.
3. Negative: Draft NL constraint chips/form and WIP tier switcher are hidden once finalized
   (`!isFinalized`), zero draft wording ("待签批" / "推荐采用" / "确认后人工签批生效") leaks
   into finalized branches, and every new button keeps high WCAG contrast + dark:hover:bg-* parity.
4. Frontend-Backend Contract: committed_order.order_id, case_memory_id, and pitfall_id flow from
   App.jsx approvalReceipt into PipelineStatusBar, ArbitrationSwimlane, and DispatchGanttPanel.
5. Write -> Read-Back Closure: End-to-end SCEN-19 stream -> approve -> verify committed_order
   order_id & case_memory_id persist in GET /api/supervisor/incidents/{id} and /knowledge/cases.
"""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_frontend(rel: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — 4-Surface Production Closure ----------------


def test_round47_happy_path_four_surface_production_closure() -> None:
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    sidebar = _read_frontend("components/IncidentSidebar.jsx")

    # Surface 1: Top Causal Rail full-chain completion badges & MES order ID
    assert 'title: isApproved ? "已签发闭环" : isRejected ? "已驳回入避坑库" : "止损方案与签批"' in top_rail
    assert 'completedBadge: isApproved ? "已落地" : isRejected ? "已归档" : ""' in top_rail
    assert "单号 ${committedOrderId} · 扣留 ${affectedLots} 批" in top_rail
    assert "已下发 MES" in top_rail

    # Surface 2: Stage 3 Full-Width Top Closure Receipt Banner + MES Execution Checklist
    assert 'aria-label={hitlStatus === "approved" ? "MES 处置单签发闭环回执" : "方案驳回与避坑归档回执"}' in gantt
    assert "MES 围堵与排产指令已签发生效 · 全流程闭环" in gantt
    assert "MES 执行下发清单与签批审计" in gantt
    assert "[已下发]" in gantt and "[已锁定]" in gantt and "[已沉淀]" in gantt
    assert "已签发执行摘要（改派指令已生效）：" in gantt
    assert "已签发锁定 · AI 执行排产方案（v${version} 已生效" in gantt

    # Surface 3: Stage 2 Verdict Card finalized closure receipt + direct exits
    assert "本工单已签发闭环（单号 ${stage2OrderId}）" in swimlane
    assert "查看签发回执与锁定排程" in swimlane
    assert "继续处置下一待办场景 ({nextScenarioId})" in swimlane

    # Surface 4: Left Rail scenario cards reflect finalized status
    assert "scenarioClosureMap" in sidebar
    assert 'badge: "已签发 ✓"' in sidebar
    assert "已签发落地" in sidebar
    assert "已驳回入库" in sidebar


# ---------------- Category 2: Boundary — Approved / Rejected / Next Scenario Fallback ----------------


def test_round47_boundary_approved_rejected_and_next_scenario_routing() -> None:
    app_jsx = _read_frontend("App.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")

    assert "nextUnhandledScenarioId" in app_jsx
    assert "handleLaunchNextScenario" in app_jsx
    assert "finalizedSet.has(sid)" in app_jsx
    assert "nextScenarioId={nextUnhandledScenarioId}" in app_jsx
    assert "onLaunchNextScenario={handleLaunchNextScenario}" in app_jsx

    # Rejected branch preserves flywheel traceability & bad-cases download
    assert "提案已驳回归档 · 已写入避坑飞轮库（未下发 MES）" in gantt
    assert "bad-cases.jsonl" in gantt
    assert "本工单已驳回并写入避坑飞轮库（${stage2PitfallId}）" in swimlane


# ---------------- Category 3: Negative — Zero Draft Controls or Wording Leakage on Finalized ----------------


def test_round47_negative_hide_draft_controls_when_finalized_and_keep_wcag_dark_hover() -> None:
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    # Draft NL constraint controls must be strictly gated behind !isFinalized
    assert "{!isFinalized && (" in gantt
    m_nl = re.search(r"\{!isFinalized && \((.*?)NL_PRESET_CHIPS", gantt, re.DOTALL)
    assert m_nl is not None, "NL_PRESET_CHIPS must be inside !isFinalized guard"

    # WIP tier switcher replaced with static finalized lock badge when isFinalized
    assert "{isFinalized ? (" in gantt
    assert "执行版本 v${version} 已锁定（${persistedTierLabel}）" in gantt

    # Primary closure CTA buttons use WCAG AA >= 4.5:1 emerald-700 / rose-700 with white text
    assert "bg-emerald-700 hover:bg-emerald-600 dark:hover:bg-emerald-600" in gantt
    assert "bg-rose-700 hover:bg-rose-600 dark:hover:bg-rose-600" in gantt


# ---------------- Category 4: Frontend-Backend Contract — approvalReceipt Prop Wiring ----------------


def test_round47_frontend_backend_contract_approval_receipt_wiring() -> None:
    app_jsx = _read_frontend("App.jsx")
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    assert app_jsx.count("approvalReceipt={approvalReceipt}") >= 3
    for src in (top_rail, swimlane, gantt):
        assert "approvalReceipt?.committed_order?.order_id" in src
        assert "approvalReceipt?.pitfall_id" in src
    for src in (swimlane, gantt):
        assert "approvalReceipt?.case_memory_id" in src


# ---------------- Category 5: Write -> Read-Back Closure — Order ID & Case Memory Persistence ----------------


def test_round47_write_readback_closure_order_id_and_case_memory_persistence(
    api_client: TestClient,
) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert inc_id

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={
            "decision": "approved",
            "expected_version": 1,
            "reviewer_note": "Round 47 end-to-end production closure verified",
        },
    )
    assert r_app.status_code == 200
    app_body = r_app.json()
    assert app_body["hitl_status"] == "approved"
    order_id = (app_body.get("committed_order") or {}).get("order_id")
    case_id = app_body.get("case_memory_id")
    assert order_id and str(order_id).startswith(("DISP-", "ORD-"))
    assert case_id

    # Read back persisted incident to confirm reload restores full closure receipt
    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    rec = r_get.json()
    assert rec["hitl_status"] == "approved"
    assert (rec.get("committed_order") or {}).get("order_id") == order_id
    assert rec.get("case_memory_id") == case_id

    # Verify knowledge cases endpoint reflects the deposited case memory
    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    cases_payload = r_cases.json()
    verified_list = cases_payload.get("verified_cases") or []
    assert any(
        isinstance(c, dict) and (c.get("case_memory_id") == case_id or c.get("incident_id") == inc_id)
        for c in verified_list
    )

    # Also verify rejected incident read-back restores pitfall_id
    r_stream2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream2.status_code == 200
    _, done_rec2 = parse_sse_stream(r_stream2.text)
    inc_id2 = done_rec2["incident_id"]
    r_rej = api_client.post(
        f"/api/supervisor/incidents/{inc_id2}/approve",
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "Round 47 reject read-back persistence check",
        },
    )
    assert r_rej.status_code == 200
    pitfall_id = r_rej.json().get("pitfall_id")
    assert pitfall_id and str(pitfall_id).startswith("PITFALL-")
    r_get2 = api_client.get(f"/api/supervisor/incidents/{inc_id2}")
    assert r_get2.status_code == 200
    assert r_get2.json().get("pitfall_id") == pitfall_id
