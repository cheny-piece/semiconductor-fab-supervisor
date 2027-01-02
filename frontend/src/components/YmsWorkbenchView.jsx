import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Database,
  Download,
  Eye,
  FileCode2,
  Link2,
  MessageSquare,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
  Upload,
  XCircle,
  Zap,
} from "lucide-react";
import WaferMapCanvas from "./WaferMapCanvas.jsx";
import { buildApproverHeaders, ymsApiUrl } from "../utils/apiBase.js";
import { parseWaferCsvLocal } from "../utils/waferCsv.js";
import { InlineBoldText } from "../utils/formatText.jsx";
import { extractReplayFromTrace, extractWaferMapFromTrace } from "../utils/traceReplay.js";
import { readHttpError } from "../utils/httpError.js";
import { formatDefectPatternLabel } from "../utils/labels.js";
import {
  buildYmsExecutiveBrief,
  formatToolActionName,
  sanitizeEngineeringTerms,
} from "../utils/specialistBrief.js";

const ROUTE_BADGE = {
  onnx_fast_pass: {
    text: "0-Token 快路径 (ONNX)",
    cls: "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-300 dark:border-emerald-500/40",
  },
  onnx_only: {
    text: "ONNX 本地初筛直出",
    cls: "bg-sky-100 text-sky-800 border-sky-300 dark:bg-sky-500/20 dark:text-sky-300 dark:border-sky-500/40",
  },
  vlm_reviewed: {
    text: "ONNX + VLM 视觉复核",
    cls: "bg-purple-100 text-purple-800 border-purple-300 dark:bg-purple-500/20 dark:text-purple-300 dark:border-purple-500/40",
  },
  text_fallback: {
    text: "ONNX + 空间特征降级",
    cls: "bg-amber-100 text-amber-800 border-amber-300 dark:bg-amber-500/20 dark:text-amber-300 dark:border-amber-500/40",
  },
};

const SEVERITY_BADGE = {
  normal: "bg-emerald-100 text-emerald-800 border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-300 dark:border-emerald-500/40",
  medium: "bg-amber-100 text-amber-800 border-amber-300 dark:bg-amber-500/20 dark:text-amber-300 dark:border-amber-500/40",
  high: "bg-orange-100 text-orange-800 border-orange-300 dark:bg-orange-500/20 dark:text-orange-300 dark:border-orange-500/40",
  critical: "bg-red-100 text-red-800 border-red-300 dark:bg-red-500/20 dark:text-red-300 dark:border-red-500/40",
};

const SEVERITY_ZH = {
  normal: "正常",
  medium: "中风险",
  high: "高风险",
  critical: "严重告警",
};

const REVIEW_STATUS_ZH = {
  pending_review: "待人工复核",
  confirmed: "已确认并沉淀",
  rejected: "已驳回标注",
  fast_pass: "0-Token 已放行",
};

const DEFAULT_MAPPED_FDC_TOOLS = new Set(["ETCH-01", "ETCH-02", "ETCH-03"]);

const QUICK_DEMOS = [
  {
    label: "① 边缘环异常 (YMS+FDC联动)",
    lotId: "LOT-202612-01",
    waferId: "LOT-202612-01-W01",
    desc: "ONNX初筛 + Fisher命中刻蚀腔室 + SQL下钻 + 跨服务调 FDC 拿 FDC-01 波形证据",
    accent: "border-indigo-300 bg-indigo-50 text-indigo-800 hover:bg-indigo-100 dark:border-indigo-500/40 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/30 dark:text-indigo-200",
  },
  {
    label: "② 复合缺陷 (触发VLM看图)",
    lotId: "LOT-202612-05",
    waferId: "LOT-202612-05-W01",
    desc: "边缘环+划痕叠加，自动路由至视觉模型复核",
    accent: "border-purple-300 bg-purple-50 text-purple-800 hover:bg-purple-100 dark:border-purple-500/40 dark:bg-purple-500/15 dark:hover:bg-purple-500/30 dark:text-purple-200",
  },
  {
    label: "③ 正常晶圆 (0-Token快路径)",
    lotId: "LOT-202612-06",
    waferId: "LOT-202612-06-W01",
    desc: "良率 >96%，本地 ONNX 毫秒级直接放行，0 Token 消耗",
    accent: "border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:hover:bg-emerald-500/30 dark:text-emerald-200",
  },
];

function parseSseBuffer(buffer, onEvent) {
  const normalized = buffer.replace(/\r\n/g, "\n");
  const parts = normalized.split("\n\n");
  const remainder = parts.pop() || "";
  for (const part of parts) {
    if (!part.trim()) continue;
    let eventName = "message";
    const dataLines = [];
    for (const line of part.split("\n")) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (dataLines.length) {
      try {
        onEvent(eventName, JSON.parse(dataLines.join("\n")));
      } catch {
        // ignore partial JSON
      }
    }
  }
  return remainder;
}

