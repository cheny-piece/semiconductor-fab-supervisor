"""Regression tests for FAB-01 (live Conflict-A quarantine linkage) & FAB-02 (warning-free import)."""

from __future__ import annotations

import json
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app.a2a.client import LiveHttpTransport, SnapshotReplayTransport
from app.a2a.protocol import format_sse_data, make_fdc_normal_artifact, make_fdc_unreachable_artifact
from app.arbitration.conflict_detector import CONFLICT_A_CONFOUNDER, detect_cross_agent_conflict
from app.arbitration.scorer import score_and_arbitrate_candidates
from app.config import get_settings
from app.supervisor.graph import _resolve_fdc_probe_wafer_id
from tests.conftest import parse_sse_stream


def _build_scen10_live_mock_handler(recorded_fdc_requests: List[Dict[str, Any]]) -> httpx.MockTransport:
    """Simulate real :8001 FDC (strict LAM 9600 wafer_id check -> 404 on LOT-*) & :8002 YMS for SCEN-10."""
    yms_r1 = {
        "agent_id": "yms-agent",
        "status": "anomaly",
        "lot_id": "LOT-202612-11",
        "wafer_id": "LOT-202612-11-W01",
        "yield_pct": 81.4,
        "defect_pattern": "Edge-Ring",
        "secondary_pattern": None,
        "is_composite": False,
        "vision_route": "onnx_only",
        "suspects": [
            {
                "rank": 1,
                "step_id": "ETCH_BARC",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "p_value_fdr": 5e-06,
                "yield_delta": -17.77,
                "abn_coverage": 1.0,
                "confidence": 0.96,
                "evidence_id": "YMS:STAT-01",
                "wat_pm_note": "RF/run hours=112.5h, edge_cd shift +3.6nm",
                "wat_evidence_id": "YMS:SQL-01",
            },
            {
                "rank": 2,
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "p_value_fdr": 0.0004,
                "yield_delta": -15.03,
                "abn_coverage": 0.9091,
                "confidence": 0.95,
                "evidence_id": "YMS:STAT-02",
                "wat_pm_note": "RF/run hours=268.0h (Early Focus Ring Erosion), edge_cd shift +4.2nm",
                "wat_evidence_id": "YMS:SQL-02",
            },
        ],
        "evidence_items": [
            {"evidence_id": "YMS:ONNX-01", "kind": "vision", "summary": "ONNX Edge-Ring"},
            {"evidence_id": "YMS:STAT-01", "kind": "stat", "summary": "Confounded ETCH_BARC/ETCH-02/CH-A"},
            {"evidence_id": "YMS:STAT-02", "kind": "stat", "summary": "ETCH_MAIN/ETCH-03/CH-B"},
            {"evidence_id": "YMS:SQL-02", "kind": "sql", "summary": "WAT edge_cd shift +4.2nm on ETCH-03/CH-B"},
        ],
        "summary": "Edge-Ring yield drop localized to ETCH_BARC/ETCH-02/CH-A initially.",
        "latency_ms": 15.0,
    }
    yms_r2 = {
        **yms_r1,
        "suspects": [
            {
                **yms_r1["suspects"][1],
                "rank": 1,
                "evidence_id": "YMS:STAT-01",
                "wat_evidence_id": "YMS:SQL-01",
            }
        ],
        "evidence_items": [
            {"evidence_id": "YMS:ONNX-01", "kind": "vision", "summary": "ONNX Edge-Ring"},
            {"evidence_id": "YMS:STAT-01", "kind": "stat", "summary": "After excluding ETCH-02, ETCH_MAIN/ETCH-03/CH-B"},
            {"evidence_id": "YMS:SQL-01", "kind": "sql", "summary": "WAT confirms ETCH-03/CH-B"},
        ],
        "summary": "After excluding ETCH-02, localized to ETCH_MAIN/ETCH-03/CH-B.",
    }
    valid_lam_wafers = {
        "l2902": {
            **make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
            "wafer_id": "l2902",
            "max_abs_z": 1.637,
        },
        "l2917": {
            "agent_id": "fdc-agent",
            "status": "anomaly",
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "wafer_id": "l2917",
            "experiment": "l29",
            "is_anomaly": True,
            "z_threshold_used": 5.5,
            "max_abs_z": 6.612,
            "rms_z": 2.049,
            "health_index": 0.0,
            "pca": {"t2": 27.06, "spe": 646.43, "is_mv_anomaly": True},
            "primary_subsystem": "vacuum_pressure",
            "causal_roots": ["vacuum_pressure"],
            "top_sensors": [
                {"variable": "Pressure", "subsystem": "vacuum_pressure", "z_score": 6.612, "slope_r2": 0.121}
            ],
            "manual_hits": [],
            "evidence_items": [
                {"evidence_id": "FDC:SENS-01", "kind": "sensor", "summary": "ETCH-03/CH-B Pressure Z=+6.61"}
            ],
            "sparklines": [],
            "summary": "Physical vacuum_pressure anomaly confirmed on ETCH-03/CH-B.",
            "latency_ms": 12.0,
        },
    }

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        params = body.get("parameters") or {}
        if request.url.port == 8002:
            art = yms_r2 if int(body.get("round") or 1) >= 2 else yms_r1
            sse = format_sse_data({"event": "completed", "artifact": art})
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

        if request.url.port == 8001:
            recorded_fdc_requests.append(params)
            raw_wid = (params.get("wafer_id") or "").strip()
            if raw_wid and raw_wid not in valid_lam_wafers:
                return httpx.Response(
                    404,
                    json={"detail": {"code": "wafer_not_found", "message": f"未找到 LAM 9600 晶圆: {raw_wid}"}},
                )
            art = dict(valid_lam_wafers.get(raw_wid) or make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-B", 3.5))
            if params.get("z_threshold_override") is not None:
                art["z_threshold_used"] = float(params["z_threshold_override"])
            sse = format_sse_data({"event": "completed", "artifact": art})
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

        return httpx.Response(404, json={"detail": "unknown port"})

    return httpx.MockTransport(_handler)


def test_live_scen10_conflict_a_locks_and_quarantines_etch03_chb_write_readback_and_approve(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy Path + Write->Read-Back + Approval contract: live SCEN-10 must quarantine ETCH-03:CH-B (never null)."""
    recorded_fdc_requests: List[Dict[str, Any]] = []
    mock_transport = _build_scen10_live_mock_handler(recorded_fdc_requests)
    mock_client = httpx.AsyncClient(transport=mock_transport)

    scen10_catalog = {
        "SCEN-10": {
            "scenario_id": "SCEN-10",
            "lot_id": "LOT-202612-11",
            "wafer_id": "LOT-202612-11-W01",
            "fdc_wafer_map": {"ETCH-02:CH-A": "l2902", "ETCH-03:CH-B": "l2917"},
        }
    }

    import app.main as main_mod

    monkeypatch.setattr(
        main_mod,
        "resolve_transport",
        lambda transport_mode=None, custom_fixtures=None, settings=None: LiveHttpTransport(
            settings=settings or get_settings(),
            http_client=mock_client,
            snapshot_catalog=SnapshotReplayTransport(fixtures=scen10_catalog),
        ),
    )

    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "live"},
    )
    assert resp.status_code == 200
    events, rec = parse_sse_stream(resp.text)

    assert rec["conflict_type"] == CONFLICT_A_CONFOUNDER
    assert rec["status"] == "awaiting_hitl"
    assert rec["arbitration"]["primary_root"]["step_id"] == "ETCH_MAIN"
    assert rec["arbitration"]["primary_root"]["tool_id"] == "ETCH-03"
    assert rec["arbitration"]["primary_root"]["chamber_id"] == "CH-B"
    assert rec["arbitration"]["fdc_degraded"] is False
    assert rec["arbitration"]["allow_auto_quarantine"] is True
    assert rec["quarantined_chamber"] == "ETCH-03:CH-B"
    assert rec["schedule"]["quarantined_chamber"] == "ETCH-03:CH-B"
    assert rec["schedule"]["solver_status"] == "OPTIMAL"

    # Contract assertions: executive_summary non-empty & grounded citations
    assert rec["arbitration"]["executive_summary"].strip()
    assert len(rec["arbitration"]["cited_evidence_ids"]) >= 2

    # Ensure unmapped sibling ETCH-02:CH-B was NOT spuriously probed and no YMS LOT-* wafer_id leaked to FDC
    probed_chambers = {f"{p['tool_id']}:{p['chamber_id']}" for p in recorded_fdc_requests}
    assert probed_chambers == {"ETCH-02:CH-A", "ETCH-03:CH-B"}
    assert all(not str(p.get("wafer_id") or "").startswith("LOT-") for p in recorded_fdc_requests)

    # Dispatch SSE event contract check
    dispatch_events = [ev for ev in events if ev.get("event") == "dispatch_plan"]
    assert len(dispatch_events) == 1
    assert dispatch_events[0]["schedule"]["quarantined_chamber"] == "ETCH-03:CH-B"

    # Write -> Read-Back persistence check
    inc_id = rec["incident_id"]
    fetched = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert fetched.status_code == 200
    fetched_body = fetched.json()
    assert fetched_body["quarantined_chamber"] == "ETCH-03:CH-B"
    assert fetched_body["schedule"]["quarantined_chamber"] == "ETCH-03:CH-B"

    # HITL Approval closes the loop with quarantined_chamber preserved
    approved = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Live SCEN-10 verified"},
    )
    assert approved.status_code == 200
    assert approved.json()["committed_order"]["quarantined_chamber"] == "ETCH-03:CH-B"


def test_conflict_a_sibling_probing_respects_fdc_wafer_map_boundary() -> None:
    """Boundary: omit unmapped sibling when fdc_wafer_map is given; keep sibling when fdc_wafer_map is empty."""
    yms_r1 = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring",
        "suspects": [
            {"rank": 1, "step_id": "ETCH_BARC", "tool_id": "ETCH-02", "chamber_id": "CH-A"},
            {"rank": 2, "step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
        ],
    }
    fdc_r1 = {
        "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
    }

    with_map = detect_cross_agent_conflict(
        yms_artifact=yms_r1,
        fdc_artifacts=fdc_r1,
        round_completed=1,
        fdc_wafer_map={"ETCH-02:CH-A": "l2902", "ETCH-03:CH-B": "l2917"},
    )
    assert with_map["conflict_type"] == CONFLICT_A_CONFOUNDER
    targets_with_map = {f"{t['tool_id']}:{t['chamber_id']}" for t in with_map["fdc_followup_targets"]}
    assert targets_with_map == {"ETCH-02:CH-A", "ETCH-03:CH-B"}

    without_map = detect_cross_agent_conflict(
        yms_artifact=yms_r1,
        fdc_artifacts=fdc_r1,
        round_completed=1,
        fdc_wafer_map=None,
    )
    targets_without_map = {f"{t['tool_id']}:{t['chamber_id']}" for t in without_map["fdc_followup_targets"]}
    assert "ETCH-02:CH-B" in targets_without_map


def test_resolve_fdc_probe_wafer_id_blocks_yms_lot_wafer_leak_in_live_mode() -> None:
    """Boundary & negative input guard: live mode strips YMS LOT-* IDs while preserving valid LAM IDs."""
    wmap = {"ETCH-02:CH-A": "l2902"}
    assert _resolve_fdc_probe_wafer_id("ETCH-02:CH-A", wmap, "LOT-202612-11-W01", "live") == "l2902"
    assert _resolve_fdc_probe_wafer_id("ETCH-02:CH-B", wmap, "LOT-202612-11-W01", "live") is None
    assert _resolve_fdc_probe_wafer_id("ETCH-02:CH-B", wmap, "W-LOT10-01", "live") is None
    assert _resolve_fdc_probe_wafer_id("ETCH-02:CH-B", wmap, "l2917", "live") == "l2917"
    assert _resolve_fdc_probe_wafer_id("ETCH-02:CH-B", wmap, "LOT-202612-11-W01", "snapshot") == "LOT-202612-11-W01"


def test_scorer_ignores_unrelated_non_candidate_fdc_unreachable_but_blocks_candidate_degradation() -> None:
    """Boundary + negative chaos path: unrelated FDC error doesn't block verified root; candidate outage MUST block."""
    yms_r1 = {
        "status": "anomaly",
        "suspects": [
            {
                "rank": 1,
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "p_value_fdr": 0.0004,
                "yield_delta": -15.0,
                "abn_coverage": 0.91,
                "confidence": 0.95,
                "evidence_id": "YMS:STAT-01",
                "wat_pm_note": "edge_cd shift +4.2nm",
                "wat_evidence_id": "YMS:SQL-01",
            }
        ],
    }
    confirmed_etch03 = {
        "agent_id": "fdc-agent",
        "status": "anomaly",
        "step_id": "ETCH_MAIN",
        "tool_id": "ETCH-03",
        "chamber_id": "CH-B",
        "is_anomaly": True,
        "max_abs_z": 6.61,
        "pca": {"t2": 27.0, "spe": 640.0, "is_mv_anomaly": True},
        "primary_subsystem": "vacuum_pressure",
        "causal_roots": ["vacuum_pressure"],
        "evidence_items": [{"evidence_id": "FDC:SENS-01", "kind": "sensor", "summary": "Z=6.61"}],
    }

    # Case 1: Unrelated non-candidate chamber degraded -> verified ETCH-03:CH-B still allowed to quarantine
    res_unrelated = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1={"ETCH-03:CH-B": confirmed_etch03},
        fdc_round2={"ETCH-02:CH-B": make_fdc_unreachable_artifact("ETCH_MAIN", "ETCH-02", "CH-B", "http_404")},
        conflict_type=CONFLICT_A_CONFOUNDER,
    )
    assert res_unrelated["status"] == "resolved"
    assert res_unrelated["fdc_degraded"] is False
    assert res_unrelated["allow_auto_quarantine"] is True

    # Case 2: Actual candidate degraded (chaos outage) -> MUST escalate & forbid auto quarantine
    res_candidate_down = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1={"ETCH-03:CH-B": make_fdc_unreachable_artifact("ETCH_MAIN", "ETCH-03", "CH-B", "timeout")},
    )
    assert res_candidate_down["status"] == "escalated_human_council"
    assert res_candidate_down["fdc_degraded"] is True
    assert res_candidate_down["allow_auto_quarantine"] is False


def test_live_scen10_fdc_outage_still_escalates_with_no_auto_quarantine(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative chaos test: when live FDC service is unreachable (503), SCEN-10 MUST NOT quarantine any chamber."""

    def _outage_handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 8001:
            return httpx.Response(503, json={"detail": "fdc down"})
        return httpx.Response(503, json={"detail": "yms down"})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_outage_handler))
    import app.main as main_mod

    monkeypatch.setattr(
        main_mod,
        "resolve_transport",
        lambda transport_mode=None, custom_fixtures=None, settings=None: LiveHttpTransport(
            settings=settings or get_settings(),
            http_client=mock_client,
        ),
    )

    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "live"},
    )
    assert resp.status_code == 200
    _, rec = parse_sse_stream(resp.text)
    assert rec["status"] == "escalated_human_council"
    assert rec["quarantined_chamber"] is None
    assert rec["schedule"]["quarantined_chamber"] is None
