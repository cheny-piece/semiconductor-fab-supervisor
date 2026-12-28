import React, { useEffect, useRef } from "react";
import { buildFdcDeepLink, buildYmsDeepLink } from "../utils/apiBase.js";
import {
  Activity,
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Cpu,
  ExternalLink,
  Eye,
  FileCheck2,
  GitCompare,
  Layers,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Waves,
  Zap,
} from "lucide-react";

const SUBSYSTEM_LABELS = {
  rf_power: "射频功率 (RF Power)",
  bottom_rf: "底部射频 (Bottom RF)",
  top_rf: "顶部射频 (Top RF)",
  rf_match: "射频匹配网络 (RF Match)",
  vacuum_pressure: "真空压力 (Vacuum/Pressure)",
  pressure: "腔室压力 (Pressure)",
  gas_flow: "气体流量 (Gas MFC)",
  gas_mfc: "气体流量 (Gas MFC)",
  temperature: "静电卡盘控温 (ESC Temp)",
  esc_temp: "静电卡盘控温 (ESC Temp)",
  esc_cooling: "静电卡盘背冷氦气 (ESC Cooling)",
  endpoint: "终点检测光学 (OES Endpoint)",
  non_etch_process: "非刻蚀工序 (Non-Etch)",
  none: "全通道平稳",
};

const ROUTE_LABELS = {
  onnx_fast_pass: {
    text: "0-Token 快路径",
    cls: "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-300 dark:border-emerald-500/40",
  },
  onnx_only: {
    text: "ONNX 本地直出",
    cls: "bg-sky-100 text-sky-800 border-sky-300 dark:bg-sky-500/20 dark:text-sky-300 dark:border-sky-500/40",
  },
  onnx_plus_vlm: {
    text: "ONNX+VLM 视觉复核",
    cls: "bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-300 dark:border-purple-500/40",
  },
  vlm_reviewed: {
    text: "ONNX+VLM 视觉复核",
    cls: "bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-300 dark:border-purple-500/40",
  },
};

