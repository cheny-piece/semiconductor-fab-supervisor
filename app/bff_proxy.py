from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from typing import Any, Dict, Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
import httpx

from app.config import Settings, get_settings
from app.db.sqlite_store import get_sqlite_store
from app.security import require_min_role

router = APIRouter(tags=["bff-proxy"])

_DEFAULT_MAX_PROXY_BODY_BYTES = 4 * 1024 * 1024
MAX_PROXY_BODY_BYTES = _DEFAULT_MAX_PROXY_BODY_BYTES  # Default 4 MiB cap; dynamically aligned with cfg.max_json_body_bytes

_BFF_CLIENTS_LOCK = threading.Lock()
_BFF_LOOP_CLIENTS: Dict[int, httpx.AsyncClient] = {}


def get_bff_http_client() -> httpx.AsyncClient:
    """Return a loop-scoped keep-alive httpx.AsyncClient for BFF reverse proxying."""
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    with _BFF_CLIENTS_LOCK:
        client = _BFF_LOOP_CLIENTS.get(loop_id)
        if client is None or client.is_closed:
            if len(_BFF_LOOP_CLIENTS) > 8:
                _BFF_LOOP_CLIENTS.clear()
            client = httpx.AsyncClient(
                limits=httpx.Limits(
                    max_connections=20,
                    max_keepalive_connections=10,
                    keepalive_expiry=30.0,
                ),
                trust_env=False,
            )
            _BFF_LOOP_CLIENTS[loop_id] = client
        return client


async def close_bff_http_clients() -> None:
    """Close all loop-scoped BFF proxy httpx clients during app shutdown."""
    with _BFF_CLIENTS_LOCK:
        clients = list(_BFF_LOOP_CLIENTS.values())
        _BFF_LOOP_CLIENTS.clear()
    for client in clients:
        if not client.is_closed:
            try:
                await client.aclose()
            except Exception:
                pass

_YMS_PROXY_ALLOWLIST: dict[str, tuple[re.Pattern[str], ...]] = {
    "GET": (
        re.compile(r"^health$"),
        re.compile(r"^api/yms/lots$"),
        re.compile(r"^api/yms/lots/[A-Za-z0-9_.:-]+/wafers$"),
        re.compile(r"^api/yms/wafers/[A-Za-z0-9_.:-]+$"),
        re.compile(r"^api/yms/analyses$"),
        re.compile(r"^api/yms/analyses/bad-cases\.jsonl$"),
        re.compile(r"^api/yms/analyses/bad-cases/replay$"),
        re.compile(r"^api/yms/analyses/[A-Za-z0-9_.-]+(?:/report\.md)?$"),
        re.compile(r"^api/yms/cases$"),
        re.compile(r"^api/yms/knowledge/search$"),
        re.compile(r"^api/hub/fdc/diagnostics$"),
        re.compile(r"^api/hub/fdc/cases$"),
        re.compile(r"^api/hub/agents$"),
        re.compile(r"^api/hub/benchmarks$"),
        re.compile(r"^api/hub/observability$"),
    ),
    "POST": (
        re.compile(r"^api/yms/analyses/stream$"),
        re.compile(r"^api/yms/analyses/[A-Za-z0-9_.-]+/(?:review|followup)$"),
        re.compile(r"^api/yms/cases/[A-Za-z0-9_.-]+/(?:revoke|restore)$"),
        re.compile(r"^api/hub/fdc/cases/[A-Za-z0-9_.-]+/(?:revoke|restore)$"),
    ),
}

_FDC_PROXY_ALLOWLIST: dict[str, tuple[re.Pattern[str], ...]] = {
    "GET": (
        re.compile(r"^health$"),
        re.compile(r"^api/alarms$"),
        re.compile(r"^api/settings$"),
        re.compile(r"^api/audit/summary$"),
        re.compile(r"^api/knowledge/search$"),
        re.compile(r"^api/knowledge/cases$"),
        re.compile(r"^api/knowledge/chunks$"),
        re.compile(r"^api/analyses/[A-Za-z0-9_-]+/export$"),
        re.compile(r"^api/wafers/[A-Za-z0-9_.:-]+(?:/channel)?$"),
    ),
    "POST": (
        re.compile(r"^api/analyses/stream$"),
        re.compile(r"^api/uploads/analyze/stream$"),
        re.compile(r"^api/analyses/[A-Za-z0-9_-]+/(?:followup|review|promote-case)$"),
    ),
    "PUT": (
        re.compile(r"^api/settings$"),
    ),
}

