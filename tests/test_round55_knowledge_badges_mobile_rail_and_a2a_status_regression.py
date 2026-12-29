"""Persistent 5-category regression tests for Round 55:
1. UnifiedKnowledgeCenter eliminates misleading `(0)` counts on unvisited YMS/FDC sub-tabs
   until `ymsLoaded`/`fdcLoaded` actually completes.
2. IncidentSidebar collapsed mobile/desktop rail eliminates `(SCEN-xx)` bracket jargon,
   aligns label with `展开工单队列` + `totalIncidentCount`, and replaces the unlabeled
   solid-indigo play button with an accessible secondary `+ 新排查` control.
3. ProtocolAndEvalView uses shared `formatA2AMeshStatusSummary` to distinguish `online`
   vs `ready_snapshot` vs `unreachable` nodes (eliminating false `A2A 节点 2/4 在线` alarm
   in snapshot mode) and syncs README/eval_benchmark docs to the exact 370-test baseline.

Covers all 5 pre-release categories:
1. Happy Path: Lazy sub-tab count gating, zero-jargon collapsed mobile rail, and shared
   `formatA2AMeshStatusSummary` wiring in `ProtocolAndEvalView.jsx`.
2. Boundary & Empty State: Node ESM verification of `formatA2AMeshStatusSummary` across
   empty list, 4/4 all-online, 2 online + 2 `ready_snapshot`, mixed snapshot + offline,
   and pure degraded live states.
3. Negative & Hygiene: Zero `(SCEN-` / `selectedScenarioId` jargon inside collapsed sidebar
   buttons, zero unguarded `({ymsActiveList.length})` / `({fdcActiveCases.length})` badges,
   zero raw `A2A 节点 {onlineAgentsCount}/{agentCards.length} 在线` copy, and synced docs >= 370.
4. Frontend-Backend Contract: Live `GET /api/supervisor/mesh?transport_mode=snapshot` feeds
   into `formatA2AMeshStatusSummary` (via Node ESM) and produces honest snapshot-ready copy
   without alarming offline counts.
5. Write -> Read-Back Closure: End-to-end `SCEN-19` consultation -> HITL approval -> read back
   `/api/supervisor/incidents?summary=true` & `/api/supervisor/knowledge/cases`, confirming
   persisted counts (`ledger_summary.total_incidents`, `approved_count`, `verified_count`).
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


# ---------------- Category 1: Happy Path — Lazy Badges, Clean Mobile Rail & A2A Summary ----------------


def test_round55_happy_path_lazy_kb_badges_clean_mobile_rail_and_a2a_summary() -> None:
    kb = _read_frontend("components/UnifiedKnowledgeCenter.jsx")
    assert 'YMS 工艺知识与案例治理{ymsLoaded ? ` (${ymsActiveList.length})` : ""}' in kb
    assert 'FDC 机台手册与阈值配置{fdcLoaded ? ` (${fdcActiveCases.length})` : ""}' in kb

    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    collapsed_block = sidebar[sidebar.index("if (collapsed)"):sidebar.index("return (\n    <aside\n      className=")]
    assert "展开工单队列" in collapsed_block
    assert "{totalIncidentCount}" in collapsed_block
    assert 'aria-label="发起新排查"' in collapsed_block
    assert "+ 新排查" in collapsed_block
    assert "handleCollapsedNewTriage" in collapsed_block
    assert "hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700" in collapsed_block

    proto = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert "formatA2AMeshStatusSummary" in proto
    assert "const a2aMeshStatusSummary = formatA2AMeshStatusSummary(agentCards);" in proto
    assert "{a2aMeshStatusSummary}" in proto


# ---------------- Category 2: Boundary & Empty State — Node ESM A2A Summary Matrix ----------------


def test_round55_boundary_a2a_mesh_status_summary_states_via_node_esm() -> None:
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import {{ formatA2AMeshStatusSummary }} from {json.dumps(lbl_url)};

console.log(JSON.stringify({{
  empty: formatA2AMeshStatusSummary([]),
  nullInput: formatA2AMeshStatusSummary(null),
  allOnline: formatA2AMeshStatusSummary([
    {{ online: true, rawStatus: "online" }},
    {{ online: true, rawStatus: "online" }},
    {{ online: true, rawStatus: "online" }},
    {{ online: true, rawStatus: "online_inprocess" }},
  ]),
  snapshotMode: formatA2AMeshStatusSummary([
    {{ online: true, rawStatus: "online" }},
    {{ online: false, rawStatus: "ready_snapshot" }},
    {{ online: false, rawStatus: "ready_snapshot" }},
    {{ online: true, rawStatus: "online_inprocess" }},
  ]),
  liveDegraded: formatA2AMeshStatusSummary([
    {{ online: true, rawStatus: "online" }},
    {{ online: true, rawStatus: "online" }},
    {{ online: false, rawStatus: "unreachable" }},
    {{ online: true, rawStatus: "online_inprocess" }},
  ]),
  mixedAll: formatA2AMeshStatusSummary([
    {{ online: true, rawStatus: "online" }},
    {{ online: false, rawStatus: "ready_snapshot" }},
    {{ online: false, rawStatus: "unreachable" }},
    {{ online: true, rawStatus: "online_inprocess" }},
  ]),
}}));
"""
    res = _run_node_esm(script)
    assert res["empty"] == "A2A 节点待探活"
    assert res["nullInput"] == "A2A 节点待探活"
    assert res["allOnline"] == "A2A 节点 4/4 全部在线"
    assert res["snapshotMode"] == "A2A 节点 2 在线 + 2 快照就绪（共 4 节点）"
    assert res["liveDegraded"] == "A2A 节点 3/4 在线（1 离线）"
    assert res["mixedAll"] == "A2A 节点 2 在线 · 1 快照就绪 · 1 离线（共 4 节点）"