const DEFECT_PATTERN_LABELS = {
  none: "正常无缺陷",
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

const OCAP_ACTION_LABELS = {
  chamber_quarantine: "停腔隔离检修",
  subthreshold_probe: "降阈复核探测",
  preventive_maintenance: "预防性清腔保养",
  lot_hold_containment: "爆炸半径扣批围堵",
  qual_release: "复机首件 Qual 验收",
  dispatch_governance: "排程红线与审批门禁",
  cross_process_arbitration: "跨工序联合仲裁",
  containment_and_qual: "停腔围堵与首件 Qual",
  containment: "紧急围堵扣留",
  quarantine: "故障停腔隔离",
  inspection: "抽检与工艺复核",
  reschedule: "CP-SAT 跨腔重排",
  maintenance: "预防性保养检修",
  escalation: "升级专家会诊",
  fast_pass: "常规放行归档",
};

const REJECT_CATEGORY_LABELS = {
  wrong_arbitration: "仲裁根因偏差",
  missed_secondary_root: "漏判次生根因",
  unrealistic_schedule: "排程方案失真",
  hallucinated_citation: "证据引用不实",
};

const DEMO_QUICK_CARDS = [
  {
    scenarioId: "SCEN-10",
    category: "conflict_a_confounder",
    tag: "冲突 A · 路由混杂证伪",
    tagCls: "text-amber-700 dark:text-amber-300",
    desc: "FDC 物理证实好腔室平稳，施加 0.35 证伪惩罚免误停，二轮揪出真凶",
  },
  {
    scenarioId: "SCEN-15",
    category: "conflict_b_subthreshold",
    tag: "冲突 B · 无状态降阈捕获",
    tagCls: "text-orange-700 dark:text-orange-300",
    desc: "5.5σ 漏检早期漂移，自动下发 3.5σ 无状态复核并联动 CP-SAT 重排",
  },
  {
    scenarioId: "SCEN-19",
    category: "conflict_c_composite",
    tag: "冲突 C · 跨工序双源复合",
    tagCls: "text-purple-700 dark:text-purple-300",
    desc: "拆解 Edge-Ring + Scratch 复合叠加图案，实现跨工段双根因联合围堵",
  },
  {
    scenarioId: "SCEN-01",
    category: "normal_fast_pass",
    tag: "快路径 · 0-Token 放行",
    tagCls: "text-emerald-700 dark:text-emerald-300",
    desc: "高良率正常批次由 ONNX 本地短路归档，零大模型 Token 消耗",
  },
];

function formatDefectPattern(pattern) {
  const key = String(pattern || "none").trim();
  return DEFECT_PATTERN_LABELS[key] || DEFECT_PATTERN_LABELS[key.toLowerCase()] || key;
}

function formatOcapAction(actionType) {
  const key = String(actionType || "").trim().toLowerCase();
  return OCAP_ACTION_LABELS[key] || actionType || "标准规程";
}

function formatManualSnippet(snippet) {
  let cleaned = String(snippet || "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
  if (!cleaned) return "";
  // Trim abrupt mid-sentence dangling fragments (e.g. "待检查项：核") to clean ellipsis
  if (!/[。！？.!?)）】]$/.test(cleaned)) {
    cleaned = cleaned.replace(/[，,、：:\s]+[^，,、：:。！？.!?\s]{1,3}$/, "") + "…";
  }
  return cleaned;
}

const CONFLICT_META = {
  CONFLICT_A_CONFOUNDER: {
    title: "冲突 A：路由统计混杂假阳性 (Confounding Routing False Positive)",
    badge: "混杂假阳性",
    desc: "YMS 共性统计指向高显著度刻蚀腔室，但 FDC 物理探针证实该腔室传感器平稳无异常。",
  },
  CONFLICT_B_SUBTHRESHOLD: {
    title: "冲突 B：默认高阈值漏检亚阈值早期漂移 (Sub-threshold Physical Drift)",
    badge: "亚阈值漏检",
    desc: "YMS 检出典型刻蚀空间缺陷图案，FDC 默认高门槛 (5.5σ) 未报警但存在中度偏移/单调爬坡。",
  },
  CONFLICT_C_COMPOSITE: {
    title: "冲突 C：跨工序复合双源缺陷叠加 (Composite Multi-Source Defects)",
    badge: "复合双源叠加",
    desc: "晶圆呈现双机理空间复合图案，单靠刻蚀物理异常无法解释机械划伤或跨工段次生分量。",
  },
};

function formatPValue(val) {
  if (val == null || Number.isNaN(Number(val))) return "--";
  const num = Number(val);
  if (num < 0.0001) return num.toExponential(1);
  return num.toFixed(4);
}

function getEvidenceChipClass(evId) {
  const s = String(evId || "");
  if (s.startsWith("YMS:")) {
    return "bg-indigo-100 text-indigo-800 border-indigo-300 dark:bg-indigo-500/20 dark:text-indigo-200 dark:border-indigo-500/40";
  }
  if (s.startsWith("FDC:")) {
    return "bg-sky-100 text-sky-800 border-sky-300 dark:bg-sky-500/20 dark:text-sky-200 dark:border-sky-500/40";
  }
  if (s.startsWith("OCAP:")) {
    return "bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40";
  }
  if (s.startsWith("MCP:")) {
    return "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40";
  }
  return "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700";
}

function formatEntityLabel(item) {
  if (!item) return "--";
  if (typeof item === "string") return item;
  if (item.entity) return item.entity;
  if (item.target) return item.target;
  const parts = [];
  if (item.step_id) parts.push(item.step_id);
  const tc = [item.tool_id, item.chamber_id].filter(Boolean).join(":");
  if (tc) parts.push(tc);
  return parts.join(" / ") || JSON.stringify(item);
}

function WaferSnapshotCanvas({ snapshot, isDark }) {
  const canvasRef = useRef(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !snapshot) return;
    const rawData = snapshot.data || snapshot.grid || snapshot.matrix;
    if (!Array.isArray(rawData) || rawData.length === 0) return;

    const rows = Number(snapshot.rows) || rawData.length;
    const cols =
      Number(snapshot.cols) ||
      (typeof rawData[0] === "string"
        ? rawData[0].length
        : Array.isArray(rawData[0])
        ? rawData[0].length
        : 32);

    const size = 92;
    const dpr = Math.max(1, Math.min(window.devicePixelRatio || 1, 3));
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);
    canvas.style.width = `${size}px`;
    canvas.style.height = `${size}px`;

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    ctx.fillStyle = isDark ? "#020617" : "#f8fafc";
    ctx.fillRect(0, 0, size, size);

    // Subtle circular wafer outline
    ctx.strokeStyle = isDark ? "#1e293b" : "#e2e8f0";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(size / 2, size / 2, size / 2 - 2, 0, Math.PI * 2);
    ctx.stroke();

    const pad = 4;
    const drawSize = size - pad * 2;
    const cellW = drawSize / Math.max(1, cols);
    const cellH = drawSize / Math.max(1, rows);
    const gap = cellW > 2.4 ? 0.45 : 0.2;

    for (let r = 0; r < Math.min(rows, rawData.length); r++) {
      const rowItem = rawData[r];
      if (!rowItem) continue;
      for (let c = 0; c < cols; c++) {
        const rawCell = typeof rowItem === "string" ? rowItem[c] : rowItem[c];
        const v = Number(rawCell);
        if (!v || Number.isNaN(v)) continue;
        ctx.fillStyle = v >= 2 ? "#ef4444" : "#10b981";
        ctx.fillRect(
          pad + c * cellW + gap * 0.5,
          pad + r * cellH + gap * 0.5,
          Math.max(0.9, cellW - gap),
          Math.max(0.9, cellH - gap)
        );
      }
    }
  }, [snapshot, isDark]);

  if (!snapshot || !(snapshot.data || snapshot.grid || snapshot.matrix)) return null;

  return (
    <div className="shrink-0 flex flex-col items-center p-1.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
      <canvas
        ref={canvasRef}
        aria-label="晶圆缺陷分布缩略图"
        className="rounded"
      />
      <div className="flex items-center gap-2 mt-1 text-[9px] text-slate-500 dark:text-slate-400">
        <span className="inline-flex items-center gap-0.5">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 inline-block" />
          正常
        </span>
        <span className="inline-flex items-center gap-0.5">
          <span className="w-1.5 h-1.5 rounded-full bg-red-500 inline-block" />
          失效
        </span>
      </div>
    </div>
  );
}

