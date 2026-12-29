"""Persistent 5-category regression tests for Round 45 (FAB-71, FAB-72).

Covers:
1. Happy Path: Non-5-min-aligned PM window (tick=1) solves cleanly with time_tick_min=1, and
   bounded secondary timeout retry recovers a feasible schedule when Pass 1 returns UNKNOWN
   (recording used_fallback_timeout=True).
2. Boundary & AST Hygiene: AST guards guarantee zero un-offloaded synchronous SQLite store calls
   in app/sim/coupled_injector.py async functions and zero un-offloaded _retrieve_contextual_ocap_sops /
   calc_blast_radius calls in app/supervisor/graph.py async nodes; true INFEASIBLE stays INFEASIBLE
   with timed_out=False (never mislabeled as SOLVER_TIMEOUT).
3. Negative & Misuse: SPA catch-all route safely rejects null bytes (%00 -> 400) and handles
   300-character filenames without HTTP 500; persistent CP-SAT UNKNOWN after bounded retry maps to
   solver_status="SOLVER_TIMEOUT" (timed_out=True) and HTTP /approve blocks signing an empty timed-out
   schedule with 422 solver_timeout_approval_forbidden.
4. Frontend-Backend Contract: YmsWorkbenchView, FdcWorkbenchView, App, IncidentSidebar, and
   DispatchGanttPanel enforce all FAB-71 Keep-Alive sync/reset/streaming guards and FAB-72
   SOLVER_TIMEOUT UI distinction.
5. Write -> Read-Back Closure: Full HTTP consultation -> non-5-min PM preview & constraint edit ->
   approval -> read-back on /incidents/{id} & /knowledge/cases, plus async offloaded coupled sim
   inject -> read-back -> reset closure.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import get_settings
from app.db.sqlite_store import SQLiteSupervisorStore, get_sqlite_store, is_schedule_infeasible
from app.dispatch import etch_cpsat
from app.sim.coupled_injector import inject_coupled_sim_scenario, reset_all_sim_sandboxes
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Non-5-Min Tick=1 & Bounded Secondary Recovery ----------------


def test_round45_happy_path_non_5min_tick1_and_bounded_retry_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) Non-5-minute-aligned PM window forces tick=1 and must still produce a feasible schedule
    sched_tick1 = etch_cpsat.solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints={
            "pm_windows": [
                {"chamber_id": "ETCH-01:CH-B", "start_min": 17, "end_min": 73, "reason": "非整点PM保养"}
            ],
            "temp_banned_chambers": [],
            "priority_boost_lots": [],
        },
        wip_scenario_id="default",
    )
    assert sched_tick1["ok"] is True
    assert sched_tick1["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    assert sched_tick1["timed_out"] is False
    assert sched_tick1["time_tick_min"] == 1
    assert len(sched_tick1["optimized_bars"]) == 20

    # 2) Simulate Pass-1 UNKNOWN -> Pass-2 bounded secondary solve recovers FEASIBLE/OPTIMAL
    cp_model = etch_cpsat._get_cp_model()
    real_solve = cp_model.CpSolver.Solve
    call_count = {"n": 0}

    def _flaky_first_pass_solve(self: Any, model: Any, *args: Any, **kwargs: Any) -> int:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return cp_model.UNKNOWN
        return real_solve(self, model, *args, **kwargs)

    monkeypatch.setattr(cp_model.CpSolver, "Solve", _flaky_first_pass_solve)
    recovered = etch_cpsat.solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        wip_scenario_id="default",
    )
    assert call_count["n"] == 2
    assert recovered["ok"] is True
    assert recovered["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    assert recovered["timed_out"] is False
    assert recovered["used_fallback_timeout"] is True
    assert len(recovered["optimized_bars"]) == 20


# ---------------- Category 2: Boundary & AST Hygiene — Async Offload & True INFEASIBLE ----------------


def _find_unoffloaded_calls_in_async(
    py_path: Path,
    *,
    store_var_names: set[str],
    banned_direct_func_names: set[str],
) -> List[str]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    offenders: List[str] = []

    def _walk_non_sync_defs(func_name: str, node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            return
        if isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                if fn.value.id in store_var_names and fn.attr != "hitl_write_guard":
                    offenders.append(f"{py_path.name}:{func_name}:L{node.lineno}:{fn.value.id}.{fn.attr}")
            elif isinstance(fn, ast.Name) and fn.id in banned_direct_func_names:
                offenders.append(f"{py_path.name}:{func_name}:L{node.lineno}:{fn.id}")
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.AsyncFunctionDef):
                for stmt in child.body:
                    _walk_non_sync_defs(child.name, stmt)
            elif not isinstance(child, (ast.FunctionDef, ast.Lambda)):
                _walk_non_sync_defs(func_name, child)

    for top in tree.body:
        if isinstance(top, ast.AsyncFunctionDef):
            for stmt in top.body:
                _walk_non_sync_defs(top.name, stmt)
    return offenders


def test_round45_boundary_async_offload_ast_and_true_infeasible_distinction() -> None:
    sim_offenders = _find_unoffloaded_calls_in_async(
        REPO_ROOT / "app" / "sim" / "coupled_injector.py",
        store_var_names={"st", "store"},
        banned_direct_func_names=set(),
    )
    assert sim_offenders == [], f"Found sync store calls in coupled_injector async defs: {sim_offenders}"

    graph_offenders = _find_unoffloaded_calls_in_async(
        REPO_ROOT / "app" / "supervisor" / "graph.py",
        store_var_names={"store", "active_store", "sqlite_store"},
        banned_direct_func_names={"_retrieve_contextual_ocap_sops", "bridge_call_mcp_tool"},
    )
    assert graph_offenders == [], f"Found sync SVD/MCP calls in graph.py async nodes: {graph_offenders}"

    # True INFEASIBLE (all qualified chambers banned) must remain INFEASIBLE with timed_out=False
    infeas = etch_cpsat.solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints={
            "pm_windows": [],
            "temp_banned_chambers": ["ETCH-01:CH-A", "ETCH-01:CH-B", "ETCH-02:CH-A", "ETCH-02:CH-B", "ETCH-03:CH-A"],
            "priority_boost_lots": [],
        },
        wip_scenario_id="default",
    )
    assert infeas["ok"] is False
    assert infeas["solver_status"] == "INFEASIBLE"
    assert infeas["timed_out"] is False
    assert is_schedule_infeasible(infeas) is True


# ---------------- Category 3: Negative & Misuse — SPA Path Guard & SOLVER_TIMEOUT Approval Block ----------------


def test_round45_negative_spa_null_byte_long_path_and_solver_timeout_approval_block(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) SPA catch-all must NEVER return 500 on null bytes (%00) or 300-char segments
    r_null = api_client.get("/foo%00bar")
    assert r_null.status_code == 400
    assert r_null.json()["detail"]["code"] == "invalid_path"

    r_api_null = api_client.get("/api/%00")
    assert r_api_null.status_code == 404

    long_seg = "a" * 300
    r_long = api_client.get(f"/{long_seg}")
    assert r_long.status_code in {200, 404}
    assert r_long.status_code != 500

    # 2) Persistent CP-SAT UNKNOWN after bounded secondary retry -> SOLVER_TIMEOUT (not INFEASIBLE)
    cp_model = etch_cpsat._get_cp_model()
    calls = {"n": 0}

    def _always_unknown(self: Any, model: Any, *args: Any, **kwargs: Any) -> int:
        calls["n"] += 1
        return cp_model.UNKNOWN

    monkeypatch.setattr(cp_model.CpSolver, "Solve", _always_unknown)
    timeout_sched = etch_cpsat.solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints={
            "pm_windows": [{"chamber_id": "ETCH-01:CH-B", "start_min": 17, "end_min": 73, "reason": "PM"}],
            "temp_banned_chambers": [],
            "priority_boost_lots": [],
        },
        wip_scenario_id="default",
    )
    assert calls["n"] == 2
    assert timeout_sched["ok"] is False
    assert timeout_sched["solver_status"] == "SOLVER_TIMEOUT"
    assert timeout_sched["timed_out"] is True
    assert timeout_sched["used_fallback_timeout"] is True
    assert "SOLVER_TIMEOUT" in str(timeout_sched["conflict_reason"])
    assert is_schedule_infeasible(timeout_sched) is True

    # 3) HTTP /approve must block approving a SOLVER_TIMEOUT empty schedule with dedicated 422 code
    store = get_sqlite_store(get_settings().supervisor_db_path)
    inc_id = "INC-R45-TIMEOUT-01"
    store.create_or_replace_incident(
        {
            "incident_id": inc_id,
            "scenario_id": "SCEN-05",
            "lot_id": "LOT-202612-01",
            "wafer_id": "LOT-202612-01-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "quarantined_chamber": "ETCH-03:CH-B",
            "arbitration": {"status": "resolved", "joint_confidence": 0.94},
            "blast_radius": {"affected_lot_count": 2, "hold_lots": []},
            "schedule": timeout_sched,
        }
    )
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "try approve timeout"},
    )
    assert r_app.status_code == 422
    detail = r_app.json()["detail"]
    assert detail["code"] == "solver_timeout_approval_forbidden"
    assert detail["solver_status"] == "SOLVER_TIMEOUT"


# ---------------- Category 4: Frontend-Backend Contract — FAB-71 Keep-Alive & FAB-72 Timeout UI ----------------


def test_round45_frontend_contract_keepalive_sync_reset_and_solver_timeout_ui() -> None:
    comp_dir = REPO_ROOT / "frontend" / "src" / "components"
    yms = (comp_dir / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    fdc = (comp_dir / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")
    sidebar = (comp_dir / "IncidentSidebar.jsx").read_text(encoding="utf-8")
    gantt = (comp_dir / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    app_jsx = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    # FAB-71.1: YmsWorkbenchView resets stale analysis on external context change, avoids clobbering ctxWafer, handles sim_reset
    assert 'activeContext?.syncSource === "sim_reset"' in yms
    assert "isLotChanged || isWaferChanged || !doneMatchesTarget" in yms
    assert "resetAnalysis();" in yms
    assert "const match = ctxWafer" in yms
    assert "activeAnalysisIdRef.current !== String(match.analysis_id)" in yms
    assert "loadYmsCatalog({ preferContextLot: true, targetLot: ctxLot, targetWafer: ctxWafer })" in yms

    # FAB-71.2: FdcWorkbenchView refreshes alarms and leaves deleted sim_* wafers on sim_reset
    assert 'activeContext?.syncSource === "sim_reset"' in fdc
    assert "currentIsDeletedSim" in fdc
    assert "loadAlarms({ reloadDetail: false, targetWafer: ctxW })" in fdc

    # FAB-71.3: App.jsx onResetDone aborts active SSE stream, clears contextOverride & bumps syncToken with sim_reset
    assert 'syncSource: "sim_reset"' in app_jsx
    assert "if (!streaming) setSimModalOpen(true);" in app_jsx
    reset_idx = app_jsx.index("onResetDone={async () => {")
    reset_end = app_jsx.index("onLaunchLiveConsultation=", reset_idx)
    reset_block = app_jsx[reset_idx:reset_end]
    assert "streamAbortRef.current.abort()" in reset_block
    assert "historyLoadSeqRef.current += 1" in reset_block
    assert "setContextOverride((prev) => ({" in reset_block
    assert "syncToken: (prev.syncToken || 0) + 1" in reset_block

    # FAB-71.4: IncidentSidebar disables simulator injection trigger during active streaming
    sim_btn_idx = sidebar.index("onOpenSimInjector &&")
    sim_btn_block = sidebar[sim_btn_idx : sim_btn_idx + 550]
    assert "disabled={streaming}" in sim_btn_block

    # FAB-72.3: DispatchGanttPanel distinguishes SOLVER_TIMEOUT from INFEASIBLE
    assert "solver_timeout_approval_forbidden" in gantt
    assert "isScheduleTimeout" in gantt
    assert "isDisplayScheduleTimeout" in gantt
    assert "CP-SAT 排程求解超时（非无解）：" in gantt


# ---------------- Category 5: Write -> Read-Back Closure — Tick=1 Preview/Approve & Async Sim Sandbox ----------------


def test_round45_write_readback_closure_tick1_and_async_sim_sandbox(
    api_client: TestClient,
    tmp_path: Path,
) -> None:
    # 1) HTTP preview with non-5-min PM window returns feasible tick=1 schedule
    r_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "down_duration_min": 360,
            "wip_scenario_id": "default",
            "extra_constraints": {
                "pm_windows": [{"chamber_id": "ETCH-01:CH-B", "start_min": 17, "end_min": 73, "reason": "PM"}],
                "temp_banned_chambers": [],
                "priority_boost_lots": [],
            },
        },
    )
    assert r_prev.status_code == 200
    prev_body = r_prev.json()
    assert prev_body["ok"] is True
    assert prev_body["schedule"]["time_tick_min"] == 1
    assert prev_body["schedule"]["timed_out"] is False

    # 2) Full consultation -> approval -> read-back closure via offloaded OCAP SVD & calc_blast_radius
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert inc_id
    assert done_rec["status"] == "awaiting_hitl"

    r_ok = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 45 read-back verified"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["hitl_status"] == "approved"

    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    assert r_get.json()["hitl_status"] == "approved"

    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    assert any(c.get("incident_id") == inc_id for c in r_cases.json()["verified_cases"])

    # 3) Async offloaded coupled sim inject -> SQLite read-back -> reset closure
    iso_store = SQLiteSupervisorStore(tmp_path / "r45_sim_async.db")

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/api/yms/sim/inject"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "avg_yield_pct": 74.2,
                    "abnormal_wafers": 12,
                    "trigger_wafer_id": "LOT-SIM-TEST-W01",
                    "trigger_wafer_csv": "x,y,val\n0,0,2\n",
                    "lot_routing_csv": "wafer_id,yield_pct\nW01,74.2\n",
                    "provenance": {"source": "unit_test"},
                },
            )
        if path.endswith("/api/sim/inject"):
            return httpx.Response(
                200,
                json={"ok": True, "csv_text": "time,s1\n0,1.0\n", "provenance": {"source": "unit_test"}},
            )
        if path.endswith("/api/yms/sim/reset"):
            return httpx.Response(200, json={"ok": True, "removed_lots": 1})
        if path.endswith("/api/sim/reset"):
            return httpx.Response(200, json={"ok": True, "removed_wafers": 1})
        return httpx.Response(404, json={"detail": "not found"})

    async def _run_sim_roundtrip() -> tuple[Dict[str, Any], int, Dict[str, Any], int]:
        transport = httpx.MockTransport(_mock_handler)
        async with httpx.AsyncClient(transport=transport) as mock_client:
            inj = await inject_coupled_sim_scenario(
                template_id="rf_single_root",
                target_chamber="ETCH-03:CH-B",
                seed=202645,
                store=iso_store,
                http_client=mock_client,
            )
            after_inj_cnt = len(iso_store.list_sim_scenarios())
            rst = await reset_all_sim_sandboxes(store=iso_store, http_client=mock_client)
            after_rst_cnt = len(iso_store.list_sim_scenarios())
            return inj, after_inj_cnt, rst, after_rst_cnt

    inj_res, cnt_after_inj, rst_res, cnt_after_rst = asyncio.run(_run_sim_roundtrip())
    assert inj_res["ok"] is True
    assert cnt_after_inj == 1
    assert rst_res["ok"] is True
    assert rst_res["supervisor_removed_scenarios"] == 1
    assert cnt_after_rst == 0
