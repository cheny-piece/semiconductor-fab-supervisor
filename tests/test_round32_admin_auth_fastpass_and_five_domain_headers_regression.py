"""Persistent 5-category regression tests for Round 32 (FAB-44, FAB-45, FAB-46).

Covers:
1. Happy Path: When SUPERVISOR_APPROVER_KEY is configured and SUPERVISOR_ADMIN_KEY is empty,
   admin endpoints enforce SUPERVISOR_APPROVER_KEY (and accept valid key); escalated_human_council
   remains rejectable to feed the M2 bad-case flywheel.
2. Boundaries & Storage-Layer Guards: SQLiteSupervisorStore enforces IncidentStateNotAllowedError
   inside BEGIN IMMEDIATE transactions for fast_pass_normal / escalated_human_council; open_demo
   (both keys empty) preserves admin_key_required=False backward compatibility.
3. Negative & Misuse: Blocks unauthenticated/wrong-key X-Role: admin privilege escalation across
   all 3 admin routes when only SUPERVISOR_APPROVER_KEY is set; blocks fast_pass_normal rejection
   with 422 rejection_not_allowed (zero pitfall_cases pollution).
4. Frontend-Backend Auth Contract: All 7 mutating fetch calls across UnifiedKnowledgeCenter,
   YmsWorkbenchView, and FdcWorkbenchView wire buildApproverHeaders(), unmount AbortControllers
   are cleaned up, SimInjectorModal syncs approver key on open, and BFF mutation RBAC enforces key.
5. Write -> Read-Back Closure: SCEN-01 (fast_pass_normal) reject is blocked with 0 pitfalls on
   read-back; SCEN-23 (escalated_human_council) reject succeeds and is visible via knowledge/cases.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import IncidentStateNotAllowedError, SQLiteSupervisorStore
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Controlled Key Admin Fallback & Open Demo Compat ----------------


def test_round32_happy_path_approver_only_mode_secures_admin_and_reports_auth_mode(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed an incident first (open demo)
    r_s = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-10"})
    assert r_s.status_code == 200
    _, rec = parse_sse_stream(r_s.text)
    inc_id = rec["incident_id"]

    # Configure ONLY SUPERVISOR_APPROVER_KEY (leave SUPERVISOR_ADMIN_KEY empty)
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-only-secret-32")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    monkeypatch.setenv("DEMO_PROTECT_DELETE", "0")

    health = api_client.get("/health").json()
    assert health["auth_mode"] == {
        "mode": "approver_key_required",
        "approver_key_required": True,
        "admin_key_required": True,
        "distinct_admin_key_required": False,
        "default_role_when_omitted": "viewer",
    }

    # Valid X-Role: admin + matching SUPERVISOR_APPROVER_KEY succeeds across all 3 admin endpoints
    hdrs = {"X-Role": "admin", "X-API-Key": "appr-only-secret-32"}
    r_quota = api_client.post("/api/admin/quota/reset", headers=hdrs)
    assert r_quota.status_code == 200, r_quota.text
    assert r_quota.json()["ok"] is True

    r_prune = api_client.post(
        "/api/admin/storage/prune",
        headers=hdrs,
        json={"keep_recent_incidents": 50, "max_audit_events": 500, "dry_run": True},
    )
    assert r_prune.status_code == 200, r_prune.text
    assert r_prune.json()["ok"] is True

    r_del = api_client.delete(f"/api/supervisor/incidents/{inc_id}", headers=hdrs)
    assert r_del.status_code == 200, r_del.text
    assert r_del.json()["deleted_incident_id"] == inc_id


# ---------------- Category 2: Boundaries — Storage State-Machine Guard & Open Demo Compat ----------------


def test_round32_boundaries_sqlite_state_machine_guards_and_open_demo_compat(
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) When both keys are empty, open_demo reports admin_key_required=False and allows admin without key
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    h_open = api_client.get("/health").json()
    assert h_open["auth_mode"] == {
        "mode": "open_demo",
        "approver_key_required": False,
        "admin_key_required": False,
        "distinct_admin_key_required": False,
        "default_role_when_omitted": "approver",
    }
    assert api_client.post("/api/admin/quota/reset", headers={"X-Role": "admin"}).status_code == 200

    # 2) Direct SQLite transaction-level guards prevent invalid status transitions even bypassing HTTP layer
    store = SQLiteSupervisorStore(tmp_path / "state_guard_32.db")
    store.create_or_replace_incident(
        {
            "incident_id": "INC-FP-32",
            "scenario_id": "SCEN-01",
            "lot_id": "LOT-202612-01",
            "wafer_id": "LOT-202612-01-W01",
            "defect_pattern": "none",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "fast_pass_normal",
            "hitl_status": "not_required",
        }
    )
    store.create_or_replace_incident(
        {
            "incident_id": "INC-ESC-32",
            "scenario_id": "SCEN-23",
            "lot_id": "LOT-202612-23",
            "wafer_id": "LOT-202612-23-W01",
            "defect_pattern": "Random",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "escalated_human_council",
            "hitl_status": "not_required",
        }
    )

    with pytest.raises(IncidentStateNotAllowedError):
        store.update_incident_constraints_atomic(
            incident_id="INC-FP-32",
            expected_version=1,
            new_constraints={},
            new_schedule={},
            parsed_summary="test",
            actor_role="approver",
        )
    with pytest.raises(IncidentStateNotAllowedError):
        store.finalize_approval_atomic(
            incident_id="INC-FP-32",
            expected_version=1,
            committed_order={"ok": True},
            reviewer_note="should fail",
            actor_role="approver",
        )
    with pytest.raises(IncidentStateNotAllowedError):
        store.finalize_rejection_atomic(
            incident_id="INC-FP-32",
            expected_version=1,
            reject_category="wrong_arbitration",
            reviewer_note="should not pollute pitfalls",
            actor_role="approver",
        )
    with pytest.raises(IncidentStateNotAllowedError):
        store.finalize_approval_atomic(
            incident_id="INC-ESC-32",
            expected_version=1,
            committed_order={"ok": True},
            reviewer_note="cannot auto-approve escalated",
            actor_role="approver",
        )

    # Escalated incident CAN still be rejected into pitfall_cases for the M2 flywheel
    rej = store.finalize_rejection_atomic(
        incident_id="INC-ESC-32",
        expected_version=1,
        reject_category="wrong_arbitration",
        reviewer_note="Escalated flywheel feedback",
        actor_role="approver",
    )
    assert rej["ok"] is True
    assert rej["pitfall_id"]
    assert store.get_incident("INC-FP-32")["version"] == 1
    assert store.get_incident("INC-FP-32")["status"] == "fast_pass_normal"
    assert len(store.export_bad_cases()) == 1


# ---------------- Category 3: Negative & Misuse — Admin Privilege Escalation & Fast-Pass Reject ----------------


def test_round32_negative_admin_escalation_blocked_and_fast_pass_reject_blocked(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed SCEN-01 (fast_pass_normal) and SCEN-10 (awaiting_hitl)
    r_fp = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-01"})
    assert r_fp.status_code == 200
    _, fp_rec = parse_sse_stream(r_fp.text)
    fp_id = fp_rec["incident_id"]
    assert fp_rec["status"] == "fast_pass_normal"

    r_s10 = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-10"})
    assert r_s10.status_code == 200
    _, s10_rec = parse_sse_stream(r_s10.text)
    s10_id = s10_rec["incident_id"]

    # 1) Fast-pass normal incident MUST NOT be rejectable via API (422 rejection_not_allowed)
    r_rej_fp = api_client.post(
        f"/api/supervisor/incidents/{fp_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "Trying to reject normal fast-pass wafer",
        },
    )
    assert r_rej_fp.status_code == 422, r_rej_fp.text
    assert r_rej_fp.json()["detail"]["code"] == "rejection_not_allowed"

    # 2) Privilege escalation defense: SUPERVISOR_APPROVER_KEY set + SUPERVISOR_ADMIN_KEY empty
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-only-secret-32")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    monkeypatch.setenv("DEMO_PROTECT_DELETE", "0")

    admin_calls: list[tuple[str, str, Any]] = [
        ("POST", "/api/admin/quota/reset", None),
        (
            "POST",
            "/api/admin/storage/prune",
            {"keep_recent_incidents": 50, "max_audit_events": 500, "dry_run": True},
        ),
        ("DELETE", f"/api/supervisor/incidents/{s10_id}", None),
    ]
    for method, path, body in admin_calls:
        r_nokey = api_client.request(method, path, headers={"X-Role": "admin"}, json=body)
        assert r_nokey.status_code == 403, (path, r_nokey.status_code, r_nokey.text)
        assert r_nokey.json()["detail"]["code"] == "approver_api_key_invalid"

        r_wrong = api_client.request(
            method,
            path,
            headers={"X-Role": "admin", "X-API-Key": "wrong-key"},
            json=body,
        )
        assert r_wrong.status_code == 403, (path, r_wrong.status_code, r_wrong.text)
        assert r_wrong.json()["detail"]["code"] == "approver_api_key_invalid"

    # Incident must still exist (DELETE was blocked)
    assert api_client.get(f"/api/supervisor/incidents/{s10_id}").status_code == 200


# ---------------- Category 4: Frontend-Backend Contract — 5-Domain Approver Headers & BFF RBAC ----------------


def test_round32_frontend_five_domain_approver_headers_and_bff_rbac_contract(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ukc_src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    yms_src = (REPO_ROOT / "frontend" / "src" / "components" / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    fdc_src = (REPO_ROOT / "frontend" / "src" / "components" / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")
    sim_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")

    # UnifiedKnowledgeCenter: all 4 mutating actions carry approver/admin headers & unmount AbortControllers
    assert "buildApproverHeaders" in ukc_src
    assert ukc_src.count("buildApproverHeaders(") >= 3
    assert ukc_src.count("buildAdminHeaders(") >= 1
    for ref_sym in ("ymsActAbortRef", "fdcActAbortRef", "replayAbortRef"):
        assert ref_sym in ukc_src

    # YmsWorkbenchView & FdcWorkbenchView: review & promote-case carry buildApproverHeaders
    assert "buildApproverHeaders" in yms_src
    assert yms_src.count("buildApproverHeaders(") >= 1
    assert "buildApproverHeaders" in fdc_src
    assert fdc_src.count("buildApproverHeaders(") >= 2

    # SimInjectorModal syncs sessionStorage key when modal opens
    assert "setApproverKeyInput(readApproverApiKey())" in sim_src

    # Backend BFF mutation routes reject anonymous/missing-key when SUPERVISOR_APPROVER_KEY is active
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-bff-secret-32")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")

    bff_mutations = [
        ("POST", "/api/yms/api/yms/cases/CASE-01/revoke", {"reason": "test"}),
        ("POST", "/api/yms/api/hub/fdc/cases/CHUNK-01/revoke", {"reason": "test"}),
        ("POST", "/api/yms/api/yms/analyses/YMS-01/review", {"decision": "confirmed"}),
        ("POST", "/api/fdc/api/analyses/FDC-01/review", {"decision": "confirmed"}),
        ("POST", "/api/fdc/api/analyses/FDC-01/promote-case", None),
    ]
    for method, path, payload in bff_mutations:
        r_anon = api_client.request(method, path, json=payload)
        assert r_anon.status_code == 403, (path, r_anon.status_code, r_anon.text)
        assert r_anon.json()["detail"]["code"] == "rbac_forbidden"

        r_nokey = api_client.request(method, path, headers={"X-Role": "approver"}, json=payload)
        assert r_nokey.status_code == 403, (path, r_nokey.status_code, r_nokey.text)
        assert r_nokey.json()["detail"]["code"] == "approver_api_key_invalid"

    # PUT /api/fdc/api/settings strictly requires admin role (even when SUPERVISOR_ADMIN_KEY is empty)
    r_fdc_anon = api_client.put("/api/fdc/api/settings", json={"z_threshold": 5.5})
    assert r_fdc_anon.status_code == 403
    assert r_fdc_anon.json()["detail"]["code"] == "rbac_forbidden"
    r_fdc_appr = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "approver", "X-API-Key": "appr-bff-secret-32"},
        json={"z_threshold": 5.5},
    )
    assert r_fdc_appr.status_code == 403
    assert r_fdc_appr.json()["detail"]["code"] == "rbac_forbidden"
    r_fdc_admin_nokey = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin"},
        json={"z_threshold": 5.5},
    )
    assert r_fdc_admin_nokey.status_code == 403
    assert r_fdc_admin_nokey.json()["detail"]["code"] == "approver_api_key_invalid"


# ---------------- Category 5: Write -> Read-Back Closure — Fast-Pass Guard + Escalated Flywheel ----------------


def test_round32_write_readback_fast_pass_zero_pollution_and_escalated_flywheel(
    api_client: TestClient,
) -> None:
    # 1) Run SCEN-01 (fast_pass_normal) and verify blocked rejection leaves 0 pitfalls on read-back
    r_fp = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-01"})
    assert r_fp.status_code == 200
    _, fp_rec = parse_sse_stream(r_fp.text)
    fp_id = fp_rec["incident_id"]

    r_fp_rej = api_client.post(
        f"/api/supervisor/incidents/{fp_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "blocked fast-pass reject",
        },
    )
    assert r_fp_rej.status_code == 422
    assert r_fp_rej.json()["detail"]["code"] == "rejection_not_allowed"

    cases_after_fp = api_client.get("/api/supervisor/knowledge/cases").json()
    assert cases_after_fp["pitfall_count"] == 0
    fp_readback = api_client.get(f"/api/supervisor/incidents/{fp_id}").json()
    assert fp_readback["status"] == "fast_pass_normal"
    assert fp_readback["version"] == 1

    # 2) Run SCEN-23 (escalated_human_council) and verify flywheel rejection persists on read-back
    r_esc = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-23"})
    assert r_esc.status_code == 200
    _, esc_rec = parse_sse_stream(r_esc.text)
    esc_id = esc_rec["incident_id"]
    assert esc_rec["status"] == "escalated_human_council"

    r_esc_rej = api_client.post(
        f"/api/supervisor/incidents/{esc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "Escalated case rejected to enrich bad-case flywheel",
        },
    )
    assert r_esc_rej.status_code == 200, r_esc_rej.text
    pitfall_id = r_esc_rej.json()["pitfall_id"]
    assert pitfall_id

    cases_after_esc = api_client.get("/api/supervisor/knowledge/cases").json()
    assert cases_after_esc["pitfall_count"] == 1
    assert cases_after_esc["pitfall_cases"][0]["pitfall_id"] == pitfall_id
    assert cases_after_esc["pitfall_cases"][0]["incident_id"] == esc_id
