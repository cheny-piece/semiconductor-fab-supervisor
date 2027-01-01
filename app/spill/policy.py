from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any, Dict, List, Optional

from app.spill.local_store import LocalSpillStore


@dataclass(frozen=True)
class SpillPolicy:
    """Configuration controlling when oversized tool results spill to session-scoped disk."""

    enabled: bool = True
    max_inline_tokens: int = 1200
    max_inline_chars: Optional[int] = None
    ttl_seconds: int = 86400
    max_total_bytes: int = 32 * 1024 * 1024

    @property
    def effective_max_inline_chars(self) -> int:
        if self.max_inline_chars is not None and self.max_inline_chars > 0:
            return int(self.max_inline_chars)
        return max(256, int(self.max_inline_tokens) * 3)


@dataclass(frozen=True)
class SpillRef:
    """Compact locator kept in model context and incident metadata when a tool payload spills."""

    spill_id: str
    session_id: str
    incident_id: str
    tool_name: str
    round: int
    summary: str
    estimated_tokens: int
    byte_size: int
    sha256: str
    created_at: str
    expires_at: str
    file_name: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "spill_id": self.spill_id,
            "session_id": self.session_id,
            "incident_id": self.incident_id,
            "tool_name": self.tool_name,
            "round": self.round,
            "summary": self.summary,
            "estimated_tokens": self.estimated_tokens,
            "byte_size": self.byte_size,
            "sha256": self.sha256,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "file_name": self.file_name,
            "retrieve_path": f"/api/supervisor/spills/{self.session_id}/{self.spill_id}",
        }

    def to_prompt_entry(self, max_summary_chars: int = 160) -> Dict[str, Any]:
        """Minimal stable representation for LLM prompt context (keeps prefix cache compact)."""
        return {
            "spill_id": self.spill_id,
            "tool": self.tool_name,
            "round": self.round,
            "tokens": self.estimated_tokens,
            "summary": self.summary[: max(24, int(max_summary_chars))],
        }


@dataclass(frozen=True)
class SpillOutcome:
    spilled: bool
    inline_payload: Any
    spill_ref: Optional[SpillRef]
    estimated_tokens: int
    byte_size: int
    spill_error: Optional[str] = None


def estimate_tokens(text: str) -> int:
    """Deterministic zero-dependency token estimator tuned for mixed Chinese + JSON/ASCII payloads."""
    if not text:
        return 0
    cjk_chars = 0
    ascii_chars = 0
    other_chars = 0
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0x3000 <= code <= 0x303F:
            cjk_chars += 1
        elif code < 128:
            ascii_chars += 1
        else:
            other_chars += 1
    est = cjk_chars * 0.62 + ascii_chars * 0.28 + other_chars * 0.5
    return max(1, int(math.ceil(est)))


def _serialize_payload(payload: Any) -> str:
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)


def summarize_tool_payload(tool_name: str, payload: Any, *, max_chars: int = 240) -> str:
    """Generate a compact domain-aware summary for spilled semiconductor supervisor tool results."""
    t_norm = str(tool_name or "tool").strip().lower()
    if isinstance(payload, dict):
        if "yms" in t_norm:
            status = payload.get("status") or "unknown"
            pattern = payload.get("defect_pattern") or "none"
            suspects = payload.get("suspects") or []
            top_ids = [
                f"{s.get('tool_id')}:{s.get('chamber_id')}"
                for s in suspects[:3]
                if isinstance(s, dict) and s.get("tool_id")
            ]
            ev_cnt = len(payload.get("evidence_items") or [])
            summary = (
                f"YMS归因(status={status}, 图案={pattern}, 嫌疑={len(suspects)}项"
                f"{'[' + ','.join(top_ids) + ']' if top_ids else ''}, 证据={ev_cnt}条)"
            )
            return summary[:max_chars]

        if "fdc" in t_norm:
            status = payload.get("status") or "unknown"
            tool_id = payload.get("tool_id") or ""
            chamber_id = payload.get("chamber_id") or ""
            ck = f"{tool_id}:{chamber_id}" if tool_id and chamber_id else (tool_id or "chamber")
            max_z = payload.get("max_z_score")
            anoms = payload.get("anomalies") or payload.get("sensor_anomalies") or []
            ev_cnt = len(payload.get("evidence_items") or [])
            z_part = f", maxZ={max_z}" if max_z is not None else ""
            summary = f"FDC物理探针({ck}, status={status}{z_part}, 异常特征={len(anoms)}项, 证据={ev_cnt}条)"
            return summary[:max_chars]

        if "blast" in t_norm:
            lots = payload.get("hold_lots") or []
            wafers = payload.get("affected_wafer_count") or 0
            ev_id = payload.get("evidence_id") or "MCP:HOLD"
            src = payload.get("detection_source") or "auto"
            summary = f"污染爆炸半径({ev_id}, 检出源={src}, 受影响批次={len(lots)}批/{wafers}片晶圆)"
            return summary[:max_chars]

        if "cpsat" in t_norm or "schedule" in t_norm or "dispatch" in t_norm:
            solver_st = payload.get("solver_status") or "UNKNOWN"
            q_ch = payload.get("quarantined_chamber") or "none"
            sched_lots = payload.get("scheduled_lots") or payload.get("assignments") or []
            ev_id = payload.get("evidence_id") or "MCP:SCHED"
            summary = f"CP-SAT排程({ev_id}, 隔离腔={q_ch}, 状态={solver_st}, 排产条目={len(sched_lots)}条)"
            return summary[:max_chars]

        keys = list(payload.keys())[:6]
        summary = f"工具[{tool_name}]返回字典({len(payload)}键: {', '.join(str(k) for k in keys)})"
        return summary[:max_chars]

    if isinstance(payload, list):
        return f"工具[{tool_name}]返回列表({len(payload)}项)"[:max_chars]

    raw = str(payload or "").strip()
    return (raw[: max_chars - 3] + "...") if len(raw) > max_chars else raw