_FDC_ADMIN_KEY_ROUTES = {("PUT", "api/settings")}
_FDC_PROMOTE_CASE_RE = re.compile(r"^api/analyses/[A-Za-z0-9_-]+/promote-case$")


def _requires_fdc_admin_key(method: str, normalized: str) -> bool:
    """Return True if the upstream FDC route requires FDC_ADMIN_API_KEY."""
    m = method.upper()
    if (m, normalized) in _FDC_ADMIN_KEY_ROUTES:
        return True
    if m == "POST" and _FDC_PROMOTE_CASE_RE.fullmatch(normalized):
        return True
    return False


def _should_inject_fdc_admin_key(method: str, normalized: str, cfg: Settings) -> bool:
    """Return True only when the route's actual Supervisor RBAC gate enforces an API key.

    - PUT api/settings requires min_role='admin' (key enforced if admin OR approver key is configured).
    - POST api/analyses/{id}/promote-case requires min_role='approver' (key enforced ONLY when
      SUPERVISOR_APPROVER_KEY is configured; if only SUPERVISOR_ADMIN_KEY is set, anonymous callers
      pass approver RBAC without a key and MUST NOT receive FDC_ADMIN_API_KEY).
    """
    m = method.upper()
    if (m, normalized) in _FDC_ADMIN_KEY_ROUTES:
        return bool(cfg.supervisor_admin_key or cfg.supervisor_approver_key)
    if m == "POST" and _FDC_PROMOTE_CASE_RE.fullmatch(normalized):
        return bool(cfg.supervisor_approver_key)
    return False

_STRIP_REQ_HEADERS = {
    "host",
    "content-length",
    "accept-encoding",
    "x-api-key",
    "authorization",
    "cookie",
}

_STRIP_RESP_HEADERS = {
    "x-frame-options",
    "content-security-policy",
    "content-encoding",
    "content-length",
    "transfer-encoding",
    "connection",
}


def validate_proxy_target(
    service: str,
    method: str,
    subpath: str,
    allowlist: dict[str, tuple[re.Pattern[str], ...]],
) -> str:
    """Enforce strict method & path allowlist to prevent path traversal or unauthorized admin calls."""
    normalized = subpath.strip("/")
    if (
        not normalized
        or "\\" in subpath
        or "\x00" in subpath
        or "%" in normalized
        or "//" in subpath
        or ".." in normalized.split("/")
    ):
        raise HTTPException(
            status_code=403,
            detail={"code": "proxy_path_forbidden", "message": f"不允许代理的路径：{service}/{subpath}"},
        )
    patterns = allowlist.get(method.upper())
    if not patterns or not any(p.fullmatch(normalized) for p in patterns):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "proxy_method_or_path_forbidden",
                "message": f"不允许代理的接口：{method.upper()} {service}/{normalized}",
            },
        )
    return normalized


def _sanitize_fdc_json(subpath: str, content: bytes) -> bytes:
    """Apply BFF data hygiene for FDC: deduplicate alarm wafers and sort waveform points by ascending time."""
    if not (subpath == "api/alarms" or subpath.startswith("api/wafers/")):
        return content
    try:
        data = json.loads(content.decode("utf-8"))
        modified = False
        if subpath == "api/alarms" and isinstance(data, list):
            seen: set[str] = set()
            deduped = []
            for item in data:
                wid = str(item.get("wafer_id") or "")
                if wid and wid not in seen:
                    seen.add(wid)
                    deduped.append(item)
            data = deduped
            modified = True
        elif subpath.startswith("api/wafers/") and isinstance(data, dict):
            if isinstance(data.get("plot_series"), dict):
                for key, pts in data["plot_series"].items():
                    if isinstance(pts, list):
                        data["plot_series"][key] = sorted(pts, key=lambda p: float(p.get("time") or 0.0))
                modified = True
            if isinstance(data.get("series"), list):
                data["series"] = sorted(data["series"], key=lambda p: float(p.get("time") or 0.0))
                modified = True
        if modified:
            return json.dumps(data, ensure_ascii=False).encode("utf-8")
    except Exception:
        pass
    return content


