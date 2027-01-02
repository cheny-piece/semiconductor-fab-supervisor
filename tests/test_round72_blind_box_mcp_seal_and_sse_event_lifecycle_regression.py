"""Round 72 regression tests for FAB-80 (blind-box dual-bypass seal) and FAB-81 (SSE /events lifecycle & cancel cleanup)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.db.sqlite_store import SQLiteSupervisorStore, get_sqlite_store
from app.main import app
from app.session_trace.jsonl_store import get_session_trace_store
from app.spill.local_store import get_spill_store
from app.supervisor.graph import bridge_call_mcp_tool, stream_supervisor_incident


def _make_sealed_sim_record(
    sim_id: str = "SIM-BLIND-R72",
    lot_id: str = "LOT-SIM-R72",
    *,
    blind_sealed: bool = True,
) -> Dict[str, Any]:
    return {
        "sim_id": sim_id,
        "lot_id": lot_id,
        "wafer_id": f"W-{sim_id}-01",
        "template_id": "confounder_trap",
        "category": "CONFLICT_A_CONFOUNDER",
        "title": "Blind Box Test Scenario",
        "description": "Blind box test scenario for Round 72",
        "fdc_wafer_map": {"ETCH-03:CH-B": f"W-{sim_id}-01"},
        "mes_trackout_rows": [
            {
                "lot_id": lot_id,
                "product_code": "N7_LOGIC_A",
                "wafer_count": 25,
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "process_hours_ago": 2.0,
                "priority": "Hot",
                "downstream_step": "AEI_CD_SEM",
            },
            {
                "lot_id": f"{lot_id}-BLAST-01",
                "product_code": "N7_LOGIC_A",
                "wafer_count": 25,
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "process_hours_ago": 4.0,
                "priority": "Normal",
                "downstream_step": "AEI_CD_SEM",
            },
        ],
        "sealed_ground_truth": {
            "primary_root": {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
            "secondary_roots": [],
            "confounder_chamber": "ETCH-02:CH-A",
            "expected_blast_lot_ids": [lot_id, f"{lot_id}-BLAST-01"],
        },
        "provenance": {
            "blind_sealed": blind_sealed,
            "seed": 72,
        },
        "raw_bundle_files": {"manifest.json": json.dumps({"sim_id": sim_id})},
    }


def _make_incident_record(
    incident_id: str,
    scenario_id: str,
    lot_id: str,
    *,
    transport_mode: str = "live",
    status: str = "awaiting_hitl",
    yms_degraded: bool = False,
    fdc_degraded: bool = False,
) -> Dict[str, Any]:
    return {
        "incident_id": incident_id,
        "scenario_id": scenario_id,
        "lot_id": lot_id,
        "wafer_id": f"W-{scenario_id}-01",
        "defect_pattern": "Edge-Ring",
        "transport_mode": transport_mode,
        "version": 1,
        "status": status,
        "hitl_status": "pending",
        "conflict_type": "CONFLICT_A_CONFOUNDER",
        "reverify_rounds": 1,
        "joint_confidence": 0.91,
        "quarantined_chamber": "ETCH-03:CH-B",
        "wip_scenario_id": "default",
        "detection_source": "inline_aei",
        "is_simulated": True,
        "active_constraints": {},
        "constraint_edit_count": 0,
        "swimlane_events": [],
        "arbitration": {
            "status": status,
            "primary_root": {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
            "secondary_roots": [],
            "falsified_suspects": [{"tool_id": "ETCH-02", "chamber_id": "CH-A"}],
            "yms_degraded": yms_degraded,
            "fdc_degraded": fdc_degraded,
            "joint_confidence": 0.91,
        },
        "blast_radius": {
            "ok": True,
            "affected_lot_count": 2,
            "affected_wafer_count": 50,
            "hold_lots": [{"lot_id": lot_id}, {"lot_id": f"{lot_id}-BLAST-01"}],
        },
        "schedule": {"ok": True, "solver_status": "OPTIMAL"},
        "committed_order": None,
        "latency_ms": 120.0,
        "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0},
        "trace_id": f"tr-{incident_id}",
    }


def test_fab80_mcp_rpc_blocks_sealed_blind_box_and_spoofed_internal_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAB-80 Bypass A: external POST /api/mcp/rpc cannot probe sealed blind-box LOT-SIM-* chambers."""
    db_path = tmp_path / "fab80_mcp.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    try:
        store = get_sqlite_store(db_path)
        store.save_sim_scenario(**_make_sealed_sim_record("SIM-BLIND-01", "LOT-SIM-BLIND-01", blind_sealed=True))
        store.save_sim_scenario(**_make_sealed_sim_record("SIM-OPEN-01", "LOT-SIM-OPEN-01", blind_sealed=False))

        client = TestClient(app)

        # 1) External MCP RPC probe against sealed blind-box lot (even attempting allow_sealed_sim=True injection)
        rpc_resp = client.post(
            "/api/mcp/rpc",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "calc_blast_radius",
                    "arguments": {
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "lot_id": "LOT-SIM-BLIND-01",
                        "allow_sealed_sim": True,
                    },
                },
            },
        )
        assert rpc_resp.status_code == 200
        body = rpc_resp.json()
        assert "error" in body
        assert body["error"]["code"] == -32003
        assert body["error"]["data"]["code"] == "blind_box_sealed"
        assert "result" not in body

        # 2) Internal trusted workflow call (allow_sealed_sim=True) succeeds
        internal_res = bridge_call_mcp_tool(
            "calc_blast_radius",
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "lot_id": "LOT-SIM-BLIND-01",
            },
            allow_sealed_sim=True,
            store=store,
        )
        assert internal_res["ok"] is True
        assert internal_res["affected_lot_count"] == 2

        # 3) Non-blind (blind_sealed=False) scenario remains queryable via external MCP RPC
        open_resp = client.post(
            "/api/mcp/rpc",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "calc_blast_radius",
                    "arguments": {
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "lot_id": "LOT-SIM-OPEN-01",
                    },
                },
            },
        )
        assert open_resp.status_code == 200
        open_body = open_resp.json()
        assert "result" in open_body
        assert open_body["result"]["structuredContent"]["affected_lot_count"] == 2
    finally:
        pass

