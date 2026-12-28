"""Persistent 5-category regression tests for FAB-31:
- NL constraint compiler overnight/multi-window/overlapping PM merge & multi-chamber ban/unban boundaries
- CP-SAT merged fixed blocked spans (no false INFEASIBLE when quarantine/PM windows overlap)
- Arbitration scorer partial vs blocking fdc_round2 degradation & multi non-etch secondary root semantics
- Documentation sync to the latest 202+ regression baseline
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any, Dict

from fastapi.testclient import TestClient

from app.arbitration.conflict_detector import CONFLICT_C_COMPOSITE
from app.arbitration.scorer import (
    MAX_SECONDARY_ROOTS,
    score_and_arbitrate_candidates,
)
from app.arbitration.verifier import (
    build_evidence_registry,
    verify_and_finalize_arbitration,
)
from app.dispatch.etch_cpsat import solve_etch_schedule
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint
from app.supervisor.graph import _select_etch_quarantine_chamber
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Overnight/Multi-Window PM Merge & Comma Multi-Chamber Ban/Unban ----------------


def test_nl_compiler_overnight_multi_pm_merge_and_comma_ban_unban_happy_path() -> None:
    """Overnight PM clocks, multiple PM spans in one clause, overlapping PM merging, and comma-separated ban/unban."""
    # 1) Overnight cross-midnight clock windows preserve real shift coverage instead of clamping to 15m
    res_night = compile_nl_dispatch_constraint("今晚 22点到次日2点 ETCH-01:CH-B 定检；23:00-01:00 ETCH-02:CH-A PM保养")
    assert res_night["ok"] is True, res_night
    pms_night = {pm["chamber_id"]: pm for pm in res_night["constraints"]["pm_windows"]}
    assert pms_night["ETCH-01:CH-B"]["start_min"] == 600
    assert pms_night["ETCH-01:CH-B"]["end_min"] == 720
    assert pms_night["ETCH-02:CH-A"]["start_min"] == 660
    assert pms_night["ETCH-02:CH-A"]["end_min"] == 720

    # 2) Multiple disjoint clock windows inside a single clause
    res_multi = compile_nl_dispatch_constraint("ETCH-01:CH-B 1点到2点以及4点到5点做PM保养")
    assert res_multi["ok"] is True, res_multi
    spans_multi = [(pm["start_min"], pm["end_min"]) for pm in res_multi["constraints"]["pm_windows"]]
    assert spans_multi == [(60, 120), (240, 300)]

    # 3) Overlapping and adjacent PM windows on the same chamber merge cleanly into a single span
    base = compile_nl_dispatch_constraint("ETCH-01:CH-B 120分钟到240分钟 PM保养")["constraints"]
    res_overlap = compile_nl_dispatch_constraint("ETCH-01:CH-B 180分钟到300分钟 定检", existing_constraints=base)
    assert res_overlap["ok"] is True, res_overlap
    res_adj = compile_nl_dispatch_constraint(
        "ETCH-01:CH-B 300分钟到360分钟 PM保养",
        existing_constraints=res_overlap["constraints"],
    )
    assert res_adj["ok"] is True, res_adj
    assert len(res_adj["constraints"]["pm_windows"]) == 1
    merged_pm = res_adj["constraints"]["pm_windows"][0]
    assert (merged_pm["chamber_id"], merged_pm["start_min"], merged_pm["end_min"]) == ("ETCH-01:CH-B", 120, 360)
    assert "PM保养" in merged_pm["reason"] and "定检" in merged_pm["reason"]

    # 4) Comma-separated multi-chamber ban and unban (including >=3 chambers where text distance > 24 chars)
    res_ban = compile_nl_dispatch_constraint("暂时禁止 ETCH-01:CH-A, ETCH-02:CH-B, ETCH-03:CH-A 派工")
    assert res_ban["ok"] is True, res_ban
    assert res_ban["constraints"]["temp_banned_chambers"] == ["ETCH-01:CH-A", "ETCH-02:CH-B", "ETCH-03:CH-A"]

    res_unban = compile_nl_dispatch_constraint(
        "解除 ETCH-01:CH-A, ETCH-02:CH-B, ETCH-03:CH-A 的禁排限制",
        existing_constraints=res_ban["constraints"],
    )
    assert res_unban["ok"] is True, res_unban
    assert res_unban["constraints"]["temp_banned_chambers"] == []
    assert "解除" in res_unban["parsed_summary"]

    # 5) English unban + wildcard "解除全部临时禁排"
    res_en = compile_nl_dispatch_constraint("unban ETCH-01:CH-A", existing_constraints=res_ban["constraints"])
    assert res_en["ok"] is True, res_en
    assert res_en["constraints"]["temp_banned_chambers"] == ["ETCH-02:CH-B", "ETCH-03:CH-A"]

    res_all = compile_nl_dispatch_constraint("解除全部临时禁排", existing_constraints=res_en["constraints"])
    assert res_all["ok"] is True, res_all
    assert res_all["constraints"]["temp_banned_chambers"] == []


# ---------------- Category 2: Boundary & Empty State — Idempotent Unban, Overlapping CP-SAT Spans & Multi Non-Etch Roots ----------------


def test_boundary_idempotent_unban_overlapping_cpsat_and_multi_non_etch_secondary_roots() -> None:
    """Idempotent unban on empty list, CP-SAT stability on overlapping quarantine+PM windows, and composite non-etch ranking."""
    # Idempotent unban on empty constraints should succeed cleanly rather than raising ood_instruction
    r_idem = compile_nl_dispatch_constraint("解除 ETCH-01:CH-A 禁排", existing_constraints={})
    assert r_idem["ok"] is True
    assert r_idem["constraints"]["temp_banned_chambers"] == []

    r_idem_all = compile_nl_dispatch_constraint("恢复所有禁派腔室", existing_constraints={})
    assert r_idem_all["ok"] is True
    assert r_idem_all["constraints"]["temp_banned_chambers"] == []

    # CP-SAT must NOT turn falsely INFEASIBLE when quarantine [0, 360] overlaps multiple PM windows on the same chamber
    sched = solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints={
            "pm_windows": [
                {"chamber_id": "ETCH-03:CH-B", "start_min": 60, "end_min": 240, "reason": "PM保养"},
                {"chamber_id": "ETCH-03:CH-B", "start_min": 180, "end_min": 420, "reason": "定检"},
                {"chamber_id": "ETCH-01:CH-B", "start_min": 120, "end_min": 240, "reason": "PM保养"},
                {"chamber_id": "ETCH-01:CH-B", "start_min": 180, "end_min": 300, "reason": "定检"},
            ]
        },
        wip_scenario_id="default",
    )
    assert sched["ok"] is True
    assert sched["solver_status"] in ("OPTIMAL", "FEASIBLE"), sched.get("conflict_reason")
    assert len(sched["optimized_bars"]) == 20

    # Composite multi non-etch secondary roots:
    # - yms_round1 has is_composite=True, yms_round2 omits is_composite flag -> still recognized as composite
    # - Round-1 dropped non-etch ghost (LITHO-99) must NOT leak into secondary_roots
    # - No-WAT weak noise (PVD-01, joint ~0.62 < 0.65) must be filtered out
    # - Same-tool distinct platen (CMP-01:PLATEN-1 & CMP-01:PLATEN-2) + high-WAT CVD-02 -> top 2 capped by MAX_SECONDARY_ROOTS
    yms_r1 = {
        "status": "anomaly",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.90,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.92,
                "evidence_id": "YMS:E1",
                "wat_evidence_id": "YMS:W1",
            },
            {
                "step_id": "LITHO",
                "tool_id": "LITHO-99",
                "chamber_id": "SCAN-Z",
                "confidence": 0.88,
                "p_value_fdr": 0.001,
                "abn_coverage": 0.85,
                "evidence_id": "YMS:E_GHOST",
                "wat_evidence_id": "YMS:W_GHOST",
            },
        ],
    }
    yms_r2 = {
        "status": "anomaly",
        # Intentionally omit is_composite / secondary_pattern to test Round-1 preservation
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.91,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.92,
                "evidence_id": "YMS:E1",
                "wat_evidence_id": "YMS:W1",
            },
            {
                "step_id": "CMP",
                "tool_id": "CMP-01",
                "chamber_id": "PLATEN-2",
                "confidence": 0.84,
                "p_value_fdr": 0.003,
                "abn_coverage": 0.80,
                "evidence_id": "YMS:E2",
                "wat_evidence_id": "YMS:W2",
            },
            {
                "step_id": "CMP",
                "tool_id": "CMP-01",
                "chamber_id": "PLATEN-1",
                "confidence": 0.78,
                "p_value_fdr": 0.008,
                "abn_coverage": 0.72,
                "evidence_id": "YMS:E3",
                "wat_evidence_id": "YMS:W3",
            },
            {
                "step_id": "CVD",
                "tool_id": "CVD-02",
                "chamber_id": "CH-A",
                "confidence": 0.72,
                "p_value_fdr": 0.015,
                "abn_coverage": 0.65,
                "evidence_id": "YMS:E4",
                "wat_evidence_id": "YMS:W4",
            },
            {
                "step_id": "PVD",
                "tool_id": "PVD-01",
                "chamber_id": "CH-C",
                "confidence": 0.62,
                "p_value_fdr": 0.02,
                "abn_coverage": 0.50,
                "evidence_id": "YMS:E_NOISE",
                # No wat_evidence_id / wat_pm_note -> joint ~0.62, below NON_ETCH_NO_WAT_SECONDARY_THRESHOLD (0.65)
            },
        ],
    }
    fdc_r1 = {
        "ETCH-03:CH-B": {
            "status": "anomaly",
            "is_anomaly": True,
            "max_abs_z": 7.8,
            "primary_subsystem": "rf_matching",
            "pca": {"is_mv_anomaly": True},
            "causal_roots": ["RF_Reflected"],
            "evidence_items": [{"evidence_id": "FDC:F1"}],
        }
    }
    scored = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1=fdc_r1,
        yms_round2=yms_r2,
        fdc_round2={},
        conflict_type=None,
    )
    assert scored["status"] == "resolved"
    assert scored["primary_root"]["tool_id"] == "ETCH-03"
    sec_keys = [(s["step_id"], s["tool_id"], s["chamber_id"]) for s in scored["secondary_roots"]]
    assert len(sec_keys) == MAX_SECONDARY_ROOTS == 2
    assert ("LITHO", "LITHO-99", "SCAN-Z") not in sec_keys
    assert ("PVD", "PVD-01", "CH-C") not in sec_keys
    assert sec_keys == [("CMP", "CMP-01", "PLATEN-2"), ("CMP", "CMP-01", "PLATEN-1")]


# ---------------- Category 3: Negative & Misuse — Redlines + Partial vs Blocking FDC Round-2 Degradation ----------------


def test_negative_guardrails_and_scorer_partial_vs_blocking_fdc_round2_degradation() -> None:
    """Guardrails still block unqualified/all-6-chamber bans; scorer differentiates partial vs blocking FDC loss."""
    # 1) Unqualified assignment hidden after a valid ban clause is still blocked
    bad_qual = compile_nl_dispatch_constraint("暂时禁止 ETCH-01:CH-A 派工；将 LOT-W01 派给 ETCH-01:CH-A")
    assert bad_qual["ok"] is False
    assert bad_qual["violated_rule"] == "qualification_hard_matrix"

    # 2) Banning all 6 chambers cumulatively via comma list is blocked
    bad_all = compile_nl_dispatch_constraint(
        "暂时禁止 ETCH-01:CH-A, ETCH-01:CH-B, ETCH-02:CH-A, ETCH-02:CH-B, ETCH-03:CH-A, ETCH-03:CH-B 派工"
    )
    assert bad_all["ok"] is False
    assert bad_all["violated_rule"] == "ood_instruction"

    # 3a) Transient fdc_round2 unreachable on already-conclusive Round-1 anomaly preserves Round-1 proof
    yms_base = {
        "status": "anomaly",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.90,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.90,
                "evidence_id": "YMS:E1",
                "wat_evidence_id": "YMS:W1",
            },
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "confidence": 0.25,
                "p_value_fdr": 0.20,
                "abn_coverage": 0.20,
                "evidence_id": "YMS:E2",
            },
        ],
    }
    fdc_r1_conclusive = {
        "ETCH-03:CH-B": {
            "status": "anomaly",
            "is_anomaly": True,
            "max_abs_z": 8.2,
            "primary_subsystem": "rf_matching",
            "evidence_items": [{"evidence_id": "FDC:F1"}],
        }
    }
    # Round-2 transient drop on ETCH-03:CH-B (already proven anomalous) + low-priority ETCH-02:CH-A unreachable
    fdc_r2_partial = {
        "ETCH-03:CH-B": {"status": "fdc_unreachable"},
        "ETCH-02:CH-A": {"status": "fdc_unreachable"},
    }
    res_partial = score_and_arbitrate_candidates(yms_base, fdc_r1_conclusive, None, fdc_r2_partial)
    assert res_partial["status"] == "resolved"
    assert res_partial["primary_root"]["tool_id"] == "ETCH-03"
    assert res_partial["fdc_degraded"] is False
    assert res_partial["partial_fdc_degraded"] is True
    assert res_partial["allow_auto_quarantine"] is True
    assert set(res_partial["degraded_chambers"]) == {"ETCH-02:CH-A", "ETCH-03:CH-B"}

    # 3b) Round-1 borderline subthreshold drift + Round-2 fdc_unreachable MUST abstain safely (never falsely clear)
    yms_sub = {
        "status": "anomaly",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.86,
                "p_value_fdr": 0.002,
                "abn_coverage": 0.85,
                "evidence_id": "YMS:E_SUB",
            }
        ],
    }
    fdc_r1_borderline = {
        "ETCH-03:CH-B": {
            "status": "normal",
            "is_anomaly": False,
            "max_abs_z": 4.1,
            "evidence_items": [{"evidence_id": "FDC:F_SUB"}],
        }
    }
    res_sub_fail = score_and_arbitrate_candidates(
        yms_sub, fdc_r1_borderline, None, {"ETCH-03:CH-B": {"status": "fdc_unreachable"}}
    )
    assert res_sub_fail["status"] == "escalated_human_council"
    assert res_sub_fail["fdc_degraded"] is True
    assert res_sub_fail["allow_auto_quarantine"] is False

    # 3c) High-confidence competing etch suspect loses FDC -> blocking degradation disables auto-quarantine
    yms_competing = {
        "status": "anomaly",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.88,
                "p_value_fdr": 0.001,
                "abn_coverage": 0.88,
                "evidence_id": "YMS:E1",
                "wat_evidence_id": "YMS:W1",
            },
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "confidence": 0.92,
                "p_value_fdr": 0.0005,
                "abn_coverage": 0.92,
                "evidence_id": "YMS:E2",
                "wat_evidence_id": "YMS:W2",
            },
        ],
    }
    res_blocking = score_and_arbitrate_candidates(
        yms_competing,
        fdc_r1_conclusive,
        None,
        {"ETCH-02:CH-A": {"status": "fdc_unreachable"}},
    )
    assert res_blocking["status"] == "resolved"
    assert res_blocking["fdc_degraded"] is True
    assert res_blocking["partial_fdc_degraded"] is False
    assert res_blocking["allow_auto_quarantine"] is False


# ---------------- Category 4: Documentation Baseline Drift-Guard (202+ Baseline) ----------------


def test_docs_synced_to_latest_fab31_regression_baseline() -> None:
    """README.md and docs/eval_benchmark.md stay synced with Round 23-25 features and >=202 regression baseline."""
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")

    m_readme = re.search(r"(\d+)\s*项", readme_doc)
    m_eval = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_readme and int(m_readme.group(1)) >= 202, "README.md regression test count out of sync"
    assert m_eval and int(m_eval.group(1)) >= 202, "docs/eval_benchmark.md regression test count out of sync"
    assert int(m_readme.group(1)) == int(m_eval.group(1))

    for token in ("跨午夜", "局部", "索引", "盲盒"):
        assert token in readme_doc, f"README.md missing synced keyword '{token}'"
    for token in ("blind_box_sealed", "idx_incidents_pitfall_hits", "partial_fdc_degraded", "跨午夜"):
        assert token in eval_doc, f"docs/eval_benchmark.md missing synced keyword '{token}'"


# ---------------- Category 5: Write -> Read-Back Closure Across API Constraint Edits ----------------


def test_api_constraint_edit_overnight_overlap_and_comma_unban_write_readback_closure(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: multi-chamber comma ban, overlapping overnight PM merge, and comma unban persist cleanly."""
    r_s = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_s.status_code == 200
    _, rec = parse_sse_stream(r_s.text)
    inc_id = rec["incident_id"]
    assert rec["version"] == 1

    # Step 1 (v1 -> v2): Comma-separated ban + overnight PM window
    r_v2 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "暂时禁止 ETCH-01:CH-A, ETCH-02:CH-B 派工；今晚 22点到次日2点 ETCH-01:CH-B 定检",
            "expected_version": 1,
        },
    )
    assert r_v2.status_code == 200, r_v2.text
    d_v2 = r_v2.json()
    assert d_v2["version"] == 2
    applied_v2 = d_v2["schedule"]["applied_constraints"]
    assert applied_v2["temp_banned_chambers"] == ["ETCH-01:CH-A", "ETCH-02:CH-B"]
    assert applied_v2["pm_windows"][0]["start_min"] == 600
    assert applied_v2["pm_windows"][0]["end_min"] == 720
    assert d_v2["schedule"]["solver_status"] in ("OPTIMAL", "FEASIBLE")

    # Step 2 (v2 -> v3): Overlapping PM merge on same chamber + comma-separated unban
    r_v3 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "ETCH-01:CH-B 540分钟到660分钟 PM保养；解除 ETCH-01:CH-A, ETCH-02:CH-B 禁排",
            "expected_version": 2,
        },
    )
    assert r_v3.status_code == 200, r_v3.text
    d_v3 = r_v3.json()
    assert d_v3["version"] == 3
    applied_v3 = d_v3["schedule"]["applied_constraints"]
    assert applied_v3["temp_banned_chambers"] == []
    assert len(applied_v3["pm_windows"]) == 1
    assert applied_v3["pm_windows"][0]["start_min"] == 540
    assert applied_v3["pm_windows"][0]["end_min"] == 720
    assert d_v3["schedule"]["solver_status"] in ("OPTIMAL", "FEASIBLE")

    # Read-back from SQLite via GET /api/supervisor/incidents/{id}
    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    latest = r_get.json()
    assert latest["version"] == 3
    assert latest["active_constraints"]["temp_banned_chambers"] == []
    assert len(latest["active_constraints"]["pm_windows"]) == 1
    assert latest["active_constraints"]["pm_windows"][0]["start_min"] == 540
    assert latest["active_constraints"]["pm_windows"][0]["end_min"] == 720


