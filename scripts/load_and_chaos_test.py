"""L4 Evaluation: Downstream Chaos Resilience, Concurrency Load, BFF+CP-SAT Mixed Load & Memory Telemetry Gate."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import statistics
import tempfile
import time
from typing import Any

import httpx

from app.config import get_memory_telemetry, get_process_rss_mb

ROOT = Path(__file__).resolve().parents[1]
SUMMARY_PATH = ROOT / "logs" / "benchmark_summary.json"


def measure_current_rss_mb() -> float:
    """Use the validated cross-platform RSS reader from app.config (proper 64-bit handle on Windows)."""
    return float(get_process_rss_mb())


async def run_bff_cpsat_mixed_load(
    client: httpx.AsyncClient,
    *,
    concurrency: int = 12,
    total_requests: int = 48,
) -> dict[str, Any]:
    """Run mixed concurrency load combining BFF keep-alive proxy routes, single-thread CP-SAT, OCAP RAG & /health."""
    import app.bff_proxy as bff_mod

    loop_id = id(asyncio.get_running_loop())
    upstream_hits = 0

    def _mock_upstream_handler(request: httpx.Request) -> httpx.Response:
        nonlocal upstream_hits
        upstream_hits += 1
        path = request.url.path
        if path == "/api/yms/lots":
            return httpx.Response(
                200,
                json={"lots": [{"lot_id": "LOT-202612-05", "yield_pct": 76.4}]},
            )
        if path == "/api/alarms":
            # Include duplicate wafer_id to exercise BFF alarm deduplication under concurrency
            return httpx.Response(
                200,
                json=[
                    {"wafer_id": "l2937", "max_abs_z": 7.8},
                    {"wafer_id": "l2937", "max_abs_z": 7.8},
                    {"wafer_id": "l2917", "max_abs_z": 6.4},
                ],
            )
        if path.startswith("/api/wafers/"):
            return httpx.Response(
                200,
                json={
                    "wafer_id": "l2937",
                    "plot_series": {
                        "RF_Pwr": [{"time": 3.0, "val": 1.2}, {"time": 1.0, "val": 0.4}, {"time": 2.0, "val": 0.8}]
                    },
                },
            )
        return httpx.Response(200, json={"ok": True})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_upstream_handler))
    prev_client = bff_mod._BFF_LOOP_CLIENTS.get(loop_id)
    bff_mod._BFF_LOOP_CLIENTS[loop_id] = mock_client

    sem = asyncio.Semaphore(concurrency)
    latencies_ms: list[float] = []
    cpsat_latencies_ms: list[float] = []
    bff_latencies_ms: list[float] = []
    errors = 0
    rss_before_mb = measure_current_rss_mb()

    try:
        async def _mixed_req(idx: int) -> None:
            nonlocal errors
            async with sem:
                t0 = time.perf_counter()
                kind = idx % 4
                try:
                    if kind == 0:
                        resp = await client.get("/api/yms/api/yms/lots")
                    elif kind == 1:
                        resp = await client.get("/api/fdc/api/alarms")
                        if resp.status_code == 200 and len(resp.json()) != 2:
                            errors += 1
                    elif kind == 2:
                        tier = ("default", "peak_congestion", "dual_chamber_down")[idx % 3]
                        resp = await client.post(
                            "/api/supervisor/dispatch/preview",
                            json={
                                "quarantined_chamber": "ETCH-03:CH-B",
                                "down_duration_min": 360,
                                "wip_scenario_id": tier,
                            },
                        )
                    else:
                        resp = await client.get("/health")
                    if resp.status_code >= 400:
                        errors += 1
                except Exception:
                    errors += 1
                finally:
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(dt_ms)
                    if kind == 2:
                        cpsat_latencies_ms.append(dt_ms)
                    elif kind in (0, 1):
                        bff_latencies_ms.append(dt_ms)

        wall_t0 = time.perf_counter()
        await asyncio.gather(*(_mixed_req(i) for i in range(total_requests)))
        wall_sec = max(1e-4, time.perf_counter() - wall_t0)
        pool_clients_count = len(bff_mod._BFF_LOOP_CLIENTS)
    finally:
        await mock_client.aclose()
        if prev_client is None:
            bff_mod._BFF_LOOP_CLIENTS.pop(loop_id, None)
        else:
            bff_mod._BFF_LOOP_CLIENTS[loop_id] = prev_client

    rss_after_mb = measure_current_rss_mb()

    def _p95(vals: list[float]) -> float:
        if not vals:
            return 0.0
        s = sorted(vals)
        return round(s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))], 2)

    return {
        "concurrency": concurrency,
        "total_requests": total_requests,
        "error_count": errors,
        "error_rate_pct": round(100.0 * errors / max(1, total_requests), 2),
        "qps": round(total_requests / wall_sec, 2),
        "p50_latency_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
        "p95_latency_ms": _p95(latencies_ms),
        "bff_p95_latency_ms": _p95(bff_latencies_ms),
        "cpsat_p95_latency_ms": _p95(cpsat_latencies_ms),
        "bff_upstream_hits": upstream_hits,
        "bff_pool_clients_count": pool_clients_count,
        "rss_before_mb": rss_before_mb,
        "rss_after_mb": rss_after_mb,
        "rss_delta_mb": round(rss_after_mb - rss_before_mb, 2),
    }


async def _run_chaos_and_load() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        old_db = os.environ.get("SUPERVISOR_DB_PATH")
        old_fdc = os.environ.get("FDC_BASE_URL")
        os.environ["SUPERVISOR_DB_PATH"] = str(Path(tmpdir) / "eval_l4.db")
        # Point live FDC URL to an unused closed local port to test downstream outage resilience
        os.environ["FDC_BASE_URL"] = "http://127.0.0.1:19999"
        try:
            from app.main import app

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                # 1. Chaos Fault-Injection Check: live FDC outage must degrade gracefully (HTTP 200, no auto quarantine crash)
                chaos_cases = ["SCEN-05", "SCEN-10", "SCEN-15"]
                chaos_passed = 0
                for cid in chaos_cases:
                    r = await client.post(
                        "/api/supervisor/incidents/stream",
                        json={"scenario_id": cid, "transport_mode": "live"},
                    )
                    if r.status_code == 200 and ('"event": "done"' in r.text or '"event":"done"' in r.text):
                        chaos_passed += 1

                # 2. Core Concurrency Load Test: 12 concurrent workers, 60 mixed requests
                concurrency = 12
                total_requests = 60
                sem = asyncio.Semaphore(concurrency)
                latencies_ms: list[float] = []
                errors = 0

                async def _single_req(idx: int) -> None:
                    nonlocal errors
                    async with sem:
                        t0 = time.perf_counter()
                        try:
                            mod = idx % 4
                            if mod == 0:
                                resp = await client.get("/health")
                            elif mod == 1:
                                resp = await client.get("/api/supervisor/scenarios")
                            elif mod == 2:
                                resp = await client.post(
                                    "/api/mcp/rpc",
                                    json={
                                        "jsonrpc": "2.0",
                                        "id": idx,
                                        "method": "tools/call",
                                        "params": {
                                            "name": "solve_etch_dispatch_cpsat",
                                            "arguments": {"quarantined_chamber": "ETCH-03:CH-B", "down_duration_min": 360},
                                        },
                                    },
                                )
                            else:
                                scen = f"SCEN-{(idx % 12) + 1:02d}"
                                resp = await client.post(
                                    "/api/supervisor/incidents/stream",
                                    json={"scenario_id": scen, "transport_mode": "snapshot"},
                                )
                            if resp.status_code >= 400:
                                errors += 1
                        except Exception:
                            errors += 1
                        finally:
                            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

                wall_t0 = time.perf_counter()
                await asyncio.gather(*(_single_req(i) for i in range(total_requests)))
                wall_sec = max(1e-4, time.perf_counter() - wall_t0)

                # 3. BFF Keep-Alive Pool + Single-Thread CP-SAT Mixed Concurrency Load Test
                bff_mixed = await run_bff_cpsat_mixed_load(client, concurrency=12, total_requests=48)

                mem_telemetry = get_memory_telemetry(rss_budget_mb=128.0, container_mem_limit_mb=256.0)
                rss_after_mb = float(mem_telemetry["effective_mb"])
                s_lat = sorted(latencies_ms)
                p50_ms = round(statistics.median(s_lat), 2)
                p95_ms = round(s_lat[min(len(s_lat) - 1, int(round(0.95 * (len(s_lat) - 1))))], 2)

                return {
                    "chaos_outage_cases": f"{chaos_passed}/{len(chaos_cases)}",
                    "chaos_safe_degrade_pct": round(100.0 * chaos_passed / len(chaos_cases), 1),
                    "concurrency": concurrency,
                    "total_requests": total_requests,
                    "error_count": errors,
                    "error_rate_pct": round(100.0 * errors / total_requests, 2),
                    "qps": round(total_requests / wall_sec, 2),
                    "p50_latency_ms": p50_ms,
                    "p95_latency_ms": p95_ms,
                    "bff_cpsat_mixed_load": bff_mixed,
                    "peak_rss_mb": rss_after_mb,
                    "rss_budget_mb": 128.0,
                    "rss_within_budget": 0.0 < rss_after_mb <= 128.0,
                    "memory_telemetry": mem_telemetry,
                }
        finally:
            if old_db is None:
                os.environ.pop("SUPERVISOR_DB_PATH", None)
            else:
                os.environ["SUPERVISOR_DB_PATH"] = old_db
            if old_fdc is None:
                os.environ.pop("FDC_BASE_URL", None)
            else:
                os.environ["FDC_BASE_URL"] = old_fdc


def run_eval() -> dict[str, Any]:
    payload = asyncio.run(_run_chaos_and_load())
    SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    cur: dict[str, Any] = {}
    if SUMMARY_PATH.is_file():
        try:
            cur = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cur["l4_chaos_and_load"] = payload
    SUMMARY_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = run_eval()
    mixed = res["bff_cpsat_mixed_load"]
    print("=== L4: Chaos Fault Injection, Concurrency Load, BFF+CP-SAT Mixed Load & Memory Footprint ===")
    print(f"Downstream FDC Outage Safe Degrade : {res['chaos_outage_cases']} ({res['chaos_safe_degrade_pct']}%)")
    print(
        f"Concurrency ({res['concurrency']} workers, {res['total_requests']} reqs) : "
        f"Error Rate={res['error_rate_pct']}% | QPS={res['qps']} | P50={res['p50_latency_ms']} ms | P95={res['p95_latency_ms']} ms"
    )
    print(
        f"BFF+CP-SAT Mixed ({mixed['concurrency']} workers, {mixed['total_requests']} reqs): "
        f"Error={mixed['error_rate_pct']}% | QPS={mixed['qps']} | P50={mixed['p50_latency_ms']} ms | "
        f"P95={mixed['p95_latency_ms']} ms | Pool={mixed['bff_pool_clients_count']} | RSS Delta={mixed['rss_delta_mb']} MB"
    )
    print(
        f"Process Resident Memory (Effective): {res['peak_rss_mb']} MB "
        f"(Budget <= {res['rss_budget_mb']} MB -> {'PASS' if res['rss_within_budget'] else 'OVER'})"
    )
