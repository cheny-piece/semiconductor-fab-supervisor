import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiUrl } from "../utils/apiBase.js";
import { formatDefectPatternLabel } from "../utils/labels.js";
import {
  ArrowRight,
  CheckCircle2,
  ClipboardList,
  Clock,
  Download,
  ExternalLink,
  Eye,
  FileCheck2,
  GanttChartSquare,
  History,
  Play,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  X,
  XCircle,
} from "lucide-react";

const LEDGER_FILTER_TABS = [
  { id: "all", label: "全部工单" },
  { id: "approved", label: "已签发闭环" },
  { id: "awaiting_hitl", label: "待人工签批" },
  { id: "rejected", label: "已驳回避坑" },
  { id: "fast_pass_normal", label: "0-Token 放行" },
  { id: "escalated_human_council", label: "人工会诊" },
  { id: "sim", label: "实测注入" },
];

function isSimulatedRow(inc) {
  return Boolean(
    inc?.is_simulated ||
      inc?.sandbox_isolated ||
      String(inc?.scenario_id || "").trim().toUpperCase().startsWith("SIM-")
  );
}

const CONFLICT_LABELS = {
  CONFLICT_A_CONFOUNDER: "冲突A · 混杂证伪",
  CONFLICT_B_SUBTHRESHOLD: "冲突B · 降阈复核",
  CONFLICT_C_COMPOSITE: "冲突C · 双源叠加",
  NORMAL_FAST_PASS: "0-Token 快路径",
  UNRESOLVED_ABSTAIN: "低信度弃权",
  ALIGNED_SINGLE_ROOT: "单源一致",
};

const STATUS_BADGE_MAP = {
  approved: {
    text: "已签发 ✓",
    cls: "bg-emerald-100 text-emerald-900 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/45",
  },
  rejected: {
    text: "已驳回",
    cls: "bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/45",
  },
  awaiting_hitl: {
    text: "待签批",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/45",
  },
  resolved: {
    text: "待签批",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/45",
  },
  fast_pass_normal: {
    text: "已放行",
    cls: "bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-500/15 dark:text-emerald-300 dark:border-emerald-500/35",
  },
  escalated_human_council: {
    text: "人工会诊",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/45",
  },
};

function formatShortTime(isoStr) {
  if (!isoStr) return "-";
  try {
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return String(isoStr).slice(0, 16).replace("T", " ");
    const mm = String(dt.getMonth() + 1).padStart(2, "0");
    const dd = String(dt.getDate()).padStart(2, "0");
    const hh = String(dt.getHours()).padStart(2, "0");
    const mi = String(dt.getMinutes()).padStart(2, "0");
    return `${mm}-${dd} ${hh}:${mi}`;
  } catch {
    return String(isoStr).slice(0, 16);
  }
}

