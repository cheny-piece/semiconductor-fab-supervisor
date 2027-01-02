import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiUrl } from "../utils/apiBase.js";
import {
  formatArbitrationDisplayText,
  formatDefectPatternLabel as formatDefectPattern,
  formatFdcProofSummary,
  formatOcapActionLabel as formatOcapAction,
  formatRejectCategoryLabel,
  formatSubsystemLabel,
  formatWaveformShapeLabel,
  formatYmsProofSummary,
} from "../utils/labels.js";
import {
  buildConflictStory,
  extractSuspectEvidence,
  formatChamberShort,
  formatDefectPlain,
  formatSubsystemPlain,
} from "../utils/conflictStory.js";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  Cpu,
  Download,
  ExternalLink,
  Eye,
  FileCheck2,
  FlaskConical,
  GitCompare,
  Layers,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Waves,
  XCircle,
  Zap,
} from "lucide-react";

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
  degraded_unreachable: {
    text: "服务不可达降级",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40",
  },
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

function WaferSnapshotCanvas({ snapshot, isDark, compact = false }) {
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

    const size = compact ? 64 : 92;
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

    const pad = compact ? 3 : 4;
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
  }, [snapshot, isDark, compact]);

  if (!snapshot || !(snapshot.data || snapshot.grid || snapshot.matrix)) return null;

  return (
    <div className="shrink-0 flex flex-col items-center p-1.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
      <canvas
        ref={canvasRef}
        aria-label="晶圆缺陷分布缩略图"
        className="rounded"
      />
      {!compact && (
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
      )}
    </div>
  );
}

const WAFER_VISUAL_GEOM_MAP = {
  "edge-ring": "图上边缘一圈红点密集分布（边缘环状）",
  "edge-loc": "图上晶圆边缘局部红点聚集（边缘局部）",
  scratch: "图上可见斜向/弧形红色划痕（机械划伤）",
  center: "图上晶圆中心区域红斑聚集（中心圆斑）",
  donut: "图上中环圈状红点分布（环形圆斑）",
  loc: "图上局部块状红点聚集（局部聚集）",
  random: "图上全片零散红点分布（无明显机台聚集）",
  "near-full": "图上整片大面积红色失效（整片失效）",
};

function describeWaferVisualAnchor({ ymsArtifact, arbitration }) {
  if (!ymsArtifact) return "";
  if (
    ymsArtifact.status === "yms_unreachable" ||
    ymsArtifact.vision_route === "degraded_unreachable"
  ) {
    return "YMS 服务离线，当前未获取到晶圆图与批次统计，已触发安全降级。";
  }
  const patRaw = String(ymsArtifact.defect_pattern || "").trim();
  const patNorm = patRaw.toLowerCase();
  const yieldStr =
    ymsArtifact.yield_pct != null ? `${Number(ymsArtifact.yield_pct).toFixed(1)}%` : "";

  if (ymsArtifact.status === "normal" || patNorm === "none") {
    return `看图对应：整片以绿色良片为主，无异常红点聚集${yieldStr ? `（良率 ${yieldStr} 达标放行）` : ""}。`;
  }

  const primaryRootKey = formatChamberShort(arbitration?.primary_root);
  const secRoots = Array.isArray(arbitration?.secondary_roots)
    ? arbitration.secondary_roots.map((s) => formatChamberShort(s)).filter(Boolean)
    : [];
  const secPatRaw = String(ymsArtifact.secondary_pattern || "").trim();

  if (secRoots.length > 0 || (ymsArtifact.is_composite && secPatRaw)) {
    const p1 = patRaw.includes("+") ? patRaw.split("+")[0].trim() : patRaw;
    const p2 = secPatRaw || (patRaw.includes("+") ? patRaw.split("+")[1].trim() : "");
    const p1Plain = formatDefectPlain(p1);
    const p2Plain = p2 ? formatDefectPlain(p2) : "次生叠加缺陷";
    const leftMap = primaryRootKey ? `${p1Plain} → ${primaryRootKey}` : p1Plain;
    const rightMap = secRoots.length > 0 ? `${p2Plain} → ${secRoots.join("、")}` : p2Plain;
    return `看图对应：片面同时出现两类红点形态（${leftMap}；${rightMap}）${yieldStr ? `，良率跌至 ${yieldStr}` : ""}。`;
  }

  const geom = WAFER_VISUAL_GEOM_MAP[patNorm] || `图上检出「${formatDefectPlain(patRaw)}」红色失效聚集`;
  const targetKey =
    primaryRootKey ||
    formatChamberShort(Array.isArray(ymsArtifact.suspects) ? ymsArtifact.suspects[0] : null);
  const yieldPart = yieldStr ? `，良率跌至 ${yieldStr}` : "";
  const targetPart =
    arbitration?.status === "escalated_human_council"
      ? "，但跨机台共性证据不足，待人工会诊"
      : targetKey
      ? `，同批流经统计指向 ${targetKey}`
      : "";
  return `看图对应：${geom}${yieldPart}${targetPart}。`;
}

