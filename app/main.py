from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any, AsyncIterator, Dict, Optional
import uuid

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from app.a2a.client import close_shared_http_clients
from app.a2a.protocol import build_supervisor_agent_card, format_sse_data
from app.bff_proxy import _format_byte_limit, _read_bounded_body, close_bff_http_clients, router as bff_proxy_router
from app.config import (
    BASE_DIR,
    get_memory_telemetry,
    get_process_rss_mb,
    get_settings,
    reclaim_cold_working_set,
)
from app.db.sqlite_store import (
    IncidentAlreadyFinalizedError,
    IncidentStateNotAllowedError,
    OptimisticLockError,
    SQLiteSupervisorStore,
    VALID_INCIDENT_STATUS_FILTERS,
    get_sqlite_store,
    is_schedule_infeasible,
)
from app.security import (
    enforce_demo_delete_guard,
    evaluate_custom_fixtures_safety,
    evaluate_input_safety,
    get_auth_mode_info,
    require_min_role,
)
from app.session_trace import (
    SCHEMA_VERSION as SESSION_TRACE_SCHEMA_VERSION,
    build_bad_case_replay_bundle,
    compute_session_stats,
    get_session_trace_store,
    is_valid_trace_identifier,
)
from app.spill import get_spill_store, is_valid_spill_identifier
from app.supervisor.graph import (
    bridge_call_mcp_tool,
    bridge_commit_disposition_with_token,
    bridge_compile_nl_constraint,
    bridge_handle_mcp_jsonrpc,
    bridge_list_mcp_tools,
    resolve_transport,
    stream_supervisor_incident,
)

VALID_REJECT_CATEGORIES = {
    "wrong_arbitration",
    "missed_secondary_root",
    "unrealistic_schedule",
    "hallucinated_citation",
}
VALID_TRANSPORT_MODES = frozenset({"snapshot", "live"})
VALID_DETECTION_SOURCES = frozenset({"auto", "inline_aei", "cp_wat"})


def _normalize_optional_transport_mode(transport_mode: Optional[str]) -> Optional[str]:
    if transport_mode is None:
        return None
    norm = transport_mode.strip().lower()
    if not norm:
        return None
    if norm not in VALID_TRANSPORT_MODES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_transport_mode",
                "allowed": sorted(VALID_TRANSPORT_MODES),
                "reason": f"不支持的传输模式 '{transport_mode}'，允许值：{', '.join(sorted(VALID_TRANSPORT_MODES))}",
            },
        )
    return norm


def _normalize_detection_source(detection_source: Optional[str]) -> str:
    norm = (detection_source or "auto").strip().lower()
    if not norm:
        return "auto"
    if norm not in VALID_DETECTION_SOURCES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_detection_source",
                "allowed": sorted(VALID_DETECTION_SOURCES),
                "reason": f"不支持的检出口径 '{detection_source}'，允许值：{', '.join(sorted(VALID_DETECTION_SOURCES))}",
            },
        )
    return norm


class IncidentStreamRequest(BaseModel):
    scenario_id: str = Field(default="SCEN-01", max_length=64)
    transport_mode: Optional[str] = Field(default=None, max_length=32)
    question: str = Field(default="", max_length=4000)
    force_deep: bool = False
    wip_scenario_id: str = Field(default="default", max_length=64)
    detection_source: str = Field(default="auto", max_length=32)
    custom_fixtures: Optional[Dict[str, Dict[str, Any]]] = None


class ConstraintUpdateRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=2000)
    expected_version: int = Field(..., ge=1)
    wip_scenario_id: Optional[str] = Field(default=None, max_length=64)


class DispatchPreviewRequest(BaseModel):
    quarantined_chamber: Optional[str] = Field(default=None, max_length=64)
    down_duration_min: int = Field(default=360, ge=0, le=1440)
    extra_constraints: Optional[Dict[str, Any]] = None
    wip_scenario_id: str = Field(default="default", max_length=64)


class ApproveDispositionRequest(BaseModel):
    decision: str = Field(..., max_length=32)
    expected_version: int = Field(..., ge=1)
    reviewer_note: str = Field(default="", max_length=2000)
    reject_category: Optional[str] = Field(default=None, max_length=64)


class StoragePruneRequest(BaseModel):
    keep_recent_incidents: int = Field(default=100, ge=5, le=2000)
    max_audit_events: int = Field(default=1000, ge=50, le=20000)
    dry_run: bool = False


class _BoundedJsonBodyMiddleware:
    """Pure ASGI body-size cap for all non-proxy JSON mutation routes (protects 2GB ECS from OOM)."""

    _MUTATING_METHODS = {"POST", "PUT", "PATCH"}

    def __init__(self, asgi_app: Any) -> None:
        self.app = asgi_app

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "").upper()
        path = str(scope.get("path") or "")
        # BFF proxy routes (/api/yms/*, /api/fdc/*) enforce their own streaming proxy cap.
        if (
            method not in self._MUTATING_METHODS
            or path.startswith("/api/yms/")
            or path.startswith("/api/fdc/")
        ):
            await self.app(scope, receive, send)
            return

        max_bytes = int(get_settings().max_json_body_bytes)
        limit_label = _format_byte_limit(max_bytes)

        async def _send_413() -> None:
            msg = f"请求体超过服务端 JSON 安全上限（{limit_label}），请精简后重试。"
            resp = JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "payload_too_large",
                        "max_bytes": max_bytes,
                        "message": msg,
                        "reason": msg,
                    }
                },
            )
            await resp(scope, receive, send)

        for k, v in scope.get("headers") or ():
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("latin-1").strip()) > max_bytes:
                        await _send_413()
                        return
                except ValueError:
                    pass
                break

        buf = bytearray()
        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return
            if msg_type != "http.request":
                continue
            chunk = message.get("body") or b""
            if chunk:
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    await _send_413()
                    return
            if not message.get("more_body", False):
                break

        payload_bytes = bytes(buf)
        sent_body = False

        async def _replay_receive() -> Dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": payload_bytes, "more_body": False}
            return await receive()

        await self.app(scope, _replay_receive, send)


async def _read_bounded_json_dict(
    request: Request,
    *,
    max_bytes: int,
    allow_empty: bool = False,
) -> Dict[str, Any]:
    """Read and parse a JSON object request body with a strict byte ceiling to protect 2GB ECS from OOM."""
    raw_bytes = await _read_bounded_body(
        request,
        max_bytes=max_bytes,
        scope_label="服务端 JSON",
    )
    if not raw_bytes.strip():
        if allow_empty:
            return {}
        raise HTTPException(
            status_code=422,
            detail={"code": "empty_json_body", "reason": "请求体不能为空，请传入合法 JSON 对象。"},
        )
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_json_body", "reason": f"请求体不是合法 JSON：{exc}"},
        ) from exc
    if not isinstance(parsed, dict):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_json_object", "reason": "请求体必须是 JSON 对象。"},
        )
    return parsed


@asynccontextmanager
async def _lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
    cfg = get_settings()
    get_sqlite_store(cfg.supervisor_db_path)
    reclaim_cold_working_set(60.0)
    yield
    from app.sim.coupled_injector import close_sim_http_clients

    await close_sim_http_clients()
    await close_bff_http_clients()
    await close_shared_http_clients()


app = FastAPI(
    title="Semiconductor Fab Multi-Agent Supervisor",
    version="1.0.0",
    description="Multi-Agent Conflict Arbitration, Blast-Radius Containment & OR-Tools CP-SAT Dispatch Orchestrator",
    lifespan=_lifespan,
)