export default function ClosureLedgerPanel({
  incidentId = null,
  version = 0,
  arbitration = null,
  blastRadius = null,
  schedule = null,
  hitlStatus = null,
  approvalReceipt = null,
  justFinalizedIncidentId = null,
  incidents = [],
  filteredIncidents = null,
  filteredIncidentsTotal = 0,
  ledgerSummary = null,
  historyFilter = "all",
  historyQuery = "",
  historyFilterLoading = false,
  historyFilterError = "",
  onHistoryFilterChange,
  onHistoryQueryChange,
  onRetryHistoryFilter,
  onInspectIncident,
  onBackToVerdict,
  onBackToAction,
  onOpenKnowledge,
  pendingCount = 0,
  hasNextPending = false,
  onOpenNextPending = null,
  onRequestNewTriage = null,
  streaming = false,
}) {
  const [localSearch, setLocalSearch] = useState(historyQuery || "");
  const debounceRef = useRef(null);

  useEffect(() => {
    setLocalSearch(historyQuery || "");
  }, [historyQuery]);

  useEffect(() => {
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, []);

  const handleSearchChange = (val) => {
    setLocalSearch(val);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    if (!onHistoryQueryChange) return;
    if (!val.trim()) {
      onHistoryQueryChange("");
      return;
    }
    debounceRef.current = setTimeout(() => {
      onHistoryQueryChange(val);
    }, 200);
  };

  const isApproved = hitlStatus === "approved";
  const isRejected = hitlStatus === "rejected";
  const isFinalized = isApproved || isRejected;
  const isJustSignedCurrent = Boolean(incidentId && justFinalizedIncidentId === incidentId && isFinalized);
  const isPendingCurrent = Boolean(
    incidentId && arbitration?.status === "resolved" && !isFinalized
  );

  const committedOrderId =
    approvalReceipt?.committed_order?.order_id ||
    approvalReceipt?.committed_order?.disposition_id ||
    approvalReceipt?.committed_order?.audit_id ||
    (incidentId ? `ORD-${incidentId}` : "ORD-LOCKED");
  const committedCaseId = approvalReceipt?.case_memory_id || "";
  const isSandboxIsolated = Boolean(approvalReceipt?.sandbox_isolated);
  const committedPitfallId = approvalReceipt?.pitfall_id || (isSandboxIsolated ? "" : "PITFALL-LOGGED");
  const isSandboxRejected = isRejected && isSandboxIsolated && !committedPitfallId;
  const primaryRootLabel =
    arbitration?.primary_root?.tool_id && arbitration?.primary_root?.chamber_id
      ? `${arbitration.primary_root.tool_id}:${arbitration.primary_root.chamber_id}`
      : arbitration?.primary_root?.tool_id || schedule?.quarantined_chamber || "已定责根因";
  const affectedLots = blastRadius?.affected_lot_count ?? (blastRadius?.hold_lots || []).length ?? 0;
  const affectedWafers = blastRadius?.affected_wafer_count ?? affectedLots * 25;
  const rescuedWafers = Number(schedule?.kpis?.q_time_rescued_wafers ?? 0);
  const hasEtchQuarantine = Boolean(schedule?.quarantined_chamber);

  const rows = useMemo(() => {
    if (Array.isArray(filteredIncidents)) return filteredIncidents;
    const base = Array.isArray(incidents) ? incidents : [];
    return historyFilter === "sim" ? base : base.filter((inc) => !isSimulatedRow(inc));
  }, [filteredIncidents, incidents, historyFilter]);

  const stats = useMemo(() => {
    if (ledgerSummary && typeof ledgerSummary === "object") {
      return {
        total: Number(ledgerSummary.total_incidents ?? incidents.length ?? 0),
        approved: Number(ledgerSummary.approved_count ?? 0),
        pending: Number(ledgerSummary.awaiting_hitl_count ?? 0),
        rejected: Number(ledgerSummary.rejected_count ?? 0),
        holdLots: Number(ledgerSummary.approved_hold_lots ?? 0),
        holdWafers: Number(ledgerSummary.approved_hold_wafers ?? 0),
        rescuedWafers: Number(ledgerSummary.approved_rescued_wafers ?? 0),
        verifiedCases: Number(ledgerSummary.verified_cases_count ?? 0),
        pitfallCases: Number(ledgerSummary.pitfall_cases_count ?? 0),
      };
    }
    const list = (Array.isArray(incidents) ? incidents : []).filter((inc) => !isSimulatedRow(inc));
    let approved = 0;
    let pending = 0;
    let rejected = 0;
    let holdLots = 0;
    let holdWafers = 0;
    let rescued = 0;
    list.forEach((inc) => {
      const h = String(inc?.hitl_status || "").toLowerCase();
      const s = String(inc?.status || "").toLowerCase();
      if (h === "approved") {
        approved += 1;
        holdLots += Number(inc?.affected_lot_count ?? 0);
        holdWafers += Number(inc?.affected_wafer_count ?? 0);
        rescued += Number(inc?.rescued_wafers ?? 0);
      } else if (h === "rejected") {
        rejected += 1;
      } else if (s === "awaiting_hitl" || s === "resolved") {
        pending += 1;
      }
    });
    return {
      total: list.length,
      approved,
      pending,
      rejected,
      holdLots,
      holdWafers,
      rescuedWafers: rescued,
      verifiedCases: approved,
      pitfallCases: rejected,
    };
  }, [ledgerSummary, incidents]);

  const hasActiveFilter = historyFilter !== "all" || Boolean((historyQuery || "").trim());
  const matchedTotal =
    hasActiveFilter && typeof filteredIncidentsTotal === "number"
      ? filteredIncidentsTotal
      : stats.total || rows.length;

  return (
    <section
      aria-label="闭环台账与处置复盘"
      className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden"
    >
      {/* Full-Width Ledger Header */}
      <div className="px-3.5 py-2.5 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <ClipboardList className="w-4 h-4 text-emerald-700 dark:text-emerald-400 shrink-0" />
          <h2 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100 leading-snug sm:truncate">
            全厂处置台账与复盘（累计战果汇总 · 历史工单钻取）
          </h2>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 shrink-0">
          {incidentId && (onBackToVerdict || onBackToAction) && (
            <button
              type="button"
              onClick={() => (onBackToAction ? onBackToAction() : onBackToVerdict())}
              className="min-h-[34px] sm:min-h-0 px-2.5 py-1.5 sm:py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-[11px] font-semibold inline-flex items-center gap-1 transition"
            >
              <GanttChartSquare className="w-3.5 h-3.5" />
              <span>返回当前工单</span>
            </button>
          )}
          {onOpenKnowledge && (
            <button
              type="button"
              onClick={onOpenKnowledge}
              className="min-h-[34px] sm:min-h-0 px-2.5 py-1.5 sm:py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-emerald-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-[11px] font-semibold inline-flex items-center gap-1 transition"
            >
              <span>知识与避坑库</span>
              <ExternalLink className="w-3 h-3" />
            </button>
          )}
          {pendingCount > 0 && onOpenNextPending ? (
            <button
              type="button"
              disabled={streaming}
              onClick={() => onOpenNextPending()}
              className="min-h-[34px] sm:min-h-0 px-3 py-1.5 sm:py-1 rounded-md bg-indigo-600 hover:bg-indigo-500 dark:hover:bg-indigo-500 disabled:opacity-50 text-white text-[11px] font-bold inline-flex items-center gap-1.5 shadow-sm transition"
            >
              <span>处理下一待签批 →</span>
              <span className="px-1.5 py-0.2 rounded-full bg-white/20 text-[10px] font-mono">
                剩 {pendingCount} 单
              </span>
            </button>
          ) : (
            <div className="inline-flex items-center gap-1.5">
              <span className="px-2 py-0.5 rounded-full border border-emerald-300 dark:border-emerald-500/45 bg-emerald-50 dark:bg-emerald-500/15 text-emerald-800 dark:text-emerald-200 text-[11px] font-bold">
                待签批已清零 ✓
              </span>
              {onRequestNewTriage && (
                <button
                  type="button"
                  disabled={streaming}
                  onClick={() => onRequestNewTriage()}
                  className="min-h-[34px] sm:min-h-0 px-3 py-1.5 sm:py-1 rounded-md bg-indigo-600 hover:bg-indigo-500 dark:hover:bg-indigo-500 disabled:opacity-50 text-white text-[11px] font-bold inline-flex items-center gap-1 shadow-sm transition"
                >
                  <Play className="w-3 h-3 fill-current" />
                  <span>发起新的异常排查</span>
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Main Scrollable Stage 4 Body */}
      <div className="flex-1 lg:min-h-0 overflow-y-auto p-3.5 space-y-3">
        {/* 1. Formal MES Execution Handover Receipt (When Active Incident is Finalized) */}
        {isFinalized && incidentId && (
          <div
            role="status"
            aria-label={isApproved ? "正式 MES 执行闭环回执单" : "提案驳回与避坑归档回执单"}
            className={`rounded-xl border-2 p-3.5 space-y-2.5 shadow-sm ${
              isApproved
                ? "border-emerald-500/80 dark:border-emerald-500/60 bg-emerald-50/90 dark:bg-emerald-950/40 text-emerald-950 dark:text-emerald-100"
                : "border-rose-400 dark:border-rose-500/60 bg-rose-50/90 dark:bg-rose-950/40 text-rose-950 dark:text-rose-100"
            }`}
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="space-y-1 min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  {isApproved ? (
                    <FileCheck2 className="w-5 h-5 text-emerald-700 dark:text-emerald-400 shrink-0" />
                  ) : (
                    <XCircle className="w-5 h-5 text-rose-700 dark:text-rose-400 shrink-0" />
                  )}
                  <span className="text-sm font-extrabold">
                    {isApproved
                      ? isJustSignedCurrent
                        ? "已签发下发 MES · 本工单已正式入账闭环"
                        : "本工单已完成 MES 签发闭环"
                      : isSandboxRejected
                      ? isJustSignedCurrent
                        ? "仿真提案已驳回 · 沙箱隔离归档（未写入正式避坑库）"
                        : "本仿真工单已驳回归档（沙箱隔离 · 未污染避坑库）"
                      : isJustSignedCurrent
                      ? "已驳回归档 · 已写入避坑飞轮库（未下发 MES）"
                      : "本工单已驳回并归档至避坑库"}
                  </span>
                  {isJustSignedCurrent && (
                    <span
                      className={`px-2 py-0.5 rounded-full text-[10px] font-bold text-white ${
                        isApproved ? "bg-emerald-700" : "bg-rose-700"
                      }`}
                    >
                      刚完成 · 已置顶入账
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
                  <span className="px-2 py-0.5 rounded bg-white/85 dark:bg-slate-900/75 border border-current/20 font-bold">
                    {isApproved
                      ? `执行单号 ${committedOrderId}`
                      : isSandboxRejected
                      ? "沙箱隔离归档"
                      : `避坑编号 ${committedPitfallId}`}
                  </span>
                  <span className="px-2 py-0.5 rounded bg-white/85 dark:bg-slate-900/75 border border-current/20 font-bold">
                    工单 {incidentId} · 锁定 v{version}
                  </span>
                  {isApproved && committedCaseId && (
                    <span className="px-2 py-0.5 rounded bg-white/85 dark:bg-slate-900/75 border border-emerald-400/50 font-bold text-emerald-900 dark:text-emerald-200">
                      长期案例 {committedCaseId}
                    </span>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                {onBackToVerdict && (
                  <button
                    type="button"
                    onClick={onBackToVerdict}
                    className={`min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded-md border text-[11px] font-bold inline-flex items-center gap-1 transition ${
                      isApproved
                        ? "border-emerald-400 dark:border-emerald-500/60 bg-white hover:bg-emerald-100 dark:bg-slate-900 dark:hover:bg-emerald-900/40 text-emerald-900 dark:text-emerald-100"
                        : "border-rose-400 dark:border-rose-500/60 bg-white hover:bg-rose-100 dark:bg-slate-900 dark:hover:bg-rose-900/40 text-rose-900 dark:text-rose-100"
                    }`}
                  >
                    <Eye className="w-3.5 h-3.5" />
                    <span>回看破案证据链</span>
                  </button>
                )}
                {onBackToAction && (
                  <button
                    type="button"
                    onClick={onBackToAction}
                    className={`min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded-md border text-[11px] font-bold inline-flex items-center gap-1 transition ${
                      isApproved
                        ? "border-emerald-400 dark:border-emerald-500/60 bg-white hover:bg-emerald-100 dark:bg-slate-900 dark:hover:bg-emerald-900/40 text-emerald-900 dark:text-emerald-100"
                        : "border-rose-400 dark:border-rose-500/60 bg-white hover:bg-rose-100 dark:bg-slate-900 dark:hover:bg-rose-900/40 text-rose-900 dark:text-rose-100"
                    }`}
                  >
                    <GanttChartSquare className="w-3.5 h-3.5" />
                    <span>回看锁定甘特图</span>
                  </button>
                )}
                {isRejected && !isSandboxRejected && (
                  <a
                    href={apiUrl("/api/evals/bad-cases.jsonl")}
                    target="_blank"
                    rel="noreferrer"
                    className="min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded-md border border-rose-400 dark:border-rose-500/60 bg-white hover:bg-rose-100 dark:bg-slate-900 dark:hover:bg-rose-900/40 text-rose-900 dark:text-rose-100 text-[11px] font-bold inline-flex items-center gap-1 transition"
                  >
                    <Download className="w-3.5 h-3.5" />
                    <span>导出 bad-cases.jsonl</span>
                  </a>
                )}
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-2 text-[11px]">
              <div className="p-2 rounded-lg bg-white/80 dark:bg-slate-900/65 border border-current/15">
                <div className="text-[10px] opacity-80 font-semibold">①② 仲裁锁定根因</div>
                <div className="font-mono font-bold mt-0.5 truncate">{primaryRootLabel}</div>
              </div>
              <div className="p-2 rounded-lg bg-white/80 dark:bg-slate-900/65 border border-current/15">
                <div className="text-[10px] opacity-80 font-semibold">③A 过去账围堵</div>
                <div className="font-mono font-bold mt-0.5 truncate">
                  {isApproved ? `已扣留 ${affectedLots} 批 (${affectedWafers} 片)` : "草案已拦截未下发"}
                </div>
              </div>
              <div className="p-2 rounded-lg bg-white/80 dark:bg-slate-900/65 border border-current/15">
                <div className="text-[10px] opacity-80 font-semibold">③B 未来账排产</div>
                <div className="font-mono font-bold mt-0.5 truncate">
                  {isApproved
                    ? hasEtchQuarantine
                      ? `6 腔锁定 v${version}${rescuedWafers > 0 ? ` · 救回 ${rescuedWafers} 片` : ""}`
                      : "刻蚀 6 腔零误停保护"
                    : "原排程方案已作废"}
                </div>
              </div>
              <div className="p-2 rounded-lg bg-white/80 dark:bg-slate-900/65 border border-current/15">
                <div className="text-[10px] opacity-80 font-semibold">④ 知识与飞轮沉淀</div>
                <div className="font-mono font-bold mt-0.5 truncate">
                  {isApproved
                    ? committedCaseId
                      ? `${committedCaseId} 已入长期案例库`
                      : isSandboxIsolated
                      ? "仿真沙箱隔离（未写入正式案例库）"
                      : "完整执行审计已归档"
                    : isSandboxRejected
                    ? "仿真沙箱隔离（未污染避坑库）"
                    : `${committedPitfallId} 已入避坑库`}
                </div>
              </div>
            </div>
          </div>
        )}

        {/* Active Pending Reminder Ribbon (if user jumped to Ledger before signing current incident) */}
        {isPendingCurrent && (
          <div className="px-3 py-2 rounded-xl border border-amber-300 dark:border-amber-500/50 bg-amber-50/90 dark:bg-amber-950/35 text-amber-950 dark:text-amber-100 text-xs flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <Clock className="w-4 h-4 text-amber-600 dark:text-amber-400 shrink-0" />
              <span className="truncate">
                当前活跃工单 <strong className="font-mono">{incidentId}</strong> 尚处于「待人工签批」状态，签发后将自动入账并刷新下方累计止损指标。
              </span>
            </div>
            {onBackToAction && (
              <button
                type="button"
                onClick={onBackToAction}
                className="min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded-md bg-amber-600 hover:bg-amber-500 dark:hover:bg-amber-500 text-white text-[11px] font-bold inline-flex items-center gap-1 shrink-0 transition"
              >
                <span>返回 ③ 完成签批</span>
                <ArrowRight className="w-3 h-3" />
              </button>
            )}
          </div>
        )}

        {/* 2. Operations Rollup KPI Strip (Real SQLite Aggregates) */}
        <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-5 gap-2.5">
          <button
            type="button"
            onClick={() => onHistoryFilterChange && onHistoryFilterChange("approved")}
            className="p-3 rounded-xl border border-emerald-200 dark:border-emerald-500/35 bg-emerald-50/75 hover:bg-emerald-100/70 dark:bg-emerald-950/30 dark:hover:bg-emerald-950/50 text-left transition"
          >
            <div className="text-[11px] font-semibold text-emerald-900 dark:text-emerald-300 flex items-center justify-between">
              <span>已签发闭环</span>
              <CheckCircle2 className="w-3.5 h-3.5 text-emerald-700 dark:text-emerald-400" />
            </div>
            <div className="text-xl font-extrabold font-mono text-emerald-950 dark:text-emerald-100 mt-1">
              {stats.approved} <span className="text-xs font-semibold">单</span>
            </div>
            <div className="text-[10px] text-emerald-800/85 dark:text-emerald-300/80 mt-0.5 truncate">
              沉淀案例 {stats.verifiedCases} 条 · 总工单 {stats.total}
            </div>
          </button>

          <button
            type="button"
            onClick={() => onHistoryFilterChange && onHistoryFilterChange("awaiting_hitl")}
            className="p-3 rounded-xl border border-amber-200 dark:border-amber-500/35 bg-amber-50/75 hover:bg-amber-100/70 dark:bg-amber-950/30 dark:hover:bg-amber-950/50 text-left transition"
          >
            <div className="text-[11px] font-semibold text-amber-900 dark:text-amber-300 flex items-center justify-between">
              <span>待人工签批</span>
              <Clock className="w-3.5 h-3.5 text-amber-700 dark:text-amber-400" />
            </div>
            <div className="text-xl font-extrabold font-mono text-amber-950 dark:text-amber-100 mt-1">
              {stats.pending} <span className="text-xs font-semibold">单</span>
            </div>
            <div className="text-[10px] text-amber-800/85 dark:text-amber-300/80 mt-0.5 truncate">
              点击筛选待办队列
            </div>
          </button>

          <button
            type="button"
            onClick={() => onHistoryFilterChange && onHistoryFilterChange("rejected")}
            className="p-3 rounded-xl border border-rose-200 dark:border-rose-500/35 bg-rose-50/75 hover:bg-rose-100/70 dark:bg-rose-950/30 dark:hover:bg-rose-950/50 text-left transition"
          >
            <div className="text-[11px] font-semibold text-rose-900 dark:text-rose-300 flex items-center justify-between">
              <span>已驳回避坑</span>
              <XCircle className="w-3.5 h-3.5 text-rose-700 dark:text-rose-400" />
            </div>
            <div className="text-xl font-extrabold font-mono text-rose-950 dark:text-rose-100 mt-1">
              {stats.rejected} <span className="text-xs font-semibold">单</span>
            </div>
            <div className="text-[10px] text-rose-800/85 dark:text-rose-300/80 mt-0.5 truncate">
              避坑飞轮库 {stats.pitfallCases} 条
            </div>
          </button>

          <div className="p-3 rounded-xl border border-indigo-200 dark:border-indigo-500/35 bg-indigo-50/70 dark:bg-indigo-950/30">
            <div className="text-[11px] font-semibold text-indigo-900 dark:text-indigo-300 flex items-center justify-between">
              <span>累计签发扣留止血</span>
              <ShieldCheck className="w-3.5 h-3.5 text-indigo-700 dark:text-indigo-400" />
            </div>
            <div className="text-xl font-extrabold font-mono text-indigo-950 dark:text-indigo-100 mt-1">
              {stats.holdLots} <span className="text-xs font-semibold">批</span>
            </div>
            <div className="text-[10px] text-indigo-800/85 dark:text-indigo-300/80 mt-0.5 truncate">
              共拦控 {stats.holdWafers} 片风险晶圆
            </div>
          </div>

          <div className="p-3 rounded-xl border border-sky-200 dark:border-sky-500/35 bg-sky-50/70 dark:bg-sky-950/30 col-span-2 sm:col-span-1">
            <div className="text-[11px] font-semibold text-sky-900 dark:text-sky-300 flex items-center justify-between">
              <span>AI 重排累计救回</span>
              <Sparkles className="w-3.5 h-3.5 text-sky-700 dark:text-sky-400" />
            </div>
            <div className="text-xl font-extrabold font-mono text-sky-950 dark:text-sky-100 mt-1">
              {stats.rescuedWafers} <span className="text-xs font-semibold">片</span>
            </div>
            <div className="text-[10px] text-sky-800/85 dark:text-sky-300/80 mt-0.5 truncate">
              已签发单免于 Q-Time 报废
            </div>
          </div>
        </div>

        {/* 3. Full-Width Historical Incident Disposition Ledger */}
        <div className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-950/45 overflow-hidden">
          <div className="px-3.5 py-2.5 border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="台账状态筛选">
              <span className="text-xs font-extrabold text-slate-900 dark:text-slate-100 inline-flex items-center gap-1.5 mr-1">
                <History className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
                历史处置台账
                <span className="text-[10px] font-mono font-semibold text-slate-500 dark:text-slate-400">
                  ({matchedTotal} 条)
                </span>
              </span>
              {LEDGER_FILTER_TABS.map((tab) => {
                const active = historyFilter === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => onHistoryFilterChange && onHistoryFilterChange(tab.id)}
                    className={`min-h-[32px] sm:min-h-0 px-2.5 sm:px-2 py-1 sm:py-0.5 rounded-md border text-[11px] font-semibold transition ${
                      active
                        ? "bg-indigo-600 text-white border-indigo-600 shadow-sm"
                        : "bg-slate-50 hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 border-slate-200 dark:border-slate-700"
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>

            <div className="relative w-full sm:w-64">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                type="text"
                value={localSearch}
                onChange={(e) => handleSearchChange(e.target.value)}
                placeholder="搜索场景 / 批次 / 工单号..."
                aria-label="搜索历史处置台账"
                className="w-full min-h-[34px] sm:min-h-0 pl-8 pr-7 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-950 text-xs text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:border-indigo-500"
              />
              {localSearch && (
                <button
                  type="button"
                  aria-label="清空台账搜索"
                  onClick={() => handleSearchChange("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 dark:hover:text-slate-200"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>

          {historyFilterError && (
            <div className="px-3.5 py-2 bg-rose-50 dark:bg-rose-950/40 border-b border-rose-200 dark:border-rose-500/40 text-xs text-rose-800 dark:text-rose-200 flex items-center justify-between gap-2">
              <span>台账加载失败：{historyFilterError}</span>
              {onRetryHistoryFilter && (
                <button
                  type="button"
                  onClick={onRetryHistoryFilter}
                  className="min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded bg-rose-700 hover:bg-rose-600 dark:hover:bg-rose-600 text-white text-[11px] font-bold inline-flex items-center gap-1"
                >
                  <RefreshCw className="w-3 h-3" />
                  <span>重试</span>
                </button>
              )}
            </div>
          )}

          {historyFilterLoading ? (
            <div className="py-10 text-center text-xs text-slate-500 dark:text-slate-400 animate-pulse">
              正在同步历史处置台账...
            </div>
          ) : rows.length === 0 ? (
            <div className="py-10 px-4 text-center text-xs text-slate-500 dark:text-slate-400 space-y-2">
              <div>{hasActiveFilter ? "当前筛选条件下暂无历史工单" : "尚无历史处置工单，请在左侧启动异常会诊"}</div>
              {hasActiveFilter && (
                <button
                  type="button"
                  onClick={() => {
                    setLocalSearch("");
                    if (onHistoryFilterChange) onHistoryFilterChange("all");
                    if (onHistoryQueryChange) onHistoryQueryChange("");
                  }}
                  className="min-h-[32px] sm:min-h-0 px-3 py-1 rounded-md border border-indigo-300 dark:border-indigo-500/50 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-800 dark:text-indigo-200 font-semibold transition"
                >
                  重置筛选查看全部
                </button>
              )}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse text-xs">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-100/80 dark:bg-slate-900/90 text-[11px] text-slate-600 dark:text-slate-400">
                    <th className="py-2 px-3 font-bold">状态 / 终态</th>
                    <th className="py-2 px-3 font-bold">场景与工单号</th>
                    <th className="py-2 px-3 font-bold">锁定根因与冲突类型</th>
                    <th className="py-2 px-3 font-bold">处置战果与执行单号</th>
                    <th className="py-2 px-3 font-bold hidden md:table-cell">时间</th>
                    <th className="py-2 px-3 font-bold text-right">复盘直达</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/80 dark:divide-slate-800">
                  {rows.slice(0, 40).map((inc) => {
                    const incId = inc.incident_id || inc.id;
                    const isCurr = incId === incidentId;
                    const isJustRow = Boolean(justFinalizedIncidentId && incId === justFinalizedIncidentId);
                    const rawSt =
                      inc.hitl_status === "approved" || inc.hitl_status === "rejected"
                        ? inc.hitl_status
                        : inc.status || "resolved";
                    const badge = STATUS_BADGE_MAP[rawSt] || {
                      text: "已归档",
                      cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
                    };
                    const rootLabel = inc.primary_root_label || inc.quarantined_chamber || "-";
                    const conflictZh =
                      CONFLICT_LABELS[inc.conflict_type] ||
                      (rawSt === "fast_pass_normal"
                        ? CONFLICT_LABELS.NORMAL_FAST_PASS
                        : rawSt === "escalated_human_council"
                        ? CONFLICT_LABELS.UNRESOLVED_ABSTAIN
                        : "常规诊断");
                    const defectZh = inc.defect_pattern
                      ? formatDefectPatternLabel(inc.defect_pattern)
                      : "";
                    const rowHoldLots = Number(inc.affected_lot_count ?? 0);
                    const rowRescued = Number(inc.rescued_wafers ?? 0);
                    const rowOrder = inc.committed_order_id || "";
                    const isSim = Boolean(
                      inc.is_simulated || String(inc.scenario_id || "").toUpperCase().startsWith("SIM-")
                    );
                    return (
                      <tr
                        key={incId}
                        className={`transition ${
                          isJustRow
                            ? "bg-emerald-50/90 dark:bg-emerald-950/40"
                            : isCurr
                            ? "bg-indigo-50/70 dark:bg-indigo-950/30"
                            : "bg-white/80 dark:bg-slate-900/50 hover:bg-slate-50 dark:hover:bg-slate-800/60"
                        }`}
                      >
                        <td className="py-2.5 px-3 whitespace-nowrap">
                          <div className="flex items-center gap-1.5">
                            <span className={`px-2 py-0.5 rounded border text-[10px] font-bold ${badge.cls}`}>
                              {badge.text}
                            </span>
                            {isJustRow && (
                              <span className="px-1.5 py-0.5 rounded bg-emerald-700 text-white text-[9px] font-bold">
                                刚入账
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="py-2.5 px-3">
                          <div className="flex items-center gap-1.5 font-mono font-bold text-slate-900 dark:text-slate-100">
                            <span>{inc.scenario_id || "-"}</span>
                            {isSim && (
                              <span className="px-1 py-0.2 rounded bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200 font-sans text-[9px] font-bold">
                                实测
                              </span>
                            )}
                            <span className="text-[11px] font-normal text-slate-500 dark:text-slate-400">
                              {inc.lot_id || ""}
                            </span>
                          </div>
                          <div className="text-[10px] font-mono text-slate-500 dark:text-slate-400">
                            {incId} · v{inc.version ?? 1}
                          </div>
                        </td>
                        <td className="py-2.5 px-3">
                          <div className="font-mono font-bold text-slate-900 dark:text-slate-100">
                            {rootLabel}
                          </div>
                          <div className="text-[10px] text-slate-500 dark:text-slate-400">
                            {conflictZh}
                            {defectZh ? ` · ${defectZh}` : ""}
                          </div>
                        </td>
                        <td className="py-2.5 px-3">
                          <div className="font-mono text-[11px] font-semibold text-slate-800 dark:text-slate-200">
                            {rowHoldLots > 0 ? `扣留 ${rowHoldLots} 批` : "免扣留/待核"}
                            {rowRescued > 0 ? ` · 救回 ${rowRescued} 片` : ""}
                          </div>
                          {rowOrder ? (
                            <div className="text-[10px] font-mono text-emerald-700 dark:text-emerald-400 font-semibold">
                              单号 {rowOrder}
                            </div>
                          ) : rawSt === "rejected" ? (
                            <div className="text-[10px] text-rose-700 dark:text-rose-400">
                              {isSim ? "仿真沙箱隔离归档" : "已写入避坑飞轮库"}
                            </div>
                          ) : (
                            <div className="text-[10px] text-slate-500 dark:text-slate-400">
                              {rawSt === "fast_pass_normal" ? "0-Token 放行" : "尚未下发执行单"}
                            </div>
                          )}
                        </td>
                        <td className="py-2.5 px-3 hidden md:table-cell whitespace-nowrap font-mono text-[11px] text-slate-500 dark:text-slate-400">
                          {formatShortTime(inc.updated_at || inc.created_at)}
                        </td>
                        <td className="py-2.5 px-3 whitespace-nowrap text-right">
                          {rawSt === "awaiting_hitl" || rawSt === "resolved" ? (
                            <button
                              type="button"
                              onClick={() => onInspectIncident && onInspectIncident(incId, "verdict")}
                              className="min-h-[32px] sm:min-h-0 px-2.5 py-1 rounded border border-indigo-300 dark:border-indigo-500/50 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-800 dark:text-indigo-200 text-[10px] font-bold transition"
                            >
                              立即处理 →
                            </button>
                          ) : (
                            <div className="inline-flex items-center gap-1">
                              <button
                                type="button"
                                onClick={() => onInspectIncident && onInspectIncident(incId, "verdict")}
                                className="min-h-[32px] sm:min-h-0 px-2 py-1 rounded border border-slate-200 dark:border-slate-700 bg-white hover:bg-indigo-50 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-[10px] font-semibold transition"
                              >
                                复盘证据
                              </button>
                              <button
                                type="button"
                                onClick={() => onInspectIncident && onInspectIncident(incId, "action")}
                                className="min-h-[32px] sm:min-h-0 px-2 py-1 rounded border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/70 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-800 dark:text-indigo-200 text-[10px] font-bold transition"
                              >
                                看排程
                              </button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
