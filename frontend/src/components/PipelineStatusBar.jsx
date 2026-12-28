import React from "react";
import { getPortalUrl } from "../utils/apiBase.js";
import {
  Activity,
  ArrowLeft,
  ArrowUpRight,
  BookOpen,
  Clock,
  Cpu,
  Layers,
  Lock,
  Moon,
  Sparkles,
  Sun,
  TerminalSquare,
  Waves,
} from "lucide-react";

const PIPELINE_STAGES = [
  {
    idx: 0,
    num: "①",
    label: "异常接入/快路径",
    sub: "Ingest & 0-Token Gate",
  },
  {
    idx: 1,
    num: "②",
    label: "YMS & FDC 并发初查",
    sub: "A2A Round-1 Triage",
  },
  {
    idx: 2,
    num: "③",
    label: "⚡ 冲突检测与二轮反查",
    sub: "Bounded Re-verify",
    isConflictStage: true,
  },
  {
    idx: 3,
    num: "④",
    label: "物理加权仲裁",
    sub: "Weighted C_joint",
  },
  {
    idx: 4,
    num: "⑤",
    label: "OR-Tools 围堵排程",
    sub: "FastMCP CP-SAT",
  },
  {
    idx: 5,
    num: "⑥",
    label: "HITL 门禁签批",
    sub: "Optimistic Lock",
  },
];

const NODE_TO_STAGE_IDX = {
  ingest: 0,
  fast_pass: 0,
  parallel_triage: 1,
  conflict_check: 2,
  reverify: 2,
  arbitration: 3,
  escalated: 3,
  dispatch_mcp: 4,
  hitl_gate: 5,
};

