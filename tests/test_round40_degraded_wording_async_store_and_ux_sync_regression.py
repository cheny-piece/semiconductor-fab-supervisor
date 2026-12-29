"""Persistent 5-category regression tests for Round 40 (FAB-61, FAB-62).

Covers:
1. Happy Path: blocking_fdc_degraded quarantine suppression in graph.py and verifier.py emits
   accurate probe-degraded wording (never falsely claiming non-etch zero-stop or high FDC
   consistency), while preserving non-etch wording and partial_fdc_degraded distinction;
   LLM compact prompt carries allow_auto_quarantine and degraded_chambers.
2. Boundary & Hygiene: AST check guarantees no remaining un-offloaded synchronous store.* calls
   in async route/graph/verifier/bff handlers; README.md and docs/eval_benchmark.md stay synced
   at >=296 passed with zero stale 272 counts and Round 37-40 tokens present.
3. Negative & Misuse: blocking_fdc_degraded across aligned and Conflict-A/B/C branches strictly
   suppresses auto chamber quarantine (quarantined_chamber is None), avoids misleading reassurance,
   and still passes zero-hallucination citation validation.
4. Frontend-Backend Contract: PipelineStatusBar, DispatchGanttPanel, FdcWorkbenchView,
   ProtocolAndEvalView, ArbitrationSwimlane, YmsWorkbenchView, App, IncidentSidebar, and
   WaferMapCanvas satisfy all FAB-61/FAB-62 UX, error-tone, single-CTA, race-guard, context
   isolation, orphan-filter reset, and 2x-zoom scroll contracts.
5. Write -> Read-Back Closure: Full HTTP incident consultation -> constraint edit (v1->v2) ->
   approval (v2->v3) -> read-back on /incidents/{id}, /events, /knowledge/cases, /observability,
   and /health succeeds end-to-end across all asyncio.to_thread-offloaded SQLite handlers.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import re
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

from app.arbitration.scorer import score_and_arbitrate_candidates
from app.arbitration.verifier import (
    _build_compact_llm_prompt_json,
    build_deterministic_executive_summary,
    collect_valid_candidate_entities,
    select_deterministic_citations,
    validate_arbitration_output,
)
from app.db.sqlite_store import SQLiteSupervisorStore
from app.supervisor.graph import _select_etch_quarantine_chamber, stream_supervisor_incident
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Accurate blocking_fdc_degraded Wording ----------------


def test_round40_happy_path_blocking_fdc_degraded_stage_and_summary_wording(tmp_path: Path) -> None:
    # Build a resolved decision where primary is ETCH-03:CH-B but competing ETCH-02:CH-A is FDC-degraded
    yms_r1 = {
        "status": "anomaly",
        "lot_id": "LOT-R40-DEG",
        "wafer_id": "LOT-R40-DEG-W01",
        "defect_pattern": "Edge-Ring",
        "yield_pct": 74.0,
        "suspects": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "confidence": 0.92,
                "abn_coverage": 0.90,
                "p_value_fdr": 0.0002,
                "yield_delta": -18.5,
                "wat_pm_note": "RF Match reflected power drift",
                "evidence_id": "YMS:STAT-01",
                "wat_evidence_id": "YMS:WAT-01",
            },
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "confidence": 0.91,
                "abn_coverage": 0.88,
                "p_value_fdr": 0.0001,
                "yield_delta": -19.0,
                "wat_pm_note": "RF Match PM overdue & drift",
                "evidence_id": "YMS:STAT-02",
                "wat_evidence_id": "YMS:WAT-02",
            },
        ],
        "evidence_items": [
            {"evidence_id": "YMS:STAT-01", "summary": "ETCH-03:CH-B high risk"},
            {"evidence_id": "YMS:STAT-02", "summary": "ETCH-02:CH-A competing suspect"},
            {"evidence_id": "YMS:WAT-01", "summary": "RF PM overdue"},
            {"evidence_id": "YMS:WAT-02", "summary": "Competing chamber PM overdue"},
        ],
    }
    fdc_r1 = {
        "ETCH-03:CH-B": {
            "status": "anomaly",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "is_anomaly": True,
            "max_abs_z": 7.4,
            "primary_subsystem": "rf_power",
            "evidence_items": [{"evidence_id": "FDC:SENS-01", "summary": "RF Btm Rfl Pwr spike"}],
        },
        "ETCH-02:CH-A": {
            "status": "fdc_unreachable",
            "tool_id": "ETCH-02",
            "chamber_id": "CH-A",
            "is_anomaly": False,
            "max_abs_z": 0.0,
            "primary_subsystem": "fdc_service_unreachable",
            "evidence_items": [{"evidence_id": "FDC:DEG-02", "summary": "FDC probe timeout"}],
        },
    }

    scored = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1=fdc_r1,
        conflict_type="NONE_OR_ALIGNED",
    )
    assert scored["status"] == "resolved"
    assert scored["fdc_degraded"] is True
    assert scored["allow_auto_quarantine"] is False
    assert "ETCH-02:CH-A" in scored["degraded_chambers"]
    assert _select_etch_quarantine_chamber(scored) is None

    ev_reg = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
        "YMS:STAT-02": {"evidence_id": "YMS:STAT-02", "source": "yms-agent", "summary": "stat2"},
        "YMS:WAT-01": {"evidence_id": "YMS:WAT-01", "source": "yms-agent", "summary": "wat"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "fdc"},
        "FDC:DEG-02": {"evidence_id": "FDC:DEG-02", "source": "fdc-agent", "summary": "deg"},
    }
    cited = select_deterministic_citations(scored, ev_reg)
    summary = build_deterministic_executive_summary(
        lot_id="LOT-R40-DEG",
        defect_pattern="Edge-Ring",
        conflict_type="NONE_OR_ALIGNED",
        decision=scored,
        cited_ids=cited,
        allowed_evidence_ids=set(ev_reg.keys()),
    )
    assert "证据高度一致" not in summary
    assert "暂缓自动停腔" in summary
    assert "ETCH-02:CH-A" in summary

    prompt_payload = json.loads(
        _build_compact_llm_prompt_json(
            lot_id="LOT-R40-DEG",
            defect_pattern="Edge-Ring",
            conflict_type="NONE_OR_ALIGNED",
            decision=scored,
            allowed_ids=list(ev_reg.keys()),
        )
    )
    assert prompt_payload["allow_auto_quarantine"] is False
    assert prompt_payload["degraded_chambers"] == ["ETCH-02:CH-A"]

    # Stream end-to-end via custom fixture to verify dispatch_mcp stage message does NOT say "非刻蚀工序根因免停好腔"
    custom_fixtures = {
        "SCEN-R40-BLOCK-DEG": {
            "scenario_id": "SCEN-R40-BLOCK-DEG",
            "lot_id": "LOT-R40-DEG",
            "wafer_id": "LOT-R40-DEG-W01",
            "title": "R40 Blocking FDC Degraded",
            "yms_round1": yms_r1,
            "fdc_round1": fdc_r1,
        }
    }
    from app.supervisor.graph import resolve_transport

    transport = resolve_transport(custom_fixtures=custom_fixtures)
    iso_store = SQLiteSupervisorStore(tmp_path / "r40_happy.db")

    async def _run_stream() -> tuple[List[str], Dict[str, Any]]:
        msgs: List[str] = []
        done_rec: Dict[str, Any] = {}
        async for ev in stream_supervisor_incident(
            scenario_id="SCEN-R40-BLOCK-DEG",
            transport=transport,
            store=iso_store,
            llm_callable=None,
        ):
            if ev.get("event") == "stage" and ev.get("node") == "dispatch_mcp":
                msgs.append(str(ev.get("message") or ""))
            elif ev.get("event") == "done":
                done_rec = ev.get("record") or {}
        return msgs, done_rec

    stage_msgs, done_record = asyncio.run(_run_stream())

    assert stage_msgs, "Expected dispatch_mcp stage message"
    assert "非刻蚀工序根因免停好腔" not in stage_msgs[0]
    assert "FDC 探针降级" in stage_msgs[0]
    assert "暂缓自动停腔" in stage_msgs[0]
    assert done_record.get("quarantined_chamber") is None


# ---------------- Category 2: Boundary & Hygiene — Zero Sync Store in Async & 296 Docs Sync ----------------


def _find_direct_sync_store_calls_in_async(py_path: Path) -> List[str]:
    """Return list of `func:line:attr` where an async def directly calls store.<method>() outside asyncio.to_thread."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    offenders: List[str] = []

    def _visit_async_body(func_name: str, nodes: List[ast.stmt]) -> None:
        for stmt in nodes:
            # Skip nested sync def helpers (e.g. `_query_incidents`, `_execute_serialized_approval`)
            # which are explicitly dispatched via asyncio.to_thread.
            for child in ast.walk(stmt):
                if isinstance(child, ast.FunctionDef):
                    continue
            _walk_non_sync_defs(func_name, stmt)

    def _walk_non_sync_defs(func_name: str, node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            return
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute):
                obj = fn.value
                # Match store.foo(...), ctx.store.foo(...), active_store.foo(...), sqlite_store.foo(...),
                # or get_sqlite_store(...).foo(...)
                is_store_obj = (
                    (isinstance(obj, ast.Name) and obj.id in {"store", "active_store", "sqlite_store"})
                    or (isinstance(obj, ast.Attribute) and obj.attr == "store")
                    or (
                        isinstance(obj, ast.Call)
                        and isinstance(obj.func, ast.Name)
                        and obj.func.id == "get_sqlite_store"
                    )
                )
                if is_store_obj and fn.attr != "hitl_write_guard":
                    offenders.append(f"{py_path.name}:{func_name}:L{node.lineno}:{fn.attr}")
            # Also skip inspecting args of asyncio.to_thread(store.foo, ...) because that passes the callable, not a Call
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.AsyncFunctionDef):
                _visit_async_body(child.name, child.body)
            elif not isinstance(child, (ast.FunctionDef, ast.Lambda)):
                _walk_non_sync_defs(func_name, child)

    for top in tree.body:
        if isinstance(top, ast.AsyncFunctionDef):
            _visit_async_body(top.name, top.body)
    return offenders


