from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from fastapi.testclient import TestClient
import httpx
import pytest

from app.a2a.client import LiveHttpTransport, SnapshotReplayTransport
from app.a2a.protocol import A2ATaskRequest, format_sse_data
from app.config import get_process_rss_mb
from tests.conftest import parse_sse_stream


def test_process_rss_within_65mb_hard_budget(
    api_client: TestClient,
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    # Exercise full LangGraph + SQLite + endpoints before measuring resident memory
    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "UNIT-CONFB", "custom_fixtures": custom_unit_fixtures},
    )
    assert resp.status_code == 200
    rss_mb = get_process_rss_mb()
    assert rss_mb > 5.0, f"Expected real OS resident memory > 5 MB, got {rss_mb}"
    assert rss_mb <= 65.0, f"Resident memory {rss_mb} MB exceeded hard 65.0 MB budget!"


def test_live_http_transport_degrades_cleanly_on_fdc_503_and_timeout(
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    yms_art = custom_unit_fixtures["UNIT-ALIGNED"]["yms_round1"]

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if ":8002" in url_str and url_str.endswith("/a2a/tasks/stream"):
            sse = format_sse_data(
                {
                    "event": "completed",
                    "task_id": "t1",
                    "session_id": "s1",
                    "agent_id": "yms-agent",
                    "round": 1,
                    "artifact": yms_art,
                }
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        # Simulate FDC (:8001) downstream 503 outage
        return httpx.Response(503, json={"detail": "FDC service unavailable"})

    async def _exercise() -> Dict[str, Any]:
        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_handler))
        try:
            live_tx = LiveHttpTransport(
                http_client=mock_client,
                snapshot_catalog=SnapshotReplayTransport(fixtures=custom_unit_fixtures),
            )
            req_fdc = A2ATaskRequest(
                task_id="t-fdc",
                session_id="s-chaos",
                round=1,
                goal="Probe FDC during outage",
                parameters={"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
            )
            _, fdc_art = await live_tx.run_fdc_task(req_fdc, scenario_id="UNIT-ALIGNED")
            return fdc_art
        finally:
            await mock_client.aclose()

    degraded_art = asyncio.run(_exercise())
    assert degraded_art["status"] == "fdc_unreachable"
    assert degraded_art["is_anomaly"] is False


def test_e2e_live_fdc_outage_degrades_to_preventive_hold_without_chamber_quarantine(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Point live FDC to an unused closed local port to simulate real connection refusal
    monkeypatch.setenv("FDC_BASE_URL", "http://127.0.0.1:19999")

    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "live"},
    )
    assert resp.status_code == 200
    events, rec = parse_sse_stream(resp.text)
    assert any(e.get("event") == "done" for e in events)

    # Must degrade safely: NEVER auto-quarantine any etch chamber when FDC physical telemetry is down!
    assert rec["status"] == "escalated_human_council"
    assert rec["arbitration"]["status"] == "escalated_human_council"
    assert rec["arbitration"]["primary_root"] is None
    assert rec["quarantined_chamber"] is None
    assert rec["schedule"]["quarantined_chamber"] is None
    assert rec["blast_radius"].get("preventive_hold_only") is True

    # Confirm RSS still <= 65.0 MB after chaos fallback run
    assert get_process_rss_mb() <= 65.0
