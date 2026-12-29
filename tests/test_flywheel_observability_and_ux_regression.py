"""Persistent regression tests for FAB-09 (M2 bad-case flywheel observability & benchmark provenance) and FAB-15 (Knowledge & Protocol UX guide/declutter)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import VALID_REJECT_CATEGORIES
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------- Category 1: Happy Path — Flywheel Summary, Benchmark Provenance & Isolated Self-Check ----------------


def test_observability_and_flywheel_summary_expose_benchmark_meta_and_replay_self_check(
    api_client: TestClient,
) -> None:
    """Observability and flywheel-summary expose benchmark source/timestamps/L1-L4 gates and isolated sandbox verify passes 4/4."""
    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()

    meta = obs.get("benchmark_meta") or {}
    assert meta.get("source") in {"logs/benchmark_summary.json", "config/benchmark_summary.json"}
    assert meta.get("generated_at")
    assert meta.get("file_updated_at")
    assert meta.get("total_levels") == 4
    assert meta.get("passed_count") == 4
    assert meta.get("all_passed") is True
    assert meta.get("levels_passed") == {"L1": True, "L2": True, "L3": True, "L4": True}

    r_sum = api_client.get("/api/evals/flywheel-summary")
    assert r_sum.status_code == 200
    s_body = r_sum.json()
    assert s_body["ok"] is True
    assert s_body["replay_endpoint"] == "/api/evals/flywheel-verify"
    assert s_body["benchmark_meta"]["all_passed"] is True
    assert s_body["flywheel"]["zero_verified_pollution"] is True

    # Run controlled isolated-sandbox flywheel verification
    r_ver = api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "approver"})
    assert r_ver.status_code == 200
    v_body = r_ver.json()
    assert v_body["ok"] is True
    assert v_body["isolated_sandbox"] is True
    assert v_body["generated_pitfall_id"].startswith("PITFALL-")
    assert v_body["checked_at"]
    assert v_body["duration_ms"] >= 0
    assert v_body["checks"] == {
        "reject_persisted": True,
        "zero_verified_pollution": True,
        "export_lossless": True,
        "pitfall_injected_on_replay": True,
    }

    # Latest replay check status is surfaced in observability, flywheel-summary, and knowledge/cases
    assert api_client.get("/api/observability").json()["last_replay_check"]["ok"] is True
    assert api_client.get("/api/evals/flywheel-summary").json()["last_replay_check"]["ok"] is True
    assert api_client.get("/api/supervisor/knowledge/cases").json()["last_replay_check"]["ok"] is True


# ---------------- Category 2: Boundary & Empty States — Isolated Verify Zero Live DB Side-Effects ----------------


def test_empty_db_flywheel_defaults_and_isolated_verify_never_mutates_live_db(
    api_client: TestClient,
) -> None:
    """Fresh SQLite starts with clean zero flywheel counts, and running flywheel-verify must never pollute live DB."""
    before_cases = api_client.get("/api/supervisor/knowledge/cases").json()
    assert before_cases["verified_count"] == 0
    assert before_cases["pitfall_count"] == 0
    assert before_cases["flywheel_summary"]["total_pitfall_hits"] == 0
    assert before_cases["flywheel_summary"]["pitfall_injected_incidents_count"] == 0
    assert before_cases["flywheel_summary"]["reject_category_breakdown"] == {}
    assert before_cases["flywheel_summary"]["zero_verified_pollution"] is True

    r_ver = api_client.post("/api/evals/flywheel-verify")
    assert r_ver.status_code == 200
    assert r_ver.json()["ok"] is True

    after_obs = api_client.get("/api/observability").json()
    after_cases = api_client.get("/api/supervisor/knowledge/cases").json()
    assert after_obs["total_incidents"] == 0
    assert after_cases["verified_count"] == 0
    assert after_cases["pitfall_count"] == 0
    assert after_cases["flywheel_summary"]["total_pitfall_hits"] == 0


# ---------------- Category 3: Negative Paths — RBAC Enforcement on Flywheel Verify ----------------


def test_flywheel_verify_blocks_viewer_and_invalid_roles(api_client: TestClient) -> None:
    """Read-only viewer and unsupported X-Role headers must receive 403 on POST /api/evals/flywheel-verify."""
    r_viewer = api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "viewer"})
    assert r_viewer.status_code == 403
    assert r_viewer.json()["detail"]["code"] == "rbac_forbidden"

    r_bad = api_client.post("/api/evals/flywheel-verify", headers={"X-Role": "guest"})
    assert r_bad.status_code == 403
    assert r_bad.json()["detail"]["code"] == "invalid_role"


# ---------------- Category 4: Frontend-Backend UX & Observability Contracts (FAB-09 & FAB-15) ----------------


def test_knowledge_and_protocol_views_enforce_fab09_and_fab15_ux_contracts() -> None:
    """Verify UnifiedKnowledgeCenter and ProtocolAndEvalView provide 1-sentence guides, cross-page links, flywheel telemetry, benchmark timestamps, and collapsed protocol debugger."""
    kb_src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    # UnifiedKnowledgeCenter: 1-sentence business guide, cross-module jumps, flywheel hit stats & sandbox self-check
    assert "SUBTAB_GUIDE" in kb_src
    assert "工厂知识、应急规程与避坑记忆中心" in kb_src
    assert "onNavigateTab" in kb_src
    assert "避坑回放飞轮状态" in kb_src
    assert "零污染隔离正常" in kb_src
    assert "/api/evals/flywheel-verify" in kb_src
    assert "运行飞轮自检" in kb_src
    assert "历史避坑命中" in kb_src
    assert "命中 {hits} 次" in kb_src

    # ProtocolAndEvalView: conclusion-first L1-L4 + M2 flywheel + benchmark provenance + collapsed debugger + Chinese enum mapping
    assert "评测证据链与系统健康看板" in proto_src
    assert "benchmark_meta" in proto_src
    assert "file_updated_at" in proto_src
    assert "M2 坏案例回放飞轮" in proto_src
    assert "/api/evals/flywheel-verify" in proto_src
    assert "沙箱回放自检" in proto_src
    assert "const [showProtocolDebugger, setShowProtocolDebugger] = useState(false);" in proto_src
    assert "底层协议契约与 MCP 实时调试台" in proto_src
    assert "管理知识与避坑库" in proto_src
    assert "返回总控仲裁" in proto_src
    assert "formatRejectCategoryLabel" in proto_src
    labels_src = (REPO_ROOT / "frontend" / "src" / "utils" / "labels.js").read_text(encoding="utf-8")
    for cat in sorted(VALID_REJECT_CATEGORIES):
        assert cat in labels_src, f"Shared labels.js missing Chinese label for reject_category '{cat}'"

    # App wires cross-page navigation callbacks into both views
    assert "onNavigateTab={handleSwitchTab}" in app_src
    assert 'onOpenKnowledge={() => handleOpenKnowledge("supervisor")}' in app_src


# ---------------- Category 5: Write -> Read-Back Closure (Reject -> Replay -> Hit Stats Visible Everywhere) ----------------


def test_rejected_bad_case_replay_updates_hit_counts_across_observability_and_knowledge_apis(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: rejecting SCEN-10 then re-running SCEN-10 increments pitfall hit stats across all 3 endpoints."""
    # 1. Run initial SCEN-10 consultation
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r1.status_code == 200
    _, inc1 = parse_sse_stream(r1.text)

    # 2. Reject via HITL gate -> creates PITFALL-*
    rej = api_client.post(
        f"/api/supervisor/incidents/{inc1['incident_id']}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": inc1["version"],
            "reject_category": "wrong_arbitration",
            "reviewer_note": "回归验收：请优先核验邻腔 PM 履历再隔离",
        },
    )
    assert rej.status_code == 200
    pitfall_id = rej.json()["pitfall_id"]
    assert pitfall_id

    # 3. Re-run SCEN-10 -> injects PITFALL-* into arbitration.pitfall_warnings
    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r2.status_code == 200
    _, inc2 = parse_sse_stream(r2.text)
    injected = (inc2.get("arbitration") or {}).get("pitfall_warnings") or []
    assert injected and injected[0]["pitfall_id"] == pitfall_id

    # 4. Read-back across /api/supervisor/knowledge/cases, /api/observability, and /api/evals/flywheel-summary
    cases_body = api_client.get("/api/supervisor/knowledge/cases").json()
    assert cases_body["pitfall_count"] == 1
    assert cases_body["verified_count"] == 0
    pf_row = next((p for p in cases_body["pitfall_cases"] if p["pitfall_id"] == pitfall_id), None)
    assert pf_row is not None
    assert pf_row["hit_count"] == 1
    assert pf_row["last_hit_at"]
    assert cases_body["flywheel_summary"]["total_pitfall_hits"] == 1
    assert cases_body["flywheel_summary"]["pitfall_injected_incidents_count"] == 1
    assert cases_body["flywheel_summary"]["reject_category_breakdown"] == {"wrong_arbitration": 1}
    assert cases_body["flywheel_summary"]["zero_verified_pollution"] is True

    obs_flywheel = api_client.get("/api/observability").json()["memory_flywheel"]
    assert obs_flywheel["pitfall_cases_count"] == 1
    assert obs_flywheel["total_pitfall_hits"] == 1
    assert obs_flywheel["pitfall_injected_incidents_count"] == 1
    assert obs_flywheel["zero_verified_pollution"] is True

    sum_flywheel = api_client.get("/api/evals/flywheel-summary").json()["flywheel"]
    assert sum_flywheel["total_pitfall_hits"] == 1
    assert sum_flywheel["reject_category_breakdown"] == {"wrong_arbitration": 1}