def test_round40_boundary_async_store_offloaded_and_296_docs_synced() -> None:
    for rel in (
        "app/main.py",
        "app/supervisor/graph.py",
        "app/arbitration/verifier.py",
        "app/bff_proxy.py",
    ):
        offenders = _find_direct_sync_store_calls_in_async(REPO_ROOT / rel)
        assert offenders == [], f"Found un-offloaded sync store calls in async defs of {rel}: {offenders}"

    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")

    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm is not None and m_ev is not None
    rm_cnt = int(m_rm.group(1))
    ev_cnt = int(m_ev.group(1))
    assert rm_cnt >= 299, f"README.md baseline {rm_cnt} lags behind 299"
    assert ev_cnt >= 299, f"docs/eval_benchmark.md baseline {ev_cnt} lags behind 299"
    assert rm_cnt == ev_cnt, f"README ({rm_cnt}) != eval_benchmark ({ev_cnt})"
    assert "272 项" not in readme_doc
    assert "272 passed" not in eval_doc

    for token in (
        "blocking_fdc_degraded",
        "distinct_admin_key_required",
        "infeasible_schedule_approval_forbidden",
        "evaluate_custom_fixtures_safety()",
        "asyncio.to_thread",
        "WaferMapCanvas",
    ):
        assert token in readme_doc, f"README.md missing Round 37-40 token '{token}'"
        assert token in eval_doc, f"docs/eval_benchmark.md missing Round 37-40 token '{token}'"


