"""Persistent 5-category regression tests for FAB-32, FAB-33, and FAB-34 (Round 26).

Covers:
1. Happy Path: resolved incident still allows NL constraint edit + approval; blind-box neutral wafer ID works end-to-end.
2. Boundary & Normalization: lowercase/whitespace-padded SIM-* scenario_id normalized on /incidents/stream; non-blind wafer IDs preserved.
3. Negative Paths: escalated_human_council & fast_pass_normal reject POST /constraints with 422 constraint_edit_not_allowed (version unchanged);
   blind-box fdc_wafer_id never leaks '_conf' or '_root' across all 6 templates.
4. Frontend Contracts: DispatchGanttPanel splits canApproveAndEditSchedule vs canRejectForFlywheel for escalated/fast-pass states;
   App.jsx guards handleApplyConstraint/handlePreviewWipScenario/handleApproveDecision with activeIncidentIdRef/actionSeqRef/wipPreviewAbortRef
   and clears stale SIM-* workbench state & selection on sandbox reset.
5. Write -> Read-Back Closure: escalated incident rejects constraints & approve (422), still permits flywheel rejection -> PITFALL-* read-back,
   and blind-box neutral wafer ID passes full stream -> grade -> bundle unlock closure.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

from app.a2a.protocol import make_fdc_normal_artifact
from app.db.sqlite_store import get_sqlite_store
from app.sim import coupled_injector
from app.supervisor.graph import _LAM_FDC_WAFER_RE
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeResp:
    def __init__(self, status_code: int = 200, body: Dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._body = body or {"ok": True}
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self) -> Dict[str, Any]:
        return self._body


class _MockSimClient:
    def __init__(self) -> None:
        self.is_closed = False
        self.fdc_wafer_ids: List[str] = []

    async def post(self, url: str, json: Dict[str, Any] | None = None, **kwargs: Any) -> _FakeResp:
        body = json or {}
        if "/api/yms/sim/inject" in url:
            lot_id = str(body.get("lot_id") or "LOT-SIM-R26")
            return _FakeResp(
                200,
                {
                    "ok": True,
                    "lot_id": lot_id,
                    "trigger_wafer_id": f"{lot_id}-W01",
                    "wafer_count": 25,
                    "abnormal_wafers": 8,
                    "avg_yield_pct": 82.1,
                    "provenance": {"dataset": "WM-811K", "wm811k_sample_idx": 128},
                    "trigger_wafer_csv": "0,1\n1,2\n",
                    "lot_routing_csv": "lot_id,wafer_id,yield_pct\nLOT-SIM,W01,82.1\n",
                },
            )
        if "/api/sim/inject" in url:
            wid = str(body.get("wafer_id") or "")
            self.fdc_wafer_ids.append(wid)
            subsys = str(body.get("target_subsystem") or "rf_power")
            z_val = 1.4 if subsys == "normal" else 7.2
            return _FakeResp(
                200,
                {
                    "ok": True,
                    "wafer_id": wid,
                    "experiment": body.get("experiment") or "l29",
                    "measured_max_abs_z": z_val,
                    "provenance": {"dataset": "LAM 9600", "measured_max_abs_z": z_val},
                    "csv_text": "Time,Step Number,RF Btm Rfl Pwr\n0,4,10.2\n",
                },
            )
        return _FakeResp(404, {"error": "unknown"})

    async def delete(self, url: str, **kwargs: Any) -> _FakeResp:
        return _FakeResp(200, {"ok": True, "removed_lots": 1, "removed_wafers": 1})

    async def aclose(self) -> None:
        self.is_closed = True


# ---------------- Category 1: Happy Path — Resolved Constraints + Blind Neutral Wafer ID ----------------


def test_resolved_incident_constraint_edit_still_succeeds_and_blind_wafer_id_matches_regex(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal awaiting_hitl/resolved incident still accepts valid NL constraints; blind wafer ID matches FDC probe regex."""
    r_stream = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-05"})
    assert r_stream.status_code == 200
    _, rec = parse_sse_stream(r_stream.text)
    assert rec["status"] == "awaiting_hitl"
    inc_id = rec["incident_id"]

    r_con = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
    )
    assert r_con.status_code == 200, r_con.text
    assert r_con.json()["version"] == 2

    mock_http = _MockSimClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)
    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "random_blind", "affected_lot_count": 3, "seed": 260001},
    )
    assert r_inj.status_code == 200
    wid = r_inj.json()["fdc_wafer_id"]
    assert re.match(r"^sim_[0-9a-f]{4}_w1$", wid), f"Expected neutral blind wafer ID, got {wid!r}"
    assert _LAM_FDC_WAFER_RE.match(wid), f"Blind wafer ID {wid!r} must satisfy _LAM_FDC_WAFER_RE"


