import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Database,
  Eye,
  EyeOff,
  FlaskConical,
  History,
  PanelLeftClose,
  PanelLeftOpen,
  Play,
  Radio,
  RefreshCw,
  Search,
  SlidersHorizontal,
  Square,
  Star,
  X,
  XCircle,
  Zap,
} from "lucide-react";

const CATEGORY_TABS = [
  { id: "featured", label: "★ 精选" },
  { id: "conflict_a_confounder", label: "冲突A" },
  { id: "conflict_b_subthreshold", label: "冲突B" },
  { id: "conflict_c_composite", label: "冲突C" },
  { id: "normal_fast_pass", label: "快路径" },
  { id: "unresolved_abstain", label: "弃权" },
  { id: "all", label: "全部" },
];

const CATEGORY_META = {
  conflict_a_confounder: {
    badge: "冲突A · 混杂",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40",
  },
  conflict_b_subthreshold: {
    badge: "冲突B · 降阈",
    cls: "bg-orange-100 text-orange-900 border-orange-300 dark:bg-orange-500/20 dark:text-orange-200 dark:border-orange-500/40",
  },
  conflict_c_composite: {
    badge: "冲突C · 双源",
    cls: "bg-purple-100 text-purple-900 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40",
  },
  normal_fast_pass: {
    badge: "0-Token 快路径",
    cls: "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40",
  },
  unresolved_abstain: {
    badge: "低信度弃权",
    cls: "bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40",
  },
  aligned_single_root: {
    badge: "单源一致",
    cls: "bg-sky-100 text-sky-900 border-sky-300 dark:bg-sky-500/20 dark:text-sky-200 dark:border-sky-500/40",
  },
  blind_sealed: {
    badge: "盲盒密封",
    cls: "bg-indigo-100 text-indigo-900 border-indigo-300 dark:bg-indigo-500/20 dark:text-indigo-200 dark:border-indigo-500/40",
  },
};

const HISTORY_FILTER_TABS = [
  { id: "all", label: "全部" },
  { id: "awaiting_hitl", label: "待签批" },
  { id: "approved", label: "已签发" },
  { id: "rejected", label: "已驳回" },
  { id: "sim", label: "实测注入" },
];

const INCIDENT_STATUS_BADGE = {
  approved: {
    text: "已签发",
    cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300",
  },
  rejected: {
    text: "已驳回",
    cls: "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-300",
  },
  awaiting_hitl: {
    text: "待签批",
    cls: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-300",
  },
  running: {
    text: "会诊中",
    cls: "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300",
  },
  fast_pass_normal: {
    text: "快路径",
    cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300",
  },
  escalated_human_council: {
    text: "人工会诊",
    cls: "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-300",
  },
  resolved: {
    text: "待签批",
    cls: "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-300",
  },
};

function checkAgentOnline(agent) {
  if (!agent) return false;
  if (agent.online === true || agent.healthy === true || agent.reachable === true) return true;
  const st = String(agent.status || agent.live_status || agent.state || "").toLowerCase();
  return ["online", "online_inprocess", "ok", "healthy", "ready", "live", "connected"].includes(st);
}

