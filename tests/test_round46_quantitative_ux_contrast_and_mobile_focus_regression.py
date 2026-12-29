"""Persistent 5-category regression tests for Round 46 (Quantitative Deep UX Upgrade: 77 -> >=96).

Covers:
1. Happy Path: Gantt priority bar contrast upgraded to WCAG AA (>=4.5:1) dark/light backgrounds
   (bg-cyan-700/blue-700/purple-700 with white text), eliminating 2.43:1 low-contrast cyan bars.
2. Boundary & Responsive Hygiene: Mobile (<1024px) auto-collapses the scenario drawer via
   initial innerWidth check and matchMedia listener so Stage 2 verdict / Stage 3 HITL sign-off
   stays above the fold; Stage 3 heading wraps cleanly on mobile (leading-snug sm:truncate).
3. Negative & Regression Guard: Prevents reintroducing low-contrast dark:bg-cyan-500 on white
   text Gantt bars or single-line unwrapping mobile Stage 3 headings.
4. Frontend-Backend Contract: IncidentSidebar collapsed/expanded controls and DispatchGanttPanel
   source-chamber filter chips enforce >=32px mobile touch targets (min-h-[32px]/min-h-[34px]).
5. Write -> Read-Back Closure: End-to-end HTTP SCEN-19 consultation -> WIP stress preview ->
   approval -> persisted read-back remains 100% green alongside the UX changes.
"""

from __future__ import annotations

from pathlib import Path
import re

from fastapi.testclient import TestClient

from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _read_frontend(rel: str) -> str:
    return (REPO_ROOT / "frontend" / "src" / rel).read_text(encoding="utf-8")


# ---------------- Category 1: Happy Path — WCAG AA Gantt Bar Contrast ----------------


def test_round46_happy_path_gantt_priority_bar_wcag_aa_contrast() -> None:
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    m = re.search(r"function priorityBarClass\(priority\)\s*\{(.*?)\n\}", gantt, re.DOTALL)
    assert m is not None, "priorityBarClass not found in DispatchGanttPanel.jsx"
    body = m.group(1)

    assert "bg-cyan-700" in body and "dark:bg-cyan-700" in body
    assert "bg-blue-700" in body and "dark:bg-blue-600" in body
    assert "bg-purple-700" in body and "dark:bg-purple-600" in body


# ---------------- Category 2: Boundary — Mobile Auto-Collapse & Heading Wrap ----------------


def test_round46_boundary_mobile_auto_collapse_and_stage3_heading_wrap() -> None:
    app_jsx = _read_frontend("App.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    assert "window.innerWidth < 1024" in app_jsx
    assert 'window.matchMedia("(max-width: 1023px)")' in app_jsx
    assert "setSidebarCollapsed(Boolean(e.matches))" in app_jsx

    assert 'title="止损方案与签批落地（A. 过去账止血 + B. 未来账改派）"' in gantt
    assert "leading-snug sm:truncate" in gantt
    assert "max-h-24 sm:max-h-44" in gantt


# ---------------- Category 3: Negative — No Low-Contrast Cyan-500 White Text Regression ----------------


def test_round46_negative_no_low_contrast_cyan500_gantt_bar_regression() -> None:
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")
    m = re.search(r"function priorityBarClass\(priority\)\s*\{(.*?)\n\}", gantt, re.DOTALL)
    assert m is not None
    body = m.group(1)

    assert "dark:bg-cyan-500" not in body, "dark:bg-cyan-500 with text-white violates 3.0:1 contrast (2.43:1)"
    assert "bg-cyan-600 hover:bg-cyan-500 dark:bg-cyan-500" not in body


# ---------------- Category 4: Frontend-Backend Contract — Mobile >=32px Touch Targets ----------------


def test_round46_frontend_contract_mobile_touch_targets_32px_plus() -> None:
    sidebar = _read_frontend("components/IncidentSidebar.jsx")
    gantt = _read_frontend("components/DispatchGanttPanel.jsx")

    assert "min-h-[34px] lg:min-h-0" in sidebar
    assert "min-h-[34px] min-w-[34px] lg:min-h-0" in sidebar
    assert sidebar.count("min-h-[32px]") >= 4
    assert sidebar.count("min-h-[34px] sm:min-h-0") >= 2
    assert gantt.count("min-h-[32px] sm:min-h-0") >= 3


# ---------------- Category 5: Write -> Read-Back Closure — Stage 2 -> Stage 3 Preview -> Approve ----------------


def test_round46_write_readback_closure_scen19_preview_and_approve(api_client: TestClient) -> None:
    r_stream = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-19", "transport_mode": "snapshot", "wip_scenario_id": "default"},
    )
    assert r_stream.status_code == 200
    _, done_rec = parse_sse_stream(r_stream.text)
    inc_id = done_rec["incident_id"]
    q_ch = done_rec["quarantined_chamber"]
    assert inc_id and q_ch

    r_prev = api_client.post(
        "/api/supervisor/dispatch/preview",
        json={
            "quarantined_chamber": q_ch,
            "down_duration_min": 360,
            "wip_scenario_id": "dual_chamber_down",
        },
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["ok"] is True

    r_app = api_client.post(
        f"/api/supervisor/incidents/{inc_id}/approve",
        json={"decision": "approved", "expected_version": 1, "reviewer_note": "Round 46 UX verified"},
    )
    assert r_app.status_code == 200
    assert r_app.json()["hitl_status"] == "approved"

    r_get = api_client.get(f"/api/supervisor/incidents/{inc_id}")
    assert r_get.status_code == 200
    assert r_get.json()["hitl_status"] == "approved"
