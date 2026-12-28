"""Persistent 5-category regression tests for the Coupled 3-Service Digital Twin Fault Injector & Blind Verification."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict, List
import zipfile

from fastapi.testclient import TestClient
import pytest

from app.a2a.protocol import make_fdc_normal_artifact
from app.db.sqlite_store import get_sqlite_store
from app.mcp_server.fab_dispatch_mcp import calc_blast_radius
from app.sim import coupled_injector
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeSimUpstreamResponse:
    def __init__(self, status_code: int = 200, json_body: Dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._body = json_body or {"ok": True}
        self.text = json.dumps(self._body, ensure_ascii=False)

    def json(self) -> Dict[str, Any]:
        return self._body


class _MockThreeServiceHttpClient:
    """In-memory mock for YMS (:8002) and FDC (:8001) sandbox inject/reset HTTP calls."""

    def __init__(self, fail_fdc: bool = False) -> None:
        self.fail_fdc = fail_fdc
        self.calls: List[Dict[str, Any]] = []

    async def post(self, url: str, json: Dict[str, Any] | None = None, **kwargs: Any) -> _FakeSimUpstreamResponse:
        self.calls.append({"method": "POST", "url": url, "json": json})
        body = json or {}
        if "/api/yms/sim/inject" in url:
            lot_id = str(body.get("lot_id") or "LOT-SIM-TEST")
            return _FakeSimUpstreamResponse(
                200,
                {
                    "ok": True,
                    "lot_id": lot_id,
                    "trigger_wafer_id": f"{lot_id}-W01",
                    "wafer_count": 25,
                    "abnormal_wafers": 10,
                    "avg_yield_pct": 83.5,
                    "provenance": {
                        "dataset": "WM-811K (TSMC / IEEE TSM 2015)",
                        "wm811k_sample_idx": 412,
                        "base_pattern": body.get("pattern") or "Edge-Ring",
                        "is_real_sample": True,
                    },
                    "trigger_wafer_csv": "0,1,2\n1,2,1\n",
                    "lot_routing_csv": "lot_id,wafer_id,yield_pct\nLOT-SIM,W01,81.2\n",
                },
            )
        if "/api/sim/inject" in url:
            if self.fail_fdc:
                raise RuntimeError("simulated FDC connect error")
            wid = str(body.get("wafer_id") or "sim_test_root")
            subsys = str(body.get("target_subsystem") or "rf_power")
            alpha = float(body.get("alpha") or 0.0)
            z_val = 1.42 if subsys == "normal" else (4.25 if body.get("target_z_min") else 7.65)
            return _FakeSimUpstreamResponse(
                200,
                {
                    "ok": True,
                    "wafer_id": wid,
                    "experiment": body.get("experiment") or "l29",
                    "measured_max_abs_z": z_val,
                    "measured_health_index": 96.0 if subsys == "normal" else 52.0,
                    "is_anomaly_at_default_5_5": z_val > 5.5,
                    "top_subsystem": subsys,
                    "provenance": {
                        "dataset": "LAM 9600 Metal Etch Benchmark (Wise et al., J. Chemometrics 1999)",
                        "source_normal_wafer": "l2905",
                        "source_fault_wafer": None if subsys == "normal" else "l2918",
                        "alpha": alpha,
                        "measured_max_abs_z": z_val,
                    },
                    "csv_text": "Time,Step Number,RF Btm Rfl Pwr\n0,4,12.5\n",
                },
            )
        return _FakeSimUpstreamResponse(404, {"error": "unknown"})

    async def delete(self, url: str, **kwargs: Any) -> _FakeSimUpstreamResponse:
        self.calls.append({"method": "DELETE", "url": url})
        if "/api/yms/sim/reset" in url:
            return _FakeSimUpstreamResponse(200, {"ok": True, "removed_lots": 2})
        if "/api/sim/reset" in url:
            return _FakeSimUpstreamResponse(200, {"ok": True, "removed_wafers": 2})
        return _FakeSimUpstreamResponse(200, {"ok": True})

    async def aclose(self) -> None:
        return None


# ---------------- Category 1: Happy Path — Templates, Injection, Scenarios Listing & Raw Zip Bundle ----------------


def test_sim_templates_injection_and_raw_verify_bundle_happy_path(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Templates expose 6 physical templates & 4 verified public references; injection creates SIM-* & downloadable zip."""
    r_tpl = api_client.get("/api/sim/templates")
    assert r_tpl.status_code == 200
    tpl_body = r_tpl.json()
    assert len(tpl_body["templates"]) == 6
    assert len(tpl_body["references"]) == 4
    ref_urls = " ".join(r["url"] for r in tpl_body["references"])
    assert "wm-811k" in ref_urls and "eigenvector.com" in ref_urls and "fernuni-hagen.de" in ref_urls and "arxiv.org" in ref_urls

    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={
            "template_id": "conflict_b_subthreshold",
            "target_chamber": "ETCH-01:CH-B",
            "alpha": 0.48,
            "affected_lot_count": 4,
            "seed": 20261228,
        },
    )
    assert r_inj.status_code == 200, r_inj.text
    inj = r_inj.json()
    sim_id = inj["sim_id"]
    assert sim_id.startswith("SIM-")
    assert inj["lot_id"] == f"LOT-{sim_id}"
    assert inj["provenance"]["yms_provenance"]["wm811k_sample_idx"] == 412

    # Scenarios listing surfaces SIM-* at the top with transport_required='live' and zero leaked ground truth
    scens = api_client.get("/api/supervisor/scenarios").json()["scenarios"]
    sim_entry = next((s for s in scens if s["scenario_id"] == sim_id), None)
    assert sim_entry is not None
    assert sim_entry["is_simulated"] is True
    assert sim_entry["transport_required"] == "live"
    assert "sealed_ground_truth" not in sim_entry

    # Downloadable raw CSV verification zip contains all 5 raw verification files
    r_zip = api_client.get(f"/api/sim/scenarios/{sim_id}/bundle.zip")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
        names = set(zf.namelist())
        assert "yms_trigger_wafer_map.csv" in names
        assert "yms_lot_routing.csv" in names
        assert "supervisor_mes_trackout.csv" in names
        assert "provenance.json" in names
        assert "README_VERIFY.md" in names
        assert any(n.startswith("fdc_sim_") and n.endswith(".csv") for n in names)