function FdcSparklineSvg({ sparkline, isAnomaly }) {
  const points = Array.isArray(sparkline?.points) ? sparkline.points : [];
  if (points.length === 0) return null;

  // Duplicate single point if length === 1 so polyline still renders cleanly
  const pts = points.length === 1 ? [points[0], points[0]] : points;
  const W = 310;
  const H = 64;
  const pad = { l: 6, r: 6, t: 6, b: 6 };

  const allY = [];
  pts.forEach((p) => {
    const val = Number(p.value ?? p.val ?? 0);
    const ref = Number(p.ref ?? p.mean ?? val);
    const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
    allY.push(val, ref + 2 * std, ref - 2 * std);
  });

  let minY = Math.min(...allY);
  let maxY = Math.max(...allY);
  if (maxY - minY < 1e-5) {
    minY -= 1;
    maxY += 1;
  }

  const sx = (i) => pad.l + (i / (pts.length - 1)) * (W - pad.l - pad.r);
  const sy = (v) => pad.t + ((maxY - v) / (maxY - minY)) * (H - pad.t - pad.b);

  const upperCoords = pts.map((p, i) => {
    const ref = Number(p.ref ?? p.mean ?? 0);
    const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
    return `${sx(i).toFixed(1)},${sy(ref + 2 * std).toFixed(1)}`;
  });
  const lowerCoords = [...pts]
    .reverse()
    .map((p, ri) => {
      const origIdx = pts.length - 1 - ri;
      const ref = Number(p.ref ?? p.mean ?? 0);
      const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
      return `${sx(origIdx).toFixed(1)},${sy(ref - 2 * std).toFixed(1)}`;
    });

  const bandD = `M ${upperCoords.join(" L ")} L ${lowerCoords.join(" L ")} Z`;
  const refD = pts
    .map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(Number(p.ref ?? p.mean ?? 0)).toFixed(1)}`)
    .join(" ");
  const valD = pts
    .map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(Number(p.value ?? p.val ?? 0)).toFixed(1)}`)
    .join(" ");

  const lineColor = isAnomaly ? "#ef4444" : "#0ea5e9";

  return (
    <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
      <div className="flex items-center justify-between gap-2 text-[10px] mb-1">
        <span className="font-mono font-bold text-slate-800 dark:text-slate-100 truncate">
          {sparkline.name || "传感器时序波形"}
        </span>
        <span className="text-slate-500 dark:text-slate-400 shrink-0">
          绿带: ±2σ基线 · {isAnomaly ? "红: 偏移实测" : "蓝: 平稳实测"}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-14 overflow-visible">
        <path d={bandD} fill="rgba(16, 185, 129, 0.18)" />
        <path d={refD} fill="none" stroke="#10b981" strokeWidth="1.1" strokeDasharray="3 2" />
        <path d={valD} fill="none" stroke={lineColor} strokeWidth="1.8" strokeLinecap="round" />
      </svg>
    </div>
  );
}

