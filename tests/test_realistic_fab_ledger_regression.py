from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import SQLiteSupervisorStore
from app.dispatch.etch_cpsat import (
    CHAMBER_IDS,
    list_wip_scenarios,
    load_etch_cluster_config,
    load_wip_data,
    solve_etch_schedule,
)
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint
from app.mcp_server.fab_dispatch_mcp import calc_blast_radius, call_mcp_tool
from scripts.generate_fab_ledger import (
    SEED,
    build_cluster_config,
    build_wip_and_trackout_data,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Deterministic Ledger & LAM 9600 Unification ----------------


def test_canonical_ledger_matches_deterministic_generator_exactly() -> None:
    cluster_on_disk = json.loads(
        (REPO_ROOT / "config" / "etch_cluster_smt2020.json").read_text(encoding="utf-8")
    )
    assert cluster_on_disk == build_cluster_config()

    wip_on_disk = json.loads(
        (REPO_ROOT / "config" / "etch_wip_scenarios.json").read_text(encoding="utf-8")
    )
    assert wip_on_disk == build_wip_and_trackout_data(seed=SEED)

    # Verify all 18 real YMS chambers across 4 stages are present in mes_trackout_history
    history = wip_on_disk["mes_trackout_history"]
    chambers_seen = {(r["step_id"], r["tool_id"], r["chamber_id"]) for r in history}
    assert len(chambers_seen) == 18
    assert {s for s, _, _ in chambers_seen} == {"ETCH_MAIN", "CMP_POLISH", "CVD_OXIDE", "LITHO_DUV"}

    # Verify all 3 WIP tiers exist with expected lot counts
    tiers = list_wip_scenarios()
    tier_map = {t["scenario_id"]: t for t in tiers}
    assert set(tier_map.keys()) == {"default", "peak_congestion", "dual_chamber_down"}
    assert tier_map["default"]["lot_count"] == 20
    assert tier_map["peak_congestion"]["lot_count"] == 24
    assert tier_map["dual_chamber_down"]["lot_count"] == 20
    assert tier_map["dual_chamber_down"]["concurrent_down_duration_min"] == 300


def test_zero_rcp_etch_via_residual_in_active_codebase_and_config() -> None:
    """Ensure LAM 9600 conductor etch unification completely purged dielectric RCP_ETCH_VIA."""
    scan_dirs = [
        REPO_ROOT / "config",
        REPO_ROOT / "app",
        REPO_ROOT / "scripts",
        REPO_ROOT / "frontend" / "src",
    ]
    offenders: list[str] = []
    for base in scan_dirs:
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in {".py", ".json", ".jsonl", ".js", ".jsx"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "RCP_ETCH_VIA" in text:
                offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == [], f"Found residual dielectric RCP_ETCH_VIA references in: {offenders}"


# ---------------- Category 2: Greedy EDD Baseline, Q-Time, OHT & 3-Tier CP-SAT ----------------


@pytest.mark.parametrize("wip_tier", ["default", "peak_congestion", "dual_chamber_down"])
def test_three_tier_cpsat_vs_greedy_edd_invariants(wip_tier: str) -> None:
    # Warm up OR-Tools once
    solve_etch_schedule("ETCH-03:CH-B", down_duration_min=360, wip_scenario_id="default")

    res = solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        wip_scenario_id=wip_tier,
    )
    assert res["ok"] is True
    assert res["baseline_type"] == "greedy_edd"
    assert res["wip_scenario_id"] == wip_tier
    assert res["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    assert res["solve_time_ms"] < 150.0, f"{wip_tier} took {res['solve_time_ms']} ms (>= 150 ms)"

    kpis = res["kpis"]
    for key in (
        "baseline_setup_clean_count",
        "setup_clean_saved",
        "baseline_q_time_violations",
        "optimized_q_time_violations",
        "q_time_rescued_lots",
        "q_time_rescued_wafers",
        "baseline_q_time_scrap_wafers",
        "optimized_q_time_scrap_wafers",
        "oht_rerouted_lots",
        "avg_oht_min",
    ):
        assert key in kpis, f"Missing KPI key: {key}"

    assert kpis["optimized_q_time_violations"] <= kpis["baseline_q_time_violations"]
    assert kpis["optimized_hot_lot_delay_min"] <= kpis["baseline_hot_lot_delay_min"]
    assert kpis["hot_lot_delay_reduction_pct"] >= 20.0, (
        f"{wip_tier}: Hot Lot delay drop {kpis['hot_lot_delay_reduction_pct']}% < 20% vs Greedy EDD"
    )

    if wip_tier == "dual_chamber_down":
        sec = res["secondary_quarantined_chamber"]
        assert sec in CHAMBER_IDS and sec != "ETCH-03:CH-B"
        assert any(b["kind"] == "concurrent_down" and b["chamber_id"] == sec for b in res["blocked_windows"])
    else:
        assert res["secondary_quarantined_chamber"] is None

    # Verify physical invariants: qualification matrix, OHT arrival, blocked windows, Q-Time wait calculation
    cfg = load_etch_cluster_config()
    qual = cfg["qualification_matrix"]
    wip_lots = {
        lot["lot_id"]: lot for lot in load_wip_data()["scenarios"][wip_tier]["lots"]
    }
    blocks_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHAMBER_IDS}
    for blk in res["blocked_windows"]:
        blocks_by_ch[blk["chamber_id"]].append(blk)

    for bar in res["optimized_bars"]:
        lot = wip_lots[bar["lot_id"]]
        ch = bar["chamber_id"]
        assert qual[bar["recipe_id"]][ch] is True
        expected_oht = 0 if ch == lot["initial_chamber"] else (
            5 if ch.split(":")[0] == lot["initial_chamber"].split(":")[0] else 10
        )
        assert bar["oht_min"] == expected_oht
        assert bar["start_min"] >= int(lot["release_min"]) + expected_oht
        assert bar["q_time_wait_min"] == max(0, bar["start_min"] - int(lot["release_min"]))
        if lot["q_time_limit_min"] is not None:
            assert bar["q_time_violated"] == (bar["q_time_wait_min"] > int(lot["q_time_limit_min"]))
        for blk in blocks_by_ch[ch]:
            assert bar["end_min"] <= blk["start_min"] or bar["start_min"] >= blk["end_min"]


# ---------------- Category 3: Dual-Window Blast Radius & Guardrail Compatibility ----------------


def test_dual_window_blast_radius_inline_24h_vs_cp_wat_96h() -> None:
    # ETCH_MAIN auto -> inline_aei 24h
    etch_auto = calc_blast_radius("ETCH_MAIN", "ETCH-03", "CH-B", detection_source="auto")
    assert etch_auto["detection_source"] == "inline_aei"
    assert etch_auto["effective_window_hours"] == 24
    assert etch_auto["affected_lot_count"] >= 3
    assert all(h["process_hours_ago"] <= 24.0 for h in etch_auto["hold_lots"])
    assert all(h["sunk_cost_risk"] in {"low", "medium", "high", "critical"} for h in etch_auto["hold_lots"])

    # ETCH_MAIN explicit cp_wat -> 96h catches older cross-stage lots (38h, 74h, 86h) but excludes 108h
    etch_cp = calc_blast_radius("ETCH_MAIN", "ETCH-03", "CH-B", detection_source="cp_wat")
    assert etch_cp["detection_source"] == "cp_wat"
    assert etch_cp["effective_window_hours"] == 96
    assert etch_cp["affected_lot_count"] > etch_auto["affected_lot_count"]
    assert all(h["process_hours_ago"] <= 96.0 for h in etch_cp["hold_lots"])
    assert any(h["downstream_step"] in {"ILD_CVD", "METAL_DEP", "WAT_TEST"} for h in etch_cp["hold_lots"])

    # Non-etch CMP_POLISH auto -> cp_wat 96h
    cmp_auto = calc_blast_radius("CMP_POLISH", "CMP-01", "PLATEN-2", detection_source="auto")
    assert cmp_auto["detection_source"] == "cp_wat"
    assert cmp_auto["effective_window_hours"] == 96
    assert cmp_auto["affected_lot_count"] >= 4
    assert any(h["process_hours_ago"] > 24.0 for h in cmp_auto["hold_lots"])

    # Explicit zero window via call_mcp_tool -> returns 0 lots (never coerced to 24)
    zero_res = call_mcp_tool(
        "calc_blast_radius",
        {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "window_hours": 0},
    )
    assert zero_res["ok"] is True
    assert zero_res["effective_window_hours"] == 0
    assert zero_res["affected_lot_count"] == 0


def test_nl_guardrails_block_unqualified_metal_and_preserve_legacy_lot_w_compat() -> None:
    # New YMS lot ID: LOT-202612-21 is RCP_ETCH_GATE (unqualified on ETCH-01:CH-A)
    res_new = compile_nl_dispatch_constraint("把 LOT-202612-21 改派到 ETCH-01:CH-A")
    assert res_new["ok"] is False
    assert res_new["violated_rule"] == "qualification_hard_matrix"

    # Legacy LOT-W01 compatibility: still recognized as RCP_ETCH_GATE and blocked on ETCH-01:CH-A
    res_legacy = compile_nl_dispatch_constraint("把 LOT-W01 派给 ETCH-01:CH-A")
    assert res_legacy["ok"] is False
    assert res_legacy["violated_rule"] == "qualification_hard_matrix"

    # Conductor METAL recipe blocked on GATE-only chamber ETCH-02:CH-A
    res_metal = compile_nl_dispatch_constraint("把金属刻蚀 RCP_ETCH_METAL 强派到 ETCH-02:CH-A")
    assert res_metal["ok"] is False
    assert res_metal["violated_rule"] == "qualification_hard_matrix"


# ---------------- Category 4: Write -> Read-Back API Loop & SQLite Migration ----------------


def test_sqlite_idempotent_migration_adds_wip_and_detection_columns(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_supervisor.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE incidents (
            incident_id TEXT PRIMARY KEY,
            scenario_id TEXT,
            lot_id TEXT,
            wafer_id TEXT,
            defect_pattern TEXT,
            transport_mode TEXT NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            hitl_status TEXT NOT NULL DEFAULT 'pending',
            conflict_type TEXT,
            reverify_rounds INTEGER NOT NULL DEFAULT 0,
            joint_confidence REAL NOT NULL DEFAULT 0.0,
            quarantined_chamber TEXT,
            active_constraints_json TEXT NOT NULL DEFAULT '{}',
            constraint_edit_count INTEGER NOT NULL DEFAULT 0,
            swimlane_events_json TEXT NOT NULL DEFAULT '[]',
            arbitration_json TEXT NOT NULL DEFAULT '{}',
            blast_radius_json TEXT NOT NULL DEFAULT '{}',
            schedule_json TEXT NOT NULL DEFAULT '{}',
            committed_order_json TEXT,
            latency_ms REAL NOT NULL DEFAULT 0.0,
            token_usage_json TEXT NOT NULL DEFAULT '{}',
            trace_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    # Initializing SQLiteSupervisorStore twice must cleanly migrate and stay idempotent
    store = SQLiteSupervisorStore(db_file)
    SQLiteSupervisorStore(db_file)
    assert store.ping() is True

    conn2 = sqlite3.connect(str(db_file))
    cols = {r[1] for r in conn2.execute("PRAGMA table_info(incidents);").fetchall()}
    conn2.close()
    assert "wip_scenario_id" in cols
    assert "detection_source" in cols


def test_api_wip_scenarios_preview_and_stream_write_readback_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(tmp_path / "api_loop.db"))
    monkeypatch.setenv("TRANSPORT_MODE", "snapshot")

    from app.main import app

    with TestClient(app) as client:
        # 1. GET /api/supervisor/wip-scenarios
        r_wip = client.get("/api/supervisor/wip-scenarios")
        assert r_wip.status_code == 200
        sids = [s["scenario_id"] for s in r_wip.json()["scenarios"]]
        assert sids == ["default", "peak_congestion", "dual_chamber_down"]

        # 2. POST /api/supervisor/incidents/stream with peak_congestion -> read back persisted record
        r_stream = client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": "SCEN-05", "wip_scenario_id": "peak_congestion"},
        )
        assert r_stream.status_code == 200
        done_record: dict[str, Any] | None = None
        for line in r_stream.text.splitlines():
            if line.startswith("data:"):
                ev = json.loads(line[5:].strip())
                if ev.get("event") == "done":
                    done_record = ev["record"]
        assert done_record is not None
        inc_id = done_record["incident_id"]
        assert done_record["version"] == 1
        assert done_record["wip_scenario_id"] == "peak_congestion"
        assert done_record["schedule"]["wip_scenario_id"] == "peak_congestion"
        assert len(done_record["schedule"]["optimized_bars"]) == 24

        # 3. Read-only POST /api/supervisor/dispatch/preview switches to dual_chamber_down WITHOUT mutating version
        r_prev = client.post(
            "/api/supervisor/dispatch/preview",
            json={
                "quarantined_chamber": done_record["quarantined_chamber"],
                "down_duration_min": 360,
                "wip_scenario_id": "dual_chamber_down",
            },
        )
        assert r_prev.status_code == 200
        prev_body = r_prev.json()
        assert prev_body["ok"] is True
        assert prev_body["schedule"]["wip_scenario_id"] == "dual_chamber_down"
        assert prev_body["schedule"]["secondary_quarantined_chamber"] is not None

        # Verify persisted incident version is STILL v1 and wip_scenario_id STILL peak_congestion
        r_get = client.get(f"/api/supervisor/incidents/{inc_id}")
        assert r_get.status_code == 200
        assert r_get.json()["version"] == 1
        assert r_get.json()["wip_scenario_id"] == "peak_congestion"

        # 4. POST /constraints updates constraint + wip_scenario_id atomically -> read back v2
        r_upd = client.post(
            f"/api/supervisor/incidents/{inc_id}/constraints",
            headers={"X-Role": "approver"},
            json={
                "instruction": "把 LOT-202612-26 升级为加急 Hot Lot",
                "expected_version": 1,
                "wip_scenario_id": "default",
            },
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["version"] == 2
        assert r_upd.json()["schedule"]["wip_scenario_id"] == "default"
        assert len(r_upd.json()["schedule"]["optimized_bars"]) == 20

        r_get2 = client.get(f"/api/supervisor/incidents/{inc_id}")
        assert r_get2.status_code == 200
        assert r_get2.json()["version"] == 2
        assert r_get2.json()["wip_scenario_id"] == "default"


# ---------------- Category 5: Cold-Start Memory Budget & Frontend Hygiene ----------------


def test_cold_start_wip_scenarios_endpoint_imports_zero_heavy_modules() -> None:
    script = """
import sys
from fastapi.testclient import TestClient
from app.main import app

with TestClient(app) as client:
    r1 = client.get('/health')
    r2 = client.get('/api/supervisor/wip-scenarios')
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert len(r2.json()['scenarios']) == 3

heavy = [m for m in ('ortools', 'langgraph', 'numpy') if m in sys.modules]
assert heavy == [], f'Heavy modules loaded on cold start: {heavy}'
print('OK')
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "OK" in proc.stdout


def test_frontend_gantt_uses_greedy_edd_and_chinese_sunk_cost_labels() -> None:
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(
        encoding="utf-8"
    )
    assert "Baseline 原地排队死等" not in gantt_src
    assert "Greedy EDD 基线" in gantt_src
    assert "bar.initial_chamber" in gantt_src
    assert "SUNK_COST_RISK_MAP" in gantt_src
    assert "DOWNSTREAM_STEP_LABELS" in gantt_src
    assert "LOT-202612-26" in gantt_src


def test_tracked_benchmark_summary_meets_l1_to_l4_slas() -> None:
    snap = json.loads((REPO_ROOT / "config" / "benchmark_summary.json").read_text(encoding="utf-8"))
    l1 = snap["l1_ocap_rag"]["modes"]["hybrid"]
    assert l1["hit_at_1_pct"] >= 88.0
    assert l1["recall_at_3_pct"] >= 95.0
    assert l1["hard_negative_reject_pct"] == 100.0

    l2 = snap["l2_multi_agent_ablation"]["modes"]["full_a2a_arbitration"]
    assert l2["top1_accuracy_pct"] >= 90.0
    assert l2["false_quarantine_count"] == 0
    assert l2["citation_faithfulness_pct"] == 100.0

    l3 = snap["l3_ortools_dispatch"]
    assert l3["baseline_type"] == "greedy_edd"
    assert l3["scenarios_total"] == 12
    assert l3["adversarial_intercept_pct"] == 100.0
    assert l3["hot_lot_delay_reduction_pct"] >= 20.0
    assert l3["p95_solve_ms"] < 150.0
    assert l3["total_q_time_rescued_lots"] > 0

    l4 = snap["l4_chaos_and_load"]
    assert l4["chaos_safe_degrade_pct"] == 100.0
    assert l4["error_rate_pct"] == 0.0
    assert l4["rss_within_budget"] is True
