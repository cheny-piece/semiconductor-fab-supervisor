import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiUrl, buildApproverHeaders, readSharedTheme, writeSharedTheme } from "./utils/apiBase.js";
import { resolveCrossSpecialistTarget } from "./utils/contextSync.js";
import { extractErrorMessage } from "./utils/httpError.js";
import PipelineStatusBar from "./components/PipelineStatusBar.jsx";
import IncidentSidebar from "./components/IncidentSidebar.jsx";
import ArbitrationSwimlane from "./components/ArbitrationSwimlane.jsx";
import DispatchGanttPanel from "./components/DispatchGanttPanel.jsx";
import ClosureLedgerPanel from "./components/ClosureLedgerPanel.jsx";

const YmsWorkbenchView = lazy(() => import("./components/YmsWorkbenchView.jsx"));
const FdcWorkbenchView = lazy(() => import("./components/FdcWorkbenchView.jsx"));
const UnifiedKnowledgeCenter = lazy(() => import("./components/UnifiedKnowledgeCenter.jsx"));
const ProtocolAndEvalView = lazy(() => import("./components/ProtocolAndEvalView.jsx"));
const SimInjectorModal = lazy(() => import("./components/SimInjectorModal.jsx"));

const VALID_MODULES = new Set(["workbench", "yms", "fdc", "knowledge", "protocol"]);

function resolveInitialModule() {
  if (typeof window === "undefined") return "workbench";
  const params = new URLSearchParams(window.location.search);
  const mod = (params.get("module") || params.get("tab") || "").trim().toLowerCase();
  if (mod === "supervisor") return "workbench";
  return VALID_MODULES.has(mod) ? mod : "workbench";
}

function syncIncidentIdInUrl(nextIncidentId) {
  if (typeof window === "undefined" || !window.history?.replaceState) return;
  try {
    const url = new URL(window.location.href);
    const cleaned = String(nextIncidentId || "").trim();
    if (cleaned) {
      url.searchParams.set("incident_id", cleaned);
      url.searchParams.delete("scenario_id");
      url.searchParams.delete("lot_id");
      url.searchParams.delete("wafer_id");
      url.searchParams.delete("from");
    } else {
      url.searchParams.delete("incident_id");
    }
    window.history.replaceState({}, "", url.toString());
  } catch {
    // Ignore restricted history environments
  }
}

function ModuleLoadingFallback({ label }) {
  return (
    <div className="flex-1 flex items-center justify-center p-10 text-xs text-slate-500 dark:text-slate-400 animate-pulse">
      正在加载 {label}...
    </div>
  );
}

