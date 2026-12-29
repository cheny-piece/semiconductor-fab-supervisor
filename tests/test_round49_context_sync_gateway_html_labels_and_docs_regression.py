"""Persistent 5-category regression tests for Round 49 (FAB-73).

Covers:
1. Happy Path:
   - `resolveCrossSpecialistTarget` (frontend/src/utils/contextSync.js) resolves YMS -> FDC via
     `fdc_wafer_map` / `should_quarantine_etch_chamber` and reverse-maps FDC -> YMS via `fdcWaferId`.
   - `extractErrorMessage` / `formatGatewayHtmlError` (frontend/src/utils/httpError.js) translates
     Nginx 502/503/504 HTML gateway error pages into concise Chinese alerts without leaking HTML tags.
   - Unified `frontend/src/utils/labels.js` translates all subsystem, OCAP action, waveform shape,
     reject category, and defect pattern enums consistently.
2. Boundary & Empty State:
   - Unmatched/empty scenarios, case-insensitive lot/wafer lookups, null/empty HTTP payloads,
     413/429/generic HTML error pages, valid FastAPI 422 arrays, and unknown/snake_case shape_label fallbacks.
3. Negative & Hygiene:
   - ArbitrationSwimlane, UnifiedKnowledgeCenter, and FdcWorkbenchView import shared labels from
     `../utils/labels.js` with zero local drifted dictionaries, every OCAP KB `action_type` is mapped,
     and README.md / docs/eval_benchmark.md stay synchronized at >=350 passed with zero stale 319 counts.
4. Frontend-Backend Contract:
   - PipelineStatusBar routes both 「同批切至 FDC 波形台」 and 「同批切至 YMS 良率台」 through
     `onCrossSwitchSpecialistTab`, wired in App.jsx via `resolveCrossSpecialistTarget` ->
     `handleJumpToFdc` / `handleJumpToYms` (advancing `syncToken` & `syncSource`), and `/api/supervisor/scenarios`
     returns the exact `lot_id` / `wafer_id` / `fdc_wafer_map` contract expected by the resolver.
5. Write -> Read-Back Closure:
   - End-to-end SCEN-19 consultation -> HITL approval -> read back `/api/supervisor/scenarios` &
     `/api/supervisor/incidents?summary=true`, verifying live `SCEN-19` `fdc_wafer_map` round-trips
     cleanly across YMS <-> FDC via `resolveCrossSpecialistTarget` and persisted ledger totals increment.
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
FRONTEND_UTILS = REPO_ROOT / "frontend" / "src" / "utils"


def _run_node_esm(script: str, payload: Dict[str, Any] | None = None) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("Node.js runtime not available for ES module execution test")
    env_payload = json.dumps(payload or {}, ensure_ascii=False)
    proc = subprocess.run(
        [node_bin, "--input-type=module", "-e", script],
        input=env_payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(REPO_ROOT),
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node ESM check failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


def _file_url(path: Path) -> str:
    return path.resolve().as_uri()


# ---------------- Category 1: Happy Path — Cross-Tab Mapping, Gateway HTML & Unified Labels ----------------


def test_round49_happy_path_context_sync_gateway_html_and_shared_labels() -> None:
    ctx_url = _file_url(FRONTEND_UTILS / "contextSync.js")
    err_url = _file_url(FRONTEND_UTILS / "httpError.js")
    lbl_url = _file_url(FRONTEND_UTILS / "labels.js")

    script = f"""
import fs from "node:fs";
import {{ resolveCrossSpecialistTarget }} from {json.dumps(ctx_url)};
import {{ extractErrorMessage }} from {json.dumps(err_url)};
import {{
  formatSubsystemLabel,
  formatOcapActionLabel,
  formatWaveformShapeLabel,
  formatRejectCategoryLabel,
  formatDefectPatternLabel,
}} from {json.dumps(lbl_url)};

const input = JSON.parse(fs.readFileSync(0, "utf-8"));
const scenarios = input.scenarios;

const ymsToFdc = resolveCrossSpecialistTarget({{
  targetTab: "fdc",
  activeContext: {{ lotId: "LOT-202612-05", waferId: "LOT-202612-05-W01", chamber: "", fdcWaferId: "l2901" }},
  scenarios,
  selectedScenarioObj: scenarios[0],
}});

const fdcToYms = resolveCrossSpecialistTarget({{
  targetTab: "yms",
  activeContext: {{ lotId: "LOT-202612-01", waferId: "LOT-202612-01-W01", fdcWaferId: "l3118", chamber: "" }},
  scenarios,
  selectedScenarioObj: scenarios[0],
}});

