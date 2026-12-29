"""Persistent 5-category regression tests for Round 30 (FAB-41 & FAB-42).

Covers:
1. Happy Path: Dual auth modes (open_demo vs approver_key_required) exposed on /health & /api/observability,
   valid X-API-Key approval/verification, and single-connection SQLite get_observability_stats().
2. Boundaries & Scale: Chunked SQLite prune_old_records() & clear_sim_scenarios() safely handling >1,000
   incidents (> legacy SQLITE_MAX_VARIABLE_NUMBER=999) with exact dry_run == real counts and zero token double-counting.
3. Negative & Misuse: Strict SUPERVISOR_APPROVER_KEY mode blocks omitted X-Role (falls back to viewer),
   missing/wrong X-API-Key (403 approver_api_key_invalid), role-spoofing X-Role: admin bypass, and BFF mutations.
4. Frontend-Backend Contract: .env.example default open-demo boundary, apiBase.js sessionStorage key helpers,
   App/SimInjectorModal/ProtocolAndEvalView header wiring, and DispatchGanttPanel Chinese auth error mapping.
5. Write -> Read-Back & Concurrency Closure: Concurrent /api/sim/inject serialized by sandbox asyncio.Lock so a
   failing peer never wipes a sibling's successful injection; strict-mode HITL constraint+approve write->read-back.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

from app.config import get_settings
from app.db.sqlite_store import SQLiteSupervisorStore
from app.sim import coupled_injector
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeResp:
    def __init__(self, status_code: int = 200, body: Dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._body = body or {"ok": True}
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self) -> Dict[str, Any]:
        return self._body


class _ConcurrentSimMockClient:
    """Async mock where call #1 succeeds (with async yield) and call #2 fails on FDC."""

    def __init__(self) -> None:
        self.is_closed = False
        self.yms_calls = 0
        self.fdc_calls = 0
        self.delete_calls: List[str] = []
        self.active_in_flight = 0
        self.max_in_flight = 0

    async def post(self, url: str, json: Dict[str, Any] | None = None, **kwargs: Any) -> _FakeResp:
        body = json or {}
        if "/api/yms/sim/inject" in url:
            self.active_in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.active_in_flight)
            self.yms_calls += 1
            call_no = self.yms_calls
            try:
                await asyncio.sleep(0.04 if call_no == 1 else 0.01)
                lot_id = str(body.get("lot_id") or f"LOT-SIM-{call_no}")
                return _FakeResp(
                    200,
                    {
                        "ok": True,
                        "lot_id": lot_id,
                        "trigger_wafer_id": f"{lot_id}-W01",
                        "wafer_count": 25,
                        "abnormal_wafers": 9,
                        "avg_yield_pct": 81.0,
                        "provenance": {"dataset": "WM-811K", "wm811k_sample_idx": 100 + call_no},
                        "trigger_wafer_csv": "0,1\n1,2\n",
                        "lot_routing_csv": "lot_id,wafer_id,yield_pct\nLOT,W01,81.0\n",
                    },
                )
            finally:
                self.active_in_flight -= 1

        if "/api/sim/inject" in url:
            self.fdc_calls += 1
            if self.fdc_calls >= 2:
                return _FakeResp(503, {"detail": "simulated FDC failure on peer inject"})
            wid = str(body.get("wafer_id") or "sim_ok_w1")
            return _FakeResp(
                200,
                {
                    "ok": True,
                    "wafer_id": wid,
                    "experiment": "l29",
                    "measured_max_abs_z": 7.4,
                    "provenance": {"dataset": "LAM 9600", "measured_max_abs_z": 7.4},
                    "csv_text": "Time,Step Number,RF Btm Rfl Pwr\n0,4,11.0\n",
                },
            )
        return _FakeResp(404, {"error": "unknown"})

    async def delete(self, url: str, **kwargs: Any) -> _FakeResp:
        self.delete_calls.append(url)
        return _FakeResp(200, {"ok": True, "removed_lots": 1, "removed_wafers": 1})

    async def aclose(self) -> None:
        self.is_closed = True


# ---------------- Category 1: Happy Path — Dual Auth Modes & Single-Connection Observability ----------------


