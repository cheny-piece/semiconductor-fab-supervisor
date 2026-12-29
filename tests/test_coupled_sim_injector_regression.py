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

    def __init__(self, fail_fdc: bool = False, fdc_status_code: int = 200) -> None:
        self.fail_fdc = fail_fdc
        self.fdc_status_code = fdc_status_code
        self.is_closed = False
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
            if self.fdc_status_code >= 400:
                return _FakeSimUpstreamResponse(self.fdc_status_code, {"detail": "simulated FDC HTTP failure"})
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
        self.is_closed = True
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


def test_random_blind_box_injection_seals_all_spoilers_until_grading(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Random blind-box mode hides template, conflict category, and culprit chamber from both inject & scenarios list."""
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "random_blind", "affected_lot_count": 3, "seed": 424242},
    )
    assert r_inj.status_code == 200, r_inj.text
    inj = r_inj.json()
    assert inj["blind_sealed"] is True
    assert inj["is_random_blind"] is True
    assert inj["category"] == "blind_sealed"
    assert inj["fdc_chamber"] == ""
    assert inj["fdc_wafer_map"] == {}
    assert "Conflict-" not in inj["title"]
    assert "template_label" not in inj["provenance"]

    # Scenarios listing also keeps the blind-box sealed with zero spoilers
    scens = api_client.get("/api/supervisor/scenarios").json()["scenarios"]
    sim_entry = next((s for s in scens if s["scenario_id"] == inj["sim_id"]), None)
    assert sim_entry is not None
    assert sim_entry["blind_sealed"] is True
    assert sim_entry["category"] == "blind_sealed"
    assert sim_entry["template_id"] == "blind_sealed"
    assert sim_entry["fdc_wafer_map"] == {}

    # Frontend contract: IncidentSidebar defaults to blindMode=true and SimInjectorModal defaults to random_blind
    sidebar_src = (REPO_ROOT / "frontend" / "src" / "components" / "IncidentSidebar.jsx").read_text(encoding="utf-8")
    modal_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")
    assert "useState(true)" in sidebar_src and "blindMode" in sidebar_src
    assert 'useState("random_blind")' in modal_src and "blind_sealed" in modal_src

    # Regression guard: DispatchGanttPanel must never use invalid Tailwind v3 height `h-6.5` (collapses bars to 0px)
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    assert "h-6.5" not in gantt_src and "h-7" in gantt_src


# ---------------- Round 21 Regressions: FAB-22, FAB-23, FAB-24 ----------------


def test_sim_http_client_pool_reuse_and_partial_failure_compensation(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-23: Reuse loop-scoped Keep-Alive client across inject/reset and compensate orphan YMS lot on FDC failure."""
    created_clients: List[_MockThreeServiceHttpClient] = []

    def _factory(*args: Any, **kwargs: Any) -> _MockThreeServiceHttpClient:
        cli = _MockThreeServiceHttpClient()
        created_clients.append(cli)
        return cli

    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", _factory)

    # 1. Partial failure on clean sandbox (prior_sim_count == 0): YMS succeeds, FDC throws -> auto YMS rollback!
    failing_cli = _MockThreeServiceHttpClient(fail_fdc=True)
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: failing_cli)
    r_fail = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "rf_single_root", "target_chamber": "ETCH-03:CH-B", "seed": 510001},
    )
    assert r_fail.status_code == 503
    assert r_fail.json()["detail"]["code"] == "sim_upstream_unavailable"
    assert "已自动补偿清理 YMS 孤儿仿真数据" in r_fail.json()["detail"]["reason"]
    assert any(c["method"] == "DELETE" and "/api/yms/sim/reset" in c["url"] for c in failing_cli.calls)
    assert api_client.get("/api/sim/scenarios").json()["count"] == 0

    # 2. Keep-Alive pool reuse across multiple injections + reset (single AsyncClient instantiation)
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", _factory)
    r1 = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "rf_single_root", "target_chamber": "ETCH-03:CH-B", "seed": 510002},
    )
    assert r1.status_code == 200
    r2 = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "vacuum_single_root", "target_chamber": "ETCH-02:CH-A", "seed": 510003},
    )
    assert r2.status_code == 200
    assert len(created_clients) == 1
    assert created_clients[0].is_closed is False

    # 3. Partial failure when prior active SIM scenarios exist (prior_sim_count == 2): MUST NOT wipe existing YMS lots
    created_clients[0].fdc_status_code = 500
    r_partial = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "conflict_c_composite", "target_chamber": "ETCH-03:CH-A", "seed": 510004},
    )
    assert r_partial.status_code == 503
    assert "已保留现有沙箱数据未执行全局重置" in r_partial.json()["detail"]["reason"]
    assert not any(c["method"] == "DELETE" and "/api/yms/sim/reset" in c["url"] for c in created_clients[0].calls)
    assert api_client.get("/api/sim/scenarios").json()["count"] == 2

    # 4. Explicit reset reuses the exact same pooled client
    created_clients[0].fdc_status_code = 200
    r_reset = api_client.delete("/api/sim/reset", headers={"X-Role": "approver"})
    assert r_reset.status_code == 200
    assert len(created_clients) == 1
    assert api_client.get("/api/sim/scenarios").json()["count"] == 0


