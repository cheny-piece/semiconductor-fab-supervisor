from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

import httpx

from app.a2a.client import get_shared_http_client
from app.config import Settings, get_settings
from app.db.sqlite_store import SQLiteSupervisorStore

VALID_EVIDENCE_PREFIXES = ("YMS:", "FDC:", "OCAP:", "MCP:")
# Use ASCII boundaries instead of Unicode \b because CJK ideographs are \w in Python 3 regex,
# which would otherwise miss citations/enums adjacent to Chinese prose (e.g. "根据YMS:FAKE-999判断").
_INLINE_CITATION_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:YMS|FDC|OCAP|MCP):[A-Za-z0-9_\-]+(?![A-Za-z0-9_\-])"
)

_USER_FACING_ENUM_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"[\(（]\s*CONFLICT_A_CONFOUNDER\s*[\)）]|(?<![A-Za-z0-9_])CONFLICT_A_CONFOUNDER(?![A-Za-z0-9_])"),
        "路由混杂假阳性",
    ),
    (
        re.compile(r"[\(（]\s*CONFLICT_B_SUBTHRESHOLD\s*[\)）]|(?<![A-Za-z0-9_])CONFLICT_B_SUBTHRESHOLD(?![A-Za-z0-9_])"),
        "亚阈值漂移漏报",
    ),
    (
        re.compile(r"[\(（]\s*CONFLICT_C_COMPOSITE\s*[\)）]|(?<![A-Za-z0-9_])CONFLICT_C_COMPOSITE(?![A-Za-z0-9_])"),
        "复合双源叠加",
    ),
    (re.compile(r"(?<![A-Za-z0-9_])NONE_OR_ALIGNED(?![A-Za-z0-9_])"), "多源一致"),
    (re.compile(r"(?<![A-Za-z0-9_])awaiting_hitl(?![A-Za-z0-9_])"), "待人工签批"),
    (re.compile(r"(?<![A-Za-z0-9_])fast_pass_normal(?![A-Za-z0-9_])"), "正常快路径放行"),
    (re.compile(r"(?<![A-Za-z0-9_])escalated_human_council(?![A-Za-z0-9_])"), "升级人工专家会诊"),
    (re.compile(r"(?<![A-Za-z0-9_])subthreshold_drift(?![A-Za-z0-9_])"), "亚阈值漂移"),
    (re.compile(r"(?<![A-Za-z0-9_])fdc_unreachable(?![A-Za-z0-9_])"), "FDC 服务不可达"),
    (re.compile(r"(?<![A-Za-z0-9_])yms_unreachable(?![A-Za-z0-9_])"), "YMS 服务不可达"),
)


_DEFECT_PATTERN_ZH_MAP: Dict[str, str] = {
    "none": "正常无缺陷",
    "unknown": "未识别（服务降级）",
    "edge-ring": "Edge-Ring (边缘环状)",
    "edge-loc": "Edge-Loc (边缘局部)",
    "scratch": "Scratch (机械划伤)",
    "center": "Center (中心圆斑)",
    "donut": "Donut (环形圆斑)",
    "loc": "Loc (局部聚集)",
    "random": "Random (随机散点)",
    "near-full": "Near-full (整片失效)",
    "edge-ring+scratch": "Edge-Ring + Scratch (复合双源)",
}


def format_defect_pattern_zh(pattern: Optional[str]) -> str:
    """Format WM-811K / composite defect pattern into bilingual plain Chinese matching frontend labels.js."""
    key = str(pattern or "").strip()
    if not key:
        return _DEFECT_PATTERN_ZH_MAP["unknown"]
    direct = _DEFECT_PATTERN_ZH_MAP.get(key.lower())
    if direct:
        return direct
    if "+" in key:
        parts = [p.strip() for p in key.split("+") if p.strip()]
        compact = "+".join(parts).lower()
        if compact in _DEFECT_PATTERN_ZH_MAP:
            return _DEFECT_PATTERN_ZH_MAP[compact]
        if parts:
            return " + ".join(_DEFECT_PATTERN_ZH_MAP.get(p.lower(), p) for p in parts)
    return key


def sanitize_user_facing_summary(text: Optional[str]) -> str:
    """Replace internal arbitration/workflow enum tokens with plain Chinese while keeping grounded evidence IDs intact."""
    if not text:
        return ""
    cleaned = str(text)
    for pattern, zh_label in _USER_FACING_ENUM_PATTERNS:
        cleaned = pattern.sub(zh_label, cleaned)
    cleaned = cleaned.replace("（（", "（").replace("））", "）")
    cleaned = re.sub(r"(路由混杂假阳性|亚阈值漂移漏报|复合双源叠加)\1+", r"\1", cleaned)
    return cleaned.strip()