def test_round30_happy_path_dual_auth_modes_and_single_conn_observability(
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) Open Demo Mode (SUPERVISOR_APPROVER_KEY empty)
    h_open = api_client.get("/health").json()
    assert h_open["auth_mode"] == {
        "mode": "open_demo",
        "approver_key_required": False,
        "admin_key_required": True,
        "distinct_admin_key_required": True,
        "default_role_when_omitted": "approver",
    }
    assert api_client.post("/api/evals/flywheel-verify").status_code == 200
    assert api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "approver"}).status_code == 200

    # 2) Controlled Approver Key Mode (SUPERVISOR_APPROVER_KEY configured)
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "strict-approver-key-30")
    h_strict = api_client.get("/health").json()
    assert h_strict["auth_mode"] == {
        "mode": "approver_key_required",
        "approver_key_required": True,
        "admin_key_required": True,
        "distinct_admin_key_required": True,
        "default_role_when_omitted": "viewer",
    }
    obs_strict = api_client.get("/api/observability").json()
    assert obs_strict["auth_mode"]["mode"] == "approver_key_required"
    assert obs_strict["auth_mode"]["approver_key_required"] is True

    r_ok_appr = api_client.post(
        "/api/evals/flywheel-verify",
        headers={"X-Role": "approver", "X-API-Key": "strict-approver-key-30"},
    )
    assert r_ok_appr.status_code == 200, r_ok_appr.text
    assert r_ok_appr.json()["actor_role"] == "approver"

    r_ok_adm = api_client.post(
        "/api/evals/flywheel-verify",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
    )
    assert r_ok_adm.status_code == 200, r_ok_adm.text
    assert r_ok_adm.json()["actor_role"] == "admin"

    # 3) FAB-42: get_observability_stats() must open EXACTLY ONE SQLite connection (no 4x nested connections)
    store = SQLiteSupervisorStore(tmp_path / "single_conn_obs.db")
    store.create_or_replace_incident(
        {
            "incident_id": "INC-OBS-1CONN",
            "scenario_id": "SCEN-10",
            "lot_id": "LOT-10",
            "wafer_id": "LOT-10-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
        }
    )
    orig_connect = store._connect
    conn_opens = {"count": 0}

    def _counting_connect():
        conn_opens["count"] += 1
        return orig_connect()

    monkeypatch.setattr(store, "_connect", _counting_connect)
    stats = store.get_observability_stats(daily_limit=300, storage_budget_mb=64.0)
    assert conn_opens["count"] == 1, f"Expected single SQLite connection, got {conn_opens['count']}"
    assert stats["quota"]["daily_limit"] == 300
    assert stats["storage"]["tables"]["incidents"] == 1
    assert stats["memory_flywheel"]["zero_verified_pollution"] is True


# ---------------- Category 2: Boundaries & Scale — Chunked SQLite Prune (>1,000 rows) & Token Dedup ----------------


