"""Persistent 5-category regression tests for FAB-35 and FAB-36 (Round 27).

Covers:
1. Happy Path: POST /api/supervisor/dispatch/preview with valid structured extra_constraints succeeds (200);
   BFF proxy honors cfg.max_json_body_bytes and forwards valid requests/SSE streams cleanly.
2. Boundary & Empty States: null/empty extra_constraints accepted; exact MAX_JSON_BODY_BYTES ceiling enforced
   by BFF proxy (<= limit passes, limit + 1 returns 413); oversized constraint arrays (>64 / >16) rejected with 422.
3. Negative Paths: malformed extra_constraints on /api/supervisor/dispatch/preview return structured 422
   (never 500); malformed extra_constraints on /api/mcp/rpc return JSON-RPC -32602; BFF streaming proxy
   gracefully closes upstream stream on client disconnect (CancelledError & is_disconnected()).
4. Frontend Contracts: DispatchGanttPanel maps all error codes/violated_rules to Chinese labels without leaking
   raw English enum codes into JSX, and Stage 2/3 enforce 390px mobile touch heights and dark-mode hover contrast.
5. Write -> Read-Back Closure: constraint edit (v1 -> v2) followed by read-only /dispatch/preview with stored
   applied_constraints succeeds and leaves persisted incident version untouched; invalid preview returns 422
   without corrupting the stored incident.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from app import bff_proxy
from app.config import get_settings
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeBffResponse:
    def __init__(self, status_code: int = 200, content: bytes = b'{"ok":true}') -> None:
        self.status_code = status_code
        self.content = content
        self.headers = {"content-type": "application/json"}


class _RecordingBffClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    async def request(
        self,
        method: str,
        url: str,
        headers: Dict[str, str] | None = None,
        content: bytes = b"",
        timeout: Any = None,
    ) -> _FakeBffResponse:
        self.calls.append((method, url, len(content)))
        return _FakeBffResponse(200, b'{"ok":true}')


class _FakeUpstreamStream:
    def __init__(self, chunks: list[bytes], raise_on_second: BaseException | None = None) -> None:
        self.status_code = 200
        self.entered = False
        self.exited = False
        self._chunks = chunks
        self._raise_on_second = raise_on_second

    async def __aenter__(self) -> "_FakeUpstreamStream":
        self.entered = True
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.exited = True
        return False

    async def aiter_bytes(self):
        for idx, chunk in enumerate(self._chunks):
            if idx == 1 and self._raise_on_second is not None:
                raise self._raise_on_second
            yield chunk


class _FakeStreamBffClient:
    def __init__(self, stream_ctx: _FakeUpstreamStream) -> None:
        self._stream_ctx = stream_ctx

    def stream(self, *args: Any, **kwargs: Any) -> _FakeUpstreamStream:
        return self._stream_ctx


class _StubRequest:
    def __init__(self, *, disconnect_after: int = 999, body: bytes = b"{}") -> None:
        self.method = "POST"
        self.headers = {"content-type": "application/json"}
        self.url = type("_URL", (), {"query": ""})()
        self._body = body
        self._disconnect_after = disconnect_after
        self._disconnect_checks = 0

    async def stream(self):
        if self._body:
            yield self._body

    async def is_disconnected(self) -> bool:
        self._disconnect_checks += 1
        return self._disconnect_checks > self._disconnect_after


# ---------------- Category 1: Happy Path — Valid Preview Constraints & BFF Config Alignment ----------------


def test_dispatch_preview_valid_constraints_and_bff_config_limit_happy_path(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/supervisor/dispatch/preview accepts valid structured constraints; BFF forwards within configured cap."""
    r_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "down_duration_min": 360,
            "wip_scenario_id": "peak_congestion",
            "extra_constraints": {
                "pm_windows": [
                    {
                        "chamber_id": "ETCH-01:CH-B",
                        "start_min": 120,
                        "end_min": 240,
                        "reason": "PM保养",
                    }
                ],
                "temp_banned_chambers": ["ETCH-02:CH-B"],
                "priority_boost_lots": ["LOT-202612-26"],
                "down_duration_min": 360,
            },
        },
    )
    assert r_prev.status_code == 200, r_prev.text
    body = r_prev.json()
    assert body["ok"] is True
    sched = body["schedule"]
    assert sched["wip_scenario_id"] == "peak_congestion"
    applied = sched["applied_constraints"]
    assert any(w.get("chamber_id") == "ETCH-01:CH-B" for w in applied.get("pm_windows") or [])
    assert "ETCH-02:CH-B" in (applied.get("temp_banned_chambers") or [])
    assert "LOT-202612-26" in (applied.get("priority_boost_lots") or [])

    # BFF consumes MAX_JSON_BODY_BYTES dynamically
    fake_bff = _RecordingBffClient()
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: fake_bff)
    monkeypatch.setenv("MAX_JSON_BODY_BYTES", "2048")
    r_bff = api_client.post(
        "/api/yms/api/yms/analyses/YMS-01/followup",
        headers={"X-Role": "approver"},
        json={"question": "a" * 512},
    )
    assert r_bff.status_code == 200
    assert len(fake_bff.calls) == 1