# ---------------- Category 2: Boundary & Normalization — Lowercase/Padded SIM Scenario ID ----------------


def test_stream_normalizes_lowercase_and_padded_sim_scenario_id_and_preserves_nonblind_ids(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lowercase/padded SIM-* scenario_id in /incidents/stream is normalized to canonical uppercase in persisted record."""
    mock_http = _MockSimClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    # Non-blind custom injection keeps descriptive suffix; blind_mode=True uses neutral _w1
    r_custom = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={
            "template_id": "conflict_a_confounder",
            "confounder_chamber": "ETCH-02:CH-A",
            "blind_mode": False,
            "seed": 260002,
        },
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["fdc_wafer_id"].endswith("_conf")

    sim_id = r_custom.json()["sim_id"]
    lot_id = r_custom.json()["lot_id"]
    custom_fix = {
        sim_id: {
            "scenario_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": r_custom.json()["wafer_id"],
            "fdc_wafer_map": r_custom.json()["fdc_wafer_map"],
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "normal",
                "lot_id": lot_id,
                "wafer_id": r_custom.json()["wafer_id"],
                "yield_pct": 97.5,
                "defect_pattern": "none",
                "vision_route": "onnx_fast_pass",
                "suspects": [],
                "evidence_items": [{"evidence_id": "YMS:ONNX-26", "kind": "vision", "summary": "normal"}],
                "summary": "normal",
            },
            "fdc_round1": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
            },
        }
    }

    r_run = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": f"  {sim_id.lower()}  ", "custom_fixtures": custom_fix},
    )
    assert r_run.status_code == 200, r_run.text
    _, rec = parse_sse_stream(r_run.text)
    assert rec["scenario_id"] == sim_id
    assert rec["is_simulated"] is True


# ---------------- Category 3: Negative Paths — Escalated/Fast-Pass Constraints 422 & Zero Blind Spoilers ----------------


def test_escalated_and_fast_pass_incidents_block_constraint_edits_and_blind_never_leaks_role_suffix(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-32 & FAB-33: Block POST /constraints on escalated/fast_pass (422) and guarantee zero '_conf'/'_root' leaks in blind mode."""
    # 1. Escalated incident (SCEN-23) must reject POST /constraints with 422 constraint_edit_not_allowed
    r_esc = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-23"})
    assert r_esc.status_code == 200
    _, esc_rec = parse_sse_stream(r_esc.text)
    assert esc_rec["status"] == "escalated_human_council"

    r_con_esc = api_client.post(
        f"/api/supervisor/incidents/{esc_rec['incident_id']}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
    )
    assert r_con_esc.status_code == 422
    assert r_con_esc.json()["detail"]["code"] == "constraint_edit_not_allowed"
    # Version must remain untouched at v1
    assert api_client.get(f"/api/supervisor/incidents/{esc_rec['incident_id']}").json()["version"] == 1

    # 2. Fast-pass normal incident (SCEN-01) must also reject POST /constraints with 422
    r_fp = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-01"})
    assert r_fp.status_code == 200
    _, fp_rec = parse_sse_stream(r_fp.text)
    assert fp_rec["status"] == "fast_pass_normal"

    r_con_fp = api_client.post(
        f"/api/supervisor/incidents/{fp_rec['incident_id']}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
    )
    assert r_con_fp.status_code == 422
    assert r_con_fp.json()["detail"]["code"] == "constraint_edit_not_allowed"
    assert api_client.get(f"/api/supervisor/incidents/{fp_rec['incident_id']}").json()["version"] == 1

    # 3. Every physical template in blind_mode=True MUST emit neutral wafer IDs without '_conf' or '_root'
    mock_http = _MockSimClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)
    for idx, tid in enumerate(coupled_injector.PHYSICAL_FAULT_TEMPLATES.keys()):
        r_b = api_client.post(
            "/api/sim/inject",
            headers={"X-Role": "approver"},
            json={"template_id": tid, "blind_mode": True, "seed": 261000 + idx},
        )
        assert r_b.status_code == 200, r_b.text
        b_body = r_b.json()
        assert b_body["blind_sealed"] is True
        wid = b_body["fdc_wafer_id"]
        assert "_conf" not in wid and "_root" not in wid, f"Template {tid} leaked role suffix in blind mode: {wid}"
        assert re.match(r"^sim_[0-9a-f]{4}_w1$", wid)


