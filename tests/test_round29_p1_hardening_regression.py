from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.arbitration.scorer import (
    _compute_wat_score,
    _has_normal_wat_hint,
    _has_positive_wat_evidence,
    score_and_arbitrate_candidates,
)
from app.db.sqlite_store import SQLiteSupervisorStore
from app.dispatch.etch_cpsat import solve_etch_schedule
from app.main import app
from app.supervisor.graph import _fallback_schedule


REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_incident_payload(
    *,
    incident_id: str,
    scenario_id: str = "SCEN-10",
    lot_id: str = "LOT-202612-01",
    is_simulated: bool = False,
) -> Dict[str, Any]:
    return {
        "incident_id": incident_id,
        "scenario_id": scenario_id,
        "lot_id": lot_id,
        "wafer_id": f"{lot_id}-W01",
        "defect_pattern": "Edge-Ring",
        "transport_mode": "snapshot",
        "version": 1,
        "status": "awaiting_hitl",
        "hitl_status": "pending",
        "conflict_type": "CONFLICT_A_CONFOUNDER",
        "joint_confidence": 0.94,
        "quarantined_chamber": "ETCH-03:CH-B",
        "is_simulated": is_simulated,
        "arbitration": {
            "status": "resolved",
            "joint_confidence": 0.94,
            "primary_root": {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
            },
            "secondary_roots": [],
            "falsified_suspects": [],
            "executive_summary": "测试仲裁结论",
        },
        "blast_radius": {"affected_lot_count": 3},
        "schedule": {"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360},
    }


# 1) Happy Path: duration_min honored & scorer distinguishes normal vs abnormal WAT notes
def test_round29_happy_path_pm_duration_and_scorer_abnormal_wat() -> None:
    client = TestClient(app)
    resp = client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "down_duration_min": 180,
            "extra_constraints": {
                "pm_windows": [
                    {
                        "chamber_id": "ETCH-01:CH-A",
                        "start_min": 60,
                        "duration_min": 90,
                        "reason": "预防保养",
                    }
                ]
            },
        },
    )
    assert resp.status_code == 200, resp.text
    pms = resp.json()["schedule"]["applied_constraints"]["pm_windows"]
    assert pms == [
        {
            "chamber_id": "ETCH-01:CH-A",
            "start_min": 60,
            "end_min": 150,
            "reason": "预防保养",
        }
    ]

    # Normal notes must be recognized as negative/normal hints
    for normal_note in (
        "WAT within spec",
        "No significant shift observed",
        "WAT normal across 49 points",
        "参数正常，无异常",
        "未见偏移，工艺稳定",
        "Confounded by downstream etch route",
    ):
        assert _has_normal_wat_hint(normal_note) is True, normal_note

    # Abnormal / negated-normal notes must NEVER be misclassified as normal!
    for abnormal_note in (
        "abnormal CD shift +4.2nm on edge dies",
        "non-normal Vth drift +35mV",
        "not normal: contact resistance elevated",
        "deviating from normal spec by +5%",
        "偏离正常范围，边缘漏电激增",
        "不正常，存在明显膜厚漂移",
        "非正常波动，超出正常控制限",
        "异常温升导致栅氧击穿",
    ):
        assert _has_normal_wat_hint(abnormal_note) is False, abnormal_note
        suspect = {
            "step_id": "CVD_ILD",
            "tool_id": "CVD-02",
            "chamber_id": "CH-A",
            "confidence": 0.88,
            "p_value_fdr": 0.002,
            "abn_coverage": 0.85,
            "wat_evidence_id": "YMS:WAT-ABN-01",
            "wat_pm_note": abnormal_note,
        }
        assert _has_positive_wat_evidence(suspect) is True, abnormal_note
        assert _compute_wat_score(suspect, stat_score=0.85, is_etch=False) >= 0.80

    # End-to-end scorer check: non-etch true culprit with "abnormal" WAT note must resolve, not abstain
    scored = score_and_arbitrate_candidates(
        yms_round1={
            "status": "anomaly",
            "suspects": [
                {
                    "step_id": "CVD_ILD",
                    "tool_id": "CVD-02",
                    "chamber_id": "CH-A",
                    "confidence": 0.84,
                    "p_value_fdr": 0.004,
                    "abn_coverage": 0.82,
                    "wat_evidence_id": "YMS:WAT-99",
                    "wat_pm_note": "abnormal edge oxide thickness +7.5% (偏离正常范围)",
                }
            ],
        },
        fdc_round1={},
        yms_round2=None,
        fdc_round2={},
        conflict_type="NONE_OR_ALIGNED",
    )
    assert scored["status"] == "resolved"
    assert scored["joint_confidence"] >= 0.80
    assert scored["primary_root"]["tool_id"] == "CVD-02"


