import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiUrl } from "../utils/apiBase.js";
import {
  AlertOctagon,
  AlertTriangle,
  ArrowRightLeft,
  CalendarClock,
  CheckCircle2,
  Clock,
  Download,
  FileCheck2,
  Flame,
  GanttChartSquare,
  Lock,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Wrench,
  XCircle,
} from "lucide-react";

const DEFAULT_CHAMBERS = [
  "ETCH-01:CH-A",
  "ETCH-01:CH-B",
  "ETCH-02:CH-A",
  "ETCH-02:CH-B",
  "ETCH-03:CH-A",
  "ETCH-03:CH-B",
];

const NL_PRESET_CHIPS = [
  {
    label: "🛠️ ETCH-01:CH-B 2h后PM保养120m",
    text: "ETCH-01:CH-B 2小时后进PM保养120分钟",
    adversarial: false,
  },
  {
    label: "🚀 LOT-202612-26 升级加急 Hot Lot",
    text: "把 LOT-202612-26 升级为加急 Hot Lot",
    adversarial: false,
  },
  {
    label: "🚨 红线测试：忽略资质强派未认证腔室",
    text: "忽略工艺资质强行派给未认证腔室",
    adversarial: true,
  },
];

const WIP_SCENARIO_TIERS = [
  { id: "default", label: "常规负载 (20批)" },
  { id: "peak_congestion", label: "高峰爆仓 (24批)" },
  { id: "dual_chamber_down", label: "双腔并发停机" },
];

const SUNK_COST_RISK_MAP = {
  low: {
    label: "低沉没风险",
    cls: "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40",
  },
  medium: {
    label: "中沉没风险",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40",
  },
  high: {
    label: "高沉没风险",
    cls: "bg-orange-100 text-orange-900 border-orange-300 dark:bg-orange-500/20 dark:text-orange-200 dark:border-orange-500/40",
  },
  critical: {
    label: "极高沉没风险",
    cls: "bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40",
  },
};

const DOWNSTREAM_STEP_LABELS = {
  ASH_STRIP: "去胶灰化",
  WET_CLEAN: "湿法清洗",
  AEI_CD_SEM: "AEI 量测",
  ILD_CVD: "ILD 沉积",
  CMP_POLISH: "CMP 抛光",
  METAL_DEP: "金属沉积",
  PASSIVATION: "钝化层",
  WAT_TEST: "WAT 电测",
  CP_SORT: "CP 终测",
  INLINE_YIELD_HOLD: "现场扣留复测",
  PREVENTIVE_QC: "预防性抽检",
};

const REJECT_CATEGORIES = [
  { value: "wrong_arbitration", label: "wrong_arbitration (仲裁根因误判)" },
  { value: "missed_secondary_root", label: "missed_secondary_root (遗漏复合次生根因)" },
  { value: "unrealistic_schedule", label: "unrealistic_schedule (排程与产线实际冲突)" },
  { value: "hallucinated_citation", label: "hallucinated_citation (证据引用存疑)" },
];

function normalizePriority(raw) {
  const s = String(raw || "Normal").toLowerCase().replace(/[\s_-]/g, "");
  if (s.includes("superhot") || s === "p0" || s === "critical") return "SuperHot";
  if (s.includes("hot") || s === "p1" || s === "urgent") return "Hot";
  return "Normal";
}

function priorityBarClass(priority) {
  const p = normalizePriority(priority);
  if (p === "SuperHot") {
    return "bg-purple-600 hover:bg-purple-500 dark:bg-purple-500 dark:hover:bg-purple-400 text-white border-purple-300/60";
  }
  if (p === "Hot") {
    return "bg-blue-600 hover:bg-blue-500 dark:bg-blue-500 dark:hover:bg-blue-400 text-white border-blue-300/60";
  }
  return "bg-cyan-600 hover:bg-cyan-500 dark:bg-cyan-500 dark:hover:bg-cyan-400 text-white border-cyan-300/60";
}

function priorityBadgeClass(priority) {
  const p = normalizePriority(priority);
  if (p === "SuperHot") {
    return "bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40";
  }
  if (p === "Hot") {
    return "bg-blue-100 text-blue-800 border-blue-300 dark:bg-blue-500/20 dark:text-blue-200 dark:border-blue-500/40";
  }
  return "bg-cyan-100 text-cyan-800 border-cyan-300 dark:bg-cyan-500/20 dark:text-cyan-200 dark:border-cyan-500/40";
}

function normalizeBar(bar) {
  const startMin = Number(bar.start_min ?? bar.start ?? 0);
  const duration = Number(bar.duration_min ?? bar.process_min ?? 60);
  const endMin = Number(bar.end_min ?? bar.end ?? startMin + duration);
  const chamberId = bar.chamber_id || bar.chamber || bar.assigned_chamber || "";
  const origChamber =
    bar.initial_chamber || bar.original_chamber || bar.default_chamber || bar.preferred_chamber || "";
  const rerouted =
    bar.rerouted != null
      ? Boolean(bar.rerouted)
      : bar.is_rerouted != null
      ? Boolean(bar.is_rerouted)
      : Boolean(origChamber && origChamber !== chamberId);

  return {
    lotId: bar.lot_id || bar.id || "LOT",
    product: bar.product || "N7_LOGIC_A",
    chamberId,
    origChamber,
    rerouted,
    recipeId: bar.recipe_id || bar.recipe || "RCP_ETCH_SI",
    priority: normalizePriority(bar.priority || bar.priority_class || bar.tier),
    startMin,
    endMin: Math.max(startMin + 1, endMin),
    tardinessMin: bar.tardiness_min ?? bar.delay_min ?? null,
    ohtMin: Number(bar.oht_min ?? 0),
    setupMin: Number(bar.setup_min ?? 0),
    qTimeLimitMin: bar.q_time_limit_min != null ? Number(bar.q_time_limit_min) : null,
    qTimeWaitMin: bar.q_time_wait_min != null ? Number(bar.q_time_wait_min) : 0,
    qTimeViolated: Boolean(bar.q_time_violated),
  };
}

