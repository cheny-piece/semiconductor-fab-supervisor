/**
 * Unified Chinese display label dictionaries & formatters shared across
 * ArbitrationSwimlane, UnifiedKnowledgeCenter, and FdcWorkbenchView.
 * Eliminates cross-component enum drift and raw snake_case leakage.
 */

export const SUBSYSTEM_LABELS = {
  rf_power: "射频功率子系统 (RF Power)",
  bottom_rf: "底部射频子系统 (Bottom RF)",
  top_rf: "顶部射频子系统 (Top RF)",
  tcp_rf: "顶部射频子系统 (TCP RF)",
  rf_match: "射频匹配网络 (RF Match)",
  vacuum_pressure: "真空压力子系统 (Vacuum/Pressure)",
  pressure: "腔室压力子系统 (Pressure)",
  gas_flow: "工艺气路子系统 (Gas Flow)",
  gas_mfc: "气体流量子系统 (Gas MFC)",
  temperature: "腔室控温子系统 (ESC Temp)",
  esc_temp: "静电卡盘控温 (ESC Temp)",
  esc_cooling: "静电卡盘背冷氦气 (ESC Cooling)",
  helium_chuck: "氦气背冷卡盘 (He Chuck)",
  esc_helium: "静电卡盘与背冷氦气 (ESC He)",
  endpoint: "终点检测光学 (OES Endpoint)",
  optical_oes: "光学终点检测 (Optical OES)",
  endpoint_oes: "光学终点检测 (Endpoint OES)",
  non_etch_process: "非刻蚀工序 (Non-Etch)",
  fdc_service_unreachable: "FDC 探针离线（安全降级）",
  yms_service_unreachable: "YMS 服务离线（安全降级）",
  none: "全通道平稳",
};

export const OCAP_ACTION_LABELS = {
  chamber_quarantine: "停腔隔离检修",
  subthreshold_probe: "降阈复核探测",
  preventive_maintenance: "预防性清腔保养",
  lot_hold_containment: "爆炸半径扣批围堵",
  qual_release: "复机首件 Qual 验收",
  dispatch_governance: "排程红线与审批门禁",
  cross_process_arbitration: "跨工序联合仲裁",
  containment_and_qual: "停腔围堵与首件 Qual",
  containment: "紧急围堵扣留",
  containment_hold: "围堵扣留",
  quarantine: "故障停腔隔离",
  inspection: "抽检与工艺复核",
  reschedule: "CP-SAT 跨腔重排",
  maintenance: "预防性保养检修",
  escalation: "升级专家会诊",
  fast_pass: "常规放行归档",
  threshold_reverify: "降阈复核",
  pm_qualification: "保养与首件放行",
  dispatch_redline: "排程资质红线",
  abstain_escalation: "低信度弃权升级",
  fault_remediation: "故障排障处置",
};

export const WAVEFORM_SHAPE_LABELS = {
  transient_spike: "瞬态尖峰",
  spike: "瞬态尖峰",
  step_shift: "台阶突变",
  step_change: "台阶突变",
  sustained_shift: "持续偏移",
  linear_ramp: "线性爬坡",
  ramp_drift: "单调爬坡漂移",
  monotonic_drift: "单调漂移",
  drift: "缓慢漂移",
  oscillation: "高频振荡",
  periodic_oscillation: "周期振荡",
  normal_flat: "平稳正常",
  flat: "平稳正常",
  normal: "平稳正常",
};

export const REJECT_CATEGORY_LABELS = {
  wrong_arbitration: "仲裁根因偏差",
  missed_secondary_root: "漏判复合次生根因",
  unrealistic_schedule: "排程方案失真",
  hallucinated_citation: "证据引用不实",
};

export const DEFECT_PATTERN_LABELS = {
  none: "正常无缺陷",
  unknown: "未识别（服务降级）",
  Unknown: "未识别（服务降级）",
  "Edge-Ring": "Edge-Ring (边缘环状)",
  "Edge-Loc": "Edge-Loc (边缘局部)",
  Scratch: "Scratch (机械划伤)",
  Center: "Center (中心圆斑)",
  Donut: "Donut (环形圆斑)",
  Loc: "Loc (局部聚集)",
  Random: "Random (随机散点)",
  "Near-full": "Near-full (整片失效)",
  "Edge-Ring+Scratch": "Edge-Ring + Scratch (复合双源)",
};

