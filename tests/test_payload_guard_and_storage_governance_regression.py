"""Persistent regression tests for FAB-19 (JSON payload caps & SQLite transactional terminal-state guards) and FAB-20 (SQLite storage telemetry & retention pruning governance)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import (
    IncidentAlreadyFinalizedError,
    OptimisticLockError,
    SQLiteSupervisorStore,
    get_sqlite_store,
)
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Bounded JSON RPC/Stream & Observability Storage Telemetry ----------------


def test_bounded_json_endpoints_and_observability_storage_happy_path(api_client: TestClient) -> None:
    """Normal JSON requests to /api/mcp/rpc & /api/supervisor/incidents/stream succeed and /api/observability exposes storage telemetry."""
    r_rpc = api_client.post(
        "/api/mcp/rpc",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )
    assert r_rpc.status_code == 200
    assert r_rpc.json()["result"]["tools"]

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    assert done_rec.get("incident_id")

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    storage = obs.get("storage")
    assert isinstance(storage, dict)
    assert storage["db_size_bytes"] > 0
    assert storage["total_size_bytes"] >= storage["db_size_bytes"]
    assert storage["total_size_mb"] >= 0.0
    assert storage["storage_budget_mb"] == 64.0
    assert storage["within_budget"] is True
    assert storage["tables"]["incidents"] >= 1
    assert storage["tables"]["incident_events"] >= 1
    assert storage["oldest_incident_at"] is not None
    assert storage["newest_incident_at"] is not None


# ---------------- Category 2: Boundary & Empty State ----------------


def test_empty_db_storage_telemetry_and_payload_boundary(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty DB returns zeroed storage row counts, dry-run prune returns 0 pruned, and exact byte limit boundary is respected."""
    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    storage = r_obs.json()["storage"]
    assert storage["tables"]["incidents"] == 0
    assert storage["tables"]["incident_events"] == 0
    assert storage["tables"]["audit_events"] == 0
    assert storage["oldest_incident_at"] is None
    assert storage["newest_incident_at"] is None

    r_dry = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
        json={"keep_recent_incidents": 10, "max_audit_events": 100, "dry_run": True},
    )
    assert r_dry.status_code == 200
    body = r_dry.json()
    assert body["ok"] is True
    assert body["dry_run"] is True
    assert body["pruned_incidents"] == 0
    assert body["pruned_audit_events"] == 0

    # Exact byte ceiling check via MAX_JSON_BODY_BYTES (minimum clamp 1024 bytes)
    monkeypatch.setenv("MAX_JSON_BODY_BYTES", "2048")
    small_payload = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"pad": "x" * 1200}})
    assert len(small_payload.encode("utf-8")) <= 2048
    r_ok = api_client.post(
        "/api/mcp/rpc",
        content=small_payload.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r_ok.status_code == 200

    over_payload = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {"pad": "x" * 2100}})
    assert len(over_payload.encode("utf-8")) > 2048
    r_over = api_client.post(
        "/api/mcp/rpc",
        content=over_payload.encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r_over.status_code == 413
    assert r_over.json()["detail"]["code"] == "payload_too_large"
    assert r_over.json()["detail"]["max_bytes"] == 2048


# ---------------- Category 3: Negative Paths — Oversized Payloads, TOCTOU Terminal Guards & RBAC/Demo Guards ----------------


def test_oversized_stream_custom_fixtures_and_malformed_json_rejected(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Oversized custom_fixtures on /api/supervisor/incidents/stream returns 413; malformed/non-object JSON returns 422."""
    monkeypatch.setenv("MAX_JSON_BODY_BYTES", "2048")
    huge_req = {
        "scenario_id": "SCEN-05",
        "transport_mode": "snapshot",
        "custom_fixtures": {"SCEN-05": {"blob": "A" * 3000}},
    }
    r_413 = api_client.post("/api/supervisor/incidents/stream", json=huge_req)
    assert r_413.status_code == 413
    assert r_413.json()["detail"]["code"] == "payload_too_large"

    # Malformed JSON on both endpoints -> 422
    r_bad_rpc = api_client.post(
        "/api/mcp/rpc",
        content=b"{not-valid-json",
        headers={"Content-Type": "application/json"},
    )
    assert r_bad_rpc.status_code == 422
    assert r_bad_rpc.json()["detail"]["code"] == "invalid_json_body"

    r_list_rpc = api_client.post(
        "/api/mcp/rpc",
        content=b"[1, 2, 3]",
        headers={"Content-Type": "application/json"},
    )
    assert r_list_rpc.status_code == 422
    assert r_list_rpc.json()["detail"]["code"] == "invalid_json_object"

    r_bad_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        content=b"{broken",
        headers={"Content-Type": "application/json"},
    )
    assert r_bad_stream.status_code == 422
    assert r_bad_stream.json()["detail"]["code"] == "invalid_json_body"


def test_sqlite_transactional_terminal_state_guard_prevents_toctou(tmp_path: Path) -> None:
    """Inside BEGIN IMMEDIATE, already-approved or already-rejected incidents reject mutations even when expected_version matches."""
    store = SQLiteSupervisorStore(tmp_path / "toctou_guard.db")
    inc_a = "INC-GUARD-APPROVED"
    inc_r = "INC-GUARD-REJECTED"
    for iid in (inc_a, inc_r):
        store.create_or_replace_incident(
            {
                "incident_id": iid,
                "scenario_id": "SCEN-05",
                "lot_id": "LOT-202612-01",
                "wafer_id": "LOT-202612-01-W01",
                "defect_pattern": "Edge-Ring",
                "transport_mode": "snapshot",
                "version": 1,
                "status": "awaiting_hitl",
                "hitl_status": "awaiting_hitl",
                "conflict_type": "CONFLICT_A_CONFOUNDER",
                "joint_confidence": 0.92,
            }
        )

    # Approve inc_a -> version becomes 2, hitl_status='approved'
    appr = store.finalize_approval_atomic(
        incident_id=inc_a,
        expected_version=1,
        committed_order={"ok": True, "order_id": "ORD-001"},
        reviewer_note="approved ok",
        actor_role="approver",
    )
    assert appr["version"] == 2
    assert appr["hitl_status"] == "approved"

    # Attempting any atomic mutation WITH matching version=2 must raise IncidentAlreadyFinalizedError
    with pytest.raises(IncidentAlreadyFinalizedError) as exc_c:
        store.update_incident_constraints_atomic(
            incident_id=inc_a,
            expected_version=2,
            new_constraints={"hot_lots": ["LOT-1"]},
            new_schedule={},
            parsed_summary="late edit",
            actor_role="approver",
        )
    assert exc_c.value.hitl_status == "approved"

    with pytest.raises(IncidentAlreadyFinalizedError):
        store.finalize_approval_atomic(
            incident_id=inc_a,
            expected_version=2,
            committed_order={"ok": True, "order_id": "ORD-DUP"},
            reviewer_note="dup approve",
            actor_role="approver",
        )

    with pytest.raises(IncidentAlreadyFinalizedError):
        store.finalize_rejection_atomic(
            incident_id=inc_a,
            expected_version=2,
            reject_category="wrong_arbitration",
            reviewer_note="late reject",
            actor_role="approver",
        )

    # Stale version=1 still raises OptimisticLockError
    with pytest.raises(OptimisticLockError):
        store.finalize_rejection_atomic(
            incident_id=inc_a,
            expected_version=1,
            reject_category="wrong_arbitration",
            reviewer_note="stale reject",
            actor_role="approver",
        )

    # Reject inc_r -> version becomes 2, hitl_status='rejected'
    rej = store.finalize_rejection_atomic(
        incident_id=inc_r,
        expected_version=1,
        reject_category="unrealistic_schedule",
        reviewer_note="rejected ok",
        actor_role="approver",
    )
    assert rej["version"] == 2
    assert rej["hitl_status"] == "rejected"

    with pytest.raises(IncidentAlreadyFinalizedError) as exc_r:
        store.finalize_approval_atomic(
            incident_id=inc_r,
            expected_version=2,
            committed_order={"ok": True},
            reviewer_note="approve after reject",
            actor_role="approver",
        )
    assert exc_r.value.hitl_status == "rejected"

    # Database remains uncorrupted: exactly 1 verified case (inc_a) and 1 pitfall case (inc_r)
    assert len(store.list_verified_cases()) == 1
    assert len(store.export_bad_cases()) == 1


def test_storage_prune_rbac_and_demo_delete_guard(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/admin/storage/prune enforces admin RBAC, admin API key, and DEMO_PROTECT_DELETE=1."""
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "secret-admin-key")

    for hdrs in ({"X-Role": "viewer"}, {"X-Role": "approver"}, {"X-Role": "admin"}):
        r_forbid = api_client.post(
            "/api/admin/storage/prune",
            headers=hdrs,
            json={"keep_recent_incidents": 10, "dry_run": False},
        )
        assert r_forbid.status_code == 403

    monkeypatch.setenv("DEMO_PROTECT_DELETE", "1")
    r_demo_block = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "admin", "X-API-Key": "secret-admin-key"},
        json={"keep_recent_incidents": 10, "dry_run": False},
    )
    assert r_demo_block.status_code == 403
    assert r_demo_block.json()["detail"]["code"] == "demo_protected"

    # Dry-run preview remains allowed for authenticated admin even under DEMO_PROTECT_DELETE=1
    r_demo_dry = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "admin", "X-API-Key": "secret-admin-key"},
        json={"keep_recent_incidents": 10, "dry_run": True},
    )
    assert r_demo_dry.status_code == 200
    assert r_demo_dry.json()["dry_run"] is True


