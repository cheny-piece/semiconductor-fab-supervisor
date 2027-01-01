from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.session_trace.schema import DEFAULT_SERVICE_NAME, SCHEMA_VERSION


def compute_session_stats(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Fold an append-only Event-Sourced trace stream into unified session telemetry & eval stats."""
    service = DEFAULT_SERVICE_NAME
    session_id = ""
    incident_id = ""
    trace_id = ""
    event_type_counts: Dict[str, int] = {}

    tool_calls = 0
    tool_errors = 0
    tool_total_duration_ms = 0.0
    spill_count = 0

    llm_calls = 0
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0
    cache_hit_tokens = 0
    cache_miss_tokens = 0
    model_routes: List[str] = []
    fallback_used = False

    self_correction_count = 0
    hitl_edit_count = 0
    hitl_edit_rejected_count = 0
    hitl_decision: Optional[str] = None
    reject_category: Optional[str] = None
    pitfall_id: Optional[str] = None
    final_status: Optional[str] = None
    total_latency_ms: Optional[float] = None

    for ev in events:
        if not isinstance(ev, dict):
            continue
        if not session_id and ev.get("session_id"):
            session_id = str(ev["session_id"])
        if not incident_id and ev.get("incident_id"):
            incident_id = str(ev["incident_id"])
        if not trace_id and ev.get("trace_id"):
            trace_id = str(ev["trace_id"])
        if ev.get("service"):
            service = str(ev["service"])

        ev_type = str(ev.get("event_type") or "")
        event_type_counts[ev_type] = event_type_counts.get(ev_type, 0) + 1
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}

        if ev_type == "tool_result":
            tool_calls += 1
            if payload.get("ok") is False:
                tool_errors += 1
            tool_total_duration_ms += float(payload.get("duration_ms") or 0.0)
        elif ev_type == "tool_spilled":
            spill_count += 1
        elif ev_type == "model_route":
            route_mode = str(payload.get("engine_mode") or "")
            if route_mode and route_mode not in model_routes:
                model_routes.append(route_mode)
            if payload.get("invoked_llm"):
                llm_calls += 1
            prompt_tokens += int(payload.get("prompt_tokens") or 0)
            completion_tokens += int(payload.get("completion_tokens") or 0)
            total_tokens += int(
                payload.get("total_tokens")
                if payload.get("total_tokens") is not None
                else (int(payload.get("prompt_tokens") or 0) + int(payload.get("completion_tokens") or 0))
            )
            cache_hit_tokens += int(payload.get("prompt_cache_hit_tokens") or 0)
            cache_miss_tokens += int(payload.get("prompt_cache_miss_tokens") or 0)
            if payload.get("fallback_used"):
                fallback_used = True
        elif ev_type == "self_correction":
            self_correction_count += 1
        elif ev_type == "hitl_constraint_edit":
            if payload.get("accepted", True):
                hitl_edit_count += 1
            else:
                hitl_edit_rejected_count += 1
        elif ev_type == "hitl_decision":
            hitl_decision = str(payload.get("decision") or "") or hitl_decision
            if payload.get("reject_category"):
                reject_category = str(payload["reject_category"])
            if payload.get("pitfall_id"):
                pitfall_id = str(payload["pitfall_id"])
        elif ev_type == "session_end":
            if payload.get("status"):
                final_status = str(payload["status"])
            if payload.get("latency_ms") is not None:
                total_latency_ms = round(float(payload["latency_ms"]), 2)

    cache_denom = cache_hit_tokens + cache_miss_tokens
    cache_hit_rate_pct = round((cache_hit_tokens / cache_denom) * 100.0, 2) if cache_denom > 0 else None

    return {
        "schema_version": SCHEMA_VERSION,
        "service": service,
        "session_id": session_id,
        "incident_id": incident_id,
        "trace_id": trace_id,
        "event_count": len(events),
        "event_type_counts": event_type_counts,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "tool_total_duration_ms": round(tool_total_duration_ms, 2),
        "spill_count": spill_count,
        "llm_calls": llm_calls,
        "model_routes": model_routes,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "prompt_cache_hit_tokens": cache_hit_tokens,
        "prompt_cache_miss_tokens": cache_miss_tokens,
        "cache_hit_rate_pct": cache_hit_rate_pct,
        "fallback_used": fallback_used,
        "self_correction_count": self_correction_count,
        "hitl_edit_count": hitl_edit_count,
        "hitl_edit_rejected_count": hitl_edit_rejected_count,
        "hitl_decision": hitl_decision,
        "reject_category": reject_category,
        "pitfall_id": pitfall_id,
        "final_status": final_status,
        "total_latency_ms": total_latency_ms,
    }


def build_bad_case_replay_bundle(
    events: List[Dict[str, Any]],
    *,
    incident_record: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a self-contained offline replay bundle from an Event-Sourced trace + optional incident snapshot."""
    stats = compute_session_stats(events)
    start_payload: Dict[str, Any] = {}
    end_payload: Dict[str, Any] = {}
    tool_timeline: List[Dict[str, Any]] = []
    model_routing: List[Dict[str, Any]] = []
    self_corrections: List[Dict[str, Any]] = []
    hitl_edits: List[Dict[str, Any]] = []
    hitl_decisions: List[Dict[str, Any]] = []
    spill_refs: List[Dict[str, Any]] = []

    for ev in events:
        ev_type = str(ev.get("event_type") or "")
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        if ev_type == "session_start" and not start_payload:
            start_payload = dict(payload)
        elif ev_type == "session_end":
            end_payload = dict(payload)
        elif ev_type in {"tool_call", "tool_result"}:
            tool_timeline.append({"seq": ev.get("seq"), "ts": ev.get("ts"), "event_type": ev_type, **payload})
        elif ev_type == "tool_spilled":
            ref = payload.get("spill_ref")
            if isinstance(ref, dict):
                spill_refs.append(ref)
        elif ev_type == "model_route":
            model_routing.append({"seq": ev.get("seq"), "ts": ev.get("ts"), **payload})
        elif ev_type == "self_correction":
            self_corrections.append({"seq": ev.get("seq"), "ts": ev.get("ts"), **payload})
        elif ev_type == "hitl_constraint_edit":
            hitl_edits.append({"seq": ev.get("seq"), "ts": ev.get("ts"), **payload})
        elif ev_type == "hitl_decision":
            hitl_decisions.append({"seq": ev.get("seq"), "ts": ev.get("ts"), **payload})

    rec = incident_record or {}
    scenario_id = str(start_payload.get("scenario_id") or rec.get("scenario_id") or "")
    transport_mode = str(start_payload.get("transport_mode") or rec.get("transport_mode") or "snapshot")
    wip_scenario_id = str(start_payload.get("wip_scenario_id") or rec.get("wip_scenario_id") or "default")
    detection_source = str(start_payload.get("detection_source") or rec.get("detection_source") or "auto")

    return {
        "schema_version": SCHEMA_VERSION,
        "bundle_kind": "offline_bad_case_replay",
        "service": stats["service"],
        "incident_id": stats["incident_id"] or str(rec.get("incident_id") or ""),
        "session_id": stats["session_id"],
        "trace_id": stats["trace_id"] or str(rec.get("trace_id") or ""),
        "replay_input": {
            "scenario_id": scenario_id,
            "transport_mode": transport_mode,
            "wip_scenario_id": wip_scenario_id,
            "detection_source": detection_source,
            "question": str(start_payload.get("question") or ""),
            "force_deep": bool(start_payload.get("force_deep", False)),
            "is_simulated": bool(start_payload.get("is_simulated", rec.get("is_simulated", False))),
        },
        "outcome": {
            "status": end_payload.get("status") or rec.get("status"),
            "hitl_status": stats["hitl_decision"] or rec.get("hitl_status"),
            "conflict_type": end_payload.get("conflict_type") or rec.get("conflict_type"),
            "joint_confidence": end_payload.get("joint_confidence")
            if end_payload.get("joint_confidence") is not None
            else rec.get("joint_confidence"),
            "quarantined_chamber": end_payload.get("quarantined_chamber")
            if "quarantined_chamber" in end_payload
            else rec.get("quarantined_chamber"),
            "reject_category": stats["reject_category"],
            "pitfall_id": stats["pitfall_id"],
        },
        "stats": stats,
        "tool_timeline": tool_timeline,
        "spill_refs": spill_refs,
        "model_routing": model_routing,
        "self_corrections": self_corrections,
        "hitl_edits": hitl_edits,
        "hitl_decisions": hitl_decisions,
        "events": events,
    }
