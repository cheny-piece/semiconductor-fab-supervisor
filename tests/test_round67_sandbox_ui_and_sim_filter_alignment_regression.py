from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteSupervisorStore


ROOT_DIR = Path(__file__).resolve().parent.parent


def _parse_sse_events(raw_text: str) -> List[Dict[str, Any]]:
    import json

    events: List[Dict[str, Any]] = []
    for block in raw_text.split("\n\n"):
        lines = [line for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        ev_name = ""
        data_lines: List[str] = []
        for line in lines:
            if line.startswith("event:"):
                ev_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            try:
                payload = json.loads("\n".join(data_lines))
            except Exception:
                payload = {"raw": "\n".join(data_lines)}
            if isinstance(payload, dict):
                payload.setdefault("_event", ev_name)
                events.append(payload)
    return events


def _create_prod_incident(api_client: TestClient, scenario_id: str = "SCEN-05") -> Dict[str, Any]:
    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": scenario_id, "transport_mode": "snapshot", "detection_source": "auto"},
    )
    assert resp.status_code == 200, resp.text
    events = _parse_sse_events(resp.text)
    done_ev = next((e for e in events if e.get("_event") == "done" or e.get("event") == "done"), None)
    assert done_ev is not None, f"Missing done event for {scenario_id}"
    inc_id = done_ev["incident_id"]
    rec_resp = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert rec_resp.status_code == 200, rec_resp.text
    return rec_resp.json()


def _seed_incident(
    store: SQLiteSupervisorStore,
    *,
    incident_id: str,
    scenario_id: str,
    is_simulated: bool,
    latency_ms: float = 120.0,
    status: str = "awaiting_hitl",
    hitl_status: str = "pending",
) -> None:
    store.create_or_replace_incident(
        {
            "incident_id": incident_id,
            "scenario_id": scenario_id,
            "lot_id": f"LOT-{scenario_id}",
            "wafer_id": f"LOT-{scenario_id}_W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": status,
            "hitl_status": hitl_status,
            "is_simulated": is_simulated,
            "latency_ms": latency_ms,
            "conflict_type": "CONFLICT_A_CONFOUNDER",
            "quarantined_chamber": "ETCH-01:CH-B",
            "wip_scenario_id": "default",
            "arbitration": {
                "status": "resolved",
                "primary_root": {"tool_id": "ETCH-01", "chamber_id": "CH-B", "step_id": "ETCH_MAIN"},
                "confidence": 0.91,
            },
            "blast_radius": {
                "affected_lot_count": 3,
                "affected_wafer_count": 75,
                "hold_lots": ["LOT-A", "LOT-B", "LOT-C"],
            },
            "schedule": {
                "ok": True,
                "quarantined_chamber": "ETCH-01:CH-B",
                "kpis": {"q_time_rescued_wafers": 50, "q_time_rescued_lots": 2},
                "optimized_bars": [{"lot_id": "LOT-A"}],
            },
        }
    )


# ---------------- Category 1: Happy Path ----------------


def test_round67_happy_path_prod_list_and_observability_latency_isolation(
    api_client: TestClient,
) -> None:
    """FAB-79 Happy Path:
    - GET /api/supervisor/incidents?is_simulated=false returns only production incidents.
    - GET /api/supervisor/incidents?is_simulated=true returns only simulated incidents.
    - GET /api/observability excludes simulated incidents from recent_trends & latency_summary.
    """
    from app.db.sqlite_store import get_sqlite_store

    store = get_sqlite_store()
    _seed_incident(
        store,
        incident_id="INC-PROD-R67-1",
        scenario_id="SCEN-05",
        is_simulated=False,
        latency_ms=125.0,
    )
    _seed_incident(
        store,
        incident_id="INC-SIM-R67-1",
        scenario_id="SIM-20270101-H1",
        is_simulated=True,
        latency_ms=9876.5,
    )

    r_prod = api_client.get("/api/supervisor/incidents?summary=true&is_simulated=false")
    assert r_prod.status_code == 200, r_prod.text
    d_prod = r_prod.json()
    assert d_prod["total_matched"] == 1
    assert [i["incident_id"] for i in d_prod["incidents"]] == ["INC-PROD-R67-1"]

    r_sim = api_client.get("/api/supervisor/incidents?summary=true&is_simulated=true")
    assert r_sim.status_code == 200, r_sim.text
    d_sim = r_sim.json()
    assert d_sim["total_matched"] == 1
    assert [i["incident_id"] for i in d_sim["incidents"]] == ["INC-SIM-R67-1"]

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200, r_obs.text
    obs = r_obs.json()
    assert obs["latency_summary"]["avg_latency_ms"] == 125.0
    assert obs["latency_summary"]["p95_latency_ms"] == 125.0
    assert obs["latency_summary"]["sample_count"] == 1
    assert [t["incident_id"] for t in obs["recent_incidents"]] == ["INC-PROD-R67-1"]
    assert obs["memory_flywheel"]["simulated_incidents_count"] == 1


