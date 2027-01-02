from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import httpx
import pytest

from app import bff_proxy
from app.db.sqlite_store import get_sqlite_store
from app.main import VALID_REJECT_CATEGORIES

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeUpstreamResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_body: Any = None,
        headers: Dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.content = json.dumps(json_body if json_body is not None else {"ok": True}).encode("utf-8")
        self.headers = headers or {"content-type": "application/json; charset=utf-8"}


class _RecordingAsyncClient:
    """In-memory stand-in for pooled httpx.AsyncClient used to verify BFF headers, URLs, and pooling."""

    def __init__(self, responder: Any) -> None:
        self.calls: List[Dict[str, Any]] = []
        self._responder = responder
        self.is_closed = False

    async def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str] | None = None,
        content: bytes = b"",
        timeout: Any = None,
    ) -> _FakeUpstreamResponse:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "headers": dict(headers or {}),
                "content": content,
                "timeout": timeout,
            }
        )
        return self._responder(method, url, headers or {}, content)

    async def aclose(self) -> None:
        self.is_closed = True


# ---------------- Category 1 & 5: Happy Path + Write -> Read-Back Audit Loop ----------------


def test_bff_mutation_rbac_admin_key_injection_and_audit_write_read_back(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Authorized PUT /api/fdc/api/settings injects FDC_ADMIN_API_KEY and persists an audit event."""
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-secret-key-999")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "unit-test-admin-key")
    recorder = _RecordingAsyncClient(
        lambda m, u, h, c: _FakeUpstreamResponse(status_code=200, json_body={"z_threshold": 6.5})
    )
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    resp = api_client.put(
        "/api/fdc/api/settings",
        json={"ref_window": 12, "z_threshold": 6.5, "l2_threshold": 3.5, "top3_threshold": 3.8},
        headers={
            "X-Role": "admin",
            "X-API-Key": "unit-test-admin-key",
            "X-Trace-ID": "tr-bff-audit-01",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["z_threshold"] == 6.5
    assert len(recorder.calls) == 1
    sent_headers = {k.lower(): v for k, v in recorder.calls[0]["headers"].items()}
    assert sent_headers.get("x-api-key") == "fdc-secret-key-999"

    # Write -> Read-Back: verify immutable audit_events entry was recorded in SQLite
    store = get_sqlite_store()
    events = store.list_audit_events(limit=20)
    matched = [
        e for e in events
        if e["action"] == "bff_fdc_mutation" and e.get("trace_id") == "tr-bff-audit-01"
    ]
    assert matched, f"Expected bff_fdc_mutation audit event, got {events}"
    assert matched[0]["actor_role"] == "admin"
    assert matched[0]["detail"]["subpath"] == "api/settings"


def test_bff_yms_case_revoke_approver_records_audit_event(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Authorized POST /api/yms/.../revoke forwards to YMS and writes a read-back verifiable audit record."""
    recorder = _RecordingAsyncClient(
        lambda m, u, h, c: _FakeUpstreamResponse(status_code=200, json_body={"ok": True, "case_id": "CASE-01"})
    )
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    resp = api_client.post(
        "/api/yms/api/yms/cases/CASE-01/revoke",
        json={"reason": "工艺变更下线"},
        headers={"X-Role": "approver", "X-Trace-ID": "tr-yms-revoke-01"},
    )
    assert resp.status_code == 200
    assert resp.json()["case_id"] == "CASE-01"
    assert len(recorder.calls) == 1

    store = get_sqlite_store()
    events = store.list_audit_events(limit=20)
    matched = [
        e for e in events
        if e["action"] == "bff_yms_mutation" and e.get("trace_id") == "tr-yms-revoke-01"
    ]
    assert matched
    assert matched[0]["actor_role"] == "approver"
    assert matched[0]["detail"]["subpath"] == "api/yms/cases/CASE-01/revoke"


# ---------------- Category 3: Negative Paths & RBAC Privilege Escalation Guards ----------------


def test_bff_blocks_viewer_and_unauthorized_admin_settings_mutation(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Viewer role and unauthenticated admin-key requests must be blocked BEFORE upstream forwarding."""
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-secret-key-999")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "unit-test-admin-key")
    recorder = _RecordingAsyncClient(
        lambda m, u, h, c: _FakeUpstreamResponse(status_code=200, json_body={"ok": True})
    )
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    # 1. When SUPERVISOR_ADMIN_KEY is active, PUT /api/fdc/api/settings must reject default/approver/viewer/bad-key
    for hdrs in (
        {},
        {"X-Role": "viewer"},
        {"X-Role": "approver"},
        {"X-Role": "admin"},
        {"X-Role": "admin", "X-API-Key": "wrong-key"},
    ):
        r = api_client.put("/api/fdc/api/settings", json={"z_threshold": 6.5}, headers=hdrs)
        assert r.status_code == 403, f"Expected 403 for headers {hdrs}, got {r.status_code}"

    # 2. When SUPERVISOR_ADMIN_KEY is empty (demo mode), viewer & invalid roles are still blocked
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    assert api_client.put("/api/fdc/api/settings", json={"z_threshold": 6.5}, headers={"X-Role": "viewer"}).status_code == 403
    assert api_client.put("/api/fdc/api/settings", json={"z_threshold": 6.5}, headers={"X-Role": "guest"}).status_code == 403

    # 3. Governance POST routes must reject viewer & invalid roles
    for path in (
        "/api/yms/api/yms/cases/CASE-01/revoke",
        "/api/yms/api/yms/cases/CASE-01/restore",
        "/api/yms/api/yms/analyses/ANA-01/review",
        "/api/yms/api/hub/fdc/cases/CHK-01/revoke",
        "/api/fdc/api/analyses/ANA-01/review",
        "/api/fdc/api/analyses/ANA-01/promote-case",
    ):
        r_view = api_client.post(path, json={}, headers={"X-Role": "viewer"})
        assert r_view.status_code == 403, f"Expected 403 for viewer on {path}, got {r_view.status_code}"
        r_bad = api_client.post(path, json={}, headers={"X-Role": "superuser"})
        assert r_bad.status_code == 403, f"Expected 403 for invalid role on {path}, got {r_bad.status_code}"

    # Upstream must NEVER have been contacted on any rejected request
    assert recorder.calls == []


# ---------------- Category 2: Boundary, Oversized Payload, Stream Bypass & Pool Lifecycle ----------------


def test_bff_body_size_cap_rejects_oversized_payload_with_413(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Payloads exceeding MAX_PROXY_BODY_BYTES must return 413 payload_too_large before touching upstream."""
    monkeypatch.setattr(bff_proxy, "MAX_PROXY_BODY_BYTES", 256)
    recorder = _RecordingAsyncClient(
        lambda m, u, h, c: _FakeUpstreamResponse(status_code=200, json_body={"ok": True})
    )
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    oversized = {"filename": "huge.csv", "content_base64": "A" * 512, "question": "test"}
    resp = api_client.post("/api/fdc/api/uploads/analyze/stream", json=oversized)
    assert resp.status_code == 413
    assert resp.json()["detail"]["code"] == "payload_too_large"
    assert recorder.calls == []

    # Valid small payload within cap proceeds normally
    small = {"question": "ok"}
    resp_ok = api_client.post("/api/yms/api/yms/analyses/ANA-01/followup", json=small)
    assert resp_ok.status_code == 200
    assert len(recorder.calls) == 1


def test_bff_json_endpoint_ignores_sse_accept_header_and_sanitizes_query_safely(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sending Accept: text/event-stream to JSON endpoints must NOT bypass FDC deduplication/sanitization."""
    def _responder(method: str, url: str, headers: Dict[str, str], content: bytes) -> _FakeUpstreamResponse:
        if "api/alarms" in url:
            return _FakeUpstreamResponse(
                status_code=200,
                json_body=[
                    {"wafer_id": "l2918", "health_index": 12},
                    {"wafer_id": "l2918", "health_index": 12},
                    {"wafer_id": "l3118", "health_index": 24},
                ],
            )
        return _FakeUpstreamResponse(status_code=200, json_body={"cases": []})

    recorder = _RecordingAsyncClient(_responder)
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    r_alarms = api_client.get(
        "/api/fdc/api/alarms",
        headers={"Accept": "text/event-stream"},
    )
    assert r_alarms.status_code == 200
    assert [a["wafer_id"] for a in r_alarms.json()] == ["l2918", "l3118"]

    # Query param containing substring 'q=' (e.g. foo_q=1) must still inject empty q=
    r_cases = api_client.get("/api/fdc/api/knowledge/cases?foo_q=1")
    assert r_cases.status_code == 200
    assert "foo_q=1&q=" in recorder.calls[-1]["url"]


def test_bff_http_client_pool_reuses_and_closes_cleanly() -> None:
    """Loop-scoped BFF httpx.AsyncClient must reuse instances within a loop and close cleanly on shutdown."""
    async def _exercise() -> None:
        c1 = bff_proxy.get_bff_http_client()
        c2 = bff_proxy.get_bff_http_client()
        assert c1 is c2
        assert isinstance(c1, httpx.AsyncClient)
        assert not c1.is_closed
        await bff_proxy.close_bff_http_clients()
        assert c1.is_closed
        assert len(bff_proxy._BFF_LOOP_CLIENTS) == 0

    asyncio.run(_exercise())


# ---------------- Category 4: Frontend UnifiedKnowledgeCenter Contract ----------------


def test_unified_knowledge_center_maps_all_enums_and_handles_errors_and_empty_states() -> None:
    """Ensure UnifiedKnowledgeCenter maps reject_category/YMS status to Chinese, surfaces errors, and renders empty states."""
    src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    labels_src = (REPO_ROOT / "frontend" / "src" / "utils" / "labels.js").read_text(encoding="utf-8")

    # 1. All backend VALID_REJECT_CATEGORIES must have Chinese labels (zero raw enum leakage)
    assert "formatRejectCategoryLabel" in src and "../utils/labels.js" in src
    for cat in sorted(VALID_REJECT_CATEGORIES):
        assert cat in labels_src, f"Missing Chinese label mapping for reject_category '{cat}'"

    # 2. All YMS review statuses must have Chinese labels
    assert "YMS_STATUS_ZH" in src
    for st in ("pending_review", "confirmed", "rejected", "fast_pass"):
        assert st in src, f"Missing Chinese label mapping for YMS status '{st}'"

    # 3. Error feedback banner + retry instead of silent catch
    assert "supErr" in src and "重试" in src

    # 4. Empty states for YMS/FDC hits & governance lists
    assert "暂无匹配的 YMS 工艺机理条目" in src
    assert "暂无匹配的 FDC 维修手册片段" in src
    assert "当前暂无生效中的 YMS 沉淀案例" in src
    assert "当前暂无生效中的 FDC 案例记忆" in src


def test_arbitration_swimlane_executive_first_and_progressive_disclosure_contract() -> None:
    """Ensure ArbitrationSwimlane places the verdict card first, adds 3-step conflict strip, and collapses verbose trace/SOPs."""
    src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    assert "仲裁核心裁决（结论置顶）" in src
    assert "ConflictStoryStrip" in src
    assert "showRawTrace" in src and "展开全过程" in src
    assert "expandedSopIds" in src and "点击展开详情" in src


def test_scen19_composite_blast_radius_provenance_and_three_column_linkage_contract(
    api_client: TestClient,
) -> None:
    """Verify SCEN-19 merges primary Etch + secondary CMP blast radius with source_roots provenance, read-back persistence, and 3-column UI linkage."""
    from tests.conftest import parse_sse_stream

    resp = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot"},
    )
    assert resp.status_code == 200
    _, rec = parse_sse_stream(resp.text)
    blast = rec.get("blast_radius") or {}
    assert blast.get("is_multi_root_merged") is True
    roots = blast.get("source_roots") or []
    assert len(roots) >= 2
    root_keys = {r["chamber_key"] for r in roots}
    assert "ETCH-03:CH-B" in root_keys and "CMP-01:PLATEN-2" in root_keys

    hold_lots = blast.get("hold_lots") or []
    assert hold_lots
    assert all(isinstance(l.get("source_chambers"), list) and l["source_chambers"] for l in hold_lots)
    assert any("CMP-01:PLATEN-2" in l["source_chambers"] for l in hold_lots)
    assert any("ETCH-03:CH-B" in l["source_chambers"] for l in hold_lots)

    # Write -> Read-Back persistence check
    detail = api_client.get(f"/api/supervisor/incidents/{rec['incident_id']}")
    assert detail.status_code == 200
    persisted_blast = detail.json()["blast_radius"]
    assert persisted_blast["is_multi_root_merged"] is True
    assert {r["chamber_key"] for r in persisted_blast["source_roots"]} == root_keys

    # Frontend Plan A linkage contract (Top 5-Step Live Causal Rail + Collapsible Sidebar + Wide Focus Stages)
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    bar_src = (REPO_ROOT / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    sidebar_src = (REPO_ROOT / "frontend" / "src" / "components" / "IncidentSidebar.jsx").read_text(encoding="utf-8")
    swimlane_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")

    assert "工单队列" in sidebar_src
    assert "② → ③ 联动" in swimlane_src
    assert "承接 ② 锁定故障源" in gantt_src
    assert "来源故障腔" in gantt_src
    assert "跨工段联合处置说明" in gantt_src

    # Plan A Architecture Contracts:
    # 1. Single Plan A stage layout + zero-write first-visit auto-hydration
    assert "workbenchStage" in app_src and "sidebarCollapsed" in app_src
    assert "pickFeaturedIncidentForAutoHydrate" in app_src and "autoHydratedRef" in app_src
    # 2. Top 3-Step 1:1 Live Causal Rail (strictly 1 active step per stage) + Lightweight Glossary Popover + YMS/FDC Return Ribbon
    assert "术语与数据说明" in bar_src and "GLOSSARY_ITEMS" in bar_src
    for step_label in ("异常接入", "破案锁定", "止损方案与签批"):
        assert step_label in bar_src, f"PipelineStatusBar missing Plan A 3-step causal item '{step_label}'"
    assert bar_src.count('activeRing: activeStage === "action"') == 1, (
        "Only 1 causal step may bind activeRing to activeStage === 'action' (prevent duplicate '当前' badges)"
    )
    assert bar_src.count('activeRing: activeStage === "verdict"') == 1
    assert bar_src.count('activeRing: activeStage === "welcome"') == 1
    assert "回到破案结论" in bar_src and "直达止损签批" in bar_src
    # 3. Collapsible Slim Left Rail with tucked engineering drawer
    assert "onToggleCollapse" in sidebar_src and "联调与节点状态" in sidebar_src
    assert "isAwaitingHitl" in sidebar_src
    assert "重跑该场景会诊" in sidebar_src and "启动联合排查" in sidebar_src and "启动盲测排查" in sidebar_src
    assert "formatIncidentLocalTime" in sidebar_src
    # 4. Wide Stage 2 verdict + proof split + primary next-stage CTA + raw-enum text sanitizer
    assert "useState(false)" in swimlane_src and "showCitedIds" in swimlane_src
    assert "下一步：核对方案与签批" in swimlane_src and "onGoToActionStage" in swimlane_src
    assert "sanitizeDisplayText" in swimlane_src
    # 5. Wide Stage 3 plain-Chinese primary + cross-chart lot highlight + HITL panel
    assert "A. 查过去账 · 扣留已流出污染货（止血）" in gantt_src
    assert "B. 排未来账 · 坏腔停修期间把排队" in gantt_src
    assert "改前 · 工厂原顺序排班" in gantt_src and "改后 · AI 智能重排方案" in gantt_src
    assert "hoveredLotId" in gantt_src and "highlightedLotId" in gantt_src
    assert "hitlSpotlightTick" in gantt_src and "id=\"hitl-action-panel\"" in gantt_src
    assert "返回破案结论" in gantt_src