def test_sim_reset_sandbox_isolation_under_demo_protect_delete(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-22: Under DEMO_PROTECT_DELETE=1, production DELETE stays 403 while /api/sim/reset clears ONLY sandbox records."""
    monkeypatch.setenv("DEMO_PROTECT_DELETE", "1")
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    store = get_sqlite_store()
    # Create & approve a real production incident (must survive sandbox reset)
    store.create_or_replace_incident(
        {
            "incident_id": "INC-PROD-KEEP-01",
            "scenario_id": "SCEN-10",
            "lot_id": "LOT-202612-10",
            "wafer_id": "W-LOT10-01",
            "defect_pattern": "Scratch",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.96,
            "quarantined_chamber": None,
            "is_simulated": False,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "CMP_PLANAR", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"},
                "joint_confidence": 0.96,
                "executive_summary": "Production incident protected by DEMO_PROTECT_DELETE",
            },
        }
    )
    r_appr = api_client.post(
        "/api/supervisor/incidents/INC-PROD-KEEP-01/approve",
        headers={"X-Role": "approver"},
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "正式工单签批保护校验"},
    )
    assert r_appr.status_code == 200
    assert api_client.get("/api/supervisor/knowledge/cases").json()["verified_count"] == 1

    # Production DELETE must still be blocked with 403 demo_protected
    r_del_prod = api_client.delete(
        "/api/supervisor/incidents/INC-PROD-KEEP-01",
        headers={"X-Role": "admin", "X-API-Key": "unit-test-admin-key"},
    )
    assert r_del_prod.status_code == 403
    assert r_del_prod.json()["detail"]["code"] == "demo_protected"

    # Inject a simulated scenario + simulated incident + approval token
    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "rf_single_root", "target_chamber": "ETCH-03:CH-B", "seed": 620001},
    )
    assert r_inj.status_code == 200
    sim_id = r_inj.json()["sim_id"]
    store.create_or_replace_incident(
        {
            "incident_id": "INC-SIM-CLEAR-01",
            "scenario_id": sim_id,
            "lot_id": f"LOT-{sim_id}",
            "wafer_id": f"LOT-{sim_id}-W01",
            "defect_pattern": "Edge-Ring",
            "transport_mode": "live",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.93,
            "quarantined_chamber": "ETCH-03:CH-B",
            "is_simulated": True,
        }
    )
    store.issue_approval_token("INC-SIM-CLEAR-01", expected_version=1, issued_by_role="approver")

    # Sandbox reset succeeds even under DEMO_PROTECT_DELETE=1 and clears ONLY SIM-* data
    r_reset = api_client.delete("/api/sim/reset", headers={"X-Role": "approver"})
    assert r_reset.status_code == 200
    body = r_reset.json()
    assert body["sandbox_only"] is True
    assert body["demo_delete_guard_preserved_production"] is True
    assert body["supervisor_removed_scenarios"] == 1
    assert body["supervisor_removed_incidents"] == 1

    # Read-back verification: SIM-* cleared, production incident & verified case 100% preserved
    assert api_client.get("/api/sim/scenarios").json()["count"] == 0
    assert api_client.get("/api/supervisor/incidents/INC-SIM-CLEAR-01").status_code == 404
    assert api_client.get("/api/supervisor/incidents/INC-PROD-KEEP-01").status_code == 200
    assert api_client.get("/api/supervisor/knowledge/cases").json()["verified_count"] == 1


def test_sim_frontend_resilience_and_downstream_step_zh_contract() -> None:
    """FAB-22 & FAB-24: Guard SimInjectorModal/App AbortController + error retry UX and 100% Chinese downstream_step mapping."""
    import re

    modal_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    swim_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")

    # FAB-22: SimInjectorModal has no silent .catch(() => {}), cleans up 3 AbortControllers, and provides retry button
    assert ".catch(() => {})" not in modal_src
    for tok in ("tplAbortRef", "injectAbortRef", "resetAbortRef", "AbortController", "tplErr", "重试加载模板"):
        assert tok in modal_src, f"SimInjectorModal.jsx missing resilience token '{tok}'"

    # FAB-22: App + ArbitrationSwimlane guard simGrade fetch with AbortController + visible error + retry
    for tok in ("simGradeAbortRef", "simGradeSeqRef", "simGradeError", "onRetrySimGrade"):
        assert tok in app_src, f"App.jsx missing simGrade resilience token '{tok}'"
    for tok in ("simGradeError", "onRetrySimGrade", "重试对账"):
        assert tok in swim_src, f"ArbitrationSwimlane.jsx missing simGrade error/retry token '{tok}'"

    # FAB-24: Extract DOWNSTREAM_STEP_LABELS keys and verify 100% coverage of all backend sim + preset downstream_step enums
    match = re.search(r"const\s+DOWNSTREAM_STEP_LABELS\s*=\s*\{([^}]+)\};", gantt_src, re.S)
    assert match is not None, "DOWNSTREAM_STEP_LABELS block missing from DispatchGanttPanel.jsx"
    mapped_keys = set(re.findall(r"([A-Z0-9_]+)\s*:\s*\"[^\"]+\"", match.group(1)))

    # All simulated Etch & CMP downstream steps
    sim_rows = coupled_injector._build_sim_mes_trackout_rows(
        trigger_lot_id="LOT-SIM-TEST",
        primary_root=("ETCH_MAIN", "ETCH-03", "CH-B"),
        secondary_root=("CMP_POLISH", "CMP-01", "PLATEN-2"),
        affected_lot_count=8,
        seed=123456,
    )
    expected_steps = (
        set(coupled_injector.SIM_ETCH_DOWNSTREAM_STEPS)
        | set(coupled_injector.SIM_CMP_DOWNSTREAM_STEPS)
        | {str(r["downstream_step"]) for r in sim_rows}
    )

    # Plus all preset mes_trackout_history downstream steps from config/etch_wip_scenarios.json
    wip_cfg = json.loads((REPO_ROOT / "config" / "etch_wip_scenarios.json").read_text(encoding="utf-8"))
    for row in wip_cfg.get("mes_trackout_history") or []:
        if row.get("downstream_step"):
            expected_steps.add(str(row["downstream_step"]))

    missing_steps = sorted(expected_steps - mapped_keys)
    assert not missing_steps, f"Unmapped downstream_step enums in DispatchGanttPanel.jsx: {missing_steps}"


# ---------------- Round 23 Regressions: FAB-27 & FAB-28 ----------------


def test_blind_box_seal_enforcement_mismatch_guard_and_unlock_closure(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-27: Seal /api/sim/scenarios & bundle.zip before arbitration, block mismatched grading (422), unlock after run."""
    mock_http = _MockThreeServiceHttpClient()
    monkeypatch.setattr(coupled_injector.httpx, "AsyncClient", lambda *a, **kw: mock_http)

    r_inj = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "random_blind", "affected_lot_count": 3, "seed": 730001},
    )
    assert r_inj.status_code == 200, r_inj.text
    inj = r_inj.json()
    sim_id = inj["sim_id"]
    lot_id = inj["lot_id"]

    # 1. /api/sim/scenarios must NOT leak sealed template_id, category, fdc_wafer_map, or full provenance
    sim_list = api_client.get("/api/sim/scenarios").json()["scenarios"]
    entry = next((s for s in sim_list if s["sim_id"] == sim_id), None)
    assert entry is not None
    assert entry["blind_sealed"] is True
    assert entry["template_id"] == "blind_sealed"
    assert entry["category"] == "blind_sealed"
    assert entry["fdc_wafer_map"] == {}
    assert entry["provenance"].get("blind_sealed") is True
    assert "template_label" not in entry["provenance"]
    assert "fdc_provenance" not in entry["provenance"]

    # 2. Before any consultation incident exists for this blind sim, bundle.zip MUST be blocked (403 blind_box_sealed)
    r_zip_sealed = api_client.get(f"/api/sim/scenarios/{sim_id}/bundle.zip")
    assert r_zip_sealed.status_code == 403
    assert r_zip_sealed.json()["detail"]["code"] == "blind_box_sealed"

    # 3. Attempting to grade this blind sim using an unrelated incident (e.g. SCEN-19) MUST fail with 422 & zero leak
    store = get_sqlite_store()
    store.create_or_replace_incident(
        {
            "incident_id": "INC-UNRELATED-SCEN19",
            "scenario_id": "SCEN-19",
            "lot_id": "LOT-202612-19",
            "wafer_id": "W-LOT19-01",
            "defect_pattern": "Edge-Ring+Scratch",
            "transport_mode": "snapshot",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.94,
        }
    )
    r_mismatch = api_client.get(f"/api/sim/scenarios/{sim_id}/grade/INC-UNRELATED-SCEN19")
    assert r_mismatch.status_code == 422
    mismatch_detail = r_mismatch.json()["detail"]
    assert mismatch_detail["code"] == "sim_incident_mismatch"
    assert "sealed_ground_truth" not in r_mismatch.text

    # 4. Write -> Read-Back closure: once an incident for sim_id is persisted, grading succeeds AND bundle.zip unlocks
    store.create_or_replace_incident(
        {
            "incident_id": "INC-MATCHED-BLIND-01",
            "scenario_id": sim_id,
            "lot_id": lot_id,
            "wafer_id": inj["wafer_id"],
            "defect_pattern": "Edge-Ring",
            "transport_mode": "live",
            "version": 1,
            "status": "awaiting_hitl",
            "hitl_status": "pending",
            "joint_confidence": 0.92,
            "is_simulated": True,
            "arbitration": {
                "status": "resolved",
                "primary_root": {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"},
                "joint_confidence": 0.92,
            },
        }
    )
    r_grade = api_client.get(f"/api/sim/scenarios/{sim_id}/grade/INC-MATCHED-BLIND-01")
    assert r_grade.status_code == 200
    assert r_grade.json()["sim_id"] == sim_id
    assert "sealed_ground_truth" in r_grade.json()

    r_zip_unlocked = api_client.get(f"/api/sim/scenarios/{sim_id}/bundle.zip")
    assert r_zip_unlocked.status_code == 200
    assert r_zip_unlocked.headers["content-type"] == "application/zip"


def test_spa_static_sibling_prefix_guard_and_frontend_blind_hydration_contracts(
    api_client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-27 & FAB-28: Prevent sibling-prefix SPA traversal, bind simGrade to activeIncidentScenarioId, fix autoHydrate."""
    import asyncio
    from app.main import serve_spa_or_404

    dist_dir = tmp_path / "dist"
    sibling_dir = tmp_path / "dist_secret"
    dist_dir.mkdir()
    sibling_dir.mkdir()
    (dist_dir / "index.html").write_text("<html><body>SPA_INDEX_OK</body></html>", encoding="utf-8")
    (sibling_dir / "leak.txt").write_text("TOP_SECRET_SIBLING_FILE", encoding="utf-8")

    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist_dir))

    # Direct invocation targeting sibling-prefix directory must NEVER return leak.txt (must fall back to index.html)
    resp = asyncio.run(serve_spa_or_404("../dist_secret/leak.txt"))
    assert Path(resp.path).resolve() == (dist_dir / "index.html").resolve()

    # HTTP-level encoded traversal attempt also never returns sibling file
    r_trav = api_client.get("/..%2Fdist_secret/leak.txt")
    assert "TOP_SECRET_SIBLING_FILE" not in r_trav.text

    # Source contract checks for FAB-27 & FAB-28
    main_src = (REPO_ROOT / "app" / "main.py").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    modal_src = (REPO_ROOT / "frontend" / "src" / "components" / "SimInjectorModal.jsx").read_text(encoding="utf-8")

    assert "candidate.is_relative_to(dist_root)" in main_src
    assert "activeIncidentScenarioId" in app_src
    assert "fetchSimGradeForIncident(activeIncidentScenarioId, incidentId)" in app_src
    assert 'i.hitl_status === "awaiting_hitl"' not in app_src
    assert 'st === "awaiting_hitl"' in app_src or 'i.status === "awaiting_hitl"' in app_src
    assert "仲裁后自动解锁 CSV 验算包" in modal_src