function ToolCallCard({ tc }) {
  const [expanded, setExpanded] = useState(false);
  const res = tc.result || {};
  const isSql = tc.tool === "run_readonly_sql";
  const rows = isSql && Array.isArray(res.rows) ? res.rows : [];
  const cols = rows.length ? Object.keys(rows[0]) : [];

  const summaryText = () => {
    if (res.ok === false) return `安全护栏拦截 / 报错：${res.error}`;
    if (isSql) return `返回 ${res.row_count ?? rows.length} 行（${res.elapsed_ms ?? 0} ms）`;
    if (tc.tool === "query_fdc_equipment_health") {
      if (!res.connected) return res.message || res.error || "未接入 FDC 探针";
      if (res.status === "no_active_alarms") return res.message || "FDC 在线，当前腔室无活跃告警";
      return `命中 FDC 晶圆 ${res.fdc_wafer_id} · 健康度 ${res.health_index} · Top ${res.top_variable}`;
    }
    if (tc.tool === "inspect_commonality_detail") {
      return `拉取 ${res.step_id}/${res.tool_id} 近期 ${(res.recent_records || []).length} 条 PM 与良率记录`;
    }
    if (tc.tool === "search_yms_knowledge") {
      const titles = (res.documents || []).map((d) => `${d.evidence_id}:${d.defect_type}`).join("、");
      return `命中 ${(res.documents || []).length} 条工艺机理/案例（${titles || "无"}）`;
    }
    return "执行成功";
  };

  return (
    <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          aria-expanded={expanded}
          className="flex items-center gap-1.5 font-mono font-semibold text-sky-700 dark:text-sky-300 text-left rounded"
        >
          {expanded ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
          Step {tc.step} · {tc.tool}
        </button>
        <div className="flex items-center gap-1.5">
          {tc.elapsed_ms != null && <span className="text-[10px] text-slate-400 font-mono">{tc.elapsed_ms}ms</span>}
          {res.evidence_id && (
            <span
              className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-medium ${
                String(res.evidence_id).startsWith("FDC-")
                  ? "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300"
                  : "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-300"
              }`}
            >
              {res.evidence_id}
            </span>
          )}
        </div>
      </div>

      {isSql && tc.arguments?.sql && (
        <pre className="bg-slate-100 text-emerald-800 border border-slate-200 dark:bg-slate-900 dark:text-emerald-300 dark:border-slate-800 rounded p-2 text-[11px] font-mono whitespace-pre-wrap break-all my-1.5">
          {tc.arguments.sql}
        </pre>
      )}

      <div className="text-[11px] text-slate-600 dark:text-slate-400 mt-1">{summaryText()}</div>

      {expanded && (
        <div className="mt-2 pt-2 border-t border-slate-200 dark:border-slate-800">
          {isSql && rows.length > 0 ? (
            <div className="overflow-x-auto max-h-40">
              <table className="w-full text-[11px] text-left font-mono">
                <thead className="text-slate-500 border-b border-slate-200 dark:border-slate-800">
                  <tr>
                    {cols.map((c) => (
                      <th key={c} className="py-1 pr-2">{c}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/70 dark:divide-slate-800/60">
                  {rows.slice(0, 8).map((r, ri) => (
                    <tr key={ri}>
                      {cols.map((c) => (
                        <td key={c} className="py-1 pr-2 text-slate-700 dark:text-slate-300">{String(r[c] ?? "")}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <pre className="text-[11px] font-mono text-slate-600 dark:text-slate-400 whitespace-pre-wrap break-all max-h-48 overflow-y-auto">
              {JSON.stringify(res, null, 2)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}

export default function YmsWorkbenchView({
  isDark,
  active,
  activeContext,
  replayAnalysisId,
  onClearReplayId,
  onContextChange,
  onEscalateToSupervisor,
  onJumpToFdc,
  onOpenKnowledge,
}) {
  const [initialized, setInitialized] = useState(false);
  const [catalogSettled, setCatalogSettled] = useState(false);
  const [lotsLoading, setLotsLoading] = useState(false);
  const [health, setHealth] = useState(null);
  const [lots, setLots] = useState([]);
  const [selectedLot, setSelectedLot] = useState("");
  const [lotReloadTick, setLotReloadTick] = useState(0);
  const [wafers, setWafers] = useState([]);
  const [selectedWaferId, setSelectedWaferId] = useState("");
  const [waferReloadTick, setWaferReloadTick] = useState(0);
  const [waferDetail, setWaferDetail] = useState(null);
  const [forceDeep, setForceDeep] = useState(false);
  const [showAllOnnx, setShowAllOnnx] = useState(false);
  const [showOnnxDetail, setShowOnnxDetail] = useState(false);
  const [showEvidenceMeta, setShowEvidenceMeta] = useState(false);
  const [showToolTrace, setShowToolTrace] = useState(false);
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [reviewSpotlightTick, setReviewSpotlightTick] = useState(0);
  const [reviewPulse, setReviewPulse] = useState(false);

  const [running, setRunning] = useState(false);
  const [stageMsg, setStageMsg] = useState("");
  const [classifyData, setClassifyData] = useState(null);
  const [vlmData, setVlmData] = useState(null);
  const [commonalityData, setCommonalityData] = useState(null);
  const [toolCalls, setToolCalls] = useState([]);
  const [verifyEvents, setVerifyEvents] = useState([]);
  const [doneData, setDoneData] = useState(null);
  const [errorMsg, setErrorMsg] = useState("");

  const [ymsFollowupInput, setYmsFollowupInput] = useState("");
  const [ymsFollowups, setYmsFollowups] = useState([]);
  const [ymsFollowupBusy, setYmsFollowupBusy] = useState(false);

  const [reviewStatus, setReviewStatus] = useState("");
  const [reviewBusy, setReviewBusy] = useState(false);
  const [rejectReason, setRejectReason] = useState("视觉误判");
  const [showRejectBox, setShowRejectBox] = useState(false);

  const fileInputRef = useRef(null);
  const reviewPanelRef = useRef(null);
  const pendingWaferRef = useRef(null);
  const lastSyncedCtxKeyRef = useRef("");
  const lastSyncedTokenRef = useRef(null);
  const retriedCtxKeyRef = useRef("");
  const initAbortRef = useRef(null);
  const contextAbortRef = useRef(null);
  const abortRef = useRef(null);
  const replayAbortRef = useRef(null);
  const followupAbortRef = useRef(null);
  const followupSeqRef = useRef(0);
  const reviewAbortRef = useRef(null);
  const reviewSeqRef = useRef(0);
  const activeAnalysisIdRef = useRef("");
  const lotsRef = useRef([]);
  const replayAnalysisIdRef = useRef(replayAnalysisId);
  lotsRef.current = lots;
  replayAnalysisIdRef.current = replayAnalysisId;

  useEffect(() => {
    activeAnalysisIdRef.current = doneData?.analysis_id ? String(doneData.analysis_id) : "";
  }, [doneData?.analysis_id]);

  const invalidateYmsActions = () => {
    followupSeqRef.current += 1;
    reviewSeqRef.current += 1;
    if (followupAbortRef.current) {
      followupAbortRef.current.abort();
      followupAbortRef.current = null;
    }
    if (reviewAbortRef.current) {
      reviewAbortRef.current.abort();
      reviewAbortRef.current = null;
    }
    setYmsFollowupBusy(false);
    setReviewBusy(false);
  };

  const loadYmsCatalog = ({ preferContextLot = false, targetLot = "", targetWafer = "" } = {}) => {
    if (initAbortRef.current) initAbortRef.current.abort();
    const controller = new AbortController();
    initAbortRef.current = controller;
    setLotsLoading(true);
    setErrorMsg("");

    fetch(ymsApiUrl("health"), { signal: controller.signal })
      .then((r) => (r.ok ? r.json() : null))
      .then((h) => {
        if (initAbortRef.current === controller) setHealth(h);
      })
      .catch(() => {});

    fetch(ymsApiUrl("api/yms/lots"), { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(await readHttpError(r));
        return r.json();
      })
      .then((d) => {
        if (initAbortRef.current !== controller) return;
        const list = d.lots || [];
        lotsRef.current = list;
        setLots(list);
        if (list.length) {
          const hasPendingReplay = Boolean(replayAnalysisIdRef.current);
          if (hasPendingReplay && !preferContextLot && !selectedLot) {
            return;
          }
          const ctxLot = targetLot || activeContext?.lotId;
          const ctxWafer = targetWafer || activeContext?.waferId;
          const keepCurrent = !preferContextLot && selectedLot && list.some((l) => l.lot_id === selectedLot);
          const matched =
            !keepCurrent &&
            ctxLot &&
            list.find((l) => String(l.lot_id || "").toUpperCase() === String(ctxLot).toUpperCase());
          if (matched) {
            pendingWaferRef.current = ctxWafer || null;
          } else if (!keepCurrent) {
            pendingWaferRef.current = null;
          }
          if (keepCurrent) {
            setLotReloadTick((t) => t + 1);
            setWaferReloadTick((t) => t + 1);
          } else if (matched) {
            if (matched.lot_id === selectedLot) {
              setLotReloadTick((t) => t + 1);
              setWaferReloadTick((t) => t + 1);
            } else {
              setSelectedLot(matched.lot_id);
            }
          } else {
            setSelectedLot(list[0].lot_id);
          }
        }
      })
      .catch((e) => {
        if (e.name === "AbortError" || initAbortRef.current !== controller) return;
        setErrorMsg(`YMS 专家服务暂不可用：${e.message}`);
      })
      .finally(() => {
        if (initAbortRef.current === controller) {
          initAbortRef.current = null;
          setLotsLoading(false);
          setCatalogSettled(true);
        }
      });
  };

  // Abort all in-flight streams and fetches cleanly on unmount
  useEffect(() => {
    return () => {
      if (initAbortRef.current) {
        initAbortRef.current.abort();
        initAbortRef.current = null;
      }
      if (contextAbortRef.current) {
        contextAbortRef.current.abort();
        contextAbortRef.current = null;
      }
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
      }
      if (replayAbortRef.current) {
        replayAbortRef.current.abort();
        replayAbortRef.current = null;
      }
      followupSeqRef.current += 1;
      reviewSeqRef.current += 1;
      if (followupAbortRef.current) {
        followupAbortRef.current.abort();
        followupAbortRef.current = null;
      }
      if (reviewAbortRef.current) {
        reviewAbortRef.current.abort();
        reviewAbortRef.current = null;
      }
    };
  }, []);

  // Lazy initialize on first visit
  useEffect(() => {
    if (!active || initialized) return;
    setInitialized(true);
    loadYmsCatalog();
  }, [active, initialized]);

  // Sync inbound global context ONLY on initial mount or when an external module advances syncToken
  useEffect(() => {
    const isSimReset = activeContext?.syncSource === "sim_reset";
    if (isSimReset) {
      if (!initialized || replayAnalysisId) return;
      const ctxLot = String(activeContext?.lotId || "").trim();
      const ctxWafer = String(activeContext?.waferId || "").trim();
      const currentToken = Number(activeContext?.syncToken || 0);
      const ctxKey = `${ctxLot}|${ctxWafer}|${currentToken}|reset`;
      if (ctxKey === lastSyncedCtxKeyRef.current) return;
      lastSyncedTokenRef.current = currentToken;
      lastSyncedCtxKeyRef.current = ctxKey;
      retriedCtxKeyRef.current = "";
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
        setRunning(false);
      }
      if (contextAbortRef.current) {
        contextAbortRef.current.abort();
        contextAbortRef.current = null;
      }
      if (replayAbortRef.current) {
        replayAbortRef.current.abort();
        replayAbortRef.current = null;
      }
      pendingWaferRef.current = ctxWafer || null;
      resetAnalysis();
      loadYmsCatalog({ preferContextLot: true, targetLot: ctxLot, targetWafer: ctxWafer });
      return;
    }

    if (!initialized || !lots.length || replayAnalysisId) return;
    if (activeContext?.syncSource === "yms") return;
    if (activeContext?.syncSource === "jump_fdc") return;
    const ctxLot = String(activeContext?.lotId || "").trim();
    const ctxWafer = String(activeContext?.waferId || "").trim();
    if (!ctxLot && !ctxWafer) return;
    const currentToken = Number(activeContext?.syncToken || 0);
    const isFirstSync = lastSyncedTokenRef.current === null;
    const isTokenAdvanced = !isFirstSync && currentToken !== lastSyncedTokenRef.current;
    if (!isFirstSync && !isTokenAdvanced) return;
    const ctxKey = `${ctxLot}|${ctxWafer}|${currentToken}|sync`;
    if (ctxKey === lastSyncedCtxKeyRef.current) return;

    const matchedLot = ctxLot
      ? lots.find((l) => String(l.lot_id || "").toUpperCase() === ctxLot.toUpperCase())
      : null;
    if (ctxLot && !matchedLot) {
      if (retriedCtxKeyRef.current !== ctxKey) {
        retriedCtxKeyRef.current = ctxKey;
        loadYmsCatalog({ preferContextLot: true, targetLot: ctxLot, targetWafer: ctxWafer });
      }
      return;
    }
    lastSyncedTokenRef.current = currentToken;
    lastSyncedCtxKeyRef.current = ctxKey;
    if (matchedLot) {
      const isLotChanged = matchedLot.lot_id !== selectedLot;
      const isWaferChanged = Boolean(ctxWafer && ctxWafer !== selectedWaferId);
      const doneMatchesTarget = Boolean(
        doneData &&
          String(doneData.lot_id || "").toUpperCase() === matchedLot.lot_id.toUpperCase() &&
          (!ctxWafer || String(doneData.wafer_id || "").toUpperCase() === ctxWafer.toUpperCase())
      );
      if (!abortRef.current && (isLotChanged || isWaferChanged || !doneMatchesTarget)) {
        if (replayAbortRef.current) {
          replayAbortRef.current.abort();
          replayAbortRef.current = null;
        }
        resetAnalysis();
      }
      if (ctxWafer) {
        pendingWaferRef.current = ctxWafer;
      } else if (isLotChanged) {
        pendingWaferRef.current = null;
      }
      if (isLotChanged) {
        setSelectedLot(matchedLot.lot_id);
      } else if (ctxWafer && ctxWafer !== selectedWaferId && wafers.some((w) => w.wafer_id === ctxWafer)) {
        setSelectedWaferId(ctxWafer);
        pendingWaferRef.current = null;
      }
      // 0-Token historical auto-replay if an existing analysis matches (never abort an active live SSE stream)
      if (abortRef.current) return;
      if (contextAbortRef.current) contextAbortRef.current.abort();
      const ctxCtrl = new AbortController();
      contextAbortRef.current = ctxCtrl;
      fetch(ymsApiUrl("api/yms/analyses?limit=30"), { signal: ctxCtrl.signal })
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (contextAbortRef.current !== ctxCtrl || abortRef.current) return;
          const rows = d?.analyses || [];
          // When an explicit ctxWafer is requested, only replay an analysis for that exact wafer so we never clobber target wafer
          const match = ctxWafer
            ? rows.find((a) => String(a.wafer_id || "").toUpperCase() === ctxWafer.toUpperCase())
            : rows.find((a) => String(a.lot_id || "").toUpperCase() === matchedLot.lot_id.toUpperCase());
          if (match?.analysis_id && activeAnalysisIdRef.current !== String(match.analysis_id)) {
            handleOpenAnalysisInWorkbench(match.analysis_id);
          }
        })
        .catch(() => {})
        .finally(() => {
          if (contextAbortRef.current === ctxCtrl) contextAbortRef.current = null;
        });
    }
  }, [initialized, lots, replayAnalysisId, activeContext?.lotId, activeContext?.waferId, activeContext?.syncToken, activeContext?.syncSource]);

  // Support jumping in from UnifiedKnowledgeCenter to replay a specific analysis (wait until lots catalog settles)
  useEffect(() => {
    if (!replayAnalysisId || !initialized || !catalogSettled) return;
    const currentToken = Number(activeContext?.syncToken || 0);
    const ctxLot = String(activeContext?.lotId || "").trim();
    const ctxWafer = String(activeContext?.waferId || "").trim();
    lastSyncedTokenRef.current = currentToken;
    lastSyncedCtxKeyRef.current = `${ctxLot}|${ctxWafer}|${currentToken}`;
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    handleOpenAnalysisInWorkbench(replayAnalysisId);
    onClearReplayId?.();
  }, [replayAnalysisId, initialized, catalogSettled]);

  useEffect(() => {
    if (!selectedLot) return;
    const controller = new AbortController();
    fetch(ymsApiUrl(`api/yms/lots/${encodeURIComponent(selectedLot)}/wafers`), { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(await readHttpError(r));
        return r.json();
      })
      .then((d) => {
        const list = d.wafers || [];
        setWafers(list);
        if (pendingWaferRef.current && list.some((w) => w.wafer_id === pendingWaferRef.current)) {
          setSelectedWaferId(pendingWaferRef.current);
          pendingWaferRef.current = null;
        } else if (list.length) {
          const firstAbn = list.find((w) => w.is_abnormal) || list[0];
          setSelectedWaferId(firstAbn.wafer_id);
        }
      })
      .catch((e) => {
        if (e.name !== "AbortError") {
          setErrorMsg(`加载批次晶圆列表失败：${e.message}`);
        }
      });
    return () => controller.abort();
  }, [selectedLot, lotReloadTick]);

  useEffect(() => {
    if (!selectedWaferId) return;
    const controller = new AbortController();
    fetch(ymsApiUrl(`api/yms/wafers/${encodeURIComponent(selectedWaferId)}`), { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(await readHttpError(r));
        return r.json();
      })
      .then((d) => setWaferDetail(d))
      .catch((e) => {
        if (e.name !== "AbortError") {
          setErrorMsg(`加载晶圆热力图失败：${e.message}`);
        }
      });
    return () => controller.abort();
  }, [selectedWaferId, waferReloadTick]);

  const resetAnalysis = () => {
    invalidateYmsActions();
    activeAnalysisIdRef.current = "";
    setStageMsg("");
    setClassifyData(null);
    setVlmData(null);
    setCommonalityData(null);
    setToolCalls([]);
    setVerifyEvents([]);
    setDoneData(null);
    setErrorMsg("");
    setReviewStatus("");
    setShowRejectBox(false);
    setShowOnnxDetail(false);
    setShowEvidenceMeta(false);
    setShowToolTrace(false);
    setShowTechDetails(false);
    setYmsFollowups([]);
  };

  const cancelYmsStream = () => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setRunning(false);
    setStageMsg("");
    setErrorMsg("已手动中止当前归因分析。");
  };

  const runStreamAnalysis = async (payload) => {
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    if (replayAbortRef.current) {
      replayAbortRef.current.abort();
      replayAbortRef.current = null;
    }
    resetAnalysis();
    if (abortRef.current) abortRef.current.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const timeoutId = setTimeout(() => controller.abort(), 55000);

    setRunning(true);
    try {
      const resp = await fetch(ymsApiUrl("api/yms/analyses/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (!resp.ok) {
        throw new Error(await readHttpError(resp));
      }
      if (!resp.body) {
        throw new Error("YMS 服务未返回可读事件流");
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let receivedDone = false;
      let receivedError = false;
      const handleSseEvent = (eventName, data) => {
        if (abortRef.current !== controller) return;
        if (eventName === "stage") setStageMsg(data.message || "");
        else if (eventName === "classify") setClassifyData(data);
        else if (eventName === "vlm_review") setVlmData(data);
        else if (eventName === "commonality") setCommonalityData(data);
        else if (eventName === "tool_call") setToolCalls((prev) => [...prev, data]);
        else if (eventName === "verify") setVerifyEvents((prev) => [...prev, data]);
        else if (eventName === "done") {
          receivedDone = true;
          activeAnalysisIdRef.current = data?.analysis_id ? String(data.analysis_id) : "";
          setDoneData(data);
          setReviewStatus(data.status || "pending_review");
          setStageMsg("");
          const topHyp = data?.report?.root_cause_hypotheses?.[0];
          onContextChange?.({
            lotId: data.lot_id || selectedLot,
            waferId: data.wafer_id || selectedWaferId,
            chamber: topHyp?.tool_id && topHyp?.chamber_id ? `${topHyp.tool_id}:${topHyp.chamber_id}` : undefined,
            pattern: data?.report?.defect_pattern || undefined,
          });
        } else if (eventName === "error") {
          receivedError = true;
          setErrorMsg(data.error || "分析流发生错误");
          setStageMsg("");
        }
      };
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          buffer += decoder.decode();
          if (buffer.trim() && abortRef.current === controller) {
            parseSseBuffer(`${buffer}\n\n`, handleSseEvent);
          }
          break;
        }
        if (abortRef.current !== controller) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = parseSseBuffer(buffer, handleSseEvent);
      }
      if (abortRef.current === controller && !receivedDone && !receivedError) {
        setStageMsg("");
        setErrorMsg("YMS 归因事件流意外中断（连接提前关闭，未收到最终报告），请重试。");
      }
    } catch (e) {
      if (abortRef.current !== controller) return;
      if (e.name === "AbortError") setErrorMsg("分析请求超时或已中止。");
      else setErrorMsg(String(e.message || e));
    } finally {
      clearTimeout(timeoutId);
      if (abortRef.current === controller) {
        abortRef.current = null;
        setRunning(false);
      }
    }
  };

  const handleOpenAnalysisInWorkbench = async (analysisId) => {
    if (!analysisId) return;
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      setRunning(false);
    }
    if (replayAbortRef.current) replayAbortRef.current.abort();
    const controller = new AbortController();
    replayAbortRef.current = controller;
    try {
      const resp = await fetch(ymsApiUrl(`api/yms/analyses/${encodeURIComponent(analysisId)}`), {
        signal: controller.signal,
      });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const rec = await resp.json();
      if (replayAbortRef.current !== controller) return;
      resetAnalysis();
      const currentLots = lotsRef.current.length > 0 ? lotsRef.current : lots;
      const isDuckDbLot = Boolean(
        rec.lot_id &&
          rec.lot_id !== "CUSTOM_UPLOAD" &&
          currentLots.some((l) => l.lot_id === rec.lot_id)
      );
      if (isDuckDbLot) {
        pendingWaferRef.current = rec.wafer_id;
        setSelectedLot(rec.lot_id);
        if (rec.wafer_id) setSelectedWaferId(rec.wafer_id);
        if (
          rec.wafer_id &&
          selectedWaferId === rec.wafer_id &&
          (waferDetail?.lot_id === "CUSTOM_UPLOAD" || waferDetail?.wafer_id !== rec.wafer_id || !waferDetail?.wafer_map)
        ) {
          setWaferReloadTick((t) => t + 1);
        }
        onContextChange?.({ lotId: rec.lot_id, waferId: rec.wafer_id || "" });
      } else {
        const replayedWaferMap = extractWaferMapFromTrace(rec.trace, rec.report);
        setWaferDetail({
          wafer_id: rec.wafer_id || "CUSTOM-WAFER",
          lot_id: rec.lot_id || "CUSTOM_UPLOAD",
          product_code: "CSV 上传（历史回看）",
          yield_pct: rec.yield_pct,
          wafer_map: replayedWaferMap || null,
        });
      }
      const replayed = extractReplayFromTrace(rec.trace);
      if (replayed.classifyData) setClassifyData(replayed.classifyData);
      if (replayed.vlmData) setVlmData(replayed.vlmData);
      if (replayed.commonalityData) setCommonalityData(replayed.commonalityData);
      if (replayed.toolCalls.length > 0) setToolCalls(replayed.toolCalls);
      setDoneData({
        analysis_id: rec.analysis_id,
        wafer_id: rec.wafer_id,
        lot_id: rec.lot_id,
        vision_route: rec.vision_route,
        status: rec.status,
        report: rec.report,
        usage: rec.usage,
      });
      setReviewStatus(rec.status || "pending_review");
    } catch (e) {
      if (e.name === "AbortError" || replayAbortRef.current !== controller) return;
      setErrorMsg(`历史分析回看加载失败: ${e.message}`);
    } finally {
      if (replayAbortRef.current === controller) replayAbortRef.current = null;
    }
  };

  const handleLotChange = (nextLot) => {
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    if (replayAbortRef.current) {
      replayAbortRef.current.abort();
      replayAbortRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      setRunning(false);
    }
    pendingWaferRef.current = null;
    resetAnalysis();
    setSelectedLot(nextLot);
    setSelectedWaferId("");
    onContextChange?.({ lotId: nextLot, waferId: "", chamber: "", pattern: "" });
  };

  const handleWaferChange = (nextWaferId) => {
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    if (replayAbortRef.current) {
      replayAbortRef.current.abort();
      replayAbortRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      setRunning(false);
    }
    resetAnalysis();
    setSelectedWaferId(nextWaferId);
    onContextChange?.({ lotId: selectedLot, waferId: nextWaferId });
  };

  const handleQuickDemo = (demo) => {
    if (running) return;
    if (contextAbortRef.current) {
      contextAbortRef.current.abort();
      contextAbortRef.current = null;
    }
    if (replayAbortRef.current) {
      replayAbortRef.current.abort();
      replayAbortRef.current = null;
    }
    pendingWaferRef.current = demo.waferId;
    if (selectedWaferId === demo.waferId && waferDetail?.lot_id === "CUSTOM_UPLOAD") {
      setWaferReloadTick((t) => t + 1);
    }
    setSelectedLot(demo.lotId);
    setSelectedWaferId(demo.waferId);
    setForceDeep(false);
    onContextChange?.({ lotId: demo.lotId, waferId: demo.waferId });
    runStreamAnalysis({ wafer_id: demo.waferId, force_deep: false });
  };

  const handleCsvUpload = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      resetAnalysis();
      setErrorMsg("CSV 文件大小超过 2MB 限制，请精简后重试。");
      e.target.value = "";
      return;
    }
    const uploadedWaferId = file.name.replace(/\.csv$/i, "") || "CUSTOM-WAFER";
    const reader = new FileReader();
    reader.onload = () => {
      const csvText = String(reader.result || "");
      const parsed = parseWaferCsvLocal(csvText);
      runStreamAnalysis({
        csv_text: csvText,
        wafer_id: uploadedWaferId,
        lot_id: "CUSTOM_UPLOAD",
        force_deep: forceDeep,
      });
      if (parsed) {
        setWaferDetail({
          wafer_id: uploadedWaferId,
          lot_id: "CUSTOM_UPLOAD",
          product_code: "CSV 上传",
          yield_pct: parsed.yieldPct,
          wafer_map: parsed.waferMap,
        });
      }
    };
    reader.readAsText(file);
    e.target.value = "";
  };

  const handleYmsFollowup = async () => {
    const targetAnalysisId = doneData?.analysis_id ? String(doneData.analysis_id) : "";
    const q = ymsFollowupInput.trim();
    if (ymsFollowupBusy || !targetAnalysisId || !q) return;
    if (followupAbortRef.current) followupAbortRef.current.abort();
    const ctrl = new AbortController();
    followupAbortRef.current = ctrl;
    const seq = ++followupSeqRef.current;
    setYmsFollowupBusy(true);
    try {
      const history = ymsFollowups.slice(-5).flatMap((turn) => [
        { role: "user", content: turn.q },
        { role: "assistant", content: turn.a },
      ]);
      const r = await fetch(ymsApiUrl(`api/yms/analyses/${encodeURIComponent(targetAnalysisId)}/followup`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, history }),
        signal: ctrl.signal,
      });
      if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) return;
      if (!r.ok) {
        const msg = await readHttpError(r);
        if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) return;
        throw new Error(msg);
      }
      const d = await r.json().catch(() => ({}));
      if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) return;
      setYmsFollowups((prev) => [...prev, { q, a: d.answer || "暂无回复内容。" }]);
      setYmsFollowupInput("");
    } catch (e) {
      if (e?.name === "AbortError" || followupSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) {
        return;
      }
      setErrorMsg(`追问失败: ${e.message}`);
    } finally {
      if (followupAbortRef.current === ctrl) followupAbortRef.current = null;
      if (followupSeqRef.current === seq) setYmsFollowupBusy(false);
    }
  };

  const handleReview = async (decision) => {
    const targetAnalysisId = doneData?.analysis_id ? String(doneData.analysis_id) : "";
    if (reviewBusy || !targetAnalysisId) return;
    if (reviewAbortRef.current) reviewAbortRef.current.abort();
    const ctrl = new AbortController();
    reviewAbortRef.current = ctrl;
    const seq = ++reviewSeqRef.current;
    setReviewBusy(true);
    try {
      const resp = await fetch(ymsApiUrl(`api/yms/analyses/${encodeURIComponent(targetAnalysisId)}/review`), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({
          decision,
          rejection_reason: decision === "rejected" ? rejectReason : null,
        }),
        signal: ctrl.signal,
      });
      if (reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) return;
      if (!resp.ok) {
        const msg = await readHttpError(resp);
        if (reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) return;
        setErrorMsg(`人工复核提交失败: ${msg}`);
        return;
      }
      setReviewStatus(decision);
      setShowRejectBox(false);
    } catch (e) {
      if (e?.name === "AbortError" || reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== targetAnalysisId) {
        return;
      }
      setErrorMsg(`人工复核提交失败: ${e.message}`);
    } finally {
      if (reviewAbortRef.current === ctrl) reviewAbortRef.current = null;
      if (reviewSeqRef.current === seq) setReviewBusy(false);
    }
  };

  const handleJumpSuspectFdc = async (suspect) => {
    const chamber = suspect?.tool_id && suspect?.chamber_id ? `${suspect.tool_id}:${suspect.chamber_id}` : "";
    try {
      const params = new URLSearchParams({
        step_id: suspect.step_id || "ETCH_MAIN",
        tool_id: suspect.tool_id || "ETCH-03",
        chamber_id: suspect.chamber_id || "CH-B",
      });
      const r = await fetch(ymsApiUrl(`api/hub/fdc/diagnostics?${params.toString()}`));
      const d = r.ok ? await r.json() : null;
      onJumpToFdc?.({
        fdcWaferId: d?.fdc_wafer_id || (suspect.tool_id === "ETCH-02" ? "l2901" : "l2918"),
        chamber,
      });
    } catch {
      onJumpToFdc?.({ fdcWaferId: "l2918", chamber });
    }
  };

  const report = doneData?.report;
  const routeInfo = doneData ? ROUTE_BADGE[doneData.vision_route] || ROUTE_BADGE.onnx_only : null;
  const onnxEntries = Object.entries(classifyData?.probabilities || {});
  const topHyp = report?.root_cause_hypotheses?.[0] || null;
  const topChamberKey =
    topHyp?.tool_id && topHyp?.chamber_id ? `${topHyp.tool_id}:${topHyp.chamber_id}` : activeContext?.chamber || "";
  const hasReport = Boolean(report);
  const isSupervisorApproved = Boolean(
    activeContext?.matchesIncident && activeContext?.hitlStatus === "approved"
  );
  const isPendingReview = Boolean(
    hasReport &&
      !isSupervisorApproved &&
      reviewStatus !== "fast_pass" &&
      reviewStatus !== "confirmed" &&
      reviewStatus !== "rejected"
  );

  useEffect(() => {
    if (!reviewSpotlightTick || !reviewPanelRef.current) return;
    reviewPanelRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    setReviewPulse(true);
    const timer = setTimeout(() => setReviewPulse(false), 1800);
    return () => clearTimeout(timer);
  }, [reviewSpotlightTick]);

  const handleStartCurrentYms = () => {
    if (!selectedWaferId || running) return;
    if (waferDetail?.lot_id === "CUSTOM_UPLOAD") setWaferReloadTick((t) => t + 1);
    runStreamAnalysis({ wafer_id: selectedWaferId, force_deep: forceDeep });
  };

  const handleEscalateCurrentYms = () => {
    onEscalateToSupervisor?.({
      lotId: doneData?.lot_id || selectedLot,
      waferId: doneData?.wafer_id || selectedWaferId,
      chamber: topChamberKey || undefined,
      pattern: report?.defect_pattern || undefined,
      from: "yms",
    });
  };

  const ymsNextActionGuide = useMemo(() => {
    if (running) {
      return {
        tone: "bg-sky-50/90 dark:bg-sky-950/35 border-sky-200 dark:border-sky-500/40 text-sky-950 dark:text-sky-100",
        stepTag: "第 2 步 · 正在归因",
        stepTagCls: "bg-sky-600 text-white",
        text: `YMS 专家正在执行视觉初筛、共性检验与跨系统核验：${stageMsg || "请稍候..."}`,
        ctaLabel: null,
        ctaAction: null,
      };
    }
    if (isSupervisorApproved) {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/35 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
        stepTag: "已随总控签发闭环",
        stepTagCls: "bg-emerald-600 text-white",
        text: `当前批次 ${selectedLot || "--"} 所属工单已在总控仲裁签发闭环，无需在此重复审批；可随时查看晶圆图、8D 明细或按需单独沉淀 YMS 案例。`,
        ctaLabel: "返回总控查看工单 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/50 text-indigo-700 dark:text-indigo-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50",
        ctaAction: "escalate",
      };
    }
    if (!report) {
      const targetWafer = selectedWaferId || "待选晶圆";
      return {
        tone: "bg-indigo-50/85 dark:bg-indigo-950/30 border-indigo-200 dark:border-indigo-500/40 text-indigo-950 dark:text-indigo-100",
        stepTag: "第 1 步 · 选片并归因",
        stepTagCls: "bg-indigo-600 text-white",
        text: `已加载 ${selectedLot || "当前批次"} / ${targetWafer} 晶圆热力图。下一步：点击「开始归因」或下方快捷场景定位嫌疑腔室，也可上传自有 CSV。`,
        ctaLabel: selectedWaferId ? "开始归因 ▸" : null,
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/60 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 text-indigo-700 dark:text-indigo-200",
        ctaAction: selectedWaferId ? "start" : null,
      };
    }
    if (reviewStatus === "fast_pass") {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/40 text-emerald-950 dark:text-emerald-100",
        stepTag: "已完成 · 0-Token 放行",
        stepTagCls: "bg-emerald-600 text-white",
        text: "该片晶圆良率正常，ONNX 小模型已毫秒级放行且零 Token 消耗。下一步：可切换「边缘环异常」体验 YMS + FDC 联合归因。",
        ctaLabel: "体验边缘环异常 ▸",
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/60 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 text-indigo-700 dark:text-indigo-200",
        ctaAction: "demo_edge_ring",
      };
    }
    if (reviewStatus === "confirmed") {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/35 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
        stepTag: "已沉淀 · 可升级总控",
        stepTagCls: "bg-emerald-600 text-white",
        text: `结论已确认并沉淀至 YMS 案例库${topChamberKey ? `（锁定 ${topChamberKey}）` : ""}。下一步：一键送入总控计算全厂爆炸半径与 6 腔室重排。`,
        ctaLabel: "送入总控仲裁排程 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/60 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 text-indigo-700 dark:text-indigo-200",
        ctaAction: "escalate",
      };
    }
    if (reviewStatus === "rejected") {
      return {
        tone: "bg-rose-50/90 dark:bg-rose-950/35 border-rose-300 dark:border-rose-500/45 text-rose-950 dark:text-rose-100",
        stepTag: "已驳回 · 已记录纠偏",
        stepTagCls: "bg-rose-600 text-white",
        text: "本次归因已标记驳回并记录偏差原因。下一步：可前往「知识与案例」治理中心核验历史纠偏记录，或切换其他晶圆。",
        ctaLabel: "前往知识与案例中心 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-rose-400 dark:border-rose-500/60 hover:bg-rose-50 dark:hover:bg-rose-950/50 text-rose-700 dark:text-rose-200",
        ctaAction: "open_knowledge",
      };
    }
    return {
      tone: "bg-emerald-50/85 dark:bg-emerald-950/30 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
      stepTag: "第 3 步 · 复核沉淀或送总控",
      stepTagCls: "bg-emerald-600 text-white",
      text: `已锁定「${formatDefectPatternLabel(report.defect_pattern)}」${topChamberKey ? `，首要嫌疑腔室 ${topChamberKey}` : ""}。下一步：核对核心结论后在底部 ③「确认并沉淀案例」，或直接送入总控仲裁排程。`,
      ctaLabel: "定位复核区 ↓",
      ctaCls: "bg-white dark:bg-slate-900 border border-emerald-400 dark:border-emerald-500/60 hover:bg-emerald-50 dark:hover:bg-emerald-950/50 text-emerald-700 dark:text-emerald-200",
      ctaAction: "spotlight_review",
    };
  }, [running, stageMsg, report, reviewStatus, selectedLot, selectedWaferId, topChamberKey, isSupervisorApproved]);

  const handleYmsGuideCta = () => {
    switch (ymsNextActionGuide.ctaAction) {
      case "start":
        handleStartCurrentYms();
        break;
      case "demo_edge_ring":
        handleQuickDemo(QUICK_DEMOS[0]);
        break;
      case "escalate":
        handleEscalateCurrentYms();
        break;
      case "open_knowledge":
        onOpenKnowledge?.("yms");
        break;
      case "spotlight_review":
        setReviewSpotlightTick((t) => t + 1);
        break;
      default:
        break;
    }
  };

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {/* Slim Action & Demo Toolbar (NO duplicate platform header or sub-tabs) */}
      <div className="border-b border-slate-200 dark:border-slate-800/80 bg-white dark:bg-slate-900/70 px-4 py-2 flex flex-wrap items-center gap-2.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <label htmlFor="yms-lot-select" className="text-xs font-medium text-slate-600 dark:text-slate-400 shrink-0">
            批次
          </label>
          <select
            id="yms-lot-select"
            value={selectedLot}
            onChange={(e) => handleLotChange(e.target.value)}
            className="max-w-[205px] sm:max-w-[230px] bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          >
            {lots.map((l) => (
              <option key={l.lot_id} value={l.lot_id}>
                {l.lot_id} · 均良率 {l.avg_yield_pct}% ({l.abnormal_wafers}/{l.wafer_count} 异常)
              </option>
            ))}
          </select>
        </div>

        <div className="flex items-center gap-1.5 min-w-0">
          <label htmlFor="yms-wafer-select" className="text-xs font-medium text-slate-600 dark:text-slate-400 shrink-0">
            晶圆
          </label>
          <select
            id="yms-wafer-select"
            value={selectedWaferId}
            onChange={(e) => handleWaferChange(e.target.value)}
            className="max-w-[205px] sm:max-w-[220px] bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          >
            {wafers.map((w) => {
              const lotUpper = String(selectedLot || w.lot_id || "").toUpperCase();
              const patRaw = String(w.true_pattern || "").trim();
              const patLower = patRaw.toLowerCase();
              const isBlindSimWafer =
                lotUpper.startsWith("LOT-SIM-") ||
                lotUpper.startsWith("SIM-") ||
                patLower === "blind_sealed" ||
                patLower === "hidden";
              const patternDisplay = isBlindSimWafer
                ? "待识别（盲测封口）"
                : `${patRaw ? formatDefectPatternLabel(patRaw) : "待识别"}${w.is_composite ? " [复合]" : ""}`;
              return (
                <option key={w.wafer_id} value={w.wafer_id}>
                  {w.wafer_id} · {w.yield_pct}% · {patternDisplay}
                </option>
              );
            })}
          </select>
        </div>

        <label className="flex items-center gap-1 text-xs text-slate-700 dark:text-slate-300 cursor-pointer">
          <input
            type="checkbox"
            checked={forceDeep}
            onChange={(e) => setForceDeep(e.target.checked)}
            className="rounded accent-indigo-600"
          />
          强制深度
        </label>

        {running ? (
          <button
            type="button"
            onClick={cancelYmsStream}
            className="px-3 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold flex items-center gap-1.5 shadow-sm"
          >
            <Square className="w-3 h-3" />
            中止分析
          </button>
        ) : (
          <button
            type="button"
            onClick={handleStartCurrentYms}
            disabled={!selectedWaferId}
            className={`px-3 py-1 rounded-lg disabled:opacity-50 text-xs font-semibold flex items-center gap-1.5 transition ${
              hasReport
                ? "bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-slate-800 dark:text-slate-200"
                : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
            }`}
          >
            <Play className="w-3.5 h-3.5" />
            {hasReport ? "重新归因" : "开始归因"}
          </button>
        )}

        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          disabled={running}
          className="px-2.5 py-1 rounded-lg bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200 flex items-center gap-1"
        >
          <Upload className="w-3.5 h-3.5" />
          上传 CSV
        </button>
        <button
          type="button"
          onClick={() => {
            if (!waferDetail?.wafer_map) return;
            const csv = waferDetail.wafer_map.map((row) => row.join(",")).join("\n");
            const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
            const url = URL.createObjectURL(blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = `${waferDetail.wafer_id || "sample_wafer"}_map.csv`;
            a.click();
            URL.revokeObjectURL(url);
          }}
          disabled={!waferDetail?.wafer_map}
          className="px-2.5 py-1 rounded-lg bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-600 dark:text-slate-300 flex items-center gap-1"
        >
          <Download className="w-3.5 h-3.5" />
          导出样例
        </button>
        <button
          type="button"
          onClick={loadYmsCatalog}
          disabled={lotsLoading || running}
          className="px-2.5 py-1 rounded-lg bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200 flex items-center gap-1"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${lotsLoading ? "animate-spin" : ""}`} />
          刷新
        </button>
        <input ref={fileInputRef} type="file" accept=".csv" onChange={handleCsvUpload} className="hidden" />

        <div className="flex flex-wrap items-center gap-1.5 xl:ml-auto">
          <span className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
            <Zap className="w-3.5 h-3.5 text-amber-500" />
            快测：
          </span>
          {QUICK_DEMOS.map((demo) => (
            <button
              type="button"
              key={demo.waferId}
              onClick={() => handleQuickDemo(demo)}
              disabled={running}
              title={demo.desc}
              className={`px-2.5 py-0.5 rounded-full border text-[11px] font-medium transition disabled:opacity-50 ${demo.accent}`}
            >
              {demo.label}
            </button>
          ))}
        </div>
      </div>

      {/* Dynamic Next-Action Guidance Strip (UX-First Redline #2) */}
      <div className="px-4 pt-3 max-w-[1680px] w-full mx-auto">
        <div
          aria-live="polite"
          className={`px-3 py-2 rounded-xl border text-xs flex flex-wrap items-center justify-between gap-2 transition-colors ${ymsNextActionGuide.tone}`}
        >
          <div className="flex flex-wrap items-center gap-2 min-w-0 flex-1">
            <span className={`px-2 py-0.5 rounded text-[10px] font-bold shrink-0 ${ymsNextActionGuide.stepTagCls}`}>
              {ymsNextActionGuide.stepTag}
            </span>
            <span className="text-[11px] sm:text-xs font-medium leading-snug break-words">
              {ymsNextActionGuide.text}
            </span>
          </div>
          {ymsNextActionGuide.ctaLabel && ymsNextActionGuide.ctaAction && (
            <button
              type="button"
              disabled={running}
              onClick={handleYmsGuideCta}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-bold shadow-sm transition shrink-0 disabled:opacity-50 ${ymsNextActionGuide.ctaCls}`}
            >
              {ymsNextActionGuide.ctaLabel}
            </button>
          )}
        </div>
      </div>

      {/* Main 12-Col Specialist Canvas */}
      <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4 pt-3 max-w-[1680px] w-full mx-auto">
        <section className="lg:col-span-5 flex flex-col gap-3.5">
          <div className="flex items-center justify-between gap-2 px-1">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-5 h-5 rounded-full bg-indigo-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
                1
              </span>
              <h2 className="text-xs font-bold text-slate-800 dark:text-slate-100 truncate">
                晶圆热力图与视觉初筛
              </h2>
            </div>
            {health && (
              <span className="text-[11px] text-slate-500 dark:text-slate-400 shrink-0">
                {health.onnx_ready ? "本地小模型在线" : "规则初筛"}
              </span>
            )}
          </div>

          <WaferMapCanvas
            waferMap={waferDetail?.wafer_map}
            title={waferDetail ? `${waferDetail.wafer_id} (${waferDetail.product_code})` : "晶圆热力图"}
            isDark={isDark}
          />

          <div className="grid grid-cols-3 gap-2.5">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">实测良率</div>
              <div className="text-xl font-bold text-emerald-600 dark:text-emerald-400 mt-0.5">
                {classifyData?.feature_summary?.yield_pct ?? waferDetail?.yield_pct ?? "--"}%
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">ONNX 耗时</div>
              <div className="text-xl font-bold text-sky-600 dark:text-sky-400 mt-0.5">
                {classifyData ? `${classifyData.inference_ms} ms` : "--"}
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500 dark:text-slate-400">ONNX Top-1</div>
              {classifyData ? (
                <div
                  title={`${formatDefectPatternLabel(classifyData.top1_label)} (${(classifyData.top1_prob * 100).toFixed(1)}%)`}
                  className="mt-0.5"
                >
                  <div className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100 leading-tight break-words">
                    {formatDefectPatternLabel(classifyData.top1_label)}
                  </div>
                  <div className="text-[11px] font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                    {(classifyData.top1_prob * 100).toFixed(1)}%
                  </div>
                </div>
              ) : (
                <div className="text-sm font-bold text-slate-900 dark:text-slate-100 mt-1">--</div>
              )}
            </div>
          </div>

          {vlmData && (
            <div className="bg-purple-50 dark:bg-purple-950/30 border border-purple-300 dark:border-purple-500/40 rounded-xl p-3.5 shadow-sm">
              <div className="flex items-center justify-between mb-1.5">
                <span className="text-xs font-semibold text-purple-800 dark:text-purple-200 flex items-center gap-1.5">
                  <Eye className="w-3.5 h-3.5" />
                  VLM 视觉复核 · {vlmData.evidence_id}
                </span>
                <span className="text-[11px] text-purple-700 dark:text-purple-300">{vlmData.latency_ms} ms</span>
              </div>
              <p className="text-xs text-slate-800 dark:text-slate-200 leading-relaxed">{vlmData.visual_observation}</p>
            </div>
          )}

          {commonalityData && (commonalityData.suspects || []).length > 0 && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm">
              <h3 className="text-xs font-semibold text-slate-800 dark:text-slate-200 mb-2 flex items-center gap-1.5">
                <Database className="w-3.5 h-3.5 text-amber-500" />
                MES 共性归因矩阵（{commonalityData.abnormal_wafers}/{commonalityData.total_wafers} 异常片）
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-xs text-left">
                  <thead className="text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
                    <tr>
                      <th className="py-1.5">ID</th>
                      <th>机台 / 腔室</th>
                      <th className="text-right">良率Δ</th>
                      <th className="text-right">p值</th>
                      <th className="text-right">FDC 联动</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
                    {commonalityData.suspects.map((s) => {
                      const hasFdc = DEFAULT_MAPPED_FDC_TOOLS.has(String(s.tool_id || "").trim().toUpperCase());
                      return (
                        <tr
                          key={s.evidence_id}
                          className={
                            s.is_significant
                              ? "bg-red-50 text-red-800 dark:bg-red-500/10 dark:text-red-200"
                              : "text-slate-700 dark:text-slate-300"
                          }
                        >
                          <td className="py-1.5 font-mono text-[11px]">{s.evidence_id}</td>
                          <td className="font-medium">
                            {s.tool_id} / <span className="font-bold">{s.chamber_id}</span>
                          </td>
                          <td className="text-right">{s.yield_delta_pct}%</td>
                          <td className="text-right font-mono">{s.p_value}</td>
                          <td className="text-right">
                            {hasFdc ? (
                              <button
                                type="button"
                                onClick={() => handleJumpSuspectFdc(s)}
                                className="px-1.5 py-0.5 rounded bg-sky-100 hover:bg-sky-200 text-sky-800 dark:bg-sky-500/20 dark:hover:bg-sky-500/35 dark:text-sky-200 text-[10px] font-semibold"
                              >
                                看波形 ↗
                              </button>
                            ) : (
                              <span className="text-[10px] text-slate-400">未接入</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {classifyData && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm">
              <div className="flex items-center justify-between gap-2">
                <button
                  type="button"
                  onClick={() => setShowOnnxDetail((v) => !v)}
                  aria-expanded={showOnnxDetail}
                  className="text-xs font-semibold text-slate-700 dark:text-slate-200 flex items-center gap-1.5 text-left"
                >
                  {showOnnxDetail ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                  <Activity className="w-3.5 h-3.5 text-sky-500" />
                  ONNX 9 类概率分布明细（Top-1: {formatDefectPatternLabel(classifyData.top1_label)} {(classifyData.top1_prob * 100).toFixed(1)}%）
                </button>
                {showOnnxDetail && (
                  <button
                    type="button"
                    onClick={() => setShowAllOnnx((v) => !v)}
                    className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline shrink-0"
                  >
                    {showAllOnnx ? "仅看 Top-5" : "展开全部 9 类"}
                  </button>
                )}
              </div>
              {showOnnxDetail && (
                <div className="space-y-1.5 mt-2.5 pt-2 border-t border-slate-200 dark:border-slate-800">
                  {(showAllOnnx ? onnxEntries : onnxEntries.slice(0, 5)).map(([cls, prob]) => (
                    <div key={cls} className="flex items-center gap-2 text-xs">
                      <span
                        title={formatDefectPatternLabel(cls)}
                        className="w-36 sm:w-40 text-slate-700 dark:text-slate-300 truncate font-medium"
                      >
                        {formatDefectPatternLabel(cls)}
                      </span>
                      <div className="flex-1 bg-slate-200 dark:bg-slate-800 rounded-full h-2 overflow-hidden">
                        <div className="bg-indigo-500 h-2 rounded-full" style={{ width: `${Math.max(2, prob * 100)}%` }} />
                      </div>
                      <span className="w-12 text-right text-slate-600 dark:text-slate-400">{(prob * 100).toFixed(1)}%</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>

        <section className="lg:col-span-7 flex flex-col gap-3.5">
          <div className="flex items-center justify-between gap-2 px-1">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-5 h-5 rounded-full bg-indigo-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
                2
              </span>
              <h2 className="text-xs font-bold text-slate-800 dark:text-slate-100 truncate">
                核心归因结论、8D 处置与跨系统联动
              </h2>
            </div>
            {report && (
              <span className="text-[11px] text-slate-500 dark:text-slate-400 shrink-0">
                结论置顶 · 轨迹按需展开
              </span>
            )}
          </div>

          {errorMsg && (
            <div
              role="alert"
              className="bg-red-50 dark:bg-red-950/60 border border-red-300 dark:border-red-500/50 rounded-xl p-3 text-xs text-red-700 dark:text-red-200 flex flex-wrap items-center justify-between gap-2"
            >
              <span className="min-w-0 flex-1 break-words">{errorMsg}</span>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  onClick={loadYmsCatalog}
                  disabled={lotsLoading}
                  className="px-2.5 py-1 rounded-lg border border-red-300 dark:border-red-500/50 bg-white dark:bg-red-950/60 hover:bg-red-100 dark:hover:bg-red-900/60 disabled:opacity-50 text-red-700 dark:text-red-200 font-semibold inline-flex items-center gap-1 transition"
                >
                  <RefreshCw className={`w-3 h-3 ${lotsLoading ? "animate-spin" : ""}`} />
                  重试连接
                </button>
                <button
                  type="button"
                  onClick={() => setErrorMsg("")}
                  className="px-2 py-1 rounded-lg text-red-600/80 dark:text-red-300/80 hover:bg-red-100/70 dark:hover:bg-red-900/40"
                >
                  关闭
                </button>
              </div>
            </div>
          )}

          {stageMsg && (
            <div
              role="status"
              className="bg-indigo-50 dark:bg-indigo-950/50 border border-indigo-300 dark:border-indigo-500/40 rounded-xl p-3 text-xs text-indigo-800 dark:text-indigo-200 flex items-center gap-2 animate-pulse font-medium"
            >
              <Sparkles className="w-4 h-4 shrink-0" />
              {stageMsg}
            </div>
          )}

          {report ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 sm:p-4 flex flex-col gap-3 shadow-sm">
              {/* Conclusion-First Hero Verdict Block */}
              <div className="rounded-xl border border-indigo-200/80 dark:border-indigo-500/35 bg-gradient-to-br from-indigo-50/70 via-white to-slate-50 dark:from-indigo-950/30 dark:via-slate-900 dark:to-slate-950 p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                    <span className="text-[11px] font-bold text-indigo-700 dark:text-indigo-300 shrink-0">
                      核心归因结论
                    </span>
                    <span className={`text-[11px] px-2 py-0.5 rounded-full border font-semibold shrink-0 ${SEVERITY_BADGE[report.severity] || SEVERITY_BADGE.medium}`}>
                      {SEVERITY_ZH[report.severity] || report.severity?.toUpperCase()}
                    </span>
                    <span className="text-sm font-bold text-slate-900 dark:text-slate-100 truncate">
                      {formatDefectPatternLabel(report.defect_pattern)}
                      {report.is_composite ? "（复合）" : ""}
                    </span>
                    {routeInfo && (
                      <span className={`text-[10px] px-1.5 py-0.5 rounded border font-medium shrink-0 ${routeInfo.cls}`}>
                        {routeInfo.text}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    <button
                      type="button"
                      onClick={handleEscalateCurrentYms}
                      className={`px-2.5 py-1 rounded-lg text-[11px] flex items-center gap-1 font-semibold transition ${
                        isPendingReview
                          ? "bg-indigo-50 dark:bg-indigo-500/15 hover:bg-indigo-100 dark:hover:bg-indigo-500/25 border border-indigo-300 dark:border-indigo-500/40 text-indigo-700 dark:text-indigo-200"
                          : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
                      }`}
                    >
                      <span>送入总控排程</span>
                      <ArrowUpRight className="w-3 h-3" />
                    </button>
                    <a
                      href={ymsApiUrl(`api/yms/analyses/${doneData.analysis_id}/report.md`)}
                      target="_blank"
                      rel="noreferrer"
                      className="px-2 py-1 rounded-lg bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-[11px] text-slate-700 dark:text-slate-200 flex items-center gap-1 font-medium"
                    >
                      <Download className="w-3 h-3" />
                      导出 8D
                    </a>
                  </div>
                </div>

                {topHyp && (
                  <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-lg bg-amber-50/90 dark:bg-amber-950/30 border border-amber-200/90 dark:border-amber-500/35 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[11px] font-semibold text-amber-800 dark:text-amber-200">首要嫌疑腔室</span>
                      <span className="font-mono font-bold text-slate-900 dark:text-slate-100">
                        {topHyp.step_id} / {topHyp.tool_id} / {topHyp.chamber_id}
                      </span>
                    </div>
                    {DEFAULT_MAPPED_FDC_TOOLS.has(String(topHyp.tool_id || "").trim().toUpperCase()) && (
                      <button
                        type="button"
                        onClick={() => handleJumpSuspectFdc(topHyp)}
                        className="px-2.5 py-1 rounded-md bg-sky-50 hover:bg-sky-100 text-sky-800 border border-sky-300 dark:bg-sky-500/15 dark:hover:bg-sky-500/30 dark:text-sky-200 dark:border-sky-500/40 text-[11px] font-semibold flex items-center gap-1 transition"
                      >
                        <Link2 className="w-3 h-3" />
                        直达 FDC 核验波形 ↗
                      </button>
                    )}
                  </div>
                )}

                {(() => {
                  const brief = buildYmsExecutiveBrief({
                    report,
                    waferMap: {
                      yield_pct: classifyData?.feature_summary?.yield_pct ?? waferDetail?.yield_pct ?? null,
                    },
                    commonality: doneData?.commonality || [],
                    reviewStatus,
                  });
                  if (!brief) {
                    return (
                      <p className="text-sm text-slate-800 dark:text-slate-200 leading-relaxed">
                        {sanitizeEngineeringTerms(report.executive_summary)}
                      </p>
                    );
                  }
                  const tagStyles = {
                    amber: "bg-amber-100 text-amber-900 dark:bg-amber-500/25 dark:text-amber-200",
                    sky: "bg-sky-100 text-sky-900 dark:bg-sky-500/25 dark:text-sky-200",
                    indigo: "bg-indigo-100 text-indigo-900 dark:bg-indigo-500/25 dark:text-indigo-200",
                    emerald: "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/25 dark:text-emerald-200",
                  };
                  return (
                    <div className="grid grid-cols-1 gap-1.5 text-xs text-slate-800 dark:text-slate-100 pt-0.5">
                      {brief.steps.map((st) => (
                        <div key={st.key} className="flex items-start gap-2">
                          <span
                            className={`px-1.5 py-0.5 rounded text-[10px] font-bold shrink-0 ${
                              tagStyles[st.tagTone] || tagStyles.indigo
                            }`}
                          >
                            {st.tag}
                          </span>
                          <span className="leading-relaxed break-words">
                            {st.parts.map((seg, idx) =>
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
                  );
                })()}
              </div>

              {report.eight_d_draft && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                  <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3">
                    <div className="font-semibold text-slate-800 dark:text-slate-200 mb-1">D3 临时围堵措施</div>
                    <ul className="list-disc list-inside space-y-1 text-slate-700 dark:text-slate-300">
                      {(report.eight_d_draft.d3_containment || []).map((x, idx) => (
                        <li key={idx}>{sanitizeEngineeringTerms(x)}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3">
                    <div className="font-semibold text-slate-800 dark:text-slate-200 mb-1">D5 永久纠正措施</div>
                    <ul className="list-disc list-inside space-y-1 text-slate-700 dark:text-slate-300">
                      {(report.eight_d_draft.d5_corrective_actions || []).map((x, idx) => (
                        <li key={idx}>{sanitizeEngineeringTerms(x)}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}

              {((report.root_cause_hypotheses || []).length > 0 || report.executive_summary) && (
                <div className="rounded-lg border border-slate-200/90 dark:border-slate-800 bg-slate-50/50 dark:bg-slate-950/40 px-3 py-2 space-y-2">
                  <button
                    type="button"
                    onClick={() => setShowTechDetails((v) => !v)}
                    aria-expanded={showTechDetails}
                    className="w-full flex items-center justify-between gap-2 text-[11px] font-semibold text-slate-700 dark:text-slate-300 hover:text-indigo-600 dark:hover:text-indigo-300 transition"
                  >
                    <span className="inline-flex items-center gap-1.5">
                      {showTechDetails ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                      <span>
                        技术佐证明细（{(report.root_cause_hypotheses || []).length} 项跨系统统计、电性与保养依据）
                      </span>
                    </span>
                    <span className="text-indigo-600 dark:text-indigo-400 shrink-0">
                      {showTechDetails ? "收起明细" : "展开查看"}
                    </span>
                  </button>
                  {showTechDetails && (
                    <div className="space-y-2 pt-1 border-t border-slate-200/80 dark:border-slate-800">
                      {report.executive_summary && (
                        <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-relaxed bg-white/80 dark:bg-slate-900/70 rounded-md p-2 border border-slate-200/70 dark:border-slate-800">
                          <span className="font-semibold text-slate-800 dark:text-slate-200">完整归因摘要：</span>
                          {sanitizeEngineeringTerms(report.executive_summary)}
                        </p>
                      )}
                      {(report.root_cause_hypotheses || []).map((h, i) => (
                        <div key={i} className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="text-xs font-bold text-amber-700 dark:text-amber-300">
                              #{i + 1} {h.step_id} / {h.tool_id} / {h.chamber_id}
                            </span>
                            <div className="flex items-center gap-1.5">
                              {(h.evidence_ids || []).map((eid) => (
                                <span
                                  key={eid}
                                  className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-medium ${
                                    eid.startsWith("FDC-")
                                      ? "bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300"
                                      : "bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-300"
                                  }`}
                                >
                                  {eid}
                                </span>
                              ))}
                              {DEFAULT_MAPPED_FDC_TOOLS.has(String(h.tool_id || "").trim().toUpperCase()) && (
                                <button
                                  type="button"
                                  onClick={() => handleJumpSuspectFdc(h)}
                                  className="px-2 py-0.5 rounded-md bg-sky-100 hover:bg-sky-200 text-sky-800 dark:bg-sky-500/20 dark:hover:bg-sky-500/35 dark:text-sky-200 text-[11px] font-semibold flex items-center gap-1"
                                >
                                  <Link2 className="w-3 h-3" />
                                  看 FDC 波形
                                </button>
                              )}
                            </div>
                          </div>
                          <p className="text-xs text-slate-700 dark:text-slate-300 mt-1.5 leading-relaxed">
                            {sanitizeEngineeringTerms(h.rationale)}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* Progressive Disclosure for Evidence IDs & Token Telemetry (Redline #4) */}
              <div className="pt-2 border-t border-slate-200 dark:border-slate-800 text-[11px] text-slate-500 dark:text-slate-400">
                <button
                  type="button"
                  onClick={() => setShowEvidenceMeta((v) => !v)}
                  aria-expanded={showEvidenceMeta}
                  className="flex flex-wrap items-center justify-between gap-2 w-full text-left hover:text-slate-800 dark:hover:text-slate-200 transition"
                >
                  <span className="inline-flex items-center gap-1.5">
                    {showEvidenceMeta ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                    <ShieldCheck className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                    已校验 {(report.cited_evidence_ids || []).length} 条真实证据引用
                    {doneData?.usage?.total_latency_ms != null ? ` · 总耗时 ${doneData.usage.total_latency_ms} ms` : ""}
                  </span>
                  <span className="text-indigo-600 dark:text-indigo-400 font-medium">
                    {showEvidenceMeta ? "收起明细" : "展开引用与算力明细"}
                  </span>
                </button>
                {showEvidenceMeta && (
                  <div className="mt-2 p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1">
                      {(report.cited_evidence_ids || []).map((eid) => (
                        <span key={eid} className="px-1.5 py-0.5 rounded bg-slate-200/80 dark:bg-slate-800 text-slate-800 dark:text-slate-200 font-mono">
                          {eid}
                        </span>
                      ))}
                    </div>
                    {doneData?.usage && (
                      <span className="font-mono text-[10px]">
                        LLM {doneData.usage.llm_calls} 次 · VLM {doneData.usage.vlm_calls} 次 · Token {doneData.usage.total_tokens}
                      </span>
                    )}
                  </div>
                )}
              </div>

              {doneData?.analysis_id && reviewStatus !== "fast_pass" && (
                <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="text-xs font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1">
                    <MessageSquare className="w-3.5 h-3.5 text-indigo-500" />
                    基于当前证据链继续追问
                  </div>
                  {ymsFollowups.map((f, i) => (
                    <div key={i} className="text-xs bg-slate-50 dark:bg-slate-950 rounded-lg p-2.5 border border-slate-200 dark:border-slate-800 space-y-1">
                      <div className="font-semibold text-indigo-700 dark:text-indigo-300">问：{f.q}</div>
                      <div className="text-slate-700 dark:text-slate-300 whitespace-pre-wrap">
                        <InlineBoldText text={f.a} />
                      </div>
                    </div>
                  ))}
                  <div className="flex gap-2">
                    <input
                      value={ymsFollowupInput}
                      onChange={(e) => setYmsFollowupInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing && !ymsFollowupBusy) {
                          e.preventDefault();
                          handleYmsFollowup();
                        }
                      }}
                      placeholder="例如：更换聚焦环前能否先临时调整边缘工艺参数过渡？"
                      className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs text-slate-900 dark:text-slate-100"
                    />
                    <button
                      type="button"
                      onClick={handleYmsFollowup}
                      disabled={ymsFollowupBusy || !ymsFollowupInput.trim()}
                      className="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-50 text-white text-xs font-medium"
                    >
                      {ymsFollowupBusy ? "追问中..." : "追问"}
                    </button>
                  </div>
                </div>
              )}

              {/* Step 3: Dedicated Review & Case Flywheel Closure Panel */}
              {reviewStatus !== "fast_pass" && (
                <div
                  id="yms-review-panel"
                  ref={reviewPanelRef}
                  className={`pt-3.5 mt-1 border-t border-slate-200 dark:border-slate-800 rounded-xl p-3.5 transition-all ${
                    isPendingReview
                      ? "bg-emerald-50/70 dark:bg-emerald-950/25 border border-emerald-200 dark:border-emerald-500/40"
                      : "bg-slate-50 dark:bg-slate-950/70 border border-slate-200 dark:border-slate-800"
                  } ${reviewPulse ? "ring-2 ring-emerald-500 ring-offset-2 dark:ring-offset-slate-900" : ""}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700 dark:text-slate-300">
                      <span className="w-5 h-5 rounded-full bg-emerald-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
                        3
                      </span>
                      <span className="font-bold text-slate-900 dark:text-slate-100">人工复核与案例沉淀</span>
                      <span
                        className={`px-2 py-0.5 rounded-full border text-[11px] font-semibold ${
                          isSupervisorApproved && reviewStatus !== "confirmed" && reviewStatus !== "rejected"
                            ? "bg-emerald-100 dark:bg-emerald-500/20 border-emerald-300 dark:border-emerald-500/40 text-emerald-800 dark:text-emerald-200"
                            : "bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-700 text-indigo-700 dark:text-indigo-300"
                        }`}
                      >
                        {isSupervisorApproved && reviewStatus !== "confirmed" && reviewStatus !== "rejected"
                          ? "已随总控签发闭环（无需重复审批）"
                          : REVIEW_STATUS_ZH[reviewStatus] || reviewStatus}
                      </span>
                      <button
                        type="button"
                        onClick={() => onOpenKnowledge?.("yms")}
                        className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline"
                      >
                        前往知识与案例中心治理 ↗
                      </button>
                    </div>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => handleReview("confirmed")}
                        disabled={reviewBusy || reviewStatus === "confirmed"}
                        className="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-semibold flex items-center gap-1 shadow-sm"
                      >
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        {reviewBusy ? "提交中..." : "确认并沉淀案例"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowRejectBox((v) => !v)}
                        disabled={reviewBusy || reviewStatus === "rejected"}
                        className="px-3 py-1.5 rounded-lg bg-white dark:bg-slate-800 hover:bg-red-50 dark:hover:bg-red-900/60 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200 flex items-center gap-1"
                      >
                        <XCircle className="w-3.5 h-3.5" />
                        驳回
                      </button>
                    </div>
                  </div>
                  {showRejectBox && (
                    <div className="w-full mt-2.5 pt-2.5 border-t border-slate-200/80 dark:border-slate-800 flex flex-wrap items-center gap-2">
                      <select
                        value={rejectReason}
                        onChange={(e) => setRejectReason(e.target.value)}
                        className="bg-white dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1 text-xs"
                      >
                        <option value="视觉误判">视觉误判</option>
                        <option value="共性归因偏差">共性归因偏差</option>
                        <option value="SQL下钻逻辑偏差">SQL下钻逻辑偏差</option>
                        <option value="工艺建议不准确">工艺建议不准确</option>
                      </select>
                      <button
                        type="button"
                        disabled={reviewBusy}
                        onClick={() => handleReview("rejected")}
                        className="px-3 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold"
                      >
                        提交驳回标注
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : !running ? (
            <div className="bg-white dark:bg-slate-900/70 border border-dashed border-slate-300 dark:border-slate-800 rounded-xl p-6 space-y-4 shadow-sm">
              <div className="space-y-1">
                <div className="text-sm font-bold text-slate-900 dark:text-slate-100">
                  3 步完成单晶圆良率归因与跨系统联动
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                  左侧已加载当前晶圆图，可直接点击「开始归因」、上传自有 CSV，或任选下方典型工业场景一键体验：
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">① 选晶圆 / 传图</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">ONNX 小模型毫秒初筛缺陷图谱，正常片 0-Token 自动放行</div>
                </div>
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">② 锁定嫌疑腔室</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">Fisher 共性检验 + SQL 下钻 + 跨服务拉取 FDC 波形佐证</div>
                </div>
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">③ 沉淀或送总控</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">人工确认沉淀案例库，或一键送总控算爆炸半径与重排</div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                {QUICK_DEMOS.map((demo) => (
                  <button
                    type="button"
                    key={`empty-${demo.waferId}`}
                    onClick={() => handleQuickDemo(demo)}
                    disabled={running}
                    className={`px-3 py-1.5 rounded-lg border text-xs font-semibold transition disabled:opacity-50 ${demo.accent}`}
                  >
                    {demo.label}
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          {/* Progressive Disclosure: Collapse verbose SQL & Tool Call Traces by Default (Redline #1 & #4) */}
          {(toolCalls.length > 0 || verifyEvents.length > 0) && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm">
              <button
                type="button"
                onClick={() => setShowToolTrace((v) => !v)}
                aria-expanded={showToolTrace}
                className="w-full flex items-center justify-between gap-2 text-left"
              >
                <span className="text-xs font-semibold text-slate-800 dark:text-slate-200 flex items-center gap-1.5">
                  {showToolTrace ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                  <FileCode2 className="w-3.5 h-3.5 text-indigo-500" />
                  YMS Agent 推理与 SQL 工具轨迹（{toolCalls.length} 次调用）
                </span>
                <span className="text-[11px] font-medium text-indigo-600 dark:text-indigo-400 shrink-0">
                  {showToolTrace ? "收起轨迹" : "展开推理明细"}
                </span>
              </button>
              {showToolTrace && (
                <div className="space-y-2.5 max-h-[420px] overflow-y-auto pr-1 mt-3 pt-2.5 border-t border-slate-200 dark:border-slate-800">
                  {toolCalls.map((tc, idx) => (
                    <ToolCallCard key={idx} tc={tc} />
                  ))}
                  {verifyEvents.map((v, idx) => (
                    <div
                      key={`v-${idx}`}
                      className={`rounded-lg p-2.5 text-xs border ${
                        v.passed
                          ? "bg-emerald-50 border-emerald-300 text-emerald-800 dark:bg-emerald-950/30 dark:border-emerald-500/30 dark:text-emerald-300"
                          : "bg-amber-50 border-amber-300 text-amber-800 dark:bg-amber-950/30 dark:border-amber-500/30 dark:text-amber-200"
                      }`}
                    >
                      证据链校验：{v.passed ? "通过（Schema 与引用 ID 全部真实有效）" : `第 ${v.attempt} 次自修复：${(v.errors || []).join("; ")}`}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
