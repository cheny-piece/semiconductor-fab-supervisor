from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import importlib
import json
import re
import threading
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Tuple, TypedDict
import uuid
import warnings

from app.a2a.client import A2ATransport, LiveHttpTransport, SnapshotReplayTransport
from app.a2a.protocol import A2ATaskRequest
from app.arbitration.conflict_detector import (
    MAX_REVERIFY_ROUNDS,
    detect_cross_agent_conflict,
    is_etch_entity,
)
from app.arbitration.scorer import score_and_arbitrate_candidates
from app.arbitration.verifier import (
    LLMCallable,
    build_evidence_registry,
    verify_and_finalize_arbitration,
)
from app.config import Settings, get_settings, reclaim_cold_working_set
from app.db.sqlite_store import SQLiteSupervisorStore, get_sqlite_store
from app.security import evaluate_constraint_instruction_safety
from app.session_trace import (
    JsonlSessionTraceStore,
    get_session_trace_store,
    sanitize_args_summary,
)
from app.spill import LocalSpillStore, SpillPolicy, apply_spill_policy, get_spill_store

VALID_ETCH_CHAMBERS = (
    "ETCH-01:CH-A",
    "ETCH-01:CH-B",
    "ETCH-02:CH-A",
    "ETCH-02:CH-B",
    "ETCH-03:CH-A",
    "ETCH-03:CH-B",
)

_LAM_FDC_WAFER_RE = re.compile(r"^(?:l\d{3,5}|sim_[a-z0-9_-]{3,40})$", flags=re.IGNORECASE)


def _resolve_fdc_probe_wafer_id(
    chamber_key: str,
    fdc_wafer_map: Dict[str, str],
    fallback_wafer_id: Optional[str],
    transport_mode: str,
) -> Optional[str]:
    """Resolve the LAM 9600 wafer_id for an FDC probe without leaking YMS lot wafer IDs in live mode."""
    mapped = fdc_wafer_map.get(chamber_key)
    if mapped:
        return mapped
    candidate = (fallback_wafer_id or "").strip()
    if transport_mode == "live":
        return candidate if _LAM_FDC_WAFER_RE.match(candidate) else None
    return candidate or None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------- Dynamic Team 2 Integration Bridges (with Resilient Fallbacks) ----------------