const nginx502 = "<html><head><title>502 Bad Gateway</title></head><body><center><h1>502 Bad Gateway</h1></center><hr><center>nginx/1.18.0</center></body></html>";
const nginx503 = "<!DOCTYPE html><html><head><title>503 Service Temporarily Unavailable</title></head><body><h1>503 Service Temporarily Unavailable</h1></body></html>";
const nginx504 = "<html><head><title>504 Gateway Time-out</title></head><body><center><h1>504 Gateway Time-out</h1></center></body></html>";

console.log(JSON.stringify({{
  ymsToFdc,
  fdcToYms,
  msg502: extractErrorMessage(nginx502, 502),
  msg503: extractErrorMessage(nginx503, 503),
  msg504: extractErrorMessage(nginx504, 504),
  labels: {{
    tcp_rf: formatSubsystemLabel("tcp_rf"),
    esc_cooling: formatSubsystemLabel("esc_cooling"),
    rf_power: formatSubsystemLabel("rf_power"),
    threshold_reverify: formatOcapActionLabel("threshold_reverify"),
    containment_and_qual: formatOcapActionLabel("containment_and_qual"),
    transient_spike: formatWaveformShapeLabel("transient_spike"),
    ramp_drift: formatWaveformShapeLabel("ramp_drift"),
    missed_secondary_root: formatRejectCategoryLabel("missed_secondary_root"),
    edge_ring_scratch: formatDefectPatternLabel("Edge-Ring+Scratch"),
  }},
}}));
"""
    scenarios = [
        {
            "scenario_id": "SCEN-10",
            "lot_id": "LOT-202612-01",
            "wafer_id": "LOT-202612-01-W01",
            "should_quarantine_etch_chamber": "ETCH-02:CH-A",
            "fdc_wafer_map": {"ETCH-02:CH-A": "l2918", "ETCH-03:CH-B": "l2901"},
        },
        {
            "scenario_id": "SCEN-19",
            "lot_id": "LOT-202612-05",
            "wafer_id": "LOT-202612-05-W01",
            "should_quarantine_etch_chamber": "ETCH-03:CH-B",
            "fdc_wafer_map": {"ETCH-01:CH-A": "l2901", "ETCH-03:CH-B": "l3118"},
        },
    ]

    res = _run_node_esm(script, {"scenarios": scenarios})
    assert res["ymsToFdc"]["fdcWaferId"] == "l3118"
    assert res["ymsToFdc"]["chamber"] == "ETCH-03:CH-B"
    assert res["ymsToFdc"]["matchedScenarioId"] == "SCEN-19"

    assert res["fdcToYms"]["lotId"] == "LOT-202612-05"
    assert res["fdcToYms"]["waferId"] == "LOT-202612-05-W01"
    assert res["fdcToYms"]["chamber"] == "ETCH-03:CH-B"
    assert res["fdcToYms"]["matchedScenarioId"] == "SCEN-19"

    for key, code in (("msg502", "502"), ("msg503", "503"), ("msg504", "504")):
        msg = res[key]
        assert code in msg
        assert "<html" not in msg.lower() and "<title" not in msg.lower() and "nginx" not in msg.lower()

    lbl = res["labels"]
    assert "顶部射频" in lbl["tcp_rf"]
    assert "背冷氦气" in lbl["esc_cooling"]
    assert "射频功率" in lbl["rf_power"]
    assert lbl["threshold_reverify"] == "降阈复核"
    assert "Qual" in lbl["containment_and_qual"]
    assert lbl["transient_spike"] == "瞬态尖峰"
    assert "爬坡" in lbl["ramp_drift"]
    assert "次生根因" in lbl["missed_secondary_root"]
    assert "复合双源" in lbl["edge_ring_scratch"]


# ---------------- Category 2: Boundary & Empty State — Fallbacks, Generic HTML & Edge Enums ----------------


def test_round49_boundary_empty_context_gateway_variants_and_label_fallbacks() -> None:
    ctx_url = _file_url(FRONTEND_UTILS / "contextSync.js")
    err_url = _file_url(FRONTEND_UTILS / "httpError.js")
    lbl_url = _file_url(FRONTEND_UTILS / "labels.js")

    script = f"""
import {{ resolveCrossSpecialistTarget }} from {json.dumps(ctx_url)};
import {{ extractErrorMessage }} from {json.dumps(err_url)};
import {{
  formatSubsystemLabel,
  formatOcapActionLabel,
  formatWaveformShapeLabel,
}} from {json.dumps(lbl_url)};

const emptyFdc = resolveCrossSpecialistTarget({{
  targetTab: "fdc",
  activeContext: {{ lotId: "LOT-UNKNOWN", fdcWaferId: "l2918", chamber: "ETCH-01:CH-A" }},
  scenarios: [],
  selectedScenarioObj: null,
}});