export function formatSubsystemLabel(raw, fallback = "") {
  const key = String(raw || "").trim();
  if (!key) return fallback;
  const norm = key.toLowerCase();
  return SUBSYSTEM_LABELS[key] || SUBSYSTEM_LABELS[norm] || fallback || key;
}

export function formatOcapActionLabel(actionType, fallback = "标准规程") {
  const key = String(actionType || "").trim();
  if (!key) return fallback;
  const norm = key.toLowerCase();
  return OCAP_ACTION_LABELS[key] || OCAP_ACTION_LABELS[norm] || fallback || key;
}

export function formatWaveformShapeLabel(shape, shapeLabel = "") {
  const rawLabel = String(shapeLabel || "").trim();
  if (rawLabel) {
    const labelNorm = rawLabel.toLowerCase();
    return WAVEFORM_SHAPE_LABELS[rawLabel] || WAVEFORM_SHAPE_LABELS[labelNorm] || rawLabel;
  }
  const key = String(shape || "").trim();
  if (!key) return "";
  const norm = key.toLowerCase();
  return WAVEFORM_SHAPE_LABELS[key] || WAVEFORM_SHAPE_LABELS[norm] || key;
}

export function formatRejectCategoryLabel(category, fallback = "历史驳回") {
  const key = String(category || "").trim();
  if (!key) return fallback;
  const norm = key.toLowerCase();
  return REJECT_CATEGORY_LABELS[key] || REJECT_CATEGORY_LABELS[norm] || fallback || key;
}

const DEFECT_PATTERN_LABELS_LOWER = Object.fromEntries(
  Object.entries(DEFECT_PATTERN_LABELS).map(([k, v]) => [k.toLowerCase(), v])
);

export function formatDefectPatternLabel(pattern) {
  const key = String(pattern || "none").trim();
  if (!key) return DEFECT_PATTERN_LABELS.none;
  const direct = DEFECT_PATTERN_LABELS[key] || DEFECT_PATTERN_LABELS_LOWER[key.toLowerCase()];
  if (direct) return direct;
  if (key.includes("+")) {
    const compactNorm = key
      .split("+")
      .map((part) => part.trim())
      .filter(Boolean)
      .join("+")
      .toLowerCase();
    if (DEFECT_PATTERN_LABELS_LOWER[compactNorm]) {
      return DEFECT_PATTERN_LABELS_LOWER[compactNorm];
    }
    const parts = key
      .split("+")
      .map((part) => part.trim())
      .filter(Boolean)
      .map((part) => DEFECT_PATTERN_LABELS[part] || DEFECT_PATTERN_LABELS_LOWER[part.toLowerCase()] || part);
    if (parts.length > 0) return parts.join(" + ");
  }
  return key;
}

export function formatA2AMeshStatusSummary(agentCards = []) {
  const list = Array.isArray(agentCards) ? agentCards : [];
  const total = list.length;
  if (total === 0) return "A2A 节点待探活";
  const onlineCount = list.filter((c) => Boolean(c?.online)).length;
  const snapshotCount = list.filter(
    (c) => !c?.online && String(c?.rawStatus || "").toLowerCase() === "ready_snapshot"
  ).length;
  const offlineCount = Math.max(0, total - onlineCount - snapshotCount);
  if (offlineCount === 0 && snapshotCount === 0) {
    return `A2A 节点 ${onlineCount}/${total} 全部在线`;
  }
  if (offlineCount === 0 && snapshotCount > 0) {
    return `A2A 节点 ${onlineCount} 在线 + ${snapshotCount} 快照就绪（共 ${total} 节点）`;
  }
  if (snapshotCount > 0) {
    return `A2A 节点 ${onlineCount} 在线 · ${snapshotCount} 快照就绪 · ${offlineCount} 离线（共 ${total} 节点）`;
  }
  return `A2A 节点 ${onlineCount}/${total} 在线（${offlineCount} 离线）`;
}