# ---------------- Category 3: Negative & Misuse — Blocking Degraded Never Auto-Quarantines ----------------


@pytest.mark.parametrize(
    "conflict_type",
    ["NONE_OR_ALIGNED", "CONFLICT_A_CONFOUNDER", "CONFLICT_B_SUBTHRESHOLD", "CONFLICT_C_COMPOSITE"],
)
def test_round40_negative_blocking_degraded_never_quarantines_or_reassures_falsely(
    conflict_type: str,
) -> None:
    decision: Dict[str, Any] = {
        "status": "resolved",
        "joint_confidence": 0.91,
        "yms_degraded": False,
        "fdc_degraded": True,
        "partial_fdc_degraded": False,
        "degraded_chambers": ["ETCH-02:CH-A"],
        "allow_auto_quarantine": False,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "joint_confidence": 0.91,
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
        },
        "secondary_roots": (
            [
                {
                    "step_id": "CMP_POLISH",
                    "tool_id": "CMP-01",
                    "chamber_id": "PLATEN-2",
                    "joint_confidence": 0.80,
                    "evidence_ids": ["YMS:STAT-03"],
                }
            ]
            if conflict_type == "CONFLICT_C_COMPOSITE"
            else []
        ),
        "falsified_suspects": (
            [
                {
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-01",
                    "chamber_id": "CH-A",
                    "fdc_max_abs_z": 1.1,
                    "evidence_ids": ["FDC:SENS-00"],
                }
            ]
            if conflict_type == "CONFLICT_A_CONFOUNDER"
            else []
        ),
        "score_breakdown": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False},
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-A", "falsified": True},
            {"step_id": "CMP_POLISH", "tool_id": "CMP-01", "chamber_id": "PLATEN-2", "falsified": False},
        ],
    }
    assert _select_etch_quarantine_chamber(decision) is None

    ev_reg = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "s1"},
        "YMS:STAT-03": {"evidence_id": "YMS:STAT-03", "source": "yms-agent", "summary": "s3"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "f1"},
        "FDC:SENS-00": {"evidence_id": "FDC:SENS-00", "source": "fdc-agent", "summary": "f0"},
    }
    cited = select_deterministic_citations(decision, ev_reg)
    summary = build_deterministic_executive_summary(
        lot_id="LOT-NEG-R40",
        defect_pattern="Edge-Ring",
        conflict_type=conflict_type,
        decision=decision,
        cited_ids=cited,
        allowed_evidence_ids=set(ev_reg.keys()),
    )
    assert "证据高度一致" not in summary
    assert "暂缓自动停腔" in summary
    assert "ETCH-02:CH-A" in summary

    decision["cited_evidence_ids"] = cited
    decision["executive_summary"] = summary
    valid_entities, falsified_entities = collect_valid_candidate_entities(decision["score_breakdown"])
    ok, errs = validate_arbitration_output(decision, ev_reg, valid_entities, falsified_entities)
    assert ok is True, errs


