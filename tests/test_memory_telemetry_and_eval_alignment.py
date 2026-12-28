"""Persistent regression tests for FAB-10 (Linux VmRSS vs cgroup MemoryCurrent telemetry alignment & BFF+CP-SAT mixed load) and FAB-11 (L1~L4 benchmark snapshot & docs alignment)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import httpx
import pytest

import app.bff_proxy as bff_mod
from app.config import get_memory_telemetry
from scripts.load_and_chaos_test import run_bff_cpsat_mixed_load
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------- Category 1: Happy Path — Linux VmRSS + cgroup v2/v1 Telemetry Alignment ----------------


def test_memory_telemetry_aligns_linux_proc_status_and_cgroup_v2_and_v1(tmp_path: Path) -> None:
    """Verify Linux /proc/self/status (VmRSS/RssAnon/RssFile/VmSwap/VmHWM) and cgroup v2/v1 MemoryCurrent parsing."""
    proc_status = tmp_path / "status"
    proc_status.write_text(
        "\n".join(
            [
                "Name:\tuvicorn",
                "VmHWM:\t  102400 kB",
                "VmRSS:\t   93798 kB",
                "RssAnon:\t   52224 kB",
                "RssFile:\t   41574 kB",
                "VmSwap:\t    8192 kB",
            ]
        ),
        encoding="utf-8",
    )

    # cgroup v2 unified hierarchy (matches 2GB Alibaba Cloud ECS systemd MemoryCurrent)
    cg_v2_file = tmp_path / "cgroup_v2"
    cg_v2_file.write_text("0::/system.slice/semiconductor-fab-supervisor.service\n", encoding="utf-8")
    cg_root = tmp_path / "sys_fs_cgroup"
    svc_dir = cg_root / "system.slice" / "semiconductor-fab-supervisor.service"
    svc_dir.mkdir(parents=True)
    (svc_dir / "memory.current").write_text(str(69410816), encoding="utf-8")  # 66.20 MiB
    (svc_dir / "memory.high").write_text(str(200 * 1024 * 1024), encoding="utf-8")
    (svc_dir / "memory.max").write_text("max\n", encoding="utf-8")

    tel_v2 = get_memory_telemetry(
        rss_budget_mb=128.0,
        container_mem_limit_mb=256.0,
        proc_status_path=proc_status,
        proc_cgroup_path=cg_v2_file,
        cgroup_root=cg_root,
    )
    assert tel_v2["metric_source"] == "linux_proc_and_cgroup_v2"
    assert tel_v2["rss_mb"] == 91.6
    assert tel_v2["rss_anon_mb"] == 51.0
    assert tel_v2["rss_file_mb"] == 40.6
    assert tel_v2["vm_swap_mb"] == 8.0
    assert tel_v2["vm_hwm_mb"] == 100.0
    assert tel_v2["cgroup_current_mb"] == 66.2
    assert tel_v2["cgroup_limit_mb"] == 200.0
    assert tel_v2["effective_mb"] == 66.2
    assert tel_v2["delta_vs_cgroup_mb"] == 25.4
    assert tel_v2["within_budget"] is True

    # cgroup v1 legacy hierarchy fallback
    cg_v1_file = tmp_path / "cgroup_v1"
    cg_v1_file.write_text("4:memory:/docker/fab-supervisor\n", encoding="utf-8")
    v1_dir = cg_root / "memory" / "docker" / "fab-supervisor"
    v1_dir.mkdir(parents=True)
    (v1_dir / "memory.usage_in_bytes").write_text(str(72 * 1024 * 1024), encoding="utf-8")
    (v1_dir / "memory.limit_in_bytes").write_text(str(256 * 1024 * 1024), encoding="utf-8")

    tel_v1 = get_memory_telemetry(
        rss_budget_mb=128.0,
        container_mem_limit_mb=256.0,
        proc_status_path=proc_status,
        proc_cgroup_path=cg_v1_file,
        cgroup_root=cg_root,
    )
    assert tel_v1["metric_source"] == "linux_proc_and_cgroup_v1"
    assert tel_v1["cgroup_current_mb"] == 72.0
    assert tel_v1["cgroup_limit_mb"] == 256.0
    assert tel_v1["effective_mb"] == 72.0
    assert tel_v1["delta_vs_cgroup_mb"] == 19.6
    assert tel_v1["within_budget"] is True


# ---------------- Category 2: Boundary & Fallback — Missing/Unlimited cgroup Safe Degradation ----------------


def test_memory_telemetry_gracefully_handles_missing_and_unlimited_cgroup_files(tmp_path: Path) -> None:
    """Missing cgroup files or kernel unlimited sentinels ('max' / >= 1 PiB) degrade cleanly to VmRSS."""
    proc_status = tmp_path / "status"
    proc_status.write_text("VmRSS:\t 65536 kB\n", encoding="utf-8")

    cg_v1_file = tmp_path / "cgroup_v1"
    cg_v1_file.write_text("4:memory:/unlimited\n", encoding="utf-8")
    cg_root = tmp_path / "sys_fs_cgroup"
    unlim_dir = cg_root / "memory" / "unlimited"
    unlim_dir.mkdir(parents=True)
    (unlim_dir / "memory.usage_in_bytes").write_text(str(60 * 1024 * 1024), encoding="utf-8")
    (unlim_dir / "memory.limit_in_bytes").write_text("9223372036854771712\n", encoding="utf-8")

    tel_unlim = get_memory_telemetry(
        proc_status_path=proc_status,
        proc_cgroup_path=cg_v1_file,
        cgroup_root=cg_root,
    )
    assert tel_unlim["cgroup_current_mb"] == 60.0
    assert tel_unlim["cgroup_limit_mb"] is None
    assert tel_unlim["effective_mb"] == 60.0

    # Completely missing cgroup path degrades to linux_proc_only with zero exception
    tel_no_cg = get_memory_telemetry(
        proc_status_path=proc_status,
        proc_cgroup_path=tmp_path / "nonexistent_cgroup",
        cgroup_root=tmp_path / "nonexistent_root",
    )
    assert tel_no_cg["metric_source"] == "linux_proc_only"
    assert tel_no_cg["rss_mb"] == 64.0
    assert tel_no_cg["cgroup_current_mb"] is None
    assert tel_no_cg["effective_mb"] == 64.0
    assert tel_no_cg["delta_vs_cgroup_mb"] is None


# ---------------- Category 3: Mixed Concurrency Load & Negative Upstream Outage Isolation ----------------


def test_bff_keepalive_and_single_thread_cpsat_mixed_concurrency_load_and_isolation() -> None:
    """12-worker mixed BFF+CP-SAT load achieves 0% errors, bounded pool reuse, stable RSS, and isolates upstream 503."""
    from app.main import app

    async def _run_mixed_and_fault() -> tuple[Dict[str, Any], int, int]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            mixed = await run_bff_cpsat_mixed_load(client, concurrency=12, total_requests=36)

            # Negative path: inject a failing upstream for BFF while verifying CP-SAT preview stays 200 OK
            def _failing_upstream(_req: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("simulated_upstream_down")

            loop_id = id(asyncio.get_running_loop())
            bad_client = httpx.AsyncClient(transport=httpx.MockTransport(_failing_upstream))
            prev = bff_mod._BFF_LOOP_CLIENTS.get(loop_id)
            bff_mod._BFF_LOOP_CLIENTS[loop_id] = bad_client
            try:
                r_bff, r_cpsat = await asyncio.gather(
                    client.get("/api/yms/api/yms/lots"),
                    client.post(
                        "/api/supervisor/dispatch/preview",
                        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360},
                    ),
                )
            finally:
                await bad_client.aclose()
                if prev is None:
                    bff_mod._BFF_LOOP_CLIENTS.pop(loop_id, None)
                else:
                    bff_mod._BFF_LOOP_CLIENTS[loop_id] = prev
            return mixed, r_bff.status_code, r_cpsat.status_code

    mixed_res, bff_fault_status, cpsat_status = asyncio.run(_run_mixed_and_fault())
    assert mixed_res["error_count"] == 0
    assert mixed_res["error_rate_pct"] == 0.0
    assert mixed_res["bff_upstream_hits"] == 18
    assert mixed_res["bff_pool_clients_count"] <= 1
    assert mixed_res["p95_latency_ms"] < 3000.0
    assert mixed_res["rss_after_mb"] > 0.0
    assert mixed_res["rss_delta_mb"] < 40.0
    assert bff_fault_status == 503
    assert cpsat_status == 200


# ---------------- Category 4: Frontend-Backend Memory Contract & Benchmark Snapshot Consistency ----------------


def test_protocol_view_and_tracked_benchmark_snapshot_contracts() -> None:
    """ProtocolAndEvalView consumes dual memory telemetry cleanly, and tracked config/benchmark_summary.json passes all gates."""
    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    assert "cgroup_current_mb" in proto_src
    assert "effective_mb" in proto_src
    assert "rss_anon_mb" in proto_src
    assert "rss_file_mb" in proto_src
    assert "bff_cpsat_mixed_load" in proto_src

    bench = json.loads((REPO_ROOT / "config" / "benchmark_summary.json").read_text(encoding="utf-8"))
    assert bench.get("generated_at")
    assert bench.get("eval_profile") == "single_thread_cpsat_five_domain_bff_v2"
    assert bench["l1_ocap_rag"]["modes"]["hybrid"]["hit_at_1_pct"] >= 88.0
    assert bench["l2_multi_agent_ablation"]["modes"]["full_a2a_arbitration"]["top1_accuracy_pct"] >= 90.0
    assert bench["l2_multi_agent_ablation"]["modes"]["full_a2a_arbitration"]["false_quarantine_count"] == 0
    assert bench["l3_ortools_dispatch"]["p95_solve_ms"] < 150.0
    assert bench["l3_ortools_dispatch"]["adversarial_intercept_pct"] >= 100.0
    assert bench["l4_chaos_and_load"]["chaos_safe_degrade_pct"] >= 100.0
    assert bench["l4_chaos_and_load"]["error_rate_pct"] == 0.0
    assert bench["l4_chaos_and_load"]["rss_within_budget"] is True
    mixed_snap = bench["l4_chaos_and_load"].get("bff_cpsat_mixed_load") or {}
    assert mixed_snap.get("error_rate_pct") == 0.0
    assert mixed_snap.get("bff_pool_clients_count") == 1

    # Drift-guard: docs/eval_benchmark.md and README.md must match tracked benchmark_summary.json key figures
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    key_tokens = [
        f"{bench['l3_ortools_dispatch']['hot_lot_delay_reduction_pct']:.2f}%",
        f"{bench['l3_ortools_dispatch']['p95_solve_ms']:.2f} ms",
        str(bench["l3_ortools_dispatch"]["total_q_time_rescued_lots"]),
        str(bench["l3_ortools_dispatch"]["total_q_time_rescued_wafers"]),
        f"{bench['l4_chaos_and_load']['qps']:.2f}",
        f"{mixed_snap['p95_latency_ms']:.2f} ms",
        f"{bench['l4_chaos_and_load']['peak_rss_mb']:.2f} MB",
    ]
    for tok in key_tokens:
        assert tok in eval_doc, f"docs/eval_benchmark.md out of sync with config/benchmark_summary.json: missing '{tok}'"
        assert tok in readme_doc, f"README.md out of sync with config/benchmark_summary.json: missing '{tok}'"


# ---------------- Category 5: Write -> Read-Back Health & Observability Memory Closure ----------------


def test_write_consultation_then_readback_health_and_observability_memory_telemetry(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: running preview + consultation exposes live aligned memory telemetry on /health and /api/observability."""
    r_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360, "wip_scenario_id": "default"},
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["ok"] is True

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    assert done_rec.get("incident_id")

    r_health = api_client.get("/health")
    assert r_health.status_code == 200
    h = r_health.json()
    assert h["status"] == "ok"
    assert isinstance(h.get("memory"), dict)
    assert h["rss_mb"] == h["memory"]["rss_mb"]
    assert h["cgroup_current_mb"] == h["memory"]["cgroup_current_mb"]
    assert h["memory"]["effective_mb"] > 0.0
    assert h["memory"]["metric_source"] in {
        "linux_proc_and_cgroup_v2",
        "linux_proc_and_cgroup_v1",
        "linux_proc_only",
        "windows_working_set",
        "posix_rusage",
    }

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    assert obs["total_incidents"] >= 1
    assert isinstance(obs.get("memory"), dict)
    assert obs["rss_mb"] == obs["memory"]["rss_mb"]
    assert obs["rss_within_budget"] == obs["memory"]["within_budget"]
    assert obs["benchmark_meta"]["all_passed"] is True