const html413 = "<html><head><title>413 Request Entity Too Large</title></head><body><h1>413 Request Entity Too Large</h1></body></html>";
const htmlGeneric = "<html><body><h1>418 Custom Proxy Page</h1></body></html>";
const plainZh = "审批密钥无效，请重新录入。";
const fastapi422 = JSON.stringify({{ detail: [{{ loc: ["body", "instruction"], msg: "String should have at least 2 characters" }}] }});

console.log(JSON.stringify({{
  emptyFdc,
  msgEmpty504: extractErrorMessage("", 504),
  msgNull502: extractErrorMessage(null, 502),
  msgHtml413: extractErrorMessage(html413, 413),
  msgHtmlGeneric: extractErrorMessage(htmlGeneric, 520),
  msgPlainZh: extractErrorMessage(plainZh, 403),
  msg422: extractErrorMessage(fastapi422, 422),
  emptySub: formatSubsystemLabel("", "全通道平稳"),
  unknownSub: formatSubsystemLabel("custom_sensor_x"),
  unknownOcap: formatOcapActionLabel("", "标准规程"),
  snakeLabelShape: formatWaveformShapeLabel("step_shift", "step_shift"),
  cnLabelShape: formatWaveformShapeLabel("step_shift", "已标注台阶突变"),
}}));
"""
    res = _run_node_esm(script)
    assert res["emptyFdc"]["fdcWaferId"] == "l2918"
    assert res["emptyFdc"]["chamber"] == "ETCH-01:CH-A"
    assert res["emptyFdc"]["matchedScenarioId"] == ""

    assert "504" in res["msgEmpty504"] and "超时" in res["msgEmpty504"]
    assert "502" in res["msgNull502"] and "网关" in res["msgNull502"]
    assert "413" in res["msgHtml413"] and "<html" not in res["msgHtml413"].lower()
    assert "HTTP 520" in res["msgHtmlGeneric"] and "<html" not in res["msgHtmlGeneric"].lower()
    assert res["msgPlainZh"] == "审批密钥无效，请重新录入。"
    assert "排程约束指令" in res["msg422"]

    assert res["emptySub"] == "全通道平稳"
    assert res["unknownSub"] == "custom_sensor_x"
    assert res["unknownOcap"] == "标准规程"
    assert res["snakeLabelShape"] == "台阶突变"
    assert res["cnLabelShape"] == "已标注台阶突变"


# ---------------- Category 3: Negative & Hygiene — Zero Dict Drift, Full OCAP Coverage & Docs Sync ----------------


def test_round49_negative_zero_local_dict_drift_ocap_kb_coverage_and_docs_sync() -> None:
    comp_dir = REPO_ROOT / "frontend" / "src" / "components"
    arb_src = (comp_dir / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    kb_src = (comp_dir / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    fdc_src = (comp_dir / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")
    labels_src = (FRONTEND_UTILS / "labels.js").read_text(encoding="utf-8")

    for name, src in (
        ("ArbitrationSwimlane.jsx", arb_src),
        ("UnifiedKnowledgeCenter.jsx", kb_src),
        ("FdcWorkbenchView.jsx", fdc_src),
    ):
        assert "../utils/labels.js" in src, f"{name} must import shared labels from ../utils/labels.js"
        for banned_decl in (
            "const SUBSYSTEM_LABELS =",
            "const SUBSYSTEM_ZH =",
            "const OCAP_ACTION_LABELS =",
            "const OCAP_ACTION_ZH =",
            "const SHAPE_ZH =",
            "const REJECT_CATEGORY_LABELS =",
            "const REJECT_CATEGORY_ZH =",
        ):
            assert banned_decl not in src, f"{name} still defines duplicate local dict '{banned_decl}'"

    assert "formatWaveformShapeLabel(sen.shape, sen.shape_label)" in arb_src
    assert "{sen.shape_label || sen.shape}" not in arb_src

    # Verify every action_type in OCAP KB jsonl is mapped in shared utils/labels.js
    kb_lines = [
        json.loads(line)
        for line in (REPO_ROOT / "config" / "ocap_and_arbitration_kb.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    action_types = sorted({str(row.get("action_type") or "").strip() for row in kb_lines if row.get("action_type")})
    assert len(action_types) >= 6
    for atype in action_types:
        assert f"{atype}:" in labels_src or f'"{atype}":' in labels_src, f"OCAP action_type '{atype}' missing from labels.js"

    # Verify README.md & docs/eval_benchmark.md synced to >=350 passed with zero stale 319 counts
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm and m_ev
    rm_cnt, ev_cnt = int(m_rm.group(1)), int(m_ev.group(1))
    assert rm_cnt >= 350 and ev_cnt >= 350 and rm_cnt == ev_cnt
    assert "319 项" not in readme_doc
    assert "319 passed" not in eval_doc
    for tok in (
        "ClosureLedgerPanel",
        "SOLVER_TIMEOUT",
        "formatGatewayHtmlError",
        "utils/labels.js",
        "resolveCrossSpecialistTarget",
    ):
        assert tok in readme_doc, f"README.md missing Round 44-49 token '{tok}'"
        assert tok in eval_doc, f"docs/eval_benchmark.md missing Round 44-49 token '{tok}'"


# ---------------- Category 4: Frontend-Backend Contract — Ribbon Wiring & Scenarios Mapping Schema ----------------


def test_round49_frontend_backend_contract_cross_switch_wiring_and_scenarios_schema(
    api_client: TestClient,
) -> None:
    bar_src = (REPO_ROOT / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    assert "onCrossSwitchSpecialistTab" in bar_src
    assert 'onCrossSwitchSpecialistTab("fdc")' in bar_src
    assert 'onCrossSwitchSpecialistTab("yms")' in bar_src
    assert "resolveCrossSpecialistTarget" in app_src
    assert "handleCrossSwitchSpecialistTab" in app_src
    assert "onCrossSwitchSpecialistTab={handleCrossSwitchSpecialistTab}" in app_src
    assert 'syncSource: "jump_fdc"' in app_src
    assert 'syncSource: "jump_yms"' in app_src

    resp = api_client.get("/api/supervisor/scenarios")
    assert resp.status_code == 200
    scens = resp.json().get("scenarios") or []
    mapped = [s for s in scens if isinstance(s.get("fdc_wafer_map"), dict) and len(s["fdc_wafer_map"]) > 0]
    assert len(mapped) >= 10
    for s in mapped[:5]:
        assert s.get("scenario_id") and s.get("lot_id") and s.get("wafer_id")


# ---------------- Category 5: Write -> Read-Back Closure — Live Scenario Round-Trip & Ledger ----------------


def test_round49_write_readback_scenario_cross_sync_and_ledger_closure(
    api_client: TestClient,
) -> None:
    r_scens = api_client.get("/api/supervisor/scenarios")
    assert r_scens.status_code == 200
    scenarios = r_scens.json()["scenarios"]
    scen19 = next((s for s in scenarios if s.get("scenario_id") == "SCEN-19"), None)
    assert scen19 is not None and scen19.get("fdc_wafer_map")

    # Round-trip SCEN-19 from real backend catalog through JS resolveCrossSpecialistTarget
    ctx_url = _file_url(FRONTEND_UTILS / "contextSync.js")
    script = f"""
