"""Regression tests for Round 3: concurrent live mesh probing, verifier prompt/citation hardening, and frontend enum coverage."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import httpx
import pytest

from app.a2a.client import LiveHttpTransport
from app.arbitration.verifier import (
    _build_compact_llm_prompt_json,
    _normalize_llm_content,
    verify_and_finalize_arbitration,
)
from app.config import get_settings
from tests.conftest import parse_sse_stream


def test_mesh_live_probe_concurrent_online_and_partial_outage(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy path + boundary partial outage: live mesh probe attaches agent_card when 200 and reports probe_error on 503."""
    import app.main as main_mod

    def _both_online_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/agent.json":
            if request.url.port == 8001:
                return httpx.Response(200, json={"agent_id": "fdc-agent", "name": "Live FDC", "capabilities": ["sensor_zscore_72d"]})
            if request.url.port == 8002:
                return httpx.Response(200, json={"agent_id": "yms-agent", "name": "Live YMS", "capabilities": ["wafer_onnx_vlm"]})
        return httpx.Response(404)

    online_client = httpx.AsyncClient(transport=httpx.MockTransport(_both_online_handler))
    monkeypatch.setattr(
        main_mod,
        "resolve_transport",
        lambda transport_mode=None, custom_fixtures=None, settings=None: LiveHttpTransport(
            settings=settings or get_settings(),
            http_client=online_client,
        ),
    )

    resp = api_client.get("/api/supervisor/mesh?transport_mode=live&probe=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["transport_mode"] == "live"
    by_id = {ag["agent_id"]: ag for ag in body["agents"]}

    assert by_id["fdc-agent"]["status"] == "online"
    assert by_id["fdc-agent"]["online"] is True
    assert by_id["fdc-agent"]["agent_card"]["name"] == "Live FDC"

    assert by_id["yms-agent"]["status"] == "online"
    assert by_id["yms-agent"]["online"] is True
    assert by_id["yms-agent"]["agent_card"]["name"] == "Live YMS"

    assert by_id["dispatch-agent"]["status"] == "online_inprocess"

    # Partial outage: FDC online (200), YMS down (503) -> graceful mixed status without 500
    def _partial_outage_handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 8001:
            return httpx.Response(200, json={"agent_id": "fdc-agent", "name": "Live FDC"})
        return httpx.Response(503, json={"detail": "yms overloaded"})

    partial_client = httpx.AsyncClient(transport=httpx.MockTransport(_partial_outage_handler))
    monkeypatch.setattr(
        main_mod,
        "resolve_transport",
        lambda transport_mode=None, custom_fixtures=None, settings=None: LiveHttpTransport(
            settings=settings or get_settings(),
            http_client=partial_client,
        ),
    )

    resp_partial = api_client.get("/api/supervisor/mesh?transport_mode=live&probe=true")
    assert resp_partial.status_code == 200
    partial_by_id = {ag["agent_id"]: ag for ag in resp_partial.json()["agents"]}
    assert partial_by_id["fdc-agent"]["status"] == "online"
    assert partial_by_id["fdc-agent"]["online"] is True
    assert partial_by_id["yms-agent"]["status"] == "unreachable"
    assert partial_by_id["yms-agent"]["online"] is False
    assert partial_by_id["yms-agent"]["probe_error"] == "HTTP 503"


def test_mesh_snapshot_mode_stays_offline_ready_snapshot(api_client: TestClient) -> None:
    """Boundary: snapshot mode mesh returns ready_snapshot without touching external ports."""
    resp = api_client.get("/api/supervisor/mesh?transport_mode=snapshot")
    assert resp.status_code == 200
    body = resp.json()
    assert body["transport_mode"] == "snapshot"
    by_id = {ag["agent_id"]: ag for ag in body["agents"]}
    assert by_id["fdc-agent"]["status"] == "ready_snapshot"
    assert by_id["fdc-agent"]["online"] is False
    assert by_id["yms-agent"]["status"] == "ready_snapshot"
    assert by_id["yms-agent"]["online"] is False
    assert by_id["dispatch-agent"]["status"] == "online_inprocess"


def test_verifier_multimodal_content_and_structured_prompt_never_truncates_allowed_ids() -> None:
    """Boundary & prompt-safety: multimodal list content flattens cleanly and oversized payload stays valid JSON with all allowed_evidence_ids."""
    assert _normalize_llm_content(
        [
            {"type": "text", "text": '{"executive_summary": "ok", '},
            {"type": "text", "text": '"cited_evidence_ids": ["YMS:STAT-01"]}'},
        ]
    ) == '{"executive_summary": "ok", "cited_evidence_ids": ["YMS:STAT-01"]}'
    assert _normalize_llm_content({"text": "plain"}) == "plain"
    assert _normalize_llm_content(None) == ""

    huge_decision: Dict[str, Any] = {
        "status": "resolved",
        "joint_confidence": 0.92,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "joint_confidence": 0.92,
            "primary_subsystem": "rf_power",
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
            "extra_noise": "X" * 5000,
        },
        "secondary_roots": [
            {
                "step_id": "CMP_PLANAR",
                "tool_id": "CMP-01",
                "chamber_id": "PLATEN-1",
                "joint_confidence": 0.78,
                "primary_subsystem": "non_etch_process",
                "evidence_ids": ["YMS:STAT-02"],
                "extra_noise": "Y" * 3000,
            }
        ],
        "falsified_suspects": [
            {
                "tool_id": f"ETCH-0{i}",
                "chamber_id": "CH-A",
                "fdc_max_abs_z": 1.2,
                "reason": "Z" * 1500,
            }
            for i in range(1, 5)
        ],
    }
    allowed_ids = ["YMS:STAT-01", "FDC:SENS-01", "OCAP:SOP-01", "MCP:HOLD-01"]
    pitfalls = [{"pitfall_id": "PITFALL-99", "reviewer_note": "切勿忽略 CMP 次生划伤"}]

    prompt_str = _build_compact_llm_prompt_json(
        lot_id="LOT-202612-99",
        defect_pattern="Edge-Ring+Scratch",
        conflict_type="CONFLICT_C_COMPOSITE",
        decision=huge_decision,
        allowed_ids=allowed_ids,
        pitfall_warnings=pitfalls,
        max_chars=1200,
    )
    parsed = json.loads(prompt_str)
    assert parsed["allowed_evidence_ids"] == allowed_ids
    assert parsed["pitfall_warnings"][0]["pitfall_id"] == "PITFALL-99"
    assert "extra_noise" not in (parsed["primary_root"] or {})


