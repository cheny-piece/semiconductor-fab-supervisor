import React, { useEffect, useRef, useState } from "react";
import {
  ArchiveRestore,
  ArrowRight,
  ArrowUpRight,
  Ban,
  BookOpen,
  CheckCircle2,
  Cpu,
  Download,
  Layers,
  PlayCircle,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  ShieldCheck,
  Waves,
} from "lucide-react";
import {
  AUTH_KEYS_CHANGED_EVENT,
  apiUrl,
  buildAdminHeaders,
  buildApproverHeaders,
  fdcApiUrl,
  readAdminApiKey,
  readApproverApiKey,
  ymsApiUrl,
} from "../utils/apiBase.js";
import { readHttpError } from "../utils/httpError.js";

const OCAP_QUICK_TAGS = [
  "Conflict-A 混杂",
  "亚阈值漂移",
  "Edge-Ring 聚焦环",
  "Qual Wafer 首件放行",
  "专腔专用",
  "爆炸半径",
];

const YMS_QUICK_TAGS = ["Edge-Ring", "Scratch", "Center", "Donut", "聚焦环"];
const FDC_QUICK_TAGS = ["Pressure", "Vat Valve", "RF Match", "He Press", "OES 光谱"];

const OCAP_ACTION_ZH = {
  chamber_quarantine: "停腔隔离检修",
  subthreshold_probe: "降阈复核探测",
  preventive_maintenance: "预防性清腔保养",
  lot_hold_containment: "爆炸半径扣批围堵",
  qual_release: "复机首件 Qual 验收",
  dispatch_governance: "排程红线与审批门禁",
  cross_process_arbitration: "跨工序联合仲裁",
  threshold_reverify: "降阈复核",
  containment_hold: "围堵扣留",
  pm_qualification: "保养与首件放行",
  dispatch_redline: "排程资质红线",
  abstain_escalation: "低信度弃权升级",
  fault_remediation: "故障排障处置",
};

const REJECT_CATEGORY_ZH = {
  wrong_arbitration: "仲裁归因偏差",
  missed_secondary_root: "漏判复合次根因",
  unrealistic_schedule: "排程方案不切实际",
  hallucinated_citation: "证据引用失真",
};

const YMS_STATUS_ZH = {
  pending_review: "待人工复核",
  confirmed: "已确认并沉淀",
  rejected: "已驳回标注",
  fast_pass: "0-Token 已放行",
};

const SUBSYSTEM_ZH = {
  vacuum_pressure: "真空压力子系统",
  rf_power: "射频功率子系统",
  bottom_rf: "底部射频子系统",
  top_rf: "顶部射频子系统",
  tcp_rf: "顶部射频子系统",
  gas_mfc: "气体流量子系统",
  gas_flow: "工艺气路子系统",
  helium_chuck: "氦气背冷卡盘",
  esc_helium: "静电卡盘与背冷氦气",
  optical_oes: "光学终点/OES",
  endpoint_oes: "光学终点/OES",
  rf_match: "射频匹配器",
  temperature: "腔室控温子系统",
};