app.add_middleware(_BoundedJsonBodyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _check_cpsat_ready() -> bool:
    """Check OR-Tools CP-SAT availability without eagerly loading C++ binaries into RSS."""
    if "ortools.sat.python.cp_model" in sys.modules:
        return True
    try:
        spec = importlib.util.find_spec("ortools")
        if spec is None or not spec.submodule_search_locations:
            return False
        for loc in spec.submodule_search_locations:
            base = Path(loc) / "sat" / "python"
            if (base / "cp_model.py").is_file() or any(base.glob("cp_model.*")):
                return True
        return False
    except Exception:
        return False


def _check_ocap_kb_ready() -> bool:
    cfg = get_settings()
    if cfg.ocap_kb_path.is_file():
        return True
    try:
        importlib.import_module("app.rag.ocap_retriever")
        return True
    except Exception:
        return False


def _trace_id_from_request(request: Request) -> str:
    incoming = (request.headers.get("X-Trace-ID") or "").strip()
    return incoming if incoming else f"tr-{uuid.uuid4().hex[:12]}"


# ---------------- Core Health & A2A Discovery Endpoints ----------------


@app.get("/health")
async def get_health() -> Dict[str, Any]:
    cfg = get_settings()
    store = get_sqlite_store(cfg.supervisor_db_path)
    mem = get_memory_telemetry(
        rss_budget_mb=cfg.rss_budget_mb,
        container_mem_limit_mb=cfg.container_mem_limit_mb,
    )
    return {
        "status": "ok",
        "transport_mode": cfg.transport_mode,
        "auth_mode": get_auth_mode_info(cfg),
        "sqlite_ready": await asyncio.to_thread(store.ping),
        "cpsat_ready": _check_cpsat_ready(),
        "ocap_kb_ready": _check_ocap_kb_ready(),
        "rss_mb": mem["rss_mb"],
        "cgroup_current_mb": mem["cgroup_current_mb"],
        "memory": mem,
    }


@app.get("/health/ready")
async def get_health_ready() -> JSONResponse:
    """Strict JSON readiness probe for Nginx/K8s/automated smoke checks (never falls through to SPA HTML)."""
    cfg = get_settings()
    store = get_sqlite_store(cfg.supervisor_db_path)
    sqlite_ready = bool(await asyncio.to_thread(store.ping))
    cpsat_ready = bool(_check_cpsat_ready())
    ocap_kb_ready = bool(_check_ocap_kb_ready())
    ready = sqlite_ready and cpsat_ready and ocap_kb_ready
    mem = get_memory_telemetry(
        rss_budget_mb=cfg.rss_budget_mb,
        container_mem_limit_mb=cfg.container_mem_limit_mb,
    )
    payload = {
        "status": "ready" if ready else "not_ready",
        "ready": ready,
        "service": "semiconductor-fab-supervisor",
        "transport_mode": cfg.transport_mode,
        "checks": {
            "sqlite_ready": sqlite_ready,
            "cpsat_ready": cpsat_ready,
            "ocap_kb_ready": ocap_kb_ready,
        },
        "rss_mb": mem["rss_mb"],
        "cgroup_current_mb": mem["cgroup_current_mb"],
    }
    return JSONResponse(status_code=200 if ready else 503, content=payload)


@app.get("/.well-known/agent.json")
async def get_agent_card() -> Dict[str, Any]:
    return build_supervisor_agent_card()


class SimInjectRequest(BaseModel):
    template_id: str = Field(..., min_length=3, max_length=64)
    target_chamber: Optional[str] = Field(default=None, max_length=64)
    confounder_chamber: Optional[str] = Field(default=None, max_length=64)
    alpha: Optional[float] = Field(default=None, ge=0.0, le=2.5)
    affected_lot_count: int = Field(default=4, ge=2, le=8)
    seed: Optional[int] = Field(default=None, ge=1, le=99999999)
    blind_mode: Optional[bool] = None


@app.get("/api/supervisor/scenarios")
async def list_scenarios(transport_mode: Optional[str] = Query(default=None)) -> Dict[str, Any]:
    cfg = get_settings()
    store = get_sqlite_store(cfg.supervisor_db_path)
    norm_transport_mode = _normalize_optional_transport_mode(transport_mode)
    transport = resolve_transport(transport_mode=norm_transport_mode, settings=cfg)
    sim_rows = await asyncio.to_thread(store.list_sim_scenarios_summary)
    sim_summaries = []
    for s in sim_rows:
        prov = s.get("provenance") or {}
        is_sealed = bool(prov.get("blind_sealed"))
        sim_summaries.append(
            {
                "scenario_id": s["sim_id"],
                "featured": True,
                "is_simulated": True,
                "blind_sealed": is_sealed,
                "transport_required": "live",
                "template_id": "blind_sealed" if is_sealed else s["template_id"],
                "category": "blind_sealed" if is_sealed else s["category"],
                "title": s["title"],
                "description": s["description"],
                "lot_id": s["lot_id"],
                "wafer_id": s["wafer_id"],
                "fdc_wafer_map": {} if is_sealed else dict(s.get("fdc_wafer_map") or {}),
                "provenance": {"blind_sealed": True, "seed": prov.get("seed")} if is_sealed else prov,
                "created_at": s.get("created_at"),
            }
        )
    return {
        "transport_mode": transport.mode,
        "scenarios": sim_summaries + transport.list_scenarios(),
    }


@app.get("/api/supervisor/wip-scenarios")
async def get_wip_scenarios() -> Dict[str, Any]:
    from app.dispatch.etch_cpsat import list_wip_scenarios

    return {"scenarios": list_wip_scenarios()}


@app.post("/api/supervisor/dispatch/preview")
async def preview_dispatch_schedule(body: DispatchPreviewRequest) -> Dict[str, Any]:
    from app.mcp_server.fab_dispatch_mcp import MCPInvalidParamsError, _validate_extra_constraints

    try:
        validated_constraints = _validate_extra_constraints(body.extra_constraints)
    except MCPInvalidParamsError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_extra_constraints",
                "violated_rule": "dispatch_preview_schema",
                "reason": f"排程预览附加约束参数结构不合法：{exc}",
            },
        ) from exc

    q_ch = body.quarantined_chamber
    try:
        sched = await asyncio.to_thread(
            bridge_call_mcp_tool,
            "solve_etch_dispatch_cpsat",
            {
                "quarantined_chamber": q_ch,
                "down_duration_min": int(body.down_duration_min) if q_ch else 0,
                "extra_constraints": validated_constraints,
                "wip_scenario_id": (body.wip_scenario_id or "default").strip() or "default",
            },
        )
    except MCPInvalidParamsError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_extra_constraints",
                "violated_rule": "dispatch_preview_schema",
                "reason": f"排程预览附加约束参数结构不合法：{exc}",
            },
        ) from exc
    if not q_ch:
        sched["quarantined_chamber"] = None
    reclaim_cold_working_set(60.0)
    return {
        "ok": bool(sched.get("ok", True)),
        "schedule": sched,
    }


@app.get("/api/supervisor/mesh")
async def get_agent_mesh(
    request: Request,
    transport_mode: Optional[str] = Query(default=None),
    probe: bool = Query(default=False),
) -> Dict[str, Any]:
    cfg = get_settings()
    trace_id = _trace_id_from_request(request)
    norm_transport_mode = _normalize_optional_transport_mode(transport_mode)
    transport = resolve_transport(transport_mode=norm_transport_mode, settings=cfg)

    mesh_cfg: Dict[str, Any] = {}
    if cfg.agent_mesh_path.is_file():
        try:
            mesh_cfg = json.loads(cfg.agent_mesh_path.read_text(encoding="utf-8"))
        except Exception:
            mesh_cfg = {}

    raw_agents = list(mesh_cfg.get("agents") or [])

    async def _resolve_agent_entry(ag: Dict[str, Any]) -> Dict[str, Any]:
        entry = dict(ag)
        aid = str(entry.get("agent_id") or "")
        if aid == "dispatch-agent":
            entry["status"] = "online_inprocess"
            return entry
        if transport.mode == "live" or probe:
            card = await transport.get_agent_card(aid, trace_id=trace_id)
            status = str(card.get("status") or "unreachable")
            entry["status"] = status
            if status == "online":
                entry["online"] = True
                entry["agent_card"] = card
            elif status == "ready_snapshot":
                entry["online"] = False
            else:
                entry["online"] = False
                if card.get("error"):
                    entry["probe_error"] = str(card["error"])
                elif card.get("http_status") is not None:
                    entry["probe_error"] = f"HTTP {card['http_status']}"
            return entry
        entry["status"] = "ready_snapshot"
        entry["online"] = False
        return entry

    agents_out = list(await asyncio.gather(*(_resolve_agent_entry(ag) for ag in raw_agents)))

    return {
        "platform_name": mesh_cfg.get("platform_name", "Semiconductor Fab Multi-Agent Supervisor"),
        "transport_mode": transport.mode,
        "supervisor": mesh_cfg.get("supervisor") or build_supervisor_agent_card(),
        "agents": agents_out,
        "mcp_tools": bridge_list_mcp_tools(),
    }


# ---------------- Supervisor Streaming Consultation & Incident APIs ----------------


@app.post("/api/supervisor/incidents/stream")
async def stream_incident_consultation(request: Request) -> StreamingResponse:
    cfg = get_settings()
    raw_payload = await _read_bounded_json_dict(
        request,
        max_bytes=cfg.max_json_body_bytes,
        allow_empty=True,
    )
    try:
        body = IncidentStreamRequest.model_validate(raw_payload)
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_incident_stream_request", "errors": exc.errors()},
        ) from exc
    normalized_transport_mode = _normalize_optional_transport_mode(body.transport_mode)
    normalized_detection_source = _normalize_detection_source(body.detection_source)
    trace_id = _trace_id_from_request(request)
    store = get_sqlite_store(cfg.supervisor_db_path)

    # Deterministic pre-LLM guardrail on untrusted question field
    safety = evaluate_input_safety(body.question)
    if not safety["safe"]:
        audit_role = (request.headers.get("X-Role") or "").strip().lower() or (
            "viewer" if cfg.supervisor_approver_key else "approver"
        )
        await asyncio.to_thread(
            store.record_audit_event,
            actor_role=audit_role,
            action="blocked_unsafe_triage_question",
            detail={"question": safety["sanitized"], "code": safety["code"], "reason": safety["reason"]},
            trace_id=trace_id,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": safety["code"],
                "violated_rule": safety["violated_rule"],
                "injection_flags": safety["injection_flags"],
                "reason": safety["reason"],
            },
        )

    # Guard untrusted custom_fixtures against viewer/unauthenticated abuse and indirect LLM prompt injection
    if body.custom_fixtures is not None:
        fixture_role = require_min_role(request, min_role="approver", settings=cfg)
        fixture_safety = evaluate_custom_fixtures_safety(body.custom_fixtures)
        if not fixture_safety["safe"]:
            await asyncio.to_thread(
                store.record_audit_event,
                actor_role=fixture_role,
                action="blocked_unsafe_custom_fixtures",
                detail={
                    "scenario_id": str(body.scenario_id or "")[:64],
                    "field_path": fixture_safety.get("field_path", ""),
                    "code": fixture_safety["code"],
                    "reason": fixture_safety["reason"],
                },
                trace_id=trace_id,
            )
            raise HTTPException(
                status_code=422,
                detail={
                    "code": fixture_safety["code"],
                    "violated_rule": fixture_safety.get("violated_rule") or "prompt_or_sql_injection",
                    "injection_flags": fixture_safety.get("injection_flags") or [],
                    "reason": fixture_safety["reason"],
                },
            )

    raw_scenario_id = str(body.scenario_id or "").strip()
    is_sim_scenario = raw_scenario_id.upper().startswith("SIM-")
    normalized_scenario_id = raw_scenario_id.upper() if is_sim_scenario else raw_scenario_id
    if is_sim_scenario:
        sim_rec = await asyncio.to_thread(store.get_sim_scenario, normalized_scenario_id)
        if sim_rec is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "sim_scenario_not_found",
                    "reason": f"Simulation scenario '{body.scenario_id}' does not exist or was cleared.",
                },
            )
        normalized_scenario_id = str(sim_rec.get("sim_id") or normalized_scenario_id).strip().upper()
        if bool((sim_rec.get("provenance") or {}).get("blind_sealed")) and body.custom_fixtures is not None:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "blind_box_custom_fixtures_forbidden",
                    "sim_id": normalized_scenario_id,
                    "reason": f"盲盒场景 {normalized_scenario_id} 严禁注入自定义夹具（custom_fixtures）绕过真实 Live 联合仲裁。",
                },
            )
        effective_mode_override = "live" if body.custom_fixtures is None else normalized_transport_mode
        transport = resolve_transport(
            transport_mode=effective_mode_override,
            custom_fixtures=body.custom_fixtures,
            settings=cfg,
        )
    else:
        transport = resolve_transport(
            transport_mode=normalized_transport_mode,
            custom_fixtures=body.custom_fixtures,
            settings=cfg,
        )
        if transport.mode == "snapshot" and transport.get_scenario(normalized_scenario_id) is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "code": "scenario_not_found",
                    "reason": f"Scenario '{body.scenario_id}' does not exist in snapshot catalog.",
                },
            )

    async def _sse_generator() -> AsyncIterator[str]:
        try:
            async for ev in stream_supervisor_incident(
                scenario_id=normalized_scenario_id,
                transport_mode=transport.mode,
                question=safety["sanitized"],
                force_deep=body.force_deep,
                wip_scenario_id=body.wip_scenario_id,
                detection_source=normalized_detection_source,
                transport=transport,
                store=store,
                settings=cfg,
                trace_id=trace_id,
                is_disconnected=request.is_disconnected,
            ):
                if await request.is_disconnected():
                    break
                yield format_sse_data(ev)
        except (asyncio.CancelledError, GeneratorExit):
            # Client disconnected mid-stream; propagate so inner runner task cancels cleanly.
            raise

    return StreamingResponse(
        _sse_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Trace-ID": trace_id,
        },
    )


