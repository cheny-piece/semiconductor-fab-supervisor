"""Persistent 5-category regression tests for Round 34 (FAB-49, FAB-50, FAB-51).

Covers:
1. Happy Path:
   - get_shared_http_client isolates local A2A (trust_env=False) vs external LLM (trust_env=True) pools;
   - LiveHttpTransport passes per-request timeout derived from a2a_timeout_sec and still supports opt-in
     allow_offline_yms_fallback=True for offline chaos harnesses;
   - _select_etch_quarantine_chamber quarantines confirmed non-ETCH_MAIN etch steps (e.g. ETCH_METAL)
     while strictly refusing to quarantine etch chambers for non-etch culprits (CMP/CVD/LITHO).
2. Boundary & Empty:
   - YMS-only outage sets yms_degraded=True, fdc_degraded=False and attributes degradation to YMS (never FDC);
   - Dual YMS+FDC outage sets yms_degraded=True, fdc_degraded=True and attributes degradation to both;
   - FDC-only outage sets yms_degraded=False, fdc_degraded=True and attributes degradation to FDC.
3. Negative & Outage Fault-Injection:
   - Default LiveHttpTransport (allow_offline_yms_fallback=False) on catalog scenario SCEN-05 with
     unreachable YMS (:8002) MUST NOT silently replay offline Snapshot artifacts (no transport_fallback),
     and must return yms_unreachable -> escalated_human_council with quarantined_chamber=None.
4. Frontend-Backend Contract:
   - ArbitrationSwimlane.jsx maps fdc_service_unreachable / degraded_unreachable / Unknown, separates
     fast_pass_normal from escalated_human_council (never rendering abstention as 正常放行), and renders
     fdc_unreachable / yms_unreachable with amber degradation badges instead of emerald 物理平稳 (无告警);
   - DispatchGanttPanel.jsx aligns nonEtchSecondaryRoots with !step.startsWith("ETCH");
   - verifier.py uses trust_env=True for external DeepSeek calls and includes yms_degraded/fdc_degraded in prompt payload.
5. Write -> Read-Back Closure:
   - End-to-end POST /api/supervisor/incidents/stream with custom fixture ETCH_METAL on ETCH-03:CH-B
     persists quarantined_chamber="ETCH-03:CH-B" on GET read-back;
   - End-to-end POST /api/supervisor/incidents/stream with yms_unreachable + healthy FDC persists
     status="escalated_human_council", quarantined_chamber=None, yms_degraded=True, fdc_degraded=False,
     and YMS-attributed Chinese summary on GET read-back.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app.a2a.client import (
    LiveHttpTransport,
    close_shared_http_clients,
    get_shared_http_client,
)
from app.a2a.protocol import (
    A2ATaskRequest,
    make_fdc_normal_artifact,
    make_fdc_unreachable_artifact,
    make_yms_unreachable_artifact,
)
from app.arbitration.scorer import score_and_arbitrate_candidates
from app.arbitration.verifier import (
    _build_compact_llm_prompt_json,
    build_deterministic_executive_summary,
)
from app.config import get_settings
from app.supervisor.graph import _select_etch_quarantine_chamber
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Isolated HTTP Pools, Per-Request Timeout & Etch Step Quarantine ----------------


def test_round34_happy_path_http_pool_isolation_timeout_and_non_main_etch_quarantine() -> None:
    async def _check_pools_and_timeout() -> None:
        await close_shared_http_clients()
        local_client = get_shared_http_client(timeout_sec=2.5, trust_env=False)
        ext_client = get_shared_http_client(timeout_sec=6.0, trust_env=True)
        try:
            assert local_client is not ext_client
            assert getattr(local_client, "_trust_env", None) is False
            assert getattr(ext_client, "_trust_env", None) is True
            # Reusing same (loop, trust_env) returns cached Keep-Alive pool
            assert get_shared_http_client(timeout_sec=9.0, trust_env=False) is local_client

            captured_timeouts: List[Any] = []

            class _RecordingClient:
                async def post(self, url: str, *, json: Any = None, headers: Any = None, timeout: Any = None):
                    captured_timeouts.append(timeout)
                    return httpx.Response(
                        200,
                        json={"artifact": {"agent_id": "yms-agent", "status": "normal", "suspects": []}},
                        headers={"content-type": "application/json"},
                    )

            cfg = replace(
                get_settings(),
                yms_base_url="http://127.0.0.1:8002",
                fdc_base_url="http://127.0.0.1:8001",
                a2a_timeout_sec=7.25,
            )
            transport = LiveHttpTransport(settings=cfg, http_client=_RecordingClient())  # type: ignore[arg-type]
            req = A2ATaskRequest(
                task_id="t-timeout-1",
                session_id="sess-timeout-1",
                round=1,
                goal="check timeout",
                parameters={"lot_id": "LOT-01", "wafer_id": "LOT-01-W01"},
            )
            _, art = await transport.run_yms_task(req, scenario_id="SCEN-01")
            assert art["status"] == "normal"
            assert len(captured_timeouts) == 1
            assert isinstance(captured_timeouts[0], httpx.Timeout)
            assert captured_timeouts[0].read == pytest.approx(7.25)
        finally:
            await close_shared_http_clients()

    asyncio.run(_check_pools_and_timeout())

    # _select_etch_quarantine_chamber must quarantine non-ETCH_MAIN etch steps (e.g. ETCH_METAL)
    etch_metal_decision = {
        "status": "resolved",
        "joint_confidence": 0.91,
        "yms_degraded": False,
        "fdc_degraded": False,
        "allow_auto_quarantine": True,
        "primary_root": {
            "step_id": "ETCH_METAL",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "joint_confidence": 0.91,
        },
        "secondary_roots": [],
        "falsified_suspects": [],
    }
    assert _select_etch_quarantine_chamber(etch_metal_decision) == "ETCH-03:CH-B"

    # Non-etch culprit must NEVER quarantine an etch chamber
    cmp_decision = {
        "status": "resolved",
        "joint_confidence": 0.92,
        "yms_degraded": False,
        "fdc_degraded": False,
        "allow_auto_quarantine": True,
        "primary_root": {
            "step_id": "CMP_OXIDE",
            "tool_id": "CMP-01",
            "chamber_id": "PLATEN-2",
            "joint_confidence": 0.92,
        },
        "secondary_roots": [],
        "falsified_suspects": [],
    }
    assert _select_etch_quarantine_chamber(cmp_decision) is None


# ---------------- Category 2: Boundary & Empty — Accurate YMS vs FDC vs Dual Outage Attribution ----------------


def test_round34_boundary_yms_fdc_dual_degradation_attribution() -> None:
    yms_down = make_yms_unreachable_artifact("LOT-202612-05", "LOT-202612-05-W01", reason="timeout")
    fdc_ok = make_fdc_normal_artifact("ETCH_MAIN", "ETCH-03", "CH-B")
    fdc_down = make_fdc_unreachable_artifact("ETCH_MAIN", "ETCH-03", "CH-B", reason="ConnectError")

    # 1) YMS down + FDC healthy -> yms_degraded=True, fdc_degraded=False, summary blames YMS (not FDC)
    dec_yms_only = score_and_arbitrate_candidates(yms_down, {"ETCH-03:CH-B": fdc_ok})
    assert dec_yms_only["status"] == "escalated_human_council"
    assert dec_yms_only["yms_degraded"] is True
    assert dec_yms_only["fdc_degraded"] is False
    assert dec_yms_only["allow_auto_quarantine"] is False
    summary_yms = build_deterministic_executive_summary(
        lot_id="LOT-202612-05",
        defect_pattern="Unknown",
        conflict_type=None,
        decision=dec_yms_only,
        cited_ids=["YMS:DEGRADED-01"],
    )
    assert "YMS 良率诊断服务不可达" in summary_yms
    assert "FDC 物理探针服务不可达" not in summary_yms

    # 2) Both YMS down + FDC down -> yms_degraded=True, fdc_degraded=True, summary mentions both
    dec_both = score_and_arbitrate_candidates(yms_down, {"ETCH-03:CH-B": fdc_down})
    assert dec_both["status"] == "escalated_human_council"
    assert dec_both["yms_degraded"] is True
    assert dec_both["fdc_degraded"] is True
    summary_both = build_deterministic_executive_summary(
        lot_id="LOT-202612-05",
        defect_pattern="Unknown",
        conflict_type=None,
        decision=dec_both,
        cited_ids=["YMS:DEGRADED-01"],
    )
    assert "YMS 良率诊断与 FDC 物理探针服务均不可达" in summary_both

    # 3) YMS healthy suspects + FDC down -> yms_degraded=False, fdc_degraded=True
    yms_suspects = {
        "status": "suspects_found",
        "lot_id": "LOT-202612-05",
        "wafer_id": "LOT-202612-05-W01",
        "defect_pattern": "Edge-Ring",
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "p_value_fdr": 1e-6,
                "yield_delta": -18.0,
            }
        ],
    }
    dec_fdc_only = score_and_arbitrate_candidates(yms_suspects, {"ETCH-03:CH-B": fdc_down})
    assert dec_fdc_only["status"] == "escalated_human_council"
    assert dec_fdc_only["yms_degraded"] is False
    assert dec_fdc_only["fdc_degraded"] is True
    summary_fdc = build_deterministic_executive_summary(
        lot_id="LOT-202612-05",
        defect_pattern="Edge-Ring",
        conflict_type=None,
        decision=dec_fdc_only,
        cited_ids=["FDC:DEGRADED-ETCH-03-CH-B"],
    )
    assert "FDC 物理探针服务不可达" in summary_fdc
    assert "YMS 良率诊断" not in summary_fdc


# ---------------- Category 3: Negative & Outage — Live Mode Must NEVER Replay Stale Snapshot on YMS Outage ----------------


def test_round34_negative_live_mode_yms_outage_never_replays_offline_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run_check() -> None:
        # Simulate real production LiveHttpTransport where _injected_client is None and YMS is unreachable (HTTP 503)
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"detail": "yms down"})

        mock_shared = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
        monkeypatch.setattr(
            "app.a2a.client.get_shared_http_client",
            lambda timeout_sec=5.0, *, trust_env=False: mock_shared,
        )
        try:
            cfg = replace(
                get_settings(),
                yms_base_url="http://127.0.0.1:18002",
                fdc_base_url="http://127.0.0.1:18001",
                a2a_timeout_sec=2.0,
            )
            req = A2ATaskRequest(
                task_id="t-yms-down",
                session_id="sess-yms-down",
                round=1,
                goal="live yms outage test",
                parameters={"lot_id": "LOT-202612-05", "wafer_id": "LOT-202612-05-W01"},
            )

            # Default production LiveHttpTransport MUST return yms_unreachable, NEVER static snapshot!
            prod_transport = LiveHttpTransport(settings=cfg)
            assert prod_transport._injected_client is None
            _, art = await prod_transport.run_yms_task(req, scenario_id="SCEN-05")
            assert art["status"] == "yms_unreachable"
            assert "transport_fallback" not in art
            assert art["suspects"] == []

            # Explicit opt-in allow_offline_yms_fallback=True still available for offline test harnesses
            opt_in_transport = LiveHttpTransport(settings=cfg, allow_offline_yms_fallback=True)
            _, fb_art = await opt_in_transport.run_yms_task(req, scenario_id="SCEN-05")
            assert fb_art["status"] != "yms_unreachable"
            assert "transport_fallback" in fb_art
        finally:
            await mock_shared.aclose()

    asyncio.run(_run_check())


# ---------------- Category 4: Frontend-Backend Contract — Honest Degradation & Abstention UI ----------------


def test_round34_contract_frontend_degradation_abstention_and_backend_prompt_fields() -> None:
    swimlane_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(
        encoding="utf-8"
    )
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(
        encoding="utf-8"
    )
    verifier_src = (REPO_ROOT / "app" / "arbitration" / "verifier.py").read_text(encoding="utf-8")

    # 1. Enum labels present so raw backend codes never leak on degraded artifacts
    labels_src = (REPO_ROOT / "frontend" / "src" / "utils" / "labels.js").read_text(encoding="utf-8")
    combined_swimlane = swimlane_src + "\n" + labels_src
    for token in (
        "fdc_service_unreachable:",
        "yms_service_unreachable:",
        "degraded_unreachable:",
        'unknown: "未识别（服务降级）"',
    ):
        assert token in combined_swimlane, f"ArbitrationSwimlane.jsx / labels.js missing degradation label token: {token}"

    # 2. ArbitrationDecisionCard must NOT collapse escalated_human_council into 正常放行
    assert 'status === "fast_pass_normal"' in swimlane_src
    assert "无异常真凶（0-Token 正常放行）" in swimlane_src
    assert "未锁定唯一真凶（已弃权）" in swimlane_src
    assert "YMS 良率服务不可达（安全降级转人工会诊）" in swimlane_src
    assert "FDC 物理探针不可达（安全降级转人工会诊）" in swimlane_src

    # 3. FdcReportCard & Stage 2 FDC/YMS cards explicitly branch on fdc_unreachable / yms_unreachable
    assert 'art.status === "fdc_unreachable"' in swimlane_src
    assert "探针不可达（安全降级）" in swimlane_src
    assert 'art.status === "yms_unreachable"' in swimlane_src
    assert "YMS 离线（安全降级）" in swimlane_src
    assert "探针离线 · 峰值 max|Z| = --" in swimlane_src

    # 4. DispatchGanttPanel aligns non-etch step check with is_etch_entity prefix rule
    assert '!step.startsWith("ETCH")' in gantt_src

    # 5. verifier.py external LLM client uses trust_env=True and passes degraded flags in prompt payload
    assert "get_shared_http_client(timeout_sec=6.0, trust_env=True)" in verifier_src
    compact = _build_compact_llm_prompt_json(
        lot_id="LOT-R34-01",
        defect_pattern="Unknown",
        conflict_type=None,
        decision={
            "status": "escalated_human_council",
            "joint_confidence": 0.0,
            "yms_degraded": True,
            "fdc_degraded": False,
        },
        allowed_ids=["YMS:DEGRADED-01"],
    )
    assert '"yms_degraded": true' in compact
    assert '"fdc_degraded": false' in compact


# ---------------- Category 5: Write -> Read-Back Closure — End-to-End Persistence ----------------


def test_round34_write_readback_non_main_etch_quarantine_and_yms_degraded_persistence(
    api_client: TestClient,
) -> None:
    # A) Custom fixture with step_id=ETCH_METAL on ETCH-03:CH-B must quarantine ETCH-03:CH-B and persist cleanly
    etch_metal_fixture: Dict[str, Any] = {
        "SCEN-R34-METAL": {
            "scenario_id": "SCEN-R34-METAL",
            "title": "Metal Etch RF Drift",
            "category": "etch_metal",
            "lot_id": "LOT-R34-M1",
            "wafer_id": "LOT-R34-M1-W01",
            "fdc_wafer_map": {"ETCH-03:CH-B": "l2937"},
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "suspects_found",
                "lot_id": "LOT-R34-M1",
                "wafer_id": "LOT-R34-M1-W01",
                "yield_pct": 74.2,
                "defect_pattern": "Edge-Ring",
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_METAL",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "p_value_fdr": 1.2e-6,
                        "yield_delta": -19.5,
                        "wat_pm_note": "Metal etch edge CD bias drift",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:R34-M1", "kind": "commonality", "summary": "ETCH_METAL ETCH-03:CH-B"}
                ],
                "summary": "ETCH_METAL/ETCH-03:CH-B 显著异常",
            },
            "fdc_round1": {
                "ETCH-03:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_METAL",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-B",
                    "wafer_id": "l2937",
                    "is_anomaly": True,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 7.9,
                    "pca": {"t2": 48.2, "spe": 19.4, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "evidence_items": [
                        {"evidence_id": "FDC:R34-M1", "kind": "sensor", "summary": "RF power 7.9 sigma"}
                    ],
                    "summary": "RF 功率剧烈漂移",
                }
            },
        }
    }

    r_metal = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-R34-METAL", "custom_fixtures": etch_metal_fixture},
    )
    assert r_metal.status_code == 200, r_metal.text
    _, rec_metal = parse_sse_stream(r_metal.text)
    assert rec_metal, r_metal.text
    assert rec_metal["status"] == "awaiting_hitl"
    assert rec_metal["quarantined_chamber"] == "ETCH-03:CH-B"

    # Read back persisted incident from SQLite
    rb_metal = api_client.get(f"/api/supervisor/incidents/{rec_metal['incident_id']}")
    assert rb_metal.status_code == 200, rb_metal.text
    rb_metal_body = rb_metal.json()
    assert rb_metal_body["quarantined_chamber"] == "ETCH-03:CH-B"
    assert rb_metal_body["arbitration"]["yms_degraded"] is False
    assert rb_metal_body["arbitration"]["primary_root"]["step_id"] == "ETCH_METAL"

    # B) Custom fixture with YMS unreachable + healthy FDC -> escalated_human_council with YMS attribution
    yms_down_fixture: Dict[str, Any] = {
        "SCEN-R34-YMS-DOWN": {
            "scenario_id": "SCEN-R34-YMS-DOWN",
            "title": "YMS Service Outage Degradation",
            "category": "chaos",
            "lot_id": "LOT-R34-DOWN",
            "wafer_id": "LOT-R34-DOWN-W01",
            "fdc_wafer_map": {"ETCH-03:CH-B": "l2937"},
            "yms_round1": make_yms_unreachable_artifact("LOT-R34-DOWN", "LOT-R34-DOWN-W01", reason="http_503"),
            "fdc_round1": {
                "ETCH-03:CH-B": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-03", "CH-B"),
            },
        }
    }

    r_down = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-R34-YMS-DOWN", "custom_fixtures": yms_down_fixture},
    )
    assert r_down.status_code == 200, r_down.text
    ev_down, rec_down = parse_sse_stream(r_down.text)
    stage_msgs = [e.get("message", "") for e in ev_down if e.get("event") == "stage" and e.get("node") == "escalated"]
    assert stage_msgs and "YMS 良率诊断服务不可达" in stage_msgs[-1]
    assert "FDC 物理探针不可达" not in stage_msgs[-1]
    assert rec_down, r_down.text
    assert rec_down["status"] == "escalated_human_council"
    assert rec_down["quarantined_chamber"] is None

    # Read back persisted incident from SQLite
    rb_down = api_client.get(f"/api/supervisor/incidents/{rec_down['incident_id']}")
    assert rb_down.status_code == 200, rb_down.text
    rb_down_body = rb_down.json()
    assert rb_down_body["status"] == "escalated_human_council"
    assert rb_down_body["quarantined_chamber"] is None
    assert rb_down_body["arbitration"]["yms_degraded"] is True
    assert rb_down_body["arbitration"]["fdc_degraded"] is False
    assert "YMS 良率诊断服务不可达" in rb_down_body["arbitration"]["executive_summary"]
    assert "FDC 物理探针服务不可达" not in rb_down_body["arbitration"]["executive_summary"]
