"""Persistent 5-category regression tests for Round 60:
1. Stage 2 landing visual proof card (`ArbitrationSwimlane.jsx` + `utils/labels.js`):
   - Displays composite `secondary_pattern` (e.g. `+ Scratch (机械划伤)`) & `复合双源` badge
     on the top-level Stage 2 `YMS 晶圆视觉与统计实证` card so it matches the left verdict card.
   - Localizes raw English snapshot artifact summaries through shared
     `formatYmsProofSummary()` and `formatFdcProofSummary()` while preserving live Chinese
     summaries verbatim (eliminating first-screen English prose leakage).
2. YMS Specialist Workbench (`YmsWorkbenchView.jsx`) single Primary CTA discipline:
   - Demotes `ymsNextActionGuide` helper buttons and Card #2 `直达 FDC 核验波形 ↗` to
     clean outlined secondary styles (with `dark:hover:bg-*` parity), eliminating 3-way
     solid CTA visual competition on the YMS screen.
3. Stage 3 desktop hold-lot table (`DispatchGanttPanel.jsx`):
   - Adds `whitespace-nowrap` to Lot ID, product/wafer subtitle, downstream step, and risk
     badge cells so `LOT-202612-01` never breaks mid-identifier across two lines on desktop.

Covers all 5 pre-release categories:
1. Happy Path: Frontend wiring for composite secondary badge, shared summary formatters,
   YMS outlined secondary guide/FDC buttons, and Stage 3 hold-lot `whitespace-nowrap`.
2. Boundary & Empty State: Node ESM unit matrix for `formatYmsProofSummary` &
   `formatFdcProofSummary` (null/empty, unreachable, normal fast-pass, subthreshold drift,
   composite dual-root, and Chinese pass-through).
3. Negative & Hygiene: Zero raw `primaryYmsArtifact.summary` rendering in
   `ArbitrationSwimlane.jsx`, zero competing solid `bg-indigo-600`/`bg-emerald-600`/`bg-rose-600`
   in `ymsNextActionGuide` and zero solid `bg-sky-600` on `直达 FDC 核验波形 ↗`, plus synced
   README & `docs/eval_benchmark.md` baseline `>= 385`.
4. Frontend-Backend Contract: Live SSE artifacts from `SCEN-19`, `SCEN-10`, `SCEN-15`, and
   `SCEN-01` formatted via Node ESM `formatYmsProofSummary`/`formatFdcProofSummary` produce
   100% Chinese output with zero English `co-localized` / `yield drop` leakage.
5. Write -> Read-Back Closure: Stream `SCEN-19` -> HITL approve -> read back persisted
   incident detail via `GET /api/supervisor/incidents/{incident_id}`, confirming persisted
   `swimlane_events` artifacts retain `secondary_pattern` & format to clean Chinese while
   `case_memory_id` and `hitl_status="approved"` persist end-to-end.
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


# ---------------- Category 1: Happy Path — Stage 2 Proof Card, YMS Single CTA & Hold Table ----------------


def test_round60_happy_path_stage2_proof_yms_cta_and_hold_table_wiring() -> None:
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    assert "formatYmsProofSummary" in swimlane
    assert "formatFdcProofSummary" in swimlane
    assert "primaryYmsArtifact.secondary_pattern" in swimlane
    assert "+ {formatDefectPattern(primaryYmsArtifact.secondary_pattern)}" in swimlane
    assert "formatYmsProofSummary(primaryYmsArtifact)" in swimlane
    assert "formatFdcProofSummary(primaryFdcArtifact)" in swimlane

    yms = _read_frontend("components/YmsWorkbenchView.jsx")
    guide_match = re.search(
        r"const ymsNextActionGuide = useMemo\(\(\) => \{(.*?)\}, \[",
        yms,
        flags=re.S,
    )
    assert guide_match is not None
    guide_block = guide_match.group(1)
    assert "bg-white dark:bg-slate-900 border border-indigo-400" in guide_block
    assert "bg-white dark:bg-slate-900 border border-emerald-400" in guide_block
    assert "dark:hover:bg-emerald-950/50" in guide_block
    assert "bg-sky-50 hover:bg-sky-100 text-sky-800 border border-sky-300" in yms

    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    assert 'className="font-bold text-slate-900 dark:text-slate-100 whitespace-nowrap"' in gantt
    assert 'className="text-[9px] text-slate-500 dark:text-slate-400 whitespace-nowrap"' in gantt
    assert 'className="text-slate-700 dark:text-slate-200 font-medium whitespace-nowrap"' in gantt


# ---------------- Category 2: Boundary & Empty States — Proof Summary Formatters via Node ESM ----------------


def test_round60_boundary_proof_summary_formatters_matrix() -> None:
    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatYmsProofSummary, formatFdcProofSummary }} from {json.dumps(lbl_url)};
const cases = JSON.parse(fs.readFileSync(0, "utf-8"));
const out = {{
  yms: Object.fromEntries(Object.entries(cases.yms).map(([k, v]) => [k, formatYmsProofSummary(v)])),
  fdc: Object.fromEntries(Object.entries(cases.fdc).map(([k, v]) => [k, formatFdcProofSummary(v)])),
}};
console.log(JSON.stringify(out));
"""
    payload = {
        "yms": {
            "null_val": None,
            "unreachable": {"status": "yms_unreachable", "vision_route": "degraded_unreachable", "summary": "YMS unreachable"},
            "normal": {"status": "normal", "defect_pattern": "none", "yield_pct": 97.8, "summary": "Wafer yield normal (97.8%)."},
            "composite": {
                "status": "anomaly",
                "defect_pattern": "Edge-Ring",
                "secondary_pattern": "Scratch",
                "is_composite": True,
                "yield_pct": 75.2,
                "suspects": [
                    {"tool_id": "ETCH-03", "chamber_id": "CH-B"},
                    {"tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
                ],
                "summary": "Composite Edge-Ring+Scratch yield drop (75.2%) co-localized to ETCH_MAIN/ETCH-03/CH-B.",
            },
            "chinese_passthrough": {
                "status": "anomaly",
                "defect_pattern": "Edge-Ring",
                "summary": "实时中文归因摘要：已确认 ETCH-03:CH-B 聚焦环异常。",
            },
        },
        "fdc": {
            "null_val": None,
            "unreachable": {"status": "fdc_unreachable", "tool_id": "ETCH-03", "chamber_id": "CH-B", "summary": "FDC unreachable"},
            "normal": {
                "status": "normal",
                "is_anomaly": False,
                "tool_id": "ETCH-02",
                "chamber_id": "CH-A",
                "max_abs_z": 1.52,
                "z_threshold_used": 5.5,
                "summary": "No physical anomaly detected.",
            },
            "subthreshold": {
                "status": "subthreshold_drift",
                "is_anomaly": True,
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "max_abs_z": 4.21,
                "z_threshold_used": 3.5,
                "primary_subsystem": "rf_power",
                "summary": "Sub-threshold RF drift detected.",
            },
            "chinese_passthrough": {
                "status": "anomaly",
                "summary": "实时中文物理复核：压力通道阶跃偏移。",
            },
        },
    }
    res = _run_node_esm(script, payload)
    assert res["yms"]["null_val"] == ""
    assert "不可达" in res["yms"]["unreachable"] and "降级" in res["yms"]["unreachable"]
    assert "97.8%" in res["yms"]["normal"] and "0-Token" in res["yms"]["normal"]
    assert "复合缺陷" in res["yms"]["composite"]
    assert "Edge-Ring (边缘环状)" in res["yms"]["composite"]
    assert "Scratch (机械划伤)" in res["yms"]["composite"]
    assert "ETCH-03:CH-B" in res["yms"]["composite"] and "CMP-01:PLATEN-2" in res["yms"]["composite"]
    assert "co-localized" not in res["yms"]["composite"]
    assert res["yms"]["chinese_passthrough"] == "实时中文归因摘要：已确认 ETCH-03:CH-B 聚焦环异常。"

    assert res["fdc"]["null_val"] == ""
    assert "不可达" in res["fdc"]["unreachable"] and "ETCH-03:CH-B" in res["fdc"]["unreachable"]
    assert "平稳正常" in res["fdc"]["normal"] and "1.52σ" in res["fdc"]["normal"]
    assert "亚阈值早期漂移" in res["fdc"]["subthreshold"] and "射频功率子系统" in res["fdc"]["subthreshold"]
    assert res["fdc"]["chinese_passthrough"] == "实时中文物理复核：压力通道阶跃偏移。"


# ---------------- Category 3: Negative & Hygiene — Zero Raw Summary, Zero Solid CTA Clutter, Docs Sync ----------------


def test_round60_negative_hygiene_no_raw_summary_no_yms_solid_cta_clutter_and_docs_sync() -> None:
    swimlane = _read_frontend("components/ArbitrationSwimlane.jsx")
    assert "{primaryYmsArtifact.summary}" not in swimlane
    assert "{art.summary}" not in swimlane

    yms = _read_frontend("components/YmsWorkbenchView.jsx")
    guide_match = re.search(
        r"const ymsNextActionGuide = useMemo\(\(\) => \{(.*?)\}, \[",
        yms,
        flags=re.S,
    )
    assert guide_match is not None
    guide_block = guide_match.group(1)
    for cta_cls in re.findall(r'ctaCls:\s*"([^"]+)"', guide_block):
        assert "bg-indigo-600" not in cta_cls
        assert "bg-emerald-600" not in cta_cls
        assert "bg-rose-600" not in cta_cls

    fdc_jump_match = re.search(
        r'onClick=\{\(\) => handleJumpSuspectFdc\(topHyp\)\}\s+className="([^"]+)"',
        yms,
        flags=re.S,
    )
    assert fdc_jump_match is not None
    assert "bg-sky-600" not in fdc_jump_match.group(1)

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc_text = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_readme = re.search(r"全部回归测试（(\d+)\s*项）", readme_text)
    m_eval = re.search(r"全量\s*\*\*`(\d+)\s+passed`", eval_doc_text)
    assert m_readme and int(m_readme.group(1)) >= 385
    assert m_eval and int(m_eval.group(1)) >= 385


# ---------------- Category 4: Frontend-Backend Contract — Live Scenario Artifacts Format Cleanly ----------------


def test_round60_contract_live_scenario_artifacts_format_to_chinese(api_client: TestClient) -> None:
    collected_yms: Dict[str, Any] = {}
    collected_fdc: Dict[str, Any] = {}
    for sid in ("SCEN-19", "SCEN-10", "SCEN-15", "SCEN-01"):
        r = api_client.post(
            "/api/supervisor/incidents/stream",
            json={"scenario_id": sid, "transport_mode": "snapshot"},
        )
        assert r.status_code == 200
        events, _ = parse_sse_stream(r.text)
        yms_arts = [e["artifact"] for e in events if e.get("event") == "agent_report" and e.get("agent_id") == "yms-agent"]
        fdc_arts = [e["artifact"] for e in events if e.get("event") == "agent_report" and e.get("agent_id") == "fdc-agent"]
        assert yms_arts, f"{sid} missing yms-agent artifact"
        collected_yms[sid] = yms_arts[-1]
        if fdc_arts:
            collected_fdc[sid] = fdc_arts[-1]

    assert collected_yms["SCEN-19"].get("is_composite") is True
    assert collected_yms["SCEN-19"].get("secondary_pattern")

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    script = f"""
import fs from "node:fs";
import {{ formatYmsProofSummary, formatFdcProofSummary }} from {json.dumps(lbl_url)};
const input = JSON.parse(fs.readFileSync(0, "utf-8"));
const out = {{
  yms: Object.fromEntries(Object.entries(input.yms).map(([k, v]) => [k, formatYmsProofSummary(v)])),
  fdc: Object.fromEntries(Object.entries(input.fdc).map(([k, v]) => [k, formatFdcProofSummary(v)])),
}};
console.log(JSON.stringify(out));
"""
    formatted = _run_node_esm(script, {"yms": collected_yms, "fdc": collected_fdc})
    for sid, text in formatted["yms"].items():
        assert any("\u4e00" <= ch <= "\u9fff" for ch in text), f"{sid} YMS summary not Chinese: {text}"
        assert "co-localized" not in text.lower()
        assert "yield drop" not in text.lower()
    assert "Scratch (机械划伤)" in formatted["yms"]["SCEN-19"]
    for sid, text in formatted["fdc"].items():
        assert any("\u4e00" <= ch <= "\u9fff" for ch in text), f"{sid} FDC summary not Chinese: {text}"


# ---------------- Category 5: Write -> Read-Back Closure — Persisted Composite Artifacts & Approval ----------------


def test_round60_write_readback_persisted_composite_incident_proof_and_approval(api_client: TestClient) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot"},
    )
    assert r_stream.status_code == 200
    _, done = parse_sse_stream(r_stream.text)
    inc_id = done["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "approved",
            "expected_version": done["version"],
            "reviewer_note": "Round 60 Stage 2 中文实证与签批写后读闭环验收",
        },
    )
    assert r_app.status_code == 200
    app_data = r_app.json()
    assert app_data["hitl_status"] == "approved"
    assert app_data["case_memory_id"]

    r_detail = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["hitl_status"] == "approved"
    yms_events = [
        e["artifact"]
        for e in (detail.get("swimlane_events") or [])
        if e.get("event") == "agent_report" and e.get("agent_id") == "yms-agent"
    ]
    assert yms_events
    latest_yms = yms_events[-1]
    assert latest_yms.get("secondary_pattern") == "Scratch"
    assert latest_yms.get("is_composite") is True

    lbl_url = (FRONTEND_SRC / "utils" / "labels.js").resolve().as_uri()
    out = _run_node_esm(
        f"""
import fs from "node:fs";
import {{ formatYmsProofSummary }} from {json.dumps(lbl_url)};
const art = JSON.parse(fs.readFileSync(0, "utf-8"));
console.log(JSON.stringify({{ text: formatYmsProofSummary(art) }}));
""",
        latest_yms,
    )
    assert "复合缺陷" in out["text"]
    assert "Edge-Ring (边缘环状)" in out["text"]
    assert "Scratch (机械划伤)" in out["text"]
