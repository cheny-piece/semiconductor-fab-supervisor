"""Persistent 5-category regression tests for FAB-25 (server-side incident filtering & sidebar quick filters) and FAB-26 (README / eval_benchmark docs synchronization)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient

from app.config import get_settings
from app.db.sqlite_store import get_sqlite_store
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _seed_incident(
    store: Any,
    *,
    incident_id: str,
    scenario_id: str,
    lot_id: str,
    status: str = "awaiting_hitl",
    hitl_status: str = "pending",
    is_simulated: bool = False,
) -> Dict[str, Any]:
    return store.create_or_replace_incident(
        {
            "incident_id": incident_id,
            "scenario_id": scenario_id,
            "lot_id": lot_id,
            "wafer_id": f"{lot_id}-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "live" if is_simulated else "snapshot",
            "version": 1,
            "status": status,
            "hitl_status": hitl_status,
            "conflict_type": "CONFLICT_A_CONFOUNDER",
            "joint_confidence": 0.94,
            "is_simulated": is_simulated,
        }
    )


# ---------------- Category 1: Happy Path — Multi-Dimensional Server-Side Filtering ----------------


def test_incidents_server_side_filtering_happy_path(api_client: TestClient) -> None:
    """GET /api/supervisor/incidents supports status, scenario_id, is_simulated, and q in both summary & full modes."""
    store = get_sqlite_store(get_settings().supervisor_db_path)
    _seed_incident(
        store,
        incident_id="INC-FLT-PEND-01",
        scenario_id="SCEN-10",
        lot_id="LOT-202612-10",
        status="awaiting_hitl",
        hitl_status="pending",
        is_simulated=False,
    )
    _seed_incident(
        store,
        incident_id="INC-FLT-APPR-02",
        scenario_id="SCEN-05",
        lot_id="LOT-202612-05",
        status="approved",
        hitl_status="approved",
        is_simulated=False,
    )
    _seed_incident(
        store,
        incident_id="INC-FLT-REJ-03",
        scenario_id="SCEN-15",
        lot_id="LOT-202612-15",
        status="rejected",
        hitl_status="rejected",
        is_simulated=False,
    )
    _seed_incident(
        store,
        incident_id="INC-FLT-SIM-04",
        scenario_id="SIM-20261229-01",
        lot_id="LOT-SIM-8801",
        status="awaiting_hitl",
        hitl_status="pending",
        is_simulated=True,
    )
    _seed_incident(
        store,
        incident_id="INC-FLT-FAST-05",
        scenario_id="SCEN-01",
        lot_id="LOT-202612-01",
        status="fast_pass_normal",
        hitl_status="pending",
        is_simulated=False,
    )

    # Filter by status=awaiting_hitl (must exclude approved, rejected, and fast_pass_normal)
    r_wait = api_client.get("/api/supervisor/incidents", params={"summary": "true", "status": "awaiting_hitl"})
    assert r_wait.status_code == 200
    d_wait = r_wait.json()
    wait_ids = {item["incident_id"] for item in d_wait["incidents"]}
    assert wait_ids == {"INC-FLT-PEND-01", "INC-FLT-SIM-04"}
    assert d_wait["total_matched"] == 2
    assert d_wait["filters"]["status"] == "awaiting_hitl"
    # Verify summary mode now explicitly includes is_simulated boolean
    by_id = {item["incident_id"]: item for item in d_wait["incidents"]}
    assert by_id["INC-FLT-PEND-01"]["is_simulated"] is False
    assert by_id["INC-FLT-SIM-04"]["is_simulated"] is True

    # Filter by status=approved & scenario_id (case-insensitive)
    r_appr = api_client.get(
        "/api/supervisor/incidents",
        params={"summary": "false", "status": "approved", "scenario_id": "scen-05"},
    )
    assert r_appr.status_code == 200
    d_appr = r_appr.json()
    assert [item["incident_id"] for item in d_appr["incidents"]] == ["INC-FLT-APPR-02"]
    assert d_appr["total_matched"] == 1
    assert d_appr["filters"]["scenario_id"] == "SCEN-05"

    # Filter by is_simulated=true vs is_simulated=false
    r_sim = api_client.get("/api/supervisor/incidents", params={"summary": "true", "is_simulated": "true"})
    assert r_sim.status_code == 200
    assert [i["incident_id"] for i in r_sim.json()["incidents"]] == ["INC-FLT-SIM-04"]

    r_real = api_client.get("/api/supervisor/incidents", params={"summary": "true", "is_simulated": "false"})
    assert r_real.status_code == 200
    assert r_real.json()["total_matched"] == 4
    assert all(not i["is_simulated"] for i in r_real.json()["incidents"])

    # Keyword q matches lot_id, scenario_id, or incident_id case-insensitively
    r_q = api_client.get("/api/supervisor/incidents", params={"summary": "true", "q": "lot-sim-8801"})
    assert r_q.status_code == 200
    assert [i["incident_id"] for i in r_q.json()["incidents"]] == ["INC-FLT-SIM-04"]


# ---------------- Category 2: Boundary & Empty State — Empty DB, Limit Truncation & Wildcard Escaping ----------------


def test_incidents_filtering_empty_db_limit_and_like_wildcard_boundaries(api_client: TestClient) -> None:
    """Empty DB, limit truncation vs total_matched, status=all, and literal SQL LIKE wildcard escaping."""
    r_empty = api_client.get("/api/supervisor/incidents", params={"summary": "true", "status": "approved"})
    assert r_empty.status_code == 200
    assert r_empty.json()["incidents"] == []
    assert r_empty.json()["total_matched"] == 0

    store = get_sqlite_store(get_settings().supervisor_db_path)
    for idx in range(4):
        _seed_incident(
            store,
            incident_id=f"INC-BND-{idx}",
            scenario_id="SCEN-10",
            lot_id=f"LOT-202612-2{idx}",
            status="awaiting_hitl",
            hitl_status="pending",
        )

    # limit=2 truncates slice but total_matched reflects full matched count (4)
    r_lim = api_client.get(
        "/api/supervisor/incidents",
        params={"summary": "true", "status": "all", "scenario_id": "SCEN-10", "limit": 2},
    )
    assert r_lim.status_code == 200
    d_lim = r_lim.json()
    assert len(d_lim["incidents"]) == 2
    assert d_lim["total_matched"] == 4
    assert d_lim["filters"]["status"] is None

    # Raw SQL LIKE wildcards '%' and '_' must be escaped literally and never match unrelated rows
    for wildcard in ("%", "_", "%%", "\\"):
        r_wc = api_client.get("/api/supervisor/incidents", params={"summary": "true", "q": wildcard})
        assert r_wc.status_code == 200
        assert r_wc.json()["incidents"] == []
        assert r_wc.json()["total_matched"] == 0


# ---------------- Category 3: Negative & Misuse — Invalid Status Filter & SQL Injection Safety ----------------


def test_incidents_filtering_negative_invalid_status_and_sql_injection(api_client: TestClient) -> None:
    """Invalid status filter returns structured 422; SQL injection payloads are safely parameterized."""
    store = get_sqlite_store(get_settings().supervisor_db_path)
    _seed_incident(
        store,
        incident_id="INC-SAFE-01",
        scenario_id="SCEN-10",
        lot_id="LOT-202612-10",
    )

    r_bad = api_client.get("/api/supervisor/incidents", params={"status": "not_a_real_status"})
    assert r_bad.status_code == 422
    detail = r_bad.json()["detail"]
    assert detail["code"] == "invalid_status_filter"
    assert "approved" in detail["allowed"]
    assert "awaiting_hitl" in detail["allowed"]

    # Parameterized SQL injection attempts must return 0 matches and leave incidents table intact
    r_sqli = api_client.get(
        "/api/supervisor/incidents",
        params={"q": "' OR '1'='1'; DROP TABLE incidents;--", "scenario_id": "SCEN-10' OR 1=1--"},
    )
    assert r_sqli.status_code == 200
    assert r_sqli.json()["incidents"] == []
    assert store.count_incidents() == 1


# ---------------- Category 4: Frontend-Backend Filter Contract & Docs Sync Guard (FAB-25 & FAB-26) ----------------


def test_incident_sidebar_filter_and_docs_sync_contracts() -> None:
    """Verify App/IncidentSidebar server-backed filter contracts and README/eval_benchmark doc alignment."""
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    sidebar_src = (REPO_ROOT / "frontend" / "src" / "components" / "IncidentSidebar.jsx").read_text(encoding="utf-8")

    # FAB-25 frontend wiring & abort/sequence race protection
    assert "historyListAbortRef" in app_src
    assert "historyListSeqRef" in app_src
    assert "fetchFilteredHistoryIncidents" in app_src
    assert 'qs.set("is_simulated", "true")' in app_src
    assert 'qs.set("status", f)' in app_src
    assert 'qs.set("q", q)' in app_src
    assert "if (historyListAbortRef.current) historyListAbortRef.current.abort();" in app_src

    for label in ("全部", "待签批", "已签发", "已驳回", "实测注入", "重置筛选"):
        assert label in sidebar_src, f"IncidentSidebar missing filter label/control '{label}'"
    assert "按场景 / 批次 / 工单号筛选" in sidebar_src
    assert "onHistoryFilterChange" in sidebar_src
    assert "onHistoryQueryChange" in sidebar_src
    assert "historyFilterError" in sidebar_src

    # FAB-26 documentation drift-guard (README.md & docs/eval_benchmark.md synced to >=189 baseline)
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")

    import re as _re

    m_rm = _re.search(r"(\d+)\s*项", readme_doc)
    m_ev = _re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm and int(m_rm.group(1)) >= 189, "README.md regression count missing or < 189"
    assert m_ev and int(m_ev.group(1)) >= 189, "docs/eval_benchmark.md regression count missing or < 189"

    for required_readme in (
        "4 MiB",
        "POST /api/admin/storage/prune",
        "/api/sim/*",
        "docs/data_provenance.md",
        "?incident_id=",
        "/api/supervisor/incidents",
        "3 步 1:1 活体因果主轴",
    ):
        assert required_readme in readme_doc, f"README.md missing synced feature token '{required_readme}'"
    assert "5 步活体因果主轴" not in readme_doc

    for required_eval in (
        "4 MiB",
        "POST /api/admin/storage/prune",
        "DELETE /api/sim/reset",
        "data_provenance.md",
        "?incident_id=",
        "GET /api/supervisor/incidents",
    ):
        assert required_eval in eval_doc, f"docs/eval_benchmark.md missing synced feature token '{required_eval}'"


# ---------------- Category 5: Write -> Read-Back Closure Across Lifecycle States ----------------


def test_write_incident_approve_reject_sim_then_filter_readback_closure(api_client: TestClient) -> None:
    """Write -> Approve/Reject/Sim -> Read-Back: server-side filters reflect real persisted HITL state transitions."""
    # 1) Create three real snapshot incidents via SSE stream
    created_ids = []
    for scen in ("SCEN-05", "SCEN-10", "SCEN-15"):
        r_s = api_client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": scen, "transport_mode": "snapshot"},
        )
        assert r_s.status_code == 200
        _, rec = parse_sse_stream(r_s.text)
        assert rec.get("incident_id")
        created_ids.append(rec["incident_id"])

    inc_approve, inc_reject, inc_pending = created_ids

    # 2) Approve first incident
    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_approve}/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "FAB-25 闭环签批"},
    )
    assert r_app.status_code == 200

    # 3) Reject second incident
    r_rej = api_client.post(
        f"/api/supervisor/incidents/{inc_reject}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "FAB-25 闭环驳回",
        },
    )
    assert r_rej.status_code == 200

    # 4) Persist a simulated incident record
    store = get_sqlite_store(get_settings().supervisor_db_path)
    _seed_incident(
        store,
        incident_id="INC-SIM-CLOSE-99",
        scenario_id="SIM-20261229-99",
        lot_id="LOT-SIM-9901",
        status="awaiting_hitl",
        hitl_status="pending",
        is_simulated=True,
    )

    # 5) Read-back verification via filtered GET /api/supervisor/incidents?summary=true
    r_f_appr = api_client.get("/api/supervisor/incidents", params={"summary": "true", "status": "approved"})
    assert [i["incident_id"] for i in r_f_appr.json()["incidents"]] == [inc_approve]

    r_f_rej = api_client.get("/api/supervisor/incidents", params={"summary": "true", "status": "rejected"})
    assert [i["incident_id"] for i in r_f_rej.json()["incidents"]] == [inc_reject]

    r_f_wait = api_client.get(
        "/api/supervisor/incidents",
        params={"summary": "true", "status": "awaiting_hitl", "is_simulated": "false"},
    )
    assert [i["incident_id"] for i in r_f_wait.json()["incidents"]] == [inc_pending]

    r_f_sim = api_client.get("/api/supervisor/incidents", params={"summary": "true", "is_simulated": "true"})
    assert [i["incident_id"] for i in r_f_sim.json()["incidents"]] == ["INC-SIM-CLOSE-99"]
    assert r_f_sim.json()["incidents"][0]["is_simulated"] is True

    # Combined q + status read-back
    r_f_q = api_client.get(
        "/api/supervisor/incidents",
        params={"summary": "true", "status": "awaiting_hitl", "q": "SCEN-15"},
    )
    assert [i["incident_id"] for i in r_f_q.json()["incidents"]] == [inc_pending]
