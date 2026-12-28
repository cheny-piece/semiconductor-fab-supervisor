"""Regression tests for FAB-03 (lazy heavy imports & low cold-start RSS) and FAB-04 (observability & L1~L4 benchmark contract)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

from fastapi.testclient import TestClient
import pytest


def test_cold_start_health_mesh_observability_do_not_eagerly_load_heavy_packages(
    tmp_path: Path,
) -> None:
    """FAB-03 core contract: booting app + /health + /api/supervisor/mesh + /api/observability must NOT import ortools, langgraph, numpy, or mcp.server.fastmcp."""
    repo_root = Path(__file__).resolve().parents[1]
    script = textwrap.dedent(
        """
        import json
        import sys
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        h = client.get("/health")
        m = client.get("/api/supervisor/mesh")
        o = client.get("/api/observability")

        heavy_loaded = {
            "ortools": any(k == "ortools" or k.startswith("ortools.") for k in sys.modules),
            "langgraph": any(k == "langgraph" or k.startswith("langgraph.") for k in sys.modules),
            "numpy": any(k == "numpy" or k.startswith("numpy.") for k in sys.modules),
            "fastmcp": any(k.startswith("mcp.server.fastmcp") for k in sys.modules),
        }
        print(
            json.dumps(
                {
                    "health_status": h.status_code,
                    "health_body": h.json(),
                    "mesh_status": m.status_code,
                    "mesh_tools_count": len(m.json().get("mcp_tools") or []),
                    "obs_status": o.status_code,
                    "obs_has_benchmark": bool(o.json().get("benchmark_summary")),
                    "heavy_loaded": heavy_loaded,
                }
            )
        )
        """
    )
    env = os.environ.copy()
    env["SUPERVISOR_DB_PATH"] = str(tmp_path / "cold_start.db")
    env["TRANSPORT_MODE"] = "snapshot"

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"Subprocess failed:\nSTDOUT={proc.stdout}\nSTDERR={proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])

    assert payload["health_status"] == 200
    assert payload["health_body"]["status"] == "ok"
    assert payload["health_body"]["cpsat_ready"] is True
    assert payload["health_body"]["sqlite_ready"] is True
    assert payload["health_body"]["ocap_kb_ready"] is True
    assert payload["mesh_status"] == 200
    assert payload["mesh_tools_count"] == 4
    assert payload["obs_status"] == 200
    assert payload["obs_has_benchmark"] is True

    # Crucial FAB-03 guarantee: none of the heavy C/graph stacks loaded before actual solve/consultation
    assert payload["heavy_loaded"] == {
        "ortools": False,
        "langgraph": False,
        "numpy": False,
        "fastmcp": False,
    }


def test_lazy_fastmcp_attr_and_cpsat_solve_still_work_on_demand() -> None:
    """FAB-03 compatibility: lazy PEP 562 mcp_app attribute and on-demand CP-SAT solve work identically."""
    import app.mcp_server.fab_dispatch_mcp as mcp_mod

    tools = mcp_mod.list_mcp_tools()
    assert len(tools) == 4

    # Accessing mcp_app / mcp via PEP 562 __getattr__ must succeed cleanly (FastMCP on py>=3.10 or None on py3.9)
    assert mcp_mod.mcp_app is mcp_mod.mcp

    # On-demand CP-SAT solve via MCP wrapper still finds OPTIMAL schedule
    sched = mcp_mod.solve_etch_dispatch_cpsat(quarantined_chamber="ETCH-03:CH-B", down_duration_min=360)
    assert sched["ok"] is True
    assert sched["solver_status"] in {"OPTIMAL", "FEASIBLE"}
    assert sched["quarantined_chamber"] == "ETCH-03:CH-B"


def test_observability_benchmark_summary_contract_and_fallback_precedence(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """FAB-04 Happy Path + Boundary + Negative corrupt-file fallback + Frontend contract check."""
    # 1. Missing primary logs/benchmark_summary.json -> falls back to tracked config/benchmark_summary.json
    missing_path = tmp_path / "nonexistent_benchmark.json"
    monkeypatch.setenv("BENCHMARK_SUMMARY_PATH", str(missing_path))

    resp = api_client.get("/api/observability")
    assert resp.status_code == 200
    body = resp.json()

    assert body["rss_budget_mb"] == 128.0
    assert body["container_mem_limit_mb"] == 256.0
    assert body["benchmark_source"] == "config/benchmark_summary.json"
    assert isinstance(body["total_incidents"], int)
    assert isinstance(body["total_tokens"], int)
    assert "used_calls" in body["quota"]
    assert "remaining_calls" in body["quota"]

    bench = body["benchmark_summary"]
    assert isinstance(bench, dict)
    for required_key in (
        "l1_ocap_rag",
        "l2_multi_agent_ablation",
        "l3_ortools_dispatch",
        "l4_chaos_and_load",
    ):
        assert required_key in bench, f"Missing {required_key} in benchmark_summary"
    assert bench["l1_ocap_rag"]["modes"]["hybrid"]["hit_at_1_pct"] >= 88.0
    assert bench["l2_multi_agent_ablation"]["modes"]["full_a2a_arbitration"]["top1_accuracy_pct"] >= 90.0
    assert bench["l3_ortools_dispatch"]["adversarial_intercept_pct"] == 100.0
    assert bench["l4_chaos_and_load"]["rss_budget_mb"] == 128.0

    # 2. Negative path: corrupt JSON in primary logs/benchmark_summary.json -> gracefully falls back without 500
    corrupt_path = tmp_path / "corrupt_benchmark.json"
    corrupt_path.write_text("{broken json", encoding="utf-8")
    monkeypatch.setenv("BENCHMARK_SUMMARY_PATH", str(corrupt_path))
    resp_corrupt = api_client.get("/api/observability")
    assert resp_corrupt.status_code == 200
    assert resp_corrupt.json()["benchmark_source"] == "config/benchmark_summary.json"
    assert resp_corrupt.json()["benchmark_summary"] is not None

    # 3. Precedence: valid custom logs/benchmark_summary.json overrides config/ fallback
    custom_path = tmp_path / "fresh_benchmark.json"
    custom_path.write_text(
        json.dumps({"generated_at": "2026-12-29-live", "l1_ocap_rag": {"modes": {"hybrid": {"hit_at_1_pct": 99.0}}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("BENCHMARK_SUMMARY_PATH", str(custom_path))
    resp_custom = api_client.get("/api/observability")
    assert resp_custom.status_code == 200
    assert resp_custom.json()["benchmark_source"] == "logs/benchmark_summary.json"
    assert resp_custom.json()["benchmark_summary"]["generated_at"] == "2026-12-29-live"


def test_observability_write_readback_after_incident_stream(api_client: TestClient) -> None:
    """Write -> Read-Back loop: streaming an incident updates /api/observability totals & latency."""
    before = api_client.get("/api/observability").json()
    before_total = before["total_incidents"]

    stream_resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-01", "transport_mode": "snapshot"},
    )
    assert stream_resp.status_code == 200

    after = api_client.get("/api/observability").json()
    assert after["total_incidents"] == before_total + 1
    assert after["latency_summary"]["sample_count"] >= 1
    assert after["avg_latency_ms"] is not None
    assert len(after["recent_incidents"]) >= 1
