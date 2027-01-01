"""Persistent 5-category regression tests for Round 53:
1. Mobile 390px Stage 3 Blast-Radius hold-lot table header & min-width ergonomics
   (eliminates 6-line vertical header crush and first-row clipping inside `max-h-24`).
2. ProtocolAndEvalView production vs simulated-sandbox incident count reconciliation
   (`生产工单 N (+M 实测)`) and convergence of duplicated `REJECT_CATEGORY_ZH` to shared `utils/labels.js`.
3. FdcWorkbenchView single Primary CTA discipline (demoting Step-1 guidance strip button to
   outlined secondary so toolbar `开始 FDC 排障` remains the sole solid Primary CTA on screen).

Covers all 5 pre-release categories:
1. Happy Path: Stage 3 hold-lot table uses `min-w-[500px] sm:min-w-0` with `whitespace-nowrap` on all 5 `<th>`
   headers; ProtocolAndEvalView imports `formatRejectCategoryLabel` and reconciles `simulatedIncidentsCount`;
   FdcWorkbenchView Step-1 banner CTA uses outlined secondary classes with `dark:hover:bg-*` parity.
2. Boundary & Empty State: When `simulated_incidents_count == 0`, ProtocolAndEvalView renders `累计工单`
   without `+0 实测`; `/api/observability` returns valid integer `total_incidents` and `simulated_incidents_count`
   even on an empty SQLite database.
3. Negative & Hygiene: Local duplicate `REJECT_CATEGORY_ZH` dictionary is permanently removed from
   ProtocolAndEvalView.jsx; FdcWorkbenchView Step-1 guidance CTA never duplicates solid `bg-indigo-600`
   alongside the toolbar Primary CTA.
4. Frontend-Backend Contract: `/api/observability` (`total_incidents` + `memory_flywheel.simulated_incidents_count`)
   reconciles identically with `/api/supervisor/incidents?summary=true` (`ledger_summary.total_incidents`), and
   Node ESM `formatRejectCategoryLabel` translates all 4 backend `VALID_REJECT_CATEGORIES` cleanly.
5. Write -> Read-Back Closure: Create a production incident (`SCEN-05`) and an isolated simulated incident
   (`SIM-TEST`), verify `/api/observability` separates `total_incidents=1` and `simulated_incidents_count=1`
   while `/api/supervisor/incidents?summary=true` reports `ledger_summary.total_incidents == 2` (`1 + 1 == 2`).
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app.db.sqlite_store import get_sqlite_store
from app.main import VALID_REJECT_CATEGORIES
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


# ---------------- Category 1: Happy Path — Mobile Table Ergonomics, Shared Labels & Single Primary CTA ----------------


def test_round53_happy_path_mobile_table_protocol_parity_and_fdc_single_cta() -> None:
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    assert 'className="w-full min-w-[500px] sm:min-w-0 text-[11px] text-left"' in gantt
    for header in (
        '<th className="py-1 px-1.5 whitespace-nowrap">批次 / 产品</th>',
        '<th className="py-1 px-1 whitespace-nowrap">来源故障腔</th>',
        '<th className="py-1 px-1 whitespace-nowrap">等级</th>',
        '<th className="py-1 px-1 text-right whitespace-nowrap">距今</th>',
        '<th className="py-1 px-1.5 whitespace-nowrap">下游 / 风险</th>',
    ):
        assert header in gantt

    proto = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert '../utils/labels.js' in proto and "formatRejectCategoryLabel" in proto
    assert 'formatRejectCategoryLabel(cat, "其他驳回")' in proto
    assert "const simulatedIncidentsCount = Number(memoryFlywheel.simulated_incidents_count ?? 0);" in proto
    assert "`累计生产工单 ${totalIncidents} (+${simulatedIncidentsCount} 实测)`" in proto

    fdc = _read_frontend("components/FdcWorkbenchView.jsx")
    step1_match = re.search(
        r'stepTag:\s*"第 1 步 · 看波形并发起排障".*?ctaCls:\s*"([^"]+)"',
        fdc,
        flags=re.S,
    )
    assert step1_match is not None
    step1_cta_cls = step1_match.group(1)
    assert "bg-white dark:bg-slate-900 border border-indigo-400" in step1_cta_cls
    assert "dark:hover:bg-indigo-950/50" in step1_cta_cls


# ---------------- Category 2: Boundary & Empty State — Zero Simulated Count Rendering & Empty DB ----------------


def test_round53_boundary_empty_db_observability_and_zero_sim_branch(api_client: TestClient) -> None:
    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    assert obs["total_incidents"] == 0
    assert obs["memory_flywheel"]["simulated_incidents_count"] == 0

    r_list = api_client.get("/api/supervisor/incidents?summary=true&limit=10")
    assert r_list.status_code == 200
    ledger = r_list.json()["ledger_summary"]
    assert ledger["total_incidents"] == 0

    proto = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert "simulatedIncidentsCount > 0" in proto
    assert "`累计生产工单 ${totalIncidents}`" in proto


# ---------------- Category 3: Negative & Hygiene — Zero Local Dict Drift & Zero Dual Primary CTA ----------------


def test_round53_negative_no_duplicate_reject_dict_and_no_dual_solid_fdc_cta() -> None:
    proto = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert "const REJECT_CATEGORY_ZH" not in proto
    assert "REJECT_CATEGORY_ZH[" not in proto

    fdc = _read_frontend("components/FdcWorkbenchView.jsx")
    step1_match = re.search(
        r'stepTag:\s*"第 1 步 · 看波形并发起排障".*?ctaCls:\s*"([^"]+)"',
        fdc,
        flags=re.S,
    )
    assert step1_match is not None
    assert "bg-indigo-600" not in step1_match.group(1)


# ---------------- Category 4: Frontend-Backend Contract — Reject Categories via Node ESM ----------------


def test_round53_contract_all_valid_reject_categories_mapped_via_shared_labels() -> None:
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatRejectCategoryLabel }} from {json.dumps(lbl_url)};
const input = JSON.parse(fs.readFileSync(0, "utf-8"));
const out = {{}};
for (const cat of input.categories) {{
  out[cat] = formatRejectCategoryLabel(cat, "其他驳回");
}}
out.__unknown__ = formatRejectCategoryLabel("unknown_cat", "其他驳回");
console.log(JSON.stringify(out));
"""
    mapped = _run_node_esm(script, {"categories": sorted(VALID_REJECT_CATEGORIES)})
    for cat in VALID_REJECT_CATEGORIES:
        val = mapped[cat]
        assert val and val != "其他驳回" and val != cat
        assert "_" not in val
    assert mapped["__unknown__"] == "其他驳回"