@app.get("/api/supervisor/incidents")
async def list_incidents(
    limit: int = Query(default=50, ge=1, le=200),
    summary: bool = Query(default=False),
    status: Optional[str] = Query(default=None, max_length=40),
    scenario_id: Optional[str] = Query(default=None, max_length=64),
    is_simulated: Optional[bool] = Query(default=None),
    q: Optional[str] = Query(default=None, max_length=64),
) -> Dict[str, Any]:
    norm_status: Optional[str] = None
    raw_status = (status or "").strip().lower()
    if raw_status and raw_status != "all":
        if raw_status not in VALID_INCIDENT_STATUS_FILTERS:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "invalid_status_filter",
                    "allowed": sorted(VALID_INCIDENT_STATUS_FILTERS),
                    "reason": f"不支持的工单状态过滤值 '{status}'，允许值：{', '.join(sorted(VALID_INCIDENT_STATUS_FILTERS))}",
                },
            )
        norm_status = raw_status

    norm_scenario = (scenario_id or "").strip().upper() or None
    norm_q = (q or "").strip() or None

    store = get_sqlite_store()

    def _query_incidents() -> tuple[int, list[Dict[str, Any]], Dict[str, Any]]:
        total = store.count_incidents(
            status=norm_status,
            scenario_id=norm_scenario,
            is_simulated=is_simulated,
            q=norm_q,
        )
        if summary:
            rows = store.list_incidents_summary(
                limit=limit,
                status=norm_status,
                scenario_id=norm_scenario,
                is_simulated=is_simulated,
                q=norm_q,
            )
        else:
            rows = store.list_incidents(
                limit=limit,
                status=norm_status,
                scenario_id=norm_scenario,
                is_simulated=is_simulated,
                q=norm_q,
            )
        ledger = store.get_incidents_ledger_summary()
        return total, rows, ledger

    total_matched, items, ledger_summary = await asyncio.to_thread(_query_incidents)
    return {
        "incidents": items,
        "total_matched": total_matched,
        "ledger_summary": ledger_summary,
        "filters": {
            "status": norm_status,
            "scenario_id": norm_scenario,
            "is_simulated": is_simulated,
            "q": norm_q,
        },
    }


@app.get("/api/supervisor/incidents/{incident_id}")
async def get_incident_detail(incident_id: str) -> Dict[str, Any]:
    store = get_sqlite_store()
    rec = await asyncio.to_thread(store.get_incident, incident_id)
    if rec is None:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})
    return rec


def _get_trace_store_for_cfg(cfg: Any) -> Any:
    return get_session_trace_store(
        cfg.session_trace_dir,
        ttl_seconds=cfg.session_trace_ttl_sec,
        max_total_bytes=cfg.session_trace_max_total_bytes,
    )


async def _append_incident_trace_event_safe(
    cfg: Any,
    *,
    incident_id: str,
    event_type: str,
    payload: Dict[str, Any],
    trace_id: str = "",
) -> None:
    if not getattr(cfg, "session_trace_enabled", True):
        return
    if not is_valid_trace_identifier(incident_id):
        return
    try:
        tstore = _get_trace_store_for_cfg(cfg)
        await asyncio.to_thread(
            tstore.append_event,
            incident_id=incident_id,
            event_type=event_type,
            payload=payload,
            trace_id=trace_id,
        )
    except Exception:
        pass


@app.get("/api/supervisor/incidents/{incident_id}/events")
async def get_incident_events_since(
    incident_id: str,
    after_seq: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    store = get_sqlite_store()

    def _load_events() -> Optional[list[Dict[str, Any]]]:
        if store.get_incident(incident_id) is None:
            return None
        return store.list_incident_events(incident_id, after_seq=after_seq)

    events = await asyncio.to_thread(_load_events)
    if events is None:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})
    return {
        "incident_id": incident_id,
        "events": events,
    }


