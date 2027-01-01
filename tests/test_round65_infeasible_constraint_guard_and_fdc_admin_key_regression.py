"""Round 65 regression suite (FAB-74 & FAB-76):
1. FAB-74: Prevent INFEASIBLE / SOLVER_TIMEOUT NL constraint edits from overwriting feasible schedules or burning edit budget (eliminating 3rd-edit irreversible deadlock), and guard quarantined_chamber=None non-etch zero-false-stop incidents across API, SQLite, and frontend.
2. FAB-76: Forward server-side FDC_ADMIN_API_KEY on BFF POST /api/fdc/api/analyses/{id}/promote-case (after approver RBAC passes) and on all 3 coupled_injector FDC write calls (/api/sim/inject, rollback /api/sim/reset, reset /api/sim/reset).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx
import pytest
from fastapi.testclient import TestClient

from app import bff_proxy
from app.config import get_settings
from app.db.sqlite_store import IncidentStateNotAllowedError, get_sqlite_store
from app.sim.coupled_injector import (
    _compensate_partial_injection,
    inject_coupled_sim_scenario,
    reset_all_sim_sandboxes,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_sse_done(raw_sse: str) -> Dict[str, Any]:
    done_payload: Dict[str, Any] = {}
    for line in raw_sse.splitlines():
        if line.startswith("data:"):
            obj = json.loads(line.split(":", 1)[1].strip())
            if isinstance(obj, dict) and obj.get("event") == "done":
                done_payload = obj.get("record") or obj
    assert done_payload, "Expected SSE 'done' event payload"
    return done_payload


def _create_incident(api_client: TestClient, scenario_id: str) -> Dict[str, Any]:
    r = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": scenario_id, "transport_mode": "snapshot"},
    )
    assert r.status_code == 200, r.text
    return _parse_sse_done(r.text)


# ---------------- Category 1: Happy Path ----------------


def test_round65_happy_path_non_etch_approval_and_fdc_admin_key_forwarding(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-74 & FAB-76 Happy Path:
    - Non-etch zero-false-stop incident (SCEN-11) can still be approved cleanly even though NL schedule edits are blocked.
    - BFF forwards FDC_ADMIN_API_KEY on POST /api/fdc/api/analyses/{id}/promote-case when approver RBAC passes.
    - Coupled sim inject & reset forward FDC_ADMIN_API_KEY to FDC endpoints.
    """
    # 1) SCEN-11 (non-etch CMP root, quarantined_chamber=None) approves cleanly
    rec10 = _create_incident(api_client, "SCEN-11")
    assert rec10["quarantined_chamber"] is None
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{rec10['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": rec10["version"], "reviewer_note": "非刻蚀零误停直接签发"},
    )
    assert r_appr.status_code == 200, r_appr.text
    assert r_appr.json()["hitl_status"] == "approved"

    # 2) BFF promote-case forwards FDC_ADMIN_API_KEY after approver RBAC succeeds
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "sup-approver-secret")
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-admin-secret-65")

    captured_bff: List[Tuple[str, str, Dict[str, str]]] = []

    class _FakeUpstreamClient:
        async def request(self, method: str, url: str, headers: Dict[str, str] | None = None, content: bytes = b"", timeout: Any = None) -> httpx.Response:
            captured_bff.append((method, url, {k.lower(): v for k, v in (headers or {}).items()}))
            return httpx.Response(200, json={"ok": True, "case_id": "FDC-CASE-65"}, headers={"content-type": "application/json"})

    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: _FakeUpstreamClient())

    r_promote = api_client.post(
        "/api/fdc/api/analyses/ANA-2026-65/promote-case",
        headers={"X-Role": "approver", "X-API-Key": "sup-approver-secret"},
        json={"title": "RF 反射功率漂移"},
    )
    assert r_promote.status_code == 200, r_promote.text
    assert len(captured_bff) == 1
    assert captured_bff[0][0] == "POST"
    assert captured_bff[0][1].endswith("/api/analyses/ANA-2026-65/promote-case")
    assert captured_bff[0][2].get("x-api-key") == "fdc-admin-secret-65"

    # 3) Coupled sim inject & reset forward FDC_ADMIN_API_KEY
    captured_sim: List[Tuple[str, str, Dict[str, str]]] = []

    def _sim_handler(request: httpx.Request) -> httpx.Response:
        captured_sim.append((request.method, str(request.url), {k.lower(): v for k, v in request.headers.items()}))
        if request.url.path.endswith("/api/yms/sim/inject"):
            return httpx.Response(200, json={"ok": True, "trigger_wafer_csv": "x,y,val\n0,0,1\n", "lot_routing_csv": "lot,step\n"})
        if request.url.path.endswith("/api/sim/inject"):
            return httpx.Response(200, json={"ok": True, "provenance": {"source": "lam9600"}, "csv_text": "t,v\n0,1\n"})
        if request.url.path.endswith("/api/yms/sim/reset"):
            return httpx.Response(200, json={"ok": True, "removed_lots": 1})
        if request.url.path.endswith("/api/sim/reset"):
            return httpx.Response(200, json={"ok": True, "removed_wafers": 1})
        return httpx.Response(404)

    async def _run_sim_flow() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_sim_handler)) as mock_cli:
            inj = await inject_coupled_sim_scenario(
                template_id="conflict_c_composite",
                target_chamber="ETCH-03:CH-B",
                seed=65001,
                http_client=mock_cli,
            )
            assert inj["ok"] is True
            rst = await reset_all_sim_sandboxes(http_client=mock_cli)
            assert rst["ok"] is True
            assert rst["fdc_reset_ok"] is True

    asyncio.run(_run_sim_flow())
    fdc_calls = [c for c in captured_sim if "/api/sim/" in c[1]]
    assert len(fdc_calls) == 2
    for method, url, hdrs in fdc_calls:
        assert hdrs.get("x-api-key") == "fdc-admin-secret-65", f"Missing X-API-Key on {method} {url}"