# ---------------- Category 2: Boundary & Sandbox Isolation (Max 5 FIFO + Zero Production Memory Pollution) ----------------


def test_sim_sandbox_fifo_cap_zero_memory_pollution_and_atomic_reset(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforce max 5 active SIM-* scenarios, isolate simulated approvals from verified case memory, and reset cleanly."""
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    created_ids: List[str] = []
    for idx in range(6):
        r = api_client.post(
            "/api/sim/inject",
            json={
                "template_id": "rf_single_root",
                "target_chamber": "ETCH-03:CH-B",
                "affected_lot_count": 3,
                "seed": 300001 + idx,
            },
        )
        assert r.status_code == 200
        created_ids.append(r.json()["sim_id"])

    active_sims = api_client.get("/api/sim/scenarios").json()["scenarios"]
    assert len(active_sims) == 5
    assert all(s["sim_id"] != created_ids[0] for s in active_sims)

    # Approving a simulated incident must NEVER pollute verified_arbitration_cases
    store = get_sqlite_store()
    sim_id = created_ids[-1]
    store.create_or_replace_incident(
        {
            "incident_id": "INC-SIM-ISOLATE-01",
            "scenario_id": sim_id,
            "lot_id": f"LOT-{sim_id}",
            "wafer_id": f"LOT-{sim_id}-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "live",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.94,
            "quarantined_chamber": "ETCH-03:CH-B",
            "is_simulated": True,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
                "joint_confidence": 0.94,
                "executive_summary": "Simulated run",
            },
        }
    )
    appr = api_client.post(
        "/api/supervisor/incidents/INC-SIM-ISOLATE-01/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "沙箱测试签批"},
    )
    assert appr.status_code == 200
    appr_body = appr.json()
    assert appr_body["sandbox_isolated"] is True
    assert appr_body["case_memory_id"] is None
    assert api_client.get("/api/supervisor/knowledge/cases").json()["verified_count"] == 0

    # Atomic 3-service reset clears all SIM-* scenarios and simulated incidents
    r_rst = api_client.delete("/api/sim/reset", headers={"X-Role": "approver"})
    assert r_rst.status_code == 200
    rst = r_rst.json()
    assert rst["supervisor_removed_scenarios"] == 5
    assert rst["supervisor_removed_incidents"] >= 1
    assert rst["yms_reset_ok"] is True and rst["fdc_reset_ok"] is True
    assert api_client.get("/api/sim/scenarios").json()["count"] == 0


# ---------------- Category 3: Negative Paths — Physical Coupling Violations, RBAC 403 & Upstream Outage 503 ----------------


def test_sim_rejects_physically_invalid_params_viewer_rbac_and_upstream_outage(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject viewer RBAC (403), physically invalid chamber/template combos (422), and FDC outage (503)."""
    assert api_client.post("/api/sim/inject", headers={"X-Role": "viewer"}, json={"template_id": "rf_single_root"}).status_code == 403
    assert api_client.delete("/api/sim/reset", headers={"X-Role": "viewer"}).status_code == 403

    # Physically invalid target chamber for Conflict-A (true root must be CMP-01:PLATEN-2)
    r_inv1 = api_client.post(
        "/api/sim/inject",
        json={"template_id": "conflict_a_confounder", "target_chamber": "ETCH-03:CH-B"},
    )
    assert r_inv1.status_code == 422

    # Unknown chamber name
    r_inv2 = api_client.post(
        "/api/sim/inject",
        json={"template_id": "rf_single_root", "target_chamber": "FAKE-99:CH-Z"},
    )
    assert r_inv2.status_code == 422

    # Upstream FDC outage returns structured 503
    failing_http = _MockThreeServiceHttpClient(fail_fdc=True)
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: failing_http)
    r_503 = api_client.post(
        "/api/sim/inject",
        json={"template_id": "rf_single_root", "target_chamber": "ETCH-03:CH-B"},
    )
    assert r_503.status_code == 503
    assert r_503.json()["detail"]["code"] == "sim_upstream_unavailable"


