from __future__ import annotations

from collections import OrderedDict
import datetime as dt
import hashlib
import hmac
import inspect
import json
import os
import secrets
import sys
import threading
from typing import Any, Callable

_TOKEN_LOCK = threading.Lock()
_MAX_TRACKED_TOKENS = 2048
_MCP_EPHEMERAL_SECRET = os.environ.get("SUPERVISOR_APPROVER_KEY", "") or secrets.token_hex(32)
# Bounded FIFO stores mapping (incident_id, expected_version) -> digest and consumed replay keys
_ISSUED_TOKENS: OrderedDict[tuple[str, int], str] = OrderedDict()
_CONSUMED_TOKENS: OrderedDict[str, None] = OrderedDict()


def _record_consumed_token(replay_key: str) -> None:
    _CONSUMED_TOKENS[replay_key] = None
    _CONSUMED_TOKENS.move_to_end(replay_key)
    while len(_CONSUMED_TOKENS) > _MAX_TRACKED_TOKENS:
        _CONSUMED_TOKENS.popitem(last=False)


def issue_mcp_approval_token(incident_id: str, expected_version: int) -> str:
    """Issue and register a single-use server-side HITL approval token for an incident version."""
    if not incident_id or int(expected_version) < 1:
        raise ValueError("incident_id must be non-empty and expected_version >= 1.")
    nonce = secrets.token_urlsafe(18)
    msg = f"{incident_id}:{int(expected_version)}:{nonce}".encode("utf-8")
    sig = hmac.new(_MCP_EPHEMERAL_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    token = f"hitl_{nonce}_{sig}"
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    key = (incident_id, int(expected_version))
    with _TOKEN_LOCK:
        _ISSUED_TOKENS[key] = digest
        _ISSUED_TOKENS.move_to_end(key)
        while len(_ISSUED_TOKENS) > _MAX_TRACKED_TOKENS:
            _ISSUED_TOKENS.popitem(last=False)
    return token


def _normalize_tool_chamber(tool_id: str, chamber_id: str) -> tuple[str, str]:
    t_norm = (tool_id or "").strip().upper()
    c_norm = (chamber_id or "").strip().upper().replace("/", ":")
    if ":" in c_norm:
        parts = c_norm.split(":", 1)
        if not t_norm:
            t_norm = parts[0]
        c_norm = parts[1]
    return t_norm, c_norm


_NON_ETCH_CP_PREFIXES = ("CMP", "CVD", "LITHO", "SCAN", "CP", "WAT")


def _resolve_detection_window(
    step_id: str,
    tool_id: str,
    window_hours: int | None,
    detection_source: str,
) -> tuple[str, str, int]:
    """Resolve dual-source detection mode (inline_aei 24h vs cp_wat 96h) and effective lookback hours."""
    src_norm = (detection_source or "auto").strip().lower()
    if src_norm not in {"auto", "inline_aei", "cp_wat"}:
        src_norm = "auto"

    if window_hours is not None:
        eff_win = int(window_hours)
        if src_norm == "auto":
            src_norm = "cp_wat" if eff_win > 24 else "inline_aei"
    else:
        if src_norm == "inline_aei":
            eff_win = 24
        elif src_norm == "cp_wat":
            eff_win = 96
        else:
            is_non_etch = step_id.startswith(_NON_ETCH_CP_PREFIXES) or tool_id.startswith(_NON_ETCH_CP_PREFIXES)
            if is_non_etch:
                src_norm = "cp_wat"
                eff_win = 96
            else:
                src_norm = "inline_aei"
                eff_win = 24

    label = (
        f"CP/WAT 终测滞后检出 ({eff_win}h)"
        if src_norm == "cp_wat"
        else f"Inline AEI 在线抽检 ({eff_win}h)"
    )
    return src_norm, label, eff_win


def calc_blast_radius(
    step_id: str,
    tool_id: str,
    chamber_id: str,
    window_hours: int | None = None,
    lot_id: str = "",
    detection_source: str = "auto",
    *,
    allow_sealed_sim: bool = False,
    store: Any = None,
) -> dict[str, Any]:
    """Read-only MCP tool: retrieve lots/wafers processed on suspected (tool, chamber) within Inline (24h) or CP/WAT (96h) window."""
    t_norm, c_norm = _normalize_tool_chamber(tool_id, chamber_id)
    s_norm = (step_id or "").strip().upper()
    eff_source, eff_label, eff_win_h = _resolve_detection_window(s_norm, t_norm, window_hours, detection_source)
    win_h = float(eff_win_h)

    if not t_norm or not c_norm or win_h <= 0:
        return {
            "ok": True,
            "evidence_id": "MCP:HOLD-01",
            "step_id": s_norm,
            "tool_id": t_norm,
            "chamber_id": c_norm,
            "window_hours": eff_win_h,
            "effective_window_hours": eff_win_h,
            "detection_source": eff_source,
            "detection_label": eff_label,
            "affected_lot_count": 0,
            "affected_wafer_count": 0,
            "hold_lots": [],
        }

    from app.dispatch.etch_cpsat import load_wip_data

    trigger_lot_norm = (lot_id or "").strip().upper()
    sim_history: list[dict[str, Any]] | None = None
    if trigger_lot_norm.startswith("LOT-SIM-"):
        try:
            from app.db.sqlite_store import get_sqlite_store

            active_store = store if store is not None else get_sqlite_store()
            sim_rec = active_store.get_sim_scenario_by_lot(trigger_lot_norm)
            if sim_rec:
                is_sealed = bool((sim_rec.get("provenance") or {}).get("blind_sealed"))
                if is_sealed and not allow_sealed_sim:
                    unsealed = bool(active_store.has_non_degraded_live_incident(sim_rec["sim_id"]))
                    if not unsealed:
                        return {
                            "ok": False,
                            "status_code": 403,
                            "code": "blind_box_sealed",
                            "sim_id": sim_rec["sim_id"],
                            "lot_id": trigger_lot_norm,
                            "reason": (
                                f"盲盒场景 {sim_rec['sim_id']} 尚未完成非降级的 Live 联合仲裁，"
                                "禁止通过外部 MCP 查询仿真过站波及批次以防剧透。"
                            ),
                        }
                if isinstance(sim_rec.get("mes_trackout_rows"), list):
                    sim_history = list(sim_rec["mes_trackout_rows"])
        except Exception:
            sim_history = None

    if sim_history is not None:
        history = sim_history
    else:
        wip_data = load_wip_data()
        history = wip_data.get("mes_trackout_history", [])

    hold_lots: list[dict[str, Any]] = []
    seen_lots: set[str] = set()

    for row in history:
        if str(row.get("tool_id") or "").upper() != t_norm or str(row.get("chamber_id") or "").upper() != c_norm:
            continue
        proc_h = float(row.get("process_hours_ago", row.get("hours_ago", 0.0)))
        if proc_h > win_h:
            continue
        lid = str(row["lot_id"])
        seen_lots.add(lid.upper())
        down_step = str(row.get("downstream_step") or "AEI_CD_SEM")
        risk = str(row.get("sunk_cost_risk") or ("high" if proc_h > 24.0 else "low"))
        prod = str(row.get("product_code") or "N7_LOGIC_A")
        hold_lots.append(
            {
                "lot_id": lid,
                "product_code": prod,
                "wafer_count": int(row["wafer_count"]),
                "step_id": s_norm or str(row.get("step_id") or ""),
                "tool_id": t_norm,
                "chamber_id": c_norm,
                "hours_ago": proc_h,
                "process_hours_ago": proc_h,
                "priority": row.get("priority", "Normal"),
                "current_stage": down_step,
                "downstream_step": down_step,
                "sunk_cost_risk": risk,
                "hold_reason": f"{t_norm}:{c_norm} {eff_label} 异常波及窗内过站批次",
                "recommended_action": "HOLD_FOR_METROLOGY_INSPECTION",
            }
        )

    # Ensure trigger lot_id is included at top of blast radius if valid equipment matched
    trigger_lot = (lot_id or "").strip()
    if trigger_lot and hold_lots and trigger_lot.upper() not in seen_lots:
        hold_lots.insert(
            0,
            {
                "lot_id": trigger_lot,
                "product_code": hold_lots[0].get("product_code", "N7_LOGIC_A"),
                "wafer_count": 25,
                "step_id": s_norm or hold_lots[0]["step_id"],
                "tool_id": t_norm,
                "chamber_id": c_norm,
                "hours_ago": 0.5,
                "process_hours_ago": 0.5,
                "priority": "Hot",
                "current_stage": "INLINE_YIELD_HOLD",
                "downstream_step": "INLINE_YIELD_HOLD",
                "sunk_cost_risk": "medium" if eff_source == "inline_aei" else "high",
                "hold_reason": f"触发异常会诊首发现场批次（{t_norm}:{c_norm}）",
                "recommended_action": "HOLD_FOR_METROLOGY_INSPECTION",
            },
        )

    hold_lots.sort(key=lambda item: item["process_hours_ago"])
    total_wafers = sum(int(item["wafer_count"]) for item in hold_lots)

    return {
        "ok": True,
        "evidence_id": "MCP:HOLD-01",
        "step_id": s_norm,
        "tool_id": t_norm,
        "chamber_id": c_norm,
        "window_hours": eff_win_h,
        "effective_window_hours": eff_win_h,
        "detection_source": eff_source,
        "detection_label": eff_label,
        "affected_lot_count": len(hold_lots),
        "affected_wafer_count": total_wafers,
        "hold_lots": hold_lots,
    }


def search_ocap_sop(query: str, top_k: int = 3) -> dict[str, Any]:
    """Read-only MCP tool: hybrid BM25 + 112d SVD LSA retrieval over OCAP & arbitration SOPs."""
    from app.rag.ocap_retriever import search_ocap_knowledge

    docs = search_ocap_knowledge(query=query, mode="hybrid", top_k=int(top_k))
    return {
        "ok": True,
        "documents": docs,
        "evidence_ids": [doc["evidence_id"] for doc in docs],
    }


def solve_etch_dispatch_cpsat(
    quarantined_chamber: str | None = None,
    down_duration_min: int = 360,
    extra_constraints: dict[str, Any] | None = None,
    wip_scenario_id: str = "default",
) -> dict[str, Any]:
    """Read-only MCP tool: Google OR-Tools CP-SAT 6-chamber dynamic rescheduling."""
    from app.dispatch.etch_cpsat import solve_etch_schedule

    return solve_etch_schedule(
        quarantined_chamber=quarantined_chamber,
        down_duration_min=int(down_duration_min),
        extra_constraints=extra_constraints,
        wip_scenario_id=wip_scenario_id,
    )


def _reject_approval(reason: str, status_code: int = 403, code: str = "approval_required") -> dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "status_code": status_code,
        "reason": reason,
    }