const CJK_CHAR_RE = /[\u4e00-\u9fff]/;

function formatSuspectChamberKey(suspect) {
  if (!suspect || typeof suspect !== "object") return "";
  const tc = [suspect.tool_id, suspect.chamber_id].filter(Boolean).join(":");
  if (tc) return tc;
  return String(suspect.step_id || "").trim();
}

export function formatYmsProofSummary(artifact) {
  if (!artifact || typeof artifact !== "object") return "";
  const raw = String(artifact.summary || "").trim();
  if (raw && CJK_CHAR_RE.test(raw)) return raw;

  const isUnreachable =
    artifact.status === "yms_unreachable" ||
    artifact.vision_route === "degraded_unreachable";
  if (isUnreachable) {
    return "YMS 良率诊断服务当前不可达，已安全降级等待人工核验。";
  }

  const patternRaw = String(artifact.defect_pattern || "").trim();
  const isNormal = artifact.status === "normal" || patternRaw.toLowerCase() === "none";
  const yieldText =
    artifact.yield_pct != null && !Number.isNaN(Number(artifact.yield_pct))
      ? `${Number(artifact.yield_pct).toFixed(1)}%`
      : "";
  if (isNormal) {
    return yieldText
      ? `晶圆良率 ${yieldText}，未检出空间缺陷图案，符合 0-Token 快路径放行条件。`
      : "未检出空间缺陷图案，符合 0-Token 快路径放行条件。";
  }

  const primaryLabel = formatDefectPatternLabel(patternRaw || "unknown");
  const secondaryRaw = String(artifact.secondary_pattern || "").trim();
  const patternDesc = secondaryRaw
    ? `${primaryLabel} + ${formatDefectPatternLabel(secondaryRaw)}`
    : primaryLabel;
  const suspects = Array.isArray(artifact.suspects)
    ? artifact.suspects.map(formatSuspectChamberKey).filter(Boolean).slice(0, 2)
    : [];
  const prefix = artifact.is_composite || secondaryRaw ? "复合缺陷" : "空间缺陷";
  const yieldPart = yieldText ? `致良率跌至 ${yieldText}` : "触发异常归因";
  if (suspects.length > 0) {
    return `${prefix} ${patternDesc} ${yieldPart}，统计共性指向 ${suspects.join("、")}。`;
  }
  return `${prefix} ${patternDesc} ${yieldPart}，正在联动多源证据交叉核验。`;
}

export function formatFdcProofSummary(artifact) {
  if (!artifact || typeof artifact !== "object") return "";
  const raw = String(artifact.summary || "").trim();
  if (raw && CJK_CHAR_RE.test(raw)) return raw;

  const rawSub = String(artifact.primary_subsystem || artifact.causal_roots?.[0] || "").trim();
  const isUnreachable =
    artifact.status === "fdc_unreachable" ||
    rawSub.toLowerCase() === "fdc_service_unreachable";
  const chamber = [artifact.tool_id, artifact.chamber_id].filter(Boolean).join(":") || "目标腔室";
  if (isUnreachable) {
    return `${chamber} FDC 物理探针当前不可达，已触发安全降级保护。`;
  }

  const maxZ =
    artifact.max_abs_z != null && !Number.isNaN(Number(artifact.max_abs_z))
      ? `${Number(artifact.max_abs_z).toFixed(2)}σ`
      : "--";
  const thresh =
    artifact.z_threshold_used != null && !Number.isNaN(Number(artifact.z_threshold_used))
      ? `${Number(artifact.z_threshold_used).toFixed(1)}σ`
      : "5.5σ";
  const isSubthreshold = artifact.status === "subthreshold_drift";
  const isAnomaly = Boolean(artifact.is_anomaly) || artifact.status === "anomaly" || isSubthreshold;
  const subLabel = formatSubsystemLabel(rawSub, isAnomaly ? "关键物理子系统" : "全通道平稳");

  if (isSubthreshold) {
    return `${chamber} 降阈复核（${thresh}）检出亚阈值早期漂移（峰值 ${maxZ}，子系统：${subLabel}）。`;
  }
  if (isAnomaly) {
    return `${chamber} 物理传感器异常确证（峰值 ${maxZ}，子系统：${subLabel}）。`;
  }
  return `${chamber} FDC 物理通道平稳正常（峰值 ${maxZ} < ${thresh} 门限，无异常告警）。`;
}

