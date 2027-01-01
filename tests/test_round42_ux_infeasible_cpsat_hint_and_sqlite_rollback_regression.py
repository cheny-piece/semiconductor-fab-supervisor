from __future__ import annotations

import ast
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import SQLiteSupervisorStore, _safe_rollback
from app.dispatch.etch_cpsat import (
    _DEFAULT_OHT_CFG,
    _build_warm_start_hints,
    load_etch_cluster_config,
    solve_etch_schedule,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_sse_done(sse_text: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    done_record: Dict[str, Any] = {}
    for block in sse_text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        data_lines = [line[5:].strip() for line in block.split("\n") if line.startswith("data:")]
        if not data_lines:
            continue
        payload = json.loads("\n".join(data_lines))
        events.append(payload)
        if payload.get("event") == "done":
            done_record = payload.get("record") or {}
    return events, done_record


class _BeginImmediateLockedConn:
    """Fake SQLite connection whose BEGIN IMMEDIATE always fails with lock timeout while in_transaction=False."""

    def __init__(self, fail_rollback_if_called: bool = True) -> None:
        self.in_transaction = False
        self.rollback_called = False
        self.closed = False
        self._fail_rollback_if_called = fail_rollback_if_called

    def execute(self, sql: str, params: Any = ()) -> Any:
        upper = sql.strip().upper()
        if upper.startswith("BEGIN"):
            raise sqlite3.OperationalError("database is locked")
        if upper.startswith("ROLLBACK"):
            self.rollback_called = True
            if self._fail_rollback_if_called and not self.in_transaction:
                raise sqlite3.OperationalError("cannot rollback - no transaction is active")
        return None

    def close(self) -> None:
        self.closed = True


# ---------------- Category 1: Happy Path — Warm-Start Hints & CP-SAT / SQLite Normal Flow ----------------


def test_round42_happy_path_cpsat_warm_start_and_sqlite_transactions(tmp_path: Path) -> None:
    for tier in ("default", "peak_congestion", "dual_chamber_down"):
        res = solve_etch_schedule(
            quarantined_chamber="ETCH-03:CH-B",
            down_duration_min=360,
            wip_scenario_id=tier,
        )
        assert res["ok"] is True, (tier, res.get("conflict_reason"))
        assert res["solver_status"] in {"OPTIMAL", "FEASIBLE"}
        assert len(res["optimized_bars"]) >= 20

    store = SQLiteSupervisorStore(tmp_path / "r42_happy.db")
    created = store.create_or_replace_incident(
        {
            "incident_id": "INC-R42-HAPPY",
            "scenario_id": "SCEN-10",
            "lot_id": "LOT-R42",
            "wafer_id": "LOT-R42-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
        }
    )
    assert created["incident_id"] == "INC-R42-HAPPY"
    tok = store.issue_approval_token("INC-R42-HAPPY", expected_version=1, issued_by_role="approver")
    assert store.verify_and_consume_approval_token("INC-R42-HAPPY", tok, expected_version=1) is True
    assert store.verify_and_consume_approval_token("INC-R42-HAPPY", tok, expected_version=1) is False
    assert store.try_consume_llm_quota(daily_limit=5, quota_date="2026-12-29") is True
    store.record_llm_tokens(120, 45, quota_date="2026-12-29")
    quota = store.get_quota_status(daily_limit=5, quota_date="2026-12-29")
    assert quota["used_calls"] == 1
    assert quota["total_tokens"] == 165


# ---------------- Category 2: Boundary & Empty — CP-SAT Fallback Reachability & No Ready-Time Rewind ----------------


def test_round42_boundary_cpsat_warm_start_fallback_reachable_and_empty_when_unfit() -> None:
    cluster_cfg = load_etch_cluster_config()
    setup_matrix = cluster_cfg["setup_matrix_min"]
    priority_weights = cluster_cfg["priority_weights"]

    # Construct a tight 120-min horizon on a single eligible chamber ETCH-01:CH-A with two lots:
    # - L1 (SuperHot, dur=80, rel=0, due=120) placed first at [0, 80]
    # - L2 (Normal, dur=60, rel=0, due=120) CANNOT fit in [80, 140] > 120!
    # Previously, best_ch defaulted to eligible_by_lot[1][0] and best_s defaulted to rel=0,
    # making best_s+dur<=120 vacuously True, fabricating an overlapping [0, 60] hint, rewinding ch_ready_h,
    # and preventing Greedy EDD fallback from ever executing.
    lots = [
        {
            "lot_id": "LOT-TIGHT-1",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "SuperHot",
            "duration_min": 80,
            "release_min": 0,
            "due_min": 120,
            "initial_chamber": "ETCH-01:CH-A",
        },
        {
            "lot_id": "LOT-TIGHT-2",
            "recipe_id": "RCP_ETCH_SI",
            "priority": "Normal",
            "duration_min": 60,
            "release_min": 0,
            "due_min": 120,
            "initial_chamber": "ETCH-01:CH-A",
        },
    ]
    eligible_by_lot = [["ETCH-01:CH-A"], ["ETCH-01:CH-A"]]

    # Case A: Neither priority-first nor baseline_bars fits within horizon_min=120 -> MUST return empty dicts (not fake rel=0!)
    unfit_baseline = [
        {"lot_id": "LOT-TIGHT-1", "chamber_id": "ETCH-01:CH-A", "start_min": 0, "end_min": 80},
        {"lot_id": "LOT-TIGHT-2", "chamber_id": "ETCH-01:CH-A", "start_min": 80, "end_min": 140},
    ]
    h_ch, h_s = _build_warm_start_hints(
        lots=lots,
        eligible_by_lot=eligible_by_lot,
        baseline_blocks=[],
        baseline_bars=unfit_baseline,
        q_deadline_ticks={},
        priority_weights=priority_weights,
        setup_matrix=setup_matrix,
        oht_cfg=_DEFAULT_OHT_CFG,
        setup_clean_penalty_scaled=30,
        reroute_penalty_scaled=15,
        horizon_min=120,
        tick=5,
    )
    assert h_ch == {}
    assert h_s == {}

    # Case B: Priority-first fails to pack all lots, while a valid baseline_bars fits -> Greedy EDD fallback MUST activate!
    feasible_baseline = [
        {"lot_id": "LOT-TIGHT-1", "chamber_id": "ETCH-01:CH-A", "start_min": 0, "end_min": 80},
        {"lot_id": "LOT-TIGHT-2", "chamber_id": "ETCH-01:CH-B", "start_min": 0, "end_min": 60},
    ]
    h_ch_fb, h_s_fb = _build_warm_start_hints(
        lots=lots,
        eligible_by_lot=[["ETCH-01:CH-A"], ["ETCH-01:CH-A", "ETCH-01:CH-B"]],
        baseline_blocks=[{"chamber_id": "ETCH-01:CH-B", "start_min": 0, "end_min": 120, "kind": "pm"}],
        baseline_bars=feasible_baseline,
        q_deadline_ticks={},
        priority_weights=priority_weights,
        setup_matrix=setup_matrix,
        oht_cfg=_DEFAULT_OHT_CFG,
        setup_clean_penalty_scaled=30,
        reroute_penalty_scaled=15,
        horizon_min=120,
        tick=5,
    )
    assert h_ch_fb == {0: "ETCH-01:CH-A", 1: "ETCH-01:CH-B"}
    assert h_s_fb == {0: 0, 1: 0}

    # _safe_rollback on non-transactional connection must never raise
    conn = _BeginImmediateLockedConn(fail_rollback_if_called=True)
    _safe_rollback(conn)  # type: ignore[arg-type]
    assert conn.rollback_called is False


# ---------------- Category 3: Negative & Fail-Safe — SQLite Lock Timeout & Zero Bare ROLLBACK AST ----------------


def test_round42_negative_sqlite_begin_immediate_lock_preserves_failsafe_and_original_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = SQLiteSupervisorStore(tmp_path / "r42_locked.db")

    def _locked_connect() -> _BeginImmediateLockedConn:
        return _BeginImmediateLockedConn(fail_rollback_if_called=True)

    monkeypatch.setattr(store, "_connect", _locked_connect)

    # 1) Fail-safe methods MUST return False / None cleanly (NEVER crash with "cannot rollback - no transaction is active")
    assert store.verify_and_consume_approval_token("INC-1", "APPR-XYZ", expected_version=1) is False
    assert store.try_consume_llm_quota(daily_limit=10, quota_date="2026-12-29") is False
    assert store.record_llm_tokens(100, 50, quota_date="2026-12-29") is None

    # 2) Raising transactional methods MUST propagate the original "database is locked" error (NOT masked by rollback error)
    raising_calls = [
        lambda: store.create_or_replace_incident({"incident_id": "INC-L1"}),
        lambda: store.append_incident_event("INC-L1", 1, "stage", {}),
        lambda: store.delete_incident("INC-L1"),
        lambda: store.issue_approval_token("INC-L1", expected_version=1, issued_by_role="approver"),
        lambda: store.record_audit_event("admin", "test_action", {}),
        lambda: store.reset_daily_quota(actor_role="admin", quota_date="2026-12-29"),
        lambda: store.save_sim_scenario(
            sim_id="SIM-LOCK",
            lot_id="LOT-SIM-LOCK",
            wafer_id="LOT-SIM-LOCK-W01",
            template_id="confounder",
            category="conflict_a_confounder",
            title="t",
            description="d",
            fdc_wafer_map={},
            mes_trackout_rows=[],
            sealed_ground_truth={},
            provenance={},
            raw_bundle_files={},
        ),
        lambda: store.clear_sim_scenarios(),
    ]
    for fn in raising_calls:
        with pytest.raises(sqlite3.OperationalError) as exc_info:
            fn()
        assert "database is locked" in str(exc_info.value).lower()
        assert "no transaction is active" not in str(exc_info.value).lower()


def test_round42_negative_ast_zero_bare_rollback_in_sqlite_store() -> None:
    src_path = REPO_ROOT / "app" / "db" / "sqlite_store.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))

    bare_rollbacks: List[str] = []

    def _visit(node: ast.AST, func_name: str = "<module>") -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_name = node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "execute":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                if "ROLLBACK" in node.args[0].value.upper() and func_name != "_safe_rollback":
                    bare_rollbacks.append(f"{func_name}:L{node.lineno}")
        for child in ast.iter_child_nodes(node):
            _visit(child, func_name)

    _visit(tree)
    assert bare_rollbacks == [], f"Found bare ROLLBACK execute() outside _safe_rollback: {bare_rollbacks}"


# ---------------- Category 4: Frontend-Backend Contract — FAB-65 UX Redlines ----------------


def test_round42_contract_fab65_infeasible_degraded_welcome_and_fdc_cta_hygiene() -> None:
    comp_dir = REPO_ROOT / "frontend" / "src" / "components"
    gantt_src = (comp_dir / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    swim_src = (comp_dir / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    fdc_src = (comp_dir / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")

    # 1) DispatchGanttPanel: infeasible displaySchedule never renders emerald "推荐采用" or "改后 0 批"
    assert "isDisplayScheduleInfeasible" in gantt_src
    assert "当前约束无可行排程（有效排产 0 批 · 禁止签发）" in gantt_src
    assert "改后未生成排程" in gantt_src
    assert "const useAmberDegradedCard = isBlockingFdcDegraded || isEscalated;" in gantt_src

    # 2) ArbitrationSwimlane: Stage 1 welcome stays visible even when errorMsg is set; Stage 2->3 card is state-aware
    assert "{showWelcome && !errorMsg && (" not in swim_src
    assert "const showWelcome = forceWelcome || (cardEvents.length === 0 && !arbitration && !streaming);" in swim_src
    assert "isStage2DegradedOrEscalated" in swim_src
    assert "isStage2ScheduleInfeasible" in swim_src
    assert "hasEtchDispatchGantt" in swim_src
    assert "不生成 6 腔停机重排甘特图且禁止自动签发" in swim_src
    assert "无 6 腔停机重排甘特图" in swim_src

    # 3) FdcWorkbenchView: explicit rejected guidance branch + single Primary CTA during pending review
    assert 'if (reviewStatus === "rejected")' in fdc_src
    assert "已驳回 · 待调整方向重排" in fdc_src
    assert "isFdcPendingReview" in fdc_src
    assert "isFdcReadyToEscalate" in fdc_src
    assert 'setReviewMsgTone(decision === "confirmed" ? "success" : "warning")' in fdc_src


# ---------------- Category 5: Write -> Read-Back Closure — INFEASIBLE Guard -> Unban -> Approve ----------------


def test_round42_write_readback_infeasible_schedule_blocked_then_recovered_and_approved(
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

    # 1) Ban 3 etch chambers -> FAB-74 rejects INFEASIBLE overwrite (422) & preserves feasible v1 schedule
    r_infeas = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={
            "instruction": "禁止 ETCH-01:CH-A、ETCH-01:CH-B、ETCH-02:CH-A 派工",
            "expected_version": 1,
        },
    )
    assert r_infeas.status_code == 422, r_infeas.text
    assert (r_infeas.json().get("detail") or {}).get("code") == "constraint_edit_infeasible"
    assert (r_infeas.json().get("detail") or {}).get("preserved_version") == 1

    r_get_v1 = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get_v1.status_code == 200
    assert r_get_v1.json().get("version") == 1
    assert (r_get_v1.json().get("schedule") or {}).get("ok") is True

    # 2) Defense-in-depth: persist an INFEASIBLE schedule directly and verify /approve STILL blocks with 422
    from app.config import get_settings
    from app.db.sqlite_store import get_sqlite_store

    store = get_sqlite_store(get_settings().supervisor_db_path)
    store.update_incident_constraints_atomic(
        incident_id=inc_id,
        expected_version=1,
        new_constraints={"banned_chambers": ["ETCH-01:CH-A", "ETCH-01:CH-B", "ETCH-02:CH-A"]},
        new_schedule={
            "ok": False,
            "solver_status": "INFEASIBLE",
            "quarantined_chamber": "ETCH-03:CH-B",
            "optimized_bars": [],
        },
        parsed_summary="注入不可行态验证签批纵深拦截",
        actor_role="approver",
    )

    r_bad_approve = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 2, "reviewer_note": "尝试签发无解排程"},
    )
    assert r_bad_approve.status_code == 422, r_bad_approve.text
    assert (r_bad_approve.json().get("detail") or {}).get("code") == "infeasible_schedule_approval_forbidden"

    # 3) Unban chambers (v2 -> v3), read back feasible schedule, then approve (v3 -> v4) & read back case memory
    r_recover = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        json={"instruction": "解除全部腔室禁排", "expected_version": 2},
    )
    assert r_recover.status_code == 200, r_recover.text
    assert r_recover.json()["version"] == 3
    assert (r_recover.json().get("schedule") or {}).get("ok") is True

    r_ok_approve = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 3, "reviewer_note": "Round 42 恢复可行排程签发验收"},
    )
    assert r_ok_approve.status_code == 200, r_ok_approve.text
    assert r_ok_approve.json()["version"] == 4
    assert r_ok_approve.json()["hitl_status"] == "approved"

    r_cases = api_client.get("/api/supervisor/knowledge/cases")
    assert r_cases.status_code == 200
    assert any(c.get("incident_id") == inc_id for c in r_cases.json().get("verified_cases") or [])
