from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Dict, FrozenSet, Optional

SCHEMA_VERSION = "harness-event/v1"
DEFAULT_SERVICE_NAME = "semiconductor-fab-supervisor"

VALID_EVENT_TYPES: FrozenSet[str] = frozenset(
    {
        "session_start",
        "model_route",
        "tool_call",
        "tool_result",
        "tool_spilled",
        "self_correction",
        "hitl_constraint_edit",
        "hitl_decision",
        "session_end",
    }
)

_SAFE_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_valid_trace_identifier(value: Optional[str]) -> bool:
    """Validate incident_id / session_id against a strict path-safe whitelist (no surrounding whitespace)."""
    if not isinstance(value, str):
        return False
    if not value or value != value.strip() or ".." in value or "/" in value or "\\" in value:
        return False
    return bool(_SAFE_TRACE_ID_RE.match(value))


def sanitize_args_summary(args: Any, *, max_str_len: int = 160, max_keys: int = 12) -> Dict[str, Any]:
    """Produce a compact, JSON-safe summary of tool arguments for event-sourced traces."""
    if not isinstance(args, dict):
        return {"raw": str(args)[:max_str_len]}
    out: Dict[str, Any] = {}
    for idx, (k, v) in enumerate(args.items()):
        if idx >= max_keys:
            out["_truncated_keys"] = len(args) - max_keys
            break
        key = str(k)
        # Never persist secrets/tokens in trace logs
        if any(tok in key.lower() for tok in ("token", "secret", "password", "api_key", "authorization")):
            out[key] = "***"
            continue
        if isinstance(v, (int, float, bool)) or v is None:
            out[key] = v
        elif isinstance(v, str):
            out[key] = v if len(v) <= max_str_len else (v[: max_str_len - 3] + "...")
        elif isinstance(v, list):
            out[key] = {"type": "list", "len": len(v)}
        elif isinstance(v, dict):
            out[key] = {"type": "dict", "keys": list(v.keys())[:8]}
        else:
            text = str(v)
            out[key] = text if len(text) <= max_str_len else (text[: max_str_len - 3] + "...")
    return out


@dataclass(frozen=True)
class HarnessTraceEvent:
    """Unified cross-service append-only Event-Sourced session & eval trace record."""

    event_type: str
    incident_id: str
    session_id: str = ""
    trace_id: str = ""
    seq: int = 0
    ts: str = field(default_factory=utc_now_iso)
    service: str = DEFAULT_SERVICE_NAME
    schema_version: str = SCHEMA_VERSION
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "service": self.service,
            "session_id": self.session_id,
            "incident_id": self.incident_id,
            "trace_id": self.trace_id,
            "seq": int(self.seq),
            "ts": self.ts,
            "event_type": self.event_type,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> Optional["HarnessTraceEvent"]:
        if not isinstance(raw, dict):
            return None
        ev_type = str(raw.get("event_type") or "").strip()
        inc_id = str(raw.get("incident_id") or "").strip()
        if not ev_type or not inc_id:
            return None
        payload = raw.get("payload")
        return cls(
            schema_version=str(raw.get("schema_version") or SCHEMA_VERSION),
            service=str(raw.get("service") or DEFAULT_SERVICE_NAME),
            session_id=str(raw.get("session_id") or ""),
            incident_id=inc_id,
            trace_id=str(raw.get("trace_id") or ""),
            seq=int(raw.get("seq") or 0),
            ts=str(raw.get("ts") or ""),
            event_type=ev_type,
            payload=dict(payload) if isinstance(payload, dict) else {},
        )