@app.post("/api/supervisor/incidents/{incident_id}/constraints")
async def update_incident_nl_constraints(
    incident_id: str,
    body: ConstraintUpdateRequest,
    request: Request,
) -> Dict[str, Any]:
    cfg = get_settings()
    role = require_min_role(request, min_role="approver", settings=cfg)
    trace_id = _trace_id_from_request(request)
    store = get_sqlite_store(cfg.supervisor_db_path)

    rec = await asyncio.to_thread(store.get_incident, incident_id)
    if rec is None:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})

    if int(rec["version"]) != int(body.expected_version):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "version_conflict",
                "expected_version": body.expected_version,
                "current_version": rec["version"],
                "reason": "排程方案版本已过期（可能已被其他会话修改），请刷新后重试。",
            },
        )

    if rec.get("hitl_status") in {"approved", "rejected"}:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "incident_already_finalized",
                "hitl_status": rec.get("hitl_status"),
                "reason": "该工单已完成签批或驳回，禁止继续修改排产约束。",
            },
        )

    if rec.get("status") in {"escalated_human_council", "fast_pass_normal", "running", "cancelled"}:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "constraint_edit_not_allowed",
                "status": rec.get("status"),
                "reason": "弃权升级人工会诊、0-Token 正常快路径、运行中或已取消工单不存在待签批自动停腔排程提案，禁止追改排产约束。",
            },
        )

    q_chamber = str(rec.get("quarantined_chamber") or "").strip()
    if not q_chamber:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "constraint_edit_not_allowed",
                "status": rec.get("status"),
                "reason": "当前工单无需停用刻蚀腔室（零误停保护生效），不存在待重排的刻蚀排程方案，禁止追改排产约束。",
            },
        )

    if int(rec.get("constraint_edit_count") or 0) >= cfg.max_constraint_edits:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "max_constraint_edits_exceeded",
                "reason": f"单张工单自然语言约束追改次数已达上限（{cfg.max_constraint_edits} 次）。",
            },
        )

    compiled = bridge_compile_nl_constraint(
        instruction=body.instruction,
        existing_constraints=rec.get("active_constraints"),
    )
    if not compiled.get("ok"):
        err_code = str(compiled.get("code") or "constraint_violation")
        is_unrecognized = err_code == "constraint_parse_unrecognized"
        await asyncio.to_thread(
            store.record_audit_event,
            actor_role=role,
            action="unrecognized_constraint_instruction" if is_unrecognized else "blocked_constraint_violation",
            incident_id=incident_id,
            expected_version=body.expected_version,
            detail={"instruction": body.instruction[:300], "violation": compiled},
            trace_id=trace_id,
        )
        detail_payload: Dict[str, Any] = {
            "code": err_code,
            "violated_rule": compiled.get("violated_rule")
            or ("unrecognized_instruction" if is_unrecognized else "qualification_hard_matrix"),
            "reason": compiled.get("reason")
            or (
                "未识别出可执行的排产约束要素，请明确腔室或批次编号及目标动作。"
                if is_unrecognized
                else "排程约束违反安全与工艺资质硬红线。"
            ),
        }
        if isinstance(compiled.get("suggestions"), list) and compiled.get("suggestions"):
            detail_payload["suggestions"] = compiled["suggestions"]
        await _append_incident_trace_event_safe(
            cfg,
            incident_id=incident_id,
            event_type="hitl_constraint_edit",
            payload={
                "expected_version": body.expected_version,
                "instruction_preview": body.instruction[:200],
                "accepted": False,
                "rejected_code": err_code,
                "actor_role": role,
            },
            trace_id=trace_id,
        )
        raise HTTPException(
            status_code=422,
            detail=detail_payload,
        )

    new_constraints = compiled.get("constraints") or {}
    parsed_summary = str(compiled.get("parsed_summary") or "已更新排产约束")
    cur_sched = rec.get("schedule") or {}
    down_min = int(new_constraints.get("down_duration_min") or cur_sched.get("down_duration_min") or 360)
    eff_wip_id = (body.wip_scenario_id or rec.get("wip_scenario_id") or "default").strip() or "default"

    new_schedule = await asyncio.to_thread(
        bridge_call_mcp_tool,
        "solve_etch_dispatch_cpsat",
        {
            "quarantined_chamber": q_chamber,
            "down_duration_min": down_min,
            "extra_constraints": new_constraints,
            "wip_scenario_id": eff_wip_id,
        },
    )
    new_schedule["quarantined_chamber"] = q_chamber
    reclaim_cold_working_set(60.0)

    if is_schedule_infeasible(new_schedule):
        solver_st = str((new_schedule or {}).get("solver_status") or "INFEASIBLE").upper()
        is_timeout = solver_st == "SOLVER_TIMEOUT"
        remaining_edits = max(0, int(cfg.max_constraint_edits) - int(rec.get("constraint_edit_count") or 0))
        await asyncio.to_thread(
            store.record_audit_event,
            actor_role=role,
            action="blocked_infeasible_constraint_edit",
            incident_id=incident_id,
            expected_version=body.expected_version,
            detail={
                "instruction": body.instruction[:300],
                "parsed_summary": parsed_summary,
                "constraints": new_constraints,
                "solver_status": solver_st,
                "preserved_version": rec["version"],
            },
            trace_id=trace_id,
        )
        await _append_incident_trace_event_safe(
            cfg,
            incident_id=incident_id,
            event_type="hitl_constraint_edit",
            payload={
                "expected_version": body.expected_version,
                "instruction_preview": body.instruction[:200],
                "parsed_summary": parsed_summary,
                "accepted": False,
                "rejected_code": "constraint_edit_solver_timeout" if is_timeout else "constraint_edit_infeasible",
                "solver_status": solver_st,
                "actor_role": role,
            },
            trace_id=trace_id,
        )
        raise HTTPException(
            status_code=422,
            detail={
                "code": (
                    "constraint_edit_solver_timeout"
                    if is_timeout
                    else "constraint_edit_infeasible"
                ),
                "violated_rule": "cpsat_solver_timeout" if is_timeout else "cpsat_infeasible",
                "solver_status": solver_st,
                "preserved_version": rec["version"],
                "remaining_edits": remaining_edits,
                "reason": (
                    f"本次追改导致排程求解超时（CP-SAT 返回 SOLVER_TIMEOUT），已保留原可行排程方案（v{rec['version']}）且未消耗追改次数（剩余 {remaining_edits} 次）。请将 PM 窗口对齐 5 分钟整点或精简约束后重试，或直接签发当前方案。"
                    if is_timeout
                    else f"本次追改导致排程无可行解（CP-SAT 返回 {solver_st}，有效排产批次为 0），已保留原可行排程方案（v{rec['version']}）且未消耗追改次数（剩余 {remaining_edits} 次）。请放宽禁排腔室或 PM 窗口约束后重试，或直接签发当前方案。"
                ),
            },
        )

    try:
        updated = await asyncio.to_thread(
            store.update_incident_constraints_atomic,
            incident_id=incident_id,
            expected_version=body.expected_version,
            new_constraints=new_constraints,
            new_schedule=new_schedule,
            parsed_summary=parsed_summary,
            actor_role=role,
            trace_id=trace_id,
            new_wip_scenario_id=str(new_schedule.get("wip_scenario_id") or eff_wip_id),
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "incident_not_found", "incident_id": incident_id},
        ) from exc
    except OptimisticLockError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "version_conflict",
                "expected_version": exc.expected_version,
                "current_version": exc.current_version,
                "reason": str(exc),
            },
        ) from exc
    except IncidentAlreadyFinalizedError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "incident_already_finalized",
                "hitl_status": exc.hitl_status,
                "reason": "该工单已完成签批或驳回，禁止继续修改排产约束。",
            },
        ) from exc
    except IncidentStateNotAllowedError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "constraint_edit_not_allowed",
                "status": exc.status,
                "reason": "弃权升级人工会诊或 0-Token 正常快路径工单不存在待签批自动停腔排程提案，禁止追改排产约束。",
            },
        ) from exc

    await _append_incident_trace_event_safe(
        cfg,
        incident_id=incident_id,
        event_type="hitl_constraint_edit",
        payload={
            "expected_version": body.expected_version,
            "new_version": updated["version"],
            "instruction_preview": body.instruction[:200],
            "parsed_summary": parsed_summary,
            "accepted": True,
            "solver_status": str((updated.get("schedule") or {}).get("solver_status") or ""),
            "actor_role": role,
        },
        trace_id=trace_id,
    )

    return {
        "ok": True,
        "incident_id": incident_id,
        "version": updated["version"],
        "parsed_summary": parsed_summary,
        "schedule": updated["schedule"],
    }


@app.post("/api/supervisor/incidents/{incident_id}/approve")
async def approve_or_reject_incident(
    incident_id: str,
    body: ApproveDispositionRequest,
    request: Request,
) -> Dict[str, Any]:
    cfg = get_settings()
    role = require_min_role(request, min_role="approver", settings=cfg)
    trace_id = _trace_id_from_request(request)
    store = get_sqlite_store(cfg.supervisor_db_path)

    decision_val = body.decision.strip().lower()
    if decision_val not in {"approved", "rejected"}:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_decision", "reason": "decision must be 'approved' or 'rejected'."},
        )

    rec = await asyncio.to_thread(store.get_incident, incident_id)
    if rec is None:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})

    if int(rec["version"]) != int(body.expected_version):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "version_conflict",
                "expected_version": body.expected_version,
                "current_version": rec["version"],
                "reason": "审批乐观锁冲突：工单排程版本已变更，请刷新确认最新甘特图后再签批。",
            },
        )

    if rec.get("hitl_status") in {"approved", "rejected"}:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "incident_already_finalized",
                "hitl_status": rec.get("hitl_status"),
                "reason": "该工单已完成最终签批/驳回，不可重复提交。",
            },
        )

    if decision_val == "approved":
        def _execute_serialized_approval() -> Dict[str, Any]:
            with store.hitl_write_guard():
                latest = store.get_incident(incident_id)
                if latest is None:
                    raise HTTPException(
                        status_code=404,
                        detail={"code": "incident_not_found", "incident_id": incident_id},
                    )
                if int(latest["version"]) != int(body.expected_version):
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "version_conflict",
                            "expected_version": body.expected_version,
                            "current_version": latest["version"],
                            "reason": "审批乐观锁冲突：工单排程版本已变更，请刷新确认最新甘特图后再签批。",
                        },
                    )
                if latest.get("hitl_status") in {"approved", "rejected"}:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "incident_already_finalized",
                            "hitl_status": latest.get("hitl_status"),
                            "reason": "该工单已完成最终签批/驳回，不可重复提交。",
                        },
                    )
                if latest.get("status") in {"escalated_human_council", "fast_pass_normal", "running", "cancelled"}:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "code": "auto_disposition_not_allowed",
                            "status": latest.get("status"),
                            "reason": "弃权会诊、正常快路径、运行中或已取消工单不存在待签批自动停腔/改派提案。",
                        },
                    )
                if is_schedule_infeasible(latest.get("schedule")):
                    solver_st = str((latest.get("schedule") or {}).get("solver_status") or "INFEASIBLE").upper()
                    is_timeout = solver_st == "SOLVER_TIMEOUT"
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "code": (
                                "solver_timeout_approval_forbidden"
                                if is_timeout
                                else "infeasible_schedule_approval_forbidden"
                            ),
                            "solver_status": solver_st,
                            "reason": (
                                "当前排程求解超时（CP-SAT 返回 SOLVER_TIMEOUT，有效排产批次为 0），不可直接签发空方案！请将 PM 窗口对齐 5 分钟整点或重新触发求解后再签批。"
                                if is_timeout
                                else "当前排程方案无可行解（CP-SAT 返回 INFEASIBLE，有效排产批次为 0），严禁批准签发！请先解除部分腔室禁排或放宽 PM 窗口并重新求解后再签批。"
                            ),
                        },
                    )

                # Server-only single-use cryptographic approval_token issuance (serialized with commit + finalize)
                one_time_token = store.issue_approval_token(
                    incident_id=incident_id,
                    expected_version=body.expected_version,
                    issued_by_role=role,
                )
                hold_cnt = int((latest.get("blast_radius") or {}).get("affected_lot_count") or 0)
                commit_res = bridge_commit_disposition_with_token(
                    store=store,
                    incident_id=incident_id,
                    approval_token=one_time_token,
                    expected_version=body.expected_version,
                    quarantined_chamber=latest.get("quarantined_chamber"),
                    hold_lot_count=hold_cnt,
                )
                if not commit_res.get("ok"):
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "approval_required",
                            "reason": commit_res.get("reason") or "HITL approval_token verification failed.",
                        },
                    )

                try:
                    return store.finalize_approval_atomic(
                        incident_id=incident_id,
                        expected_version=body.expected_version,
                        committed_order=commit_res,
                        reviewer_note=body.reviewer_note.strip(),
                        actor_role=role,
                        trace_id=trace_id,
                    )
                except KeyError as exc:
                    raise HTTPException(
                        status_code=404,
                        detail={"code": "incident_not_found", "incident_id": incident_id},
                    ) from exc
                except OptimisticLockError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "version_conflict",
                            "expected_version": exc.expected_version,
                            "current_version": exc.current_version,
                            "reason": str(exc),
                        },
                    ) from exc
                except IncidentAlreadyFinalizedError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "incident_already_finalized",
                            "hitl_status": exc.hitl_status,
                            "reason": "该工单已完成最终签批/驳回，不可重复提交。",
                        },
                    ) from exc
                except IncidentStateNotAllowedError as exc:
                    if exc.status == "infeasible_schedule":
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "code": "infeasible_schedule_approval_forbidden",
                                "solver_status": "INFEASIBLE",
                                "reason": "当前排程方案无可行解（CP-SAT 返回 INFEASIBLE，有效排产批次为 0），严禁批准签发！请先解除部分腔室禁排或放宽 PM 窗口并重新求解后再签批。",
                            },
                        ) from exc
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "code": "auto_disposition_not_allowed",
                            "status": exc.status,
                            "reason": "弃权会诊或正常快路径工单不存在待签批自动停腔/改派提案。",
                        },
                    ) from exc

        approved_result = await asyncio.to_thread(_execute_serialized_approval)
        committed_order = approved_result.get("committed_order") if isinstance(approved_result, dict) else None
        await _append_incident_trace_event_safe(
            cfg,
            incident_id=incident_id,
            event_type="hitl_decision",
            payload={
                "decision": "approved",
                "expected_version": body.expected_version,
                "order_id": str((committed_order or {}).get("order_id") or ""),
                "case_memory_id": str(approved_result.get("case_memory_id") or "")
                if isinstance(approved_result, dict)
                else "",
                "reviewer_note": body.reviewer_note.strip()[:240],
                "sandbox_isolated": bool(approved_result.get("sandbox_isolated", False))
                if isinstance(approved_result, dict)
                else False,
                "actor_role": role,
            },
            trace_id=trace_id,
        )
        return approved_result

    # Rejected branch -> forbid fast_pass_normal / running / cancelled,
    # while preserving escalated_human_council rejection to feed the M2 bad-case flywheel.
    if rec.get("status") in {"fast_pass_normal", "running", "cancelled"}:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "rejection_not_allowed",
                "status": rec.get("status"),
                "reason": "0-Token 正常快路径、运行中或已取消工单无待复核故障仲裁提案，不允许驳回或写入避坑案例库。",
            },
        )

    rej_cat = (body.reject_category or "").strip()
    if rej_cat not in VALID_REJECT_CATEGORIES:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_reject_category",
                "allowed": sorted(VALID_REJECT_CATEGORIES),
                "reason": "驳回提案必须指定合法 reject_category 分类以驱动离线回放飞轮。",
            },
        )

    try:
        rejected_result = await asyncio.to_thread(
            store.finalize_rejection_atomic,
            incident_id=incident_id,
            expected_version=body.expected_version,
            reject_category=rej_cat,
            reviewer_note=body.reviewer_note.strip() or f"Rejected ({rej_cat})",
            actor_role=role,
            trace_id=trace_id,
        )
    except KeyError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "incident_not_found", "incident_id": incident_id},
        ) from exc
    except OptimisticLockError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "version_conflict",
                "expected_version": exc.expected_version,
                "current_version": exc.current_version,
                "reason": str(exc),
            },
        ) from exc
    except IncidentAlreadyFinalizedError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "incident_already_finalized",
                "hitl_status": exc.hitl_status,
                "reason": "该工单已完成最终签批/驳回，不可重复提交。",
            },
        ) from exc
    except IncidentStateNotAllowedError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "rejection_not_allowed",
                "status": exc.status,
                "reason": "0-Token 正常快路径放行工单无故障仲裁提案，不允许驳回或写入避坑案例库。",
            },
        ) from exc

    await _append_incident_trace_event_safe(
        cfg,
        incident_id=incident_id,
        event_type="hitl_decision",
        payload={
            "decision": "rejected",
            "expected_version": body.expected_version,
            "reject_category": rej_cat,
            "pitfall_id": str(rejected_result.get("pitfall_id") or "")
            if isinstance(rejected_result, dict)
            else "",
            "reviewer_note": (body.reviewer_note.strip() or f"Rejected ({rej_cat})")[:240],
            "sandbox_isolated": bool(rejected_result.get("sandbox_isolated", False))
            if isinstance(rejected_result, dict)
            else False,
            "actor_role": role,
        },
        trace_id=trace_id,
    )
    return rejected_result


