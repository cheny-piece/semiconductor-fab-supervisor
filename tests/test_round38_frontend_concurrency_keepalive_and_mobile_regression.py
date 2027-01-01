"""Persistent 5-category regression tests for Round 38 (FAB-58, FAB-59).

Covers:
1. Happy Path: App.jsx isolates per-action sequence/AbortController refs (constraint/approve/wipPreview)
   with full mutual exclusion; DispatchGanttPanel disables all HITL mutation controls via hitlActionBusy;
   UnifiedKnowledgeCenter syncs initialSubTabTick, refreshes stale sub-tabs on Keep-Alive re-entry,
   and provides manual refresh across Supervisor/YMS/FDC sub-tabs.
2. Boundary & Empty States: YmsWorkbenchView waits for catalogSettled before replaying replayAnalysisId,
   avoids default-lot overwrite while replay is pending, handles CUSTOM_UPLOAD vs DuckDB lots via lotsRef,
   and stamps lastSyncedTokenRef to prevent inbound activeContext overwrite; FdcWorkbenchView separates
   wafer-switch resets from same-wafer non-destructive refresh via lastLoadedWaferRef.
3. Negative & Misuse Paths: App.jsx never increments shared actionSeqRef inside per-action handlers
   (eliminating permanent constraintBusy/approveBusy lockup) and handleExitWipPreview only touches
   wipPreviewSeqRef; FdcWorkbenchView aborts cross-wafer in-flight SSE streams on external wafer switch
   while preserving same-wafer preset SSE launches; stale expected_version approve returns 409 safely.
4. Frontend-Backend & 390px Layout Contract: PipelineStatusBar anchors Row 1 as relative with sm:relative
   on right telemetry and full-width left-3/right-3 mobile popovers (zero left-edge clipping at 390px);
   IncidentSidebar caps mobile height (max-h-[360px] / max-h-[176px] + lg:max-h-none) so Stage 2 verdict
   remains visible in the first fold; backend endpoints return expected schemas.
5. Write -> Read-Back Closure: Create SCEN-10 incident -> NL constraint v1->v2 -> stale v1 approve rejected
   with 409 -> v2 approve succeeds (v3) -> read back /api/supervisor/incidents/{id} and
   /api/supervisor/knowledge/cases verifying the newly verified case is immediately queryable.
"""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_frontend(rel_path: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel_path).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — Per-Action Isolation, Keep-Alive Refresh & Sub-Tab Tick ----------------


def test_round38_happy_path_action_isolation_and_knowledge_keepalive_contracts() -> None:
    app_src = _read_frontend("App.jsx")
    gantt_src = _read_frontend("components/DispatchGanttPanel.jsx")
    ukc_src = _read_frontend("components/UnifiedKnowledgeCenter.jsx")

    # FAB-58: Independent seq + AbortController refs for constraint, approve, and WIP preview
    for sym in (
        "constraintAbortRef = useRef(null)",
        "approveAbortRef = useRef(null)",
        "constraintSeqRef = useRef(0)",
        "approveSeqRef = useRef(0)",
        "wipPreviewSeqRef = useRef(0)",
        "if (!targetIncId || constraintBusy || approveBusy || wipPreviewBusy) return;",
        "if (!targetIncId || approveBusy || constraintBusy || wipPreviewBusy) return;",
    ):
        assert sym in app_src, f"App.jsx missing '{sym}'"

    # FAB-58 & FAB-74: DispatchGanttPanel mutual exclusion across NL constraint & HITL approval controls
    assert "const hitlActionBusy = Boolean(constraintBusy || approveBusy || wipPreviewBusy);" in gantt_src
    assert "const canEditScheduleNow = canEditOrApproveNow && needsEtchQuarantine;" in gantt_src
    assert "disabled={!canEditScheduleNow || hitlActionBusy}" in gantt_src
    assert "disabled={!canEditScheduleNow || hitlActionBusy || !nlInput.trim()}" in gantt_src
    assert "disabled={!canApproveNow || hitlActionBusy}" in gantt_src
    assert "disabled={!canRejectForFlywheel || hitlActionBusy}" in gantt_src

    # FAB-59: App.jsx monotonic knowledgeSubTabTick + UnifiedKnowledgeCenter Keep-Alive re-entry refresh & FDC refresh button
    assert "const [knowledgeSubTabTick, setKnowledgeSubTabTick] = useState(0);" in app_src
    assert "setKnowledgeSubTabTick((t) => t + 1);" in app_src
    assert "initialSubTabTick={knowledgeSubTabTick}" in app_src

    for sym in (
        "initialSubTabTick = 0",
        "[initialSubTab, initialSubTabTick]",
        "prevActiveRef = useRef(false)",
        "staleTabsRef = useRef({ supervisor: false, yms: false, fdc: false })",
        "staleTabsRef.current = { supervisor: true, yms: true, fdc: true };",
        "fdcGovLoading",
        "onClick={loadFdcGovernance}",
    ):
        assert sym in ukc_src, f"UnifiedKnowledgeCenter.jsx missing '{sym}'"


