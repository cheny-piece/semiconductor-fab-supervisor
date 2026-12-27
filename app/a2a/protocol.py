from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional

from pydantic import BaseModel, Field


class AgentCard(BaseModel):
    agent_id: str
    name: str
    protocol_version: str = "a2a-fab-lite-1.0"
    stage: str
    capabilities: List[str] = Field(default_factory=list)
    endpoints: Dict[str, str] = Field(default_factory=dict)
    sla_timeout_ms: int = 15000


class A2ATaskRequest(BaseModel):
    task_id: str
    session_id: str
    round: int = 1
    goal: str
    parameters: Dict[str, Any] = Field(default_factory=dict)


class A2AStreamEvent(BaseModel):
    event: str
    task_id: str
    session_id: str
    agent_id: str
    round: int = 1
    step: Optional[str] = None
    message: Optional[str] = None
    artifact: Optional[Dict[str, Any]] = None


def build_supervisor_agent_card() -> Dict[str, Any]:
    return {
        "agent_id": "fab-supervisor",
        "name": "Semiconductor Fab Multi-Agent Supervisor & Containment Orchestrator",
        "protocol_version": "a2a-fab-lite-1.0",
        "stage": "supervisor_arbitration_and_dispatch",
        "capabilities": [
            "multi_agent_conflict_detection",
            "bounded_reverify_1round",
            "physics_weighted_arbitration",
            "ortools_cpsat_dispatch",
            "hitl_optimistic_lock",
        ],
        "endpoints": {
            "agent_card": "/.well-known/agent.json",
            "incidents_stream": "/api/supervisor/incidents/stream",
            "mcp_rpc": "/api/mcp/rpc",
            "health": "/health",
        },
        "sla_timeout_ms": 20000,
    }


def format_sse_data(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def parse_sse_events(lines_or_text: Iterable[str] | str) -> List[Dict[str, Any]]:
    if isinstance(lines_or_text, str):
        lines = lines_or_text.splitlines()
    else:
        lines = list(lines_or_text)
    events: List[Dict[str, Any]] = []
    for raw_line in lines:
        line = raw_line.strip()
        if not line or not line.startswith("data:"):
            continue
        data_part = line[5:].strip()
        if not data_part or data_part == "[DONE]":
            continue
        try:
            parsed = json.loads(data_part)
            if isinstance(parsed, dict):
                events.append(parsed)
        except json.JSONDecodeError:
            continue
    return events


def make_fdc_unreachable_artifact(
    step_id: str,
    tool_id: str,
    chamber_id: str,
    reason: str,
) -> Dict[str, Any]:
    safe_tool = (tool_id or "ETCH-UNKNOWN").upper()
    safe_ch = (chamber_id or "CH-UNKNOWN").upper()
    ev_id = f"FDC:DEGRADED-{safe_tool}-{safe_ch}"
    return {
        "agent_id": "fdc-agent",
        "status": "fdc_unreachable",
        "step_id": step_id or "ETCH_MAIN",
        "tool_id": safe_tool,
        "chamber_id": safe_ch,
        "wafer_id": "",
        "experiment": "chaos_degraded",
        "is_anomaly": False,
        "z_threshold_used": 5.5,
        "max_abs_z": 0.0,
        "rms_z": 0.0,
        "health_index": None,
        "pca": {"t2": 0.0, "spe": 0.0, "is_mv_anomaly": False},
        "primary_subsystem": "fdc_service_unreachable",
        "causal_roots": [],
        "top_sensors": [],
        "manual_hits": [],
        "evidence_items": [
            {
                "evidence_id": ev_id,
                "kind": "degraded",
                "summary": f"FDC telemetry service unreachable ({reason}); physical chamber state unverified.",
            }
        ],
        "sparklines": [],
        "summary": (
            f"FDC 刻蚀物理探针服务不可达（{reason}），无法核实 {safe_tool}/{safe_ch} 传感器状态；"
            "已触发安全降级：禁止自动停腔，仅建议预防性抽检 Hold。"
        ),
        "latency_ms": 0.0,
    }


def make_fdc_normal_artifact(
    step_id: str,
    tool_id: str,
    chamber_id: str,
    z_threshold: float = 5.5,
) -> Dict[str, Any]:
    safe_tool = (tool_id or "ETCH-01").upper()
    safe_ch = (chamber_id or "CH-A").upper()
    ev_id = f"FDC:NORM-{safe_tool}-{safe_ch}"
    return {
        "agent_id": "fdc-agent",
        "status": "normal",
        "step_id": step_id or "ETCH_MAIN",
        "tool_id": safe_tool,
        "chamber_id": safe_ch,
        "wafer_id": "baseline_ref",
        "experiment": "normal_baseline",
        "is_anomaly": False,
        "z_threshold_used": float(z_threshold),
        "max_abs_z": 1.42,
        "rms_z": 0.68,
        "health_index": 95.4,
        "pca": {"t2": 4.1, "spe": 1.2, "is_mv_anomaly": False},
        "primary_subsystem": "none",
        "causal_roots": [],
        "top_sensors": [],
        "manual_hits": [],
        "evidence_items": [
            {
                "evidence_id": ev_id,
                "kind": "sensor",
                "summary": f"{safe_tool}/{safe_ch} 72D sensors stable (max|Z|=1.42 < {z_threshold}, PCA normal).",
            }
        ],
        "sparklines": [],
        "summary": f"{safe_tool}/{safe_ch} 传感器波形与多变量 PCA 均平稳正常（max|Z|=1.42）。",
        "latency_ms": 8.5,
    }


def make_yms_unreachable_artifact(lot_id: str, wafer_id: str, reason: str) -> Dict[str, Any]:
    return {
        "agent_id": "yms-agent",
        "status": "yms_unreachable",
        "lot_id": lot_id or "LOT-UNKNOWN",
        "wafer_id": wafer_id or "W-UNKNOWN",
        "yield_pct": None,
        "defect_pattern": "Unknown",
        "secondary_pattern": None,
        "is_composite": False,
        "vision_route": "degraded_unreachable",
        "suspects": [],
        "evidence_items": [
            {
                "evidence_id": "YMS:DEGRADED-01",
                "kind": "degraded",
                "summary": f"YMS service unreachable ({reason}); post-process wafer attribution unavailable.",
            }
        ],
        "wafer_snapshot": None,
        "summary": f"YMS 良率归因服务不可达（{reason}），转人工专家会诊并建议预防性抽检。",
        "latency_ms": 0.0,
    }
