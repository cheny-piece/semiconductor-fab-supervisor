"""Persistent 5-category regression tests for FAB-37 (Round 28: docs baseline sync & hygiene drift-guard).

Covers:
1. Happy Path: README.md, docs/eval_benchmark.md, and docs/data_provenance.md stay synchronized to >=228
   regression baseline and document Round 26-27 guardrails (abstention state guard, blind-box neutral wafer IDs,
   dispatch preview validation, BFF config alignment & SSE disconnect cleanup, Stage 3 Chinese error banner).
2. Boundary & Hygiene: Core docs and config JSON/JSONL files are valid UTF-8, non-empty, free of stale
   placeholder tokens (TODO/FIXME/TBD) or legacy regression counts, and all README relative doc links resolve.
3. Negative & Misuse: Security/validation guardrails claimed by README & eval_benchmark are enforced live on
   the API (viewer RBAC 403 on admin prune & flywheel-verify, malformed /dispatch/preview 422, 404 on unknown route).
4. Frontend-Backend & Docs Contract: Frontend components (DispatchGanttPanel, App, ProtocolAndEvalView) and
   documentation agree on key state-machine, error-code, and race-guard symbols.
5. Write -> Read-Back Closure: Running a real snapshot consultation and reading back /health + /api/observability
   returns benchmark_meta, storage, and dual-metric memory telemetry matching docs/eval_benchmark.md claims.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------- Category 1: Happy Path — Round 26-28 Baseline & Feature Docs Sync ----------------


def test_docs_synced_to_fab37_latest_baseline_and_round26_27_features() -> None:
    """README.md, docs/eval_benchmark.md, and docs/data_provenance.md reflect >=228 baseline and Round 26-27 features."""
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    prov_doc = (REPO_ROOT / "docs" / "data_provenance.md").read_text(encoding="utf-8")

    m_readme = re.search(r"(\d+)\s*项", readme_doc)
    m_eval = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_readme is not None, "README.md missing regression test count"
    assert m_eval is not None, "docs/eval_benchmark.md missing regression test count"
    readme_count = int(m_readme.group(1))
    eval_count = int(m_eval.group(1))
    assert readme_count >= 228, f"README.md regression baseline ({readme_count}) lags behind 228+"
    assert eval_count >= 228, f"docs/eval_benchmark.md regression baseline ({eval_count}) lags behind 228+"
    assert readme_count == eval_count, f"README ({readme_count}) != eval_benchmark ({eval_count})"

    for token in (
        "constraint_edit_not_allowed",
        "invalid_extra_constraints",
        "MAX_JSON_BODY_BYTES",
        "is_disconnected()",
        "sim_<hex>_w1",
        "驳回并登记避坑案例",
        "390px",
    ):
        assert token in readme_doc, f"README.md missing Round 26-27 token '{token}'"

    for token in (
        "constraint_edit_not_allowed",
        "invalid_extra_constraints",
        "MAX_JSON_BODY_BYTES",
        "is_disconnected()",
        "sim_<hex>_w1",
        "canApproveAndEditSchedule",
        "canRejectForFlywheel",
        "formatConstraintAlert()",
        "activeIncidentIdRef",
    ):
        assert token in eval_doc, f"docs/eval_benchmark.md missing Round 26-27 token '{token}'"

    for token in ("sim_<hex>_w1", "blind_box_sealed", "sim_incident_mismatch", "DEMO_PROTECT_DELETE=1"):
        assert token in prov_doc, f"docs/data_provenance.md missing blind-box guardrail token '{token}'"


# ---------------- Category 2: Boundary & Hygiene — Clean UTF-8, Valid Links & Zero Stale Placeholders ----------------


def test_docs_and_config_hygiene_valid_links_and_no_stale_placeholders() -> None:
    """Core docs and tracked configs are non-empty UTF-8 with valid local links and no stale placeholders."""
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    prov_doc = (REPO_ROOT / "docs" / "data_provenance.md").read_text(encoding="utf-8")

    # No stale placeholder markers or outdated baseline numbers in primary docs
    for name, content in (("README.md", readme_doc), ("docs/eval_benchmark.md", eval_doc), ("docs/data_provenance.md", prov_doc)):
        assert len(content.strip()) > 500, f"{name} unexpectedly short"
        for banned in ("TODO", "FIXME", "TBD", "5 步活体因果主轴"):
            assert banned not in content, f"{name} contains stale token '{banned}'"

    assert "202 项" not in readme_doc
    assert "202 passed" not in eval_doc

    # Verify intra-repo relative markdown links in README.md resolve to real files
    for rel_link in ("docs/eval_benchmark.md", "docs/data_provenance.md"):
        assert f"({rel_link})" in readme_doc
        assert (REPO_ROOT / rel_link).is_file(), f"Broken README link: {rel_link}"

    # Verify tracked benchmark_summary.json and OCAP KB jsonl parse cleanly without corruption
    bench = json.loads((REPO_ROOT / "config" / "benchmark_summary.json").read_text(encoding="utf-8"))
    assert bench["l1_ocap_rag"]["kb_chunk_count"] >= 30
    kb_lines = [
        line.strip()
        for line in (REPO_ROOT / "config" / "ocap_and_arbitration_kb.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(kb_lines) == bench["l1_ocap_rag"]["kb_chunk_count"]
    for raw in kb_lines:
        row = json.loads(raw)
        assert row.get("evidence_id") and row.get("title") and row.get("body")


# ---------------- Category 3: Negative & Misuse — Documented Guardrails Enforced Live on API ----------------


def test_documented_security_and_validation_guardrails_enforced_live(api_client: TestClient) -> None:
    """Security and validation guardrails documented in README/eval_benchmark are actively enforced by the API."""
    # Viewer cannot invoke admin storage prune or flywheel verification
    r_prune = api_client.post(
        "/api/admin/storage/prune",
        headers={"X-Role": "viewer"},
        json={"dry_run": True},
    )
    assert r_prune.status_code == 403

    r_flywheel = api_client.post(
        "/api/evals/flywheel-verify",
        headers={"X-Role": "viewer"},
    )
    assert r_flywheel.status_code == 403

    # Malformed extra_constraints on /dispatch/preview returns structured 422 (never 500)
    r_bad_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "extra_constraints": {"pm_windows": "not_a_list"}},
    )
    assert r_bad_prev.status_code == 422
    assert r_bad_prev.json()["detail"]["code"] == "invalid_extra_constraints"

    # Non-existent API route cleanly returns 404 (not SPA fallback HTML)
    r_missing = api_client.get("/api/supervisor/nonexistent-doc-check")
    assert r_missing.status_code == 404


# ---------------- Category 4: Frontend-Backend & Docs Symbol Alignment Contract ----------------


def test_frontend_code_and_docs_symbol_contract_alignment() -> None:
    """Frontend symbols cited in docs/eval_benchmark.md actually exist in current frontend components."""
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    bff_src = (REPO_ROOT / "app" / "bff_proxy.py").read_text(encoding="utf-8")

    for sym in ("canApproveAndEditSchedule", "canRejectForFlywheel", "formatConstraintAlert", "constraint_edit_not_allowed"):
        assert sym in gantt_src, f"DispatchGanttPanel.jsx missing documented symbol '{sym}'"
    for sym in ("activeIncidentIdRef", "actionSeqRef", "wipPreviewAbortRef", "invalidateInFlightActions"):
        assert sym in app_src, f"App.jsx missing documented symbol '{sym}'"
    assert "execCommand" in proto_src
    assert "is_disconnected" in bff_src
    assert "max_json_body_bytes" in bff_src


# ---------------- Category 5: Write -> Read-Back Closure — Live Observability Matches Documented Telemetry ----------------


def test_write_consultation_then_readback_observability_matches_documented_telemetry(api_client: TestClient) -> None:
    """Write -> Read-Back: after persisting an incident, /health and /api/observability match documented schema."""
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    assert done_rec.get("incident_id")

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    assert obs["total_incidents"] >= 1

    # Storage telemetry documented in Section 6 of docs/eval_benchmark.md
    storage = obs.get("storage") or {}
    assert storage.get("storage_budget_mb") == 64.0
    assert isinstance(storage.get("total_size_mb"), (int, float))
    assert storage.get("within_budget") is True
    assert isinstance(storage.get("tables"), dict)
    assert storage["tables"].get("incidents", 0) >= 1

    # Benchmark metadata & dual-metric memory telemetry
    bench_meta = obs.get("benchmark_meta") or {}
    assert bench_meta.get("all_passed") is True
    assert bench_meta.get("source")
    mem = obs.get("memory") or {}
    assert mem.get("rss_budget_mb") == 128.0
    assert mem.get("container_mem_limit_mb") == 256.0
    assert mem.get("effective_mb", 0) > 0