def test_round30_boundaries_chunked_prune_over_1050_incidents_and_token_dedup(tmp_path: Path) -> None:
    """prune_old_records() and clear_sim_scenarios() chunk IN (...) safely past 999 SQLite variable limit."""
    store = SQLiteSupervisorStore(tmp_path / "chunked_prune.db")
    now_iso = "2026-12-29T00:00:00Z"
    now_ts = time.time()

    total_incidents = 1050
    conn = store._connect()
    try:
        conn.execute("BEGIN IMMEDIATE;")
        inc_rows = []
        ev_rows = []
        tok_rows = []
        for idx in range(total_incidents):
            iid = f"INC-BULK-{idx:04d}"
            created = f"2026-12-28T{idx // 3600:02d}:{(idx % 3600) // 60:02d}:{idx % 60:02d}Z"
            inc_rows.append(
                (
                    iid,
                    "SCEN-10",
                    f"LOT-{idx:04d}",
                    f"LOT-{idx:04d}-W01",
                    "Edge-Ring",
                    "snapshot",
                    1,
                    "awaiting_hitl",
                    "pending",
                    "CONFLICT_A_CONFOUNDER",
                    0,
                    0.9,
                    "ETCH-03:CH-B",
                    "default",
                    "auto",
                    0,
                    0,
                    "[]",
                    "{}",
                    0,
                    "[]",
                    "{}",
                    "{}",
                    "{}",
                    None,
                    12.0,
                    "{}",
                    "tr-bulk",
                    created,
                    created,
                )
            )
            ev_rows.append((iid, 1, "stage", '{"event":"stage"}', created))
            # Mix active unexpired, expired, and consumed tokens on pruned rows to test disjoint counting
            if idx < 500:
                tok_rows.append((f"tok-active-{idx}", iid, 1, "approver", now_iso, now_ts + 3600.0, 0, None))
            elif idx < 700:
                tok_rows.append((f"tok-expired-{idx}", iid, 1, "approver", now_iso, now_ts - 100.0, 0, None))
            elif idx < 850:
                tok_rows.append((f"tok-consumed-{idx}", iid, 1, "approver", now_iso, now_ts + 3600.0, 1, now_iso))

        conn.executemany(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, lot_id, wafer_id, defect_pattern,
                transport_mode, version, status, hitl_status, conflict_type,
                reverify_rounds, joint_confidence, quarantined_chamber,
                wip_scenario_id, detection_source, is_simulated,
                has_pitfall_warnings, pitfall_warning_ids_json,
                active_constraints_json, constraint_edit_count,
                swimlane_events_json, arbitration_json, blast_radius_json,
                schedule_json, committed_order_json, latency_ms,
                token_usage_json, trace_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            inc_rows,
        )
        conn.executemany(
            "INSERT INTO incident_events (incident_id, seq_id, event_type, payload_json, created_at) VALUES (?, ?, ?, ?, ?);",
            ev_rows,
        )
        conn.executemany(
            """
            INSERT INTO approval_tokens (
                token_hash, incident_id, expected_version, issued_by_role,
                issued_at, expires_at, consumed, consumed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            tok_rows,
        )
        # Protect 2 very old incidents via verified_arbitration_cases and pitfall_cases
        conn.execute(
            """
            INSERT INTO verified_arbitration_cases (
                case_memory_id, incident_id, scenario_id, lot_id, defect_pattern,
                conflict_type, primary_root_json, secondary_roots_json,
                falsified_suspects_json, joint_confidence, executive_summary,
                reviewer_note, created_at
            ) VALUES ('CASE-PROT-1', 'INC-BULK-0000', 'SCEN-10', 'LOT-0000', 'Edge-Ring', 'CONFLICT_A_CONFOUNDER', '{}', '[]', '[]', 0.95, 'ok', '', ?);
            """,
            (now_iso,),
        )
        conn.execute(
            """
            INSERT INTO pitfall_cases (
                pitfall_id, incident_id, scenario_id, lot_id, defect_pattern,
                conflict_type, reject_category, reviewer_note,
                rejected_arbitration_json, rejected_schedule_json, created_at
            ) VALUES ('PITFALL-PROT-1', 'INC-BULK-0001', 'SCEN-10', 'LOT-0001', 'Edge-Ring', 'CONFLICT_A_CONFOUNDER', 'wrong_arbitration', 'note', '{}', '{}', ?);
            """,
            (now_iso,),
        )
        conn.execute("COMMIT;")
    finally:
        conn.close()

    # Dry-run and real prune with keep_recent_incidents=20 must prune 1050 - 20 - 2 = 1028 incidents (> 999 limit!)
    dry = store.prune_old_records(keep_recent_incidents=20, max_audit_events=100, dry_run=True)
    assert dry["pruned_incidents"] == 1028
    assert dry["pruned_incident_events"] == 1028
    # Tokens: 498 active on pruned (0000 & 0001 protected) + 200 expired + 150 consumed = 848
    assert dry["pruned_approval_tokens"] == 848
    assert dry["protected_case_incidents"] == 2

    real = store.prune_old_records(keep_recent_incidents=20, max_audit_events=100, dry_run=False)
    assert real["pruned_incidents"] == dry["pruned_incidents"] == 1028
    assert real["pruned_incident_events"] == dry["pruned_incident_events"] == 1028
    assert real["pruned_approval_tokens"] == dry["pruned_approval_tokens"] == 848
    assert real["storage_after"]["tables"]["incidents"] == 22
    assert real["storage_after"]["tables"]["approval_tokens"] == 2
    assert store.get_incident("INC-BULK-0000") is not None
    assert store.get_incident("INC-BULK-0001") is not None

    # clear_sim_scenarios() must also chunk safely over > 450 simulated incidents
    conn = store._connect()
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.executemany(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, lot_id, wafer_id, defect_pattern,
                transport_mode, version, status, hitl_status, is_simulated,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'Edge-Ring', 'live', 1, 'awaiting_hitl', 'pending', 1, ?, ?);
            """,
            [(f"INC-SIM-BULK-{i:04d}", "SIM-9999", "LOT-SIM-9999", "W01", now_iso, now_iso) for i in range(450)],
        )
        conn.execute("COMMIT;")
    finally:
        conn.close()

    cleared = store.clear_sim_scenarios()
    assert cleared["removed_incidents"] == 450


