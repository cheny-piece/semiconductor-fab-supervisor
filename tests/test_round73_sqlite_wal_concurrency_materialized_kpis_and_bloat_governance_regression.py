"""Round 73 regression tests: SQLite WAL lock-free reads, materialized KPI/token columns,
index-friendly is_simulated predicates, legacy migration backfill, and 30-day protected-incident
event compaction in prune_old_records.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from app.db.sqlite_store import SQLiteSupervisorStore


def _make_incident(
    incident_id: str,
    *,
    scenario_id: str = "SCEN-01",
    status: str = "awaiting_hitl",
    hitl_status: str = "pending",
    is_simulated: bool = False,
    affected_lots: int = 3,
    affected_wafers: int = 75,
    rescued_wafers: int = 50,
    rescued_lots: int = 2,
    total_tokens: int = 0,
    created_at: str = "2027-01-01T00:00:00+00:00",
) -> dict:
    return {
        "incident_id": incident_id,
        "scenario_id": scenario_id,
        "lot_id": f"LOT-{incident_id}",
        "wafer_id": f"W-{incident_id}",
        "defect_pattern": "Ring",
        "transport_mode": "snapshot",
        "version": 1,
        "status": status,
        "hitl_status": hitl_status,
        "conflict_type": "ALIGNED",
        "reverify_rounds": 1,
        "joint_confidence": 0.91,
        "quarantined_chamber": "ETCH-01:CH-A",
        "wip_scenario_id": "default",
        "detection_source": "auto",
        "is_simulated": is_simulated,
        "active_constraints": {},
        "constraint_edit_count": 0,
        "swimlane_events": [],
        "arbitration": {
            "primary_root": {"tool_id": "ETCH-01", "chamber_id": "CH-A"},
            "joint_confidence": 0.91,
            "executive_summary": "Etch chamber A drift confirmed.",
        },
        "blast_radius": {
            "affected_lot_count": affected_lots,
            "affected_wafer_count": affected_wafers,
        },
        "schedule": {
            "ok": True,
            "kpis": {
                "q_time_rescued_wafers": rescued_wafers,
                "q_time_rescued_lots": rescued_lots,
            },
        },
        "committed_order": None,
        "latency_ms": 88.5,
        "token_usage": {
            "prompt_tokens": total_tokens // 2,
            "completion_tokens": total_tokens - (total_tokens // 2),
            "total_tokens": total_tokens,
            "llm_calls": 1 if total_tokens > 0 else 0,
        },
        "trace_id": f"trace-{incident_id}",
        "created_at": created_at,
        "updated_at": created_at,
    }


def test_wal_reads_do_not_block_when_writer_holds_store_lock(tmp_path: Path) -> None:
    """Pure read methods must execute via SQLite WAL snapshot without waiting on store._lock."""
    store = SQLiteSupervisorStore(tmp_path / "wal_concurrent.db")
    store.create_or_replace_incident(
        _make_incident("INC-WAL-1", total_tokens=1200),
        events=[{"seq_id": 1, "event": "done", "data": {"ok": True}}],
    )

    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def _hold_write_lock() -> None:
        with store._lock:
            lock_acquired.set()
            release_lock.wait(timeout=5.0)

    writer = threading.Thread(target=_hold_write_lock, daemon=True)
    writer.start()
    assert lock_acquired.wait(timeout=2.0)

    try:
        t0 = time.perf_counter()
        assert store.get_incident("INC-WAL-1") is not None
        assert store.count_incidents(is_simulated=False) == 1
        assert len(store.list_incidents(limit=10, is_simulated=False)) == 1
        assert len(store.list_incidents_summary(limit=10, is_simulated=False)) == 1
        assert len(store.list_incident_events("INC-WAL-1")) == 1
        ledger = store.get_incidents_ledger_summary()
        assert ledger["total_incidents"] == 1
        obs = store.get_observability_stats(daily_limit=300)
        assert obs["quota"]["llm_invoked_incidents"] == 1
        assert obs["quota"]["all_time_tokens"] == 1200
        assert store.get_storage_telemetry()["tables"]["incidents"] == 1
        assert store.get_quota_status(daily_limit=300)["daily_limit"] == 300
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.5, f"WAL reads unexpectedly blocked on _lock ({elapsed:.2f}s)"
    finally:
        release_lock.set()
        writer.join(timeout=2.0)


def test_materialized_kpi_and_token_columns_sync_on_create_and_constraint_update(tmp_path: Path) -> None:
    """Materialized KPI/token columns must stay consistent across create, constraint update, and approval."""
    store = SQLiteSupervisorStore(tmp_path / "materialized.db")
    store.create_or_replace_incident(
        _make_incident(
            "INC-MAT-1",
            affected_lots=4,
            affected_wafers=100,
            rescued_wafers=25,
            rescued_lots=1,
            total_tokens=950,
            created_at="2027-01-01T01:00:00+00:00",
        )
    )
    store.create_or_replace_incident(
        _make_incident(
            "INC-MAT-2",
            affected_lots=2,
            affected_wafers=50,
            rescued_wafers=0,
            rescued_lots=0,
            total_tokens=0,
            created_at="2027-01-01T02:00:00+00:00",
        )
    )
    store.create_or_replace_incident(
        _make_incident(
            "INC-SIM-1",
            scenario_id="SIM-ABCD1234",
            is_simulated=True,
            affected_lots=9,
            affected_wafers=225,
            rescued_wafers=150,
            rescued_lots=6,
            total_tokens=5000,
            created_at="2027-01-01T03:00:00+00:00",
        )
    )

    # Update schedule via NL constraint edit -> must update materialized rescued metrics
    store.update_incident_constraints_atomic(
        incident_id="INC-MAT-1",
        expected_version=1,
        new_constraints={"priority_lots": ["LOT-INC-MAT-1"]},
        new_schedule={"ok": True, "kpis": {"q_time_rescued_wafers": 75, "q_time_rescued_lots": 3}},
        parsed_summary="Boost priority",
        actor_role="approver",
    )

    summary_rows = store.list_incidents_summary(limit=10, is_simulated=False)
    by_id = {r["incident_id"]: r for r in summary_rows}
    assert by_id["INC-MAT-1"]["affected_lot_count"] == 4
    assert by_id["INC-MAT-1"]["affected_wafer_count"] == 100
    assert by_id["INC-MAT-1"]["rescued_wafers"] == 75

    # Approve INC-MAT-1 -> ledger summary must reflect updated 75 wafers / 3 lots
    store.finalize_approval_atomic(
        incident_id="INC-MAT-1",
        expected_version=2,
        committed_order={"order_id": "ORD-1"},
        reviewer_note="Looks good",
        actor_role="approver",
    )
    ledger = store.get_incidents_ledger_summary()
    assert ledger["total_incidents"] == 2
    assert ledger["simulated_incidents_count"] == 1
    assert ledger["approved_count"] == 1
    assert ledger["approved_hold_lots"] == 4
    assert ledger["approved_hold_wafers"] == 100
    assert ledger["approved_rescued_wafers"] == 75
    assert ledger["approved_rescued_lots"] == 3

    obs = store.get_observability_stats(daily_limit=300)
    assert obs["quota"]["all_time_tokens"] == 950
    assert obs["quota"]["llm_invoked_incidents"] == 1
    assert obs["quota"]["deterministic_incidents"] == 1
    recent_by_id = {r["incident_id"]: r for r in obs["recent_incidents"]}
    assert recent_by_id["INC-MAT-1"]["total_tokens"] == 950
    assert recent_by_id["INC-MAT-2"]["total_tokens"] == 0


def test_is_simulated_predicate_uses_index_plan(tmp_path: Path) -> None:
    """Index-friendly is_simulated = 0 predicate must allow SQLite to use idx_incidents_sim_created."""
    store = SQLiteSupervisorStore(tmp_path / "plan.db")
    conn = sqlite3.connect(str(tmp_path / "plan.db"))
    try:
        plan_rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT incident_id FROM incidents
            WHERE is_simulated = 0
              AND UPPER(COALESCE(scenario_id, '')) NOT LIKE 'SIM-%'
            ORDER BY created_at DESC;
            """
        ).fetchall()
        plan_text = " ".join(str(r[-1]) for r in plan_rows)
        assert "idx_incidents_sim_created" in plan_text, f"Expected idx_incidents_sim_created in plan, got: {plan_text}"
    finally:
        conn.close()


