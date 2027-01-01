from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app.bff_proxy import _should_inject_fdc_admin_key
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


def _create_incident(api_client: TestClient, scenario_id: str) -> Dict[str, Any]:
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


def _seed_sim_incident(
    store: SQLiteSupervisorStore,
    *,
    incident_id: str,
    scenario_id: str = "SIM-20270101-A1",
    pitfall_id: str | None = None,
) -> None:
    arb: Dict[str, Any] = {
        "status": "resolved",
        "primary_root": {"tool_id": "ETCH-01", "chamber_id": "CH-B", "step_id": "ETCH_MAIN"},
        "confidence": 0.91,
    }
    if pitfall_id:
        arb["pitfall_warnings"] = [{"pitfall_id": pitfall_id, "reviewer_note": "sim warning"}]
    store.create_or_replace_incident(
        {
            "incident_id": incident_id,
            "scenario_id": scenario_id,
            "lot_id": "LOT-SIM-99",
            "wafer_id": "LOT-SIM-99_W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "is_simulated": True,
            "conflict_type": "CONFLICT_A_CHALLENGE",
            "quarantined_chamber": "ETCH-01:CH-B",
            "wip_scenario_id": "default",
            "arbitration": arb,
            "blast_radius": {
                "affected_lot_count": 3,
                "affected_wafer_count": 75,
                "hold_lots": ["LOT-SIM-99", "LOT-SIM-98", "LOT-SIM-97"],
            },
            "schedule": {
                "ok": True,
                "quarantined_chamber": "ETCH-01:CH-B",
                "kpis": {"q_time_rescued_wafers": 50, "q_time_rescued_lots": 2},
                "optimized_bars": [{"lot_id": "LOT-SIM-99"}],
            },
        }
    )


# ---------------- Category 1: Happy Path ----------------