# ---------------- Category 6: Round 18 Regressions (FAB-16 / FAB-17 / FAB-18) ----------------


def test_header_memory_alignment_history_race_and_knowledge_abort_contracts() -> None:
    """Verify FAB-16 (header cgroup memory alignment), FAB-17 (history abort/seq & 409 preserveFeedback), and FAB-18 (UnifiedKnowledgeCenter unmount abort & 503 error surfacing)."""
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    bar_src = (REPO_ROOT / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    kc_src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")

    # FAB-16: Top header aligns to cgroup effective_mb & within_budget instead of raw VmRSS false amber alarm
    assert "const memoryTelemetry = health?.memory || observability?.memory || null;" in app_src
    assert "memoryTelemetry?.effective_mb" in app_src
    assert "memoryTelemetry={memoryTelemetry}" in app_src
    assert "memoryTelemetry?.cgroup_current_mb" in bar_src
    assert "memoryTelemetry?.effective_mb" in bar_src
    assert "memoryTelemetry?.within_budget" in bar_src
    assert 'const memBadgeLabel = cgroupVal != null ? "MEM" : "RSS";' in bar_src

    # FAB-17: Historical incident switching aborts prior fetches, guards sequence, and preserves 409 conflict feedback
    assert "historyAbortRef" in app_src
    assert "historyLoadSeqRef" in app_src
    assert "if (historyAbortRef.current) historyAbortRef.current.abort();" in app_src
    assert "preserveFeedback = false" in app_src
    assert app_src.count("handleSelectHistoricalIncident(incidentId, { preserveFeedback: true })") == 2

    # FAB-18: UnifiedKnowledgeCenter aborts all 5 async loaders on unmount/refetch & surfaces YMS/FDC 503 errors with retry
    for ref_name in ("supAbortRef", "ymsKbAbortRef", "ymsGovAbortRef", "fdcKbAbortRef", "fdcGovAbortRef"):
        assert f"if ({ref_name}.current) {ref_name}.current.abort();" in kc_src
    assert "YMS 案例库不可达" in kc_src
    assert "FDC 阈值配置不可达" in kc_src
    assert kc_src.count("重试连接") >= 2
    assert "暂无近期 YMS 归因审计记录" in kc_src


def test_optimistic_lock_409_conflict_readback_consistency(api_client: TestClient) -> None:
    """Write -> Conflict -> Read-Back: stale expected_version returns 409 with current_version and latest schedule remains intact."""
    r_create = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot"},
    )
    assert r_create.status_code == 200
    _, inc = parse_sse_stream(r_create.text)
    inc_id = inc["incident_id"]
    assert inc["version"] == 1

    # Advance version from v1 -> v2 with a valid constraint edit
    r_v2 = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟",
            "expected_version": 1,
        },
    )
    assert r_v2.status_code == 200
    assert r_v2.json()["version"] == 2

    # Stale v1 constraint edit & approve must both return 409 with current_version=2
    r_stale_c = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={
            "instruction": "把 LOT-202612-26 升级为加急 Hot Lot",
            "expected_version": 1,
        },
    )
    assert r_stale_c.status_code == 409
    assert r_stale_c.json()["detail"]["code"] == "version_conflict"
    assert r_stale_c.json()["detail"]["current_version"] == 2

    r_stale_a = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "approved",
            "expected_version": 1,
            "reviewer_note": "stale version attempt",
        },
    )
    assert r_stale_a.status_code == 409
    assert r_stale_a.json()["detail"]["code"] == "version_conflict"
    assert r_stale_a.json()["detail"]["current_version"] == 2

    # Read-Back verifies persisted v2 state matches and was not corrupted by stale 409 requests
    r_read = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_read.status_code == 200
    latest = r_read.json()
    assert latest["version"] == 2
    assert latest["hitl_status"] == "pending"
    assert len(latest["active_constraints"]["pm_windows"]) == 1