# ---------------- Category 3: Negative & Hygiene — Zero Fake Zeros, Jargon & Stale Docs ----------------


def test_round55_negative_no_fake_kb_zeros_no_mobile_scen_jargon_and_synced_docs() -> None:
    kb = _read_frontend("components/UnifiedKnowledgeCenter.jsx")
    assert "YMS 工艺知识与案例治理 ({ymsActiveList.length})" not in kb
    assert "FDC 机台手册与阈值配置 ({fdcActiveCases.length})" not in kb

    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    collapsed_block = sidebar[sidebar.index("if (collapsed)"):sidebar.index("return (\n    <aside\n      className=")]
    assert "({selectedScenarioId" not in collapsed_block
    assert "展开场景工单栏" not in collapsed_block
    assert "bg-indigo-600" not in collapsed_block

    proto = _read_frontend("components/ProtocolAndEvalView.jsx")
    assert "A2A 节点 {onlineAgentsCount}/{agentCards.length} 在线" not in proto

    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm and m_ev
    assert int(m_rm.group(1)) >= 370 and int(m_ev.group(1)) >= 370
    assert int(m_rm.group(1)) == int(m_ev.group(1))


# ---------------- Category 4: Frontend-Backend Contract — Snapshot Mesh -> A2A Summary ----------------


def test_round55_contract_snapshot_mesh_endpoint_maps_to_honest_summary(api_client: TestClient) -> None:
    resp = api_client.get("/api/supervisor/mesh?transport_mode=snapshot")
    assert resp.status_code == 200
    body = resp.json()
    agents = body.get("agents") or []
    assert len(agents) >= 3

    cards = [{"online": True, "rawStatus": "online"}]
    for ag in agents:
        raw_st = str(ag.get("status") or "").lower()
        online = bool(ag.get("online")) or raw_st in {"online", "online_inprocess", "ok", "healthy", "ready", "live"}
        cards.append({"online": online, "rawStatus": raw_st})

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatA2AMeshStatusSummary }} from {json.dumps(lbl_url)};
const {{ cards }} = JSON.parse(fs.readFileSync(0, "utf-8"));
console.log(JSON.stringify({{ summary: formatA2AMeshStatusSummary(cards) }}));
"""
    res = _run_node_esm(script, {"cards": cards})
    summary = res["summary"]
    assert "快照就绪" in summary
    assert "离线" not in summary
    assert f"共 {len(cards)} 节点" in summary


# ---------------- Category 5: Write -> Read-Back Closure — Queue Count & Verified KB Case ----------------


def test_round55_write_readback_incident_queue_and_knowledge_cases(api_client: TestClient) -> None:
    before_ledger = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]
    before_cases = api_client.get("/api/supervisor/knowledge/cases").json()

    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done = parse_sse_stream(r_stream.text)
    inc_id = done["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 55 closure check"},
    )
    assert r_app.status_code == 200

    after_ledger = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]
    after_cases = api_client.get("/api/supervisor/knowledge/cases").json()
    assert after_ledger["total_incidents"] == before_ledger["total_incidents"] + 1
    assert after_ledger["approved_count"] == before_ledger["approved_count"] + 1
    assert after_cases["verified_count"] == before_cases["verified_count"] + 1