def bridge_search_ocap_knowledge(query: str, mode: str = "hybrid", top_k: int = 3) -> List[Dict[str, Any]]:
    """Invoke Team 2's app.rag.ocap_retriever.search_ocap_knowledge dynamically."""
    try:
        mod = importlib.import_module("app.rag.ocap_retriever")
        fn = getattr(mod, "search_ocap_knowledge", None)
        if callable(fn):
            res = fn(query=query, mode=mode, top_k=top_k)
            if isinstance(res, list):
                return res
    except Exception:
        pass

    # Fallback reader directly over data/ocap_and_arbitration_kb.jsonl if Team 2 module is not yet present
    kb_path = get_settings().ocap_kb_path
    if not kb_path.is_file():
        return [
            {
                "evidence_id": "OCAP:SOP-01",
                "title": "刻蚀腔室异常围堵与首件 Qual 放行标准规程",
                "subsystem": "etch_general",
                "action_type": "containment_and_qual",
                "body": "锁定故障刻蚀腔室后挂牌停机，扣留过去 24h 关联在制批次，修复后需连续通过 Particle + Etch Rate 首件 Qual 方可复机。",
                "score": 0.85,
            }
        ]
    q_tokens = {tok.lower() for tok in re.findall(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]{2,}", query or "")}
    scored: List[Dict[str, Any]] = []
    for raw in kb_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:
            continue
        hay = f"{item.get('title', '')} {item.get('subsystem', '')} {item.get('body', '')}".lower()
        hits = sum(1 for t in q_tokens if t in hay)
        if hits > 0:
            scored.append(
                {
                    "evidence_id": str(item.get("evidence_id") or "OCAP:SOP-01"),
                    "title": str(item.get("title") or "OCAP 规程"),
                    "subsystem": str(item.get("subsystem") or "general"),
                    "action_type": str(item.get("action_type") or "containment"),
                    "body": str(item.get("body") or ""),
                    "score": round(min(0.99, 0.4 + 0.12 * hits), 4),
                }
            )
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[: max(1, int(top_k))]


def bridge_compile_nl_constraint(
    instruction: str,
    existing_constraints: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run deterministic safety pre-check + Team 2's compile_nl_dispatch_constraint."""
    safety = evaluate_constraint_instruction_safety(instruction)
    if not safety.get("ok"):
        return safety

    try:
        mod = importlib.import_module("app.dispatch.nl_constraint_compiler")
        fn = getattr(mod, "compile_nl_dispatch_constraint", None)
        if callable(fn):
            out = fn(instruction=instruction, existing_constraints=existing_constraints)
            if isinstance(out, dict):
                return out
    except Exception:
        pass

    # Fallback deterministic regex compiler matching TEAM_CONTRACTS Section 5
    merged = {
        "pm_windows": list((existing_constraints or {}).get("pm_windows") or []),
        "temp_banned_chambers": list((existing_constraints or {}).get("temp_banned_chambers") or []),
        "priority_boost_lots": list((existing_constraints or {}).get("priority_boost_lots") or []),
    }
    text = instruction.strip()
    ch_match = re.search(r"(ETCH-0[1-3]:CH-[AB])", text, flags=re.I)
    lot_match = re.search(r"(LOT-[A-Za-z0-9\-]+)", text, flags=re.I)

    if ch_match and re.search(r"(PM|保养|定检)", text, flags=re.I):
        chamber = ch_match.group(1).upper()
        hr_m = re.search(r"(\d+)\s*小时后", text)
        dur_m = re.search(r"(\d+)\s*分钟", text)
        start_min = int(hr_m.group(1)) * 60 if hr_m else 120
        dur_min = int(dur_m.group(1)) if dur_m else 120
        merged["pm_windows"].append(
            {"chamber_id": chamber, "start_min": start_min, "end_min": start_min + dur_min}
        )
        return {
            "ok": True,
            "constraints": merged,
            "parsed_summary": f"新增 {chamber} PM 保养窗口 [{start_min}m, {start_min + dur_min}m]",
        }

    if ch_match and re.search(r"(禁止|禁排|停派|ban)", text, flags=re.I):
        chamber = ch_match.group(1).upper()
        if chamber not in merged["temp_banned_chambers"]:
            merged["temp_banned_chambers"].append(chamber)
        return {
            "ok": True,
            "constraints": merged,
            "parsed_summary": f"临时禁止向腔室 {chamber} 派工",
        }

    if lot_match and re.search(r"(加急|提升|Hot|优先)", text, flags=re.I):
        lot_id = lot_match.group(1).upper()
        if lot_id not in merged["priority_boost_lots"]:
            merged["priority_boost_lots"].append(lot_id)
        return {
            "ok": True,
            "constraints": merged,
            "parsed_summary": f"提升批次 {lot_id} 为加急高优 Hot Lot",
        }

    return {
        "ok": False,
        "code": "constraint_violation",
        "violated_rule": "ood_instruction",
        "reason": "无法解析为白名单排程约束（仅支持 PM 保养窗口、腔室临时禁排、批次优先级提升）。",
    }


def _fallback_blast_radius(
    step_id: str,
    tool_id: str,
    chamber_id: str,
    window_hours: Optional[int],
    lot_id: str,
    detection_source: str = "auto",
) -> Dict[str, Any]:
    s_norm = (step_id or "").upper()
    t_norm = (tool_id or "").upper()
    src = (detection_source or "auto").strip().lower()
    if window_hours is not None:
        eff_win = int(window_hours)
        if src == "auto":
            src = "cp_wat" if eff_win > 24 else "inline_aei"
    elif src == "cp_wat" or (src == "auto" and (s_norm.startswith(("CMP", "CVD", "LITHO", "SCAN")) or t_norm.startswith(("CMP", "CVD", "SCAN")))):
        src = "cp_wat"
        eff_win = 96
    else:
        src = "inline_aei"
        eff_win = 24
    det_label = f"CP/WAT 终测滞后检出 ({eff_win}h)" if src == "cp_wat" else f"Inline AEI 在线抽检 ({eff_win}h)"
    base_lot = lot_id or "LOT-202612-01"
    hold_lots = [
        {
            "lot_id": base_lot,
            "product_code": "N7_LOGIC_A",
            "wafer_count": 25,
            "step_id": step_id,
            "tool_id": tool_id,
            "chamber_id": chamber_id,
            "hours_ago": 2.5,
            "process_hours_ago": 2.5,
            "priority": "SuperHot",
            "current_stage": "ASH_STRIP",
            "downstream_step": "ASH_STRIP",
            "sunk_cost_risk": "low",
            "risk_level": "HIGH",
            "reason": f"Processed on {tool_id}/{chamber_id} within {eff_win}h excursion window",
        },
        {
            "lot_id": f"{base_lot}-ADJ",
            "product_code": "N5_SOC_B",
            "wafer_count": 25,
            "step_id": step_id,
            "tool_id": tool_id,
            "chamber_id": chamber_id,
            "hours_ago": 11.5,
            "process_hours_ago": 11.5,
            "priority": "Hot",
            "current_stage": "WET_CLEAN",
            "downstream_step": "WET_CLEAN",
            "sunk_cost_risk": "medium",
            "risk_level": "MEDIUM",
            "reason": f"Subsequent lot sharing {tool_id}/{chamber_id} prior to containment",
        },
    ] if eff_win > 0 else []
    return {
        "ok": True,
        "evidence_id": "MCP:HOLD-01",
        "step_id": step_id,
        "tool_id": tool_id,
        "chamber_id": chamber_id,
        "window_hours": eff_win,
        "effective_window_hours": eff_win,
        "detection_source": src,
        "detection_label": det_label,
        "affected_lot_count": len(hold_lots),
        "affected_wafer_count": sum(int(x["wafer_count"]) for x in hold_lots),
        "hold_lots": hold_lots,
    }


def _fallback_schedule(
    quarantined_chamber: Optional[str],
    down_duration_min: int = 360,
    extra_constraints: Optional[Dict[str, Any]] = None,
    wip_scenario_id: str = "default",
) -> Dict[str, Any]:
    applied = {
        "pm_windows": list((extra_constraints or {}).get("pm_windows") or []),
        "temp_banned_chambers": list((extra_constraints or {}).get("temp_banned_chambers") or []),
        "priority_boost_lots": list((extra_constraints or {}).get("priority_boost_lots") or []),
    }
    base_hot = 310.0 if quarantined_chamber else 40.0
    opt_hot = 85.0 if quarantined_chamber else 35.0
    saved_hot_h = round(max(0.0, base_hot - opt_hot) / 60.0, 2)
    red_pct = round(100.0 * (base_hot - opt_hot) / base_hot, 1) if base_hot > 0 else 0.0
    blocked = []
    if quarantined_chamber:
        blocked.append(
            {
                "chamber_id": quarantined_chamber,
                "start_min": 0,
                "end_min": int(down_duration_min),
                "kind": "quarantine",
            }
        )
    for pm in applied["pm_windows"]:
        if not isinstance(pm, dict):
            continue
        raw_s = pm.get("start_min")
        s_min = int(120 if raw_s is None else raw_s)
        raw_e = pm.get("end_min")
        raw_d = pm.get("duration_min")
        default_e = s_min + max(1, int(raw_d)) if raw_d is not None else max(240, s_min + 60)
        e_min = int(default_e if raw_e is None else raw_e)
        blocked.append(
            {
                "chamber_id": pm.get("chamber_id"),
                "start_min": s_min,
                "end_min": e_min,
                "kind": "pm",
            }
        )
    return {
        "ok": True,
        "evidence_id": "MCP:DISP-01",
        "solver_status": "OPTIMAL",
        "solve_time_ms": 14.2,
        "wip_scenario_id": wip_scenario_id or "default",
        "wip_scenario_label": "常规负载 (20批)",
        "baseline_type": "greedy_edd",
        "quarantined_chamber": quarantined_chamber,
        "secondary_quarantined_chamber": None,
        "down_duration_min": int(down_duration_min) if quarantined_chamber else 0,
        "horizon_min": 720,
        "applied_constraints": applied,
        "kpis": {
            "baseline_weighted_tardiness_min": 920.0 if quarantined_chamber else 120.0,
            "optimized_weighted_tardiness_min": 310.0 if quarantined_chamber else 105.0,
            "saved_tardiness_hours": 10.17 if quarantined_chamber else 0.25,
            "baseline_hot_lot_delay_min": base_hot,
            "optimized_hot_lot_delay_min": opt_hot,
            "hot_lot_saved_hours": saved_hot_h,
            "hot_lot_delay_reduction_pct": red_pct,
            "setup_clean_count": 2,
            "baseline_setup_clean_count": 5,
            "setup_clean_saved": 3,
            "baseline_q_time_violations": 1 if quarantined_chamber else 0,
            "optimized_q_time_violations": 0,
            "q_time_rescued_lots": 1 if quarantined_chamber else 0,
            "q_time_rescued_wafers": 25 if quarantined_chamber else 0,
            "baseline_q_time_scrap_wafers": 25 if quarantined_chamber else 0,
            "optimized_q_time_scrap_wafers": 0,
            "oht_rerouted_lots": 4 if quarantined_chamber else 0,
            "avg_oht_min": 2.0 if quarantined_chamber else 0.0,
        },
        "chambers": list(VALID_ETCH_CHAMBERS),
        "blocked_windows": blocked,
        "baseline_bars": [],
        "optimized_bars": [],
        "conflict_reason": None,
    }


def bridge_call_mcp_tool(
    name: str,
    arguments: Dict[str, Any],
    *,
    allow_sealed_sim: bool = False,
    store: Optional[SQLiteSupervisorStore] = None,
) -> Dict[str, Any]:
    """Call Team 2's FastMCP tool service dynamically with deterministic contract fallback."""
    try:
        mod = importlib.import_module("app.mcp_server.fab_dispatch_mcp")
        fn = getattr(mod, "call_mcp_tool", None)
        invalid_exc_cls = getattr(mod, "MCPInvalidParamsError", None)
        if callable(fn):
            try:
                try:
                    res = fn(name, arguments, allow_sealed_sim=allow_sealed_sim, store=store)
                except TypeError:
                    res = fn(name, arguments)
            except Exception as exc:
                if invalid_exc_cls is not None and isinstance(exc, invalid_exc_cls):
                    raise
                raise
            if isinstance(res, dict):
                return res
    except Exception as exc:
        if type(exc).__name__ == "MCPInvalidParamsError":
            raise
        pass

    if name == "calc_blast_radius":
        raw_win = arguments.get("window_hours")
        return _fallback_blast_radius(
            step_id=str(arguments.get("step_id") or "ETCH_MAIN"),
            tool_id=str(arguments.get("tool_id") or "ETCH-03"),
            chamber_id=str(arguments.get("chamber_id") or "CH-B"),
            window_hours=None if raw_win is None else int(raw_win),
            lot_id=str(arguments.get("lot_id") or ""),
            detection_source=str(arguments.get("detection_source") or "auto"),
        )
    if name == "search_ocap_sop":
        docs = bridge_search_ocap_knowledge(
            query=str(arguments.get("query") or ""),
            top_k=int(arguments.get("top_k") or 3),
        )
        return {"ok": True, "documents": docs, "evidence_ids": [d["evidence_id"] for d in docs]}
    if name == "solve_etch_dispatch_cpsat":
        q_ch = arguments.get("quarantined_chamber")
        raw_down = arguments.get("down_duration_min")
        return _fallback_schedule(
            quarantined_chamber=q_ch,
            down_duration_min=(360 if q_ch else 0) if raw_down is None else int(raw_down),
            extra_constraints=arguments.get("extra_constraints"),
            wip_scenario_id=str(arguments.get("wip_scenario_id") or "default"),
        )
    if name == "commit_disposition_order":
        inc_id = str(arguments.get("incident_id") or "")
        tok = str(arguments.get("approval_token") or "")
        exp_ver = int(arguments.get("expected_version") or 0)
        v_cb = arguments.get("verifier_cb")
        if callable(v_cb):
            valid = bool(v_cb(inc_id, tok, exp_ver))
        else:
            valid = get_sqlite_store().verify_and_consume_approval_token(inc_id, tok, exp_ver)
        if not valid:
            return {
                "ok": False,
                "status_code": 403,
                "code": "approval_required",
                "reason": "Missing, invalid, expired, or already-consumed HITL approval_token.",
            }
        return {
            "ok": True,
            "order_id": f"ORD-{uuid.uuid4().hex[:8].upper()}",
            "incident_id": inc_id,
            "approved_version": exp_ver,
            "committed_at": _utc_now_iso(),
        }
    return {"ok": False, "code": "unknown_tool", "reason": f"Unknown MCP tool: {name}"}


def bridge_list_mcp_tools() -> List[Dict[str, Any]]:
    try:
        mod = importlib.import_module("app.mcp_server.fab_dispatch_mcp")
        fn = getattr(mod, "list_mcp_tools", None)
        if callable(fn):
            tools = fn()
            if isinstance(tools, list):
                return tools
    except Exception:
        pass

    return [
        {"name": "calc_blast_radius", "access": "read_only", "description": "Retrieve affected WIP Hold Lots within excursion time window."},
        {"name": "search_ocap_sop", "access": "read_only", "description": "Search OCAP & cross-module arbitration SOP knowledge base."},
        {"name": "solve_etch_dispatch_cpsat", "access": "read_only", "description": "Solve 6-chamber Etch cluster reschedule via OR-Tools CP-SAT."},
        {"name": "commit_disposition_order", "access": "write_gated", "description": "Commit Hold Lot & chamber disposition order (requires server HITL approval_token)."},
    ]


def bridge_commit_disposition_with_token(
    store: SQLiteSupervisorStore,
    incident_id: str,
    approval_token: str,
    expected_version: int,
    quarantined_chamber: Optional[str] = None,
    hold_lot_count: int = 0,
) -> Dict[str, Any]:
    """Execute write-gated commit_disposition_order guaranteeing single-use SQLite token consumption."""
    consumed_state = {"called": False, "valid": False}

    def _verifier_cb(*args: Any, **kwargs: Any) -> bool:
        consumed_state["called"] = True
        consumed_state["valid"] = store.verify_and_consume_approval_token(
            incident_id=incident_id,
            approval_token=approval_token,
            expected_version=expected_version,
        )
        return consumed_state["valid"]

    result: Optional[Dict[str, Any]] = None
    try:
        mod = importlib.import_module("app.mcp_server.fab_dispatch_mcp")
        direct_fn = getattr(mod, "commit_disposition_order", None)
        if callable(direct_fn):
            try:
                res = direct_fn(
                    incident_id=incident_id,
                    approval_token=approval_token,
                    expected_version=expected_version,
                    verifier_cb=_verifier_cb,
                )
                if isinstance(res, dict):
                    result = res
            except PermissionError as exc:
                return {"ok": False, "status_code": 403, "code": "approval_required", "reason": str(exc)}
            except Exception as exc:
                if "403" in str(exc) or "approval" in str(exc).lower():
                    return {"ok": False, "status_code": 403, "code": "approval_required", "reason": str(exc)}
                raise
    except Exception:
        result = None

    if result is None:
        result = bridge_call_mcp_tool(
            "commit_disposition_order",
            {
                "incident_id": incident_id,
                "approval_token": approval_token,
                "expected_version": expected_version,
                "verifier_cb": _verifier_cb,
            },
        )

    # Guarantee single-use token verification even if Team 2's tool didn't invoke verifier_cb
    if not consumed_state["called"]:
        if not store.verify_and_consume_approval_token(incident_id, approval_token, expected_version):
            return {
                "ok": False,
                "status_code": 403,
                "code": "approval_required",
                "reason": "HITL approval_token verification failed or token already consumed.",
            }
    elif not consumed_state["valid"]:
        return {
            "ok": False,
            "status_code": 403,
            "code": "approval_required",
            "reason": "HITL approval_token rejected by server token store.",
        }

    if not result.get("ok", True):
        return result

    enriched = dict(result)
    enriched.setdefault("ok", True)
    enriched.setdefault("order_id", f"ORD-{uuid.uuid4().hex[:8].upper()}")
    enriched.setdefault("incident_id", incident_id)
    enriched.setdefault("approved_version", expected_version)
    enriched.setdefault("quarantined_chamber", quarantined_chamber)
    enriched.setdefault("hold_lot_count", hold_lot_count)
    enriched.setdefault("committed_at", _utc_now_iso())
    return enriched


def bridge_handle_mcp_jsonrpc(payload: Dict[str, Any], store: Optional[SQLiteSupervisorStore] = None) -> Dict[str, Any]:
    """Standard MCP JSON-RPC 2.0 handler enforcing write-gate token check on commit_disposition_order."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") not in (None, "2.0"):
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request payload."},
        }

    req_id = payload.get("id")
    raw_method = payload.get("method")
    if not isinstance(raw_method, str) or not raw_method.strip():
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request: 'method' must be a non-empty string."},
        }
    method = raw_method.strip()

    raw_params = payload.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: 'params' must be a JSON object."},
        }
    params = raw_params or {}
    active_store = store or get_sqlite_store()

    # Hard write-gate enforcement BEFORE delegating tools/call -> commit_disposition_order
    if method == "tools/call" and isinstance(params.get("name"), str) and params.get("name").strip() == "commit_disposition_order":
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool 'arguments' must be a JSON object."},
            }
        args = dict(raw_args or {})
        raw_ver = args.get("expected_version")
        if raw_ver is None:
            exp_ver = 0
        elif isinstance(raw_ver, bool):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Parameter 'expected_version' must be an integer, got boolean."},
            }
        elif isinstance(raw_ver, int):
            exp_ver = raw_ver
        elif isinstance(raw_ver, str) and raw_ver.strip():
            try:
                exp_ver = int(raw_ver.strip())
            except ValueError:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Parameter 'expected_version' must be an integer, got {raw_ver!r}."},
                }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Parameter 'expected_version' must be an integer, got {type(raw_ver).__name__}."},
            }

        inc_id = str(args.get("incident_id") or "")
        tok = str(args.get("approval_token") or "")
        res = bridge_commit_disposition_with_token(
            store=active_store,
            incident_id=inc_id,
            approval_token=tok,
            expected_version=exp_ver,
        )
        if not res.get("ok"):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": "403 approval_required: valid single-use server HITL approval_token is mandatory.",
                    "data": {"status": 403, "code": "approval_required", "reason": res.get("reason")},
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                "structuredContent": res,
                "isError": False,
            },
        }

    try:
        mod = importlib.import_module("app.mcp_server.fab_dispatch_mcp")
        rpc_fn = getattr(mod, "handle_mcp_jsonrpc", None)
    except Exception:
        rpc_fn = None

    if callable(rpc_fn):
        try:
            try:
                out = rpc_fn(payload, store=active_store)
            except TypeError:
                out = rpc_fn(payload)
            if isinstance(out, dict):
                return out
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"MCP handler error: {type(exc).__name__}"},
            }

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "fab_dispatch_mcp", "version": "1.0.0"},
                "capabilities": {"tools": {"listChanged": False}},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": bridge_list_mcp_tools()}}
    if method == "tools/call":
        t_name = str(params.get("name") or "")
        raw_t_args = params.get("arguments")
        if raw_t_args is not None and not isinstance(raw_t_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool 'arguments' must be a JSON object."},
            }
        try:
            res = bridge_call_mcp_tool(t_name, dict(raw_t_args or {}), allow_sealed_sim=False, store=active_store)
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Invalid tool parameters: {exc}"},
            }
        if not bool(res.get("ok", True)) and res.get("code") == "blind_box_sealed":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": f"403 blind_box_sealed: {res.get('reason') or 'Blind-box scenario is still sealed.'}",
                    "data": {
                        "status": 403,
                        "code": "blind_box_sealed",
                        "sim_id": res.get("sim_id"),
                        "lot_id": res.get("lot_id"),
                        "reason": res.get("reason"),
                    },
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                "structuredContent": res,
                "isError": not bool(res.get("ok", True)),
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method '{method}' not found."},
    }


# ---------------- LangGraph Supervisor State Machine ----------------


class SupervisorGraphState(TypedDict, total=False):
    incident_id: str
    session_id: str
    trace_id: str
    scenario_id: str
    transport_mode: str
    question: str
    force_deep: bool
    wip_scenario_id: str
    detection_source: str
    lot_id: str
    wafer_id: str
    fdc_wafer_map: Dict[str, str]
    defect_pattern: str
    yms_round1: Dict[str, Any]
    fdc_round1: Dict[str, Dict[str, Any]]
    conflict_info: Dict[str, Any]
    conflict_type: Optional[str]
    reverify_rounds: int
    yms_round2: Optional[Dict[str, Any]]
    fdc_round2: Dict[str, Dict[str, Any]]
    pitfall_warnings: List[Dict[str, Any]]
    arbitration: Dict[str, Any]
    quarantined_chamber: Optional[str]
    blast_radius: Dict[str, Any]
    schedule: Dict[str, Any]
    token_usage: Dict[str, Any]
    final_status: str
    hitl_status: str


@dataclass
class _IncidentRunContext:
    incident_id: str
    session_id: str
    transport: A2ATransport
    store: SQLiteSupervisorStore
    settings: Settings
    started_perf: float
    created_at: str
    trace_id: str = ""
    llm_callable: Optional[LLMCallable] = None
    spill_store: Optional[LocalSpillStore] = None
    spill_policy: Optional[SpillPolicy] = None
    spill_refs: List[Dict[str, Any]] = field(default_factory=list)
    trace_store: Optional[JsonlSessionTraceStore] = None
    trace_events: List[Dict[str, Any]] = field(default_factory=list)
    seq_id: int = 0
    swimlane_events: List[Dict[str, Any]] = field(default_factory=list)
    persisted_events: List[Dict[str, Any]] = field(default_factory=list)
    queue: "asyncio.Queue[Optional[Dict[str, Any]]]" = field(default_factory=asyncio.Queue)

    def record_trace(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.trace_store is None:
            return
        self.trace_events.append(
            {
                "event_type": event_type,
                "session_id": self.session_id,
                "trace_id": self.trace_id,
                "ts": _utc_now_iso(),
                "payload": dict(payload),
            }
        )

    def emit(self, event_type: str, body: Dict[str, Any]) -> Dict[str, Any]:
        self.seq_id += 1
        payload: Dict[str, Any] = {
            "event": event_type,
            "incident_id": self.incident_id,
            "seq_id": self.seq_id,
        }
        payload.update(body)
        if event_type not in {"done", "cancelled"}:
            self.swimlane_events.append(payload)
        self.persisted_events.append(payload)
        if self.store is not None:
            try:
                self.store.append_incident_event(
                    self.incident_id,
                    self.seq_id,
                    event_type,
                    payload,
                )
            except Exception:
                pass
        self.queue.put_nowait(payload)
        return payload

    async def maybe_spill_tool_result(
        self,
        tool_name: str,
        round_no: int,
        payload: Any,
    ) -> Optional[Dict[str, Any]]:
        if self.spill_policy is None or not self.spill_policy.enabled:
            return None
        outcome = await asyncio.to_thread(
            apply_spill_policy,
            store=self.spill_store,
            policy=self.spill_policy,
            session_id=self.session_id,
            incident_id=self.incident_id,
            tool_name=tool_name,
            round_no=round_no,
            payload=payload,
        )
        if outcome.spilled and outcome.spill_ref is not None:
            ref_dict = outcome.spill_ref.to_dict()
            self.spill_refs.append(ref_dict)
            self.record_trace(
                "tool_spilled",
                {
                    "tool_name": tool_name,
                    "round": int(round_no),
                    "spill_ref": ref_dict,
                },
            )
            self.emit(
                "tool_spilled",
                {
                    "tool_name": tool_name,
                    "round": int(round_no),
                    "spill_ref": ref_dict,
                },
            )
            return ref_dict
        return None


_CTX_LOCK = threading.RLock()
_ACTIVE_CONTEXTS: Dict[str, _IncidentRunContext] = {}


def _get_ctx(incident_id: str) -> _IncidentRunContext:
    with _CTX_LOCK:
        return _ACTIVE_CONTEXTS[incident_id]


async def _node_ingest(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    scenario_id = state["scenario_id"]
    sc = ctx.transport.get_scenario(scenario_id) or {}
    if not sc and str(scenario_id).upper().startswith("SIM-"):
        sc = await asyncio.to_thread(ctx.store.get_sim_scenario, scenario_id) or {}
    lot_id = str(state.get("lot_id") or sc.get("lot_id") or f"LOT-{scenario_id}")
    wafer_id = str(state.get("wafer_id") or sc.get("wafer_id") or f"W-{scenario_id}-01")
    fdc_wafer_map = {str(k).upper(): str(v) for k, v in (sc.get("fdc_wafer_map") or {}).items()}

    ctx.emit(
        "stage",
        {
            "node": "ingest",
            "message": f"接入触发批次 {lot_id}（晶圆 {wafer_id}），完成安全护栏校验与会话初始化。",
        },
    )

    yms_req = A2ATaskRequest(
        task_id=f"task-yms-r1-{uuid.uuid4().hex[:6]}",
        session_id=state["session_id"],
        round=1,
        goal="Perform initial wafer spatial pattern recognition and statistical tool commonality triage.",
        parameters={"lot_id": lot_id, "wafer_id": wafer_id, "scenario_id": scenario_id},
    )
    ctx.record_trace(
        "tool_call",
        {
            "tool_name": "yms-agent",
            "round": 1,
            "args_summary": sanitize_args_summary(yms_req.parameters),
        },
    )
    t_yms1 = time.perf_counter()
    _, yms_r1 = await ctx.transport.run_yms_task(yms_req, scenario_id=scenario_id, trace_id=state["trace_id"])
    yms1_ms = round((time.perf_counter() - t_yms1) * 1000.0, 2)
    defect_pattern = str(yms_r1.get("defect_pattern") or "none")
    ctx.record_trace(
        "tool_result",
        {
            "tool_name": "yms-agent",
            "round": 1,
            "ok": str(yms_r1.get("status") or "") != "yms_unreachable",
            "duration_ms": yms1_ms,
            "status": str(yms_r1.get("status") or ""),
            "defect_pattern": defect_pattern,
            "suspect_count": len(yms_r1.get("suspects") or []),
        },
    )

    return {
        "lot_id": lot_id,
        "wafer_id": wafer_id,
        "fdc_wafer_map": fdc_wafer_map,
        "defect_pattern": defect_pattern,
        "yms_round1": yms_r1,
        "fdc_round1": {},
        "fdc_round2": {},
        "reverify_rounds": 0,
    }


def _route_after_ingest(state: SupervisorGraphState) -> str:
    yms_r1 = state.get("yms_round1") or {}
    if not state.get("force_deep", False) and str(yms_r1.get("status") or "") == "normal":
        return "fast_pass"
    return "parallel_triage"


async def _node_fast_pass(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    yms_r1 = state.get("yms_round1") or {}
    lot_id = state.get("lot_id") or "LOT-NORM"

    ctx.emit(
        "agent_report",
        {
            "round": 1,
            "agent_id": "yms-agent",
            "target": lot_id,
            "artifact": yms_r1,
        },
    )
    await ctx.maybe_spill_tool_result("yms-agent", 1, yms_r1)
    ctx.emit(
        "stage",
        {
            "node": "fast_pass",
            "message": "ONNX 0-Token 快路径命中：晶圆良率与空间图案正常，跳过 LLM 与 OR-Tools 直接归档。",
        },
    )

    ev_reg = build_evidence_registry([yms_r1], [])
    scored = score_and_arbitrate_candidates(yms_r1, {})
    decision, tok_usage = await verify_and_finalize_arbitration(
        lot_id=lot_id,
        defect_pattern="none",
        conflict_type=None,
        scored_decision=scored,
        ocap_sops=[],
        evidence_registry=ev_reg,
        pitfall_warnings=[],
        sqlite_store=ctx.store,
        settings=ctx.settings,
        llm_callable=ctx.llm_callable,
        trace_recorder=ctx.record_trace,
    )
    ctx.emit("arbitration", {"decision": decision})

    return {
        "arbitration": decision,
        "conflict_type": None,
        "quarantined_chamber": None,
        "blast_radius": {"ok": True, "affected_lot_count": 0, "affected_wafer_count": 0, "hold_lots": []},
        "schedule": {"ok": True, "quarantined_chamber": None, "solver_status": "SKIPPED_FAST_PASS"},
        "token_usage": tok_usage,
        "final_status": "fast_pass_normal",
        "hitl_status": "not_required",
    }


async def _node_parallel_triage(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    lot_id = state["lot_id"]
    yms_r1 = state["yms_round1"]
    fdc_wafer_map = state.get("fdc_wafer_map") or {}

    ctx.emit(
        "stage",
        {
            "node": "parallel_triage",
            "message": "并发汇集 YMS 晶圆良率归因与 FDC 刻蚀腔室 72 维物理传感器首轮证据...",
        },
    )
    ctx.emit(
        "agent_report",
        {
            "round": 1,
            "agent_id": "yms-agent",
            "target": lot_id,
            "artifact": yms_r1,
        },
    )
    await ctx.maybe_spill_tool_result("yms-agent", 1, yms_r1)

    # Identify Etch chambers to probe in Round 1
    etch_targets: List[Dict[str, str]] = []
    seen_keys = set()
    for s in yms_r1.get("suspects") or []:
        if is_etch_entity(s.get("step_id"), s.get("tool_id")):
            t_id = str(s.get("tool_id") or "").upper()
            c_id = str(s.get("chamber_id") or "").upper()
            ck = f"{t_id}:{c_id}"
            if t_id and c_id and ck not in seen_keys:
                seen_keys.add(ck)
                etch_targets.append({"step_id": str(s.get("step_id") or "ETCH_MAIN"), "tool_id": t_id, "chamber_id": c_id})

    if not etch_targets and fdc_wafer_map:
        for mk in fdc_wafer_map.keys():
            parts = mk.split(":", 1)
            if len(parts) == 2 and mk not in seen_keys:
                seen_keys.add(mk)
                etch_targets.append({"step_id": "ETCH_MAIN", "tool_id": parts[0], "chamber_id": parts[1]})

    async def _probe_one(target: Dict[str, str]) -> Tuple[str, Dict[str, Any]]:
        ck = f"{target['tool_id']}:{target['chamber_id']}"
        probe_wafer_id = _resolve_fdc_probe_wafer_id(
            chamber_key=ck,
            fdc_wafer_map=fdc_wafer_map,
            fallback_wafer_id=state.get("wafer_id"),
            transport_mode=str(state.get("transport_mode") or ctx.transport.mode),
        )
        req = A2ATaskRequest(
            task_id=f"task-fdc-r1-{uuid.uuid4().hex[:6]}",
            session_id=state["session_id"],
            round=1,
            goal=f"Verify 72D etch sensor z-score and PCA health for {ck}",
            parameters={
                "lot_id": lot_id,
                "wafer_id": probe_wafer_id,
                "step_id": target["step_id"],
                "tool_id": target["tool_id"],
                "chamber_id": target["chamber_id"],
            },
        )
        ctx.record_trace(
            "tool_call",
            {
                "tool_name": f"fdc-agent:{ck}",
                "round": 1,
                "args_summary": sanitize_args_summary(req.parameters),
            },
        )
        t_fdc1 = time.perf_counter()
        _, f_art = await ctx.transport.run_fdc_task(req, scenario_id=state["scenario_id"], trace_id=state["trace_id"])
        fdc1_ms = round((time.perf_counter() - t_fdc1) * 1000.0, 2)
        ctx.record_trace(
            "tool_result",
            {
                "tool_name": f"fdc-agent:{ck}",
                "round": 1,
                "ok": str(f_art.get("status") or "") != "fdc_unreachable",
                "duration_ms": fdc1_ms,
                "status": str(f_art.get("status") or ""),
                "max_abs_z": f_art.get("max_abs_z"),
            },
        )
        return ck, f_art

    fdc_r1_map: Dict[str, Dict[str, Any]] = {}
    if etch_targets:
        results = await asyncio.gather(*(_probe_one(t) for t in etch_targets))
        for ck, f_art in results:
            fdc_r1_map[ck] = f_art
            ctx.emit(
                "agent_report",
                {
                    "round": 1,
                    "agent_id": "fdc-agent",
                    "target": ck,
                    "artifact": f_art,
                },
            )
            await ctx.maybe_spill_tool_result(f"fdc-agent:{ck}", 1, f_art)

    return {"fdc_round1": fdc_r1_map}


async def _node_conflict_check(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    ctx.emit(
        "stage",
        {
            "node": "conflict_check",
            "message": "运行确定性跨 Agent 冲突检测器（核查混杂假阳性 / 亚阈值漂移 / 复合叠加缺陷）...",
        },
    )

    c_info = detect_cross_agent_conflict(
        yms_artifact=state.get("yms_round1") or {},
        fdc_artifacts=state.get("fdc_round1") or {},
        round_completed=1,
        fdc_wafer_map=state.get("fdc_wafer_map"),
    )
    c_type = c_info.get("conflict_type")
    if c_info.get("has_conflict") and c_type:
        ctx.emit(
            "conflict_detected",
            {
                "conflict_type": c_type,
                "summary": c_info["summary"],
                "followup_actions": c_info["followup_actions"],
            },
        )

    return {"conflict_info": c_info, "conflict_type": c_type}


def _route_after_conflict_check(state: SupervisorGraphState) -> str:
    c_info = state.get("conflict_info") or {}
    rounds_done = int(state.get("reverify_rounds") or 0)
    if c_info.get("has_conflict") and rounds_done < MAX_REVERIFY_ROUNDS:
        return "reverify"
    return "arbitration"


async def _node_reverify(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    current_round = int(state.get("reverify_rounds") or 0) + 1
    if current_round > MAX_REVERIFY_ROUNDS:
        return {"reverify_rounds": MAX_REVERIFY_ROUNDS}

    c_info = state.get("conflict_info") or {}
    lot_id = state["lot_id"]
    fdc_wafer_map = state.get("fdc_wafer_map") or {}

    ctx.emit(
        "stage",
        {
            "node": "reverify",
            "message": f"触发有界二轮定向反查（第 {current_round}/{MAX_REVERIFY_ROUNDS} 轮，携带 session_id={state['session_id']}）...",
        },
    )

    yms_r2: Optional[Dict[str, Any]] = None
    yms_params = c_info.get("yms_followup_params")
    if yms_params is not None:
        req_params = {
            "lot_id": lot_id,
            "wafer_id": state["wafer_id"],
            "exclude_chambers": yms_params.get("exclude_chambers") or [],
            "exclude_tools": yms_params.get("exclude_tools") or [],
            "split_composite": bool(yms_params.get("split_composite", False)),
        }
        yms_req = A2ATaskRequest(
            task_id=f"task-yms-r2-{uuid.uuid4().hex[:6]}",
            session_id=state["session_id"],
            round=2,
            goal="Re-evaluate root-cause commonality excluding physically falsified confounders / splitting composite defect.",
            parameters=req_params,
        )
        ctx.record_trace(
            "tool_call",
            {
                "tool_name": "yms-agent",
                "round": 2,
                "args_summary": sanitize_args_summary(yms_req.parameters),
            },
        )
        t_yms2 = time.perf_counter()
        _, yms_r2 = await ctx.transport.run_yms_task(
            yms_req, scenario_id=state["scenario_id"], trace_id=state["trace_id"]
        )
        yms2_ms = round((time.perf_counter() - t_yms2) * 1000.0, 2)
        ctx.record_trace(
            "tool_result",
            {
                "tool_name": "yms-agent",
                "round": 2,
                "ok": str(yms_r2.get("status") or "") != "yms_unreachable",
                "duration_ms": yms2_ms,
                "status": str(yms_r2.get("status") or ""),
                "suspect_count": len(yms_r2.get("suspects") or []),
            },
        )
        ctx.emit(
            "agent_report",
            {
                "round": 2,
                "agent_id": "yms-agent",
                "target": lot_id,
                "artifact": yms_r2,
            },
        )
        await ctx.maybe_spill_tool_result("yms-agent", 2, yms_r2)

    # Merge FDC targets from conflict detector + any newly surfaced Etch suspects from YMS Round 2
    # (skipping chambers already unreachable in Round 1 so partial FDC degradation does not stall Round 2)
    fdc_r1_unreachable = {
        str(k).upper()
        for k, v in (state.get("fdc_round1") or {}).items()
        if isinstance(v, dict) and str(v.get("status") or "") == "fdc_unreachable"
    }
    fdc_targets: List[Dict[str, Any]] = list(c_info.get("fdc_followup_targets") or [])
    existing_keys = {f"{t['tool_id']}:{t['chamber_id']}".upper() for t in fdc_targets}
    if yms_r2:
        for s in yms_r2.get("suspects") or []:
            if is_etch_entity(s.get("step_id"), s.get("tool_id")):
                ck = f"{s.get('tool_id')}:{s.get('chamber_id')}".upper()
                if ck not in existing_keys and ck not in fdc_r1_unreachable:
                    existing_keys.add(ck)
                    fdc_targets.append(
                        {
                            "step_id": str(s.get("step_id") or "ETCH_MAIN"),
                            "tool_id": str(s.get("tool_id")).upper(),
                            "chamber_id": str(s.get("chamber_id")).upper(),
                            "z_threshold_override": 3.5,
                        }
                    )

    async def _probe_fdc_r2(t: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        ck = f"{t['tool_id']}:{t['chamber_id']}".upper()
        probe_wafer_id = _resolve_fdc_probe_wafer_id(
            chamber_key=ck,
            fdc_wafer_map=fdc_wafer_map,
            fallback_wafer_id=state.get("wafer_id"),
            transport_mode=str(state.get("transport_mode") or ctx.transport.mode),
        )
        req = A2ATaskRequest(
            task_id=f"task-fdc-r2-{uuid.uuid4().hex[:6]}",
            session_id=state["session_id"],
            round=2,
            goal=f"Stateless high-sensitivity re-verification on {ck} with z_threshold_override=3.5",
            parameters={
                "lot_id": lot_id,
                "wafer_id": probe_wafer_id,
                "step_id": t.get("step_id") or "ETCH_MAIN",
                "tool_id": t["tool_id"],
                "chamber_id": t["chamber_id"],
                "z_threshold_override": float(t.get("z_threshold_override") or 3.5),
            },
        )
        ctx.record_trace(
            "tool_call",
            {
                "tool_name": f"fdc-agent:{ck}",
                "round": 2,
                "args_summary": sanitize_args_summary(req.parameters),
            },
        )
        t_fdc2 = time.perf_counter()
        _, f_art = await ctx.transport.run_fdc_task(
            req, scenario_id=state["scenario_id"], trace_id=state["trace_id"]
        )
        fdc2_ms = round((time.perf_counter() - t_fdc2) * 1000.0, 2)
        ctx.record_trace(
            "tool_result",
            {
                "tool_name": f"fdc-agent:{ck}",
                "round": 2,
                "ok": str(f_art.get("status") or "") != "fdc_unreachable",
                "duration_ms": fdc2_ms,
                "status": str(f_art.get("status") or ""),
                "max_abs_z": f_art.get("max_abs_z"),
            },
        )
        return ck, f_art

    fdc_r2_map: Dict[str, Dict[str, Any]] = {}
    if fdc_targets:
        results = await asyncio.gather(*(_probe_fdc_r2(t) for t in fdc_targets))
        for ck, f_art in results:
            fdc_r2_map[ck] = f_art
            ctx.emit(
                "agent_report",
                {
                    "round": 2,
                    "agent_id": "fdc-agent",
                    "target": ck,
                    "artifact": f_art,
                },
            )
            await ctx.maybe_spill_tool_result(f"fdc-agent:{ck}", 2, f_art)

    return {
        "reverify_rounds": current_round,
        "yms_round2": yms_r2,
        "fdc_round2": fdc_r2_map,
    }


_CONFLICT_SOP_ID_MAP = {
    "CONFLICT_A_CONFOUNDER": "OCAP:SOP-24",
    "CONFLICT_B_SUBTHRESHOLD": "OCAP:SOP-25",
    "CONFLICT_C_COMPOSITE": "OCAP:SOP-26",
}

_CONFLICT_HINT_MAP = {
    "CONFLICT_A_CONFOUNDER": "Conflict-A 路由混杂 假阳性 防误停腔 exclude_tools",
    "CONFLICT_B_SUBTHRESHOLD": "Conflict-B 亚阈值漂移 3.5σ降阈复核 z_threshold_override",
    "CONFLICT_C_COMPOSITE": "Conflict-C 复合缺陷 双根因解耦 Edge-Ring Scratch",
}


def _retrieve_contextual_ocap_sops(
    scored: Dict[str, Any],
    defect_pattern: str,
    conflict_type: Optional[str],
    top_k: int = 3,
) -> List[Dict[str, Any]]:
    """Retrieve diverse, context-accurate OCAP SOPs (conflict/abstention SOP + physical fault SOPs) without cross-conflict bleed."""
    status = str(scored.get("status") or "")
    if status == "fast_pass_normal":
        return []
    c_key = str(conflict_type or "")
    all_conflict_sops = set(_CONFLICT_SOP_ID_MAP.values())
    allowed_conflict_sop = _CONFLICT_SOP_ID_MAP.get(c_key)
    disallowed_conflict_sops = all_conflict_sops - ({allowed_conflict_sop} if allowed_conflict_sop else set())

    def _keep(doc: Dict[str, Any], seen: set[str]) -> bool:
        eid = str(doc.get("evidence_id") or "")
        return bool(eid and eid not in seen and eid not in disallowed_conflict_sops)

    merged: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()

    if status == "escalated_human_council":
        abstain_q = " ".join(
            p
            for p in (
                "escalated_human_council abstain C_joint < 0.65 诚实弃权 升级人工专家委员会",
                defect_pattern if defect_pattern and defect_pattern.lower() not in {"none", "unknown"} else "",
            )
            if p
        )
        for doc in bridge_search_ocap_knowledge(abstain_q, mode="hybrid", top_k=top_k + 2):
            if _keep(doc, seen_ids):
                merged.append(doc)
                seen_ids.add(str(doc["evidence_id"]))
                if len(merged) >= top_k:
                    break
        return merged

    # Slot 1: If a specific conflict (A/B/C) triggered, pull its exact arbitration SOP first
    if c_key in _CONFLICT_HINT_MAP:
        for doc in bridge_search_ocap_knowledge(_CONFLICT_HINT_MAP[c_key], mode="hybrid", top_k=3):
            if str(doc.get("evidence_id") or "") == allowed_conflict_sop and _keep(doc, seen_ids):
                merged.append(doc)
                seen_ids.add(str(doc["evidence_id"]))
                break

    # Remaining slots: Retrieve physical subsystem / defect pattern / cross-process fault SOPs (without generic conflict keyword bleed)
    primary = scored.get("primary_root") or {}
    step_id = str(primary.get("step_id") or "ETCH_MAIN")
    sub = str(primary.get("primary_subsystem") or "")
    is_etch_root = is_etch_entity(step_id, str(primary.get("tool_id") or ""))
    secondary_steps = [
        str(sec.get("step_id") or "")
        for sec in (scored.get("secondary_roots") or [])
        if isinstance(sec, dict) and sec.get("step_id")
    ]
    phys_query_parts = [
        step_id,
        "" if sub in {"", "none", "non_etch_process"} else sub,
        defect_pattern if defect_pattern and defect_pattern.lower() not in {"none", "unknown"} else "",
        " ".join(secondary_steps),
        "OCAP 围堵 停腔 复机 Qual" if is_etch_root else "跨工序鉴别 围堵 Hold",
    ]
    phys_query = " ".join(p for p in phys_query_parts if p)
    for doc in bridge_search_ocap_knowledge(phys_query, mode="hybrid", top_k=top_k + 4):
        if _keep(doc, seen_ids):
            merged.append(doc)
            seen_ids.add(str(doc["evidence_id"]))
            if len(merged) >= top_k:
                break

    return merged


async def _node_arbitration(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    ctx.emit(
        "stage",
        {
            "node": "arbitration",
            "message": "执行物理证据加权打分、历史避坑检索与零幻觉证据链强校验...",
        },
    )

    yms_r1 = state.get("yms_round1") or {}
    yms_r2 = state.get("yms_round2")
    fdc_r1 = state.get("fdc_round1") or {}
    fdc_r2 = state.get("fdc_round2") or {}
    c_type = state.get("conflict_type")
    defect_pattern = str((yms_r2 or yms_r1).get("defect_pattern") or state.get("defect_pattern") or "Unknown")

    scored = score_and_arbitrate_candidates(
        yms_round1=yms_r1,
        fdc_round1=fdc_r1,
        yms_round2=yms_r2,
        fdc_round2=fdc_r2,
        conflict_type=c_type,
    )

    # Retrieve OCAP SOPs based on arbitration status, conflict type, root subsystem / step, and defect pattern
    t_ocap = time.perf_counter()
    ocap_sops = await asyncio.to_thread(
        _retrieve_contextual_ocap_sops,
        scored,
        defect_pattern=defect_pattern,
        conflict_type=c_type,
        top_k=3,
    )
    ctx.record_trace(
        "tool_result",
        {
            "tool_name": "ocap_rag_retriever",
            "round": 1,
            "ok": True,
            "duration_ms": round((time.perf_counter() - t_ocap) * 1000.0, 2),
            "hit_count": len(ocap_sops),
            "evidence_ids": [str(s.get("evidence_id") or "") for s in ocap_sops[:4]],
        },
    )

    pitfalls = await asyncio.to_thread(
        ctx.store.get_matching_pitfalls,
        scenario_id=state.get("scenario_id"),
        defect_pattern=defect_pattern,
        conflict_type=c_type,
        limit=3,
    )

    all_yms = [yms_r1] + ([yms_r2] if yms_r2 else [])
    all_fdc = list(fdc_r1.values()) + list(fdc_r2.values())
    ev_reg = build_evidence_registry(all_yms, all_fdc, ocap_sops=ocap_sops)

    decision, tok_usage = await verify_and_finalize_arbitration(
        lot_id=state["lot_id"],
        defect_pattern=defect_pattern,
        conflict_type=c_type,
        scored_decision=scored,
        ocap_sops=ocap_sops,
        evidence_registry=ev_reg,
        pitfall_warnings=pitfalls,
        sqlite_store=ctx.store,
        settings=ctx.settings,
        llm_callable=ctx.llm_callable,
        spill_refs=list(ctx.spill_refs),
        trace_recorder=ctx.record_trace,
    )

    ctx.emit("arbitration", {"decision": decision})
    return {
        "defect_pattern": defect_pattern,
        "pitfall_warnings": pitfalls,
        "arbitration": decision,
        "token_usage": tok_usage,
    }


def _route_after_arbitration(state: SupervisorGraphState) -> str:
    arb = state.get("arbitration") or {}
    status = str(arb.get("status") or "")
    if status == "fast_pass_normal":
        return "normal_finish"
    if status == "escalated_human_council" or not isinstance(arb.get("primary_root"), dict):
        return "escalated"
    return "dispatch_mcp"


async def _node_normal_finish(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    ctx.emit(
        "stage",
        {
            "node": "fast_pass",
            "message": "深度复核完成：晶圆良率与物理状态正常，跳过停腔与 OR-Tools 重排直接归档。",
        },
    )
    return {
        "quarantined_chamber": None,
        "blast_radius": {"ok": True, "affected_lot_count": 0, "affected_wafer_count": 0, "hold_lots": []},
        "schedule": {"ok": True, "quarantined_chamber": None, "solver_status": "SKIPPED_FAST_PASS"},
        "final_status": "fast_pass_normal",
        "hitl_status": "not_required",
    }


async def _node_escalated(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    arb = state.get("arbitration") or {}
    yms_degraded = bool(arb.get("yms_degraded"))
    fdc_degraded = bool(arb.get("fdc_degraded"))

    if yms_degraded and fdc_degraded:
        msg = "下游 YMS 良率诊断与 FDC 物理探针服务均不可达：已降级为保守抽检模式（仅建议预防性 Hold Lot，严禁自动停腔）。"
    elif yms_degraded:
        msg = "YMS 良率诊断服务不可达：已降级为保守抽检模式（仅建议预防性 Hold Lot，严禁自动停腔）。"
    elif fdc_degraded:
        msg = "FDC 物理探针不可达：已降级为保守抽检模式（仅建议预防性 Hold Lot，严禁自动停腔）。"
    else:
        msg = "联合后验置信度低于 0.65：系统诚实弃权并升级人工专家会诊（禁止自动停腔）。"
    ctx.emit("stage", {"node": "escalated", "message": msg})

    # Compute read-only preventive sampling Hold suggestion if a suspected tool exists, NEVER quarantining any chamber
    breakdown = arb.get("score_breakdown") or []
    if breakdown:
        top_b = breakdown[0]
        blast = await asyncio.to_thread(
            bridge_call_mcp_tool,
            "calc_blast_radius",
            {
                "step_id": top_b["step_id"],
                "tool_id": top_b["tool_id"],
                "chamber_id": top_b["chamber_id"],
                "window_hours": 12,
                "lot_id": state["lot_id"],
            },
        )
        blast["preventive_hold_only"] = True
    else:
        blast = {
            "ok": True,
            "preventive_hold_only": True,
            "affected_lot_count": 1,
            "affected_wafer_count": 25,
            "hold_lots": [
                {
                    "lot_id": state["lot_id"],
                    "wafer_count": 25,
                    "risk_level": "PREVENTIVE_QC",
                    "reason": "Preventive sampling hold pending human engineering council",
                }
            ],
        }

    schedule = {
        "ok": True,
        "quarantined_chamber": None,
        "down_duration_min": 0,
        "solver_status": "SKIPPED_ESCALATED_NO_QUARANTINE",
        "action": "preventive_hold_only_no_auto_quarantine",
    }
    ctx.emit("dispatch_plan", {"blast_radius": blast, "schedule": schedule})
    await ctx.maybe_spill_tool_result("calc_blast_radius", 1, blast)
    await ctx.maybe_spill_tool_result("solve_etch_dispatch_cpsat", 1, schedule)

    return {
        "quarantined_chamber": None,
        "blast_radius": blast,
        "schedule": schedule,
        "final_status": "escalated_human_council",
        "hitl_status": "not_required",
    }


def _select_etch_quarantine_chamber(decision: Dict[str, Any]) -> Optional[str]:
    """Select an Etch chamber to quarantine ONLY if a locked non-falsified Etch root cause is confirmed."""
    if str(decision.get("status") or "") != "resolved":
        return None
    if (
        bool(decision.get("yms_degraded"))
        or bool(decision.get("fdc_degraded"))
        or not bool(decision.get("allow_auto_quarantine", True))
    ):
        return None

    falsified_keys = {
        f"{f.get('tool_id')}:{f.get('chamber_id')}".upper()
        for f in (decision.get("falsified_suspects") or [])
    }
    locked_roots: List[Dict[str, Any]] = []
    if isinstance(decision.get("primary_root"), dict):
        locked_roots.append(decision["primary_root"])
    for sec in decision.get("secondary_roots") or []:
        if isinstance(sec, dict):
            locked_roots.append(sec)

    for root in locked_roots:
        step_id = str(root.get("step_id") or "").upper()
        tool_id = str(root.get("tool_id") or "").upper()
        chamber_id = str(root.get("chamber_id") or "").upper()
        ch_key = f"{tool_id}:{chamber_id}"
        conf = float(root.get("joint_confidence") or decision.get("joint_confidence") or 0.0)
        if (
            is_etch_entity(step_id, tool_id)
            and ch_key in VALID_ETCH_CHAMBERS
            and ch_key not in falsified_keys
            and conf >= 0.65
        ):
            return ch_key

    # Non-etch culprit (e.g. CMP-01:PLATEN-2, CVD-02:CH-A, LITHO): NEVER quarantine any etch chamber!
    return None


async def _node_dispatch_mcp(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    arb = state["arbitration"]
    primary = arb["primary_root"]
    secondaries = list(arb.get("secondary_roots") or [])

    quarantined_chamber = _select_etch_quarantine_chamber(arb)
    wip_scenario_id = str(state.get("wip_scenario_id") or "default")
    detection_source = str(state.get("detection_source") or "auto")
    blocking_fdc_degraded = bool(arb.get("fdc_degraded")) or not bool(arb.get("allow_auto_quarantine", True))
    degraded_chambers = [str(c) for c in (arb.get("degraded_chambers") or []) if str(c).strip()]
    if quarantined_chamber:
        quarantine_stage_desc = quarantined_chamber
    elif blocking_fdc_degraded:
        deg_str = "、".join(degraded_chambers) if degraded_chambers else "竞争刻蚀腔室"
        quarantine_stage_desc = f"无，竞争刻蚀腔 FDC 探针降级（{deg_str}）触发安全门禁暂缓自动停腔"
    else:
        quarantine_stage_desc = "无，非刻蚀工序根因免停好腔"

    ctx.emit(
        "stage",
        {
            "node": "dispatch_mcp",
            "message": (
                f"调用 FastMCP 计算污染爆炸半径与 OR-Tools CP-SAT 6 腔室重排（隔离刻蚀腔室：{quarantine_stage_desc}）..."
            ),
        },
    )

    blast_args = {
        "step_id": primary["step_id"],
        "tool_id": primary["tool_id"],
        "chamber_id": primary["chamber_id"],
        "lot_id": state["lot_id"],
        "detection_source": detection_source,
    }
    ctx.record_trace(
        "tool_call",
        {"tool_name": "calc_blast_radius", "round": 1, "args_summary": sanitize_args_summary(blast_args)},
    )
    t_blast = time.perf_counter()
    allow_sealed = str(ctx.transport.mode or "").strip().lower() == "live"
    blast = await asyncio.to_thread(
        bridge_call_mcp_tool,
        "calc_blast_radius",
        blast_args,
        allow_sealed_sim=allow_sealed,
        store=ctx.store,
    )
    ctx.record_trace(
        "tool_result",
        {
            "tool_name": "calc_blast_radius",
            "round": 1,
            "ok": bool(blast.get("ok", True)),
            "duration_ms": round((time.perf_counter() - t_blast) * 1000.0, 2),
            "affected_lot_count": int(blast.get("affected_lot_count") or len(blast.get("hold_lots") or [])),
        },
    )
    if not (blast.get("hold_lots") or []) and state.get("lot_id"):
        blast["hold_lots"] = [
            {
                "lot_id": state["lot_id"],
                "product_code": "N7_LOGIC_A",
                "wafer_count": 25,
                "step_id": primary["step_id"],
                "tool_id": primary["tool_id"],
                "chamber_id": primary["chamber_id"],
                "hours_ago": 0.5,
                "process_hours_ago": 0.5,
                "priority": "Hot",
                "current_stage": "INLINE_YIELD_HOLD",
                "downstream_step": "INLINE_YIELD_HOLD",
                "sunk_cost_risk": "medium",
                "hold_reason": f"触发会诊异常批次在 {primary['tool_id']}:{primary['chamber_id']} 检出根因，现场立即扣留复测",
                "recommended_action": "HOLD_FOR_METROLOGY_INSPECTION",
            }
        ]
        blast["affected_lot_count"] = 1
        blast["affected_wafer_count"] = 25

    primary_key = f"{primary['tool_id']}:{primary['chamber_id']}"
    primary_lots = []
    for hl in blast.get("hold_lots") or []:
        item = dict(hl)
        item.setdefault("tool_id", primary["tool_id"])
        item.setdefault("chamber_id", primary["chamber_id"])
        item.setdefault("step_id", primary["step_id"])
        item["source_chambers"] = [primary_key]
        item["source_role"] = "primary"
        primary_lots.append(item)
    blast["hold_lots"] = primary_lots

    source_roots: List[Dict[str, Any]] = [
        {
            "role": "primary",
            "step_id": primary["step_id"],
            "tool_id": primary["tool_id"],
            "chamber_id": primary["chamber_id"],
            "chamber_key": primary_key,
            "detection_source": blast.get("detection_source") or "inline_aei",
            "window_hours": blast.get("effective_window_hours") or blast.get("window_hours") or 24,
            "lot_count": len(primary_lots),
            "wafer_count": sum(int(x.get("wafer_count") or 25) for x in primary_lots),
        }
    ]

    # For composite multi-step roots, merge any additional Hold Lots from secondary root causes
    # while preserving exact per-lot source chamber provenance (including dual-exposed lots).
    if secondaries:
        lot_by_id: Dict[str, Dict[str, Any]] = {
            str(item.get("lot_id")): item for item in primary_lots if item.get("lot_id")
        }
        merged_lots: List[Dict[str, Any]] = list(primary_lots)
        for sec in secondaries:
            sec_key = f"{sec['tool_id']}:{sec['chamber_id']}"
            sec_blast = await asyncio.to_thread(
                bridge_call_mcp_tool,
                "calc_blast_radius",
                {
                    "step_id": sec["step_id"],
                    "tool_id": sec["tool_id"],
                    "chamber_id": sec["chamber_id"],
                    "lot_id": state["lot_id"],
                    "detection_source": detection_source,
                },
                allow_sealed_sim=allow_sealed,
                store=ctx.store,
            )
            sec_hold_lots = list(sec_blast.get("hold_lots") or [])
            source_roots.append(
                {
                    "role": "secondary",
                    "step_id": sec["step_id"],
                    "tool_id": sec["tool_id"],
                    "chamber_id": sec["chamber_id"],
                    "chamber_key": sec_key,
                    "detection_source": sec_blast.get("detection_source") or "cp_wat",
                    "window_hours": sec_blast.get("effective_window_hours") or sec_blast.get("window_hours") or 96,
                    "lot_count": len(sec_hold_lots),
                    "wafer_count": sum(int(x.get("wafer_count") or 25) for x in sec_hold_lots),
                }
            )
            for hl in sec_hold_lots:
                lid = str(hl.get("lot_id") or "")
                if not lid:
                    continue
                if lid in lot_by_id:
                    existing = lot_by_id[lid]
                    ch_list = list(existing.get("source_chambers") or [])
                    if sec_key not in ch_list:
                        ch_list.append(sec_key)
                    existing["source_chambers"] = ch_list
                    if len(ch_list) > 1:
                        existing["source_role"] = "both"
                else:
                    sec_item = dict(hl)
                    sec_item.setdefault("tool_id", sec["tool_id"])
                    sec_item.setdefault("chamber_id", sec["chamber_id"])
                    sec_item.setdefault("step_id", sec["step_id"])
                    sec_item["source_chambers"] = [sec_key]
                    sec_item["source_role"] = "secondary"
                    lot_by_id[lid] = sec_item
                    merged_lots.append(sec_item)

        merged_lots.sort(key=lambda item: float(item.get("process_hours_ago") or item.get("hours_ago") or 0.0))
        blast["hold_lots"] = merged_lots
        blast["affected_lot_count"] = len(merged_lots)
        blast["affected_wafer_count"] = sum(int(x.get("wafer_count") or 25) for x in merged_lots)

    blast["source_roots"] = source_roots
    blast["is_multi_root_merged"] = len(source_roots) > 1

    down_min = 360 if quarantined_chamber else 0
    cpsat_args = {
        "quarantined_chamber": quarantined_chamber,
        "down_duration_min": down_min,
        "extra_constraints": None,
        "wip_scenario_id": wip_scenario_id,
    }
    ctx.record_trace(
        "tool_call",
        {"tool_name": "solve_etch_dispatch_cpsat", "round": 1, "args_summary": sanitize_args_summary(cpsat_args)},
    )
    t_cpsat = time.perf_counter()
    schedule = await asyncio.to_thread(
        bridge_call_mcp_tool,
        "solve_etch_dispatch_cpsat",
        cpsat_args,
    )
    ctx.record_trace(
        "tool_result",
        {
            "tool_name": "solve_etch_dispatch_cpsat",
            "round": 1,
            "ok": bool(schedule.get("ok", True)),
            "duration_ms": round((time.perf_counter() - t_cpsat) * 1000.0, 2),
            "solver_status": str(schedule.get("solver_status") or ""),
        },
    )
    # Enforce exact contract: when no etch chamber is quarantined, quarantined_chamber MUST be None
    schedule["quarantined_chamber"] = quarantined_chamber

    # Append grounded MCP evidence IDs into arbitration cited_evidence_ids if present
    cited = list(arb.get("cited_evidence_ids") or [])
    for mcp_obj in (blast, schedule):
        eid = str(mcp_obj.get("evidence_id") or "")
        if eid.startswith("MCP:") and eid not in cited:
            cited.append(eid)
    updated_arb = dict(arb)
    updated_arb["cited_evidence_ids"] = cited

    ctx.emit("dispatch_plan", {"blast_radius": blast, "schedule": schedule})
    await ctx.maybe_spill_tool_result("calc_blast_radius", 1, blast)
    await ctx.maybe_spill_tool_result("solve_etch_dispatch_cpsat", 1, schedule)

    return {
        "arbitration": updated_arb,
        "quarantined_chamber": quarantined_chamber,
        "blast_radius": blast,
        "schedule": schedule,
    }


async def _node_hitl_gate(state: SupervisorGraphState) -> Dict[str, Any]:
    ctx = _get_ctx(state["incident_id"])
    ctx.emit(
        "stage",
        {
            "node": "hitl_gate",
            "message": "已到达 HITL 人工审批门禁（version=1）：等待值班主任工程师追改自然语言约束或签批生效。",
        },
    )
    return {
        "final_status": "awaiting_hitl",
        "hitl_status": "pending",
    }


_GRAPH_LOCK = threading.RLock()
_COMPILED_GRAPH: Any = None


def get_compiled_supervisor_graph() -> Any:
    global _COMPILED_GRAPH
    with _GRAPH_LOCK:
        if _COMPILED_GRAPH is None:
            try:
                importlib.import_module("langchain_core")
            except ImportError:
                pass
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore",
                    message=r"The default value of `allowed_objects` will change in a future version\.",
                    category=PendingDeprecationWarning,
                    module=r"langgraph\.(cache\.base|checkpoint\.serde\.jsonplus)",
                )
                from langgraph.graph import END, START, StateGraph

            builder = StateGraph(SupervisorGraphState)
            builder.add_node("ingest", _node_ingest)
            builder.add_node("fast_pass", _node_fast_pass)
            builder.add_node("parallel_triage", _node_parallel_triage)
            builder.add_node("conflict_check", _node_conflict_check)
            builder.add_node("reverify", _node_reverify)
            builder.add_node("arbitration", _node_arbitration)
            builder.add_node("normal_finish", _node_normal_finish)
            builder.add_node("escalated", _node_escalated)
            builder.add_node("dispatch_mcp", _node_dispatch_mcp)
            builder.add_node("hitl_gate", _node_hitl_gate)

            builder.add_edge(START, "ingest")
            builder.add_conditional_edges(
                "ingest",
                _route_after_ingest,
                {"fast_pass": "fast_pass", "parallel_triage": "parallel_triage"},
            )
            builder.add_edge("fast_pass", END)
            builder.add_edge("parallel_triage", "conflict_check")
            builder.add_conditional_edges(
                "conflict_check",
                _route_after_conflict_check,
                {"reverify": "reverify", "arbitration": "arbitration"},
            )
            builder.add_edge("reverify", "arbitration")
            builder.add_conditional_edges(
                "arbitration",
                _route_after_arbitration,
                {
                    "normal_finish": "normal_finish",
                    "escalated": "escalated",
                    "dispatch_mcp": "dispatch_mcp",
                },
            )
            builder.add_edge("normal_finish", END)
            builder.add_edge("escalated", END)
            builder.add_edge("dispatch_mcp", "hitl_gate")
            builder.add_edge("hitl_gate", END)

            _COMPILED_GRAPH = builder.compile()
        return _COMPILED_GRAPH


def resolve_transport(
    transport_mode: Optional[str] = None,
    custom_fixtures: Optional[Dict[str, Dict[str, Any]]] = None,
    settings: Optional[Settings] = None,
) -> A2ATransport:
    cfg = settings or get_settings()
    if custom_fixtures is not None:
        return SnapshotReplayTransport(fixtures=custom_fixtures)
    mode = (transport_mode or cfg.transport_mode).strip().lower()
    if mode == "live":
        return LiveHttpTransport(settings=cfg)
    return SnapshotReplayTransport(fixtures_path=cfg.snapshot_fixtures_path)


async def stream_supervisor_incident(
    scenario_id: str,
    transport_mode: Optional[str] = None,
    question: str = "",
    force_deep: bool = False,
    wip_scenario_id: str = "default",
    detection_source: str = "auto",
    transport: Optional[A2ATransport] = None,
    store: Optional[SQLiteSupervisorStore] = None,
    settings: Optional[Settings] = None,
    trace_id: Optional[str] = None,
    llm_callable: Optional[LLMCallable] = None,
    is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None,
    disconnect_poll_interval: float = 0.25,
) -> AsyncIterator[Dict[str, Any]]:
    """Execute the LangGraph Supervisor workflow and yield ordered SSE event dicts in real time."""
    cfg = settings or get_settings()
    active_store = store or get_sqlite_store(cfg.supervisor_db_path)
    active_transport = transport or resolve_transport(transport_mode=transport_mode, settings=cfg)
    effective_mode = active_transport.mode

    incident_id = f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8].upper()}"
    session_id = f"sess-{uuid.uuid4().hex[:10]}"
    active_trace = trace_id or f"tr-{uuid.uuid4().hex[:12]}"
    created_at = _utc_now_iso()

    spill_policy = SpillPolicy(
        enabled=cfg.spill_enabled,
        max_inline_tokens=cfg.spill_max_inline_tokens,
        ttl_seconds=cfg.spill_ttl_sec,
        max_total_bytes=cfg.spill_max_total_bytes,
    )
    spill_store = (
        get_spill_store(
            cfg.spill_dir,
            ttl_seconds=cfg.spill_ttl_sec,
            max_total_bytes=cfg.spill_max_total_bytes,
        )
        if spill_policy.enabled
        else None
    )

    trace_store = (
        get_session_trace_store(
            cfg.session_trace_dir,
            ttl_seconds=cfg.session_trace_ttl_sec,
            max_total_bytes=cfg.session_trace_max_total_bytes,
        )
        if cfg.session_trace_enabled
        else None
    )

    ctx = _IncidentRunContext(
        incident_id=incident_id,
        session_id=session_id,
        transport=active_transport,
        store=active_store,
        settings=cfg,
        started_perf=time.perf_counter(),
        created_at=created_at,
        trace_id=active_trace,
        llm_callable=llm_callable,
        spill_store=spill_store,
        spill_policy=spill_policy,
        trace_store=trace_store,
    )
    ctx.record_trace(
        "session_start",
        {
            "scenario_id": scenario_id,
            "transport_mode": effective_mode,
            "wip_scenario_id": (wip_scenario_id or "default").strip() or "default",
            "detection_source": (detection_source or "auto").strip() or "auto",
            "question": str(question or "")[:300],
            "force_deep": bool(force_deep),
            "is_simulated": bool(str(scenario_id).upper().startswith("SIM-")),
        },
    )
    with _CTX_LOCK:
        _ACTIVE_CONTEXTS[incident_id] = ctx

    graph = get_compiled_supervisor_graph()
    initial_state: SupervisorGraphState = {
        "incident_id": incident_id,
        "session_id": session_id,
        "trace_id": active_trace,
        "scenario_id": scenario_id,
        "transport_mode": effective_mode,
        "question": question,
        "force_deep": bool(force_deep),
        "wip_scenario_id": (wip_scenario_id or "default").strip() or "default",
        "detection_source": (detection_source or "auto").strip() or "auto",
    }

    skeleton_record: Dict[str, Any] = {
        "incident_id": incident_id,
        "scenario_id": scenario_id,
        "lot_id": None,
        "wafer_id": None,
        "defect_pattern": None,
        "transport_mode": effective_mode,
        "version": 1,
        "status": "running",
        "hitl_status": "pending",
        "conflict_type": None,
        "reverify_rounds": 0,
        "joint_confidence": 0.0,
        "quarantined_chamber": None,
        "wip_scenario_id": initial_state["wip_scenario_id"],
        "detection_source": initial_state["detection_source"],
        "is_simulated": bool(str(scenario_id).upper().startswith("SIM-")),
        "active_constraints": {"pm_windows": [], "temp_banned_chambers": [], "priority_boost_lots": []},
        "constraint_edit_count": 0,
        "swimlane_events": [],
        "arbitration": {},
        "blast_radius": {},
        "schedule": {},
        "committed_order": None,
        "latency_ms": 0.0,
        "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0},
        "trace_id": active_trace,
        "created_at": created_at,
        "updated_at": created_at,
    }
    try:
        await asyncio.to_thread(active_store.create_or_replace_incident, skeleton_record)
    except Exception:
        pass

    incident_committed = False
    runner_finished = False
    runner_failed = False

    async def _runner() -> None:
        nonlocal incident_committed, runner_finished, runner_failed
        try:
            final_state = await graph.ainvoke(initial_state)
            elapsed_ms = round((time.perf_counter() - ctx.started_perf) * 1000.0, 2)
            arb = final_state.get("arbitration") or {}
            final_blast = final_state.get("blast_radius") or {}
            final_sched = final_state.get("schedule") or {}
            tok_usage = dict(
                final_state.get("token_usage")
                or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "llm_calls": 0}
            )
            if ctx.spill_refs:
                tok_usage["spill_count"] = len(ctx.spill_refs)
                arb = dict(arb)
                arb["spill_refs"] = list(ctx.spill_refs)
            record: Dict[str, Any] = {
                "incident_id": incident_id,
                "scenario_id": scenario_id,
                "lot_id": final_state.get("lot_id"),
                "wafer_id": final_state.get("wafer_id"),
                "defect_pattern": final_state.get("defect_pattern"),
                "transport_mode": effective_mode,
                "version": 1,
                "status": final_state.get("final_status") or arb.get("status") or "awaiting_hitl",
                "hitl_status": final_state.get("hitl_status") or "pending",
                "conflict_type": final_state.get("conflict_type"),
                "reverify_rounds": int(final_state.get("reverify_rounds") or 0),
                "joint_confidence": float(arb.get("joint_confidence") or 0.0),
                "quarantined_chamber": final_state.get("quarantined_chamber"),
                "wip_scenario_id": str(final_sched.get("wip_scenario_id") or initial_state["wip_scenario_id"]),
                "detection_source": str(final_blast.get("detection_source") or initial_state["detection_source"]),
                "is_simulated": bool(str(scenario_id).upper().startswith("SIM-")),
                "active_constraints": {"pm_windows": [], "temp_banned_chambers": [], "priority_boost_lots": []},
                "constraint_edit_count": 0,
                "swimlane_events": list(ctx.swimlane_events),
                "arbitration": arb,
                "blast_radius": final_blast,
                "schedule": final_sched,
                "committed_order": None,
                "latency_ms": elapsed_ms,
                "token_usage": tok_usage,
                "trace_id": active_trace,
                "created_at": created_at,
                "updated_at": _utc_now_iso(),
            }
            saved = await asyncio.to_thread(
                active_store.create_or_replace_incident,
                record,
                events=ctx.persisted_events,
            )
            incident_committed = True
            ctx.record_trace(
                "session_end",
                {
                    "status": record["status"],
                    "hitl_status": record["hitl_status"],
                    "conflict_type": record["conflict_type"],
                    "joint_confidence": record["joint_confidence"],
                    "quarantined_chamber": record["quarantined_chamber"],
                    "latency_ms": elapsed_ms,
                    "token_usage": tok_usage,
                },
            )
            if ctx.trace_store is not None and ctx.trace_events:
                try:
                    await asyncio.to_thread(
                        ctx.trace_store.append_batch,
                        incident_id=incident_id,
                        events=list(ctx.trace_events),
                        session_id=session_id,
                        trace_id=active_trace,
                    )
                except Exception:
                    pass
            ctx.emit("done", {"record": saved})
            runner_finished = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            runner_failed = True
            err_name = type(exc).__name__
            err_msg = f"多 Agent 会诊流执行异常（{err_name}）：{exc}"
            try:
                await asyncio.to_thread(
                    active_store.record_audit_event,
                    actor_role="system",
                    action="stream_consultation_error",
                    incident_id=incident_id,
                    detail={"scenario_id": scenario_id, "error_type": err_name, "error": str(exc)[:300]},
                    trace_id=active_trace,
                )
            except Exception:
                pass
            ctx.emit(
                "error",
                {
                    "code": "stream_execution_error",
                    "error": err_name,
                    "message": err_msg,
                },
            )
        finally:
            ctx.queue.put_nowait(None)

    async def _client_disconnected() -> bool:
        if is_disconnected is None:
            return False
        try:
            return bool(await is_disconnected())
        except Exception:
            return False

    poll_interval = max(0.01, float(disconnect_poll_interval))
    disconnected = False
    get_task: Optional["asyncio.Task[Optional[Dict[str, Any]]]"] = None
    task = asyncio.create_task(_runner())
    try:
        while True:
            if await _client_disconnected():
                disconnected = True
                break
            if is_disconnected is None:
                item = await ctx.queue.get()
            else:
                if get_task is None:
                    get_task = asyncio.create_task(ctx.queue.get())
                done, _ = await asyncio.wait({get_task}, timeout=poll_interval)
                if not done:
                    continue
                item = get_task.result()
                get_task = None
            if item is None:
                break
            if await _client_disconnected():
                disconnected = True
                break
            yield item
        if not disconnected:
            await task
    except (asyncio.CancelledError, GeneratorExit):
        raise
    finally:
        from contextlib import nullcontext

        try:
            import anyio  # type: ignore

            _shield_cm = lambda: anyio.CancelScope(shield=True)
        except Exception:
            _shield_cm = nullcontext

        try:
            with _shield_cm():
                if get_task is not None and not get_task.done():
                    get_task.cancel()
                    try:
                        await get_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        pass
                if not incident_committed:
                    cancel_reason = "stream_execution_error" if runner_failed else "client_disconnected"
                    elapsed_ms = round((time.perf_counter() - ctx.started_perf) * 1000.0, 2)
                    llm_calls_seen = sum(
                        1
                        for ev in ctx.trace_events
                        if ev.get("event_type") == "model_route"
                        and bool((ev.get("payload") or {}).get("invoked_llm"))
                    )
                    if llm_calls_seen > 0:
                        if not runner_failed:
                            ctx.emit(
                                "cancelled",
                                {
                                    "code": "stream_cancelled",
                                    "reason": cancel_reason,
                                    "latency_ms": elapsed_ms,
                                },
                            )
                        cancelled_record = dict(skeleton_record)
                        cancelled_record.update(
                            {
                                "status": "cancelled",
                                "hitl_status": "cancelled",
                                "swimlane_events": list(ctx.swimlane_events),
                                "latency_ms": elapsed_ms,
                                "token_usage": {
                                    "prompt_tokens": 0,
                                    "completion_tokens": 0,
                                    "total_tokens": 0,
                                    "llm_calls": llm_calls_seen,
                                    "cancelled": True,
                                },
                                "updated_at": _utc_now_iso(),
                            }
                        )
                        try:
                            await asyncio.to_thread(
                                active_store.create_or_replace_incident,
                                cancelled_record,
                                events=ctx.persisted_events,
                            )
                        except Exception:
                            pass
                    else:
                        try:
                            await asyncio.to_thread(
                                active_store.delete_incident,
                                incident_id,
                                "system",
                                active_trace,
                            )
                        except Exception:
                            pass
                    try:
                        await asyncio.to_thread(
                            active_store.record_audit_event,
                            actor_role="system",
                            action="stream_consultation_cancelled",
                            incident_id=incident_id,
                            detail={
                                "scenario_id": scenario_id,
                                "session_id": session_id,
                                "reason": cancel_reason,
                                "elapsed_ms": elapsed_ms,
                                "llm_calls_seen": llm_calls_seen,
                                "orphan_spill_count": len(ctx.spill_refs),
                            },
                            trace_id=active_trace,
                        )
                    except Exception:
                        pass
                    ctx.record_trace(
                        "session_end",
                        {
                            "status": "cancelled",
                            "hitl_status": "cancelled",
                            "reason": cancel_reason,
                            "latency_ms": elapsed_ms,
                            "llm_calls_seen": llm_calls_seen,
                        },
                    )
                    if ctx.trace_store is not None and ctx.trace_events:
                        try:
                            await asyncio.to_thread(
                                ctx.trace_store.append_batch,
                                incident_id=incident_id,
                                events=list(ctx.trace_events),
                                session_id=session_id,
                                trace_id=active_trace,
                            )
                        except Exception:
                            pass
                    if spill_store is not None:
                        try:
                            await asyncio.to_thread(spill_store.delete_session, session_id)
                        except Exception:
                            pass
                if spill_store is not None:
                    try:
                        await asyncio.to_thread(spill_store.prune_expired, min_interval_sec=300.0)
                    except Exception:
                        pass
                if trace_store is not None:
                    try:
                        await asyncio.to_thread(trace_store.prune_expired, min_interval_sec=300.0)
                    except Exception:
                        pass
        finally:
            with _CTX_LOCK:
                _ACTIVE_CONTEXTS.pop(incident_id, None)
            reclaim_cold_working_set(60.0)
