from __future__ import annotations

from typing import Any, Dict

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream


def test_discovery_and_catalog_endpoints(api_client: TestClient) -> None:
    health = api_client.get("/health")
    assert health.status_code == 200
    h_data = health.json()
    assert h_data["status"] == "ok"
    assert h_data["sqlite_ready"] is True
    assert h_data["rss_mb"] > 0.0

    card = api_client.get("/.well-known/agent.json")
    assert card.status_code == 200
    assert card.json()["agent_id"] == "fab-supervisor"

    scens = api_client.get("/api/supervisor/scenarios")
    assert scens.status_code == 200
    assert len(scens.json()["scenarios"]) >= 6

    mesh = api_client.get("/api/supervisor/mesh")
    assert mesh.status_code == 200
    mesh_data = mesh.json()
    assert len(mesh_data["agents"]) == 3
    assert len(mesh_data["mcp_tools"]) >= 4


def test_supervisor_e2e_all_six_routing_and_conflict_modes(
    api_client: TestClient,
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    # 1. Normal 0-Token Fast Pass
    r_norm = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-NORM", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_norm.status_code == 200
    ev_norm, rec_norm = parse_sse_stream(r_norm.text)
    seq_ids = [e["seq_id"] for e in ev_norm]
    assert seq_ids == list(range(1, len(ev_norm) + 1))
    assert rec_norm["status"] == "fast_pass_normal"
    assert rec_norm["reverify_rounds"] == 0
    assert rec_norm["quarantined_chamber"] is None
    assert rec_norm["token_usage"]["total_tokens"] == 0

    # 2. Aligned Single Etch Root (0 conflict reverify, quarantines ETCH-03:CH-B)
    r_align = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-ALIGNED", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_align.status_code == 200
    ev_align, rec_align = parse_sse_stream(r_align.text)
    assert not any(e["event"] == "conflict_detected" for e in ev_align)
    assert rec_align["reverify_rounds"] == 0
    assert rec_align["arbitration"]["primary_root"]["tool_id"] == "ETCH-03"
    assert rec_align["schedule"]["quarantined_chamber"] == "ETCH-03:CH-B"

    # 3. Conflict-A Confounder -> Non-Etch CMP Culprit (MUST NOT quarantine any Etch chamber!)
    r_confa = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFA-CMP", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_confa.status_code == 200
    ev_confa, rec_confa = parse_sse_stream(r_confa.text)
    assert any(
        e["event"] == "conflict_detected" and e["conflict_type"] == "CONFLICT_A_CONFOUNDER"
        for e in ev_confa
    )
    assert rec_confa["reverify_rounds"] == 1
    assert rec_confa["arbitration"]["primary_root"]["step_id"] == "CMP_PLANAR"
    assert rec_confa["arbitration"]["primary_root"]["tool_id"] == "CMP-01"
    assert rec_confa["quarantined_chamber"] is None
    assert rec_confa["schedule"]["quarantined_chamber"] is None
    assert rec_confa["blast_radius"]["affected_lot_count"] >= 1

    # 4. Conflict-B Subthreshold Drift -> Round-2 Z=3.5 override confirms ETCH-01:CH-B
    r_confb = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFB", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_confb.status_code == 200
    ev_confb, rec_confb = parse_sse_stream(r_confb.text)
    assert any(
        e["event"] == "conflict_detected" and e["conflict_type"] == "CONFLICT_B_SUBTHRESHOLD"
        for e in ev_confb
    )
    assert rec_confb["reverify_rounds"] == 1
    assert rec_confb["schedule"]["quarantined_chamber"] == "ETCH-01:CH-B"

    # 5. Conflict-C Composite Defect -> Dual roots (ETCH-03:CH-A + CMP-01:PLATEN-1)
    r_confc = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFC", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_confc.status_code == 200
    _, rec_confc = parse_sse_stream(r_confc.text)
    assert rec_confc["conflict_type"] == "CONFLICT_C_COMPOSITE"
    assert rec_confc["reverify_rounds"] == 1
    all_roots = [rec_confc["arbitration"]["primary_root"]] + rec_confc["arbitration"]["secondary_roots"]
    root_tools = {r["tool_id"] for r in all_roots}
    assert {"ETCH-03", "CMP-01"}.issubset(root_tools)
    assert rec_confc["schedule"]["quarantined_chamber"] == "ETCH-03:CH-A"

    # 6. Unresolved Abstain -> C_joint < 0.65 -> escalated_human_council, no chamber quarantined
    r_abs = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-ABSTAIN", "custom_fixtures": custom_unit_fixtures},
    )
    assert r_abs.status_code == 200
    _, rec_abs = parse_sse_stream(r_abs.text)
    assert rec_abs["status"] == "escalated_human_council"
    assert rec_abs["arbitration"]["primary_root"] is None
    assert rec_abs["schedule"]["quarantined_chamber"] is None

    # Verify incident retrieval, SSE checkpoint event replay, and observability aggregation
    inc_list = api_client.get("/api/supervisor/incidents").json()["incidents"]
    assert len(inc_list) >= 6

    ev_replay = api_client.get(f"/api/supervisor/incidents/{rec_confa['incident_id']}/events?after_seq=2")
    assert ev_replay.status_code == 200
    assert all(e["seq_id"] > 2 for e in ev_replay.json()["events"])

    obs = api_client.get("/api/observability")
    assert obs.status_code == 200
    obs_data = obs.json()
    assert obs_data["routing_breakdown"].get("fast_pass_normal", 0) >= 1
    assert obs_data["routing_breakdown"].get("escalated_human_council", 0) >= 1
