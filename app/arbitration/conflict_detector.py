from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.arbitration.verifier import format_defect_pattern_zh

MAX_REVERIFY_ROUNDS = 1

CONFLICT_A_CONFOUNDER = "CONFLICT_A_CONFOUNDER"
CONFLICT_B_SUBTHRESHOLD = "CONFLICT_B_SUBTHRESHOLD"
CONFLICT_C_COMPOSITE = "CONFLICT_C_COMPOSITE"


def is_etch_entity(step_id: Optional[str], tool_id: Optional[str]) -> bool:
    s = (step_id or "").strip().upper()
    t = (tool_id or "").strip().upper()
    return s == "ETCH_MAIN" or s.startswith("ETCH") or t.startswith("ETCH")


def _has_latent_drift_signal(fdc_art: Dict[str, Any]) -> bool:
    """Check whether an FDC Round-1 artifact without default Z=5.5 alarm exhibits sub-threshold drift."""
    max_z = float(fdc_art.get("max_abs_z") or 0.0)
    if max_z >= 3.2:
        return True
    if str(fdc_art.get("status") or "") == "subthreshold_drift":
        return True
    pca = fdc_art.get("pca") or {}
    if bool(pca.get("is_mv_anomaly")) and max_z >= 2.8:
        return True
    for sens in fdc_art.get("top_sensors") or []:
        slope_r2 = float(sens.get("slope_r2") or 0.0)
        z_val = abs(float(sens.get("z_score") or 0.0))
        if slope_r2 >= 0.65 and z_val >= 2.8:
            return True
    return False


