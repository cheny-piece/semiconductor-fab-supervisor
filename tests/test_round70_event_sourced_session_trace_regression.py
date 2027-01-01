from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from app.arbitration.verifier import verify_and_finalize_arbitration
from app.config import get_settings
from app.main import app
from app.session_trace import (
    SCHEMA_VERSION,
    JsonlSessionTraceStore,
    build_bad_case_replay_bundle,
    compute_session_stats,
    is_valid_trace_identifier,
    sanitize_args_summary,
)
from app.supervisor.graph import stream_supervisor_incident


def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_path = tmp_path / "supervisor_r70.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_path))
    monkeypatch.delenv("SPILL_DIR", raising=False)
    monkeypatch.delenv("SESSION_TRACE_DIR", raising=False)
    monkeypatch.setenv("TRANSPORT_MODE", "snapshot")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    return db_path


def test_session_trace_store_append_corrupt_tolerance_and_budget_pruning(tmp_path: Path) -> None:
    """Category 1 & 3: Append-only JSONL, crash-truncated line tolerance, TTL & byte-budget pruning."""
    trace_dir = tmp_path / "traces"
    store = JsonlSessionTraceStore(
        trace_dir,
        ttl_seconds=120,
        max_total_bytes=64 * 1024,
    )

    ev1 = store.append_event(
        incident_id="INC-20270101-AAA1",
        session_id="sess-1",
        trace_id="tr-1",
        event_type="session_start",
        payload={"scenario_id": "SCEN-02", "transport_mode": "snapshot"},
    )
    ev2 = store.append_event(
        incident_id="INC-20270101-AAA1",
        session_id="sess-1",
        trace_id="tr-1",
        event_type="model_route",
        payload={
            "engine_mode": "llm_hybrid",
            "invoked_llm": True,
            "prompt_tokens": 500,
            "completion_tokens": 120,
            "prompt_cache_hit_tokens": 400,
            "prompt_cache_miss_tokens": 100,
            "fallback_used": False,
        },
    )
    assert ev1["seq"] == 1
    assert ev2["seq"] == 2
    assert ev1["schema_version"] == SCHEMA_VERSION

    # Simulate partial crash write WITHOUT trailing newline at tail of JSONL
    trace_file = trace_dir / "INC-20270101-AAA1.jsonl"
    with trace_file.open("a", encoding="utf-8") as fh:
        fh.write('{"schema_version":"harness-event/v1","seq":3,"broken_tail')

    # Appending a new valid HITL event after crash-truncated tail MUST self-align with newline
    ev3 = store.append_event(
        incident_id="INC-20270101-AAA1",
        session_id="sess-1",
        trace_id="tr-1",
        event_type="hitl_decision",
        payload={"decision": "approved", "expected_version": 1, "order_id": "ORD-CRASH-OK"},
    )
    assert ev3["seq"] == 3

    events, corrupted, exists = store.read_events("INC-20270101-AAA1")
    assert exists is True
    assert corrupted == 1
    assert len(events) == 3
    assert events[-1]["event_type"] == "hitl_decision"
    assert events[-1]["payload"]["order_id"] == "ORD-CRASH-OK"

    stats = compute_session_stats(events)
    assert stats["schema_version"] == SCHEMA_VERSION
    assert stats["llm_calls"] == 1
    assert stats["prompt_cache_hit_tokens"] == 400
    assert stats["prompt_cache_miss_tokens"] == 100
    assert stats["cache_hit_rate_pct"] == 80.0

    # Simulate TTL expiration
    old_file = trace_dir / "INC-20270101-OLD1.jsonl"
    store.append_event(
        incident_id="INC-20270101-OLD1",
        event_type="session_start",
        payload={"scenario_id": "SCEN-01"},
    )
    expired_mtime = time.time() - 3600
    os.utime(old_file, (expired_mtime, expired_mtime))

    dry = store.prune_expired(dry_run=True)
    assert dry["expired_removed"] == 1
    assert old_file.is_file()

    real = store.prune_expired(dry_run=False)
    assert real["expired_removed"] == 1
    assert not old_file.is_file()
    assert trace_file.is_file()


def test_sanitize_args_and_path_traversal_guard() -> None:
    """Category 4: Secret redaction and strict path-safe identifier whitelist."""
    assert is_valid_trace_identifier("INC-20270101-ABCD1234") is True
    for bad in ("../etc/passwd", "INC/../../x", "INC\\bad", "..", "", "bad space", " INC-LEAD", "INC-TRAIL "):
        assert is_valid_trace_identifier(bad) is False

    sanitized = sanitize_args_summary(
        {
            "lot_id": "LOT-01",
            "approval_token": "tok_secret_value",
            "api_key": "sk-live-secret",
            "nested": {"a": 1, "b": 2},
            "items": [1, 2, 3],
        }
    )
    assert sanitized["lot_id"] == "LOT-01"
    assert sanitized["approval_token"] == "***"
    assert sanitized["api_key"] == "***"
    assert sanitized["nested"] == {"type": "dict", "keys": ["a", "b"]}
    assert sanitized["items"] == {"type": "list", "len": 3}