const NODE_STAGE_INDEX = {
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

function parseSseChunks(rawBuffer, onParsedEvent) {
  const normalized = rawBuffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const remainder = blocks.pop() ?? "";

  for (const block of blocks) {
    if (!block.trim()) continue;
    let headerEvent = "";
    const dataLines = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) {
        headerEvent = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (dataLines.length > 0) {
      try {
        const parsed = JSON.parse(dataLines.join("\n"));
        const evType = parsed.event || headerEvent || "message";
        onParsedEvent(evType, { ...parsed, event: evType });
      } catch {
        // Ignore malformed/comment chunk
      }
    }
  }
  return remainder;
}

function extractReadableError(payload, httpStatus) {
  return extractErrorMessage(payload, httpStatus);
}

function normalizeHistoricalEvents(rec) {
  if (!rec) return [];
  if (Array.isArray(rec.swimlane_events) && rec.swimlane_events.length > 0) {
    return rec.swimlane_events.filter(
      (e) => e && (e.event === "agent_report" || e.event === "conflict_detected")
    );
  }
  const synth = [];
  if (Array.isArray(rec.agent_reports)) {
    rec.agent_reports.forEach((r, idx) => {
      synth.push({ event: "agent_report", seq_id: idx + 1, ...r });
    });
  }
  if (rec.conflict && rec.conflict.conflict_type) {
    synth.push({
      event: "conflict_detected",
      seq_id: 50,
      ...rec.conflict,
    });
  }
  return synth;
}

function isSimulatedIncident(inc) {
  return Boolean(
    inc?.is_simulated ||
      inc?.sandbox_isolated ||
      String(inc?.scenario_id || "").trim().toUpperCase().startsWith("SIM-")
  );
}

function isIncidentPendingHitl(inc) {
  const st = String(inc?.status || "").toLowerCase();
  const hitl = String(inc?.hitl_status || "").toLowerCase();
  return (
    (st === "awaiting_hitl" || st === "resolved") &&
    hitl !== "approved" &&
    hitl !== "rejected"
  );
}

function pickFeaturedIncidentForAutoHydrate(incList) {
  if (!Array.isArray(incList) || incList.length === 0) return null;
  const preferredScenarios = ["SCEN-19", "SCEN-10", "SCEN-15"];
  for (const sid of preferredScenarios) {
    const awaiting = incList.find(
      (i) => String(i.scenario_id || "").toUpperCase() === sid && isIncidentPendingHitl(i)
    );
    if (awaiting?.incident_id) return awaiting.incident_id;
  }
  const anyPending =
    incList.find(
      (i) => isIncidentPendingHitl(i) && (i.quarantined_chamber || Number(i.rescued_wafers || 0) > 0)
    ) || incList.find((i) => isIncidentPendingHitl(i));
  if (anyPending?.incident_id) return anyPending.incident_id;
  for (const sid of preferredScenarios) {
    const resolved = incList.find(
      (i) =>
        String(i.scenario_id || "").toUpperCase() === sid &&
        i.status !== "fast_pass_normal"
    );
    if (resolved?.incident_id) return resolved.incident_id;
  }
  const anyApproved = incList.find((i) => i.hitl_status === "approved");
  return anyApproved?.incident_id || incList[0]?.incident_id || null;
}

export default function App() {
  const [theme, setTheme] = useState(() => readSharedTheme());
  const isDark = theme === "dark";
  const [activeTab, setActiveTab] = useState(() => resolveInitialModule());
  const [workbenchStage, setWorkbenchStage] = useState("welcome");
  const [sidebarCollapsed, setSidebarCollapsed] = useState(
    () => typeof window !== "undefined" && window.innerWidth < 1024
  );
  const [visitedTabs, setVisitedTabs] = useState(() => new Set(["workbench", resolveInitialModule()]));
  const [knowledgeSubTab, setKnowledgeSubTab] = useState("supervisor");
  const [knowledgeSubTabTick, setKnowledgeSubTabTick] = useState(0);
  const [ymsReplayAnalysisId, setYmsReplayAnalysisId] = useState(null);
  const [inboundHandoff, setInboundHandoff] = useState(null);
  const [contextOverride, setContextOverride] = useState({
    lotId: "",
    waferId: "",
    fdcWaferId: "",
    chamber: "",
    pattern: "",
    syncToken: 0,
    syncSource: "supervisor",
  });

  // Platform & Sidebar State
  const [transportMode, setTransportMode] = useState("snapshot");
  const [health, setHealth] = useState(null);
  const [supervisorCard, setSupervisorCard] = useState(null);
  const [mesh, setMesh] = useState(null);
  const [observability, setObservability] = useState(null);
  const [scenarios, setScenarios] = useState([]);
  const [scenariosLoading, setScenariosLoading] = useState(true);
  const [selectedScenarioId, setSelectedScenarioId] = useState("");
  const [forceDeep, setForceDeep] = useState(false);
  const [incidents, setIncidents] = useState([]);
  const [historyFilter, setHistoryFilter] = useState("all");
  const [historyQuery, setHistoryQuery] = useState("");
  const [filteredIncidents, setFilteredIncidents] = useState(null);
  const [filteredIncidentsTotal, setFilteredIncidentsTotal] = useState(null);
  const [ledgerSummary, setLedgerSummary] = useState(null);
  const [justFinalizedIncidentId, setJustFinalizedIncidentId] = useState(null);
  const [historyFilterLoading, setHistoryFilterLoading] = useState(false);
  const [historyFilterError, setHistoryFilterError] = useState("");
  const [refreshingTelemetry, setRefreshingTelemetry] = useState(false);

  // Active Consultation State
  const [streaming, setStreaming] = useState(false);
  const [stageMessage, setStageMessage] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [incidentId, setIncidentId] = useState(null);
  const [activeIncidentScenarioId, setActiveIncidentScenarioId] = useState("");
  const [version, setVersion] = useState(0);
  const [latencyMs, setLatencyMs] = useState(null);
  const [tokenUsage, setTokenUsage] = useState(null);
  const [swimlaneEvents, setSwimlaneEvents] = useState([]);
  const [arbitration, setArbitration] = useState(null);
  const [blastRadius, setBlastRadius] = useState(null);
  const [schedule, setSchedule] = useState(null);
  const [wipScenarioId, setWipScenarioId] = useState("default");
  const [previewSchedule, setPreviewSchedule] = useState(null);
  const [previewWipScenarioId, setPreviewWipScenarioId] = useState(null);
  const [wipPreviewBusy, setWipPreviewBusy] = useState(false);
  const [hitlStatus, setHitlStatus] = useState(null);
  const [approvalReceipt, setApprovalReceipt] = useState(null);

  const [pipelineState, setPipelineState] = useState({
    currentNode: null,
    maxReachedIdx: -1,
    isDone: false,
    hasConflict: false,
    arbStatus: null,
    hitlStatus: null,
  });

  // HITL Constraint & Approval Action States
  const [constraintBusy, setConstraintBusy] = useState(false);
  const [constraintViolation, setConstraintViolation] = useState(null);
  const [constraintSuccessMsg, setConstraintSuccessMsg] = useState("");
  const [approveBusy, setApproveBusy] = useState(false);
  const [approveError, setApproveError] = useState("");
  const [hitlSpotlightTick, setHitlSpotlightTick] = useState(0);
  const [newTriageRequestTick, setNewTriageRequestTick] = useState(0);
  const [authPopoverOpenTick, setAuthPopoverOpenTick] = useState(0);
  const [simModalOpen, setSimModalOpen] = useState(false);
  const [simGrade, setSimGrade] = useState(null);
  const [simGradeError, setSimGradeError] = useState("");
  const [simGradeLoading, setSimGradeLoading] = useState(false);

  const streamAbortRef = useRef(null);
  const telemetryAbortRef = useRef(null);
  const telemetrySeqRef = useRef(0);
  const historyAbortRef = useRef(null);
  const historyLoadSeqRef = useRef(0);
  const historyListAbortRef = useRef(null);
  const historyListSeqRef = useRef(0);
  const historyFilterStateRef = useRef({ filter: "all", query: "" });
  const simGradeAbortRef = useRef(null);
  const simGradeSeqRef = useRef(0);
  const wipPreviewAbortRef = useRef(null);
  const constraintAbortRef = useRef(null);
  const approveAbortRef = useRef(null);
  const actionSeqRef = useRef(0);
  const constraintSeqRef = useRef(0);
  const approveSeqRef = useRef(0);
  const wipPreviewSeqRef = useRef(0);
  const activeIncidentIdRef = useRef(null);
  const nextPendingBusyRef = useRef(false);
  const timerRef = useRef(null);
  const transportModeRef = useRef(transportMode);
  const autoHydratedRef = useRef(false);

  useEffect(() => {
    activeIncidentIdRef.current = incidentId;
  }, [incidentId]);

  useEffect(() => {
    transportModeRef.current = transportMode;
  }, [transportMode]);

  useEffect(() => {
    const root = document.documentElement;
    if (isDark) root.classList.add("dark");
    else root.classList.remove("dark");
    writeSharedTheme(theme);
  }, [theme, isDark]);

  // Keep mobile/narrow viewports focused on the active verdict/action stage by collapsing the left scenario drawer
  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(max-width: 1023px)");
    const syncCollapse = (e) => setSidebarCollapsed(Boolean(e.matches));
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", syncCollapse);
      return () => mq.removeEventListener("change", syncCollapse);
    }
    mq.addListener(syncCollapse);
    return () => mq.removeListener(syncCollapse);
  }, []);

  const fetchFilteredHistoryIncidents = useCallback(async (nextFilter, nextQuery) => {
    const f = String(nextFilter || "all").trim().toLowerCase() || "all";
    const q = String(nextQuery || "").trim();
    historyFilterStateRef.current = { filter: f, query: q };

    if (historyListAbortRef.current) {
      historyListAbortRef.current.abort();
      historyListAbortRef.current = null;
    }
    const seq = ++historyListSeqRef.current;

    if (f === "all" && !q) {
      setFilteredIncidents(null);
      setFilteredIncidentsTotal(null);
      setHistoryFilterError("");
      setHistoryFilterLoading(false);
      return;
    }

    const ctrl = new AbortController();
    historyListAbortRef.current = ctrl;
    setHistoryFilterLoading(true);
    setHistoryFilterError("");
    try {
      const qs = new URLSearchParams({ summary: "true", limit: "30" });
      if (f === "sim") {
        qs.set("is_simulated", "true");
      } else {
        qs.set("is_simulated", "false");
        if (f !== "all") {
          qs.set("status", f);
        }
      }
      if (q) {
        qs.set("q", q);
      }
      const resp = await fetch(apiUrl(`/api/supervisor/incidents?${qs.toString()}`), {
        signal: ctrl.signal,
      });
      if (historyListSeqRef.current !== seq) return;
      if (!resp.ok) {
        const raw = await resp.text().catch(() => "");
        if (historyListSeqRef.current !== seq) return;
        setHistoryFilterError(`历史工单筛选失败（${extractReadableError(raw, resp.status)}）`);
        return;
      }
      const data = await resp.json();
      if (historyListSeqRef.current !== seq) return;
      const list = Array.isArray(data?.incidents) ? data.incidents : [];
      setFilteredIncidents(list);
      setFilteredIncidentsTotal(typeof data?.total_matched === "number" ? data.total_matched : list.length);
      if (data?.ledger_summary && typeof data.ledger_summary === "object") {
        setLedgerSummary(data.ledger_summary);
      }
      setHistoryFilterError("");
    } catch (err) {
      if (err?.name === "AbortError" || historyListSeqRef.current !== seq) return;
      setHistoryFilterError(`历史工单筛选请求中断：${err?.message || "网络异常"}`);
    } finally {
      if (historyListAbortRef.current === ctrl) {
        historyListAbortRef.current = null;
      }
      if (historyListSeqRef.current === seq) {
        setHistoryFilterLoading(false);
      }
    }
  }, []);

  const handleHistoryFilterChange = useCallback(
    (nextFilter) => {
      const f = String(nextFilter || "all");
      setHistoryFilter(f);
      fetchFilteredHistoryIncidents(f, historyFilterStateRef.current.query);
    },
    [fetchFilteredHistoryIncidents]
  );

  const handleHistoryQueryChange = useCallback(
    (nextQuery) => {
      const q = String(nextQuery ?? "");
      setHistoryQuery(q);
      fetchFilteredHistoryIncidents(historyFilterStateRef.current.filter, q);
    },
    [fetchFilteredHistoryIncidents]
  );

  const fetchTelemetryAndLists = useCallback(async (modeOverride, forceProbe = false) => {
    const effectiveMode =
      modeOverride === "live" || modeOverride === "snapshot"
        ? modeOverride
        : transportModeRef.current;
    const meshQuery = `?transport_mode=${encodeURIComponent(effectiveMode)}${
      forceProbe || effectiveMode === "live" ? "&probe=true" : ""
    }`;

    if (telemetryAbortRef.current) {
      telemetryAbortRef.current.abort();
      telemetryAbortRef.current = null;
    }
    const ctrl = new AbortController();
    telemetryAbortRef.current = ctrl;
    const seq = ++telemetrySeqRef.current;
    const fetchOpts = { signal: ctrl.signal };

    setRefreshingTelemetry(true);
    try {
      const [hRes, cardRes, meshRes, incRes, obsRes] = await Promise.all([
        fetch(apiUrl("/health"), fetchOpts).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/.well-known/agent.json"), fetchOpts).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl(`/api/supervisor/mesh${meshQuery}`), fetchOpts).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/api/supervisor/incidents?summary=true&is_simulated=false&limit=20"), fetchOpts).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/api/observability"), fetchOpts).then((r) => (r.ok ? r.json() : null)).catch(() => null),
      ]);
      if (telemetrySeqRef.current !== seq || ctrl.signal.aborted) return [];
      if (hRes) setHealth(hRes);
      if (cardRes) setSupervisorCard(cardRes);
      if (meshRes) setMesh(meshRes);
      const incList = incRes && Array.isArray(incRes.incidents) ? incRes.incidents : [];
      if (incRes && Array.isArray(incRes.incidents)) setIncidents(incList);
      if (incRes && incRes.ledger_summary && typeof incRes.ledger_summary === "object") {
        setLedgerSummary(incRes.ledger_summary);
      }
      if (obsRes) setObservability(obsRes);
      const { filter: activeFilter, query: activeQuery } = historyFilterStateRef.current;
      if (activeFilter !== "all" || activeQuery) {
        fetchFilteredHistoryIncidents(activeFilter, activeQuery);
      }
      return incList;
    } finally {
      if (telemetryAbortRef.current === ctrl) {
        telemetryAbortRef.current = null;
      }
      if (telemetrySeqRef.current === seq) {
        setRefreshingTelemetry(false);
      }
    }
  }, [fetchFilteredHistoryIncidents]);

  const refreshScenariosCatalog = useCallback(async () => {
    try {
      const r = await fetch(apiUrl("/api/supervisor/scenarios"));
      if (!r.ok) return null;
      const data = await r.json();
      const list = Array.isArray(data?.scenarios) ? data.scenarios : [];
      setScenarios(list);
      return list;
    } catch {
      // ignore transient refresh failure
      return null;
    }
  }, []);

  const fetchSimGradeForIncident = useCallback(async (scenId, incId) => {
    const sid = String(scenId || "").trim().toUpperCase();
    if (simGradeAbortRef.current) {
      simGradeAbortRef.current.abort();
      simGradeAbortRef.current = null;
    }
    const seq = ++simGradeSeqRef.current;
    if (!sid.startsWith("SIM-") || !incId) {
      setSimGrade(null);
      setSimGradeError("");
      setSimGradeLoading(false);
      return;
    }
    const ctrl = new AbortController();
    simGradeAbortRef.current = ctrl;
    setSimGradeLoading(true);
    setSimGradeError("");
    try {
      const r = await fetch(
        apiUrl(`/api/sim/scenarios/${encodeURIComponent(sid)}/grade/${encodeURIComponent(incId)}`),
        { signal: ctrl.signal }
      );
      if (simGradeSeqRef.current !== seq) return;
      if (r.ok) {
        const data = await r.json();
        if (simGradeSeqRef.current !== seq) return;
        setSimGrade(data);
        setSimGradeError("");
      } else {
        const raw = await r.text().catch(() => "");
        if (simGradeSeqRef.current !== seq) return;
        setSimGrade(null);
        if (r.status === 404) {
          setSimGradeError(`仿真场景 ${sid} 的真值记录已从沙箱清空或不存在，无法开封盲测对账。`);
        } else {
          setSimGradeError(`盲测真值对账接口返回异常（${extractReadableError(raw, r.status)}）。`);
        }
      }
    } catch (err) {
      if (err?.name === "AbortError" || simGradeSeqRef.current !== seq) return;
      setSimGrade(null);
      setSimGradeError(`加载盲测真值对账失败：${err?.message || "网络连接中断"}`);
    } finally {
      if (simGradeAbortRef.current === ctrl) {
        simGradeAbortRef.current = null;
      }
      if (simGradeSeqRef.current === seq) {
        setSimGradeLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (streaming || !incidentId || !arbitration) return;
    if (String(activeIncidentScenarioId || "").toUpperCase().startsWith("SIM-")) {
      fetchSimGradeForIncident(activeIncidentScenarioId, incidentId);
    } else {
      if (simGradeAbortRef.current) {
        simGradeAbortRef.current.abort();
        simGradeAbortRef.current = null;
      }
      simGradeSeqRef.current += 1;
      setSimGrade(null);
      setSimGradeError("");
      setSimGradeLoading(false);
    }
  }, [streaming, incidentId, arbitration, activeIncidentScenarioId, fetchSimGradeForIncident]);

  const handleTransportModeChange = useCallback(
    (nextMode) => {
      if (nextMode !== "live" && nextMode !== "snapshot") return;
      transportModeRef.current = nextMode;
      setTransportMode(nextMode);
      fetchTelemetryAndLists(nextMode, nextMode === "live");
    },
    [fetchTelemetryAndLists]
  );

  useEffect(() => {
    const params = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : new URLSearchParams();
    const qIncidentId = (params.get("incident_id") || "").trim();
    const qScenarioId = (params.get("scenario_id") || "").trim();
    const qLotId = (params.get("lot_id") || "").trim();
    const qWaferId = (params.get("wafer_id") || "").trim();
    const qFrom = (params.get("from") || "").trim().toLowerCase();
    const hasExplicitInboundParams = Boolean(qIncidentId || qScenarioId || qLotId || qWaferId || qFrom);

    const tryAutoHydrateFeatured = (initialIncidents) => {
      if (hasExplicitInboundParams || autoHydratedRef.current || streamAbortRef.current) return;
      const featuredId = pickFeaturedIncidentForAutoHydrate(initialIncidents);
      if (!featuredId) return;
      autoHydratedRef.current = true;
      const seq = ++historyLoadSeqRef.current;
      if (historyAbortRef.current) historyAbortRef.current.abort();
      const ctrl = new AbortController();
      historyAbortRef.current = ctrl;
      fetch(apiUrl(`/api/supervisor/incidents/${encodeURIComponent(featuredId)}`), {
        signal: ctrl.signal,
      })
        .then((r) => (r.ok ? r.json() : null))
        .then((rec) => {
          if (
            rec &&
            rec.incident_id &&
            !streamAbortRef.current &&
            historyLoadSeqRef.current === seq
          ) {
            if (rec.scenario_id) setSelectedScenarioId(rec.scenario_id);
            hydrateRecordIntoWorkbench(rec, false);
            setWorkbenchStage("verdict");
          }
        })
        .catch(() => {});
    };

    fetchTelemetryAndLists("snapshot", false).then(tryAutoHydrateFeatured);

    if (qIncidentId) {
      autoHydratedRef.current = true;
      const seq = ++historyLoadSeqRef.current;
      if (historyAbortRef.current) historyAbortRef.current.abort();
      const ctrl = new AbortController();
      historyAbortRef.current = ctrl;
      fetch(apiUrl(`/api/supervisor/incidents/${encodeURIComponent(qIncidentId)}`), {
        signal: ctrl.signal,
      })
        .then(async (r) => {
          if (!r.ok) {
            const raw = await r.text().catch(() => "");
            throw new Error(extractReadableError(raw, r.status));
          }
          return r.json();
        })
        .then((rec) => {
          if (rec && rec.incident_id && historyLoadSeqRef.current === seq) {
            if (rec.scenario_id) setSelectedScenarioId(rec.scenario_id);
            hydrateRecordIntoWorkbench(rec, false);
            syncIncidentIdInUrl(rec.incident_id);
            setWorkbenchStage("verdict");
          }
        })
        .catch((err) => {
          if (err?.name === "AbortError" || historyLoadSeqRef.current !== seq) return;
          setErrorMsg(`未找到链接指定的历史工单 ${qIncidentId}（${err?.message || "可能已被归档清理"}），请在左侧场景池重新选择。`);
        });
    }

    const scenariosAbortCtrl = new AbortController();
    setScenariosLoading(true);
    fetch(apiUrl("/api/supervisor/scenarios"), { signal: scenariosAbortCtrl.signal })
      .then((r) => (r.ok ? r.json() : { scenarios: [] }))
      .then((data) => {
        if (scenariosAbortCtrl.signal.aborted) return;
        const list = Array.isArray(data?.scenarios) ? data.scenarios : [];
        setScenarios(list);
        if (data?.transport_mode === "live" || data?.transport_mode === "snapshot") {
          transportModeRef.current = data.transport_mode;
          setTransportMode(data.transport_mode);
          if (data.transport_mode === "live") {
            fetchTelemetryAndLists("live", true).then(tryAutoHydrateFeatured);
          }
        }
        if (list.length > 0) {
          let matched = null;
          if (qScenarioId) {
            matched = list.find((s) => String(s.scenario_id).toUpperCase() === qScenarioId.toUpperCase());
          }
          if (!matched && qLotId) {
            matched = list.find((s) => String(s.lot_id || "").toUpperCase() === qLotId.toUpperCase());
          }
          if (!matched && qWaferId) {
            const wLow = qWaferId.toLowerCase();
            matched =
              list.find((s) => String(s.wafer_id || "").toLowerCase() === wLow) ||
              list.find((s) =>
                Object.values(s.fdc_wafer_map || {}).some((v) => String(v || "").toLowerCase() === wLow)
              );
          }
          const firstFeatured =
            matched ||
            list.find((s) => s.featured && s.category?.startsWith("conflict_")) ||
            list.find((s) => s.featured) ||
            list[0];
          if (!qIncidentId && !autoHydratedRef.current) {
            setSelectedScenarioId(firstFeatured.scenario_id);
          }
          if (!qIncidentId && (qFrom === "yms" || qFrom === "fdc" || qLotId || qWaferId)) {
            setInboundHandoff({
              source: qFrom === "fdc" ? "FDC 波形专家台" : "YMS 良率专家台",
              lotId: qLotId,
              waferId: qWaferId,
              scenarioId: firstFeatured.scenario_id,
              exactMatch: Boolean(matched),
            });
          }
        }
      })
      .catch(() => {})
      .finally(() => {
        if (!scenariosAbortCtrl.signal.aborted) setScenariosLoading(false);
      });
    return () => {
      scenariosAbortCtrl.abort();
    };
  }, [fetchTelemetryAndLists]);

  const stopElapsedTimer = () => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      stopElapsedTimer();
      telemetrySeqRef.current += 1;
      actionSeqRef.current += 1;
      constraintSeqRef.current += 1;
      approveSeqRef.current += 1;
      wipPreviewSeqRef.current += 1;
      if (streamAbortRef.current) streamAbortRef.current.abort();
      if (telemetryAbortRef.current) telemetryAbortRef.current.abort();
      if (historyAbortRef.current) historyAbortRef.current.abort();
      if (historyListAbortRef.current) historyListAbortRef.current.abort();
      if (simGradeAbortRef.current) simGradeAbortRef.current.abort();
      if (wipPreviewAbortRef.current) wipPreviewAbortRef.current.abort();
      if (constraintAbortRef.current) constraintAbortRef.current.abort();
      if (approveAbortRef.current) approveAbortRef.current.abort();
    };
  }, []);

  const clearWipPreview = useCallback(() => {
    setPreviewSchedule(null);
    setPreviewWipScenarioId(null);
  }, []);

  const invalidateInFlightActions = useCallback(() => {
    actionSeqRef.current += 1;
    constraintSeqRef.current += 1;
    approveSeqRef.current += 1;
    wipPreviewSeqRef.current += 1;
    if (wipPreviewAbortRef.current) {
      wipPreviewAbortRef.current.abort();
      wipPreviewAbortRef.current = null;
    }
    if (constraintAbortRef.current) {
      constraintAbortRef.current.abort();
      constraintAbortRef.current = null;
    }
    if (approveAbortRef.current) {
      approveAbortRef.current.abort();
      approveAbortRef.current = null;
    }
    setWipPreviewBusy(false);
    setConstraintBusy(false);
    setApproveBusy(false);
  }, []);

  const resetWorkbenchForNewRun = () => {
    setErrorMsg("");
    setStageMessage("正在初始化多 Agent 会诊状态机...");
    setIncidentId(null);
    setActiveIncidentScenarioId("");
    setVersion(0);
    setLatencyMs(0);
    setTokenUsage(null);
    setSwimlaneEvents([]);
    setArbitration(null);
    setBlastRadius(null);
    setSchedule(null);
    setWipScenarioId("default");
    clearWipPreview();
    setHitlStatus(null);
    setApprovalReceipt(null);
    setJustFinalizedIncidentId(null);
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");
    setPipelineState({
      currentNode: "ingest",
      maxReachedIdx: 0,
      isDone: false,
      hasConflict: false,
      arbStatus: null,
      hitlStatus: null,
    });
  };

  const hydrateRecordIntoWorkbench = (rec, preserveStreamEvents = false) => {
    if (!rec) return;
    const incId = rec.incident_id || rec.id || null;
    if (incId) setIncidentId(incId);
    setActiveIncidentScenarioId(String(rec.scenario_id || "").trim());
    const arb = rec.arbitration || null;
    if (!preserveStreamEvents) {
      setVersion(rec.version ?? 0);
      setLatencyMs(rec.latency_ms ?? null);
      setTokenUsage(rec.token_usage ?? null);
      setArbitration(arb);
      setBlastRadius(rec.blast_radius ?? null);
      setSchedule(rec.schedule ?? null);
    } else {
      if (rec.version != null) setVersion(rec.version);
      if (rec.latency_ms != null) setLatencyMs(rec.latency_ms);
      if (rec.token_usage !== undefined) setTokenUsage(rec.token_usage);
      if (arb) setArbitration(arb);
      if (rec.blast_radius !== undefined) setBlastRadius(rec.blast_radius);
      if (rec.schedule !== undefined) setSchedule(rec.schedule);
    }
    setWipScenarioId(rec.wip_scenario_id || rec.schedule?.wip_scenario_id || "default");
    clearWipPreview();

    const nextHitl = rec.hitl_status || null;
    const isSimRec = Boolean(
      rec.sandbox_isolated ||
        rec.is_simulated ||
        String(rec.scenario_id || "").toUpperCase().startsWith("SIM-")
    );
    setHitlStatus(nextHitl);
    setApprovalReceipt({
      committed_order: rec.committed_order || null,
      case_memory_id: rec.case_memory_id || null,
      pitfall_id: rec.pitfall_id || null,
      sandbox_isolated: isSimRec,
    });

    const histEvents = normalizeHistoricalEvents(rec);
    if (!preserveStreamEvents || histEvents.length > 0) {
      setSwimlaneEvents((prev) => (preserveStreamEvents && prev.length >= histEvents.length ? prev : histEvents));
    }

    const arbStatus = arb?.status || rec.status || "resolved";
    const hadConflict =
      histEvents.some((e) => e.event === "conflict_detected" || Number(e.round) > 1) ||
      Boolean(rec.conflict_type);

    const terminalMaxIdx =
      arbStatus === "fast_pass_normal"
        ? 0
        : arbStatus === "escalated_human_council"
        ? 3
        : 5;

    setPipelineState((prev) => ({
      currentNode:
        arbStatus === "fast_pass_normal"
          ? "fast_pass"
          : arbStatus === "escalated_human_council"
          ? "escalated"
          : "hitl_gate",
      maxReachedIdx: Math.max(preserveStreamEvents ? prev.maxReachedIdx : -1, terminalMaxIdx),
      isDone: true,
      hasConflict: (preserveStreamEvents && prev.hasConflict) || hadConflict,
      arbStatus,
      hitlStatus: nextHitl,
    }));
  };

  const handleCancelStream = () => {
    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
    }
    stopElapsedTimer();
    setStreaming(false);
    setStageMessage("");
    setErrorMsg("已手动中止当前多 Agent 会诊事件流。");
  };

  const handleStartConsultation = async (overrideScenarioId) => {
    const targetScenarioId =
      typeof overrideScenarioId === "string" && overrideScenarioId.trim()
        ? overrideScenarioId.trim()
        : selectedScenarioId;
    if (!targetScenarioId || streaming) return;
    if (targetScenarioId !== selectedScenarioId) {
      setSelectedScenarioId(targetScenarioId);
    }
    autoHydratedRef.current = true;
    setContextOverride((prev) => ({
      lotId: "",
      waferId: "",
      fdcWaferId: "",
      chamber: "",
      pattern: "",
      syncToken: (prev.syncToken || 0) + 1,
      syncSource: "supervisor",
    }));
    setActiveTab("workbench");
    setWorkbenchStage("verdict");

    if (historyAbortRef.current) {
      historyAbortRef.current.abort();
      historyAbortRef.current = null;
    }
    historyLoadSeqRef.current += 1;
    invalidateInFlightActions();

    if (streamAbortRef.current) streamAbortRef.current.abort();
    const controller = new AbortController();
    streamAbortRef.current = controller;

    resetWorkbenchForNewRun();
    if (simGradeAbortRef.current) {
      simGradeAbortRef.current.abort();
      simGradeAbortRef.current = null;
    }
    simGradeSeqRef.current += 1;
    setSimGrade(null);
    setSimGradeError("");
    setSimGradeLoading(false);
    setStreaming(true);

    const tStart = performance.now();
    stopElapsedTimer();
    timerRef.current = setInterval(() => {
      setLatencyMs(Math.round(performance.now() - tStart));
    }, 65);

    const isSimTarget = targetScenarioId.toUpperCase().startsWith("SIM-");
    try {
      const resp = await fetch(apiUrl("/api/supervisor/incidents/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scenario_id: targetScenarioId,
          transport_mode: isSimTarget ? "live" : transportModeRef.current,
          question: "",
          force_deep: forceDeep,
          wip_scenario_id: "default",
        }),
        signal: controller.signal,
      });

      if (!resp.ok) {
        const rawText = await resp.text().catch(() => "");
        throw new Error(extractReadableError(rawText, resp.status));
      }

      if (!resp.body) {
        throw new Error("服务端未返回可读会诊事件流");
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let sseBuffer = "";
      let receivedDone = false;
      let receivedError = false;

      const handleSseEvent = (evType, payload) => {
        if (streamAbortRef.current !== controller) return;

        if (payload.incident_id) {
          setIncidentId(payload.incident_id);
        }

        if (evType === "stage") {
          const node = payload.node || "ingest";
          const idx = NODE_STAGE_INDEX[node] ?? 0;
          setStageMessage(payload.message || `执行节点: ${node}`);
          setPipelineState((prev) => ({
            ...prev,
            currentNode: node,
            maxReachedIdx: Math.max(prev.maxReachedIdx, idx),
            hasConflict: prev.hasConflict || node === "reverify",
          }));
        } else if (evType === "agent_report") {
          setSwimlaneEvents((prev) => [...prev, payload]);
          const isRound2 = Number(payload.round) > 1;
          setPipelineState((prev) => ({
            ...prev,
            currentNode: isRound2 ? "reverify" : "parallel_triage",
            maxReachedIdx: Math.max(prev.maxReachedIdx, isRound2 ? 2 : 1),
            hasConflict: prev.hasConflict || isRound2,
          }));
        } else if (evType === "conflict_detected") {
          setSwimlaneEvents((prev) => [...prev, payload]);
          setPipelineState((prev) => ({
            ...prev,
            currentNode: "conflict_check",
            maxReachedIdx: Math.max(prev.maxReachedIdx, 2),
            hasConflict: true,
          }));
        } else if (evType === "arbitration") {
          const dec = payload.decision || payload.arbitration || null;
          setArbitration(dec);
          setPipelineState((prev) => ({
            ...prev,
            currentNode: dec?.status === "escalated_human_council" ? "escalated" : "arbitration",
            maxReachedIdx: Math.max(prev.maxReachedIdx, 3),
            arbStatus: dec?.status || "resolved",
          }));
        } else if (evType === "dispatch_plan") {
          if (payload.blast_radius !== undefined) setBlastRadius(payload.blast_radius);
          if (payload.schedule !== undefined) {
            setSchedule(payload.schedule);
            if (payload.schedule?.wip_scenario_id) {
              setWipScenarioId(payload.schedule.wip_scenario_id);
            }
          }
          setPipelineState((prev) => ({
            ...prev,
            currentNode: "dispatch_mcp",
            maxReachedIdx: Math.max(prev.maxReachedIdx, 4),
          }));
        } else if (evType === "done") {
          receivedDone = true;
          stopElapsedTimer();
          const rec = payload.record || payload;
          if (rec.latency_ms == null) {
            setLatencyMs(Math.round(performance.now() - tStart));
          }
          hydrateRecordIntoWorkbench(rec, true);
          if (rec?.incident_id) {
            syncIncidentIdInUrl(rec.incident_id);
          }
          setStageMessage("");
        } else if (evType === "error") {
          receivedError = true;
          setErrorMsg(payload.message || payload.error || "会诊流返回异常");
          setStageMessage("");
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          sseBuffer += decoder.decode();
          if (sseBuffer.trim() && streamAbortRef.current === controller) {
            parseSseChunks(`${sseBuffer}\n\n`, handleSseEvent);
          }
          break;
        }
        if (streamAbortRef.current !== controller) break;

        sseBuffer += decoder.decode(value, { stream: true });
        sseBuffer = parseSseChunks(sseBuffer, handleSseEvent);
      }

      if (streamAbortRef.current === controller && !receivedDone && !receivedError) {
        setStageMessage("");
        setErrorMsg("多 Agent 会诊事件流意外中断（连接提前关闭，未收到最终裁决），请重新发起会诊。");
      }
    } catch (err) {
      if (streamAbortRef.current !== controller) return;
      if (err.name !== "AbortError") {
        setErrorMsg(`会诊流请求失败：${err.message || err}`);
      }
    } finally {
      stopElapsedTimer();
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
        setStreaming(false);
        setStageMessage("");
        fetchTelemetryAndLists();
      }
    }
  };

  const handleSelectHistoricalIncident = async (
    targetIncId,
    { preserveFeedback = false, targetStage = "verdict" } = {}
  ) => {
    if (!targetIncId) return;
    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
      stopElapsedTimer();
      setStreaming(false);
    }
    if (historyAbortRef.current) {
      historyAbortRef.current.abort();
    }
    const controller = new AbortController();
    historyAbortRef.current = controller;
    const seq = ++historyLoadSeqRef.current;
    invalidateInFlightActions();
    clearWipPreview();

    setActiveTab("workbench");
    if (!preserveFeedback) {
      setJustFinalizedIncidentId(null);
      setWorkbenchStage(targetStage || "verdict");
    }
    autoHydratedRef.current = true;
    setErrorMsg("");
    if (!preserveFeedback) {
      setConstraintViolation(null);
      setConstraintSuccessMsg("");
      setApproveError("");
    }

    try {
      const resp = await fetch(apiUrl(`/api/supervisor/incidents/${encodeURIComponent(targetIncId)}`), {
        signal: controller.signal,
      });
      if (historyLoadSeqRef.current !== seq) return;
      if (!resp.ok) {
        const txt = await resp.text().catch(() => "");
        throw new Error(extractReadableError(txt, resp.status));
      }
      const rec = await resp.json();
      if (historyLoadSeqRef.current !== seq) return;
      if (rec.scenario_id) setSelectedScenarioId(rec.scenario_id);
      if (!preserveFeedback) {
        setContextOverride((prev) => ({
          lotId: "",
          waferId: "",
          fdcWaferId: "",
          chamber: "",
          pattern: "",
          syncToken: (prev.syncToken || 0) + 1,
          syncSource: "supervisor",
        }));
      }
      hydrateRecordIntoWorkbench(rec, false);
      if (rec?.incident_id) {
        syncIncidentIdInUrl(rec.incident_id);
      }
    } catch (err) {
      if (err?.name === "AbortError" || historyLoadSeqRef.current !== seq) return;
      setErrorMsg(`加载历史会诊工单失败：${err.message || err}`);
    } finally {
      if (historyAbortRef.current === controller) {
        historyAbortRef.current = null;
      }
    }
  };

  const handleApplyConstraint = async (instructionText) => {
    const targetIncId = incidentId;
    if (!targetIncId || constraintBusy || approveBusy || wipPreviewBusy) return;
    if (previewSchedule) {
      setConstraintViolation({
        status: 422,
        code: "preview_failed",
        violated_rule: "dispatch_preview",
        reason: "当前处于只读负载试算预览态，请先点击「返回待签批方案」后再提交自然语言排程追改。",
      });
      return;
    }
    if (constraintAbortRef.current) {
      constraintAbortRef.current.abort();
      constraintAbortRef.current = null;
    }
    const ctrl = new AbortController();
    constraintAbortRef.current = ctrl;
    const reqSeq = ++constraintSeqRef.current;
    const actionEpoch = actionSeqRef.current;
    setConstraintBusy(true);
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");

    try {
      const resp = await fetch(
        apiUrl(`/api/supervisor/incidents/${encodeURIComponent(targetIncId)}/constraints`),
        {
          method: "POST",
          headers: buildApproverHeaders({
            "Content-Type": "application/json",
          }),
          body: JSON.stringify({
            instruction: instructionText,
            expected_version: version,
            wip_scenario_id: wipScenarioId,
          }),
          signal: ctrl.signal,
        }
      );

      const body = await resp.json().catch(() => ({}));
      if (
        constraintSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }

      if (resp.status === 422) {
        const isValidationArray = Array.isArray(body?.detail);
        const detail =
          body?.detail && typeof body.detail === "object" && !isValidationArray
            ? body.detail
            : body;
        const errCode =
          detail?.code || (isValidationArray ? "validation_error" : "constraint_violation");
        setConstraintViolation({
          status: 422,
          code: errCode,
          violated_rule:
            detail?.violated_rule ||
            (isValidationArray
              ? "request_schema"
              : (errCode === "constraint_violation" ? "qualification_hard_matrix" : "")),
          reason:
            detail?.reason ||
            extractReadableError(body, 422) ||
            "该排产指令违反物理工艺资质矩阵或 HITL 安全红线，已被确定性护栏拒绝！",
          suggestions: Array.isArray(detail?.suggestions) ? detail.suggestions : [],
        });
        return;
      }

      if (resp.status === 409) {
        setConstraintViolation({
          status: 409,
          code: "optimistic_lock_conflict",
          violated_rule: `expected_version=v${version}`,
          reason:
            extractReadableError(body, 409) ||
            "乐观锁版本冲突 (409)：当前工单已被其他终端修改，已自动为您同步最新版本。",
        });
        handleSelectHistoricalIncident(incidentId, { preserveFeedback: true });
        return;
      }

      if (!resp.ok) {
        const errDetail =
          body?.detail && typeof body.detail === "object"
            ? body.detail
            : body;
        setConstraintViolation({
          status: resp.status,
          code: errDetail?.code || "request_rejected",
          violated_rule: errDetail?.violated_rule || "rbac_or_input_guard",
          reason: extractReadableError(body, resp.status),
        });
        return;
      }

      if (body.version != null) setVersion(body.version);
      if (body.schedule) {
        setSchedule(body.schedule);
        if (body.schedule.wip_scenario_id) setWipScenarioId(body.schedule.wip_scenario_id);
      }
      clearWipPreview();
      setConstraintSuccessMsg(
        `排程已重算并升级至 v${body.version ?? version + 1}：${
          body.parsed_summary || "已合并约束并刷新 OR-Tools 甘特图"
        }`
      );
      fetchTelemetryAndLists();
    } catch (err) {
      if (
        err?.name === "AbortError" ||
        constraintSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }
      setConstraintViolation({
        status: 500,
        code: "network_error",
        violated_rule: "transport",
        reason: String(err.message || err),
      });
    } finally {
      if (constraintAbortRef.current === ctrl) {
        constraintAbortRef.current = null;
      }
      if (constraintSeqRef.current === reqSeq) {
        setConstraintBusy(false);
      }
    }
  };

  const handleExitWipPreview = useCallback(() => {
    if (wipPreviewAbortRef.current) {
      wipPreviewAbortRef.current.abort();
      wipPreviewAbortRef.current = null;
    }
    wipPreviewSeqRef.current += 1;
    setWipPreviewBusy(false);
    clearWipPreview();
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");
  }, [clearWipPreview]);

  const handlePreviewWipScenario = async (targetTier) => {
    const targetIncId = incidentId;
    const isFinalized = hitlStatus === "approved" || hitlStatus === "rejected";
    if (
      !targetTier ||
      streaming ||
      constraintBusy ||
      approveBusy ||
      wipPreviewBusy ||
      isFinalized ||
      arbitration?.status !== "resolved"
    ) {
      return;
    }
    if (!schedule?.quarantined_chamber) return;
    const persistedTier = schedule.wip_scenario_id || wipScenarioId || "default";
    if (targetTier === persistedTier) {
      handleExitWipPreview();
      return;
    }
    if (wipPreviewAbortRef.current) {
      wipPreviewAbortRef.current.abort();
      wipPreviewAbortRef.current = null;
    }
    const ctrl = new AbortController();
    wipPreviewAbortRef.current = ctrl;
    const reqSeq = ++wipPreviewSeqRef.current;
    const actionEpoch = actionSeqRef.current;
    setWipPreviewBusy(true);
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");

    try {
      const resp = await fetch(apiUrl("/api/supervisor/dispatch/preview"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          quarantined_chamber: schedule.quarantined_chamber,
          down_duration_min: Number(schedule.down_duration_min || 360),
          extra_constraints: schedule.applied_constraints || null,
          wip_scenario_id: targetTier,
        }),
        signal: ctrl.signal,
      });
      const body = await resp.json().catch(() => ({}));
      if (
        wipPreviewSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }
      if (resp.ok && body.schedule) {
        const nextPreviewTier = body.schedule.wip_scenario_id || targetTier;
        if (nextPreviewTier === persistedTier) {
          clearWipPreview();
        } else {
          setPreviewSchedule(body.schedule);
          setPreviewWipScenarioId(nextPreviewTier);
        }
        setConstraintSuccessMsg(
          `已进入「${body.schedule.wip_scenario_label || targetTier}」只读试算预览（未修改待签批方案 v${version}，签发前请先返回原方案）`
        );
      } else {
        const detail =
          body?.detail && typeof body.detail === "object"
            ? body.detail
            : body;
        setConstraintViolation({
          status: resp.status,
          code: detail?.code || "preview_failed",
          violated_rule: detail?.violated_rule || "dispatch_preview",
          reason: extractReadableError(body, resp.status),
        });
      }
    } catch (err) {
      if (
        err?.name === "AbortError" ||
        wipPreviewSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }
      setConstraintViolation({
        status: 500,
        code: "network_error",
        violated_rule: "transport",
        reason: String(err.message || err),
      });
    } finally {
      if (wipPreviewAbortRef.current === ctrl) {
        wipPreviewAbortRef.current = null;
      }
      if (wipPreviewSeqRef.current === reqSeq) {
        setWipPreviewBusy(false);
      }
    }
  };

  const handleApproveDecision = async ({ decision, reviewer_note, reject_category }) => {
    const targetIncId = incidentId;
    if (!targetIncId || approveBusy || constraintBusy || wipPreviewBusy) return;
    if (decision === "approved" && previewSchedule) {
      setApproveError("当前正在查看只读负载试算预览，为杜绝“所见非所签”，请先点击「返回待签批方案」核对后再批准签发。");
      return;
    }
    if (approveAbortRef.current) {
      approveAbortRef.current.abort();
      approveAbortRef.current = null;
    }
    const ctrl = new AbortController();
    approveAbortRef.current = ctrl;
    const reqSeq = ++approveSeqRef.current;
    const actionEpoch = actionSeqRef.current;
    setApproveBusy(true);
    setApproveError("");

    try {
      const resp = await fetch(
        apiUrl(`/api/supervisor/incidents/${encodeURIComponent(targetIncId)}/approve`),
        {
          method: "POST",
          headers: buildApproverHeaders({
            "Content-Type": "application/json",
          }),
          body: JSON.stringify({
            decision,
            expected_version: version,
            reviewer_note: reviewer_note || "",
            reject_category: decision === "rejected" ? reject_category || "wrong_arbitration" : null,
          }),
          signal: ctrl.signal,
        }
      );

      const body = await resp.json().catch(() => ({}));
      if (
        approveSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }
      if (!resp.ok) {
        if (resp.status === 409) {
          setApproveError("乐观锁版本不匹配 (409)，正在重新同步工单最新版本...");
          handleSelectHistoricalIncident(incidentId, { preserveFeedback: true });
        } else {
          setApproveError(extractReadableError(body, resp.status));
        }
        return;
      }

      const nextVer = body.version ?? version + 1;
      const nextStatus = body.hitl_status || decision;
      const wasPending =
        (arbitration?.status === "resolved" || arbitration?.status === "awaiting_hitl") &&
        hitlStatus !== "approved" &&
        hitlStatus !== "rejected";
      const committedOrderId =
        body.committed_order?.order_id ||
        body.committed_order?.disposition_id ||
        body.committed_order?.audit_id ||
        null;
      const rescuedIncrement =
        nextStatus === "approved" ? Number(schedule?.kpis?.q_time_rescued_wafers ?? 0) : 0;
      const holdLotsIncrement =
        nextStatus === "approved"
          ? Number(blastRadius?.affected_lot_count ?? (blastRadius?.hold_lots || []).length ?? 0)
          : 0;
      const holdWafersIncrement =
        nextStatus === "approved"
          ? Number(blastRadius?.affected_wafer_count ?? holdLotsIncrement * 25)
          : 0;

      const isSimDecision = Boolean(
        body.sandbox_isolated ||
          String(activeIncidentScenarioId || "").toUpperCase().startsWith("SIM-")
      );
      setVersion(nextVer);
      setHitlStatus(nextStatus);
      clearWipPreview();
      setApprovalReceipt({
        committed_order: body.committed_order || null,
        case_memory_id: body.case_memory_id || null,
        pitfall_id: body.pitfall_id || null,
        sandbox_isolated: isSimDecision,
      });
      setJustFinalizedIncidentId(targetIncId);
      setPipelineState((prev) => ({
        ...prev,
        currentNode: "hitl_gate",
        maxReachedIdx: 5,
        isDone: true,
        hitlStatus: nextStatus,
      }));

      const patchIncidentRow = (row) => {
        const rid = row?.incident_id || row?.id;
        if (rid !== targetIncId) return row;
        return {
          ...row,
          status: nextStatus,
          hitl_status: nextStatus,
          version: nextVer,
          committed_order_id: committedOrderId ?? row.committed_order_id,
        };
      };
      setIncidents((prev) => (Array.isArray(prev) ? prev.map(patchIncidentRow) : prev));
      setFilteredIncidents((prev) => {
        if (!Array.isArray(prev)) return prev;
        if (historyFilterStateRef.current.filter === "awaiting_hitl") {
          return prev.filter((row) => (row?.incident_id || row?.id) !== targetIncId);
        }
        return prev.map(patchIncidentRow);
      });
      if (historyFilterStateRef.current.filter === "awaiting_hitl") {
        setFilteredIncidentsTotal((prev) =>
          typeof prev === "number" ? Math.max(0, prev - 1) : prev
        );
      }
      setLedgerSummary((prev) => {
        if (!prev || typeof prev !== "object" || isSimDecision) return prev;
        const prevPending = Number(prev.awaiting_hitl_count ?? 0);
        return {
          ...prev,
          awaiting_hitl_count: wasPending ? Math.max(0, prevPending - 1) : prevPending,
          approved_count:
            nextStatus === "approved"
              ? Number(prev.approved_count ?? 0) + 1
              : Number(prev.approved_count ?? 0),
          rejected_count:
            nextStatus === "rejected"
              ? Number(prev.rejected_count ?? 0) + 1
              : Number(prev.rejected_count ?? 0),
          approved_hold_lots:
            Number(prev.approved_hold_lots ?? 0) + holdLotsIncrement,
          approved_hold_wafers:
            Number(prev.approved_hold_wafers ?? 0) + holdWafersIncrement,
          approved_rescued_wafers:
            Number(prev.approved_rescued_wafers ?? 0) + rescuedIncrement,
          verified_cases_count:
            body.case_memory_id
              ? Number(prev.verified_cases_count ?? 0) + 1
              : Number(prev.verified_cases_count ?? 0),
          pitfall_cases_count:
            body.pitfall_id
              ? Number(prev.pitfall_cases_count ?? 0) + 1
              : Number(prev.pitfall_cases_count ?? 0),
        };
      });

      fetchTelemetryAndLists();
    } catch (err) {
      if (
        err?.name === "AbortError" ||
        approveSeqRef.current !== reqSeq ||
        actionSeqRef.current !== actionEpoch ||
        activeIncidentIdRef.current !== targetIncId
      ) {
        return;
      }
      setApproveError(String(err.message || err));
    } finally {
      if (approveAbortRef.current === ctrl) {
        approveAbortRef.current = null;
      }
      if (approveSeqRef.current === reqSeq) {
        setApproveBusy(false);
      }
    }
  };

  const handleSelectScenario = useCallback((sid) => {
    setSelectedScenarioId(sid);
    setContextOverride((prev) => ({
      lotId: "",
      waferId: "",
      fdcWaferId: "",
      chamber: "",
      pattern: "",
      syncToken: (prev.syncToken || 0) + 1,
      syncSource: "supervisor",
    }));
  }, []);

  const handleSwitchTab = useCallback((nextTab) => {
    const safeTab = VALID_MODULES.has(nextTab) ? nextTab : "workbench";
    setActiveTab(safeTab);
    setVisitedTabs((prev) => {
      if (prev.has(safeTab)) return prev;
      const next = new Set(prev);
      next.add(safeTab);
      return next;
    });
    if (typeof window !== "undefined" && window.history?.replaceState) {
      const url = new URL(window.location.href);
      if (safeTab === "workbench") {
        url.searchParams.delete("module");
        url.searchParams.delete("tab");
      } else {
        url.searchParams.set("module", safeTab);
        url.searchParams.delete("tab");
      }
      window.history.replaceState({}, "", url.toString());
    }
  }, []);

  const selectedScenarioObj = useMemo(
    () => (scenarios || []).find((s) => s.scenario_id === selectedScenarioId) || null,
    [scenarios, selectedScenarioId]
  );

  const activeContext = useMemo(() => {
    const scen = selectedScenarioObj || {};
    const fdcMap = scen.fdc_wafer_map || {};
    const targetChamber =
      arbitration?.primary_root?.tool_id && arbitration?.primary_root?.chamber_id
        ? `${arbitration.primary_root.tool_id}:${arbitration.primary_root.chamber_id}`
        : scen.should_quarantine_etch_chamber || Object.keys(fdcMap)[0] || "";
    const defaultFdcWafer =
      (targetChamber && fdcMap[targetChamber]) || Object.values(fdcMap)[0] || "l2918";

    const resolvedLotId = contextOverride.lotId || scen.lot_id || "";
    const lotMatchesScenario =
      !contextOverride.lotId ||
      !scen.lot_id ||
      String(contextOverride.lotId).toUpperCase() === String(scen.lot_id).toUpperCase();
    const knownFdcWafers = Object.values(fdcMap)
      .map((v) => String(v || "").trim().toLowerCase())
      .filter(Boolean);
    const fdcWaferMatchesScenario =
      !contextOverride.fdcWaferId ||
      contextOverride.syncSource !== "fdc" ||
      knownFdcWafers.length === 0 ||
      knownFdcWafers.includes(String(contextOverride.fdcWaferId).trim().toLowerCase());
    const matchesIncident = Boolean(lotMatchesScenario && fdcWaferMatchesScenario);
    const resolvedWaferId =
      contextOverride.waferId || (lotMatchesScenario ? scen.wafer_id || "" : "");

    return {
      incidentId: matchesIncident ? incidentId || "" : "",
      scenarioId: matchesIncident ? selectedScenarioId || "" : "",
      hitlStatus: matchesIncident ? hitlStatus || "" : "",
      matchesIncident,
      lotId: resolvedLotId,
      waferId: resolvedWaferId,
      fdcWaferId: contextOverride.fdcWaferId || (lotMatchesScenario ? defaultFdcWafer : ""),
      chamber: contextOverride.chamber || (matchesIncident ? targetChamber : ""),
      pattern: contextOverride.pattern || "",
      syncToken: contextOverride.syncToken || 0,
      syncSource: contextOverride.syncSource || "supervisor",
    };
  }, [selectedScenarioObj, arbitration, incidentId, selectedScenarioId, hitlStatus, contextOverride]);

  const handleJumpToYms = useCallback(
    ({ lotId, waferId, chamber } = {}) => {
      setContextOverride((prev) => ({
        ...prev,
        lotId: lotId || prev.lotId,
        waferId: waferId || (lotId && lotId !== prev.lotId ? "" : prev.waferId),
        chamber: chamber || prev.chamber,
        syncToken: (prev.syncToken || 0) + 1,
        syncSource: "jump_yms",
      }));
      handleSwitchTab("yms");
    },
    [handleSwitchTab]
  );

  const handleJumpToFdc = useCallback(
    ({ fdcWaferId, waferId, chamber, lotId } = {}) => {
      const resolvedFdcWafer = fdcWaferId || waferId || "";
      setContextOverride((prev) => ({
        ...prev,
        lotId: lotId || prev.lotId,
        fdcWaferId: resolvedFdcWafer || prev.fdcWaferId,
        chamber: chamber || prev.chamber,
        syncToken: (prev.syncToken || 0) + 1,
        syncSource: "jump_fdc",
      }));
      handleSwitchTab("fdc");
    },
    [handleSwitchTab]
  );

  const handleCrossSwitchSpecialistTab = useCallback(
    (targetTab) => {
      const resolved = resolveCrossSpecialistTarget({
        targetTab,
        activeContext,
        scenarios,
        selectedScenarioObj,
      });
      if (targetTab === "fdc") {
        handleJumpToFdc({
          fdcWaferId: resolved.fdcWaferId,
          chamber: resolved.chamber,
          lotId: resolved.lotId,
        });
        return;
      }
      if (targetTab === "yms") {
        handleJumpToYms({
          lotId: resolved.lotId,
          waferId: resolved.waferId,
          chamber: resolved.chamber,
        });
        return;
      }
      handleSwitchTab(targetTab);
    },
    [activeContext, scenarios, selectedScenarioObj, handleJumpToFdc, handleJumpToYms, handleSwitchTab]
  );

  const handleOpenKnowledge = useCallback(
    (sub = "supervisor") => {
      setKnowledgeSubTab(sub);
      setKnowledgeSubTabTick((t) => t + 1);
      handleSwitchTab("knowledge");
    },
    [handleSwitchTab]
  );

  const handleEscalateToSupervisor = useCallback(
    ({ lotId, waferId, fdcWaferId, chamber, from } = {}) => {
      const list = Array.isArray(scenarios) ? scenarios : [];
      let matched = null;
      if (lotId) {
        matched = list.find((s) => String(s.lot_id || "").toUpperCase() === String(lotId).toUpperCase());
      }
      if (!matched && waferId) {
        matched = list.find((s) => String(s.wafer_id || "").toLowerCase() === String(waferId).toLowerCase());
      }
      if (!matched && fdcWaferId) {
        const wLow = String(fdcWaferId).toLowerCase();
        matched = list.find((s) =>
          Object.values(s.fdc_wafer_map || {}).some((v) => String(v || "").toLowerCase() === wLow)
        );
      }
      const fallback =
        matched ||
        list.find((s) => s.featured && s.category?.startsWith("conflict_")) ||
        list[0];
      if (fallback?.scenario_id) {
        setSelectedScenarioId(fallback.scenario_id);
        setInboundHandoff({
          source: from === "fdc" ? "FDC 波形台" : "YMS 良率台",
          lotId: lotId || fallback.lot_id || "",
          waferId: waferId || fdcWaferId || "",
          chamber: chamber || "",
          scenarioId: fallback.scenario_id,
          exactMatch: Boolean(matched),
        });
      }
      handleSwitchTab("workbench");
    },
    [scenarios, handleSwitchTab]
  );

  const memoryTelemetry = health?.memory || observability?.memory || null;
  const currentRssMb =
    memoryTelemetry?.effective_mb ??
    health?.cgroup_current_mb ??
    observability?.cgroup_current_mb ??
    health?.rss_mb ??
    observability?.rss_mb ??
    memoryTelemetry?.rss_mb ??
    null;

  const isAwaitingHitl = Boolean(
    incidentId &&
      (arbitration?.status === "resolved" || arbitration?.status === "awaiting_hitl") &&
      hitlStatus !== "approved" &&
      hitlStatus !== "rejected"
  );

  const nextPendingIncident = useMemo(() => {
    const list = Array.isArray(incidents) ? incidents : [];
    return (
      list.find((inc) => {
        const id = inc?.incident_id || inc?.id || "";
        return (
          Boolean(id) &&
          id !== incidentId &&
          !isSimulatedIncident(inc) &&
          isIncidentPendingHitl(inc)
        );
      }) || null
    );
  }, [incidents, incidentId]);

  const nextPendingIncidentId =
    nextPendingIncident?.incident_id || nextPendingIncident?.id || "";

  const pendingRemainingCount = useMemo(() => {
    if (ledgerSummary && ledgerSummary.awaiting_hitl_count != null) {
      return Math.max(0, Number(ledgerSummary.awaiting_hitl_count));
    }
    return (Array.isArray(incidents) ? incidents : []).filter(
      (inc) => !isSimulatedIncident(inc) && isIncidentPendingHitl(inc)
    ).length;
  }, [ledgerSummary, incidents]);

  const hasNextPending = Boolean(nextPendingIncidentId || pendingRemainingCount > 0);

  const handleOpenNextPendingIncident = useCallback(async () => {
    if (streaming || approveBusy || nextPendingBusyRef.current) return;
    nextPendingBusyRef.current = true;
    try {
      if (nextPendingIncidentId) {
        await handleSelectHistoricalIncident(nextPendingIncidentId, { targetStage: "verdict" });
        return;
      }
      if (pendingRemainingCount > 0) {
        const isCurrentSimulated =
          Boolean(approvalReceipt?.sandbox_isolated) ||
          String(activeIncidentScenarioId || "").trim().toUpperCase().startsWith("SIM-");
        if (isAwaitingHitl && !isCurrentSimulated && pendingRemainingCount === 1) {
          setWorkbenchStage("verdict");
          return;
        }
        try {
          const resp = await fetch(
            apiUrl(
              "/api/supervisor/incidents?summary=true&status=awaiting_hitl&is_simulated=false&limit=5"
            )
          );
          if (resp.ok) {
            const data = await resp.json();
            const list = Array.isArray(data?.incidents) ? data.incidents : [];
            const cand =
              list.find((c) => {
                const cid = c?.incident_id || c?.id || "";
                return Boolean(cid) && cid !== incidentId;
              }) || list[0];
            const candId = cand?.incident_id || cand?.id || "";
            if (candId) {
              await handleSelectHistoricalIncident(candId, { targetStage: "verdict" });
              return;
            }
          }
        } catch {
          // Fall through to ledger fallback
        }
      }
      setWorkbenchStage("ledger");
    } finally {
      nextPendingBusyRef.current = false;
    }
  }, [
    streaming,
    approveBusy,
    nextPendingIncidentId,
    pendingRemainingCount,
    isAwaitingHitl,
    incidentId,
  ]);

  const handleRequestNewTriage = useCallback(() => {
    setActiveTab("workbench");
    setSidebarCollapsed(false);
    setNewTriageRequestTick((t) => t + 1);
  }, []);

  const handleStageSelect = useCallback(
    (nextStage, focusTarget = null) => {
      handleSwitchTab("workbench");
      if (nextStage === "welcome") {
        setWorkbenchStage("welcome");
        return;
      }
      if (nextStage === "ledger") {
        setWorkbenchStage("ledger");
        return;
      }
      if (nextStage === "action") {
        if (arbitration || schedule || blastRadius || incidentId) {
          setWorkbenchStage("action");
          if (focusTarget === "hitl") {
            setTimeout(() => setHitlSpotlightTick((t) => t + 1), 80);
          }
        } else {
          setWorkbenchStage("welcome");
        }
        return;
      }
      setWorkbenchStage(arbitration || incidentId || streaming ? "verdict" : "welcome");
    },
    [handleSwitchTab, arbitration, schedule, blastRadius, incidentId, streaming]
  );

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100 overflow-x-hidden transition-colors">
      <PipelineStatusBar
        activeTab={activeTab}
        onTabChange={handleSwitchTab}
        activeStage={workbenchStage}
        onStageSelect={handleStageSelect}
        isDark={isDark}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
        pipelineState={pipelineState}
        activeContext={activeContext}
        selectedScenario={selectedScenarioObj}
        arbitration={arbitration}
        blastRadius={blastRadius}
        schedule={schedule}
        rssMb={currentRssMb}
        memoryTelemetry={memoryTelemetry}
        rssBudgetMb={observability?.rss_budget_mb ?? memoryTelemetry?.rss_budget_mb ?? 128}
        latencyMs={latencyMs}
        tokenUsage={tokenUsage}
        version={version}
        incidentId={incidentId}
        approvalReceipt={approvalReceipt}
        ledgerSummary={ledgerSummary}
        stageMessage={stageMessage}
        streaming={streaming}
        authMode={health?.auth_mode || null}
        authPopoverOpenTick={authPopoverOpenTick}
        onReturnToStage={(stg) => handleStageSelect(stg)}
        onCrossSwitchSpecialistTab={handleCrossSwitchSpecialistTab}
        onEscalateFromContext={(srcTab) => {
          if (activeContext.incidentId) {
            handleStageSelect("verdict");
          } else {
            handleEscalateToSupervisor({
              lotId: activeContext.lotId,
              waferId: activeContext.waferId,
              fdcWaferId: activeContext.fdcWaferId,
              chamber: activeContext.chamber,
              from: srcTab,
            });
          }
        }}
      />

      {/* Module 1: Supervisor Plan A Focus Stage Workbench (Always Mounted Keep-Alive) */}
      <main
        className={
          activeTab === "workbench"
            ? "flex-1 lg:min-h-0 lg:overflow-hidden p-2.5 sm:p-3 max-w-[1920px] w-full mx-auto flex flex-col gap-2"
            : "hidden"
        }
      >
        {inboundHandoff && (
          <div className="px-3 py-1.5 rounded-lg border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50/90 dark:bg-indigo-950/40 text-xs flex flex-wrap items-center justify-between gap-2 shrink-0">
            <div className="flex flex-wrap items-center gap-2 text-indigo-900 dark:text-indigo-100">
              <span className="px-1.5 py-0.5 rounded bg-indigo-600 text-white text-[10px] font-bold">
                来自 {inboundHandoff.source}
              </span>
              <span>
                {inboundHandoff.lotId ? `批次 ${inboundHandoff.lotId} ` : ""}
                {inboundHandoff.waferId ? `晶圆 ${inboundHandoff.waferId} ` : ""}
                {inboundHandoff.exactMatch
                  ? `已自动匹配总控场景 ${inboundHandoff.scenarioId}，可一键启动跨源仲裁与 6 腔室重排`
                  : `已就绪推荐联合会诊场景 ${inboundHandoff.scenarioId}`}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={streaming}
                onClick={() => {
                  const sid = inboundHandoff.scenarioId;
                  setInboundHandoff(null);
                  handleStartConsultation(sid);
                }}
                className="px-2.5 py-1 rounded-md bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-[11px] font-bold transition"
              >
                立即启动联合仲裁 ({inboundHandoff.scenarioId})
              </button>
              <button
                type="button"
                onClick={() => setInboundHandoff(null)}
                className="px-2 py-1 rounded-md text-[11px] text-slate-500 hover:bg-slate-200/70 dark:hover:bg-slate-800"
              >
                关闭
              </button>
            </div>
          </div>
        )}

        <div
          className={`flex-1 lg:min-h-0 grid grid-cols-1 lg:grid-rows-[minmax(0,1fr)] gap-3 ${
            sidebarCollapsed
              ? "lg:grid-cols-[48px_minmax(0,1fr)]"
              : "lg:grid-cols-[276px_minmax(0,1fr)]"
          }`}
        >
          {/* Collapsible Slim Left Rail (276px expanded / 48px collapsed, explicit grid track prevents squishing) */}
          <div
            className={`min-w-0 lg:min-h-0 lg:h-full lg:overflow-hidden ${
              sidebarCollapsed ? "lg:w-12" : "lg:w-[276px]"
            }`}
          >
            <IncidentSidebar
              collapsed={sidebarCollapsed}
              onToggleCollapse={() => setSidebarCollapsed((c) => !c)}
              transportMode={transportMode}
              onTransportModeChange={handleTransportModeChange}
              scenarios={scenarios}
              scenariosLoading={scenariosLoading}
              selectedScenarioId={selectedScenarioId}
              onSelectScenario={handleSelectScenario}
              onStartConsultation={() => handleStartConsultation()}
              onCancelStream={handleCancelStream}
              streaming={streaming}
              isAwaitingHitl={isAwaitingHitl}
              forceDeep={forceDeep}
              onToggleForceDeep={setForceDeep}
              mesh={mesh}
              health={health}
              incidents={incidents}
              filteredIncidents={filteredIncidents}
              filteredIncidentsTotal={filteredIncidentsTotal}
              historyFilter={historyFilter}
              historyQuery={historyQuery}
              historyFilterLoading={historyFilterLoading}
              historyFilterError={historyFilterError}
              onHistoryFilterChange={handleHistoryFilterChange}
              onHistoryQueryChange={handleHistoryQueryChange}
              onRetryHistoryFilter={() =>
                fetchFilteredHistoryIncidents(
                  historyFilterStateRef.current.filter,
                  historyFilterStateRef.current.query
                )
              }
              activeIncidentId={incidentId}
              activeStage={workbenchStage}
              ledgerSummary={ledgerSummary}
              newTriageRequestTick={newTriageRequestTick}
              onSelectIncident={handleSelectHistoricalIncident}
              onOpenLedger={() => handleStageSelect("ledger")}
              onRefreshMesh={() => fetchTelemetryAndLists(transportModeRef.current, true)}
              onOpenYms={() => handleSwitchTab("yms")}
              onOpenFdc={() => handleSwitchTab("fdc")}
              onOpenSimInjector={() => {
                if (!streaming) setSimModalOpen(true);
              }}
            />
          </div>

          {/* Wide Focus Stage: Stage 1 (Welcome) / Stage 2 (Verdict & Proof) / Stage 3 (Action & HITL) / Stage 4 (Closure Ledger) */}
          <div className="min-w-0 lg:min-h-0 lg:h-full lg:overflow-hidden">
            {workbenchStage === "ledger" ? (
              <ClosureLedgerPanel
                incidentId={incidentId}
                version={version}
                arbitration={arbitration}
                blastRadius={blastRadius}
                schedule={schedule}
                hitlStatus={hitlStatus}
                approvalReceipt={approvalReceipt}
                justFinalizedIncidentId={justFinalizedIncidentId}
                incidents={incidents}
                filteredIncidents={filteredIncidents}
                filteredIncidentsTotal={filteredIncidentsTotal}
                ledgerSummary={ledgerSummary}
                historyFilter={historyFilter}
                historyQuery={historyQuery}
                historyFilterLoading={historyFilterLoading}
                historyFilterError={historyFilterError}
                onHistoryFilterChange={handleHistoryFilterChange}
                onHistoryQueryChange={handleHistoryQueryChange}
                onRetryHistoryFilter={() =>
                  fetchFilteredHistoryIncidents(
                    historyFilterStateRef.current.filter,
                    historyFilterStateRef.current.query
                  )
                }
                onInspectIncident={(incId, stageTarget) =>
                  handleSelectHistoricalIncident(incId, { targetStage: stageTarget || "verdict" })
                }
                onBackToVerdict={() => setWorkbenchStage(arbitration || incidentId ? "verdict" : "welcome")}
                onBackToAction={() =>
                  setWorkbenchStage(arbitration || schedule || blastRadius ? "action" : "verdict")
                }
                onOpenKnowledge={() => handleOpenKnowledge("supervisor")}
                pendingCount={pendingRemainingCount}
                hasNextPending={hasNextPending}
                onOpenNextPending={handleOpenNextPendingIncident}
                onRequestNewTriage={handleRequestNewTriage}
                streaming={streaming}
              />
            ) : workbenchStage === "action" && (arbitration || schedule || blastRadius) ? (
              <DispatchGanttPanel
                incidentId={incidentId}
                version={version}
                arbitration={arbitration}
                blastRadius={blastRadius}
                schedule={schedule}
                wipScenarioId={wipScenarioId}
                previewSchedule={previewSchedule}
                previewWipScenarioId={previewWipScenarioId}
                wipPreviewBusy={wipPreviewBusy}
                streaming={streaming}
                onPreviewWipScenario={handlePreviewWipScenario}
                onExitWipPreview={handleExitWipPreview}
                hitlStatus={hitlStatus}
                hitlSpotlightTick={hitlSpotlightTick}
                approvalReceipt={approvalReceipt}
                onApplyConstraint={handleApplyConstraint}
                constraintBusy={constraintBusy}
                constraintViolation={constraintViolation}
                constraintSuccessMsg={constraintSuccessMsg}
                onClearConstraintFeedback={() => {
                  setConstraintViolation(null);
                  setConstraintSuccessMsg("");
                }}
                onApproveDecision={handleApproveDecision}
                approveBusy={approveBusy}
                approveError={approveError}
                approverKeyRequired={Boolean(health?.auth_mode?.approver_key_required)}
                onBackToVerdict={() => setWorkbenchStage("verdict")}
                onOpenLedger={() => setWorkbenchStage("ledger")}
                onOpenKnowledge={() => handleOpenKnowledge("supervisor")}
                pendingCount={pendingRemainingCount}
                hasNextPending={hasNextPending}
                onOpenNextPending={handleOpenNextPendingIncident}
              />
            ) : (
              <ArbitrationSwimlane
                forceWelcome={workbenchStage === "welcome"}
                incidentId={incidentId}
                swimlaneEvents={swimlaneEvents}
                arbitration={arbitration}
                blastRadius={blastRadius}
                schedule={schedule}
                hitlStatus={hitlStatus}
                approvalReceipt={approvalReceipt}
                simGrade={simGrade}
                simGradeError={simGradeError}
                simGradeLoading={simGradeLoading}
                onRetrySimGrade={
                  incidentId && String(activeIncidentScenarioId || "").toUpperCase().startsWith("SIM-")
                    ? () => fetchSimGradeForIncident(activeIncidentScenarioId, incidentId)
                    : null
                }
                streaming={streaming}
                stageMessage={stageMessage}
                errorMsg={errorMsg}
                isDark={isDark}
                scenarios={scenarios}
                onQuickDemoLaunch={(sid) => handleStartConsultation(sid)}
                onJumpToYms={handleJumpToYms}
                onJumpToFdc={handleJumpToFdc}
                onGoToActionStage={() => setWorkbenchStage("action")}
                onOpenLedger={() => setWorkbenchStage("ledger")}
                onOpenKnowledge={() => handleOpenKnowledge("supervisor")}
                pendingCount={pendingRemainingCount}
                hasNextPending={hasNextPending}
                onOpenNextPending={handleOpenNextPendingIncident}
              />
            )}
          </div>
        </div>
      </main>

      {/* Module 2: YMS Wafer Yield Specialist Workbench (Lazy + Keep-Alive) */}
      {visitedTabs.has("yms") && (
        <div className={activeTab === "yms" ? "flex-1 lg:min-h-0 overflow-y-auto flex flex-col" : "hidden"}>
          <Suspense fallback={<ModuleLoadingFallback label="YMS 良率专家台" />}>
            <YmsWorkbenchView
              isDark={isDark}
              active={activeTab === "yms"}
              activeContext={activeContext}
              replayAnalysisId={ymsReplayAnalysisId}
              onClearReplayId={() => setYmsReplayAnalysisId(null)}
              onContextChange={(patch) =>
                setContextOverride((prev) => ({ ...prev, ...patch, syncSource: "yms" }))
              }
              onEscalateToSupervisor={handleEscalateToSupervisor}
              onJumpToFdc={handleJumpToFdc}
              onOpenKnowledge={handleOpenKnowledge}
            />
          </Suspense>
        </div>
      )}

      {/* Module 3: FDC 72-D Waveform & Causal Topology Workbench (Lazy + Keep-Alive) */}
      {visitedTabs.has("fdc") && (
        <div className={activeTab === "fdc" ? "flex-1 lg:min-h-0 overflow-y-auto flex flex-col" : "hidden"}>
          <Suspense fallback={<ModuleLoadingFallback label="FDC 波形专家台" />}>
            <FdcWorkbenchView
              isDark={isDark}
              active={activeTab === "fdc"}
              activeContext={activeContext}
              onContextChange={(patch) =>
                setContextOverride((prev) => ({ ...prev, ...patch, syncSource: "fdc" }))
              }
              onEscalateToSupervisor={handleEscalateToSupervisor}
              onOpenKnowledge={handleOpenKnowledge}
            />
          </Suspense>
        </div>
      )}

      {/* Module 4: Unified Knowledge & Case Flywheel Center (Lazy + Keep-Alive) */}
      {visitedTabs.has("knowledge") && (
        <div className={activeTab === "knowledge" ? "flex-1 lg:min-h-0 overflow-y-auto flex flex-col" : "hidden"}>
          <Suspense fallback={<ModuleLoadingFallback label="知识与案例中心" />}>
            <UnifiedKnowledgeCenter
              active={activeTab === "knowledge"}
              initialSubTab={knowledgeSubTab}
              initialSubTabTick={knowledgeSubTabTick}
              authMode={health?.auth_mode || null}
              onOpenAuthKeyPopover={() => setAuthPopoverOpenTick((t) => t + 1)}
              onNavigateTab={handleSwitchTab}
              onOpenYmsAnalysis={(aid) => {
                setYmsReplayAnalysisId(aid);
                handleSwitchTab("yms");
              }}
            />
          </Suspense>
        </div>
      )}

      {/* Module 5: Protocol & L1~L4 Evaluation Dashboard (Lazy + Keep-Alive) */}
      {visitedTabs.has("protocol") && (
        <div className={activeTab === "protocol" ? "flex-1 lg:min-h-0 overflow-y-auto" : "hidden"}>
          <Suspense fallback={<ModuleLoadingFallback label="协议与评测看板" />}>
            <ProtocolAndEvalView
              supervisorCard={supervisorCard}
              mesh={mesh}
              observability={observability}
              health={health}
              onRefreshAll={() => fetchTelemetryAndLists(transportModeRef.current, true)}
              refreshing={refreshingTelemetry}
              onNavigateTab={handleSwitchTab}
              onOpenKnowledge={() => handleOpenKnowledge("supervisor")}
            />
          </Suspense>
        </div>
      )}

      {/* Controllable Coupled Digital Twin Fault Injector Modal (Lazy Mounted) */}
      {simModalOpen && (
        <Suspense fallback={null}>
          <SimInjectorModal
            open={simModalOpen}
            onClose={() => setSimModalOpen(false)}
            approverKeyRequired={Boolean(health?.auth_mode?.approver_key_required)}
            activeSimCount={(scenarios || []).filter((s) => s.is_simulated).length}
            onInjected={(res) => {
              refreshScenariosCatalog();
              if (res?.sim_id) setSelectedScenarioId(res.sim_id);
            }}
            onResetDone={async () => {
              if (streamAbortRef.current) {
                streamAbortRef.current.abort();
                streamAbortRef.current = null;
                stopElapsedTimer();
                setStreaming(false);
                setStageMessage("");
              }
              if (historyAbortRef.current) {
                historyAbortRef.current.abort();
                historyAbortRef.current = null;
              }
              historyLoadSeqRef.current += 1;
              invalidateInFlightActions();
              if (simGradeAbortRef.current) {
                simGradeAbortRef.current.abort();
                simGradeAbortRef.current = null;
              }
              simGradeSeqRef.current += 1;
              setSimGrade(null);
              setSimGradeError("");
              setSimGradeLoading(false);
              setInboundHandoff((prev) =>
                prev &&
                (String(prev.scenarioId || "").toUpperCase().startsWith("SIM-") ||
                  String(prev.lotId || "").toUpperCase().startsWith("LOT-SIM-"))
                  ? null
                  : prev
              );

              const viewingDeletedSim =
                String(activeIncidentScenarioId || "").toUpperCase().startsWith("SIM-") &&
                !approvalReceipt?.case_memory_id &&
                !approvalReceipt?.pitfall_id;
              if (viewingDeletedSim) {
                resetWorkbenchForNewRun();
                setStageMessage("");
                setWorkbenchStage("welcome");
                syncIncidentIdInUrl("");
              }

              const freshList = await refreshScenariosCatalog();
              if (String(selectedScenarioId || "").toUpperCase().startsWith("SIM-") && Array.isArray(freshList) && freshList.length > 0) {
                const fallback =
                  freshList.find((s) => !s.is_simulated && s.featured && s.category?.startsWith("conflict_")) ||
                  freshList.find((s) => !s.is_simulated && s.featured) ||
                  freshList.find((s) => !s.is_simulated) ||
                  freshList[0];
                if (fallback?.scenario_id) {
                  setSelectedScenarioId(fallback.scenario_id);
                }
              }
              setContextOverride((prev) => ({
                lotId: "",
                waferId: "",
                fdcWaferId: "",
                chamber: "",
                pattern: "",
                syncToken: (prev.syncToken || 0) + 1,
                syncSource: "sim_reset",
              }));
              fetchTelemetryAndLists(transportModeRef.current, false);
            }}
            onLaunchLiveConsultation={(sid) => {
              setSelectedScenarioId(sid);
              handleStartConsultation(sid);
            }}
            onJumpToYms={({ lotId, waferId }) => handleJumpToYms({ lotId, waferId })}
            onJumpToFdc={({ waferId, chamber, lotId }) =>
              handleJumpToFdc({ fdcWaferId: waferId, chamber, lotId })
            }
          />
        </Suspense>
      )}
    </div>
  );
}
