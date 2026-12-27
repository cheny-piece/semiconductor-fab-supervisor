from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from app.arbitration.conflict_detector import (
    CONFLICT_A_CONFOUNDER,
    CONFLICT_B_SUBTHRESHOLD,
    CONFLICT_C_COMPOSITE,
    detect_cross_agent_conflict,
)
from app.arbitration.scorer import PENALTY_FDC_CONTRADICT, score_and_arbitrate_candidates
from app.arbitration.verifier import build_evidence_registry, verify_and_finalize_arbitration
from app.config import get_settings
from app.db.sqlite_store import SQLiteSupervisorStore


def test_detect_three_conflicts_and_bounded_round_limit(
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    # Conflict A: Confounder (is_anomaly=False, max_abs_z < 3.2)
    sc_a = custom_unit_fixtures["UNIT-CONFA-CMP"]
    ca = detect_cross_agent_conflict(sc_a["yms_round1"], sc_a["fdc_round1"], round_completed=1)
    assert ca["has_conflict"] is True
    assert ca["conflict_type"] == CONFLICT_A_CONFOUNDER
    assert "ETCH-02:CH-A" in ca["yms_followup_params"]["exclude_chambers"]

    # Boundedness Iron Law: round_completed=2 must NEVER trigger another conflict reverify
    ca_round2 = detect_cross_agent_conflict(sc_a["yms_round1"], sc_a["fdc_round1"], round_completed=2)
    assert ca_round2["has_conflict"] is False

    # Conflict B: Subthreshold drift (is_anomaly=False at Z=5.5, max_abs_z >= 3.2)
    sc_b = custom_unit_fixtures["UNIT-CONFB"]
    cb = detect_cross_agent_conflict(sc_b["yms_round1"], sc_b["fdc_round1"], round_completed=1)
    assert cb["has_conflict"] is True
    assert cb["conflict_type"] == CONFLICT_B_SUBTHRESHOLD
    assert cb["fdc_followup_targets"][0]["z_threshold_override"] == 3.5

    # Conflict C: Composite defect (is_composite=True)
    sc_c = custom_unit_fixtures["UNIT-CONFC"]
    cc = detect_cross_agent_conflict(sc_c["yms_round1"], sc_c["fdc_round1"], round_completed=1)
    assert cc["has_conflict"] is True
    assert cc["conflict_type"] == CONFLICT_C_COMPOSITE


def test_physics_weighted_scoring_falsifies_healthy_etch_and_abstains_on_weak(
    custom_unit_fixtures: Dict[str, Dict[str, Any]],
) -> None:
    # 1. Conflict-A: ETCH-02:CH-A must get P_contradict=0.35 and enter falsified_suspects; CMP-01:PLATEN-2 wins
    sc_a = custom_unit_fixtures["UNIT-CONFA-CMP"]
    scored_a = score_and_arbitrate_candidates(
        yms_round1=sc_a["yms_round1"],
        fdc_round1=sc_a["fdc_round1"],
        yms_round2=sc_a["yms_round2"],
        fdc_round2=sc_a["fdc_round2"],
        conflict_type=CONFLICT_A_CONFOUNDER,
    )
    assert scored_a["status"] == "resolved"
    assert scored_a["primary_root"]["tool_id"] == "CMP-01"
    assert scored_a["primary_root"]["step_id"] == "CMP_PLANAR"
    assert len(scored_a["falsified_suspects"]) == 1
    falsified = scored_a["falsified_suspects"][0]
    assert falsified["tool_id"] == "ETCH-02"
    assert falsified["chamber_id"] == "CH-A"
    assert falsified["penalty_applied"] == PENALTY_FDC_CONTRADICT

    # 2. Conflict-B: Subthreshold drift confirmed at Z=3.5 resolves >= 0.65
    sc_b = custom_unit_fixtures["UNIT-CONFB"]
    scored_b = score_and_arbitrate_candidates(
        yms_round1=sc_b["yms_round1"],
        fdc_round1=sc_b["fdc_round1"],
        yms_round2=None,
        fdc_round2=sc_b["fdc_round2"],
        conflict_type=CONFLICT_B_SUBTHRESHOLD,
    )
    assert scored_b["status"] == "resolved"
    assert scored_b["joint_confidence"] >= 0.65
    assert scored_b["primary_root"]["tool_id"] == "ETCH-01"
    assert scored_b["primary_root"]["chamber_id"] == "CH-B"

    # 3. Conflict-C: Composite locks both primary and secondary roots
    sc_c = custom_unit_fixtures["UNIT-CONFC"]
    scored_c = score_and_arbitrate_candidates(
        yms_round1=sc_c["yms_round1"],
        fdc_round1=sc_c["fdc_round1"],
        yms_round2=sc_c["yms_round2"],
        fdc_round2=sc_c["fdc_round2"],
        conflict_type=CONFLICT_C_COMPOSITE,
    )
    assert scored_c["status"] == "resolved"
    assert len(scored_c["secondary_roots"]) >= 1

    # 4. Weak evidence (< 0.65) -> escalated_human_council with primary_root=None
    sc_u = custom_unit_fixtures["UNIT-ABSTAIN"]
    scored_u = score_and_arbitrate_candidates(
        yms_round1=sc_u["yms_round1"],
        fdc_round1=sc_u["fdc_round1"],
        yms_round2=sc_u["yms_round2"],
        fdc_round2=sc_u["fdc_round2"],
    )
    assert scored_u["status"] == "escalated_human_council"
    assert scored_u["joint_confidence"] < 0.65
    assert scored_u["primary_root"] is None


def test_verifier_one_round_reflection_and_quota_circuit_breaker(tmp_path: Path) -> None:
    store = SQLiteSupervisorStore(tmp_path / "verifier_test.db")
    cfg = get_settings()

    scored = {
        "status": "resolved",
        "joint_confidence": 0.91,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "evidence_ids": ["YMS:STAT-U2", "FDC:SENS-U2"],
        },
        "secondary_roots": [],
        "falsified_suspects": [],
        "score_breakdown": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False}
        ],
    }
    ev_reg = build_evidence_registry(
        [{"evidence_items": [{"evidence_id": "YMS:STAT-U2", "summary": "Fisher q=0.0009"}]}],
        [{"evidence_items": [{"evidence_id": "FDC:SENS-U2", "summary": "RF Z=8.1"}]}],
        ocap_sops=[{"evidence_id": "OCAP:SOP-01", "title": "RF Drift OCAP"}],
    )

    # Case 1: LLM hallucinates FDC:FAKE-999 on attempt 1, then self-repairs on attempt 2 (1 reflection)
    call_counter = {"n": 0}

    async def _flaky_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        call_counter["n"] += 1
        if call_counter["n"] == 1:
            return (
                json.dumps(
                    {
                        "executive_summary": "锁定 ETCH-03/CH-B（证据 FDC:FAKE-999）。",
                        "cited_evidence_ids": ["FDC:FAKE-999"],
                    },
                    ensure_ascii=False,
                ),
                {"prompt_tokens": 120, "completion_tokens": 40},
            )
        return (
            json.dumps(
                {
                    "executive_summary": "经二轮自修复确认锁定 ETCH-03/CH-B（证据 YMS:STAT-U2, FDC:SENS-U2）。",
                    "cited_evidence_ids": ["YMS:STAT-U2", "FDC:SENS-U2", "OCAP:SOP-01"],
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 150, "completion_tokens": 45},
        )

    dec1, usage1 = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-UNIT-02",
            defect_pattern="Edge-Ring",
            conflict_type=None,
            scored_decision=scored,
            ocap_sops=[{"evidence_id": "OCAP:SOP-01", "title": "RF Drift OCAP"}],
            evidence_registry=ev_reg,
            sqlite_store=store,
            settings=cfg,
            llm_callable=_flaky_llm,
        )
    )
    assert usage1["llm_calls"] == 2
    assert usage1["reflections"] == 1
    assert usage1["fallback_used"] is False
    assert all(cid in ev_reg for cid in dec1["cited_evidence_ids"])

    # Case 2: Persistent hallucination -> bounded at max 2 calls (1 reflection) -> safe deterministic fallback
    async def _always_hallucinating_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        return (
            json.dumps(
                {
                    "executive_summary": "幻觉引用 YMS:GHOST-777",
                    "cited_evidence_ids": ["YMS:GHOST-777"],
                }
            ),
            {"prompt_tokens": 80, "completion_tokens": 20},
        )

    dec2, usage2 = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-UNIT-02",
            defect_pattern="Edge-Ring",
            conflict_type=None,
            scored_decision=scored,
            ocap_sops=[{"evidence_id": "OCAP:SOP-01", "title": "RF Drift OCAP"}],
            evidence_registry=ev_reg,
            sqlite_store=store,
            settings=cfg,
            llm_callable=_always_hallucinating_llm,
        )
    )
    assert usage2["llm_calls"] == 2
    assert usage2["reflections"] == 1
    assert usage2["fallback_used"] is True
    assert "YMS:GHOST-777" not in dec2["cited_evidence_ids"]
    assert "YMS:GHOST-777" not in dec2["executive_summary"]
    assert len(dec2["cited_evidence_ids"]) >= 2

    # Case 3: Daily quota circuit breaker (limit=0 -> 0 LLM calls, seamless deterministic fallback)
    assert store.try_consume_llm_quota(daily_limit=0) is False
    q_stat = store.get_quota_status(daily_limit=0)
    assert q_stat["circuit_open"] is True
    assert q_stat["blocked_calls"] >= 1
