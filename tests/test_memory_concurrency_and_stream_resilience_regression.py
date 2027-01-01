"""Regression tests for Round 8 (Perspective C + B):
- Single-thread BLAS/CP-SAT memory hygiene & rate-limited working-set reclaim
- Non-blocking asyncio.to_thread CP-SAT concurrency safety
- Lightweight /api/supervisor/incidents?summary=true projection, SQLite indexes & bounded MCP token caches
- Graceful SSE `error` event degradation & zero _ACTIVE_CONTEXTS leak on stream execution failure
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.a2a.protocol import parse_sse_events
import app.config as config_mod
from app.db.sqlite_store import SQLiteSupervisorStore
import app.mcp_server.fab_dispatch_mcp as mcp_mod
import app.supervisor.graph as graph_mod
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Memory Hygiene & Rate-Limited Reclaim ----------------


def test_blas_thread_caps_and_reclaim_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for env_key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        assert os.environ.get(env_key) == "1", f"{env_key} should default to '1' on 2GB ECS"

    # Simulate RSS above threshold and verify cooldown throttles burst calls unless force=True
    monkeypatch.setattr(config_mod, "get_process_rss_mb", lambda: 95.0)
    monkeypatch.setattr(config_mod, "_LAST_RECLAIM_MONOTONIC", 0.0)

    first = config_mod.reclaim_cold_working_set(60.0, min_interval_sec=30.0)
    second = config_mod.reclaim_cold_working_set(60.0, min_interval_sec=30.0)
    forced = config_mod.reclaim_cold_working_set(60.0, force=True, min_interval_sec=30.0)

    assert first is True
    assert second is False
    assert forced is True


# ---------------- Category 2: Concurrent Non-Blocking CP-SAT Solving ----------------


def test_concurrent_dispatch_preview_and_health_are_thread_safe_and_non_blocking() -> None:
    from app.main import DispatchPreviewRequest, get_health, preview_dispatch_schedule

    async def _run_concurrent() -> tuple[list[Dict[str, Any]], list[Dict[str, Any]]]:
        tiers = ["default", "peak_congestion", "dual_chamber_down", "default"]
        preview_tasks = [
            preview_dispatch_schedule(
                DispatchPreviewRequest(
                    quarantined_chamber="ETCH-03:CH-B",
                    down_duration_min=360,
                    wip_scenario_id=tier,
                )
            )
            for tier in tiers
        ]
        health_tasks = [get_health() for _ in range(4)]
        results = await asyncio.gather(*preview_tasks, *health_tasks)
        return list(results[: len(tiers)]), list(results[len(tiers) :])

    previews, healths = asyncio.run(_run_concurrent())
    assert len(previews) == 4
    for res, expected_tier in zip(previews, ["default", "peak_congestion", "dual_chamber_down", "default"]):
        assert res["ok"] is True
        sched = res["schedule"]
        assert sched["wip_scenario_id"] == expected_tier
        assert sched["solver_status"] in {"OPTIMAL", "FEASIBLE"}
        assert sched["quarantined_chamber"] == "ETCH-03:CH-B"
    assert all(h["status"] == "ok" and h["cpsat_ready"] is True for h in healths)


# ---------------- Category 3: Write -> Read-Back Summary Projection & DB Hygiene ----------------


def test_incidents_summary_projection_write_readback_and_backward_compat(
    api_client: TestClient,
) -> None:
    # Write: run a real consultation stream so SQLite stores heavy swimlane/schedule/arbitration JSON
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    assert inc_id

    # Read-Back 1: lightweight summary=true projection
    r_sum = api_client.get("/api/supervisor/incidents?summary=true&limit=20")
    assert r_sum.status_code == 200
    sum_items = r_sum.json()["incidents"]
    match_sum = next((x for x in sum_items if x["incident_id"] == inc_id), None)
    assert match_sum is not None
    for required_field in (
        "incident_id",
        "scenario_id",
        "lot_id",
        "version",
        "status",
        "hitl_status",
        "wip_scenario_id",
        "created_at",
    ):
        assert required_field in match_sum
    # Heavy blobs MUST be omitted in summary mode
    for heavy_field in ("swimlane_events", "arbitration", "blast_radius", "schedule"):
        assert heavy_field not in match_sum

    # Read-Back 2: default full mode remains 100% backward-compatible
    r_full = api_client.get("/api/supervisor/incidents?limit=20")
    assert r_full.status_code == 200
    full_items = r_full.json()["incidents"]
    match_full = next((x for x in full_items if x["incident_id"] == inc_id), None)
    assert match_full is not None
    assert isinstance(match_full.get("schedule"), dict) and match_full["schedule"].get("optimized_bars")
    assert isinstance(match_full.get("arbitration"), dict) and match_full["arbitration"].get("executive_summary")

    # Summary payload must be drastically smaller than full payload
    assert len(r_sum.content) * 3 < len(r_full.content)

    # Read-Back 3: detail endpoint still returns full record
    r_det = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_det.status_code == 200
    assert len(r_det.json()["schedule"]["optimized_bars"]) == 20


def test_sqlite_indexes_token_pruning_and_bounded_mcp_token_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "hygiene.db"
    store = SQLiteSupervisorStore(db_file)

    # 1. Verify expected performance indexes exist
    conn = sqlite3.connect(str(db_file))
    idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index';").fetchall()}
    assert "idx_incidents_created_at" in idx_names
    assert "idx_audit_events_incident" in idx_names
    assert "idx_approval_tokens_expires" in idx_names

    # 2. Seed an expired token > 2 hours old and verify issuing a fresh token prunes it
    conn.execute(
        """
        INSERT INTO approval_tokens (token_hash, incident_id, expected_version, issued_by_role, issued_at, expires_at, consumed)
        VALUES ('stale-hash', 'INC-OLD', 1, 'approver', '2026-01-01T00:00:00Z', ?, 0);
        """,
        (time.time() - 7200.0,),
    )
    conn.commit()
    conn.close()

    fresh_tok = store.issue_approval_token("INC-NEW", expected_version=1, issued_by_role="approver")
    assert fresh_tok.startswith("APPR-")

    conn2 = sqlite3.connect(str(db_file))
    stale_cnt = conn2.execute("SELECT COUNT(*) FROM approval_tokens WHERE token_hash = 'stale-hash';").fetchone()[0]
    fresh_cnt = conn2.execute("SELECT COUNT(*) FROM approval_tokens WHERE incident_id = 'INC-NEW';").fetchone()[0]
    conn2.close()
    assert stale_cnt == 0
    assert fresh_cnt == 1

    # 3. Verify bounded MCP token cache caps growth while still blocking replay
    monkeypatch.setattr(mcp_mod, "_MAX_TRACKED_TOKENS", 4)
    mcp_mod._ISSUED_TOKENS.clear()
    mcp_mod._CONSUMED_TOKENS.clear()
    last_tok = ""
    for i in range(1, 8):
        last_tok = mcp_mod.issue_mcp_approval_token(f"INC-CAP-{i}", expected_version=1)
    assert len(mcp_mod._ISSUED_TOKENS) == 4

    ok_res = mcp_mod.commit_disposition_order("INC-CAP-7", last_tok, 1)
    assert ok_res["ok"] is True
    replay_res = mcp_mod.commit_disposition_order("INC-CAP-7", last_tok, 1)
    assert replay_res["ok"] is False
    assert replay_res["status_code"] == 403


# ---------------- Category 4: Negative Path — Graceful SSE Error Event & Zero Leak ----------------


def test_stream_emits_structured_error_event_and_cleans_context_on_unexpected_exception(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FailingGraph:
        async def ainvoke(self, _state: Dict[str, Any]) -> Dict[str, Any]:
            raise RuntimeError("simulated_solver_boom")

    monkeypatch.setattr(graph_mod, "get_compiled_supervisor_graph", lambda: _FailingGraph())

    before_active = len(graph_mod._ACTIVE_CONTEXTS)
    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert resp.status_code == 200
    events = parse_sse_events(resp.text)
    err_events = [ev for ev in events if ev.get("event") == "error"]
    assert len(err_events) == 1
    assert err_events[0]["code"] == "stream_execution_error"
    assert err_events[0]["error"] == "RuntimeError"
    assert "simulated_solver_boom" in err_events[0]["message"]

    # Zero leaked run contexts
    assert len(graph_mod._ACTIVE_CONTEXTS) == before_active

    # Audit event recorded cleanly
    from app.db.sqlite_store import get_sqlite_store

    audits = get_sqlite_store().list_audit_events(limit=10)
    assert any(a["action"] == "stream_consultation_error" for a in audits)


# ---------------- Category 5: Frontend Contract Alignment ----------------


def test_frontend_app_uses_summary_incidents_endpoint_and_handles_sse_error() -> None:
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert "/api/supervisor/incidents?summary=true&is_simulated=false&limit=20" in app_src
    assert 'evType === "error"' in app_src