# ---------------- Category 2: Boundary & Empty States ----------------


def test_dispatch_preview_empty_constraints_and_bff_exact_byte_boundary(
    api_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty/null constraints succeed; BFF enforces exact cfg.max_json_body_bytes boundary; array length caps return 422."""
    for extra in (None, {}, {"pm_windows": [], "temp_banned_chambers": [], "priority_boost_lots": []}):
        r_ok = api_client.post(
            "/api/supervisor/dispatch/preview",
            json={
                "quarantined_chamber": None,
                "down_duration_min": 0,
                "extra_constraints": extra,
                "wip_scenario_id": "default",
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        assert r_ok.json()["schedule"]["quarantined_chamber"] is None

    # Oversized constraint arrays must be rejected with 422 (never OOM / slow solve)
    r_too_many_pm = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "extra_constraints": {
                "pm_windows": [
                    {"chamber_id": "ETCH-01:CH-A", "start_min": 60, "end_min": 120}
                    for _ in range(65)
                ]
            },
        },
    )
    assert r_too_many_pm.status_code == 422
    assert r_too_many_pm.json()["detail"]["code"] == "invalid_extra_constraints"

    # BFF exact byte limit driven by MAX_JSON_BODY_BYTES (2048 bytes)
    fake_bff = _RecordingBffClient()
    monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: fake_bff)
    monkeypatch.setenv("MAX_JSON_BODY_BYTES", "2048")

    ok_bytes = b"{" + b'"q":"' + (b"x" * 2040) + b'"}'
    assert len(ok_bytes) == 2048
    r_at_cap = api_client.post(
        "/api/yms/api/yms/analyses/YMS-01/followup",
        content=ok_bytes,
        headers={"Content-Type": "application/json", "X-Role": "approver"},
    )
    assert r_at_cap.status_code == 200

    over_bytes = b"{" + b'"q":"' + (b"x" * 2041) + b'"}'
    assert len(over_bytes) == 2049
    r_over_cap = api_client.post(
        "/api/yms/api/yms/analyses/YMS-01/followup",
        content=over_bytes,
        headers={"Content-Type": "application/json", "X-Role": "approver"},
    )
    assert r_over_cap.status_code == 413
    detail = r_over_cap.json()["detail"]
    assert detail["code"] == "payload_too_large"
    assert detail["max_bytes"] == 2048


# ---------------- Category 3: Negative Paths — Malformed Preview Payloads & BFF Stream Disconnect ----------------


@pytest.mark.parametrize(
    "bad_constraints",
    [
        {"pm_windows": "not-a-list"},
        {"pm_windows": [123]},
        {"pm_windows": [{"chamber_id": "ETCH-01:CH-A", "start_min": "abc"}]},
        {"pm_windows": [{"chamber_id": "ETCH-01:CH-A", "start_min": True}]},
        {"pm_windows": [{"chamber_id": 123, "start_min": 60, "end_min": 120}]},
        {"temp_banned_chambers": "ETCH-01:CH-A"},
        {"temp_banned_chambers": [123]},
        {"priority_boost_lots": "LOT-202612-26"},
        {"priority_boost_lots": [{"lot_id": "LOT-1"}]},
        {"down_duration_min": "not-int"},
        {"down_duration_min": True},
    ],
)
def test_dispatch_preview_and_mcp_rpc_reject_malformed_extra_constraints_without_500(
    api_client: TestClient,
    bad_constraints: Dict[str, Any],
) -> None:
    """Malformed extra_constraints must return 422 on /dispatch/preview and JSON-RPC -32602 on /api/mcp/rpc (never 500)."""
    r_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": "ETCH-03:CH-B",
            "down_duration_min": 360,
            "extra_constraints": bad_constraints,
        },
    )
    assert r_prev.status_code == 422, f"Expected 422 for {bad_constraints!r}, got {r_prev.status_code}: {r_prev.text}"
    detail = r_prev.json()["detail"]
    assert detail["code"] == "invalid_extra_constraints"
    assert detail["violated_rule"] == "dispatch_preview_schema"

    r_rpc = api_client.post(
        "/api/mcp/rpc",
        json={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "solve_etch_dispatch_cpsat",
                "arguments": {
                    "quarantined_chamber": "ETCH-03:CH-B",
                    "extra_constraints": bad_constraints,
                },
            },
        },
    )
    assert r_rpc.status_code == 200
    rpc_body = r_rpc.json()
    assert rpc_body["error"]["code"] == -32602


def test_bff_streaming_proxy_closes_upstream_cleanly_on_disconnect_and_cancelled_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FAB-36: BFF SSE proxy must release upstream stream cleanly on both request.is_disconnected() and asyncio.CancelledError."""

    async def _run_cases() -> None:
        cfg = get_settings()

        # Case A: Client disconnects after first chunk -> generator breaks cleanly & closes upstream context
        stream_a = _FakeUpstreamStream([b"data: chunk1\n\n", b"data: chunk2\n\n"])
        monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: _FakeStreamBffClient(stream_a))
        req_a = _StubRequest(disconnect_after=1)
        resp_a = await bff_proxy._proxy_request(
            request=req_a,  # type: ignore[arg-type]
            service="yms",
            base_url="http://127.0.0.1:8002",
            subpath="api/yms/analyses/stream",
            allowlist=bff_proxy._YMS_PROXY_ALLOWLIST,
            cfg=cfg,
            sse_format="yms",
        )
        received_a = [chunk async for chunk in resp_a.body_iterator]
        assert received_a == [b"data: chunk1\n\n"]
        assert stream_a.entered is True
        assert stream_a.exited is True

        # Case B: asyncio.CancelledError raised mid-stream -> re-raised without error SSE frame & closes upstream context
        stream_b = _FakeUpstreamStream([b"data: chunk1\n\n", b"data: chunk2\n\n"], raise_on_second=asyncio.CancelledError())
        monkeypatch.setattr(bff_proxy, "get_bff_http_client", lambda: _FakeStreamBffClient(stream_b))
        req_b = _StubRequest(disconnect_after=99)
        resp_b = await bff_proxy._proxy_request(
            request=req_b,  # type: ignore[arg-type]
            service="fdc",
            base_url="http://127.0.0.1:8001",
            subpath="api/analyses/stream",
            allowlist=bff_proxy._FDC_PROXY_ALLOWLIST,
            cfg=cfg,
            sse_format="fdc",
        )
        received_b: list[bytes] = []
        with pytest.raises(asyncio.CancelledError):
            async for chunk in resp_b.body_iterator:
                received_b.append(chunk)
        assert received_b == [b"data: chunk1\n\n"]
        assert stream_b.entered is True
        assert stream_b.exited is True

    asyncio.run(_run_cases())