# ---------------- Admin, MCP JSON-RPC, Observability & Bad-Case Export ----------------


@app.delete("/api/supervisor/incidents/{incident_id}")
async def delete_incident_admin(incident_id: str, request: Request) -> Dict[str, Any]:
    cfg = get_settings()
    enforce_demo_delete_guard(cfg)
    role = require_min_role(request, min_role="admin", settings=cfg)
    trace_id = _trace_id_from_request(request)
    store = get_sqlite_store(cfg.supervisor_db_path)

    deleted = await asyncio.to_thread(store.delete_incident, incident_id, actor_role=role, trace_id=trace_id)
    if not deleted:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})
    try:
        tstore = _get_trace_store_for_cfg(cfg)
        await asyncio.to_thread(tstore.delete_trace, incident_id)
    except Exception:
        pass
    return {"ok": True, "deleted_incident_id": incident_id}


@app.post("/api/admin/quota/reset")
async def reset_quota_admin(request: Request) -> Dict[str, Any]:
    cfg = get_settings()
    role = require_min_role(request, min_role="admin", settings=cfg)
    store = get_sqlite_store(cfg.supervisor_db_path)
    quota = await asyncio.to_thread(store.reset_daily_quota, actor_role=role)
    return {"ok": True, "quota": quota}


@app.post("/api/admin/storage/prune")
async def prune_storage_admin(body: StoragePruneRequest, request: Request) -> Dict[str, Any]:
    cfg = get_settings()
    role = require_min_role(request, min_role="admin", settings=cfg)
    if not body.dry_run:
        enforce_demo_delete_guard(cfg)
    trace_id = _trace_id_from_request(request)
    store = get_sqlite_store(cfg.supervisor_db_path)
    prune_result = await asyncio.to_thread(
        store.prune_old_records,
        keep_recent_incidents=body.keep_recent_incidents,
        max_audit_events=body.max_audit_events,
        dry_run=body.dry_run,
        actor_role=role,
        trace_id=trace_id,
        storage_budget_mb=cfg.sqlite_storage_budget_mb,
    )
    spill_store = get_spill_store(
        cfg.spill_dir,
        ttl_seconds=cfg.spill_ttl_sec,
        max_total_bytes=cfg.spill_max_total_bytes,
    )
    spill_prune = await asyncio.to_thread(spill_store.prune_expired, dry_run=body.dry_run)
    prune_result["spill_prune"] = spill_prune
    trace_store = _get_trace_store_for_cfg(cfg)
    trace_prune = await asyncio.to_thread(trace_store.prune_expired, dry_run=body.dry_run)
    prune_result["trace_prune"] = trace_prune
    return prune_result


@app.get("/api/supervisor/spills/{session_id}")
async def list_session_spill_refs(session_id: str) -> Dict[str, Any]:
    """List non-expired spilled tool result locators for a consultation session."""
    if not is_valid_spill_identifier(session_id):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_spill_identifier", "reason": "非法会话编号格式。"},
        )
    cfg = get_settings()
    spill_store = get_spill_store(
        cfg.spill_dir,
        ttl_seconds=cfg.spill_ttl_sec,
        max_total_bytes=cfg.spill_max_total_bytes,
    )
    items = await asyncio.to_thread(spill_store.list_session_spills, session_id)
    return {"ok": True, "session_id": session_id, "count": len(items), "items": items}


@app.get("/api/supervisor/spills/{session_id}/{spill_id}")
async def read_spilled_tool_result(
    session_id: str,
    spill_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=4000, ge=1, le=65536),
) -> Dict[str, Any]:
    """Read a bounded slice of an on-disk spilled tool payload by SpillRef coordinates."""
    if not is_valid_spill_identifier(session_id) or not is_valid_spill_identifier(spill_id):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_spill_identifier", "reason": "非法溢出定位符格式。"},
        )
    cfg = get_settings()
    spill_store = get_spill_store(
        cfg.spill_dir,
        ttl_seconds=cfg.spill_ttl_sec,
        max_total_bytes=cfg.spill_max_total_bytes,
    )
    record = await asyncio.to_thread(
        spill_store.read_spill,
        session_id,
        spill_id,
        offset=offset,
        limit=limit,
    )
    if record is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "spill_not_found", "session_id": session_id, "spill_id": spill_id},
        )
    return {"ok": True, **record}


@app.get("/api/supervisor/incidents/{incident_id}/trace")
async def get_incident_session_trace(
    incident_id: str,
    after_seq: int = Query(default=0, ge=0),
    format: str = Query(default="json", max_length=16),
) -> Any:
    """Return unified Event-Sourced session & eval trace (harness-event/v1) in JSON or NDJSON format."""
    if not is_valid_trace_identifier(incident_id):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_trace_identifier", "reason": "非法工单轨迹编号格式。"},
        )
    fmt = (format or "json").strip().lower()
    if fmt not in {"json", "jsonl", "ndjson"}:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_trace_format", "allowed": ["json", "jsonl"], "reason": "仅支持 json 或 jsonl 导出格式。"},
        )
    cfg = get_settings()
    trace_store = _get_trace_store_for_cfg(cfg)

    if fmt in {"jsonl", "ndjson"}:
        raw_ndjson, exists = await asyncio.to_thread(trace_store.read_raw_jsonl, incident_id, after_seq=after_seq)
        if not exists:
            raise HTTPException(
                status_code=404,
                detail={"code": "session_trace_not_found", "incident_id": incident_id},
            )
        return Response(content=raw_ndjson, media_type="application/x-ndjson")

    events, corrupted, exists = await asyncio.to_thread(trace_store.read_events, incident_id, after_seq=after_seq)
    if not exists:
        raise HTTPException(
            status_code=404,
            detail={"code": "session_trace_not_found", "incident_id": incident_id},
        )
    all_events = events if after_seq == 0 else (await asyncio.to_thread(trace_store.read_events, incident_id))[0]
    stats = compute_session_stats(all_events)
    return {
        "ok": True,
        "schema_version": SESSION_TRACE_SCHEMA_VERSION,
        "incident_id": incident_id,
        "corrupted_lines_skipped": corrupted,
        "stats": stats,
        "events": events,
    }


