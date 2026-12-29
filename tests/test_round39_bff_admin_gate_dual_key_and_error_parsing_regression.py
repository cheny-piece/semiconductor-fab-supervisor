"""Persistent 5-category regression tests for Round 39 (FAB-60).

Covers:
1. Happy Path: get_auth_mode_info() & /health expose distinct_admin_key_required accurately across
   all 5 key combinations (open_demo, approver-only, same-key, admin-only, dual-distinct);
   PUT /api/fdc/api/settings accepts authenticated X-Role: admin and injects FDC_ADMIN_API_KEY
   upstream only when Supervisor key auth is active.
2. Boundary & Hygiene: In open_demo (both Supervisor keys empty) with FDC_ADMIN_API_KEY set,
   PUT /api/fdc/api/settings with X-Role: admin proxies without bridging FDC_ADMIN_API_KEY
   upstream; FastAPI Pydantic 422 validation arrays from real routes match httpError.js parsing
   contract without raw JSON leakage or bare HTTP 422 fallback.
3. Negative & Misuse: Even when SUPERVISOR_ADMIN_KEY is empty, PUT /api/fdc/api/settings strictly
   enforces min_role="admin" (rejecting omitted X-Role, viewer, and approver even with a valid
   SUPERVISOR_APPROVER_KEY before touching upstream and never injecting FDC_ADMIN_API_KEY);
   under dual distinct keys, submitting approver key as X-Role: admin returns 403 admin_api_key_invalid.
4. Frontend-Backend Contract: PipelineStatusBar & UnifiedKnowledgeCenter consume
   distinct_admin_key_required to prevent false green session-key readiness under dual distinct keys;
   apiBase.js buildAdminHeaders supports allowApproverFallback; httpError.js formats Pydantic 422
   arrays with Chinese field labels; App.jsx delegates extractReadableError to extractErrorMessage
   (zero JSON.stringify(payload.detail)) and handles Array.isArray(body?.detail) cleanly;
   ProtocolAndEvalView reads resp.text() once instead of double-reading resp.json() + resp.text().
5. Write -> Read-Back Closure: Across dual-distinct and approver-only modes, authorized admin
   PUT /api/fdc/api/settings persists updated settings on read-back GET and records bff_fdc_mutation
   in SQLite audit_events, while rejected approver/wrong-key writes leave upstream state untouched.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from fastapi.testclient import TestClient
import pytest

from app import bff_proxy
from app.db.sqlite_store import get_sqlite_store

REPO_ROOT = Path(__file__).resolve().parents[1]


class _RecordingFdcSettingsClient:
    """In-memory mock for upstream FDC /api/settings GET & PUT via BFF proxy."""

    def __init__(self) -> None:
        self.is_closed = False
        self.state: Dict[str, Any] = {
            "ref_window": 12,
            "z_threshold": 5.5,
            "l2_threshold": 3.0,
            "top3_threshold": 3.2,
        }
        self.requests: List[Dict[str, Any]] = []

    async def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str] | None = None,
        content: bytes | None = None,
        timeout: Any = None,
    ) -> Any:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": {k.lower(): v for k, v in (headers or {}).items()},
                "content": content or b"",
            }
        )
        if method.upper() == "PUT" and content:
            payload = json.loads(content.decode("utf-8"))
            self.state.update(payload)
        body = json.dumps(self.state, ensure_ascii=False).encode("utf-8")

        class _Resp:
            status_code = 200
            headers = {"content-type": "application/json"}

            def __init__(self, raw: bytes) -> None:
                self.content = raw

        return _Resp(body)


# ---------------- Category 1: Happy Path — distinct_admin_key_required Matrix & Auth Alignment ----------------


@pytest.mark.parametrize(
    ("appr_key", "adm_key", "exp_appr", "exp_adm", "exp_distinct"),
    [
        ("", "", False, False, False),
        ("appr-39", "", True, True, False),
        ("shared-39", "shared-39", True, True, False),
        ("", "adm-only-39", False, True, True),
        ("appr-39", "adm-distinct-39", True, True, True),
    ],
)
def test_round39_happy_path_auth_mode_distinct_admin_key_matrix(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    appr_key: str,
    adm_key: str,
    exp_appr: bool,
    exp_adm: bool,
    exp_distinct: bool,
) -> None:
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", appr_key)
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", adm_key)

    health_auth = api_client.get("/health").json()["auth_mode"]
    assert health_auth["approver_key_required"] is exp_appr
    assert health_auth["admin_key_required"] is exp_adm
    assert health_auth["distinct_admin_key_required"] is exp_distinct

    obs_auth = api_client.get("/api/observability").json()["auth_mode"]
    assert obs_auth == health_auth


# ---------------- Category 2: Boundary & Hygiene — Open-Demo Secret Isolation & Real 422 Array Shape ----------------


def test_round39_boundary_open_demo_no_fdc_secret_bridging_and_real_pydantic_422_shape(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) Open demo (both Supervisor keys empty) + FDC_ADMIN_API_KEY configured:
    #    X-Role: admin proxies cleanly for open demo WITHOUT injecting upstream FDC_ADMIN_API_KEY
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "upstream-fdc-prod-secret-39")

    recorder = _RecordingFdcSettingsClient()
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)

    r_ok = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin"},
        json={"z_threshold": 6.2},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert len(recorder.requests) == 1
    assert "x-api-key" not in recorder.requests[0]["headers"], (
        "Open demo mode must never bridge server-side FDC_ADMIN_API_KEY to upstream without Supervisor key auth"
    )

    # 2) Real FastAPI Pydantic 422 responses return list-shaped detail entries with loc/msg
    r_422_sim = api_client.post(
        "/api/sim/inject",
        headers={"X-Role": "approver"},
        json={"template_id": "x", "alpha": 99.0},
    )
    assert r_422_sim.status_code == 422
    detail_arr = r_422_sim.json().get("detail")
    assert isinstance(detail_arr, list) and len(detail_arr) >= 1
    assert any("loc" in item and "msg" in item for item in detail_arr)


# ---------------- Category 3: Negative & Misuse — Strict BFF Admin Gate & Dual-Key Misuse Blocked ----------------


def test_round39_negative_bff_fdc_settings_never_downgrades_to_approver_and_blocks_wrong_dual_key(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _RecordingFdcSettingsClient()
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "upstream-fdc-secret-39")

    # Case A: SUPERVISOR_ADMIN_KEY empty + SUPERVISOR_APPROVER_KEY empty (open demo)
    # Anonymous, viewer, and approver must ALL be blocked with 403 rbac_forbidden (never downgraded)
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    for hdrs in ({}, {"X-Role": "viewer"}, {"X-Role": "approver"}):
        r = api_client.put("/api/fdc/api/settings", headers=hdrs, json={"z_threshold": 6.5})
        assert r.status_code == 403, (hdrs, r.status_code, r.text)
        assert r.json()["detail"]["code"] == "rbac_forbidden"

    # Case B: SUPERVISOR_ADMIN_KEY empty + SUPERVISOR_APPROVER_KEY configured
    # Even a valid approver key with X-Role: approver must be blocked by admin role gate
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-only-39")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")
    r_appr = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "approver", "X-API-Key": "appr-only-39"},
        json={"z_threshold": 6.5},
    )
    assert r_appr.status_code == 403
    assert r_appr.json()["detail"]["code"] == "rbac_forbidden"

    # Case C: Dual distinct keys — sending approver key with X-Role: admin must fail with admin_api_key_invalid
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-dual-39")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "adm-dual-39")
    r_dual_wrong = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin", "X-API-Key": "appr-dual-39"},
        json={"z_threshold": 6.5},
    )
    assert r_dual_wrong.status_code == 403
    assert r_dual_wrong.json()["detail"]["code"] == "admin_api_key_invalid"

    # Upstream FDC must NEVER have been contacted on any rejected attempt
    assert recorder.requests == []


# ---------------- Category 4: Frontend-Backend Contract — Dual-Key Readiness, 422 Parsing & Single RPC Read ----------------


def test_round39_frontend_dual_key_readiness_422_parsing_and_rpc_single_stream_read_contract() -> None:
    api_base_src = (REPO_ROOT / "frontend" / "src" / "utils" / "apiBase.js").read_text(encoding="utf-8")
    assert "allowApproverFallback = true" in api_base_src

    bar_src = (REPO_ROOT / "frontend" / "src" / "components" / "PipelineStatusBar.jsx").read_text(encoding="utf-8")
    for sym in (
        "distinctAdminKeyRequired",
        "authMode?.distinct_admin_key_required",
        "approverKeyReady",
        "adminKeyReady",
        "distinctAdminKeyRequired ? Boolean(adminKeyVal) : Boolean(adminKeyVal || approverKeyVal)",
        "审批密钥已就绪；管理写操作（如 FDC 阈值保存）仍需单独录入管理员密钥",
    ):
        assert sym in bar_src, f"PipelineStatusBar.jsx missing '{sym}'"

    ukc_src = (REPO_ROOT / "frontend" / "src" / "components" / "UnifiedKnowledgeCenter.jsx").read_text(encoding="utf-8")
    for sym in (
        "distinctAdminKeyRequired",
        "authMode?.distinct_admin_key_required",
        "hasAdminKeyReady",
        "allowApproverFallback: !distinctAdminKeyRequired",
        "录入管理员密钥",
    ):
        assert sym in ukc_src, f"UnifiedKnowledgeCenter.jsx missing '{sym}'"
    # FDC settings PUT must always use buildAdminHeaders (never downgrade to buildApproverHeaders)
    assert "adminKeyRequired\n        ? buildAdminHeaders" not in ukc_src

    http_err_src = (REPO_ROOT / "frontend" / "src" / "utils" / "httpError.js").read_text(encoding="utf-8")
    for sym in (
        "VALIDATION_FIELD_ZH",
        "formatValidationErrorList",
        "Array.isArray(obj)",
        "Array.isArray(obj.detail)",
        "请求参数校验未通过",
    ):
        assert sym in http_err_src, f"httpError.js missing '{sym}'"

    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert 'from "./utils/httpError.js"' in app_src
    assert "extractErrorMessage(payload, httpStatus)" in app_src
    assert "JSON.stringify(payload.detail)" not in app_src, (
        "App.jsx must never dump raw JSON.stringify(payload.detail) into UI alerts"
    )
    assert "Array.isArray(body?.detail)" in app_src
    assert '"validation_error"' in app_src

    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    assert "validation_error:" in gantt_src
    assert "request_schema:" in gantt_src

    proto_src = (REPO_ROOT / "frontend" / "src" / "components" / "ProtocolAndEvalView.jsx").read_text(encoding="utf-8")
    assert "const rawText = await resp.text();" in proto_src
    assert "await resp.json().catch(async () =>" not in proto_src, (
        "ProtocolAndEvalView.jsx must not double-read resp body via resp.json() followed by resp.text()"
    )


# ---------------- Category 5: Write -> Read-Back Closure — Controlled BFF Admin Writes & Audit Persistence ----------------


def test_round39_write_readback_bff_admin_gate_and_upstream_key_injection_closure(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _RecordingFdcSettingsClient()
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: recorder)
    monkeypatch.setenv("FDC_ADMIN_API_KEY", "fdc-upstream-39")

    # 1) Dual distinct keys: rejected approver leaves state at 5.5; valid admin updates to 6.5 & injects FDC key
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-39")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "adm-39")

    r_blocked = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin", "X-API-Key": "appr-39", "X-Trace-ID": "tr-r39-blocked"},
        json={"z_threshold": 9.9},
    )
    assert r_blocked.status_code == 403
    assert api_client.get("/api/fdc/api/settings").json()["z_threshold"] == 5.5

    r_ok_dual = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin", "X-API-Key": "adm-39", "X-Trace-ID": "tr-r39-dual-ok"},
        json={"ref_window": 12, "z_threshold": 6.5, "l2_threshold": 3.5, "top3_threshold": 3.8},
    )
    assert r_ok_dual.status_code == 200, r_ok_dual.text
    put_dual_req = [req for req in recorder.requests if req["method"] == "PUT"][-1]
    assert put_dual_req["headers"].get("x-api-key") == "fdc-upstream-39"
    assert api_client.get("/api/fdc/api/settings").json()["z_threshold"] == 6.5

    # 2) Approver-only mode (SUPERVISOR_ADMIN_KEY empty): X-Role: admin + approver key updates to 5.8 & injects FDC key
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "appr-only-39")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "")

    r_ok_appr_admin = api_client.put(
        "/api/fdc/api/settings",
        headers={"X-Role": "admin", "X-API-Key": "appr-only-39", "X-Trace-ID": "tr-r39-appr-admin-ok"},
        json={"ref_window": 12, "z_threshold": 5.8, "l2_threshold": 3.1, "top3_threshold": 3.3},
    )
    assert r_ok_appr_admin.status_code == 200, r_ok_appr_admin.text
    put_appr_req = [req for req in recorder.requests if req["method"] == "PUT"][-1]
    assert put_appr_req["headers"].get("x-api-key") == "fdc-upstream-39"
    assert api_client.get("/api/fdc/api/settings").json()["z_threshold"] == 5.8

    # Read back SQLite audit_events: both authorized writes logged as admin, blocked write absent
    store = get_sqlite_store()
    audits = store.list_audit_events(limit=30)
    trace_ids = {a.get("trace_id") for a in audits if a.get("action") == "bff_fdc_mutation"}
    assert "tr-r39-dual-ok" in trace_ids
    assert "tr-r39-appr-admin-ok" in trace_ids
    assert "tr-r39-blocked" not in trace_ids