def test_legacy_db_migration_backfills_materialized_columns_and_handles_corrupt_json(tmp_path: Path) -> None:
    """Opening a legacy DB without the 5 materialized columns must backfill valid rows and survive corrupt JSON."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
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
                has_pitfall_warnings INTEGER NOT NULL DEFAULT 0,
                pitfall_warning_ids_json TEXT NOT NULL DEFAULT '[]',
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
                incident_id, scenario_id, transport_mode, status, hitl_status,
                is_simulated, blast_radius_json, schedule_json, token_usage_json,
                created_at, updated_at
            ) VALUES (?, ?, 'snapshot', 'approved', 'approved', 0, ?, ?, ?, '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z');
            """,
            (
                "INC-LEG-OK",
                "SCEN-01",
                json.dumps({"affected_lot_count": 5, "affected_wafer_count": 125}),
                json.dumps({"kpis": {"q_time_rescued_wafers": 50, "q_time_rescued_lots": 2}}),
                json.dumps({"total_tokens": 2048}),
            ),
        )
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, transport_mode, status, hitl_status,
                is_simulated, blast_radius_json, schedule_json, token_usage_json,
                created_at, updated_at
            ) VALUES ('INC-LEG-BAD', 'SCEN-02', 'snapshot', 'approved', 'approved', 0, '{corrupt', 'null', 'not-json', '2027-01-01T00:01:00Z', '2027-01-01T00:01:00Z');
            """
        )
        conn.execute(
            """
            INSERT INTO incidents (
                incident_id, scenario_id, transport_mode, status, hitl_status,
                is_simulated, blast_radius_json, schedule_json, token_usage_json,
                created_at, updated_at
            ) VALUES ('INC-LEG-SIM', 'SIM-OLD1', 'snapshot', 'approved', 'approved', 0, '{}', '{}', '{}', '2027-01-01T00:02:00Z', '2027-01-01T00:02:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    store = SQLiteSupervisorStore(db_path)
    ledger = store.get_incidents_ledger_summary()
    assert ledger["total_incidents"] == 2
    assert ledger["simulated_incidents_count"] == 1
    assert ledger["approved_hold_lots"] == 5
    assert ledger["approved_hold_wafers"] == 125
    assert ledger["approved_rescued_wafers"] == 50
    assert ledger["approved_rescued_lots"] == 2

    obs = store.get_observability_stats(daily_limit=300)
    assert obs["quota"]["all_time_tokens"] == 2048
    assert obs["quota"]["llm_invoked_incidents"] == 1


def test_prune_old_records_compacts_old_protected_incident_events_while_preserving_cases_and_kpis(tmp_path: Path) -> None:
    """Old approved/rejected incidents beyond keep_recent_incidents must compact incident_events while keeping rows/KPIs/cases."""
    store = SQLiteSupervisorStore(tmp_path / "prune_compact.db")

    # 2 older protected incidents (1 approved, 1 rejected), each with 3 SSE events
    for idx, iid in enumerate(("INC-OLD-APPR", "INC-OLD-REJ"), start=1):
        store.create_or_replace_incident(
            _make_incident(
                iid,
                affected_lots=3,
                affected_wafers=75,
                rescued_wafers=25,
                rescued_lots=1,
                created_at=f"2027-01-01T00:0{idx}:00+00:00",
            ),
            events=[
                {"seq_id": 1, "event": "stage", "data": {"step": 1}},
                {"seq_id": 2, "event": "stage", "data": {"step": 2}},
                {"seq_id": 3, "event": "done", "data": {"ok": True}},
            ],
        )
    store.finalize_approval_atomic(
        incident_id="INC-OLD-APPR",
        expected_version=1,
        committed_order={"order_id": "ORD-OLD"},
        reviewer_note="Verified",
        actor_role="approver",
    )
    store.finalize_rejection_atomic(
        incident_id="INC-OLD-REJ",
        expected_version=1,
        reject_category="wrong_root_cause",
        reviewer_note="Bad root",
        actor_role="approver",
    )

    # 1 old unprotected incident with 2 events
    store.create_or_replace_incident(
        _make_incident("INC-OLD-UNPROT", created_at="2027-01-01T00:03:00+00:00"),
        events=[
            {"seq_id": 1, "event": "stage", "data": {}},
            {"seq_id": 2, "event": "done", "data": {}},
        ],
    )

    # 2 recent incidents (1 protected, 1 pending), each with 2 events
    store.create_or_replace_incident(
        _make_incident("INC-NEW-APPR", created_at="2027-01-01T00:04:00+00:00"),
        events=[
            {"seq_id": 1, "event": "stage", "data": {}},
            {"seq_id": 2, "event": "done", "data": {}},
        ],
    )
    store.finalize_approval_atomic(
        incident_id="INC-NEW-APPR",
        expected_version=1,
        committed_order={"order_id": "ORD-NEW"},
        reviewer_note="Recent verified",
        actor_role="approver",
    )
    store.create_or_replace_incident(
        _make_incident("INC-NEW-PEND", created_at="2027-01-01T00:05:00+00:00"),
        events=[
            {"seq_id": 1, "event": "stage", "data": {}},
            {"seq_id": 2, "event": "done", "data": {}},
        ],
    )

    # Dry-run must report exact counts without deleting anything
    dry = store.prune_old_records(keep_recent_incidents=2, dry_run=True)
    assert dry["pruned_incidents"] == 1
    assert dry["compacted_protected_events"] == 6
    assert dry["pruned_incident_events"] == 2
    assert len(store.list_incident_events("INC-OLD-APPR")) == 3

    # Real prune
    res = store.prune_old_records(keep_recent_incidents=2, dry_run=False)
    assert res["ok"] is True
    assert res["pruned_incidents"] == 1
    assert res["compacted_protected_events"] == 6
    assert res["pruned_incident_events"] == 2

    # Old unprotected deleted; old protected rows & case memory preserved, but their SSE events compacted
    assert store.get_incident("INC-OLD-UNPROT") is None
    assert store.get_incident("INC-OLD-APPR") is not None
    assert store.get_incident("INC-OLD-REJ") is not None
    assert store.list_incident_events("INC-OLD-APPR") == []
    assert store.list_incident_events("INC-OLD-REJ") == []
    assert len(store.list_verified_cases()) == 2
    assert len(store.export_bad_cases()) == 1

    # Recent incidents' SSE events preserved
    assert len(store.list_incident_events("INC-NEW-APPR")) == 2
    assert len(store.list_incident_events("INC-NEW-PEND")) == 2

    # Ledger KPIs remain 100% intact after compaction
    ledger = store.get_incidents_ledger_summary()
    assert ledger["approved_count"] == 2
    assert ledger["rejected_count"] == 1
    assert ledger["approved_hold_lots"] == 6
    assert ledger["approved_rescued_wafers"] == 75