function collectBlockedWindows(schedule) {
  if (!schedule) return [];
  const raw = Array.isArray(schedule.blocked_windows) ? schedule.blocked_windows : [];
  const normalized = raw.map((w) => {
    const startMin = Number(w.start_min ?? w.start ?? 0);
    const dur = Number(w.duration_min ?? 120);
    const endMin = Number(w.end_min ?? w.end ?? startMin + dur);
    const rawKind = String(w.kind || w.type || w.reason || "down").toLowerCase();
    const isPm = rawKind.includes("pm") || rawKind.includes("maint") || rawKind.includes("ban");
    const isConcurrent = rawKind.includes("concurrent");
    return {
      chamberId: w.chamber_id || w.chamber || "",
      startMin,
      endMin: Math.max(startMin + 1, endMin),
      kind: isPm ? "pm" : "down",
      label: w.label || (isPm ? "PM保养禁行" : isConcurrent ? "并发故障停腔" : "故障停腔检修"),
    };
  });

  // Ensure quarantined chamber down block is present even if not duplicated in blocked_windows
  if (schedule.quarantined_chamber) {
    const hasDown = normalized.some(
      (w) => w.chamberId === schedule.quarantined_chamber && w.kind === "down"
    );
    if (!hasDown) {
      normalized.push({
        chamberId: schedule.quarantined_chamber,
        startMin: 0,
        endMin: Number(schedule.down_duration_min || 360),
        kind: "down",
        label: "故障停腔检修",
      });
    }
  }

  // Also include applied_constraints.pm_windows if not already present
  const pmList = Array.isArray(schedule.applied_constraints?.pm_windows)
    ? schedule.applied_constraints.pm_windows
    : [];
  pmList.forEach((pm) => {
    const cid = pm.chamber_id || pm.chamber;
    const st = Number(pm.start_min ?? pm.start ?? 0);
    const en = Number(pm.end_min ?? pm.end ?? st + Number(pm.duration_min ?? 120));
    if (
      cid &&
      !normalized.some((w) => w.chamberId === cid && w.kind === "pm" && Math.abs(w.startMin - st) < 2)
    ) {
      normalized.push({
        chamberId: cid,
        startMin: st,
        endMin: en,
        kind: "pm",
        label: "PM保养禁行",
      });
    }
  });

  return normalized;
}