# ---------------- Category 4: Frontend-Backend Storage Telemetry Contract ----------------


def test_protocol_view_storage_telemetry_contract() -> None:
    """ProtocolAndEvalView consumes obs.storage total_size_mb and table counts without raw JSON leaks."""
    src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    assert "obs.storage" in src
    assert "total_size_mb" in src
    assert "storage_budget_mb" in src
    assert "SQLite {storageTotalMb.toFixed(2)} MB" in src


# ---------------- Category 5: Write -> Prune -> Read-Back Closure ----------------


def test_storage_prune_write_then_readback_preserves_verified_and_pitfall_memory(
    api_client: TestClient,
) -> None:
    """Write -> Prune -> Read-Back: old unprotected incidents are pruned while verified & pitfall linked incidents and flywheel cases stay intact."""
    store = get_sqlite_store()
    created_ids = []
    for idx in range(8):
        iid = f"INC-RETENTION-{idx:02d}"
        store.create_or_replace_incident(
            {
                "incident_id": iid,
                "scenario_id": "SCEN-05",
                "lot_id": f"LOT-RET-{idx:02d}",
                "wafer_id": f"LOT-RET-{idx:02d}-W01",
                "defect_pattern": "Edge-Ring",
                "transport_mode": "snapshot",
                "version": 1,
                "status": "awaiting_hitl",
                "hitl_status": "awaiting_hitl",
                "conflict_type": "CONFLICT_A_CONFOUNDER",
                "joint_confidence": 0.91,
            }
        )
        store.append_incident_event(iid, 1, "agent_report", {"seq": 1, "idx": idx})
        created_ids.append(iid)

    # Approve oldest incident (00) and reject second-oldest (01) so both become protected flywheel cases
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{created_ids[0]}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "keep verified"},
    )
    assert r_appr.status_code == 200
    r_rej = api_client.post(
        f"/api/supervisor/incidents/{created_ids[1]}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "keep pitfall",
        },
    )
    assert r_rej.status_code == 200

    # Seed extra audit events to verify audit retention trimming
    for i in range(60):
        store.record_audit_event(actor_role="admin", action="synthetic_probe", detail={"n": i})

    # Dry-run first: should propose pruning 1 unprotected old incident (index 02) when keeping 5 recent (03..07) + 2 protected (00, 01)
    r_dry = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
        json={"keep_recent_incidents": 5, "max_audit_events": 50, "dry_run": True},
    )
    assert r_dry.status_code == 200
    dry = r_dry.json()
    assert dry["pruned_incidents"] == 1
    assert dry["pruned_incident_events"] == 1
    assert dry["protected_case_incidents"] == 2
    assert dry["pruned_audit_events"] >= 10

    # Execute actual prune
    r_prune = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
        json={"keep_recent_incidents": 5, "max_audit_events": 50, "dry_run": False},
    )
    assert r_prune.status_code == 200
    pruned = r_prune.json()
    assert pruned["ok"] is True
    assert pruned["dry_run"] is False
    assert pruned["pruned_incidents"] == 1
    assert pruned["pruned_incident_events"] == 1
    assert pruned["protected_case_incidents"] == 2

    # Read-Back closure: index 02 is gone; protected 00 & 01 and recent 03..07 still exist; cases intact; audit logged
    assert api_client.get(f"/api/supervisor/incidents/{created_ids[2]}").status_code == 404
    assert api_client.get(f"/api/supervisor/incidents/{created_ids[0]}").status_code == 200
    assert api_client.get(f"/api/supervisor/incidents/{created_ids[1]}").status_code == 200
    assert api_client.get(f"/api/supervisor/incidents/{created_ids[7]}").status_code == 200

    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    assert r_cases.json()["verified_count"] == 1
    assert r_cases.json()["pitfall_count"] == 1

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs_storage = r_obs.json()["storage"]
    assert obs_storage["tables"]["incidents"] == 7
    assert obs_storage["tables"]["audit_events"] == 51  # 50 kept + 1 storage_retention_prune audit event

    audits = store.list_audit_events(limit=5)
    assert any(a["action"] == "storage_retention_prune" for a in audits)
