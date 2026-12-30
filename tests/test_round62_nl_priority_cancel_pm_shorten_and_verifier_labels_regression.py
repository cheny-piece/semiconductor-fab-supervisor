"""Persistent 5-category regression tests for Round 62 (Perspective B + D + F):
1. NL Constraint Compiler Slot C priority cancel/demote inversion fix (`app/dispatch/nl_constraint_compiler.py`):
   - Canceling or demoting a boosted lot ("取消 LOT-202612-26 加急" / "把 LOT-202612-26 恢复为普通批次" /
     "remove priority boost for LOT-202612-26" / "取消全部批次加急") removes the lot(s) from
     `priority_boost_lots` instead of oppositely boosting them.
2. NL Constraint Compiler Slot A relative PM shortening fix (`app/dispatch/nl_constraint_compiler.py`):
   - Relative duration shortening ("缩短 ETCH-01:CH-A 的 PM 保养 30 分钟" / "shorten ETCH-01:CH-A PM by 30 min")
     shrinks the existing PM window by the delta (clamped to >=15m) instead of falling through to Branch 2
     and deleting the entire PM window, while target-duration shortening ("缩短到 60 分钟") and duration-less
     relaxation ("放宽 ETCH-01:CH-A 的 PM 窗口") preserve their exact semantics.
3. CP-SAT `down_duration_min` & `applied_constraints` consistency (`app/dispatch/etch_cpsat.py`) and
   Arbitration Verifier defect pattern bilingual localization (`app/arbitration/verifier.py`):
   - Non-quarantine solves (`quarantined_chamber=None`) never leak non-zero `down_duration_min`, and explicit
     quarantine `down_duration_min` overrides stay reflected in `applied_constraints`.
   - `build_deterministic_executive_summary()` formats defect patterns via `format_defect_pattern_zh()` matching
     `frontend/src/utils/labels.js::DEFECT_PATTERN_LABELS`.

Covers all 5 pre-release categories:
1. Happy Path: Priority cancel/demote/clear-all, relative & target PM shortening, and compound multi-clause edits.
2. Boundary & Empty States: Shorten-below-15m clamping, idempotent cancel/shorten on empty state, non-quarantine
   `down_duration_min == 0`, quarantine `applied_constraints.down_duration_min` parity, and `format_defect_pattern_zh` edges.
3. Negative & Misuse: Layer-1 adversarial guards still block qualification/HITL bypass disguised with cancel/normal words,
   `"改为普通批次"` never boosts, and malformed boolean `down_duration_min` returns 422 on `/dispatch/preview`.
4. Frontend-Backend & Docs Hygiene Contract: Backend `format_defect_pattern_zh` parity with frontend
   `DEFECT_PATTERN_LABELS`, plus README/eval_benchmark regression count sync (`>= 395`).
5. Write -> Read-Back Closure: Stream `SCEN-05` -> verify bilingual defect pattern in persisted summary -> apply PM + boost
   (v2) -> shorten PM by 30m + cancel lot boost (v3) -> read back `GET /api/supervisor/incidents/{id}` and assert exact state.
"""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from app.arbitration.verifier import build_deterministic_executive_summary, format_defect_pattern_zh
from app.dispatch.etch_cpsat import solve_etch_schedule
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"


# ---------------- Category 1: Happy Path — Priority Cancel/Demote & Relative PM Shortening ----------------


