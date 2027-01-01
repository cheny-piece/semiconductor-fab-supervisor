from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


def _read_frontend(rel_path: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel_path).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — Isolated WIP Preview & Clean External/Local Context Separation ----------------


def test_round35_happy_path_wip_preview_tiers_and_context_separation_contracts(
    api_client: TestClient,
) -> None:
    """FAB-52 & FAB-53 Happy Path: backend preview supports 3 distinct tiers without side effects; frontend isolates preview & syncSource."""
    r_def = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360, "wip_scenario_id": "default"},
    )
    r_peak = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360, "wip_scenario_id": "peak_congestion"},
    )
    r_dual = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360, "wip_scenario_id": "dual_chamber_down"},
    )
    assert r_def.status_code == 200
    assert r_peak.status_code == 200
    assert r_dual.status_code == 200

    s_def = r_def.json()["schedule"]
    s_peak = r_peak.json()["schedule"]
    s_dual = r_dual.json()["schedule"]
    assert s_def["wip_scenario_id"] == "default"
    assert s_peak["wip_scenario_id"] == "peak_congestion"
    assert s_dual["wip_scenario_id"] == "dual_chamber_down"
    assert len(s_peak["optimized_bars"]) > len(s_def["optimized_bars"])
    assert s_dual.get("secondary_quarantined_chamber")

    app_src = _read_frontend("App.jsx")
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")
    gantt_src = _read_frontend("components/DispatchGanttPanel.jsx")

    # FAB-52: App tags external vs YMS/FDC writes with syncSource; YmsWorkbenchView gates inbound sync on syncSource & syncToken
    assert 'syncSource: "supervisor"' in app_src
    assert 'syncSource: "jump_yms"' in app_src
    assert 'syncSource: "jump_fdc"' in app_src
    assert 'syncSource: "yms"' in app_src
    assert 'syncSource: "fdc"' in app_src
    assert "lastSyncedTokenRef = useRef(null)" in yms_src
    assert 'if (activeContext?.syncSource === "yms") return;' in yms_src

    # FAB-53: App holds separate previewSchedule & previewWipScenarioId; DispatchGanttPanel renders displaySchedule
    assert "const [previewSchedule, setPreviewSchedule] = useState(null);" in app_src
    assert "const [previewWipScenarioId, setPreviewWipScenarioId] = useState(null);" in app_src
    assert "onExitWipPreview={handleExitWipPreview}" in app_src
    assert "const displaySchedule = isWipPreviewActive ? previewSchedule : schedule;" in gantt_src


# ---------------- Category 2: Boundary & Empty States — Cross-Lot Reset & New Consultation Isolation ----------------


def test_round35_boundary_cross_lot_wafer_clearing_and_new_run_wip_reset() -> None:
    """FAB-52 & FAB-53 Boundary: switching lots never falls back to another scenario's waferId; new consultations reset to default WIP."""
    app_src = _read_frontend("App.jsx")
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")

    # Cross-lot override in App.jsx activeContext must not leak scen.wafer_id from a different lot
    assert "lotMatchesScenario" in app_src
    assert 'contextOverride.waferId || (lotMatchesScenario ? scen.wafer_id || "" : "")' in app_src
    assert 'waferId: waferId || (lotId && lotId !== prev.lotId ? "" : prev.waferId)' in app_src

    # YmsWorkbenchView handleLotChange explicitly clears stale waferId & pendingWaferRef
    assert "pendingWaferRef.current = null;" in yms_src
    assert 'setSelectedWaferId("");' in yms_src
    assert 'onContextChange?.({ lotId: nextLot, waferId: "", chamber: "", pattern: "" });' in yms_src

    # New consultation always resets persisted wipScenarioId to "default" & clears read-only preview (no leakage from prior preview)
    assert 'setWipScenarioId("default");' in app_src
    assert "clearWipPreview();" in app_src
    assert 'wip_scenario_id: "default",' in app_src

    # Returning to persisted tier exits preview cleanly without triggering a redundant fetch
    assert "if (targetTier === persistedTier)" in app_src
    assert "handleExitWipPreview();" in app_src


# ---------------- Category 3: Negative & Misuse Paths — Anti-Loop, Anti-Suicide-Abort & Anti-Sign-Preview Guards ----------------