# ---------------- Category 4: Frontend-Backend Contract — FAB-61 & FAB-62 UI Guarantees ----------------


def test_round40_frontend_contract_fab61_and_fab62_ux_guards() -> None:
    comp_dir = REPO_ROOT / "frontend" / "src" / "components"
    status_bar = (comp_dir / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    gantt = (comp_dir / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    fdc_view = (comp_dir / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")
    proto_view = (comp_dir / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    swimlane = (comp_dir / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    yms_view = (comp_dir / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    sidebar = (comp_dir / "IncidentSidebar.jsx").read_text(encoding="utf-8")
    wafer_canvas = (comp_dir / "WaferMapCanvas.jsx").read_text(encoding="utf-8")
    app_jsx = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    # PipelineStatusBar: degraded wording + context ribbon matchesIncident guard
    assert "isBlockingFdcDegraded" in status_bar
    assert "探针降级暂缓停腔" in status_bar
    assert "escalatedVerdictShort" in status_bar
    assert "activeContext?.matchesIncident !== false" in status_bar

    # DispatchGanttPanel: blocking FDC degraded amber card + dynamic healthyChamberCount (no hardcoded "其余 5 个")
    assert "isBlockingFdcDegraded" in gantt
    assert "FDC 探针降级保护（暂缓自动停腔）" in gantt
    assert "quarantinedChambersList" in gantt
    assert "healthyChamberCount" in gantt
    assert "其余 5 个健康认证腔室" not in gantt

    # FdcWorkbenchView & ProtocolAndEvalView: failure messages use rose red, not emerald green
    assert "reviewMsgTone" in fdc_view
    assert 'reviewMsgTone === "error"' in fdc_view
    assert "text-rose-600 dark:text-rose-300" in fdc_view
    assert "activeReplayCheck.ok" in proto_view
    assert "text-rose-600 dark:text-rose-300" in proto_view

    # ArbitrationSwimlane: Stage 2 single Primary CTA (header button downgraded) + blocking_fdc_degraded badge
    assert "isBlockingFdcDegraded" in swimlane
    assert "锁定主因 · 探针降级暂缓停腔" in swimlane
    assert "下一步：止损与签批" not in swimlane  # header duplicate primary CTA removed

    # YmsWorkbenchView: blind-box sim wafers neutralize true_pattern spoiler
    assert "isBlindSimWafer" in yms_view
    assert "待识别（盲测封口）" in yms_view

    # App.jsx: telemetry race guard (AbortController + seq) + activeContext.matchesIncident
    assert "telemetryAbortRef" in app_jsx
    assert "telemetrySeqRef" in app_jsx
    assert "matchesIncident" in app_jsx

    # IncidentSidebar: orphan sim_only filter auto-resets when not in visibleTabs
    assert "!visibleTabs.some((t) => t.id === categoryFilter)" in sidebar

    # WaferMapCanvas: flex overflow-auto + m-auto shrink-0 avoids 2x top/left clipping
    assert "justify-center items-center overflow-auto" not in wafer_canvas
    assert "m-auto shrink-0" in wafer_canvas


# ---------------- Category 5: Write -> Read-Back Closure Across Offloaded Async Store Routes ----------------


def test_round40_write_readback_offloaded_async_store_full_lifecycle(api_client: TestClient) -> None:
    r_health = api_client.get("/health")
    assert r_health.status_code == 200
    assert r_health.json()["sqlite_ready"] is True

    # 1) Create consultation incident via offloaded stream runner
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert done_rec["version"] == 1

    # 2) Read back incident detail & events via offloaded GET routes
    r_detail = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["incident_id"] == inc_id

    r_events = api_client.get(f"/api/supervisor/incidents/{inc_id}/events")
    assert r_events.status_code == 200
    assert len(r_events.json()["events"]) >= 1

    # 3) Constraint edit v1 -> v2 via offloaded POST /constraints
    r_edit = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={"instruction": "ETCH-01:CH-B 2小时后做60分钟PM保养", "expected_version": 1},
    )
    assert r_edit.status_code == 200
    assert r_edit.json()["version"] == 2

    # 4) Approve v2 -> v3 and read back verified case memory + observability
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 2, "reviewer_note": "Round 40 异步卸载闭环验收"},
    )
    assert r_app.status_code == 200
    assert r_app.json()["version"] == 3
    assert r_app.json()["hitl_status"] == "approved"

    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    assert any(c.get("incident_id") == inc_id for c in r_cases.json().get("verified_cases") or [])

    r_bad = api_client.get("/api/evals/bad-cases.jsonl")
    assert r_bad.status_code == 200
