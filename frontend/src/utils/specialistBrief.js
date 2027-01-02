/**
 * Formal executive 3-step brief builders for YMS and FDC specialist workbenches,
 * plus standardized Chinese labels for specialist Agent tool traces.
 */

import { formatDefectPatternLabel, formatSubsystemLabel } from "./labels.js";

const FDC_TOOL_ZH_MAP = {
  get_lot_trend: "批次健康趋势查询",
  search_manual: "机台维修手册检索",
  search_past_cases: "历史相似案例检索",
  inspect_sensor_window: "传感器时序窗口细查",
  check_multimodal_pca: "多模态 PCA 统计核验",
  analyze_causal_topology: "物理因果拓扑分析",
  get_sensor_stats: "传感器统计指标查询",
  query_pm_history: "设备保养记录查询",
};

const YMS_TOOL_ZH_MAP = {
  classify_wafer_map: "晶圆空间缺陷视觉分类",
  vlm_visual_verify: "VLM 视觉二次复核",
  run_fisher_commonality: "MES 批次共性归因检验",
  query_wat_pm_sql: "DuckDB 电性与保养记录查询",
  query_fdc_probe: "跨服务 FDC 物理探针核验",
  search_yms_kb: "良率知识库与历史案例检索",
  query_chamber_history: "腔室近期良率与保养查询",
  run_sql_query: "DuckDB 结构化数据查询",
};

export function formatToolActionName(rawName, domain = "fdc") {
  const key = String(rawName || "").trim();
  if (!key) return "工具调用";
  const lower = key.toLowerCase();
  const map = domain === "yms" ? YMS_TOOL_ZH_MAP : FDC_TOOL_ZH_MAP;
  if (map[lower]) return map[lower];
  if (FDC_TOOL_ZH_MAP[lower]) return FDC_TOOL_ZH_MAP[lower];
  if (YMS_TOOL_ZH_MAP[lower]) return YMS_TOOL_ZH_MAP[lower];
  if (lower.includes("sql") || lower.includes("duckdb")) return "结构化数据查询";
  if (lower.includes("manual") || lower.includes("sop") || lower.includes("kb")) return "规程与知识库检索";
  if (lower.includes("case") || lower.includes("history")) return "历史案例与趋势查询";
  if (lower.includes("fdc") || lower.includes("sensor") || lower.includes("wave")) return "设备传感器核验";
  if (lower.includes("vlm") || lower.includes("vision") || lower.includes("onnx")) return "视觉缺陷核验";
  return key;
}

export function sanitizeEngineeringTerms(raw) {
  return String(raw || "")
    .replace(/\bbottom_rf\b/gi, "底部射频子系统")
    .replace(/\btcp_rf\b/gi, "顶部射频子系统")
    .replace(/\bvacuum_pressure\b/gi, "真空压力子系统")
    .replace(/\bgas_mfc\b/gi, "气体流量子系统")
    .replace(/\brf_power\b/gi, "射频功率子系统")
    .replace(/\besc_he\b/gi, "背冷氦气子系统")
    .replace(/\bp_fdr\s*=/gi, "显著性校正 q=")
    .replace(/\bwafer_visited\s*=\s*true\b/gi, "确认经该腔室加工")
    .replace(/\bmax_z\s*=/gi, "最大偏离 ")
    .replace(/\bpct\b/gi, " 个百分点");
}

function p(text, opts = {}) {
  return { text: String(text || ""), strong: Boolean(opts.strong), mono: Boolean(opts.mono) };
}

function stripParenEnglish(label) {
  return String(label || "")
    .replace(/\s*\([A-Za-z0-9_/\-\s]+\)\s*/g, "")
    .trim();
}

function formatChamberKey(entity) {
  if (!entity || typeof entity !== "object") return "";
  const tool = String(entity.tool_id || "").trim();
  const ch = String(entity.chamber_id || "").trim();
  if (tool && ch) return `${tool}:${ch}`;
  return tool || String(entity.step_id || "").trim();
}

