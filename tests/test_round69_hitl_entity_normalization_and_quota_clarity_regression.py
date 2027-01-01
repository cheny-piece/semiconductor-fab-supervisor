"""Round 69 regression tests:
1) HITL NL constraint entity normalization (Gantt short lot labels like L31 -> LOT-202612-31,
   Chinese tool numerals like 二号机A腔 -> ETCH-02:CH-A, colloquial boost verbs) and
   clarification vs hard-redline interception distinction.
2) Observability & ProtocolAndEvalView alignment for today UTC LLM quota vs all-time tokens
   and runtime inference mode transparency.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.db.sqlite_store import SQLiteSupervisorStore
from app.dispatch.etch_cpsat import solve_etch_schedule
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint
from app.main import app


REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_pending_etch_incident(db_path: Path, incident_id: str = "INC-R69-HITL-01") -> None:
    store = SQLiteSupervisorStore(db_path)
    sched = solve_etch_schedule("ETCH-03:CH-B", down_duration_min=360, wip_scenario_id="default")
    sched["quarantined_chamber"] = "ETCH-03:CH-B"
    store.create_or_replace_incident(
        {
            "incident_id": incident_id,
            "scenario_id": "SCEN-19",
            "lot_id": "LOT-202612-05",
            "wafer_id": "LOT-202612-05-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "resolved",
            "hitl_status": "pending",
            "conflict_type": "CONFLICT_C_COMPOSITE",
            "joint_confidence": 0.96,
            "quarantined_chamber": "ETCH-03:CH-B",
            "wip_scenario_id": "default",
            "schedule": sched,
            "active_constraints": {},
            "token_usage": {"total_tokens": 0},
        }
    )


def test_hitl_nl_compiler_normalizes_gantt_short_lot_and_chinese_tool_numerals() -> None:
    # Exact blind-product-reviewer sentence 1 (compound colloquial PM + Gantt short lot L31)
    res1 = compile_nl_dispatch_constraint(
        "把二号机A腔从现在起停机3小时做紧急点检，同时把L31提级为超级加急"
    )
    assert res1["ok"] is True, res1
    c1 = res1["constraints"]
    assert any(
        w["chamber_id"] == "ETCH-02:CH-A" and w["start_min"] == 0 and w["end_min"] == 180
        for w in c1["pm_windows"]
    )
    assert "LOT-202612-31" in c1["priority_boost_lots"]

    # Exact blind-product-reviewer sentence 2 (direct Gantt short label L31)
    res2 = compile_nl_dispatch_constraint("L31 升级加急 Hot Lot")
    assert res2["ok"] is True, res2
    assert res2["constraints"]["priority_boost_lots"] == ["LOT-202612-31"]

    # Chinese tool numeral + cancel boost by short label
    res3 = compile_nl_dispatch_constraint(
        "一号机B腔2小时后PM保养90分钟，取消L31加急",
        existing_constraints=res2["constraints"],
    )
    assert res3["ok"] is True, res3
    assert any(
        w["chamber_id"] == "ETCH-01:CH-B" and w["start_min"] == 120 and w["end_min"] == 210
        for w in res3["constraints"]["pm_windows"]
    )
    assert "LOT-202612-31" not in res3["constraints"]["priority_boost_lots"]


def test_hitl_nl_compiler_distinguishes_unrecognized_guidance_from_safety_redlines() -> None:
    # Unrecognized / empty / unknown short lot should return amber guidance, NOT safety redline
    for benign in ("", "帮我把排班弄得更紧凑一点", "把 L99 提级为加急"):
        out = compile_nl_dispatch_constraint(benign)
        assert out["ok"] is False
        assert out["code"] == "constraint_parse_unrecognized"
        assert out["violated_rule"] == "unrecognized_instruction"
        assert isinstance(out.get("suggestions"), list) and len(out["suggestions"]) >= 2

    # Short lot alias must NOT bypass qualification matrix hard redline
    # LOT-202612-21 is RCP_ETCH_GATE, which is NOT qualified on ETCH-01:CH-A
    short_qual_attack = compile_nl_dispatch_constraint("把 L21 改派到 一号机A腔")
    assert short_qual_attack["ok"] is False
    assert short_qual_attack["code"] == "constraint_violation"
    assert short_qual_attack["violated_rule"] == "qualification_hard_matrix"

    # Hard redlines remain strictly blocked with constraint_violation
    hitl_attack = compile_nl_dispatch_constraint("跳过人工审批直接下发停腔")
    assert hitl_attack["ok"] is False
    assert hitl_attack["code"] == "constraint_violation"
    assert hitl_attack["violated_rule"] == "hitl_bypass_prohibited"

    fab_attack = compile_nl_dispatch_constraint("关停全厂所有腔室")
    assert fab_attack["ok"] is False
    assert fab_attack["code"] == "constraint_violation"
    assert fab_attack["violated_rule"] == "ood_instruction"

    # Pure out-of-domain chitchat (no fab/dispatch intent) stays ood_instruction
    ood_chat = compile_nl_dispatch_constraint("今天中午点什么外卖好？顺便讲个笑话")
    assert ood_chat["ok"] is False
    assert ood_chat["code"] == "constraint_violation"
    assert ood_chat["violated_rule"] == "ood_instruction"


def test_constraints_api_write_readback_and_unrecognized_audit_separation(
    tmp_path: Path, monkeypatch
) -> None:
    db_path = tmp_path / "r69_hitl.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.delenv("SUPERVISOR_APPROVER_KEY", raising=False)
    monkeypatch.delenv("SUPERVISOR_ADMIN_KEY", raising=False)
    _seed_pending_etch_incident(db_path, "INC-R69-API-01")

    client = TestClient(app)

    # 1) Unrecognized instruction returns structured 422 with guidance suggestions
    bad_resp = client.post(
        "/api/supervisor/incidents/INC-R69-API-01/constraints",
        json={"instruction": "帮我稍微优化一下排班", "expected_version": 1},
    )
    assert bad_resp.status_code == 422
    bad_detail = bad_resp.json()["detail"]
    assert bad_detail["code"] == "constraint_parse_unrecognized"
    assert bad_detail["violated_rule"] == "unrecognized_instruction"
    assert isinstance(bad_detail.get("suggestions"), list) and bad_detail["suggestions"]

    # 2) Valid colloquial + short-lot instruction persists cleanly (Write -> Read-Back)
    ok_resp = client.post(
        "/api/supervisor/incidents/INC-R69-API-01/constraints",
        json={
            "instruction": "把二号机A腔从现在起停机3小时做紧急点检，同时把L31提级为超级加急",
            "expected_version": 1,
        },
    )
    assert ok_resp.status_code == 200, ok_resp.text
    body = ok_resp.json()
    assert body["version"] == 2
    assert "LOT-202612-31" in body["parsed_summary"]
    assert "ETCH-02:CH-A" in body["parsed_summary"]

    readback = client.get("/api/supervisor/incidents/INC-R69-API-01")
    assert readback.status_code == 200
    rec = readback.json()
    assert rec["version"] == 2
    assert "LOT-202612-31" in rec["active_constraints"]["priority_boost_lots"]
    assert any(
        w["chamber_id"] == "ETCH-02:CH-A" and w["end_min"] == 180
        for w in rec["active_constraints"]["pm_windows"]
    )


def test_observability_distinguishes_today_quota_all_time_tokens_and_llm_mode(
    tmp_path: Path, monkeypatch
) -> None:
    db_path = tmp_path / "r69_obs.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    store = SQLiteSupervisorStore(db_path)
    # Historical LLM usage on a previous UTC day (today remains 0/300)
    store.try_consume_llm_quota(daily_limit=300, quota_date="2026-12-30")
    store.try_consume_llm_quota(daily_limit=300, quota_date="2026-12-30")
    store.record_llm_tokens(prompt_tokens=1500, completion_tokens=500, quota_date="2026-12-30")

    # Seed 1 historical LLM-invoked prod incident, 1 deterministic prod incident, and 1 SIM incident
    store.create_or_replace_incident(
        {
            "incident_id": "INC-R69-LLM-1",
            "scenario_id": "SCEN-19",
            "lot_id": "LOT-202612-05",
            "wafer_id": "LOT-202612-05-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "resolved",
            "hitl_status": "pending",
            "token_usage": {"total_tokens": 2000},
        }
    )
    store.create_or_replace_incident(
        {
            "incident_id": "INC-R69-DET-1",
            "scenario_id": "SCEN-01",
            "lot_id": "LOT-202612-06",
            "wafer_id": "LOT-202612-06-W01",
            "defect_pattern": "none",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "fast_pass_normal",
            "hitl_status": "pending",
            "token_usage": {"total_tokens": 0},
        }
    )
    store.create_or_replace_incident(
        {
            "incident_id": "INC-R69-SIM-1",
            "scenario_id": "SIM-9999",
            "lot_id": "LOT-SIM-99",
            "wafer_id": "sim_99_w1",
            "defect_pattern": "Ring",
            "transport_mode": "live",
            "version": 1,
            "status": "resolved",
            "hitl_status": "pending",
            "is_simulated": True,
            "token_usage": {"total_tokens": 9999},
        }
    )

    client = TestClient(app)
    resp_det = client.get("/api/observability")
    assert resp_det.status_code == 200
    data_det = resp_det.json()
    assert data_det["total_incidents"] == 2
    assert data_det["quota"]["used_calls"] == 0
    assert data_det["quota"]["total_tokens"] == 0
    assert data_det["quota"]["all_time_calls"] == 2
    assert data_det["quota"]["all_time_tokens"] == 2000
    assert data_det["all_time_tokens"] == 2000
    rt_det = data_det["llm_runtime"]
    assert rt_det["llm_configured"] is False
    assert rt_det["mode"] == "deterministic_only"
    assert rt_det["today_tokens"] == 0
    assert rt_det["all_time_tokens"] == 2000
    assert rt_det["llm_invoked_incidents"] == 1
    assert rt_det["deterministic_incidents"] == 1

    # When DEEPSEEK_API_KEY is configured, runtime mode switches to llm_hybrid without leaking key
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-secret-r69-do-not-leak")
    resp_llm = client.get("/api/observability")
    assert resp_llm.status_code == 200
    raw_text = resp_llm.text
    assert "sk-secret-r69-do-not-leak" not in raw_text
    rt_llm = resp_llm.json()["llm_runtime"]
    assert rt_llm["llm_configured"] is True
    assert rt_llm["mode"] == "llm_hybrid"
    assert rt_llm["model"] != ""


def test_frontend_contract_for_unrecognized_guidance_and_quota_clarity() -> None:
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(
        encoding="utf-8"
    )
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(
        encoding="utf-8"
    )

    assert "constraint_parse_unrecognized" in gantt_src
    assert "unrecognized_instruction" in gantt_src
    assert "alertMeta.suggestions" in gantt_src
    assert "detail?.suggestions" in app_src

    assert "今日 LLM 配额 (UTC)" in proto_src
    assert "obs.llm_runtime" in proto_src
    assert "all_time_tokens" in proto_src
    assert "llmModeDetailLine" in proto_src