function resolveStageVisuals({
  stageIdx,
  currentNode,
  maxReachedIdx,
  streaming,
  isDone,
  hasConflict,
  arbStatus,
  hitlStatus,
}) {
  const isFastPass = currentNode === "fast_pass" || arbStatus === "fast_pass_normal";
  const isEscalated = currentNode === "escalated" || arbStatus === "escalated_human_council";

  if (!currentNode && maxReachedIdx < 0 && !isDone) {
    return {
      state: "idle",
      tag: "待命",
      cls: "bg-slate-50/90 dark:bg-slate-900/60 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400",
      dotCls: "bg-slate-300 dark:bg-slate-700",
    };
  }

  if (isFastPass) {
    if (stageIdx === 0) {
      return {
        state: "fast_pass",
        tag: "0-Token 放行",
        cls: "bg-emerald-50 dark:bg-emerald-500/15 border-emerald-400 dark:border-emerald-500/50 text-emerald-900 dark:text-emerald-200 shadow-sm",
        dotCls: "bg-emerald-500",
      };
    }
    return {
      state: "skipped",
      tag: "短路跳过",
      cls: "bg-slate-50/60 dark:bg-slate-900/30 border-dashed border-slate-200 dark:border-slate-800 text-slate-400 dark:text-slate-500 opacity-75",
      dotCls: "bg-slate-300 dark:bg-slate-700",
    };
  }

  if (isEscalated && stageIdx > 3) {
    return {
      state: "skipped_escalated",
      tag: "免自动停腔",
      cls: "bg-slate-50/60 dark:bg-slate-900/30 border-dashed border-slate-200 dark:border-slate-800 text-slate-400 dark:text-slate-500 opacity-80",
      dotCls: "bg-slate-300 dark:bg-slate-700",
    };
  }

  const activeIdx = currentNode != null && NODE_TO_STAGE_IDX[currentNode] != null
    ? NODE_TO_STAGE_IDX[currentNode]
    : maxReachedIdx;

  if (stageIdx === 3 && isEscalated && (activeIdx >= 3 || isDone)) {
    return {
      state: "escalated",
      tag: "弃权升级会诊",
      cls: "bg-amber-50 dark:bg-amber-500/15 border-amber-400 dark:border-amber-500/50 text-amber-900 dark:text-amber-200 shadow-sm",
      dotCls: "bg-amber-500",
    };
  }

  if (stageIdx === 5 && (activeIdx >= 5 || isDone)) {
    if (hitlStatus === "approved") {
      return {
        state: "approved",
        tag: "已批准签发",
        cls: "bg-emerald-50 dark:bg-emerald-500/15 border-emerald-400 dark:border-emerald-500/50 text-emerald-900 dark:text-emerald-200 shadow-sm",
        dotCls: "bg-emerald-500",
      };
    }
    if (hitlStatus === "rejected") {
      return {
        state: "rejected",
        tag: "已驳回登记",
        cls: "bg-rose-50 dark:bg-rose-500/15 border-rose-400 dark:border-rose-500/50 text-rose-900 dark:text-rose-200 shadow-sm",
        dotCls: "bg-rose-500",
      };
    }
    if (!streaming && arbStatus === "resolved") {
      return {
        state: "awaiting_hitl",
        tag: "待人工签批",
        cls: "bg-indigo-50 dark:bg-indigo-500/20 border-indigo-400 dark:border-indigo-400/60 text-indigo-900 dark:text-indigo-100 ring-1 ring-indigo-400/40",
        dotCls: "bg-indigo-500 animate-pulse",
      };
    }
  }

  if (streaming && stageIdx === activeIdx) {
    const isConflictActive = stageIdx === 2 && hasConflict;
    return {
      state: "active",
      tag: isConflictActive ? "二轮反查中" : "执行中...",
      cls: isConflictActive
        ? "bg-amber-50 dark:bg-amber-500/20 border-amber-400 dark:border-amber-400 text-amber-900 dark:text-amber-100 ring-1 ring-amber-400/50 shadow-sm"
        : "bg-indigo-50 dark:bg-indigo-500/20 border-indigo-500 dark:border-indigo-400 text-indigo-900 dark:text-indigo-100 ring-1 ring-indigo-500/40 shadow-sm",
      dotCls: isConflictActive ? "bg-amber-500 animate-ping" : "bg-indigo-500 animate-ping",
    };
  }

  if (stageIdx < activeIdx || (isDone && stageIdx <= Math.max(activeIdx, maxReachedIdx))) {
    if (stageIdx === 2) {
      if (hasConflict) {
        return {
          state: "conflict_resolved",
          tag: "命中冲突·已反查",
          cls: "bg-amber-50/90 dark:bg-amber-500/15 border-amber-300 dark:border-amber-500/40 text-amber-900 dark:text-amber-200",
          dotCls: "bg-amber-500",
        };
      }
      return {
        state: "no_conflict",
        tag: "证据一致·免反查",
        cls: "bg-emerald-50/70 dark:bg-emerald-500/10 border-emerald-200 dark:border-emerald-500/30 text-emerald-800 dark:text-emerald-300",
        dotCls: "bg-emerald-500",
      };
    }
    return {
      state: "done",
      tag: "已完成",
      cls: "bg-emerald-50/75 dark:bg-emerald-500/10 border-emerald-300/80 dark:border-emerald-500/30 text-emerald-900 dark:text-emerald-200",
      dotCls: "bg-emerald-500",
    };
  }

  return {
    state: "pending",
    tag: "待流转",
    cls: "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400",
    dotCls: "bg-slate-300 dark:bg-slate-700",
  };
}