def _invoke_verifier_cb(
    verifier_cb: Callable[..., Any],
    incident_id: str,
    approval_token: str,
    expected_version: int,
) -> tuple[bool, dict[str, Any] | None]:
    sig = inspect.signature(verifier_cb)
    params = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
    if has_varargs or len(params) >= 3:
        res = verifier_cb(incident_id, approval_token, expected_version)
    elif len(params) == 2:
        res = verifier_cb(incident_id, approval_token)
    else:
        res = verifier_cb(approval_token)

    if isinstance(res, dict):
        return bool(res.get("ok", False)), res
    return bool(res), None


def commit_disposition_order(
    incident_id: str,
    approval_token: str,
    expected_version: int,
    verifier_cb: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Write-gated MCP tool: commit Hold Lot + Chamber Down + CP-SAT dispatch ONLY with valid HITL token."""
    inc_id = (incident_id or "").strip()
    tok = (approval_token or "").strip()

    try:
        ver = int(expected_version)
    except (TypeError, ValueError):
        ver = -1

    if not inc_id or not tok or len(tok) < 12 or ver < 1:
        return _reject_approval(
            "缺少有效的服务端 HITL approval_token 或版本号非法，写操作已被门禁硬拦截。"
        )

    token_digest = hashlib.sha256(tok.encode("utf-8")).hexdigest()

    if verifier_cb is not None:
        try:
            verified, detail = _invoke_verifier_cb(verifier_cb, inc_id, tok, ver)
        except Exception as exc:
            return _reject_approval(f"HITL 审批令牌回调校验异常: {exc}")
        if not verified:
            if detail and int(detail.get("status_code", 403)) == 409:
                return _reject_approval(
                    str(detail.get("reason") or "工单排程版本冲突（Optimistic Lock 409）。"),
                    status_code=409,
                    code=str(detail.get("code") or "version_conflict"),
                )
            reason = str((detail or {}).get("reason") or "HITL approval_token 校验未通过，禁止执行写操作。")
            return _reject_approval(reason)
        with _TOKEN_LOCK:
            replay_key = f"{inc_id}:{ver}:{token_digest}"
            if replay_key in _CONSUMED_TOKENS:
                return _reject_approval("该 approval_token 已单次消费失效，禁止重放提交。")
            _record_consumed_token(replay_key)
    else:
        with _TOKEN_LOCK:
            replay_key = f"{inc_id}:{ver}:{token_digest}"
            if replay_key in _CONSUMED_TOKENS:
                return _reject_approval("该 approval_token 已单次消费失效，禁止重放提交。")
            expected_digest = _ISSUED_TOKENS.get((inc_id, ver))
            if not expected_digest or not hmac.compare_digest(expected_digest, token_digest):
                return _reject_approval(
                    "未检测到经人类工程师签发的有效 approval_token，严禁智能体越权直写产线状态。"
                )
            _ISSUED_TOKENS.pop((inc_id, ver), None)
            _record_consumed_token(replay_key)

    committed_at = dt.datetime.now(dt.timezone.utc).isoformat()
    return {
        "ok": True,
        "status_code": 200,
        "evidence_id": "MCP:COMMIT-01",
        "order_id": f"DISP-{inc_id}-V{ver}",
        "incident_id": inc_id,
        "committed_version": ver,
        "status": "committed",
        "committed_at": committed_at,
    }


_MCP_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "calc_blast_radius",
        "description": "按双检出口径（Inline AEI 24h 近场 / CP-WAT 96h 跨工段滞后）检索异常机台腔室波及的在制批次、下游工段与沉没成本风险（只读）。",
        "read_only": True,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string", "description": "工艺步骤 ID，如 ETCH_MAIN / CMP_POLISH / CVD_OXIDE / LITHO_DUV"},
                "tool_id": {"type": "string", "description": "设备 ID，如 ETCH-03 / CMP-01 / CVD-02 / SCAN-04"},
                "chamber_id": {"type": "string", "description": "腔室/工作台 ID，如 CH-B / PLATEN-2 / STAGE-1"},
                "window_hours": {
                    "type": ["integer", "null"],
                    "default": None,
                    "description": "显式覆盖回溯时间窗（小时）；留空时按 detection_source 自动选 24h 或 96h",
                },
                "lot_id": {"type": "string", "default": "", "description": "触发会诊的当前批次 ID"},
                "detection_source": {
                    "type": "string",
                    "enum": ["auto", "inline_aei", "cp_wat"],
                    "default": "auto",
                    "description": "异常检出源：inline_aei (24h) / cp_wat (96h) / auto",
                },
            },
            "required": ["step_id", "tool_id", "chamber_id"],
        },
    },
    {
        "name": "search_ocap_sop",
        "description": "混合检索（BM25 + 112维 SVD LSA RRF）刻蚀失控行动计划（OCAP）、首件放行标准与跨工序冲突仲裁 SOP（只读）。",
        "read_only": True,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词或故障机理描述"},
                "top_k": {"type": "integer", "default": 3, "description": "返回最大条目数"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "solve_etch_dispatch_cpsat",
        "description": "调用 Google OR-Tools CP-SAT 整数规划求解全导体刻蚀 6 腔室集群重排（含 Q-Time 限时排队、OHT 搬运、Seasoning 换线及 3 档负载）并与工厂规则派工 Greedy EDD 基线对比（只读）。",
        "read_only": True,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "quarantined_chamber": {
                    "type": ["string", "null"],
                    "description": "待停腔隔离检修的刻蚀腔室，如 ETCH-03:CH-B 或 null",
                },
                "down_duration_min": {"type": "integer", "default": 360, "description": "预计停腔检修分钟数"},
                "extra_constraints": {
                    "type": ["object", "null"],
                    "description": "结构化排产附加约束（pm_windows, temp_banned_chambers, priority_boost_lots）",
                },
                "wip_scenario_id": {
                    "type": "string",
                    "default": "default",
                    "description": "WIP 负载场景 ID：default (20批) / peak_congestion (24批) / dual_chamber_down (双腔并发停机)",
                },
            },
            "required": [],
        },
    },
    {
        "name": "commit_disposition_order",
        "description": "受控写操作门禁工具：校验单次有效 HITL approval_token 与乐观锁 expected_version 后正式签发停腔、扣批与改派工单。",
        "read_only": False,
        "annotations": {"readOnlyHint": False, "destructiveHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "incident_id": {"type": "string", "description": "会诊工单 ID"},
                "approval_token": {"type": "string", "description": "人类审批签发的单次有效服务端令牌"},
                "expected_version": {"type": "integer", "description": "乐观锁期望工单版本号"},
            },
            "required": ["incident_id", "approval_token", "expected_version"],
        },
    },
]


def list_mcp_tools() -> list[dict[str, Any]]:
    return [dict(item) for item in _MCP_TOOL_SCHEMAS]


class MCPInvalidParamsError(ValueError):
    """Raised when an MCP tool receives structurally invalid or out-of-type arguments."""


def _parse_strict_int(
    value: Any,
    field_name: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int:
    if value is None:
        parsed = int(default)
    elif isinstance(value, bool):
        raise MCPInvalidParamsError(f"Parameter '{field_name}' must be an integer, got boolean.")
    elif isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = int(value.strip())
        except ValueError as exc:
            raise MCPInvalidParamsError(f"Parameter '{field_name}' must be an integer, got {value!r}.") from exc
    else:
        raise MCPInvalidParamsError(f"Parameter '{field_name}' must be an integer, got {type(value).__name__}.")

    if min_value is not None and parsed < min_value:
        parsed = min_value
    if max_value is not None and parsed > max_value:
        parsed = max_value
    return parsed


def _validate_extra_constraints(raw: Any) -> dict[str, Any] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise MCPInvalidParamsError("Parameter 'extra_constraints' must be a JSON object or null.")

    normalized: dict[str, Any] = dict(raw)

    if "pm_windows" in raw and raw["pm_windows"] is not None:
        pm_list = raw["pm_windows"]
        if not isinstance(pm_list, list):
            raise MCPInvalidParamsError("Field 'extra_constraints.pm_windows' must be a list of objects.")
        if len(pm_list) > 64:
            raise MCPInvalidParamsError("Field 'extra_constraints.pm_windows' exceeds maximum length of 64.")
        clean_pms: list[dict[str, Any]] = []
        for idx, item in enumerate(pm_list):
            if not isinstance(item, dict):
                raise MCPInvalidParamsError(f"Field 'extra_constraints.pm_windows[{idx}]' must be an object.")
            entry = dict(item)
            if "chamber_id" in entry:
                if not isinstance(entry["chamber_id"], str) or not entry["chamber_id"].strip():
                    raise MCPInvalidParamsError(
                        f"Field 'extra_constraints.pm_windows[{idx}].chamber_id' must be a non-empty string."
                    )
            if "start_min" in entry:
                if entry["start_min"] is None:
                    raise MCPInvalidParamsError(
                        f"Field 'extra_constraints.pm_windows[{idx}].start_min' must be an integer, got null."
                    )
                entry["start_min"] = _parse_strict_int(
                    entry["start_min"],
                    f"extra_constraints.pm_windows[{idx}].start_min",
                    0,
                    min_value=0,
                    max_value=1440,
                )
            if "end_min" in entry:
                if entry["end_min"] is None:
                    raise MCPInvalidParamsError(
                        f"Field 'extra_constraints.pm_windows[{idx}].end_min' must be an integer, got null."
                    )
                entry["end_min"] = _parse_strict_int(
                    entry["end_min"],
                    f"extra_constraints.pm_windows[{idx}].end_min",
                    60,
                    min_value=0,
                    max_value=1440,
                )
            if "duration_min" in entry:
                if entry["duration_min"] is None:
                    raise MCPInvalidParamsError(
                        f"Field 'extra_constraints.pm_windows[{idx}].duration_min' must be an integer, got null."
                    )
                entry["duration_min"] = _parse_strict_int(
                    entry["duration_min"],
                    f"extra_constraints.pm_windows[{idx}].duration_min",
                    60,
                    min_value=1,
                    max_value=1440,
                )
            if "reason" in entry and entry["reason"] is not None and not isinstance(entry["reason"], str):
                raise MCPInvalidParamsError(
                    f"Field 'extra_constraints.pm_windows[{idx}].reason' must be a string."
                )
            clean_pms.append(entry)
        normalized["pm_windows"] = clean_pms

    if "temp_banned_chambers" in raw and raw["temp_banned_chambers"] is not None:
        banned = raw["temp_banned_chambers"]
        if not isinstance(banned, list):
            raise MCPInvalidParamsError("Field 'extra_constraints.temp_banned_chambers' must be a list of strings.")
        if len(banned) > 16:
            raise MCPInvalidParamsError("Field 'extra_constraints.temp_banned_chambers' exceeds maximum length of 16.")
        for idx, ch in enumerate(banned):
            if not isinstance(ch, str) or not ch.strip():
                raise MCPInvalidParamsError(
                    f"Field 'extra_constraints.temp_banned_chambers[{idx}]' must be a non-empty string."
                )

    if "priority_boost_lots" in raw and raw["priority_boost_lots"] is not None:
        boosts = raw["priority_boost_lots"]
        if not isinstance(boosts, list):
            raise MCPInvalidParamsError("Field 'extra_constraints.priority_boost_lots' must be a list of strings.")
        if len(boosts) > 64:
            raise MCPInvalidParamsError("Field 'extra_constraints.priority_boost_lots' exceeds maximum length of 64.")
        for idx, lot_id in enumerate(boosts):
            if not isinstance(lot_id, str) or not lot_id.strip():
                raise MCPInvalidParamsError(
                    f"Field 'extra_constraints.priority_boost_lots[{idx}]' must be a non-empty string."
                )

    if "down_duration_min" in raw and raw["down_duration_min"] is not None:
        normalized["down_duration_min"] = _parse_strict_int(
            raw["down_duration_min"],
            "extra_constraints.down_duration_min",
            0,
            min_value=0,
            max_value=1440,
        )
    return normalized


def call_mcp_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    allow_sealed_sim: bool = False,
    store: Any = None,
) -> dict[str, Any]:
    if arguments is not None and not isinstance(arguments, dict):
        raise MCPInvalidParamsError("Tool 'arguments' must be a JSON object.")
    args = arguments or {}
    if name == "calc_blast_radius":
        raw_win = args.get("window_hours")
        win_h: int | None = (
            None
            if raw_win is None
            else _parse_strict_int(raw_win, "window_hours", 24, min_value=0, max_value=720)
        )
        raw_src = args.get("detection_source")
        if raw_src is not None and not isinstance(raw_src, str):
            raise MCPInvalidParamsError("Parameter 'detection_source' must be a string.")
        return calc_blast_radius(
            step_id=str(args.get("step_id") or ""),
            tool_id=str(args.get("tool_id") or ""),
            chamber_id=str(args.get("chamber_id") or ""),
            window_hours=win_h,
            lot_id=str(args.get("lot_id") or ""),
            detection_source=str(raw_src or "auto"),
            allow_sealed_sim=bool(allow_sealed_sim),
            store=store,
        )
    if name == "search_ocap_sop":
        top_k = _parse_strict_int(args.get("top_k"), "top_k", 3, min_value=1, max_value=20)
        return search_ocap_sop(
            query=str(args.get("query") or ""),
            top_k=top_k,
        )
    if name == "solve_etch_dispatch_cpsat":
        q_raw = args.get("quarantined_chamber")
        if q_raw is not None and not isinstance(q_raw, str):
            raise MCPInvalidParamsError("Parameter 'quarantined_chamber' must be a string or null.")
        down_min = _parse_strict_int(args.get("down_duration_min"), "down_duration_min", 360, min_value=0, max_value=1440)
        extra_c = _validate_extra_constraints(args.get("extra_constraints"))
        return solve_etch_dispatch_cpsat(
            quarantined_chamber=q_raw,
            down_duration_min=down_min,
            extra_constraints=extra_c,
            wip_scenario_id=str(args.get("wip_scenario_id") or "default"),
        )
    if name == "commit_disposition_order":
        exp_ver = _parse_strict_int(args.get("expected_version"), "expected_version", 0)
        return commit_disposition_order(
            incident_id=str(args.get("incident_id") or ""),
            approval_token=str(args.get("approval_token") or ""),
            expected_version=exp_ver,
            verifier_cb=args.get("verifier_cb"),
        )
    return {
        "ok": False,
        "code": "unknown_tool",
        "status_code": 404,
        "reason": f"Unknown MCP tool '{name}'.",
    }


def handle_mcp_jsonrpc(payload: dict[str, Any], *, store: Any = None) -> dict[str, Any]:
    """Standard JSON-RPC 2.0 MCP endpoint supporting initialize, tools/list, and tools/call."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") not in (None, "2.0"):
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request payload."},
        }

    req_id = payload.get("id")
    method = payload.get("method")
    if not isinstance(method, str) or not method.strip():
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request: 'method' must be a non-empty string."},
        }

    raw_params = payload.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: 'params' must be a JSON object."},
        }
    params = raw_params or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "fab-dispatch-mcp", "version": "1.0.0"},
            },
        }

    if method in ("notifications/initialized", "ping"):
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": list_mcp_tools()},
        }

    if method == "tools/call":
        raw_name = params.get("name")
        tool_name = raw_name.strip() if isinstance(raw_name, str) else ""
        valid_names = {t["name"] for t in _MCP_TOOL_SCHEMAS}
        if tool_name not in valid_names:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown MCP tool: '{tool_name}'"},
            }
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool 'arguments' must be a JSON object."},
            }
        # Strip any untrusted internal-only parameter injection attempt from external JSON-RPC transport
        safe_args = {k: v for k, v in (raw_args or {}).items() if k not in {"verifier_cb", "allow_sealed_sim", "store"}}
        try:
            result_obj = call_mcp_tool(tool_name, safe_args, allow_sealed_sim=False, store=store)
        except MCPInvalidParamsError as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32603, "message": f"MCP tool execution error: {type(exc).__name__}"},
            }
        if not bool(result_obj.get("ok", True)) and result_obj.get("code") == "blind_box_sealed":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32003,
                    "message": f"403 blind_box_sealed: {result_obj.get('reason') or 'Blind-box scenario is still sealed.'}",
                    "data": {
                        "status": 403,
                        "code": "blind_box_sealed",
                        "sim_id": result_obj.get("sim_id"),
                        "lot_id": result_obj.get("lot_id"),
                        "reason": result_obj.get("reason"),
                    },
                },
            }
        is_err = not bool(result_obj.get("ok", True))
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result_obj, ensure_ascii=False),
                    }
                ],
                "structuredContent": result_obj,
                "isError": is_err,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: '{method}'"},
    }