def test_round35_negative_guards_prevent_sse_suicide_abort_and_hitl_preview_signing() -> None:
    """FAB-52 & FAB-53 Negative: local writes never abort live SSE streams; preview never mutates schedule or allows blind signing."""
    app_src = _read_frontend("App.jsx")
    yms_src = _read_frontend("components/YmsWorkbenchView.jsx")
    fdc_src = _read_frontend("components/FdcWorkbenchView.jsx")
    gantt_src = _read_frontend("components/DispatchGanttPanel.jsx")

    # FAB-52: Live SSE stream must abort pending context auto-replay and inbound replay must never abort active SSE stream
    assert "if (abortRef.current) return;" in yms_src
    assert "if (contextAbortRef.current !== ctxCtrl || abortRef.current) return;" in yms_src
    assert 'if (activeContext?.syncSource === "fdc") return;' in fdc_src

    # Extract handlePreviewWipScenario body to assert it NEVER mutates persisted schedule or wipScenarioId
    m_prev = re.search(
        r"const handlePreviewWipScenario = async \(targetTier\) => \{(?P<body>.*?)\n  \};",
        app_src,
        flags=re.S,
    )
    assert m_prev is not None, "Could not locate handlePreviewWipScenario in App.jsx"
    prev_body = m_prev.group("body")
    assert "setWipScenarioId(" not in prev_body, "handlePreviewWipScenario must never mutate persisted wipScenarioId"
    assert "setSchedule(" not in prev_body, "handlePreviewWipScenario must never overwrite persisted schedule"
    assert 'hitlStatus === "approved" || hitlStatus === "rejected"' in prev_body
    assert 'arbitration?.status !== "resolved"' in prev_body
    assert "setPreviewSchedule(body.schedule);" in prev_body
    assert "setPreviewWipScenarioId(nextPreviewTier);" in prev_body

    # FAB-53: App blocks approval & constraint edit while previewSchedule is active
    assert 'if (decision === "approved" && previewSchedule)' in app_src
    assert "所见非所签" in app_src
    assert "if (previewSchedule) {" in app_src

    # FAB-53: DispatchGanttPanel disables WIP switcher on finalized incidents and disables Approve/NL submit during preview
    assert "const canEditOrApproveNow = canApproveAndEditSchedule && !isWipPreviewActive;" in gantt_src
    assert "isFinalized ||" in gantt_src
    assert "!canApproveAndEditSchedule" in gantt_src
    assert (
        "disabled={!canEditOrApproveNow || approveBusy}" in gantt_src
        or (
            "const canApproveNow = canEditOrApproveNow && !isScheduleInfeasible;" in gantt_src
            and (
                "disabled={!canApproveNow || approveBusy}" in gantt_src
                or (
                    "const hitlActionBusy = Boolean(constraintBusy || approveBusy || wipPreviewBusy);" in gantt_src
                    and "disabled={!canApproveNow || hitlActionBusy}" in gantt_src
                )
            )
        )
    )
    assert (
        "disabled={!canEditOrApproveNow || constraintBusy}" in gantt_src
        or "disabled={!canEditOrApproveNow || hitlActionBusy}" in gantt_src
        or (
            "const canEditScheduleNow = canEditOrApproveNow && needsEtchQuarantine;" in gantt_src
            and "disabled={!canEditScheduleNow || hitlActionBusy}" in gantt_src
        )
    )


# ---------------- Category 4: Frontend-Backend Field Contract — Preview Banner & Schedule Schema Alignment ----------------


def test_round35_frontend_backend_preview_schema_and_plain_chinese_banner_contract(
    api_client: TestClient,
) -> None:
    """Verify /dispatch/preview returns every field rendered by DispatchGanttPanel displaySchedule and banners stay plain Chinese."""
    resp = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360, "wip_scenario_id": "peak_congestion"},
    )
    assert resp.status_code == 200
    sched = resp.json()["schedule"]
    for required_field in (
        "wip_scenario_id",
        "wip_scenario_label",
        "quarantined_chamber",
        "down_duration_min",
        "horizon_min",
        "chambers",
        "baseline_bars",
        "optimized_bars",
        "kpis",
        "solve_time_ms",
    ):
        assert required_field in sched, f"/dispatch/preview schedule missing '{required_field}'"

    gantt_src = _read_frontend("components/DispatchGanttPanel.jsx")
    for zh_token in (
        "只读负载试算预览",
        "返回待签批方案",
        "所见即所签护栏",
        "请先退出预览再签发",
        "工单已终态锁定，禁止切换负载试算以免覆写已签发记录",
    ):
        assert zh_token in gantt_src, f"DispatchGanttPanel.jsx missing plain-Chinese preview guard copy '{zh_token}'"


# ---------------- Category 5: Write -> Read-Back Closure — Preview Isolation Across HITL Approval Lifecycle ----------------


def test_round35_write_readback_preview_isolation_through_hitl_approval_finalization(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: running read-only previews (valid + invalid) never alters persisted v1 default schedule before/after approval."""
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, created = parse_sse_stream(r_stream.text)
    inc_id = created["incident_id"]
    orig_lots = len(created["schedule"]["optimized_bars"])
    assert created["version"] == 1
    assert created["schedule"]["wip_scenario_id"] == "default"

    # Run peak_congestion (24-lot), dual_chamber_down, and malformed 422 previews
    r_peak = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": created["quarantined_chamber"],
            "down_duration_min": created["schedule"]["down_duration_min"],
            "wip_scenario_id": "peak_congestion",
        },
    )
    assert r_peak.status_code == 200
    assert len(r_peak.json()["schedule"]["optimized_bars"]) > orig_lots

    r_bad = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": created["quarantined_chamber"],
            "extra_constraints": {"pm_windows": "invalid"},
        },
    )
    assert r_bad.status_code == 422

    # Read back before approval: persisted incident must remain strictly untouched (default, v1, original lot count)
    before_approve = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert before_approve["version"] == 1
    assert before_approve["schedule"]["wip_scenario_id"] == "default"
    assert len(before_approve["schedule"]["optimized_bars"]) == orig_lots

    # Approve persisted v1 -> read back finalized state
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "核对原 20 批待签批方案后签发"},
    )
    assert r_app.status_code == 200, r_app.text
    approved = r_app.json()
    assert approved["hitl_status"] == "approved"
    assert approved["version"] == 2

    finalized = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert finalized["hitl_status"] == "approved"
    assert finalized["version"] == 2
    assert finalized["schedule"]["wip_scenario_id"] == "default"
    assert len(finalized["schedule"]["optimized_bars"]) == orig_lots

    # Any post-finalization constraint edit must be rejected with 409 incident_already_finalized
    r_late = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后PM保养120分钟", "expected_version": 2},
    )
    assert r_late.status_code == 409
    assert r_late.json()["detail"]["code"] == "incident_already_finalized"