# ---------------- Category 4: Frontend & Documentation Provenance Contracts ----------------


def test_sim_injector_frontend_and_provenance_doc_contracts() -> None:
    """Verify data_provenance.md, SimInjectorModal, IncidentSidebar, ArbitrationSwimlane, and App satisfy UX & provenance contracts."""
    doc = (REPO_ROOT / "docs" / "data_provenance.md").read_text(encoding="utf-8")
    modal_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")
    sidebar_src = (REPO_ROOT / "frontend" / "src" / "components" / "IncidentSidebar.jsx").read_text(encoding="utf-8")
    swim_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    for ref_tok in ("WM-811K", "MixedWM38", "LAM 9600", "SMT2020", "arxiv.org/abs/2507.20357"):
        assert ref_tok in doc, f"docs/data_provenance.md missing reference '{ref_tok}'"

    assert "可控故障注入实验台" in modal_src
    assert "/api/sim/templates" in modal_src and "/api/sim/inject" in modal_src and "/api/sim/reset" in modal_src
    assert "下载原始 CSV 验算包" in modal_src
    assert "先去 YMS 良率台看新晶圆" in modal_src and "先去 FDC 波形台看新波形" in modal_src
    assert "+ 注入实测单" in sidebar_src and "Live 盲测" in sidebar_src
    assert "SimBlindGradeCard" in swim_src and "盲测真值对账" in swim_src and "查看 4 层数据出处凭证" in swim_src
    assert "SimInjectorModal" in app_src and "fetchSimGradeForIncident" in app_src


# ---------------- Category 5: Write -> Read-Back Coupled Blast Radius & Blind Grading Closure ----------------


