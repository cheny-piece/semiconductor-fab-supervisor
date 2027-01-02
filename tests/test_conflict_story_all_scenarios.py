"""Full 24-scenario cross-layer regression test verifying buildConflictStory() across the entire benchmark suite."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.a2a.client import SnapshotReplayTransport
from app.config import BASE_DIR
from app.db.sqlite_store import SQLiteSupervisorStore
from app.supervisor.graph import stream_supervisor_incident

NODE_EXE = shutil.which("node") or (r"E:\Nodejs\node.EXE" if Path(r"E:\Nodejs\node.EXE").is_file() else None)
STORY_MODULE_URI = (BASE_DIR / "frontend" / "src" / "utils" / "conflictStory.js").resolve().as_uri()

FORBIDDEN_PATTERNS = (
    re.compile(r"z_threshold_override", re.IGNORECASE),
    re.compile(r"CONFLICT_[ABC]_[A-Z]+"),
    re.compile(r"is_anomaly", re.IGNORECASE),
    re.compile(r"escalated_human_council", re.IGNORECASE),
    re.compile(r"fdc_unreachable", re.IGNORECASE),
    re.compile(r"yms_unreachable", re.IGNORECASE),
    re.compile(r"\bundefined\b"),
    re.compile(r"\bNaN\b"),
    re.compile(r"\[object Object\]"),
)


def _run_scenario(scenario_id: str, store: SQLiteSupervisorStore) -> dict:
    transport = SnapshotReplayTransport()

    async def _collect():
        card_events = []
        conflict_event = None
        decision = None
        async for ev in stream_supervisor_incident(
            scenario_id=scenario_id,
            transport=transport,
            store=store,
            llm_callable=None,
        ):
            ev_type = ev.get("event")
            if ev_type in {"agent_report", "conflict_detected"}:
                card_events.append(ev)
            if ev_type == "conflict_detected" and conflict_event is None:
                conflict_event = ev
            if ev_type == "arbitration_done":
                decision = ev.get("decision") or ev
        return {
            "scenario_id": scenario_id,
            "cardEvents": card_events,
            "conflictEvent": conflict_event,
            "decision": decision,
        }

    return asyncio.run(_collect())


@pytest.mark.skipif(NODE_EXE is None, reason="Node.js runtime not available")
def test_conflict_story_covers_all_24_benchmark_scenarios_cleanly(tmp_path: Path):
    """Run all 24 recorded scenarios through the real backend and assert buildConflictStory() on every single one."""
    iso_store = SQLiteSupervisorStore(tmp_path / "conflict_story_24.db")
    transport = SnapshotReplayTransport()
    scenarios = transport.list_scenarios()
    assert len(scenarios) >= 24, f"Expected at least 24 scenarios, got {len(scenarios)}"

    payloads = [_run_scenario(s["scenario_id"], iso_store) for s in scenarios]

    node_script = f"""
import {{ buildConflictStory }} from {json.dumps(STORY_MODULE_URI)};
const chunks = [];
for await (const c of process.stdin) chunks.push(c);
const inputs = JSON.parse(Buffer.concat(chunks).toString("utf8"));
const outputs = inputs.map((item) => ({{
  scenario_id: item.scenario_id,
  story: buildConflictStory({{
    conflictEvent: item.conflictEvent,
    decision: item.decision,
    cardEvents: item.cardEvents,
  }}),
}}));
process.stdout.write(JSON.stringify(outputs));
"""
    proc = subprocess.run(
        [NODE_EXE, "--input-type=module", "-e", node_script],
        input=json.dumps(payloads, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    results = {row["scenario_id"]: row["story"] for row in json.loads(proc.stdout)}
    assert len(results) == len(scenarios)

    shown_count = 0
    hidden_count = 0
    seen_conflict_types: set[str] = set()

    for item in payloads:
        sid = item["scenario_id"]
        conflict = item["conflictEvent"]
        decision = item["decision"] or {}
        story = results[sid]

        has_conflict = conflict is not None
        is_degraded_or_escalated = (
            decision.get("status") == "escalated_human_council"
            or bool(decision.get("yms_degraded"))
            or bool(decision.get("fdc_degraded"))
            or bool(decision.get("partial_fdc_degraded"))
            or (decision.get("status") == "resolved" and decision.get("allow_auto_quarantine") is False)
        )
        should_show = decision.get("status") != "fast_pass_normal" and (has_conflict or is_degraded_or_escalated)

        if not should_show:
            assert story is None, f"{sid} has no conflict/degradation and must not render story card"
            if decision.get("status") == "fast_pass_normal":
                summary_txt = str(decision.get("executive_summary") or "")
                assert "无活跃物理告警" not in summary_txt, (
                    f"{sid} fast_pass_normal skipped FDC and must not claim no active physical alarms: {summary_txt}"
                )
            hidden_count += 1
            continue

        shown_count += 1
        if conflict and conflict.get("conflict_type"):
            seen_conflict_types.add(str(conflict["conflict_type"]))

        assert story is not None, f"{sid} expected non-null conflict story"
        assert len(story["steps"]) == 3, f"{sid} must have 3 causal steps"
        plain = story["plainText"]

        for pat in FORBIDDEN_PATTERNS:
            assert not pat.search(plain), f"{sid} leaked forbidden token {pat.pattern} in:\n{plain}"

        # Primary root chamber/tool must appear in resolved narrative; non-etch roots must not claim etch FDC match
        primary = decision.get("primary_root")
        if decision.get("status") == "resolved" and isinstance(primary, dict):
            tool = str(primary.get("tool_id") or "").strip()
            ch = str(primary.get("chamber_id") or "").strip()
            step = str(primary.get("step_id") or "").strip()
            key = f"{tool}:{ch}" if tool and ch else tool
            if key:
                assert key in plain, f"{sid} resolved primary root {key} missing from story:\n{plain}"
            if not (step.upper().startswith("ETCH") or tool.upper().startswith("ETCH")):
                summary_txt = str(decision.get("executive_summary") or "")
                assert "与 FDC 物理因果证据高度一致" not in summary_txt, (
                    f"{sid} non-etch root {step}/{tool} must not claim etch FDC match: {summary_txt}"
                )

    # Verify broad coverage across all 3 conflict classes + hidden clean/normal scenarios
    assert shown_count >= 10, f"Expected broad conflict/edge coverage, only saw {shown_count} shown"
    assert hidden_count >= 3, f"Expected fast-pass/clean scenarios to stay hidden, saw {hidden_count}"
    assert {
        "CONFLICT_A_CONFOUNDER",
        "CONFLICT_B_SUBTHRESHOLD",
        "CONFLICT_C_COMPOSITE",
    } <= seen_conflict_types