/**
 * Build formal 3-step executive brief for YMS Workbench:
 *   ① 异常表征 -> ② 归因依据 -> ③ 处置建议
 */
export function buildYmsExecutiveBrief({ report, waferMap = null, commonality = [], reviewStatus = "" } = {}) {
  if (!report || typeof report !== "object") return null;

  const isNormal =
    reviewStatus === "fast_pass" ||
    String(report.defect_pattern || "").toLowerCase() === "none" ||
    String(report.severity || "").toLowerCase() === "normal";

  const defectLabel = stripParenEnglish(formatDefectPatternLabel(report.defect_pattern)) || "空间缺陷";
  const yieldVal =
    waferMap?.yield_pct != null
      ? Number(waferMap.yield_pct)
      : report.yield_pct != null
      ? Number(report.yield_pct)
      : null;
  const yieldText = yieldVal != null && !Number.isNaN(yieldVal) ? `${yieldVal.toFixed(1)}%` : "";

  const hypotheses = Array.isArray(report.root_cause_hypotheses) ? report.root_cause_hypotheses : [];
  const topHyp = hypotheses[0] || null;
  const secHyp = hypotheses[1] || null;
  const topChamber = formatChamberKey(topHyp);
  const secChamber = formatChamberKey(secHyp);

  const topStat = Array.isArray(commonality) && commonality.length > 0 ? commonality[0] : null;
  const deltaVal = topStat?.yield_delta != null ? Number(topStat.yield_delta) : null;
  const deltaText = deltaVal != null && !Number.isNaN(deltaVal) ? `${Math.abs(deltaVal).toFixed(1)}%` : "";

  const d3List = Array.isArray(report.eight_d_draft?.d3_containment)
    ? report.eight_d_draft.d3_containment
    : Array.isArray(report.d3_containment)
    ? report.d3_containment
    : [];
  const d5List = Array.isArray(report.eight_d_draft?.d5_corrective_actions)
    ? report.eight_d_draft.d5_corrective_actions
    : Array.isArray(report.d5_corrective)
    ? report.d5_corrective
    : [];
  const d3First = d3List.length > 0 ? sanitizeEngineeringTerms(d3List[0]) : "";
  const d5First = d5List.length > 0 ? sanitizeEngineeringTerms(d5List[0]) : "";

  if (isNormal) {
    return {
      tone: "emerald",
      steps: [
        {
          key: "symptom",
          tag: "① 异常表征",
          tagTone: "emerald",
          parts: [
            p("晶圆空间分布未检出聚集性缺陷"),
            ...(yieldText ? [p("，实测良率 "), p(yieldText, { strong: true, mono: true }), p(" 处于正常基线区间")] : []),
            p("。"),
          ],
        },
        {
          key: "evidence",
          tag: "② 归因依据",
          tagTone: "sky",
          parts: [p("视觉初筛判定为正常晶圆，触发 0-Token 确定性快路径，无需跨机台下钻检索。")],
        },
        {
          key: "action",
          tag: "③ 处置建议",
          tagTone: "indigo",
          parts: [p("按正常量产流程放行归档，无需执行停腔或批次扣留。")],
        },
      ],
    };
  }

  return {
    tone: "indigo",
    steps: [
      {
        key: "symptom",
        tag: "① 异常表征",
        tagTone: "amber",
        parts: [
          p("晶圆检出「"),
          p(report.is_composite ? `${defectLabel}（复合缺陷）` : defectLabel, { strong: true }),
          p("」空间失效"),
          ...(yieldText ? [p("，实测良率降至 "), p(yieldText, { strong: true, mono: true })] : []),
          p("。"),
        ],
      },
      {
        key: "evidence",
        tag: "② 归因依据",
        tagTone: "sky",
        parts: topChamber
          ? [
              p("批次共性检验与跨系统记录指向首要嫌疑腔室 "),
              p(topChamber, { strong: true, mono: true }),
              ...(secChamber ? [p("（叠加次生来源 "), p(secChamber, { strong: true, mono: true }), p("）")] : []),
              ...(deltaText ? [p("，经该腔室批次良率较邻腔偏低 "), p(deltaText, { strong: true, mono: true })] : []),
              p("；完整统计、电性与保养佐证已收敛至下方技术明细。"),
            ]
          : [p("视觉复核与批次统计已完成跨工序交叉比对，详细佐证见下方技术明细。")],
      },
      {
        key: "action",
        tag: "③ 处置建议",
        tagTone: "indigo",
        parts: d3First
          ? [
              p(d3First),
              ...(d5First ? [p("；后续推进："), p(d5First)] : []),
              p("。"),
            ]
          : [
              p("建议立即核对下方 D3 临时围堵与 D5 永久纠正清单，并送入总控仲裁评估在制影响与排程方案。"),
            ],
      },
    ],
  };
}