# ---------------- Category 4: Frontend Contracts (FAB-35 Chinese Alert Labels + 390px/Dark-Mode Polish) ----------------


def test_stage2_and_stage3_chinese_error_banner_mobile_touch_and_dark_hover_contracts() -> None:
    """FAB-35: DispatchGanttPanel localizes all error codes/rules without leaking raw enums; Stage 2-3 preserve 390px touch & dark hover contrast."""
    gantt_src = (REPO_ROOT / "frontend" / "src" / "components" / "DispatchGanttPanel.jsx").read_text(encoding="utf-8")
    swim_src = (REPO_ROOT / "frontend" / "src" / "components" / "ArbitrationSwimlane.jsx").read_text(encoding="utf-8")
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")

    # Chinese mapping tables & helper present; raw enum interpolation removed from JSX
    for tok in (
        "CONSTRAINT_CODE_META",
        "VIOLATED_RULE_LABELS",
        "formatConstraintAlert",
        "工艺资质矩阵红线",
        "禁止绕过人工审批",
        "排程版本冲突，已同步最新方案",
        "当前工单状态禁止追改排程",
        "排程约束参数格式不合法",
        "版本锁 v",
    ):
        assert tok in gantt_src, f"DispatchGanttPanel.jsx missing FAB-35 token '{tok}'"

    assert "{constraintViolation.code ||" not in gantt_src
    assert "{constraintViolation.violated_rule}" not in gantt_src

    # Mobile 390px touch ergonomics & responsive stacking in Stage 3 & Stage 2
    for tok in ("min-h-[34px]", "min-h-[38px]", "min-h-[40px]", "flex-col sm:flex-row", "dark:hover:bg-slate-700"):
        assert tok in gantt_src, f"DispatchGanttPanel.jsx missing mobile/theme polish token '{tok}'"

    for tok in ("min-h-[34px]", "min-h-[42px]", "dark:hover:bg-slate-700", "dark:hover:bg-slate-800"):
        assert tok in swim_src, f"ArbitrationSwimlane.jsx missing mobile/theme polish token '{tok}'"

    # App.jsx preserves structured backend error codes on preview failure & avoids mislabeling non-qualification 422s
    assert 'detail?.code || "preview_failed"' in app_src
    assert 'errCode === "constraint_violation" ? "qualification_hard_matrix" : ""' in app_src