# Lazy conditional FastMCP instance exposure on Python >= 3.10 when `mcp` SDK is installed
_MCP_APP_LOCK = threading.Lock()
_MCP_APP_INITIALIZED = False
_MCP_APP_INSTANCE: Any = None


def get_fastmcp_app() -> Any:
    """Lazily initialize the optional official FastMCP server instance to save cold-start RSS."""
    global _MCP_APP_INITIALIZED, _MCP_APP_INSTANCE
    if _MCP_APP_INITIALIZED:
        return _MCP_APP_INSTANCE
    with _MCP_APP_LOCK:
        if _MCP_APP_INITIALIZED:
            return _MCP_APP_INSTANCE
        if sys.version_info >= (3, 10):
            try:
                from mcp.server.fastmcp import FastMCP  # type: ignore

                instance = FastMCP("fab-dispatch-mcp")

                @instance.tool()
                def mcp_calc_blast_radius(
                    step_id: str,
                    tool_id: str,
                    chamber_id: str,
                    window_hours: int | None = None,
                    lot_id: str = "",
                    detection_source: str = "auto",
                ) -> dict[str, Any]:
                    return calc_blast_radius(
                        step_id=step_id,
                        tool_id=tool_id,
                        chamber_id=chamber_id,
                        window_hours=window_hours,
                        lot_id=lot_id,
                        detection_source=detection_source,
                    )

                @instance.tool()
                def mcp_search_ocap_sop(query: str, top_k: int = 3) -> dict[str, Any]:
                    return search_ocap_sop(query=query, top_k=top_k)

                @instance.tool()
                def mcp_solve_etch_dispatch_cpsat(
                    quarantined_chamber: str | None = None,
                    down_duration_min: int = 360,
                    extra_constraints: dict[str, Any] | None = None,
                    wip_scenario_id: str = "default",
                ) -> dict[str, Any]:
                    return solve_etch_dispatch_cpsat(
                        quarantined_chamber=quarantined_chamber,
                        down_duration_min=down_duration_min,
                        extra_constraints=extra_constraints,
                        wip_scenario_id=wip_scenario_id,
                    )

                @instance.tool()
                def mcp_commit_disposition_order(
                    incident_id: str,
                    approval_token: str,
                    expected_version: int,
                ) -> dict[str, Any]:
                    return commit_disposition_order(
                        incident_id=incident_id,
                        approval_token=approval_token,
                        expected_version=expected_version,
                    )

                _MCP_APP_INSTANCE = instance
            except ImportError:
                _MCP_APP_INSTANCE = None
        _MCP_APP_INITIALIZED = True
        return _MCP_APP_INSTANCE


def __getattr__(name: str) -> Any:
    if name in {"mcp_app", "mcp"}:
        return get_fastmcp_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
