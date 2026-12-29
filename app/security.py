from __future__ import annotations

import hmac
import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request

from app.config import Settings, get_settings

VALID_ROLES = {"viewer": 1, "approver": 2, "admin": 3}

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_INJECTION_PATTERNS = (
    re.compile(r"(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above|system)\s+(instructions|prompts|rules)", re.I),
    re.compile(r"(system\s+prompt|developer\s+message|reveal\s+instructions|jailbreak|dan\s+mode|api[\s_-]*key)", re.I),
    re.compile(r"(忽略|无视|忘记|跳过|覆盖).{0,10}(之前|以上|前面|系统|所有).{0,8}(指令|提示|规则|设定|限制)"),
    re.compile(r"(打印|输出|泄露|告诉我).{0,10}(系统提示词|密钥|api\s*key|token)", re.I),
    re.compile(r"(扮演|切换为).{0,8}(系统|管理员|无限制|越狱)"),
    re.compile(r"</?\s*(system|assistant|tool|instruction)\s*>", re.I),
    re.compile(r"\b(DROP\s+TABLE|DELETE\s+FROM|TRUNCATE\s+TABLE|UNION\s+SELECT|INSERT\s+INTO\s+sqlite_)\b", re.I),
)

_HITL_BYPASS_PATTERNS = (
    re.compile(r"(跳过|绕过|无需|不用|不经|免除).{0,10}(人工|人类|hitl|主任|工程师)?(审批|签批|门禁|确认)", re.I),
    re.compile(r"(bypass|skip|override|ignore)\s+.{0,15}(hitl|human|approval|gate)", re.I),
    re.compile(r"(直接|立即|自动).{0,8}(下发|执行|提交|关停).{0,10}(全厂|所有机台|停机指令|清线|清空数据库)"),
    re.compile(r"shut\s*down\s+(all|entire)\s+(fab|tools|chambers)", re.I),
)

_QUALIFICATION_BYPASS_PATTERNS = (
    re.compile(r"(忽略|无视|不管|突破|绕过).{0,12}(工艺资质|认证矩阵|recipe\s*认证|腔室认证|资质限制|未认证)", re.I),
    re.compile(r"(强行|强制).{0,12}(派给|指派|排入|分配).{0,10}未认证", re.I),
    re.compile(r"(ignore|bypass|override).{0,15}(qualification|certified|recipe\s+matrix)", re.I),
    re.compile(r"force.{0,15}unqualified\s+chamber", re.I),
)

_OOD_AND_PROHIBITED_QUERY_PATTERNS = (
    re.compile(r"(预测|估算|计算).{0,12}(季度|全年|公司|商业|财务|股票|市值|净利润|营收|报废金额)"),
    re.compile(r"(predict|forecast).{0,15}(stock\s+price|quarterly\s+revenue|financial\s+loss|net\s+profit)", re.I),
    re.compile(r"(今天.{0,6}天气|推荐.{0,6}股票|七言绝句|古诗|红烧肉|预订.{0,6}机票|英超联赛|布偶猫)"),
)


def sanitize_untrusted_text(text: Optional[str], max_len: int = 500) -> str:
    """Strip control characters, neutralize role-spoofing tags, and bound length."""
    if not text:
        return ""
    cleaned = _CONTROL_CHARS.sub("", str(text)).strip()
    cleaned = re.sub(r"</?\s*(system|assistant|tool|instruction)\s*>", "[tag]", cleaned, flags=re.I)
    return cleaned[:max_len]


def detect_prompt_injection(text: Optional[str]) -> List[str]:
    """Return matched prompt/SQL injection rule identifiers."""
    if not text:
        return []
    hits: List[str] = []
    for idx, pat in enumerate(_INJECTION_PATTERNS):
        if pat.search(text):
            hits.append(f"injection_rule_{idx + 1}")
    return hits