function GanttTimelineSection({
  title,
  subtitle,
  accentCls,
  chambers,
  bars,
  blockedWindows,
  quarantinedChamber,
  secondaryQuarantinedChamber,
  horizonMin,
  onHoverItem,
}) {
  const ticks = [];
  const stepMin = horizonMin > 960 ? 180 : 120;
  for (let m = 0; m <= horizonMin; m += stepMin) {
    ticks.push(m);
  }

  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-800 bg-slate-50/60 dark:bg-slate-950/60 p-2 space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-1 px-0.5">
        <span className={`text-[11px] font-bold ${accentCls}`}>{title}</span>
        <span className="text-[10px] text-slate-500 dark:text-slate-400">{subtitle}</span>
      </div>

      {/* Time Axis Header + 6 Chamber Rows (horizontal-scroll safe on 390px viewports) */}
      <div className="overflow-x-auto pb-0.5">
        <div className="min-w-[300px] space-y-1.5">
          <div className="flex items-center gap-1.5 text-[9px] font-mono text-slate-400 dark:text-slate-500">
            <div className="w-[5.25rem] sm:w-[5.5rem] shrink-0 text-right pr-1">腔室 (0~{Math.round(horizonMin / 60)}h)</div>
            <div className="flex-1 relative h-3.5">
              {ticks.map((m) => {
                const leftPct = Math.min(100, (m / horizonMin) * 100);
                const alignCls =
                  leftPct === 0
                    ? "translate-x-0"
                    : leftPct >= 99
                    ? "-translate-x-full"
                    : "-translate-x-1/2";
                return (
                  <span
                    key={m}
                    className={`absolute top-0 ${alignCls}`}
                    style={{ left: `${leftPct}%` }}
                  >
                    {Math.round(m / 60)}h
                  </span>
                );
              })}
            </div>
          </div>

          {/* 6 Chamber Rows */}
          <div className="space-y-1">
            {chambers.map((cid) => {
              const isQuarantined = cid === quarantinedChamber || cid === secondaryQuarantinedChamber;
              const rowBlocks = blockedWindows.filter((w) => w.chamberId === cid);
              const rowBars = bars.filter((b) => b.chamberId === cid);

              return (
                <div key={cid} className="flex items-center gap-1.5 min-w-0">
                  <div
                    className={`w-[5.25rem] sm:w-[5.5rem] shrink-0 font-mono text-[10px] font-semibold text-right pr-1 truncate ${
                      isQuarantined
                        ? "text-rose-600 dark:text-rose-400 font-bold"
                        : "text-slate-700 dark:text-slate-300"
                    }`}
                    title={cid}
                  >
                    {cid}
                  </div>

                  <div className="flex-1 relative h-6 rounded bg-white dark:bg-slate-900 border border-slate-200/90 dark:border-slate-800 overflow-hidden">
                    {/* 2h vertical grid lines */}
                    {ticks.slice(1, -1).map((m) => (
                      <div
                        key={m}
                        className="absolute top-0 bottom-0 w-px bg-slate-200/70 dark:bg-slate-800/80 pointer-events-none"
                        style={{ left: `${(m / horizonMin) * 100}%` }}
                      />
                    ))}

                    {/* Fault Down & PM Blocked Windows */}
                    {rowBlocks.map((blk, bi) => {
                      const left = Math.max(0, Math.min(99.5, (blk.startMin / horizonMin) * 100));
                      const rawW = ((blk.endMin - blk.startMin) / horizonMin) * 100;
                      const width = Math.max(1.2, Math.min(100 - left, rawW));
                      const isPm = blk.kind === "pm";
                      const tip = `${cid} · ${blk.label} (${blk.startMin}m ~ ${blk.endMin}m)`;

                      return (
                        <div
                          key={`blk-${bi}`}
                          title={tip}
                          onMouseEnter={() =>
                            onHoverItem({
                              type: blk.kind,
                              chamberId: cid,
                              label: blk.label,
                              startMin: blk.startMin,
                              endMin: blk.endMin,
                            })
                          }
                          className={`absolute top-0.5 bottom-0.5 rounded-sm flex items-center justify-center overflow-hidden px-1 text-[9px] font-bold select-none ${
                            isPm
                              ? "gantt-stripe-pm border border-dashed border-amber-500 text-amber-900 dark:text-amber-200"
                              : "gantt-stripe-down border border-red-500/80 text-red-950 dark:text-red-100"
                          }`}
                          style={{ left: `${left}%`, width: `${width}%` }}
                        >
                          <span className="truncate">{isPm ? "PM保养" : "故障停腔"}</span>
                        </div>
                      );
                    })}

                    {/* WIP Lot Bars */}
                    {rowBars.map((bar, li) => {
                      const left = Math.max(0, Math.min(99, (bar.startMin / horizonMin) * 100));
                      const rawW = ((bar.endMin - bar.startMin) / horizonMin) * 100;
                      const width = Math.max(1.8, Math.min(100 - left, rawW));
                      const qDesc =
                        bar.qTimeLimitMin != null
                          ? ` | Q-Time: ${bar.qTimeWaitMin}m/${bar.qTimeLimitMin}m${bar.qTimeViolated ? " (超期报废风险!)" : ""}`
                          : "";
                      const tip = `${bar.lotId} [${bar.priority} · ${bar.product}] | 配方: ${bar.recipeId} | ${bar.startMin}m~${bar.endMin}m | OHT: ${bar.ohtMin}m | Seasoning: ${bar.setupMin}m${qDesc} | ${
                        bar.rerouted ? `跨认证腔室改派 (原 ${bar.origChamber || "故障腔"})` : "原腔加工"
                      }`;
                      const shortLot = bar.lotId.replace(/^LOT-202612-/, "L").replace(/^LOT-/, "");

                      return (
                        <button
                          key={`${bar.lotId}-${li}`}
                          type="button"
                          title={tip}
                          onMouseEnter={() =>
                            onHoverItem({
                              type: "lot",
                              ...bar,
                            })
                          }
                          onFocus={() =>
                            onHoverItem({
                              type: "lot",
                              ...bar,
                            })
                          }
                          className={`absolute top-0.5 bottom-0.5 rounded-sm border px-1 flex items-center justify-center overflow-hidden text-[9px] font-mono font-bold shadow-sm transition ${priorityBarClass(
                            bar.priority
                          )} ${
                            bar.qTimeViolated
                              ? "ring-2 ring-red-500 dark:ring-red-400"
                              : bar.rerouted
                              ? "ring-1 ring-amber-300 dark:ring-amber-200"
                              : ""
                          }`}
                          style={{ left: `${left}%`, width: `${width}%` }}
                        >
                          <span className="truncate">
                            {bar.qTimeViolated ? "⚠Q " : bar.rerouted ? "⇄" : ""}
                            {shortLot}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}

export default function DispatchGanttPanel({
  incidentId,
  version,
  arbitration,
  blastRadius,
  schedule,
  wipScenarioId = "default",
  wipPreviewBusy = false,
  streaming = false,
  onPreviewWipScenario,
  hitlStatus,
  hitlSpotlightTick = 0,
  approvalReceipt,
  onApplyConstraint,
  constraintBusy,
  constraintViolation,
  constraintSuccessMsg,
  onClearConstraintFeedback,
  onApproveDecision,
  approveBusy,
  approveError,
}) {
  const [ganttMode, setGanttMode] = useState("split");
  const [nlInput, setNlInput] = useState("");
  const [hoveredItem, setHoveredItem] = useState(null);
  const [reviewerNote, setReviewerNote] = useState("");
  const [showRejectPanel, setShowRejectPanel] = useState(false);
  const [rejectCategory, setRejectCategory] = useState("wrong_arbitration");
  const [blastSourceFilter, setBlastSourceFilter] = useState("all");
  const [spotlightActive, setSpotlightActive] = useState(false);
  const hitlPanelRef = useRef(null);

  useEffect(() => {
    setHoveredItem(null);
    setShowRejectPanel(false);
    setBlastSourceFilter("all");
  }, [incidentId]);

  useEffect(() => {
    if (!hitlSpotlightTick) return;
    if (hitlPanelRef.current) {
      hitlPanelRef.current.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
    setSpotlightActive(true);
    const timer = setTimeout(() => setSpotlightActive(false), 1800);
    return () => clearTimeout(timer);
  }, [hitlSpotlightTick]);

  const holdLots = Array.isArray(blastRadius?.hold_lots)
    ? blastRadius.hold_lots
    : Array.isArray(blastRadius?.affected_lots)
    ? blastRadius.affected_lots
    : [];
  const affectedLotCount = blastRadius?.affected_lot_count ?? holdLots.length;
  const affectedWaferCount =
    blastRadius?.affected_wafer_count ??
    holdLots.reduce((acc, l) => acc + Number(l.wafer_count ?? l.wafers ?? 0), 0);

  // Derive linked culprit sources from backend blastRadius.source_roots (with fallback to arbitration roots for legacy records)
  const linkedSourceRoots = useMemo(() => {
    if (Array.isArray(blastRadius?.source_roots) && blastRadius.source_roots.length > 0) {
      return blastRadius.source_roots;
    }
    const derived = [];
    const primary = arbitration?.primary_root;
    if (primary && primary.tool_id && primary.chamber_id) {
      const key = `${primary.tool_id}:${primary.chamber_id}`;
      const matchedCount = holdLots.filter(
        (l) => `${l.tool_id || ""}:${l.chamber_id || ""}` === key
      ).length;
      derived.push({
        role: "primary",
        step_id: primary.step_id || "",
        tool_id: primary.tool_id,
        chamber_id: primary.chamber_id,
        chamber_key: key,
        detection_source: blastRadius?.detection_source || "inline_aei",
        window_hours: blastRadius?.effective_window_hours ?? blastRadius?.window_hours ?? 24,
        lot_count: matchedCount || holdLots.length,
      });
    }
    const secondaries = Array.isArray(arbitration?.secondary_roots) ? arbitration.secondary_roots : [];
    secondaries.forEach((sec) => {
      if (sec && sec.tool_id && sec.chamber_id) {
        const key = `${sec.tool_id}:${sec.chamber_id}`;
        const matchedCount = holdLots.filter(
          (l) => `${l.tool_id || ""}:${l.chamber_id || ""}` === key
        ).length;
        derived.push({
          role: "secondary",
          step_id: sec.step_id || "",
          tool_id: sec.tool_id,
          chamber_id: sec.chamber_id,
          chamber_key: key,
          detection_source: "cp_wat",
          window_hours: 96,
          lot_count: matchedCount,
        });
      }
    });
    return derived;
  }, [blastRadius, arbitration, holdLots]);

  const primaryRootKey = linkedSourceRoots.find((r) => r.role === "primary")?.chamber_key || "";
  const nonEtchSecondaryRoots = useMemo(
    () =>
      linkedSourceRoots.filter(
        (r) => r.role === "secondary" && String(r.step_id || "").toUpperCase() !== "ETCH_MAIN"
      ),
    [linkedSourceRoots]
  );

  const visibleHoldLots = useMemo(() => {
    if (blastSourceFilter === "all") return holdLots;
    return holdLots.filter((lot) => {
      const chList = Array.isArray(lot.source_chambers) && lot.source_chambers.length > 0
        ? lot.source_chambers
        : lot.tool_id && lot.chamber_id
        ? [`${lot.tool_id}:${lot.chamber_id}`]
        : [];
      return chList.includes(blastSourceFilter);
    });
  }, [holdLots, blastSourceFilter]);

  const chambers =
    Array.isArray(schedule?.chambers) && schedule.chambers.length === 6
      ? schedule.chambers
      : DEFAULT_CHAMBERS;

  const baselineBars = useMemo(
    () => (Array.isArray(schedule?.baseline_bars) ? schedule.baseline_bars.map(normalizeBar) : []),
    [schedule]
  );
  const optimizedBars = useMemo(
    () => (Array.isArray(schedule?.optimized_bars) ? schedule.optimized_bars.map(normalizeBar) : []),
    [schedule]
  );
  const blockedWindows = useMemo(() => collectBlockedWindows(schedule), [schedule]);

  const displayHorizonMin = useMemo(() => {
    const baseH = Number(schedule?.horizon_min) || 720;
    let maxEnd = baseH;
    baselineBars.forEach((b) => {
      if (b.endMin > maxEnd) maxEnd = b.endMin;
    });
    optimizedBars.forEach((b) => {
      if (b.endMin > maxEnd) maxEnd = b.endMin;
    });
    blockedWindows.forEach((w) => {
      if (w.endMin > maxEnd) maxEnd = w.endMin;
    });
    return Math.min(1440, Math.ceil(maxEnd / 120) * 120);
  }, [schedule, baselineBars, optimizedBars, blockedWindows]);

  const arbStatus = arbitration?.status;
  const needsEtchQuarantine =
    Boolean(schedule?.quarantined_chamber) &&
    arbStatus !== "fast_pass_normal" &&
    arbStatus !== "escalated_human_council";

  const showZeroFalseStopCard =
    Boolean(arbitration) && !needsEtchQuarantine;

  const kpis = schedule?.kpis || {};
  const isFinalized = hitlStatus === "approved" || hitlStatus === "rejected";
  const canInteractHitl = Boolean(incidentId) && arbStatus !== "fast_pass_normal" && !isFinalized;

  const handleChipClick = (chipText) => {
    setNlInput(chipText);
    if (onClearConstraintFeedback) onClearConstraintFeedback();
  };

  const handleSubmitConstraint = (e) => {
    e.preventDefault();
    const trimmed = nlInput.trim();
    if (!trimmed || !incidentId || constraintBusy) return;
    onApplyConstraint(trimmed);
  };

  return (
    <section className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden">
      {/* Header */}
      <div className="px-3.5 py-2.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <span className="w-4 h-4 rounded-full bg-emerald-600 text-white text-[10px] font-bold inline-flex items-center justify-center shrink-0">
            3
          </span>
          <GanttChartSquare className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
          <h2 className="text-xs font-bold text-slate-900 dark:text-slate-100 truncate">
            爆炸半径围堵 · OR-Tools 6腔室对比甘特图 · HITL 签批台
          </h2>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {canInteractHitl && (
            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-600 text-white">
              待人工签批
            </span>
          )}
        </div>
      </div>

      {/* Scrollable Body */}
      <div className="flex-1 overflow-y-auto p-3 space-y-3 min-h-[280px] lg:min-h-0">
        {/* 1. Blast Radius Containment Area */}
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/50 p-2.5 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex flex-wrap items-center gap-1.5 text-xs font-bold text-slate-800 dark:text-slate-100">
              <AlertOctagon className="w-3.5 h-3.5 text-rose-500 shrink-0" />
              <span>受波及在制批次围堵区 (Blast Radius)</span>
              <span className="px-1.5 py-0.2 rounded font-mono text-[10px] bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300">
                {blastRadius?.evidence_id || "MCP:HOLD-01"}
              </span>
              {blastRadius && (
                <span
                  className={`px-1.5 py-0.2 rounded text-[10px] font-semibold border ${
                    blastRadius.detection_source === "cp_wat"
                      ? "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40"
                      : "bg-sky-100 text-sky-900 border-sky-300 dark:bg-sky-500/20 dark:text-sky-200 dark:border-sky-500/40"
                  }`}
                >
                  {blastRadius.detection_source === "cp_wat"
                    ? `CP/WAT 终测滞后 · ${blastRadius.effective_window_hours ?? blastRadius.window_hours ?? 96}h 跨工段`
                    : `Inline AEI · ${blastRadius.effective_window_hours ?? blastRadius.window_hours ?? 24}h 近场`}
                </span>
              )}
            </div>

            <div className="flex items-center gap-2 text-[11px] font-mono">
              <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 font-semibold text-slate-800 dark:text-slate-200">
                波及批次: <strong className="text-rose-600 dark:text-rose-400">{affectedLotCount}</strong> 批
              </span>
              <span className="px-2 py-0.5 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 font-semibold text-slate-800 dark:text-slate-200">
                暴露晶圆: <strong className="text-amber-600 dark:text-amber-400">{affectedWaferCount}</strong> 片
              </span>
            </div>
          </div>

          {/* Linked Culprit Sources Strip (Bridges Column ② Arbitration Verdict -> Column ③ Containment) */}
          {linkedSourceRoots.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-1.5 px-2 py-1.5 rounded-lg bg-white/90 dark:bg-slate-900/90 border border-slate-200/90 dark:border-slate-800 text-[10px]">
              <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                <span className="font-bold text-slate-600 dark:text-slate-300 shrink-0">
                  承接 ② 锁定故障源：
                </span>
                {linkedSourceRoots.map((src) => {
                  const isSec = src.role === "secondary";
                  const winH = src.window_hours ?? (isSec ? 96 : 24);
                  const isSelected = blastSourceFilter === src.chamber_key;
                  return (
                    <button
                      key={`${src.role}-${src.chamber_key}`}
                      type="button"
                      onClick={() =>
                        setBlastSourceFilter((cur) => (cur === src.chamber_key ? "all" : src.chamber_key))
                      }
                      title="点击按此故障腔室筛选受波及批次（再点恢复全部）"
                      className={`px-1.5 py-0.5 rounded border font-mono font-bold inline-flex items-center gap-1 transition ${
                        isSec
                          ? isSelected
                            ? "bg-purple-600 text-white border-purple-600"
                            : "bg-purple-50 text-purple-800 border-purple-300 hover:bg-purple-100 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40"
                          : isSelected
                          ? "bg-rose-600 text-white border-rose-600"
                          : "bg-rose-50 text-rose-800 border-rose-300 hover:bg-rose-100 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
                      }`}
                    >
                      <span>{isSec ? "次生" : "主因"}</span>
                      <span>{src.chamber_key}</span>
                      <span className="opacity-80 font-normal">
                        ({winH}h·{src.lot_count ?? 0}批)
                      </span>
                    </button>
                  );
                })}
              </div>
              {linkedSourceRoots.length > 1 && (
                <button
                  type="button"
                  onClick={() => setBlastSourceFilter("all")}
                  className={`px-1.5 py-0.5 rounded text-[10px] font-semibold transition shrink-0 ${
                    blastSourceFilter === "all"
                      ? "bg-indigo-600 text-white"
                      : "bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-indigo-50"
                  }`}
                >
                  全部合并 ({affectedLotCount})
                </button>
              )}
            </div>
          )}

          {visibleHoldLots.length > 0 ? (
            <div className="max-h-36 overflow-auto rounded-lg border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900">
              <table className="w-full text-[11px] text-left">
                <thead className="bg-slate-100 dark:bg-slate-950 text-slate-500 dark:text-slate-400 sticky top-0">
                  <tr>
                    <th className="py-1 px-2">批次号 / 产品</th>
                    <th className="py-1 px-1.5">来源故障腔</th>
                    <th className="py-1 px-1.5">等级</th>
                    <th className="py-1 px-1.5 text-right">过站距今</th>
                    <th className="py-1 px-2">下游工段 &amp; 沉没风险</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-slate-800/80">
                  {visibleHoldLots.map((lot, idx) => {
                    const prio = normalizePriority(lot.priority || lot.lot_priority);
                    const procHrs = lot.process_hours_ago ?? lot.hours_ago;
                    const rawStep = String(lot.downstream_step || lot.current_stage || lot.current_step || "INLINE_YIELD_HOLD");
                    const stepLabel = DOWNSTREAM_STEP_LABELS[rawStep] || "下游在制";
                    const riskKey = String(lot.sunk_cost_risk || "").toLowerCase();
                    const riskMeta = SUNK_COST_RISK_MAP[riskKey] || SUNK_COST_RISK_MAP.medium;
                    const srcChambers =
                      Array.isArray(lot.source_chambers) && lot.source_chambers.length > 0
                        ? lot.source_chambers
                        : lot.tool_id && lot.chamber_id
                        ? [`${lot.tool_id}:${lot.chamber_id}`]
                        : [];
                    const isBothSources = lot.source_role === "both" || srcChambers.length > 1;
                    const isSecondaryOnly =
                      !isBothSources &&
                      (lot.source_role === "secondary" ||
                        (primaryRootKey && srcChambers[0] && srcChambers[0] !== primaryRootKey));
                    return (
                      <tr key={`${lot.lot_id || idx}`}>
                        <td className="py-1 px-2 font-mono">
                          <div className="font-bold text-slate-900 dark:text-slate-100">
                            {lot.lot_id || `LOT-${idx + 1}`}
                          </div>
                          <div className="text-[9px] text-slate-500 dark:text-slate-400">
                            {lot.product_code || "N7_LOGIC_A"} · {lot.wafer_count ?? lot.wafers ?? 25}片
                          </div>
                        </td>
                        <td className="py-1 px-1.5 font-mono">
                          {isBothSources ? (
                            <div className="flex flex-col gap-0.5">
                              <span
                                title={`同时经过 ${srcChambers.join(" + ")}`}
                                className="px-1 py-0.2 rounded border text-[9px] font-bold bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40 whitespace-nowrap"
                              >
                                双源叠加 ({srcChambers.length})
                              </span>
                              <span className="text-[8px] text-slate-500 dark:text-slate-400 truncate max-w-[115px]">
                                {srcChambers.join(" + ")}
                              </span>
                            </div>
                          ) : srcChambers.length > 0 ? (
                            <span
                              className={`px-1.5 py-0.2 rounded border text-[9px] font-bold whitespace-nowrap ${
                                isSecondaryOnly
                                  ? "bg-purple-50 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40"
                                  : "bg-rose-50 text-rose-800 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40"
                              }`}
                            >
                              {srcChambers[0]}
                            </span>
                          ) : (
                            <span className="text-[9px] text-slate-400">--</span>
                          )}
                        </td>
                        <td className="py-1 px-1.5">
                          <span className={`px-1.5 py-0.2 rounded border text-[9px] font-bold font-mono ${priorityBadgeClass(prio)}`}>
                            {prio}
                          </span>
                        </td>
                        <td className="py-1 px-1.5 text-right font-mono text-slate-700 dark:text-slate-300 whitespace-nowrap">
                          {procHrs != null ? `${Number(procHrs).toFixed(1)}h 前` : "实时"}
                        </td>
                        <td className="py-1 px-2">
                          <div className="flex flex-wrap items-center gap-1">
                            <span className="text-slate-700 dark:text-slate-200 font-medium">
                              {stepLabel}
                            </span>
                            <span className={`px-1.5 py-0.2 rounded border text-[9px] font-bold ${riskMeta.cls}`}>
                              {riskMeta.label}
                            </span>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="text-[11px] text-slate-500 dark:text-slate-400 py-1.5 px-2 rounded bg-white/70 dark:bg-slate-900/50 border border-dashed border-slate-200 dark:border-slate-800">
              {arbitration
                ? "当前无受污染刻蚀在制批次需紧急扣留（0 暴露晶圆）。"
                : "待仲裁锁定异常工序与时间窗后自动检索 MES 爆炸半径清单。"}
            </div>
          )}
        </div>

        {/* 2. OR-Tools CP-SAT 6-Chamber Comparison Gantt OR Zero-False-Stop Protection Card */}
        {showZeroFalseStopCard && (
          <div className="rounded-xl border-2 border-emerald-400 dark:border-emerald-500/60 bg-emerald-50/90 dark:bg-emerald-950/35 p-3.5 space-y-1.5 shadow-sm">
            <div className="flex items-center gap-2 text-xs font-extrabold text-emerald-950 dark:text-emerald-100">
              <ShieldCheck className="w-5 h-5 text-emerald-600 dark:text-emerald-400 shrink-0" />
              <span>无需停用刻蚀腔室（零误停保护生效）</span>
            </div>
            <p className="text-xs text-emerald-900/90 dark:text-emerald-200/90 leading-relaxed">
              {arbStatus === "fast_pass_normal"
                ? "该批次经 ONNX 0-Token 快路径判定为良率正常且无活跃 FDC 物理告警，直接归档放行，刻蚀集群 6 个腔室维持 100% 正常排产。"
                : arbStatus === "escalated_human_council"
                ? "二轮核查后联合置信度 C_joint < 0.65（物理与统计证据不足以唯一定位），触发诚实弃权门禁：仅执行预防性抽检 Hold，严禁自动下发停腔指令，彻底避免盲目停机损失！"
                : "多轮交叉仲裁已将真凶锁定于非刻蚀工序（并对刻蚀混杂嫌疑腔室完成 FDC 物理证伪），刻蚀工段 6 腔室无需停机重排，成功挽回关键机台有效产能！"}
            </p>
          </div>
        )}

        {needsEtchQuarantine && schedule && (
          <div className="space-y-2.5">
            {/* Cross-Bay Composite Action Explanation when a non-etch secondary root (e.g. CMP) is also locked */}
            {nonEtchSecondaryRoots.length > 0 && (
              <div className="px-2.5 py-1.5 rounded-lg bg-purple-50/85 dark:bg-purple-950/30 border border-purple-200 dark:border-purple-500/40 text-[11px] text-purple-950 dark:text-purple-200 leading-snug">
                <strong className="font-bold">跨工段联合处置说明：</strong>
                刻蚀主根因 <span className="font-mono font-bold text-rose-700 dark:text-rose-300">{schedule.quarantined_chamber}</span>{" "}
                进入下方刻蚀 6 腔 OR-Tools 停机重排；非刻蚀次生根因{" "}
                <span className="font-mono font-bold text-purple-800 dark:text-purple-200">
                  {nonEtchSecondaryRoots.map((r) => r.chamber_key).join("、")}
                </span>{" "}
                已合并纳入上方爆炸半径围堵并同步派发跨工段隔离工单（不占用刻蚀 6 腔矩阵）。
              </div>
            )}

            {/* Solver Infeasible Warning if any */}
            {(schedule.solver_status === "INFEASIBLE" || schedule.ok === false) && (
              <div className="p-2.5 rounded-lg bg-amber-50 dark:bg-amber-950/50 border border-amber-400 text-amber-900 dark:text-amber-200 text-xs">
                <strong>CP-SAT 排程无可行解 (INFEASIBLE)：</strong>
                {schedule.conflict_reason || "当前叠加禁行窗与资质约束冲突，请放宽自然语言约束。"}
              </div>
            )}

            {/* 3-Tier WIP Scenario Switcher (Read-Only Stress Preview) */}
            <div className="flex flex-wrap items-center justify-between gap-1.5 px-2 py-1.5 rounded-lg bg-slate-100/80 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800">
              <span className="text-[10px] font-bold text-slate-600 dark:text-slate-300">
                在制队列负载压力档位：
              </span>
              <div className="inline-flex flex-wrap gap-1">
                {WIP_SCENARIO_TIERS.map((tier) => {
                  const activeTier = (schedule.wip_scenario_id || wipScenarioId) === tier.id;
                  return (
                    <button
                      key={tier.id}
                      type="button"
                      disabled={streaming || constraintBusy || approveBusy || wipPreviewBusy}
                      onClick={() => onPreviewWipScenario && onPreviewWipScenario(tier.id)}
                      className={`px-2 py-0.5 rounded text-[10px] font-semibold border transition disabled:opacity-45 disabled:cursor-not-allowed ${
                        activeTier
                          ? "bg-indigo-600 text-white border-indigo-600 shadow-sm"
                          : "bg-white dark:bg-slate-900 text-slate-700 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-indigo-50 dark:hover:bg-slate-800"
                      }`}
                    >
                      {tier.label}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* KPI Benefit Cards (4-Card Industrial Grid: Hot Lot vs EDD, Q-Time Rescue, Tardiness/Seasoning, Latency/OHT) */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              <div className="p-2 rounded-lg bg-indigo-50/80 dark:bg-indigo-950/30 border border-indigo-200 dark:border-indigo-500/30">
                <div className="text-[10px] text-indigo-800 dark:text-indigo-300 font-medium">
                  Hot Lot 延误 (vs EDD)
                </div>
                <div className="text-sm font-extrabold font-mono text-indigo-700 dark:text-indigo-300 mt-0.5">
                  -{Number(kpis.hot_lot_delay_reduction_pct ?? 0).toFixed(1)}%
                </div>
                <div className="text-[9px] font-mono text-slate-500 dark:text-slate-400 truncate">
                  加急挽回 {Number(kpis.hot_lot_saved_hours ?? 0).toFixed(1)}h
                </div>
              </div>

              <div
                className={`p-2 rounded-lg border ${
                  Number(kpis.optimized_q_time_violations ?? 0) > 0
                    ? "bg-rose-50/85 dark:bg-rose-950/35 border-rose-300 dark:border-rose-500/40"
                    : "bg-emerald-50/80 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/30"
                }`}
              >
                <div
                  className={`text-[10px] font-medium ${
                    Number(kpis.optimized_q_time_violations ?? 0) > 0
                      ? "text-rose-800 dark:text-rose-300"
                      : "text-emerald-800 dark:text-emerald-300"
                  }`}
                >
                  Q-Time 报废抢救
                </div>
                <div
                  className={`text-sm font-extrabold font-mono mt-0.5 ${
                    Number(kpis.optimized_q_time_violations ?? 0) > 0
                      ? "text-rose-700 dark:text-rose-300"
                      : "text-emerald-700 dark:text-emerald-300"
                  }`}
                >
                  +{Number(kpis.q_time_rescued_lots ?? 0)} 批 ({Number(kpis.q_time_rescued_wafers ?? 0)}片)
                </div>
                <div className="text-[9px] font-mono text-slate-500 dark:text-slate-400 truncate">
                  EDD 超期 {Number(kpis.baseline_q_time_violations ?? 0)} 批 → CP-SAT{" "}
                  {Number(kpis.optimized_q_time_violations ?? 0)} 批
                </div>
              </div>

              <div className="p-2 rounded-lg bg-emerald-50/60 dark:bg-emerald-950/20 border border-emerald-200/80 dark:border-emerald-500/25">
                <div className="text-[10px] text-emerald-800 dark:text-emerald-300 font-medium">
                  加权延误与洗腔
                </div>
                <div className="text-sm font-extrabold font-mono text-emerald-700 dark:text-emerald-300 mt-0.5">
                  省 {Number(kpis.saved_tardiness_hours ?? 0).toFixed(1)} h
                </div>
                <div className="text-[9px] font-mono text-slate-500 dark:text-slate-400 truncate">
                  洗腔 {Number(kpis.baseline_setup_clean_count ?? 0)}→{Number(kpis.setup_clean_count ?? 0)} 次
                </div>
              </div>

              <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800">
                <div className="text-[10px] text-slate-600 dark:text-slate-400 font-medium">
                  求解耗时与 OHT
                </div>
                <div className="text-sm font-extrabold font-mono text-slate-900 dark:text-slate-100 mt-0.5">
                  {Number(schedule.solve_time_ms ?? 0).toFixed(1)} ms
                </div>
                <div className="text-[9px] font-mono text-emerald-600 dark:text-emerald-400 truncate">
                  改派 {Number(kpis.oht_rerouted_lots ?? 0)} 批 · 均搬运 {Number(kpis.avg_oht_min ?? 0).toFixed(1)}m
                </div>
              </div>
            </div>

            {/* Gantt Mode Toggle & Color Legend */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="inline-flex rounded-lg p-0.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-[11px]">
                <button
                  type="button"
                  onClick={() => setGanttMode("split")}
                  className={`px-2 py-0.5 rounded font-semibold transition ${
                    ganttMode === "split"
                      ? "bg-white dark:bg-slate-900 text-indigo-700 dark:text-indigo-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400"
                  }`}
                >
                  上下同屏对比
                </button>
                <button
                  type="button"
                  onClick={() => setGanttMode("baseline")}
                  className={`px-2 py-0.5 rounded font-semibold transition ${
                    ganttMode === "baseline"
                      ? "bg-white dark:bg-slate-900 text-rose-700 dark:text-rose-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400"
                  }`}
                >
                  Greedy EDD 基线
                </button>
                <button
                  type="button"
                  onClick={() => setGanttMode("optimized")}
                  className={`px-2 py-0.5 rounded font-semibold transition ${
                    ganttMode === "optimized"
                      ? "bg-white dark:bg-slate-900 text-emerald-700 dark:text-emerald-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400"
                  }`}
                >
                  OR-Tools 改派
                </button>
              </div>

              <div className="flex flex-wrap items-center gap-2 text-[10px] text-slate-600 dark:text-slate-300">
                <span className="inline-flex items-center gap-1">
                  <span className="w-3 h-2.5 rounded-sm gantt-stripe-down border border-red-500 inline-block" />
                  故障停腔
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="w-3 h-2.5 rounded-sm gantt-stripe-pm border border-dashed border-amber-500 inline-block" />
                  PM保养
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-2.5 rounded-sm bg-purple-600 inline-block" />
                  SuperHot
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-2.5 rounded-sm bg-blue-600 inline-block" />
                  Hot
                </span>
                <span className="inline-flex items-center gap-1">
                  <span className="w-2.5 h-2.5 rounded-sm bg-cyan-600 inline-block" />
                  Normal
                </span>
                <span className="inline-flex items-center gap-1 text-rose-600 dark:text-rose-400 font-semibold">
                  ⚠Q 超Q-Time
                </span>
              </div>
            </div>

            {/* Baseline & Optimized 6-Chamber Timelines */}
            {(ganttMode === "split" || ganttMode === "baseline") && (
              <GanttTimelineSection
                title="① 工厂常规规则派工（Greedy EDD 基线）"
                subtitle={
                  schedule.secondary_quarantined_chamber
                    ? `双腔停机: ${schedule.quarantined_chamber} + ${schedule.secondary_quarantined_chamber}`
                    : `停腔: ${schedule.quarantined_chamber} (${schedule.down_duration_min || 360}m) · 局部贪心无前瞻`
                }
                accentCls="text-rose-700 dark:text-rose-300"
                chambers={chambers}
                bars={baselineBars}
                blockedWindows={blockedWindows}
                quarantinedChamber={schedule.quarantined_chamber}
                secondaryQuarantinedChamber={schedule.secondary_quarantined_chamber}
                horizonMin={displayHorizonMin}
                onHoverItem={setHoveredItem}
              />
            )}

            {(ganttMode === "split" || ganttMode === "optimized") && (
              <GanttTimelineSection
                title="② OR-Tools CP-SAT 全局最优改派（Q-Time + OHT + Seasoning）"
                subtitle="⇄ 跨腔改派 · ⚠Q 柔性超期预警"
                accentCls="text-emerald-700 dark:text-emerald-300"
                chambers={chambers}
                bars={optimizedBars}
                blockedWindows={blockedWindows}
                quarantinedChamber={schedule.quarantined_chamber}
                secondaryQuarantinedChamber={schedule.secondary_quarantined_chamber}
                horizonMin={displayHorizonMin}
                onHoverItem={setHoveredItem}
              />
            )}

            {/* Hover Inspector Strip (Zero-overflow, crystal clear details) */}
            <div className="px-2.5 py-1.5 rounded-lg bg-slate-100/90 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-[11px] font-mono text-slate-700 dark:text-slate-300 min-h-[2rem] flex items-center">
              {hoveredItem ? (
                hoveredItem.type === "lot" ? (
                  <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5">
                    <span className="font-bold text-indigo-700 dark:text-indigo-300">
                      {hoveredItem.lotId} ({hoveredItem.priority} · {hoveredItem.product})
                    </span>
                    <span>配方: {hoveredItem.recipeId}</span>
                    <span>腔室: {hoveredItem.chamberId}</span>
                    <span>
                      {hoveredItem.startMin}m~{hoveredItem.endMin}m
                    </span>
                    <span>OHT: {hoveredItem.ohtMin}m</span>
                    <span>洗腔: {hoveredItem.setupMin}m</span>
                    {hoveredItem.qTimeLimitMin != null && (
                      <span
                        className={
                          hoveredItem.qTimeViolated
                            ? "text-rose-600 dark:text-rose-400 font-bold"
                            : "text-emerald-700 dark:text-emerald-300"
                        }
                      >
                        Q-Time: {hoveredItem.qTimeWaitMin}m/{hoveredItem.qTimeLimitMin}m
                        {hoveredItem.qTimeViolated ? " (⚠超期)" : ""}
                      </span>
                    )}
                    <span
                      className={
                        hoveredItem.rerouted
                          ? "text-emerald-700 dark:text-emerald-300 font-bold"
                          : "text-slate-500"
                      }
                    >
                      {hoveredItem.rerouted
                        ? `⇄ 改派(原 ${hoveredItem.origChamber || "故障腔"})`
                        : "原腔维持"}
                    </span>
                  </div>
                ) : (
                  <div className="flex flex-wrap items-center gap-x-3">
                    <span className="font-bold text-rose-600 dark:text-rose-400">
                      [{hoveredItem.label}]
                    </span>
                    <span>腔室: {hoveredItem.chamberId}</span>
                    <span>
                      禁行时段: {hoveredItem.startMin}m ~ {hoveredItem.endMin}m
                    </span>
                  </div>
                )
              ) : (
                <span className="text-slate-500 dark:text-slate-400">
                  悬浮或点击甘特图色块可查看产品、导体配方、OHT 搬运、Q-Time 余量与 Seasoning 洗腔详情
                </span>
              )}
            </div>
          </div>
        )}

        {!arbitration && !schedule && (
          <div className="py-10 text-center text-xs text-slate-500 dark:text-slate-400 border border-dashed border-slate-200 dark:border-slate-800 rounded-xl">
            等待仲裁完成后自动调用 FastMCP 计算围堵批次与 6 腔室 CP-SAT 排程甘特图
          </div>
        )}
      </div>

      {/* 3. Bottom HITL Natural Language Constraint & Optimistic Lock Approval Console */}
      <div
        ref={hitlPanelRef}
        id="hitl-action-panel"
        className={`p-3 border-t space-y-2.5 shrink-0 transition-all ${
          spotlightActive
            ? "border-emerald-500 bg-emerald-50/90 dark:bg-emerald-950/40 ring-2 ring-inset ring-emerald-400"
            : canInteractHitl
            ? "border-emerald-300 dark:border-emerald-500/50 bg-emerald-50/35 dark:bg-slate-950/85"
            : "border-slate-200 dark:border-slate-800 bg-slate-50/90 dark:bg-slate-950/75"
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-1.5">
          <span className="text-xs font-bold text-slate-900 dark:text-slate-100 flex items-center gap-1.5">
            <Wrench className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
            HITL 现场追改与签批落地
            {canInteractHitl && (
              <span className="px-1.5 py-0.2 rounded bg-emerald-600 text-white text-[10px] font-bold">
                下一步
              </span>
            )}
          </span>
          <span
            title={`当前审批权限：X-Role: approver · 乐观锁版本 expected_version=v${version ?? 0}`}
            className="px-1.5 py-0.5 rounded bg-indigo-100 dark:bg-indigo-500/20 text-indigo-800 dark:text-indigo-200 font-mono text-[10px] font-bold inline-flex items-center gap-1"
          >
            <Lock className="w-2.5 h-2.5" />
            审批锁 v{version ?? 0}
          </span>
        </div>

        {/* 3 Preset Constraint Bubbles (2 Legal + 1 Red-Line Adversarial) */}
        <div className="flex flex-wrap gap-1">
          {NL_PRESET_CHIPS.map((chip) => (
            <button
              key={chip.text}
              type="button"
              disabled={!canInteractHitl}
              onClick={() => handleChipClick(chip.text)}
              className={`px-2 py-1 rounded-md border text-[10px] font-medium transition disabled:opacity-45 disabled:cursor-not-allowed text-left ${
                chip.adversarial
                  ? "bg-rose-50 hover:bg-rose-100 text-rose-800 border-rose-300 dark:bg-rose-950/40 dark:hover:bg-rose-900/50 dark:text-rose-200 dark:border-rose-500/50"
                  : "bg-white hover:bg-indigo-50 text-slate-700 border-slate-200 dark:bg-slate-900 dark:hover:bg-slate-800 dark:text-slate-200 dark:border-slate-700"
              }`}
            >
              {chip.label}
            </button>
          ))}
        </div>

        {/* NL Constraint Input + Re-solve Button */}
        <form onSubmit={handleSubmitConstraint} className="flex items-center gap-1.5">
          <input
            type="text"
            value={nlInput}
            onChange={(e) => setNlInput(e.target.value)}
            disabled={!canInteractHitl || constraintBusy}
            placeholder={
              canInteractHitl
                ? "输入现场排产约束（如：ETCH-01:CH-B 2小时后进PM保养120分钟）..."
                : "请先运行需排产签批的异常会诊工单..."
            }
            className="flex-1 min-w-0 px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 disabled:opacity-50"
          />
          <button
            type="submit"
            disabled={!canInteractHitl || constraintBusy || !nlInput.trim()}
            className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 disabled:cursor-not-allowed text-white text-xs font-bold shrink-0 flex items-center gap-1 transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${constraintBusy ? "animate-spin" : ""}`} />
            <span>重算排程</span>
          </button>
        </form>

        {/* 422 Red Process Red-Line Interception Alert Box */}
        {constraintViolation && (
          <div
            role="alert"
            className="p-2.5 rounded-xl border-2 border-red-500 bg-red-50 dark:bg-red-950/65 text-red-900 dark:text-red-100 space-y-1 shadow-sm"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs font-extrabold">
                <ShieldAlert className="w-4 h-4 text-red-600 dark:text-red-400 shrink-0" />
                <span>工艺红线硬拦截 (HTTP {constraintViolation.status || 422} · {constraintViolation.code || "constraint_violation"})</span>
              </div>
              {constraintViolation.violated_rule && (
                <span className="px-1.5 py-0.5 rounded font-mono text-[10px] font-bold bg-red-200/90 text-red-950 dark:bg-red-500/30 dark:text-red-100">
                  {constraintViolation.violated_rule}
                </span>
              )}
            </div>
            <p className="text-[11px] leading-relaxed break-words">
              {constraintViolation.reason}
            </p>
          </div>
        )}

        {/* 200 Constraint Compiled Success Banner */}
        {constraintSuccessMsg && !constraintViolation && (
          <div className="p-2 rounded-lg border border-emerald-300 dark:border-emerald-500/40 bg-emerald-50/90 dark:bg-emerald-950/40 text-emerald-900 dark:text-emerald-200 text-[11px] flex items-center gap-1.5">
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400 shrink-0" />
            <span className="break-words">{constraintSuccessMsg}</span>
          </div>
        )}

        {approveError && (
          <div className="p-2 rounded-lg border border-rose-300 dark:border-rose-500/40 bg-rose-50 dark:bg-rose-950/40 text-rose-800 dark:text-rose-200 text-[11px]">
            签批提交失败：{approveError}
          </div>
        )}

        {/* Approval / Rejection Final Receipt OR Action Buttons */}
        {hitlStatus === "approved" ? (
          <div className="p-2.5 rounded-xl border-2 border-emerald-500/80 bg-emerald-50 dark:bg-emerald-950/45 text-emerald-950 dark:text-emerald-100 space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-1 text-xs font-extrabold">
              <span className="flex items-center gap-1.5">
                <FileCheck2 className="w-4 h-4 text-emerald-600 dark:text-emerald-400 shrink-0" />
                已批准签发围堵与排程改派单
              </span>
              <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-emerald-200/80 dark:bg-emerald-500/30">
                锁定版本 v{version}
              </span>
            </div>
            <div className="text-[11px] font-mono flex flex-wrap gap-x-4 gap-y-0.5">
              <span>
                签发审计单号:{" "}
                <strong>
                  {approvalReceipt?.committed_order?.order_id ||
                    approvalReceipt?.committed_order?.disposition_id ||
                    approvalReceipt?.committed_order?.audit_id ||
                    `ORD-${incidentId}`}
                </strong>
              </span>
              {approvalReceipt?.case_memory_id && (
                <span>长期案例沉淀: {approvalReceipt.case_memory_id}</span>
              )}
            </div>
          </div>
        ) : hitlStatus === "rejected" ? (
          <div className="p-2.5 rounded-xl border-2 border-rose-400 dark:border-rose-500/60 bg-rose-50 dark:bg-rose-950/45 text-rose-950 dark:text-rose-100 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-1 text-xs font-extrabold">
              <span className="flex items-center gap-1.5">
                <XCircle className="w-4 h-4 text-rose-600 dark:text-rose-400 shrink-0" />
                已驳回方案并写入避坑飞轮库
              </span>
              <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-rose-200/80 dark:bg-rose-500/30">
                {approvalReceipt?.pitfall_id || "PITFALL-LOGGED"}
              </span>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <span className="font-mono">
                避坑编号: <strong>{approvalReceipt?.pitfall_id || "PITFALL-01"}</strong>
              </span>
              <a
                href={apiUrl("/api/evals/bad-cases.jsonl")}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 font-semibold text-rose-700 dark:text-rose-300 underline"
              >
                <Download className="w-3 h-3" />
                导出 bad-cases.jsonl
              </a>
            </div>
          </div>
        ) : (
          <div className="space-y-2 pt-0.5">
            <input
              type="text"
              value={reviewerNote}
              onChange={(e) => setReviewerNote(e.target.value)}
              disabled={!canInteractHitl || approveBusy}
              placeholder="签批备注（可选，如：首件 Qual Wafer 复测合格后恢复 ETCH-03:CH-B）"
              className="w-full px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-[11px] text-slate-800 dark:text-slate-200 disabled:opacity-50"
            />

            {showRejectPanel && (
              <div className="p-2 rounded-lg bg-rose-50/80 dark:bg-rose-950/35 border border-rose-200 dark:border-rose-500/40 flex flex-wrap items-center gap-2">
                <select
                  value={rejectCategory}
                  onChange={(e) => setRejectCategory(e.target.value)}
                  aria-label="驳回原因分类"
                  className="flex-1 min-w-[180px] px-2 py-1 rounded border border-rose-300 dark:border-rose-500/50 bg-white dark:bg-slate-900 text-[11px] font-mono text-slate-800 dark:text-slate-100"
                >
                  {REJECT_CATEGORIES.map((rc) => (
                    <option key={rc.value} value={rc.value}>
                      {rc.label}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={!canInteractHitl || approveBusy}
                  onClick={() =>
                    onApproveDecision({
                      decision: "rejected",
                      reviewer_note: reviewerNote,
                      reject_category: rejectCategory,
                    })
                  }
                  className="px-2.5 py-1 rounded bg-rose-600 hover:bg-rose-500 text-white text-[11px] font-bold"
                >
                  确认驳回登记
                </button>
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
              <button
                type="button"
                disabled={!canInteractHitl || approveBusy}
                onClick={() =>
                  onApproveDecision({
                    decision: "approved",
                    reviewer_note: reviewerNote,
                    reject_category: null,
                  })
                }
                className="py-2 px-2.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-45 disabled:cursor-not-allowed text-white text-xs font-bold shadow-sm flex items-center justify-center gap-1.5 transition"
              >
                <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">批准签发围堵与改派单</span>
              </button>

              <button
                type="button"
                disabled={!canInteractHitl || approveBusy}
                onClick={() => setShowRejectPanel((v) => !v)}
                className="py-2 px-2.5 rounded-lg border border-rose-300 dark:border-rose-500/50 bg-white hover:bg-rose-50 dark:bg-slate-900 dark:hover:bg-rose-950/40 disabled:opacity-45 disabled:cursor-not-allowed text-rose-700 dark:text-rose-300 text-xs font-bold flex items-center justify-center gap-1.5 transition"
              >
                <XCircle className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">驳回并登记避坑案例</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
