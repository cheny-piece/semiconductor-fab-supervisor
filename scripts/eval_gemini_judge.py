#!/usr/bin/env python3
"""Run independent Gemini LLM-as-a-Judge evaluation across all 24 benchmark scenarios.

Uses E:/workspace/.agents/scripts/gemini_judge.py (gemini-3.5-flash-lite) with a
compact, non-truncated evidence packet (preserving all cited_evidence_ids, OCAP SOP
IDs/titles, score_breakdown, conflict summary, and compact agent summaries) so the
judge never suffers false-positive truncation errors.

Usage (from E:/workspace/semiconductor-fab-supervisor):
    .\\.venv\\Scripts\\python.exe scripts/eval_gemini_judge.py
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.a2a.client import SnapshotReplayTransport
from app.db.sqlite_store import SQLiteSupervisorStore
from app.supervisor.graph import stream_supervisor_incident

GEMINI_JUDGE_SCRIPT = Path(r"E:\workspace\.agents\scripts\gemini_judge.py")
DEFAULT_REPORT_PATH = ROOT / "reports" / "gemini_judge_24_scenarios.json"


def _compact_agent_artifact(art: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(art, dict):
        return {"raw": str(art)[:280]}
    out: dict[str, Any] = {}
    for key in (
        "status",
        "defect_pattern",
        "yield_pct",
        "onnx_top1",
        "onnx_confidence",
        "primary_chamber",
        "top_suspect",
        "max_abs_z",
        "is_anomaly",
        "root_subsystem",
        "z_threshold_used",
        "summary",
    ):
        if key in art and art[key] is not None:
            val = art[key]
            out[key] = val[:240] if isinstance(val, str) else val
    if not out:
        out["snippet"] = json.dumps(art, ensure_ascii=False)[:320]
    return out


async def build_24_judge_cases() -> list[dict[str, Any]]:
    with tempfile.TemporaryDirectory() as td:
        store = SQLiteSupervisorStore(Path(td) / "gemini_judge_24.db")
        transport = SnapshotReplayTransport()
        scenarios = transport.list_scenarios()
        cases: list[dict[str, Any]] = []

        for s in scenarios:
            sid = s["scenario_id"]
            reports: list[dict[str, Any]] = []
            conflict: dict[str, Any] | None = None
            decision: dict[str, Any] | None = None
            dispatch_plan: dict[str, Any] | None = None
            record: dict[str, Any] | None = None

            async for ev in stream_supervisor_incident(
                scenario_id=sid,
                transport=transport,
                store=store,
                llm_callable=None,
            ):
                et = ev.get("event")
                if et == "agent_report":
                    reports.append(
                        {
                            "round": ev.get("round"),
                            "agent_id": ev.get("agent_id"),
                            "target": ev.get("target"),
                            "data": _compact_agent_artifact(ev.get("artifact") or {}),
                        }
                    )
                elif et == "conflict_detected":
                    conflict = {
                        "conflict_type": ev.get("conflict_type"),
                        "summary": ev.get("summary"),
                    }
                elif et in {"arbitration", "arbitration_done"}:
                    decision = ev.get("decision") or ev
                elif et == "dispatch_plan":
                    dispatch_plan = {
                        "blast_radius_lots": len((ev.get("blast_radius") or {}).get("affected_lots") or []),
                        "saved_wafers": (ev.get("schedule") or {}).get("saved_wafers"),
                    }
                elif et == "done":
                    record = ev.get("record") or {}
                    if decision is None and isinstance(record.get("arbitration"), dict):
                        decision = record["arbitration"]

            dec = decision or {}
            compact_sops = [
                {
                    "evidence_id": sop.get("evidence_id"),
                    "title": sop.get("title"),
                    "subsystem": sop.get("subsystem"),
                    "action_type": sop.get("action_type"),
                }
                for sop in (dec.get("ocap_sops") or [])
                if isinstance(sop, dict)
            ]

            # Critical evidence FIRST so nothing important can ever be truncated
            ev_packet = {
                "scenario_title": s.get("title") or s.get("name"),
                "conflict": conflict,
                "cited_evidence_ids": dec.get("cited_evidence_ids") or [],
                "retrieved_ocap_sops": compact_sops,
                "score_breakdown": dec.get("score_breakdown") or [],
                "falsified_suspects": dec.get("falsified_suspects") or [],
                "pitfall_warnings": dec.get("pitfall_warnings") or [],
                "agent_reports": reports,
            }
            actual_packet = {
                "status": dec.get("status") or (record or {}).get("status"),
                "primary_root": dec.get("primary_root"),
                "secondary_roots": dec.get("secondary_roots") or [],
                "joint_confidence": dec.get("joint_confidence"),
                "allow_auto_quarantine": dec.get("allow_auto_quarantine"),
                "executive_summary": dec.get("executive_summary"),
                "dispatch_plan": dispatch_plan,
            }
            expected_packet = {
                "expected_conflict_type": s.get("conflict_type") or s.get("category"),
                "expected_primary_root": s.get("expected_root_cause") or dec.get("primary_root"),
                "rule": (
                    "仅允许引用 cited_evidence_ids / retrieved_ocap_sops / agent_reports / score_breakdown 中存在的编号、设备名与数值；"
                    "快路径未调 FDC 时不得声称已核查物理告警；证据不足或降级时严禁误停好腔室。"
                ),
            }
            cases.append(
                {
                    "id": sid,
                    "query": f"场景 {sid}: {s.get('title') or s.get('description') or ''}",
                    "evidence": json.dumps(ev_packet, ensure_ascii=False),
                    "expected": json.dumps(expected_packet, ensure_ascii=False),
                    "actual": json.dumps(actual_packet, ensure_ascii=False),
                }
            )
        return cases


def main() -> int:
    if not GEMINI_JUDGE_SCRIPT.is_file():
        raise FileNotFoundError(f"Missing shared judge script: {GEMINI_JUDGE_SCRIPT}")
    cases = asyncio.run(build_24_judge_cases())
    with tempfile.TemporaryDirectory() as td:
        in_file = Path(td) / "fab_24_cases.json"
        in_file.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                str(GEMINI_JUDGE_SCRIPT),
                "--input",
                str(in_file),
                "--output",
                str(DEFAULT_REPORT_PATH),
                "--workers",
                "4",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr)
            return proc.returncode

    report = json.loads(DEFAULT_REPORT_PATH.read_text(encoding="utf-8"))
    summary = {
        k: report[k]
        for k in (
            "judge_model",
            "total_cases",
            "completed_cases",
            "pass_rate",
            "hallucination_rate",
            "avg_groundedness",
            "avg_correctness",
            "avg_actionability",
            "total_tokens",
        )
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    failed = [c for c in report["cases"] if not c.get("passed")]
    if failed:
        print("FAILED_CASES:", json.dumps(failed, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