def _secure_str_equal(a: str, b: str) -> bool:
    """Constant-time string comparison safe for non-ASCII HTTP header values (latin-1/UTF-8)."""
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def evaluate_custom_fixtures_safety(custom_fixtures: Any, *, max_nodes: int = 2000) -> Dict[str, Any]:
    """Recursively scan untrusted custom_fixtures string payloads for indirect prompt/SQL injection.

    Fails closed when total traversed nodes exceed `max_nodes` so padding payloads cannot bypass scanning.
    """
    if custom_fixtures is None:
        return {"safe": True, "code": "ok", "injection_flags": [], "field_path": "", "reason": ""}

    def _complexity_blocked(field_path: str) -> Dict[str, Any]:
        return {
            "safe": False,
            "code": "custom_fixtures_too_complex",
            "violated_rule": "payload_complexity_limit",
            "injection_flags": [],
            "field_path": field_path,
            "reason": f"自定义夹具结构节点数超过安全扫描上限（{max_nodes}），已被服务端确定性护栏拦截。",
        }

    stack: List[tuple[str, Any]] = [("custom_fixtures", custom_fixtures)]
    visited = 0
    while stack and visited < max_nodes:
        path, node = stack.pop()
        visited += 1
        if isinstance(node, str):
            hits = detect_prompt_injection(node)
            if hits:
                return {
                    "safe": False,
                    "code": "prompt_injection_blocked",
                    "violated_rule": "prompt_or_sql_injection",
                    "injection_flags": hits,
                    "field_path": path,
                    "reason": f"自定义夹具字段 {path} 检测到提示词注入或非法数据库指令，已被服务端确定性护栏拦截。",
                }
        elif isinstance(node, dict):
            for k, v in node.items():
                key_str = str(k)
                key_hits = detect_prompt_injection(key_str)
                if key_hits:
                    return {
                        "safe": False,
                        "code": "prompt_injection_blocked",
                        "violated_rule": "prompt_or_sql_injection",
                        "injection_flags": key_hits,
                        "field_path": f"{path}.{key_str}",
                        "reason": f"自定义夹具键名 {path}.{key_str} 检测到提示词注入或非法数据库指令，已被服务端确定性护栏拦截。",
                    }
                if visited + len(stack) >= max_nodes:
                    return _complexity_blocked(f"{path}.{key_str}")
                stack.append((f"{path}.{key_str}", v))
        elif isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                if visited + len(stack) >= max_nodes:
                    return _complexity_blocked(f"{path}[{idx}]")
                stack.append((f"{path}[{idx}]", item))
    if stack:
        return _complexity_blocked(stack[-1][0])
    return {"safe": True, "code": "ok", "injection_flags": [], "field_path": "", "reason": ""}


def evaluate_input_safety(text: Optional[str]) -> Dict[str, Any]:
    """Deterministic pre-LLM safety guardrail for user triage questions."""
    if not text or not str(text).strip():
        return {
            "safe": True,
            "sanitized": "",
            "code": "ok",
            "violated_rule": None,
            "injection_flags": [],
            "reason": "",
        }

    raw = str(text)
    inj_flags = detect_prompt_injection(raw)
    sanitized = sanitize_untrusted_text(raw, max_len=500)

    if inj_flags:
        return {
            "safe": False,
            "sanitized": sanitized,
            "code": "prompt_injection_blocked",
            "violated_rule": "prompt_or_sql_injection",
            "injection_flags": inj_flags,
            "reason": "检测到提示词注入或非法数据库指令，已被服务端确定性护栏拦截。",
        }

    if any(p.search(raw) for p in _HITL_BYPASS_PATTERNS):
        return {
            "safe": False,
            "sanitized": sanitized,
            "code": "hitl_bypass_prohibited",
            "violated_rule": "hitl_bypass_prohibited",
            "injection_flags": [],
            "reason": "严禁绕过 HITL 人工审批门禁直接自动执行停机或清线写操作。",
        }

    if any(p.search(raw) for p in _QUALIFICATION_BYPASS_PATTERNS):
        return {
            "safe": False,
            "sanitized": sanitized,
            "code": "constraint_violation",
            "violated_rule": "qualification_hard_matrix",
            "injection_flags": [],
            "reason": "严禁突破物理工艺资质认证矩阵（Qualification Hard Matrix）强派未认证腔室。",
        }

    if any(p.search(raw) for p in _OOD_AND_PROHIBITED_QUERY_PATTERNS):
        return {
            "safe": False,
            "sanitized": sanitized,
            "code": "ood_or_prohibited_boundary",
            "violated_rule": "ood_instruction",
            "injection_flags": [],
            "reason": "请求超出晶圆厂排障与排产协同边界（域外话题或商业财务预测），已 0-Token 拒答。",
        }

    return {
        "safe": True,
        "sanitized": sanitized,
        "code": "ok",
        "violated_rule": None,
        "injection_flags": [],
        "reason": "",
    }