function FdcSparklineSvg({ sparkline, isAnomaly, thresholdSigma = 5.5 }) {
  const points = Array.isArray(sparkline?.points) ? sparkline.points : [];
  if (points.length === 0) return null;

  // Duplicate single point if length === 1 so polyline still renders cleanly
  const pts = points.length === 1 ? [points[0], points[0]] : points;
  const W = 310;
  const H = 70;
  const pad = { l: 6, r: 6, t: 8, b: 8 };

  let peak = { idx: 0, val: 0, ref: 0, std: 0.5, z: 0, absZ: 0, sign: 1 };
  pts.forEach((p, idx) => {
    const val = Number(p.value ?? p.val ?? 0);
    const ref = Number(p.ref ?? p.mean ?? val);
    const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
    const z = std > 1e-6 ? (val - ref) / std : 0;
    const absZ = Math.abs(z);
    if (absZ >= peak.absZ) {
      peak = { idx, val, ref, std, z, absZ, sign: z < 0 ? -1 : 1 };
    }
  });

  const showThresholdLine = peak.absZ >= thresholdSigma * 0.65 || isAnomaly;
  const crossedThreshold = peak.absZ >= thresholdSigma;

  const allY = [];
  pts.forEach((p) => {
    const val = Number(p.value ?? p.val ?? 0);
    const ref = Number(p.ref ?? p.mean ?? val);
    const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
    allY.push(val, ref + 2 * std, ref - 2 * std);
    if (showThresholdLine) {
      allY.push(ref + peak.sign * thresholdSigma * std);
    }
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
  const threshD = showThresholdLine
    ? pts
        .map((p, i) => {
          const ref = Number(p.ref ?? p.mean ?? 0);
          const std = Math.abs(Number(p.ref_std ?? p.std ?? 0.5));
          return `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(ref + peak.sign * thresholdSigma * std).toFixed(1)}`;
        })
        .join(" ")
    : "";
  const valD = pts
    .map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(Number(p.value ?? p.val ?? 0)).toFixed(1)}`)
    .join(" ");

  const lineColor = isAnomaly ? "#ef4444" : "#0ea5e9";
  const threshColor = thresholdSigma < 5 ? "#f59e0b" : "#e11d48";
  const threshName = thresholdSigma < 5 ? `${thresholdSigma}σ细查线` : `${thresholdSigma}σ异常线`;
  const peakX = sx(peak.idx);
  const peakY = sy(peak.val);

  return (
    <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1">
      <div className="flex items-center justify-between gap-2 text-[10px]">
        <span className="font-mono font-bold text-slate-800 dark:text-slate-100 truncate">
          {sparkline.name || "传感器时序波形"}
        </span>
        <span
          className={`px-1.5 py-0.5 rounded font-mono font-bold shrink-0 ${
            crossedThreshold
              ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200"
              : peak.absZ >= 2.5
              ? "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200"
              : "bg-emerald-100/80 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
          }`}
        >
          {crossedThreshold
            ? `已越 ${thresholdSigma}σ 线`
            : peak.absZ >= 2.5
            ? `偏离基线（未越 ${thresholdSigma}σ）`
            : "基线内平稳"}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-16 overflow-visible">
        <path d={bandD} fill="rgba(16, 185, 129, 0.18)" />
        <path d={refD} fill="none" stroke="#10b981" strokeWidth="1.1" strokeDasharray="3 2" />
        {showThresholdLine && (
          <path d={threshD} fill="none" stroke={threshColor} strokeWidth="1.1" strokeDasharray="4 3" opacity="0.85" />
        )}
        <path d={valD} fill="none" stroke={lineColor} strokeWidth="1.8" strokeLinecap="round" />
        {(peak.absZ >= 2.5 || isAnomaly) && (
          <g>
            <circle cx={peakX} cy={peakY} r="4.5" fill={lineColor} opacity="0.22" />
            <circle cx={peakX} cy={peakY} r="2.6" fill={lineColor} stroke="#ffffff" strokeWidth="1.1" />
          </g>
        )}
      </svg>
      <div className="flex items-center justify-between gap-2 text-[9px] text-slate-500 dark:text-slate-400">
        <span>绿带: ±2σ正常基线</span>
        <span>
          {showThresholdLine ? `虚线: ${threshName} · ` : ""}
          {isAnomaly ? "红点: 越线峰值" : "蓝线: 平稳实测"}
        </span>
      </div>
    </div>
  );
}

function YmsReportCard({ eventItem, isDark, onJumpToYms }) {
  const art = eventItem.artifact || {};
  const round = eventItem.round || 1;
  const suspects = Array.isArray(art.suspects) ? art.suspects : [];
  const evidenceItems = Array.isArray(art.evidence_items) ? art.evidence_items : [];
  const isUnreachable = art.status === "yms_unreachable" || art.vision_route === "degraded_unreachable";
  const isNormal = !isUnreachable && (art.status === "normal" || art.defect_pattern === "none");
  const routeMeta = ROUTE_LABELS[art.vision_route] || {
    text: art.vision_route || "A2A 诊断",
    cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
  };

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
          <button
            type="button"
            onClick={() => onJumpToYms?.({ lotId: art.lot_id, waferId: art.wafer_id })}
            title={`同页秒切至 YMS 专家台，自动聚焦批次 ${art.lot_id || ""} / 晶圆 ${art.wafer_id || ""}`}
            className="px-1.5 py-0.5 rounded border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-200 text-[10px] font-semibold inline-flex items-center gap-0.5 transition"
          >
            <span>YMS 深挖</span>
            <ExternalLink className="w-2.5 h-2.5" />
          </button>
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
                isUnreachable
                  ? "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40"
                  : isNormal
                  ? "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40"
                  : "bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
              }`}
            >
              {isUnreachable ? "YMS 离线（安全降级）" : `图案: ${formatDefectPattern(art.defect_pattern)}`}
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

          {formatYmsProofSummary(art) && (
            <p className="text-xs text-slate-700 dark:text-slate-200 leading-relaxed break-words">
              {formatYmsProofSummary(art)}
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

function FdcReportCard({ eventItem, isDark, onJumpToFdc }) {
  const art = eventItem.artifact || {};
  const round = eventItem.round || 1;
  const targetLabel =
    eventItem.target || [art.tool_id, art.chamber_id].filter(Boolean).join(":") || "刻蚀腔室";
  const rawSub = String(art.primary_subsystem || art.causal_roots?.[0] || "").trim();
  const normalizedSub = rawSub.toLowerCase();
  const isUnreachable =
    art.status === "fdc_unreachable" || normalizedSub === "fdc_service_unreachable";
  const isAnomaly =
    !isUnreachable &&
    (Boolean(art.is_anomaly) || art.status === "anomaly" || art.status === "subthreshold_drift");
  const isSubthreshold =
    !isUnreachable &&
    (art.status === "subthreshold_drift" ||
      (art.z_threshold_used != null && Number(art.z_threshold_used) < 5.0));
  const topSensors = Array.isArray(art.top_sensors) ? art.top_sensors : [];
  const sparklines = Array.isArray(art.sparklines) ? art.sparklines : [];
  const manualHits = Array.isArray(art.manual_hits) ? art.manual_hits : [];
  const evidenceItems = Array.isArray(art.evidence_items) ? art.evidence_items : [];

  const subLabel =
    formatSubsystemLabel(
      normalizedSub && normalizedSub !== "none" && normalizedSub !== "null" ? rawSub : "",
      ""
    ) ||
    (isUnreachable ? "FDC 探针离线（安全降级）" : isAnomaly ? "射频/等离子体" : "全通道平稳");

  return (
    <div
      className={`rounded-xl border shadow-sm p-3 space-y-2.5 bg-white dark:bg-slate-900 ${
        isUnreachable
          ? "border-amber-300 dark:border-amber-500/45"
          : "border-sky-200/90 dark:border-sky-500/35"
      }`}
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <span
            className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold text-white shrink-0 ${
              isUnreachable ? "bg-amber-600" : "bg-sky-600"
            }`}
          >
            R{round} · FDC
          </span>
          <span className="font-mono text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
            {targetLabel}
          </span>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          <span
            className={`px-1.5 py-0.5 rounded border text-[10px] font-bold ${
              isUnreachable
                ? "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40"
                : art.status === "subthreshold_drift"
                ? "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40"
                : isAnomaly
                ? "bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
                : "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40"
            }`}
          >
            {isUnreachable
              ? "探针不可达（安全降级）"
              : art.status === "subthreshold_drift"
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
          <button
            type="button"
            onClick={() => onJumpToFdc?.({ fdcWaferId: art.wafer_id, chamber: targetLabel })}
            title={`同页秒切至 FDC 波形台，自动加载晶圆 ${art.wafer_id || ""} 的 72 维 2×2 波形与因果拓扑`}
            className="px-1.5 py-0.5 rounded border border-sky-300 dark:border-sky-500/40 bg-sky-50 hover:bg-sky-100 dark:bg-sky-500/15 dark:hover:bg-sky-500/25 text-sky-700 dark:text-sky-200 text-[10px] font-semibold inline-flex items-center gap-0.5 transition"
          >
            <span>FDC 波形</span>
            <ExternalLink className="w-2.5 h-2.5" />
          </button>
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
              isUnreachable
                ? "text-amber-700 dark:text-amber-300"
                : isAnomaly
                ? "text-rose-600 dark:text-rose-400"
                : "text-emerald-600 dark:text-emerald-400"
            }`}
          >
            {isUnreachable
              ? "--（未采集）"
              : art.max_abs_z != null
              ? `${Number(art.max_abs_z).toFixed(2)}σ`
              : "--"}
          </div>
        </div>

        <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800">
          <div className="text-[10px] text-slate-500 dark:text-slate-400">PCA T² / SPE</div>
          <div className="font-mono font-bold text-slate-900 dark:text-slate-100 mt-0.5 truncate">
            {isUnreachable
              ? "-- / --"
              : `${art.pca?.t2 != null ? Number(art.pca.t2).toFixed(1) : "--"} / ${
                  art.pca?.spe != null ? Number(art.pca.spe).toFixed(1) : "--"
                }`}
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
                <span className="px-1 py-0.5 rounded bg-slate-200/70 dark:bg-slate-800 text-slate-700 dark:text-slate-300">
                  {formatWaveformShapeLabel(sen.shape, sen.shape_label)}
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
      {formatFdcProofSummary(art) && (
        <p className="text-xs text-slate-700 dark:text-slate-200 leading-relaxed break-words">
          {formatFdcProofSummary(art)}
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

function sanitizeDisplayText(text) {
  return formatArbitrationDisplayText(text);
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
        {sanitizeDisplayText(eventItem.summary || meta.desc)}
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
                <span className="break-words">{sanitizeDisplayText(act)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function ArbitrationDecisionCard({
  decision,
  primaryYmsArtifact,
  primaryFdcArtifact,
  conflictEvent,
  cardEvents = [],
  isDark,
  onJumpToYms,
  onJumpToFdc,
}) {
  const [expandedSopIds, setExpandedSopIds] = useState({});
  const [showScoreDetail, setShowScoreDetail] = useState(false);
  const [showCitedIds, setShowCitedIds] = useState(false);
  const [showRawSummary, setShowRawSummary] = useState(false);

  const conflictStory = useMemo(
    () => buildConflictStory({ conflictEvent, decision, cardEvents }),
    [conflictEvent, decision, cardEvents]
  );

  if (!decision) return null;

  const status = decision.status || "resolved";
  const cJoint = Number(decision.joint_confidence ?? 0);
  const pct = Math.max(0, Math.min(100, Math.round(cJoint * 100)));

  const ymsDegraded = Boolean(decision.yms_degraded);
  const fdcDegraded = Boolean(decision.fdc_degraded);
  const isBlockingFdcDegraded =
    status === "resolved" && (fdcDegraded || decision.allow_auto_quarantine === false);
  const escalatedBadgeLabel =
    ymsDegraded && fdcDegraded
      ? "YMS/FDC 离线降级 · 人工会诊"
      : ymsDegraded
      ? "YMS 离线降级 · 人工会诊"
      : fdcDegraded
      ? "FDC 离线降级 · 人工会诊"
      : "低置信度弃权 · 人工会诊";

  const statusConfig =
    status === "fast_pass_normal"
      ? {
          label: "0-Token 正常放行",
          borderCls: "border-emerald-400 dark:border-emerald-500/60",
          headerBg: "bg-emerald-50 dark:bg-emerald-500/15",
          badgeCls: "bg-emerald-600 text-white",
          barCls: "bg-emerald-500",
        }
      : status === "escalated_human_council"
      ? {
          label: escalatedBadgeLabel,
          borderCls: "border-amber-400 dark:border-amber-500/60",
          headerBg: "bg-amber-50 dark:bg-amber-500/15",
          badgeCls: "bg-amber-600 text-white",
          barCls: "bg-amber-500",
        }
      : isBlockingFdcDegraded
      ? {
          label: "锁定主因 · 探针降级暂缓停腔",
          borderCls: "border-amber-400 dark:border-amber-500/60",
          headerBg: "bg-amber-50/90 dark:bg-amber-500/15",
          badgeCls: "bg-amber-600 text-white",
          barCls: "bg-amber-500",
        }
      : {
          label: "锁定真凶 · 物理仲裁通过",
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

  const cType = conflictEvent?.conflict_type || "";
  const conflictMeta = cType ? CONFLICT_META[cType] : null;
  const keySparkline = Array.isArray(primaryFdcArtifact?.sparklines) ? primaryFdcArtifact.sparklines[0] : null;
  const fdcChamberLabel = primaryFdcArtifact
    ? [primaryFdcArtifact.tool_id, primaryFdcArtifact.chamber_id].filter(Boolean).join(":")
    : decision.primary_root?.tool_id && decision.primary_root?.chamber_id
    ? `${decision.primary_root.tool_id}:${decision.primary_root.chamber_id}`
    : "";

  const toggleSop = (sopKey) => {
    setExpandedSopIds((prev) => ({ ...prev, [sopKey]: !prev[sopKey] }));
  };

  return (
    <div
      className={`rounded-xl border-2 ${statusConfig.borderCls} bg-white dark:bg-slate-900 shadow-md overflow-hidden`}
    >
      {/* Card Header */}
      <div className={`px-3 py-2 border-b border-slate-200/80 dark:border-slate-800 ${statusConfig.headerBg} flex flex-wrap items-center justify-between gap-2`}>
        <div className="flex items-center gap-1.5">
          <Scale className="w-4 h-4 text-indigo-700 dark:text-indigo-300 shrink-0" />
          <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100">
            仲裁核心裁决（结论置顶）
          </span>
          {conflictMeta && (
            <span className="px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-amber-200/90 text-amber-950 dark:bg-amber-500/30 dark:text-amber-100 inline-flex items-center gap-0.5">
              <Zap className="w-2.5 h-2.5 fill-amber-500 text-amber-700 dark:text-amber-300" />
              {conflictMeta.badge}
            </span>
          )}
        </div>
        <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${statusConfig.badgeCls}`}>
          {statusConfig.label}
        </span>
      </div>

      <div className="p-3 space-y-2.5">
        {/* Hero Verdict Strip: Culprit + Protected Good Chambers + Confidence */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          <div
            className={`p-2.5 rounded-lg border space-y-1 ${
              decision.primary_root
                ? "bg-rose-50/75 dark:bg-rose-950/30 border-rose-200 dark:border-rose-500/40"
                : status === "fast_pass_normal"
                ? "bg-emerald-50/75 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/40"
                : "bg-amber-50/85 dark:bg-amber-950/35 border-amber-300 dark:border-amber-500/45"
            }`}
          >
            <div
              className={`flex items-center justify-between gap-1 text-[10px] font-semibold ${
                decision.primary_root
                  ? "text-rose-700 dark:text-rose-300"
                  : status === "fast_pass_normal"
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-amber-800 dark:text-amber-200"
              }`}
            >
              <span>
                {decision.primary_root
                  ? "首要锁定真凶"
                  : status === "fast_pass_normal"
                  ? "良率核验结果"
                  : "未锁定唯一真凶（已弃权）"}
              </span>
              <span className="font-mono font-bold">C_joint {cJoint.toFixed(3)} ({pct}%)</span>
            </div>
            <div
              className={`font-mono text-xs font-extrabold break-all ${
                decision.primary_root
                  ? "text-rose-900 dark:text-rose-100"
                  : status === "fast_pass_normal"
                  ? "text-emerald-900 dark:text-emerald-100"
                  : "text-amber-950 dark:text-amber-100"
              }`}
            >
              {decision.primary_root
                ? formatEntityLabel(decision.primary_root)
                : status === "fast_pass_normal"
                ? "无异常真凶（0-Token 正常放行）"
                : ymsDegraded && fdcDegraded
                ? "YMS 与 FDC 均不可达（安全降级转人工会诊）"
                : ymsDegraded
                ? "YMS 良率服务不可达（安全降级转人工会诊）"
                : fdcDegraded
                ? "FDC 物理探针不可达（安全降级转人工会诊）"
                : "置信度低于 0.65 · 已弃权转人工会诊（零误停）"}
            </div>
            {secondaryRoots.length > 0 && (
              <div className="flex flex-wrap gap-1 pt-0.5">
                {secondaryRoots.map((sr, i) => (
                  <span
                    key={i}
                    className="px-1.5 py-0.5 rounded font-mono text-[10px] font-bold bg-purple-100 text-purple-800 border border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40"
                  >
                    + {formatEntityLabel(sr)}
                  </span>
                ))}
              </div>
            )}
          </div>

          {falsified.length > 0 ? (
            <div className="p-2.5 rounded-lg bg-emerald-50/90 dark:bg-emerald-950/35 border border-emerald-300 dark:border-emerald-500/40 space-y-1">
              <div className="flex items-center gap-1 text-[10px] font-bold text-emerald-800 dark:text-emerald-300">
                <ShieldCheck className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400 shrink-0" />
                <span>物理证伪 · 免于误停保护</span>
              </div>
              <div className="flex flex-wrap gap-1">
                {falsified.map((fs, idx) => {
                  const label = formatEntityLabel(fs);
                  const reason = typeof fs === "object" && fs !== null ? fs.reason || fs.note : "";
                  return (
                    <span
                      key={`${label}-${idx}`}
                      title={reason || "经 FDC 物理探针证伪排除统计混杂，免于误停"}
                      className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-white dark:bg-slate-900 border border-emerald-400 dark:border-emerald-500/50 text-emerald-800 dark:text-emerald-300 font-mono text-[11px] font-bold"
                    >
                      <CheckCircle2 className="w-3 h-3 text-emerald-500 shrink-0" />
                      <span>{label}</span>
                    </span>
                  );
                })}
              </div>
              <div className="text-[10px] text-emerald-700 dark:text-emerald-400">
                FDC 实测平稳，已施加证伪罚分避免误停好机台
              </div>
            </div>
          ) : (
            <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex flex-col justify-between space-y-1.5">
              <div className="flex items-center justify-between text-[10px] text-slate-500 dark:text-slate-400">
                <span>联合后验置信度</span>
                <span className="font-mono">[门禁线 0.65]</span>
              </div>
              <div className="relative h-2.5 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all duration-500 ${statusConfig.barCls}`}
                  style={{ width: `${pct}%` }}
                />
                <div
                  title="自动停腔仲裁门禁阈值 0.65"
                  className="absolute top-0 bottom-0 w-0.5 bg-slate-900/60 dark:bg-white/70"
                  style={{ left: "65%" }}
                />
              </div>
              <div className="text-[10px] text-slate-600 dark:text-slate-300">
                {status === "fast_pass_normal"
                  ? "高良率无空间缺陷，0-Token 直接放行"
                  : status === "escalated_human_council"
                  ? "低于自动停腔置信度门禁，转人工专家会诊"
                  : isBlockingFdcDegraded
                  ? "竞争刻蚀腔 FDC 探针不可达，暂缓自动停腔待人工复核"
                  : "统计、物理与 WAT/PM 多源证据交叉确认"}
              </div>
            </div>
          )}
        </div>

        {/* Confidence bar when falsified card occupied right slot */}
        {falsified.length > 0 && (
          <div className="relative h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
            <div
              className={`h-full rounded-full transition-all duration-500 ${statusConfig.barCls}`}
              style={{ width: `${pct}%` }}
            />
            <div
              title="自动停腔仲裁门禁阈值 0.65"
              className="absolute top-0 bottom-0 w-0.5 bg-slate-900/60 dark:bg-white/70"
              style={{ left: "65%" }}
            />
          </div>
        )}

        {/* Handoff Bridge to Stage 3 Blast Radius & Dispatch */}
        {status === "resolved" && decision.primary_root && (
          <div
            className={`px-2.5 py-1.5 rounded-lg border text-[11px] flex flex-wrap items-center justify-between gap-1.5 ${
              isBlockingFdcDegraded
                ? "bg-amber-50/80 dark:bg-amber-950/30 border-amber-300 dark:border-amber-500/40 text-amber-950 dark:text-amber-100"
                : "bg-emerald-50/75 dark:bg-emerald-950/25 border-emerald-200 dark:border-emerald-500/35 text-emerald-950 dark:text-emerald-200"
            }`}
          >
            <span className="font-semibold">
              → 已联动下一步「止损方案与签批」：
              {isBlockingFdcDegraded
                ? ` 探针降级暂缓停腔，先针对 ${formatEntityLabel(decision.primary_root)} 回溯扣留围堵`
                : secondaryRoots.length > 0
                ? ` 联合围堵 ${1 + secondaryRoots.length} 处故障源（主 + 跨工段次生）`
                : ` 针对 ${formatEntityLabel(decision.primary_root)} 回溯围堵`}
            </span>
            <span
              className={`px-1.5 py-0.5 rounded text-white font-mono text-[10px] font-bold shrink-0 ${
                isBlockingFdcDegraded ? "bg-amber-600" : "bg-emerald-600"
              }`}
            >
              ② → ③ 联动
            </span>
          </div>
        )}

        {/* Primary Causal Explanation: 3-Step Conflict/Degradation Story takes priority;
            only show compact executive_summary inline for clean Round-1 / fast-pass cases */}
        {conflictStory ? (
          <ConflictStoryStrip story={conflictStory} />
        ) : (
          decision.executive_summary && (
            <div className="p-2.5 rounded-lg bg-indigo-50/50 dark:bg-indigo-950/25 border border-indigo-200/80 dark:border-indigo-500/30 text-xs text-slate-800 dark:text-slate-100 leading-relaxed break-words">
              {sanitizeDisplayText(decision.executive_summary).replace(
                /（证据链：[^）]*）\s*$/,
                ""
              )}
            </div>
          )
        )}

        {/* Key Visual Proof Pair: Wafer Map + Culprit Waveform + Direct Jump CTAs */}
        {(primaryYmsArtifact || primaryFdcArtifact) && (
          <div className="space-y-2">
            {primaryYmsArtifact && (
              <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex items-center justify-between gap-2.5">
                <div className="flex items-center gap-2.5 min-w-0">
                  <WaferSnapshotCanvas snapshot={primaryYmsArtifact.wafer_snapshot} isDark={isDark} compact />
                  <div className="min-w-0 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[10px] font-bold text-indigo-700 dark:text-indigo-300">
                        YMS 晶圆实证
                      </span>
                      {primaryYmsArtifact.yield_pct != null && (
                        <span className="px-1.5 py-0.5 rounded bg-amber-100/80 dark:bg-amber-500/20 text-amber-800 dark:text-amber-200 text-[10px] font-mono font-semibold">
                          良率 {Number(primaryYmsArtifact.yield_pct).toFixed(1)}%
                        </span>
                      )}
                    </div>
                    <div className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
                      {formatDefectPattern(primaryYmsArtifact.defect_pattern)}
                    </div>
                    <div className="text-[10px] font-mono text-slate-500 dark:text-slate-400 truncate">
                      {primaryYmsArtifact.lot_id || "-"} · {primaryYmsArtifact.wafer_id || "-"}
                    </div>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    onJumpToYms?.({
                      lotId: primaryYmsArtifact.lot_id,
                      waferId: primaryYmsArtifact.wafer_id,
                    })
                  }
                  className="px-2 py-1 rounded border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-200 text-[10px] font-semibold inline-flex items-center gap-0.5 shrink-0 transition"
                >
                  <span>YMS 深挖</span>
                  <ExternalLink className="w-2.5 h-2.5" />
                </button>
              </div>
            )}

            {primaryFdcArtifact && (
              <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 space-y-1.5">
                <div className="flex items-center justify-between gap-1.5">
                  <div className="text-[10px] font-bold text-sky-700 dark:text-sky-300 truncate">
                    FDC 物理实证 · <span className="font-mono">{fdcChamberLabel || "主腔室"}</span>
                    {primaryFdcArtifact.max_abs_z != null && (
                      <span className="ml-1 text-rose-600 dark:text-rose-400 font-mono">
                        max|Z|={Number(primaryFdcArtifact.max_abs_z).toFixed(2)}σ
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      onJumpToFdc?.({
                        fdcWaferId: primaryFdcArtifact.wafer_id,
                        chamber: fdcChamberLabel,
                      })
                    }
                    className="px-2 py-0.5 rounded border border-sky-300 dark:border-sky-500/40 bg-sky-50 hover:bg-sky-100 dark:bg-sky-500/15 dark:hover:bg-sky-500/25 text-sky-700 dark:text-sky-200 text-[10px] font-semibold inline-flex items-center gap-0.5 shrink-0 transition"
                  >
                    <span>FDC 波形</span>
                    <ExternalLink className="w-2.5 h-2.5" />
                  </button>
                </div>
                {keySparkline ? (
                  <FdcSparklineSvg
                    sparkline={keySparkline}
                    isAnomaly={Boolean(primaryFdcArtifact.is_anomaly)}
                  />
                ) : (
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">
                    {primaryFdcArtifact.summary || "点击右上角查看 72 维传感器波形明细"}
                  </div>
                )}
              </div>
            )}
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
                const catLabel = formatRejectCategoryLabel(pf.reject_category, "历史驳回");
                return (
                  <div
                    key={`${pf.pitfall_id || idx}`}
                    className="p-2 rounded bg-white/85 dark:bg-slate-900/80 border border-amber-200/90 dark:border-amber-500/30 text-[11px] space-y-0.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className="font-mono font-bold text-amber-900 dark:text-amber-200">
                        {pf.pitfall_id}
                      </span>
                      <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-200/80 dark:bg-amber-500/30 text-amber-950 dark:text-amber-100">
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

        {/* Candidate Chamber Score Breakdown (Compact & Toggleable) */}
        {breakdown.length > 0 && (
          <div className="space-y-1">
            <button
              type="button"
              onClick={() => setShowScoreDetail((v) => !v)}
              className="w-full flex items-center justify-between text-[11px] font-bold text-slate-700 dark:text-slate-300 hover:text-indigo-600 dark:hover:text-indigo-300"
            >
              <span className="inline-flex items-center gap-1">
                {showScoreDetail ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                为什么这样判？候选腔室物理加权得分对比（{breakdown.length}）
              </span>
            </button>
            {showScoreDetail && (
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
                        <tr key={idx} className={idx === 0 ? "bg-indigo-50/40 dark:bg-indigo-950/25" : "bg-white dark:bg-slate-900"}>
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
            )}
          </div>
        )}

        {/* OCAP SOPs (Compact Accordion — Click to expand full procedure body) */}
        {ocapSops.length > 0 && (
          <div className="space-y-1">
            <div className="text-[11px] font-bold text-slate-700 dark:text-slate-300 flex items-center gap-1">
              <BookOpen className="w-3.5 h-3.5 text-purple-600 dark:text-purple-400" />
              <span>关联 OCAP 失控规程（{ocapSops.length} 条 · 点击展开详情）</span>
            </div>
            <div className="space-y-1">
              {ocapSops.map((sop, idx) => {
                const sopKey = String(sop.evidence_id || idx);
                const isOpen = Boolean(expandedSopIds[sopKey]);
                return (
                  <div
                    key={sopKey}
                    className="rounded-lg bg-purple-50/70 dark:bg-purple-950/25 border border-purple-200 dark:border-purple-500/30 text-[11px] overflow-hidden"
                  >
                    <button
                      type="button"
                      onClick={() => toggleSop(sopKey)}
                      aria-expanded={isOpen}
                      className="w-full px-2 py-1.5 flex items-center justify-between gap-1.5 text-left hover:bg-purple-100/60 dark:hover:bg-purple-900/30 transition"
                    >
                      <span className="font-bold text-purple-900 dark:text-purple-200 flex items-center gap-1 min-w-0">
                        {isOpen ? (
                          <ChevronDown className="w-3 h-3 shrink-0" />
                        ) : (
                          <ChevronRight className="w-3 h-3 shrink-0" />
                        )}
                        <span className="font-mono shrink-0">[{sop.evidence_id}]</span>
                        <span className="truncate">{sop.title}</span>
                      </span>
                      {sop.action_type && (
                        <span className="px-1.5 py-0.5 rounded font-mono text-[10px] bg-purple-200/70 dark:bg-purple-500/30 text-purple-900 dark:text-purple-200 shrink-0">
                          {formatOcapAction(sop.action_type)}
                        </span>
                      )}
                    </button>
                    {isOpen && (sop.body || sop.summary) && (
                      <p className="px-2.5 pb-2 pt-1 border-t border-purple-200/70 dark:border-purple-500/20 text-slate-700 dark:text-slate-300 leading-relaxed break-words">
                        {sop.body || sop.summary}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Collapsible Raw Audit Executive Summary when 3-Step Conflict Story is shown */}
        {conflictStory && decision.executive_summary && (
          <div className="pt-1.5 border-t border-slate-200/80 dark:border-slate-800 space-y-1.5">
            <button
              type="button"
              onClick={() => setShowRawSummary((v) => !v)}
              aria-expanded={showRawSummary}
              className="w-full flex items-center justify-between text-[10px] font-semibold text-slate-500 dark:text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-300 transition"
            >
              <span className="inline-flex items-center gap-1">
                {showRawSummary ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                完整审计裁决原文（留档摘要 · 点击展开）
              </span>
            </button>
            {showRawSummary && (
              <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200/80 dark:border-slate-800 text-[11px] text-slate-600 dark:text-slate-300 leading-relaxed break-words">
                {sanitizeDisplayText(decision.executive_summary)}
              </div>
            )}
          </div>
        )}

        {/* Namespaced Cited Evidence IDs (Collapsible to keep first screen clean) */}
        {citedIds.length > 0 && (
          <div className="pt-1.5 border-t border-slate-200/80 dark:border-slate-800 space-y-1.5">
            <button
              type="button"
              onClick={() => setShowCitedIds((v) => !v)}
              aria-expanded={showCitedIds}
              className="w-full flex items-center justify-between text-[10px] font-semibold text-slate-500 dark:text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-300 transition"
            >
              <span className="inline-flex items-center gap-1">
                {showCitedIds ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                零幻觉强校验引用证据链（{citedIds.length} 项已核验 · 点击查看标签）
              </span>
            </button>
            {showCitedIds && (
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
            )}
          </div>
        )}
      </div>
    </div>
  );
}

const STEP_TAG_STYLES = {
  amber: "bg-amber-200/80 dark:bg-amber-500/30 text-amber-950 dark:text-amber-100",
  sky: "bg-sky-200/80 dark:bg-sky-500/30 text-sky-900 dark:text-sky-200",
  indigo: "bg-indigo-200/80 dark:bg-indigo-500/30 text-indigo-900 dark:text-indigo-200",
};

function ConflictStoryStrip({ story: storyProp = null, conflictEvent, decision, cardEvents = [] }) {
  const computedStory = useMemo(
    () => (storyProp ? null : buildConflictStory({ conflictEvent, decision, cardEvents })),
    [storyProp, conflictEvent, decision, cardEvents]
  );
  const story = storyProp || computedStory;
  if (!story) return null;

  return (
    <div className="rounded-xl border border-amber-300 dark:border-amber-500/50 bg-amber-50/80 dark:bg-amber-950/30 p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="flex items-center gap-1.5 text-[11px] font-extrabold text-amber-950 dark:text-amber-100">
          <Zap className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 fill-amber-400 shrink-0" />
          <span>{story.title}</span>
        </div>
        <span className="px-1.5 py-0.5 rounded bg-amber-200/70 dark:bg-amber-500/25 text-[10px] font-bold text-amber-900 dark:text-amber-200">
          {story.badge}
        </span>
      </div>
      <div className="grid grid-cols-1 gap-1.5 text-[11px] text-amber-950/90 dark:text-amber-100/90">
        {story.steps.map((step) => (
          <div key={step.key} className="flex items-start gap-2">
            <span
              className={`px-1.5 py-0.5 rounded text-[10px] font-bold shrink-0 ${
                STEP_TAG_STYLES[step.tagTone] || STEP_TAG_STYLES.amber
              }`}
            >
              {step.tag}
            </span>
            <span className="leading-relaxed break-words">
              {step.parts.map((seg, idx) =>
                seg.strong ? (
                  <strong
                    key={idx}
                    className={
                      seg.mono
                        ? "font-mono font-bold text-slate-950 dark:text-white"
                        : "font-bold text-slate-950 dark:text-white"
                    }
                  >
                    {seg.text}
                  </strong>
                ) : (
                  <React.Fragment key={idx}>{seg.text}</React.Fragment>
                )
              )}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

function SimBlindGradeCard({ simGrade }) {
  const [showProvenance, setShowProvenance] = useState(false);
  if (!simGrade || !simGrade.ok) return null;

  const prov = simGrade.provenance || {};
  const ymsProv = prov.yms_provenance || {};
  const fdcProvEntries = Object.entries(prov.fdc_provenance || {});
  const refs = Array.isArray(prov.references) ? prov.references : [];

  return (
    <div
      className={`rounded-xl border-2 p-3 space-y-2.5 ${
        simGrade.overall_pass
          ? "border-emerald-400/80 dark:border-emerald-500/50 bg-emerald-50/60 dark:bg-emerald-950/20"
          : "border-amber-400/80 dark:border-amber-500/50 bg-amber-50/70 dark:bg-amber-950/25"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-xs font-extrabold text-slate-900 dark:text-slate-100">
          <FlaskConical className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
          <span>盲测真值对账 · {simGrade.sim_id}（开封核验）</span>
          <span
            className={`px-1.5 py-0.5 rounded-full text-[10px] font-bold ${
              simGrade.overall_pass ? "bg-emerald-600 text-white" : "bg-amber-600 text-white"
            }`}
          >
            {simGrade.overall_pass ? "盲测全项通过" : "发现偏差需复核"}
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {simGrade.bundle_url && (
            <a
              href={apiUrl(simGrade.bundle_url)}
              target="_blank"
              rel="noreferrer"
              className="min-h-[32px] sm:min-h-0 px-2 py-1 sm:py-0.5 rounded-md border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 hover:bg-slate-50 dark:hover:bg-slate-800 text-[10px] font-semibold text-slate-700 dark:text-slate-200 inline-flex items-center gap-1 transition"
            >
              <Download className="w-3 h-3" />
              <span>下载原始 CSV 验算包</span>
            </a>
          )}
          <button
            type="button"
            onClick={() => setShowProvenance((v) => !v)}
            className="min-h-[32px] sm:min-h-0 text-[11px] font-semibold text-indigo-700 dark:text-indigo-300 hover:underline inline-flex items-center gap-0.5"
          >
            <span>{showProvenance ? "收起数据出处" : "查看 4 层数据出处凭证"}</span>
            {showProvenance ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 text-[11px]">
        {(simGrade.checks || []).map((chk) => (
          <div
            key={chk.key}
            className="p-2 rounded-lg bg-white/90 dark:bg-slate-900/80 border border-slate-200/80 dark:border-slate-800 space-y-0.5"
          >
            <div className="flex items-center justify-between gap-1 font-bold">
              <span className="text-slate-800 dark:text-slate-100">{chk.label}</span>
              <span className={chk.passed ? "text-emerald-600 dark:text-emerald-400" : "text-rose-600 dark:text-rose-400"}>
                {chk.passed ? "✓ 通过" : "✗ 偏差"}
              </span>
            </div>
            <div className="text-[10px] text-slate-500 dark:text-slate-400">
              埋设真值：<span className="font-mono text-slate-700 dark:text-slate-300">{chk.expected}</span>
            </div>
            <div className="text-[10px] text-slate-500 dark:text-slate-400">
              AI 实测：<span className="font-mono font-semibold text-slate-900 dark:text-slate-100">{chk.actual}</span>
            </div>
          </div>
        ))}
      </div>

      {showProvenance && (
        <div className="p-2.5 rounded-lg bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 space-y-2 text-[11px]">
          <div className="flex flex-wrap gap-2 font-mono text-[10px] text-slate-600 dark:text-slate-300">
            <span>Seed #{prov.seed}</span>
            <span>
              YMS：{ymsProv.wm811k_sample_idx != null ? `WM-811K 真实样本 #${ymsProv.wm811k_sample_idx}` : ymsProv.dataset || "WM-811K"}
              {ymsProv.superposition ? ` + ${ymsProv.superposition}` : ""}
            </span>
            {fdcProvEntries.map(([ch, p]) => (
              <span key={ch}>
                FDC({ch})：{p.source_normal_wafer}
                {p.source_fault_wafer ? `+${p.source_fault_wafer}(α=${p.alpha})` : "(正常基片)"} max|Z|={p.measured_max_abs_z}σ
              </span>
            ))}
          </div>
          <div className="space-y-1 border-t border-slate-100 dark:border-slate-800 pt-1.5">
            {refs.map((r) => (
              <div key={r.layer} className="flex flex-wrap items-center justify-between gap-1 text-[10px]">
                <span className="text-slate-700 dark:text-slate-300">
                  <strong>{r.layer}</strong>：{r.name}
                </span>
                <a
                  href={r.url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-indigo-600 dark:text-indigo-400 hover:underline inline-flex items-center gap-0.5 font-mono"
                >
                  <span>来源链接</span>
                  <ExternalLink className="w-2.5 h-2.5" />
                </a>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export default function ArbitrationSwimlane({
  incidentId = null,
  swimlaneEvents,
  arbitration,
  blastRadius,
  schedule,
  hitlStatus,
  approvalReceipt = null,
  simGrade = null,
  simGradeError = "",
  simGradeLoading = false,
  onRetrySimGrade = null,
  streaming,
  stageMessage,
  errorMsg,
  isDark,
  scenarios,
  forceWelcome = false,
  onQuickDemoLaunch,
  onGoToActionStage,
  onJumpToYms,
  onJumpToFdc,
  onOpenKnowledge = null,
  onOpenLedger = null,
  pendingCount = 0,
  hasNextPending = false,
  onOpenNextPending = null,
}) {
  const bottomRef = useRef(null);
  const topRef = useRef(null);
  const copyTimerRef = useRef(null);
  const [showRawTrace, setShowRawTrace] = useState(false);
  const [linkCopied, setLinkCopied] = useState(false);
  const events = Array.isArray(swimlaneEvents) ? swimlaneEvents : [];

  useEffect(() => {
    setLinkCopied(false);
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, [incidentId]);

  const handleCopyIncidentLink = async () => {
    if (!incidentId || typeof window === "undefined") return;
    const shareUrl = new URL(window.location.href);
    shareUrl.searchParams.delete("module");
    shareUrl.searchParams.delete("tab");
    shareUrl.searchParams.delete("scenario_id");
    shareUrl.searchParams.delete("lot_id");
    shareUrl.searchParams.delete("wafer_id");
    shareUrl.searchParams.delete("from");
    shareUrl.searchParams.set("incident_id", incidentId);
    const text = shareUrl.toString();

    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch {
      ok = false;
    }
    if (!ok) {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand("copy");
        document.body.removeChild(ta);
      } catch {
        ok = false;
      }
    }
    if (ok) {
      setLinkCopied(true);
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
      copyTimerRef.current = setTimeout(() => setLinkCopied(false), 2200);
    }
  };

  const cardEvents = useMemo(
    () => events.filter((ev) => ev.event === "agent_report" || ev.event === "conflict_detected"),
    [events]
  );

  // Auto-collapse verbose raw cards once final arbitration arrives and scroll top into view
  const prevHasArbRef = useRef(Boolean(arbitration));
  useEffect(() => {
    const hasArb = Boolean(arbitration);
    if (hasArb && !prevHasArbRef.current) {
      setShowRawTrace(false);
      if (topRef.current) {
        topRef.current.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    }
    prevHasArbRef.current = hasArb;
  }, [arbitration]);

  useEffect(() => {
    if (streaming && !arbitration && bottomRef.current) {
      bottomRef.current.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }, [cardEvents.length, arbitration, streaming]);

  // Extract the single best YMS & FDC artifacts for wide Stage 2 visual proof panel
  const { primaryYmsArtifact, primaryFdcArtifact, falsifiedFdcSummary, conflictEvent } = useMemo(() => {
    const ymsCards = cardEvents.filter((e) => e.event === "agent_report" && e.agent_id === "yms-agent");
    const fdcCards = cardEvents.filter((e) => e.event === "agent_report" && e.agent_id === "fdc-agent");
    const conf = cardEvents.find((e) => e.event === "conflict_detected") || null;

    const latestYms = ymsCards.length > 0 ? ymsCards[ymsCards.length - 1].artifact : null;
    const rootTool = arbitration?.primary_root?.tool_id;
    const rootChamber = arbitration?.primary_root?.chamber_id;
    const rootKey = rootTool && rootChamber ? `${rootTool}:${rootChamber}` : "";

    let matchedFdc = null;
    if (rootKey) {
      for (let i = fdcCards.length - 1; i >= 0; i--) {
        const art = fdcCards[i].artifact || {};
        const key = fdcCards[i].target || [art.tool_id, art.chamber_id].filter(Boolean).join(":");
        if (key === rootKey) {
          matchedFdc = art;
          break;
        }
      }
    }
    if (!matchedFdc) {
      const anomalyFdc = [...fdcCards].reverse().find((c) => c.artifact?.is_anomaly);
      matchedFdc = anomalyFdc?.artifact || (fdcCards.length > 0 ? fdcCards[fdcCards.length - 1].artifact : null);
    }

    let falsifiedFdc = null;
    const falsifiedFirst = Array.isArray(arbitration?.falsified_suspects)
      ? arbitration.falsified_suspects[0]
      : null;
    const falsifiedKey = formatChamberShort(falsifiedFirst);
    if (falsifiedKey) {
      const found = fdcCards.find((c) => {
        const art = c.artifact || {};
        const key = c.target || [art.tool_id, art.chamber_id].filter(Boolean).join(":");
        return key.toUpperCase() === falsifiedKey.toUpperCase();
      });
      if (found?.artifact) {
        falsifiedFdc = {
          chamber: falsifiedKey,
          maxAbsZ: found.artifact.max_abs_z != null ? Number(found.artifact.max_abs_z) : null,
          isAnomaly: Boolean(found.artifact.is_anomaly),
        };
      }
    }

    return {
      primaryYmsArtifact: latestYms,
      primaryFdcArtifact: matchedFdc,
      falsifiedFdcSummary: falsifiedFdc,
      conflictEvent: conf,
    };
  }, [cardEvents, arbitration]);

  const showWelcome = forceWelcome || (cardEvents.length === 0 && !arbitration && !streaming);
  const showExecutiveFirst = Boolean(arbitration) && !forceWelcome;
  const fdcChamberLabel = primaryFdcArtifact
    ? [primaryFdcArtifact.tool_id, primaryFdcArtifact.chamber_id].filter(Boolean).join(":")
    : arbitration?.primary_root?.tool_id && arbitration?.primary_root?.chamber_id
    ? `${arbitration.primary_root.tool_id}:${arbitration.primary_root.chamber_id}`
    : "";
  const fdcSparklines = Array.isArray(primaryFdcArtifact?.sparklines) ? primaryFdcArtifact.sparklines : [];
  const affectedLots = blastRadius?.affected_lot_count ?? (blastRadius?.hold_lots || []).length ?? 0;
  const rescuedWafers = Number(schedule?.kpis?.q_time_rescued_wafers ?? 0);
  const isFastPass = arbitration?.status === "fast_pass_normal";
  const isEscalated = arbitration?.status === "escalated_human_council";
  const stage2YmsDegraded = Boolean(arbitration?.yms_degraded);
  const stage2FdcDegraded = Boolean(arbitration?.fdc_degraded);
  const isStage2BlockingDegraded =
    arbitration?.status === "resolved" &&
    (stage2FdcDegraded || arbitration?.allow_auto_quarantine === false);
  const isStage2DegradedOrEscalated = isEscalated || isStage2BlockingDegraded;
  const hasEtchDispatchGantt =
    Boolean(schedule?.quarantined_chamber) && !isFastPass && !isEscalated;
  const isStage2ScheduleInfeasible = Boolean(
    schedule &&
      (schedule.ok === false || String(schedule.solver_status || "").toUpperCase() === "INFEASIBLE")
  );

  return (
    <section className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden">
      {/* Header */}
      <div className="px-3.5 py-2.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="w-5 h-5 rounded-full bg-indigo-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
            {showWelcome ? "1" : "2"}
          </span>
          <GitCompare className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
          <h2 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100 truncate">
            {showWelcome ? "异常接入与场景导览" : "破案与仲裁结论（多 Agent 交叉核验）"}
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {showExecutiveFirst && incidentId && (
            <button
              type="button"
              onClick={handleCopyIncidentLink}
              title={`复制工单 ${incidentId} 直达深链，方便分享复现现场`}
              className={`min-h-[34px] sm:min-h-0 px-2.5 sm:px-2 py-1.5 sm:py-0.5 rounded border text-[11px] font-semibold inline-flex items-center gap-1 transition ${
                linkCopied
                  ? "border-emerald-300 dark:border-emerald-500/50 bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                  : "border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200"
              }`}
            >
              {linkCopied ? (
                <>
                  <Check className="w-3 h-3 shrink-0" />
                  <span>已复制链接</span>
                </>
              ) : (
                <>
                  <Copy className="w-3 h-3 shrink-0" />
                  <span>复制工单链接</span>
                </>
              )}
            </button>
          )}
          {showExecutiveFirst && cardEvents.length > 0 && (
            <button
              type="button"
              onClick={() => setShowRawTrace((v) => !v)}
              className="min-h-[34px] sm:min-h-0 px-2.5 sm:px-2 py-1.5 sm:py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-[11px] font-semibold transition"
            >
              {showRawTrace ? "收起过程明细" : `展开全过程 (${cardEvents.length})`}
            </button>
          )}
          {showExecutiveFirst && !isFastPass && onGoToActionStage && (
            <button
              type="button"
              onClick={onGoToActionStage}
              className={`min-h-[34px] sm:min-h-0 px-2.5 py-1.5 sm:py-0.5 rounded-md border text-[11px] font-semibold inline-flex items-center gap-1 transition ${
                isStage2DegradedOrEscalated
                  ? "border-amber-300 dark:border-amber-500/45 bg-amber-50/80 hover:bg-amber-100 dark:bg-amber-500/15 dark:hover:bg-amber-500/25 text-amber-800 dark:text-amber-200"
                  : isStage2ScheduleInfeasible
                  ? "border-rose-300 dark:border-rose-500/45 bg-rose-50/80 hover:bg-rose-100 dark:bg-rose-500/15 dark:hover:bg-rose-500/25 text-rose-800 dark:text-rose-200"
                  : "border-emerald-300 dark:border-emerald-500/45 bg-emerald-50/80 hover:bg-emerald-100 dark:bg-emerald-500/15 dark:hover:bg-emerald-500/25 text-emerald-800 dark:text-emerald-200"
              }`}
            >
              <span>
                {hitlStatus === "approved"
                  ? "查看签发回执"
                  : hitlStatus === "rejected"
                  ? "查看驳回记录"
                  : isEscalated
                  ? "查看人工会诊"
                  : isStage2BlockingDegraded
                  ? "查看降级处置"
                  : isStage2ScheduleInfeasible
                  ? "调整约束重算"
                  : "直达止损签批"}
              </span>
              <ArrowRight className="w-3 h-3" />
            </button>
          )}
        </div>
      </div>

      {/* Stage Body */}
      <div className="flex-1 overflow-y-auto p-3.5 space-y-3 min-h-[280px] lg:min-h-0">
        <div ref={topRef} />
        {errorMsg && (
          <div className="p-3 rounded-xl border border-rose-300 dark:border-rose-500/50 bg-rose-50 dark:bg-rose-950/50 text-rose-800 dark:text-rose-200 text-xs flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-rose-600 dark:text-rose-400 shrink-0 mt-0.5" />
            <div className="break-words">{errorMsg}</div>
          </div>
        )}

        {/* Stage 1: Welcome / Trigger Overview (always visible even after stream abort/error) */}
        {showWelcome && (
          <div
            className={`${
              errorMsg ? "py-4" : "h-full"
            } flex flex-col items-center justify-center text-center p-4 sm:p-6 space-y-4 text-slate-500 dark:text-slate-400`}
          >
            <div className="w-12 h-12 rounded-2xl bg-indigo-50 dark:bg-indigo-500/15 border border-indigo-200 dark:border-indigo-500/30 flex items-center justify-center text-indigo-600 dark:text-indigo-300">
              <Scale className="w-6 h-6" />
            </div>
            <div className="space-y-1.5 max-w-xl">
              <div className="text-sm sm:text-base font-extrabold text-slate-900 dark:text-slate-100">
                3 步体验半导体多 Agent 协同破案与运筹止损
              </div>
              <p className="text-xs leading-relaxed">
                选择下方任一典型冲突案例，亲眼看系统如何「① 接入良率异常 → ② YMS 与 FDC 交叉核验并仲裁真凶 → ③ 查过去账扣留污染货 + 排未来账重排 20 批货 + 人工签批」。
              </p>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 w-full max-w-2xl text-left pt-1">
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
                    className="p-3 rounded-xl bg-slate-50 hover:bg-indigo-50/70 dark:bg-slate-950 dark:hover:bg-indigo-500/10 border border-slate-200 hover:border-indigo-400 dark:border-slate-800 dark:hover:border-indigo-500/50 transition text-left space-y-1.5 disabled:opacity-50"
                  >
                    <div className="flex items-center justify-between gap-1.5">
                      <span className={`text-xs font-bold ${card.tagCls}`}>{card.tag}</span>
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-indigo-100/80 dark:bg-indigo-500/20 text-indigo-700 dark:text-indigo-300 font-bold shrink-0">
                        {launchId} ▸
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-600 dark:text-slate-400 leading-relaxed">
                      {card.desc}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Stage 2: Spacious Wide-Screen Verdict + Visual Proof Split */}
        {showExecutiveFirst && (
          <div className="space-y-3">
            <div className="grid grid-cols-1 xl:grid-cols-12 gap-3.5 items-start">
              {/* Left 7/12: Core Verdict + 3-Step Conflict Story + Collapsed Drawers */}
              <div className="xl:col-span-7 space-y-3 min-w-0">
                <ArbitrationDecisionCard
                  decision={arbitration}
                  primaryYmsArtifact={null}
                  primaryFdcArtifact={null}
                  conflictEvent={conflictEvent}
                  cardEvents={cardEvents}
                  isDark={isDark}
                  onJumpToYms={onJumpToYms}
                  onJumpToFdc={onJumpToFdc}
                />

                {simGrade && <SimBlindGradeCard simGrade={simGrade} />}

                {!simGrade && simGradeError && (
                  <div className="rounded-xl border border-amber-300 dark:border-amber-500/45 bg-amber-50/80 dark:bg-amber-950/30 p-2.5 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-900 dark:text-amber-200">
                    <div className="flex items-center gap-1.5 min-w-0">
                      <AlertTriangle className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400 shrink-0" />
                      <span className="break-words">{simGradeError}</span>
                    </div>
                    {onRetrySimGrade && (
                      <button
                        type="button"
                        disabled={simGradeLoading}
                        onClick={onRetrySimGrade}
                        className="px-2 py-0.5 rounded border border-amber-400 dark:border-amber-500/50 bg-white dark:bg-slate-900 hover:bg-amber-100 dark:hover:bg-amber-900/40 text-amber-800 dark:text-amber-200 text-[11px] font-semibold shrink-0 disabled:opacity-50"
                      >
                        {simGradeLoading ? "对账中..." : "重试对账"}
                      </button>
                    )}
                  </div>
                )}
              </div>

              {/* Right 5/12: Spacious YMS Wafer + FDC Physical Proof Cards + Next-Step Primary CTA */}
              <div className="xl:col-span-5 space-y-3 min-w-0">
                {primaryYmsArtifact && (
                  <div className="rounded-xl border border-indigo-200/90 dark:border-indigo-500/35 bg-slate-50/70 dark:bg-slate-950/70 p-3 space-y-2.5">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 text-xs font-bold text-indigo-800 dark:text-indigo-200">
                        <Cpu className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
                        <span>YMS 晶圆视觉与统计实证</span>
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          onJumpToYms?.({
                            lotId: primaryYmsArtifact.lot_id,
                            waferId: primaryYmsArtifact.wafer_id,
                          })
                        }
                        className="min-h-[32px] sm:min-h-0 px-2.5 sm:px-2 py-1 sm:py-0.5 rounded border border-indigo-300 dark:border-indigo-500/40 bg-white dark:bg-slate-900 hover:bg-indigo-50 dark:hover:bg-slate-800 text-indigo-700 dark:text-indigo-200 text-[11px] font-semibold inline-flex items-center gap-1 shrink-0 transition"
                      >
                        <span>YMS 深挖</span>
                        <ExternalLink className="w-3 h-3" />
                      </button>
                    </div>
                    <div className="flex items-center gap-3">
                      <WaferSnapshotCanvas snapshot={primaryYmsArtifact.wafer_snapshot} isDark={isDark} />
                      <div className="min-w-0 flex-1 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`px-2 py-0.5 rounded text-xs font-bold ${
                              primaryYmsArtifact.status === "yms_unreachable" ||
                              primaryYmsArtifact.vision_route === "degraded_unreachable"
                                ? "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
                                : primaryYmsArtifact.status === "normal" ||
                                  primaryYmsArtifact.defect_pattern === "none"
                                ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
                                : "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200"
                            }`}
                          >
                            {primaryYmsArtifact.status === "yms_unreachable" ||
                            primaryYmsArtifact.vision_route === "degraded_unreachable"
                              ? "YMS 离线（安全降级）"
                              : formatDefectPattern(primaryYmsArtifact.defect_pattern)}
                          </span>
                          {primaryYmsArtifact.secondary_pattern && (
                            <span className="px-2 py-0.5 rounded bg-purple-100 text-purple-800 dark:bg-purple-500/20 dark:text-purple-200 text-xs font-bold">
                              + {formatDefectPattern(primaryYmsArtifact.secondary_pattern)}
                            </span>
                          )}
                          {primaryYmsArtifact.is_composite && !primaryYmsArtifact.secondary_pattern && (
                            <span className="px-1.5 py-0.5 rounded bg-purple-600 text-white text-[10px] font-bold">
                              复合双源
                            </span>
                          )}
                          {primaryYmsArtifact.yield_pct != null && (
                            <span className="px-2 py-0.5 rounded bg-amber-100/80 dark:bg-amber-500/20 text-amber-900 dark:text-amber-200 font-mono text-xs font-bold">
                              良率 {Number(primaryYmsArtifact.yield_pct).toFixed(1)}%
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] font-mono text-slate-600 dark:text-slate-400 truncate">
                          批次 {primaryYmsArtifact.lot_id || "-"} · {primaryYmsArtifact.wafer_id || "-"}
                        </div>
                        {(describeWaferVisualAnchor({ ymsArtifact: primaryYmsArtifact, arbitration }) ||
                          formatYmsProofSummary(primaryYmsArtifact)) && (
                          <p className="text-[11px] text-slate-700 dark:text-slate-200 leading-relaxed">
                            {describeWaferVisualAnchor({ ymsArtifact: primaryYmsArtifact, arbitration }) ||
                              formatYmsProofSummary(primaryYmsArtifact)}
                          </p>
                        )}
                      </div>
                    </div>
                  </div>
                )}

                {primaryFdcArtifact && (() => {
                  const fdcSubRaw = String(primaryFdcArtifact.primary_subsystem || "").trim();
                  const fdcSubNorm = fdcSubRaw.toLowerCase();
                  const fdcUnreachable =
                    primaryFdcArtifact.status === "fdc_unreachable" ||
                    fdcSubNorm === "fdc_service_unreachable";
                  const fdcSubLabel = formatSubsystemLabel(
                    fdcSubRaw,
                    fdcUnreachable ? "FDC 探针离线（安全降级）" : "全通道平稳"
                  );
                  const fdcSubPlain = formatSubsystemPlain(fdcSubRaw);
                  const fdcMaxZ =
                    primaryFdcArtifact.max_abs_z != null ? Number(primaryFdcArtifact.max_abs_z) : null;
                  const cType = String(conflictEvent?.conflict_type || "").toUpperCase();
                  const fdcThresholdSigma =
                    primaryFdcArtifact.z_threshold_used != null &&
                    Number(primaryFdcArtifact.z_threshold_used) > 0
                      ? Number(primaryFdcArtifact.z_threshold_used)
                      : (cType === "CONFLICT_B_SUBTHRESHOLD" || cType === "CONFLICT_C_COMPOSITE") &&
                        Boolean(primaryFdcArtifact.is_anomaly) &&
                        fdcMaxZ != null &&
                        fdcMaxZ < 5.5
                      ? 3.5
                      : 5.5;
                  const threshLabel = fdcThresholdSigma < 5 ? `${fdcThresholdSigma}σ 细查线` : `${fdcThresholdSigma}σ 异常线`;
                  const showFalsifiedContrast =
                    Boolean(falsifiedFdcSummary) &&
                    falsifiedFdcSummary.chamber.toUpperCase() !== String(fdcChamberLabel || "").toUpperCase() &&
                    !fdcUnreachable;
                  const fdcReadingNote = fdcUnreachable
                    ? "看图结论：该腔室 FDC 探针当前离线，无实时物理曲线，系统已按红线暂缓自动停腔。"
                    : primaryFdcArtifact.is_anomaly
                    ? `看图结论：红线尖峰冲出 ±2σ 正常绿带并越过 ${threshLabel}${
                        fdcMaxZ != null ? `（峰值 ${fdcMaxZ.toFixed(2)}σ）` : ""
                      }，实证${fdcSubPlain ? `「${fdcSubPlain}」` : "该腔室"}存在真实物理异常。`
                    : `看图结论：实测曲线全程贴近 ±2σ 正常绿带${
                        fdcMaxZ != null ? `（峰值仅 ${fdcMaxZ.toFixed(2)}σ，远低于 ${threshLabel}）` : ""
                      }，证实该腔室物理运行平稳、无异常。`;
                  return (
                  <div
                    className={`rounded-xl border bg-slate-50/70 dark:bg-slate-950/70 p-3 space-y-2 ${
                      fdcUnreachable
                        ? "border-amber-300 dark:border-amber-500/45"
                        : "border-sky-200/90 dark:border-sky-500/35"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div
                        className={`flex items-center gap-1.5 text-xs font-bold min-w-0 ${
                          fdcUnreachable
                            ? "text-amber-800 dark:text-amber-200"
                            : "text-sky-800 dark:text-sky-200"
                        }`}
                      >
                        <Waves
                          className={`w-4 h-4 shrink-0 ${
                            fdcUnreachable
                              ? "text-amber-600 dark:text-amber-400"
                              : "text-sky-600 dark:text-sky-400"
                          }`}
                        />
                        <span className="truncate">
                          {fdcUnreachable ? "FDC 探针不可达（安全降级）" : "FDC 物理波形实证"} ·{" "}
                          <span className="font-mono">{fdcChamberLabel || "主腔室"}</span>
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() =>
                          onJumpToFdc?.({
                            fdcWaferId: primaryFdcArtifact.wafer_id,
                            chamber: fdcChamberLabel,
                          })
                        }
                        className="min-h-[32px] sm:min-h-0 px-2.5 sm:px-2 py-1 sm:py-0.5 rounded border border-sky-300 dark:border-sky-500/40 bg-white dark:bg-slate-900 hover:bg-sky-50 dark:hover:bg-slate-800 text-sky-700 dark:text-sky-200 text-[11px] font-semibold inline-flex items-center gap-1 shrink-0 transition"
                      >
                        <span>FDC 波形</span>
                        <ExternalLink className="w-3 h-3" />
                      </button>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
                      <span
                        className={`px-2 py-0.5 rounded font-bold ${
                          fdcUnreachable
                            ? "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
                            : primaryFdcArtifact.is_anomaly
                            ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200"
                            : "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
                        }`}
                      >
                        {fdcUnreachable
                          ? "探针离线 · 峰值 max|Z| = --"
                          : fdcMaxZ != null
                          ? primaryFdcArtifact.is_anomaly
                            ? `峰值 ${fdcMaxZ.toFixed(2)}σ（已破 ${threshLabel}）`
                            : `峰值 ${fdcMaxZ.toFixed(2)}σ（低于 ${threshLabel} · 平稳）`
                          : "峰值 max|Z| = --"}
                      </span>
                      <span className="text-slate-600 dark:text-slate-400">
                        子系统：{fdcSubLabel}
                      </span>
                    </div>
                    {showFalsifiedContrast && (
                      <div className="px-2 py-1.5 rounded-lg bg-white/90 dark:bg-slate-900/90 border border-slate-200/90 dark:border-slate-800 text-[10px] flex flex-wrap items-center gap-x-2 gap-y-1">
                        <span className="inline-flex items-center gap-1 text-emerald-700 dark:text-emerald-300 font-semibold">
                          <span>免停好腔</span>
                          <span className="font-mono font-bold">{falsifiedFdcSummary.chamber}</span>
                          <span className="font-mono">
                            ({falsifiedFdcSummary.maxAbsZ != null ? `${falsifiedFdcSummary.maxAbsZ.toFixed(2)}σ` : "平稳"} 未越线)
                          </span>
                        </span>
                        <span className="text-slate-400 font-mono">vs</span>
                        <span className="inline-flex items-center gap-1 text-rose-700 dark:text-rose-300 font-semibold">
                          <span>锁定真凶</span>
                          <span className="font-mono font-bold">{fdcChamberLabel}</span>
                          <span className="font-mono">
                            ({fdcMaxZ != null ? `${fdcMaxZ.toFixed(2)}σ` : "异常"} 越线实锤)
                          </span>
                        </span>
                      </div>
                    )}
                    {fdcSparklines.length > 0 ? (
                      <div className="space-y-1.5">
                        {fdcSparklines.slice(0, 2).map((sp, idx) => (
                          <FdcSparklineSvg
                            key={`${sp.name || "sp"}-${idx}`}
                            sparkline={sp}
                            isAnomaly={Boolean(primaryFdcArtifact.is_anomaly)}
                            thresholdSigma={fdcThresholdSigma}
                          />
                        ))}
                      </div>
                    ) : null}
                    <p className="text-[11px] text-slate-700 dark:text-slate-200 leading-relaxed">
                      {fdcReadingNote}
                    </p>
                  </div>
                  );
                })()}

                {/* Non-Etch Cross-Process Proof Card (e.g., CMP-01:PLATEN-2, CVD-02:CH-A, SCAN-04:STAGE-1) */}
                {(() => {
                  const isNonEtchEntity = (ent) => {
                    if (!ent || typeof ent !== "object") return false;
                    const st = String(ent.step_id || "").toUpperCase();
                    const tl = String(ent.tool_id || "").toUpperCase();
                    return Boolean(st || tl) && !st.startsWith("ETCH") && !tl.startsWith("ETCH");
                  };
                  const nonEtchTargets = [];
                  if (arbitration?.status === "resolved") {
                    if (isNonEtchEntity(arbitration.primary_root)) {
                      nonEtchTargets.push({ entity: arbitration.primary_root, role: "主根因" });
                    }
                    const secs = Array.isArray(arbitration.secondary_roots) ? arbitration.secondary_roots : [];
                    secs.forEach((sr) => {
                      if (isNonEtchEntity(sr)) nonEtchTargets.push({ entity: sr, role: "次生根因" });
                    });
                  }
                  if (nonEtchTargets.length === 0) return null;

                  const processNameOf = (ent) => {
                    const s = `${ent?.step_id || ""} ${ent?.tool_id || ""}`.toUpperCase();
                    if (s.includes("CMP")) return "研磨 CMP";
                    if (s.includes("CVD")) return "薄膜 CVD";
                    if (s.includes("LITHO") || s.includes("SCAN")) return "光刻 LITHO";
                    return "跨工序";
                  };

                  return nonEtchTargets.map(({ entity, role }) => {
                    const key = formatChamberShort(entity);
                    const ev = extractSuspectEvidence(cardEvents, key);
                    const procName = processNameOf(entity);
                    const patRaw =
                      role === "次生根因" && primaryYmsArtifact?.secondary_pattern
                        ? primaryYmsArtifact.secondary_pattern
                        : primaryYmsArtifact?.defect_pattern;
                    const patPlain = patRaw ? formatDefectPlain(patRaw) : "对应晶圆缺陷";
                    const proofPieces = [`图上「${patPlain}」形态`];
                    if (ev?.coveragePct) proofPieces.push(`${ev.coveragePct} 异常片流经共性`);
                    if (ev?.pmReason) {
                      proofPieces.push(ev.runHours ? `${ev.runHours} ${ev.pmReason}保养记录` : `${ev.pmReason}保养记录`);
                    } else if (ev?.watNote) {
                      proofPieces.push(`电性异常（${ev.watNote}）`);
                    }

                    return (
                      <div
                        key={`${role}-${key}`}
                        className="rounded-xl border border-purple-200/90 dark:border-purple-500/35 bg-purple-50/45 dark:bg-purple-950/20 p-3 space-y-2"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-1.5 text-xs font-bold text-purple-900 dark:text-purple-200 min-w-0">
                            <Layers className="w-4 h-4 text-purple-600 dark:text-purple-400 shrink-0" />
                            <span className="truncate">
                              跨工序统计与保养实证 · <span className="font-mono">{key}</span>
                            </span>
                          </div>
                          <span className="px-1.5 py-0.5 rounded bg-purple-200/80 dark:bg-purple-500/30 text-purple-900 dark:text-purple-200 text-[10px] font-bold shrink-0">
                            {procName} · {role}
                          </span>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
                          {ev?.coveragePct && (
                            <span className="px-2 py-0.5 rounded bg-purple-100 dark:bg-purple-500/20 text-purple-900 dark:text-purple-200 font-bold">
                              异常片流经 {ev.coveragePct}
                            </span>
                          )}
                          {ev?.yieldDeltaPct && (
                            <span className="px-2 py-0.5 rounded bg-rose-100 dark:bg-rose-500/20 text-rose-800 dark:text-rose-200 font-bold">
                              良率变化 {ev.yieldDeltaPct}
                            </span>
                          )}
                          {(ev?.pmReason || ev?.runHours) && (
                            <span className="px-2 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-900 dark:text-amber-200 font-bold">
                              {[ev.runHours ? `运行 ${ev.runHours}` : "", ev.pmReason].filter(Boolean).join(" · ")}
                            </span>
                          )}
                          {ev?.watNote && (
                            <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-semibold">
                              电性：{ev.watNote}
                            </span>
                          )}
                        </div>
                        <p className="text-[11px] text-slate-700 dark:text-slate-200 leading-relaxed">
                          看图结论：{procName}工序无刻蚀 FDC 波形，由「{proofPieces.join(" + ")}」交叉锁定
                          {role === "次生根因" ? "，需与刻蚀主根因联合围堵。" : "，确认无需误停刻蚀腔。"}
                        </p>
                      </div>
                    );
                  });
                })()}

                {/* Next-Step Prominent Primary CTA Card (Guides Stage 2 -> Stage 3 OR Shows Finalized Closure) */}
                {(() => {
                  const isStage2Approved = hitlStatus === "approved";
                  const isStage2Rejected = hitlStatus === "rejected";
                  const stage2OrderId =
                    approvalReceipt?.committed_order?.order_id ||
                    approvalReceipt?.committed_order?.disposition_id ||
                    approvalReceipt?.committed_order?.audit_id ||
                    (incidentId ? `ORD-${incidentId}` : "ORD-LOCKED");
                  const stage2CaseId = approvalReceipt?.case_memory_id || "";
                  const isStage2SandboxIsolated = Boolean(approvalReceipt?.sandbox_isolated);
                  const stage2PitfallId =
                    approvalReceipt?.pitfall_id || (isStage2SandboxIsolated ? "" : "PITFALL-LOGGED");
                  const isStage2SandboxRejected =
                    isStage2Rejected && isStage2SandboxIsolated && !stage2PitfallId;

                  if (isStage2Approved || isStage2Rejected) {
                    return (
                      <div
                        className={`rounded-xl border-2 p-3 space-y-2 ${
                          isStage2Approved
                            ? "border-emerald-500/80 dark:border-emerald-500/60 bg-emerald-50/90 dark:bg-emerald-950/40"
                            : "border-rose-400 dark:border-rose-500/60 bg-rose-50/90 dark:bg-rose-950/40"
                        }`}
                      >
                        <div
                          className={`flex items-center gap-1.5 text-xs font-extrabold ${
                            isStage2Approved
                              ? "text-emerald-950 dark:text-emerald-100"
                              : "text-rose-950 dark:text-rose-100"
                          }`}
                        >
                          {isStage2Approved ? (
                            <CheckCircle2 className="w-4 h-4 text-emerald-700 dark:text-emerald-400 shrink-0" />
                          ) : (
                            <XCircle className="w-4 h-4 text-rose-700 dark:text-rose-400 shrink-0" />
                          )}
                          <span>
                            {isStage2Approved
                              ? `本工单已签发闭环（单号 ${stage2OrderId}）`
                              : isStage2SandboxRejected
                              ? "本仿真工单已驳回归档（沙箱隔离）"
                              : `本工单已驳回并写入避坑飞轮库（${stage2PitfallId}）`}
                          </span>
                        </div>
                        <p
                          className={`text-[11px] leading-relaxed ${
                            isStage2Approved
                              ? "text-emerald-900/90 dark:text-emerald-200/90"
                              : "text-rose-900/90 dark:text-rose-200/90"
                          }`}
                        >
                          {isStage2Approved
                            ? `MES 围堵与排产指令已生效：过去账已扣留 ${affectedLots} 批${
                                hasEtchDispatchGantt
                                  ? rescuedWafers > 0
                                    ? `，未来账 6 腔重排已锁定（救回 ${rescuedWafers} 片）`
                                    : "，未来账 6 腔重排已锁定"
                                  : "，刻蚀 6 腔零误停保护生效"
                              }${stage2CaseId ? `，已沉淀长期案例 ${stage2CaseId}` : ""}。`
                            : isStage2SandboxRejected
                            ? "原仿真处置草案已拦截作废且未下发 MES；因属沙箱演练工单，本次驳回已隔离归档，未写入正式避坑检索库与坏例评估集。"
                            : "原处置草案已拦截作废且未下发 MES；该案例已同步回写避坑检索库与坏例评估集，避免同类误判复发。"}
                        </p>
                        <div className="flex flex-col sm:flex-row gap-1.5">
                          <button
                            type="button"
                            onClick={() => onGoToActionStage?.()}
                            className={`flex-1 min-h-[38px] sm:min-h-0 py-2 px-3 rounded-lg text-white text-xs font-bold inline-flex items-center justify-center gap-1.5 shadow-sm transition ${
                              isStage2Approved
                                ? "bg-emerald-700 hover:bg-emerald-600 dark:hover:bg-emerald-600"
                                : "bg-rose-700 hover:bg-rose-600 dark:hover:bg-rose-600"
                            }`}
                          >
                            <span>
                              {isStage2Approved ? "查看签发回执与锁定排程 →" : "查看驳回审计记录 →"}
                            </span>
                          </button>
                          {onOpenLedger && (
                            <button
                              type="button"
                              onClick={onOpenLedger}
                              className={`min-h-[38px] sm:min-h-0 py-2 px-2.5 rounded-lg border text-xs font-bold inline-flex items-center justify-center gap-1 transition ${
                                isStage2Approved
                                  ? "border-emerald-400 dark:border-emerald-500/60 bg-white hover:bg-emerald-100 dark:bg-slate-900 dark:hover:bg-emerald-900/40 text-emerald-900 dark:text-emerald-100"
                                  : "border-rose-400 dark:border-rose-500/60 bg-white hover:bg-rose-100 dark:bg-slate-900 dark:hover:bg-rose-900/40 text-rose-900 dark:text-rose-100"
                              }`}
                            >
                              <span>去台账复盘</span>
                              <ArrowRight className="w-3 h-3" />
                            </button>
                          )}
                          {onOpenKnowledge && (
                            <button
                              type="button"
                              onClick={onOpenKnowledge}
                              className={`min-h-[38px] sm:min-h-0 py-2 px-2.5 rounded-lg border text-xs font-bold inline-flex items-center justify-center gap-1 transition ${
                                isStage2Approved
                                  ? "border-emerald-400 dark:border-emerald-500/60 bg-white hover:bg-emerald-100 dark:bg-slate-900 dark:hover:bg-emerald-900/40 text-emerald-900 dark:text-emerald-100"
                                  : "border-rose-400 dark:border-rose-500/60 bg-white hover:bg-rose-100 dark:bg-slate-900 dark:hover:bg-rose-900/40 text-rose-900 dark:text-rose-100"
                              }`}
                            >
                              <span>知识库核验</span>
                              <ExternalLink className="w-3 h-3" />
                            </button>
                          )}
                        </div>
                        {pendingCount > 0 && hasNextPending && onOpenNextPending && (
                          <button
                            type="button"
                            disabled={streaming}
                            onClick={() => onOpenNextPending()}
                            className="w-full min-h-[34px] sm:min-h-0 py-1.5 px-2.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white/85 hover:bg-indigo-50 dark:bg-slate-900/80 dark:hover:bg-slate-800 text-slate-800 dark:text-slate-100 text-[11px] font-bold inline-flex items-center justify-center gap-1.5 transition disabled:opacity-50"
                          >
                            <span>处理下一待签批 →</span>
                            <span className="px-1.5 py-0.2 rounded-full bg-indigo-100 dark:bg-indigo-500/25 text-indigo-800 dark:text-indigo-200 font-mono text-[10px]">
                              剩 {pendingCount} 单
                            </span>
                          </button>
                        )}
                      </div>
                    );
                  }

                  const stage2ActionCardCls = isStage2DegradedOrEscalated
                    ? "border-amber-300 dark:border-amber-500/50 bg-amber-50/80 dark:bg-amber-950/30"
                    : isStage2ScheduleInfeasible
                    ? "border-rose-300 dark:border-rose-500/50 bg-rose-50/80 dark:bg-rose-950/30"
                    : "border-emerald-300 dark:border-emerald-500/50 bg-emerald-50/75 dark:bg-emerald-950/30";
                  const stage2ActionTitleCls = isStage2DegradedOrEscalated
                    ? "text-amber-950 dark:text-amber-100"
                    : isStage2ScheduleInfeasible
                    ? "text-rose-950 dark:text-rose-100"
                    : "text-emerald-950 dark:text-emerald-100";
                  const stage2ActionBodyCls = isStage2DegradedOrEscalated
                    ? "text-amber-900/90 dark:text-amber-200/90"
                    : isStage2ScheduleInfeasible
                    ? "text-rose-900/90 dark:text-rose-200/90"
                    : "text-emerald-900/90 dark:text-emerald-200/90";
                  const stage2ActionBtnCls = isStage2DegradedOrEscalated
                    ? "bg-amber-600 hover:bg-amber-500 dark:hover:bg-amber-500 text-white"
                    : isStage2ScheduleInfeasible
                    ? "bg-rose-600 hover:bg-rose-500 dark:hover:bg-rose-500 text-white"
                    : "bg-emerald-600 hover:bg-emerald-500 dark:hover:bg-emerald-500 text-white";
                  const stage2ActionTitle = isFastPass
                    ? "本批良率正常，已 0-Token 自动放行"
                    : isEscalated && (stage2YmsDegraded || stage2FdcDegraded)
                    ? "下游服务离线降级 · 严禁自动停腔，转人工会诊"
                    : isEscalated
                    ? "已触发诚实弃权保护 · 严禁自动停腔，转人工会诊"
                    : isStage2BlockingDegraded
                    ? `竞争腔 FDC 探针降级 · 暂缓自动停腔（过去账扣留 ${affectedLots} 批）`
                    : isStage2ScheduleInfeasible
                    ? "当前排程无可行解 (INFEASIBLE) · 请先放宽约束再签批"
                    : !hasEtchDispatchGantt
                    ? `已锁定非刻蚀真凶：过去账扣留 ${affectedLots} 批 · 刻蚀 6 腔免停`
                    : `已生成止损方案：过去账扣留 ${affectedLots} 批${rescuedWafers > 0 ? ` · 未来账救回 ${rescuedWafers} 片` : ""}`;
                  const stage2ActionBody = isFastPass
                    ? "无需停腔或扣留，可切换到典型冲突场景体验多 Agent 跨源证伪与 OR-Tools 重排。"
                    : isEscalated
                    ? "本工单已升级人工专家会诊，不生成 6 腔停机重排甘特图且禁止自动签发；进入下一画面核对预防性抽检清单，或登记避坑案例回写飞轮库。"
                    : isStage2BlockingDegraded
                    ? "因竞争刻蚀腔室 FDC 探针不可达，已触发安全门禁暂缓自动停腔（无 6 腔停机重排甘特图）；进入下一画面先核对「A. 过去账扣货清单」并待现场人工复核。"
                    : isStage2ScheduleInfeasible
                    ? "当前追改约束下有效排产为 0 批，禁止直接签发空排程；进入下一画面放宽左侧禁排或 PM 保养窗，重新求解可行方案后再签批。"
                    : !hasEtchDispatchGantt
                    ? "真凶位于非刻蚀工序，刻蚀集群 6 腔室维持满产无需停机重排；进入下一画面核对「A. 过去账扣货清单」并完成人工签批生效。"
                    : "进入下一画面同屏核对「A. 过去账扣货清单」与「B. 未来账改前 vs 改后 6 腔大甘特图」，确认后人工签批生效。";
                  const stage2ActionCtaText = isEscalated
                    ? "下一步：查看人工会诊与预防性扣留"
                    : isStage2BlockingDegraded
                    ? "下一步：查看扣留清单与降级保护"
                    : isStage2ScheduleInfeasible
                    ? "下一步：放宽约束并重算排程"
                    : "下一步：核对方案与签批 →";
                  return (
                    <div className={`rounded-xl border-2 p-3 space-y-2 ${stage2ActionCardCls}`}>
                      <div className={`text-xs font-extrabold ${stage2ActionTitleCls}`}>
                        {stage2ActionTitle}
                      </div>
                      <p className={`text-[11px] leading-relaxed ${stage2ActionBodyCls}`}>
                        {stage2ActionBody}
                      </p>
                      {isFastPass ? (
                        <button
                          type="button"
                          disabled={!onQuickDemoLaunch || streaming}
                          onClick={() => onQuickDemoLaunch?.("SCEN-10")}
                          className="w-full py-2 px-3 rounded-lg bg-indigo-600 hover:bg-indigo-500 dark:hover:bg-indigo-500 text-white text-xs font-bold inline-flex items-center justify-center gap-1.5 shadow-sm transition disabled:opacity-50"
                        >
                          <span>体验典型冲突案例 →</span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          onClick={() => onGoToActionStage?.()}
                          className={`w-full min-h-[42px] sm:min-h-0 py-2.5 px-3 rounded-lg text-xs font-bold inline-flex items-center justify-center gap-1.5 shadow-sm transition ${stage2ActionBtnCls}`}
                        >
                          <span>{stage2ActionCtaText}</span>
                          {!stage2ActionCtaText.endsWith("→") && <ArrowRight className="w-4 h-4" />}
                        </button>
                      )}
                    </div>
                  );
                })()}
              </div>
            </div>

            {/* Collapsible Multi-Round Raw Evidence Audit Drawer */}
            {cardEvents.length > 0 && (
              <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/60 overflow-hidden">
                <button
                  type="button"
                  onClick={() => setShowRawTrace((v) => !v)}
                  aria-expanded={showRawTrace}
                  className="w-full px-3 py-2 flex items-center justify-between gap-2 text-left text-xs font-bold text-slate-700 dark:text-slate-200 hover:bg-slate-100/80 dark:hover:bg-slate-900/70 transition"
                >
                  <span className="flex items-center gap-1.5 min-w-0">
                    {showRawTrace ? (
                      <ChevronDown className="w-4 h-4 text-indigo-500 shrink-0" />
                    ) : (
                      <ChevronRight className="w-4 h-4 text-indigo-500 shrink-0" />
                    )}
                    <span className="truncate">
                      多 Agent 多轮原始过程证据明细（R1 初查 → 冲突反查 → R2 复核 · 共 {cardEvents.length} 张）
                    </span>
                  </span>
                  <span className="text-[10px] font-semibold text-indigo-600 dark:text-indigo-400 shrink-0">
                    {showRawTrace ? "收起" : "点击展开"}
                  </span>
                </button>

                {showRawTrace && (
                  <div className="p-3 pt-1.5 grid grid-cols-1 xl:grid-cols-2 gap-2.5 border-t border-slate-200/80 dark:border-slate-800">
                    {cardEvents.map((ev, index) => {
                      const key = `${ev.event}-${ev.seq_id ?? index}-${ev.agent_id || ""}-${ev.round || ""}`;
                      if (ev.event === "conflict_detected") {
                        return (
                          <div key={key} className="xl:col-span-2">
                            <ConflictDetectedBanner eventItem={ev} />
                          </div>
                        );
                      }
                      if (ev.event === "agent_report") {
                        if (ev.agent_id === "fdc-agent") {
                          return <FdcReportCard key={key} eventItem={ev} isDark={isDark} onJumpToFdc={onJumpToFdc} />;
                        }
                        return <YmsReportCard key={key} eventItem={ev} isDark={isDark} onJumpToYms={onJumpToYms} />;
                      }
                      return null;
                    })}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* Live Streaming Trace BEFORE Arbitration Verdict Arrives */}
        {!showExecutiveFirst && !showWelcome && (
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-2.5">
            {cardEvents.map((ev, index) => {
              const key = `${ev.event}-${ev.seq_id ?? index}-${ev.agent_id || ""}-${ev.round || ""}`;
              if (ev.event === "conflict_detected") {
                return (
                  <div key={key} className="xl:col-span-2">
                    <ConflictDetectedBanner key={key} eventItem={ev} />
                  </div>
                );
              }
              if (ev.event === "agent_report") {
                if (ev.agent_id === "fdc-agent") {
                  return <FdcReportCard key={key} eventItem={ev} isDark={isDark} onJumpToFdc={onJumpToFdc} />;
                }
                return <YmsReportCard key={key} eventItem={ev} isDark={isDark} onJumpToYms={onJumpToYms} />;
              }
              return null;
            })}
          </div>
        )}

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