# ---------------- Category 2: Boundary & Empty States — YMS First-Visit Replay & FDC Non-Destructive Refresh ----------------


def test_round38_boundary_yms_first_visit_replay_and_fdc_nondestructive_refresh() -> None:
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")
    fdc_src = _read_frontend("components/FdcWorkbenchView.jsx")

    # FAB-58: YMS first-visit replay waits for catalogSettled, uses lotsRef, skips default lot overwrite & prevents inbound overwrite
    for sym in (
        "const [catalogSettled, setCatalogSettled] = useState(false);",
        "const lotsRef = useRef([]);",
        "const replayAnalysisIdRef = useRef(replayAnalysisId);",
        "const hasPendingReplay = Boolean(replayAnalysisIdRef.current);",
        "setCatalogSettled(true);",
        "if (!initialized || !lots.length || replayAnalysisId) return;",
        "if (!replayAnalysisId || !initialized || !catalogSettled) return;",
        'rec.lot_id !== "CUSTOM_UPLOAD"',
    ):
        assert sym in yms_src, f"YmsWorkbenchView.jsx missing '{sym}'"

    # FAB-58: FDC refresh button reloads waveform detail without wiping completed analysisResult/toolTrace/followups
    for sym in (
        "const lastLoadedWaferRef = useRef(\"\");",
        "const isWaferChanged = lastLoadedWaferRef.current !== selectedWafer;",
        "if (isWaferChanged) {",
        "disabled={loading || streaming}",
    ):
        assert sym in fdc_src, f"FdcWorkbenchView.jsx missing '{sym}'"

    # Verify setAnalysisResult(null) inside the selectedWafer effect is strictly guarded by isWaferChanged
    m_eff = re.search(
        r"const isWaferChanged = lastLoadedWaferRef\.current !== selectedWafer;(?P<body>.*?)\n  \}, \[selectedWafer, detailReloadTick\]\);",
        fdc_src,
        flags=re.S,
    )
    assert m_eff is not None, "Could not locate guarded selectedWafer effect in FdcWorkbenchView.jsx"
    eff_body = m_eff.group("body")
    idx_guard = eff_body.find("if (isWaferChanged)")
    idx_reset = eff_body.find("setAnalysisResult(null)")
    idx_fetch = eff_body.find("fetch(fdcApiUrl")
    assert 0 <= idx_guard < idx_reset < idx_fetch, "setAnalysisResult(null) must stay inside isWaferChanged guard"


# ---------------- Category 3: Negative & Misuse Paths — Anti-Deadlock & Anti-Cross-Wafer SSE Crosstalk ----------------


def test_round38_negative_no_shared_seq_increment_and_fdc_cross_wafer_sse_abort() -> None:
    app_src = _read_frontend("App.jsx")
    fdc_src = _read_frontend("components/FdcWorkbenchView.jsx")

    # Shared actionSeqRef must NEVER be incremented by individual action handlers (only by invalidateInFlightActions / unmount)
    assert "++actionSeqRef.current" not in app_src, "Individual handlers must use dedicated seq refs, not ++actionSeqRef.current"

    m_exit = re.search(
        r"const handleExitWipPreview = useCallback\(\(\) => \{(?P<body>.*?)\n  \}, \[clearWipPreview\]\);",
        app_src,
        flags=re.S,
    )
    assert m_exit is not None
    exit_body = m_exit.group("body")
    assert "wipPreviewSeqRef.current += 1;" in exit_body
    assert "actionSeqRef.current" not in exit_body, "handleExitWipPreview must not invalidate constraint/approve actions"

    # Extract handleApplyConstraint and handleApproveDecision to ensure each resets its own busy state under its own seq ref
    m_cons = re.search(
        r"const handleApplyConstraint = async \(instructionText\) => \{(?P<body>.*?)\n  \};",
        app_src,
        flags=re.S,
    )
    m_appr = re.search(
        r"const handleApproveDecision = async \(\{ decision, reviewer_note, reject_category \}\) => \{(?P<body>.*?)\n  \};",
        app_src,
        flags=re.S,
    )
    assert m_cons is not None and m_appr is not None
    assert "if (constraintSeqRef.current === reqSeq)" in m_cons.group("body")
    assert "signal: ctrl.signal" in m_cons.group("body")
    assert "if (approveSeqRef.current === reqSeq)" in m_appr.group("body")
    assert "signal: ctrl.signal" in m_appr.group("body")

    # FDC external wafer switch must abort in-flight SSE streams for any other wafer without killing same-wafer preset launches
    for sym in (
        'const streamingWaferRef = useRef("");',
        "const abortActiveFdcStream = () => {",
        "if (abortRef.current && streamingWaferRef.current.toLowerCase() !== ctxW.toLowerCase()) {",
        "abortActiveFdcStream();",
        "const sameStreamingWafer =",
        "if (abortRef.current && !sameStreamingWafer) {",
        "streamingWaferRef.current = String(wid);",
    ):
        assert sym in fdc_src, f"FdcWorkbenchView.jsx missing cross-wafer SSE guard '{sym}'"