export default function IncidentSidebar({
  collapsed = false,
  onToggleCollapse,
  transportMode,
  onTransportModeChange,
  scenarios,
  scenariosLoading,
  selectedScenarioId,
  onSelectScenario,
  onStartConsultation,
  onCancelStream,
  streaming,
  isAwaitingHitl = false,
  forceDeep,
  onToggleForceDeep,
  mesh,
  health,
  incidents,
  filteredIncidents = null,
  filteredIncidentsTotal = null,
  historyFilter = "all",
  historyQuery = "",
  historyFilterLoading = false,
  historyFilterError = "",
  onHistoryFilterChange,
  onHistoryQueryChange,
  onRetryHistoryFilter,
  activeIncidentId,
  activeStage = "verdict",
  ledgerSummary = null,
  onSelectIncident,
  onOpenLedger = null,
  onRefreshMesh,
  onOpenYms,
  onOpenFdc,
  onOpenSimInjector,
}) {
  const [railMode, setRailMode] = useState("scenarios");
  const [categoryFilter, setCategoryFilter] = useState("featured");
  const [blindMode, setBlindMode] = useState(true);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [debugOpen, setDebugOpen] = useState(false);
  const [localHistoryInput, setLocalHistoryInput] = useState(historyQuery || "");
  const queryDebounceRef = useRef(null);

  useEffect(() => {
    setLocalHistoryInput(historyQuery || "");
  }, [historyQuery]);

  useEffect(() => {
    return () => {
      if (queryDebounceRef.current) clearTimeout(queryDebounceRef.current);
    };
  }, []);

  const handleHistorySearchInput = (val) => {
    setLocalHistoryInput(val);
    if (queryDebounceRef.current) clearTimeout(queryDebounceRef.current);
    if (!onHistoryQueryChange) return;
    if (!val.trim()) {
      onHistoryQueryChange("");
      return;
    }
    queryDebounceRef.current = setTimeout(() => {
      onHistoryQueryChange(val);
    }, 220);
  };

  const hasActiveHistoryFilter = historyFilter !== "all" || Boolean((historyQuery || "").trim());
  const displayedIncidents = useMemo(() => {
    if (Array.isArray(filteredIncidents)) return filteredIncidents;
    return Array.isArray(incidents) ? incidents : [];
  }, [filteredIncidents, incidents]);
  const totalIncidentCount = Number(
    ledgerSummary?.total_incidents ?? (Array.isArray(incidents) ? incidents.length : 0)
  );
  const ledgerApprovedCount = Number(ledgerSummary?.approved_count ?? 0);
  const matchedIncidentCount =
    hasActiveHistoryFilter && typeof filteredIncidentsTotal === "number"
      ? filteredIncidentsTotal
      : displayedIncidents.length;

  const visibleTabs = useMemo(() => {
    const list = Array.isArray(scenarios) ? scenarios : [];
    if (blindMode) {
      const tabs = [{ id: "featured", label: "★ 精选" }];
      if (list.some((s) => s.is_simulated)) {
        tabs.push({ id: "sim_only", label: "盲测单" });
      }
      tabs.push({ id: "all", label: "全部" });
      return tabs;
    }
    return CATEGORY_TABS.filter((t) => {
      if (t.id === "all" || t.id === "featured") return true;
      return list.some((s) => s.category === t.id);
    });
  }, [scenarios, blindMode]);

  useEffect(() => {
    if (!visibleTabs.some((t) => t.id === categoryFilter)) {
      setCategoryFilter("featured");
    }
  }, [visibleTabs, categoryFilter]);

  const filteredScenarios = useMemo(() => {
    const list = Array.isArray(scenarios) ? scenarios : [];
    if (categoryFilter === "all") return list;
    if (categoryFilter === "sim_only") return list.filter((s) => s.is_simulated);
    if (categoryFilter === "featured") {
      const feat = list.filter((s) => s.featured);
      return feat.length > 0 ? feat : list.slice(0, 8);
    }
    if (blindMode) return list;
    return list.filter((s) => s.category === categoryFilter);
  }, [scenarios, categoryFilter, blindMode]);

  const scenarioClosureMap = useMemo(() => {
    const map = new Map();
    (Array.isArray(incidents) ? incidents : []).forEach((inc) => {
      const sid = String(inc?.scenario_id || "").trim().toUpperCase();
      if (!sid || map.has(sid)) return;
      const st = String(inc?.hitl_status || "").toLowerCase();
      map.set(sid, st === "approved" || st === "rejected" ? st : "pending");
    });
    return map;
  }, [incidents]);

  const meshAgents = Array.isArray(mesh?.agents) ? mesh.agents : [];
  const ymsAgent = meshAgents.find((a) => (a.agent_id || a.id || "").includes("yms"));
  const fdcAgent = meshAgents.find((a) => (a.agent_id || a.id || "").includes("fdc"));
  const mcpAgent = meshAgents.find((a) => (a.agent_id || a.id || "").includes("dispatch") || (a.agent_id || a.id || "").includes("mcp"));

  const ymsLiveOnline = checkAgentOnline(ymsAgent);
  const fdcLiveOnline = checkAgentOnline(fdcAgent);
  const mcpReady = health?.cpsat_ready !== false && (mcpAgent ? checkAgentOnline(mcpAgent) : true);

  const renderHeartbeatPill = (label, liveUp, isLocalMcp = false, onOpen = null) => {
    if (isLocalMcp) {
      return (
        <div className="flex items-center justify-between px-2 py-1 rounded-md bg-slate-50 dark:bg-slate-950/70 border border-slate-200/90 dark:border-slate-800 text-[10px]">
          <span className="font-mono font-medium text-slate-700 dark:text-slate-200 truncate">{label}</span>
          <span className="inline-flex items-center gap-1 font-medium text-emerald-700 dark:text-emerald-300 shrink-0">
            <span className={`w-1.5 h-1.5 rounded-full ${mcpReady ? "bg-emerald-500" : "bg-slate-400"}`} />
            {mcpReady ? "CP-SAT 在线" : "初始化中"}
          </span>
        </div>
      );
    }

    const isSnapshot = transportMode === "snapshot";
    let dotCls = "bg-emerald-500 animate-pulse";
    let statusLabel = "实时在线";
    let textCls = "text-emerald-700 dark:text-emerald-300";

    if (!liveUp && isSnapshot) {
      dotCls = "bg-sky-500";
      statusLabel = "快照就绪";
      textCls = "text-sky-700 dark:text-sky-300";
    } else if (!liveUp && !isSnapshot) {
      dotCls = "bg-amber-500";
      statusLabel = "离线降级";
      textCls = "text-amber-700 dark:text-amber-300";
    }

    return (
      <div className="flex items-center justify-between gap-1.5 px-2 py-1 rounded-md bg-slate-50 dark:bg-slate-950/70 border border-slate-200/90 dark:border-slate-800 text-[10px]">
        <span className="font-mono font-medium text-slate-700 dark:text-slate-200 truncate">{label}</span>
        <div className="flex items-center gap-1 shrink-0">
          <span className={`inline-flex items-center gap-1 font-medium ${textCls}`}>
            <span className={`w-1.5 h-1.5 rounded-full ${dotCls}`} />
            {statusLabel}
          </span>
          {onOpen && (
            <button
              type="button"
              onClick={onOpen}
              className="px-1 py-0.5 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 hover:border-indigo-400 text-[10px] font-semibold text-indigo-700 dark:text-indigo-300 inline-flex items-center gap-0.5 transition"
            >
              <span>进</span>
              <ArrowUpRight className="w-2.5 h-2.5" />
            </button>
          )}
        </div>
      </div>
    );
  };

  // Collapsed desktop rail (maximizes wide focus stage to ~96% width)
  if (collapsed) {
    return (
      <aside className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex lg:flex-col items-center justify-between lg:justify-start gap-2 p-2 lg:h-full shrink-0">
        <button
          type="button"
          onClick={onToggleCollapse}
          title="展开场景工单栏"
          aria-label="展开场景工单栏"
          className="min-h-[34px] lg:min-h-0 px-2.5 py-1.5 lg:p-1.5 rounded-lg border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/30 text-indigo-700 dark:text-indigo-200 transition inline-flex items-center gap-1.5 text-xs font-bold"
        >
          <PanelLeftOpen className="w-4 h-4 shrink-0" />
          <span className="lg:hidden">展开场景工单栏 ({selectedScenarioId || "选择场景"})</span>
        </button>
        {selectedScenarioId && (
          <span className="hidden lg:inline-block px-1 py-1 rounded bg-slate-100 dark:bg-slate-800 font-mono text-[10px] font-bold text-indigo-700 dark:text-indigo-300 [writing-mode:vertical-rl]">
            {selectedScenarioId}
          </span>
        )}
        <button
          type="button"
          disabled={!selectedScenarioId || streaming}
          onClick={onStartConsultation}
          title={`重新运行 ${selectedScenarioId || "当前场景"}`}
          className="min-h-[34px] min-w-[34px] lg:min-h-0 lg:min-w-0 p-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-45 text-white transition inline-flex items-center justify-center"
        >
          <Play className="w-3.5 h-3.5 fill-current" />
        </button>
      </aside>
    );
  }

  return (
    <aside
      className={`bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden ${
        !historyOpen && !debugOpen
          ? "max-h-[360px] sm:max-h-[420px] lg:max-h-none"
          : "lg:max-h-none"
      }`}
    >
      {/* 1. Compact Header + Collapse Toggle + Top Dual-Mode Switcher + Category Chips */}
      <div className="p-2.5 border-b border-slate-200 dark:border-slate-800 space-y-2 shrink-0">
        <div className="flex items-center justify-between gap-1.5">
          <span className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5 min-w-0">
            <Radio className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400 shrink-0" />
            <span className="truncate">场景工单池</span>
          </span>
          <div className="flex items-center gap-1 shrink-0">
            {onOpenSimInjector && (
              <button
                type="button"
                disabled={streaming}
                onClick={onOpenSimInjector}
                title={
                  streaming
                    ? "会诊流执行中，请等待完成或中止后再注入/清空仿真数据"
                    : "按公开工业基准向三系统沙箱注入新测试工单"
                }
                className="min-h-[32px] sm:min-h-0 px-2 sm:px-1.5 py-1 sm:py-0.5 rounded-md border border-indigo-300 dark:border-indigo-500/50 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 disabled:opacity-50 disabled:cursor-not-allowed text-indigo-700 dark:text-indigo-200 text-[10px] font-bold inline-flex items-center gap-0.5 transition"
              >
                <FlaskConical className="w-3 h-3 shrink-0" />
                <span>+ 注入实测单</span>
              </button>
            )}
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
              {(scenarios || []).length}
            </span>
            {onToggleCollapse && (
              <button
                type="button"
                onClick={onToggleCollapse}
                title="收起左栏以放大主舞台"
                aria-label="收起场景工单栏"
                className="min-h-[32px] min-w-[32px] sm:min-h-0 sm:min-w-0 p-1 rounded-md border border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-500 dark:text-slate-400 transition inline-flex items-center justify-center"
              >
                <PanelLeftClose className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        </div>

        {/* Top Dual-Mode Switcher: Scenario Triggers vs Full-Height Operations Queue */}
        <div
          role="tablist"
          aria-label="左侧工作栏模式切换"
          className="grid grid-cols-2 gap-1 p-0.5 rounded-lg bg-slate-100 dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
        >
          <button
            type="button"
            role="tab"
            aria-selected={railMode === "scenarios"}
            onClick={() => setRailMode("scenarios")}
            className={`min-h-[32px] sm:min-h-0 px-2 py-1 rounded-md text-[10px] font-bold transition inline-flex items-center justify-center gap-1 ${
              railMode === "scenarios"
                ? "bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-200 shadow-sm"
                : "text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-800/60"
            }`}
          >
            <span>场景触发</span>
            <span className="font-mono text-[9px] opacity-80">{(scenarios || []).length}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={railMode === "ledger"}
            onClick={() => setRailMode("ledger")}
            className={`min-h-[32px] sm:min-h-0 px-2 py-1 rounded-md text-[10px] font-bold transition inline-flex items-center justify-center gap-1 ${
              railMode === "ledger"
                ? "bg-white dark:bg-slate-800 text-emerald-700 dark:text-emerald-300 shadow-sm"
                : "text-slate-600 dark:text-slate-400 hover:bg-slate-200/70 dark:hover:bg-slate-800/60"
            }`}
          >
            <span>工单台账</span>
            <span className="font-mono text-[9px] opacity-80">{totalIncidentCount}</span>
          </button>
        </div>

        {railMode === "scenarios" && (
        <div className="flex items-center justify-between gap-1.5">
          <div className="flex flex-wrap gap-1 min-w-0">
            {visibleTabs.map((tab) => {
              const active = categoryFilter === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setCategoryFilter(tab.id)}
                  className={`min-h-[32px] sm:min-h-0 px-2 sm:px-1.5 py-1 sm:py-0.5 rounded text-[10px] font-semibold border transition ${
                    active
                      ? "bg-indigo-600 text-white border-indigo-600 dark:bg-indigo-500 dark:border-indigo-500"
                      : "bg-slate-50 dark:bg-slate-800/70 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>
          <button
            type="button"
            onClick={() => {
              const next = !blindMode;
              setBlindMode(next);
              if (next && !["featured", "sim_only", "all"].includes(categoryFilter)) {
                setCategoryFilter("featured");
              }
            }}
            title={blindMode ? "当前为盲测模式（隐藏冲突分类与答案剧透）；点击切到演示标签视角" : "当前显示演示标签；点击切回盲测无剧透视角"}
            className={`min-h-[32px] sm:min-h-0 px-2 sm:px-1.5 py-1 sm:py-0.5 rounded text-[10px] font-semibold border inline-flex items-center gap-1 shrink-0 transition ${
              blindMode
                ? "bg-slate-900 text-white border-slate-900 dark:bg-indigo-500/25 dark:text-indigo-200 dark:border-indigo-400/50"
                : "bg-amber-50 text-amber-800 border-amber-300 dark:bg-amber-500/15 dark:text-amber-200 dark:border-amber-500/40"
            }`}
          >
            {blindMode ? <EyeOff className="w-2.5 h-2.5" /> : <Eye className="w-2.5 h-2.5" />}
            <span>{blindMode ? "盲测" : "标签"}</span>
          </button>
        </div>
        )}
      </div>

      {/* 2. Slim Scenario List OR Full-Height Incident Operations Queue */}
      {railMode === "ledger" ? (
        <div className="flex-1 overflow-y-auto p-2 space-y-2 min-h-[120px] max-h-[260px] lg:min-h-0 lg:max-h-none flex flex-col">
          {onOpenLedger && (
            <button
              type="button"
              onClick={onOpenLedger}
              className={`w-full min-h-[32px] sm:min-h-0 px-2.5 py-1.5 rounded-lg border text-[11px] font-bold flex items-center justify-between gap-1 transition shrink-0 ${
                activeStage === "ledger"
                  ? "bg-emerald-700 text-white border-emerald-700 shadow-sm"
                  : "bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-500/15 dark:hover:bg-emerald-500/25 border-emerald-300 dark:border-emerald-500/50 text-emerald-900 dark:text-emerald-200"
              }`}
            >
              <span className="inline-flex items-center gap-1 truncate">
                <History className="w-3.5 h-3.5 shrink-0" />
                <span>展开全宽闭环台账</span>
              </span>
              <span className="text-[10px] font-mono shrink-0">
                已签 {ledgerApprovedCount}
              </span>
            </button>
          )}
          <div className="flex flex-wrap gap-1 shrink-0" role="group" aria-label="左侧工单台账筛选">
            {HISTORY_FILTER_TABS.map((tab) => {
              const active = historyFilter === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => onHistoryFilterChange && onHistoryFilterChange(tab.id)}
                  className={`min-h-[28px] sm:min-h-0 px-1.5 py-0.5 rounded text-[9px] font-semibold border transition ${
                    active
                      ? "bg-indigo-600 text-white border-indigo-600"
                      : "bg-slate-50 hover:bg-slate-100 dark:bg-slate-800/70 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700"
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>
          <div className="flex-1 overflow-y-auto space-y-1.5">
            {displayedIncidents.length === 0 ? (
              <div className="py-6 text-center text-[11px] text-slate-500 dark:text-slate-400">
                暂无匹配工单
              </div>
            ) : (
              displayedIncidents.slice(0, 30).map((inc) => {
                const incId = inc.incident_id || inc.id;
                const isCurr = incId === activeIncidentId;
                const rawSt =
                  inc.hitl_status === "approved" || inc.hitl_status === "rejected"
                    ? inc.hitl_status
                    : inc.status || "resolved";
                const badge = INCIDENT_STATUS_BADGE[rawSt] || {
                  text: rawSt,
                  cls: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300",
                };
                return (
                  <button
                    key={incId}
                    type="button"
                    onClick={() => onSelectIncident(incId)}
                    className={`w-full p-2 rounded-lg border text-left space-y-1 transition ${
                      isCurr
                        ? "bg-indigo-50/90 dark:bg-indigo-500/15 border-indigo-500 text-indigo-950 dark:text-indigo-100"
                        : "bg-slate-50/70 dark:bg-slate-950/60 border-slate-200 dark:border-slate-800 hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-800 dark:text-slate-200"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-mono text-[11px] font-bold truncate">
                        {inc.scenario_id || "-"} · {incId.slice(-8)}
                      </span>
                      <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold shrink-0 ${badge.cls}`}>
                        {badge.text}
                      </span>
                    </div>
                    <div className="flex items-center justify-between gap-1 text-[10px] font-mono text-slate-500 dark:text-slate-400">
                      <span className="truncate">{inc.primary_root_label || inc.lot_id || "-"}</span>
                      {inc.rescued_wafers > 0 && (
                        <span className="text-emerald-700 dark:text-emerald-400 font-semibold shrink-0">
                          救{inc.rescued_wafers}片
                        </span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      ) : (
      <div className="flex-1 overflow-y-auto p-2 space-y-1.5 min-h-[96px] max-h-[176px] sm:max-h-[220px] lg:min-h-0 lg:max-h-none">
        {scenariosLoading ? (
          <div className="py-6 text-center text-xs text-slate-500 animate-pulse">
            加载评测场景中...
          </div>
        ) : filteredScenarios.length === 0 ? (
          <div className="py-6 text-center text-xs text-slate-500">暂无匹配场景</div>
        ) : (
          filteredScenarios.map((scen) => {
            const selected = scen.scenario_id === selectedScenarioId;
            const closureState = scenarioClosureMap.get(String(scen.scenario_id || "").trim().toUpperCase()) || "";
            const hideSpoilers = blindMode || Boolean(scen.blind_sealed);
            const cat =
              closureState === "approved"
                ? {
                    badge: "已签发 ✓",
                    cls: "bg-emerald-100 text-emerald-900 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40",
                  }
                : closureState === "rejected"
                ? {
                    badge: "已驳回",
                    cls: "bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40",
                  }
                : hideSpoilers
                ? scen.is_simulated
                  ? {
                      badge: "盲盒密封",
                      cls: "bg-indigo-100 text-indigo-900 border-indigo-300 dark:bg-indigo-500/20 dark:text-indigo-200 dark:border-indigo-500/40",
                    }
                  : {
                      badge: "待仲裁",
                      cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
                    }
                : CATEGORY_META[scen.category] || {
                    badge: scen.category || "常规",
                    cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
                  };
            const displayTitle = hideSpoilers
              ? scen.is_simulated
                ? `待仲裁盲测单 · ${scen.lot_id || scen.scenario_id}`
                : `批次 ${scen.lot_id || scen.scenario_id} CP 良率异常告警`
              : scen.title || `${scen.lot_id} 异常会诊`;
            return (
              <button
                key={scen.scenario_id}
                type="button"
                onClick={() => onSelectScenario(scen.scenario_id)}
                className={`w-full text-left p-2 rounded-lg border transition-all block min-w-0 ${
                  selected
                    ? "bg-indigo-50/90 dark:bg-indigo-500/15 border-indigo-500 dark:border-indigo-400 ring-1 ring-indigo-500/30 shadow-sm"
                    : closureState === "approved"
                    ? "bg-emerald-50/45 dark:bg-emerald-950/20 border-emerald-200/85 dark:border-emerald-500/35 hover:border-emerald-400 dark:hover:border-emerald-400"
                    : "bg-slate-50/60 dark:bg-slate-950/50 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700"
                }`}
              >
                <div className="flex items-center justify-between gap-1 mb-0.5">
                  <div className="flex items-center gap-1 min-w-0">
                    {closureState === "approved" && (
                      <CheckCircle2 className="w-3 h-3 text-emerald-700 dark:text-emerald-400 shrink-0" />
                    )}
                    {closureState === "rejected" && (
                      <XCircle className="w-3 h-3 text-rose-700 dark:text-rose-400 shrink-0" />
                    )}
                    <span className="font-mono text-[11px] font-bold text-indigo-700 dark:text-indigo-300 shrink-0">
                      {scen.scenario_id}
                    </span>
                    {scen.featured && (
                      <Star className="w-2.5 h-2.5 text-amber-500 fill-amber-400 shrink-0" />
                    )}
                  </div>
                  <span className={`px-1.5 py-0.5 rounded border text-[9px] font-semibold shrink-0 ${cat.cls}`}>
                    {cat.badge}
                  </span>
                </div>
                <div className="text-[11px] font-bold text-slate-900 dark:text-slate-100 leading-snug line-clamp-1">
                  {displayTitle}
                </div>
                <div className="flex items-center justify-between gap-1 mt-1 text-[10px] font-mono text-slate-500 dark:text-slate-400">
                  <span className="truncate">{scen.lot_id || "-"}</span>
                  {closureState === "approved" ? (
                    <span className="text-emerald-700 dark:text-emerald-400 font-sans font-bold shrink-0">
                      已签发落地
                    </span>
                  ) : closureState === "rejected" ? (
                    <span className="text-rose-700 dark:text-rose-400 font-sans font-bold shrink-0">
                      已驳回入库
                    </span>
                  ) : scen.is_simulated ? (
                    <span className="px-1 py-0.5 rounded bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200 font-sans font-bold text-[9px] shrink-0">
                      Live 盲测
                    </span>
                  ) : hideSpoilers ? (
                    <span className="text-slate-500 dark:text-slate-400 font-sans shrink-0">待排查</span>
                  ) : scen.should_quarantine_etch_chamber ? (
                    <span className="text-rose-600 dark:text-rose-400 font-semibold shrink-0">
                      {scen.should_quarantine_etch_chamber}
                    </span>
                  ) : (
                    <span className="text-emerald-700 dark:text-emerald-400 shrink-0">免停保护</span>
                  )}
                </div>
              </button>
            );
          })
        )}
      </div>
      )}

      {/* 3. Launch CTA */}
      <div className="p-2.5 border-t border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-950/60 shrink-0">
        {streaming ? (
          <button
            type="button"
            onClick={onCancelStream}
            className="w-full py-2 px-3 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold shadow-sm flex items-center justify-center gap-1.5 transition"
          >
            <Square className="w-3.5 h-3.5 fill-current" />
            <span>中止会诊流</span>
          </button>
        ) : (
          <button
            type="button"
            disabled={!selectedScenarioId}
            onClick={onStartConsultation}
            className={`w-full py-2 px-3 rounded-lg disabled:opacity-50 disabled:cursor-not-allowed text-xs font-bold flex items-center justify-center gap-1.5 transition ${
              isAwaitingHitl
                ? "border border-indigo-300 dark:border-indigo-500/50 bg-indigo-50/70 hover:bg-indigo-100 dark:bg-indigo-500/10 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-200"
                : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
            }`}
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            <span>{isAwaitingHitl ? "重跑选中场景会诊" : "启动多 Agent 联合会诊"}</span>
          </button>
        )}
      </div>

      {/* 4. Collapsible Historical Incidents & Engineering Debug Drawer (Zero Clutter Default) */}
      <div className="border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 divide-y divide-slate-200/80 dark:divide-slate-800 shrink-0">
        {/* Collapsible History + Direct Jump to Full-Width Stage 4 Ledger */}
        <div>
          <div className="flex items-center justify-between">
            <button
              type="button"
              onClick={() => setHistoryOpen((v) => !v)}
              aria-expanded={historyOpen}
              className="flex-1 min-h-[34px] sm:min-h-0 px-2.5 py-2 sm:py-1.5 flex items-center justify-between text-[11px] font-bold text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/60 transition"
            >
              <span className="inline-flex items-center gap-1.5">
                {historyOpen ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                <History className="w-3 h-3 text-indigo-500" />
                历史会诊回看
              </span>
              <span className="text-[10px] font-mono text-slate-400">
                {hasActiveHistoryFilter ? `${matchedIncidentCount}/${totalIncidentCount}` : `${totalIncidentCount} 条`}
              </span>
            </button>
            {onOpenLedger && (
              <button
                type="button"
                onClick={onOpenLedger}
                title="在主舞台展开全宽历史处置汇总与复盘台账"
                className="min-h-[34px] sm:min-h-0 px-2 py-1.5 sm:py-1 mr-1.5 rounded text-[10px] font-bold text-emerald-700 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-500/20 inline-flex items-center gap-0.5 shrink-0 transition"
              >
                <span>全宽台账</span>
                <ArrowUpRight className="w-3 h-3" />
              </button>
            )}
          </div>
          {historyOpen && (
            <div className="px-2 pb-2 space-y-1.5">
              {/* Compact Server-Backed Quick Filter Chips */}
              <div className="flex flex-wrap gap-1" role="group" aria-label="历史工单状态筛选">
                {HISTORY_FILTER_TABS.map((tab) => {
                  const active = historyFilter === tab.id;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => onHistoryFilterChange && onHistoryFilterChange(tab.id)}
                      className={`px-1.5 py-0.5 rounded text-[9px] font-semibold border transition ${
                        active
                          ? "bg-indigo-600 text-white border-indigo-600 dark:bg-indigo-500 dark:border-indigo-500"
                          : "bg-slate-50 dark:bg-slate-800/70 text-slate-600 dark:text-slate-300 border-slate-200 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800"
                      }`}
                    >
                      {tab.label}
                    </button>
                  );
                })}
              </div>

              {/* Compact Scenario / Lot / Incident ID Search */}
              <div className="relative">
                <Search className="w-3 h-3 text-slate-400 absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="text"
                  value={localHistoryInput}
                  onChange={(e) => handleHistorySearchInput(e.target.value)}
                  placeholder="按场景 / 批次 / 工单号筛选…"
                  aria-label="筛选历史会诊工单"
                  className="w-full pl-6 pr-6 py-1 rounded border border-slate-200 dark:border-slate-700 bg-slate-50/80 dark:bg-slate-950/70 text-[10px] text-slate-800 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:border-indigo-400"
                />
                {localHistoryInput && (
                  <button
                    type="button"
                    aria-label="清空历史工单搜索"
                    onClick={() => handleHistorySearchInput("")}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600 dark:hover:text-slate-200"
                  >
                    <X className="w-3 h-3" />
                  </button>
                )}
              </div>

              {historyFilterError && (
                <div className="px-2 py-1 rounded border border-rose-300 dark:border-rose-500/40 bg-rose-50/80 dark:bg-rose-950/30 text-[10px] text-rose-700 dark:text-rose-200 flex items-center justify-between gap-1.5">
                  <span className="truncate">{historyFilterError}</span>
                  {onRetryHistoryFilter && (
                    <button
                      type="button"
                      onClick={onRetryHistoryFilter}
                      className="px-1.5 py-0.5 rounded bg-rose-600 text-white text-[9px] font-semibold shrink-0"
                    >
                      重试
                    </button>
                  )}
                </div>
              )}

              <div className="max-h-36 overflow-y-auto space-y-1">
                {historyFilterLoading ? (
                  <div className="text-[10px] text-slate-400 py-2 text-center animate-pulse">
                    正在服务端筛选历史工单...
                  </div>
                ) : displayedIncidents.length === 0 ? (
                  <div className="text-[10px] text-slate-400 py-1.5 px-2 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded space-y-1">
                    <div>{hasActiveHistoryFilter ? "暂无符合条件的会诊工单" : "尚无历史会诊工单"}</div>
                    {hasActiveHistoryFilter && (
                      <button
                        type="button"
                        onClick={() => {
                          setLocalHistoryInput("");
                          if (onHistoryFilterChange) onHistoryFilterChange("all");
                          if (onHistoryQueryChange) onHistoryQueryChange("");
                        }}
                        className="text-indigo-600 dark:text-indigo-400 font-semibold hover:underline"
                      >
                        重置筛选
                      </button>
                    )}
                  </div>
                ) : (
                  displayedIncidents.slice(0, 20).map((inc) => {
                    const incId = inc.incident_id || inc.id;
                    const isCurr = incId === activeIncidentId;
                    const isSim = Boolean(
                      inc.is_simulated || String(inc.scenario_id || "").toUpperCase().startsWith("SIM-")
                    );
                    const rawSt =
                      inc.hitl_status === "approved" || inc.hitl_status === "rejected"
                        ? inc.hitl_status
                        : inc.status || inc.arbitration?.status || "resolved";
                    const badge = INCIDENT_STATUS_BADGE[rawSt] || {
                      text: rawSt,
                      cls: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300",
                    };
                    return (
                      <button
                        key={incId}
                        type="button"
                        onClick={() => onSelectIncident(incId)}
                        className={`w-full px-2 py-1 rounded border text-left flex items-center justify-between gap-1 text-[10px] transition ${
                          isCurr
                            ? "bg-indigo-50 dark:bg-indigo-500/15 border-indigo-400 text-indigo-900 dark:text-indigo-100"
                            : "bg-slate-50/70 dark:bg-slate-950/60 border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
                        }`}
                      >
                        <span className="font-mono truncate inline-flex items-center gap-1 min-w-0">
                          {isSim && (
                            <span className="px-1 py-0.2 rounded bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200 font-sans text-[8px] font-bold shrink-0">
                              实测
                            </span>
                          )}
                          <span className="truncate">
                            {inc.scenario_id ? `${inc.scenario_id} · ` : ""}
                            {incId.slice(-8)}
                          </span>
                        </span>
                        <span className={`px-1 py-0.5 rounded text-[9px] font-medium shrink-0 ${badge.cls}`}>
                          {badge.text}
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            </div>
          )}
        </div>

        {/* Collapsible Engineering / Live Mesh Drawer */}
        <div>
          <button
            type="button"
            onClick={() => setDebugOpen((v) => !v)}
            aria-expanded={debugOpen}
            className="w-full min-h-[34px] sm:min-h-0 px-2.5 py-2 sm:py-1.5 flex items-center justify-between text-[11px] font-bold text-slate-700 dark:text-slate-300 hover:bg-slate-50 dark:hover:bg-slate-800/60 transition"
          >
            <span className="inline-flex items-center gap-1.5">
              {debugOpen ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
              <SlidersHorizontal className="w-3 h-3 text-slate-500" />
              联调与节点状态
            </span>
            <span className="inline-flex items-center gap-1 text-[10px] font-mono text-slate-500">
              <span
                className={`w-1.5 h-1.5 rounded-full ${
                  transportMode === "live" ? "bg-emerald-500 animate-pulse" : "bg-sky-500"
                }`}
              />
              {transportMode === "live" ? "Live" : "Snapshot"}
            </span>
          </button>
          {debugOpen && (
            <div className="px-2.5 pb-2.5 pt-1 space-y-2 bg-slate-50/50 dark:bg-slate-950/40">
              <div
                role="group"
                aria-label="A2A 传输模式切换"
                className="grid grid-cols-2 gap-1 p-0.5 rounded-lg bg-slate-100 dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
              >
                <button
                  type="button"
                  onClick={() => onTransportModeChange("snapshot")}
                  className={`px-1.5 py-1 rounded text-[10px] font-semibold transition flex items-center justify-center gap-1 ${
                    transportMode === "snapshot"
                      ? "bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400"
                  }`}
                >
                  <Database className="w-3 h-3 shrink-0" />
                  <span>Snapshot</span>
                </button>
                <button
                  type="button"
                  onClick={() => onTransportModeChange("live")}
                  className={`px-1.5 py-1 rounded text-[10px] font-semibold transition flex items-center justify-center gap-1 ${
                    transportMode === "live"
                      ? "bg-white dark:bg-slate-800 text-emerald-700 dark:text-emerald-300 shadow-sm"
                      : "text-slate-600 dark:text-slate-400"
                  }`}
                >
                  <Zap className="w-3 h-3 shrink-0" />
                  <span>Live 联调</span>
                </button>
              </div>

              <label className="flex items-center gap-1.5 text-[10px] text-slate-600 dark:text-slate-400 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={forceDeep}
                  onChange={(e) => onToggleForceDeep(e.target.checked)}
                  className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                />
                <span>强制深度穿透快路径 (force_deep)</span>
              </label>

              <div className="space-y-1">
                <div className="flex items-center justify-between text-[10px] font-bold text-slate-600 dark:text-slate-400">
                  <span className="inline-flex items-center gap-1">
                    <Activity className="w-3 h-3 text-emerald-500" />
                    节点心跳
                  </span>
                  <button
                    type="button"
                    onClick={onRefreshMesh}
                    className="text-indigo-600 dark:text-indigo-400 hover:underline inline-flex items-center gap-0.5"
                  >
                    <RefreshCw className="w-2.5 h-2.5" />
                    探活
                  </button>
                </div>
                {renderHeartbeatPill("YMS (:8002)", ymsLiveOnline, false, onOpenYms)}
                {renderHeartbeatPill("FDC (:8001)", fdcLiveOnline, false, onOpenFdc)}
                {renderHeartbeatPill("FastMCP OR-Tools", true, true)}
              </div>
            </div>
          )}
        </div>
      </div>
    </aside>
  );
}
