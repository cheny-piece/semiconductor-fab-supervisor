import React, { useMemo, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  Database,
  History,
  Play,
  Radio,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
  Star,
  Zap,
} from "lucide-react";

const CATEGORY_TABS = [
  { id: "featured", label: "★ 精选推荐" },
  { id: "conflict_a_confounder", label: "冲突A:路由混杂" },
  { id: "conflict_b_subthreshold", label: "冲突B:亚阈值漂移" },
  { id: "conflict_c_composite", label: "冲突C:复合双源" },
  { id: "normal_fast_pass", label: "正常快路径" },
  { id: "unresolved_abstain", label: "弃权会诊" },
  { id: "aligned_single_root", label: "单源一致" },
  { id: "all", label: "全部" },
];

const CATEGORY_META = {
  conflict_a_confounder: {
    badge: "冲突A · 路由混杂",
    cls: "bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-500/20 dark:text-amber-200 dark:border-amber-500/40",
  },
  conflict_b_subthreshold: {
    badge: "冲突B · 亚阈值漂移",
    cls: "bg-orange-100 text-orange-900 border-orange-300 dark:bg-orange-500/20 dark:text-orange-200 dark:border-orange-500/40",
  },
  conflict_c_composite: {
    badge: "冲突C · 复合双源",
    cls: "bg-purple-100 text-purple-900 border-purple-300 dark:bg-purple-500/20 dark:text-purple-200 dark:border-purple-500/40",
  },
  normal_fast_pass: {
    badge: "0-Token 快路径",
    cls: "bg-emerald-100 text-emerald-900 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-200 dark:border-emerald-500/40",
  },
  unresolved_abstain: {
    badge: "低置信度弃权",
    cls: "bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-500/20 dark:text-rose-200 dark:border-rose-500/40",
  },
  aligned_single_root: {
    badge: "单源物理一致",
    cls: "bg-sky-100 text-sky-900 border-sky-300 dark:bg-sky-500/20 dark:text-sky-200 dark:border-sky-500/40",
  },
};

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
  activeIncidentId,
  onSelectIncident,
  onRefreshMesh,
  onOpenYms,
  onOpenFdc,
}) {
  const [categoryFilter, setCategoryFilter] = useState("featured");

  const visibleTabs = useMemo(() => {
    const hasAligned = (scenarios || []).some((s) => s.category === "aligned_single_root");
    return CATEGORY_TABS.filter((t) => t.id !== "aligned_single_root" || hasAligned);
  }, [scenarios]);

  const filteredScenarios = useMemo(() => {
    const list = Array.isArray(scenarios) ? scenarios : [];
    if (categoryFilter === "all") return list;
    if (categoryFilter === "featured") {
      const feat = list.filter((s) => Boolean(s.featured));
      return feat.length > 0 ? feat : list.slice(0, 6);
    }
    return list.filter((s) => s.category === categoryFilter);
  }, [scenarios, categoryFilter]);

  const agents = Array.isArray(mesh?.agents) ? mesh.agents : [];
  const ymsNode = agents.find(
    (a) =>
      String(a.agent_id || a.id || "").toLowerCase().includes("yms") ||
      String(a.url || a.base_url || a.endpoint || "").includes("8002")
  );
  const fdcNode = agents.find(
    (a) =>
      String(a.agent_id || a.id || "").toLowerCase().includes("fdc") ||
      String(a.url || a.base_url || a.endpoint || "").includes("8001")
  );

  const ymsLiveOnline = checkAgentOnline(ymsNode);
  const fdcLiveOnline = checkAgentOnline(fdcNode);
  const mcpReady =
    health?.cpsat_ready !== false &&
    (Boolean(health?.cpsat_ready) || (Array.isArray(mesh?.mcp_tools) && mesh.mcp_tools.length > 0) || Boolean(health));

  const renderHeartbeatPill = (label, liveUp, isLocalMcp = false, onOpen = null) => {
    if (isLocalMcp) {
      return (
        <div className="flex items-center justify-between px-2 py-1.5 rounded-md bg-slate-50 dark:bg-slate-950/70 border border-slate-200/90 dark:border-slate-800 text-[11px]">
          <span className="font-mono font-medium text-slate-700 dark:text-slate-200 truncate">{label}</span>
          <span className="inline-flex items-center gap-1.5 font-medium text-emerald-700 dark:text-emerald-300 shrink-0">
            <span className={`w-2 h-2 rounded-full ${mcpReady ? "bg-emerald-500 animate-pulse" : "bg-slate-400"}`} />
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
      <div className="flex items-center justify-between gap-1.5 px-2 py-1.5 rounded-md bg-slate-50 dark:bg-slate-950/70 border border-slate-200/90 dark:border-slate-800 text-[11px]">
        <span className="font-mono font-medium text-slate-700 dark:text-slate-200 truncate">{label}</span>
        <div className="flex items-center gap-1.5 shrink-0">
          <span className={`inline-flex items-center gap-1 font-medium ${textCls}`}>
            <span className={`w-2 h-2 rounded-full ${dotCls}`} />
            {statusLabel}
          </span>
          {onOpen && (
            <button
              type="button"
              onClick={onOpen}
              title={`同页秒切进入 ${label} 专家工作台`}
              className="px-1.5 py-0.5 rounded bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 hover:border-indigo-400 dark:hover:border-indigo-500 text-[10px] font-semibold text-indigo-700 dark:text-indigo-300 inline-flex items-center gap-0.5 transition"
            >
              <span>进入</span>
              <ArrowUpRight className="w-2.5 h-2.5" />
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <aside className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm flex flex-col min-w-0 lg:h-full overflow-hidden">
      {/* 1. Transport Mode Toggle */}
      <div className="p-3 border-b border-slate-200 dark:border-slate-800 space-y-2.5 shrink-0">
        <div className="flex items-center justify-between gap-1.5">
          <span className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5 min-w-0">
            <span className="w-4 h-4 rounded-full bg-indigo-600 text-white text-[10px] font-bold inline-flex items-center justify-center shrink-0">
              1
            </span>
            <Radio className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400 shrink-0" />
            <span className="truncate">场景工单池 · 异常触发</span>
          </span>
          <div className="flex items-center gap-1 shrink-0">
            {selectedScenarioId && (
              <span className="text-[10px] font-mono font-bold px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-500/20 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-500/30">
                {selectedScenarioId}
              </span>
            )}
            <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300">
              {(scenarios || []).length} 场景
            </span>
          </div>
        </div>

        <div
          role="group"
          aria-label="A2A 传输模式切换"
          className="grid grid-cols-2 gap-1 p-1 rounded-lg bg-slate-100 dark:bg-slate-950 border border-slate-200 dark:border-slate-800"
        >
          <button
            type="button"
            onClick={() => onTransportModeChange("snapshot")}
            className={`px-2 py-1.5 rounded-md text-[11px] font-semibold transition flex items-center justify-center gap-1 ${
              transportMode === "snapshot"
                ? "bg-white dark:bg-slate-800 text-indigo-700 dark:text-indigo-300 shadow-sm border border-slate-200/80 dark:border-slate-700"
                : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200"
            }`}
            title="读取真实子服务预录制的确定性 JSONL 快照，100% 零外部脆弱性"
          >
            <Database className="w-3 h-3 shrink-0" />
            <span className="truncate">Snapshot 离线确定性回放</span>
          </button>
          <button
            type="button"
            onClick={() => onTransportModeChange("live")}
            className={`px-2 py-1.5 rounded-md text-[11px] font-semibold transition flex items-center justify-center gap-1 ${
              transportMode === "live"
                ? "bg-white dark:bg-slate-800 text-emerald-700 dark:text-emerald-300 shadow-sm border border-slate-200/80 dark:border-slate-700"
                : "text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200"
            }`}
            title="通过 HTTP SSE 实时并发联调 :8001 (FDC) 与 :8002 (YMS) 子服务"
          >
            <Zap className="w-3 h-3 shrink-0" />
            <span className="truncate">Live 实时联调 (:8001+:8002)</span>
          </button>
        </div>

        {/* Category Filter Chips */}
        <div className="flex flex-wrap gap-1">
          {visibleTabs.map((tab) => {
            const active = categoryFilter === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setCategoryFilter(tab.id)}
                className={`px-2 py-0.5 rounded-md text-[11px] font-medium border transition ${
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
      </div>

      {/* 2. Scenario Card List */}
      <div className="flex-1 overflow-y-auto p-2.5 space-y-2 min-h-[220px] lg:min-h-0">
        {scenariosLoading ? (
          <div className="py-8 text-center text-xs text-slate-500 animate-pulse">
            正在加载 24 组多智能体冲突评测场景...
          </div>
        ) : filteredScenarios.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-500">
            当前分类暂无匹配场景
          </div>
        ) : (
          filteredScenarios.map((scen) => {
            const selected = scen.scenario_id === selectedScenarioId;
            const cat = CATEGORY_META[scen.category] || {
              badge: scen.category || "常规场景",
              cls: "bg-slate-100 text-slate-700 border-slate-300 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700",
            };
            return (
              <button
                key={scen.scenario_id}
                type="button"
                onClick={() => onSelectScenario(scen.scenario_id)}
                className={`w-full text-left p-2.5 rounded-lg border transition-all block min-w-0 ${
                  selected
                    ? "bg-indigo-50/90 dark:bg-indigo-500/15 border-indigo-500 dark:border-indigo-400 ring-1 ring-indigo-500/30 shadow-sm"
                    : "bg-slate-50/60 dark:bg-slate-950/50 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700 hover:bg-slate-50 dark:hover:bg-slate-800/50"
                }`}
              >
                <div className="flex items-center justify-between gap-1.5 mb-1">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="font-mono text-[11px] font-bold text-indigo-700 dark:text-indigo-300 shrink-0">
                      {scen.scenario_id}
                    </span>
                    {scen.featured && (
                      <Star className="w-3 h-3 text-amber-500 fill-amber-400 shrink-0" title="精选典型案例" />
                    )}
                  </div>
                  <span className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold shrink-0 ${cat.cls}`}>
                    {cat.badge}
                  </span>
                </div>

                <div className="text-xs font-bold text-slate-900 dark:text-slate-100 leading-snug line-clamp-1">
                  {scen.title || `${scen.lot_id} 异常会诊`}
                </div>

                {scen.description && (
                  <p className="text-[11px] text-slate-600 dark:text-slate-400 mt-0.5 leading-relaxed line-clamp-2">
                    {scen.description}
                  </p>
                )}

                <div className="flex flex-wrap items-center justify-between gap-1 mt-1.5 pt-1.5 border-t border-slate-200/70 dark:border-slate-800/80 text-[10px] font-mono text-slate-500 dark:text-slate-400">
                  <span className="truncate">
                    {scen.lot_id || "-"} / {scen.wafer_id || "-"}
                  </span>
                  {scen.should_quarantine_etch_chamber ? (
                    <span className="text-rose-600 dark:text-rose-400 font-semibold shrink-0">
                      靶向: {scen.should_quarantine_etch_chamber}
                    </span>
                  ) : (
                    <span className="text-emerald-700 dark:text-emerald-400 shrink-0">
                      刻蚀免停保护
                    </span>
                  )}
                </div>
              </button>
            );
          })
        )}
      </div>

      {/* 3. Primary Launch CTA */}
      <div className="p-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-950/60 space-y-2 shrink-0">
        <div className="flex items-center justify-between text-[11px] text-slate-600 dark:text-slate-400">
          <label className="inline-flex items-center gap-1.5 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={forceDeep}
              onChange={(e) => onToggleForceDeep(e.target.checked)}
              className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
            />
            <span>强制深度穿透快路径 (force_deep)</span>
          </label>
          <span className="font-mono text-[10px] text-slate-500">
            {selectedScenarioId || "--"}
          </span>
        </div>

        {streaming ? (
          <button
            type="button"
            onClick={onCancelStream}
            className="w-full py-2 px-3 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-bold shadow-sm flex items-center justify-center gap-2 transition"
          >
            <Square className="w-3.5 h-3.5 fill-current" />
            <span>中止当前多 Agent 会诊流</span>
          </button>
        ) : (
          <button
            type="button"
            disabled={!selectedScenarioId}
            onClick={onStartConsultation}
            className={`w-full py-2.5 px-3 rounded-lg disabled:opacity-50 disabled:cursor-not-allowed text-xs font-bold flex items-center justify-center gap-2 transition ${
              isAwaitingHitl
                ? "border border-indigo-300 dark:border-indigo-500/50 bg-indigo-50/70 hover:bg-indigo-100 dark:bg-indigo-500/10 dark:hover:bg-indigo-500/20 text-indigo-700 dark:text-indigo-200"
                : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
            }`}
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            <span>{isAwaitingHitl ? "重新发起多 Agent 会诊" : "启动多 Agent 联合会诊"}</span>
          </button>
        )}
      </div>

      {/* 4. Bottom Mesh Heartbeat LEDs & Recent Incidents Replay */}
      <div className="p-2.5 border-t border-slate-200 dark:border-slate-800 space-y-2 shrink-0 bg-white dark:bg-slate-900">
        <div>
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[11px] font-bold text-slate-700 dark:text-slate-300 flex items-center gap-1">
              <Activity className="w-3 h-3 text-emerald-500" />
              节点实时心跳拓扑
            </span>
            <button
              type="button"
              onClick={onRefreshMesh}
              className="text-[10px] text-slate-500 hover:text-indigo-600 dark:hover:text-indigo-400 inline-flex items-center gap-1"
              title="刷新子服务心跳状态"
            >
              <RefreshCw className="w-2.5 h-2.5" />
              探活
            </button>
          </div>
          <div className="space-y-1">
            {renderHeartbeatPill("YMS Agent (:8002)", ymsLiveOnline, false, onOpenYms)}
            {renderHeartbeatPill("FDC Agent (:8001)", fdcLiveOnline, false, onOpenFdc)}
            {renderHeartbeatPill("FastMCP OR-Tools", true, true)}
          </div>
        </div>

        {/* Historical Consultation Quick Replay */}
        <div>
          <div className="flex items-center justify-between mb-1">
            <span className="text-[11px] font-bold text-slate-700 dark:text-slate-300 flex items-center gap-1">
              <History className="w-3 h-3 text-indigo-500" />
              历史会诊记录快速回看
            </span>
            <span className="text-[10px] font-mono text-slate-400">
              {(incidents || []).length} 条
            </span>
          </div>
          <div className="max-h-24 overflow-y-auto space-y-1 pr-0.5">
            {(!incidents || incidents.length === 0) ? (
              <div className="text-[11px] text-slate-400 dark:text-slate-500 py-1.5 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded">
                尚无历史会诊工单
              </div>
            ) : (
              incidents.slice(0, 12).map((inc) => {
                const incId = inc.incident_id || inc.id;
                const isCurr = incId === activeIncidentId;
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
                    className={`w-full px-2 py-1 rounded border text-left flex items-center justify-between gap-1.5 text-[11px] transition ${
                      isCurr
                        ? "bg-indigo-50 dark:bg-indigo-500/15 border-indigo-400 dark:border-indigo-500/50 text-indigo-900 dark:text-indigo-100"
                        : "bg-slate-50/70 dark:bg-slate-950/60 border-slate-200/80 dark:border-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
                    }`}
                  >
                    <span className="font-mono truncate">
                      {inc.scenario_id ? `${inc.scenario_id} · ` : ""}
                      {incId}
                    </span>
                    <div className="flex items-center gap-1 shrink-0">
                      {inc.version != null && (
                        <span className="font-mono text-[10px] text-slate-400">v{inc.version}</span>
                      )}
                      <span className={`px-1.5 py-0.2 rounded text-[10px] font-medium ${badge.cls}`}>
                        {badge.text}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>
      </div>
    </aside>
  );
}