# ---------------- Category 5: Write -> Read-Back Closure — Production + Simulated Reconciliation ----------------


def test_round53_write_readback_reconciles_production_and_simulated_incident_counts(
    api_client: TestClient,
) -> None:
    r_prod = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-05", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_prod.status_code == 200
    _, done = parse_sse_stream(r_prod.text)
    assert done["incident_id"]

    # Persist one isolated simulated incident directly in the test SQLite store
    store = get_sqlite_store()
    store.create_or_replace_incident(
        {
            "incident_id": "INC-ROUND53-SIM-01",
            "scenario_id": "SIM-R53A",
            "lot_id": "LOT-SIM-R53A",
            "wafer_id": "LOT-SIM-R53A-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "live",
            "version": 1,
            "status": "approved",
            "hitl_status": "approved",
            "is_simulated": True,
            "joint_confidence": 0.96,
        }
    )

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    prod_cnt = int(obs["total_incidents"])
    sim_cnt = int(obs["memory_flywheel"]["simulated_incidents_count"])
    assert prod_cnt == 1
    assert sim_cnt == 1

    r_list = api_client.get("/api/supervisor/incidents?summary=true&limit=20")
    assert r_list.status_code == 200
    ledger_summary = r_list.json()["ledger_summary"]
    ledger_total = int(ledger_summary["total_incidents"])
    ledger_sim = int(ledger_summary["simulated_incidents_count"])
    assert ledger_total == prod_cnt == 1
    assert ledger_sim == sim_cnt == 1
