"""Persistent 5-category regression tests for Round 49 (Operations Console Interaction Redesign).

Covers:
1. Happy Path:
   - App.jsx auto-hydrates a real pending HITL incident into Stage 2 ("verdict"), stamps Stage 3
     in-place on approve/reject without jumping to "ledger", and wires handleOpenNextPendingIncident
     + newTriageRequestTick.
   - IncidentSidebar.jsx defaults to pure incident queue (newTriageOpen=false), opens inline
     new-triage drawer on "+ 发起新排查", and auto-closes back to queue on launch.
   - PipelineStatusBar.jsx renders strictly 3 causalSteps (trigger, verdict, action) + standalone
     right-side "处置台账与复盘" toggle showing live SQLite totals (已签 / 待批 / 救回).
   - DispatchGanttPanel, ArbitrationSwimlane, and ClosureLedgerPanel implement zero-jargon actions:
     "处理下一待签批 →", "剩 {pendingCount} 单", "去台账复盘", "立即处理 →", "复盘证据", "看排程".
2. Boundary:
   - pendingCount > 0 ("处理下一待签批") vs pendingCount === 0 ("查看台账总览" in Stage 3;
     "待签批已清零 ✓" + "发起新的异常排查" in Stage 4).
   - Fallback fetch /api/supervisor/incidents?summary=true&status=awaiting_hitl&limit=5 when
     nextPendingIncidentId is absent from the cached top-20 list.
   - newTriageRequestTick opens the inline drawer and streaming/launch auto-closes it.
3. Negative & Regression Guards:
   - Zero occurrences of "(SCEN-", "({nextScenarioId})", or "(${nextScenarioId})" inside <button>
     blocks across ArbitrationSwimlane, DispatchGanttPanel, ClosureLedgerPanel, and PipelineStatusBar.
   - handleApproveDecision in App.jsx must NOT force setWorkbenchStage("ledger").
   - Preserves Round 43 dark:hover:bg-* parity, Round 46 mobile touch-target & auto-collapse guards,
     Round 35 terminal-lock tooltip, and App.jsx "/api/supervisor/incidents?summary=true&limit=20".
4. Frontend-Backend Contract:
   - GET /api/supervisor/incidents?summary=true&limit=20 returns ledger_summary.awaiting_hitl_count.
   - GET /api/supervisor/incidents?summary=true&status=awaiting_hitl&limit=5 returns only non-terminal
     pending incidents matching the exact App.jsx isIncidentPendingHitl predicate.
5. Write -> Read-Back Closure:
   - Create 2 pending incidents (SCEN-19, SCEN-10) -> verify awaiting_hitl_count +2 -> approve #1 ->
     query status=awaiting_hitl -> verify #1 is removed, #2 is top/available next pending item,
     approved_count +1, and awaiting_hitl_count decremented by 1.
"""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_frontend(rel: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — Operations Console Redesign ----------------


def test_round49_happy_path_operations_console_redesign() -> None:
    app_jsx = _read_frontend("App.jsx")
    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")

    # App.jsx: pending auto-hydrate into verdict + in-place stamp + real queue chain + inline drawer tick
    assert "pickFeaturedIncidentForAutoHydrate" in app_jsx
    assert "isIncidentPendingHitl" in app_jsx
    assert "nextPendingIncident" in app_jsx
    assert "handleOpenNextPendingIncident" in app_jsx
    assert "handleRequestNewTriage" in app_jsx
    assert "newTriageRequestTick" in app_jsx
    assert "pendingCount={pendingRemainingCount}" in app_jsx
    assert "hasNextPending={hasNextPending}" in app_jsx
    assert "onOpenNextPending={handleOpenNextPendingIncident}" in app_jsx
    assert "onRequestNewTriage={handleRequestNewTriage}" in app_jsx

    # IncidentSidebar.jsx: pure incident queue default + inline new-triage drawer + auto-close
    assert "useState(false)" in sidebar
    assert "newTriageOpen" in sidebar and "setNewTriageOpen" in sidebar
    assert "工单队列" in sidebar
    assert "发起新排查" in sidebar
    assert "发起排查" in sidebar and 'role="tablist"' in sidebar
    assert "注入实时盲测单" in sidebar
    assert "setNewTriageOpen(false)" in sidebar

    # PipelineStatusBar.jsx: strictly 3 causal steps + standalone right-side ledger toggle
    causal_idx = top_rail.index("const causalSteps = [")
    causal_end = top_rail.index("];", causal_idx)
    causal_block = top_rail[causal_idx:causal_end]
    for step_id in ('"trigger"', '"verdict"', '"action"'):
        assert step_id in causal_block
    assert '"ledger"' not in causal_block

    assert "处置台账与复盘" in top_rail
    assert 'aria-pressed={activeStage === "ledger"}' in top_rail
    assert "已签" in top_rail and "待批" in top_rail and "救回" in top_rail

    # Stage 2, 3, 4 zero-jargon actions
    for src in (gantt, swimlane, ledger):
        assert "处理下一待签批" in src
        assert "剩 {pendingCount} 单" in src
    assert "去台账复盘" in gantt
    assert "去台账复盘" in swimlane
    assert "立即处理 →" in ledger
    assert "复盘证据" in ledger
    assert "看排程" in ledger


# ---------------- Category 2: Boundary — Empty Queue Fallback & Drawer Auto-Close ----------------


def test_round49_boundary_empty_queue_fallback_and_drawer_autoclose() -> None:
    app_jsx = _read_frontend("App.jsx")
    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")

    # Stage 3 & Stage 4 empty-pending-queue fallbacks
    assert "查看台账总览" in gantt
    assert "待签批已清零 ✓" in ledger
    assert "发起新的异常排查" in ledger

    # App.jsx real-queue fallback fetch + re-entrancy ref guard
    assert "nextPendingBusyRef" in app_jsx
    assert "/api/supervisor/incidents?summary=true&status=awaiting_hitl&is_simulated=false&limit=5" in app_jsx

    # Sidebar opens drawer on newTriageRequestTick and closes when streaming begins
    assert "newTriageRequestTick" in sidebar
    assert "setNewTriageOpen(true)" in sidebar
    assert "prevStreamingRef" in sidebar


# ---------------- Category 3: Negative & Regression Guards ----------------


def test_round49_negative_no_scenario_code_jargon_and_preserved_guards() -> None:
    app_jsx = _read_frontend("App.jsx")
    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    top_rail = _read_frontend("components/PipelineStatusBar.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")

    # 1. Zero parenthetical scenario-code jargon on any <button> in Stage 2, Stage 3, Stage 4, or Top Rail
    button_re = re.compile(r"<button\b.*?</button>", re.DOTALL)
    forbidden_patterns = ("(SCEN-", "({nextScenarioId})", "(${nextScenarioId})")
    for name, src in (
        ("ArbitrationSwimlane.jsx", swimlane),
        ("DispatchGanttPanel.jsx", gantt),
        ("ClosureLedgerPanel.jsx", ledger),
        ("PipelineStatusBar.jsx", top_rail),
    ):
        for btn_match in button_re.finditer(src):
            btn_html = btn_match.group(0)
            for pat in forbidden_patterns:
                assert pat not in btn_html, f"Forbidden scenario code {pat!r} found in <button> of {name}"

    assert "nextUnhandledScenarioId" not in app_jsx
    assert "handleLaunchNextScenario" not in app_jsx

    # 2. handleApproveDecision stays in-place on Stage 3 (never forces ledger jump)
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
    approve_body = app_jsx[approve_idx:approve_end]
    assert 'setWorkbenchStage("ledger")' not in approve_body

    # 3. Round 43 guard: every light hover:bg-*-50/100/200 string has matching dark:hover:bg-
    light_hover_re = re.compile(r"hover:bg-[a-z]+-(?:50|100|200)\b")
    for rel_path in ["App.jsx"] + [
        f"components/{p.name}"
        for p in sorted((REPO_ROOT / "frontend" / "src" / "components").glob("*.jsx"))
    ]:
        src = _read_frontend(rel_path)
        for m in re.finditer(r'(["`])([^"`\n]*hover:bg-[^"`\n]*)\1', src):
            cls_str = m.group(2)
            if light_hover_re.search(cls_str):
                assert "dark:hover:bg-" in cls_str, (
                    f"Missing dark:hover:bg-* parity in {rel_path}: {cls_str[:120]}"
                )

    # 4. Round 46, Round 35, and App query guards preserved
    assert '"/api/supervisor/incidents?summary=true&is_simulated=false&limit=20"' in app_jsx
    assert "window.innerWidth < 1024" in app_jsx
    assert 'window.matchMedia("(max-width: 1023px)")' in app_jsx
    assert "setSidebarCollapsed(Boolean(e.matches))" in app_jsx

    assert "min-h-[34px] lg:min-h-0" in sidebar
    assert "min-h-[34px] min-w-[34px] lg:min-h-0" in sidebar
    assert sidebar.count("min-h-[32px]") >= 4
    assert sidebar.count("min-h-[34px] sm:min-h-0") >= 2

    assert 'title="止损方案与签批落地（A. 过去账止血 + B. 未来账改派）"' in gantt
    assert "leading-snug sm:truncate" in gantt
    assert "max-h-24 sm:max-h-44" in gantt
    assert gantt.count("min-h-[32px] sm:min-h-0") >= 3
    assert "工单已终态锁定，禁止切换负载试算以免覆写已签发记录" in gantt


# ---------------- Category 4: Frontend-Backend Contract — Pending Queue & Ledger Summary ----------------


def test_round49_frontend_backend_contract_awaiting_hitl_queue_and_ledger_summary(
    api_client: TestClient,
) -> None:
    # Seed one pending HITL incident and one fast-pass incident
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r1.status_code == 200
    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-01", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r2.status_code == 200

    summary_resp = api_client.get("/api/supervisor/incidents?summary=true&limit=20")
    assert summary_resp.status_code == 200
    summary_body = summary_resp.json()
    assert "ledger_summary" in summary_body
    awaiting_count = summary_body["ledger_summary"]["awaiting_hitl_count"]
    assert isinstance(awaiting_count, int) and awaiting_count >= 1

    queue_resp = api_client.get("/api/supervisor/incidents?summary=true&status=awaiting_hitl&limit=5")
    assert queue_resp.status_code == 200
    queue_items = queue_resp.json().get("incidents") or []
    assert len(queue_items) >= 1
    for item in queue_items:
        st = str(item.get("status") or "").lower()
        hitl = str(item.get("hitl_status") or "").lower()
        assert st in {"awaiting_hitl", "resolved"}
        assert hitl not in {"approved", "rejected"}


# ---------------- Category 5: Write -> Read-Back Closure — Two-Pending Queue Chain ----------------


def test_round49_write_readback_closure_two_pending_queue_chain(api_client: TestClient) -> None:
    before = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]

    # Create 2 pending incidents (#1: SCEN-19, #2: SCEN-10)
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r1.status_code == 200
    _, done1 = parse_sse_stream(r1.text)
    inc_1 = done1["incident_id"]

    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r2.status_code == 200
    _, done2 = parse_sse_stream(r2.text)
    inc_2 = done2["incident_id"]
    assert inc_1 and inc_2 and inc_1 != inc_2

    mid = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]
    assert mid["awaiting_hitl_count"] == before["awaiting_hitl_count"] + 2

    # Approve incident #1
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_1}/approve",
        json={
            "decision": "approved",
            "expected_version": 1,
            "reviewer_note": "Round 49 queue chain verification",
        },
    )
    assert r_app.status_code == 200
    assert r_app.json()["hitl_status"] == "approved"

    # Query pending queue -> #1 is gone, #2 is top of pending queue
    q_after = api_client.get("/api/supervisor/incidents?summary=true&status=awaiting_hitl&limit=5")
    assert q_after.status_code == 200
    pending_ids = [row.get("incident_id") for row in (q_after.json().get("incidents") or [])]
    assert inc_1 not in pending_ids
    assert inc_2 in pending_ids
    assert pending_ids[0] == inc_2

    # Verify ledger_summary counts updated atomically
    after = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]
    assert after["approved_count"] == before["approved_count"] + 1
    assert after["awaiting_hitl_count"] == before["awaiting_hitl_count"] + 1