function YmsReportCard({ eventItem, isDark, incidentId }) {
  const art = eventItem.artifact || {};
  const round = eventItem.round || 1;
  const suspects = Array.isArray(art.suspects) ? art.suspects : [];
  const evidenceItems = Array.isArray(art.evidence_items) ? art.evidence_items : [];
  const isNormal = art.status === "normal" || art.defect_pattern === "none";
  const routeMeta = ROUTE_LABELS[art.vision_route] || {
    text: art.vision_route || "A2A 诊断",
    cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
  };
  const ymsDrillHref = buildYmsDeepLink({
    lotId: art.lot_id,
    waferId: art.wafer_id,
    incidentId,
    theme: isDark ? "dark" : "light",
  });

  return (
    <div className="rounded-xl border border-indigo-200/90 dark:border-indigo-500/35 bg-white dark:bg-slate-900 shadow-sm p-3 space-y-2.5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-indigo-600 text-white shrink-0">
            R{round} · YMS
          </span>
          <span className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
            {round > 1 ? "排除混杂机台二轮下钻" : "晶圆空间缺陷与统计共性初查"}
          </span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <span className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${routeMeta.cls}`}>
            {routeMeta.text}
          </span>
          {art.latency_ms != null && (
            <span className="text-[10px] font-mono text-slate-400">
              {Number(art.latency_ms).toFixed(1)}ms
            </span>
          )}
          <a
            href={ymsDrillHref}
            title={`带批次 ${art.lot_id || ""} / 晶圆 ${art.wafer_id || ""} 跳入 YMS 专家台深挖交互晶圆图、DuckDB SQL 与 8D 报告`}
            className="px-1.5 py-0.5 rounded border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-200 text-[10px] font-semibold inline-flex items-center gap-0.5 transition"
          >
            <span>YMS 深挖</span>
            <ExternalLink className="w-2.5 h-2.5" />
          </a>
        </div>
      </div>

      {/* Main Content + Wafer Canvas Thumbnail */}
      <div className="flex items-start gap-2.5">
        <WaferSnapshotCanvas snapshot={art.wafer_snapshot} isDark={isDark} />

        <div className="flex-1 min-w-0 space-y-2">
          {/* Defect Badges & Yield */}
          <div className="flex flex-wrap items-center gap-1.5">
            <span
              className={`px-2 py-0.5 rounded border text-[11px] font-bold ${
                isNormal
                  ? "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40"
                  : "bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
              }`}
            >
              图案: {formatDefectPattern(art.defect_pattern)}
            </span>
            {art.secondary_pattern && (
              <span className="px-2 py-0.5 rounded border text-[11px] font-bold bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40">
                + {formatDefectPattern(art.secondary_pattern)}
              </span>
            )}
            {art.is_composite && (
              <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-purple-600 text-white">
                复合双源
              </span>
            )}
            {art.yield_pct != null && (
              <span
                className={`px-2 py-0.5 rounded border font-mono text-[11px] font-semibold ${
                  Number(art.yield_pct) >= 92
                    ? "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:border-emerald-500/30"
                    : "bg-amber-50 text-amber-900 border-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:border-amber-500/30"
                }`}
              >
                良率 {Number(art.yield_pct).toFixed(1)}%
              </span>
            )}
          </div>

          <div className="text-[11px] font-mono text-slate-500 dark:text-slate-400 truncate">
            Lot: {art.lot_id || "-"} · Wafer: {art.wafer_id || "-"}
          </div>

          {art.summary && (
            <p className="text-xs text-slate-700 dark:text-slate-200 leading-relaxed break-words">
              {art.summary}
            </p>
          )}
        </div>
      </div>

      {/* Top Suspects Table */}
      {suspects.length > 0 && (
        <div className="space-y-1.5 pt-1 border-t border-slate-100 dark:border-slate-800">
          <div className="text-[11px] font-semibold text-slate-600 dark:text-slate-300">
            Top 嫌疑工序腔室 (Fisher/BH-FDR 共性检验)
          </div>
          {suspects.map((s, idx) => (
            <div
              key={`${s.tool_id}-${s.chamber_id}-${idx}`}
              className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/80 border border-slate-200/80 dark:border-slate-800 text-[11px] space-y-1"
            >
              <div className="flex flex-wrap items-center justify-between gap-1">
                <span className="font-mono font-bold text-indigo-800 dark:text-indigo-200">
                  #{s.rank || idx + 1} {s.step_id} / {s.tool_id}:{s.chamber_id}
                </span>
                <div className="flex items-center gap-1.5 font-mono text-[10px]">
                  <span className="px-1.5 py-0.5 rounded bg-rose-100/80 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200 font-semibold">
                    p={formatPValue(s.p_value_fdr)}
                  </span>
                  {s.yield_delta != null && (
                    <span className="text-slate-600 dark:text-slate-300">
                      ΔY={Number(s.yield_delta) > 0 ? "+" : ""}
                      {Number(s.yield_delta).toFixed(1)}%
                    </span>
                  )}
                </div>
              </div>
              {s.wat_pm_note && (
                <div className="text-[11px] text-slate-600 dark:text-slate-400 break-words">
                  WAT/PM 线索: {s.wat_pm_note}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Evidence Chips */}
      {evidenceItems.length > 0 && (
        <div className="flex flex-wrap gap-1 pt-0.5">
          {evidenceItems.map((ev) => (
            <span
              key={ev.evidence_id}
              title={ev.summary}
              className={`px-1.5 py-0.5 rounded border font-mono text-[10px] font-medium ${getEvidenceChipClass(
                ev.evidence_id
              )}`}
            >
              {ev.evidence_id}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function FdcReportCard({ eventItem, isDark, incidentId }) {
  const art = eventItem.artifact || {};
  const round = eventItem.round || 1;
  const targetLabel =
    eventItem.target || [art.tool_id, art.chamber_id].filter(Boolean).join(":") || "刻蚀腔室";
  const fdcDrillHref = buildFdcDeepLink({
    waferId: art.wafer_id,
    chamber: targetLabel,
    incidentId,
    theme: isDark ? "dark" : "light",
  });
  const isAnomaly = Boolean(art.is_anomaly) || art.status === "anomaly" || art.status === "subthreshold_drift";
  const isSubthreshold =
    art.status === "subthreshold_drift" ||
    (art.z_threshold_used != null && Number(art.z_threshold_used) < 5.0);
  const topSensors = Array.isArray(art.top_sensors) ? art.top_sensors : [];
  const sparklines = Array.isArray(art.sparklines) ? art.sparklines : [];
  const manualHits = Array.isArray(art.manual_hits) ? art.manual_hits : [];
  const evidenceItems = Array.isArray(art.evidence_items) ? art.evidence_items : [];

  const rawSub = String(art.primary_subsystem || art.causal_roots?.[0] || "").trim();
  const normalizedSub = rawSub.toLowerCase();
  const subLabel =
    SUBSYSTEM_LABELS[rawSub] ||
    SUBSYSTEM_LABELS[normalizedSub] ||
    (normalizedSub && normalizedSub !== "none" && normalizedSub !== "null" ? rawSub : "") ||
    (isAnomaly ? "射频/等离子体" : "全通道平稳");

  return (
    <div className="rounded-xl border border-sky-200/90 dark:border-sky-500/35 bg-white dark:bg-slate-900 shadow-sm p-3 space-y-2.5">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold bg-sky-600 text-white shrink-0">
            R{round} · FDC
          </span>
          <span className="font-mono text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
            {targetLabel}
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span
            className={`px-1.5 py-0.5 rounded border text-[10px] font-bold ${
              art.status === "subthreshold_drift"
                ? "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40"
                : isAnomaly
                ? "bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
                : "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40"
            }`}
          >
            {art.status === "subthreshold_drift"
              ? "检出亚阈值漂移"
              : isAnomaly
              ? "物理异常确认"
              : "物理平稳 (无告警)"}
          </span>
          {art.latency_ms != null && (
            <span className="text-[10px] font-mono text-slate-400">
              {Number(art.latency_ms).toFixed(1)}ms
            </span>
          )}
          <a
            href={fdcDrillHref}
            title={`带晶圆 ${art.wafer_id || ""} 跳入 FDC 专家台查看全量 72 维 2×2 波形与因果拓扑`}
            className="px-1.5 py-0.5 rounded border border-sky-300 dark:border-sky-500/40 bg-sky-50 hover:bg-sky-100 dark:bg-sky-500/15 dark:hover:bg-sky-500/25 text-sky-700 dark:text-sky-200 text-[10px] font-semibold inline-flex items-center gap-0.5 transition"
          >
            <span>FDC 波形</span>
            <ExternalLink className="w-2.5 h-2.5" />
          </a>
        </div>
      </div>

      {/* 4-Cell Physics Grid */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-1.5 text-[11px]">
        <div
          className={`p-2 rounded-lg border ${
            isSubthreshold
              ? "bg-amber-50/80 border-amber-300 dark:bg-amber-500/10 dark:border-amber-500/40"
              : "bg-slate-50 border-slate-200/80 dark:bg-slate-950/70 dark:border-slate-800"
          }`}
        >
          <div className="text-[10px] text-slate-500 dark:text-slate-400">门限 z_threshold</div>
          <div className="font-mono font-bold text-slate-900 dark:text-slate-100 mt-0.5">
            {art.z_threshold_used != null ? `${art.z_threshold_used}σ` : "5.5σ"}
            {isSubthreshold && (
              <span className="ml-1 text-[9px] text-amber-700 dark:text-amber-300">降阈</span>
            )}
          </div>
        </div>

        <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800">
          <div className="text-[10px] text-slate-500 dark:text-slate-400">峰值 max|Z|</div>
          <div
            className={`font-mono font-bold mt-0.5 ${
              isAnomaly ? "text-rose-600 dark:text-rose-400" : "text-emerald-600 dark:text-emerald-400"
            }`}
          >
            {art.max_abs_z != null ? `${Number(art.max_abs_z).toFixed(2)}σ` : "--"}
          </div>
        </div>

        <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800">
          <div className="text-[10px] text-slate-500 dark:text-slate-400">PCA T² / SPE</div>
          <div className="font-mono font-bold text-slate-900 dark:text-slate-100 mt-0.5 truncate">
            {art.pca?.t2 != null ? Number(art.pca.t2).toFixed(1) : "--"} /{" "}
            {art.pca?.spe != null ? Number(art.pca.spe).toFixed(1) : "--"}
          </div>
        </div>

        <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800">
          <div className="text-[10px] text-slate-500 dark:text-slate-400">根因子系统</div>
          <div className="font-semibold text-slate-900 dark:text-slate-100 mt-0.5 truncate" title={subLabel}>
            {subLabel}
          </div>
        </div>
      </div>

      {/* Top Sensors */}
      {topSensors.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {topSensors.slice(0, 3).map((sen, idx) => (
            <div
              key={`${sen.variable}-${idx}`}
              className="px-2 py-1 rounded-md bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-[10px] font-mono flex items-center gap-1.5"
            >
              <span className="font-bold text-slate-800 dark:text-slate-200">{sen.variable}</span>
              {sen.z_score != null && (
                <span className="text-rose-600 dark:text-rose-400 font-semibold">
                  {Number(sen.z_score).toFixed(2)}σ
                </span>
              )}
              {(sen.shape_label || sen.shape) && (
                <span className="px-1 py-0.2 rounded bg-slate-200/70 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                  {sen.shape_label || sen.shape}
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      {/* SVG Micro-Waveform Sparklines */}
      {sparklines.length > 0 && (
        <div className="space-y-1.5">
          {sparklines.slice(0, 2).map((sp, idx) => (
            <FdcSparklineSvg
              key={`${sp.name || "sp"}-${idx}`}
              sparkline={sp}
              isAnomaly={isAnomaly}
            />
          ))}
        </div>
      )}

      {/* Summary & Manual Hits */}
      {art.summary && (
        <p className="text-xs text-slate-700 dark:text-slate-200 leading-relaxed break-words">
          {art.summary}
        </p>
      )}

      {manualHits.length > 0 && (
        <div className="space-y-1">
          {manualHits.map((mh, idx) => (
            <div
              key={`${mh.evidence_id || idx}`}
              className="p-2 rounded bg-sky-50/70 dark:bg-sky-950/30 border border-sky-200/80 dark:border-sky-500/30 text-[11px]"
            >
              <span className="font-mono font-bold text-sky-800 dark:text-sky-300 mr-1.5">
                [{mh.evidence_id}] {mh.title}:
              </span>
              <span className="text-slate-700 dark:text-slate-300">{formatManualSnippet(mh.snippet)}</span>
            </div>
          ))}
        </div>
      )}

      {/* Evidence Chips */}
      {evidenceItems.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {evidenceItems.map((ev) => (
            <span
              key={ev.evidence_id}
              title={ev.summary}
              className={`px-1.5 py-0.5 rounded border font-mono text-[10px] font-medium ${getEvidenceChipClass(
                ev.evidence_id
              )}`}
            >
              {ev.evidence_id}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function ConflictDetectedBanner({ eventItem }) {
  const cType = eventItem.conflict_type || "CONFLICT_DETECTED";
  const meta = CONFLICT_META[cType] || {
    title: `跨 Agent 证据冲突触发 (${cType})`,
    badge: "证据冲突",
    desc: "Supervisor 确定性规则引擎捕获到跨工序统计与物理传感器证据矛盾。",
  };
  const actions = Array.isArray(eventItem.followup_actions) ? eventItem.followup_actions : [];

  return (
    <div className="rounded-xl border-2 border-amber-400 dark:border-amber-500/70 bg-amber-50/95 dark:bg-amber-950/40 p-3 shadow-sm space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 text-xs font-extrabold text-amber-950 dark:text-amber-100">
          <Zap className="w-4 h-4 text-amber-600 dark:text-amber-400 fill-amber-400 shrink-0" />
          <span>{meta.title}</span>
        </div>
        <span className="px-2 py-0.5 rounded-full text-[10px] font-mono font-bold bg-amber-200/90 text-amber-950 dark:bg-amber-500/30 dark:text-amber-100">
          {meta.badge}
        </span>
      </div>

      <p className="text-xs text-amber-900 dark:text-amber-200 leading-relaxed break-words">
        {eventItem.summary || meta.desc}
      </p>

      {actions.length > 0 && (
        <div className="p-2 rounded-lg bg-white/80 dark:bg-slate-950/60 border border-amber-300/80 dark:border-amber-500/30 space-y-1">
          <div className="text-[10px] font-bold uppercase tracking-wider text-amber-800 dark:text-amber-300">
            Supervisor 下达二轮有界定向反查动作 (Round 2 Counter-Query)
          </div>
          <ul className="space-y-1 text-[11px] text-slate-800 dark:text-slate-200">
            {actions.map((act, idx) => (
              <li key={idx} className="flex items-start gap-1.5">
                <span className="font-mono font-bold text-amber-600 dark:text-amber-400 shrink-0">
                  →
                </span>
                <span className="break-words">{act}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function ArbitrationDecisionCard({ decision }) {
  if (!decision) return null;

  const status = decision.status || "resolved";
  const cJoint = Number(decision.joint_confidence ?? 0);
  const pct = Math.max(0, Math.min(100, Math.round(cJoint * 100)));

  const statusConfig =
    status === "fast_pass_normal"
      ? {
          label: "0-Token 正常放行 (Fast-Pass Normal)",
          borderCls: "border-emerald-400 dark:border-emerald-500/60",
          headerBg: "bg-emerald-50 dark:bg-emerald-500/15",
          badgeCls: "bg-emerald-600 text-white",
          barCls: "bg-emerald-500",
        }
      : status === "escalated_human_council"
      ? {
          label: "低置信度诚实弃权 · 升级跨部门人工会诊",
          borderCls: "border-amber-400 dark:border-amber-500/60",
          headerBg: "bg-amber-50 dark:bg-amber-500/15",
          badgeCls: "bg-amber-600 text-white",
          barCls: "bg-amber-500",
        }
      : {
          label: "锁定真凶腔室 (物理加权仲裁通过)",
          borderCls: "border-indigo-400 dark:border-indigo-500/60",
          headerBg: "bg-indigo-50/90 dark:bg-indigo-500/15",
          badgeCls: "bg-indigo-600 text-white",
          barCls: "bg-indigo-600 dark:bg-indigo-400",
        };

  const secondaryRoots = Array.isArray(decision.secondary_roots) ? decision.secondary_roots : [];
  const falsified = Array.isArray(decision.falsified_suspects) ? decision.falsified_suspects : [];
  const breakdown = Array.isArray(decision.score_breakdown) ? decision.score_breakdown : [];
  const ocapSops = Array.isArray(decision.ocap_sops) ? decision.ocap_sops : [];
  const pitfallWarnings = Array.isArray(decision.pitfall_warnings) ? decision.pitfall_warnings : [];
  const citedIds = Array.isArray(decision.cited_evidence_ids) ? decision.cited_evidence_ids : [];

  return (
    <div
      className={`rounded-xl border-2 ${statusConfig.borderCls} bg-white dark:bg-slate-900 shadow-md overflow-hidden`}
    >
      {/* Card Header */}
      <div className={`px-3 py-2.5 border-b border-slate-200/80 dark:border-slate-800 ${statusConfig.headerBg} flex flex-wrap items-center justify-between gap-2`}>
        <div className="flex items-center gap-1.5">
          <Scale className="w-4 h-4 text-indigo-700 dark:text-indigo-300 shrink-0" />
          <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100">
            物理加权仲裁裁决卡
          </span>
        </div>
        <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${statusConfig.badgeCls}`}>
          {statusConfig.label}
        </span>
      </div>

      <div className="p-3 space-y-3">
        {/* Joint Confidence C_joint Progress Bar */}
        <div className="space-y-1">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-slate-700 dark:text-slate-200">
              联合后验置信度{" "}
              <span className="font-mono font-bold">
                C<sub>joint</sub>
              </span>
            </span>
            <span className="font-mono font-bold text-slate-900 dark:text-slate-100">
              {cJoint.toFixed(3)} ({pct}%)
              <span className="text-[10px] font-normal text-slate-500 ml-1">
                [门禁线 0.65]
              </span>
            </span>
          </div>
          <div className="relative h-2.5 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
            <div
              className={`h-full rounded-full transition-all duration-500 ${statusConfig.barCls}`}
              style={{ width: `${pct}%` }}
            />
            {/* 0.65 threshold marker */}
            <div
              title="自动停腔仲裁门禁阈值 0.65"
              className="absolute top-0 bottom-0 w-0.5 bg-slate-900/60 dark:bg-white/70"
              style={{ left: "65%" }}
            />
          </div>
        </div>

        {/* Primary & Secondary Roots */}
        {decision.primary_root && (
          <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-1">
              <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                首要锁定真凶实体 (Primary Root)
              </span>
              <span className="px-2 py-0.5 rounded font-mono text-xs font-extrabold bg-rose-100 text-rose-800 border border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40">
                {formatEntityLabel(decision.primary_root)}
              </span>
            </div>

            {secondaryRoots.length > 0 && (
              <div className="flex flex-wrap items-center justify-between gap-1 pt-1.5 border-t border-slate-200/70 dark:border-slate-800">
                <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                  复合次生根因 (Secondary Roots)
                </span>
                <div className="flex flex-wrap gap-1">
                  {secondaryRoots.map((sr, i) => (
                    <span
                      key={i}
                      className="px-2 py-0.5 rounded font-mono text-[11px] font-bold bg-purple-100 text-purple-800 border border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40"
                    >
                      {formatEntityLabel(sr)}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Falsified Good Chambers Protected from False Shutdown */}
        {falsified.length > 0 && (
          <div className="p-2.5 rounded-lg bg-emerald-50/90 dark:bg-emerald-950/35 border border-emerald-300 dark:border-emerald-500/40 space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-bold text-emerald-900 dark:text-emerald-200">
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400 shrink-0" />
              <span>物理证伪免于误停的好腔室保护 (Falsified Confounders)</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {falsified.map((fs, idx) => {
                const label = formatEntityLabel(fs);
                const reason = typeof fs === "object" && fs !== null ? fs.reason || fs.note : "";
                return (
                  <span
                    key={`${label}-${idx}`}
                    title={reason || "经 FDC 物理探针证伪排除统计混杂，免于误停"}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white dark:bg-slate-900 border border-emerald-400 dark:border-emerald-500/50 text-emerald-800 dark:text-emerald-300 font-mono text-[11px] font-bold shadow-sm"
                  >
                    <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
                    <span>{label} (免停保护)</span>
                  </span>
                );
              })}
            </div>
          </div>
        )}

        {/* Candidate Chamber Score Breakdown */}
        {breakdown.length > 0 && (
          <div className="space-y-1.5">
            <div className="text-[11px] font-bold text-slate-700 dark:text-slate-300">
              候选腔室物理加权得分拆解
            </div>
            <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-slate-800">
              <table className="w-full text-[10px] font-mono text-left">
                <thead className="bg-slate-100 dark:bg-slate-950 text-slate-600 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
                  <tr>
                    <th className="py-1.5 px-2">候选实体</th>
                    <th className="py-1.5 px-1.5 text-right">统计 S_yms</th>
                    <th className="py-1.5 px-1.5 text-right">物理 S_fdc</th>
                    <th className="py-1.5 px-1.5 text-right">WAT/PM</th>
                    <th className="py-1.5 px-1.5 text-right">证伪惩罚</th>
                    <th className="py-1.5 px-2 text-right">C_joint</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/70 dark:divide-slate-800/70">
                  {breakdown.map((row, idx) => {
                    const sStat = row.s_stat ?? row.s_yms_stat ?? row.yms_stat_score ?? row.stat_score ?? row.yms_score;
                    const sPhys = row.s_phys ?? row.s_fdc_phys ?? row.fdc_phys_score ?? row.phys_score ?? row.fdc_score;
                    const sWat = row.s_wat ?? row.s_wat_pm ?? row.wat_pm_score ?? row.wat_score;
                    const pen = row.p_contradict ?? row.contradiction_penalty ?? row.penalty ?? 0;
                    const total = row.joint_confidence ?? row.c_joint ?? row.final_score ?? row.score ?? 0;
                    return (
                      <tr key={idx} className="bg-white dark:bg-slate-900">
                        <td className="py-1.5 px-2 font-bold text-slate-800 dark:text-slate-200">
                          {formatEntityLabel(row)}
                        </td>
                        <td className="py-1.5 px-1.5 text-right text-slate-600 dark:text-slate-300">
                          {sStat != null ? Number(sStat).toFixed(2) : "--"}
                        </td>
                        <td className="py-1.5 px-1.5 text-right text-sky-700 dark:text-sky-300">
                          {sPhys != null ? Number(sPhys).toFixed(2) : "--"}
                        </td>
                        <td className="py-1.5 px-1.5 text-right text-slate-600 dark:text-slate-300">
                          {sWat != null ? Number(sWat).toFixed(2) : "--"}
                        </td>
                        <td className="py-1.5 px-1.5 text-right text-rose-600 dark:text-rose-400">
                          {Number(pen) > 0 ? `-${Number(pen).toFixed(2)}` : "0.00"}
                        </td>
                        <td className="py-1.5 px-2 text-right font-extrabold text-indigo-700 dark:text-indigo-300">
                          {Number(total).toFixed(3)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {/* Executive Summary */}
        {decision.executive_summary && (
          <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950/80 border border-slate-200 dark:border-slate-800 text-xs text-slate-800 dark:text-slate-200 leading-relaxed break-words">
            {decision.executive_summary}
          </div>
        )}

        {/* Historical HITL Pitfall Warnings (Bad-Case Flywheel Injection) */}
        {pitfallWarnings.length > 0 && (
          <div className="p-2.5 rounded-lg bg-amber-50/90 dark:bg-amber-950/35 border border-amber-300 dark:border-amber-500/50 space-y-1.5">
            <div className="flex items-center gap-1.5 text-[11px] font-bold text-amber-900 dark:text-amber-200">
              <ShieldAlert className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 shrink-0" />
              <span>历史驳回避坑警示 (HITL Bad-Case 飞轮自动注入)</span>
            </div>
            <div className="space-y-1">
              {pitfallWarnings.slice(0, 3).map((pf, idx) => {
                const catLabel = REJECT_CATEGORY_LABELS[pf.reject_category] || pf.reject_category || "历史驳回";
                return (
                  <div
                    key={`${pf.pitfall_id || idx}`}
                    className="p-2 rounded bg-white/85 dark:bg-slate-900/80 border border-amber-200/90 dark:border-amber-500/30 text-[11px] space-y-0.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className="font-mono font-bold text-amber-900 dark:text-amber-200">
                        {pf.pitfall_id}
                      </span>
                      <span className="px-1.5 py-0.2 rounded text-[10px] font-semibold bg-amber-200/80 dark:bg-amber-500/30 text-amber-950 dark:text-amber-100">
                        {catLabel}
                      </span>
                    </div>
                    {pf.reviewer_note && (
                      <p className="text-slate-700 dark:text-slate-300 leading-relaxed break-words">
                        {pf.reviewer_note}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* OCAP SOPs */}
        {ocapSops.length > 0 && (
          <div className="space-y-1.5">
            <div className="text-[11px] font-bold text-slate-700 dark:text-slate-300 flex items-center gap-1">
              <BookOpen className="w-3.5 h-3.5 text-purple-600 dark:text-purple-400" />
              <span>关联 OCAP 失控行动规程</span>
            </div>
            {ocapSops.map((sop, idx) => (
              <div
                key={`${sop.evidence_id || idx}`}
                className="p-2 rounded-lg bg-purple-50/70 dark:bg-purple-950/25 border border-purple-200 dark:border-purple-500/30 text-[11px] space-y-0.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-1">
                  <span className="font-bold text-purple-900 dark:text-purple-200">
                    <span className="font-mono mr-1.5">[{sop.evidence_id}]</span>
                    {sop.title}
                  </span>
                  {sop.action_type && (
                    <span className="px-1.5 py-0.2 rounded font-mono text-[10px] bg-purple-200/70 dark:bg-purple-500/30 text-purple-900 dark:text-purple-200">
                      {formatOcapAction(sop.action_type)}
                    </span>
                  )}
                </div>
                {(sop.body || sop.summary) && (
                  <p className="text-slate-700 dark:text-slate-300 leading-relaxed break-words">
                    {sop.body || sop.summary}
                  </p>
                )}
              </div>
            ))}
          </div>
        )}

        {/* Namespaced Cited Evidence IDs */}
        {citedIds.length > 0 && (
          <div className="pt-1.5 border-t border-slate-200/80 dark:border-slate-800 space-y-1">
            <div className="text-[10px] font-semibold text-slate-500 dark:text-slate-400">
              全命名空间强校验引用标签 (cited_evidence_ids · 零幻觉核验通过)
            </div>
            <div className="flex flex-wrap gap-1">
              {citedIds.map((eid) => (
                <span
                  key={eid}
                  className={`px-1.5 py-0.5 rounded border font-mono text-[10px] font-semibold ${getEvidenceChipClass(
                    eid
                  )}`}
                >
                  {eid}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default function ArbitrationSwimlane({
  swimlaneEvents,
  arbitration,
  streaming,
  stageMessage,
  errorMsg,
  isDark,
  scenarios,
  incidentId,
  onQuickDemoLaunch,
}) {
  const bottomRef = useRef(null);
  const events = Array.isArray(swimlaneEvents) ? swimlaneEvents : [];

  useEffect(() => {
    if (streaming && bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [events.length, Boolean(arbitration), streaming]);

  const cardEvents = events.filter(
    (ev) => ev.event === "agent_report" || ev.event === "conflict_detected"
  );

  return (
    <section className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden">
      {/* Header */}
      <div className="px-3.5 py-2.5 border-b border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <GitCompare className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
          <h2 className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
            多 Agent 证据交锋与物理加权仲裁泳道
          </h2>
        </div>
        <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 shrink-0">
          {cardEvents.length + (arbitration ? 1 : 0)} 证据节点
        </span>
      </div>

      {/* Swimlane Body */}
      <div className="flex-1 overflow-y-auto p-3 space-y-3 min-h-[280px] lg:min-h-0">
        {errorMsg && (
          <div className="p-3 rounded-xl border border-rose-300 dark:border-rose-500/50 bg-rose-50 dark:bg-rose-950/50 text-rose-800 dark:text-rose-200 text-xs flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-600 dark:text-rose-400 shrink-0 mt-0.5" />
            <div className="break-words">{errorMsg}</div>
          </div>
        )}

        {cardEvents.length === 0 && !arbitration && !streaming && !errorMsg && (
          <div className="h-full flex flex-col items-center justify-center text-center p-4 sm:p-5 space-y-3 text-slate-500 dark:text-slate-400">
            <div className="w-11 h-11 rounded-2xl bg-indigo-50 dark:bg-indigo-500/15 border border-indigo-200 dark:border-indigo-500/30 flex items-center justify-center text-indigo-600 dark:text-indigo-300">
              <Scale className="w-5 h-5" />
            </div>
            <div className="space-y-1 max-w-sm">
              <div className="text-xs font-bold text-slate-800 dark:text-slate-200">
                多智能体协同仲裁与运筹止损 · 快速演示导览
              </div>
              <p className="text-[11px] leading-relaxed">
                点击下方任一典型工业冲突案例即可一键发起会诊，完整体验「① 跨 Agent 证据反查证伪 → ② OR-Tools 6 腔室重排 → ③ 自然语言追改与 HITL 签批」闭环。
              </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 w-full max-w-md text-left pt-1">
              {DEMO_QUICK_CARDS.map((card) => {
                const matched = (Array.isArray(scenarios) ? scenarios : []).find(
                  (s) => s.scenario_id === card.scenarioId || s.category === card.category
                );
                const launchId = matched?.scenario_id || card.scenarioId;
                return (
                  <button
                    key={card.scenarioId}
                    type="button"
                    disabled={!onQuickDemoLaunch || streaming}
                    onClick={() => onQuickDemoLaunch && onQuickDemoLaunch(launchId)}
                    className="p-2.5 rounded-lg bg-slate-50 hover:bg-indigo-50/70 dark:bg-slate-950 dark:hover:bg-indigo-500/10 border border-slate-200 hover:border-indigo-400 dark:border-slate-800 dark:hover:border-indigo-500/50 transition text-left space-y-1 disabled:opacity-50"
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className={`text-[11px] font-bold ${card.tagCls}`}>{card.tag}</span>
                      <span className="font-mono text-[10px] px-1.5 py-0.2 rounded bg-indigo-100/80 dark:bg-indigo-500/20 text-indigo-700 dark:text-indigo-300 font-semibold shrink-0">
                        {launchId} ▸
                      </span>
                    </div>
                    <div className="text-[10px] text-slate-600 dark:text-slate-400 leading-relaxed">
                      {card.desc}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {cardEvents.map((ev, index) => {
          const key = `${ev.event}-${ev.seq_id ?? index}-${ev.agent_id || ""}-${ev.round || ""}`;
          if (ev.event === "conflict_detected") {
            return <ConflictDetectedBanner key={key} eventItem={ev} />;
          }
          if (ev.event === "agent_report") {
            if (ev.agent_id === "fdc-agent") {
              return <FdcReportCard key={key} eventItem={ev} isDark={isDark} incidentId={incidentId} />;
            }
            return <YmsReportCard key={key} eventItem={ev} isDark={isDark} incidentId={incidentId} />;
          }
          return null;
        })}

        {arbitration && <ArbitrationDecisionCard decision={arbitration} />}

        {streaming && (
          <div className="p-2.5 rounded-lg border border-indigo-200 dark:border-indigo-500/30 bg-indigo-50/70 dark:bg-indigo-500/10 text-indigo-800 dark:text-indigo-200 text-xs flex items-center gap-2 animate-pulse">
            <span className="w-2 h-2 rounded-full bg-indigo-600 dark:bg-indigo-400 animate-ping shrink-0" />
            <span className="truncate">{stageMessage || "正在流式接收 A2A 诊断证据与仲裁状态..."}</span>
          </div>
        )}

        <div ref={bottomRef} />
      </div>
    </section>
  );
}