# ---------------- Category 2: Boundary & Empty State ----------------


def test_round67_boundary_sim_only_and_legacy_sim_prefix_isolation(tmp_path: Path) -> None:
    """FAB-79 Boundary:
    - When DB has only simulated incidents (including a legacy SIM-* row with is_simulated=0),
      production filters and observability latency/trends remain strictly empty (0.0 ms).
    """
    store = SQLiteSupervisorStore(tmp_path / "r67_boundary.db")
    _seed_incident(
        store,
        incident_id="INC-SIM-FLAG-1",
        scenario_id="SIM-20270101-B1",
        is_simulated=True,
        latency_ms=4200.0,
    )
    _seed_incident(
        store,
        incident_id="INC-SIM-LEGACY-0",
        scenario_id="SIM-LEGACY-01",
        is_simulated=False,  # Legacy row where flag was 0 but scenario_id has SIM- prefix
        latency_ms=8400.0,
    )

    assert store.count_incidents(is_simulated=False) == 0
    assert store.list_incidents_summary(is_simulated=False) == []
    assert store.count_incidents(is_simulated=True) == 2
    assert len(store.list_incidents_summary(is_simulated=True)) == 2

    obs = store.get_observability_stats(daily_limit=100)
    assert obs["recent_incidents"] == []
    assert obs["latency_summary"]["sample_count"] == 0
    assert obs["latency_summary"]["avg_latency_ms"] == 0.0
    assert obs["latency_summary"]["p95_latency_ms"] == 0.0
    assert obs["routing_breakdown"] == {}
    assert obs["conflict_stats"] == {}
    assert obs["memory_flywheel"]["simulated_incidents_count"] == 2


# ---------------- Category 3: Negative & Misuse ----------------


def test_round67_negative_sim_pending_never_leaks_into_prod_pending_queue(
    api_client: TestClient,
) -> None:
    """FAB-79 Negative:
    When 0 production incidents are awaiting HITL but SIM-* pending incidents exist,
    status=awaiting_hitl&is_simulated=false returns 0 items and ledger awaiting_hitl_count == 0.
    """
    from app.db.sqlite_store import get_sqlite_store

    store = get_sqlite_store()
    _seed_incident(
        store,
        incident_id="INC-PROD-APPR-1",
        scenario_id="SCEN-05",
        is_simulated=False,
        status="approved",
        hitl_status="approved",
    )
    _seed_incident(
        store,
        incident_id="INC-SIM-PEND-1",
        scenario_id="SIM-20270101-P1",
        is_simulated=True,
        status="awaiting_hitl",
        hitl_status="pending",
    )
    _seed_incident(
        store,
        incident_id="INC-SIM-PEND-2",
        scenario_id="SIM-20270101-P2",
        is_simulated=True,
        status="awaiting_hitl",
        hitl_status="pending",
    )

    resp = api_client.get("/api/supervisor/incidents?summary=true&status=awaiting_hitl&is_simulated=false&limit=5")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["incidents"] == []
    assert payload["total_matched"] == 0
    assert payload["ledger_summary"]["awaiting_hitl_count"] == 0
    assert payload["ledger_summary"]["approved_count"] == 1
    assert payload["ledger_summary"]["simulated_incidents_count"] == 2


# ---------------- Category 4: Frontend-Backend Contract ----------------


