"""Persistent 5-category regression tests for FAB-29 (ProtocolAndEvalView async AbortController cleanup & HTTP clipboard fallback) and FAB-30 (SQLite filter composite/partial indexes, approval_tokens cascade cleanup, and indexed flywheel summary)."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.sqlite_store import SQLiteSupervisorStore, get_sqlite_store
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Composite/Partial Indexes & Query Plans ----------------


def test_sqlite_composite_and_partial_indexes_exist_and_serve_query_plans(tmp_path: Path) -> None:
    """All FAB-30 indexes exist on incidents & approval_tokens and EXPLAIN QUERY PLAN uses them for filter/flywheel/token queries."""
    store = SQLiteSupervisorStore(tmp_path / "idx_plan.db")
    for idx in range(12):
        is_sim = idx % 3 == 0
        scen = f"SIM-20261229-{idx:02d}" if is_sim else f"SCEN-{(idx % 4) + 1:02d}"
        store.create_or_replace_incident(
            {
                "incident_id": f"INC-IDX-{idx:02d}",
                "scenario_id": scen,
                "lot_id": f"LOT-202612-{idx:02d}",
                "wafer_id": f"LOT-202612-{idx:02d}-W01",
                "defect_pattern": "Edge-Ring",
                "transport_mode": "snapshot",
                "version": 1,
                "status": "approved" if idx % 2 == 0 else "awaiting_hitl",
                "hitl_status": "approved" if idx % 2 == 0 else "pending",
                "is_simulated": is_sim,
                "arbitration": (
                    {"pitfall_warnings": [{"pitfall_id": "PITFALL-IDX-01", "reviewer_note": "check"}]}
                    if idx == 5
                    else {"pitfall_warnings": []}
                ),
            }
        )
    store.issue_approval_token("INC-IDX-01", expected_version=1, issued_by_role="approver")

    conn = sqlite3.connect(str(tmp_path / "idx_plan.db"))
    try:
        idx_names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%';"
            ).fetchall()
        }
        expected_indexes = {
            "idx_incidents_created_at",
            "idx_incidents_scenario_created",
            "idx_incidents_hitl_status_created",
            "idx_incidents_status_hitl_created",
            "idx_incidents_sim_created",
            "idx_incidents_pitfall_hits",
            "idx_audit_events_incident",
            "idx_approval_tokens_expires",
            "idx_approval_tokens_incident",
        }
        assert expected_indexes.issubset(idx_names), f"Missing indexes: {expected_indexes - idx_names}"

        def _plan_text(sql: str, params: tuple = ()) -> str:
            rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
            return " | ".join(str(r[-1]) for r in rows)

        plan_scen = _plan_text(
            "SELECT incident_id FROM incidents WHERE scenario_id = ? COLLATE NOCASE ORDER BY created_at DESC;",
            ("SCEN-01",),
        )
        assert "idx_incidents_scenario_created" in plan_scen, plan_scen

        plan_hitl = _plan_text(
            "SELECT incident_id FROM incidents WHERE hitl_status = 'approved' ORDER BY created_at DESC;"
        )
        assert "idx_incidents_hitl_status_created" in plan_hitl, plan_hitl

        plan_sim = _plan_text(
            "SELECT incident_id FROM incidents WHERE is_simulated = 1 ORDER BY created_at DESC;"
        )
        assert "idx_incidents_sim_created" in plan_sim, plan_sim

        plan_pitfall = _plan_text(
            "SELECT incident_id, pitfall_warning_ids_json, created_at FROM incidents WHERE has_pitfall_warnings = 1;"
        )
        assert "idx_incidents_pitfall_hits" in plan_pitfall, plan_pitfall

        plan_tok = _plan_text(
            "SELECT token_hash FROM approval_tokens WHERE incident_id = ?;",
            ("INC-IDX-01",),
        )
        assert "idx_approval_tokens_incident" in plan_tok, plan_tok
    finally:
        conn.close()


# ---------------- Category 2: Boundary & Legacy Schema Migration ----------------


def test_legacy_sqlite_migration_backfills_simulated_and_pitfall_columns_cleanly(tmp_path: Path) -> None:
    """Upgrading a pre-FAB-30 SQLite DB backfills is_simulated and pitfall_warning_ids_json without scanning arbitration_json later."""
    legacy_db = tmp_path / "legacy_pre_fab30.db"
    conn = sqlite3.connect(str(legacy_db))
    try:
        conn.executescript(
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
                wip_scenario_id TEXT NOT NULL DEFAULT 'default',
                detection_source TEXT NOT NULL DEFAULT 'auto',
                is_simulated INTEGER NOT NULL DEFAULT 0,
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
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, lot_id, wafer_id, defect_pattern, transport_mode,
                status, hitl_status, is_simulated, arbitration_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "INC-LEG-HIT",
                "SCEN-10",
                "LOT-10",
                "LOT-10-W01",
                "Edge-Ring",
                "snapshot",
                "awaiting_hitl",
                "pending",
                0,
                json.dumps(
                    {
                        "pitfall_warnings": [
                            {"pitfall_id": "PITFALL-LEG-01", "reviewer_note": "old hit"},
                            {"pitfall_id": ""},
                        ]
                    },
                    ensure_ascii=False,
                ),
                "2026-12-28T10:00:00Z",
                "2026-12-28T10:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, lot_id, wafer_id, defect_pattern, transport_mode,
                status, hitl_status, is_simulated, arbitration_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "INC-LEG-SIM",
                "SIM-20261228-99",
                "LOT-SIM-99",
                "LOT-SIM-99-W01",
                "Center",
                "live",
                "awaiting_hitl",
                "pending",
                0,
                json.dumps({"pitfall_warnings": []}, ensure_ascii=False),
                "2026-12-28T11:00:00Z",
                "2026-12-28T11:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, lot_id, wafer_id, defect_pattern, transport_mode,
                status, hitl_status, is_simulated, arbitration_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "INC-LEG-BROKEN",
                "SCEN-01",
                "LOT-01",
                "LOT-01-W01",
                "none",
                "snapshot",
                "fast_pass_normal",
                "pending",
                0,
                "{malformed pitfall_warnings json",
                "2026-12-28T12:00:00Z",
                "2026-12-28T12:00:00Z",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    # Initializing store triggers automatic schema migration & backfill
    store = SQLiteSupervisorStore(legacy_db)

    sim_items = store.list_incidents_summary(is_simulated=True)
    assert [i["incident_id"] for i in sim_items] == ["INC-LEG-SIM"]
    assert sim_items[0]["is_simulated"] is True

    real_items = store.list_incidents_summary(is_simulated=False)
    assert {i["incident_id"] for i in real_items} == {"INC-LEG-HIT", "INC-LEG-BROKEN"}

    flywheel = store.get_flywheel_observability_summary()
    assert flywheel["pitfall_injected_incidents_count"] == 1
    assert flywheel["total_pitfall_hits"] == 1
    assert flywheel["per_pitfall_hits"]["PITFALL-LEG-01"]["hit_count"] == 1
    assert flywheel["per_pitfall_hits"]["PITFALL-LEG-01"]["last_hit_at"] == "2026-12-28T10:00:00Z"


# ---------------- Category 3: Negative & Cascade Cleanup Paths ----------------


def test_delete_incident_and_prune_cascade_clean_orphan_approval_tokens(tmp_path: Path) -> None:
    """Deleting or pruning an incident atomically removes its approval_tokens (even unconsumed unexpired ones) while keeping other incidents intact."""
    store = SQLiteSupervisorStore(tmp_path / "token_cascade.db")

    for idx, created in enumerate(
        ("2026-12-20T00:00:00Z", "2026-12-25T00:00:00Z", "2026-12-28T00:00:00Z"), start=1
    ):
        store.create_or_replace_incident(
            {
                "incident_id": f"INC-TOK-{idx}",
                "scenario_id": f"SCEN-0{idx}",
                "lot_id": f"LOT-0{idx}",
                "wafer_id": f"LOT-0{idx}-W01",
                "defect_pattern": "Edge-Ring",
                "transport_mode": "snapshot",
                "version": 1,
                "status": "awaiting_hitl",
                "hitl_status": "pending",
                "created_at": created,
                "updated_at": created,
            }
        )

    # Issue 2 tokens for INC-TOK-2 (one consumed, one active), plus 1 active each for INC-TOK-1 and INC-TOK-3
    tok_old_active = store.issue_approval_token("INC-TOK-1", expected_version=1, issued_by_role="approver", ttl_seconds=600)
    tok_del_consumed = store.issue_approval_token("INC-TOK-2", expected_version=1, issued_by_role="approver", ttl_seconds=600)
    assert store.verify_and_consume_approval_token("INC-TOK-2", tok_del_consumed, expected_version=1) is True
    tok_del_active = store.issue_approval_token("INC-TOK-2", expected_version=1, issued_by_role="approver", ttl_seconds=600)
    tok_keep_active = store.issue_approval_token("INC-TOK-3", expected_version=1, issued_by_role="approver", ttl_seconds=600)

    # Negative: deleting nonexistent incident returns False and touches 0 tokens
    assert store.delete_incident("INC-DOES-NOT-EXIST", actor_role="admin") is False
    assert store.get_storage_telemetry()["tables"]["approval_tokens"] == 4

    # Delete INC-TOK-2 -> both its tokens (consumed + active) must vanish
    assert store.delete_incident("INC-TOK-2", actor_role="admin", trace_id="trace-del-2") is True
    assert store.verify_and_consume_approval_token("INC-TOK-2", tok_del_active, expected_version=1) is False
    assert store.get_storage_telemetry()["tables"]["approval_tokens"] == 2
    audits = store.list_audit_events(incident_id="INC-TOK-2")
    assert audits and audits[-1]["detail"]["deleted_approval_tokens"] == 2

    # Prune keeping only 1 most recent incident (INC-TOK-3) -> INC-TOK-1 and its active unexpired token must be counted in dry-run & removed
    dry = store.prune_old_records(keep_recent_incidents=1, max_audit_events=100, dry_run=True)
    assert dry["pruned_incidents"] == 1
    assert dry["pruned_approval_tokens"] == 1

    real = store.prune_old_records(keep_recent_incidents=1, max_audit_events=100, dry_run=False)
    assert real["pruned_incidents"] == 1
    assert real["pruned_approval_tokens"] == 1
    assert store.verify_and_consume_approval_token("INC-TOK-1", tok_old_active, expected_version=1) is False

    # Remaining recent incident INC-TOK-3's active token still verifies cleanly
    assert store.get_storage_telemetry()["tables"]["approval_tokens"] == 1
    assert store.verify_and_consume_approval_token("INC-TOK-3", tok_keep_active, expected_version=1) is True


# ---------------- Category 4: Frontend-Backend Resilience Contract (FAB-29) ----------------


def test_protocol_and_eval_view_enforces_abort_cleanup_and_http_clipboard_fallback() -> None:
    """ProtocolAndEvalView must clean up flywheel/RPC fetches on unmount/collapse with sequence guards and support HTTP execCommand clipboard fallback."""
    src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")

    # AbortController + request sequence guards + unmount cleanup
    for required in (
        "useEffect",
        "useRef",
        "mountedRef",
        "flywheelAbortRef",
        "flywheelSeqRef",
        "rpcAbortRef",
        "rpcSeqRef",
        "copyTimerRef",
        "new AbortController()",
        "signal: controller.signal",
        'err?.name === "AbortError"',
        "clearTimeout(copyTimerRef.current)",
    ):
        assert required in src, f"ProtocolAndEvalView missing async resilience token '{required}'"

    # Both async endpoints wired with AbortController signal
    assert src.count("signal: controller.signal") >= 2

    # HTTP-compatible clipboard fallback + graceful failure state
    assert "navigator?.clipboard?.writeText" in src
    assert 'document.execCommand("copy")' in src
    assert "请手动复制" in src


# ---------------- Category 5: Write -> Read-Back Closure (API End-to-End) ----------------


def test_api_pitfall_flywheel_readback_and_admin_delete_token_cleanup_closure(
    api_client: TestClient,
) -> None:
    """Write -> Reject -> Replay -> Read-Back flywheel uses indexed pitfall column; Admin DELETE cleans incident + approval_tokens."""
    # 1. Stream SCEN-10 -> Reject -> Replay SCEN-10
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r1.status_code == 200
    _, inc1 = parse_sse_stream(r1.text)

    r_rej = api_client.post(
        f"/api/supervisor/incidents/{inc1['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": inc1["version"],
            "reject_category": "wrong_arbitration",
            "reviewer_note": "FAB-30 闭环验证：避坑索引命中",
        },
    )
    assert r_rej.status_code == 200
    pitfall_id = r_rej.json()["pitfall_id"]

    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r2.status_code == 200
    _, inc2 = parse_sse_stream(r2.text)
    inc2_id = inc2["incident_id"]

    # Read-back observability, flywheel summary & per-pitfall hit stats
    obs = api_client.get("/api/observability").json()
    assert obs["memory_flywheel"]["pitfall_injected_incidents_count"] == 1
    assert obs["memory_flywheel"]["total_pitfall_hits"] == 1
    fw = api_client.get("/api/evals/flywheel-summary").json()["flywheel"]
    assert fw["total_pitfall_hits"] == 1
    assert fw["pitfall_injected_incidents_count"] == 1
    cases = api_client.get("/api/supervisor/knowledge/cases").json()
    pf_row = next((p for p in cases["pitfall_cases"] if p["pitfall_id"] == pitfall_id), None)
    assert pf_row is not None
    assert pf_row["hit_count"] == 1
    assert pf_row["last_hit_at"]

    # 2. Issue a token on inc2, then delete inc2 via admin API -> zero orphan tokens & pitfall hit count drops to 0
    store = get_sqlite_store(get_settings().supervisor_db_path)
    store.issue_approval_token(inc2_id, expected_version=inc2["version"], issued_by_role="approver")
    assert store.get_storage_telemetry()["tables"]["approval_tokens"] == 1

    r_del = api_client.delete(
        f"/api/supervisor/incidents/{inc2_id}",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
    )
    assert r_del.status_code == 200
    assert r_del.json()["deleted_incident_id"] == inc2_id

    storage_after = api_client.get("/api/observability").json()["storage"]
    assert storage_after["tables"]["approval_tokens"] == 0
    assert api_client.get("/api/observability").json()["memory_flywheel"]["total_pitfall_hits"] == 0