# ---------------- Category 6: End-to-End Scorer + Verifier + Quarantine Selection Closure ----------------


def test_scorer_verifier_and_quarantine_selection_end_to_end_closure() -> None:
    """End-to-end check: partial non-competing degradation keeps quarantine alive; blocking degradation prevents it."""
    yms_art = {
        "status": "anomaly",
        "is_composite": True,
        "secondary_pattern": "Scratch",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.92,
                "p_value_fdr": 0.0004,
                "abn_coverage": 0.94,
                "evidence_id": "YMS:E100",
                "wat_evidence_id": "YMS:W100",
            },
            {
                "step_id": "CMP",
                "tool_id": "CMP-01",
                "chamber_id": "PLATEN-2",
                "confidence": 0.82,
                "p_value_fdr": 0.004,
                "abn_coverage": 0.78,
                "evidence_id": "YMS:E101",
                "wat_evidence_id": "YMS:W101",
            },
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-01",
                "chamber_id": "CH-A",
                "confidence": 0.22,
                "p_value_fdr": 0.25,
                "abn_coverage": 0.15,
                "evidence_id": "YMS:E102",
            },
        ],
    }
    fdc_r1 = {
        "ETCH-03:CH-B": {
            "status": "anomaly",
            "is_anomaly": True,
            "max_abs_z": 7.9,
            "primary_subsystem": "rf_matching",
            "evidence_items": [{"evidence_id": "FDC:F100"}],
        }
    }
    fdc_r2 = {"ETCH-01:CH-A": {"status": "fdc_unreachable"}}

    scored = score_and_arbitrate_candidates(
        yms_round1=yms_art,
        fdc_round1=fdc_r1,
        yms_round2=None,
        fdc_round2=fdc_r2,
        conflict_type=CONFLICT_C_COMPOSITE,
    )
    ev_reg = build_evidence_registry([yms_art], list(fdc_r1.values()))
    decision, _ = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-FAB31-01",
            defect_pattern="Edge-Ring+Scratch",
            conflict_type=CONFLICT_C_COMPOSITE,
            scored_decision=scored,
            ocap_sops=[],
            evidence_registry=ev_reg,
            llm_callable=None,
        )
    )
    assert decision["status"] == "resolved"
    assert decision["partial_fdc_degraded"] is True
    assert decision["allow_auto_quarantine"] is True
    assert _select_etch_quarantine_chamber(decision) == "ETCH-03:CH-B"
    assert any(s["tool_id"] == "CMP-01" for s in decision["secondary_roots"])
    assert set(decision["cited_evidence_ids"]).issubset(set(ev_reg.keys()))