export default function PipelineStatusBar({
  activeTab,
  onTabChange,
  isDark,
  onToggleTheme,
  pipelineState,
  activeContext,
  rssMb,
  rssBudgetMb = 128,
  latencyMs,
  tokenUsage,
  version,
  incidentId,
  stageMessage,
  streaming,
  onEscalateFromContext,
}) {
  const {
    currentNode = null,
    maxReachedIdx = -1,
    isDone = false,
    hasConflict = false,
    arbStatus = null,
    hitlStatus = null,
  } = pipelineState || {};

  const rssVal = rssMb != null ? Number(rssMb) : null;
  const budgetVal = Number(rssBudgetMb || 128);
  const rssHealthy = rssVal == null || rssVal <= budgetVal;
  const totalTokens =
    typeof tokenUsage === "number"
      ? tokenUsage
      : tokenUsage?.total_tokens ?? tokenUsage?.total ?? null;

  const portalUrl = getPortalUrl();
  const isMountedUnderFab = Boolean(portalUrl);

  const navItems = [
    { id: "workbench", label: "总控仲裁", icon: Layers, activeCls: "text-indigo-700 dark:text-indigo-300" },
    { id: "yms", label: "YMS 良率台", icon: Cpu, activeCls: "text-indigo-700 dark:text-indigo-300" },
    { id: "fdc", label: "FDC 波形台", icon: Waves, activeCls: "text-sky-700 dark:text-sky-300" },
    { id: "knowledge", label: "知识与案例", icon: BookOpen, activeCls: "text-emerald-700 dark:text-emerald-300" },
    { id: "protocol", label: "协议与评测", icon: TerminalSquare, activeCls: "text-indigo-700 dark:text-indigo-300" },
  ];

  const subtitleByTab = {
    workbench: stageMessage
      ? `实时流转：${stageMessage}`
      : incidentId
      ? `总控仲裁与运筹止损 · 当前工单 ${incidentId}`
      : "多智能体冲突仲裁 · OR-Tools 围堵重排 · HITL 签批",
    yms: "晶圆空间缺陷 ONNX + VLM 视觉分类 · Fisher 共性归因 · DuckDB 8D 专家台",
    fdc: "刻蚀设备 72 维多模态波形 · PCA T²/SPE · 物理因果拓扑专家台",
    knowledge: "总控 OCAP 规程与避坑飞轮 · YMS 工艺知识与案例 · FDC 机台手册与阈值治理",
    protocol: "A2A AgentCard 服务发现 · FastMCP JSON-RPC 调试 · L1~L4 四维评测看板",
  };

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200 dark:border-slate-800 bg-white/95 dark:bg-slate-900/95 backdrop-blur shrink-0">
      {/* Row 1: Unified Brand + 5-Domain Platform Nav + Telemetry + Theme */}
      <div className="px-3 sm:px-4 py-2 flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/70 dark:border-slate-800/80">
        <div className="flex items-center gap-2.5 min-w-0">
          {isMountedUnderFab && (
            <a
              href={portalUrl}
              title="返回 AI Agent 作品集门户首页"
              className="px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300 text-[11px] font-medium inline-flex items-center gap-1 shrink-0 transition"
            >
              <ArrowLeft className="w-3 h-3 shrink-0" />
              <span className="hidden sm:inline">作品集</span>
            </a>
          )}
          <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-indigo-600 to-cyan-600 text-white flex items-center justify-center shadow-sm shrink-0">
            <Cpu className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-1.5">
              <h1 className="text-xs sm:text-sm font-bold tracking-tight text-slate-900 dark:text-slate-100 truncate">
                Fab AI 多智能体协同平台
              </h1>
              <span className="hidden 2xl:inline-block px-1.5 py-0.5 rounded text-[10px] font-mono font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200 dark:bg-indigo-500/15 dark:text-indigo-300 dark:border-indigo-500/30">
                A2A + FastMCP
              </span>
            </div>
            <div className="hidden sm:flex items-center gap-2 text-[11px] text-slate-500 dark:text-slate-400 truncate">
              <span className="truncate">{subtitleByTab[activeTab] || subtitleByTab.workbench}</span>
            </div>
          </div>
        </div>

        {/* Unified 5-Domain Primary SPA Navigation (Zero Page Reload, touch-friendly horizontal scroll on 390px) */}
        <nav
          aria-label="Fab AI 统一平台主导航"
          className="order-3 lg:order-2 w-full sm:w-auto max-w-full overflow-x-auto flex sm:inline-flex flex-nowrap sm:flex-wrap items-center rounded-lg p-0.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 gap-0.5"
        >
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={isActive ? "page" : undefined}
                onClick={() => onTabChange(item.id)}
                className={`px-2.5 py-1.5 sm:py-1 min-h-[34px] sm:min-h-0 whitespace-nowrap shrink-0 rounded-md text-xs font-semibold transition flex items-center gap-1.5 ${
                  isActive
                    ? `bg-white dark:bg-slate-900 ${item.activeCls} shadow-sm`
                    : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200"
                }`}
              >
                <Icon className="w-3.5 h-3.5 shrink-0" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        {/* Right Telemetry + Theme */}
        <div className="order-2 lg:order-3 flex flex-wrap items-center gap-1.5">
          {/* RSS Memory */}
          <div
            title={`Supervisor 主进程常驻物理内存 (安全水位 <= ${budgetVal} MB / 容器硬限 256 MB)`}
            className={`px-2 py-1 rounded-md border text-[11px] font-mono tabular-nums flex items-center gap-1 ${
              rssHealthy
                ? "bg-emerald-50/80 border-emerald-200 text-emerald-800 dark:bg-emerald-500/10 dark:border-emerald-500/30 dark:text-emerald-300"
                : "bg-amber-50 border-amber-300 text-amber-800 dark:bg-amber-500/15 dark:border-amber-500/40 dark:text-amber-300"
            }`}
          >
            <Activity className="w-3 h-3 shrink-0" />
            <span>RSS {rssVal != null ? `${rssVal.toFixed(1)} MB` : "-- MB"}</span>
          </div>

          {/* Latency */}
          <div
            title="本次多 Agent 会诊端到端耗时"
            className="hidden xl:flex px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/80 text-slate-700 dark:text-slate-200 text-[11px] font-mono tabular-nums items-center gap-1"
          >
            <Clock className="w-3 h-3 text-sky-600 dark:text-sky-400 shrink-0" />
            <span>{latencyMs != null ? `${Math.round(latencyMs)} ms` : "-- ms"}</span>
          </div>

          {/* Token badge if available */}
          {totalTokens != null && (
            <div
              title="本次会诊总 Token 消耗 (正常快路径 = 0 Token)"
              className={`px-2 py-1 rounded-md border text-[11px] font-mono tabular-nums hidden 2xl:flex items-center gap-1 ${
                totalTokens === 0
                  ? "bg-emerald-50/80 border-emerald-200 text-emerald-800 dark:bg-emerald-500/10 dark:border-emerald-500/30 dark:text-emerald-300"
                  : "bg-slate-50 border-slate-200 text-slate-700 dark:bg-slate-800/80 dark:border-slate-700 dark:text-slate-300"
              }`}
            >
              <Sparkles className="w-3 h-3 shrink-0" />
              <span>{totalTokens} Tok</span>
            </div>
          )}

          {/* Optimistic Lock Version */}
          <div
            title="工单乐观锁版本号 (每次排程追改或签批自动 +1，防并发覆写)"
            className="px-2 py-1 rounded-md border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/80 dark:bg-indigo-500/15 text-indigo-800 dark:text-indigo-200 text-[11px] font-mono font-semibold tabular-nums flex items-center gap-1"
          >
            <Lock className="w-3 h-3 shrink-0" />
            <span>{version != null ? `v${version}` : "v0"}</span>
          </div>

          {/* Light / Dark Theme Toggle */}
          <button
            type="button"
            onClick={onToggleTheme}
            title={isDark ? "切换为工业亮色主题" : "切换为洁净室暗色主题"}
            aria-label={isDark ? "切换为亮色主题" : "切换为暗色主题"}
            className="p-1.5 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition"
          >
            {isDark ? (
              <Sun className="w-4 h-4 text-amber-400" />
            ) : (
              <Moon className="w-4 h-4 text-indigo-600" />
            )}
          </button>
        </div>
      </div>

      {/* Row 2: Dynamic Context Ribbon */}
      {activeTab === "workbench" && (
        <div className="px-3 sm:px-4 py-1.5 bg-slate-50/80 dark:bg-slate-950/60">
          <div className="grid grid-cols-2 sm:grid-cols-3 xl:grid-cols-6 gap-1.5">
            {PIPELINE_STAGES.map((stg) => {
              const vis = resolveStageVisuals({
                stageIdx: stg.idx,
                currentNode,
                maxReachedIdx,
                streaming,
                isDone,
                hasConflict,
                arbStatus,
                hitlStatus,
              });
              return (
                <div
                  key={stg.idx}
                  className={`px-2.5 py-1.5 rounded-lg border transition-all flex items-center justify-between gap-1.5 min-w-0 ${vis.cls}`}
                >
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className={`w-2 h-2 rounded-full shrink-0 ${vis.dotCls}`} />
                    <span className="text-[11px] font-bold truncate" title={`${stg.num} ${stg.label}`}>
                      {stg.num} {stg.label}
                    </span>
                  </div>
                  <span className="text-[10px] font-mono font-medium px-1.5 py-0.5 rounded bg-black/[0.04] dark:bg-white/[0.06] shrink-0">
                    {vis.tag}
                  </span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {(activeTab === "yms" || activeTab === "fdc") && (
        <div className="px-3 sm:px-4 py-1.5 bg-indigo-50/70 dark:bg-indigo-950/35 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1.5 sm:gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 text-indigo-950 dark:text-indigo-100 min-w-0 flex-1">
            <span className="px-1.5 py-0.5 rounded bg-indigo-600 text-white text-[10px] font-bold shrink-0">
              全局上下文联动
            </span>
            <span className="font-mono text-[11px] break-words sm:truncate max-w-full">
              {activeContext?.scenarioId ? `场景 ${activeContext.scenarioId}` : "自由探索模式"}
              {activeContext?.incidentId ? ` · 工单 ${activeContext.incidentId}` : ""}
              {activeContext?.lotId ? ` · 批次 ${activeContext.lotId}` : ""}
              {activeContext?.waferId ? ` · 晶圆 ${activeContext.waferId}` : ""}
              {activeContext?.chamber ? ` · 腔室 ${activeContext.chamber}` : ""}
              {activeContext?.fdcWaferId ? ` · FDC ${activeContext.fdcWaferId}` : ""}
            </span>
          </div>
          <div className="flex flex-wrap items-center justify-end gap-1.5 shrink-0 w-full sm:w-auto">
            {activeTab === "yms" ? (
              <button
                type="button"
                onClick={() => onTabChange("fdc")}
                className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded border border-sky-300 dark:border-sky-500/40 bg-white dark:bg-slate-900 hover:bg-sky-50 dark:hover:bg-sky-500/15 text-sky-700 dark:text-sky-300 text-[11px] font-semibold transition"
              >
                同批切至 FDC 波形台
              </button>
            ) : (
              <button
                type="button"
                onClick={() => onTabChange("yms")}
                className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded border border-indigo-300 dark:border-indigo-500/40 bg-white dark:bg-slate-900 hover:bg-indigo-50 dark:hover:bg-indigo-500/15 text-indigo-700 dark:text-indigo-300 text-[11px] font-semibold transition"
              >
                同批切至 YMS 良率台
              </button>
            )}
            <button
              type="button"
              onClick={() =>
                onEscalateFromContext
                  ? onEscalateFromContext(activeTab)
                  : onTabChange("workbench")
              }
              className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-bold inline-flex items-center gap-1 transition"
            >
              <span>{incidentId ? "回到总控工单" : "送入总控仲裁排程"}</span>
              <ArrowUpRight className="w-3 h-3" />
            </button>
          </div>
        </div>
      )}
    </header>
  );
}