def test_round66_happy_path_bff_key_injection_and_prod_ledger_accounting(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-77 & FAB-75 Happy Path:
    - Authorized PUT /api/fdc/api/settings (with SUPERVISOR_ADMIN_KEY) injects FDC_ADMIN_API_KEY.
    - Authorized POST /api/fdc/api/analyses/{id}/promote-case (with SUPERVISOR_APPROVER_KEY) injects FDC_ADMIN_API_KEY.
    - Production SCEN-05 approval updates production ledger KPIs and returns sandbox_isolated=False.
    """
    import app.bff_proxy as bff_mod

    captured: List[Dict[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "method": request.method,
                "path": request.url.path,
                "x_api_key": request.headers.get("x-api-key", ""),
            }
        )
        return httpx.Response(200, json={"ok": True})

    fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(bff_mod, "get_bff_http_client", lambda: fake_client)
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-secret-66")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "sup-admin-66")
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "sup-approver-66")

    r_put = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin", "X-API-Key": "sup-admin-66"},
        json={"z_threshold": 3.0},
    )
    assert r_put.status_code == 200, r_put.text

    r_prom = api_client.post(
        "/api/fdc/api/analyses/ana-66/promote-case",
        headers={"X-Role": "approver", "X-API-Key": "sup-approver-66"},
        json={"title": "verified case"},
    )
    assert r_prom.status_code == 200, r_prom.text

    assert len(captured) == 2
    assert captured[0]["x_api_key"] == "fdc-secret-66"
    assert captured[1]["x_api_key"] == "fdc-secret-66"

    # Production incident updates production ledger KPIs cleanly
    monkeypatch.delenv("SUPERVISOR_ADMIN_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_APPROVER_KEY", raising=False)

    rec = _create_incident(api_client, "SCEN-05")
    assert rec["sandbox_isolated"] is False
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{rec['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": rec["version"], "reviewer_note": "正式工单签发"},
    )
    assert r_appr.status_code == 200, r_appr.text
    assert r_appr.json()["sandbox_isolated"] is False

    r_list = api_client.get("/api/supervisor/incidents")
    assert r_list.status_code == 200
    summary = r_list.json()["ledger_summary"]
    assert summary["total_incidents"] == 1
    assert summary["approved_count"] == 1
    assert summary["simulated_incidents_count"] == 0


# ---------------- Category 2: Boundary & Empty State ----------------


def test_round66_boundary_key_gate_matrix_and_ledger_sim_separation(
    tmp_path: Path,
) -> None:
    """FAB-77 & FAB-75 Boundary:
    - _should_inject_fdc_admin_key strictly differentiates PUT api/settings vs POST promote-case.
    - Empty DB and SIM-only DB keep all production ledger KPIs and flywheel pitfall hits at 0.
    """
    cfg_none = SimpleNamespace(supervisor_admin_key="", supervisor_approver_key="")
    cfg_admin_only = SimpleNamespace(supervisor_admin_key="adm", supervisor_approver_key="")
    cfg_approver_only = SimpleNamespace(supervisor_admin_key="", supervisor_approver_key="appr")
    cfg_both = SimpleNamespace(supervisor_admin_key="adm", supervisor_approver_key="appr")

    # PUT api/settings requires admin OR approver key
    assert _should_inject_fdc_admin_key("PUT", "api/settings", cfg_none) is False
    assert _should_inject_fdc_admin_key("PUT", "api/settings", cfg_admin_only) is True
    assert _should_inject_fdc_admin_key("PUT", "api/settings", cfg_approver_only) is True
    assert _should_inject_fdc_admin_key("PUT", "api/settings", cfg_both) is True

    # POST promote-case requires approver key specifically (admin-only leaves approver anonymous!)
    assert _should_inject_fdc_admin_key("POST", "api/analyses/a1/promote-case", cfg_none) is False
    assert _should_inject_fdc_admin_key("POST", "api/analyses/a1/promote-case", cfg_admin_only) is False
    assert _should_inject_fdc_admin_key("POST", "api/analyses/a1/promote-case", cfg_approver_only) is True
    assert _should_inject_fdc_admin_key("POST", "api/analyses/a1/promote-case", cfg_both) is True

    # Read-only routes never inject
    assert _should_inject_fdc_admin_key("GET", "api/settings", cfg_both) is False

    # Empty & SIM-only store isolation
    store = SQLiteSupervisorStore(tmp_path / "sim_boundary.db")
    empty_summary = store.get_incidents_ledger_summary()
    assert empty_summary["total_incidents"] == 0
    assert empty_summary["simulated_incidents_count"] == 0

    _seed_sim_incident(store, incident_id="INC-SIM-BOUNDARY-1", pitfall_id="PIT-PROD-001")
    sim_only_summary = store.get_incidents_ledger_summary()
    assert sim_only_summary["total_incidents"] == 0
    assert sim_only_summary["awaiting_hitl_count"] == 0
    assert sim_only_summary["simulated_incidents_count"] == 1

    obs = store.get_observability_stats(daily_limit=100)
    assert obs["memory_flywheel"]["total_pitfall_hits"] == 0
    assert obs["memory_flywheel"]["pitfall_injected_incidents_count"] == 0


# ---------------- Category 3: Negative & Misuse ----------------


def test_round66_negative_admin_only_no_anonymous_fdc_key_injection(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-77 Negative:
    When ONLY SUPERVISOR_ADMIN_KEY is configured (SUPERVISOR_APPROVER_KEY is empty),
    an anonymous POST /api/fdc/api/analyses/{id}/promote-case MUST NOT receive FDC_ADMIN_API_KEY.
    """
    import app.bff_proxy as bff_mod

    captured_headers: List[Dict[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_headers.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(401, json={"detail": "fdc_admin_key_required"})

    fake_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(bff_mod, "get_bff_http_client", lambda: fake_client)
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-secret-must-not-leak")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "sup-admin-only")
    monkeypatch.delenv("SUPERVISOR_APPROVER_KEY", raising=False)

    # Anonymous request (no X-Role, no X-API-Key) to promote-case
    r_anon = api_client.post(
        "/api/fdc/api/analyses/ana-anon/promote-case",
        json={"title": "anonymous attempt"},
    )
    assert r_anon.status_code == 401
    assert len(captured_headers) == 1
    assert "x-api-key" not in captured_headers[0], (
        "Anonymous promote-case must NOT receive FDC_ADMIN_API_KEY when SUPERVISOR_APPROVER_KEY is unset!"
    )

    # Even if client tries to smuggle its own x-api-key, BFF strips it and still does NOT inject FDC_ADMIN_API_KEY
    r_smuggle = api_client.post(
        "/api/fdc/api/analyses/ana-smuggle/promote-case",
        headers={"X-API-Key": "attacker-forged-key"},
        json={"title": "smuggle attempt"},
    )
    assert r_smuggle.status_code == 401
    assert len(captured_headers) == 2
    assert "x-api-key" not in captured_headers[1]


# ---------------- Category 4: Frontend-Backend Contract ----------------


def test_round66_contract_frontend_sandbox_receipt_and_reset_cleanup() -> None:
    """FAB-75 Contract:
    Verify App.jsx, DispatchGanttPanel.jsx, ClosureLedgerPanel.jsx, and PipelineStatusBar.jsx
    propagate sandbox_isolated, avoid forging PITFALL-LOGGED for sandbox rejections,
    and clean up terminal SIM-* incidents on sandbox reset.
    """
    app_jsx = (ROOT_DIR / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    gantt_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    ledger_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "ClosureLedgerPanel.jsx").read_text(encoding="utf-8")
    bar_jsx = (ROOT_DIR / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")

    # App.jsx propagates sandbox_isolated, skips optimistic ledgerSummary increment for SIM-*, and cleans terminal SIM-* on reset
    assert "sandbox_isolated: isSimRec" in app_jsx
    assert "sandbox_isolated: isSimDecision" in app_jsx
    assert 'if (!prev || typeof prev !== "object" || isSimDecision) return prev;' in app_jsx
    assert "!approvalReceipt?.case_memory_id" in app_jsx
    assert "!approvalReceipt?.pitfall_id" in app_jsx
    assert 'hitlStatus !== "approved" &&\n                hitlStatus !== "rejected"' not in app_jsx

    # Three UI components distinguish sandbox-isolated rejections from production PITFALL-LOGGED
    for name, src in (
        ("DispatchGanttPanel.jsx", gantt_jsx),
        ("ClosureLedgerPanel.jsx", ledger_jsx),
        ("PipelineStatusBar.jsx", bar_jsx),
    ):
        assert "isSandboxIsolated" in src, f"{name} missing isSandboxIsolated"
        assert "isSandboxRejected" in src, f"{name} missing isSandboxRejected"
        assert 'isSandboxIsolated ? "" : "PITFALL-LOGGED"' in src, f"{name} still hardcodes PITFALL-LOGGED for sandbox"
        assert "沙箱隔离" in src, f"{name} missing honest sandbox-isolated archive copy"


# ---------------- Category 5: Write -> Read-Back Closed Loop ----------------


def test_round66_write_readback_sim_reject_approve_isolation_and_reset_purge(
    api_client: TestClient,
) -> None:
    """FAB-75 Write -> Read-Back:
    1) Create two SIM-* incidents (with pitfall_warnings), approve one and reject the other.
    2) Verify GET /incidents/{id} exposes sandbox_isolated=True & pitfall_id=None.
    3) Verify GET /api/supervisor/incidents ledger_summary & GET /api/observability memory_flywheel
       show ZERO production pollution while tracking simulated_incidents_count=2.
    4) Clear simulation sandbox and verify both terminal SIM-* incidents return 404 (no ghost records).
    """
    from app.db.sqlite_store import get_sqlite_store

    store = get_sqlite_store()
    _seed_sim_incident(store, incident_id="INC-SIM-RB-APPROVE", scenario_id="SIM-20270101-B1", pitfall_id="PIT-PROD-99")
    _seed_sim_incident(store, incident_id="INC-SIM-RB-REJECT", scenario_id="SIM-20270101-B2", pitfall_id="PIT-PROD-99")

    # Approve SIM-1
    r_app = api_client.post(
        "/api/supervisor/incidents/INC-SIM-RB-APPROVE/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "sim approve"},
    )
    assert r_app.status_code == 200, r_app.text
    assert r_app.json()["sandbox_isolated"] is True
    assert r_app.json()["case_memory_id"] is None

    # Reject SIM-2
    r_rej = api_client.post(
        "/api/supervisor/incidents/INC-SIM-RB-REJECT/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "sim reject",
        },
    )
    assert r_rej.status_code == 200, r_rej.text
    assert r_rej.json()["sandbox_isolated"] is True
    assert r_rej.json()["pitfall_id"] is None

    # Read-back GET /incidents/{id}
    r_get_rej = api_client.get("/api/supervisor/incidents/INC-SIM-RB-REJECT")
    assert r_get_rej.status_code == 200
    assert r_get_rej.json()["sandbox_isolated"] is True
    assert r_get_rej.json()["pitfall_id"] is None

    # Read-back production ledger_summary & flywheel observability -> ZERO pollution
    r_list = api_client.get("/api/supervisor/incidents")
    assert r_list.status_code == 200
    ledger = r_list.json()["ledger_summary"]
    assert ledger["total_incidents"] == 0
    assert ledger["approved_count"] == 0
    assert ledger["rejected_count"] == 0
    assert ledger["approved_hold_lots"] == 0
    assert ledger["approved_rescued_wafers"] == 0
    assert ledger["verified_cases_count"] == 0
    assert ledger["pitfall_cases_count"] == 0
    assert ledger["simulated_incidents_count"] == 2

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    fw = r_obs.json()["memory_flywheel"]
    assert fw["total_pitfall_hits"] == 0
    assert fw["pitfall_injected_incidents_count"] == 0
    assert fw["simulated_incidents_count"] == 2

    # Reset simulation sandbox -> both terminal SIM-* incidents physically removed (404)
    cleared = store.clear_sim_scenarios()
    assert cleared["removed_incidents"] == 2
    assert api_client.get("/api/supervisor/incidents/INC-SIM-RB-APPROVE").status_code == 404
    assert api_client.get("/api/supervisor/incidents/INC-SIM-RB-REJECT").status_code == 404

    r_list_after = api_client.get("/api/supervisor/incidents")
    assert r_list_after.json()["ledger_summary"]["simulated_incidents_count"] == 0
