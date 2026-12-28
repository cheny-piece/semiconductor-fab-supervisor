from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
import httpx

from app.config import get_settings

router = APIRouter(tags=["bff-proxy"])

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


async def _proxy_request(
    *,
    request: Request,
    service: str,
    base_url: str,
    subpath: str,
    allowlist: dict[str, tuple[re.Pattern[str], ...]],
    extra_headers: Optional[Dict[str, str]] = None,
    sse_format: str = "yms",
) -> Response:
    method = request.method.upper()
    normalized = validate_proxy_target(service, method, subpath, allowlist)
    query_str = request.url.query
    if service == "fdc" and normalized == "api/knowledge/cases" and "q=" not in query_str:
        query_str = f"{query_str}&q=" if query_str else "q="

    target_url = f"{base_url.rstrip('/')}/{normalized}"
    if query_str:
        target_url = f"{target_url}?{query_str}"

    req_headers = {
        k: v for k, v in request.headers.items() if k.lower() not in _STRIP_REQ_HEADERS
    }
    if extra_headers:
        req_headers.update(extra_headers)
    body = await request.body()

    is_stream = normalized.endswith("/stream") or "text/event-stream" in request.headers.get("accept", "")
    if is_stream:
        async def _stream_generator():
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=3.0, read=60.0, write=10.0, pool=3.0),
                    trust_env=False,
                ) as client:
                    async with client.stream(method, target_url, headers=req_headers, content=body) as upstream:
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
                            yield chunk
            except Exception as exc:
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
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(connect=3.0, read=read_timeout, write=10.0, pool=3.0),
            trust_env=False,
        ) as client:
            upstream = await client.request(method, target_url, headers=req_headers, content=body)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "upstream_unreachable",
                "service": service,
                "message": f"{service.upper()} 专家服务暂不可达或响应超时（{type(exc).__name__}），请检查后台进程状态。",
            },
        ) from exc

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
    if fdc_admin_key and (request.method.upper(), normalized) in _FDC_ADMIN_KEY_ROUTES:
        extra_headers["X-API-Key"] = fdc_admin_key
    return await _proxy_request(
        request=request,
        service="fdc",
        base_url=cfg.fdc_base_url,
        subpath=subpath,
        allowlist=_FDC_PROXY_ALLOWLIST,
        extra_headers=extra_headers or None,
        sse_format="fdc",
    )