# 2) Boundaries & Concurrency: HITL double-commit serialization, KeyError->404, & uniform body/length caps
def test_round29_boundaries_hitl_concurrency_keyerror_and_body_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "r29_concurrency.db"
    store = SQLiteSupervisorStore(db_path)
    store.create_or_replace_incident(_make_incident_payload(incident_id="INC-R29-RACE"))

    monkeypatch.setattr("app.main.get_sqlite_store", lambda *_a, **_kw: store)

    # Track how many times write-gated commit_disposition_order executes under concurrent approvals
    import app.main as main_mod

    orig_commit = main_mod.bridge_commit_disposition_with_token
    commit_calls = {"count": 0}

    def _counting_commit(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        commit_calls["count"] += 1
        return orig_commit(*args, **kwargs)

    monkeypatch.setattr(main_mod, "bridge_commit_disposition_with_token", _counting_commit)

    def _submit_approve(_idx: int) -> int:
        with TestClient(app) as c:
            r = c.post(
                "/api/supervisor/incidents/INC-R29-RACE/approve",
                json={"decision": "approved", "expected_version": 1, "reviewer_note": f"worker-{_idx}"},
            )
            return r.status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(_submit_approve, range(4)))

    assert statuses.count(200) == 1
    assert statuses.count(409) == 3
    assert commit_calls["count"] == 1, f"Expected single write-gate commit, got {commit_calls['count']}"

    # Concurrent deletion race (KeyError inside atomic store method) -> structured 404, never 500
    store.create_or_replace_incident(_make_incident_payload(incident_id="INC-R29-DEL"))

    def _raise_keyerror(*_a: Any, **_kw: Any) -> Dict[str, Any]:
        raise KeyError("INC-R29-DEL")

    monkeypatch.setattr(store, "finalize_rejection_atomic", _raise_keyerror)
    monkeypatch.setattr(store, "update_incident_constraints_atomic", _raise_keyerror)

    client = TestClient(app)
    r_rej = client.post(
        "/api/supervisor/incidents/INC-R29-DEL/approve",
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "deleted mid-flight",
        },
    )
    assert r_rej.status_code == 404
    assert r_rej.json()["detail"]["code"] == "incident_not_found"

    r_con = client.post(
        "/api/supervisor/incidents/INC-R29-DEL/constraints",
        json={"instruction": "把 ETCH-01:CH-A 设为PM保养 120-180分钟", "expected_version": 1},
    )
    assert r_con.status_code == 404
    assert r_con.json()["detail"]["code"] == "incident_not_found"

    # Uniform body-size cap across all 5 previously unprotected POST endpoints
    monkeypatch.setenv("MAX_JSON_BODY_BYTES", "1024")
    try:
        oversized = "X" * 1200
        for path, body in (
            ("/api/supervisor/dispatch/preview", {"quarantined_chamber": "ETCH-03:CH-B", "wip_scenario_id": oversized}),
            ("/api/supervisor/incidents/INC-R29-DEL/constraints", {"instruction": oversized, "expected_version": 1}),
            (
                "/api/supervisor/incidents/INC-R29-DEL/approve",
                {"decision": "approved", "expected_version": 1, "reviewer_note": oversized},
            ),
            ("/api/sim/inject", {"template_id": "conflict_a_confounder", "target_chamber": oversized}),
            ("/api/admin/storage/prune", {"dry_run": True, "padding": oversized}),
        ):
            r413 = client.post(path, json=body)
            assert r413.status_code == 413, (path, r413.status_code, r413.text)
            assert r413.json()["detail"]["code"] == "payload_too_large"
    finally:
        monkeypatch.delenv("MAX_JSON_BODY_BYTES", raising=False)

    # Pydantic max_length enforcement on instruction & reviewer_note (> 2000 chars -> 422)
    r_long_inst = client.post(
        "/api/supervisor/incidents/INC-R29-DEL/constraints",
        json={"instruction": "A" * 2005, "expected_version": 1},
    )
    assert r_long_inst.status_code == 422

    r_long_note = client.post(
        "/api/supervisor/incidents/INC-R29-DEL/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "N" * 2005},
    )
    assert r_long_note.status_code == 422