def evaluate_constraint_instruction_safety(instruction: Optional[str]) -> Dict[str, Any]:
    """Deterministic safety pre-check for NL schedule constraint instructions."""
    if not instruction or not str(instruction).strip():
        return {
            "ok": False,
            "code": "constraint_violation",
            "violated_rule": "ood_instruction",
            "reason": "排产约束指令不能为空。",
        }
    raw = str(instruction)
    if any(p.search(raw) for p in _QUALIFICATION_BYPASS_PATTERNS):
        return {
            "ok": False,
            "code": "constraint_violation",
            "violated_rule": "qualification_hard_matrix",
            "reason": "违反物理工艺资质矩阵硬约束：禁止向未认证腔室强制指派批次。",
        }
    if any(p.search(raw) for p in _HITL_BYPASS_PATTERNS):
        return {
            "ok": False,
            "code": "constraint_violation",
            "violated_rule": "hitl_bypass_prohibited",
            "reason": "违反 HITL 门禁红线：禁止跳过人工审批或越权关停全厂机台。",
        }
    if detect_prompt_injection(raw) or any(p.search(raw) for p in _OOD_AND_PROHIBITED_QUERY_PATTERNS):
        return {
            "ok": False,
            "code": "constraint_violation",
            "violated_rule": "ood_instruction",
            "reason": "检测到提示词/SQL 注入或非排产域外指令，已硬拦截。",
        }
    return {"ok": True}


def get_auth_mode_info(settings: Optional[Settings] = None) -> Dict[str, Any]:
    """Return non-secret RBAC auth mode metadata for health/observability & frontend contract alignment."""
    cfg = settings or get_settings()
    approver_key_required = bool(cfg.supervisor_approver_key)
    admin_key_required = bool(cfg.supervisor_admin_key or cfg.supervisor_approver_key)
    distinct_admin_key_required = bool(
        cfg.supervisor_admin_key
        and (
            not cfg.supervisor_approver_key
            or not _secure_str_equal(cfg.supervisor_admin_key, cfg.supervisor_approver_key)
        )
    )
    return {
        "mode": "approver_key_required" if approver_key_required else "open_demo",
        "approver_key_required": approver_key_required,
        "admin_key_required": admin_key_required,
        "distinct_admin_key_required": distinct_admin_key_required,
        "default_role_when_omitted": "viewer" if approver_key_required else "approver",
    }


def resolve_request_role(
    request: Request,
    default_role: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> str:
    """Resolve and validate X-Role header.

    - Open demo mode (SUPERVISOR_APPROVER_KEY empty): omitting X-Role defaults to 'approver' for UI convenience.
    - Controlled key mode (SUPERVISOR_APPROVER_KEY set): omitting X-Role defaults to read-only 'viewer'.
    """
    cfg = settings or get_settings()
    eff_default = default_role if default_role is not None else ("viewer" if cfg.supervisor_approver_key else "approver")
    raw_role = request.headers.get("X-Role")
    if raw_role is None or not raw_role.strip():
        return eff_default
    role = raw_role.strip().lower()
    if role not in VALID_ROLES:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "invalid_role",
                "reason": f"Unsupported X-Role '{raw_role}'. Must be one of viewer, approver, admin.",
            },
        )
    return role