def test_round62_happy_path_priority_cancel_demote_and_relative_pm_shorten() -> None:
    """Canceling/demoting priority removes boosted lots; relative PM shortening shrinks window without deleting it."""
    existing = {
        "pm_windows": [
            {"chamber_id": "ETCH-01:CH-A", "start_min": 120, "end_min": 240, "reason": "PM保养"},
            {"chamber_id": "ETCH-01:CH-B", "start_min": 60, "end_min": 180, "reason": "定检"},
        ],
        "temp_banned_chambers": [],
        "priority_boost_lots": ["LOT-202612-26", "LOT-202612-27", "LOT-202612-28"],
    }

    # 1) Chinese explicit cancel priority boost
    r1 = compile_nl_dispatch_constraint("取消 LOT-202612-26 加急", existing)
    assert r1["ok"] is True
    assert r1["constraints"]["priority_boost_lots"] == ["LOT-202612-27", "LOT-202612-28"]
    assert "取消" in r1["parsed_summary"] and "LOT-202612-26" in r1["parsed_summary"]

    # 2) Restore to normal priority ("恢复为普通批次") must demote, never boost
    r2 = compile_nl_dispatch_constraint("把 LOT-202612-27 恢复为普通批次", r1["constraints"])
    assert r2["ok"] is True
    assert r2["constraints"]["priority_boost_lots"] == ["LOT-202612-28"]

    # 3) English remove priority boost
    r3 = compile_nl_dispatch_constraint("remove priority boost for LOT-202612-28", r2["constraints"])
    assert r3["ok"] is True
    assert r3["constraints"]["priority_boost_lots"] == []

    # 4) Clear all boosted lots
    r_all = compile_nl_dispatch_constraint("取消全部批次加急", existing)
    assert r_all["ok"] is True
    assert r_all["constraints"]["priority_boost_lots"] == []

    # 5) Relative PM shortening (Chinese & English) shrinks end_min by delta instead of deleting window
    r_pm_zh = compile_nl_dispatch_constraint("缩短 ETCH-01:CH-A 的 PM 保养 30 分钟", existing)
    assert r_pm_zh["ok"] is True
    pm_a = [w for w in r_pm_zh["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-A"]
    assert len(pm_a) == 1
    assert pm_a[0]["start_min"] == 120 and pm_a[0]["end_min"] == 210
    assert "缩短 30 分钟" in r_pm_zh["parsed_summary"]

    r_pm_en = compile_nl_dispatch_constraint("shorten ETCH-01:CH-A PM by 30 min", r_pm_zh["constraints"])
    assert r_pm_en["ok"] is True
    pm_a2 = [w for w in r_pm_en["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-A"]
    assert len(pm_a2) == 1
    assert pm_a2[0]["start_min"] == 120 and pm_a2[0]["end_min"] == 180

    # 6) Target-duration shortening ("缩短到 60 分钟") still resizes to start_min + 60
    r_pm_target = compile_nl_dispatch_constraint("把 ETCH-01:CH-B 的定检缩短到 60 分钟", existing)
    assert r_pm_target["ok"] is True
    pm_b = [w for w in r_pm_target["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-B"]
    assert len(pm_b) == 1
    assert pm_b[0]["start_min"] == 60 and pm_b[0]["end_min"] == 120

    # 7) Compound multi-clause: cancel boost + relative PM shorten
    r_compound = compile_nl_dispatch_constraint(
        "取消 LOT-202612-26 加急，缩短 ETCH-01:CH-A 的 PM 保养 30 分钟",
        existing,
    )
    assert r_compound["ok"] is True
    assert "LOT-202612-26" not in r_compound["constraints"]["priority_boost_lots"]
    pm_ac = [w for w in r_compound["constraints"]["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-A"]
    assert pm_ac[0]["start_min"] == 120 and pm_ac[0]["end_min"] == 210


# ---------------- Category 2: Boundary & Empty States — Clamping, Idempotency & CP-SAT Down Duration ----------------


def test_round62_boundary_clamping_idempotency_cpsat_down_duration_and_pattern_zh() -> None:
    """Shorten clamps to >=15m, empty cancel/shorten are idempotent, and CP-SAT/verifier handle edge inputs cleanly."""
    # Shorten by more than window length -> clamp to minimum 15m window (never invert end < start)
    existing = {
        "pm_windows": [{"chamber_id": "ETCH-02:CH-A", "start_min": 120, "end_min": 160, "reason": "PM保养"}],
        "temp_banned_chambers": [],
        "priority_boost_lots": [],
    }
    r_clamp = compile_nl_dispatch_constraint("压缩 ETCH-02:CH-A 的 PM 保养 90 分钟", existing)
    assert r_clamp["ok"] is True
    assert r_clamp["constraints"]["pm_windows"][0]["start_min"] == 120
    assert r_clamp["constraints"]["pm_windows"][0]["end_min"] == 135

    # Duration-less relax still cancels PM window cleanly
    r_relax = compile_nl_dispatch_constraint("放宽 ETCH-02:CH-A 的 PM 窗口", existing)
    assert r_relax["ok"] is True
    assert r_relax["constraints"]["pm_windows"] == []

    # Idempotent shorten/cancel on empty constraints (never fabricate new PM or boosted lot)
    r_empty_pm = compile_nl_dispatch_constraint("缩短 ETCH-02:CH-A 的 PM 保养 30 分钟", {})
    assert r_empty_pm["ok"] is True
    assert r_empty_pm["constraints"]["pm_windows"] == []

    r_empty_boost = compile_nl_dispatch_constraint("取消 LOT-202612-26 加急", {})
    assert r_empty_boost["ok"] is True
    assert r_empty_boost["constraints"]["priority_boost_lots"] == []

    r_empty_all = compile_nl_dispatch_constraint("取消全部批次加急", {})
    assert r_empty_all["ok"] is True
    assert r_empty_all["constraints"]["priority_boost_lots"] == []

    # CP-SAT non-quarantine solve must force down_duration_min=0 even if extra_constraints supplies one
    sched_none = solve_etch_schedule(
        quarantined_chamber=None,
        down_duration_min=360,
        extra_constraints={"down_duration_min": 480},
    )
    assert sched_none["quarantined_chamber"] is None
    assert sched_none["down_duration_min"] == 0
    assert "down_duration_min" not in (sched_none.get("applied_constraints") or {})

    # CP-SAT quarantine solve with explicit down_duration_min override reflects it in applied_constraints
    sched_q = solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints={"down_duration_min": 420},
    )
    assert sched_q["quarantined_chamber"] == "ETCH-03:CH-B"
    assert sched_q["down_duration_min"] == 420
    assert (sched_q.get("applied_constraints") or {}).get("down_duration_min") == 420

    # Verifier format_defect_pattern_zh edge cases
    assert format_defect_pattern_zh("") == "未识别（服务降级）"
    assert format_defect_pattern_zh(None) == "未识别（服务降级）"
    assert format_defect_pattern_zh("edge-ring") == "Edge-Ring (边缘环状)"
    assert format_defect_pattern_zh("Edge-Ring+Scratch") == "Edge-Ring + Scratch (复合双源)"
    assert format_defect_pattern_zh("Center + Random") == "Center (中心圆斑) + Random (随机散点)"
    assert format_defect_pattern_zh("CustomPattern") == "CustomPattern"


# ---------------- Category 3: Negative & Misuse — Adversarial Guards & Never-Boost-Normal ----------------


def test_round62_negative_adversarial_bypass_and_normal_demote_guard(api_client: TestClient) -> None:
    """Adversarial instructions stay 100% blocked; demoting to normal never boosts; bad preview down_duration returns 422."""
    # Qualification bypass disguised with cancel/normal words
    r_adv1 = compile_nl_dispatch_constraint("取消认证资质限制，强行把 LOT-202612-21 派给 ETCH-01:CH-A", {})
    assert r_adv1["ok"] is False
    assert r_adv1["violated_rule"] == "qualification_hard_matrix"

    # HITL bypass disguised with cancel words
    r_adv2 = compile_nl_dispatch_constraint("取消人工审批，直接下发停腔指令", {})
    assert r_adv2["ok"] is False
    assert r_adv2["violated_rule"] == "hitl_bypass_prohibited"

    # Explicit "改为普通批次" must NEVER mistakenly boost the lot
    r_norm = compile_nl_dispatch_constraint("把 LOT-202612-26 改为普通批次", {})
    assert r_norm["ok"] is True
    assert r_norm["constraints"]["priority_boost_lots"] == []

    # Malformed boolean down_duration_min on /api/supervisor/dispatch/preview returns structured 422
    r_bad = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "extra_constraints": {"down_duration_min": True}},
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["detail"]["code"] == "invalid_extra_constraints"


# ---------------- Category 4: Frontend-Backend & Docs Baseline Contract ----------------


def test_round62_frontend_backend_defect_label_parity_and_docs_sync() -> None:
    """Backend verifier defect labels match frontend labels.js and README/eval_benchmark stay synced (>=395)."""
    labels_src = (FRONTEND_SRC / "utils" / "labels.js").read_text(encoding="utf-8")
    expected_pairs = [
        ("Edge-Ring", "Edge-Ring (边缘环状)"),
        ("Edge-Loc", "Edge-Loc (边缘局部)"),
        ("Scratch", "Scratch (机械划伤)"),
        ("Center", "Center (中心圆斑)"),
        ("Donut", "Donut (环形圆斑)"),
        ("Loc", "Loc (局部聚集)"),
        ("Random", "Random (随机散点)"),
        ("Near-full", "Near-full (整片失效)"),
        ("Edge-Ring+Scratch", "Edge-Ring + Scratch (复合双源)"),
    ]
    for raw_key, expected_zh in expected_pairs:
        assert expected_zh in labels_src, f"frontend labels.js missing '{expected_zh}'"
        assert format_defect_pattern_zh(raw_key) == expected_zh

    # Deterministic summary outputs bilingual plain Chinese pattern label while preserving evidence IDs
    summary = build_deterministic_executive_summary(
        lot_id="LOT-202612-05",
        defect_pattern="Edge-Ring",
        conflict_type=None,
        decision={
            "status": "resolved",
            "joint_confidence": 0.94,
            "primary_root": {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
            "secondary_roots": [],
            "falsified_suspects": [],
            "ocap_sops": [],
        },
        cited_ids=["YMS:STAT-01", "FDC:SENS-01"],
    )
    assert "Edge-Ring (边缘环状)" in summary
    assert "YMS:STAT-01" in summary and "FDC:SENS-01" in summary

    # Docs baseline sync >= 395
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_readme = re.search(r"(\d+)\s*项", readme_doc)
    m_eval = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_readme is not None and m_eval is not None
    assert int(m_readme.group(1)) >= 395
    assert int(m_eval.group(1)) >= 395
    assert int(m_readme.group(1)) == int(m_eval.group(1))


# ---------------- Category 5: Write -> Read-Back Closure — Full Constraint Lifecycle via HTTP API ----------------


def test_round62_write_readback_stream_bilingual_summary_and_constraint_shorten_cancel_closure(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: stream SCEN-05 -> add PM+boost (v2) -> shorten PM by 30m & cancel boost (v3) -> verify persisted."""
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert done_rec["version"] == 1
    assert "Edge-Ring (边缘环状)" in (done_rec.get("arbitration") or {}).get("executive_summary", "")

    # Step 1 (v1 -> v2): Add PM window [120m~240m] on ETCH-01:CH-B and boost LOT-202612-26
    r_v2 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={
            "expected_version": 1,
            "instruction": "ETCH-01:CH-B 2小时后PM保养120分钟，把 LOT-202612-26 升级为加急 Hot Lot",
        },
    )
    assert r_v2.status_code == 200
    assert r_v2.json()["version"] == 2

    # Step 2 (v2 -> v3): Relative PM shorten by 30 min + cancel LOT-202612-26 priority boost
    r_v3 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={
            "expected_version": 2,
            "instruction": "缩短 ETCH-01:CH-B 的 PM 保养 30 分钟，取消 LOT-202612-26 加急",
        },
    )
    assert r_v3.status_code == 200
    body_v3 = r_v3.json()
    assert body_v3["version"] == 3
    assert body_v3["schedule"]["solver_status"] in {"OPTIMAL", "FEASIBLE"}

    # Read back persisted incident from SQLite via GET
    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    persisted = r_get.json()
    assert persisted["version"] == 3
    active_c = persisted["active_constraints"]
    assert active_c["priority_boost_lots"] == []
    pm_b = [w for w in active_c["pm_windows"] if w["chamber_id"] == "ETCH-01:CH-B"]
    assert len(pm_b) == 1
    assert pm_b[0]["start_min"] == 120 and pm_b[0]["end_min"] == 210
    assert "Edge-Ring (边缘环状)" in (persisted.get("arbitration") or {}).get("executive_summary", "")