# ---------------- Category 4: Frontend-Backend & 390px Responsive Layout Contract ----------------


def test_round38_mobile_390px_popover_and_sidebar_height_contract(api_client: TestClient) -> None:
    bar_src = _read_frontend("components/PipelineStatusBar.jsx")
    sidebar_src = _read_frontend("components/IncidentSidebar.jsx")

    # FAB-59 + centered nav stability: Row 1 is full-width relative anchor with symmetric xl 3-col grid so switching tabs
    # never shifts the 5-domain nav horizontally; right telemetry group uses sm:relative; both popovers use left-3 right-3 on mobile
    assert (
        'className="relative px-3 sm:px-4 py-2 flex flex-wrap items-center justify-between gap-2 xl:grid xl:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] xl:gap-3'
        in bar_src
    )
    assert "xl:justify-self-center" in bar_src
    assert 'className="flex flex-wrap items-center justify-end gap-1.5 sm:relative xl:justify-self-end" ref={glossaryRef}' in bar_src
    assert (
        bar_src.count(
            "absolute left-3 right-3 sm:left-auto sm:right-0 top-full mt-2 sm:w-[370px] max-w-[calc(100vw-1.5rem)] max-h-[calc(100vh-5rem)] overflow-y-auto"
        )
        == 2
    ), "Both authKey and glossary popovers must use full-width inset mobile positioning to prevent 390px left clipping"

    # FAB-59: IncidentSidebar bounds mobile height so Stage 2 verdict stays in first viewport while desktop keeps lg:h-full
    assert "max-h-[360px] sm:max-h-[420px] lg:max-h-none" in sidebar_src
    assert "min-h-[120px] max-h-[240px] lg:min-h-0 lg:max-h-none" in sidebar_src

    # Backend contract consumed by Keep-Alive Knowledge Center & PipelineStatusBar
    r_health = api_client.get("/health")
    assert r_health.status_code == 200
    assert "auth_mode" in r_health.json()
    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    cases_body = r_cases.json()
    for field in ("verified_cases", "pitfall_cases", "verified_count", "pitfall_count", "flywheel_summary"):
        assert field in cases_body


# ---------------- Category 5: Write -> Read-Back Closure — Constraint + Optimistic Lock + Knowledge Sync ----------------


def test_round38_write_readback_constraint_optimistic_lock_and_knowledge_case_closure(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: NL constraint advances v1->v2, stale v1 approve fails 409, v2 approve persists & appears in knowledge cases."""
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, created = parse_sse_stream(r_stream.text)
    inc_id = created["incident_id"]
    assert created["version"] == 1

    # 1) Apply valid NL constraint (v1 -> v2)
    r_cons = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟",
            "expected_version": 1,
            "wip_scenario_id": "default",
        },
    )
    assert r_cons.status_code == 200, r_cons.text
    assert r_cons.json()["version"] == 2

    # 2) Simulated concurrent stale approve with old v1 must be cleanly rejected with 409 (no state corruption)
    r_stale = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "stale concurrent approve"},
    )
    assert r_stale.status_code == 409, r_stale.text

    # 3) Approve with current v2 -> v3 finalized and persisted to verified_arbitration_cases
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 2, "reviewer_note": "Round 38 闭环签发"},
    )
    assert r_app.status_code == 200, r_app.text
    approved = r_app.json()
    assert approved["version"] == 3
    assert approved["hitl_status"] == "approved"
    case_mem_id = approved.get("case_memory_id")
    assert case_mem_id

    # 4) Read back incident AND knowledge center cases endpoint (matching Keep-Alive tab re-entry refresh)
    rec = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert rec["version"] == 3
    assert rec["hitl_status"] == "approved"

    cases_resp = api_client.get("/api/supervisor/knowledge/cases")
    assert cases_resp.status_code == 200
    verified_ids = [c.get("case_memory_id") for c in cases_resp.json().get("verified_cases", [])]
    assert case_mem_id in verified_ids, f"Expected newly approved {case_mem_id} in /knowledge/cases"