# ---------------- Category 5: Write -> Read-Back Closure — Constraint Edit + Read-Only Preview Isolation ----------------


def test_constraint_edit_then_dispatch_preview_write_readback_isolation(api_client: TestClient) -> None:
    """Write -> Read-Back: Persisted constraint edit (v2) feeds valid preview (200) & invalid preview (422) without mutating stored incident."""
    r_stream = api_client.post("/api/supervisor/incidents/stream", json={"scenario_id": "SCEN-05"})
    assert r_stream.status_code == 200
    _, rec = parse_sse_stream(r_stream.text)
    inc_id = rec["incident_id"]

    r_con = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/constraints",
        headers={"X-Role": "approver"},
        json={"instruction": "ETCH-01:CH-B 2小时后进PM保养120分钟", "expected_version": 1},
    )
    assert r_con.status_code == 200, r_con.text
    assert r_con.json()["version"] == 2

    # Read back persisted incident & feed its applied_constraints into read-only preview
    stored = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert stored["version"] == 2
    applied = stored["schedule"]["applied_constraints"]

    r_prev_ok = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": stored["quarantined_chamber"],
            "down_duration_min": stored["schedule"]["down_duration_min"],
            "extra_constraints": applied,
            "wip_scenario_id": "dual_chamber_down",
        },
    )
    assert r_prev_ok.status_code == 200, r_prev_ok.text
    assert r_prev_ok.json()["schedule"]["wip_scenario_id"] == "dual_chamber_down"

    # Malformed preview returns 422 and never mutates stored incident state
    r_prev_bad = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": stored["quarantined_chamber"],
            "extra_constraints": {"pm_windows": "corrupt"},
        },
    )
    assert r_prev_bad.status_code == 422
    after = api_client.get(f"/api/supervisor/incidents/{inc_id}").json()
    assert after["version"] == 2
    assert after["schedule"]["wip_scenario_id"] == stored["schedule"]["wip_scenario_id"]