/**
 * Build formal 3-step executive brief for FDC Workbench:
 *   ① 异常监测 -> ② 根因定位 -> ③ 检修建议
 */
export function buildFdcExecutiveBrief({ detail = null, analysisResult = null } = {}) {
  if (!analysisResult && !detail) return null;

  const det = analysisResult?.detection || detail?.detection || {};
  const diag = analysisResult?.report || analysisResult?.diagnosis || null;
  const maxZ = det?.max_abs_z != null && !Number.isNaN(Number(det.max_abs_z)) ? Number(det.max_abs_z) : null;
  const healthIdx =
    det?.health_index != null && !Number.isNaN(Number(det.health_index)) ? Number(det.health_index) : null;

  const topContributors = Array.isArray(analysisResult?.top_contributors)
    ? analysisResult.top_contributors
    : Array.isArray(detail?.top_contributors)
    ? detail.top_contributors
    : [];
  const leadSensor = topContributors[0]?.sensor || topContributors[0]?.var || topContributors[0]?.name || "";

  const upstreamRaw = Array.isArray(detail?.causal_topology?.upstream_roots)
    ? detail.causal_topology.upstream_roots
    : Array.isArray(analysisResult?.top_subsystems)
    ? analysisResult.top_subsystems.slice(0, 1).map((s) => (typeof s === "string" ? s : s.subsystem || s.name))
    : [];
  const downstreamRaw = Array.isArray(detail?.causal_topology?.downstream_effects)
    ? detail.causal_topology.downstream_effects
    : [];

  const upstreamLabel = upstreamRaw
    .map((r) => stripParenEnglish(formatSubsystemLabel(r, "")))
    .filter(Boolean)
    .join("、");
  const downstreamLabel = downstreamRaw
    .map((r) => stripParenEnglish(formatSubsystemLabel(r, "")))
    .filter(Boolean)
    .join("、");

  const hasStructured = Boolean(
    diag &&
      ((Array.isArray(diag.possible_causes) && diag.possible_causes.length > 0) ||
        (Array.isArray(diag.recommended_checks) && diag.recommended_checks.length > 0))
  );
  const isNoHardAlarm = det?.is_anomaly === false || diag?.status === "insufficient_evidence";
  const isSubthreshold = Boolean(isNoHardAlarm && !hasStructured && maxZ != null && maxZ >= 3.5);
  const isCalm = Boolean(isNoHardAlarm && !hasStructured && !isSubthreshold);

  if (isSubthreshold) {
    return {
      tone: "amber",
      steps: [
        {
          key: "monitor",
          tag: "① 异常监测",
          tagTone: "amber",
          parts: [
            p("设备传感器最大偏离 "),
            p(`${maxZ.toFixed(2)}σ`, { strong: true, mono: true }),
            ...(healthIdx != null ? [p("，健康指数降至 "), p(healthIdx.toFixed(1), { strong: true, mono: true })] : []),
            p("，处于 "),
            p("3.5σ ~ 5.5σ", { strong: true, mono: true }),
            p(" 亚阈值早期偏移区间。"),
          ],
        },
        {
          key: "root",
          tag: "② 根因定位",
          tagTone: "sky",
          parts: [
            p("单机常规防误报门槛（"),
            p("5.5σ", { strong: true, mono: true }),
            p("）下不独立触发硬告警"),
            ...(upstreamLabel ? [p("；偏移信号主要集中于 "), p(upstreamLabel, { strong: true })] : []),
            p("。"),
          ],
        },
        {
          key: "action",
          tag: "③ 检修建议",
          tagTone: "indigo",
          parts: [p("无需修改全厂常规门槛；请结合 YMS 晶圆缺陷分布，在总控仲裁台查看 3.5σ 无状态降阈联合裁决。")],
        },
      ],
    };
  }

  if (isCalm) {
    return {
      tone: "emerald",
      steps: [
        {
          key: "monitor",
          tag: "① 异常监测",
          tagTone: "emerald",
          parts: [
            p("多模态传感器曲线全程处于 ±2σ 基线附近"),
            ...(maxZ != null ? [p("（最大偏离仅 "), p(`${maxZ.toFixed(2)}σ`, { strong: true, mono: true }), p("）")] : []),
            p("，未触达异常判定门槛。"),
          ],
        },
        {
          key: "root",
          tag: "② 根因定位",
          tagTone: "sky",
          parts: [p("设备物理状态平稳，确定性检测阶段直接判定无单机设备故障。")],
        },
        {
          key: "action",
          tag: "③ 检修建议",
          tagTone: "indigo",
          parts: [p("保持设备正常生产，避免误停健康腔室；若批次存在良率波动，请返回总控排查其他工序。")],
        },
      ],
    };
  }

  const topCause =
    Array.isArray(diag?.possible_causes) && diag.possible_causes.length > 0
      ? sanitizeEngineeringTerms(
          typeof diag.possible_causes[0] === "string" ? diag.possible_causes[0] : diag.possible_causes[0]?.text
        )
      : "";
  const topCheck =
    Array.isArray(diag?.recommended_checks) && diag.recommended_checks.length > 0
      ? sanitizeEngineeringTerms(
          typeof diag.recommended_checks[0] === "string"
            ? diag.recommended_checks[0]
            : diag.recommended_checks[0]?.text
        )
      : "";

  return {
    tone: "indigo",
    steps: [
      {
        key: "monitor",
        tag: "① 异常监测",
        tagTone: "amber",
        parts: [
          ...(leadSensor ? [p(leadSensor, { strong: true, mono: true }), p(" 等通道")] : [p("关键工艺通道")]),
          p("出现显著偏离"),
          ...(maxZ != null ? [p("（最大 "), p(`${maxZ.toFixed(2)}σ`, { strong: true, mono: true }), p("，突破 5.5σ 告警线）")] : []),
          ...(healthIdx != null ? [p("，综合健康指数降至 "), p(healthIdx.toFixed(1), { strong: true, mono: true })] : []),
          p("。"),
        ],
      },
      {
        key: "root",
        tag: "② 根因定位",
        tagTone: "sky",
        parts: [
          ...(upstreamLabel
            ? [
                p("上游主导根因指向 "),
                p(upstreamLabel, { strong: true }),
                ...(downstreamLabel ? [p("（"), p(downstreamLabel, { strong: true }), p(" 为闭环伴随传导，非首要拆检目标）")] : []),
              ]
            : [p("多模态波形与手册检索已定位核心异常部件")]),
          ...(topCause ? [p("；首要判断："), p(topCause, { strong: true })] : []),
          p("。"),
        ],
      },
      {
        key: "action",
        tag: "③ 检修建议",
        tagTone: "indigo",
        parts: topCheck
          ? [p("优先执行："), p(topCheck, { strong: true }), p("；完整分步检修清单见下方维护步骤。")]
          : [p("请按下方维护步骤完成现场核验与零点校准，确认后提交 EE 复核并沉淀案例。")],
      },
    ],
  };
}