# ---------------- Category 3: Negative & Misuse — Strict Approver Key & Anti-Spoof Defenses ----------------


def test_round30_negative_strict_approver_key_blocks_anonymous_wrong_key_and_admin_spoof(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed 1 awaiting_hitl incident
    r_s = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-10"})
    assert r_s.status_code == 200
    _, rec = parse_sse_stream(r_s.text)
    inc_id = rec["incident_id"]

    # Even in Open Demo Mode, asserting X-Role: admin without valid SUPERVISOR_ADMIN_KEY must be blocked
    r_spoof_open = api_client.post(
        "/api/evals/flywheel-verify",
        headers={"X-Role": "admin"},
    )
    assert r_spoof_open.status_code == 403
    assert r_spoof_open.json()["detail"]["code"] == "admin_api_key_invalid"

    # Enable strict approver key mode
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "strict-approver-key-30")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "unit-test-admin-key")

    guarded_calls = [
        ("POST", "/api/evals/flywheel-verify", None),
        ("POST", "/api/sim/inject", {"template_id": "rf_single_root"}),
        ("DELETE", "/api/sim/reset", None),
        (
            "POST",
            f"/api/supervisor/incidents/{inc_id}/constraints",
            {"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
        ),
        (
            "POST",
            f"/api/supervisor/incidents/{inc_id}/approve",
            {"decision": "approved", "expected_version": 1},
        ),
        ("POST", "/api/yms/api/yms/cases/CASE-DEMO-1/revoke", {"reason": "test"}),
    ]

    for method, path, payload in guarded_calls:
        # 1) Omitted X-Role -> falls back to viewer -> 403 rbac_forbidden
        r_anon = api_client.request(method, path, json=payload)
        assert r_anon.status_code == 403, (path, r_anon.status_code, r_anon.text)
        assert r_anon.json()["detail"]["code"] == "rbac_forbidden"

        # 2) Explicit viewer even with valid approver key -> 403 rbac_forbidden
        r_viewer = api_client.request(
            method,
            path,
            headers={"X-Role": "viewer", "X-API-Key": "strict-approver-key-30"},
            json=payload,
        )
        assert r_viewer.status_code == 403
        assert r_viewer.json()["detail"]["code"] == "rbac_forbidden"

        # 3) X-Role: approver with missing or wrong X-API-Key -> 403 approver_api_key_invalid
        r_nokey = api_client.request(method, path, headers={"X-Role": "approver"}, json=payload)
        assert r_nokey.status_code == 403
        assert r_nokey.json()["detail"]["code"] == "approver_api_key_invalid"

        r_badkey = api_client.request(
            method,
            path,
            headers={"X-Role": "approver", "X-API-Key": "wrong-key"},
            json=payload,
        )
        assert r_badkey.status_code == 403
        assert r_badkey.json()["detail"]["code"] == "approver_api_key_invalid"

        # 4) Role-spoofing bypass attempt: X-Role: admin without valid admin key -> 403 admin_api_key_invalid
        r_adm_spoof = api_client.request(method, path, headers={"X-Role": "admin"}, json=payload)
        assert r_adm_spoof.status_code == 403
        assert r_adm_spoof.json()["detail"]["code"] == "admin_api_key_invalid"

    # When SUPERVISOR_ADMIN_KEY is empty but SUPERVISOR_APPROVER_KEY is set, X-Role: admin still requires approver key
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    r_adm_need_appr = api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "admin"})
    assert r_adm_need_appr.status_code == 403
    assert r_adm_need_appr.json()["detail"]["code"] == "approver_api_key_invalid"

    # Invalid X-Role returns 403 invalid_role
    r_inv_role = api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "superuser"})
    assert r_inv_role.status_code == 403
    assert r_inv_role.json()["detail"]["code"] == "invalid_role"