@app.get("/api/evals/bad-cases/{incident_id}/replay-bundle")
async def get_bad_case_replay_bundle(incident_id: str) -> Dict[str, Any]:
    """Export an offline Bad Case replay bundle combining Event-Sourced trace and incident snapshot."""
    if not is_valid_trace_identifier(incident_id):
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_trace_identifier", "reason": "非法工单轨迹编号格式。"},
        )
    cfg = get_settings()
    trace_store = _get_trace_store_for_cfg(cfg)
    store = get_sqlite_store(cfg.supervisor_db_path)

    events, corrupted, trace_exists = await asyncio.to_thread(trace_store.read_events, incident_id)
    incident_rec = await asyncio.to_thread(store.get_incident, incident_id)
    if not trace_exists and incident_rec is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "replay_bundle_not_found", "incident_id": incident_id},
        )
    bundle = build_bad_case_replay_bundle(events, incident_record=incident_rec)
    bundle["corrupted_lines_skipped"] = corrupted
    bundle["has_trace_file"] = trace_exists
    return {"ok": True, "bundle": bundle}


@app.post("/api/mcp/rpc")
async def mcp_jsonrpc_endpoint(request: Request) -> JSONResponse:
    cfg = get_settings()
    payload = await _read_bounded_json_dict(request, max_bytes=cfg.max_json_body_bytes)
    store = get_sqlite_store(cfg.supervisor_db_path)
    rpc_resp = await asyncio.to_thread(bridge_handle_mcp_jsonrpc, payload, store)
    reclaim_cold_working_set(60.0)
    return JSONResponse(content=rpc_resp, status_code=200)


_LAST_FLYWHEEL_CHECK_LOCK = threading.Lock()
_LAST_FLYWHEEL_REPLAY_CHECK: Optional[Dict[str, Any]] = None


def _compute_benchmark_levels_status(parsed: Dict[str, Any]) -> Dict[str, bool]:
    """Evaluate L1~L4 target SLA pass flags from benchmark_summary.json."""
    l1 = ((parsed.get("l1_ocap_rag") or {}).get("modes") or {}).get("hybrid") or {}
    l1_ok = (
        float(l1.get("hit_at_1_pct") or 0) >= 88.0
        and float(l1.get("recall_at_3_pct") or 0) >= 95.0
        and float(l1.get("hard_negative_reject_pct") or 0) >= 100.0
    )

    l2 = ((parsed.get("l2_multi_agent_ablation") or {}).get("modes") or {}).get("full_a2a_arbitration") or {}
    l2_ok = (
        float(l2.get("top1_accuracy_pct") or 0) >= 90.0
        and float(l2.get("citation_faithfulness_pct") or 0) >= 100.0
        and int(l2.get("false_quarantine_count") if l2.get("false_quarantine_count") is not None else 1) == 0
    )

    l3 = parsed.get("l3_ortools_dispatch") or {}
    l3_ok = (
        float(l3.get("adversarial_intercept_pct") or 0) >= 100.0
        and float(l3.get("hot_lot_delay_reduction_pct") or 0) >= 20.0
        and float(l3.get("p95_solve_ms") if l3.get("p95_solve_ms") is not None else 999.0) < 150.0
    )

    l4 = parsed.get("l4_chaos_and_load") or {}
    mixed = l4.get("bff_cpsat_mixed_load")
    mixed_ok = (
        float(mixed.get("error_rate_pct") if mixed.get("error_rate_pct") is not None else 1.0) == 0.0
        if isinstance(mixed, dict)
        else True
    )
    l4_ok = (
        float(l4.get("chaos_safe_degrade_pct") or 0) >= 100.0
        and float(l4.get("error_rate_pct") if l4.get("error_rate_pct") is not None else 1.0) == 0.0
        and mixed_ok
        and l4.get("rss_within_budget") is not False
    )
    return {"L1": l1_ok, "L2": l2_ok, "L3": l3_ok, "L4": l4_ok}


