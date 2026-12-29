"""Persistent 5-category regression tests for Round 31 (FAB-43).

Covers:
1. Happy Path: verifier.py sanitizes historical reviewer_note containing stale YMS/FDC/OCAP/MCP
   evidence IDs (including across the 36-char truncation boundary) in both deterministic summaries
   and LLM compact prompt JSON while keeping PITFALL-* IDs and current grounded citations valid.
2. Boundary & Hygiene: empty/None reviewer_note, internal enum tokens embedded in reviewer_note,
   defensive fallback cleanup, and README.md / docs/eval_benchmark.md synced to >=247 baseline
   with zero stale counts.
3. Negative & Misuse: LLM echoing stale unregistered evidence IDs or hallucinated inline citations
   is rejected by validate_arbitration_output() and safely falls back to a 100%-valid deterministic
   summary with zero unregistered inline citations.
4. Frontend-Backend & Docs Contract: App.jsx, YmsWorkbenchView.jsx, and FdcWorkbenchView.jsx
   enforce SSE unexpected-EOF error reporting (with decoder flush) and YMS/FDC stale-slice guards
   for followup/review/promote actions; docs include Round 29-31 symbols.
5. Write -> Read-Back Closure: End-to-end API flow rejecting SCEN-10 with stale evidence IDs in
   reviewer_note, then re-running SCEN-10 to trigger pitfall injection and reading back the
   persisted incident to verify PITFALL-* presence and zero unregistered inline citation leaks.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient

from app.arbitration.verifier import (
    _INLINE_CITATION_RE,
    _build_compact_llm_prompt_json,
    build_deterministic_executive_summary,
    sanitize_pitfall_note,
    strip_unregistered_inline_citations,
    validate_arbitration_output,
    verify_and_finalize_arbitration,
)
from tests.conftest import parse_sse_stream

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sample_decision_and_registry() -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    registry: Dict[str, Dict[str, Any]] = {
        "YMS:LOT-202612-10-COMM": {"evidence_id": "YMS:LOT-202612-10-COMM", "source": "yms-agent", "summary": "comm"},
        "FDC:E03-CHB-RF-01": {"evidence_id": "FDC:E03-CHB-RF-01", "source": "fdc-agent", "summary": "rf"},
        "OCAP:SOP-ETCH-01": {"evidence_id": "OCAP:SOP-ETCH-01", "source": "ocap-rag", "summary": "sop"},
    }
    decision: Dict[str, Any] = {
        "status": "resolved",
        "joint_confidence": 0.94,
        "primary_root": {
            "step_id": "ETCH_MAIN",
            "tool_id": "ETCH-03",
            "chamber_id": "CH-B",
            "joint_confidence": 0.94,
            "evidence_ids": ["YMS:LOT-202612-10-COMM", "FDC:E03-CHB-RF-01"],
        },
        "secondary_roots": [],
        "falsified_suspects": [],
        "score_breakdown": [
            {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "falsified": False,
            }
        ],
        "ocap_sops": [{"evidence_id": "OCAP:SOP-ETCH-01", "title": "刻蚀腔室射频异常围堵规程"}],
    }
    return decision, registry


# ---------------- Category 1: Happy Path — Historical reviewer_note Citation Sanitization ----------------


def test_round31_happy_path_verifier_sanitizes_pitfall_note_citations_and_prompt() -> None:
    """Historical reviewer_note with stale evidence IDs must not leave unregistered citations in summary or LLM prompt."""
    decision, registry = _sample_decision_and_registry()
    pitfalls = [
        {
            "pitfall_id": "PITFALL-OLD-01",
            "reviewer_note": "上次误信 YMS:LOT-OLD-99 与 FDC:STALE-88 导致误判，请核对 OCAP:LEGACY-05 及 MCP:HOLD-OLD",
        }
    ]
    cited = ["YMS:LOT-202612-10-COMM", "FDC:E03-CHB-RF-01", "OCAP:SOP-ETCH-01"]
    summary = build_deterministic_executive_summary(
        lot_id="LOT-202612-10",
        defect_pattern="Edge-Ring",
        conflict_type="CONFLICT_A_CONFOUNDER",
        decision=decision,
        cited_ids=cited,
        pitfall_warnings=pitfalls,
        allowed_evidence_ids=set(registry.keys()),
    )

    assert "PITFALL-OLD-01" in summary
    assert "历史证据" in summary
    for stale in ("YMS:LOT-OLD-99", "FDC:STALE-88", "OCAP:LEGACY-05", "MCP:HOLD-OLD"):
        assert stale not in summary

    decision["cited_evidence_ids"] = cited
    decision["executive_summary"] = summary
    ok, errors = validate_arbitration_output(
        decision,
        evidence_registry=registry,
        valid_entities={("ETCH_MAIN", "ETCH-03", "CH-B")},
        falsified_entities=set(),
    )
    assert ok is True, f"Expected deterministic summary to pass validation, got errors: {errors}"

    # Compact LLM prompt must also neutralize historical reviewer_note evidence IDs
    prompt_raw = _build_compact_llm_prompt_json(
        lot_id="LOT-202612-10",
        defect_pattern="Edge-Ring",
        conflict_type="CONFLICT_A_CONFOUNDER",
        decision=decision,
        allowed_ids=list(registry.keys()),
        pitfall_warnings=pitfalls,
    )
    prompt_obj = json.loads(prompt_raw)
    prompt_note = prompt_obj["pitfall_warnings"][0]["note"]
    assert not _INLINE_CITATION_RE.findall(prompt_note), f"Prompt leaked stale inline IDs: {prompt_note}"
    assert "历史证据" in prompt_note


# ---------------- Category 2: Boundary & Hygiene — Truncation Edge, Enums & 247+ Docs Baseline ----------------


def test_round31_boundary_truncation_enum_cleanup_and_docs_baseline_sync() -> None:
    """Truncation across citation boundaries, empty notes, enum cleanup, and >=247 docs alignment."""
    # Empty / None note degrades cleanly
    assert sanitize_pitfall_note(None) == ""
    assert sanitize_pitfall_note("   ") == ""

    # Citation sitting right across the 36-char truncation boundary must never produce a partial token like "YMS:LOT-20"
    boundary_note = "请注意核查历史复盘中的路由混杂假阳性 CONFLICT_A_CONFOUNDER 与 YMS:LOT-202612-10-COMM 原始记录"
    cleaned_36 = sanitize_pitfall_note(boundary_note, max_len=36)
    assert len(cleaned_36) <= 36
    assert "CONFLICT_A_CONFOUNDER" not in cleaned_36
    assert not _INLINE_CITATION_RE.findall(cleaned_36)

    # strip_unregistered_inline_citations keeps allowed IDs and neutralizes only unregistered ones
    mixed = "保留 YMS:LOT-202612-10-COMM 与 FDC:E03-CHB-RF-01，剔除 FDC:GHOST-404 与 MCP:FAKE-9"
    stripped = strip_unregistered_inline_citations(mixed, {"YMS:LOT-202612-10-COMM", "FDC:E03-CHB-RF-01"})
    assert "YMS:LOT-202612-10-COMM" in stripped
    assert "FDC:E03-CHB-RF-01" in stripped
    assert "FDC:GHOST-404" not in stripped
    assert "MCP:FAKE-9" not in stripped

    # Docs baseline synchronization (README.md == docs/eval_benchmark.md >= 247, no stale 228)
    readme_doc = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    eval_doc = (REPO_ROOT / "docs" / "eval_benchmark.md").read_text(encoding="utf-8")
    prov_doc = (REPO_ROOT / "docs" / "data_provenance.md").read_text(encoding="utf-8")

    m_rm = re.search(r"(\d+)\s*项", readme_doc)
    m_ev = re.search(r"`(\d+)\s+passed`", eval_doc)
    assert m_rm is not None and m_ev is not None
    rm_cnt = int(m_rm.group(1))
    ev_cnt = int(m_ev.group(1))
    assert rm_cnt >= 247, f"README.md baseline {rm_cnt} lags behind 247"
    assert ev_cnt >= 247, f"docs/eval_benchmark.md baseline {ev_cnt} lags behind 247"
    assert rm_cnt == ev_cnt, f"README ({rm_cnt}) != eval_benchmark ({ev_cnt})"
    assert "228 项" not in readme_doc
    assert "228 passed" not in eval_doc

    for token in (
        "SUPERVISOR_APPROVER_KEY",
        "open_demo",
        "approver_key_required",
        "_BoundedJsonBodyMiddleware",
        "hitl_write_guard()",
        "_has_normal_wat_hint()",
        "sanitize_pitfall_note()",
        "SSE 异常 EOF",
        "切片过期态守卫",
    ):
        assert token in readme_doc, f"README.md missing Round 29-31 token '{token}'"
        assert token in eval_doc, f"docs/eval_benchmark.md missing Round 29-31 token '{token}'"

    assert "pitfall_cases" in prov_doc
    assert "asyncio.Lock" in prov_doc


# ---------------- Category 3: Negative & Misuse — Hallucinated LLM Citations Safely Fall Back ----------------


def test_round31_negative_llm_hallucinated_stale_citation_falls_back_cleanly() -> None:
    """If LLM outputs unregistered citations (even after reflection), fallback summary has 0 unregistered citations."""
    decision, registry = _sample_decision_and_registry()
    pitfalls = [
        {
            "pitfall_id": "PITFALL-NEG-01",
            "reviewer_note": "严防旧单 FDC:OLD-HALLUC-77 与 YMS:OLD-HALLUC-88 干扰",
        }
    ]

    async def _bad_llm(_messages: List[Dict[str, str]]) -> Tuple[str, Dict[str, int]]:
        payload = {
            "executive_summary": "依据 FDC:OLD-HALLUC-77 停腔 ETCH-03/CH-B [避坑警示:PITFALL-NEG-01]",
            "cited_evidence_ids": ["FDC:OLD-HALLUC-77", "YMS:LOT-202612-10-COMM"],
        }
        return json.dumps(payload, ensure_ascii=False), {"prompt_tokens": 20, "completion_tokens": 15}

    final_dec, usage = asyncio.run(
        verify_and_finalize_arbitration(
            lot_id="LOT-202612-10",
            defect_pattern="Edge-Ring",
            conflict_type="CONFLICT_A_CONFOUNDER",
            scored_decision=decision,
            ocap_sops=decision["ocap_sops"],
            evidence_registry=registry,
            pitfall_warnings=pitfalls,
            llm_callable=_bad_llm,
        )
    )
    assert usage["fallback_used"] is True
    assert usage["reflections"] == 1
    assert "PITFALL-NEG-01" in final_dec["executive_summary"]
    assert "FDC:OLD-HALLUC-77" not in final_dec["executive_summary"]
    assert "YMS:OLD-HALLUC-88" not in final_dec["executive_summary"]

    ok, errors = validate_arbitration_output(
        final_dec,
        evidence_registry=registry,
        valid_entities={("ETCH_MAIN", "ETCH-03", "CH-B")},
        falsified_entities=set(),
    )
    assert ok is True, f"Fallback summary failed validation: {errors}"


# ---------------- Category 4: Frontend-Backend Contract — SSE EOF & YMS/FDC Stale-Slice Guards ----------------


def test_round31_frontend_sse_eof_and_yms_fdc_stale_slice_guard_contracts() -> None:
    """Verify App, YmsWorkbenchView, and FdcWorkbenchView enforce SSE EOF reporting & stale-slice action guards."""
    app_src = (REPO_ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    yms_src = (REPO_ROOT / "frontend" / "src" / "components" / "YmsWorkbenchView.jsx").read_text(encoding="utf-8")
    fdc_src = (REPO_ROOT / "frontend" / "src" / "components" / "FdcWorkbenchView.jsx").read_text(encoding="utf-8")

    # App.jsx SSE unexpected EOF guard & decoder flush
    for token in (
        "let receivedDone = false;",
        "let receivedError = false;",
        "sseBuffer += decoder.decode();",
        "!receivedDone && !receivedError",
        "多 Agent 会诊事件流意外中断",
    ):
        assert token in app_src, f"App.jsx missing SSE EOF guard token '{token}'"

    # YmsWorkbenchView.jsx SSE EOF guard + followup/review stale-slice guards
    for token in (
        "let receivedDone = false;",
        "let receivedError = false;",
        "buffer += decoder.decode();",
        "YMS 归因事件流意外中断",
        "followupAbortRef",
        "followupSeqRef",
        "reviewAbortRef",
        "reviewSeqRef",
        "activeAnalysisIdRef",
        "invalidateYmsActions",
    ):
        assert token in yms_src, f"YmsWorkbenchView.jsx missing guard token '{token}'"

    # FdcWorkbenchView.jsx SSE EOF guard (analysis + upload) + followup/review/promote stale-slice guards
    for token in (
        "parseFdcSseBuffer",
        "FDC 排障事件流意外中断",
        "CSV 上传排障事件流意外中断",
        "buf += decoder.decode();",
        "followupAbortRef",
        "followupSeqRef",
        "reviewAbortRef",
        "reviewSeqRef",
        "promoteAbortRef",
        "promoteSeqRef",
        "activeAnalysisIdRef",
        "invalidateFdcActions",
    ):
        assert token in fdc_src, f"FdcWorkbenchView.jsx missing guard token '{token}'"


# ---------------- Category 5: Write -> Read-Back Closure — Live Pitfall Rejection with Stale IDs ----------------


def test_round31_write_reject_with_stale_evidence_ids_then_rerun_readback_clean(api_client: TestClient) -> None:
    """Write -> Read-Back: rejecting with stale evidence IDs in reviewer_note must not corrupt next consultation."""
    # 1) Initial consultation for SCEN-10
    r1 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r1.status_code == 200
    _, rec1 = parse_sse_stream(r1.text)
    inc1_id = rec1["incident_id"]

    # 2) Reject with reviewer_note deliberately embedding stale evidence IDs & internal enum
    r_rej = api_client.post(
        f"/api/supervisor/incidents/{inc1_id}/approve",
        headers={"X-Role": "approver"},
        json={
            "decision": "rejected",
            "expected_version": 1,
            "reject_category": "wrong_arbitration",
            "reviewer_note": "误信 YMS:OLD-999 与 FDC:STALE-88（CONFLICT_A_CONFOUNDER）请复核 OCAP:LEGACY-77",
        },
    )
    assert r_rej.status_code == 200, r_rej.text
    pitfall_id = r_rej.json().get("pitfall_id")
    assert pitfall_id and str(pitfall_id).startswith("PITFALL-")

    # 3) Re-run SCEN-10 so pitfall flywheel injects the historical warning into the new consultation
    r2 = api_client.post(
        "/api/supervisor/incidents/stream",
        json={"scenario_id": "SCEN-10", "transport_mode": "snapshot"},
    )
    assert r2.status_code == 200
    _, rec2 = parse_sse_stream(r2.text)
    inc2_id = rec2["incident_id"]
    assert inc2_id != inc1_id

    # 4) Read back persisted incident and verify clean summary & valid citations
    r_get = api_client.get(f"/api/supervisor/incidents/{inc2_id}")
    assert r_get.status_code == 200
    persisted = r_get.json()
    arb = persisted.get("arbitration") or {}
    summary = str(arb.get("executive_summary") or "")
    cited = set(arb.get("cited_evidence_ids") or [])

    assert pitfall_id in summary, f"Expected pitfall warning {pitfall_id} in summary: {summary}"
    for leaked in ("YMS:OLD-999", "FDC:STALE-88", "OCAP:LEGACY-77", "CONFLICT_A_CONFOUNDER"):
        assert leaked not in summary, f"Leaked stale token {leaked} into persisted summary: {summary}"

    # Every inline citation appearing in executive_summary must be registered in cited_evidence_ids
    inline_ids = _INLINE_CITATION_RE.findall(summary)
    assert inline_ids, "Expected grounded inline citations in summary"
    for iid in inline_ids:
        assert iid in cited, f"Inline citation {iid} not in registered cited_evidence_ids={cited}"
