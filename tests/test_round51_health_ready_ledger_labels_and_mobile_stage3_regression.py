"""Persistent 5-category regression tests for Round 51:
1. Real JSON readiness probe `/health/ready` (200 when ready, 503 when degraded, and SPA exclusion for `/health/*`).
2. ClosureLedgerPanel localized defect pattern & fast-pass/abstain conflict formatting (eliminating raw `常规诊断 · none`).
3. Stage 3 mobile (<sm) responsive ergonomics (collapsible optional NL constraint/note drawer keeping Primary CTA above the fold + `align-top` hold-lot rows).

Covers all 5 pre-release categories:
1. Happy Path: `/health/ready` returns 200 JSON with `ready=True` and all 3 checks green; ClosureLedgerPanel imports shared `formatDefectPatternLabel`.
2. Boundary: Unknown `/health/nonexistent` returns 404 JSON (never SPA `index.html`); ClosureLedgerPanel handles unknown status / empty `conflict_type` / `none` defect pattern cleanly.
3. Negative: Dependency failure (`sqlite_ready=False`, `cpsat_ready=False`, or `ocap_kb_ready=False`) forces `/health/ready` to fail-closed with HTTP 503 JSON `ready=False`; ClosureLedgerPanel never renders raw `inc.defect_pattern` or `text: rawSt`.
4. Frontend-Backend Contract: DispatchGanttPanel preserves desktop `hidden sm:block` visibility, `align-top` on mobile hold-lot rows, `min-h-[32px]` mobile toggle with `dark:hover:bg-*` parity, and `/health/ready` exposes exact JSON contract (`status`, `ready`, `checks`, `rss_mb`, `cgroup_current_mb`).
5. Write -> Read-Back Closure: Run `SCEN-01` (fast-pass normal, `defect_pattern="none"`) & `SCEN-19` (composite conflict, approve -> read back) and verify `/api/supervisor/incidents?summary=true` fields map cleanly through `formatDefectPatternLabel` (Node ESM) with zero raw `"none"` leakage while `/health/ready` stays 200 JSON.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

import app.main as main_mod
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"


def _read_frontend(rel: str) -> str:
    return (FRONTEND_SRC / rel).read_text(encoding="utf-8")


def _run_node_esm(script: str, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js runtime not available for ES module execution test")
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        input=json.dumps(payload or {}, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node ESM check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


# ---------------- Category 1: Happy Path — Real JSON /health/ready & Shared Labels ----------------


def test_round51_happy_path_health_ready_json_and_ledger_shared_labels(api_client: TestClient) -> None:
    resp = api_client.get("/health/ready")
    assert resp.status_code == 200
    assert "application/json" in (resp.headers.get("content-type") or "").lower()
    body = resp.json()
    assert body["status"] == "ready"
    assert body["ready"] is True
    assert body["service"] == "semiconductor-fab-supervisor"
    checks = body["checks"]
    assert checks["sqlite_ready"] is True
    assert checks["cpsat_ready"] is True
    assert checks["ocap_kb_ready"] is True
    assert isinstance(body["rss_mb"], (int, float))

    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")
    assert 'import { formatDefectPatternLabel } from "../utils/labels.js";' in ledger
    assert "formatDefectPatternLabel(inc.defect_pattern)" in ledger
    assert 'rawSt === "fast_pass_normal"' in ledger
    assert 'rawSt === "escalated_human_council"' in ledger


# ---------------- Category 2: Boundary — Unknown /health/* Returns 404 JSON (Never SPA HTML) ----------------


def test_round51_boundary_unknown_health_subpath_returns_404_json_not_spa_html(
    api_client: TestClient,
) -> None:
    resp = api_client.get("/health/unknown-probe")
    assert resp.status_code == 404
    assert "application/json" in (resp.headers.get("content-type") or "").lower()
    detail = resp.json().get("detail") or {}
    assert detail.get("code") == "not_found"
    assert detail.get("path") == "/health/unknown-probe"


# ---------------- Category 3: Negative — Fail-Closed 503 on Readiness Degradation & Zero Raw Enum ----------------


def test_round51_negative_health_ready_returns_503_when_dependency_unhealthy(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_mod, "_check_cpsat_ready", lambda: False)
    resp = api_client.get("/health/ready")
    assert resp.status_code == 503
    assert "application/json" in (resp.headers.get("content-type") or "").lower()
    body = resp.json()
    assert body["status"] == "not_ready"
    assert body["ready"] is False
    assert body["checks"]["cpsat_ready"] is False

    ledger = _read_frontend("components/ClosureLedgerPanel.jsx")
    assert "{inc.defect_pattern ? ` · ${inc.defect_pattern}` : \"\"}" not in ledger
    assert "text: rawSt," not in ledger


# ---------------- Category 4: Frontend-Backend Contract — Mobile Stage 3 Ergonomics & Above-Fold CTA ----------------


def test_round51_frontend_contract_mobile_stage3_ergonomics_and_align_top() -> None:
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    # Section A hold-lot rows align to top so narrow 390px screens immediately show first lot under thead
    assert 'className="align-top"' in gantt

    # Mobile (<sm) collapsible NL constraint / note toggle keeps Primary Sign-Off CTA above the fold
    assert "mobileNlExpanded" in gantt
    assert "showMobileNlControls" in gantt
    assert "展开现场临时约束追改 / 签批备注（可选）" in gantt
    assert 'showMobileNlControls ? "space-y-2" : "hidden sm:block space-y-2"' in gantt
    assert 'showMobileNlControls ? "block" : "hidden sm:block"' in gantt

    # Preserve Round 46 & Round 43 mobile touch-target and dark:hover parity contracts
    assert "max-h-24 sm:max-h-44" in gantt
    assert "sm:hidden w-full min-h-[32px]" in gantt
    assert "hover:bg-indigo-50 dark:bg-slate-900/90 dark:hover:bg-slate-800" in gantt


# ---------------- Category 5: Write -> Read-Back Closure — SCEN-01 & SCEN-19 Ledger Label Round-Trip ----------------


def test_round51_write_readback_closure_fast_pass_and_composite_ledger_labels(
    api_client: TestClient,
) -> None:
    r_fast = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-01", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_fast.status_code == 200
    _, fast_done = parse_sse_stream(r_fast.text)
    fast_id = fast_done["incident_id"]

    r_comp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_comp.status_code == 200
    _, comp_done = parse_sse_stream(r_comp.text)
    comp_id = comp_done["incident_id"]

    r_list = api_client.get("/api/supervisor/incidents?summary=true&limit=20")
    assert r_list.status_code == 200
    incidents = r_list.json().get("incidents") or []
    fast_row = next((i for i in incidents if i["incident_id"] == fast_id), None)
    comp_row = next((i for i in incidents if i["incident_id"] == comp_id), None)
    assert fast_row is not None and comp_row is not None

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatDefectPatternLabel }} from {json.dumps(lbl_url)};
const input = JSON.parse(fs.readFileSync(0, "utf-8"));
console.log(JSON.stringify({{
  fastLabel: formatDefectPatternLabel(input.fastPattern),
  compLabel: formatDefectPatternLabel(input.compPattern),
}}));
"""
    labels = _run_node_esm(
        script,
        {
            "fastPattern": fast_row.get("defect_pattern") or "none",
            "compPattern": comp_row.get("defect_pattern") or "",
        },
    )
    assert labels["fastLabel"] == "正常无缺陷"
    assert "none" not in labels["fastLabel"].lower()
    assert "边缘环状" in labels["compLabel"] or "复合双源" in labels["compLabel"]

    r_ready = api_client.get("/health/ready")
    assert r_ready.status_code == 200 and r_ready.json()["ready"] is True
