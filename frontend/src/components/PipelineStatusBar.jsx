import React, { useEffect, useRef, useState } from "react";
import { getPortalUrl } from "../utils/apiBase.js";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  Clock,
  Cpu,
  HelpCircle,
  Layers,
  Lock,
  Moon,
  ShieldCheck,
  Sparkles,
  Sun,
  TerminalSquare,
  Waves,
  X,
} from "lucide-react";

const GLOSSARY_ITEMS = [
  { term: "YMS（良率分析）", desc: "给晶圆“拍 X 光片”，识别边缘环/划痕等图案并用统计定位嫌疑机台。" },
  { term: "FDC（设备波形）", desc: "给刻蚀机“做心电图”，用 72 维传感器实时波形核验物理故障真伪。" },
  { term: "过去账（爆炸半径）", desc: "翻 MES 过站记录，把刚从坏机台流出去的批次立刻扣留止血。" },
  { term: "未来账（对比甘特图）", desc: "坏腔停修期间，对比“原顺序排班”与“AI 重排”能救回多少片晶圆。" },
  { term: "Q-Time（限时死线）", desc: "晶圆排队超时就会氧化报废的生死倒计时，红框 ⚠Q 代表超期报废。" },
];

function formatCompactChamber(root) {
  if (!root) return "";
  if (root.tool_id && root.chamber_id) return `${root.tool_id}:${root.chamber_id}`;
  return root.tool_id || root.step_id || "";
}

