from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.arbitration.conflict_detector import CONFLICT_C_COMPOSITE, is_etch_entity

W_ETCH_PHYS = 0.50
W_ETCH_STAT = 0.30
W_ETCH_WAT = 0.20

W_NON_ETCH_STAT = 0.60
W_NON_ETCH_WAT = 0.40

PENALTY_FDC_CONTRADICT = 0.35
ABSTAIN_CONFIDENCE_THRESHOLD = 0.65
COMPOSITE_SECONDARY_THRESHOLD = 0.58
NON_ETCH_NO_WAT_SECONDARY_THRESHOLD = 0.65
MAX_SECONDARY_ROOTS = 2
FDC_DEGRADED_CONFIDENCE_CAP = 0.55
PARTIAL_DEGRADED_COMPETITOR_STAT_MIN = 0.65
PARTIAL_DEGRADED_COMPETITOR_MARGIN = 0.05

_NORMAL_WAT_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"\bwithin\s+spec\b", re.IGNORECASE),
    re.compile(r"\bno\s+significant\b", re.IGNORECASE),
    re.compile(r"(?<!ab)(?<!non-)(?<!non\s)(?<!not\s)(?<!from\s)\bnormal\b", re.IGNORECASE),
    re.compile(r"\bconfounded\b", re.IGNORECASE),
    re.compile(r"无异常|未见偏移"),
    re.compile(r"(?<!不)(?<!非)(?<!异)(?<!偏离)(?<!超出)(?<!低于)(?<!高于)正常"),
)


def _has_normal_wat_hint(note: str) -> bool:
    if not note:
        return False
    return any(pat.search(note) is not None for pat in _NORMAL_WAT_PATTERNS)


def _has_positive_wat_evidence(suspect: Optional[Dict[str, Any]]) -> bool:
    if not suspect:
        return False
    wat_ev = str(suspect.get("wat_evidence_id") or "").strip()
    note = str(suspect.get("wat_pm_note") or "").strip()
    if _has_normal_wat_hint(note):
        return False
    return bool(wat_ev or note)


def _is_r1_fdc_conclusive(f_art: Optional[Dict[str, Any]]) -> bool:
    """Return True when Round-1 FDC already established a clear anomaly or clear physical health (max|Z| < 3.2)."""
    if not isinstance(f_art, dict):
        return False
    status = str(f_art.get("status") or "")
    if status in {"fdc_unreachable", "subthreshold_drift"}:
        return False
    if bool(f_art.get("is_anomaly")) or status == "anomaly":
        return True
    max_z = float(f_art.get("max_abs_z") or 0.0)
    return max_z < 3.2


def _entity_key(step_id: str, tool_id: str, chamber_id: str) -> str:
    return f"{step_id.strip().upper()}:{tool_id.strip().upper()}:{chamber_id.strip().upper()}"


def _compute_stat_score(suspect: Optional[Dict[str, Any]]) -> float:
    if not suspect:
        return 0.12
    conf = max(0.0, min(1.0, float(suspect.get("confidence") or 0.0)))
    p_fdr = float(suspect.get("p_value_fdr") if suspect.get("p_value_fdr") is not None else 1.0)
    cov = max(0.0, min(1.0, float(suspect.get("abn_coverage") or 0.5)))

    if p_fdr <= 0.001:
        p_score = 0.96
    elif p_fdr <= 0.005:
        p_score = 0.90
    elif p_fdr <= 0.02:
        p_score = 0.82
    elif p_fdr <= 0.05:
        p_score = 0.72
    elif p_fdr <= 0.12:
        p_score = 0.46
    else:
        p_score = 0.22

    return round(min(1.0, max(0.0, 0.55 * conf + 0.30 * p_score + 0.15 * cov)), 4)


