from __future__ import annotations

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
_MCP_EPHEMERAL_SECRET = os.environ.get("SUPERVISOR_APPROVER_KEY", "") or secrets.token_hex(32)
# Maps (incident_id, expected_version) -> single-use token digest; also tracks consumed tokens
_ISSUED_TOKENS: dict[tuple[str, int], str] = {}
_CONSUMED_TOKENS: set[str] = set()


def issue_mcp_approval_token(incident_id: str, expected_version: int) -> str:
    """Issue and register a single-use server-side HITL approval token for an incident version."""
    if not incident_id or int(expected_version) < 1:
        raise ValueError("incident_id must be non-empty and expected_version >= 1.")
    nonce = secrets.token_urlsafe(18)
    msg = f"{incident_id}:{int(expected_version)}:{nonce}".encode("utf-8")
    sig = hmac.new(_MCP_EPHEMERAL_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    token = f"hitl_{nonce}_{sig}"
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _TOKEN_LOCK:
        _ISSUED_TOKENS[(incident_id, int(expected_version))] = digest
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


def calc_blast_radius(
    step_id: str,
    tool_id: str,
    chamber_id: str,
    window_hours: int = 24,
    lot_id: str = "",
) -> dict[str, Any]:
    """Read-only MCP tool: retrieve lots/wafers processed on suspected (tool, chamber) within window."""
    t_norm, c_norm = _normalize_tool_chamber(tool_id, chamber_id)
    s_norm = (step_id or "").strip().upper()
    win_h = float(window_hours)

    if not t_norm or not c_norm or win_h <= 0:
        return {
            "ok": True,
            "evidence_id": "MCP:HOLD-01",
            "step_id": s_norm,
            "tool_id": t_norm,
            "chamber_id": c_norm,
            "window_hours": window_hours,
            "affected_lot_count": 0,
            "affected_wafer_count": 0,
            "hold_lots": [],
        }

    from app.dispatch.etch_cpsat import load_wip_data

    wip_data = load_wip_data()
    history = wip_data.get("mes_trackout_history", [])

    hold_lots: list[dict[str, Any]] = []
    seen_lots: set[str] = set()

    for row in history:
        if row["tool_id"].upper() != t_norm or row["chamber_id"].upper() != c_norm:
            continue
        if float(row["hours_ago"]) > win_h:
            continue
        lid = row["lot_id"]
        seen_lots.add(lid.upper())
        hold_lots.append(
            {
                "lot_id": lid,
                "wafer_count": int(row["wafer_count"]),
                "step_id": s_norm or row["step_id"],
                "tool_id": t_norm,
                "chamber_id": c_norm,
                "hours_ago": float(row["hours_ago"]),
                "priority": row.get("priority", "Normal"),
                "current_stage": row.get("downstream_step", "POST_ETCH_INSP"),
                "hold_reason": f"{t_norm}:{c_norm} 过去 {int(win_h)}h 异常波及窗内过站批次",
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
                "wafer_count": 25,
                "step_id": s_norm or hold_lots[0]["step_id"],
                "tool_id": t_norm,
                "chamber_id": c_norm,
                "hours_ago": 0.5,
                "priority": "Hot",
                "current_stage": "INLINE_YIELD_HOLD",
                "hold_reason": f"触发异常会诊首发现场批次（{t_norm}:{c_norm}）",
                "recommended_action": "HOLD_FOR_METROLOGY_INSPECTION",
            },
        )

    hold_lots.sort(key=lambda item: item["hours_ago"])
    total_wafers = sum(int(item["wafer_count"]) for item in hold_lots)

    return {
        "ok": True,
        "evidence_id": "MCP:HOLD-01",
        "step_id": s_norm,
        "tool_id": t_norm,
        "chamber_id": c_norm,
        "window_hours": window_hours,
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
            _CONSUMED_TOKENS.add(replay_key)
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
            _CONSUMED_TOKENS.add(replay_key)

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
        "description": "检索指定异常机台腔室在过去时间窗内受污染波及的在制批次与晶圆片数，生成建议 Hold Lot 围堵清单（只读）。",
        "read_only": True,
        "annotations": {"readOnlyHint": True, "destructiveHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_id": {"type": "string", "description": "工艺步骤 ID，如 ETCH_MAIN"},
                "tool_id": {"type": "string", "description": "设备 ID，如 ETCH-03"},
                "chamber_id": {"type": "string", "description": "腔室 ID，如 CH-B"},
                "window_hours": {"type": "integer", "default": 24, "description": "回溯时间窗（小时）"},
                "lot_id": {"type": "string", "default": "", "description": "触发会诊的当前批次 ID"},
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
        "description": "调用 Google OR-Tools CP-SAT 整数规划求解刻蚀 6 腔室集群动态重排甘特图与原地排队基线 KPI 对比（只读）。",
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
                "wip_scenario_id": {"type": "string", "default": "default", "description": "WIP 队列场景 ID"},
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


def call_mcp_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    args = arguments or {}
    if name == "calc_blast_radius":
        return calc_blast_radius(
            step_id=str(args.get("step_id", "")),
            tool_id=str(args.get("tool_id", "")),
            chamber_id=str(args.get("chamber_id", "")),
            window_hours=int(args.get("window_hours", 24)),
            lot_id=str(args.get("lot_id", "")),
        )
    if name == "search_ocap_sop":
        return search_ocap_sop(
            query=str(args.get("query", "")),
            top_k=int(args.get("top_k", 3)),
        )
    if name == "solve_etch_dispatch_cpsat":
        return solve_etch_dispatch_cpsat(
            quarantined_chamber=args.get("quarantined_chamber"),
            down_duration_min=int(args.get("down_duration_min", 360)),
            extra_constraints=args.get("extra_constraints"),
            wip_scenario_id=str(args.get("wip_scenario_id", "default")),
        )
    if name == "commit_disposition_order":
        return commit_disposition_order(
            incident_id=str(args.get("incident_id", "")),
            approval_token=str(args.get("approval_token", "")),
            expected_version=int(args.get("expected_version", 0)),
            verifier_cb=args.get("verifier_cb"),
        )
    return {
        "ok": False,
        "code": "unknown_tool",
        "status_code": 404,
        "reason": f"Unknown MCP tool '{name}'.",
    }


def handle_mcp_jsonrpc(payload: dict[str, Any]) -> dict[str, Any]:
    """Standard JSON-RPC 2.0 MCP endpoint supporting initialize, tools/list, and tools/call."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") not in (None, "2.0"):
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id") if isinstance(payload, dict) else None,
            "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request payload."},
        }

    req_id = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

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
        tool_name = str(params.get("name") or "")
        valid_names = {t["name"] for t in _MCP_TOOL_SCHEMAS}
        if tool_name not in valid_names:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown MCP tool: '{tool_name}'"},
            }
        raw_args = params.get("arguments") or {}
        if not isinstance(raw_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Tool 'arguments' must be a JSON object."},
            }
        # Strip any untrusted callable injection attempt from external JSON-RPC transport
        safe_args = {k: v for k, v in raw_args.items() if k != "verifier_cb"}
        result_obj = call_mcp_tool(tool_name, safe_args)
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
                    window_hours: int = 24,
                    lot_id: str = "",
                ) -> dict[str, Any]:
                    return calc_blast_radius(
                        step_id=step_id,
                        tool_id=tool_id,
                        chamber_id=chamber_id,
                        window_hours=window_hours,
                        lot_id=lot_id,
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