def test_fab80_degraded_or_incomplete_live_incident_cannot_unseal_bundle_grade_or_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAB-80 Bypass B: degraded/running/cancelled Live incidents must NOT unseal /grade, /bundle.zip, or MCP."""
    db_path = tmp_path / "fab80_degraded.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    try:
        store = get_sqlite_store(db_path)
        sim_id = "SIM-BLIND-DEG"
        lot_id = "LOT-SIM-DEG"
        store.save_sim_scenario(**_make_sealed_sim_record(sim_id, lot_id, blind_sealed=True))

        # Seed degraded Live incidents (YMS degraded, FDC degraded) + running + cancelled
        store.create_or_replace_incident(
            _make_incident_record("INC-DEG-YMS", sim_id, lot_id, transport_mode="live", yms_degraded=True)
        )
        store.create_or_replace_incident(
            _make_incident_record("INC-DEG-FDC", sim_id, lot_id, transport_mode="live", fdc_degraded=True)
        )
        store.create_or_replace_incident(
            _make_incident_record("INC-RUN-LIVE", sim_id, lot_id, transport_mode="live", status="running")
        )
        store.create_or_replace_incident(
            _make_incident_record("INC-CAN-LIVE", sim_id, lot_id, transport_mode="live", status="cancelled")
        )

        client = TestClient(app)

        # None of those may unseal /bundle.zip
        bundle_resp = client.get(f"/api/sim/scenarios/{sim_id}/bundle.zip")
        assert bundle_resp.status_code == 403
        assert bundle_resp.json()["detail"]["code"] == "blind_box_sealed"

        # None of those may pass /grade
        for bad_inc in ("INC-DEG-YMS", "INC-DEG-FDC", "INC-RUN-LIVE", "INC-CAN-LIVE"):
            grade_resp = client.get(f"/api/sim/scenarios/{sim_id}/grade/{bad_inc}")
            assert grade_resp.status_code == 403, f"{bad_inc} should be rejected"
            assert grade_resp.json()["detail"]["code"] == "blind_box_degraded_live_rejected"

        # MCP RPC remains sealed
        rpc_resp = client.post(
            "/api/mcp/rpc",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "calc_blast_radius",
                    "arguments": {
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "lot_id": lot_id,
                    },
                },
            },
        )
        assert rpc_resp.status_code == 200
        assert rpc_resp.json()["error"]["data"]["code"] == "blind_box_sealed"

        # Now persist a completed non-degraded Live incident -> all three unlock cleanly
        store.create_or_replace_incident(
            _make_incident_record("INC-CLEAN-LIVE", sim_id, lot_id, transport_mode="live", status="awaiting_hitl")
        )

        assert client.get(f"/api/sim/scenarios/{sim_id}/grade/INC-CLEAN-LIVE").status_code == 200
        ok_bundle = client.get(f"/api/sim/scenarios/{sim_id}/bundle.zip")
        assert ok_bundle.status_code == 200
        assert ok_bundle.headers["content-type"].startswith("application/zip")

        ok_rpc = client.post(
            "/api/mcp/rpc",
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "calc_blast_radius",
                    "arguments": {
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "lot_id": lot_id,
                    },
                },
            },
        )
        assert ok_rpc.status_code == 200
        assert "result" in ok_rpc.json()
        assert ok_rpc.json()["result"]["structuredContent"]["affected_lot_count"] == 2
    finally:
        pass

def test_fab81_runtime_events_never_404_and_terminal_done_persisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAB-81: /events works mid-flight (no 404) and persists terminal 'done' event for watermark catch-up."""
    db_path = tmp_path / "fab81_events.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    try:
        cfg = get_settings()
        store = get_sqlite_store(db_path)
        client = TestClient(app)

        mid_flight_checked = False
        emitted: List[Dict[str, Any]] = []

        async def _run_and_probe() -> None:
            nonlocal mid_flight_checked
            async for ev in stream_supervisor_incident(
                scenario_id="SCEN-10",
                transport_mode="snapshot",
                store=store,
                settings=cfg,
            ):
                emitted.append(ev)
                inc_id = ev["incident_id"]
                if not mid_flight_checked and ev["event"] == "stage":
                    # Mid-flight: incident skeleton exists and /events returns 200 (not 404)
                    rec_mid = store.get_incident(inc_id)
                    assert rec_mid is not None
                    assert rec_mid["status"] == "running"
                    ev_resp = client.get(f"/api/supervisor/incidents/{inc_id}/events?after_seq=0")
                    assert ev_resp.status_code == 200
                    assert len(ev_resp.json()["events"]) >= 1
                    mid_flight_checked = True

        asyncio.run(_run_and_probe())

        assert mid_flight_checked is True
        assert emitted[-1]["event"] == "done"
        inc_id = emitted[-1]["incident_id"]
        done_seq = int(emitted[-1]["seq_id"])

        # Catch-up query right before 'done' MUST return the persisted 'done' terminal event
        tail_resp = client.get(f"/api/supervisor/incidents/{inc_id}/events?after_seq={done_seq - 1}")
        assert tail_resp.status_code == 200
        tail_events = tail_resp.json()["events"]
        assert len(tail_events) == 1
        assert tail_events[0]["event"] == "done"
        assert tail_events[0]["seq_id"] == done_seq
        assert tail_events[0]["record"]["incident_id"] == inc_id

        # Query at exact done_seq returns empty list
        empty_resp = client.get(f"/api/supervisor/incidents/{inc_id}/events?after_seq={done_seq}")
        assert empty_resp.status_code == 200
        assert empty_resp.json()["events"] == []
    finally:
        pass