def _compute_wat_score(suspect: Optional[Dict[str, Any]], stat_score: float, is_etch: bool) -> float:
    if not suspect:
        return 0.10
    wat_ev = str(suspect.get("wat_evidence_id") or "").strip()
    note = str(suspect.get("wat_pm_note") or "").strip()

    has_negative_hint = _has_normal_wat_hint(note)
    if wat_ev and not has_negative_hint:
        conf = max(0.76, min(0.95, float(suspect.get("confidence") or 0.82)))
        return round(conf, 4)
    if note and not has_negative_hint:
        return 0.72
    if has_negative_hint:
        return 0.18
    # No WAT row attached: neutral for etch, conservative scale of stat_score for non-etch
    if is_etch:
        return 0.35 if stat_score >= 0.70 else 0.15
    return round(min(0.78, stat_score * 0.85), 4)


def _compute_etch_phys_and_penalty(
    fdc_art: Optional[Dict[str, Any]],
) -> Tuple[float, float, bool, bool, str]:
    """Return (S_phys, P_contradict, is_falsified, is_degraded, note)."""
    if fdc_art is None:
        return 0.0, 0.0, False, True, "缺少 FDC 物理探针响应，按安全降级处理。"

    status = str(fdc_art.get("status") or "")
    if status == "fdc_unreachable":
        return 0.0, 0.0, False, True, "FDC 服务不可达（fdc_unreachable），禁止自动签发停腔指令。"

    is_anom = bool(fdc_art.get("is_anomaly")) or status in {"anomaly", "subthreshold_drift"}
    max_z = float(fdc_art.get("max_abs_z") or 0.0)
    pca_anom = bool((fdc_art.get("pca") or {}).get("is_mv_anomaly"))
    has_causal = bool(fdc_art.get("causal_roots"))

    if is_anom:
        if max_z >= 5.5:
            base = 0.86 + 0.14 * min(1.0, (max_z - 5.5) / 4.5)
        elif max_z >= 3.5:
            base = 0.75 + 0.11 * ((max_z - 3.5) / 2.0)
        else:
            base = 0.70
        if pca_anom:
            base += 0.05
        if has_causal:
            base += 0.04
        return round(min(1.0, base), 4), 0.0, False, False, f"FDC 物理传感器确认异常（max|Z|={max_z:.2f}）。"

    # Not anomalous in latest FDC check: check falsification rule (is_anomaly=False and max_abs_z < 3.5)
    if max_z < 3.5:
        s_phys = round(max(0.0, min(0.12, max_z / 30.0)), 4)
        return (
            s_phys,
            PENALTY_FDC_CONTRADICT,
            True,
            False,
            f"FDC 物理核查证伪：72 维传感器平稳正常（is_anomaly=False, max|Z|={max_z:.2f} < 3.5），施加 P_contradict=0.35 证伪惩罚。",
        )

    # Ambiguous borderline (3.5 <= max_z < 5.5 without is_anomaly flag)
    return 0.28, 0.18, False, False, f"FDC 指标处于临界模糊区间（max|Z|={max_z:.2f}，未确认物理异常）。"