def _parse_benchmark_candidate(
    path: Path,
    label: str,
) -> Optional[tuple[Dict[str, Any], str, Dict[str, Any], tuple[str, int, float]]]:
    if not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict) or not parsed:
            return None
        mtime_ts = float(path.stat().st_mtime)
        file_mtime = datetime.fromtimestamp(mtime_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        levels_passed = _compute_benchmark_levels_status(parsed)
        passed_count = sum(1 for ok in levels_passed.values() if ok)
        gen_raw = str(parsed.get("generated_at") or parsed.get("timestamp") or "").strip()
        generated_at = gen_raw or file_mtime[:10]
        date_key = (
            gen_raw[:10]
            if len(gen_raw) >= 10 and gen_raw[4:5] == "-" and gen_raw[7:8] == "-"
            else file_mtime[:10]
        )
        has_profile = 1 if str(parsed.get("eval_profile") or "").strip() else 0
        meta = {
            "source": label,
            "generated_at": generated_at,
            "file_updated_at": file_mtime,
            "levels_passed": levels_passed,
            "passed_count": passed_count,
            "total_levels": len(levels_passed),
            "all_passed": passed_count == len(levels_passed),
        }
        return parsed, label, meta, (date_key, has_profile, mtime_ts)
    except Exception:
        return None


def _load_benchmark_summary(
    primary_path: Path,
    *,
    fallback_path: Optional[Path] = None,
    prefer_primary_override: Optional[bool] = None,
) -> tuple[Optional[Dict[str, Any]], Optional[str], Optional[Dict[str, Any]]]:
    """Load L1~L4 benchmark summary, preferring the fresher snapshot between logs/ and tracked config/."""
    resolved_fallback = (fallback_path or (BASE_DIR / "config" / "benchmark_summary.json")).resolve()
    resolved_primary = primary_path.resolve()
    default_primary = (BASE_DIR / "logs" / "benchmark_summary.json").resolve()
    is_custom_primary = (
        bool(prefer_primary_override)
        if prefer_primary_override is not None
        else (resolved_primary != default_primary)
    )

    primary_cand = _parse_benchmark_candidate(primary_path, "logs/benchmark_summary.json")
    if is_custom_primary and primary_cand is not None:
        return primary_cand[0], primary_cand[1], primary_cand[2]

    fallback_cand = (
        None
        if resolved_fallback == resolved_primary
        else _parse_benchmark_candidate(resolved_fallback, "config/benchmark_summary.json")
    )

    if primary_cand is None and fallback_cand is None:
        return None, None, None
    if primary_cand is None:
        assert fallback_cand is not None
        return fallback_cand[0], fallback_cand[1], fallback_cand[2]
    if fallback_cand is None:
        return primary_cand[0], primary_cand[1], primary_cand[2]

    p_date, p_prof, p_mtime = primary_cand[3]
    f_date, f_prof, f_mtime = fallback_cand[3]
    if (f_date > p_date) or (f_date == p_date and f_prof > p_prof) or (
        f_date == p_date and f_prof == p_prof and f_mtime > p_mtime
    ):
        return fallback_cand[0], fallback_cand[1], fallback_cand[2]
    return primary_cand[0], primary_cand[1], primary_cand[2]


async def _run_isolated_flywheel_self_check(actor_role: str = "approver") -> Dict[str, Any]:
    """Run a fast, zero-LLM, isolated temporary-SQLite bad-case flywheel verification without mutating live DB."""
    from app.arbitration.verifier import verify_and_finalize_arbitration
    from app.db.sqlite_store import SQLiteSupervisorStore

    t0 = time.perf_counter()
    checked_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with tempfile.TemporaryDirectory(prefix="fab_flywheel_check_") as tmpdir:
        iso_store = SQLiteSupervisorStore(Path(tmpdir) / "flywheel_verify.db")
        inc_id = "INC-FLYWHEEL-VERIFY-01"
        iso_store.create_or_replace_incident(
            {
                "incident_id": inc_id,
                "scenario_id": "SCEN-10",
                "lot_id": "LOT-202612-01",
                "wafer_id": "LOT-202612-01-W01",
                "defect_pattern": "Edge-Ring",
                "transport_mode": "snapshot",
                "version": 1,
                "status": "awaiting_hitl",
                "hitl_status": "pending",
                "conflict_type": "CONFLICT_A_CONFOUNDER",
                "joint_confidence": 0.94,
            }
        )
        rej = iso_store.finalize_rejection_atomic(
            incident_id=inc_id,
            expected_version=1,
            reject_category="wrong_arbitration",
            reviewer_note="隔离沙箱自检：优先复核混杂路径与邻腔 PM 履历。",
            actor_role=actor_role,
            trace_id="flywheel-self-check",
        )
        pitfall_id = str(rej.get("pitfall_id") or "")
        exported = iso_store.export_bad_cases()
        summary = iso_store.get_flywheel_observability_summary()
        matched = iso_store.get_matching_pitfalls(
            scenario_id="SCEN-10",
            defect_pattern="Edge-Ring",
            conflict_type="CONFLICT_A_CONFOUNDER",
            limit=3,
        )

        scored = {
            "status": "resolved",
            "joint_confidence": 0.95,
            "primary_root": {
                "step_id": "ETCH_MAIN",
                "tool_id": "ETCH-03",
                "chamber_id": "CH-B",
                "evidence_ids": ["YMS:STAT-01", "FDC:SENS-01"],
            },
            "secondary_roots": [],
            "falsified_suspects": [],
            "score_breakdown": [
                {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B", "falsified": False}
            ],
        }
        ev_reg = {
            "YMS:STAT-01": {"evidence_id": "YMS:STAT-01", "source": "yms-agent", "summary": "stat"},
            "FDC:SENS-01": {"evidence_id": "FDC:SENS-01", "source": "fdc-agent", "summary": "rf"},
        }
        final_dec, _ = await verify_and_finalize_arbitration(
            lot_id="LOT-202612-01",
            defect_pattern="Edge-Ring",
            conflict_type="CONFLICT_A_CONFOUNDER",
            scored_decision=scored,
            ocap_sops=[],
            evidence_registry=ev_reg,
            pitfall_warnings=matched,
            sqlite_store=iso_store,
            llm_callable=None,
        )
        injected = final_dec.get("pitfall_warnings") or []

        checks = {
            "reject_persisted": bool(pitfall_id and summary["pitfall_cases_count"] == 1),
            "zero_verified_pollution": bool(
                summary["verified_cases_count"] == 0 and summary["zero_verified_pollution"]
            ),
            "export_lossless": any(
                item.get("pitfall_id") == pitfall_id
                and item.get("reject_category") == "wrong_arbitration"
                and item.get("scenario_id") == "SCEN-10"
                for item in exported
            ),
            "pitfall_injected_on_replay": bool(
                pitfall_id
                and matched
                and matched[0].get("pitfall_id") == pitfall_id
                and injected
                and injected[0].get("pitfall_id") == pitfall_id
                and pitfall_id in str(final_dec.get("executive_summary") or "")
            ),
        }

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    result = {
        "ok": all(checks.values()),
        "checked_at": checked_at,
        "duration_ms": duration_ms,
        "isolated_sandbox": True,
        "actor_role": actor_role,
        "generated_pitfall_id": pitfall_id,
        "checks": checks,
    }
    global _LAST_FLYWHEEL_REPLAY_CHECK
    with _LAST_FLYWHEEL_CHECK_LOCK:
        _LAST_FLYWHEEL_REPLAY_CHECK = dict(result)
    return result


@app.get("/api/observability")
async def get_observability() -> Dict[str, Any]:
    cfg = get_settings()
    store = get_sqlite_store(cfg.supervisor_db_path)
    stats = await asyncio.to_thread(
        store.get_observability_stats,
        daily_limit=cfg.daily_llm_quota,
        storage_budget_mb=cfg.sqlite_storage_budget_mb,
    )

    benchmark_summary, benchmark_source, benchmark_meta = _load_benchmark_summary(cfg.benchmark_summary_path)
    routing_breakdown = stats["routing_breakdown"]
    latency_summary = stats["latency_summary"]
    quota = stats["quota"]
    total_incidents = sum(int(v or 0) for v in routing_breakdown.values())

    with _LAST_FLYWHEEL_CHECK_LOCK:
        last_replay_check = dict(_LAST_FLYWHEEL_REPLAY_CHECK) if _LAST_FLYWHEEL_REPLAY_CHECK else None

    spill_store = get_spill_store(
        cfg.spill_dir,
        ttl_seconds=cfg.spill_ttl_sec,
        max_total_bytes=cfg.spill_max_total_bytes,
    )
    spill_storage = await asyncio.to_thread(spill_store.get_storage_stats)
    trace_store = _get_trace_store_for_cfg(cfg)
    trace_storage = await asyncio.to_thread(trace_store.get_storage_stats)

    llm_configured = bool(cfg.deepseek_api_key)
    llm_runtime = {
        "llm_configured": llm_configured,
        "mode": "llm_hybrid" if llm_configured else "deterministic_only",
        "mode_label": "DeepSeek + 确定性双轨" if llm_configured else "确定性引擎（未配 LLM Key）",
        "model": cfg.deepseek_model if llm_configured else "",
        "quota_date_utc": quota.get("quota_date"),
        "today_calls": int(quota.get("used_calls") or 0),
        "today_tokens": int(quota.get("total_tokens") or 0),
        "all_time_calls": int(quota.get("all_time_calls") or 0),
        "all_time_tokens": int(quota.get("all_time_tokens") or 0),
        "llm_invoked_incidents": int(quota.get("llm_invoked_incidents") or 0),
        "deterministic_incidents": int(quota.get("deterministic_incidents") or 0),
    }

    mem = get_memory_telemetry(
        rss_budget_mb=cfg.rss_budget_mb,
        container_mem_limit_mb=cfg.container_mem_limit_mb,
    )
    rss_mb = mem["rss_mb"]
    return {
        "status": "ok",
        "transport_mode": cfg.transport_mode,
        "auth_mode": get_auth_mode_info(cfg),
        "rss_mb": rss_mb,
        "cgroup_current_mb": mem["cgroup_current_mb"],
        "rss_budget_mb": cfg.rss_budget_mb,
        "container_mem_limit_mb": cfg.container_mem_limit_mb,
        "rss_within_budget": mem["within_budget"],
        "memory": mem,
        "total_incidents": total_incidents,
        "avg_latency_ms": latency_summary.get("avg_latency_ms"),
        "total_tokens": int(quota.get("total_tokens") or 0),
        "all_time_tokens": int(quota.get("all_time_tokens") or 0),
        "llm_runtime": llm_runtime,
        "quota": quota,
        "routing_breakdown": routing_breakdown,
        "conflict_stats": stats["conflict_stats"],
        "memory_flywheel": stats["memory_flywheel"],
        "latency_summary": latency_summary,
        "storage": stats["storage"],
        "spill_storage": spill_storage,
        "trace_storage": trace_storage,
        "recent_incidents": stats["recent_incidents"],
        "benchmark_summary": benchmark_summary,
        "benchmark_source": benchmark_source,
        "benchmark_meta": benchmark_meta,
        "last_replay_check": last_replay_check,
    }


@app.get("/api/evals/flywheel-summary")
async def get_flywheel_eval_summary() -> Dict[str, Any]:
    """Read-only M2 bad-case flywheel and L1~L4 benchmark provenance summary."""
    cfg = get_settings()
    store = get_sqlite_store(cfg.supervisor_db_path)
    flywheel = await asyncio.to_thread(store.get_flywheel_observability_summary)
    _, _, benchmark_meta = _load_benchmark_summary(cfg.benchmark_summary_path)
    with _LAST_FLYWHEEL_CHECK_LOCK:
        last_replay_check = dict(_LAST_FLYWHEEL_REPLAY_CHECK) if _LAST_FLYWHEEL_REPLAY_CHECK else None
    return {
        "ok": True,
        "flywheel": {k: v for k, v in flywheel.items() if k != "per_pitfall_hits"},
        "benchmark_meta": benchmark_meta,
        "last_replay_check": last_replay_check,
        "replay_endpoint": "/api/evals/flywheel-verify",
    }


@app.post("/api/evals/flywheel-verify")
async def verify_bad_case_flywheel(request: Request) -> Dict[str, Any]:
    """Controlled isolated-sandbox verification of the M2 bad-case rejection -> export -> replay injection loop."""
    cfg = get_settings()
    role = require_min_role(request, min_role="approver", settings=cfg)
    return await _run_isolated_flywheel_self_check(actor_role=role)


@app.get("/api/evals/bad-cases.jsonl")
async def export_bad_cases_ndjson() -> Response:
    store = get_sqlite_store()
    bad_cases = await asyncio.to_thread(store.export_bad_cases)
    lines = [json.dumps(item, ensure_ascii=False) for item in bad_cases]
    body = ("\n".join(lines) + ("\n" if lines else ""))
    return Response(content=body, media_type="application/x-ndjson")


# ---------------- Supervisor Knowledge & Memory Flywheel APIs ----------------


@app.get("/api/supervisor/knowledge/ocap")
async def search_supervisor_ocap_knowledge(
    q: str = Query(default=""),
    mode: str = Query(default="hybrid"),
    top_k: int = Query(default=12, ge=1, le=50),
) -> Dict[str, Any]:
    """Browse OCAP SOPs via zero-NumPy fast path or search via BM25 + 112-d SVD LSA hybrid retrieval."""
    from app.rag.ocap_retriever import get_ocap_index, list_ocap_docs, search_ocap_knowledge

    def _run() -> Dict[str, Any]:
        query = q.strip()
        if not query:
            total_docs, docs = list_ocap_docs(top_k=top_k)
            return {"query": "", "mode": mode, "total_docs": total_docs, "results": docs}
        safe_mode = mode if mode in {"hybrid", "bm25", "dense"} else "hybrid"
        idx = get_ocap_index()
        hits = search_ocap_knowledge(query=query, mode=safe_mode, top_k=top_k)
        reclaim_cold_working_set(60.0)
        return {"query": query, "mode": safe_mode, "total_docs": idx.num_docs, "results": hits}

    return await asyncio.to_thread(_run)


@app.get("/api/supervisor/knowledge/cases")
async def list_supervisor_knowledge_cases() -> Dict[str, Any]:
    """Return human-verified arbitration cases, rejected pitfall cases with hit stats, and M2 flywheel summary."""
    store = get_sqlite_store()

    def _run() -> Dict[str, Any]:
        verified = store.list_verified_cases()
        raw_pitfalls = list(reversed(store.export_bad_cases()))
        flywheel = store.get_flywheel_observability_summary()
        per_hits = flywheel.get("per_pitfall_hits") or {}
        enriched_pitfalls = []
        for item in raw_pitfalls:
            pid = str(item.get("pitfall_id") or "")
            h_info = per_hits.get(pid) or {}
            enriched = dict(item)
            enriched["hit_count"] = int(h_info.get("hit_count") or 0)
            enriched["last_hit_at"] = h_info.get("last_hit_at")
            enriched_pitfalls.append(enriched)
        with _LAST_FLYWHEEL_CHECK_LOCK:
            last_replay_check = dict(_LAST_FLYWHEEL_REPLAY_CHECK) if _LAST_FLYWHEEL_REPLAY_CHECK else None
        return {
            "verified_cases": verified,
            "pitfall_cases": enriched_pitfalls,
            "verified_count": len(verified),
            "pitfall_count": len(enriched_pitfalls),
            "flywheel_summary": {k: v for k, v in flywheel.items() if k != "per_pitfall_hits"},
            "last_replay_check": last_replay_check,
        }

    return await asyncio.to_thread(_run)


# ---------------- Coupled Digital Twin Simulation Sandbox APIs (/api/sim/*) ----------------


@app.get("/api/sim/templates")
async def list_sim_fault_templates() -> Dict[str, Any]:
    from app.sim.coupled_injector import get_sim_templates_payload

    return get_sim_templates_payload()


@app.get("/api/sim/scenarios")
async def list_active_sim_scenarios() -> Dict[str, Any]:
    store = get_sqlite_store()
    rows = await asyncio.to_thread(store.list_sim_scenarios_summary)
    scenarios_out = []
    for r in rows:
        prov = r.get("provenance") or {}
        is_sealed = bool(prov.get("blind_sealed"))
        scenarios_out.append(
            {
                "sim_id": r["sim_id"],
                "lot_id": r["lot_id"],
                "wafer_id": r["wafer_id"],
                "blind_sealed": is_sealed,
                "template_id": "blind_sealed" if is_sealed else r["template_id"],
                "category": "blind_sealed" if is_sealed else r["category"],
                "title": r["title"],
                "description": r["description"],
                "fdc_wafer_map": {} if is_sealed else dict(r.get("fdc_wafer_map") or {}),
                "provenance": {"blind_sealed": True, "seed": prov.get("seed")} if is_sealed else prov,
                "created_at": r["created_at"],
                "bundle_url": f"/api/sim/scenarios/{r['sim_id']}/bundle.zip",
            }
        )
    return {
        "count": len(scenarios_out),
        "scenarios": scenarios_out,
    }


@app.post("/api/sim/inject")
async def inject_sim_scenario_endpoint(body: SimInjectRequest, request: Request) -> Dict[str, Any]:
    from app.sim.coupled_injector import inject_coupled_sim_scenario

    cfg = get_settings()
    role = require_min_role(request, min_role="approver", settings=cfg)
    store = get_sqlite_store(cfg.supervisor_db_path)
    try:
        res = await inject_coupled_sim_scenario(
            template_id=body.template_id,
            target_chamber=body.target_chamber,
            confounder_chamber=body.confounder_chamber,
            alpha=body.alpha,
            affected_lot_count=body.affected_lot_count,
            seed=body.seed,
            blind_mode=body.blind_mode,
            settings=cfg,
            store=store,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "invalid_sim_parameters", "reason": str(exc)},
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "sim_upstream_unavailable", "reason": str(exc)},
        ) from exc

    await asyncio.to_thread(
        store.record_audit_event,
        actor_role=role,
        action="sim_fault_injected",
        detail={
            "sim_id": res["sim_id"],
            "lot_id": res["lot_id"],
            "template_id": body.template_id,
            "fdc_wafer_map": res["fdc_wafer_map"],
        },
        trace_id=_trace_id_from_request(request),
    )
    reclaim_cold_working_set(60.0)
    return res


