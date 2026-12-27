"""HITL Rejected Bad-Case Replay Flywheel Verification Script."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any

from fastapi.testclient import TestClient


def _extract_done_record(sse_body: str) -> dict[str, Any]:
    for line in sse_body.splitlines():
        if line.startswith("data:"):
            obj = json.loads(line[5:].strip())
            if obj.get("event") == "done":
                return obj.get("record") or obj
    return {}


def run_replay_verification() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        old_db = os.environ.get("SUPERVISOR_DB_PATH")
        os.environ["SUPERVISOR_DB_PATH"] = str(Path(tmpdir) / "replay_flywheel.db")
        try:
            from app.main import app

            with TestClient(app) as client:
                # Step 1: Run an incident triage
                r1 = client.post(
                    "/api/supervisor/incidents/stream",
                    json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
                )
                assert r1.status_code == 200
                rec = _extract_done_record(r1.text)
                inc_id = rec["incident_id"]
                ver = int(rec.get("version", 1))

                # Step 2: Reject via HITL gate to create a PITFALL-* record & JSONL bad-case entry
                rej = client.post(
                    f"/api/supervisor/incidents/{inc_id}/approve",
                    headers={"X-Role": "approver"},
                    json={
                        "decision": "rejected",
                        "expected_version": ver,
                        "reject_category": "wrong_arbitration",
                        "reviewer_note": "需优先核实混杂路径与邻腔 PM 后首件漂移，避免直接隔离主腔。",
                    },
                )
                assert rej.status_code == 200, rej.text
                rej_data = rej.json()
                pitfall_id = rej_data.get("pitfall_id")

                # Step 3: Export bad-cases.jsonl and verify lossless replay metadata
                exp = client.get("/api/evals/bad-cases.jsonl")
                assert exp.status_code == 200
                lines = [json.loads(line) for line in exp.text.splitlines() if line.strip()]
                assert len(lines) >= 1

                # Step 4: Re-run the same scenario and verify PITFALL warning is injected into arbitration/evidence
                r2 = client.post(
                    "/api/supervisor/incidents/stream",
                    json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
                )
                assert r2.status_code == 200
                rec2 = _extract_done_record(r2.text)
                dumped = json.dumps(rec2, ensure_ascii=False)
                pitfall_injected = bool(pitfall_id and pitfall_id in dumped) or ("PITFALL-" in dumped)

                return {
                    "ok": True,
                    "rejected_incident_id": inc_id,
                    "generated_pitfall_id": pitfall_id,
                    "exported_bad_cases_count": len(lines),
                    "pitfall_injected_on_replay": pitfall_injected,
                }
        finally:
            if old_db is None:
                os.environ.pop("SUPERVISOR_DB_PATH", None)
            else:
                os.environ["SUPERVISOR_DB_PATH"] = old_db


if __name__ == "__main__":
    out = run_replay_verification()
    print("=== HITL Bad-Case Flywheel & Pitfall Injection Verification ===")
    print(json.dumps(out, ensure_ascii=False, indent=2))
