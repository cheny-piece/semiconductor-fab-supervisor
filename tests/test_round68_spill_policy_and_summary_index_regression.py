from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import pytest

from app.arbitration.verifier import _build_compact_llm_prompt_json
from app.config import get_settings
from app.main import app
from app.spill import (
    LocalSpillStore,
    SpillPolicy,
    apply_spill_policy,
    estimate_tokens,
    is_valid_spill_identifier,
    summarize_tool_payload,
)
from app.supervisor.graph import stream_supervisor_incident


def _parse_sse_events(raw_text: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for line in raw_text.splitlines():
        if line.startswith("data:"):
            body = line[len("data:") :].strip()
            if body:
                events.append(json.loads(body))
    return events


def test_spill_policy_inline_vs_spilled_and_domain_summaries(tmp_path: Path) -> None:
    """Category 1 (Core positive): small payloads stay inline; oversized payloads spill with domain summaries & paginated read-back."""
    store = LocalSpillStore(tmp_path / "spills", ttl_seconds=3600, max_total_bytes=2 * 1024 * 1024)
    policy = SpillPolicy(enabled=True, max_inline_tokens=120, ttl_seconds=3600)

    small_payload = {"status": "normal", "defect_pattern": "none", "suspects": []}
    small_out = apply_spill_policy(
        store=store,
        policy=policy,
        session_id="sess-pos-01",
        incident_id="INC-POS-01",
        tool_name="yms-agent",
        round_no=1,
        payload=small_payload,
    )
    assert small_out.spilled is False
    assert small_out.spill_ref is None
    assert small_out.inline_payload == small_payload
    assert store.get_storage_stats()["file_count"] == 0

    oversized_yms = {
        "status": "anomaly",
        "defect_pattern": "Edge-Ring",
        "suspects": [
            {"step_id": "ETCH_MAIN", "tool_id": f"ETCH-0{(i % 3) + 1}", "chamber_id": "CH-A", "note": "x" * 120}
            for i in range(18)
        ],
        "evidence_items": [{"evidence_id": f"YMS:STAT-{i:02d}", "summary": "drift " * 20} for i in range(12)],
    }
    spilled_out = apply_spill_policy(
        store=store,
        policy=policy,
        session_id="sess-pos-01",
        incident_id="INC-POS-01",
        tool_name="yms-agent",
        round_no=1,
        payload=oversized_yms,
    )
    assert spilled_out.spilled is True
    assert spilled_out.spill_ref is not None
    ref = spilled_out.spill_ref
    assert "YMS归因" in ref.summary
    assert "Edge-Ring" in ref.summary
    assert ref.estimated_tokens > 120
    assert ref.to_dict()["retrieve_path"] == f"/api/supervisor/spills/sess-pos-01/{ref.spill_id}"

    # Verify paginated read-back reconstructs exact spilled payload without leaking host paths
    part1 = store.read_spill("sess-pos-01", ref.spill_id, offset=0, limit=500)
    assert part1 is not None
    assert part1["has_more"] is True
    assert str(tmp_path) not in json.dumps(part1["meta"], ensure_ascii=False)
    part2 = store.read_spill("sess-pos-01", ref.spill_id, offset=500, limit=65536)
    assert part2 is not None
    assert part2["has_more"] is False
    reconstructed = json.loads(part1["content"] + part2["content"])
    assert reconstructed["defect_pattern"] == "Edge-Ring"
    assert len(reconstructed["suspects"]) == 18

    # Domain summaries for FDC, blast radius, and CP-SAT
    assert "FDC物理探针" in summarize_tool_payload(
        "fdc-agent:ETCH-02:CH-B", {"tool_id": "ETCH-02", "chamber_id": "CH-B", "status": "fault", "max_z_score": 6.4}
    )
    assert "污染爆炸半径" in summarize_tool_payload(
        "calc_blast_radius", {"evidence_id": "MCP:HOLD-01", "hold_lots": [{"lot_id": "L1"}], "affected_wafer_count": 25}
    )
    assert "CP-SAT排程" in summarize_tool_payload(
        "solve_etch_dispatch_cpsat",
        {"evidence_id": "MCP:SCHED-01", "quarantined_chamber": "ETCH-02:CH-B", "solver_status": "OPTIMAL"},
    )
    assert estimate_tokens("测试中文 token 估算 ABC123") >= 5


def test_spill_ttl_expiry_budget_eviction_and_disabled_policy(tmp_path: Path) -> None:
    """Category 2 (Boundary & empty): disabled policy skips disk, TTL expires lazily & via prune, byte budget evicts oldest."""
    store = LocalSpillStore(tmp_path / "spills", ttl_seconds=60, max_total_bytes=64 * 1024)
    disabled_policy = SpillPolicy(enabled=False, max_inline_tokens=10)
    big_text = "A" * 5000
    out = apply_spill_policy(
        store=store,
        policy=disabled_policy,
        session_id="sess-bound-01",
        incident_id="INC-BOUND-01",
        tool_name="calc_blast_radius",
        round_no=1,
        payload={"raw": big_text},
    )
    assert out.spilled is False
    assert store.list_session_spills("sess-bound-01") == []

    # Write 2 spills and verify TTL expiry on read_spill + prune_expired
    meta1 = store.write_spill(
        session_id="sess-bound-01",
        incident_id="INC-BOUND-01",
        tool_name="fdc-agent",
        round_no=1,
        payload_text="x" * 20000,
        summary="fdc-1",
        estimated_tokens=5000,
        ttl_seconds=60,
    )
    future_ts = time.time() + 120.0
    assert store.read_spill("sess-bound-01", meta1["spill_id"], now_ts=future_ts) is None

    # Write multiple large spills exceeding 64 KiB budget and verify oldest evicted
    ids: List[str] = []
    for idx in range(4):
        m = store.write_spill(
            session_id="sess-budget-01",
            incident_id=f"INC-B-{idx}",
            tool_name="solve_etch_dispatch_cpsat",
            round_no=1,
            payload_text=f"{idx}-" + ("z" * 25000),
            summary=f"sched-{idx}",
            estimated_tokens=6000,
            ttl_seconds=3600,
        )
        ids.append(m["spill_id"])
        time.sleep(0.01)

    prune_dry = store.prune_expired(dry_run=True)
    assert prune_dry["budget_evicted"] >= 1
    assert store.get_storage_stats()["file_count"] == 4

    prune_real = store.prune_expired(dry_run=False)
    assert prune_real["budget_evicted"] >= 1
    assert prune_real["remaining_bytes"] <= 64 * 1024
    assert store.read_spill("sess-budget-01", ids[0]) is None
    assert store.read_spill("sess-budget-01", ids[-1]) is not None


def test_spill_negative_path_traversal_and_io_error_degradation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Category 3 (Negative & misuse): path traversal rejected; disk write errors degrade gracefully without crashing."""
    for bad in ("", "..", "../etc", "sess/sub", "sess\\sub", "a..b", "bad space"):
        assert is_valid_spill_identifier(bad) is False

    store = LocalSpillStore(tmp_path / "spills")
    with pytest.raises(ValueError):
        store.read_spill("../outside", "spill-123")
    with pytest.raises(ValueError):
        store.read_spill("sess-ok", "../secret")

    def _boom(**kwargs: Any) -> Dict[str, Any]:
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_spill", _boom)
    policy = SpillPolicy(enabled=True, max_inline_tokens=20)
    outcome = apply_spill_policy(
        store=store,
        policy=policy,
        session_id="sess-io-err",
        incident_id="INC-IO-ERR",
        tool_name="yms-agent",
        round_no=1,
        payload={"status": "anomaly", "blob": "y" * 2000},
    )
    assert outcome.spilled is False
    assert outcome.spill_ref is None
    assert outcome.spill_error and "OSError" in outcome.spill_error
    assert isinstance(outcome.inline_payload, dict) and outcome.inline_payload.get("truncated") is True


def test_verifier_compact_prompt_keeps_spill_index_bounded() -> None:
    """Category 4 (Contract): LLM prompt JSON includes bounded spill_index without overflowing max_chars."""
    decision = {
        "status": "resolved",
        "joint_confidence": 0.94,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-02",
            "chamber_id": "CH-B",
            "joint_confidence": 0.94,
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
        },
        "secondary_roots": [],
        "falsified_suspects": [],
    }
    spill_refs = [
        {
            "spill_id": f"spill-abc00{i}",
            "tool_name": f"fdc-agent:ETCH-0{(i % 3) + 1}:CH-B",
            "round": 1,
            "estimated_tokens": 2400 + i * 100,
            "summary": f"FDC物理探针超长摘要-{i}-" + ("数据" * 80),
        }
        for i in range(8)
    ]
    raw_json = _build_compact_llm_prompt_json(
        lot_id="LOT-SPILL-01",
        defect_pattern="Edge-Ring",
        conflict_type="CONFLICT_A_CONFOUNDER",
        decision=decision,
        allowed_ids=["YMS:STAT-01", "FDC:SENS-01"],
        spill_refs=spill_refs,
        max_chars=1200,
    )
    parsed = json.loads(raw_json)
    assert "spill_index" in parsed
    assert 1 <= len(parsed["spill_index"]) <= 6
    assert parsed["spill_index"][0]["spill_id"] == "spill-abc000"
    assert len(raw_json) <= 1300


def test_end_to_end_stream_spill_write_read_back_and_observability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Category 5 (Write -> Read-Back E2E): consultation spills oversized results, passes spill_index to LLM, and serves read-back API."""
    db_path = tmp_path / "supervisor_spill.db"
    spill_dir = tmp_path / "spills"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.setenv("SPILL_DIR", str(spill_dir))
    monkeypatch.setenv("SPILL_ENABLED", "true")
    monkeypatch.setenv("SPILL_MAX_INLINE_TOKENS", "120")
    monkeypatch.setenv("TRANSPORT_MODE", "snapshot")

    # 1) Verify stream_supervisor_incident passes compact spill_index into LLM prompt
    captured_prompts: List[str] = []

    async def _fake_llm(messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        captured_prompts.append(messages[-1]["content"])
        parsed_in = json.loads(messages[-1]["content"])
        allowed = parsed_in.get("allowed_evidence_ids") or []
        return (
            json.dumps(
                {
                    "executive_summary": f"经多源物理复核确认主根因，引用 {allowed[0] if allowed else ''}。",
                    "cited_evidence_ids": allowed[:2],
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 120, "completion_tokens": 45},
        )

    async def _run_stream() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        async for ev in stream_supervisor_incident(
            scenario_id="SCEN-19",
            transport_mode="snapshot",
            settings=get_settings(),
            llm_callable=_fake_llm,
        ):
            out.append(ev)
        return out

    stream_events = asyncio.run(_run_stream())
    spilled_events = [e for e in stream_events if e.get("event") == "tool_spilled"]
    assert len(spilled_events) >= 1
    assert captured_prompts, "LLM should have been invoked"
    prompt_obj = json.loads(captured_prompts[0])
    assert "spill_index" in prompt_obj and len(prompt_obj["spill_index"]) >= 1

    done_events = [e for e in stream_events if e.get("event") == "done"]
    assert len(done_events) == 1
    done_rec = done_events[0]["record"]
    assert done_rec["token_usage"]["spill_count"] == len(spilled_events)
    assert len(done_rec["arbitration"]["spill_refs"]) == len(spilled_events)

    # 2) Write -> Read-Back via FastAPI endpoints + observability + admin prune
    client = TestClient(app)
    first_ref = spilled_events[0]["spill_ref"]
    sess_id = first_ref["session_id"]
    spill_id = first_ref["spill_id"]

    list_resp = client.get(f"/api/supervisor/spills/{sess_id}")
    assert list_resp.status_code == 200
    list_data = list_resp.json()
    assert list_data["ok"] is True
    assert list_data["count"] >= 1
    assert any(item["spill_id"] == spill_id for item in list_data["items"])

    read_resp = client.get(f"/api/supervisor/spills/{sess_id}/{spill_id}", params={"offset": 0, "limit": 400})
    assert read_resp.status_code == 200
    read_data = read_resp.json()
    assert read_data["ok"] is True
    assert read_data["returned_chars"] > 0
    assert read_data["meta"]["spill_id"] == spill_id
    assert str(spill_dir) not in json.dumps(read_data["meta"], ensure_ascii=False)

    # Negative API checks: invalid identifier (422) & missing spill (404)
    bad_id_resp = client.get("/api/supervisor/spills/bad..session/spill-01")
    assert bad_id_resp.status_code == 422
    assert bad_id_resp.json()["detail"]["code"] == "invalid_spill_identifier"

    missing_resp = client.get(f"/api/supervisor/spills/{sess_id}/spill-nonexistent")
    assert missing_resp.status_code == 404
    assert missing_resp.json()["detail"]["code"] == "spill_not_found"

    # Observability includes spill_storage telemetry
    obs_resp = client.get("/api/observability")
    assert obs_resp.status_code == 200
    spill_stats = obs_resp.json()["spill_storage"]
    assert spill_stats["file_count"] >= 1
    assert spill_stats["session_count"] >= 1
    assert spill_stats["within_budget"] is True

    # Admin storage prune dry_run includes spill_prune summary
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "spill-test-admin-key")
    prune_resp = client.post(
        "/api/admin/storage/prune",
        json={"keep_recent_incidents": 100, "max_audit_events": 1000, "dry_run": True},
        headers={"X-Role": "admin", "X-API-Key": "spill-test-admin-key"},
    )
    assert prune_resp.status_code == 200
    assert "spill_prune" in prune_resp.json()
    assert prune_resp.json()["spill_prune"]["dry_run"] is True