const KNOWN_DEFECT_TOKEN_RE =
  /(?<![A-Za-z0-9_])(Edge-Ring\s*\+\s*Scratch|Edge-Ring|Edge-Loc|Near-full|Scratch|Center|Donut|Random|Loc)(?![A-Za-z0-9_])/gi;

function localizeDefectSegment(segment) {
  const s = String(segment || "");
  if (!s || CJK_CHAR_RE.test(s)) return s;
  return s.replace(KNOWN_DEFECT_TOKEN_RE, (token) => formatDefectPatternLabel(token));
}

/**
 * Normalize legacy internal enums and bare English defect pattern names inside
 * arbitration executive summaries, conflict descriptions, and persisted case summaries.
 * Strictly idempotent: already-annotated bilingual labels and SOP titles are never altered.
 */
export function formatArbitrationDisplayText(text) {
  if (!text) return "";
  let out = String(text)
    .replace(
      /\(\s*CONFLICT_A_CONFOUNDER\s*\)|（\s*CONFLICT_A_CONFOUNDER\s*）|\bCONFLICT_A_CONFOUNDER\b/g,
      "（路由混杂假阳性）"
    )
    .replace(
      /\(\s*CONFLICT_B_SUBTHRESHOLD\s*\)|（\s*CONFLICT_B_SUBTHRESHOLD\s*）|\bCONFLICT_B_SUBTHRESHOLD\b/g,
      "（亚阈值漂移漏报）"
    )
    .replace(
      /\(\s*CONFLICT_C_COMPOSITE\s*\)|（\s*CONFLICT_C_COMPOSITE\s*）|\bCONFLICT_C_COMPOSITE\b/g,
      "（复合双源叠加）"
    )
    .replace(/\bNONE_OR_ALIGNED\b/g, "多源一致")
    .replace(/\bawaiting_hitl\b/g, "待人工签批")
    .replace(/（（/g, "（")
    .replace(/））/g, "）");

  // 1. Full-width parenthetical pattern labels: （图案：Edge-Ring）、（缺陷特征：Edge-Ring+Scratch）
  out = out.replace(
    /(（\s*(?:图案|缺陷特征)\s*[：:]\s*)([^）]+)(）)/g,
    (_, pre, inner, post) => `${pre}${localizeDefectSegment(inner)}${post}`
  );
  // 2. Half-width parenthetical pattern labels: (图案: Edge-Ring)
  out = out.replace(
    /(\(\s*(?:图案|缺陷特征)\s*[：:]\s*)([^)]+)(\))/g,
    (_, pre, inner, post) => `${pre}${localizeDefectSegment(inner)}${post}`
  );
  // 3. Conflict / follow-up composite & mode clauses: 复合缺陷（Edge-Ring / Scratch）、缺陷模式（Edge-Ring）
  out = out.replace(
    /((?:复合缺陷|缺陷模式)\s*（\s*)([^）]+)(）)/g,
    (_, pre, inner, post) => `${pre}${localizeDefectSegment(inner)}${post}`
  );
  out = out.replace(
    /((?:复合缺陷|缺陷模式)\s*\(\s*)([^)]+)(\))/g,
    (_, pre, inner, post) => `${pre}${localizeDefectSegment(inner)}${post}`
  );
  // 4. Inline conflict phrase: 叠加图案 Edge-Ring，...
  out = out.replace(
    /(叠加图案\s+)([A-Za-z][A-Za-z0-9+\-\s/]*?[A-Za-z])(?!\s*[（(][\u4e00-\u9fff])(?=[，。、；！？,\s]|$)/g,
    (_, pre, inner) => `${pre}${localizeDefectSegment(inner)}`
  );

  return out;
}