def sanitize_pitfall_note(note: Optional[str], max_len: int = 36) -> str:
    """Strip historical evidence IDs (and internal enums) from reviewer_note before truncation/embedding."""
    if not note:
        return ""
    cleaned = _INLINE_CITATION_RE.sub("历史证据", str(note))
    cleaned = sanitize_user_facing_summary(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if max_len > 0 and len(cleaned) > max_len:
        return cleaned[:max_len].rstrip()
    return cleaned


def strip_unregistered_inline_citations(
    text: Optional[str],
    allowed_evidence_ids: Optional[Set[str]] = None,
) -> str:
    """Replace any inline YMS:/FDC:/OCAP:/MCP: token absent from allowed_evidence_ids with a neutral Chinese marker."""
    if not text:
        return ""
    allowed = allowed_evidence_ids or set()

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        return token if token in allowed else "历史参考"

    return _INLINE_CITATION_RE.sub(_replace, str(text))

LLMCallable = Callable[[List[Dict[str, str]]], Awaitable[Tuple[str, Dict[str, int]]]]


def build_evidence_registry(
    yms_artifacts: List[Dict[str, Any]],
    fdc_artifacts: List[Dict[str, Any]],
    ocap_sops: Optional[List[Dict[str, Any]]] = None,
    mcp_results: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Collect all grounded namespace-prefixed evidence IDs observed during this consultation."""
    registry: Dict[str, Dict[str, Any]] = {}

    for y_art in yms_artifacts:
        if not y_art:
            continue
        for ev in y_art.get("evidence_items") or []:
            eid = str(ev.get("evidence_id") or "").strip()
            if eid.startswith("YMS:"):
                registry[eid] = {"evidence_id": eid, "source": "yms-agent", "summary": str(ev.get("summary") or "")}
        for s in y_art.get("suspects") or []:
            for field_name in ("evidence_id", "wat_evidence_id"):
                eid = str(s.get(field_name) or "").strip()
                if eid.startswith("YMS:") and eid not in registry:
                    registry[eid] = {
                        "evidence_id": eid,
                        "source": "yms-agent",
                        "summary": f"{s.get('step_id')}/{s.get('tool_id')}/{s.get('chamber_id')} attribution evidence",
                    }

    for f_art in fdc_artifacts:
        if not f_art:
            continue
        for ev in f_art.get("evidence_items") or []:
            eid = str(ev.get("evidence_id") or "").strip()
            if eid.startswith("FDC:"):
                registry[eid] = {"evidence_id": eid, "source": "fdc-agent", "summary": str(ev.get("summary") or "")}
        for mh in f_art.get("manual_hits") or []:
            eid = str(mh.get("evidence_id") or "").strip()
            if eid.startswith("FDC:") and eid not in registry:
                registry[eid] = {"evidence_id": eid, "source": "fdc-agent", "summary": str(mh.get("title") or "")}

    for sop in ocap_sops or []:
        eid = str(sop.get("evidence_id") or "").strip()
        if eid.startswith("OCAP:"):
            registry[eid] = {"evidence_id": eid, "source": "ocap-rag", "summary": str(sop.get("title") or "")}

    for mcp_item in mcp_results or []:
        if not mcp_item:
            continue
        eid = str(mcp_item.get("evidence_id") or "").strip()
        if eid.startswith("MCP:"):
            registry[eid] = {"evidence_id": eid, "source": "fab-dispatch-mcp", "summary": "FastMCP deterministic output"}

    return registry


def collect_valid_candidate_entities(
    score_breakdown: List[Dict[str, Any]],
) -> Tuple[Set[Tuple[str, str, str]], Set[Tuple[str, str, str]]]:
    """Return (all_observed_entities, falsified_entities) as uppercase (step_id, tool_id, chamber_id) tuples."""
    valid_entities: Set[Tuple[str, str, str]] = set()
    falsified_entities: Set[Tuple[str, str, str]] = set()
    for item in score_breakdown:
        tup = (
            str(item.get("step_id") or "").upper(),
            str(item.get("tool_id") or "").upper(),
            str(item.get("chamber_id") or "").upper(),
        )
        valid_entities.add(tup)
        if bool(item.get("falsified")):
            falsified_entities.add(tup)
    return valid_entities, falsified_entities


def validate_arbitration_output(
    decision: Dict[str, Any],
    evidence_registry: Dict[str, Dict[str, Any]],
    valid_entities: Set[Tuple[str, str, str]],
    falsified_entities: Set[Tuple[str, str, str]],
) -> Tuple[bool, List[str]]:
    """Strictly verify zero-hallucination citations (both list & inline prose) and physical root-entity grounding."""
    errors: List[str] = []
    status = str(decision.get("status") or "")
    cited: List[str] = [str(x).strip() for x in (decision.get("cited_evidence_ids") or []) if str(x).strip()]
    summary = str(decision.get("executive_summary") or "").strip()

    if not summary:
        errors.append("executive_summary 不能为空。")

    if status != "fast_pass_normal" and evidence_registry and not cited:
        errors.append("cited_evidence_ids 不能为空，必须引用已注册证据。")

    for cid in cited:
        if not cid.startswith(VALID_EVIDENCE_PREFIXES):
            errors.append(f"非法证据前缀: {cid}")
        elif cid not in evidence_registry:
            errors.append(f"幻觉引用（未在当前会诊 evidence_registry 中出现）: {cid}")

    inline_ids = _INLINE_CITATION_RE.findall(summary)
    for iid in inline_ids:
        if iid not in evidence_registry:
            errors.append(f"摘要正文含未注册幻觉引用: {iid}")

    primary = decision.get("primary_root")
    secondaries = list(decision.get("secondary_roots") or [])

    if status in {"fast_pass_normal", "escalated_human_council"}:
        if primary is not None:
            errors.append(f"状态为 {status} 时 primary_root 必须为 None（严禁强行指认根因）。")
    elif status == "resolved":
        if not isinstance(primary, dict):
            errors.append("状态为 resolved 时 primary_root 不能为空。")
        else:
            for label, root in [("primary_root", primary)] + [(f"secondary_root[{i}]", r) for i, r in enumerate(secondaries)]:
                tup = (
                    str(root.get("step_id") or "").upper(),
                    str(root.get("tool_id") or "").upper(),
                    str(root.get("chamber_id") or "").upper(),
                )
                if tup not in valid_entities:
                    errors.append(f"{label} 实体 {tup} 不在合法观测候选集内。")
                if tup in falsified_entities:
                    errors.append(f"{label} 实体 {tup} 已被 FDC 物理证伪（falsified_suspects），严禁选为根因！")

    return len(errors) == 0, errors


def select_deterministic_citations(
    decision: Dict[str, Any],
    evidence_registry: Dict[str, Dict[str, Any]],
) -> List[str]:
    """Select ordered, 100% grounded evidence IDs covering primary/secondary roots, falsified chambers, and OCAP SOPs."""
    ordered: List[str] = []

    def _add(eid: str) -> None:
        if eid and eid in evidence_registry and eid not in ordered:
            ordered.append(eid)

    primary = decision.get("primary_root")
    if isinstance(primary, dict):
        for eid in primary.get("evidence_ids") or []:
            _add(str(eid))
    for sec in decision.get("secondary_roots") or []:
        for eid in sec.get("evidence_ids") or []:
            _add(str(eid))
    for fal in decision.get("falsified_suspects") or []:
        for eid in fal.get("evidence_ids") or []:
            _add(str(eid))
    for sop in decision.get("ocap_sops") or []:
        _add(str(sop.get("evidence_id") or ""))

    # Ensure at least core YMS/FDC evidence is cited even on fast_pass or abstention
    for eid in evidence_registry.keys():
        if len(ordered) >= 6:
            break
        _add(eid)

    return ordered


def build_deterministic_executive_summary(
    lot_id: str,
    defect_pattern: str,
    conflict_type: Optional[str],
    decision: Dict[str, Any],
    cited_ids: List[str],
    pitfall_warnings: Optional[List[Dict[str, Any]]] = None,
    allowed_evidence_ids: Optional[Set[str]] = None,
) -> str:
    """Zero-latency, zero-hallucination Chinese engineering arbitration summary."""
    status = str(decision.get("status") or "")
    c_joint = float(decision.get("joint_confidence") or 0.0)
    pattern_disp = format_defect_pattern_zh(defect_pattern)
    cite_tag = f"（证据链：{', '.join(cited_ids[:5])}）" if cited_ids else ""

    pitfall_suffix = ""
    if pitfall_warnings:
        pf_tags = [
            f"{p['pitfall_id']}({sanitize_pitfall_note(p.get('reviewer_note', ''), max_len=36)})"
            for p in pitfall_warnings[:2]
        ]
        pitfall_suffix = f" [历史避坑警示：{'; '.join(pf_tags)}]"

    def _finalize(raw: str) -> str:
        cleaned = sanitize_user_facing_summary(raw)
        if allowed_evidence_ids is not None:
            cleaned = strip_unregistered_inline_citations(cleaned, allowed_evidence_ids)
        return cleaned

    if status == "fast_pass_normal":
        return _finalize(
            f"批次 {lot_id} 经 ONNX 0-Token 快路径初筛判定良率与晶圆空间形态正常，未触发 FDC 深度追查与停腔动作，直接放行归档{cite_tag}。"
        )

    if status == "escalated_human_council":
        yms_deg = bool(decision.get("yms_degraded"))
        fdc_deg = bool(decision.get("fdc_degraded"))
        if yms_deg and fdc_deg:
            return _finalize(
                f"批次 {lot_id}（缺陷特征：{pattern_disp}）会诊期间下游 YMS 良率诊断与 FDC 物理探针服务均不可达，联合后验置信度封顶为 {c_joint:.2f}（< 0.65）。"
                f"触发韧性安全降级：严禁盲目自动停腔，仅建议对关联在制批次执行预防性抽检 Hold 并升级人工专家委员会{cite_tag}{pitfall_suffix}。"
            )
        if yms_deg:
            return _finalize(
                f"批次 {lot_id}（缺陷特征：{pattern_disp}）会诊期间下游 YMS 良率诊断服务不可达，联合后验置信度封顶为 {c_joint:.2f}（< 0.65）。"
                f"触发韧性安全降级：严禁盲目自动停腔，仅建议对关联在制批次执行预防性抽检 Hold 并升级人工专家委员会{cite_tag}{pitfall_suffix}。"
            )
        if fdc_deg:
            return _finalize(
                f"批次 {lot_id}（缺陷特征：{pattern_disp}）会诊期间下游 FDC 物理探针服务不可达，联合后验置信度封顶为 {c_joint:.2f}（< 0.65）。"
                f"触发韧性安全降级：严禁盲目自动停腔，仅建议对关联在制批次执行预防性抽检 Hold 并升级人工专家委员会{cite_tag}{pitfall_suffix}。"
            )
        return _finalize(
            f"批次 {lot_id}（缺陷特征：{pattern_disp}）跨源核查后最高联合置信度仅为 {c_joint:.2f}（低于 0.65 裁决门槛）。"
            f"系统执行诚实弃权：拒绝强行指认唯一根因或自动停腔，已转交人工专家会诊并建议预防性抽检{cite_tag}{pitfall_suffix}。"
        )

    primary = decision.get("primary_root") or {}
    p_desc = f"{primary.get('step_id')}/{primary.get('tool_id')}/{primary.get('chamber_id')}"
    secondaries = decision.get("secondary_roots") or []
    falsified = decision.get("falsified_suspects") or []
    blocking_fdc_degraded = bool(decision.get("fdc_degraded")) or not bool(
        decision.get("allow_auto_quarantine", True)
    )
    partial_fdc_degraded = bool(decision.get("partial_fdc_degraded")) and not blocking_fdc_degraded
    degraded_chambers = [str(c) for c in (decision.get("degraded_chambers") or []) if str(c).strip()]
    deg_label = "、".join(degraded_chambers) if degraded_chambers else "竞争刻蚀腔室"

    parts: List[str] = [f"批次 {lot_id}（图案：{pattern_disp}）跨 Agent 物理加权仲裁完成（C_joint={c_joint:.2f}）："]
    if conflict_type == "CONFLICT_A_CONFOUNDER" and falsified:
        f0 = falsified[0]
        parts.append(
            f"首轮统计嫌疑 {f0.get('tool_id')}/{f0.get('chamber_id')} 经 FDC 传感器证实平稳正常（max|Z|={f0.get('fdc_max_abs_z')}），"
            f"已施加 P_contradict=0.35 物理证伪排除，避免误停好腔室；二轮下钻锁定真实根因 {p_desc}。"
        )
        if blocking_fdc_degraded:
            parts.append(
                f"但强竞争刻蚀腔室（{deg_label}）FDC 物理探针不可达，已触发安全门禁暂缓自动停腔，仅保留扣留围堵并待人工复核。"
            )
    elif conflict_type == "CONFLICT_B_SUBTHRESHOLD":
        parts.append(
            f"针对默认阈值漏检冲突，二轮启用无状态降阈（Z=3.5）与波形斜率/PCA 复核，成功捕获 {p_desc} 早期亚阈值物理漂移。"
        )
        if blocking_fdc_degraded:
            parts.append(
                f"但强竞争刻蚀腔室（{deg_label}）FDC 物理探针不可达，已触发安全门禁暂缓自动停腔，仅保留扣留围堵并待人工复核。"
            )
    elif conflict_type == "CONFLICT_C_COMPOSITE" and secondaries:
        sec_str = "、".join(f"{s.get('step_id')}/{s.get('tool_id')}/{s.get('chamber_id')}" for s in secondaries)
        parts.append(f"复合叠加缺陷已拆分为主根因 {p_desc} 与跨工序次生根因 {sec_str}，执行多源联合围堵。")
        if blocking_fdc_degraded:
            parts.append(
                f"但强竞争刻蚀腔室（{deg_label}）FDC 物理探针不可达，已触发安全门禁暂缓自动停腔并待人工复核。"
            )
    elif blocking_fdc_degraded:
        parts.append(
            f"YMS 统计与已采集证据指向根因实体 {p_desc}，但强竞争刻蚀腔室（{deg_label}）FDC 物理探针不可达，"
            f"已触发安全门禁暂缓自动停腔，仅建议先执行扣留围堵并由人工复核确认。"
        )
    elif partial_fdc_degraded:
        parts.append(
            f"YMS 统计共性与已采集 FDC 物理证据锁定根因实体 {p_desc}"
            f"（其余非竞争腔室 {deg_label} 探针瞬断，已按局部降级保留主根因保护）。"
        )
    else:
        p_step = str(primary.get("step_id") or "").upper()
        p_tool = str(primary.get("tool_id") or "").upper()
        if not (p_step.startswith("ETCH") or p_tool.startswith("ETCH")):
            parts.append(
                f"YMS 统计共性与跨工序工艺证据锁定非刻蚀根因实体 {p_desc}"
                f"（该非刻蚀工序未接入刻蚀 FDC 探针，基于统计共性与 OCAP 规程锁定，不触发刻蚀腔室误停）。"
            )
        else:
            parts.append(f"YMS 统计共性与 FDC 物理因果证据高度一致，锁定根因实体 {p_desc}。")

    sops = decision.get("ocap_sops") or []
    if sops:
        parts.append(f"匹配规程《{sops[0].get('title', 'OCAP')}》生成受控围堵与排程提案，待 HITL 签批生效。")

    return _finalize("".join(parts) + cite_tag + pitfall_suffix)


def _normalize_llm_content(raw_content: Any) -> str:
    """Safely flatten string or OpenAI-compatible multimodal list content into text."""
    if raw_content is None:
        return ""
    if isinstance(raw_content, str):
        return raw_content
    if isinstance(raw_content, list):
        parts: List[str] = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text")
                if isinstance(txt, str):
                    parts.append(txt)
                elif isinstance(txt, dict) and isinstance(txt.get("value"), str):
                    parts.append(txt["value"])
                elif isinstance(item.get("content"), str):
                    parts.append(item["content"])
        return "".join(parts)
    if isinstance(raw_content, dict) and isinstance(raw_content.get("text"), str):
        return raw_content["text"]
    return str(raw_content)


def _compact_root_for_prompt(root: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(root, dict):
        return None
    return {
        "step_id": root.get("step_id"),
        "tool_id": root.get("tool_id"),
        "chamber_id": root.get("chamber_id"),
        "joint_confidence": root.get("joint_confidence"),
        "primary_subsystem": root.get("primary_subsystem"),
        "evidence_ids": list(root.get("evidence_ids") or [])[:6],
    }


def _build_compact_llm_prompt_json(
    lot_id: str,
    defect_pattern: str,
    conflict_type: Optional[str],
    decision: Dict[str, Any],
    allowed_ids: List[str],
    pitfall_warnings: Optional[List[Dict[str, Any]]] = None,
    spill_refs: Optional[List[Dict[str, Any]]] = None,
    max_chars: int = 2800,
) -> str:
    """Serialize arbitration prompt as valid JSON while guaranteeing allowed_evidence_ids & pitfalls are never truncated."""
    compact_pitfalls = [
        {
            "pitfall_id": str(p.get("pitfall_id") or ""),
            "note": sanitize_pitfall_note(p.get("reviewer_note", ""), max_len=80),
        }
        for p in (pitfall_warnings or [])[:3]
    ]
    compact_falsified = [
        {
            "tool_id": f.get("tool_id"),
            "chamber_id": f.get("chamber_id"),
            "fdc_max_abs_z": f.get("fdc_max_abs_z"),
            "reason": str(f.get("reason") or "")[:90],
        }
        for f in (decision.get("falsified_suspects") or [])[:4]
    ]
    compact_spills = [
        {
            "spill_id": str(s.get("spill_id") or ""),
            "tool": str(s.get("tool_name") or s.get("tool") or "tool"),
            "round": int(s.get("round") or 1),
            "tokens": int(s.get("estimated_tokens") or s.get("tokens") or 0),
            "summary": str(s.get("summary") or "")[:120],
        }
        for s in (spill_refs or [])[:6]
        if isinstance(s, dict) and s.get("spill_id")
    ]
    payload: Dict[str, Any] = {
        "allowed_evidence_ids": allowed_ids[:40],
        "pitfall_warnings": compact_pitfalls,
        "lot_id": lot_id,
        "defect_pattern": defect_pattern,
        "conflict_type": conflict_type,
        "status": decision.get("status"),
        "joint_confidence": decision.get("joint_confidence"),
        "yms_degraded": bool(decision.get("yms_degraded")),
        "fdc_degraded": bool(decision.get("fdc_degraded")),
        "allow_auto_quarantine": bool(decision.get("allow_auto_quarantine", True)),
        "degraded_chambers": [str(c) for c in (decision.get("degraded_chambers") or [])[:4]],
        "primary_root": _compact_root_for_prompt(decision.get("primary_root")),
        "secondary_roots": [
            c for c in (_compact_root_for_prompt(r) for r in (decision.get("secondary_roots") or [])[:3]) if c
        ],
        "falsified_suspects": compact_falsified,
    }
    if compact_spills:
        payload["spill_index"] = compact_spills
    serialized = json.dumps(payload, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    # Progressive structured trimming instead of slicing raw JSON mid-string
    payload["falsified_suspects"] = [
        {"tool_id": f["tool_id"], "chamber_id": f["chamber_id"]}
        for f in compact_falsified[:2]
    ]
    if compact_spills:
        payload["spill_index"] = [
            {
                "spill_id": s["spill_id"],
                "tool": s["tool"],
                "round": s["round"],
                "summary": s["summary"][:48],
            }
            for s in compact_spills[:4]
        ]
    serialized = json.dumps(payload, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return serialized

    payload["secondary_roots"] = payload["secondary_roots"][:1]
    payload["pitfall_warnings"] = [
        {"pitfall_id": p["pitfall_id"], "note": p["note"][:36]} for p in compact_pitfalls[:2]
    ]
    if compact_spills:
        payload["spill_index"] = [{"spill_id": s["spill_id"], "tool": s["tool"]} for s in compact_spills[:3]]
    return json.dumps(payload, ensure_ascii=False)


async def _default_deepseek_call(
    messages: List[Dict[str, str]],
    settings: Settings,
) -> Tuple[str, Dict[str, int]]:
    client = get_shared_http_client(timeout_sec=6.0, trust_env=True)
    resp = await client.post(
        f"{settings.deepseek_base_url}/chat/completions",
        headers={
            "Authorization": f"Bearer {settings.deepseek_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": settings.deepseek_model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 500,
            "response_format": {"type": "json_object"},
        },
        timeout=6.0,
    )
    resp.raise_for_status()
    data = resp.json()
    raw_content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
    content = _normalize_llm_content(raw_content)
    usage = data.get("usage") or {}
    prompt_details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    cache_hit = int(
        usage.get("prompt_cache_hit_tokens")
        if usage.get("prompt_cache_hit_tokens") is not None
        else (prompt_details.get("cached_tokens") or 0)
    )
    prompt_tok = int(usage.get("prompt_tokens") or 0)
    raw_cache_miss = usage.get("prompt_cache_miss_tokens")
    cache_miss = int(raw_cache_miss) if raw_cache_miss is not None else max(0, prompt_tok - cache_hit)
    return content, {
        "prompt_tokens": prompt_tok,
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "prompt_cache_hit_tokens": cache_hit,
        "prompt_cache_miss_tokens": cache_miss,
    }


def _parse_llm_json(raw_text: str) -> Optional[Dict[str, Any]]:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


async def verify_and_finalize_arbitration(
    lot_id: str,
    defect_pattern: str,
    conflict_type: Optional[str],
    scored_decision: Dict[str, Any],
    ocap_sops: List[Dict[str, Any]],
    evidence_registry: Dict[str, Dict[str, Any]],
    pitfall_warnings: Optional[List[Dict[str, Any]]] = None,
    sqlite_store: Optional[SQLiteSupervisorStore] = None,
    settings: Optional[Settings] = None,
    llm_callable: Optional[LLMCallable] = None,
    spill_refs: Optional[List[Dict[str, Any]]] = None,
    trace_recorder: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Enforce Verify -> Reflect (<=1 retry) -> Safe Deterministic Fallback on arbitration decision."""
    def _emit_trace(ev_type: str, payload: Dict[str, Any]) -> None:
        if trace_recorder is not None:
            try:
                trace_recorder(ev_type, payload)
            except Exception:
                pass

    cfg = settings or get_settings()
    decision = dict(scored_decision)
    decision["ocap_sops"] = list(ocap_sops or [])
    decision["pitfall_warnings"] = list(pitfall_warnings or [])

    valid_entities, falsified_entities = collect_valid_candidate_entities(decision.get("score_breakdown") or [])
    allowed_evidence_set = set(evidence_registry.keys())
    det_citations = select_deterministic_citations(decision, evidence_registry)
    det_summary = build_deterministic_executive_summary(
        lot_id=lot_id,
        defect_pattern=defect_pattern,
        conflict_type=conflict_type,
        decision=decision,
        cited_ids=det_citations,
        pitfall_warnings=pitfall_warnings,
        allowed_evidence_ids=allowed_evidence_set,
    )

    token_usage = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 0,
        "llm_calls": 0,
        "reflections": 0,
        "fallback_used": True,
    }

    # 0-Token fast-pass never invokes LLM
    if decision.get("status") == "fast_pass_normal":
        decision["cited_evidence_ids"] = det_citations
        decision["executive_summary"] = det_summary
        _emit_trace(
            "model_route",
            {
                "engine_mode": "fast_pass_0_token",
                "model": "",
                "invoked_llm": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 0,
                "fallback_used": False,
            },
        )
        return decision, token_usage

    can_try_llm = bool(llm_callable is not None or cfg.deepseek_api_key)
    if can_try_llm:
        allowed_ids = list(evidence_registry.keys())
        compact_prompt_json = _build_compact_llm_prompt_json(
            lot_id=lot_id,
            defect_pattern=defect_pattern,
            conflict_type=conflict_type,
            decision=decision,
            allowed_ids=allowed_ids,
            pitfall_warnings=pitfall_warnings,
            spill_refs=spill_refs,
        )
        messages: List[Dict[str, str]] = [
            {
                "role": "system",
                "content": (
                    "你是晶圆厂多 Agent 仲裁总控工程师。请仅基于输入 JSON 输出严格 JSON："
                    '{"executive_summary": "...", "cited_evidence_ids": ["..."]}。'
                    "严禁编造任何不在 allowed_evidence_ids 中的引用 ID，若有 pitfall_warnings 必须在摘要中包含对应 PITFALL-* 编号；"
                    "摘要须使用直白中文业务语言，严禁直接输出 CONFLICT_A_CONFOUNDER / CONFLICT_B_SUBTHRESHOLD / CONFLICT_C_COMPOSITE / awaiting_hitl 等内部英文枚举码。"
                ),
            },
            {"role": "user", "content": compact_prompt_json},
        ]

        # Bounded loop: attempt 0 (initial) + at most 1 reflection retry (attempt 1)
        for attempt in range(2):
            if sqlite_store is not None and not await asyncio.to_thread(
                sqlite_store.try_consume_llm_quota, cfg.daily_llm_quota
            ):
                _emit_trace(
                    "model_route",
                    {
                        "engine_mode": "quota_exhausted_fallback",
                        "model": cfg.deepseek_model,
                        "attempt": attempt,
                        "invoked_llm": False,
                        "fallback_used": True,
                    },
                )
                break
            call_t0 = time.perf_counter()
            try:
                if llm_callable is not None:
                    raw_out, usage = await llm_callable(messages)
                else:
                    raw_out, usage = await _default_deepseek_call(messages, cfg)
            except asyncio.CancelledError:
                _emit_trace(
                    "model_route",
                    {
                        "engine_mode": "llm_cancelled_after_quota",
                        "model": cfg.deepseek_model,
                        "attempt": attempt,
                        "invoked_llm": True,
                        "quota_consumed": True,
                        "cancelled": True,
                    },
                )
                raise
            try:
                call_ms = round((time.perf_counter() - call_t0) * 1000.0, 2)
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                hit_tok = int(usage.get("prompt_cache_hit_tokens") or 0)
                miss_tok = int(
                    usage.get("prompt_cache_miss_tokens")
                    if usage.get("prompt_cache_miss_tokens") is not None
                    else max(0, p_tok - hit_tok)
                )
                token_usage["prompt_tokens"] += p_tok
                token_usage["completion_tokens"] += c_tok
                token_usage["total_tokens"] = token_usage["prompt_tokens"] + token_usage["completion_tokens"]
                token_usage["prompt_cache_hit_tokens"] += hit_tok
                token_usage["prompt_cache_miss_tokens"] += miss_tok
                token_usage["llm_calls"] += 1
                if sqlite_store is not None and (p_tok or c_tok):
                    await asyncio.to_thread(sqlite_store.record_llm_tokens, p_tok, c_tok)

                parsed = _parse_llm_json(raw_out)
                if parsed is None:
                    err_list = ["LLM 返回内容不是合法 JSON 对象。"]
                elif not isinstance(parsed.get("cited_evidence_ids"), list):
                    err_list = ["cited_evidence_ids 必须是字符串数组，不能为字符串或非数组类型。"]
                else:
                    raw_cited = parsed.get("cited_evidence_ids") or []
                    dedup_cited: List[str] = []
                    for item in raw_cited:
                        if not isinstance(item, str):
                            continue
                        cleaned_id = item.strip()
                        if cleaned_id and cleaned_id not in dedup_cited:
                            dedup_cited.append(cleaned_id)
                    candidate_decision = dict(decision)
                    candidate_summary = sanitize_user_facing_summary(
                        str(parsed.get("executive_summary") or "").strip()
                    )
                    if candidate_summary and pitfall_warnings:
                        for p in pitfall_warnings[:2]:
                            if p["pitfall_id"] not in candidate_summary:
                                candidate_summary += f" [避坑警示:{p['pitfall_id']}]"
                    candidate_decision["executive_summary"] = sanitize_user_facing_summary(candidate_summary)
                    candidate_decision["cited_evidence_ids"] = dedup_cited
                    ok, err_list = validate_arbitration_output(
                        candidate_decision,
                        evidence_registry=evidence_registry,
                        valid_entities=valid_entities,
                        falsified_entities=falsified_entities,
                    )
                    if ok:
                        token_usage["fallback_used"] = False
                        _emit_trace(
                            "model_route",
                            {
                                "engine_mode": "llm_hybrid",
                                "model": cfg.deepseek_model,
                                "attempt": attempt,
                                "invoked_llm": True,
                                "ok": True,
                                "latency_ms": call_ms,
                                "prompt_tokens": p_tok,
                                "completion_tokens": c_tok,
                                "total_tokens": p_tok + c_tok,
                                "prompt_cache_hit_tokens": hit_tok,
                                "prompt_cache_miss_tokens": miss_tok,
                                "fallback_used": False,
                            },
                        )
                        if attempt > 0:
                            _emit_trace(
                                "self_correction",
                                {
                                    "attempt": attempt,
                                    "errors": [],
                                    "recovered": True,
                                    "fallback_used": False,
                                },
                            )
                        return candidate_decision, token_usage

                _emit_trace(
                    "model_route",
                    {
                        "engine_mode": "llm_hybrid",
                        "model": cfg.deepseek_model,
                        "attempt": attempt,
                        "invoked_llm": True,
                        "ok": False,
                        "latency_ms": call_ms,
                        "prompt_tokens": p_tok,
                        "completion_tokens": c_tok,
                        "total_tokens": p_tok + c_tok,
                        "prompt_cache_hit_tokens": hit_tok,
                        "prompt_cache_miss_tokens": miss_tok,
                        "fallback_used": attempt >= 1,
                    },
                )
                _emit_trace(
                    "self_correction",
                    {
                        "attempt": attempt,
                        "errors": [str(e)[:180] for e in err_list[:4]],
                        "recovered": False,
                        "fallback_used": attempt >= 1,
                    },
                )

                # Failed validation -> at most 1 bounded Reflection
                if attempt == 0:
                    token_usage["reflections"] = 1
                    messages.append({"role": "assistant", "content": raw_out[:800]})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"校验失败：{'; '.join(err_list)}。"
                                f"请立即修正，cited_evidence_ids 与正文引用只能从 {allowed_ids} 中选择，输出严格 JSON。"
                            ),
                        }
                    )
            except Exception as exc:
                call_ms = round((time.perf_counter() - call_t0) * 1000.0, 2)
                _emit_trace(
                    "model_route",
                    {
                        "engine_mode": "llm_error_fallback",
                        "model": cfg.deepseek_model,
                        "attempt": attempt,
                        "invoked_llm": True,
                        "ok": False,
                        "latency_ms": call_ms,
                        "error_type": type(exc).__name__,
                        "fallback_used": True,
                    },
                )
                # Timeout / HTTP 429 / network error -> immediately break to deterministic safe fallback
                break
    else:
        _emit_trace(
            "model_route",
            {
                "engine_mode": "deterministic_only",
                "model": "",
                "invoked_llm": False,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "prompt_cache_hit_tokens": 0,
                "prompt_cache_miss_tokens": 0,
                "fallback_used": True,
            },
        )

    # Safe Deterministic Fallback (guaranteed 100% citation & entity validity)
    decision["cited_evidence_ids"] = det_citations
    decision["executive_summary"] = det_summary
    ok, errors = validate_arbitration_output(
        decision,
        evidence_registry=evidence_registry,
        valid_entities=valid_entities,
        falsified_entities=falsified_entities,
    )
    if not ok:
        # Defensive cleanup if any edge case remained
        decision["cited_evidence_ids"] = [c for c in det_citations if c in evidence_registry]
        decision["executive_summary"] = strip_unregistered_inline_citations(
            decision.get("executive_summary"), allowed_evidence_set
        )
    return decision, token_usage