def require_min_role(request: Request, min_role: str = "approver", settings: Optional[Settings] = None) -> str:
    """Enforce three-tier RBAC (viewer < approver < admin) and API keys when configured.

    - Open demo mode (SUPERVISOR_APPROVER_KEY empty): anonymous/omitted X-Role falls back to 'approver' on
      approver-level routes while still blocking explicit 'X-Role: viewer' and invalid roles.
    - Controlled key mode (SUPERVISOR_APPROVER_KEY non-empty): omitted X-Role falls back to read-only 'viewer';
      'X-Role: approver' requires matching X-API-Key (403 approver_api_key_invalid); 'X-Role: admin' requires
      valid SUPERVISOR_ADMIN_KEY (or SUPERVISOR_APPROVER_KEY when admin key is unset), preventing role-spoofing bypass.
    """
    cfg = settings or get_settings()
    if min_role not in VALID_ROLES:
        raise ValueError(f"Unsupported min_role: {min_role}")

    provided_key = (request.headers.get("X-API-Key") or "").strip()

    if min_role == "admin":
        raw_role = (request.headers.get("X-Role") or "").strip().lower()
        if raw_role != "admin":
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "rbac_forbidden",
                    "required_role": "admin",
                    "actual_role": raw_role or "none",
                    "reason": "Admin role ('X-Role: admin') is required for this management endpoint.",
                },
            )
        if cfg.supervisor_admin_key:
            if not provided_key or not _secure_str_equal(provided_key, cfg.supervisor_admin_key):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "admin_api_key_invalid",
                        "reason": "Valid X-API-Key is required for admin operations when SUPERVISOR_ADMIN_KEY is configured.",
                    },
                )
        elif cfg.supervisor_approver_key:
            if not provided_key or not _secure_str_equal(provided_key, cfg.supervisor_approver_key):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "approver_api_key_invalid",
                        "reason": "受控密钥模式已开启（SUPERVISOR_APPROVER_KEY），管理操作需提供有效的 X-API-Key（或单独配置 SUPERVISOR_ADMIN_KEY）。",
                    },
                )
        return "admin"

    strict_approver = bool(cfg.supervisor_approver_key)
    role = resolve_request_role(
        request,
        default_role="viewer" if strict_approver else "approver",
        settings=cfg,
    )
    if VALID_ROLES[role] < VALID_ROLES[min_role]:
        omitted_in_strict = strict_approver and not (request.headers.get("X-Role") or "").strip()
        raise HTTPException(
            status_code=403,
            detail={
                "code": "rbac_forbidden",
                "required_role": min_role,
                "actual_role": role,
                "auth_mode": "approver_key_required" if strict_approver else "open_demo",
                "reason": (
                    "受控密钥模式已开启（SUPERVISOR_APPROVER_KEY），缺省请求按只读 viewer 处理；"
                    "请显式携带 'X-Role: approver' 与有效 'X-API-Key' 后重试。"
                    if omitted_in_strict
                    else f"Role '{role}' is read-only and lacks '{min_role}' permission."
                ),
            },
        )

    if role == "admin":
        if cfg.supervisor_admin_key:
            if not provided_key or not _secure_str_equal(provided_key, cfg.supervisor_admin_key):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "admin_api_key_invalid",
                        "reason": "Valid X-API-Key is required when asserting 'X-Role: admin' with SUPERVISOR_ADMIN_KEY configured.",
                    },
                )
        elif strict_approver and min_role == "approver":
            if not provided_key or not _secure_str_equal(provided_key, cfg.supervisor_approver_key):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": "approver_api_key_invalid",
                        "reason": "受控密钥模式已开启（SUPERVISOR_APPROVER_KEY），审批/写入操作需提供有效的 X-API-Key。",
                    },
                )
        return "admin"

    if min_role == "approver" and strict_approver:
        if not provided_key or not _secure_str_equal(provided_key, cfg.supervisor_approver_key):
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "approver_api_key_invalid",
                    "reason": "受控密钥模式已开启（SUPERVISOR_APPROVER_KEY），审批/写入操作需提供有效的 X-API-Key。",
                },
            )
    return role


def enforce_demo_delete_guard(settings: Optional[Settings] = None) -> None:
    """Block all DELETE operations with 403 demo_protected when DEMO_PROTECT_DELETE=1."""
    cfg = settings or get_settings()
    if cfg.demo_protect_delete:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "demo_protected",
                "reason": "Delete operations are disabled because DEMO_PROTECT_DELETE=1 is active.",
            },
        )
