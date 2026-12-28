"""Persistent regression tests for FAB-21 (source-level enum sanitization in arbitration/conflict summaries, incident URL deep-link sync & copy share link) and SimInjectorModal -> FDC context handoff fix."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient

from app.arbitration.conflict_detector import (
    CONFLICT_A_CONFOUNDER,
    CONFLICT_B_SUBTHRESHOLD,
    CONFLICT_C_COMPOSITE,
    detect_cross_agent_conflict,
)
from app.arbitration.verifier import (
    build_deterministic_executive_summary,
    sanitize_user_facing_summary,
    verify_and_finalize_arbitration,
)
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]

RAW_INTERNAL_ENUMS = (
    "CONFLICT_A_CONFOUNDER",
    "CONFLICT_B_SUBTHRESHOLD",
    "CONFLICT_C_COMPOSITE",
    "NONE_OR_ALIGNED",
    "awaiting_hitl",
    "fast_pass_normal",
    "escalated_human_council",
    "subthreshold_drift",
    "fdc_unreachable",
    "yms_unreachable",
)


# ---------------- Category 1: Happy Path — Source-Level Enum Sanitization (Deterministic & LLM) ----------------


def test_verifier_sanitizes_internal_enums_in_llm_and_deterministic_summaries() -> None:
    """Both LLM-generated and deterministic summaries must scrub internal enum codes at source while preserving citations & PITFALL IDs."""
    scored = {
        "status": "resolved",
        "joint_confidence": 0.94,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
        },
        "secondary_roots": [],
        "falsified_suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "fdc_max_abs_z": 1.12,
                "evidence_ids": ["FDC:SENS-02"],
            }
        ],
        "score_breakdown": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-A", "falsified": True},
        ],
    }
    ev_reg = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "rf"},
        "FDC:SENS-02": {"evidence_id": "FDC:SENS-02", "source": "fdc-agent", "summary": "healthy"},
        "OCAP:SOP-24": {"evidence_id": "OCAP:SOP-24", "source": "ocap-rag", "summary": "confounder sop"},
    }
    pitfalls = [{"pitfall_id": "PITFALL-2026-01", "reviewer_note": "复核邻腔 PM 履历"}]

    async def _enum_leaking_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        assert "严禁直接输出" in messages[0]["content"]
        payload = {
            "executive_summary": (
                "本次命中（CONFLICT_A_CONFOUNDER）冲突，依据 YMS:STAT-01 与 FDC:SENS-01 锁定 ETCH-03:CH-B，"
                "当前流转至 awaiting_hitl，请注意 PITFALL-2026-01。"
            ),
            "cited_evidence_ids": ["YMS:STAT-01", "FDC:SENS-01", "OCAP:SOP-24"],
        }
        return json.dumps(payload, ensure_ascii=False), {"prompt_tokens": 120, "completion_tokens": 60}

    final_dec, tok = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-202612-10",
            defect_pattern="Edge-Ring",
            conflict_type=CONFLICT_A_CONFOUNDER,
            scored_decision=scored,
            ocap_sops=[{"evidence_id": "OCAP:SOP-24", "title": "混杂排除规程"}],
            evidence_registry=ev_reg,
            pitfall_warnings=pitfalls,
            llm_callable=_enum_leaking_llm,
        )
    )
    assert tok["fallback_used"] is False
    summary = final_dec["executive_summary"]
    for raw_enum in RAW_INTERNAL_ENUMS:
        assert raw_enum not in summary, f"Leaked raw enum '{raw_enum}' in LLM summary: {summary}"
    assert "路由混杂假阳性" in summary
    assert "待人工签批" in summary
    assert "YMS:STAT-01" in summary and "FDC:SENS-01" in summary
    assert "PITFALL-2026-01" in summary

    # Deterministic path across all conflict modes
    for c_type in (CONFLICT_A_CONFOUNDER, CONFLICT_B_SUBTHRESHOLD, CONFLICT_C_COMPOSITE, None):
        det = build_deterministic_executive_summary(
            lot_id="LOT-202612-10",
            defect_pattern="Edge-Ring",
            conflict_type=c_type,
            decision=scored,
            cited_ids=["YMS:STAT-01", "FDC:SENS-01"],
            pitfall_warnings=pitfalls,
        )
        for raw_enum in RAW_INTERNAL_ENUMS:
            assert raw_enum not in det


def test_conflict_detector_keeps_structured_enum_but_clean_chinese_summary(
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    """Conflict detector must keep structured conflict_type intact while emitting zero raw CONFLICT_* tokens in summary."""
    for scen_key, expected_type in (
        ("UNIT-CONFA-CMP", CONFLICT_A_CONFOUNDER),
        ("UNIT-CONFB", CONFLICT_B_SUBTHRESHOLD),
        ("UNIT-CONFC", CONFLICT_C_COMPOSITE),
    ):
        fx = custom_unit_fixtures[scen_key]
        info = detect_cross_agent_conflict(
            yms_artifact=fx["yms_round1"],
            fdc_artifacts=fx["fdc_round1"],
            round_completed=1,
            fdc_wafer_map=fx["fdc_wafer_map"],
        )
        assert info["has_conflict"] is True
        assert info["conflict_type"] == expected_type
        for raw_enum in RAW_INTERNAL_ENUMS:
            assert raw_enum not in info["summary"], f"Raw enum leaked in conflict summary: {info['summary']}"


# ---------------- Category 2: Boundary & Empty State ----------------


def test_sanitize_user_facing_summary_boundaries_and_evidence_preservation() -> None:
    """Empty inputs return empty string, parentheses never double up, and evidence/chamber tokens stay intact."""
    assert sanitize_user_facing_summary("") == ""
    assert sanitize_user_facing_summary(None) == ""

    raw = (
        "触发（CONFLICT_C_COMPOSITE）与 (CONFLICT_B_SUBTHRESHOLD) 后由 subthreshold_drift 升级，"
        "保留 YMS:STAT-99 / FDC:SENS-08 / OCAP:SOP-26 / MCP:DISP-01 / PITFALL-09 / ETCH-03:CH-B，"
        "状态 NONE_OR_ALIGNED -> fast_pass_normal / escalated_human_council / fdc_unreachable / yms_unreachable"
    )
    cleaned = sanitize_user_facing_summary(raw)
    for raw_enum in RAW_INTERNAL_ENUMS:
        assert raw_enum not in cleaned
    assert "（（" not in cleaned and "））" not in cleaned
    for preserved in ("YMS:STAT-99", "FDC:SENS-08", "OCAP:SOP-26", "MCP:DISP-01", "PITFALL-09", "ETCH-03:CH-B"):
        assert preserved in cleaned


# ---------------- Category 3: Negative Paths — Hallucinated Citation Fallback & 404 Deep-Link ----------------


def test_llm_hallucinated_citation_with_enum_falls_back_cleanly_and_invalid_deeplink_404(
    api_client: TestClient,
) -> None:
    """Hallucinated citations are still rejected even after enum sanitization, and invalid incident deep-links return 404."""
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
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False}
        ],
    }
    ev_reg = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "rf"},
    }

    async def _hallucinating_llm(_messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        return (
            json.dumps(
                {
                    "executive_summary": "CONFLICT_B_SUBTHRESHOLD 发现幽灵证据 FDC:FAKE-999",
                    "cited_evidence_ids": ["FDC:FAKE-999"],
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 50, "completion_tokens": 30},
        )

    final_dec, tok = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-202612-15",
            defect_pattern="Center",
            conflict_type=CONFLICT_B_SUBTHRESHOLD,
            scored_decision=scored,
            ocap_sops=[],
            evidence_registry=ev_reg,
            llm_callable=_hallucinating_llm,
        )
    )
    assert tok["fallback_used"] is True
    assert tok["reflections"] == 1
    assert "FDC:FAKE-999" not in final_dec["executive_summary"]
    assert "CONFLICT_B_SUBTHRESHOLD" not in final_dec["executive_summary"]

    r_missing = api_client.get("/api/supervisor/incidents/INC-NONEXISTENT-999")
    assert r_missing.status_code == 404
    assert r_missing.json()["detail"]["code"] == "incident_not_found"


# ---------------- Category 4: Frontend Deep-Link Sync, Copy Share Button & Sim -> FDC Handoff Contract ----------------


def test_frontend_incident_deeplink_sync_copy_button_and_sim_fdc_handoff_contract() -> None:
    """Verify App.jsx syncs ?incident_id= URL, handles 404 deep-links, fixes Sim->FDC waferId handoff, and ArbitrationSwimlane supports link copy."""
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    swim_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")

    # 1. URL deep-link sync helper & invocation on history load, consultation done, and explicit ?incident_id= load
    assert "function syncIncidentIdInUrl(nextIncidentId)" in app_src
    assert 'url.searchParams.set("incident_id", cleaned)' in app_src
    assert app_src.count("syncIncidentIdInUrl(") >= 4
    assert "未找到链接指定的历史工单" in app_src
    assert "incidentId={incidentId}" in app_src

    # 2. SimInjectorModal -> FDC handoff passes fdcWaferId & lotId cleanly
    assert "({ fdcWaferId, waferId, chamber, lotId } = {})" in app_src
    assert "handleJumpToFdc({ fdcWaferId: waferId, chamber, lotId })" in app_src

    # 3. One-click copy incident share link with clipboard + fallback
    assert "handleCopyIncidentLink" in swim_src
    assert "复制工单链接" in swim_src
    assert "已复制链接" in swim_src
    assert 'shareUrl.searchParams.set("incident_id", incidentId)' in swim_src
    assert 'document.execCommand("copy")' in swim_src


# ---------------- Category 5: Write -> Read-Back Persistence Closure ----------------


def test_write_conflict_incidents_then_readback_has_zero_raw_internal_enums(api_client: TestClient) -> None:
    """Write -> Read-Back: streaming SCEN-10 and SCEN-19 persists sanitized summaries with zero raw enum leakage on GET read-back."""
    for scen_id in ("SCEN-10", "SCEN-19"):
        r_stream = api_client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": scen_id, "transport_mode": "snapshot"},
        )
        assert r_stream.status_code == 200
        _, done_rec = parse_sse_stream(r_stream.text)
        inc_id = done_rec["incident_id"]

        r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
        assert r_get.status_code == 200
        persisted = r_get.json()
        exec_summary = str((persisted.get("arbitration") or {}).get("executive_summary") or "")
        assert exec_summary
        for raw_enum in RAW_INTERNAL_ENUMS:
            assert raw_enum not in exec_summary, f"{scen_id} read-back executive_summary leaked '{raw_enum}': {exec_summary}"

        conflict_events = [
            ev for ev in (persisted.get("swimlane_events") or []) if ev.get("event") == "conflict_detected"
        ]
        assert conflict_events, f"Expected conflict_detected event for {scen_id}"
        for cev in conflict_events:
            csum = str(cev.get("summary") or "")
            for raw_enum in RAW_INTERNAL_ENUMS:
                assert raw_enum not in csum, f"{scen_id} read-back conflict summary leaked '{raw_enum}': {csum}"