def score_and_arbitrate_candidates(
    yms_round1: Dict[str, Any],
    fdc_round1: Dict[str, Dict[str, Any]],
    yms_round2: Optional[Dict[str, Any]] = None,
    fdc_round2: Optional[Dict[str, Dict[str, Any]]] = None,
    conflict_type: Optional[str] = None,
) -> Dict[str, Any]:
    """Compute physics-weighted posterior C_joint(e), falsify healthy chambers, and decide resolved vs abstain."""
    yms_status = str((yms_round2 or yms_round1).get("status") or "")
    if yms_status == "normal":
        return {
            "status": "fast_pass_normal",
            "joint_confidence": 1.0,
            "yms_degraded": False,
            "fdc_degraded": False,
            "allow_auto_quarantine": False,
            "primary_root": None,
            "secondary_roots": [],
            "falsified_suspects": [],
            "score_breakdown": [],
        }

    r1_fdc = {str(k).upper(): v for k, v in (fdc_round1 or {}).items()}
    r2_fdc = {str(k).upper(): v for k, v in (fdc_round2 or {}).items()}

    if yms_status == "yms_unreachable":
        fdc_also_down = any(
            str((art or {}).get("status") or "") == "fdc_unreachable"
            for art in (*r1_fdc.values(), *r2_fdc.values())
        )
        return {
            "status": "escalated_human_council",
            "joint_confidence": 0.0,
            "yms_degraded": True,
            "fdc_degraded": fdc_also_down,
            "partial_fdc_degraded": False,
            "degraded_chambers": [],
            "allow_auto_quarantine": False,
            "primary_root": None,
            "secondary_roots": [],
            "falsified_suspects": [],
            "score_breakdown": [],
        }
    merged_fdc: Dict[str, Dict[str, Any]] = dict(r1_fdc)
    r2_probe_degraded_chambers: List[str] = []
    for ch_key, r2_art in r2_fdc.items():
        if str((r2_art or {}).get("status") or "") == "fdc_unreachable" and _is_r1_fdc_conclusive(r1_fdc.get(ch_key)):
            # Preserve conclusive Round-1 physical evidence against transient Round-2 probe failure,
            # while recording the partial Round-2 degradation for observability.
            r2_probe_degraded_chambers.append(ch_key)
            continue
        merged_fdc[ch_key] = r2_art

    # Index suspects from Round 1 and Round 2 (Round 2 overrides Round 1 stats for surviving candidates)
    candidates: Dict[str, Dict[str, Any]] = {}
    for src_round, yms_art in ((1, yms_round1), (2, yms_round2)):
        if not yms_art:
            continue
        for s in yms_art.get("suspects") or []:
            step_id = str(s.get("step_id") or "ETCH_MAIN").strip().upper()
            tool_id = str(s.get("tool_id") or "").strip().upper()
            chamber_id = str(s.get("chamber_id") or "").strip().upper()
            if not tool_id or not chamber_id:
                continue
            ekey = _entity_key(step_id, tool_id, chamber_id)
            candidates[ekey] = {
                "step_id": step_id,
                "tool_id": tool_id,
                "chamber_id": chamber_id,
                "suspect": s,
                "last_seen_round": src_round,
            }

    # Also include any FDC chamber where physical anomaly was directly detected
    for ch_key, f_art in merged_fdc.items():
        if bool(f_art.get("is_anomaly")):
            step_id = str(f_art.get("step_id") or "ETCH_MAIN").strip().upper()
            tool_id = str(f_art.get("tool_id") or ch_key.split(":")[0]).strip().upper()
            chamber_id = str(f_art.get("chamber_id") or ch_key.split(":")[-1]).strip().upper()
            ekey = _entity_key(step_id, tool_id, chamber_id)
            if ekey not in candidates:
                candidates[ekey] = {
                    "step_id": step_id,
                    "tool_id": tool_id,
                    "chamber_id": chamber_id,
                    "suspect": None,
                    "last_seen_round": 2 if ch_key in r2_fdc else 1,
                }

    score_breakdown: List[Dict[str, Any]] = []
    falsified_suspects: List[Dict[str, Any]] = []
    valid_scored: List[Dict[str, Any]] = []
    # Only treat FDC degradation as blocking when a candidate etch suspect is degraded
    # (or when no candidates exist and an FDC probe returned fdc_unreachable).
    any_fdc_degraded = (
        any(str(v.get("status") or "") == "fdc_unreachable" for v in merged_fdc.values())
        if not candidates
        else False
    )

    for ekey, info in candidates.items():
        step_id = info["step_id"]
        tool_id = info["tool_id"]
        chamber_id = info["chamber_id"]
        suspect = info["suspect"]
        etch_flag = is_etch_entity(step_id, tool_id)
        ch_key = f"{tool_id}:{chamber_id}"

        s_stat = _compute_stat_score(suspect)
        s_wat = _compute_wat_score(suspect, s_stat, is_etch=etch_flag)
        has_wat_ev = _has_positive_wat_evidence(suspect)

        evidence_ids: List[str] = []
        if suspect:
            if suspect.get("evidence_id"):
                evidence_ids.append(str(suspect["evidence_id"]))
            if suspect.get("wat_evidence_id"):
                evidence_ids.append(str(suspect["wat_evidence_id"]))

        if etch_flag:
            f_art = merged_fdc.get(ch_key)
            if f_art:
                for ev in f_art.get("evidence_items") or []:
                    if ev.get("evidence_id") and ev["evidence_id"] not in evidence_ids:
                        evidence_ids.append(str(ev["evidence_id"]))
            s_phys, p_contra, is_falsified, is_degraded, phys_note = _compute_etch_phys_and_penalty(f_art)
            if is_degraded:
                any_fdc_degraded = True
            raw_joint = (
                W_ETCH_STAT * s_stat
                + W_ETCH_PHYS * s_phys
                + W_ETCH_WAT * s_wat
                - p_contra
            )
            c_joint = max(0.0, min(1.0, raw_joint))
            if is_degraded:
                c_joint = min(c_joint, FDC_DEGRADED_CONFIDENCE_CAP)
            weights = {"w_stat": W_ETCH_STAT, "w_phys": W_ETCH_PHYS, "w_wat": W_ETCH_WAT}
            fdc_max_z = float(f_art.get("max_abs_z") or 0.0) if f_art else None
            primary_subsystem = str(f_art.get("primary_subsystem") or "") if f_art else ""
        else:
            s_phys = 0.0
            p_contra = 0.0
            is_falsified = False
            is_degraded = False
            phys_note = "非刻蚀工序（无 Etch FDC 探针），权重自动归一化至 YMS 共性统计 + WAT/PM 证据。"
            raw_joint = W_NON_ETCH_STAT * s_stat + W_NON_ETCH_WAT * s_wat
            c_joint = max(0.0, min(1.0, raw_joint))
            weights = {"w_stat": W_NON_ETCH_STAT, "w_phys": 0.0, "w_wat": W_NON_ETCH_WAT}
            fdc_max_z = None
            primary_subsystem = "non_etch_process"

        c_joint = round(c_joint, 4)
        entry = {
            "step_id": step_id,
            "tool_id": tool_id,
            "chamber_id": chamber_id,
            "is_etch": etch_flag,
            "s_stat": s_stat,
            "s_phys": s_phys,
            "s_wat": s_wat,
            "p_contradict": p_contra,
            "weights": weights,
            "joint_confidence": c_joint,
            "falsified": is_falsified,
            "fdc_degraded": is_degraded,
            "has_wat_evidence": has_wat_ev,
            "last_seen_round": int(info.get("last_seen_round") or 1),
            "fdc_max_abs_z": fdc_max_z,
            "primary_subsystem": primary_subsystem,
            "note": phys_note,
            "evidence_ids": evidence_ids,
        }
        score_breakdown.append(entry)

        if is_falsified:
            falsified_suspects.append(
                {
                    "step_id": step_id,
                    "tool_id": tool_id,
                    "chamber_id": chamber_id,
                    "joint_confidence": c_joint,
                    "penalty_applied": p_contra,
                    "fdc_max_abs_z": fdc_max_z,
                    "reason": phys_note,
                    "evidence_ids": evidence_ids,
                }
            )
        else:
            valid_scored.append(entry)

    score_breakdown.sort(key=lambda x: x["joint_confidence"], reverse=True)
    valid_scored.sort(key=lambda x: x["joint_confidence"], reverse=True)

    degraded_chambers: List[str] = sorted(
        {
            *(
                f"{e['tool_id']}:{e['chamber_id']}"
                for e in score_breakdown
                if e["is_etch"] and e["fdc_degraded"]
            ),
            *r2_probe_degraded_chambers,
        }
    )

    # Check if FDC degradation prevents safe locking of the top candidate
    if not valid_scored:
        return {
            "status": "escalated_human_council",
            "joint_confidence": 0.0,
            "yms_degraded": False,
            "fdc_degraded": any_fdc_degraded,
            "partial_fdc_degraded": False,
            "degraded_chambers": degraded_chambers,
            "allow_auto_quarantine": False,
            "primary_root": None,
            "secondary_roots": [],
            "falsified_suspects": falsified_suspects,
            "score_breakdown": score_breakdown,
        }

    top_cand = valid_scored[0]
    best_conf = float(top_cand["joint_confidence"])

    if top_cand["fdc_degraded"] or best_conf < ABSTAIN_CONFIDENCE_THRESHOLD:
        return {
            "status": "escalated_human_council",
            "joint_confidence": best_conf,
            "yms_degraded": False,
            "fdc_degraded": any_fdc_degraded,
            "partial_fdc_degraded": False,
            "degraded_chambers": degraded_chambers,
            "allow_auto_quarantine": False,
            "primary_root": None,
            "secondary_roots": [],
            "falsified_suspects": falsified_suspects,
            "score_breakdown": score_breakdown,
        }

    # Distinguish blocking FDC degradation (a strong competing etch suspect lost FDC coverage)
    # from benign partial degradation (low-priority non-competing etch probe dropped while primary root is locked).
    blocking_fdc_degraded = False
    for other in score_breakdown:
        if other is top_cand or not other["is_etch"] or not other["fdc_degraded"]:
            continue
        optimistic_joint = (
            W_ETCH_STAT * float(other["s_stat"])
            + W_ETCH_PHYS * 1.0
            + W_ETCH_WAT * float(other["s_wat"])
        )
        if float(other["s_stat"]) >= PARTIAL_DEGRADED_COMPETITOR_STAT_MIN and (
            not top_cand["is_etch"]
            or optimistic_joint >= best_conf - PARTIAL_DEGRADED_COMPETITOR_MARGIN
        ):
            blocking_fdc_degraded = True
            break

    partial_fdc_degraded = bool(degraded_chambers) and not blocking_fdc_degraded

    primary_root = {
        "step_id": top_cand["step_id"],
        "tool_id": top_cand["tool_id"],
        "chamber_id": top_cand["chamber_id"],
        "joint_confidence": top_cand["joint_confidence"],
        "primary_subsystem": top_cand["primary_subsystem"],
        "evidence_ids": top_cand["evidence_ids"],
    }

    secondary_roots: List[Dict[str, Any]] = []
    is_composite_case = (
        conflict_type == CONFLICT_C_COMPOSITE
        or bool((yms_round1 or {}).get("is_composite"))
        or bool((yms_round1 or {}).get("secondary_pattern"))
        or bool((yms_round2 or {}).get("is_composite"))
        or bool((yms_round2 or {}).get("secondary_pattern"))
    )
    has_r2_suspects = bool(yms_round2 and (yms_round2.get("suspects") or []))
    if is_composite_case:
        primary_tuple = (primary_root["step_id"], primary_root["tool_id"], primary_root["chamber_id"])
        sec_candidates: List[Dict[str, Any]] = []
        for extra in valid_scored[1:]:
            if extra["fdc_degraded"]:
                continue
            extra_tuple = (extra["step_id"], extra["tool_id"], extra["chamber_id"])
            if extra_tuple == primary_tuple:
                continue
            # Exclude Round-1 non-etch suspects dropped after Round-2 composite split/re-evaluation
            if has_r2_suspects and not extra["is_etch"] and int(extra.get("last_seen_round") or 1) < 2:
                continue
            min_threshold = (
                NON_ETCH_NO_WAT_SECONDARY_THRESHOLD
                if (not extra["is_etch"] and not extra["has_wat_evidence"])
                else COMPOSITE_SECONDARY_THRESHOLD
            )
            if float(extra["joint_confidence"]) >= min_threshold:
                sec_candidates.append(extra)

        sec_candidates.sort(
            key=lambda x: (
                float(x["joint_confidence"]),
                1 if x["has_wat_evidence"] else 0,
            ),
            reverse=True,
        )
        for extra in sec_candidates[:MAX_SECONDARY_ROOTS]:
            secondary_roots.append(
                {
                    "step_id": extra["step_id"],
                    "tool_id": extra["tool_id"],
                    "chamber_id": extra["chamber_id"],
                    "joint_confidence": extra["joint_confidence"],
                    "primary_subsystem": extra["primary_subsystem"],
                    "evidence_ids": extra["evidence_ids"],
                }
            )

    return {
        "status": "resolved",
        "joint_confidence": best_conf,
        "yms_degraded": False,
        "fdc_degraded": blocking_fdc_degraded,
        "partial_fdc_degraded": partial_fdc_degraded,
        "degraded_chambers": degraded_chambers,
        "allow_auto_quarantine": not blocking_fdc_degraded,
        "primary_root": primary_root,
        "secondary_roots": secondary_roots,
        "falsified_suspects": falsified_suspects,
        "score_breakdown": score_breakdown,
    }
