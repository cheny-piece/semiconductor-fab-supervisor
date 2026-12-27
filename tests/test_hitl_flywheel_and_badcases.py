from __future__ import annotations

import json
from typing import Any, Dict

from fastapi.testclient import TestClient

from app.db.sqlite_store import get_sqlite_store
from tests.conftest import parse_sse_stream


def test_long_term_memory_isolation_and_badcase_pitfall_flywheel(
    api_client: TestClient,
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    store = get_sqlite_store()

    # Step 1: Pending unapproved incident MUST NOT enter verified_arbitration_cases
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFA-CMP", "custom_fixtures": custom_unit_fixtures},
    )
    assert r1.status_code == 200
    _, rec1 = parse_sse_stream(r1.text)
    inc1 = rec1["incident_id"]
    assert store.list_verified_cases() == []

    # Step 2: Rejection without valid reject_category is blocked with HTTP 422
    bad_rej = api_client.post(
        f"/api/supervisor/incidents/{inc1}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "rejected", "expected_version": 1, "reviewer_note": "missing category"},
    )
    assert bad_rej.status_code == 422

    # Step 3: Valid rejection writes PITFALL-* and NEVER pollutes verified_arbitration_cases
    ok_rej = api_client.post(
        f"/api/supervisor/incidents/{inc1}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "需核查 CMP 研磨垫寿命与混杂路径后再定责。",
        },
    )
    assert ok_rej.status_code == 200
    rej_body = ok_rej.json()
    pitfall_id = rej_body["pitfall_id"]
    assert pitfall_id.startswith("PITFALL-")
    assert rej_body["case_memory_id"] is None
    assert store.list_verified_cases() == []

    # Step 4: Export /api/evals/bad-cases.jsonl and verify lossless NDJSON structure
    exp = api_client.get("/api/evals/bad-cases.jsonl")
    assert exp.status_code == 200
    lines = [json.loads(line) for line in exp.text.splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["pitfall_id"] == pitfall_id
    assert lines[0]["reject_category"] == "wrong_arbitration"

    # Step 5: Re-running same scenario/conflict type automatically injects PITFALL-* warning
    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFA-CMP", "custom_fixtures": custom_unit_fixtures},
    )
    assert r2.status_code == 200
    _, rec2 = parse_sse_stream(r2.text)
    dumped_rec2 = json.dumps(rec2, ensure_ascii=False)
    assert pitfall_id in dumped_rec2
    assert len(rec2["arbitration"]["pitfall_warnings"]) >= 1

    # Step 6: Approving rec2 writes to verified_arbitration_cases
    ok_app = api_client.post(
        f"/api/supervisor/incidents/{rec2['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Approved after pitfall review"},
    )
    assert ok_app.status_code == 200
    verified = store.list_verified_cases()
    assert len(verified) == 1
    assert verified[0]["incident_id"] == rec2["incident_id"]