# ---------------- Category 4: Frontend-Backend Auth Contract & .env.example ----------------


def test_round30_frontend_backend_auth_contract_and_env_example() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "\nSUPERVISOR_APPROVER_KEY=\n" in env_example.replace("\r\n", "\n")

    api_base_src = (REPO_ROOT / "frontend" / "src" / "utils" / "apiBase.js").read_text(encoding="utf-8")
    for tok in ("readApproverApiKey", "writeApproverApiKey", "buildApproverHeaders", "sessionStorage", '"X-API-Key"'):
        assert tok in api_base_src, f"apiBase.js missing '{tok}'"

    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "buildApproverHeaders" in app_src
    assert "approverKeyRequired={Boolean(health?.auth_mode?.approver_key_required)}" in app_src

    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    for tok in ("approver_api_key_invalid", "admin_api_key_invalid", "approverKeyRequired", "writeApproverApiKey"):
        assert tok in gantt_src, f"DispatchGanttPanel.jsx missing '{tok}'"

    sim_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")
    assert "buildApproverHeaders" in sim_src and "approverKeyRequired" in sim_src

    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    assert "buildApproverHeaders" in proto_src


# ---------------- Category 5: Write -> Read-Back & Concurrent Sim Injection Lock Closure ----------------


def test_round30_concurrent_sim_inject_lock_and_strict_hitl_write_readback(
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-42 concurrency lock: failing concurrent /api/sim/inject never wipes sibling's successful injection."""
    iso_store = SQLiteSupervisorStore(tmp_path / "sim_concurrent_lock.db")
    mock_client = _ConcurrentSimMockClient()
    cfg = get_settings()

    async def _run_concurrent() -> List[Any]:
        return await asyncio.gather(
            coupled_injector.inject_coupled_sim_scenario(
                template_id="rf_single_root",
                target_chamber="ETCH-03:CH-B",
                seed=301001,
                settings=cfg,
                store=iso_store,
                http_client=mock_client,
            ),
            coupled_injector.inject_coupled_sim_scenario(
                template_id="vacuum_single_root",
                target_chamber="ETCH-02:CH-A",
                seed=301002,
                settings=cfg,
                store=iso_store,
                http_client=mock_client,
            ),
            return_exceptions=True,
        )

    results = asyncio.run(_run_concurrent())
    assert mock_client.max_in_flight == 1, "Concurrent sandbox injections must be serialized by sandbox lock"
    assert isinstance(results[0], dict) and results[0]["ok"] is True
    assert isinstance(results[1], RuntimeError)
    assert "已保留现有沙箱数据未执行全局重置" in str(results[1])
    assert mock_client.delete_calls == [], f"Peer failure must NOT wipe sibling YMS/FDC data: {mock_client.delete_calls}"

    # Read-back: sibling scenario persisted cleanly
    saved_sims = iso_store.list_sim_scenarios()
    assert len(saved_sims) == 1
    assert saved_sims[0]["sim_id"] == results[0]["sim_id"]

    # Strict-mode HITL write -> read-back closure (constraints + approve with X-API-Key)
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "strict-e2e-key-30")
    r_s = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-10"})
    assert r_s.status_code == 200
    _, rec = parse_sse_stream(r_s.text)
    inc_id = rec["incident_id"]

    auth_headers = {"X-Role": "approver", "X-API-Key": "strict-e2e-key-30"}
    r_con = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers=auth_headers,
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
    )
    assert r_con.status_code == 200, r_con.text
    assert r_con.json()["version"] == 2

    r_appr = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers=auth_headers,
        json={"decision": "approved", "expected_version": 2, "reviewer_note": "Round 30 strict key 签批闭环"},
    )
    assert r_appr.status_code == 200, r_appr.text
    assert r_appr.json()["version"] == 3
    assert r_appr.json()["hitl_status"] == "approved"

    # Read-back persisted incident & observability
    rb = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert rb["version"] == 3
    assert rb["hitl_status"] == "approved"
    assert api_client.get("/api/observability").json()["auth_mode"]["mode"] == "approver_key_required"
