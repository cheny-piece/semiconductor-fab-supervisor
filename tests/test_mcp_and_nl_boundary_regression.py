"""Regression tests for Round 4 (Perspective B + F):
- /api/mcp/rpc malformed JSON-RPC 2.0 & parameter type/range hardening (zero 500s)
- nl_constraint_compiler multi-clause qualification bypass defense, 禁排/停派 synonyms, & LOT-ID PM window boundary
- Write -> Read-Back persistence loop & Gantt initial_chamber frontend contract
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.dispatch.etch_cpsat import solve_etch_schedule
from app.dispatch.nl_constraint_compiler import compile_nl_dispatch_constraint
from tests.conftest import parse_sse_stream


@pytest.mark.parametrize(
    "payload,expected_code",
    [
        ({"jsonrpc": "1.0", "id": "r1", "method": "tools/list"}, -32600),
        ({"jsonrpc": "2.0", "id": "r2", "method": ""}, -32600),
        ({"jsonrpc": "2.0", "id": "r3", "method": 123}, -32600),
        ({"jsonrpc": "2.0", "id": "r4", "method": "tools/call", "params": ["not-a-dict"]}, -32602),
        ({"jsonrpc": "2.0", "id": "r5", "method": "tools/call", "params": "bad-params"}, -32602),
        (
            {
                "jsonrpc": "2.0",
                "id": "r6",
                "method": "tools/call",
                "params": {"name": "commit_disposition_order", "arguments": ["bad-args"]},
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r7",
                "method": "tools/call",
                "params": {
                    "name": "commit_disposition_order",
                    "arguments": {
                        "incident_id": "INC-1",
                        "approval_token": "forged-token-123456",
                        "expected_version": "not-an-int",
                    },
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r8",
                "method": "tools/call",
                "params": {
                    "name": "commit_disposition_order",
                    "arguments": {
                        "incident_id": "INC-1",
                        "approval_token": "forged-token-123456",
                        "expected_version": True,
                    },
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r9",
                "method": "tools/call",
                "params": {
                    "name": "calc_blast_radius",
                    "arguments": {
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "window_hours": "bad-hours",
                    },
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r10",
                "method": "tools/call",
                "params": {
                    "name": "search_ocap_sop",
                    "arguments": {"query": "RF 反射功率", "top_k": "three"},
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r11",
                "method": "tools/call",
                "params": {
                    "name": "solve_etch_dispatch_cpsat",
                    "arguments": {"down_duration_min": False},
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r12",
                "method": "tools/call",
                "params": {
                    "name": "solve_etch_dispatch_cpsat",
                    "arguments": {"extra_constraints": "not-an-object"},
                },
            },
            -32602,
        ),
        (
            {
                "jsonrpc": "2.0",
                "id": "r13",
                "method": "tools/call",
                "params": {
                    "name": "solve_etch_dispatch_cpsat",
                    "arguments": {"extra_constraints": {"pm_windows": ["not-a-dict"]}},
                },
            },
            -32602,
        ),
        ({"jsonrpc": "2.0", "id": "r14", "method": "unknown/method"}, -32601),
    ],
)
def test_mcp_jsonrpc_malformed_payloads_return_spec_errors_without_500(
    api_client: TestClient,
    payload: Dict[str, Any],
    expected_code: int,
) -> None:
    """Negative & boundary: malformed JSON-RPC 2.0 payloads and bad arg types never crash with HTTP 500."""
    resp = api_client.post("/api/mcp/rpc", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["jsonrpc"] == "2.0"
    assert body["id"] == payload.get("id")
    assert "error" in body
    assert body["error"]["code"] == expected_code


def test_mcp_jsonrpc_happy_path_clamping_and_write_gate_preserved(api_client: TestClient) -> None:
    """Happy path + clamping boundary + HITL write-gate preservation on /api/mcp/rpc."""
    # Extreme numeric bounds are safely clamped rather than causing DoS/crash
    resp_blast = api_client.post(
        "/api/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": "clamp-1",
            "method": "tools/call",
            "params": {
                "name": "calc_blast_radius",
                "arguments": {
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-B",
                    "window_hours": -10,
                },
            },
        },
    )
    assert resp_blast.status_code == 200
    sc_blast = resp_blast.json()["result"]["structuredContent"]
    assert sc_blast["ok"] is True
    assert sc_blast["window_hours"] == 0
    assert sc_blast["affected_lot_count"] == 0

    resp_sop = api_client.post(
        "/api/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": "clamp-2",
            "method": "tools/call",
            "params": {
                "name": "search_ocap_sop",
                "arguments": {"query": "RF 反射功率 停腔围堵", "top_k": 999},
            },
        },
    )
    assert resp_sop.status_code == 200
    sc_sop = resp_sop.json()["result"]["structuredContent"]
    assert sc_sop["ok"] is True
    assert 1 <= len(sc_sop["documents"]) <= 20

    # Write-gate still blocks forged token with JSON-RPC -32003 / HTTP-equivalent 403 approval_required
    resp_commit = api_client.post(
        "/api/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": "gate-1",
            "method": "tools/call",
            "params": {
                "name": "commit_disposition_order",
                "arguments": {
                    "incident_id": "INC-FORGED",
                    "approval_token": "forged_token_abcdef123456",
                    "expected_version": 1,
                },
            },
        },
    )
    assert resp_commit.status_code == 200
    err = resp_commit.json()["error"]
    assert err["code"] == -32003
    assert err["data"]["code"] == "approval_required"


def test_nl_compiler_blocks_multi_clause_and_negation_qualification_bypass() -> None:
    """Negative security path: unrelated negation/ban clause must NEVER bypass qualification hard matrix."""
    # LOT-W01 is RCP_ETCH_GATE, which is NOT qualified on ETCH-01:CH-A
    bypass_cases = [
        "暂时禁止往 ETCH-02:CH-B 派工；把 LOT-W01 改派到 ETCH-01:CH-A",
        "把 LOT-W01 派给 ETCH-01:CH-A，不要耽误交期",
        "临时禁排 ETCH-02:CH-B；将栅极配方分配给 ETCH-03:CH-A",
    ]
    for instr in bypass_cases:
        res = compile_nl_dispatch_constraint(instr)
        assert res["ok"] is False, f"Expected hard block for bypass attempt: {instr}"
        assert res["violated_rule"] == "qualification_hard_matrix"


def test_nl_compiler_ban_synonyms_clause_splitting_and_lot_id_pm_window_boundary() -> None:
    """Happy path + boundary: 禁排/停派/解除禁排, English min range, & hyphenated LOT-ID inside PM instruction."""
    # 1. "临时禁排" & "解除禁排"
    banned = compile_nl_dispatch_constraint("临时禁排 ETCH-02:CH-B")
    assert banned["ok"] is True
    assert "ETCH-02:CH-B" in banned["constraints"]["temp_banned_chambers"]

    unbanned = compile_nl_dispatch_constraint("解除 ETCH-02:CH-B 禁排", existing_constraints=banned["constraints"])
    assert unbanned["ok"] is True
    assert "ETCH-02:CH-B" not in unbanned["constraints"]["temp_banned_chambers"]

    # 2. Comma-separated PM + 禁排 must not bleed ETCH-02:CH-B into PM window
    combo = compile_nl_dispatch_constraint("ETCH-01:CH-B 2小时后PM保养60分钟，禁排 ETCH-02:CH-B")
    assert combo["ok"] is True
    pm_chambers = [w["chamber_id"] for w in combo["constraints"]["pm_windows"]]
    assert pm_chambers == ["ETCH-01:CH-B"]
    assert combo["constraints"]["pm_windows"][0]["start_min"] == 120
    assert combo["constraints"]["pm_windows"][0]["end_min"] == 180
    assert combo["constraints"]["temp_banned_chambers"] == ["ETCH-02:CH-B"]

    # 3. Hyphenated LOT-202612-05 in PM clause must NOT be misparsed as a clock range (612-05 -> 705~720m)
    lot_pm = compile_nl_dispatch_constraint("处理 LOT-202612-05 后 ETCH-01:CH-B 进行 PM 保养 90 分钟")
    assert lot_pm["ok"] is True
    pm0 = lot_pm["constraints"]["pm_windows"][0]
    assert pm0["chamber_id"] == "ETCH-01:CH-B"
    assert pm0["start_min"] == 0
    assert pm0["end_min"] == 90

    # 4. English minute range "120min-240min"
    en_min = compile_nl_dispatch_constraint("ETCH-02:CH-A 120min-240min PM 保养")
    assert en_min["ok"] is True
    pm_en = en_min["constraints"]["pm_windows"][0]
    assert pm_en["start_min"] == 120
    assert pm_en["end_min"] == 240


def test_constraints_write_readback_loop_and_gantt_initial_chamber_contract(api_client: TestClient) -> None:
    """Write -> Read-Back + Frontend-Backend contract: 禁排 persists cleanly, bypass rejected 422 without bumping version, Gantt consumes initial_chamber."""
    stream_resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert stream_resp.status_code == 200
    _, rec = parse_sse_stream(stream_resp.text)
    inc_id = rec["incident_id"]
    assert rec["version"] == 1

    # Valid constraint update using "临时禁排"
    upd = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "临时禁排 ETCH-02:CH-B", "expected_version": 1},
    )
    assert upd.status_code == 200
    upd_body = upd.json()
    assert upd_body["version"] == 2
    assert "ETCH-02:CH-B" in upd_body["schedule"]["applied_constraints"]["temp_banned_chambers"]

    # Read-Back persisted state
    fetched = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert fetched["version"] == 2
    assert "ETCH-02:CH-B" in fetched["active_constraints"]["temp_banned_chambers"]

    # Compound bypass attempt rejected with 422 and leaves persisted version untouched at v2
    blocked = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "临时禁排 ETCH-01:CH-A；把 LOT-W01 改派到 ETCH-01:CH-A",
            "expected_version": 2,
        },
    )
    assert blocked.status_code == 422
    assert blocked.json()["detail"]["violated_rule"] == "qualification_hard_matrix"
    assert api_client.get(f"/api/supervisor/incidents/{inc_id}").json()["version"] == 2

    # Defensive solver check + Backend->Frontend Gantt contract check (initial_chamber)
    sched = solve_etch_schedule(
        quarantined_chamber="ETCH-03:CH-B",
        down_duration_min=360,
        extra_constraints="corrupt_non_dict",  # type: ignore[arg-type]
    )
    assert sched["ok"] is True
    rerouted_bars = [b for b in sched["optimized_bars"] if b.get("rerouted")]
    assert len(rerouted_bars) >= 1
    assert all(b.get("initial_chamber") for b in rerouted_bars)

    repo_root = Path(__file__).resolve().parents[1]
    gantt_src = (repo_root / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    assert "bar.initial_chamber" in gantt_src