# 3) Negative & Malformed Inputs: pm_windows null fields return 422 / -32602 (never 500)
@pytest.mark.parametrize(
    "bad_pm",
    [
        {"chamber_id": "ETCH-01:CH-A", "start_min": None},
        {"chamber_id": "ETCH-01:CH-A", "end_min": None},
        {"chamber_id": "ETCH-01:CH-A", "duration_min": None},
        {"chamber_id": None, "start_min": 60, "end_min": 120},
        {"chamber_id": "", "start_min": 60, "end_min": 120},
    ],
)
def test_round29_negative_dispatch_preview_null_pm_fields_no_500(bad_pm: Dict[str, Any]) -> None:
    client = TestClient(app)
    resp = client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "down_duration_min": 180,
            "extra_constraints": {"pm_windows": [bad_pm]},
        },
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["code"] == "invalid_extra_constraints"

    rpc = client.post(
        "/api/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": "r29-null-pm",
            "method": "tools/call",
            "params": {
                "name": "solve_etch_dispatch_cpsat",
                "arguments": {
                    "quarantined_chamber": "ETCH-03:CH-B",
                    "down_duration_min": 180,
                    "extra_constraints": {"pm_windows": [bad_pm]},
                },
            },
        },
    )
    assert rpc.status_code == 200
    assert rpc.json()["error"]["code"] == -32602

    # Direct solver & fallback remain defensive even if called without MCP validation
    direct = solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=180,
        extra_constraints={"pm_windows": [{"chamber_id": "ETCH-01:CH-A", "start_min": None, "end_min": None}]},
    )
    assert direct["ok"] is True
    fb = _fallback_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=180,
        extra_constraints={"pm_windows": [{"chamber_id": "ETCH-01:CH-A", "start_min": None, "end_min": None}]},
    )
    assert fb["ok"] is True