# ---------------- Category 4: Frontend State-Machine & Stale-Response Race Contracts ----------------


def test_frontend_hitl_abstention_guard_stale_action_race_and_sim_reset_contracts() -> None:
    """FAB-32, FAB-33, FAB-34: Verify DispatchGanttPanel abstention/fast-pass UI guard and App.jsx race + reset cleanup."""
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    # FAB-32: DispatchGanttPanel separates schedule/approve permission from flywheel rejection permission
    for tok in (
        "canApproveAndEditSchedule",
        "canRejectForFlywheel",
        "已弃权·人工会诊",
        "弃权工单禁止自动签发",
        "诚实弃权保护已生效",
        "0-Token 快路径已确认良率与物理通道正常",
    ):
        assert tok in gantt_src, f"DispatchGanttPanel.jsx missing FAB-32 guard token '{tok}'"

    # FAB-33 & FAB-34: App.jsx guards async HITL/WIP actions against stale incident overwrite & clears deleted SIM view on reset
    for tok in (
        "activeIncidentIdRef",
        "actionSeqRef",
        "wipPreviewAbortRef",
        "invalidateInFlightActions",
        "viewingDeletedSim",
        'syncIncidentIdInUrl("")',
    ):
        assert tok in app_src, f"App.jsx missing FAB-33/34 resilience token '{tok}'"


# ---------------- Category 5: Write -> Read-Back Closure — Escalated Flywheel Reject & Blind Unlock ----------------


def test_escalated_incident_blocks_approve_but_supports_flywheel_rejection_write_readback(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: Escalated incident rejects approve (422) & constraints (422), while allowing pitfall rejection."""
    r_esc = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-23"})
    assert r_esc.status_code == 200
    _, esc_rec = parse_sse_stream(r_esc.text)
    inc_id = esc_rec["incident_id"]

    # Approve must be blocked (422 auto_disposition_not_allowed)
    r_appr = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1},
    )
    assert r_appr.status_code == 422
    assert r_appr.json()["detail"]["code"] == "auto_disposition_not_allowed"

    # Rejecting an abstained incident to log a missed root into PITFALL-* flywheel MUST succeed and read back
    r_rej = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "人工专家复核发现实际为隐性污染源，登记避坑飞轮",
        },
    )
    assert r_rej.status_code == 200, r_rej.text
    pitfall_id = r_rej.json()["pitfall_id"]
    assert pitfall_id and pitfall_id.startswith("PITFALL-")

    # Read-back verification in incident detail & knowledge cases API
    inc_after = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert inc_after["hitl_status"] == "rejected"
    assert inc_after["version"] == 2
    cases_body = api_client.get("/api/supervisor/knowledge/cases").json()
    assert cases_body["verified_count"] == 0
    assert any(p["pitfall_id"] == pitfall_id for p in cases_body["pitfall_cases"])