def test_verifier_records_cache_hit_and_self_correction_trace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Category 1 & 5: Verifier captures prompt_cache_hit_tokens and reflection self_correction trace."""
    _isolate_env(monkeypatch, tmp_path)
    recorded: list[tuple[str, dict]] = []

    calls = {"n": 0}

    async def _mock_llm(_messages):
        calls["n"] += 1
        if calls["n"] == 1:
            # First attempt hallucinates an unregistered citation -> triggers bounded self-correction
            return (
                json.dumps(
                    {
                        "executive_summary": "根据 YMS:FAKE-999 判断根因为 ETCH-03/CH-B。",
                        "cited_evidence_ids": ["YMS:FAKE-999"],
                    },
                    ensure_ascii=False,
                ),
                {
                    "prompt_tokens": 300,
                    "completion_tokens": 60,
                    "prompt_cache_hit_tokens": 180,
                    "prompt_cache_miss_tokens": 120,
                },
            )
        return (
            json.dumps(
                {
                    "executive_summary": "经物理传感器复核确认根因为 ETCH-03/CH-B。",
                    "cited_evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
                },
                ensure_ascii=False,
            ),
            {
                "prompt_tokens": 360,
                "completion_tokens": 55,
                "prompt_cache_hit_tokens": 300,
                "prompt_cache_miss_tokens": 60,
            },
        )

    scored = {
        "status": "resolved",
        "joint_confidence": 0.94,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
        },
        "secondary_roots": [],
        "falsified_suspects": [],
        "score_breakdown": [
            {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False}
        ],
    }
    ev_reg = {
        "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
        "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "rf"},
    }

    decision, usage = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-R70-01",
            defect_pattern="Edge-Ring",
            conflict_type="CONFLICT_A_CONFOUNDER",
            scored_decision=scored,
            ocap_sops=[],
            evidence_registry=ev_reg,
            llm_callable=_mock_llm,
            trace_recorder=lambda ev_t, pl: recorded.append((ev_t, pl)),
        )
    )

    assert decision["cited_evidence_ids"] == ["YMS:STAT-01", "FDC:SENS-01"]
    assert usage["llm_calls"] == 2
    assert usage["reflections"] == 1
    assert usage["fallback_used"] is False
    assert usage["prompt_cache_hit_tokens"] == 480
    assert usage["prompt_cache_miss_tokens"] == 180

    ev_types = [t for t, _ in recorded]
    assert ev_types.count("model_route") == 2
    assert ev_types.count("self_correction") == 2
    assert recorded[-1][0] == "self_correction"
    assert recorded[-1][1]["recovered"] is True


def test_end_to_end_consultation_hitl_edit_reject_replay_and_delete_cascade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Category 2, 3, 4 & 5: Full Write -> Read-Back loop across stream, HITL, trace JSON/JSONL, replay bundle & delete."""
    _isolate_env(monkeypatch, tmp_path)
    # Lower inline spill threshold so tool_spilled also enters the trace stream
    monkeypatch.setenv("SPILL_MAX_INLINE_TOKENS", "64")

    done_rec = None

    async def _run_stream():
        nonlocal done_rec
        async for ev in stream_supervisor_incident(scenario_id="SCEN-19", transport_mode="snapshot"):
            if ev.get("event") == "done":
                done_rec = ev["record"]

    asyncio.run(_run_stream())
    assert done_rec is not None
    inc_id = done_rec["incident_id"]

    with TestClient(app) as client:
        # 1) Read trace JSON
        r_trace = client.get(f"/api/supervisor/incidents/{inc_id}/trace")
        assert r_trace.status_code == 200
        body = r_trace.json()
        assert body["ok"] is True
        assert body["schema_version"] == SCHEMA_VERSION
        assert body["corrupted_lines_skipped"] == 0
        ev_types = [e["event_type"] for e in body["events"]]
        assert ev_types[0] == "session_start"
        assert "tool_call" in ev_types
        assert "tool_result" in ev_types
        assert "tool_spilled" in ev_types
        assert "model_route" in ev_types
        assert "session_end" in ev_types
        assert body["stats"]["spill_count"] >= 1

        # 2) Incremental after_seq & NDJSON download
        first_seq = body["events"][0]["seq"]
        r_inc = client.get(f"/api/supervisor/incidents/{inc_id}/trace?after_seq={first_seq}")
        assert r_inc.status_code == 200
        assert len(r_inc.json()["events"]) == len(body["events"]) - 1

        r_ndjson = client.get(f"/api/supervisor/incidents/{inc_id}/trace?format=jsonl")
        assert r_ndjson.status_code == 200
        assert "application/x-ndjson" in r_ndjson.headers.get("content-type", "")
        parsed_lines = [json.loads(line) for line in r_ndjson.text.strip().splitlines() if line.strip()]
        assert len(parsed_lines) == len(body["events"])

        # 3) HITL NL constraint edit (1 valid + 1 blocked) + Rejection -> appended to same trace
        r_bad_edit = client.post(
            f"/api/supervisor/incidents/{inc_id}/constraints",
            json={"expected_version": 1, "instruction": "全厂所有腔室立刻停机"},
        )
        assert r_bad_edit.status_code == 422

        r_ok_edit = client.post(
            f"/api/supervisor/incidents/{inc_id}/constraints",
            json={"expected_version": 1, "instruction": "L31 升级加急 Hot Lot"},
        )
        assert r_ok_edit.status_code == 200, r_ok_edit.text
        new_ver = r_ok_edit.json()["version"]

        r_rej = client.post(
            f"/api/supervisor/incidents/{inc_id}/approve",
            json={
                "expected_version": new_ver,
                "decision": "rejected",
                "reject_category": "wrong_arbitration",
                "reviewer_note": "Round70 轨迹回放测试驳回",
            },
        )
        assert r_rej.status_code == 200
        pitfall_id = r_rej.json()["pitfall_id"]
        assert pitfall_id

        # 4) Replay bundle combines trace + HITL edits + rejection + replay_input
        r_bundle = client.get(f"/api/evals/bad-cases/{inc_id}/replay-bundle")
        assert r_bundle.status_code == 200
        bundle = r_bundle.json()["bundle"]
        assert bundle["schema_version"] == SCHEMA_VERSION
        assert bundle["bundle_kind"] == "offline_bad_case_replay"
        assert bundle["replay_input"]["scenario_id"] == "SCEN-19"
        assert bundle["stats"]["hitl_edit_count"] == 1
        assert bundle["stats"]["hitl_edit_rejected_count"] == 1
        assert bundle["stats"]["hitl_decision"] == "rejected"
        assert bundle["stats"]["reject_category"] == "wrong_arbitration"
        assert bundle["stats"]["pitfall_id"] == pitfall_id
        assert len(bundle["hitl_edits"]) == 2
        assert len(bundle["hitl_decisions"]) == 1

        # 5) Observability & storage prune include trace_storage / trace_prune
        r_obs = client.get("/api/observability")
        assert r_obs.status_code == 200
        obs = r_obs.json()
        assert obs["trace_storage"]["schema_version"] == SCHEMA_VERSION
        assert obs["trace_storage"]["trace_files"] >= 1
        assert obs["trace_storage"]["within_budget"] is True

        r_prune = client.post(
            "/api/admin/storage/prune",
            headers={"X-Role": "admin"},
            json={"keep_recent_incidents": 100, "max_audit_events": 1000, "dry_run": True},
        )
        assert r_prune.status_code == 200
        assert "trace_prune" in r_prune.json()

        # 6) Negative paths: path traversal & invalid format & 404
        r_bad_id = client.get("/api/supervisor/incidents/..bad/trace")
        assert r_bad_id.status_code == 422
        r_bad_fmt = client.get(f"/api/supervisor/incidents/{inc_id}/trace?format=xml")
        assert r_bad_fmt.status_code == 422
        r_missing = client.get("/api/supervisor/incidents/INC-NOT-EXIST-999/trace")
        assert r_missing.status_code == 404
        r_missing_bundle = client.get("/api/evals/bad-cases/INC-NOT-EXIST-999/replay-bundle")
        assert r_missing_bundle.status_code == 404

        # 7) Admin delete cascades to trace file
        r_del = client.delete(f"/api/supervisor/incidents/{inc_id}", headers={"X-Role": "admin"})
        assert r_del.status_code == 200
        r_after_del = client.get(f"/api/supervisor/incidents/{inc_id}/trace")
        assert r_after_del.status_code == 404


def test_fast_pass_normal_generates_zero_token_session_trace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Category 3: 0-Token fast-pass emits clean fast_pass_0_token model_route trace."""
    _isolate_env(monkeypatch, tmp_path)
    done_rec = None

    async def _run_fast():
        nonlocal done_rec
        async for ev in stream_supervisor_incident(scenario_id="SCEN-01", transport_mode="snapshot"):
            if ev.get("event") == "done":
                done_rec = ev["record"]

    asyncio.run(_run_fast())
    assert done_rec is not None
    inc_id = done_rec["incident_id"]

    cfg = get_settings()
    trace_file = cfg.session_trace_dir / f"{inc_id}.jsonl"
    assert trace_file.is_file()

    with TestClient(app) as client:
        r = client.get(f"/api/supervisor/incidents/{inc_id}/trace")
        assert r.status_code == 200
        stats = r.json()["stats"]
        assert stats["llm_calls"] == 0
        assert stats["total_tokens"] == 0
        assert "fast_pass_0_token" in stats["model_routes"]
        assert stats["final_status"] == "fast_pass_normal"

    bundle = build_bad_case_replay_bundle(r.json()["events"], incident_record=done_rec)
    assert bundle["outcome"]["status"] == "fast_pass_normal"
