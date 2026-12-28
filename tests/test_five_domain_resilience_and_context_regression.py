from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import httpx
import pytest

from app import bff_proxy
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FailingAsyncClient:
    """Simulated unreachable/timed-out upstream httpx client for BFF 503 resilience checks."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls: list[tuple[str, str]] = []

    async def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str] | None = None,
        content: bytes = b"",
        timeout: Any = None,
    ) -> Any:
        self.calls.append((method, url))
        raise self._exc


# ---------------- Category 1: Happy Path — Five-Domain Protocol, Context & Knowledge APIs ----------------


def test_five_domain_protocol_scenarios_and_knowledge_happy_path(api_client: TestClient) -> None:
    """Protocol card, observability L1-L4 summary, scenarios cross-module map, and knowledge endpoints all respond cleanly."""
    r_card = api_client.get("/.well-known/agent.json")
    assert r_card.status_code == 200
    card = r_card.json()
    assert card["agent_id"] == "fab-supervisor"
    assert isinstance(card.get("capabilities"), list) and len(card["capabilities"]) >= 4

    r_obs = api_client.get("/api/observability")
    assert r_obs.status_code == 200
    obs = r_obs.json()
    assert obs["rss_budget_mb"] == 128.0
    assert obs["container_mem_limit_mb"] == 256.0
    assert isinstance(obs.get("benchmark_summary"), dict)
    for key in ("l1_ocap_rag", "l2_multi_agent_ablation", "l3_ortools_dispatch", "l4_chaos_and_load"):
        assert key in obs["benchmark_summary"], f"Missing benchmark section {key}"

    r_scen = api_client.get("/api/supervisor/scenarios")
    assert r_scen.status_code == 200
    scenarios = r_scen.json()["scenarios"]
    scen10 = next((s for s in scenarios if s["scenario_id"] == "SCEN-10"), None)
    assert scen10 is not None
    assert scen10.get("lot_id") and scen10.get("wafer_id")
    assert isinstance(scen10.get("fdc_wafer_map"), dict) and len(scen10["fdc_wafer_map"]) >= 1

    r_ocap = api_client.get("/api/supervisor/knowledge/ocap?q=&top_k=12")
    assert r_ocap.status_code == 200
    ocap_body = r_ocap.json()
    assert ocap_body["total_docs"] >= 10
    assert len(ocap_body["results"]) >= 1


# ---------------- Category 2: Boundary & Empty States ----------------


def test_knowledge_ocap_out_of_domain_query_returns_clean_empty_list(api_client: TestClient) -> None:
    """Out-of-domain OCAP search returns HTTP 200 with empty results rather than throwing 500 or raw errors."""
    r = api_client.get("/api/supervisor/knowledge/ocap", params={"q": "番茄炒蛋菜谱微波炉加热", "top_k": 5})
    assert r.status_code == 200
    body = r.json()
    assert body["results"] == []
    assert body["total_docs"] >= 1


# ---------------- Category 3: Negative Path — BFF 503 Structured Degradation ----------------


@pytest.mark.parametrize(
    "path,exc_cls",
    [
        ("/api/yms/api/yms/lots", httpx.ConnectError),
        ("/api/yms/api/yms/wafers/LOT-202612-01-W01", httpx.ReadTimeout),
        ("/api/fdc/api/alarms", httpx.ConnectError),
        ("/api/fdc/api/wafers/l2918", httpx.ReadTimeout),
    ],
)
def test_bff_returns_structured_503_on_yms_and_fdc_outage(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    exc_cls: type[Exception],
) -> None:
    """YMS/FDC BFF outages must return structured 503 JSON so workbench retry banners can recover cleanly."""
    fake_client = _FailingAsyncClient(exc_cls("simulated outage"))
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: fake_client)

    resp = api_client.get(path)
    assert resp.status_code == 503
    detail = resp.json()["detail"]
    assert detail["code"] == "upstream_unreachable"
    assert detail["message"]
    assert "Traceback" not in detail["message"]


# ---------------- Category 4: Frontend Contracts (FAB-07 & FAB-08) ----------------


def test_yms_and_fdc_workbenches_enforce_unmount_abort_and_retry_ux() -> None:
    """Verify YmsWorkbenchView and FdcWorkbenchView abort in-flight streams/fetches on unmount and offer 1-click retry."""
    yms_src = (REPO_ROOT / "frontend" / "src" / "components" / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    fdc_src = (REPO_ROOT / "frontend" / "src" / "components" / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")

    # YMS unmount cleanup & retry controls
    for ref_name in ("initAbortRef", "contextAbortRef", "abortRef", "replayAbortRef"):
        assert f"{ref_name}.current.abort()" in yms_src, f"YmsWorkbenchView missing cleanup abort for {ref_name}"
    assert "loadYmsCatalog" in yms_src
    assert "重试连接" in yms_src
    assert "加载批次晶圆列表失败" in yms_src
    assert "加载晶圆热力图失败" in yms_src

    # FDC unmount cleanup, uploadDetailAbortRef wiring, retry & mobile select width
    for ref_name in ("alarmsAbortRef", "abortRef", "channelAbortRef", "uploadDetailAbortRef"):
        assert f"{ref_name}.current.abort()" in fdc_src, f"FdcWorkbenchView missing cleanup abort for {ref_name}"
    assert "uploadDetailAbortRef.current = detailCtrl" in fdc_src
    assert "handleRetryFdc" in fdc_src
    assert "detailReloadTick" in fdc_src
    assert "重试连接" in fdc_src
    assert "max-w-[230px] sm:max-w-[290px]" in fdc_src


def test_pipeline_status_bar_and_app_five_domain_mobile_and_context_sync_contract() -> None:
    """Verify 5-domain mobile nav touch targets, global context ribbon, and stale context reset on scenario/incident switch."""
    bar_src = (REPO_ROOT / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    for mod_id in ("workbench", "yms", "fdc", "knowledge", "protocol"):
        assert f'"{mod_id}"' in bar_src
        assert f'"{mod_id}"' in app_src

    # 390px narrow mobile nav & context ribbon touch friendliness
    assert "overflow-x-auto" in bar_src
    assert "whitespace-nowrap shrink-0" in bar_src
    assert "min-h-[34px]" in bar_src
    assert "min-h-[32px]" in bar_src
    assert "全局上下文联动" in bar_src
    assert "同批切至 FDC 波形台" in bar_src
    assert "同批切至 YMS 良率台" in bar_src

    # App resets contextOverride across handleSelectScenario, handleStartConsultation, handleSelectHistoricalIncident
    assert app_src.count("syncToken: (prev.syncToken || 0) + 1") >= 5
    assert "visitedTabs.has(\"protocol\")" in app_src


def test_yms_and_fdc_workbenches_enforce_ux_four_redlines_contract() -> None:
    """Verify FAB-13 (YMS) and FAB-14 (FDC) satisfy UX-First 4 redlines: conclusion-first, next-action guide, 3-step flow, progressive disclosure, and zero raw JSON fallback."""
    yms_src = (REPO_ROOT / "frontend" / "src" / "components" / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    fdc_src = (REPO_ROOT / "frontend" / "src" / "components" / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")

    # FAB-13: YMS Workbench 4 Redlines
    assert "ymsNextActionGuide" in yms_src
    assert "第 1 步 · 选片并归因" in yms_src
    assert "第 3 步 · 复核沉淀或送总控" in yms_src
    assert "核心归因结论（3 秒速览）" in yms_src
    assert "3 步完成单晶圆良率归因与跨系统联动" in yms_src
    assert 'id="yms-review-panel"' in yms_src
    assert "const [showOnnxDetail, setShowOnnxDetail] = useState(false);" in yms_src
    assert "const [showEvidenceMeta, setShowEvidenceMeta] = useState(false);" in yms_src
    assert "const [showToolTrace, setShowToolTrace] = useState(false);" in yms_src
    assert "chamber: topChamberKey || undefined" in yms_src
    assert "ONNX Ready" not in yms_src and "VLM Fallback" not in yms_src

    # FAB-14: FDC Workbench 4 Redlines
    assert "fdcNextActionGuide" in fdc_src
    assert "第 1 步 · 看波形并发起排障" in fdc_src
    assert "第 3 步 · 复核沉淀或联动总控" in fdc_src
    assert "物理根因快检结论（点击传感器即时置顶看波形）" in fdc_src
    assert "3 步完成 72 维多模态波形排障与总控联动" in fdc_src
    assert 'id="fdc-review-panel"' in fdc_src
    assert "const [showAllWaveforms, setShowAllWaveforms] = useState(false);" in fdc_src
    assert "const [showMultimodalDetail, setShowMultimodalDetail] = useState(false);" in fdc_src
    assert "const [showToolTrace, setShowToolTrace] = useState(false);" in fdc_src
    assert "lotId: activeContext?.lotId" in fdc_src
    assert "JSON.stringify(diag" not in fdc_src
    assert "JSON.stringify(obs)" not in fdc_src


# ---------------- Category 5: Write -> Read-Back Closure (Consultation -> HITL -> Knowledge Center) ----------------


def test_hitl_decision_write_reflects_immediately_in_knowledge_cases_and_observability(
    api_client: TestClient,
) -> None:
    """Write -> Read-Back: creating an incident and approving it surfaces in knowledge/cases and observability."""
    create_resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert create_resp.status_code == 200
    _, inc = parse_sse_stream(create_resp.text)
    inc_id = inc["incident_id"]
    ver = inc["version"]

    approve_resp = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "approved",
            "expected_version": ver,
            "reviewer_note": "五域闭环回归验收确认",
        },
    )
    assert approve_resp.status_code == 200
    approved = approve_resp.json()
    assert approved["hitl_status"] == "approved"
    assert approved.get("case_memory_id")

    # Read back from UnifiedKnowledgeCenter backing endpoint
    cases_resp = api_client.get("/api/supervisor/knowledge/cases")
    assert cases_resp.status_code == 200
    cases_body = cases_resp.json()
    assert cases_body["verified_count"] >= 1
    assert any(
        c.get("case_memory_id") == approved["case_memory_id"]
        and c.get("scenario_id") == "SCEN-10"
        and c.get("executive_summary")
        for c in cases_body["verified_cases"]
    )

    # Read back from ProtocolAndEvalView backing endpoint
    obs_resp = api_client.get("/api/observability")
    assert obs_resp.status_code == 200
    obs_body = obs_resp.json()
    assert obs_body["memory_flywheel"]["verified_cases_count"] >= 1