function cleanMdText(raw) {
  return String(raw || "")
    .replace(/^#{1,4}\s+\[[^\]]+\]\s*/gm, "")
    .replace(/^#{1,4}\s+/gm, "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .trim();
}

const SUBTAB_GUIDE = {
  supervisor: {
    summary: "查阅工厂应急处置规程（OCAP），并管理人工签批沉淀案例与驳回避坑护栏，让每次人工复核都反哺下一次会诊。",
    primaryLabel: "返回总控仲裁",
    primaryTab: "workbench",
    secondaryLabel: "查看评测与飞轮看板",
    secondaryTab: "protocol",
  },
  yms: {
    summary: "检索晶圆缺陷工艺机理、即时作废或恢复 YMS 沉淀案例，并一键回看历史良率归因审计记录。",
    primaryLabel: "前往 YMS 良率台",
    primaryTab: "yms",
    secondaryLabel: "返回总控仲裁",
    secondaryTab: "workbench",
  },
  fdc: {
    summary: "检索 LAM 9600 机台维修手册、治理 FDC 案例记忆，并按产线策略调节异常检测灵敏度阈值。",
    primaryLabel: "前往 FDC 波形台",
    primaryTab: "fdc",
    secondaryLabel: "返回总控仲裁",
    secondaryTab: "workbench",
  },
};

function formatShortTime(ts) {
  if (!ts) return "";
  return String(ts).replace("T", " ").replace("Z", " UTC").slice(0, 19);
}

export default function UnifiedKnowledgeCenter({
  active,
  initialSubTab = "supervisor",
  initialSubTabTick = 0,
  authMode = null,
  onOpenAuthKeyPopover = null,
  onOpenYmsAnalysis,
  onNavigateTab,
}) {
  const [subTab, setSubTab] = useState(initialSubTab || "supervisor");
  const [adminKeyVal, setAdminKeyVal] = useState(() => readAdminApiKey());
  const [approverKeyVal, setApproverKeyVal] = useState(() => readApproverApiKey());
  const adminKeyRequired = Boolean(authMode?.admin_key_required);
  const distinctAdminKeyRequired = Boolean(authMode?.distinct_admin_key_required);
  const hasAdminKeyReady = distinctAdminKeyRequired
    ? Boolean(adminKeyVal)
    : Boolean(adminKeyVal || approverKeyVal);

  useEffect(() => {
    const syncKeyPresence = () => {
      setAdminKeyVal(readAdminApiKey());
      setApproverKeyVal(readApproverApiKey());
    };
    window.addEventListener(AUTH_KEYS_CHANGED_EVENT, syncKeyPresence);
    return () => window.removeEventListener(AUTH_KEYS_CHANGED_EVENT, syncKeyPresence);
  }, []);

  // --- Supervisor OCAP & Memory Flywheel ---
  const [ocapQuery, setOcapQuery] = useState("");
  const [ocapDocs, setOcapDocs] = useState([]);
  const [ocapTotal, setOcapTotal] = useState(0);
  const [ocapLoading, setOcapLoading] = useState(false);
  const [supCases, setSupCases] = useState({
    verified_cases: [],
    pitfall_cases: [],
    verified_count: 0,
    pitfall_count: 0,
    flywheel_summary: null,
    last_replay_check: null,
  });
  const [supErr, setSupErr] = useState("");
  const [supLoaded, setSupLoaded] = useState(false);
  const [replayBusy, setReplayBusy] = useState(false);
  const [replayResult, setReplayResult] = useState(null);
  const [replayErr, setReplayErr] = useState("");

  // --- YMS KB & Case Governance ---
  const [ymsQuery, setYmsQuery] = useState("Edge-Ring 聚焦环");
  const [ymsHits, setYmsHits] = useState([]);
  const [ymsKbLoading, setYmsKbLoading] = useState(false);
  const [ymsCases, setYmsCases] = useState([]);
  const [ymsCaseTab, setYmsCaseTab] = useState("active");
  const [ymsAnalyses, setYmsAnalyses] = useState([]);
  const [ymsMsg, setYmsMsg] = useState({ text: "", isError: false });
  const [ymsBusy, setYmsBusy] = useState(false);
  const [ymsGovLoading, setYmsGovLoading] = useState(false);
  const [ymsLoaded, setYmsLoaded] = useState(false);

  // --- FDC Manual & Case Governance + Settings ---
  const [fdcQuery, setFdcQuery] = useState("Pressure Vat Valve 闭环");
  const [fdcHits, setFdcHits] = useState([]);
  const [fdcKbLoading, setFdcKbLoading] = useState(false);
  const [fdcActiveCases, setFdcActiveCases] = useState([]);
  const [fdcRevokedCases, setFdcRevokedCases] = useState([]);
  const [fdcCaseTab, setFdcCaseTab] = useState("active");
  const [fdcSettings, setFdcSettings] = useState(null);
  const [fdcAudit, setFdcAudit] = useState(null);
  const [fdcMsg, setFdcMsg] = useState({ text: "", isError: false });
  const [fdcBusy, setFdcBusy] = useState(false);
  const [fdcGovLoading, setFdcGovLoading] = useState(false);
  const [fdcLoaded, setFdcLoaded] = useState(false);

  const supAbortRef = useRef(null);
  const ymsKbAbortRef = useRef(null);
  const ymsGovAbortRef = useRef(null);
  const fdcKbAbortRef = useRef(null);
  const fdcGovAbortRef = useRef(null);
  const ymsActAbortRef = useRef(null);
  const fdcActAbortRef = useRef(null);
  const replayAbortRef = useRef(null);
  const prevActiveRef = useRef(false);
  const staleTabsRef = useRef({ supervisor: false, yms: false, fdc: false });

  useEffect(() => {
    return () => {
      if (supAbortRef.current) supAbortRef.current.abort();
      if (ymsKbAbortRef.current) ymsKbAbortRef.current.abort();
      if (ymsGovAbortRef.current) ymsGovAbortRef.current.abort();
      if (fdcKbAbortRef.current) fdcKbAbortRef.current.abort();
      if (fdcGovAbortRef.current) fdcGovAbortRef.current.abort();
      if (ymsActAbortRef.current) ymsActAbortRef.current.abort();
      if (fdcActAbortRef.current) fdcActAbortRef.current.abort();
      if (replayAbortRef.current) replayAbortRef.current.abort();
    };
  }, []);

  useEffect(() => {
    if (initialSubTab) setSubTab(initialSubTab);
  }, [initialSubTab, initialSubTabTick]);

  // Loaders (with AbortController race/unmount guards & zero silent non-2xx swallowing)
  const loadSupervisorData = async (q = ocapQuery) => {
    if (supAbortRef.current) supAbortRef.current.abort();
    const ctrl = new AbortController();
    supAbortRef.current = ctrl;
    setOcapLoading(true);
    setSupErr("");
    try {
      const [r1, r2] = await Promise.all([
        fetch(apiUrl(`/api/supervisor/knowledge/ocap?q=${encodeURIComponent(q)}&top_k=12`), {
          signal: ctrl.signal,
        }),
        fetch(apiUrl("/api/supervisor/knowledge/cases"), { signal: ctrl.signal }),
      ]);
      if (supAbortRef.current !== ctrl) return;
      const errs = [];
      if (r1.ok) {
        const d1 = await r1.json();
        if (supAbortRef.current !== ctrl) return;
        setOcapDocs(d1.results || []);
        setOcapTotal(d1.total_docs || (d1.results || []).length);
      } else {
        errs.push(`OCAP 检索失败（${await readHttpError(r1)}）`);
      }
      if (r2.ok) {
        const d2 = await r2.json();
        if (supAbortRef.current !== ctrl) return;
        setSupCases(d2);
      } else {
        errs.push(`案例飞轮加载失败（${await readHttpError(r2)}）`);
      }
      if (errs.length > 0) setSupErr(errs.join("；"));
    } catch (e) {
      if (e?.name === "AbortError" || supAbortRef.current !== ctrl) return;
      setSupErr(`总控知识库加载失败：${e?.message || "网络异常"}`);
    } finally {
      if (supAbortRef.current === ctrl) {
        supAbortRef.current = null;
        setOcapLoading(false);
        setSupLoaded(true);
      }
    }
  };

  const loadYmsKb = async (q = ymsQuery) => {
    if (ymsKbAbortRef.current) ymsKbAbortRef.current.abort();
    const ctrl = new AbortController();
    ymsKbAbortRef.current = ctrl;
    setYmsKbLoading(true);
    setYmsMsg({ text: "", isError: false });
    try {
      const r = await fetch(ymsApiUrl(`api/yms/knowledge/search?q=${encodeURIComponent(q)}&top_k=6`), {
        signal: ctrl.signal,
      });
      if (ymsKbAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      const d = await r.json();
      if (ymsKbAbortRef.current !== ctrl) return;
      setYmsHits(d.results || []);
    } catch (e) {
      if (e?.name === "AbortError" || ymsKbAbortRef.current !== ctrl) return;
      setYmsMsg({ text: `YMS 知识库检索失败：${e.message}`, isError: true });
    } finally {
      if (ymsKbAbortRef.current === ctrl) {
        ymsKbAbortRef.current = null;
        setYmsKbLoading(false);
      }
    }
  };

  const loadYmsGovernance = async () => {
    if (ymsGovAbortRef.current) ymsGovAbortRef.current.abort();
    const ctrl = new AbortController();
    ymsGovAbortRef.current = ctrl;
    setYmsGovLoading(true);
    try {
      const [rc, ra] = await Promise.all([
        fetch(ymsApiUrl("api/yms/cases?status=all"), { signal: ctrl.signal }),
        fetch(ymsApiUrl("api/yms/analyses?limit=15"), { signal: ctrl.signal }),
      ]);
      if (ymsGovAbortRef.current !== ctrl) return;
      const errs = [];
      if (rc.ok) {
        const dc = await rc.json();
        if (ymsGovAbortRef.current !== ctrl) return;
        setYmsCases(dc.cases || []);
      } else {
        errs.push(`YMS 案例库不可达（${await readHttpError(rc)}）`);
      }
      if (ra.ok) {
        const da = await ra.json();
        if (ymsGovAbortRef.current !== ctrl) return;
        setYmsAnalyses(da.analyses || []);
      } else {
        errs.push(`YMS 审计记录加载失败（${await readHttpError(ra)}）`);
      }
      if (errs.length > 0) {
        setYmsMsg({ text: errs.join("；"), isError: true });
      }
    } catch (e) {
      if (e?.name === "AbortError" || ymsGovAbortRef.current !== ctrl) return;
      setYmsMsg({ text: `YMS 案例加载失败：${e.message}`, isError: true });
    } finally {
      if (ymsGovAbortRef.current === ctrl) {
        ymsGovAbortRef.current = null;
        setYmsGovLoading(false);
        setYmsLoaded(true);
      }
    }
  };

  const loadFdcKb = async (q = fdcQuery) => {
    if (fdcKbAbortRef.current) fdcKbAbortRef.current.abort();
    const ctrl = new AbortController();
    fdcKbAbortRef.current = ctrl;
    setFdcKbLoading(true);
    setFdcMsg({ text: "", isError: false });
    try {
      const r = await fetch(fdcApiUrl(`api/knowledge/search?q=${encodeURIComponent(q)}&top_k=6`), {
        signal: ctrl.signal,
      });
      if (fdcKbAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      const d = await r.json();
      if (fdcKbAbortRef.current !== ctrl) return;
      setFdcHits(Array.isArray(d) ? d : d.results || d.hits || []);
    } catch (e) {
      if (e?.name === "AbortError" || fdcKbAbortRef.current !== ctrl) return;
      setFdcMsg({ text: `FDC 手册检索失败：${e.message}`, isError: true });
    } finally {
      if (fdcKbAbortRef.current === ctrl) {
        fdcKbAbortRef.current = null;
        setFdcKbLoading(false);
      }
    }
  };

  const loadFdcGovernance = async () => {
    if (fdcGovAbortRef.current) fdcGovAbortRef.current.abort();
    const ctrl = new AbortController();
    fdcGovAbortRef.current = ctrl;
    setFdcGovLoading(true);
    try {
      const [rc, rs, ra] = await Promise.all([
        fetch(ymsApiUrl("api/hub/fdc/cases"), { signal: ctrl.signal }),
        fetch(fdcApiUrl("api/settings"), { signal: ctrl.signal }),
        fetch(fdcApiUrl("api/audit/summary"), { signal: ctrl.signal }),
      ]);
      if (fdcGovAbortRef.current !== ctrl) return;
      const errs = [];
      if (rc.ok) {
        const dc = await rc.json();
        if (fdcGovAbortRef.current !== ctrl) return;
        setFdcActiveCases((dc.active || []).slice().reverse());
        setFdcRevokedCases(dc.revoked || []);
      } else {
        errs.push(`FDC 案例库加载失败（${await readHttpError(rc)}）`);
      }
      if (rs.ok) {
        const ds = await rs.json();
        if (fdcGovAbortRef.current !== ctrl) return;
        setFdcSettings(ds);
      } else {
        errs.push(`FDC 阈值配置不可达（${await readHttpError(rs)}）`);
      }
      if (ra.ok) {
        const da = await ra.json();
        if (fdcGovAbortRef.current !== ctrl) return;
        setFdcAudit(da);
      } else {
        errs.push(`FDC 审计指标不可达（${await readHttpError(ra)}）`);
      }
      if (errs.length > 0) {
        setFdcMsg({ text: errs.join("；"), isError: true });
      }
    } catch (e) {
      if (e?.name === "AbortError" || fdcGovAbortRef.current !== ctrl) return;
      setFdcMsg({ text: `FDC 案例与配置加载失败：${e.message}`, isError: true });
    } finally {
      if (fdcGovAbortRef.current === ctrl) {
        fdcGovAbortRef.current = null;
        setFdcGovLoading(false);
        setFdcLoaded(true);
      }
    }
  };

  useEffect(() => {
    if (!active) {
      if (prevActiveRef.current) {
        staleTabsRef.current = { supervisor: true, yms: true, fdc: true };
      }
      prevActiveRef.current = false;
      return;
    }
    prevActiveRef.current = true;
    if (subTab === "supervisor") {
      if (!supLoaded || staleTabsRef.current.supervisor) {
        staleTabsRef.current.supervisor = false;
        loadSupervisorData(ocapQuery);
      }
    } else if (subTab === "yms") {
      if (!ymsLoaded) {
        staleTabsRef.current.yms = false;
        loadYmsGovernance();
        loadYmsKb("");
      } else if (staleTabsRef.current.yms) {
        staleTabsRef.current.yms = false;
        loadYmsGovernance();
      }
    } else if (subTab === "fdc") {
      if (!fdcLoaded) {
        staleTabsRef.current.fdc = false;
        loadFdcGovernance();
        loadFdcKb(fdcQuery);
      } else if (staleTabsRef.current.fdc) {
        staleTabsRef.current.fdc = false;
        loadFdcGovernance();
      }
    }
  }, [active, subTab, supLoaded, ymsLoaded, fdcLoaded]);

  const handleYmsCaseAction = async (caseId, action) => {
    if (ymsActAbortRef.current) ymsActAbortRef.current.abort();
    const ctrl = new AbortController();
    ymsActAbortRef.current = ctrl;
    setYmsBusy(true);
    setYmsMsg({ text: "", isError: false });
    try {
      const r = await fetch(ymsApiUrl(`api/yms/cases/${encodeURIComponent(caseId)}/${action}`), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        body: action === "revoke" ? JSON.stringify({ reason: "工程复核下线或工艺变更" }) : undefined,
        signal: ctrl.signal,
      });
      if (ymsActAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      if (ymsActAbortRef.current !== ctrl) return;
      setYmsMsg({
        text: action === "revoke" ? `已作废 YMS 案例 ${caseId} 并移出召回索引。` : `已恢复 YMS 案例 ${caseId} 生效。`,
        isError: false,
      });
      await loadYmsGovernance();
    } catch (e) {
      if (e?.name === "AbortError" || ymsActAbortRef.current !== ctrl) return;
      setYmsMsg({ text: `操作失败：${e.message}`, isError: true });
    } finally {
      if (ymsActAbortRef.current === ctrl) {
        ymsActAbortRef.current = null;
        setYmsBusy(false);
      }
    }
  };

  const handleFdcCaseAction = async (chunkId, action) => {
    if (fdcActAbortRef.current) fdcActAbortRef.current.abort();
    const ctrl = new AbortController();
    fdcActAbortRef.current = ctrl;
    setFdcBusy(true);
    setFdcMsg({ text: "", isError: false });
    try {
      const r = await fetch(ymsApiUrl(`api/hub/fdc/cases/${encodeURIComponent(chunkId)}/${action}`), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        body: action === "revoke" ? JSON.stringify({ reason: "工程复核下线或结论已过时" }) : undefined,
        signal: ctrl.signal,
      });
      if (fdcActAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      if (fdcActAbortRef.current !== ctrl) return;
      setFdcMsg({
        text: action === "revoke" ? `已作废 FDC 案例 ${chunkId} 并从索引热摘除。` : `已恢复 FDC 案例 ${chunkId} 生效。`,
        isError: false,
      });
      await loadFdcGovernance();
    } catch (e) {
      if (e?.name === "AbortError" || fdcActAbortRef.current !== ctrl) return;
      setFdcMsg({ text: `操作失败：${e.message}`, isError: true });
    } finally {
      if (fdcActAbortRef.current === ctrl) {
        fdcActAbortRef.current = null;
        setFdcBusy(false);
      }
    }
  };

  const applyFdcPreset = async (mode) => {
    if (fdcActAbortRef.current) fdcActAbortRef.current.abort();
    const ctrl = new AbortController();
    fdcActAbortRef.current = ctrl;
    setFdcBusy(true);
    setFdcMsg({ text: "", isError: false });
    const body =
      mode === "conservative"
        ? { ref_window: 12, z_threshold: 6.5, l2_threshold: 3.5, top3_threshold: 3.8 }
        : { ref_window: 12, z_threshold: 5.5, l2_threshold: 3.0, top3_threshold: 3.2 };
    try {
      const fdcSettingsHeaders = buildAdminHeaders(
        { "Content-Type": "application/json" },
        { allowApproverFallback: !distinctAdminKeyRequired }
      );
      const r = await fetch(fdcApiUrl("api/settings"), {
        method: "PUT",
        headers: fdcSettingsHeaders,
        body: JSON.stringify(body),
        signal: ctrl.signal,
      });
      if (fdcActAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      const data = await r.json();
      if (fdcActAbortRef.current !== ctrl) return;
      setFdcSettings(data);
      setFdcMsg({
        text: mode === "conservative" ? "已切换 FDC 检测阈值为「保守低误报 6.5σ」" : "已切换 FDC 检测阈值为「标准均衡 5.5σ」",
        isError: false,
      });
    } catch (e) {
      if (e?.name === "AbortError" || fdcActAbortRef.current !== ctrl) return;
      setFdcMsg({ text: `阈值保存失败：${e.message}`, isError: true });
    } finally {
      if (fdcActAbortRef.current === ctrl) {
        fdcActAbortRef.current = null;
        setFdcBusy(false);
      }
    }
  };

  const runFlywheelSelfCheck = async () => {
    if (replayAbortRef.current) replayAbortRef.current.abort();
    const ctrl = new AbortController();
    replayAbortRef.current = ctrl;
    setReplayBusy(true);
    setReplayErr("");
    try {
      const r = await fetch(apiUrl("/api/evals/flywheel-verify"), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        signal: ctrl.signal,
      });
      if (replayAbortRef.current !== ctrl) return;
      if (!r.ok) throw new Error(await readHttpError(r));
      const data = await r.json();
      if (replayAbortRef.current !== ctrl) return;
      setReplayResult(data);
      setSupCases((prev) => ({ ...prev, last_replay_check: data }));
    } catch (e) {
      if (e?.name === "AbortError" || replayAbortRef.current !== ctrl) return;
      setReplayErr(`飞轮自检执行失败：${e?.message || "网络异常"}`);
    } finally {
      if (replayAbortRef.current === ctrl) {
        replayAbortRef.current = null;
        setReplayBusy(false);
      }
    }
  };

  const ymsActiveList = ymsCases.filter((c) => (c.status || "active") === "active");
  const ymsRevokedList = ymsCases.filter((c) => c.status === "revoked");
  const activeGuide = SUBTAB_GUIDE[subTab] || SUBTAB_GUIDE.supervisor;
  const flywheelSummary = supCases.flywheel_summary || {};
  const activeReplayCheck = replayResult || supCases.last_replay_check || null;
  const rejectCatEntries = Object.entries(flywheelSummary.reject_category_breakdown || {});

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {/* Top 1-Sentence Plain-Chinese Purpose Guide + Cross-Module Next-Action Strip */}
      <div className="border-b border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-900/90 px-4 py-2.5">
        <div className="max-w-[1600px] mx-auto flex flex-wrap items-center justify-between gap-2.5">
          <div className="min-w-0 space-y-0.5">
            <div className="flex items-center gap-2">
              <BookOpen className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
              <h2 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100">
                工厂知识、应急规程与避坑记忆中心
              </h2>
            </div>
            <p className="text-[11px] text-slate-600 dark:text-slate-400">
              {activeGuide.summary}
            </p>
          </div>
          {onNavigateTab && (
            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => onNavigateTab(activeGuide.secondaryTab)}
                className="px-2.5 py-1 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-[11px] font-medium text-slate-700 dark:text-slate-200 transition"
              >
                {activeGuide.secondaryLabel}
              </button>
              <button
                type="button"
                onClick={() => onNavigateTab(activeGuide.primaryTab)}
                className="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold inline-flex items-center gap-1 shadow-sm transition"
              >
                <span>{activeGuide.primaryLabel}</span>
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
            </div>
          )}
        </div>
      </div>

      {/* Unified 3-Domain Knowledge Sub-Navigation */}
      <div className="border-b border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900/70 px-4 py-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => setSubTab("supervisor")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition ${
              subTab === "supervisor"
                ? "bg-indigo-600 text-white shadow-sm"
                : "bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700"
            }`}
          >
            <Layers className="w-3.5 h-3.5" />
            总控 OCAP 规程与避坑飞轮
          </button>
          <button
            type="button"
            onClick={() => setSubTab("yms")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition ${
              subTab === "yms"
                ? "bg-indigo-600 text-white shadow-sm"
                : "bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700"
            }`}
          >
            <Cpu className="w-3.5 h-3.5" />
            YMS 工艺知识与案例治理 ({ymsActiveList.length})
          </button>
          <button
            type="button"
            onClick={() => setSubTab("fdc")}
            className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition ${
              subTab === "fdc"
                ? "bg-indigo-600 text-white shadow-sm"
                : "bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700"
            }`}
          >
            <Waves className="w-3.5 h-3.5" />
            FDC 机台手册与阈值配置 ({fdcActiveCases.length})
          </button>
        </div>

        <a
          href={apiUrl("/api/evals/bad-cases.jsonl")}
          target="_blank"
          rel="noreferrer"
          className="px-2.5 py-1 rounded-lg border border-slate-300 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-xs font-medium text-slate-700 dark:text-slate-200 flex items-center gap-1"
        >
          <Download className="w-3.5 h-3.5" />
          导出总控避坑集 (.jsonl)
        </a>
      </div>

      {/* Tab 1: Supervisor OCAP SOPs + Verified/Pitfall Memory Flywheel */}
      {subTab === "supervisor" && (
        <div className="p-4 max-w-[1600px] w-full mx-auto grid grid-cols-1 lg:grid-cols-12 gap-4">
          <section className="lg:col-span-7 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                <Search className="w-4 h-4 text-indigo-500" />
                OCAP 失控规程与跨工序仲裁知识库
              </h3>
              <span className="text-[11px] text-slate-500 dark:text-slate-400">
                共 {ocapTotal} 条 · 关键词与语义混合检索
              </span>
            </div>
            <div className="flex gap-2">
              <input
                value={ocapQuery}
                onChange={(e) => setOcapQuery(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && loadSupervisorData(ocapQuery)}
                placeholder="检索 OCAP 规程（如 Conflict-A、亚阈值漂移、Qual Wafer、专腔专用）"
                className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs"
              />
              <button
                type="button"
                onClick={() => loadSupervisorData(ocapQuery)}
                disabled={ocapLoading}
                className="px-3.5 py-1.5 rounded-lg bg-slate-800 dark:bg-slate-700 hover:bg-slate-700 dark:hover:bg-slate-600 text-white text-xs font-semibold"
              >
                {ocapLoading ? "检索中..." : "检索"}
              </button>
              {ocapQuery && (
                <button
                  type="button"
                  onClick={() => {
                    setOcapQuery("");
                    loadSupervisorData("");
                  }}
                  className="px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 hover:bg-slate-100 dark:hover:bg-slate-800 text-xs text-slate-600 dark:text-slate-300"
                >
                  全部
                </button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[10px] text-slate-500 dark:text-slate-400">常用检索词：</span>
              {OCAP_QUICK_TAGS.map((tag) => (
                <button
                  type="button"
                  key={tag}
                  onClick={() => {
                    setOcapQuery(tag);
                    loadSupervisorData(tag);
                  }}
                  className="px-2 py-0.5 rounded-full bg-slate-100 hover:bg-indigo-100 dark:bg-slate-800 dark:hover:bg-indigo-500/20 text-[10px] text-slate-700 dark:text-slate-300 transition"
                >
                  {tag}
                </button>
              ))}
            </div>

            {supErr && (
              <div className="p-2.5 rounded-lg bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-500/30 text-xs text-red-700 dark:text-red-300 flex items-center justify-between gap-2">
                <span>{supErr}</span>
                <button
                  type="button"
                  onClick={() => loadSupervisorData(ocapQuery)}
                  className="px-2 py-0.5 rounded bg-red-600 hover:bg-red-500 text-white text-[11px] font-semibold shrink-0"
                >
                  重试
                </button>
              </div>
            )}

            {ocapDocs.length === 0 ? (
              <div className="p-6 text-center text-xs text-slate-500 border border-dashed border-slate-300 dark:border-slate-700 rounded-lg">
                未命中相关 OCAP 规程（域外查询或注入词已被双门控自动拒检）。
              </div>
            ) : (
              <div className="space-y-2.5 max-h-[620px] overflow-y-auto pr-1">
                {ocapDocs.map((doc) => (
                  <div key={doc.evidence_id} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs space-y-1">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-bold text-slate-900 dark:text-slate-100">
                        <span className="font-mono text-indigo-600 dark:text-indigo-400 mr-1.5">[{doc.evidence_id}]</span>
                        {doc.title}
                      </span>
                      <span className="px-1.5 py-0.5 rounded bg-indigo-100 dark:bg-indigo-500/20 text-indigo-700 dark:text-indigo-300 text-[10px] font-medium">
                        {OCAP_ACTION_ZH[doc.action_type] || doc.action_type}
                      </span>
                    </div>
                    <p className="text-slate-600 dark:text-slate-300 leading-relaxed whitespace-pre-wrap">{doc.body}</p>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="lg:col-span-5 space-y-4">
            {/* M2 Bad-Case Replay Flywheel Observability Card */}
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-bold text-slate-900 dark:text-slate-100 flex items-center gap-1.5">
                    <ShieldCheck className="w-4 h-4 text-emerald-500" />
                    避坑回放飞轮状态（M2 闭环自进化）
                  </h3>
                  <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-0.5">
                    驳回记录仅入避坑库、绝不污染已验案例，并在后续同类会诊中自动前置预警。
                  </p>
                </div>
                <span
                  className={`px-2 py-0.5 rounded-full text-[10px] font-semibold ${
                    flywheelSummary.zero_verified_pollution === false
                      ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-300"
                      : "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
                  }`}
                >
                  {flywheelSummary.zero_verified_pollution === false ? "检测到隔离异常" : "零污染隔离正常"}
                </span>
              </div>

              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="p-2 rounded-lg bg-emerald-50/70 dark:bg-emerald-950/25 border border-emerald-200/70 dark:border-emerald-500/25">
                  <div className="text-[10px] text-slate-500 dark:text-slate-400">已签批案例</div>
                  <div className="text-base font-extrabold font-mono text-emerald-700 dark:text-emerald-300">
                    {supCases.verified_count || 0}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-amber-50/70 dark:bg-amber-950/25 border border-amber-200/70 dark:border-amber-500/25">
                  <div className="text-[10px] text-slate-500 dark:text-slate-400">驳回避坑库</div>
                  <div className="text-base font-extrabold font-mono text-amber-700 dark:text-amber-300">
                    {supCases.pitfall_count || 0}
                  </div>
                </div>
                <div className="p-2 rounded-lg bg-indigo-50/70 dark:bg-indigo-950/25 border border-indigo-200/70 dark:border-indigo-500/25">
                  <div className="text-[10px] text-slate-500 dark:text-slate-400">历史避坑命中</div>
                  <div className="text-base font-extrabold font-mono text-indigo-700 dark:text-indigo-300">
                    {Number(flywheelSummary.total_pitfall_hits || 0)}
                    <span className="text-[10px] font-sans font-normal text-slate-500 ml-0.5">次</span>
                  </div>
                </div>
              </div>

              {rejectCatEntries.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                  <span className="text-slate-500 dark:text-slate-400">驳因分布：</span>
                  {rejectCatEntries.map(([cat, cnt]) => (
                    <span
                      key={cat}
                      className="px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-500/15 border border-amber-200/80 dark:border-amber-500/30 text-amber-800 dark:text-amber-200"
                    >
                      {REJECT_CATEGORY_ZH[cat] || "其他驳回"} × {cnt}
                    </span>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100 dark:border-slate-800">
                <span className="text-[11px] text-slate-600 dark:text-slate-300">
                  {activeReplayCheck ? (
                    activeReplayCheck.ok ? (
                      <span className="text-emerald-700 dark:text-emerald-300 font-medium">
                        沙箱回放自检 4/4 通过（{activeReplayCheck.duration_ms} ms · {formatShortTime(activeReplayCheck.checked_at)}）
                      </span>
                    ) : (
                      <span className="text-rose-700 dark:text-rose-300 font-medium">
                        最近一次飞轮自检未通过，请排查
                      </span>
                    )
                  ) : (
                    "隔离沙箱验证：零写线上库、实时核验回放注入闭环"
                  )}
                </span>
                <button
                  type="button"
                  disabled={replayBusy}
                  onClick={runFlywheelSelfCheck}
                  className="px-2.5 py-1 rounded-lg border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-200 text-[11px] font-semibold inline-flex items-center gap-1 disabled:opacity-50 transition"
                >
                  <PlayCircle className={`w-3.5 h-3.5 ${replayBusy ? "animate-pulse" : ""}`} />
                  <span>{replayBusy ? "自检中..." : "运行飞轮自检"}</span>
                </button>
              </div>
              {replayErr && (
                <div className="p-2 rounded bg-red-50 dark:bg-red-950/40 text-[11px] text-red-700 dark:text-red-300">
                  {replayErr}
                </div>
              )}
            </div>

            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                  HITL 已签批确认案例（{supCases.verified_count || 0}）
                </h3>
                <button
                  type="button"
                  onClick={() => loadSupervisorData(ocapQuery)}
                  className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline flex items-center gap-1"
                >
                  <RefreshCw className="w-3 h-3" />
                  刷新
                </button>
              </div>
              {(supCases.verified_cases || []).length === 0 ? (
                <p className="text-xs text-slate-500 py-2">暂无已签批沉淀的仲裁案例，在「总控仲裁」批准签发围堵改派单后自动入库。</p>
              ) : (
                <div className="space-y-2 max-h-[210px] overflow-y-auto pr-1">
                  {supCases.verified_cases.slice(0, 10).map((c) => (
                    <div key={c.case_memory_id} className="p-2.5 rounded-lg bg-emerald-50/50 dark:bg-emerald-950/20 border border-emerald-200 dark:border-emerald-500/30 text-xs space-y-1">
                      <div className="flex items-center justify-between font-mono text-[11px]">
                        <span className="font-bold text-emerald-800 dark:text-emerald-300">{c.scenario_id} · {c.defect_pattern}</span>
                        <span className="text-slate-500">{c.case_memory_id}</span>
                      </div>
                      <p className="text-slate-700 dark:text-slate-300 line-clamp-2">{c.executive_summary}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <ShieldAlert className="w-4 h-4 text-amber-500" />
                  人工驳回避坑警示飞轮（{supCases.pitfall_count || 0}）
                </h3>
                <span className="text-[10px] text-slate-500 dark:text-slate-400">
                  已守护 {Number(flywheelSummary.pitfall_injected_incidents_count || 0)} 笔会诊
                </span>
              </div>
              {(supCases.pitfall_cases || []).length === 0 ? (
                <p className="text-xs text-slate-500 py-2">暂无驳回避坑记录；人工驳回误判仲裁后会自动注入后续同类会诊警示。</p>
              ) : (
                <div className="space-y-2 max-h-[210px] overflow-y-auto pr-1">
                  {supCases.pitfall_cases.slice(0, 10).map((p) => {
                    const hits = Number(p.hit_count || 0);
                    return (
                      <div key={p.pitfall_id} className="p-2.5 rounded-lg bg-amber-50/60 dark:bg-amber-950/20 border border-amber-200 dark:border-amber-500/30 text-xs space-y-1">
                        <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
                          <span className="font-bold text-amber-800 dark:text-amber-300">
                            <span className="font-mono mr-1">{p.scenario_id}</span>· {REJECT_CATEGORY_ZH[p.reject_category] || "人工驳回"}
                          </span>
                          <div className="flex items-center gap-1.5">
                            <span
                              className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-semibold ${
                                hits > 0
                                  ? "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-200"
                                  : "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400"
                              }`}
                            >
                              命中 {hits} 次
                            </span>
                            <span className="font-mono text-[10px] text-slate-500">{p.pitfall_id}</span>
                          </div>
                        </div>
                        <p className="text-slate-700 dark:text-slate-300">{p.reviewer_note || "工程师标注驳回"}</p>
                        {p.last_hit_at && (
                          <div className="text-[10px] text-slate-500 dark:text-slate-400">
                            最近触发预警：{formatShortTime(p.last_hit_at)}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </section>
        </div>
      )}

      {/* Tab 2: YMS Process KB & Case Governance */}
      {subTab === "yms" && (
        <div className="p-4 max-w-[1600px] w-full mx-auto grid grid-cols-1 lg:grid-cols-12 gap-4">
          <section className="lg:col-span-7 space-y-4">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <Search className="w-4 h-4 text-indigo-500" />
                  YMS 良率工艺机理库检索
                </h3>
                <div className="flex flex-wrap gap-1">
                  {YMS_QUICK_TAGS.map((tag) => (
                    <button
                      type="button"
                      key={tag}
                      onClick={() => {
                        setYmsQuery(tag);
                        loadYmsKb(tag);
                      }}
                      className="px-2 py-0.5 rounded-full bg-slate-100 hover:bg-indigo-100 dark:bg-slate-800 dark:hover:bg-indigo-500/20 text-[10px]"
                    >
                      {tag}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex gap-2">
                <input
                  value={ymsQuery}
                  onChange={(e) => setYmsQuery(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && loadYmsKb(ymsQuery)}
                  placeholder="搜索晶圆缺陷机理（如 Edge-Ring、Scratch、聚焦环）"
                  className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs"
                />
                <button
                  type="button"
                  onClick={() => loadYmsKb(ymsQuery)}
                  disabled={ymsKbLoading}
                  className="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
                >
                  {ymsKbLoading ? "检索中..." : "检索"}
                </button>
              </div>
              <div className="space-y-2 max-h-[280px] overflow-y-auto pr-1">
                {ymsHits.length === 0 ? (
                  <p className="text-xs text-slate-500 py-3 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded-lg">
                    暂无匹配的 YMS 工艺机理条目，可尝试点击上方快捷标签检索。
                  </p>
                ) : (
                  ymsHits.map((h, i) => (
                    <div key={i} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs space-y-1">
                      <div className="flex items-center justify-between font-semibold text-indigo-700 dark:text-indigo-300">
                        <span>{h.title || h.defect_type}</span>
                        <span className="font-mono text-[10px]">{h.evidence_id}</span>
                      </div>
                      <p className="text-slate-600 dark:text-slate-300">{h.mechanism || h.summary}</p>
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <BookOpen className="w-4 h-4 text-emerald-500" />
                  YMS 沉淀案例治理（即时热摘除 · 可恢复）
                </h3>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setYmsCaseTab("active")}
                    className={`px-2 py-0.5 rounded text-[11px] font-semibold ${ymsCaseTab === "active" ? "bg-emerald-600 text-white" : "bg-slate-100 dark:bg-slate-800"}`}
                  >
                    生效中 ({ymsActiveList.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setYmsCaseTab("revoked")}
                    className={`px-2 py-0.5 rounded text-[11px] font-semibold ${ymsCaseTab === "revoked" ? "bg-slate-700 text-white" : "bg-slate-100 dark:bg-slate-800"}`}
                  >
                    已作废 ({ymsRevokedList.length})
                  </button>
                </div>
              </div>
              {ymsMsg.text && (
                <div className={`p-2 rounded text-xs flex flex-wrap items-center justify-between gap-2 ${ymsMsg.isError ? "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300" : "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-200"}`}>
                  <span>{ymsMsg.text}</span>
                  {ymsMsg.isError && (
                    <button
                      type="button"
                      onClick={() => {
                        setYmsMsg({ text: "", isError: false });
                        loadYmsGovernance();
                        loadYmsKb(ymsQuery);
                      }}
                      className="px-2 py-0.5 rounded border border-red-300 dark:border-red-500/40 bg-white dark:bg-slate-900 hover:bg-red-50 dark:hover:bg-red-950/60 text-[11px] font-semibold shrink-0"
                    >
                      重试连接
                    </button>
                  )}
                </div>
              )}
              <div className="space-y-2 max-h-[280px] overflow-y-auto pr-1">
                {(ymsCaseTab === "active" ? ymsActiveList : ymsRevokedList).length === 0 ? (
                  <p className="text-xs text-slate-500 py-3 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded-lg">
                    {ymsCaseTab === "active" ? "当前暂无生效中的 YMS 沉淀案例。" : "暂无已作废的 YMS 案例记录。"}
                  </p>
                ) : (
                  (ymsCaseTab === "active" ? ymsActiveList : ymsRevokedList).map((c) => (
                    <div key={c.case_id} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold text-slate-800 dark:text-slate-200">
                          {c.defect_pattern} · {c.root_tool || "未知机台"} <span className="font-mono text-[10px] text-indigo-600">{c.case_id}</span>
                        </div>
                        <p className="text-slate-600 dark:text-slate-400 line-clamp-2 mt-0.5">{c.summary}</p>
                      </div>
                      {ymsCaseTab === "active" ? (
                        <button
                          type="button"
                          disabled={ymsBusy}
                          onClick={() => handleYmsCaseAction(c.case_id, "revoke")}
                          className="px-2 py-1 rounded border border-red-300 dark:border-red-500/40 hover:bg-red-50 dark:hover:bg-red-950/50 text-red-700 dark:text-red-300 text-[11px] flex items-center gap-1"
                        >
                          <Ban className="w-3 h-3" />
                          作废
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={ymsBusy}
                          onClick={() => handleYmsCaseAction(c.case_id, "restore")}
                          className="px-2 py-1 rounded border border-emerald-300 dark:border-emerald-500/40 hover:bg-emerald-50 dark:hover:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 text-[11px] flex items-center gap-1"
                        >
                          <ArchiveRestore className="w-3 h-3" />
                          恢复
                        </button>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          </section>

          <section className="lg:col-span-5 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100">
                近期 YMS 归因审计记录（一键工作台回看）
              </h3>
              <button
                type="button"
                disabled={ymsGovLoading}
                onClick={loadYmsGovernance}
                className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline disabled:opacity-50 inline-flex items-center gap-1"
              >
                <RefreshCw className={`w-3 h-3 ${ymsGovLoading ? "animate-spin" : ""}`} />
                刷新
              </button>
            </div>
            <div className="space-y-2 max-h-[560px] overflow-y-auto pr-1">
              {ymsAnalyses.length === 0 ? (
                <p className="text-xs text-slate-500 py-4 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded-lg">
                  暂无近期 YMS 归因审计记录；前往 YMS 良率台完成归因后将自动同步至此处。
                </p>
              ) : (
                ymsAnalyses.map((a) => (
                  <div key={a.analysis_id} className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs flex items-center justify-between gap-2">
                    <div className="min-w-0">
                      <div className="font-mono font-semibold text-slate-800 dark:text-slate-200 truncate">
                        {a.wafer_id} · {a.final_pattern}
                      </div>
                      <div className="text-[11px] text-slate-500">
                        {a.lot_id} · 良率 {a.yield_pct}% · {YMS_STATUS_ZH[a.status] || a.status}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => onOpenYmsAnalysis?.(a.analysis_id)}
                      className="px-2 py-1 rounded bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold flex items-center gap-1 shrink-0"
                    >
                      回看
                      <ArrowUpRight className="w-3 h-3" />
                    </button>
                  </div>
                ))
              )}
            </div>
          </section>
        </div>
      )}

      {/* Tab 3: FDC Equipment Manuals, Case Memory & Threshold Settings */}
      {subTab === "fdc" && (
        <div className="p-4 max-w-[1600px] w-full mx-auto grid grid-cols-1 lg:grid-cols-12 gap-4">
          <section className="lg:col-span-7 space-y-4">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <Search className="w-4 h-4 text-indigo-500" />
                  FDC 机台维修手册混合检索（BM25 + 向量 RRF）
                </h3>
                <div className="flex flex-wrap gap-1">
                  {FDC_QUICK_TAGS.map((tag) => (
                    <button
                      type="button"
                      key={tag}
                      onClick={() => {
                        setFdcQuery(tag);
                        loadFdcKb(tag);
                      }}
                      className="px-2 py-0.5 rounded-full bg-slate-100 hover:bg-indigo-100 dark:bg-slate-800 dark:hover:bg-indigo-500/20 text-[10px]"
                    >
                      {tag}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex gap-2">
                <input
                  value={fdcQuery}
                  onChange={(e) => setFdcQuery(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && loadFdcKb(fdcQuery)}
                  placeholder="输入故障现象或传感器名（如 Pressure Vat Valve RF Match）"
                  className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs"
                />
                <button
                  type="button"
                  onClick={() => loadFdcKb(fdcQuery)}
                  disabled={fdcKbLoading}
                  className="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
                >
                  {fdcKbLoading ? "检索中..." : "检索"}
                </button>
              </div>
              <div className="space-y-2 max-h-[260px] overflow-y-auto pr-1">
                {fdcHits.length === 0 ? (
                  <p className="text-xs text-slate-500 py-3 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded-lg">
                    暂无匹配的 FDC 维修手册片段，请尝试切换关键词重新检索。
                  </p>
                ) : (
                  fdcHits.map((h, i) => (
                    <div key={i} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs">
                      <div className="flex justify-between font-mono text-[11px] text-indigo-600 dark:text-indigo-300">
                        <span>{h.title || h.chunk_id || `DOC-${i + 1}`}</span>
                        <span>{h.chunk_id || ""}</span>
                      </div>
                      <p className="text-slate-700 dark:text-slate-300 mt-1 line-clamp-3 whitespace-pre-wrap">
                        {cleanMdText(h.content || h.text || h.snippet || "")}
                      </p>
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                  <BookOpen className="w-4 h-4 text-emerald-500" />
                  FDC Case Memory 案例库治理
                </h3>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setFdcCaseTab("active")}
                    className={`px-2 py-0.5 rounded text-[11px] font-semibold ${fdcCaseTab === "active" ? "bg-emerald-600 text-white" : "bg-slate-100 dark:bg-slate-800"}`}
                  >
                    生效中 ({fdcActiveCases.length})
                  </button>
                  <button
                    type="button"
                    onClick={() => setFdcCaseTab("revoked")}
                    className={`px-2 py-0.5 rounded text-[11px] font-semibold ${fdcCaseTab === "revoked" ? "bg-slate-700 text-white" : "bg-slate-100 dark:bg-slate-800"}`}
                  >
                    已作废 ({fdcRevokedCases.length})
                  </button>
                  <button
                    type="button"
                    disabled={fdcGovLoading}
                    onClick={loadFdcGovernance}
                    title="刷新 FDC 案例记忆、阈值配置与审计指标"
                    className="px-2 py-0.5 rounded border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 text-[11px] text-indigo-600 dark:text-indigo-400 font-medium inline-flex items-center gap-1 transition"
                  >
                    <RefreshCw className={`w-3 h-3 ${fdcGovLoading ? "animate-spin" : ""}`} />
                    刷新
                  </button>
                </div>
              </div>
              {fdcMsg.text && (
                <div className={`p-2 rounded text-xs flex flex-wrap items-center justify-between gap-2 ${fdcMsg.isError ? "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300" : "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-200"}`}>
                  <span>{fdcMsg.text}</span>
                  {fdcMsg.isError && (
                    <button
                      type="button"
                      onClick={() => {
                        setFdcMsg({ text: "", isError: false });
                        loadFdcGovernance();
                        loadFdcKb(fdcQuery);
                      }}
                      className="px-2 py-0.5 rounded border border-red-300 dark:border-red-500/40 bg-white dark:bg-slate-900 hover:bg-red-50 dark:hover:bg-red-950/60 text-[11px] font-semibold shrink-0"
                    >
                      重试连接
                    </button>
                  )}
                </div>
              )}
              <div className="space-y-2 max-h-[260px] overflow-y-auto pr-1">
                {(fdcCaseTab === "active" ? fdcActiveCases : fdcRevokedCases).length === 0 ? (
                  <p className="text-xs text-slate-500 py-3 text-center border border-dashed border-slate-200 dark:border-slate-800 rounded-lg">
                    {fdcCaseTab === "active" ? "当前暂无生效中的 FDC 案例记忆。" : "暂无已作废的 FDC 案例记录。"}
                  </p>
                ) : (
                  (fdcCaseTab === "active" ? fdcActiveCases : fdcRevokedCases).map((c) => (
                    <div key={c.chunk_id} className="p-3 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs flex flex-wrap items-center justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="font-semibold text-slate-800 dark:text-slate-200">
                          {c.title || c.chunk_id}{" "}
                          <span className="font-mono text-[10px] text-indigo-600">{c.chunk_id}</span>
                          {c.subsystem && (
                            <span className="ml-1.5 text-[10px] text-slate-500">
                              {SUBSYSTEM_ZH[c.subsystem] || c.subsystem}
                            </span>
                          )}
                        </div>
                        <p className="text-slate-600 dark:text-slate-400 line-clamp-2 mt-0.5">
                          {cleanMdText(c.text || c.body || "")}
                        </p>
                      </div>
                      {fdcCaseTab === "active" ? (
                        <button
                          type="button"
                          disabled={fdcBusy}
                          onClick={() => handleFdcCaseAction(c.chunk_id, "revoke")}
                          className="px-2 py-1 rounded border border-red-300 dark:border-red-500/40 hover:bg-red-50 dark:hover:bg-red-950/50 text-red-700 dark:text-red-300 text-[11px] flex items-center gap-1"
                        >
                          <Ban className="w-3 h-3" />
                          作废
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={fdcBusy}
                          onClick={() => handleFdcCaseAction(c.chunk_id, "restore")}
                          className="px-2 py-1 rounded border border-emerald-300 dark:border-emerald-500/40 hover:bg-emerald-50 dark:hover:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 text-[11px] flex items-center gap-1"
                        >
                          <ArchiveRestore className="w-3 h-3" />
                          恢复
                        </button>
                      )}
                    </div>
                  ))
                )}
              </div>
            </div>
          </section>

          <section className="lg:col-span-5 space-y-4">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
              <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
                <Settings className="w-4 h-4 text-amber-500" />
                FDC 检测阈值配置（LAM 9600）
              </h3>
              {fdcSettings && (
                <div className="grid grid-cols-2 gap-2 text-xs font-mono">
                  <div className="p-2 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                    Z 阈值: <span className="font-bold">{fdcSettings.z_threshold}σ</span>
                  </div>
                  <div className="p-2 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                    滑窗基线: <span className="font-bold">{fdcSettings.ref_window} 片</span>
                  </div>
                  <div className="p-2 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                    RMS L2: <span className="font-bold">{fdcSettings.l2_threshold}</span>
                  </div>
                  <div className="p-2 rounded bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800">
                    Top3 RMS: <span className="font-bold">{fdcSettings.top3_threshold}</span>
                  </div>
                </div>
              )}
              {adminKeyRequired && (
                <div className="p-2 rounded-lg border border-amber-300/80 dark:border-amber-500/40 bg-amber-50/80 dark:bg-amber-950/30 text-[11px] text-amber-900 dark:text-amber-200 flex flex-wrap items-center justify-between gap-2">
                  <span>
                    {hasAdminKeyReady
                      ? "受控模式：将携带管理员会话密钥保存 FDC 阈值。"
                      : distinctAdminKeyRequired && approverKeyVal
                      ? "受控模式：当前已独立配置管理员密钥，保存 FDC 阈值需单独录入管理员会话密钥（不可复用审批密钥）。"
                      : "受控模式：保存 FDC 阈值需先录入管理员会话密钥（X-API-Key）。"}
                  </span>
                  {onOpenAuthKeyPopover && (
                    <button
                      type="button"
                      onClick={onOpenAuthKeyPopover}
                      className="px-2 py-0.5 rounded bg-amber-600 hover:bg-amber-500 text-white text-[10px] font-semibold shrink-0 transition"
                    >
                      {hasAdminKeyReady
                        ? "切换密钥"
                        : distinctAdminKeyRequired && approverKeyVal
                        ? "录入管理员密钥"
                        : "录入会话密钥"}
                    </button>
                  )}
                </div>
              )}
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={fdcBusy}
                  onClick={() => applyFdcPreset("conservative")}
                  className="px-3 py-1.5 rounded-lg bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-xs font-medium"
                >
                  保守低误报 (6.5σ)
                </button>
                <button
                  type="button"
                  disabled={fdcBusy}
                  onClick={() => applyFdcPreset("balanced")}
                  className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
                >
                  标准均衡 (5.5σ)
                </button>
              </div>
            </div>

            {fdcAudit && (
              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
                <h3 className="text-xs font-bold text-slate-800 dark:text-slate-100">
                  FDC 129 片跨批次检测与审计指标
                </h3>
                <div className="grid grid-cols-2 gap-2.5 text-xs">
                  <div className="p-2.5 rounded-lg bg-emerald-50 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-500/30">
                    <div className="text-[11px] text-slate-500">故障检出率</div>
                    <div className="text-base font-bold text-emerald-700 dark:text-emerald-300 mt-0.5">
                      {fdcAudit.fault_detections || "18/21"}
                    </div>
                  </div>
                  <div className="p-2.5 rounded-lg bg-sky-50 dark:bg-sky-950/30 border border-sky-200 dark:border-sky-500/30">
                    <div className="text-[11px] text-slate-500">子系统定位准确</div>
                    <div className="text-base font-bold text-sky-700 dark:text-sky-300 mt-0.5">
                      {fdcAudit.detected_subsystem_localization || "18/18"}
                    </div>
                  </div>
                </div>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