import fs from "node:fs";
import {{ resolveCrossSpecialistTarget }} from {json.dumps(ctx_url)};
const {{ scenarios, scen19 }} = JSON.parse(fs.readFileSync(0, "utf-8"));
const toFdc = resolveCrossSpecialistTarget({{
  targetTab: "fdc",
  activeContext: {{ lotId: scen19.lot_id, waferId: scen19.wafer_id, chamber: "", fdcWaferId: "" }},
  scenarios,
  selectedScenarioObj: null,
}});
const backToYms = resolveCrossSpecialistTarget({{
  targetTab: "yms",
  activeContext: {{ lotId: "", waferId: "", fdcWaferId: toFdc.fdcWaferId, chamber: "" }},
  scenarios,
  selectedScenarioObj: null,
}});
console.log(JSON.stringify({{ toFdc, backToYms }}));
"""
    rt = _run_node_esm(script, {"scenarios": scenarios, "scen19": scen19})
    assert rt["toFdc"]["fdcWaferId"] in set(scen19["fdc_wafer_map"].values())
    assert rt["toFdc"]["matchedScenarioId"] == "SCEN-19"
    assert rt["backToYms"]["lotId"] == scen19["lot_id"]
    assert rt["backToYms"]["waferId"] == scen19["wafer_id"]

    # Write -> Read-Back: stream SCEN-19, approve, and confirm persisted read-back in incidents ledger
    before = api_client.get("/api/supervisor/incidents?summary=true&limit=20").json()["ledger_summary"]
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 49 FAB-73 closure"},
    )
    assert r_app.status_code == 200
    after_body = api_client.get("/api/supervisor/incidents?summary=true&limit=40").json()
    assert after_body["ledger_summary"]["approved_count"] == before["approved_count"] + 1
    row = next((r for r in after_body["incidents"] if r["incident_id"] == inc_id), None)
    assert row is not None and row["hitl_status"] == "approved"