def test_round67_contract_sandbox_ui_four_points_and_sim_filter_alignment() -> None:
    """FAB-78 & FAB-79 Frontend Contract:
    Verify all 4 sandbox_isolated UI points (DispatchGanttPanel, ArbitrationSwimlane,
    PipelineStatusBar, ClosureLedgerPanel) and is_simulated=false alignment across App & Ledger.
    """
    app_jsx = (ROOT_DIR / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    gantt_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    swim_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    bar_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    ledger_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "ClosureLedgerPanel.jsx").read_text(encoding="utf-8")

    # 1. DispatchGanttPanel left HITL rejection card handles isSandboxRejected cleanly
    assert 'isSandboxRejected ? "已驳回仿真提案（沙箱隔离归档）" : "已驳回方案并写入避坑飞轮库"' in gantt_jsx
    assert 'isSandboxRejected ? "沙箱隔离" : committedPitfallId' in gantt_jsx
    assert "onOpenKnowledge && !isSandboxRejected" in gantt_jsx
    assert "{!isSandboxRejected && (" in gantt_jsx

    # 2. ArbitrationSwimlane Stage 2 closure card consumes sandbox_isolated and prevents "剩 0 单"
    assert "isStage2SandboxIsolated" in swim_jsx
    assert "isStage2SandboxRejected" in swim_jsx
    assert 'isStage2SandboxIsolated ? "" : "PITFALL-LOGGED"' in swim_jsx
    assert 'approvalReceipt?.pitfall_id || "PITFALL-LOGGED"' not in swim_jsx
    assert "pendingCount > 0 && hasNextPending && onOpenNextPending" in swim_jsx

    # 3. PipelineStatusBar step 3 title distinguishes sandbox rejection
    assert 'isSandboxRejected\n          ? "已驳回·沙箱隔离"\n          : "已驳回入避坑库"' in bar_jsx

    # 4. ClosureLedgerPanel table row distinguishes sandbox rejection & exposes "实测注入" filter tab
    assert '{isSim ? "仿真沙箱隔离归档" : "已写入避坑飞轮库"}' in ledger_jsx
    assert '{ id: "sim", label: "实测注入" }' in ledger_jsx
    assert "isSimulatedRow" in ledger_jsx

    # 5. App.jsx aligns default list, filtered queries, and nextPendingIncident to is_simulated=false
    assert "function isSimulatedIncident(inc)" in app_jsx
    assert "/api/supervisor/incidents?summary=true&is_simulated=false&limit=20" in app_jsx
    assert 'qs.set("is_simulated", "false");' in app_jsx
    assert "!isSimulatedIncident(inc)" in app_jsx
    assert "status=awaiting_hitl&is_simulated=false&limit=5" in app_jsx


# ---------------- Category 5: Write -> Read-Back Closure ----------------


def test_round67_write_readback_sim_reject_and_prod_approve_kpi_list_parity(
    api_client: TestClient,
) -> None:
    """FAB-78 & FAB-79 Write -> Read-Back:
    - Approve 1 production incident and reject 1 simulated incident.
    - Verify production filtered lists (approved / rejected) match ledger_summary counts 1:1.
    - Verify simulated incident appears under is_simulated=true with sandbox_isolated=True and pitfall_id=None.
    """
    from app.db.sqlite_store import get_sqlite_store

    prod = _create_prod_incident(api_client, "SCEN-05")
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{prod['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": prod["version"], "reviewer_note": "正式签发"},
    )
    assert r_appr.status_code == 200, r_appr.text

    store = get_sqlite_store()
    _seed_incident(
        store,
        incident_id="INC-SIM-RB-67",
        scenario_id="SIM-20270101-RB",
        is_simulated=True,
        latency_ms=3333.0,
    )
    r_rej = api_client.post(
        "/api/supervisor/incidents/INC-SIM-RB-67/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "演练驳回测试",
        },
    )
    assert r_rej.status_code == 200, r_rej.text
    rej_body = r_rej.json()
    assert rej_body["sandbox_isolated"] is True
    assert rej_body["pitfall_id"] is None

    # Read-back production approved list == ledger_summary.approved_count
    r_list_appr = api_client.get("/api/supervisor/incidents?summary=true&status=approved&is_simulated=false")
    assert r_list_appr.status_code == 200
    d_appr = r_list_appr.json()
    assert d_appr["total_matched"] == 1
    assert d_appr["ledger_summary"]["approved_count"] == 1

    # Read-back production rejected list == ledger_summary.rejected_count == 0
    r_list_rej = api_client.get("/api/supervisor/incidents?summary=true&status=rejected&is_simulated=false")
    assert r_list_rej.status_code == 200
    d_rej = r_list_rej.json()
    assert d_rej["total_matched"] == 0
    assert d_rej["ledger_summary"]["rejected_count"] == 0

    # Read-back simulated list contains rejected SIM incident
    r_list_sim = api_client.get("/api/supervisor/incidents?summary=true&is_simulated=true")
    assert r_list_sim.status_code == 200
    d_sim = r_list_sim.json()
    assert d_sim["total_matched"] == 1
    assert d_sim["ledger_summary"]["simulated_incidents_count"] == 1
    assert d_sim["incidents"][0]["incident_id"] == "INC-SIM-RB-67"
    assert d_sim["incidents"][0]["hitl_status"] == "rejected"

    # Read-back single SIM incident preserves sandbox_isolated=True & pitfall_id=None
    r_get_sim = api_client.get("/api/supervisor/incidents/INC-SIM-RB-67")
    assert r_get_sim.status_code == 200
    sim_rec = r_get_sim.json()
    assert sim_rec["sandbox_isolated"] is True
    assert sim_rec["pitfall_id"] is None