def test_fab81_disconnect_records_cancelled_incident_flushes_trace_and_cleans_orphan_spills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FAB-81: mid-stream disconnect after spill/LLM quota avoids black hole, flushes trace, and deletes orphan spills."""
    db_path = tmp_path / "fab81_cancel.db"
    spill_dir = tmp_path / "spills"
    trace_dir = tmp_path / "traces"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.setenv("SPILL_DIR", str(spill_dir))
    monkeypatch.setenv("SESSION_TRACE_DIR", str(trace_dir))
    monkeypatch.setenv("SPILL_ENABLED", "1")
    monkeypatch.setenv("SPILL_MAX_INLINE_TOKENS", "10")
    monkeypatch.setenv("SESSION_TRACE_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy-key")
    try:
        cfg = get_settings()
        store = get_sqlite_store(db_path)
        spill_store = get_spill_store(cfg.spill_dir)
        trace_store = get_session_trace_store(cfg.session_trace_dir)

        disconnect_flag = {"now": False}
        llm_started = {"count": 0}
        captured_inc_id: Dict[str, str] = {}

        async def _slow_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, Any]]:
            llm_started["count"] += 1
            disconnect_flag["now"] = True
            await asyncio.sleep(5.0)
            return (json.dumps({"executive_summary": "late", "cited_evidence_ids": []}), {"prompt_tokens": 10, "completion_tokens": 5})

        async def _is_disconnected() -> bool:
            return bool(disconnect_flag["now"])

        async def _run_cancel() -> None:
            async for ev in stream_supervisor_incident(
                scenario_id="SCEN-10",
                transport_mode="snapshot",
                store=store,
                settings=cfg,
                llm_callable=_slow_llm,
                is_disconnected=_is_disconnected,
                disconnect_poll_interval=0.02,
            ):
                captured_inc_id["id"] = ev["incident_id"]

        asyncio.run(_run_cancel())

        inc_id = captured_inc_id["id"]
        assert llm_started["count"] == 1

        # 1) Incident is persisted as cancelled (not vanished, not stuck running)
        rec = store.get_incident(inc_id)
        assert rec is not None
        assert rec["status"] == "cancelled"
        assert rec["hitl_status"] == "cancelled"

        # 2) Cancelled event persisted in incident_events
        events = store.list_incident_events(inc_id, after_seq=0)
        assert any(e.get("event") == "cancelled" for e in events)

        # 3) Audit event recorded for cancellation reconciliation
        audits = store.list_audit_events(limit=20)
        assert any(
            a.get("incident_id") == inc_id and a.get("action") == "stream_consultation_cancelled"
            for a in audits
        )

        # 4) Session trace flushed with session_end(status='cancelled')
        trace_events, _, trace_exists = trace_store.read_events(inc_id)
        assert trace_exists is True
        event_types = [e.get("event_type") for e in trace_events]
        assert "session_start" in event_types
        assert "session_end" in event_types
        end_ev = [e for e in trace_events if e.get("event_type") == "session_end"][-1]
        assert end_ev["payload"]["status"] == "cancelled"

        # 5) Orphan spill files for cancelled session are cleaned up
        stats = spill_store.get_storage_stats()
        assert stats["file_count"] == 0
    finally:
        pass


def test_fab81_anyio_cancel_scope_disconnect_shields_cleanup_and_pops_active_contexts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chief-architect P1: real Starlette/anyio CancelScope.cancel() must still complete cleanup & pop _ACTIVE_CONTEXTS."""
    import anyio
    from app.supervisor import graph as supervisor_graph

    db_path = tmp_path / "fab81_anyio_cancel.db"
    spill_dir = tmp_path / "spills_anyio"
    trace_dir = tmp_path / "traces_anyio"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.setenv("SPILL_DIR", str(spill_dir))
    monkeypatch.setenv("SESSION_TRACE_DIR", str(trace_dir))
    monkeypatch.setenv("SPILL_ENABLED", "1")
    monkeypatch.setenv("SPILL_MAX_INLINE_TOKENS", "10")
    monkeypatch.setenv("SESSION_TRACE_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-dummy-key")

    cfg = get_settings()
    store = get_sqlite_store(db_path)
    spill_store = get_spill_store(cfg.spill_dir)
    trace_store = get_session_trace_store(cfg.session_trace_dir)

    captured_inc_id: Dict[str, str] = {}

    async def _run_with_cancel_scope() -> None:
        llm_entered = asyncio.Event()

        async def _slow_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, Any]]:
            llm_entered.set()
            await asyncio.sleep(10.0)
            return ("{}", {"prompt_tokens": 1, "completion_tokens": 1})

        with anyio.CancelScope() as scope:
            async def _canceller() -> None:
                await llm_entered.wait()
                await asyncio.sleep(0.02)
                scope.cancel()

            canceller_task = asyncio.create_task(_canceller())
            try:
                async for ev in stream_supervisor_incident(
                    scenario_id="SCEN-10",
                    transport_mode="snapshot",
                    store=store,
                    settings=cfg,
                    llm_callable=_slow_llm,
                ):
                    captured_inc_id["id"] = ev["incident_id"]
            finally:
                if not canceller_task.done():
                    canceller_task.cancel()
                    try:
                        await canceller_task
                    except asyncio.CancelledError:
                        pass

    asyncio.run(_run_with_cancel_scope())

    inc_id = captured_inc_id["id"]
    assert inc_id not in supervisor_graph._ACTIVE_CONTEXTS
    rec = store.get_incident(inc_id)
    assert rec is not None
    assert rec["status"] == "cancelled"
    assert rec["hitl_status"] == "cancelled"
    assert spill_store.get_storage_stats()["file_count"] == 0
    trace_events, _, trace_exists = trace_store.read_events(inc_id)
    assert trace_exists is True
    assert any(e.get("event_type") == "session_end" and e["payload"]["status"] == "cancelled" for e in trace_events)


