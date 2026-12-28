import React, { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiUrl, readSharedTheme, writeSharedTheme } from "./utils/apiBase.js";
import PipelineStatusBar from "./components/PipelineStatusBar.jsx";
import IncidentSidebar from "./components/IncidentSidebar.jsx";
import ArbitrationSwimlane from "./components/ArbitrationSwimlane.jsx";
import DispatchGanttPanel from "./components/DispatchGanttPanel.jsx";

const YmsWorkbenchView = lazy(() => import("./components/YmsWorkbenchView.jsx"));
const FdcWorkbenchView = lazy(() => import("./components/FdcWorkbenchView.jsx"));
const UnifiedKnowledgeCenter = lazy(() => import("./components/UnifiedKnowledgeCenter.jsx"));
const ProtocolAndEvalView = lazy(() => import("./components/ProtocolAndEvalView.jsx"));

const VALID_MODULES = new Set(["workbench", "yms", "fdc", "knowledge", "protocol"]);

function resolveInitialModule() {
  if (typeof window === "undefined") return "workbench";
  const params = new URLSearchParams(window.location.search);
  const mod = (params.get("module") || params.get("tab") || "").trim().toLowerCase();
  if (mod === "supervisor") return "workbench";
  return VALID_MODULES.has(mod) ? mod : "workbench";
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
  const fallback = httpStatus ? `HTTP ${httpStatus}` : "请求失败";
  if (!payload) return fallback;
  if (typeof payload === "string") {
    try {
      const obj = JSON.parse(payload);
      return extractReadableError(obj, httpStatus);
    } catch {
      return payload;
    }
  }
  if (typeof payload === "object") {
    if (typeof payload.detail === "string") return payload.detail;
    if (payload.detail && typeof payload.detail === "object") {
      return (
        payload.detail.reason ||
        payload.detail.message ||
        payload.detail.error ||
        JSON.stringify(payload.detail)
      );
    }
    return payload.reason || payload.message || payload.error || fallback;
  }
  return fallback;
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

export default function App() {
  const [theme, setTheme] = useState(() => readSharedTheme());
  const isDark = theme === "dark";
  const [activeTab, setActiveTab] = useState(() => resolveInitialModule());
  const [visitedTabs, setVisitedTabs] = useState(() => new Set(["workbench", resolveInitialModule()]));
  const [knowledgeSubTab, setKnowledgeSubTab] = useState("supervisor");
  const [ymsReplayAnalysisId, setYmsReplayAnalysisId] = useState(null);
  const [inboundHandoff, setInboundHandoff] = useState(null);
  const [contextOverride, setContextOverride] = useState({
    lotId: "",
    waferId: "",
    fdcWaferId: "",
    chamber: "",
    pattern: "",
    syncToken: 0,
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
  const [refreshingTelemetry, setRefreshingTelemetry] = useState(false);

  // Active Consultation State
  const [streaming, setStreaming] = useState(false);
  const [stageMessage, setStageMessage] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [incidentId, setIncidentId] = useState(null);
  const [version, setVersion] = useState(0);
  const [latencyMs, setLatencyMs] = useState(null);
  const [tokenUsage, setTokenUsage] = useState(null);
  const [swimlaneEvents, setSwimlaneEvents] = useState([]);
  const [arbitration, setArbitration] = useState(null);
  const [blastRadius, setBlastRadius] = useState(null);
  const [schedule, setSchedule] = useState(null);
  const [wipScenarioId, setWipScenarioId] = useState("default");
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

  const streamAbortRef = useRef(null);
  const timerRef = useRef(null);
  const transportModeRef = useRef(transportMode);

  useEffect(() => {
    transportModeRef.current = transportMode;
  }, [transportMode]);

  useEffect(() => {
    const root = document.documentElement;
    if (isDark) root.classList.add("dark");
    else root.classList.remove("dark");
    writeSharedTheme(theme);
  }, [theme, isDark]);

  const fetchTelemetryAndLists = useCallback(async (modeOverride, forceProbe = false) => {
    const effectiveMode =
      modeOverride === "live" || modeOverride === "snapshot"
        ? modeOverride
        : transportModeRef.current;
    const meshQuery = `?transport_mode=${encodeURIComponent(effectiveMode)}${
      forceProbe || effectiveMode === "live" ? "&probe=true" : ""
    }`;

    setRefreshingTelemetry(true);
    try {
      const [hRes, cardRes, meshRes, incRes, obsRes] = await Promise.all([
        fetch(apiUrl("/health")).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/.well-known/agent.json")).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl(`/api/supervisor/mesh${meshQuery}`)).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/api/supervisor/incidents?summary=true&limit=20")).then((r) => (r.ok ? r.json() : null)).catch(() => null),
        fetch(apiUrl("/api/observability")).then((r) => (r.ok ? r.json() : null)).catch(() => null),
      ]);
      if (hRes) setHealth(hRes);
      if (cardRes) setSupervisorCard(cardRes);
      if (meshRes) setMesh(meshRes);
      if (incRes && Array.isArray(incRes.incidents)) setIncidents(incRes.incidents);
      if (obsRes) setObservability(obsRes);
    } finally {
      setRefreshingTelemetry(false);
    }
  }, []);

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
    fetchTelemetryAndLists("snapshot", false);

    const params = typeof window !== "undefined" ? new URLSearchParams(window.location.search) : new URLSearchParams();
    const qIncidentId = (params.get("incident_id") || "").trim();
    const qScenarioId = (params.get("scenario_id") || "").trim();
    const qLotId = (params.get("lot_id") || "").trim();
    const qWaferId = (params.get("wafer_id") || "").trim();
    const qFrom = (params.get("from") || "").trim().toLowerCase();

    if (qIncidentId) {
      fetch(apiUrl(`/api/supervisor/incidents/${encodeURIComponent(qIncidentId)}`))
        .then((r) => (r.ok ? r.json() : null))
        .then((rec) => {
          if (rec && rec.incident_id) {
            if (rec.scenario_id) setSelectedScenarioId(rec.scenario_id);
            hydrateRecordIntoWorkbench(rec, false);
          }
        })
        .catch(() => {});
    }

    setScenariosLoading(true);
    fetch(apiUrl("/api/supervisor/scenarios"))
      .then((r) => (r.ok ? r.json() : { scenarios: [] }))
      .then((data) => {
        const list = Array.isArray(data?.scenarios) ? data.scenarios : [];
        setScenarios(list);
        if (data?.transport_mode === "live" || data?.transport_mode === "snapshot") {
          transportModeRef.current = data.transport_mode;
          setTransportMode(data.transport_mode);
          if (data.transport_mode === "live") {
            fetchTelemetryAndLists("live", true);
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
          if (!qIncidentId) {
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
      .finally(() => setScenariosLoading(false));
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
      if (streamAbortRef.current) streamAbortRef.current.abort();
    };
  }, []);

  const resetWorkbenchForNewRun = () => {
    setErrorMsg("");
    setStageMessage("正在初始化多 Agent 会诊状态机...");
    setIncidentId(null);
    setVersion(0);
    setLatencyMs(0);
    setTokenUsage(null);
    setSwimlaneEvents([]);
    setArbitration(null);
    setBlastRadius(null);
    setSchedule(null);
    setHitlStatus(null);
    setApprovalReceipt(null);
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
    if (rec.version != null) setVersion(rec.version);
    if (rec.latency_ms != null) setLatencyMs(rec.latency_ms);
    if (rec.token_usage !== undefined) setTokenUsage(rec.token_usage);

    const arb = rec.arbitration || null;
    if (arb) setArbitration(arb);
    if (rec.blast_radius !== undefined) setBlastRadius(rec.blast_radius);
    if (rec.schedule !== undefined) setSchedule(rec.schedule);
    setWipScenarioId(rec.wip_scenario_id || rec.schedule?.wip_scenario_id || "default");

    const nextHitl = rec.hitl_status || null;
    setHitlStatus(nextHitl);
    setApprovalReceipt({
      committed_order: rec.committed_order || null,
      case_memory_id: rec.case_memory_id || null,
      pitfall_id: rec.pitfall_id || null,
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
    setContextOverride((prev) => ({
      lotId: "",
      waferId: "",
      fdcWaferId: "",
      chamber: "",
      pattern: "",
      syncToken: (prev.syncToken || 0) + 1,
    }));
    setActiveTab("workbench");

    if (streamAbortRef.current) streamAbortRef.current.abort();
    const controller = new AbortController();
    streamAbortRef.current = controller;

    resetWorkbenchForNewRun();
    setStreaming(true);

    const tStart = performance.now();
    stopElapsedTimer();
    timerRef.current = setInterval(() => {
      setLatencyMs(Math.round(performance.now() - tStart));
    }, 65);

    try {
      const resp = await fetch(apiUrl("/api/supervisor/incidents/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scenario_id: targetScenarioId,
          transport_mode: transportModeRef.current,
          question: "",
          force_deep: forceDeep,
          wip_scenario_id: wipScenarioId,
        }),
        signal: controller.signal,
      });

      if (!resp.ok) {
        const rawText = await resp.text().catch(() => "");
        throw new Error(extractReadableError(rawText, resp.status));
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let sseBuffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done || streamAbortRef.current !== controller) break;

        sseBuffer += decoder.decode(value, { stream: true });
        sseBuffer = parseSseChunks(sseBuffer, (evType, payload) => {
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
            stopElapsedTimer();
            const rec = payload.record || payload;
            if (rec.latency_ms == null) {
              setLatencyMs(Math.round(performance.now() - tStart));
            }
            hydrateRecordIntoWorkbench(rec, true);
            setStageMessage("");
          } else if (evType === "error") {
            setErrorMsg(payload.message || payload.error || "会诊流返回异常");
          }
        });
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

  const handleSelectHistoricalIncident = async (targetIncId) => {
    if (!targetIncId) return;
    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
      stopElapsedTimer();
      setStreaming(false);
    }
    setActiveTab("workbench");
    setErrorMsg("");
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");

    try {
      const resp = await fetch(apiUrl(`/api/supervisor/incidents/${encodeURIComponent(targetIncId)}`));
      if (!resp.ok) {
        const txt = await resp.text().catch(() => "");
        throw new Error(extractReadableError(txt, resp.status));
      }
      const rec = await resp.json();
      if (rec.scenario_id) setSelectedScenarioId(rec.scenario_id);
      setContextOverride((prev) => ({
        lotId: "",
        waferId: "",
        fdcWaferId: "",
        chamber: "",
        pattern: "",
        syncToken: (prev.syncToken || 0) + 1,
      }));
      hydrateRecordIntoWorkbench(rec, false);
    } catch (err) {
      setErrorMsg(`加载历史会诊工单失败：${err.message || err}`);
    }
  };

  const handleApplyConstraint = async (instructionText) => {
    if (!incidentId || constraintBusy) return;
    setConstraintBusy(true);
    setConstraintViolation(null);
    setConstraintSuccessMsg("");
    setApproveError("");

    try {
      const resp = await fetch(
        apiUrl(`/api/supervisor/incidents/${encodeURIComponent(incidentId)}/constraints`),
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Role": "approver",
          },
          body: JSON.stringify({
            instruction: instructionText,
            expected_version: version,
            wip_scenario_id: wipScenarioId,
          }),
        }
      );

      const body = await resp.json().catch(() => ({}));

      if (resp.status === 422) {
        const detail =
          body?.detail && typeof body.detail === "object"
            ? body.detail
            : body;
        setConstraintViolation({
          status: 422,
          code: detail?.code || "constraint_violation",
          violated_rule: detail?.violated_rule || "qualification_hard_matrix",
          reason:
            detail?.reason ||
            (typeof body?.detail === "string" ? body.detail : null) ||
            "该排产指令违反物理工艺资质矩阵或 HITL 安全红线，已被确定性护栏拒绝！",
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
        handleSelectHistoricalIncident(incidentId);
        return;
      }

      if (!resp.ok) {
        setConstraintViolation({
          status: resp.status,
          code: "request_rejected",
          violated_rule: "rbac_or_input_guard",
          reason: extractReadableError(body, resp.status),
        });
        return;
      }

      if (body.version != null) setVersion(body.version);
      if (body.schedule) {
        setSchedule(body.schedule);
        if (body.schedule.wip_scenario_id) setWipScenarioId(body.schedule.wip_scenario_id);
      }
      setConstraintSuccessMsg(
        `排程已重算并升级至 v${body.version ?? version + 1}：${
          body.parsed_summary || "已合并约束并刷新 OR-Tools 甘特图"
        }`
      );
      fetchTelemetryAndLists();
    } catch (err) {
      setConstraintViolation({
        status: 500,
        code: "network_error",
        violated_rule: "transport",
        reason: String(err.message || err),
      });
    } finally {
      setConstraintBusy(false);
    }
  };

  const handlePreviewWipScenario = async (targetTier) => {
    if (!targetTier || streaming || constraintBusy || approveBusy || wipPreviewBusy) return;
    setWipScenarioId(targetTier);
    if (!schedule?.quarantined_chamber) return;
    setWipPreviewBusy(true);
    setConstraintViolation(null);
    setConstraintSuccessMsg("");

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
      });
      const body = await resp.json().catch(() => ({}));
      if (resp.ok && body.schedule) {
        setSchedule(body.schedule);
        setConstraintSuccessMsg(
          `已切换至「${body.schedule.wip_scenario_label || targetTier}」只读预览（当前工单版本保持 v${version}）`
        );
      } else {
        setConstraintViolation({
          status: resp.status,
          code: "preview_failed",
          violated_rule: "dispatch_preview",
          reason: extractReadableError(body, resp.status),
        });
      }
    } catch (err) {
      setConstraintViolation({
        status: 500,
        code: "network_error",
        violated_rule: "transport",
        reason: String(err.message || err),
      });
    } finally {
      setWipPreviewBusy(false);
    }
  };

  const handleApproveDecision = async ({ decision, reviewer_note, reject_category }) => {
    if (!incidentId || approveBusy) return;
    setApproveBusy(true);
    setApproveError("");

    try {
      const resp = await fetch(
        apiUrl(`/api/supervisor/incidents/${encodeURIComponent(incidentId)}/approve`),
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Role": "approver",
          },
          body: JSON.stringify({
            decision,
            expected_version: version,
            reviewer_note: reviewer_note || "",
            reject_category: decision === "rejected" ? reject_category || "wrong_arbitration" : null,
          }),
        }
      );

      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        if (resp.status === 409) {
          setApproveError("乐观锁版本不匹配 (409)，正在重新同步工单最新版本...");
          handleSelectHistoricalIncident(incidentId);
        } else {
          setApproveError(extractReadableError(body, resp.status));
        }
        return;
      }

      const nextVer = body.version ?? version + 1;
      const nextStatus = body.hitl_status || decision;
      setVersion(nextVer);
      setHitlStatus(nextStatus);
      setApprovalReceipt({
        committed_order: body.committed_order || null,
        case_memory_id: body.case_memory_id || null,
        pitfall_id: body.pitfall_id || null,
      });
      setPipelineState((prev) => ({
        ...prev,
        currentNode: "hitl_gate",
        maxReachedIdx: 5,
        isDone: true,
        hitlStatus: nextStatus,
      }));
      fetchTelemetryAndLists();
    } catch (err) {
      setApproveError(String(err.message || err));
    } finally {
      setApproveBusy(false);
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

    return {
      incidentId: incidentId || "",
      scenarioId: selectedScenarioId || "",
      lotId: contextOverride.lotId || scen.lot_id || "",
      waferId: contextOverride.waferId || scen.wafer_id || "",
      fdcWaferId: contextOverride.fdcWaferId || defaultFdcWafer,
      chamber: contextOverride.chamber || targetChamber,
      pattern: contextOverride.pattern || "",
      syncToken: contextOverride.syncToken || 0,
    };
  }, [selectedScenarioObj, arbitration, incidentId, selectedScenarioId, contextOverride]);

  const handleJumpToYms = useCallback(
    ({ lotId, waferId } = {}) => {
      setContextOverride((prev) => ({
        ...prev,
        lotId: lotId || prev.lotId,
        waferId: waferId || prev.waferId,
        syncToken: (prev.syncToken || 0) + 1,
      }));
      handleSwitchTab("yms");
    },
    [handleSwitchTab]
  );

  const handleJumpToFdc = useCallback(
    ({ fdcWaferId, chamber } = {}) => {
      setContextOverride((prev) => ({
        ...prev,
        fdcWaferId: fdcWaferId || prev.fdcWaferId,
        chamber: chamber || prev.chamber,
        syncToken: (prev.syncToken || 0) + 1,
      }));
      handleSwitchTab("fdc");
    },
    [handleSwitchTab]
  );

  const handleOpenKnowledge = useCallback(
    (sub = "supervisor") => {
      setKnowledgeSubTab(sub);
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

  const currentRssMb =
    health?.rss_mb ?? observability?.rss_mb ?? observability?.memory?.rss_mb ?? null;

  const isAwaitingHitl = Boolean(
    incidentId &&
      arbitration?.status === "resolved" &&
      hitlStatus !== "approved" &&
      hitlStatus !== "rejected"
  );

  // Dynamic "What happened + What to do next" guidance bar (UX-First Redline #2)
  const nextActionGuide = useMemo(() => {
    if (streaming) {
      return {
        tone: "bg-sky-50/90 dark:bg-sky-950/35 border-sky-200 dark:border-sky-500/40 text-sky-950 dark:text-sky-100",
        stepTag: "执行中",
        stepTagCls: "bg-sky-600 text-white",
        text: `多 Agent 正在并发查证与冲突反查：${stageMessage || "请稍候，裁决与排程即将就绪..."}`,
        ctaLabel: null,
        onCta: null,
      };
    }
    if (!arbitration && !incidentId) {
      const targetScen = selectedScenarioId || "SCEN-10";
      return {
        tone: "bg-indigo-50/85 dark:bg-indigo-950/30 border-indigo-200 dark:border-indigo-500/40 text-indigo-950 dark:text-indigo-100",
        stepTag: "第 1 步 · 发起会诊",
        stepTagCls: "bg-indigo-600 text-white",
        text: `下一步：在左栏 ① 选择一个工业场景（已选 ${targetScen}），点击「启动多 Agent 联合会诊」查看跨源仲裁与 6 腔室重排。`,
        ctaLabel: `一键运行 ${targetScen} ▸`,
        ctaCls: "bg-indigo-600 hover:bg-indigo-500 text-white",
        onCta: () => handleStartConsultation(targetScen),
      };
    }
    if (arbitration?.status === "fast_pass_normal") {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/40 text-emerald-950 dark:text-emerald-100",
        stepTag: "已完成 · 0-Token 放行",
        stepTagCls: "bg-emerald-600 text-white",
        text: "该批次良率正常，系统已 0-Token 自动放行且免停腔。下一步：可切换冲突场景体验多 Agent 反查证伪与 OR-Tools 重排。",
        ctaLabel: "体验冲突 A (SCEN-10) ▸",
        ctaCls: "bg-indigo-600 hover:bg-indigo-500 text-white",
        onCta: () => handleStartConsultation("SCEN-10"),
      };
    }
    if (arbitration?.status === "escalated_human_council") {
      return {
        tone: "bg-amber-50/90 dark:bg-amber-950/35 border-amber-300 dark:border-amber-500/45 text-amber-950 dark:text-amber-100",
        stepTag: "待人工专家复核",
        stepTagCls: "bg-amber-600 text-white",
        text: "证据置信度低于 0.65，系统已诚实弃权并禁止自动停腔。下一步：可钻入 YMS 良率台核验原始晶圆图，或切换下一场景。",
        ctaLabel: "进入 YMS 核验 ↗",
        ctaCls: "bg-amber-600 hover:bg-amber-500 text-white",
        onCta: () => handleJumpToYms({ lotId: activeContext.lotId, waferId: activeContext.waferId }),
      };
    }
    if (hitlStatus === "approved") {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/35 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
        stepTag: "已签发 · 闭环完成",
        stepTagCls: "bg-emerald-600 text-white",
        text: "围堵与改派单已正式签发并沉淀入长期案例库。下一步：可前往「知识与案例」核对沉淀记录，或在左栏 ① 发起新场景。",
        ctaLabel: "查看入库案例 ↗",
        ctaCls: "bg-emerald-600 hover:bg-emerald-500 text-white",
        onCta: () => handleOpenKnowledge("supervisor"),
      };
    }
    if (hitlStatus === "rejected") {
      return {
        tone: "bg-rose-50/90 dark:bg-rose-950/35 border-rose-300 dark:border-rose-500/45 text-rose-950 dark:text-rose-100",
        stepTag: "已驳回 · 写入避坑飞轮",
        stepTagCls: "bg-rose-600 text-white",
        text: "本次驳回已登记为避坑警示，将在同类会诊自动提醒。下一步：前往「知识与案例」查看避坑记录，或重跑同场景验证注入。",
        ctaLabel: "查看避坑飞轮 ↗",
        ctaCls: "bg-rose-600 hover:bg-rose-500 text-white",
        onCta: () => handleOpenKnowledge("supervisor"),
      };
    }
    const priRoot = arbitration?.primary_root
      ? `${arbitration.primary_root.tool_id}:${arbitration.primary_root.chamber_id}`
      : "目标腔室";
    const secCount = Array.isArray(arbitration?.secondary_roots) ? arbitration.secondary_roots.length : 0;
    return {
      tone: "bg-emerald-50/85 dark:bg-emerald-950/30 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
      stepTag: "下一步 · 右栏 ③ 人工签批",
      stepTagCls: "bg-emerald-600 text-white",
      text: `已完成仲裁（锁定 ${priRoot}${secCount > 0 ? ` 等 ${1 + secCount} 处故障源` : ""}）与排程优化。请核对右栏 ③ 围堵与甘特图，确认后点击底部「批准签发」（或先追改排产约束）。`,
      ctaLabel: "定位签批区 ↓",
      ctaCls: "bg-emerald-600 hover:bg-emerald-500 text-white",
      onCta: () => setHitlSpotlightTick((t) => t + 1),
    };
  }, [
    streaming,
    stageMessage,
    arbitration,
    incidentId,
    selectedScenarioId,
    hitlStatus,
    activeContext.lotId,
    activeContext.waferId,
    handleJumpToYms,
    handleOpenKnowledge,
  ]);

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden flex flex-col bg-slate-100 text-slate-900 dark:bg-slate-950 dark:text-slate-100 overflow-x-hidden transition-colors">
      <PipelineStatusBar
        activeTab={activeTab}
        onTabChange={handleSwitchTab}
        isDark={isDark}
        onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
        pipelineState={pipelineState}
        activeContext={activeContext}
        rssMb={currentRssMb}
        rssBudgetMb={observability?.rss_budget_mb ?? 128}
        latencyMs={latencyMs}
        tokenUsage={tokenUsage}
        version={version}
        incidentId={incidentId}
        stageMessage={stageMessage}
        streaming={streaming}
        onEscalateFromContext={(srcTab) => {
          if (incidentId) {
            handleSwitchTab("workbench");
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

      {/* Module 1: Supervisor Multi-Agent Arbitration & OR-Tools Workbench (Always Mounted Keep-Alive) */}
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
        {/* Dynamic Next-Action Guidance Strip (Always tells the user what happened and what to click next) */}
        <div
          aria-live="polite"
          className={`px-3 py-1.5 rounded-lg border text-xs flex flex-wrap items-center justify-between gap-2 shrink-0 transition-colors ${nextActionGuide.tone}`}
        >
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <span className={`px-2 py-0.5 rounded text-[10px] font-bold shrink-0 ${nextActionGuide.stepTagCls}`}>
              {nextActionGuide.stepTag}
            </span>
            <span className="text-[11px] sm:text-xs font-medium leading-snug truncate">
              {nextActionGuide.text}
            </span>
          </div>
          {nextActionGuide.ctaLabel && nextActionGuide.onCta && (
            <button
              type="button"
              disabled={streaming}
              onClick={nextActionGuide.onCta}
              className={`px-2.5 py-1 rounded-md text-[11px] font-bold shadow-sm transition shrink-0 disabled:opacity-50 ${nextActionGuide.ctaCls}`}
            >
              {nextActionGuide.ctaLabel}
            </button>
          )}
        </div>

        <div className="flex-1 lg:min-h-0 grid grid-cols-1 lg:grid-cols-12 lg:grid-rows-[minmax(0,1fr)] gap-3">
          {/* Left Column (3/12): Scenario Selector & Heartbeat LEDs */}
          <div className="lg:col-span-3 min-w-0 lg:min-h-0 lg:h-full lg:overflow-hidden">
            <IncidentSidebar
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
              activeIncidentId={incidentId}
              onSelectIncident={handleSelectHistoricalIncident}
              onRefreshMesh={() => fetchTelemetryAndLists(transportModeRef.current, true)}
              onOpenYms={() => handleSwitchTab("yms")}
              onOpenFdc={() => handleSwitchTab("fdc")}
            />
          </div>

          {/* Middle Column (4/12): Multi-Agent Evidence & Arbitration Swimlane */}
          <div className="lg:col-span-4 min-w-0 lg:min-h-0 lg:h-full lg:overflow-hidden">
            <ArbitrationSwimlane
              swimlaneEvents={swimlaneEvents}
              arbitration={arbitration}
              streaming={streaming}
              stageMessage={stageMessage}
              errorMsg={errorMsg}
              isDark={isDark}
              scenarios={scenarios}
              onQuickDemoLaunch={(sid) => handleStartConsultation(sid)}
              onJumpToYms={handleJumpToYms}
              onJumpToFdc={handleJumpToFdc}
            />
          </div>

          {/* Right Column (5/12): Blast Radius + 6-Chamber Gantt + HITL Console */}
          <div className="lg:col-span-5 min-w-0 lg:min-h-0 lg:h-full lg:overflow-hidden">
            <DispatchGanttPanel
              incidentId={incidentId}
              version={version}
              arbitration={arbitration}
              blastRadius={blastRadius}
              schedule={schedule}
              wipScenarioId={wipScenarioId}
              wipPreviewBusy={wipPreviewBusy}
              streaming={streaming}
              onPreviewWipScenario={handlePreviewWipScenario}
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
            />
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
                setContextOverride((prev) => ({ ...prev, ...patch }))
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
                setContextOverride((prev) => ({ ...prev, ...patch }))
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
            />
          </Suspense>
        </div>
      )}
    </div>
  );
}