def detect_cross_agent_conflict(
    yms_artifact: Dict[str, Any],
    fdc_artifacts: Dict[str, Dict[str, Any]],
    round_completed: int = 1,
    fdc_wafer_map: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Deterministically classify cross-agent conflict (A/B/C) and synthesize bounded Round-2 follow-ups."""
    norm_fdc = {str(k).upper(): v for k, v in (fdc_artifacts or {}).items()}
    unreachable_keys = {
        k for k, v in norm_fdc.items() if str(v.get("status") or "") == "fdc_unreachable"
    }
    any_fdc_degraded = bool(unreachable_keys)
    all_fdc_degraded = bool(norm_fdc) and len(unreachable_keys) == len(norm_fdc)

    # Boundedness iron law: at most 1 reverify round (never trigger round >= 3)
    if round_completed > MAX_REVERIFY_ROUNDS:
        return {
            "has_conflict": False,
            "conflict_type": None,
            "fdc_degraded": any_fdc_degraded,
            "summary": "有界二轮追问已完成（达到 max_reverify_rounds=1 上限），进入物理加权裁决。",
            "followup_actions": [],
            "yms_followup_params": None,
            "fdc_followup_targets": [],
        }

    if str(yms_artifact.get("status") or "") in {"normal", "yms_unreachable"}:
        return {
            "has_conflict": False,
            "conflict_type": None,
            "fdc_degraded": any_fdc_degraded,
            "summary": "无跨系统证据冲突。",
            "followup_actions": [],
            "yms_followup_params": None,
            "fdc_followup_targets": [],
        }

    if all_fdc_degraded:
        return {
            "has_conflict": False,
            "conflict_type": None,
            "fdc_degraded": True,
            "summary": "FDC 物理探针服务不可达，跳过二轮追问并进入安全降级仲裁。",
            "followup_actions": [],
            "yms_followup_params": None,
            "fdc_followup_targets": [],
        }

    suspects: List[Dict[str, Any]] = list(yms_artifact.get("suspects") or [])
    is_composite = bool(yms_artifact.get("is_composite")) or bool(yms_artifact.get("secondary_pattern"))

    # 1. CONFLICT_C_COMPOSITE: Multi-mechanism superimposed defect (e.g. Edge-Ring + Scratch)
    if is_composite:
        defect_pat = str(yms_artifact.get("defect_pattern") or "Composite")
        sec_pat = str(yms_artifact.get("secondary_pattern") or "Secondary")
        defect_pat_disp = format_defect_pattern_zh(defect_pat)
        sec_pat_disp = format_defect_pattern_zh(sec_pat)
        falsified_chambers: List[str] = []
        fdc_targets: List[Dict[str, Any]] = []

        for s in suspects:
            if is_etch_entity(s.get("step_id"), s.get("tool_id")):
                ch_key = f"{s.get('tool_id')}:{s.get('chamber_id')}".upper()
                f_art = norm_fdc.get(ch_key)
                if ch_key in unreachable_keys:
                    # Never falsely exclude an unreachable chamber or redundantly stall Round 2 on it
                    continue
                if f_art and not bool(f_art.get("is_anomaly")) and float(f_art.get("max_abs_z") or 0.0) < 3.2:
                    falsified_chambers.append(ch_key)
                else:
                    fdc_targets.append(
                        {
                            "step_id": s.get("step_id") or "ETCH_MAIN",
                            "tool_id": str(s.get("tool_id")).upper(),
                            "chamber_id": str(s.get("chamber_id")).upper(),
                            "z_threshold_override": 3.5,
                        }
                    )

        for mapped_ch in (fdc_wafer_map or {}).keys():
            mk = str(mapped_ch).upper()
            parts = mk.split(":", 1)
            if (
                len(parts) == 2
                and mk not in unreachable_keys
                and mk not in falsified_chambers
                and not any(f"{t['tool_id']}:{t['chamber_id']}" == mk for t in fdc_targets)
            ):
                fdc_targets.append(
                    {
                        "step_id": "ETCH_MAIN",
                        "tool_id": parts[0],
                        "chamber_id": parts[1],
                        "z_threshold_override": 3.5,
                    }
                )

        actions = [
            f"追问 YMS 拆分复合缺陷（{defect_pat_disp} / {sec_pat_disp}）的等离子体分量与机械/跨工序第二根因，补充 WAT/PM 证据",
            "追问 FDC 以 z_threshold_override=3.5 复核关联刻蚀腔室，区分刻蚀根因与非刻蚀叠加根因",
        ]
        return {
            "has_conflict": True,
            "conflict_type": CONFLICT_C_COMPOSITE,
            "fdc_degraded": any_fdc_degraded,
            "summary": (
                f"检测到复合双源叠加冲突：晶圆呈现叠加图案 {defect_pat_disp}，"
                "单一刻蚀工序无法解释机械/跨工序次生缺陷分量，需拆分多源联合根因。"
            ),
            "followup_actions": actions,
            "yms_followup_params": {
                "split_composite": True,
                "exclude_chambers": falsified_chambers,
                "exclude_tools": [],
            },
            "fdc_followup_targets": fdc_targets,
        }

    if not suspects:
        return {
            "has_conflict": False,
            "conflict_type": None,
            "fdc_degraded": any_fdc_degraded,
            "summary": "YMS 未返回候选嫌疑机台。",
            "followup_actions": [],
            "yms_followup_params": None,
            "fdc_followup_targets": [],
        }

    top = suspects[0]
    top_step = str(top.get("step_id") or "")
    top_tool = str(top.get("tool_id") or "").upper()
    top_ch = str(top.get("chamber_id") or "").upper()
    top_key = f"{top_tool}:{top_ch}"

    if is_etch_entity(top_step, top_tool):
        fdc_top = norm_fdc.get(top_key)
        if top_key in unreachable_keys or (fdc_top is None and any_fdc_degraded):
            return {
                "has_conflict": False,
                "conflict_type": None,
                "fdc_degraded": True,
                "summary": f"头号刻蚀嫌疑腔室 {top_key} 的 FDC 物理探针不可达，跳过二轮追问并进入安全降级仲裁。",
                "followup_actions": [],
                "yms_followup_params": None,
                "fdc_followup_targets": [],
            }
        if fdc_top is not None and not bool(fdc_top.get("is_anomaly")):
            max_z = float(fdc_top.get("max_abs_z") or 0.0)

            # 2. CONFLICT_B_SUBTHRESHOLD: Default Z=5.5 missed latent physical drift (max_abs_z >= 3.2 or slope/PCA)
            if _has_latent_drift_signal(fdc_top):
                defect_pat = str(yms_artifact.get("defect_pattern") or "Spatial-Defect")
                defect_pat_disp = format_defect_pattern_zh(defect_pat)
                actions = [
                    f"携带晶圆缺陷模式（{defect_pat_disp}）追问 FDC，对 {top_key} 启用无状态降阈（z_threshold_override=3.5）",
                    f"要求 FDC 复核 {top_key} 72 维波形单调斜率（R²）、多变量 PCA T²/SPE 与维修手册条目",
                ]
                return {
                    "has_conflict": True,
                    "conflict_type": CONFLICT_B_SUBTHRESHOLD,
                    "fdc_degraded": any_fdc_degraded,
                    "summary": (
                        f"检测到亚阈值漂移漏报冲突：YMS 空间缺陷指向 {top_key}，"
                        f"FDC 在默认高门槛 Z=5.5 下未报硬告警但存在潜伏物理漂移迹象（max|Z|={max_z:.2f}），发起降阈 Z=3.5 复核。"
                    ),
                    "followup_actions": actions,
                    "yms_followup_params": None,
                    "fdc_followup_targets": [
                        {
                            "step_id": top_step or "ETCH_MAIN",
                            "tool_id": top_tool,
                            "chamber_id": top_ch,
                            "z_threshold_override": 3.5,
                            "defect_hint": defect_pat,
                        }
                    ],
                }

            # 3. CONFLICT_A_CONFOUNDER: FDC proves top etch suspect is physically normal (max_abs_z < 3.2)
            sibling_ch = "CH-B" if top_ch == "CH-A" else "CH-A"
            mapped_upper = {str(k).upper() for k in (fdc_wafer_map or {}).keys()}
            sibling_key = f"{top_tool}:{sibling_ch}"
            candidate_fdc_keys: List[str] = [top_key]
            # Only probe sibling chamber when explicitly mapped for this lot or when no fdc_wafer_map exists,
            # avoiding spurious 404 probes on unrouted chambers in live multi-service mode.
            if not mapped_upper or sibling_key in mapped_upper:
                candidate_fdc_keys.append(sibling_key)
            for s in suspects[1:]:
                if is_etch_entity(s.get("step_id"), s.get("tool_id")):
                    k = f"{s.get('tool_id')}:{s.get('chamber_id')}".upper()
                    if k not in candidate_fdc_keys:
                        candidate_fdc_keys.append(k)
            for mapped_ch in (fdc_wafer_map or {}).keys():
                mk = str(mapped_ch).upper()
                if mk not in candidate_fdc_keys:
                    candidate_fdc_keys.append(mk)

            fdc_targets = []
            for ck in candidate_fdc_keys:
                if ck in unreachable_keys:
                    continue
                parts = ck.split(":", 1)
                if len(parts) == 2:
                    fdc_targets.append(
                        {
                            "step_id": "ETCH_MAIN",
                            "tool_id": parts[0],
                            "chamber_id": parts[1],
                            "z_threshold_override": 3.5,
                        }
                    )

            # Check if sibling chamber is explicitly mapped as anomalous candidate; always exclude falsified chamber
            excl_tools = [] if sibling_key in mapped_upper else [top_tool]

            actions = [
                f"FDC 物理证伪首轮头号嫌疑 {top_key}（max|Z|={max_z:.2f} < 3.2），追问 YMS 传入 exclude_chambers=['{top_key}'] 下钻次优工序及 WAT/PM SQL",
                f"同步指示 FDC 核查同批次其他关联刻蚀腔室（含邻腔 {sibling_key} 等）以防同机台路由混淆",
            ]
            return {
                "has_conflict": True,
                "conflict_type": CONFLICT_A_CONFOUNDER,
                "fdc_degraded": any_fdc_degraded,
                "summary": (
                    f"检测到路由混杂假阳性冲突：YMS 首轮统计怀疑 {top_key}，"
                    f"但 FDC 72 维传感器平稳正常（max|Z|={max_z:.2f}），高度疑似批次共线混杂，启动排除反查。"
                ),
                "followup_actions": actions,
                "yms_followup_params": {
                    "exclude_chambers": [top_key],
                    "exclude_tools": excl_tools,
                },
                "fdc_followup_targets": fdc_targets,
            }

    return {
        "has_conflict": False,
        "conflict_type": None,
        "fdc_degraded": any_fdc_degraded,
        "summary": "YMS 统计归因与 FDC 物理探针证据一致，无需二轮反查。",
        "followup_actions": [],
        "yms_followup_params": None,
        "fdc_followup_targets": [],
    }
