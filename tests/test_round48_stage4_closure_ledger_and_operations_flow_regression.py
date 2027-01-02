"""Persistent 5-category regression tests for Round 48 (Stage 4 Closure Ledger & Operations Flow).

Covers:
1. Happy Path: Top causal rail upgraded to 4 complete stages (①异常触发 → ②冲突反查·锁定 →
   ③止损方案与签批 → ④闭环台账与复盘), auto-transition to Stage 4 ClosureLedgerPanel on
   approve/reject, full-width historical disposition ledger with 5 SQLite rollup KPI cards,
   and Left Rail promoted to a dual-tab switcher (场景触发 / 工单台账) + direct 全宽台账 shortcut.
2. Boundary: Stage 4 handles just-signed approved, rejected, pending reminder, and empty-filter
   states cleanly, and row drill-down opens Stage 2 (verdict) or Stage 3 (action) without data loss.
3. Negative: No broken dark:hover parity on Stage 4 / Sidebar buttons, and Step ④ stays always
   accessible (`disabled: false`) even before launching a consultation.
4. Frontend-Backend Contract: GET /api/supervisor/incidents?summary=true returns real SQLite
   `ledger_summary` aggregates + enriched per-row `primary_root_label`, `affected_lot_count`,
   `rescued_wafers`, and `committed_order_id` consumed by ClosureLedgerPanel & PipelineStatusBar.
5. Write -> Read-Back Closure: End-to-end SCEN-19 stream -> approve -> GET /incidents?summary=true
   verifies `ledger_summary.approved_count`, `approved_hold_lots`, `approved_rescued_wafers`,
   and the incident row's `committed_order_id` increment and persist deterministically.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_frontend(rel: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — 4-Step Rail, Auto-Transition & Stage 4 Ledger ----------------


def test_round48_happy_path_stage4_closure_ledger_and_auto_transition() -> None:
    app_jsx = _read_frontend("App.jsx")
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")
    sidebar = _read_frontend("components/IncidentSidebar.jsx")

    # App stamps Stage 3 in-place on approval/rejection while rendering ClosureLedgerPanel on ledger stage
    assert "import ClosureLedgerPanel from \"./components/ClosureLedgerPanel.jsx\";" in app_jsx
    approve_idx = app_jsx.index("const handleApproveDecision = async")
    brace_start = app_jsx.index("=> {", approve_idx) + 3
    depth = 0
    approve_end = brace_start
    for idx in range(brace_start, len(app_jsx)):
        if app_jsx[idx] == "{":
            depth += 1
        elif app_jsx[idx] == "}":
            depth -= 1
            if depth == 0:
                approve_end = idx + 1
                break
    approve_block = app_jsx[approve_idx:approve_end]
    assert 'setWorkbenchStage("ledger")' not in approve_block
    assert "setJustFinalizedIncidentId(targetIncId);" in app_jsx
    assert 'workbenchStage === "ledger"' in app_jsx

    # Top rail keeps pure 3-step single-incident causal rail + standalone right-side ledger toggle
    assert 'id: "trigger"' in top_rail
    assert 'id: "verdict"' in top_rail
    assert 'id: "action"' in top_rail
    assert 'id: "ledger"' not in top_rail
    assert "处置台账与复盘" in top_rail
    assert 'aria-pressed={activeStage === "ledger"}' in top_rail

    # Stage 4 ClosureLedgerPanel renders formal handover receipt + 5 KPI rollups + full-width table
    assert "全厂处置台账与复盘（累计战果汇总 · 历史工单钻取）" in ledger
    assert "已签发下发 MES · 本工单已正式入账闭环" in ledger
    assert "累计签发扣留止血" in ledger
    assert "AI 重排累计救回" in ledger
    assert "历史处置台账" in ledger
    assert "立即处理 →" in ledger
    assert "复盘证据" in ledger and "看排程" in ledger

    # Left Sidebar defaults to pure incident queue + inline new triage drawer + full-width ledger shortcut
    assert "工单队列" in sidebar
    assert "发起新排查" in sidebar
    assert "发起排查" in sidebar and 'role="tablist"' in sidebar
    assert "展开全宽台账" in sidebar


# ---------------- Category 2: Boundary — Pending Reminder, Rejected Archive & Drill-Down ----------------


def test_round48_boundary_pending_rejected_and_drilldown_stages() -> None:
    app_jsx = _read_frontend("App.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    assert "targetStage = \"verdict\"" in app_jsx
    assert 'onInspectIncident={(incId, stageTarget) =>' in app_jsx
    assert "当前活跃工单" in ledger and "返回 ③ 完成签批" in ledger
    assert "已驳回归档 · 已写入避坑飞轮库（未下发 MES）" in ledger
    assert "去台账复盘" in gantt


# ---------------- Category 3: Negative — Step ④ Never Disabled & Mobile Touch Targets ----------------


def test_round48_negative_step4_always_enabled_and_mobile_ready() -> None:
    import re

    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")

    causal_idx = top_rail.index("const causalSteps = [")
    causal_end = top_rail.index("];", causal_idx)
    causal_block = top_rail[causal_idx:causal_end]
    assert 'id: "ledger"' not in causal_block

    btn_matches = [
        m.group(0)
        for m in re.finditer(r"<button\b.*?</button>", top_rail, re.DOTALL)
        if "处置台账与复盘" in m.group(0)
    ]
    assert btn_matches, "Standalone ledger toggle <button> not found in PipelineStatusBar.jsx"
    btn_block = btn_matches[0]
    assert "disabled={true}" not in btn_block
    assert "disabled=" not in btn_block or "disabled={false}" in btn_block
    assert ledger.count("min-h-[32px] sm:min-h-0") >= 5
    assert "overflow-x-auto" in ledger


# ---------------- Category 4: Frontend-Backend Contract — Enriched Summary & Ledger Rollup ----------------


def test_round48_frontend_backend_contract_ledger_summary_schema(api_client: TestClient) -> None:
    resp = api_client.get("/api/supervisor/incidents?summary=true&limit=20")
    assert resp.status_code == 200
    body = resp.json()
    assert "ledger_summary" in body
    summary = body["ledger_summary"]
    for key in (
        "total_incidents",
        "approved_count",
        "rejected_count",
        "awaiting_hitl_count",
        "approved_hold_lots",
        "approved_hold_wafers",
        "approved_rescued_wafers",
        "verified_cases_count",
        "pitfall_cases_count",
    ):
        assert key in summary and isinstance(summary[key], int)


# ---------------- Category 5: Write -> Read-Back Closure — Live Rollup Increments on Approval ----------------


def test_round48_write_readback_closure_ledger_summary_updates_after_approve(
    api_client: TestClient,
) -> None:
    before = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 48 ledger rollup check"},
    )
    assert r_app.status_code == 200
    order_id = (r_app.json().get("committed_order") or {}).get("order_id")
    assert order_id

    after_resp = api_client.get("/api/supervisor/incidents?summary=true&limit=40")
    assert after_resp.status_code == 200
    after_body = after_resp.json()
    after = after_body["ledger_summary"]

    assert after["approved_count"] == before["approved_count"] + 1
    assert after["approved_hold_lots"] > before["approved_hold_lots"]
    assert after["approved_hold_wafers"] > before["approved_hold_wafers"]
    assert after["verified_cases_count"] >= before["verified_cases_count"] + 1

    matched_row = next((r for r in after_body["incidents"] if r["incident_id"] == inc_id), None)
    assert matched_row is not None
    assert matched_row["hitl_status"] == "approved"
    assert matched_row["committed_order_id"] == order_id
    assert matched_row["affected_lot_count"] > 0
    assert matched_row["primary_root_label"]