# ---------------- Category 2: Boundary & Empty (3rd-Edit Deadlock + Timeout + Rollback Header) ----------------


def test_round65_boundary_third_edit_infeasible_and_timeout_preserve_budget_and_schedule(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-74 Boundary:
    After 2 valid edits (remaining budget = 1), hitting INFEASIBLE and SOLVER_TIMEOUT on the 3rd attempt
    MUST NOT overwrite feasible schedule or burn the last edit; a subsequent valid 3rd edit and approval MUST succeed.
    Also verifies rollback partial sim injection carries FDC_ADMIN_API_KEY and omitting key sends no header.
    """
    rec = _create_incident(api_client, "SCEN-05")
    inc_id = rec["incident_id"]
    assert rec["version"] == 1

    # Valid edit #1 (v1 -> v2)
    r1 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "把 LOT-202612-26 升级为加急 Hot Lot", "expected_version": 1},
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["version"] == 2

    # Valid edit #2 (v2 -> v3, constraint_edit_count=2, remaining=1)
    r2 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 2},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["version"] == 3
    saved_v3_bars = r2.json()["schedule"]["optimized_bars"]
    assert len(saved_v3_bars) > 0

    # Attempt #3a: INFEASIBLE -> rejected with 422, v3 & budget=1 preserved
    r3_infeas = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "禁止 ETCH-01:CH-A、ETCH-01:CH-B、ETCH-02:CH-A 派工", "expected_version": 3},
    )
    assert r3_infeas.status_code == 422, r3_infeas.text
    d_inf = r3_infeas.json()["detail"]
    assert d_inf["code"] == "constraint_edit_infeasible"
    assert d_inf["violated_rule"] == "cpsat_infeasible"
    assert d_inf["preserved_version"] == 3
    assert d_inf["remaining_edits"] == 1

    # Attempt #3b: SOLVER_TIMEOUT -> rejected with 422, v3 & budget=1 still preserved
    import app.main as main_mod

    orig_bridge = main_mod.bridge_call_mcp_tool

    def _timeout_bridge(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_name == "solve_etch_dispatch_cpsat":
            return {"ok": False, "solver_status": "SOLVER_TIMEOUT", "optimized_bars": []}
        return orig_bridge(tool_name, arguments)

    monkeypatch.setattr(main_mod, "bridge_call_mcp_tool", _timeout_bridge)
    r3_to = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "取消 LOT-202612-26 加急", "expected_version": 3},
    )
    assert r3_to.status_code == 422, r3_to.text
    d_to = r3_to.json()["detail"]
    assert d_to["code"] == "constraint_edit_solver_timeout"
    assert d_to["violated_rule"] == "cpsat_solver_timeout"
    assert d_to["preserved_version"] == 3
    assert d_to["remaining_edits"] == 1

    # Restore solver: valid 3rd edit (v3 -> v4) succeeds, and approval (v4 -> v5) succeeds!
    monkeypatch.setattr(main_mod, "bridge_call_mcp_tool", orig_bridge)
    r3_ok = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "取消 LOT-202612-26 加急", "expected_version": 3},
    )
    assert r3_ok.status_code == 200, r3_ok.text
    assert r3_ok.json()["version"] == 4
    assert r3_ok.json()["schedule"]["ok"] is True

    r_appr = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 4, "reviewer_note": "第3次追改无解未锁死，放宽后顺利签发"},
    )
    assert r_appr.status_code == 200, r_appr.text
    assert r_appr.json()["hitl_status"] == "approved"

    # Rollback partial sim injection forwards FDC_ADMIN_API_KEY, and empty key sends no X-API-Key
    seen_rb: List[Dict[str, str]] = []

    def _rb_handler(request: httpx.Request) -> httpx.Response:
        seen_rb.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(200, json={"ok": True})

    async def _run_rb() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_rb_handler)) as cli:
            monkeypatch.setenv("FDC_ADMIN_API_KEY", "rb-secret-key")
            msg1 = await _compensate_partial_injection(
                client=cli,
                cfg=get_settings(),
                yms_injected=False,
                fdc_injected_count=1,
                prior_sim_count=0,
                lot_id="LOT-SIM-TEST",
            )
            assert "FDC" in msg1
            monkeypatch.delenv("FDC_ADMIN_API_KEY", raising=False)
            await _compensate_partial_injection(
                client=cli,
                cfg=get_settings(),
                yms_injected=False,
                fdc_injected_count=1,
                prior_sim_count=0,
                lot_id="LOT-SIM-TEST",
            )

    asyncio.run(_run_rb())
    assert seen_rb[0].get("x-api-key") == "rb-secret-key"
    assert "x-api-key" not in seen_rb[1]


# ---------------- Category 3: Negative & Misuse ----------------


def test_round65_negative_non_etch_constraint_blocked_and_bff_no_key_leak(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-74 & FAB-76 Negative:
    - Non-etch zero-false-stop incident (SCEN-11, quarantined_chamber=None) is rejected at both API (422) and SQLite atomic guard.
    - BFF promote-case rejects unauthorized approver (403) without ever calling upstream or leaking FDC_ADMIN_API_KEY.
    - Open demo mode (no supervisor keys) does NOT inject FDC_ADMIN_API_KEY for anonymous callers.
    """
    rec10 = _create_incident(api_client, "SCEN-11")
    inc_id = rec10["incident_id"]
    assert rec10["quarantined_chamber"] is None

    r_block = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "禁止 ETCH-01:CH-A、ETCH-01:CH-B、ETCH-02:CH-A 派工", "expected_version": rec10["version"]},
    )
    assert r_block.status_code == 422, r_block.text
    assert r_block.json()["detail"]["code"] == "constraint_edit_not_allowed"

    # SQLite atomic guard also blocks direct write
    store = get_sqlite_store(get_settings().supervisor_db_path)
    with pytest.raises(IncidentStateNotAllowedError):
        store.update_incident_constraints_atomic(
            incident_id=inc_id,
            expected_version=rec10["version"],
            new_constraints={"banned_chambers": ["ETCH-01:CH-A"]},
            new_schedule={"ok": False, "solver_status": "INFEASIBLE"},
            parsed_summary="bypass attempt",
            actor_role="approver",
        )

    # BFF negative 1: controlled mode rejects missing/wrong approver key BEFORE upstream call
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "sup-approver-only")
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-secret-never-leak")
    upstream_called = False

    class _TrapClient:
        async def request(self, *args: Any, **kwargs: Any) -> httpx.Response:
            nonlocal upstream_called
            upstream_called = True
            return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: _TrapClient())
    r_403 = api_client.post(
        "/api/fdc/api/analyses/ANA-99/promote-case",
        headers={"X-Role": "approver", "X-API-Key": "wrong-key"},
        json={"title": "unauthorized"},
    )
    assert r_403.status_code == 403
    assert upstream_called is False

    # BFF negative 2: open demo mode (no supervisor keys) never injects FDC_ADMIN_API_KEY
    monkeypatch.delenv("SUPERVISOR_APPROVER_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_ADMIN_KEY", raising=False)
    seen_open_headers: List[Dict[str, str]] = []

    class _RecordClient:
        async def request(self, method: str, url: str, headers: Dict[str, str] | None = None, content: bytes = b"", timeout: Any = None) -> httpx.Response:
            seen_open_headers.append({k.lower(): v for k, v in (headers or {}).items()})
            return httpx.Response(200, json={"ok": True}, headers={"content-type": "application/json"})

    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: _RecordClient())
    r_open = api_client.post(
        "/api/fdc/api/analyses/ANA-99/promote-case",
        headers={"X-Role": "approver"},
        json={"title": "open-demo"},
    )
    assert r_open.status_code == 200
    assert "x-api-key" not in seen_open_headers[0]


