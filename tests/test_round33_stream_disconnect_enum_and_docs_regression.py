"""Persistent 5-category regression tests for Round 33 (FAB-47, FAB-48).

Covers:
1. Happy Path: Case-insensitive/whitespace-padded valid transport_mode & detection_source normalize
   cleanly on /api/supervisor/incidents/stream, /scenarios, and /mesh; stream completes cleanly when
   is_disconnected reports False.
2. Boundary & Hygiene: Empty/omitted transport_mode & detection_source default gracefully without
   breaking backward compatibility; README.md and docs/eval_benchmark.md stay synchronized at >=257
   passed with Round 32-33 security/state-machine/stream hardening tokens and zero stale counts.
3. Negative & Misuse: Misspelled/unknown transport_mode or detection_source returns structured 422
   (invalid_transport_mode / invalid_detection_source with allowed list and Chinese reason) instead
   of silently falling back; mid-stream client disconnect cancels the background LangGraph runner
   promptly and releases _ACTIVE_CONTEXTS without persisting partial incidents.
4. Frontend-Backend & Docs Contract: app/main.py wires request.is_disconnected into
   stream_supervisor_incident, handles CancelledError/GeneratorExit cleanly, and documents match
   live API error codes & Round 32-33 symbols.
5. Write -> Read-Back Closure: Running a valid consultation with explicit detection_source="cp_wat"
   persists the normalized detection_source on read-back via GET /api/supervisor/incidents/{id},
   while a rejected invalid enum call creates zero incident records.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import SQLiteSupervisorStore
from app.supervisor import graph as supervisor_graph
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Normalized Valid Enums & Connected Stream ----------------


def test_round33_happy_path_valid_transport_and_detection_source_normalize_cleanly(
    api_client: TestClient,
) -> None:
    # Whitespace & uppercase valid transport_mode on /scenarios and /mesh normalize cleanly
    r_scen = api_client.get("/api/supervisor/scenarios", params={"transport_mode": "  SNAPSHOT  "})
    assert r_scen.status_code == 200, r_scen.text
    assert r_scen.json()["transport_mode"] == "snapshot"

    r_mesh = api_client.get("/api/supervisor/mesh", params={"transport_mode": " Snapshot "})
    assert r_mesh.status_code == 200, r_mesh.text
    assert r_mesh.json()["transport_mode"] == "snapshot"

    # Valid uppercase/padded transport_mode and detection_source on /incidents/stream succeed
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={
            "scenario_id": "SCEN-10",
            "transport_mode": " SNAPSHOT ",
            "detection_source": " INLINE_AEI ",
        },
    )
    assert r_stream.status_code == 200, r_stream.text
    events, done_rec = parse_sse_stream(r_stream.text)
    assert len(events) >= 2
    assert done_rec.get("incident_id")
    assert done_rec.get("transport_mode") == "snapshot"
    assert done_rec.get("detection_source") == "inline_aei"


# ---------------- Category 2: Boundary & Hygiene — Empty Defaults & 257+ Docs Baseline ----------------


def test_round33_boundary_empty_enum_defaults_and_docs_baseline_sync(
    api_client: TestClient,
) -> None:
    # Blank/whitespace-only optional transport_mode and detection_source fall back to defaults cleanly
    r_scen = api_client.get("/api/supervisor/scenarios", params={"transport_mode": "   "})
    assert r_scen.status_code == 200, r_scen.text
    assert r_scen.json()["transport_mode"] in {"snapshot", "live"}

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={
            "scenario_id": "SCEN-01",
            "transport_mode": "  ",
            "detection_source": "",
        },
    )
    assert r_stream.status_code == 200, r_stream.text
    _, done_rec = parse_sse_stream(r_stream.text)
    assert done_rec["status"] == "fast_pass_normal"

    # Docs baseline synchronization (README.md == docs/eval_benchmark.md >= 257, zero stale 247 count)
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")

    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm is not None and m_ev is not None
    rm_cnt = int(m_rm.group(1))
    ev_cnt = int(m_ev.group(1))
    assert rm_cnt >= 257, f"README.md baseline {rm_cnt} lags behind 257"
    assert ev_cnt >= 257, f"docs/eval_benchmark.md baseline {ev_cnt} lags behind 257"
    assert rm_cnt == ev_cnt, f"README ({rm_cnt}) != eval_benchmark ({ev_cnt})"
    assert "247 项" not in readme_doc
    assert "247 passed" not in eval_doc

    for token in (
        "buildApproverHeaders()",
        "rejection_not_allowed",
        "invalid_transport_mode",
        "invalid_detection_source",
        "request.is_disconnected()",
    ):
        assert token in readme_doc, f"README.md missing Round 32-33 token '{token}'"
        assert token in eval_doc, f"docs/eval_benchmark.md missing Round 32-33 token '{token}'"


# ---------------- Category 3: Negative & Misuse — 422 Enum Reject & Disconnect Cancellation ----------------


def test_round33_negative_invalid_enums_return_422_and_client_disconnect_cancels_runner(
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) Misspelled transport_mode returns structured 422 on all 3 endpoints
    for method, path, kwargs in (
        ("GET", "/api/supervisor/scenarios", {"params": {"transport_mode": "liv"}}),
        ("GET", "/api/supervisor/mesh", {"params": {"transport_mode": "mock"}}),
        (
            "POST",
            "/api/supervisor/incidents/stream",
            {"json": {"scenario_id": "SCEN-10", "transport_mode": "snapshots"}},
        ),
    ):
        resp = api_client.request(method, path, **kwargs)
        assert resp.status_code == 422, (path, resp.status_code, resp.text)
        detail = resp.json()["detail"]
        assert detail["code"] == "invalid_transport_mode"
        assert detail["allowed"] == ["live", "snapshot"]
        assert "不支持的传输模式" in detail["reason"]

    # 2) Misspelled detection_source returns structured 422 on /incidents/stream
    r_bad_det = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "detection_source": "wat_only"},
    )
    assert r_bad_det.status_code == 422, r_bad_det.text
    det_detail = r_bad_det.json()["detail"]
    assert det_detail["code"] == "invalid_detection_source"
    assert det_detail["allowed"] == ["auto", "cp_wat", "inline_aei"]
    assert "不支持的检出口径" in det_detail["reason"]

    # 3) Client disconnect mid-consultation cancels background LangGraph runner & cleans _ACTIVE_CONTEXTS
    runner_cancelled = False
    iso_store = SQLiteSupervisorStore(tmp_path / "disconnect_cancel_33.db")

    async def _run_disconnect_scenario() -> None:
        runner_started = asyncio.Event()
        disconnected_flag = False

        class _SlowFakeGraph:
            async def ainvoke(self, initial_state: Dict[str, Any]) -> Dict[str, Any]:
                nonlocal runner_cancelled
                runner_started.set()
                try:
                    await asyncio.sleep(30.0)
                    return dict(initial_state)
                except asyncio.CancelledError:
                    runner_cancelled = True
                    raise

        monkeypatch.setattr(supervisor_graph, "get_compiled_supervisor_graph", lambda: _SlowFakeGraph())

        async def _is_disconnected() -> bool:
            return disconnected_flag

        async def _flip_disconnect() -> None:
            nonlocal disconnected_flag
            await runner_started.wait()
            await asyncio.sleep(0.03)
            disconnected_flag = True

        flipper = asyncio.create_task(_flip_disconnect())
        yielded = []
        try:
            async for ev in supervisor_graph.stream_supervisor_incident(
                scenario_id="SCEN-10",
                transport_mode="snapshot",
                store=iso_store,
                is_disconnected=_is_disconnected,
                disconnect_poll_interval=0.02,
            ):
                yielded.append(ev)
        finally:
            await flipper

        assert yielded == []

    asyncio.run(asyncio.wait_for(_run_disconnect_scenario(), timeout=3.0))
    assert runner_cancelled is True, "Expected slow LangGraph runner to be cancelled promptly on disconnect"
    assert iso_store.count_incidents() == 0, "Cancelled consultation must not persist an orphan incident"
    with supervisor_graph._CTX_LOCK:
        assert len(supervisor_graph._ACTIVE_CONTEXTS) == 0


# ---------------- Category 4: Frontend-Backend & API Wiring Contract ----------------


def test_round33_stream_disconnect_and_enum_validation_wiring_contract() -> None:
    main_src = (REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8")
    graph_src = (REPO_ROOT / "app" / "supervisor" / "graph.py").read_text(encoding="utf-8")

    for sym in (
        "VALID_TRANSPORT_MODES",
        "VALID_DETECTION_SOURCES",
        "_normalize_optional_transport_mode",
        "_normalize_detection_source",
        "is_disconnected=request.is_disconnected",
        "await request.is_disconnected()",
        "except (asyncio.CancelledError, GeneratorExit):",
    ):
        assert sym in main_src, f"app/main.py missing Round 33 contract symbol '{sym}'"

    for sym in (
        "is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None",
        "disconnect_poll_interval",
        "await _client_disconnected()",
        "except (asyncio.CancelledError, GeneratorExit):",
    ):
        assert sym in graph_src, f"app/supervisor/graph.py missing Round 33 contract symbol '{sym}'"


# ---------------- Category 5: Write -> Read-Back Closure — Persisted Detection Source & Zero Polluted Rows ----------------


def test_round33_write_readback_detection_source_persisted_and_invalid_enum_writes_nothing(
    api_client: TestClient,
) -> None:
    before_total = api_client.get("/api/supervisor/incidents", params={"summary": True}).json()["total_matched"]

    # Invalid enum request must fail fast with 422 and persist zero incidents
    r_bad = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "detection_source": "invalid_window"},
    )
    assert r_bad.status_code == 422
    assert api_client.get("/api/supervisor/incidents", params={"summary": True}).json()["total_matched"] == before_total

    # Valid explicit detection_source="cp_wat" persists and reads back accurately via GET /incidents/{id}
    r_ok = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot", "detection_source": "cp_wat"},
    )
    assert r_ok.status_code == 200, r_ok.text
    _, done_rec = parse_sse_stream(r_ok.text)
    inc_id = done_rec["incident_id"]

    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    persisted = r_get.json()
    assert persisted["detection_source"] == "cp_wat"
    assert (persisted.get("blast_radius") or {}).get("effective_window_hours") == 96
    assert api_client.get("/api/supervisor/incidents", params={"summary": True}).json()["total_matched"] == before_total + 1