def test_sim_coupled_blast_radius_and_blind_grading_end_to_end(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject Conflict-A confounder -> verify dynamic MES blast radius -> run arbitration -> verify blind scorecard passes."""
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    r_inj = api_client.post(
        "/api/sim/inject",
        json={
            "template_id": "conflict_a_confounder",
            "confounder_chamber": "ETCH-02:CH-A",
            "affected_lot_count": 5,
            "seed": 424242,
        },
    )
    assert r_inj.status_code == 200
    inj = r_inj.json()
    sim_id = inj["sim_id"]
    lot_id = inj["lot_id"]

    # Dynamic MES Blast Radius reads the exact 5 injected lots for CMP-01:PLATEN-2
    blast = calc_blast_radius(
        step_id="CMP_POLISH",
        tool_id="CMP-01",
        chamber_id="PLATEN-2",
        lot_id=lot_id,
    )
    assert blast["affected_lot_count"] == 5
    assert any(h["lot_id"] == lot_id for h in blast["hold_lots"])

    # Run blind arbitration over custom_fixtures (simulating the exact Live YMS/FDC responses) & unseal scorecard
    custom_fix = {
        sim_id: {
            "scenario_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": inj["wafer_id"],
            "fdc_wafer_map": inj["fdc_wafer_map"],
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": lot_id,
                "wafer_id": inj["wafer_id"],
                "yield_pct": 79.4,
                "defect_pattern": "Scratch",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-02",
                        "chamber_id": "CH-A",
                        "p_value_fdr": 0.003,
                        "yield_delta": -15.0,
                        "abn_coverage": 0.85,
                        "confidence": 0.84,
                        "evidence_id": "YMS:STAT-S1",
                        "wat_pm_note": "Confounded routing",
                    },
                    {
                        "rank": 2,
                        "step_id": "CMP_POLISH",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-2",
                        "p_value_fdr": 0.005,
                        "yield_delta": -14.2,
                        "abn_coverage": 0.88,
                        "confidence": 0.82,
                        "evidence_id": "YMS:STAT-S2",
                        "wat_pm_note": "CMP pad overdue",
                        "wat_evidence_id": "YMS:SQL-S2",
                    },
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-S1", "kind": "stat", "summary": "Confounder top-1"},
                    {"evidence_id": "YMS:STAT-S2", "kind": "stat", "summary": "CMP-01/PLATEN-2"},
                    {"evidence_id": "YMS:SQL-S2", "kind": "sql", "summary": "CMP pad overdue"},
                ],
                "summary": "Scratch lot with ETCH-02/CH-A routing overlap.",
            },
            "fdc_round1": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": lot_id,
                "wafer_id": inj["wafer_id"],
                "yield_pct": 79.4,
                "defect_pattern": "Scratch",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "CMP_POLISH",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-2",
                        "p_value_fdr": 0.002,
                        "yield_delta": -15.4,
                        "abn_coverage": 0.91,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-S2",
                        "wat_pm_note": "CMP pad overdue",
                        "wat_evidence_id": "YMS:SQL-S2",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-S2", "kind": "stat", "summary": "CMP-01/PLATEN-2 isolated"},
                    {"evidence_id": "YMS:SQL-S2", "kind": "sql", "summary": "CMP pad overdue"},
                ],
                "summary": "Excluding falsified ETCH-02/CH-A isolates CMP-01/PLATEN-2.",
            },
            "fdc_round2": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 3.5),
            },
        }
    }
    r_run = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": sim_id, "custom_fixtures": custom_fix},
    )
    assert r_run.status_code == 200
    _, rec = parse_sse_stream(r_run.text)
    assert rec["quarantined_chamber"] is None

    r_grade = api_client.get(f"/api/sim/scenarios/{sim_id}/grade/{rec['incident_id']}")
    assert r_grade.status_code == 200
    grade = r_grade.json()
    assert grade["overall_pass"] is True
    assert grade["root_hit"] is True
    assert grade["zero_false_quarantine"] is True
    assert grade["blast_radius_recall"] == 1.0