export default function PipelineStatusBar({
  activeTab,
  onTabChange,
  activeStage = "verdict",
  onStageSelect,
  isDark,
  onToggleTheme,
  pipelineState,
  activeContext,
  selectedScenario,
  arbitration,
  blastRadius,
  schedule,
  rssMb,
  rssBudgetMb = 128,
  latencyMs,
  tokenUsage,
  version,
  incidentId,
  stageMessage,
  streaming,
  onEscalateFromContext,
  onReturnToStage,
}) {
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  const glossaryRef = useRef(null);

  useEffect(() => {
    if (!glossaryOpen) return;
    const onKeyDown = (e) => {
      if (e.key === "Escape") setGlossaryOpen(false);
    };
    const onPointerDown = (e) => {
      if (glossaryRef.current && !glossaryRef.current.contains(e.target)) {
        setGlossaryOpen(false);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [glossaryOpen]);

  const {
    hasConflict = false,
    arbStatus = null,
    hitlStatus = null,
  } = pipelineState || {};

  const effArbStatus = arbitration?.status || arbStatus || null;
  const isFastPass = effArbStatus === "fast_pass_normal";
  const isEscalated = effArbStatus === "escalated_human_council";
  const isResolved = effArbStatus === "resolved";
  const hasActiveCase = Boolean(incidentId || arbitration || streaming);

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
      ? `总控仲裁与运筹止损 · 工单 ${incidentId}`
      : "多智能体冲突仲裁 · 过去账止血 · 未来账重排 · HITL 签批",
    yms: "晶圆空间缺陷 ONNX + VLM 视觉分类 · Fisher 共性归因 · DuckDB 8D 专家台",
    fdc: "刻蚀设备 72 维多模态波形 · PCA T²/SPE · 物理因果拓扑专家台",
    knowledge: "总控 OCAP 规程与避坑飞轮 · YMS 工艺知识与案例 · FDC 机台手册与阈值治理",
    protocol: "A2A AgentCard 服务发现 · FastMCP JSON-RPC 调试 · L1~L4 四维评测看板",
  };

  // Derive real-time live data for the 5-Step Branch-Aware Causal Rail
  const primaryChamber = formatCompactChamber(arbitration?.primary_root);
  const secondaryRoots = Array.isArray(arbitration?.secondary_roots) ? arbitration.secondary_roots : [];
  const secondaryChamber = formatCompactChamber(secondaryRoots[0]);
  const rootSummaryShort = primaryChamber
    ? secondaryChamber
      ? `${primaryChamber} + ${secondaryChamber}`
      : primaryChamber
    : "";

  const affectedLots = blastRadius?.affected_lot_count ?? (blastRadius?.hold_lots || []).length ?? 0;
  const affectedWafers = blastRadius?.affected_wafer_count ?? affectedLots * 25;
  const kpis = schedule?.kpis || {};
  const rescuedWafers = Number(kpis.q_time_rescued_wafers ?? 0);
  const rescuedLots = Number(kpis.q_time_rescued_lots ?? 0);
  const baseClean = Number(kpis.baseline_setup_clean_count ?? 0);
  const optClean = Number(kpis.setup_clean_count ?? 0);
  const hasQuarantineSchedule = Boolean(schedule?.quarantined_chamber) && isResolved;

  const lotLabel = activeContext?.lotId || selectedScenario?.lot_id || "选择异常场景";
  const scenTag = activeContext?.scenarioId || selectedScenario?.scenario_id || "";

  const causalSteps = [
    {
      id: "trigger",
      num: "①",
      title: "异常触发",
      stageTarget: "welcome",
      focusTarget: null,
      value: scenTag ? `${scenTag} · ${lotLabel}` : lotLabel,
      tone: hasActiveCase
        ? "bg-white dark:bg-slate-900 border-indigo-200 dark:border-indigo-500/40 text-slate-900 dark:text-slate-100"
        : "bg-indigo-50/90 dark:bg-indigo-500/15 border-indigo-400 dark:border-indigo-400 text-indigo-950 dark:text-indigo-100",
      dotCls: hasActiveCase ? "bg-indigo-500" : "bg-indigo-500 animate-pulse",
      activeRing: activeStage === "welcome",
      disabled: false,
    },
    {
      id: "verdict",
      num: "②",
      title: hasConflict ? "冲突反查·锁定" : "破案锁定",
      stageTarget: "verdict",
      focusTarget: null,
      value: streaming && !arbitration
        ? "YMS + FDC 并发查证..."
        : isFastPass
        ? "0-Token 判定正常"
        : isEscalated
        ? "置信度<0.65 · 诚实弃权"
        : rootSummaryShort || "等待会诊锁定真凶",
      tone:
        streaming && !arbitration
          ? "bg-sky-50 dark:bg-sky-500/15 border-sky-400 dark:border-sky-400 text-sky-950 dark:text-sky-100"
          : isFastPass
          ? "bg-emerald-50/90 dark:bg-emerald-500/15 border-emerald-300 dark:border-emerald-500/40 text-emerald-900 dark:text-emerald-200"
          : isEscalated
          ? "bg-amber-50/90 dark:bg-amber-500/15 border-amber-400 dark:border-amber-500/50 text-amber-950 dark:text-amber-100"
          : rootSummaryShort
          ? "bg-rose-50/80 dark:bg-rose-500/15 border-rose-300 dark:border-rose-500/40 text-rose-950 dark:text-rose-100"
          : "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400",
      dotCls:
        streaming && !arbitration
          ? "bg-sky-500 animate-ping"
          : isFastPass
          ? "bg-emerald-500"
          : isEscalated
          ? "bg-amber-500"
          : rootSummaryShort
          ? "bg-rose-500"
          : "bg-slate-300 dark:bg-slate-700",
      activeRing: activeStage === "verdict",
      disabled: !hasActiveCase,
    },
    {
      id: "past",
      num: "③",
      title: "过去账·止血",
      stageTarget: "action",
      focusTarget: "past",
      value: !arbitration
        ? "回溯已流出批次"
        : isFastPass
        ? "良率正常 · 免扣留"
        : isEscalated
        ? `预防性抽检 ${affectedLots} 批`
        : `扣留 ${affectedLots} 批 (${affectedWafers}片)${blastRadius?.is_multi_root_merged ? " · 双源" : ""}`,
      tone:
        !arbitration
          ? "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400"
          : isFastPass
          ? "bg-slate-50/60 dark:bg-slate-900/30 border-dashed border-slate-200 dark:border-slate-800 text-slate-400 dark:text-slate-500"
          : "bg-white dark:bg-slate-900 border-amber-300 dark:border-amber-500/40 text-slate-900 dark:text-slate-100",
      dotCls: !arbitration || isFastPass ? "bg-slate-300 dark:bg-slate-700" : "bg-amber-500",
      activeRing: activeStage === "action",
      disabled: !arbitration,
    },
    {
      id: "future",
      num: "④",
      title: "未来账·改派",
      stageTarget: "action",
      focusTarget: "future",
      value: !arbitration
        ? "6 腔改前 vs 改后"
        : isFastPass
        ? "刻蚀 6 腔免停"
        : isEscalated || !hasQuarantineSchedule
        ? "零误停保护 · 免停腔"
        : rescuedLots > 0
        ? `救回 ${rescuedWafers}片 · 洗腔 ${baseClean}→${optClean}`
        : `延误 -${Number(kpis.hot_lot_delay_reduction_pct ?? 0).toFixed(0)}% · 洗腔 ${baseClean}→${optClean}`,
      tone:
        !arbitration
          ? "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400"
          : isFastPass
          ? "bg-slate-50/60 dark:bg-slate-900/30 border-dashed border-slate-200 dark:border-slate-800 text-slate-400 dark:text-slate-500"
          : isEscalated || !hasQuarantineSchedule
          ? "bg-emerald-50/80 dark:bg-emerald-500/10 border-emerald-300 dark:border-emerald-500/40 text-emerald-900 dark:text-emerald-200"
          : "bg-emerald-50/85 dark:bg-emerald-500/15 border-emerald-300 dark:border-emerald-500/40 text-emerald-950 dark:text-emerald-100",
      dotCls: !arbitration || isFastPass ? "bg-slate-300 dark:bg-slate-700" : "bg-emerald-500",
      activeRing: activeStage === "action",
      disabled: !arbitration,
    },
    {
      id: "hitl",
      num: "⑤",
      title: "人工签批",
      stageTarget: "action",
      focusTarget: "hitl",
      value: !arbitration
        ? "乐观锁审批门禁"
        : isFastPass
        ? "自动放行 · 免签批"
        : isEscalated
        ? "转人工专家会诊"
        : hitlStatus === "approved"
        ? "已签发 · 沉淀入库"
        : hitlStatus === "rejected"
        ? "已驳回 · 写入避坑"
        : "待你核对签批",
      tone:
        !arbitration
          ? "bg-slate-50/80 dark:bg-slate-900/50 border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400"
          : isFastPass
          ? "bg-slate-50/60 dark:bg-slate-900/30 border-dashed border-slate-200 dark:border-slate-800 text-slate-400 dark:text-slate-500"
          : hitlStatus === "approved"
          ? "bg-emerald-50 dark:bg-emerald-500/15 border-emerald-400 dark:border-emerald-500/50 text-emerald-900 dark:text-emerald-200"
          : hitlStatus === "rejected"
          ? "bg-rose-50 dark:bg-rose-500/15 border-rose-400 dark:border-rose-500/50 text-rose-900 dark:text-rose-200"
          : isEscalated
          ? "bg-amber-50 dark:bg-amber-500/15 border-amber-300 dark:border-amber-500/40 text-amber-900 dark:text-amber-200"
          : "bg-indigo-50/90 dark:bg-indigo-500/20 border-indigo-400 dark:border-indigo-400 text-indigo-950 dark:text-indigo-100",
      dotCls:
        !arbitration || isFastPass
          ? "bg-slate-300 dark:bg-slate-700"
          : hitlStatus === "approved"
          ? "bg-emerald-500"
          : hitlStatus === "rejected"
          ? "bg-rose-500"
          : isEscalated
          ? "bg-amber-500"
          : "bg-indigo-500 animate-pulse",
      activeRing: activeStage === "action",
      disabled: !arbitration,
    },
  ];

  return (
    <header className="sticky top-0 z-30 border-b border-slate-200 dark:border-slate-800 bg-white/95 dark:bg-slate-900/95 backdrop-blur shrink-0">
      {/* Row 1: Unified Brand + 5-Domain Platform Nav + Telemetry + Glossary + Theme */}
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

        {/* Unified 5-Domain Primary SPA Navigation (Zero Page Reload; horizontal touch rail on 390px) */}
        <nav
          aria-label="Fab AI 统一平台主导航"
          className="order-3 sm:order-none w-full sm:w-auto flex items-center rounded-lg p-1 sm:p-0.5 bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 gap-1 sm:gap-0.5 overflow-x-auto max-w-full"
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
                className={`px-2.5 py-1.5 sm:py-1 min-h-[34px] sm:min-h-0 rounded-md text-xs font-semibold transition flex items-center gap-1.5 whitespace-nowrap shrink-0 ${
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

        {/* Right Telemetry + Lightweight Glossary Popover + Theme */}
        <div className="flex flex-wrap items-center gap-1.5 relative" ref={glossaryRef}>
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
            className="hidden sm:flex px-2 py-1 rounded-md border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/80 dark:bg-indigo-500/15 text-indigo-800 dark:text-indigo-200 text-[11px] font-mono font-semibold tabular-nums items-center gap-1"
          >
            <Lock className="w-3 h-3 shrink-0" />
            <span>{version != null ? `v${version}` : "v0"}</span>
          </div>

          {/* Lightweight Glossary & Data Transparency Popover Trigger */}
          <button
            type="button"
            onClick={() => setGlossaryOpen((v) => !v)}
            aria-expanded={glossaryOpen}
            title="术语大白话速查与数据来源透明说明"
            className={`px-2 py-1 rounded-lg border text-[11px] font-semibold inline-flex items-center gap-1 transition ${
              glossaryOpen
                ? "border-indigo-500 bg-indigo-50 text-indigo-700 dark:bg-indigo-500/20 dark:text-indigo-200"
                : "border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200"
            }`}
          >
            <HelpCircle className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400 shrink-0" />
            <span className="hidden md:inline">术语与数据说明</span>
          </button>

          {glossaryOpen && (
            <div
              role="dialog"
              aria-label="术语大白话速查与数据来源说明"
              className="absolute right-0 top-full mt-2 w-[320px] sm:w-[370px] max-w-[92vw] rounded-xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-xl p-3.5 space-y-2.5 z-50 text-xs"
            >
              <div className="flex items-center justify-between gap-2 pb-1.5 border-b border-slate-200 dark:border-slate-800">
                <span className="font-bold text-slate-900 dark:text-slate-100 flex items-center gap-1.5">
                  <HelpCircle className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
                  5 句大白话词典 &amp; 数据来源说明
                </span>
                <button
                  type="button"
                  onClick={() => setGlossaryOpen(false)}
                  aria-label="关闭术语说明"
                  className="p-0.5 rounded hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-500"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              </div>
              <ul className="space-y-1.5 text-[11px] leading-relaxed text-slate-600 dark:text-slate-300">
                {GLOSSARY_ITEMS.map((item) => (
                  <li key={item.term}>
                    <strong className="text-slate-900 dark:text-slate-100">{item.term}：</strong>
                    {item.desc}
                  </li>
                ))}
              </ul>
              <div className="pt-2 border-t border-slate-200 dark:border-slate-800 space-y-1">
                <div className="text-[10px] font-bold text-slate-500 dark:text-slate-400">
                  数据真实性透明标注
                </div>
                <div className="flex flex-wrap gap-1 text-[10px]">
                  <span className="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-500/15 border border-emerald-200 dark:border-emerald-500/30 text-emerald-800 dark:text-emerald-300 font-semibold">
                    真实公开数据：LAM 9600 波形 + WM-811K 晶圆图
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-sky-50 dark:bg-sky-500/15 border border-sky-200 dark:border-sky-500/30 text-sky-800 dark:text-sky-300 font-semibold">
                    行业仿真账本：SMT2020 标准排产队列
                  </span>
                  <span className="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-500/15 border border-indigo-200 dark:border-indigo-500/30 text-indigo-800 dark:text-indigo-300 font-semibold">
                    全部诊断与 OR-Tools 排程均现场实时计算
                  </span>
                </div>
              </div>
            </div>
          )}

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

      {/* Row 2 (Workbench): 5-Step Branch-Aware Live Causal Rail */}
      {activeTab === "workbench" && (
        <div
          aria-label="5 步活体因果主轴"
          className="px-3 sm:px-4 py-1.5 bg-slate-50/90 dark:bg-slate-950/70"
        >
          <div className="flex items-stretch gap-1 overflow-x-auto pb-0.5 sm:pb-0">
            {causalSteps.map((step, idx) => (
              <React.Fragment key={step.id}>
                <button
                  type="button"
                  disabled={step.disabled}
                  onClick={() => onStageSelect?.(step.stageTarget, step.focusTarget)}
                  className={`flex-1 min-w-[148px] sm:min-w-0 px-2.5 py-1.5 rounded-lg border text-left transition flex flex-col justify-between gap-0.5 disabled:opacity-55 disabled:cursor-not-allowed ${
                    step.tone
                  } ${
                    step.activeRing
                      ? "ring-2 ring-indigo-500/70 dark:ring-indigo-400/70 shadow-sm"
                      : "hover:border-indigo-300 dark:hover:border-indigo-500/50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-extrabold truncate">
                      <span className={`w-2 h-2 rounded-full shrink-0 ${step.dotCls}`} />
                      <span className="truncate">
                        {step.num} {step.title}
                      </span>
                    </span>
                    {step.activeRing && (
                      <span className="px-1 py-0.2 rounded text-[9px] font-bold bg-indigo-600 text-white shrink-0">
                        当前
                      </span>
                    )}
                  </div>
                  <div
                    className="text-[10px] font-mono font-semibold opacity-90 truncate"
                    title={step.value}
                  >
                    {step.value}
                  </div>
                </button>
                {idx < causalSteps.length - 1 && (
                  <div className="hidden md:flex items-center text-slate-400 dark:text-slate-600 shrink-0">
                    <ChevronRight className="w-3.5 h-3.5" />
                  </div>
                )}
              </React.Fragment>
            ))}
          </div>
        </div>
      )}

      {/* Row 2 (YMS / FDC Specialist Tabs): Seamless Return Context Ribbon */}
      {(activeTab === "yms" || activeTab === "fdc") && (
        <div className="px-3 sm:px-4 py-1.5 bg-indigo-50/70 dark:bg-indigo-950/35 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-1.5 sm:gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-1.5 sm:gap-2 text-indigo-950 dark:text-indigo-100 min-w-0 flex-1">
            <span className="px-1.5 py-0.5 rounded bg-indigo-600 text-white text-[10px] font-bold shrink-0">
              全局上下文联动
            </span>
            <span className="font-mono text-[11px] break-words sm:truncate max-w-full">
              {activeContext?.scenarioId ? `正在核验 ${activeContext.scenarioId}` : "自由探索模式"}
              {activeContext?.lotId ? ` · 批次 ${activeContext.lotId}` : ""}
              {rootSummaryShort ? ` · 真凶 ${rootSummaryShort}` : activeContext?.chamber ? ` · 腔室 ${activeContext.chamber}` : ""}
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
            {incidentId ? (
              <>
                <button
                  type="button"
                  onClick={() =>
                    onReturnToStage ? onReturnToStage("verdict") : onTabChange("workbench")
                  }
                  className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded border border-indigo-300 dark:border-indigo-500/40 bg-white dark:bg-slate-900 hover:bg-indigo-50 dark:hover:bg-indigo-500/15 text-indigo-700 dark:text-indigo-200 text-[11px] font-semibold inline-flex items-center gap-1 transition"
                >
                  <ArrowLeft className="w-3 h-3" />
                  <span>回到破案结论</span>
                </button>
                <button
                  type="button"
                  onClick={() =>
                    onReturnToStage ? onReturnToStage("action") : onTabChange("workbench")
                  }
                  className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded bg-emerald-600 hover:bg-emerald-500 text-white text-[11px] font-bold inline-flex items-center gap-1 transition"
                >
                  <span>直达止损签批</span>
                  <ArrowRight className="w-3 h-3" />
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() =>
                  onEscalateFromContext
                    ? onEscalateFromContext(activeTab)
                    : onTabChange("workbench")
                }
                className="px-2.5 py-1 sm:py-0.5 min-h-[32px] sm:min-h-0 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-bold inline-flex items-center gap-1 transition"
              >
                <span>送入总控仲裁排程</span>
                <ArrowUpRight className="w-3 h-3" />
              </button>
            )}
          </div>
        </div>
      )}
    </header>
  );
}