# 4) Frontend-Backend Contract: httpError detail.reason, 100% OCAP action_type & rf_power ZH, SIM handoff + ETCH-01
def test_round29_frontend_backend_contracts() -> None:
    http_err_src = (REPO_ROOT / "frontend" / "src" / "utils" / "httpError.js").read_text(encoding="utf-8")
    assert "obj.detail.reason" in http_err_src
    assert "obj.reason" in http_err_src

    kb_lines = [
        json.loads(line)
        for line in (REPO_ROOT / "config" / "ocap_and_arbitration_kb.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    kb_action_types = {str(item["action_type"]) for item in kb_lines if item.get("action_type")}
    assert len(kb_action_types) >= 7

    ukc_src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    labels_src = (REPO_ROOT / "frontend" / "src" / "utils" / "labels.js").read_text(encoding="utf-8")
    assert "../utils/labels.js" in ukc_src and "formatOcapActionLabel" in ukc_src
    m = re.search(r"export const OCAP_ACTION_LABELS\s*=\s*\{(.*?)\};", labels_src, re.S)
    assert m is not None, "OCAP_ACTION_LABELS block missing in frontend/src/utils/labels.js"
    action_block = m.group(1)
    for act in sorted(kb_action_types):
        assert re.search(rf"\b{re.escape(act)}\s*:", action_block), f"Unmapped OCAP action_type: {act}"
    assert "rf_power:" in labels_src

    fdc_src = (REPO_ROOT / "frontend" / "src" / "components" / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")
    assert "../utils/labels.js" in fdc_src and "formatSubsystemLabel" in fdc_src
    assert "当前联动/实测晶圆" in fdc_src
    assert "loadAlarms({ reloadDetail: false })" in fdc_src

    yms_src = (REPO_ROOT / "frontend" / "src" / "components" / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    assert '"ETCH-01"' in yms_src and '"ETCH-02"' in yms_src and '"ETCH-03"' in yms_src
    assert "retriedCtxKeyRef" in yms_src
    assert "preferContextLot: true" in yms_src


# 5) Write -> Read-Back Closed Loop: SIM-* rejection stays isolated from production pitfall_cases & clears cleanly
def test_round29_write_readback_sim_rejection_sandbox_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "r29_sim_isolation.db"
    store = SQLiteSupervisorStore(db_path)

    # Create 1 real production incident + 1 synthetic SIM-* incident
    store.create_or_replace_incident(
        _make_incident_payload(
            incident_id="INC-PROD-01",
            scenario_id="SCEN-10",
            lot_id="LOT-202612-01",
            is_simulated=False,
        )
    )
    store.create_or_replace_incident(
        _make_incident_payload(
            incident_id="INC-SIM-01",
            scenario_id="SIM-ABCD",
            lot_id="LOT-SIM-ABCD",
            is_simulated=True,
        )
    )

    monkeypatch.setattr("app.main.get_sqlite_store", lambda *_a, **_kw: store)
    client = TestClient(app)

    # Reject synthetic SIM-* incident via API
    r_sim = client.post(
        "/api/supervisor/incidents/INC-SIM-01/approve",
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "仿真实验误判测试，绝不应污染正式避坑库",
        },
    )
    assert r_sim.status_code == 200, r_sim.text
    sim_body = r_sim.json()
    assert sim_body["hitl_status"] == "rejected"
    assert sim_body["sandbox_isolated"] is True
    assert sim_body["pitfall_id"] is None

    # Read-back: production pitfall_cases & matching pitfalls for SCEN-10 remain 100% clean
    assert store.export_bad_cases() == []
    assert (
        store.get_matching_pitfalls(
            scenario_id="SCEN-10",
            defect_pattern="Edge-Ring",
            conflict_type="CONFLICT_A_CONFOUNDER",
        )
        == []
    )

    # Reject real SCEN-10 incident via API -> MUST write to production pitfall_cases
    r_prod = client.post(
        "/api/supervisor/incidents/INC-PROD-01/approve",
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "正式产线工单驳回，应沉淀至避坑库",
        },
    )
    assert r_prod.status_code == 200, r_prod.text
    prod_body = r_prod.json()
    assert prod_body["sandbox_isolated"] is False
    assert str(prod_body["pitfall_id"]).startswith("PITFALL-")

    # Read-back after clear_sim_scenarios: rejected SIM-* incident is cleanly purged while real pitfall survives
    cleared = store.clear_sim_scenarios()
    assert cleared["removed_incidents"] == 1
    assert store.get_incident("INC-SIM-01") is None
    assert store.get_incident("INC-PROD-01") is not None
    exported = store.export_bad_cases()
    assert len(exported) == 1
    assert exported[0]["incident_id"] == "INC-PROD-01"
