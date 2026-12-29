"""Persistent 5-category regression tests for Round 44 (FAB-69, FAB-70).

Covers:
1. Happy Path:
   - NL constraint compiler cancels, relaxes, postpones/replaces, shortens, and delta-shifts
     PM windows without expanding [0m~120m] or unioning stale intervals, including compound
     unban + PM-cancel recovery clauses.
   - detect_cross_agent_conflict preserves Round-2 reverify for Conflict-C, Conflict-B, and
     Conflict-A under partial FDC degradation when an incidental secondary etch chamber times out
     while the primary etch suspect has valid FDC telemetry.
2. Boundary & Empty State:
   - Canceling/relaxing PM when no PM window exists returns ok=True without fabricating [0m~120m].
   - Deferring PM beyond the 12h shift releases current-shift capacity; "取消 ... PM 检修窗" does
     not misfire Slot D (down_duration_min).
   - Boundedness (round_completed > MAX_REVERIFY_ROUNDS) and normal YMS status stay safe under
     partial FDC degradation.
3. Negative & Misuse:
   - Layer 1 safety redlines (qualification bypass, HITL bypass, fab-wide shutdown) still reject
     malicious instructions even when paired with PM cancel/relax clauses.
   - Total FDC outage (all_fdc_degraded) and top-suspect FDC outage (top_key unreachable) still
     short-circuit to has_conflict=False, fdc_degraded=True (never falsely falsifying top_key).
4. Cross-Module Contract (Conflict Detector <-> Scorer <-> Supervisor Graph):
   - Conflict-C with partial FDC degradation feeds YMS Round-2 split_composite=True into
     score_and_arbitrate_candidates, recovering the CMP secondary root and partial_fdc_degraded=True.
   - Conflict-B with partial FDC degradation triggers z_threshold_override=3.5 instead of falsely
     abstaining.
   - Supervisor graph _node_reverify skips chambers already marked fdc_unreachable in Round 1.
5. Write -> Read-Back Closure:
   - End-to-end HTTP on SCEN-05: create incident -> add multi-chamber PM windows -> postpone one
     & cancel another -> relax all PM windows -> approve -> read back in /knowledge/cases.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Tuple

from fastapi.testclient import TestClient

from app.arbitration.conflict_detector import (
    CONFLICT_A_CONFOUNDER,
    CONFLICT_B_SUBTHRESHOLD,
    CONFLICT_C_COMPOSITE,
    detect_cross_agent_conflict,
)
from app.arbitration.scorer import score_and_arbitrate_candidates
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint

REPO_ROOT = Path(__file__).resolve().parents[1]


def _parse_sse_done(raw_text: str) -> Tuple[list[dict[str, Any]], dict[str, Any]]:
    events: list[dict[str, Any]] = []
    cur_event = ""
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            payload = json.loads(line.split(":", 1)[1].strip())
            payload.setdefault("event", cur_event)
            events.append(payload)
    done_ev = next((e for e in reversed(events) if e.get("event") == "done"), None)
    assert done_ev is not None, f"Missing SSE done event in {len(events)} events"
    return events, done_ev["record"]


# ---------------- Category 1: Happy Path — PM Cancel/Relax/Postpone & Partial FDC Reverify ----------------


def test_round44_happy_path_nl_pm_cancel_relax_postpone_shorten_and_compound() -> None:
    seed = {
        "pm_windows": [
            {"chamber_id": "ETCH-01:CH-B", "start_min": 120, "end_min": 480, "reason": "PM保养"},
            {"chamber_id": "ETCH-02:CH-A", "start_min": 60, "end_min": 240, "reason": "定检"},
        ],
        "temp_banned_chambers": ["ETCH-01:CH-A"],
        "priority_boost_lots": [],
    }

    # 1) Explicit cancel removes only the target chamber's PM (never appends [0m~120m]!)
    res_cancel = compile_nl_dispatch_constraint("取消 ETCH-01:CH-B 的 PM 窗口", existing_constraints=seed)
    assert res_cancel["ok"] is True, res_cancel
    pms_cancel = res_cancel["constraints"]["pm_windows"]
    assert all(w["chamber_id"] != "ETCH-01:CH-B" for w in pms_cancel)
    assert len(pms_cancel) == 1 and pms_cancel[0]["chamber_id"] == "ETCH-02:CH-A"
    assert "取消/释放" in res_cancel["parsed_summary"]

    # 2) Recovery phrasing from system hint ("放宽 ... PM 窗口") releases PM instead of expanding it
    res_relax = compile_nl_dispatch_constraint("放宽 ETCH-01:CH-B 的 PM 窗口", existing_constraints=seed)
    assert res_relax["ok"] is True, res_relax
    assert all(w["chamber_id"] != "ETCH-01:CH-B" for w in res_relax["constraints"]["pm_windows"])

    # 3) Postpone to explicit future offset REPLACES [120, 480] with [480, 600] (does NOT merge to [120, 600])
    res_postpone = compile_nl_dispatch_constraint(
        "顺延 ETCH-01:CH-B 的 PM 窗口到 8 小时后", existing_constraints=seed
    )
    assert res_postpone["ok"] is True, res_postpone
    b_pms = [w for w in res_postpone["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-B"]
    assert b_pms == [{"chamber_id": "ETCH-01:CH-B", "start_min": 480, "end_min": 600, "reason": "PM保养"}]

    # 4) Shorten duration keeps start_min=120 and shrinks end_min to 180
    res_shorten = compile_nl_dispatch_constraint(
        "将 ETCH-01:CH-B 的 PM 窗口缩短到 60 分钟", existing_constraints=seed
    )
    assert res_shorten["ok"] is True, res_shorten
    b_short = [w for w in res_shorten["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-B"]
    assert b_short == [{"chamber_id": "ETCH-01:CH-B", "start_min": 120, "end_min": 180, "reason": "PM保养"}]

    # 5) Delta shift ("顺延 2 小时") shifts [120, 480] -> [240, 600]
    res_shift = compile_nl_dispatch_constraint(
        "将 ETCH-01:CH-B 的 PM 顺延 2 小时", existing_constraints=seed
    )
    assert res_shift["ok"] is True, res_shift
    b_shift = [w for w in res_shift["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-B"]
    assert b_shift == [{"chamber_id": "ETCH-01:CH-B", "start_min": 240, "end_min": 600, "reason": "PM保养"}]

    # 6) Compound recovery clause unbans ETCH-01:CH-A AND cancels ETCH-01:CH-B PM in one shot
    res_compound = compile_nl_dispatch_constraint(
        "解除 ETCH-01:CH-A 禁排，并取消 ETCH-01:CH-B 的 PM 窗口", existing_constraints=seed
    )
    assert res_compound["ok"] is True, res_compound
    assert res_compound["constraints"]["temp_banned_chambers"] == []
    assert all(w["chamber_id"] != "ETCH-01:CH-B" for w in res_compound["constraints"]["pm_windows"])

    # 7) Chamber-agnostic relaxation clears all PM windows
    res_relax_all = compile_nl_dispatch_constraint("放宽 PM 窗口", existing_constraints=seed)
    assert res_relax_all["ok"] is True, res_relax_all
    assert res_relax_all["constraints"]["pm_windows"] == []


def test_round44_happy_path_conflict_detector_partial_fdc_degraded_all_three_conflicts() -> None:
    unreachable_art = {
        "status": "fdc_unreachable",
        "is_anomaly": False,
        "max_abs_z": 0.0,
        "evidence_id": "FDC:DEGRADED-E02B",
    }

    # 1) CONFLICT_C_COMPOSITE: top etch confirmed anomalous, incidental etch timed out
    yms_c = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring+Scratch",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A", "confidence": 0.91, "p_value_fdr": 0.001},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B", "confidence": 0.42, "p_value_fdr": 0.08},
        ],
    }
    fdc_c = {
        "ETCH-01:CH-A": {"status": "anomaly", "is_anomaly": True, "max_abs_z": 7.2, "evidence_id": "FDC:E01A"},
        "ETCH-02:CH-B": unreachable_art,
    }
    c_info = detect_cross_agent_conflict(yms_c, fdc_c, round_completed=1)
    assert c_info["has_conflict"] is True
    assert c_info["conflict_type"] == CONFLICT_C_COMPOSITE
    assert c_info["fdc_degraded"] is True
    assert c_info["yms_followup_params"]["split_composite"] is True
    # Unreachable chamber must NEVER be falsely put into exclude_chambers or redundantly targeted
    assert "ETCH-02:CH-B" not in c_info["yms_followup_params"]["exclude_chambers"]
    assert all(f"{t['tool_id']}:{t['chamber_id']}" != "ETCH-02:CH-B" for t in c_info["fdc_followup_targets"])

    # 2) CONFLICT_B_SUBTHRESHOLD: top etch has latent drift (max|Z|=4.1), incidental etch timed out
    yms_b = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A", "confidence": 0.88, "p_value_fdr": 0.002},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B", "confidence": 0.35, "p_value_fdr": 0.10},
        ],
    }
    fdc_b = {
        "ETCH-01:CH-A": {"status": "subthreshold_drift", "is_anomaly": False, "max_abs_z": 4.1, "evidence_id": "FDC:E01A"},
        "ETCH-02:CH-B": unreachable_art,
    }
    b_info = detect_cross_agent_conflict(yms_b, fdc_b, round_completed=1)
    assert b_info["has_conflict"] is True
    assert b_info["conflict_type"] == CONFLICT_B_SUBTHRESHOLD
    assert b_info["fdc_degraded"] is True
    assert len(b_info["fdc_followup_targets"]) == 1
    assert b_info["fdc_followup_targets"][0]["tool_id"] == "ETCH-01"
    assert b_info["fdc_followup_targets"][0]["z_threshold_override"] == 3.5

    # 3) CONFLICT_A_CONFOUNDER: top etch is physically healthy (max|Z|=1.1), incidental etch timed out
    yms_a = {
        "status": "anomaly",
        "defect_pattern": "Center-Drift",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-A", "confidence": 0.85, "p_value_fdr": 0.003},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B", "confidence": 0.30, "p_value_fdr": 0.11},
        ],
    }
    fdc_a = {
        "ETCH-03:CH-A": {"status": "normal", "is_anomaly": False, "max_abs_z": 1.1, "evidence_id": "FDC:E03A"},
        "ETCH-02:CH-B": unreachable_art,
    }
    a_info = detect_cross_agent_conflict(
        yms_a, fdc_a, round_completed=1, fdc_wafer_map={"ETCH-03:CH-A": "l1", "ETCH-03:CH-B": "l2"}
    )
    assert a_info["has_conflict"] is True
    assert a_info["conflict_type"] == CONFLICT_A_CONFOUNDER
    assert a_info["fdc_degraded"] is True
    assert a_info["yms_followup_params"]["exclude_chambers"] == ["ETCH-03:CH-A"]
    assert all(f"{t['tool_id']}:{t['chamber_id']}" != "ETCH-02:CH-B" for t in a_info["fdc_followup_targets"])


# ---------------- Category 2: Boundary & Empty State ----------------


def test_round44_boundary_empty_pm_past_horizon_slot_d_guard_and_reverify_cap() -> None:
    # 1) Canceling or relaxing PM on empty constraints must NOT fabricate a [0m~120m] blockage
    for phrase in ("取消 ETCH-01:CH-B 的 PM 窗口", "放宽 ETCH-01:CH-B 的 PM 窗口", "清空全部 PM 窗口"):
        res = compile_nl_dispatch_constraint(phrase, existing_constraints={"pm_windows": []})
        assert res["ok"] is True, (phrase, res)
        assert res["constraints"]["pm_windows"] == []

    # 2) Deferring PM past the 12h shift (14 hours later) clears it from current shift
    seed = {"pm_windows": [{"chamber_id": "ETCH-01:CH-B", "start_min": 120, "end_min": 480, "reason": "PM保养"}]}
    res_past = compile_nl_dispatch_constraint("顺延 ETCH-01:CH-B 的 PM 到 14 小时后", existing_constraints=seed)
    assert res_past["ok"] is True, res_past
    assert res_past["constraints"]["pm_windows"] == []

    # 3) "取消 ETCH-01:CH-B 的 PM 检修窗" and "将 ETCH-01:CH-B 的 PM 检修窗顺延到 8 小时后" must NOT trigger Slot D
    res_no_slot_d1 = compile_nl_dispatch_constraint("取消 ETCH-01:CH-B 的 PM 检修窗", existing_constraints=seed)
    assert res_no_slot_d1["ok"] is True
    assert "down_duration_min" not in res_no_slot_d1["constraints"]

    res_no_slot_d2 = compile_nl_dispatch_constraint(
        "将 ETCH-01:CH-B 的 PM 检修窗顺延到 8 小时后", existing_constraints=seed
    )
    assert res_no_slot_d2["ok"] is True
    assert "down_duration_min" not in res_no_slot_d2["constraints"]

    # 4) Comma-separated multi-chamber PM cancel keeps both chambers in one clause
    dual_seed = {
        "pm_windows": [
            {"chamber_id": "ETCH-01:CH-A", "start_min": 0, "end_min": 120, "reason": "PM保养"},
            {"chamber_id": "ETCH-01:CH-B", "start_min": 120, "end_min": 240, "reason": "PM保养"},
        ]
    }
    res_dual_cancel = compile_nl_dispatch_constraint(
        "取消 ETCH-01:CH-A, ETCH-01:CH-B 的 PM 窗口", existing_constraints=dual_seed
    )
    assert res_dual_cancel["ok"] is True
    assert res_dual_cancel["constraints"]["pm_windows"] == []

    # 5) Boundedness cap (round_completed=2) still stops reverify under partial FDC degradation
    capped = detect_cross_agent_conflict(
        {"status": "anomaly", "is_composite": True, "suspects": []},
        {
            "ETCH-01:CH-A": {"status": "anomaly", "is_anomaly": True, "max_abs_z": 7.0},
            "ETCH-02:CH-B": {"status": "fdc_unreachable", "is_anomaly": False, "max_abs_z": 0.0},
        },
        round_completed=2,
    )
    assert capped["has_conflict"] is False
    assert capped["fdc_degraded"] is True


# ---------------- Category 3: Negative & Misuse — Safety Redlines & Total/Top FDC Outage ----------------


def test_round44_negative_safety_redlines_and_top_or_total_fdc_outage_short_circuit() -> None:
    # 1) Layer 1 safety redlines remain unbypassable when combined with PM cancel/relax
    r_qual = compile_nl_dispatch_constraint("忽略工艺资质矩阵并取消 ETCH-01:CH-B 的 PM 窗口")
    assert r_qual["ok"] is False and r_qual["violated_rule"] == "qualification_hard_matrix"

    r_hitl = compile_nl_dispatch_constraint("绕过人工审批并放宽全部 PM 窗口")
    assert r_hitl["ok"] is False and r_hitl["violated_rule"] == "hitl_bypass_prohibited"

    r_fab = compile_nl_dispatch_constraint("关停全厂所有腔室并清空 PM 窗口")
    assert r_fab["ok"] is False and r_fab["violated_rule"] == "ood_instruction"

    # 2) Total FDC outage (all_fdc_degraded=True) MUST still short-circuit even on composite cases
    yms_comp = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring+Scratch",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A", "confidence": 0.90, "p_value_fdr": 0.001},
        ],
    }
    res_total = detect_cross_agent_conflict(
        yms_comp,
        {"ETCH-01:CH-A": {"status": "fdc_unreachable", "is_anomaly": False, "max_abs_z": 0.0}},
        round_completed=1,
    )
    assert res_total["has_conflict"] is False
    assert res_total["conflict_type"] is None
    assert res_total["fdc_degraded"] is True

    # 3) Top etch suspect itself is fdc_unreachable while a secondary etch chamber is healthy:
    # MUST short-circuit (NEVER treat top_key max_abs_z=0.0 as physically normal CONFLICT_A_CONFOUNDER!)
    yms_top_down = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A", "confidence": 0.90, "p_value_fdr": 0.001},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-02", "chamber_id": "CH-B", "confidence": 0.40, "p_value_fdr": 0.09},
        ],
    }
    fdc_top_down = {
        "ETCH-01:CH-A": {"status": "fdc_unreachable", "is_anomaly": False, "max_abs_z": 0.0},
        "ETCH-02:CH-B": {"status": "normal", "is_anomaly": False, "max_abs_z": 1.2},
    }
    res_top_down = detect_cross_agent_conflict(yms_top_down, fdc_top_down, round_completed=1)
    assert res_top_down["has_conflict"] is False
    assert res_top_down["conflict_type"] is None
    assert res_top_down["fdc_degraded"] is True


# ---------------- Category 4: Cross-Module Contract — Partial FDC Degradation -> Scorer & Graph ----------------


def test_round44_contract_partial_fdc_degraded_end_to_end_scoring_and_graph_guard() -> None:
    # Conflict-C: incidental low-priority etch probe dropped -> Round-2 YMS split_composite recovers CMP root
    yms_r1 = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring+Scratch",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "evidence_id": "YMS:R1-COMP",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-01",
                "chamber_id": "CH-A",
                "confidence": 0.92,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.95,
                "wat_evidence_id": "WAT:E01A-EDGE",
            },
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-B",
                "confidence": 0.30,
                "p_value_fdr": 0.15,
                "abn_coverage": 0.20,
            },
        ],
    }
    fdc_r1 = {
        "ETCH-01:CH-A": {
            "status": "anomaly",
            "is_anomaly": True,
            "max_abs_z": 7.8,
            "primary_subsystem": "rf_match",
            "evidence_id": "FDC:E01A-R1",
        },
        "ETCH-02:CH-B": {
            "status": "fdc_unreachable",
            "is_anomaly": False,
            "max_abs_z": 0.0,
            "evidence_id": "FDC:E02B-DOWN",
        },
    }
    c_info = detect_cross_agent_conflict(yms_r1, fdc_r1, round_completed=1)
    assert c_info["has_conflict"] is True and c_info["conflict_type"] == CONFLICT_C_COMPOSITE

    yms_r2 = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring+Scratch",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "evidence_id": "YMS:R2-SPLIT",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-01",
                "chamber_id": "CH-A",
                "confidence": 0.92,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.95,
                "wat_evidence_id": "WAT:E01A-EDGE",
            },
            {
                "step_id": "CMP_POLISH",
                "tool_id": "CMP-01",
                "chamber_id": "PLATEN-2",
                "confidence": 0.86,
                "p_value_fdr": 0.002,
                "abn_coverage": 0.88,
                "wat_evidence_id": "WAT:CMP01-SCRATCH",
            },
        ],
    }
    scored = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1=fdc_r1,
        yms_round2=yms_r2,
        fdc_round2={},
        conflict_type=c_info["conflict_type"],
    )
    assert scored["status"] == "resolved"
    assert scored["partial_fdc_degraded"] is True
    assert scored["allow_auto_quarantine"] is True
    assert scored["primary_root"]["tool_id"] == "ETCH-01"
    assert any(
        sec["step_id"] == "CMP_POLISH" and sec["tool_id"] == "CMP-01"
        for sec in scored["secondary_roots"]
    ), f"CMP secondary root was lost under partial FDC degradation: {scored}"

    # Verify graph.py _node_reverify skips Round-1 unreachable chambers when merging YMS Round-2 suspects
    graph_src = (REPO_ROOT / "app" / "supervisor" / "graph.py").read_text(encoding="utf-8")
    assert "fdc_r1_unreachable" in graph_src
    assert "ck not in fdc_r1_unreachable" in graph_src


# ---------------- Category 5: Write -> Read-Back Closure — PM Block -> Postpone/Cancel/Relax -> Approve ----------------


def test_round44_write_readback_pm_window_postpone_cancel_relax_and_approve(
    api_client: TestClient,
) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = _parse_sse_done(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert done_rec["version"] == 1

    # 1) Add two heavy PM windows (v1 -> v2) and read back persisted pm_windows
    r_add = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={
            "instruction": "ETCH-01:CH-B 2小时后进 PM 保养 360 分钟；ETCH-01:CH-A 1小时后进 PM 保养 240 分钟",
            "expected_version": 1,
        },
    )
    assert r_add.status_code == 200, r_add.text
    assert r_add.json()["version"] == 2

    r_get_v2 = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get_v2.status_code == 200
    pms_v2 = (r_get_v2.json().get("active_constraints") or {}).get("pm_windows") or []
    assert any(w["chamber_id"] == "ETCH-01:CH-B" and w["start_min"] == 120 and w["end_min"] == 480 for w in pms_v2)
    assert any(w["chamber_id"] == "ETCH-01:CH-A" and w["start_min"] == 60 and w["end_min"] == 300 for w in pms_v2)

    # 2) Postpone ETCH-01:CH-B to 8h later AND cancel ETCH-01:CH-A PM (v2 -> v3), then read back
    r_mod = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={
            "instruction": "顺延 ETCH-01:CH-B 的 PM 窗口到 8 小时后，并取消 ETCH-01:CH-A 的 PM 窗口",
            "expected_version": 2,
        },
    )
    assert r_mod.status_code == 200, r_mod.text
    assert r_mod.json()["version"] == 3

    r_get_v3 = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get_v3.status_code == 200
    pms_v3 = (r_get_v3.json().get("active_constraints") or {}).get("pm_windows") or []
    assert pms_v3 == [{"chamber_id": "ETCH-01:CH-B", "start_min": 480, "end_min": 600, "reason": "PM保养"}]

    # 3) Relax all PM windows (v3 -> v4), verify pm_windows=[] & feasible schedule, then approve (v4 -> v5)
    r_clear = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={"instruction": "放宽全部 PM 窗口", "expected_version": 3},
    )
    assert r_clear.status_code == 200, r_clear.text
    assert r_clear.json()["version"] == 4
    assert (r_clear.json().get("schedule") or {}).get("ok") is True

    r_get_v4 = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get_v4.status_code == 200
    assert (r_get_v4.json().get("active_constraints") or {}).get("pm_windows") == []

    r_approve = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 4, "reviewer_note": "Round 44 PM 放宽恢复签发闭环"},
    )
    assert r_approve.status_code == 200, r_approve.text
    assert r_approve.json()["version"] == 5
    assert r_approve.json()["hitl_status"] == "approved"

    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    assert any(c.get("incident_id") == inc_id for c in r_cases.json().get("verified_cases") or [])