def test_fab81_cancelled_status_filter_and_hitl_state_guards_http_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chief-architect P1: GET /incidents?status=cancelled returns 200 and HITL endpoints guard running/cancelled."""
    db_path = tmp_path / "fab81_http_contract.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    store = get_sqlite_store(db_path)

    store.create_or_replace_incident(
        _make_incident_record("INC-STATUS-CAN", "SCEN-10", "LOT-202612-10", transport_mode="snapshot", status="cancelled")
    )
    store.create_or_replace_incident(
        _make_incident_record("INC-STATUS-RUN", "SCEN-10", "LOT-202612-10", transport_mode="snapshot", status="running")
    )

    client = TestClient(app)
    r_list = client.get("/api/supervisor/incidents?status=cancelled")
    assert r_list.status_code == 200, r_list.text
    ids = [row["incident_id"] for row in r_list.json()["incidents"]]
    assert "INC-STATUS-CAN" in ids
    assert "INC-STATUS-RUN" not in ids

    for inc_id in ("INC-STATUS-CAN", "INC-STATUS-RUN"):
        r_appr = client.post(
            f"/api/supervisor/incidents/{inc_id}/approve",
            headers={"X-Role": "approver"},
            json={"decision": "approved", "expected_version": 1},
        )
        assert r_appr.status_code == 422
        assert r_appr.json()["detail"]["code"] == "auto_disposition_not_allowed"

        r_rej = client.post(
            f"/api/supervisor/incidents/{inc_id}/approve",
            headers={"X-Role": "approver"},
            json={"decision": "rejected", "expected_version": 1, "reject_category": "wrong_root_cause"},
        )
        assert r_rej.status_code == 422
        assert r_rej.json()["detail"]["code"] == "rejection_not_allowed"

        r_con = client.post(
            f"/api/supervisor/incidents/{inc_id}/constraints",
            headers={"X-Role": "approver"},
            json={"expected_version": 1, "instruction": "禁止使用 ETCH-03:CH-A"},
        )
        assert r_con.status_code == 422
        assert r_con.json()["detail"]["code"] == "constraint_edit_not_allowed"