def apply_spill_policy(
    *,
    store: Optional[LocalSpillStore],
    policy: SpillPolicy,
    session_id: str,
    incident_id: str,
    tool_name: str,
    round_no: int,
    payload: Any,
) -> SpillOutcome:
    """Evaluate a tool result against SpillPolicy; spill oversized payloads to disk with a compact SpillRef."""
    serialized = _serialize_payload(payload)
    byte_size = len(serialized.encode("utf-8"))
    est_tokens = estimate_tokens(serialized)

    if not policy.enabled:
        return SpillOutcome(
            spilled=False,
            inline_payload=payload,
            spill_ref=None,
            estimated_tokens=est_tokens,
            byte_size=byte_size,
        )

    exceeds_budget = (
        est_tokens > max(1, int(policy.max_inline_tokens))
        or len(serialized) > policy.effective_max_inline_chars
    )
    if not exceeds_budget:
        return SpillOutcome(
            spilled=False,
            inline_payload=payload,
            spill_ref=None,
            estimated_tokens=est_tokens,
            byte_size=byte_size,
        )

    summary = summarize_tool_payload(tool_name, payload)
    if store is None:
        return SpillOutcome(
            spilled=False,
            inline_payload={"summary": summary, "truncated": True, "estimated_tokens": est_tokens},
            spill_ref=None,
            estimated_tokens=est_tokens,
            byte_size=byte_size,
            spill_error="spill_store_unavailable",
        )

    try:
        meta = store.write_spill(
            session_id=session_id,
            incident_id=incident_id,
            tool_name=tool_name,
            round_no=round_no,
            payload_text=serialized,
            summary=summary,
            estimated_tokens=est_tokens,
            ttl_seconds=policy.ttl_seconds,
        )
    except Exception as exc:
        # Graceful degradation: never break the consultation pipeline on disk/permission errors
        return SpillOutcome(
            spilled=False,
            inline_payload={"summary": summary, "truncated": True, "estimated_tokens": est_tokens},
            spill_ref=None,
            estimated_tokens=est_tokens,
            byte_size=byte_size,
            spill_error=f"{type(exc).__name__}: {exc}",
        )

    ref = SpillRef(
        spill_id=meta["spill_id"],
        session_id=meta["session_id"],
        incident_id=meta["incident_id"],
        tool_name=meta["tool_name"],
        round=meta["round"],
        summary=meta["summary"],
        estimated_tokens=meta["estimated_tokens"],
        byte_size=meta["byte_size"],
        sha256=meta["sha256"],
        created_at=meta["created_at"],
        expires_at=meta["expires_at"],
        file_name=meta["file_name"],
    )
    return SpillOutcome(
        spilled=True,
        inline_payload={"spilled": True, "spill_ref": ref.to_dict(), "summary": summary},
        spill_ref=ref,
        estimated_tokens=est_tokens,
        byte_size=byte_size,
    )