@app.get("/api/sim/scenarios/{sim_id}/grade/{incident_id}")
async def grade_sim_scenario_incident(sim_id: str, incident_id: str) -> Dict[str, Any]:
    from app.sim.coupled_injector import grade_sim_incident

    store = get_sqlite_store()
    sim_rec, inc_rec = await asyncio.to_thread(
        lambda: (store.get_sim_scenario(sim_id), store.get_incident(incident_id))
    )
    if sim_rec is None:
        raise HTTPException(status_code=404, detail={"code": "sim_scenario_not_found", "sim_id": sim_id})
    if inc_rec is None:
        raise HTTPException(status_code=404, detail={"code": "incident_not_found", "incident_id": incident_id})
    inc_scen = str(inc_rec.get("scenario_id") or "").strip().upper()
    target_sim = str(sim_rec.get("sim_id") or "").strip().upper()
    if inc_scen != target_sim:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "sim_incident_mismatch",
                "sim_id": sim_rec["sim_id"],
                "incident_id": incident_id,
                "incident_scenario_id": inc_rec.get("scenario_id"),
                "reason": f"工单 {incident_id} 属于场景 {inc_rec.get('scenario_id') or '未知'}，不可用于拆封对账仿真场景 {sim_rec['sim_id']}。",
            },
        )
    is_sealed = bool((sim_rec.get("provenance") or {}).get("blind_sealed"))
    if is_sealed:
        if str(inc_rec.get("transport_mode") or "").strip().lower() != "live":
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "blind_box_live_required",
                    "sim_id": sim_rec["sim_id"],
                    "incident_id": incident_id,
                    "transport_mode": inc_rec.get("transport_mode"),
                    "reason": f"盲盒场景 {sim_rec['sim_id']} 仅允许通过真实 Live 联合仲裁生成的工单拆封对账，禁止使用 Snapshot/自定义夹具工单提前拆封。",
                },
            )
        if not SQLiteSupervisorStore.is_non_degraded_live_incident(inc_rec):
            arb_rec = inc_rec.get("arbitration") if isinstance(inc_rec.get("arbitration"), dict) else {}
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "blind_box_degraded_live_rejected",
                    "sim_id": sim_rec["sim_id"],
                    "incident_id": incident_id,
                    "status": inc_rec.get("status"),
                    "yms_degraded": bool(arb_rec.get("yms_degraded")),
                    "fdc_degraded": bool(arb_rec.get("fdc_degraded")),
                    "reason": f"盲盒场景 {sim_rec['sim_id']} 的该次 Live 会诊未完整完成或存在上游 YMS/FDC 降级，不可用于拆封对账，请在上游恢复后重新执行完整 Live 联合仲裁。",
                },
            )
    return grade_sim_incident(sim_rec, inc_rec)


@app.get("/api/sim/scenarios/{sim_id}/bundle.zip")
async def download_sim_raw_bundle(sim_id: str) -> Response:
    from app.sim.coupled_injector import build_sim_bundle_zip

    store = get_sqlite_store()
    sim_rec = await asyncio.to_thread(store.get_sim_scenario, sim_id)
    if sim_rec is None:
        raise HTTPException(status_code=404, detail={"code": "sim_scenario_not_found", "sim_id": sim_id})
    is_sealed = bool((sim_rec.get("provenance") or {}).get("blind_sealed"))
    if is_sealed and not await asyncio.to_thread(
        store.has_non_degraded_live_incident, sim_rec["sim_id"]
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "blind_box_sealed",
                "sim_id": sim_rec["sim_id"],
                "reason": f"盲盒场景 {sim_rec['sim_id']} 尚未完成非降级的 Live 联合仲裁，真值与原始 CSV 验算包已封存以防剧透。",
            },
        )
    zip_bytes = await asyncio.to_thread(build_sim_bundle_zip, sim_rec)
    reclaim_cold_working_set(60.0)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{sim_rec["sim_id"]}_raw_verify_bundle.zip"'},
    )


@app.delete("/api/sim/reset")
async def reset_sim_sandbox_endpoint(request: Request) -> Dict[str, Any]:
    """Reset isolated SIM-* sandbox data across Supervisor/YMS/FDC.

    Intentionally scoped to simulated sandbox records so interactive demo users can reset their
    own SIM-* experiments even when DEMO_PROTECT_DELETE=1 protects production/preset incidents
    and verified/pitfall case memories.
    """
    from app.sim.coupled_injector import reset_all_sim_sandboxes

    cfg = get_settings()
    role = require_min_role(request, min_role="approver", settings=cfg)
    store = get_sqlite_store(cfg.supervisor_db_path)
    res = await reset_all_sim_sandboxes(settings=cfg, store=store)
    res["demo_delete_guard_preserved_production"] = bool(cfg.demo_protect_delete)
    await asyncio.to_thread(
        store.record_audit_event,
        actor_role=role,
        action="sim_sandbox_reset",
        detail=res,
        trace_id=_trace_id_from_request(request),
    )
    return res


# ---------------- Lightweight BFF Reverse Proxy (/api/yms/* & /api/fdc/*) ----------------

app.include_router(bff_proxy_router)


# ---------------- Static Frontend SPA Mount (Registered LAST so API/.well-known always win) ----------------

_DEFAULT_DIST = BASE_DIR / "frontend" / "dist"
if (_DEFAULT_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(_DEFAULT_DIST / "assets")), name="frontend_assets")


@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa_or_404(full_path: str) -> Response:
    normalized = full_path.lstrip("/")
    if (
        normalized.startswith("api/")
        or normalized == "api"
        or normalized.startswith(".well-known/")
        or normalized == "health"
        or normalized.startswith("health/")
    ):
        raise HTTPException(status_code=404, detail={"code": "not_found", "path": f"/{normalized}"})

    if "\x00" in normalized:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_path", "reason": "请求路径包含非法空字节。"},
        )

    dist_dir: Path = get_settings().frontend_dist_dir
    if dist_dir.is_dir():
        dist_root = dist_dir.resolve()
        if normalized:
            try:
                candidate = (dist_root / normalized).resolve()
                is_safe_file = candidate.is_relative_to(dist_root) and candidate.is_file()
            except (ValueError, OSError):
                candidate = None
                is_safe_file = False
            if is_safe_file and candidate is not None:
                return FileResponse(str(candidate))
        index_html = dist_root / "index.html"
        if index_html.is_file():
            return FileResponse(str(index_html))

    if not normalized:
        return JSONResponse(
            content={
                "service": "semiconductor-fab-supervisor",
                "status": "ok",
                "docs": "/docs",
                "agent_card": "/.well-known/agent.json",
            }
        )
    raise HTTPException(status_code=404, detail={"code": "not_found", "path": f"/{normalized}"})