_MUTATING_GOVERNANCE_SUFFIXES = ("/revoke", "/restore", "/review", "/promote-case")


def _enforce_bff_mutation_rbac(
    request: Request,
    *,
    service: str,
    method: str,
    normalized: str,
    cfg: Settings,
) -> Optional[str]:
    """Enforce Supervisor RBAC on mutating/admin BFF proxy routes before forwarding upstream."""
    if service == "fdc" and (method, normalized) in _FDC_ADMIN_KEY_ROUTES:
        return require_min_role(request, min_role="admin", settings=cfg)
    if method == "POST" and normalized.endswith(_MUTATING_GOVERNANCE_SUFFIXES):
        return require_min_role(request, min_role="approver", settings=cfg)
    return None


def _format_byte_limit(max_bytes: int) -> str:
    if max_bytes >= 1024 * 1024 and max_bytes % (1024 * 1024) == 0:
        return f"{max_bytes // (1024 * 1024)} MB"
    if max_bytes >= 1024 * 1024:
        return f"{max_bytes / (1024 * 1024):.1f} MB"
    if max_bytes >= 1024:
        return f"{max_bytes // 1024} KB"
    return f"{max_bytes} B"


async def _read_bounded_body(
    request: Request,
    max_bytes: int = MAX_PROXY_BODY_BYTES,
    *,
    scope_label: str = "BFF",
) -> bytes:
    """Read request body with strict byte cap to protect 2GB ECS from memory exhaustion."""
    limit_label = _format_byte_limit(max_bytes)
    raw_len = (request.headers.get("content-length") or "").strip()
    if raw_len:
        try:
            if int(raw_len) > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail={
                        "code": "payload_too_large",
                        "max_bytes": max_bytes,
                        "message": f"请求体超过 {scope_label} 安全上限（{limit_label}），请精简后重试。",
                    },
                )
        except ValueError:
            pass

    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail={
                    "code": "payload_too_large",
                    "max_bytes": max_bytes,
                    "message": f"请求体超过 {scope_label} 安全上限（{limit_label}），请精简后重试。",
                },
            )
    return bytes(buf)