def test_verifier_rejects_non_list_cited_ids_and_deduplicates_on_reflection() -> None:
    """Negative path: string cited_evidence_ids is rejected (not split into chars), then recovered cleanly on reflection with deduplication."""
    scored = {
        "status": "resolved",
        "joint_confidence": 0.91,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
        },
        "secondary_roots": [],
        "falsified_suspects": [],
        "score_breakdown": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "falsified": False,
            }
        ],
    }
    evidence_registry = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "rf"},
    }
    calls: List[List[Dict[str, str]]] = []

    async def _fake_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        calls.append(list(messages))
        if len(calls) == 1:
            # Malformed: cited_evidence_ids is a string instead of a list!
            return (
                json.dumps(
                    {
                        "executive_summary": "锁定 ETCH-03/CH-B（YMS:STAT-01）。",
                        "cited_evidence_ids": "YMS:STAT-01",
                    },
                    ensure_ascii=False,
                ),
                {"prompt_tokens": 50, "completion_tokens": 20},
            )
        # Reflection attempt returns valid list with duplicates
        return (
            json.dumps(
                {
                    "executive_summary": "二轮校验锁定 ETCH-03/CH-B（YMS:STAT-01, FDC:SENS-01）。",
                    "cited_evidence_ids": ["YMS:STAT-01", "FDC:SENS-01", "YMS:STAT-01"],
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 60, "completion_tokens": 25},
        )

    final_dec, usage = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-TEST",
            defect_pattern="Edge-Ring",
            conflict_type=None,
            scored_decision=scored,
            ocap_sops=[],
            evidence_registry=evidence_registry,
            llm_callable=_fake_llm,
        )
    )

    assert len(calls) == 2
    assert usage["reflections"] == 1
    assert usage["fallback_used"] is False
    assert final_dec["cited_evidence_ids"] == ["YMS:STAT-01", "FDC:SENS-01"]
    assert "必须" in calls[1][-1]["content"]


def test_write_readback_and_frontend_enum_label_coverage(api_client: TestClient) -> None:
    """Write -> Read-Back + Frontend contract: SCEN-15 consultation updates observability & frontend maps cover emitted enums."""
    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-15", "transport_mode": "snapshot"},
    )
    assert resp.status_code == 200
    _, rec = parse_sse_stream(resp.text)
    inc_id = rec["incident_id"]

    # Read back persisted incident & observability
    fetched = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert fetched.status_code == 200
    assert fetched.json()["conflict_type"] == "CONFLICT_B_SUBTHRESHOLD"

    obs = api_client.get("/api/observability")
    assert obs.status_code == 200
    obs_body = obs.json()
    assert obs_body["conflict_stats"].get("CONFLICT_B_SUBTHRESHOLD", 0) >= 1

    # Verify frontend label dictionaries cover all backend-emitted enum tokens
    repo_root = Path(__file__).resolve().parents[1]
    swimlane_src = (repo_root / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    labels_src = (repo_root / "frontend" / "src" / "utils" / "labels.js").read_text(encoding="utf-8")
    protocol_src = (repo_root / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")

    assert "../utils/labels.js" in swimlane_src
    combined_swimlane = swimlane_src + "\n" + labels_src
    for token in ("onnx_plus_vlm", "esc_cooling", "non_etch_process", "containment_and_qual"):
        assert token in combined_swimlane, f"Missing enum label for {token} in ArbitrationSwimlane.jsx / labels.js"
    for token in ("awaiting_hitl", "fast_pass_normal", "CONFLICT_A_CONFOUNDER", "CONFLICT_B_SUBTHRESHOLD", "CONFLICT_C_COMPOSITE", "online_inprocess"):
        assert token in protocol_src, f"Missing enum label for {token} in ProtocolAndEvalView.jsx"