# ---------------- Category 4: Frontend-Backend Contract ----------------


def test_round65_frontend_backend_contract_infeasible_codes_and_non_etch_guard() -> None:
    """Verify DispatchGanttPanel maps new 422 codes/rules to plain Chinese and disables NL controls for non-etch incidents."""
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    for sym in (
        "constraint_edit_infeasible:",
        "constraint_edit_solver_timeout:",
        "cpsat_infeasible:",
        "cpsat_solver_timeout:",
        "const canEditScheduleNow = canEditOrApproveNow && needsEtchQuarantine;",
        "disabled={!canEditScheduleNow || hitlActionBusy}",
        "无需停用刻蚀腔室（零误停保护生效），无需追改排产约束...",
    ):
        assert sym in gantt_src, f"DispatchGanttPanel.jsx missing '{sym}'"


# ---------------- Category 5: Write -> Read-Back Closure ----------------


def test_round65_write_readback_infeasible_edit_preserved_and_audited(api_client: TestClient) -> None:
    """Write -> Read-Back: rejected INFEASIBLE edit preserves persisted feasible schedule, records audit event, and allows direct approval."""
    rec = _create_incident(api_client, "SCEN-05")
    inc_id = rec["incident_id"]
    orig_bars_count = len(rec["schedule"]["optimized_bars"])
    assert orig_bars_count > 0

    r_bad = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "禁止 ETCH-01:CH-B, ETCH-02:CH-A, ETCH-03:CH-B 派工", "expected_version": 1},
    )
    assert r_bad.status_code == 422

    # Immediate read-back must show original feasible v1 schedule & edit count 0
    rb = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert rb["version"] == 1
    assert rb["constraint_edit_count"] == 0
    assert rb["schedule"]["ok"] is True
    assert len(rb["schedule"]["optimized_bars"]) == orig_bars_count

    # Audit log must record blocked_infeasible_constraint_edit
    store = get_sqlite_store(get_settings().supervisor_db_path)
    events = store.list_audit_events(incident_id=inc_id)
    assert any(ev.get("action") == "blocked_infeasible_constraint_edit" for ev in events)

    # Direct approval on preserved v1 succeeds and persists into verified_cases
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "保留原可行方案直接签发"},
    )
    assert r_appr.status_code == 200, r_appr.text
    cases = api_client.get("/api/supervisor/knowledge/cases").json()
    assert any(c.get("incident_id") == inc_id for c in cases.get("verified_cases") or [])