async def _proxy_request(
    *,
    request: Request,
    service: str,
    base_url: str,
    subpath: str,
    allowlist: dict[str, tuple[re.Pattern[str], ...]],
    cfg: Settings,
    extra_headers: Optional[Dict[str, str]] = None,
    sse_format: str = "yms",
) -> Response:
    method = request.method.upper()
    normalized = validate_proxy_target(service, method, subpath, allowlist)
    actor_role = _enforce_bff_mutation_rbac(
        request,
        service=service,
        method=method,
        normalized=normalized,
        cfg=cfg,
    )

    query_str = request.url.query
    if service == "fdc" and normalized == "api/knowledge/cases":
        parsed_qs = parse_qs(query_str, keep_blank_values=True)
        if "q" not in parsed_qs:
            query_str = f"{query_str}&q=" if query_str else "q="

    target_url = f"{base_url.rstrip('/')}/{normalized}"
    if query_str:
        target_url = f"{target_url}?{query_str}"

    req_headers = {
        k: v for k, v in request.headers.items() if k.lower() not in _STRIP_REQ_HEADERS
    }
    if extra_headers:
        req_headers.update(extra_headers)
    effective_max_body_bytes = (
        MAX_PROXY_BODY_BYTES
        if MAX_PROXY_BODY_BYTES != _DEFAULT_MAX_PROXY_BODY_BYTES
        else cfg.max_json_body_bytes
    )
    body = await _read_bounded_body(request, max_bytes=effective_max_body_bytes)

    is_stream = normalized.endswith("/stream")
    if is_stream:
        async def _stream_generator():
            try:
                client = get_bff_http_client()
                async with client.stream(
                    method,
                    target_url,
                    headers=req_headers,
                    content=body,
                    timeout=httpx.Timeout(connect=3.0, read=60.0, write=10.0, pool=3.0),
                ) as upstream:
                    if upstream.status_code >= 400:
                        err_raw = (await upstream.aread()).decode("utf-8", errors="replace").strip()
                        err_detail = err_raw[:300]
                        try:
                            parsed = json.loads(err_raw)
                            if isinstance(parsed, dict) and parsed.get("detail"):
                                d_val = parsed["detail"]
                                err_detail = (
                                    d_val
                                    if isinstance(d_val, str)
                                    else json.dumps(d_val, ensure_ascii=False)
                                )
                        except Exception:
                            pass
                        msg = f"{service.upper()} 服务返回 HTTP {upstream.status_code}: {err_detail or '请求失败'}"
                        if sse_format == "fdc":
                            yield f"data: {json.dumps({'stage': 'error', 'message': msg}, ensure_ascii=False)}\n\n".encode("utf-8")
                        else:
                            yield f"event: error\ndata: {json.dumps({'error': msg}, ensure_ascii=False)}\n\n".encode("utf-8")
                        return
                    async for chunk in upstream.aiter_bytes():
                        if await request.is_disconnected():
                            break
                        yield chunk
            except (asyncio.CancelledError, GeneratorExit):
                # Client disconnected mid-stream; re-raise so context manager closes upstream stream cleanly
                raise
            except Exception as exc:
                try:
                    if await request.is_disconnected():
                        return
                except Exception:
                    pass
                msg = f"{service.upper()} 专家服务连接超时或不可达（{type(exc).__name__}）"
                if sse_format == "fdc":
                    yield f"data: {json.dumps({'stage': 'error', 'message': msg}, ensure_ascii=False)}\n\n".encode("utf-8")
                else:
                    yield f"event: error\ndata: {json.dumps({'error': msg}, ensure_ascii=False)}\n\n".encode("utf-8")

        return StreamingResponse(
            _stream_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    read_timeout = 35.0 if method in {"POST", "PUT", "PATCH"} else 15.0
    try:
        client = get_bff_http_client()
        upstream = await client.request(
            method,
            target_url,
            headers=req_headers,
            content=body,
            timeout=httpx.Timeout(connect=3.0, read=read_timeout, write=10.0, pool=3.0),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "upstream_unreachable",
                "service": service,
                "message": f"{service.upper()} 专家服务暂不可达或响应超时（{type(exc).__name__}），请检查后台进程状态。",
            },
        ) from exc

    if actor_role and 200 <= upstream.status_code < 300:
        try:
            await asyncio.to_thread(
                get_sqlite_store(cfg.supervisor_db_path).record_audit_event,
                actor_role=actor_role,
                action=f"bff_{service}_mutation",
                detail={"method": method, "subpath": normalized, "status_code": upstream.status_code},
                trace_id=(request.headers.get("X-Trace-ID") or "").strip(),
            )
        except Exception:
            pass

    resp_headers = {
        k: v for k, v in upstream.headers.items() if k.lower() not in _STRIP_RESP_HEADERS
    }
    content_type = upstream.headers.get("content-type", "")
    content = upstream.content
    if service == "fdc" and upstream.status_code == 200 and "application/json" in content_type:
        content = _sanitize_fdc_json(normalized, content)

    return Response(
        content=content,
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=content_type.split(";")[0] if content_type else None,
    )


@router.api_route("/api/yms/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
@router.api_route("/api/yms", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
async def proxy_yms_service(request: Request, subpath: str = "") -> Response:
    """Lightweight BFF reverse proxy to semiconductor-yms-agent (:8002)."""
    cfg = get_settings()
    return await _proxy_request(
        request=request,
        service="yms",
        base_url=cfg.yms_base_url,
        subpath=subpath,
        allowlist=_YMS_PROXY_ALLOWLIST,
        cfg=cfg,
        sse_format="yms",
    )


@router.api_route("/api/fdc/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
@router.api_route("/api/fdc", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
async def proxy_fdc_service(request: Request, subpath: str = "") -> Response:
    """Lightweight BFF reverse proxy to semiconductor-fdc-agent (:8001)."""
    cfg = get_settings()
    extra_headers: Dict[str, str] = {}
    fdc_admin_key = os.getenv("FDC_ADMIN_API_KEY", "").strip()
    normalized = subpath.strip("/")
    if (
        fdc_admin_key
        and _should_inject_fdc_admin_key(request.method.upper(), normalized, cfg)
    ):
        extra_headers["X-API-Key"] = fdc_admin_key
    return await _proxy_request(
        request=request,
        service="fdc",
        base_url=cfg.fdc_base_url,
        subpath=subpath,
        allowlist=_FDC_PROXY_ALLOWLIST,
        cfg=cfg,
        extra_headers=extra_headers or None,
        sse_format="fdc",
    )
