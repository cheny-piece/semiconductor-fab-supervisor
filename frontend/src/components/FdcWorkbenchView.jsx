import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Download,
  FileCode2,
  Layers,
  MessageSquare,
  Pin,
  Play,
  RefreshCw,
  Sparkles,
  Square,
  Upload,
  Waves,
  XCircle,
  Zap,
} from "lucide-react";
import { buildApproverHeaders, fdcApiUrl } from "../utils/apiBase.js";
import { InlineBoldText } from "../utils/formatText.jsx";
import { readHttpError } from "../utils/httpError.js";
import { formatSubsystemLabel, formatWaveformShapeLabel } from "../utils/labels.js";
import {
  buildFdcExecutiveBrief,
  formatToolActionName,
  sanitizeEngineeringTerms,
} from "../utils/specialistBrief.js";

const MODE_ZH = {
  react_agent: "ReAct 自主工具推理",
  agent: "Agent 自主推理",
  llm: "大模型推理",
  rule_fallback: "离线规则兜底",
  offline_fallback: "离线规则兜底",
  deterministic_fallback: "确定性规则兜底",
  fast_pass: "0-Token 快速放行",
  anomaly: "检出异常",
  normal: "运行正常",
  insufficient_evidence: "证据不足",
};

const FDC_PRESETS = [
  { label: "压力闭环 l2918", waferId: "l2918", q: "分析腔室压力闭环与节流阀异常根因", cls: "border-indigo-300 bg-indigo-50 text-indigo-800 hover:bg-indigo-100 dark:border-indigo-500/40 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/30 dark:text-indigo-200" },
  { label: "RF 异常 l3120", waferId: "l3120", q: "分析 RF 功率/匹配器与 RFM/OES 异常根因", cls: "border-purple-300 bg-purple-50 text-purple-800 hover:bg-purple-100 dark:border-purple-500/40 dark:bg-purple-500/15 dark:hover:bg-purple-500/30 dark:text-purple-200" },
  { label: "正常参考 l2901", waferId: "l2901", q: "确认该片晶圆是否健康正常", cls: "border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:hover:bg-emerald-500/30 dark:text-emerald-200" },
];

const QUESTION_PRESETS = [
  { label: "综合根因", text: "请结合多模态波形、PCA T²/SPE 与因果拓扑，定位上游根因部件并给出排障步骤。" },
  { label: "压力/节流阀", text: "重点排查腔室压力闭环、节流阀（Vat Valve）与气体流量耦合异常。" },
  { label: "RF/OES", text: "重点排查 RF 功率/匹配器电容与 RFM/OES 等离子体异常。" },
];

function fmtAxis(v, span) {
  const clean = Math.abs(v) < 1e-9 ? 0 : v;
  if (span < 5) return clean.toFixed(2);
  if (span < 50) return clean.toFixed(1);
  return clean.toFixed(0);
}

function sanitizeFdcTerms(raw) {
  return String(raw || "")
    .replace(/\bbottom_rf\b/gi, "底部射频子系统")
    .replace(/\btcp_rf\b/gi, "顶部射频子系统")
    .replace(/\bvacuum_pressure\b/gi, "真空压力子系统")
    .replace(/\bgas_mfc\b/gi, "气体流量子系统")
    .replace(/\brf_power\b/gi, "射频功率子系统")
    .replace(/\besc_he\b/gi, "背冷氦气子系统");
}

function parseFdcSseBuffer(rawBuffer, onEvent) {
  const normalized = rawBuffer.replace(/\r\n/g, "\n");
  const parts = normalized.split("\n\n");
  const remainder = parts.pop() || "";
  for (const p of parts) {
    if (!p.trim()) continue;
    const dataLines = [];
    for (const line of p.split("\n")) {
      if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim());
      }
    }
    if (!dataLines.length) continue;
    try {
      onEvent(JSON.parse(dataLines.join("\n")));
    } catch {
      // ignore malformed/partial JSON chunk
    }
  }
  return remainder;
}

function WaveformCard({ name, points, isDark, highlight, thresholdSigma = 5.5, channelAbsZ = null, isWaferAnomaly = true }) {
  if (!points || points.length < 2) return null;
  const sorted = [...points].sort((a, b) => Number(a.time || 0) - Number(b.time || 0));
  const W = 420;
  const H = 140;
  const pad = { l: 42, r: 10, t: 10, b: 20 };

  let peak = { idx: 0, val: 0, absZ: 0, sign: 1 };
  sorted.forEach((p, idx) => {
    const val = Number(p.value ?? 0);
    const ref = Number(p.ref ?? val);
    const std = Math.abs(Number(p.ref_std ?? 0));
    const z = std > 1e-6 ? (val - ref) / std : 0;
    const absZ = Math.abs(z);
    if (absZ >= peak.absZ) {
      peak = { idx, val, absZ, sign: z < 0 ? -1 : 1 };
    }
  });
  const effectiveAbsZ = channelAbsZ != null && Number.isFinite(Number(channelAbsZ)) ? Math.abs(Number(channelAbsZ)) : peak.absZ;
  const crossedThreshold = Boolean(isWaferAnomaly && effectiveAbsZ >= thresholdSigma);
  const isElevated = effectiveAbsZ >= 2.5;
  const showThresholdLine = crossedThreshold || isElevated;
  const lineColor = crossedThreshold ? "#ef4444" : isElevated ? "#f59e0b" : "#0ea5e9";

  const vals = [];
  sorted.forEach((p) => {
    const std = Math.abs(Number(p.ref_std ?? 0));
    vals.push(p.value, p.ref + 2 * std, p.ref - 2 * std);
    if (showThresholdLine && std > 1e-6) {
      vals.push(p.ref + peak.sign * thresholdSigma * std);
    }
  });
  let minY = Math.min(...vals);
  let maxY = Math.max(...vals);
  if (maxY - minY < 1e-6) {
    minY -= 1;
    maxY += 1;
  }
  const spanY = maxY - minY;

  const sx = (i) => pad.l + (i / (sorted.length - 1)) * (W - pad.l - pad.r);
  const sy = (v) => pad.t + ((maxY - v) / spanY) * (H - pad.t - pad.b);

  const upper = sorted.map((p, i) => `${sx(i).toFixed(1)},${sy(p.ref + 2 * (p.ref_std || 0)).toFixed(1)}`);
  const lower = [...sorted]
    .reverse()
    .map((p, ri) => `${sx(sorted.length - 1 - ri).toFixed(1)},${sy(p.ref - 2 * (p.ref_std || 0)).toFixed(1)}`);
  const bandPath = `M ${upper.join(" L ")} L ${lower.join(" L ")} Z`;
  const refPath = sorted.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(p.ref).toFixed(1)}`).join(" ");
  const threshPath = showThresholdLine
    ? sorted
        .map((p, i) => {
          const std = Math.abs(Number(p.ref_std ?? 0));
          return `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(p.ref + peak.sign * thresholdSigma * std).toFixed(1)}`;
        })
        .join(" ")
    : "";
  const valPath = sorted.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(p.value).toFixed(1)}`).join(" ");
  const threshColor = thresholdSigma < 5 ? "#f59e0b" : "#e11d48";
  const peakX = sx(peak.idx);
  const peakY = sy(peak.val);

  return (
    <div
      className={`bg-white dark:bg-slate-900 rounded-xl p-3 shadow-sm border transition ${
        highlight ? "border-indigo-500 ring-2 ring-indigo-500/20" : "border-slate-200 dark:border-slate-800"
      }`}
    >
      <div className="flex items-center justify-between gap-2 mb-1.5">
        <span className="text-xs font-bold font-mono text-slate-800 dark:text-slate-100 truncate">{name}</span>
        <span
          className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-bold shrink-0 ${
            crossedThreshold
              ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-200"
              : isElevated
              ? "bg-amber-100 text-amber-800 dark:bg-amber-500/20 dark:text-amber-200"
              : "bg-emerald-100/80 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-200"
          }`}
        >
          {crossedThreshold
            ? `已越 ${thresholdSigma}σ 线`
            : isElevated
            ? `偏离基线（未越 ${thresholdSigma}σ）`
            : "基线内平稳"}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-36">
        <rect
          x={pad.l}
          y={pad.t}
          width={W - pad.l - pad.r}
          height={H - pad.t - pad.b}
          fill={isDark ? "#020617" : "#f8fafc"}
          rx="4"
        />
        <path d={bandPath} fill={isDark ? "rgba(16,185,129,0.16)" : "rgba(16,185,129,0.18)"} />
        <path d={refPath} fill="none" stroke="#10b981" strokeWidth="1.3" strokeDasharray="4 3" />
        {showThresholdLine && (
          <path d={threshPath} fill="none" stroke={threshColor} strokeWidth="1.15" strokeDasharray="4 3" opacity="0.85" />
        )}
        <path d={valPath} fill="none" stroke={lineColor} strokeWidth="1.8" />
        {showThresholdLine && (
          <g>
            <circle cx={peakX} cy={peakY} r="5" fill={lineColor} opacity="0.22" />
            <circle cx={peakX} cy={peakY} r="2.8" fill={lineColor} stroke="#ffffff" strokeWidth="1.1" />
          </g>
        )}
        <text x={pad.l - 4} y={pad.t + 8} textAnchor="end" fontSize="9" fill={isDark ? "#94a3b8" : "#64748b"}>
          {fmtAxis(maxY, spanY)}
        </text>
        <text x={pad.l - 4} y={H - pad.b} textAnchor="end" fontSize="9" fill={isDark ? "#94a3b8" : "#64748b"}>
          {fmtAxis(minY, spanY)}
        </text>
        <text x={pad.l} y={H - 5} fontSize="9" fill={isDark ? "#94a3b8" : "#64748b"}>
          t={Number(sorted[0].time ?? 0).toFixed(0)}s
        </text>
        <text x={W - pad.r} y={H - 5} textAnchor="end" fontSize="9" fill={isDark ? "#94a3b8" : "#64748b"}>
          t={Number(sorted[sorted.length - 1].time ?? sorted.length).toFixed(0)}s
        </text>
      </svg>
      <div className="mt-1 flex items-center justify-between gap-2 text-[9px] text-slate-500 dark:text-slate-400">
        <span>绿带: ±2σ基线</span>
        <span>
          {showThresholdLine ? `虚线: ${thresholdSigma}σ告警线 · 亮点: 峰值` : "蓝线: 平稳实测曲线"}
        </span>
      </div>
    </div>
  );
}

export default function FdcWorkbenchView({
  isDark,
  active,
  activeContext,
  onContextChange,
  onEscalateToSupervisor,
  onOpenKnowledge,
}) {
  const [initialized, setInitialized] = useState(false);
  const [alarms, setAlarms] = useState([]);
  const [selectedWafer, setSelectedWafer] = useState("");
  const [detailReloadTick, setDetailReloadTick] = useState(0);
  const [detail, setDetail] = useState(null);
  const [extraChannel, setExtraChannel] = useState(null);
  const [selectedChannelVar, setSelectedChannelVar] = useState("");
  const [question, setQuestion] = useState(QUESTION_PRESETS[0].text);

  const [loading, setLoading] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [stageMsg, setStageMsg] = useState("");
  const [toolTrace, setToolTrace] = useState([]);
  const [analysisResult, setAnalysisResult] = useState(null);
  const [err, setErr] = useState("");

  const [followupInput, setFollowupInput] = useState("");
  const [followupBusy, setFollowupBusy] = useState(false);
  const [followups, setFollowups] = useState([]);
  const [reviewNote, setReviewNote] = useState("已核对波形与因果链，结论准确。");
  const [reviewMsg, setReviewMsg] = useState("");
  const [reviewMsgTone, setReviewMsgTone] = useState("success");
  const [reviewStatus, setReviewStatus] = useState("pending");
  const [reviewBusy, setReviewBusy] = useState(false);
  const [promoteBusy, setPromoteBusy] = useState(false);

  const [showAllWaveforms, setShowAllWaveforms] = useState(false);
  const [showMultimodalDetail, setShowMultimodalDetail] = useState(false);
  const [showToolTrace, setShowToolTrace] = useState(false);
  const [showEvidenceMeta, setShowEvidenceMeta] = useState(false);
  const [showDirectionBox, setShowDirectionBox] = useState(false);
  const [showTechDetails, setShowTechDetails] = useState(false);
  const [reviewSpotlightTick, setReviewSpotlightTick] = useState(0);
  const [reviewPulse, setReviewPulse] = useState(false);

  const fileInputRef = useRef(null);
  const reviewPanelRef = useRef(null);
  const alarmsAbortRef = useRef(null);
  const abortRef = useRef(null);
  const channelAbortRef = useRef(null);
  const uploadDetailAbortRef = useRef(null);
  const followupAbortRef = useRef(null);
  const followupSeqRef = useRef(0);
  const reviewAbortRef = useRef(null);
  const reviewSeqRef = useRef(0);
  const promoteAbortRef = useRef(null);
  const promoteSeqRef = useRef(0);
  const activeAnalysisIdRef = useRef("");
  const lastSyncedFdcRef = useRef("");
  const streamingWaferRef = useRef("");
  const lastLoadedWaferRef = useRef("");

  const abortActiveFdcStream = () => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
      streamingWaferRef.current = "";
      setStreaming(false);
      setStageMsg("");
    }
  };

  useEffect(() => {
    const aid = analysisResult?.id || analysisResult?.analysis_id;
    activeAnalysisIdRef.current = aid ? String(aid) : "";
  }, [analysisResult?.id, analysisResult?.analysis_id]);

  const invalidateFdcActions = () => {
    followupSeqRef.current += 1;
    reviewSeqRef.current += 1;
    promoteSeqRef.current += 1;
    if (followupAbortRef.current) {
      followupAbortRef.current.abort();
      followupAbortRef.current = null;
    }
    if (reviewAbortRef.current) {
      reviewAbortRef.current.abort();
      reviewAbortRef.current = null;
    }
    if (promoteAbortRef.current) {
      promoteAbortRef.current.abort();
      promoteAbortRef.current = null;
    }
    setFollowupBusy(false);
    setReviewBusy(false);
    setPromoteBusy(false);
  };

  const loadAlarms = ({ reloadDetail = false, targetWafer = "" } = {}) => {
    if (alarmsAbortRef.current) alarmsAbortRef.current.abort();
    const controller = new AbortController();
    alarmsAbortRef.current = controller;
    setLoading(true);
    setErr("");
    fetch(fdcApiUrl("api/alarms"), { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(await readHttpError(r));
        return r.json();
      })
      .then((list) => {
        if (alarmsAbortRef.current !== controller) return;
        const arr = Array.isArray(list) ? list : [];
        setAlarms(arr);
        const ctxW = String(targetWafer || activeContext?.fdcWaferId || "").trim();
        const currentIsDeletedSim =
          Boolean(selectedWafer) &&
          String(selectedWafer).toLowerCase().startsWith("sim_") &&
          !arr.some((a) => String(a.wafer_id || "").toLowerCase() === String(selectedWafer).toLowerCase());
        if (selectedWafer && !currentIsDeletedSim && (!targetWafer || selectedWafer === targetWafer)) {
          if (reloadDetail) setDetailReloadTick((t) => t + 1);
        } else if (ctxW) {
          setSelectedWafer(ctxW);
        } else if (arr.length) {
          setSelectedWafer(arr[0].wafer_id);
        }
      })
      .catch((e) => {
        if (e.name === "AbortError" || alarmsAbortRef.current !== controller) return;
        setErr(`无法连接 FDC 专家服务：${e.message}`);
      })
      .finally(() => {
        if (alarmsAbortRef.current === controller) {
          alarmsAbortRef.current = null;
          setLoading(false);
        }
      });
  };

  const handleRetryFdc = () => {
    loadAlarms({ reloadDetail: true });
  };

  // Abort all in-flight SSE streams and waveform fetches cleanly on unmount
  useEffect(() => {
    return () => {
      if (alarmsAbortRef.current) {
        alarmsAbortRef.current.abort();
        alarmsAbortRef.current = null;
      }
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
        streamingWaferRef.current = "";
      }
      if (channelAbortRef.current) {
        channelAbortRef.current.abort();
        channelAbortRef.current = null;
      }
      if (uploadDetailAbortRef.current) {
        uploadDetailAbortRef.current.abort();
        uploadDetailAbortRef.current = null;
      }
      followupSeqRef.current += 1;
      reviewSeqRef.current += 1;
      promoteSeqRef.current += 1;
      if (followupAbortRef.current) {
        followupAbortRef.current.abort();
        followupAbortRef.current = null;
      }
      if (reviewAbortRef.current) {
        reviewAbortRef.current.abort();
        reviewAbortRef.current = null;
      }
      if (promoteAbortRef.current) {
        promoteAbortRef.current.abort();
        promoteAbortRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (active && !initialized) {
      setInitialized(true);
      loadAlarms();
    }
  }, [active, initialized]);

  // Sync inbound global context waferId whenever Supervisor/YMS updates focus or sandbox resets
  useEffect(() => {
    if (activeContext?.syncSource === "fdc") return;
    if (activeContext?.syncSource === "jump_yms") return;
    const isSimReset = activeContext?.syncSource === "sim_reset";
    const ctxW = String(activeContext?.fdcWaferId || "").trim();
    if (!ctxW && !isSimReset) return;
    const key = `${ctxW}|${activeContext?.syncToken || 0}|${isSimReset ? "reset" : "sync"}`;
    if (key === lastSyncedFdcRef.current) return;
    lastSyncedFdcRef.current = key;
    if (isSimReset) {
      if (abortRef.current) {
        abortActiveFdcStream();
      }
      if (ctxW) {
        setSelectedWafer(ctxW);
      } else if (String(selectedWafer || "").toLowerCase().startsWith("sim_")) {
        setSelectedWafer("");
      }
      if (initialized) {
        loadAlarms({ reloadDetail: false, targetWafer: ctxW });
      }
      return;
    }
    if (abortRef.current && streamingWaferRef.current.toLowerCase() !== ctxW.toLowerCase()) {
      abortActiveFdcStream();
    }
    setSelectedWafer(ctxW);
    if (initialized && !alarms.some((a) => String(a.wafer_id || "").toLowerCase() === ctxW.toLowerCase())) {
      loadAlarms({ reloadDetail: false });
    }
  }, [initialized, alarms, activeContext?.fdcWaferId, activeContext?.syncToken, activeContext?.syncSource]);

  useEffect(() => {
    if (!selectedWafer) return;
    const isWaferChanged = lastLoadedWaferRef.current !== selectedWafer;
    lastLoadedWaferRef.current = selectedWafer;

    if (isWaferChanged) {
      const sameStreamingWafer =
        Boolean(abortRef.current) &&
        streamingWaferRef.current.toLowerCase() === String(selectedWafer).toLowerCase();
      if (abortRef.current && !sameStreamingWafer) {
        abortActiveFdcStream();
      }
      if (channelAbortRef.current) {
        channelAbortRef.current.abort();
        channelAbortRef.current = null;
      }
      if (uploadDetailAbortRef.current) {
        uploadDetailAbortRef.current.abort();
        uploadDetailAbortRef.current = null;
      }
      setExtraChannel(null);
      setSelectedChannelVar("");
      setShowAllWaveforms(false);
      if (!sameStreamingWafer) {
        invalidateFdcActions();
        activeAnalysisIdRef.current = "";
        setAnalysisResult(null);
        setToolTrace([]);
        setFollowups([]);
        setReviewMsg("");
        setReviewMsgTone("success");
        setReviewStatus("pending");
        setShowToolTrace(false);
        setShowEvidenceMeta(false);
        setShowTechDetails(false);
      }
    }

    const controller = new AbortController();
    setErr("");
    fetch(fdcApiUrl(`api/wafers/${encodeURIComponent(selectedWafer)}`), { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(await readHttpError(r));
        return r.json();
      })
      .then(setDetail)
      .catch((e) => {
        if (e.name !== "AbortError") setErr(`加载晶圆波形失败：${e.message}`);
      });
    return () => controller.abort();
  }, [selectedWafer, detailReloadTick]);

  const inspectChannel = async (varName) => {
    if (channelAbortRef.current) {
      channelAbortRef.current.abort();
      channelAbortRef.current = null;
    }
    if (!varName) {
      setSelectedChannelVar("");
      setExtraChannel(null);
      return;
    }
    if (!selectedWafer) return;
    setSelectedChannelVar(varName);
    const controller = new AbortController();
    channelAbortRef.current = controller;
    try {
      const r = await fetch(
        fdcApiUrl(`api/wafers/${encodeURIComponent(selectedWafer)}/channel?var=${encodeURIComponent(varName)}`),
        { signal: controller.signal }
      );
      if (!r.ok) throw new Error(await readHttpError(r));
      const channelData = await r.json();
      if (channelAbortRef.current === controller) setExtraChannel(channelData);
    } catch (e) {
      if (e.name !== "AbortError" && channelAbortRef.current === controller) {
        setErr(`加载传感器通道失败：${e.message}`);
      }
    } finally {
      if (channelAbortRef.current === controller) channelAbortRef.current = null;
    }
  };

  const cancelStreaming = () => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    streamingWaferRef.current = "";
    setStreaming(false);
    setStageMsg("");
    setErr("已手动中止 FDC 排障请求。");
  };

  const runSseAnalysis = async (waferIdOverride, questionOverride) => {
    const wid = waferIdOverride || selectedWafer;
    const q = questionOverride || question;
    if (!wid) return;
    if (abortRef.current) abortRef.current.abort();
    invalidateFdcActions();
    activeAnalysisIdRef.current = "";
    const controller = new AbortController();
    abortRef.current = controller;
    streamingWaferRef.current = String(wid);
    const timeoutId = setTimeout(() => controller.abort(), 38000);

    setStreaming(true);
    setErr("");
    setToolTrace([]);
    setAnalysisResult(null);
    setFollowups([]);
    setReviewMsg("");
    setReviewMsgTone("success");
    setReviewStatus("pending");
    setShowToolTrace(false);
    setStageMsg("正在连接 FDC SSE 推理流...");

    try {
      const resp = await fetch(fdcApiUrl("api/analyses/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wafer_id: wid, question: q }),
        signal: controller.signal,
      });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      if (!resp.body) throw new Error("FDC 服务未返回可读事件流");
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      let receivedDone = false;
      let receivedError = false;
      const handleFdcEvt = (evt) => {
        if (abortRef.current !== controller) return;
        if (evt.stage === "detect") {
          setStageMsg(`确定性 FDC 检测完成：健康度 ${evt.health_index} · Top1 ${evt.top1}`);
        } else if (evt.stage === "retrieve") {
          setStageMsg(`混合 RAG 检索命中 ${evt.evidence_count} 条维修手册/案例证据...`);
        } else if (evt.stage === "generate") {
          setStageMsg("FDC 5 工具 Agent 正在自主求证与生成排障报告...");
        } else if (evt.stage === "tool_call") {
          setToolTrace((prev) => [...prev, evt]);
        } else if (evt.stage === "done") {
          receivedDone = true;
          const aid = evt.result?.id || evt.result?.analysis_id;
          activeAnalysisIdRef.current = aid ? String(aid) : "";
          setAnalysisResult(evt.result);
          if (Array.isArray(evt.result?.tool_trace) && evt.result.tool_trace.length > 0) {
            setToolTrace(evt.result.tool_trace);
          }
          setStageMsg("");
        } else if (evt.stage === "error") {
          receivedError = true;
          setErr(evt.message || "FDC 流式分析失败");
          setStageMsg("");
        }
      };
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          buf += decoder.decode();
          if (buf.trim() && abortRef.current === controller) {
            parseFdcSseBuffer(`${buf}\n\n`, handleFdcEvt);
          }
          break;
        }
        if (abortRef.current !== controller) break;
        buf += decoder.decode(value, { stream: true });
        buf = parseFdcSseBuffer(buf, handleFdcEvt);
      }
      if (abortRef.current === controller && !receivedDone && !receivedError) {
        setStageMsg("");
        setErr("FDC 排障事件流意外中断（连接提前关闭，未收到最终结论），请重新发起排障。");
      }
    } catch (e) {
      if (abortRef.current !== controller) return;
      if (e.name === "AbortError") setErr("FDC SSE 请求超时（>38s）或已取消，请稍后重试。");
      else setErr(`FDC SSE 失败：${e.message}`);
      setStageMsg("");
    } finally {
      clearTimeout(timeoutId);
      if (abortRef.current === controller) {
        abortRef.current = null;
        streamingWaferRef.current = "";
        setStreaming(false);
      }
    }
  };

  const handleUploadCsv = (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      setErr("CSV 文件大小超过 2MB 限制，请精简后重试。");
      e.target.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = async () => {
      const text = String(reader.result || "");
      const b64 = btoa(unescape(encodeURIComponent(text)));

      try {
        const lines = text.trim().split(/\r?\n/).filter((l) => l.trim());
        if (lines.length >= 3) {
          const headers = lines[0].split(",").map((h) => h.trim());
          const timeIdx = headers.findIndex((h) => h.toLowerCase().includes("time"));
          const stepIdx = headers.findIndex((h) => h.toLowerCase() === "step");
          const rows = lines.slice(1).map((l) => l.split(",").map((v) => Number(v.trim())));
          const preferred = ["Pressure", "RF Btm Rfl Pwr", "RF Pwr", "Vat Valve", "BCl3 Flow", "Cl2 Flow"];
          const sensorCols = preferred.map((name) => headers.indexOf(name)).filter((idx) => idx >= 0).slice(0, 4);
          if (sensorCols.length === 0) {
            for (let i = 0; i < headers.length && sensorCols.length < 4; i++) {
              if (i !== timeIdx && i !== stepIdx && !Number.isNaN(rows[0][i])) sensorCols.push(i);
            }
          }
          const previewPlots = {};
          for (const ci of sensorCols) {
            const vals = rows.map((r) => r[ci]).filter((v) => !Number.isNaN(v));
            const mean = vals.reduce((a, b) => a + b, 0) / Math.max(vals.length, 1);
            const std = Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / Math.max(vals.length, 1)) || 1;
            previewPlots[headers[ci]] = rows.map((r, ri) => ({
              time: timeIdx >= 0 && !Number.isNaN(r[timeIdx]) ? r[timeIdx] : ri,
              step: stepIdx >= 0 ? r[stepIdx] : 4,
              value: r[ci],
              ref: mean,
              ref_std: std * 0.35,
            }));
          }
          if (Object.keys(previewPlots).length > 0) {
            setExtraChannel(null);
            setDetail((prev) => ({ ...(prev || {}), wafer_id: `upload:${file.name}`, plot_series: previewPlots }));
          }
        }
      } catch {
        // ignore local preview parse error
      }

      if (abortRef.current) abortRef.current.abort();
      invalidateFdcActions();
      activeAnalysisIdRef.current = "";
      const controller = new AbortController();
      abortRef.current = controller;
      streamingWaferRef.current = `upload:${file.name}`;
      const timeoutId = setTimeout(() => controller.abort(), 45000);

      setStreaming(true);
      setToolTrace([]);
      setAnalysisResult(null);
      setFollowups([]);
      setReviewMsg("");
      setReviewMsgTone("success");
      setReviewStatus("pending");
      setShowToolTrace(false);
      setStageMsg(`已实时渲染 ${file.name} 曲线，正在流式执行 FDC 检测与排障...`);
      setErr("");
      try {
        const resp = await fetch(fdcApiUrl("api/uploads/analyze/stream"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ filename: file.name, content_base64: b64, question }),
          signal: controller.signal,
        });
        if (!resp.ok) throw new Error(await readHttpError(resp));
        if (!resp.body) throw new Error("FDC 服务未返回可读上传分析流");
        const streamReader = resp.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buf = "";
        let receivedDone = false;
        let receivedError = false;
        const handleUploadEvt = (evt) => {
          if (abortRef.current !== controller) return;
          if (evt.stage === "detect") {
            setStageMsg(`上传检测完成：健康度 ${evt.health_index} · Top1 ${evt.top1}`);
          } else if (evt.stage === "retrieve") {
            setStageMsg(`混合 RAG 检索命中 ${evt.evidence_count} 条维修手册/案例证据...`);
          } else if (evt.stage === "generate") {
            setStageMsg("FDC 5 工具 Agent 正在自主求证与生成排障报告...");
          } else if (evt.stage === "tool_call") {
            setToolTrace((prev) => [...prev, evt]);
          } else if (evt.stage === "done") {
            receivedDone = true;
            const aid = evt.result?.id || evt.result?.analysis_id;
            activeAnalysisIdRef.current = aid ? String(aid) : "";
            setAnalysisResult(evt.result);
            if (evt.result?.wafer_id) {
              if (uploadDetailAbortRef.current) uploadDetailAbortRef.current.abort();
              const detailCtrl = new AbortController();
              uploadDetailAbortRef.current = detailCtrl;
              fetch(fdcApiUrl(`api/wafers/${encodeURIComponent(evt.result.wafer_id)}`), {
                signal: detailCtrl.signal,
              })
                .then((r) => (r.ok ? r.json() : null))
                .then((d) => {
                  if (d && uploadDetailAbortRef.current === detailCtrl) setDetail(d);
                })
                .catch(() => {})
                .finally(() => {
                  if (uploadDetailAbortRef.current === detailCtrl) uploadDetailAbortRef.current = null;
                });
            }
            setStageMsg("");
          } else if (evt.stage === "error") {
            receivedError = true;
            setErr(evt.message || "上传流式分析失败");
            setStageMsg("");
          }
        };
        while (true) {
          const { done, value } = await streamReader.read();
          if (done) {
            buf += decoder.decode();
            if (buf.trim() && abortRef.current === controller) {
              parseFdcSseBuffer(`${buf}\n\n`, handleUploadEvt);
            }
            break;
          }
          if (abortRef.current !== controller) break;
          buf += decoder.decode(value, { stream: true });
          buf = parseFdcSseBuffer(buf, handleUploadEvt);
        }
        if (abortRef.current === controller && !receivedDone && !receivedError) {
          setStageMsg("");
          setErr("CSV 上传排障事件流意外中断（连接提前关闭，未收到最终结论），请重新上传分析。");
        }
      } catch (ex) {
        if (abortRef.current !== controller) return;
        setErr(ex.name === "AbortError" ? "上传分析超时或已中止。" : `CSV 上传分析失败: ${ex.message}`);
        setStageMsg("");
      } finally {
        clearTimeout(timeoutId);
        if (abortRef.current === controller) {
          abortRef.current = null;
          streamingWaferRef.current = "";
          setStreaming(false);
        }
      }
    };
    reader.readAsText(file);
    e.target.value = "";
  };

  const handleFollowup = async () => {
    const rawAid = analysisResult?.id || analysisResult?.analysis_id;
    const aid = rawAid ? String(rawAid) : "";
    const q = followupInput.trim();
    if (followupBusy || !aid || !q) return;
    if (followupAbortRef.current) followupAbortRef.current.abort();
    const ctrl = new AbortController();
    followupAbortRef.current = ctrl;
    const seq = ++followupSeqRef.current;
    setFollowupBusy(true);
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${encodeURIComponent(aid)}/followup`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
        signal: ctrl.signal,
      });
      if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      if (!resp.ok) {
        const msg = await readHttpError(resp);
        if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
        throw new Error(msg);
      }
      const data = await resp.json().catch(() => ({}));
      if (followupSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      const answer = data.answer || data.reply;
      if (!answer) throw new Error("FDC 服务未返回有效追问内容");
      setFollowups((prev) => [...prev, { q, a: answer }]);
      setFollowupInput("");
    } catch (e) {
      if (e?.name === "AbortError" || followupSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      setErr(`追问失败: ${e.message}`);
    } finally {
      if (followupAbortRef.current === ctrl) followupAbortRef.current = null;
      if (followupSeqRef.current === seq) setFollowupBusy(false);
    }
  };

  const handleReview = async (decision) => {
    const rawAid = analysisResult?.id || analysisResult?.analysis_id;
    const aid = rawAid ? String(rawAid) : "";
    if (reviewBusy || !aid) return;
    if (reviewAbortRef.current) reviewAbortRef.current.abort();
    const ctrl = new AbortController();
    reviewAbortRef.current = ctrl;
    const seq = ++reviewSeqRef.current;
    setReviewBusy(true);
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${encodeURIComponent(aid)}/review`), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ decision, note: reviewNote || "EE 复核确认" }),
        signal: ctrl.signal,
      });
      if (reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      if (resp.ok) {
        setReviewStatus(decision === "confirmed" ? "confirmed" : "rejected");
        setReviewMsgTone(decision === "confirmed" ? "success" : "warning");
        setReviewMsg(decision === "confirmed" ? "已提交 EE 确认复核，可继续一键沉淀为长期案例。" : "已提交驳回标注，可调整排查方向重新排障。");
      } else {
        const msg = await readHttpError(resp);
        if (reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
        setReviewMsgTone("error");
        setReviewMsg(`复核失败: ${msg}`);
      }
    } catch (e) {
      if (e?.name === "AbortError" || reviewSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      setReviewMsgTone("error");
      setReviewMsg(`复核请求异常：${e.message}`);
    } finally {
      if (reviewAbortRef.current === ctrl) reviewAbortRef.current = null;
      if (reviewSeqRef.current === seq) setReviewBusy(false);
    }
  };

  const handlePromoteCase = async () => {
    const rawAid = analysisResult?.id || analysisResult?.analysis_id;
    const aid = rawAid ? String(rawAid) : "";
    if (promoteBusy || !aid) return;
    if (promoteAbortRef.current) promoteAbortRef.current.abort();
    const ctrl = new AbortController();
    promoteAbortRef.current = ctrl;
    const seq = ++promoteSeqRef.current;
    setPromoteBusy(true);
    setReviewMsgTone("info");
    setReviewMsg("正在写入 FDC Case Memory 并热更新索引...");
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${encodeURIComponent(aid)}/promote-case`), {
        method: "POST",
        headers: buildApproverHeaders(),
        signal: ctrl.signal,
      });
      if (promoteSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      if (resp.ok) {
        const data = await resp.json().catch(() => ({}));
        if (promoteSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
        setReviewStatus("promoted");
        setReviewMsgTone("success");
        setReviewMsg(`已成功沉淀至 FDC 案例记忆（${data.chunk_id || data.title || "OK"}），可在「知识与案例」中心管理。`);
      } else {
        const msg = await readHttpError(resp);
        if (promoteSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
        setReviewMsgTone("error");
        setReviewMsg(`沉淀未通过：${msg}`);
      }
    } catch (e) {
      if (e?.name === "AbortError" || promoteSeqRef.current !== seq || activeAnalysisIdRef.current !== aid) return;
      setReviewMsgTone("error");
      setReviewMsg(`沉淀请求异常：${e.message}`);
    } finally {
      if (promoteAbortRef.current === ctrl) promoteAbortRef.current = null;
      if (promoteSeqRef.current === seq) setPromoteBusy(false);
    }
  };

  const det = detail?.detection || {};
  const mv = detail?.multivariate || {};
  const mod = detail?.modality_breakdown || {};
  const mm = detail?.multimodal || {};
  const causal = detail?.causal_analysis || {};
  const plotEntries = Object.entries(detail?.plot_series || {});
  const visiblePlots = showAllWaveforms ? plotEntries.slice(0, 4) : plotEntries.slice(0, 2);
  const analysisId = analysisResult?.id || analysisResult?.analysis_id;
  const diag = analysisResult?.diagnosis || analysisResult?.report || analysisResult;
  const hasAnalysis = Boolean(analysisResult);
  const isFdcPendingReview = Boolean(hasAnalysis && analysisId && reviewStatus === "pending");
  const isFdcReadyToEscalate = Boolean(
    hasAnalysis && (!analysisId || reviewStatus === "confirmed" || reviewStatus === "promoted")
  );
  const upstreamRoots = causal.likely_upstream_roots || [];
  const topContributor = (detail?.top_contributors || [])[0] || null;

  useEffect(() => {
    if (!reviewSpotlightTick || !reviewPanelRef.current) return;
    reviewPanelRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    setReviewPulse(true);
    const timer = setTimeout(() => setReviewPulse(false), 1800);
    return () => clearTimeout(timer);
  }, [reviewSpotlightTick]);

  const handleEscalateCurrentFdc = () => {
    onEscalateToSupervisor?.({
      lotId: activeContext?.lotId,
      fdcWaferId: selectedWafer,
      chamber: activeContext?.chamber,
      from: "fdc",
    });
  };

  const fdcNextActionGuide = useMemo(() => {
    if (streaming) {
      return {
        tone: "bg-sky-50/90 dark:bg-sky-950/35 border-sky-200 dark:border-sky-500/40 text-sky-950 dark:text-sky-100",
        stepTag: "第 2 步 · 正在排障",
        stepTagCls: "bg-sky-600 text-white",
        text: `FDC 5 工具 Agent 正在结合波形与手册推演根因：${stageMsg || "请稍候..."}`,
        ctaLabel: null,
        ctaAction: null,
      };
    }
    const waferMatchesSupervisor =
      !activeContext?.fdcWaferId ||
      String(selectedWafer || "").trim().toLowerCase() ===
        String(activeContext.fdcWaferId).trim().toLowerCase();
    const isSupervisorApproved = Boolean(
      activeContext?.matchesIncident && activeContext?.hitlStatus === "approved" && waferMatchesSupervisor
    );
    if (isSupervisorApproved) {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/35 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
        stepTag: "已随总控签发闭环",
        stepTagCls: "bg-emerald-600 text-white",
        text: hasAnalysis
          ? `晶圆 ${analysisResult?.wafer_id || selectedWafer} 所属工单已在总控仲裁签发闭环，无需在此重复审批；可随时核对波形、追问或按需单独沉淀 FDC 案例。`
          : `晶圆 ${selectedWafer || "--"} 所属工单已在总控仲裁签发闭环，无需重复审批；如需进一步深挖 72 维维修步骤，可按需点击「开始 FDC 排障」。`,
        ctaLabel: "返回总控查看工单 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/50 text-indigo-700 dark:text-indigo-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50",
        ctaAction: "escalate",
      };
    }
    if (!hasAnalysis) {
      const rootLabel = upstreamRoots.length
        ? upstreamRoots.map((r) => formatSubsystemLabel(r, r)).join("、")
        : "";
      const healthTxt = det.health_index != null ? `健康度 ${Number(det.health_index).toFixed(1)}` : "波形已就绪";
      return {
        tone: "bg-indigo-50/85 dark:bg-indigo-950/30 border-indigo-200 dark:border-indigo-500/40 text-indigo-950 dark:text-indigo-100",
        stepTag: "第 1 步 · 看波形并发起排障",
        stepTagCls: "bg-indigo-600 text-white",
        text: `已加载晶圆 ${selectedWafer || "--"}（${healthTxt}${rootLabel ? ` · 疑似上游 ${rootLabel}` : ""}）。下一步：点击「开始 FDC 排障」生成证据链排障单，或上传自有 CSV。`,
        ctaLabel: selectedWafer ? "开始 FDC 排障 ▸" : null,
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/50 text-indigo-700 dark:text-indigo-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50",
        ctaAction: selectedWafer ? "start" : null,
      };
    }
    const hasStructuredDiag = Boolean(
      diag &&
        ((Array.isArray(diag.possible_causes) && diag.possible_causes.length > 0) ||
          (Array.isArray(diag.recommended_checks) && diag.recommended_checks.length > 0) ||
          (Array.isArray(diag.observations) && diag.observations.length > 0))
    );
    const maxZNum = det?.max_abs_z != null && !Number.isNaN(Number(det.max_abs_z)) ? Number(det.max_abs_z) : null;
    const isNoHardAlarmDiag = Boolean(
      hasAnalysis && !hasStructuredDiag && (diag?.status === "insufficient_evidence" || det?.is_anomaly === false)
    );
    const isSubthresholdDrift = Boolean(isNoHardAlarmDiag && maxZNum != null && maxZNum >= 3.5);
    const isNormalNoAnomalyDiag = Boolean(isNoHardAlarmDiag && !isSubthresholdDrift);
    if (isSubthresholdDrift) {
      return {
        tone: "bg-amber-50/90 dark:bg-amber-950/35 border-amber-300 dark:border-amber-500/45 text-amber-950 dark:text-amber-100",
        stepTag: "亚阈值偏移 · 需总控联合定案",
        stepTagCls: "bg-amber-600 text-white",
        text: `晶圆 ${analysisResult?.wafer_id || selectedWafer} 峰值 ${maxZNum.toFixed(2)}σ 未达 FDC 常规 5.5σ 硬告警线，但已超过 3.5σ 早期偏移线；FDC 单机不改全厂常规标准，请返回总控查看 3.5σ 联合裁决。`,
        ctaLabel: "返回总控查看联合裁决 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-amber-400 dark:border-amber-500/50 text-amber-800 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-950/50",
        ctaAction: "escalate",
      };
    }
    if (isNormalNoAnomalyDiag) {
      return {
        tone: "bg-emerald-50/85 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/40 text-emerald-950 dark:text-emerald-100",
        stepTag: "物理平稳 · 免停好腔",
        stepTagCls: "bg-emerald-600 text-white",
        text: `晶圆 ${analysisResult?.wafer_id || selectedWafer} 物理传感器波形平稳，未检出超限异常，不生成故障维修单。可返回总控核对跨工序结论。`,
        ctaLabel: "返回总控核对 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-emerald-400 dark:border-emerald-500/50 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-100 dark:hover:bg-emerald-950/50",
        ctaAction: "escalate",
      };
    }
    if (reviewStatus === "promoted" || reviewStatus === "confirmed") {
      return {
        tone: "bg-emerald-50/90 dark:bg-emerald-950/35 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
        stepTag: reviewStatus === "promoted" ? "已沉淀 · 可联动总控" : "已复核 · 可沉淀或联动",
        stepTagCls: "bg-emerald-600 text-white",
        text: `晶圆 ${analysisResult?.wafer_id || selectedWafer} 排障结论已完成复核。下一步：一键联动总控计算在制爆炸半径与 6 腔室止损重排。`,
        ctaLabel: "联动总控算爆炸半径 ↗",
        ctaCls: "bg-white dark:bg-slate-900 border border-indigo-400 dark:border-indigo-500/50 text-indigo-700 dark:text-indigo-200 hover:bg-indigo-50 dark:hover:bg-indigo-950/50",
        ctaAction: "escalate",
      };
    }
    if (reviewStatus === "rejected") {
      return {
        tone: "bg-rose-50/90 dark:bg-rose-950/35 border-rose-300 dark:border-rose-500/45 text-rose-950 dark:text-rose-100",
        stepTag: "已驳回 · 待调整方向重排",
        stepTagCls: "bg-rose-600 text-white",
        text: `已驳回晶圆 ${analysisResult?.wafer_id || selectedWafer} 当前排障结论并登记标注。下一步：调整排查方向重新排障，或切换其他告警晶圆继续排查。`,
        ctaLabel: selectedWafer ? "重新发起 FDC 排障 ▸" : null,
        ctaCls: "bg-rose-600 hover:bg-rose-500 text-white",
        ctaAction: selectedWafer ? "start" : null,
      };
    }
    return {
      tone: "bg-emerald-50/85 dark:bg-emerald-950/30 border-emerald-300 dark:border-emerald-500/45 text-emerald-950 dark:text-emerald-100",
      stepTag: "第 3 步 · 复核沉淀或联动总控",
      stepTagCls: "bg-emerald-600 text-white",
      text: `已完成晶圆 ${analysisResult?.wafer_id || selectedWafer} 排障结论与维修步骤。下一步：在右栏 ③ 提交 EE 复核沉淀案例，或一键联动总控算爆炸半径。`,
      ctaLabel: analysisId ? "定位复核区 ↓" : "联动总控算爆炸半径 ↗",
      ctaCls: analysisId
        ? "bg-white dark:bg-slate-900 border border-emerald-400 dark:border-emerald-500/50 text-emerald-700 dark:text-emerald-300 hover:bg-emerald-100 dark:hover:bg-emerald-950/50"
        : "bg-indigo-600 hover:bg-indigo-500 text-white",
      ctaAction: analysisId ? "spotlight_review" : "escalate",
    };
  }, [streaming, stageMsg, hasAnalysis, selectedWafer, det.health_index, det?.is_anomaly, upstreamRoots, reviewStatus, analysisResult?.wafer_id, analysisId, activeContext?.matchesIncident, activeContext?.hitlStatus, diag]);

  const handleFdcGuideCta = () => {
    switch (fdcNextActionGuide.ctaAction) {
      case "start":
        runSseAnalysis();
        break;
      case "escalate":
        handleEscalateCurrentFdc();
        break;
      case "spotlight_review":
        setReviewSpotlightTick((t) => t + 1);
        break;
      default:
        break;
    }
  };

  const fallbackDiagSummary =
    diag?.summary ||
    diag?.root_cause_summary ||
    diag?.conclusion ||
    diag?.verdict ||
    "排障已完成，请核对左侧主波形并展开下方工具调用轨迹查看完整证据明细。";

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {/* Slim Action & Demo Toolbar (NO duplicate platform header or sub-tabs) */}
      <div className="border-b border-slate-200 dark:border-slate-800/80 bg-white dark:bg-slate-900/70 px-4 py-2 flex flex-wrap items-center gap-2.5">
        <div className="flex items-center gap-1.5 min-w-0">
          <label htmlFor="fdc-wafer-select" className="text-xs font-medium text-slate-600 dark:text-slate-400 shrink-0">
            告警晶圆
          </label>
          <select
            id="fdc-wafer-select"
            value={selectedWafer}
            onChange={(e) => {
              abortActiveFdcStream();
              setSelectedWafer(e.target.value);
              onContextChange?.({ fdcWaferId: e.target.value });
            }}
            className="max-w-[230px] sm:max-w-[290px] bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          >
            {selectedWafer &&
              !alarms.some((a) => String(a.wafer_id || "") === String(selectedWafer)) && (
                <option value={selectedWafer}>
                  {selectedWafer} · 当前联动/实测晶圆
                </option>
              )}
            {alarms.map((a) => (
              <option key={a.wafer_id} value={a.wafer_id}>
                {a.wafer_id} ({a.experiment}) · 健康度 {a.health_index} · {a.top_variable} [{formatSubsystemLabel(a.subsystem, a.subsystem)}]
              </option>
            ))}
          </select>
        </div>

        {streaming ? (
          <button
            type="button"
            onClick={cancelStreaming}
            className="px-3 py-1 rounded-lg bg-red-600 hover:bg-red-500 text-white text-xs font-semibold flex items-center gap-1.5 shadow-sm"
          >
            <Square className="w-3 h-3" />
            中止推理
          </button>
        ) : (
          <button
            type="button"
            onClick={() => runSseAnalysis()}
            disabled={!selectedWafer}
            className={`px-3 py-1 rounded-lg disabled:opacity-50 text-xs font-semibold flex items-center gap-1.5 transition ${
              hasAnalysis
                ? "bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-slate-800 dark:text-slate-200"
                : "bg-indigo-600 hover:bg-indigo-500 text-white shadow-sm"
            }`}
          >
            <Play className="w-3.5 h-3.5" />
            {hasAnalysis ? "重新排障" : "开始 FDC 排障"}
          </button>
        )}

        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          disabled={streaming}
          className="px-2.5 py-1 rounded-lg bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200 flex items-center gap-1"
        >
          <Upload className="w-3.5 h-3.5" />
          上传 CSV
        </button>
        <input ref={fileInputRef} type="file" accept=".csv" onChange={handleUploadCsv} className="hidden" />

        <button
          type="button"
          onClick={handleRetryFdc}
          disabled={loading || streaming}
          title="仅刷新告警列表与当前晶圆传感器波形（保留已完成排障结论）"
          className="px-2.5 py-1 rounded-lg bg-slate-50 dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs text-slate-700 dark:text-slate-200 flex items-center gap-1"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新
        </button>

        <div className="flex flex-wrap items-center gap-1.5 xl:ml-auto">
          <span className="text-[11px] font-semibold text-slate-500 flex items-center gap-1">
            <Zap className="w-3.5 h-3.5 text-amber-500" />
            快测：
          </span>
          {FDC_PRESETS.map((p) => (
            <button
              type="button"
              key={p.waferId}
              onClick={() => {
                setSelectedWafer(p.waferId);
                setQuestion(p.q);
                onContextChange?.({ fdcWaferId: p.waferId });
                runSseAnalysis(p.waferId, p.q);
              }}
              disabled={streaming}
              className={`px-2.5 py-0.5 rounded-full border text-[11px] font-medium disabled:opacity-50 ${p.cls}`}
            >
              {p.label}
            </button>
          ))}
        </div>
      </div>

      {/* Dynamic Next-Action Guidance Strip (UX-First Redline #2) */}
      <div className="px-4 pt-3 max-w-[1680px] w-full mx-auto">
        <div
          aria-live="polite"
          className={`px-3 py-2 rounded-xl border text-xs flex flex-wrap items-center justify-between gap-2 transition-colors ${fdcNextActionGuide.tone}`}
        >
          <div className="flex flex-wrap items-center gap-2 min-w-0 flex-1">
            <span className={`px-2 py-0.5 rounded text-[10px] font-bold shrink-0 ${fdcNextActionGuide.stepTagCls}`}>
              {fdcNextActionGuide.stepTag}
            </span>
            <span className="text-[11px] sm:text-xs font-medium leading-snug break-words">
              {fdcNextActionGuide.text}
            </span>
          </div>
          {fdcNextActionGuide.ctaLabel && fdcNextActionGuide.ctaAction && (
            <button
              type="button"
              disabled={streaming}
              onClick={handleFdcGuideCta}
              className={`px-2.5 py-1 rounded-lg text-[11px] font-bold shadow-sm transition shrink-0 disabled:opacity-50 ${fdcNextActionGuide.ctaCls}`}
            >
              {fdcNextActionGuide.ctaLabel}
            </button>
          )}
        </div>
      </div>

      {err && (
        <div
          role="alert"
          className="mx-4 mt-3 p-3 rounded-xl bg-red-50 dark:bg-red-950/50 border border-red-300 dark:border-red-500/40 text-xs text-red-700 dark:text-red-200 flex flex-wrap items-center justify-between gap-2 max-w-[1680px] w-auto"
        >
          <div className="flex items-center gap-2 min-w-0 flex-1">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span className="break-words">{err}</span>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={handleRetryFdc}
              disabled={loading}
              className="px-2.5 py-1 rounded-lg border border-red-300 dark:border-red-500/50 bg-white dark:bg-red-950/60 hover:bg-red-100 dark:hover:bg-red-900/60 disabled:opacity-50 text-red-700 dark:text-red-200 font-semibold inline-flex items-center gap-1 transition"
            >
              <RefreshCw className={`w-3 h-3 ${loading ? "animate-spin" : ""}`} />
              重试连接
            </button>
            <button
              type="button"
              onClick={() => setErr("")}
              className="px-2 py-1 rounded-lg text-red-600/80 dark:text-red-300/80 hover:bg-red-100/70 dark:hover:bg-red-900/40"
            >
              关闭
            </button>
          </div>
        </div>
      )}

      <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4 pt-3 max-w-[1680px] w-full mx-auto">
        <section className="lg:col-span-6 flex flex-col gap-3.5">
          <div className="flex items-center justify-between gap-2 px-1">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-5 h-5 rounded-full bg-indigo-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
                1
              </span>
              <h2 className="text-xs font-bold text-slate-800 dark:text-slate-100 truncate">
                物理根因速览与主异常波形
              </h2>
            </div>
            {activeContext?.chamber && (
              <span className="text-[11px] font-mono text-indigo-700 dark:text-indigo-300 shrink-0">
                关联腔室 {activeContext.chamber}
              </span>
            )}
          </div>

          {/* Conclusion-First Physical Root Cause & Core 2 KPIs Card */}
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="space-y-1 min-w-0 flex-1">
                <div className="text-[11px] font-bold text-indigo-700 dark:text-indigo-300 flex items-center gap-1.5">
                  <Layers className="w-3.5 h-3.5 text-amber-500" />
                  物理根因快检结论（点击传感器即时置顶看波形）
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="text-slate-500">上游根因：</span>
                  {det?.is_anomaly === false && Number(det?.max_abs_z ?? 0) < 3.5 ? (
                    <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 border border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-300 font-semibold">
                      设备物理平稳 · 无显著异常子系统
                    </span>
                  ) : upstreamRoots.length > 0 ? (
                    upstreamRoots.map((r) => (
                      <span
                        key={r}
                        className="px-2 py-0.5 rounded-full bg-red-100 text-red-800 border border-red-300 dark:bg-red-500/20 dark:text-red-300 font-semibold"
                      >
                        {formatSubsystemLabel(r, r)}
                      </span>
                    ))
                  ) : (
                    <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 border border-emerald-300 dark:bg-emerald-500/20 dark:text-emerald-300 font-semibold">
                      未见明显异常根因
                    </span>
                  )}
                  {(causal.likely_downstream_symptoms || []).length > 0 && (
                    <>
                      <span className="text-slate-500 ml-1">伴随传导：</span>
                      {causal.likely_downstream_symptoms.map((s, i) => {
                        const sub = typeof s === "string" ? s : s.subsystem;
                        return (
                          <span key={i} className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                            {formatSubsystemLabel(sub, sub)}
                          </span>
                        );
                      })}
                    </>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 px-3 py-1.5 text-center">
                  <div className="text-[10px] text-slate-500">健康指数</div>
                  <div
                    className={`text-lg font-bold leading-tight ${
                      det.is_anomaly === false && Number(det.max_abs_z ?? 0) < 3.5
                        ? "text-emerald-600 dark:text-emerald-400"
                        : det.health_index != null && Number(det.health_index) >= 85
                        ? "text-emerald-600 dark:text-emerald-400"
                        : "text-red-600 dark:text-red-400"
                    }`}
                  >
                    {det.health_index != null ? Number(det.health_index).toFixed(1) : "--"}
                  </div>
                </div>
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 px-3 py-1.5 text-center">
                  <div className="text-[10px] text-slate-500">最大 |Z|</div>
                  <div className="text-lg font-bold leading-tight text-amber-600 dark:text-amber-400">
                    {det.max_abs_z != null ? `${Number(det.max_abs_z).toFixed(2)}σ` : "--"}
                  </div>
                </div>
              </div>
            </div>

            {(detail?.top_contributors || []).length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-2 border-t border-slate-200/80 dark:border-slate-800">
                {(detail.top_contributors || []).slice(0, 6).map((c, idx) => (
                  <button
                    type="button"
                    key={idx}
                    onClick={() => inspectChannel(c.variable)}
                    className={`px-2 py-1 rounded-lg border text-xs font-mono flex items-center gap-1.5 transition ${
                      selectedChannelVar === c.variable
                        ? "bg-indigo-50 border-indigo-400 dark:bg-indigo-500/20 dark:border-indigo-400"
                        : "bg-slate-50 hover:bg-indigo-50 dark:bg-slate-950 dark:hover:bg-indigo-500/15 border-slate-200 dark:border-slate-800"
                    }`}
                  >
                    <span className="font-bold text-slate-900 dark:text-slate-100">{c.variable}</span>
                    <span className="text-red-600 dark:text-red-400">{Number(c.z_score).toFixed(1)}σ</span>
                    {(c.shape_label || c.shape) && (
                      <span className="text-[10px] text-indigo-600 dark:text-indigo-300 font-sans">
                        {formatWaveformShapeLabel(c.shape, c.shape_label)}
                      </span>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Primary Abnormal Waveforms (Top 2 by default, 1-click expand all 4) */}
          <div>
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <h3 className="text-xs font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1.5">
                <Waves className="w-3.5 h-3.5 text-indigo-500" />
                主异常波形（±2σ 基线{topContributor ? ` · 首推 ${topContributor.variable}` : ""}）
              </h3>
              <div className="flex flex-wrap items-center gap-1.5">
                {plotEntries.length > 2 && (
                  <button
                    type="button"
                    onClick={() => setShowAllWaveforms((v) => !v)}
                    className="text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:underline px-1.5"
                  >
                    {showAllWaveforms ? "收起至主波形" : `展开全部 ${Math.min(plotEntries.length, 4)} 张`}
                  </button>
                )}
                <select
                  value={selectedChannelVar}
                  onChange={(e) => inspectChannel(e.target.value)}
                  className="max-w-full bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded px-2 py-0.5 text-[11px] text-slate-800 dark:text-slate-100"
                >
                  <option value="">切换查看任意 18 通道...</option>
                  {(detail?.all_signals || []).map((s) => (
                    <option key={s.variable} value={s.variable}>
                      {s.variable} ({Number(s.z_score).toFixed(2)}σ)
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {extraChannel?.series && (
              <div className="mb-3">
                <WaveformCard
                  name={`${extraChannel.variable} (${formatSubsystemLabel(extraChannel.subsystem, extraChannel.subsystem)} · ${Number(extraChannel.z_score).toFixed(2)}σ)`}
                  points={extraChannel.series}
                  isDark={isDark}
                  highlight
                />
              </div>
            )}

            <div className={`grid grid-cols-1 ${visiblePlots.length === 3 ? "md:grid-cols-1" : "md:grid-cols-2"} gap-3`}>
              {visiblePlots.map(([name, pts]) => {
                const matchedContrib = (det.top_contributors || []).find(
                  (c) => String(c.variable || c.sensor || c.name || "").toLowerCase() === String(name).toLowerCase()
                );
                const chAbsZ = matchedContrib?.z_score != null ? Math.abs(Number(matchedContrib.z_score)) : null;
                return (
                  <WaveformCard
                    key={name}
                    name={name}
                    points={pts}
                    isDark={isDark}
                    channelAbsZ={chAbsZ}
                    isWaferAnomaly={det?.is_anomaly !== false}
                  />
                );
              })}
            </div>
          </div>

          {/* Progressive Disclosure: PCA Statistics & 3-Modality Breakdown (Collapsed by default) */}
          {(mod.machine_pct != null || mv.t2 != null || mv.spe != null) && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm text-xs">
              <button
                type="button"
                onClick={() => setShowMultimodalDetail((v) => !v)}
                aria-expanded={showMultimodalDetail}
                className="w-full flex flex-wrap items-center justify-between gap-2 text-left"
              >
                <div className="flex flex-wrap items-center gap-2">
                  {showMultimodalDetail ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                  <span className="font-semibold text-slate-800 dark:text-slate-100">
                    三模态占比与 PCA 统计明细
                  </span>
                  {mm.co_elevated && (
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 text-amber-800 border border-amber-300 dark:bg-amber-500/20 dark:text-amber-300">
                      多模态同步抬升
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2 font-mono text-[11px] text-slate-600 dark:text-slate-400">
                  {mod.machine_pct != null && (
                    <span>
                      SVID {mod.machine_pct}% · RFM {mod.rfm_pct}% · OES {mod.oes_pct}%
                    </span>
                  )}
                  <span className="font-sans text-indigo-600 dark:text-indigo-400 font-medium">
                    {showMultimodalDetail ? "收起" : "展开明细"}
                  </span>
                </div>
              </button>

              {showMultimodalDetail && (
                <div className="mt-3 pt-3 border-t border-slate-200 dark:border-slate-800 space-y-3">
                  <div className="grid grid-cols-2 gap-2.5">
                    <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-2.5">
                      <div className="text-[11px] text-slate-500">PCA T² 统计量</div>
                      <div className="text-base font-bold text-sky-600 dark:text-sky-400 mt-0.5">
                        {mv.t2 != null ? Number(mv.t2).toFixed(1) : "--"}
                      </div>
                    </div>
                    <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-2.5">
                      <div className="text-[11px] text-slate-500">PCA SPE 残差</div>
                      <div className="text-base font-bold text-purple-600 dark:text-purple-400 mt-0.5">
                        {mv.spe != null ? Number(mv.spe).toFixed(1) : "--"}
                      </div>
                    </div>
                  </div>

                  {mod.machine_pct != null && (
                    <div className="w-full h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden flex">
                      <div className="bg-sky-500 h-full" style={{ width: `${mod.machine_pct}%` }} />
                      <div className="bg-purple-500 h-full" style={{ width: `${mod.rfm_pct}%` }} />
                      <div className="bg-emerald-500 h-full" style={{ width: `${mod.oes_pct}%` }} />
                    </div>
                  )}

                  {(mm.rfm || mm.oes) && (
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <div className="rounded-lg border border-purple-200/80 dark:border-purple-500/30 bg-purple-50/40 dark:bg-purple-950/20 p-2.5 space-y-1.5">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-[11px] text-purple-900 dark:text-purple-200">RFM 射频谐波</span>
                          {mm.rfm && (
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${mm.rfm.is_anomaly ? "bg-red-100 text-red-700 dark:bg-red-500/20 dark:text-red-300" : "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"}`}>
                              {mm.rfm.is_anomaly ? "超限" : "正常"} · {Number(mm.rfm.top5_rms_z || 0).toFixed(2)}σ
                            </span>
                          )}
                        </div>
                        {(mm.rfm?.top_channels || []).slice(0, 3).map((ch, idx) => (
                          <div key={idx} className="flex justify-between text-[11px] font-mono">
                            <span className="truncate max-w-[70%] text-slate-700 dark:text-slate-200">{ch.channel}</span>
                            <span className="text-slate-600 dark:text-slate-400">{Number(ch.z_score).toFixed(2)}σ</span>
                          </div>
                        ))}
                      </div>
                      <div className="rounded-lg border border-emerald-200/80 dark:border-emerald-500/30 bg-emerald-50/40 dark:bg-emerald-950/20 p-2.5 space-y-1.5">
                        <div className="flex items-center justify-between">
                          <span className="font-semibold text-[11px] text-emerald-900 dark:text-emerald-200">OES 等离子光谱</span>
                          {mm.oes && (
                            <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${mm.oes.is_anomaly ? "bg-red-100 text-red-700 dark:bg-red-500/20 dark:text-red-300" : "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"}`}>
                              {mm.oes.is_anomaly ? "超限" : "正常"} · {Number(mm.oes.top5_rms_z || 0).toFixed(2)}σ
                            </span>
                          )}
                        </div>
                        {(mm.oes?.top_channels || []).slice(0, 3).map((ch, idx) => (
                          <div key={idx} className="flex justify-between text-[11px] font-mono">
                            <span className="truncate max-w-[70%] text-slate-700 dark:text-slate-200">{ch.channel}</span>
                            <span className="text-slate-600 dark:text-slate-400">{Number(ch.z_score).toFixed(2)}σ</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Left-Column Closure: FDC 5-Tool Trace (Balanced Left=Evidence/Process, Right=Conclusion/Decision) */}
          {(() => {
            const effectiveTrace =
              toolTrace.length > 0
                ? toolTrace
                : Array.isArray(analysisResult?.tool_trace)
                ? analysisResult.tool_trace
                : [];
            if (effectiveTrace.length === 0 && !analysisResult) return null;
            return (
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
                    {effectiveTrace.length > 0
                      ? `FDC Agent 推理与 5 工具轨迹（${effectiveTrace.length} 次调用）`
                      : "FDC 确定性检测流水（0 次 LLM 工具调用 · 0-Token 短路）"}
                  </span>
                  <span className="text-[11px] font-medium text-indigo-600 dark:text-indigo-400 shrink-0">
                    {showToolTrace ? "收起明细" : "展开推理明细"}
                  </span>
                </button>
                {showToolTrace && (
                  <div className="space-y-2 max-h-60 overflow-y-auto pr-1 mt-3 pt-2.5 border-t border-slate-200 dark:border-slate-800">
                    {effectiveTrace.length === 0 ? (
                      <div className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs text-slate-600 dark:text-slate-300 leading-relaxed">
                        本次分析在确定性多模态检测阶段（SVID + PCA T²/SPE，默认 5.5σ 门槛）已直接判定无需单机硬告警，走 0-Token 确定性短路未调用大模型工具（总耗时{" "}
                        <span className="font-mono font-semibold">
                          {analysisResult?.latency_ms != null ? `${Number(analysisResult.latency_ms).toFixed(1)} ms` : "--"}
                        </span>
                        ）。
                      </div>
                    ) : (
                      effectiveTrace.map((t, i) => (
                        <details key={i} className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs">
                          <summary className="cursor-pointer font-semibold text-sky-700 dark:text-sky-300 flex items-center justify-between gap-2">
                            <span className="truncate">
                              #{i + 1} · {formatToolActionName(t.tool || t.name, "fdc")}{" "}
                              <span className="font-mono text-[10px] font-normal text-slate-400">
                                ({t.tool || t.name || "tool_call"})
                              </span>
                            </span>
                            <span className="text-[10px] font-sans font-normal text-slate-500 shrink-0">
                              {t.elapsed_ms != null ? `${t.elapsed_ms}ms · ` : ""}展开详情
                            </span>
                          </summary>
                          <pre className="mt-1.5 pt-1.5 border-t border-slate-200 dark:border-slate-800 text-[11px] font-mono text-slate-600 dark:text-slate-400 whitespace-pre-wrap break-all max-h-40 overflow-y-auto">
                            {JSON.stringify(t.result || t.args || t, null, 2)}
                          </pre>
                        </details>
                      ))
                    )}
                  </div>
                )}
              </div>
            );
          })()}
        </section>

        <section className="lg:col-span-6 flex flex-col gap-3.5">
          <div className="flex items-center justify-between gap-2 px-1">
            <div className="flex items-center gap-2 min-w-0">
              <span className="w-5 h-5 rounded-full bg-indigo-600 text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0">
                2
              </span>
              <h2 className="text-xs font-bold text-slate-800 dark:text-slate-100 truncate">
                智能排障结论、维修步骤与案例复核
              </h2>
            </div>
            <div className="flex items-center gap-2.5 shrink-0">
              {hasAnalysis && (
                <button
                  type="button"
                  onClick={() => setShowDirectionBox((v) => !v)}
                  className="text-[11px] text-slate-600 dark:text-slate-300 hover:text-indigo-600 dark:hover:text-indigo-300 font-medium inline-flex items-center gap-0.5 transition"
                >
                  {showDirectionBox ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />}
                  <span>调整排查方向</span>
                </button>
              )}
              <button
                type="button"
                onClick={() => onOpenKnowledge?.("fdc")}
                className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline shrink-0"
              >
                机台手册与阈值配置 ↗
              </button>
            </div>
          </div>

          {(!hasAnalysis || showDirectionBox) && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm space-y-2">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-[11px] font-medium text-slate-500">排查方向：</span>
                {QUESTION_PRESETS.map((qp) => (
                  <button
                    type="button"
                    key={qp.label}
                    onClick={() => setQuestion(qp.text)}
                    className="px-2.5 py-0.5 rounded-full bg-slate-100 hover:bg-indigo-100 dark:bg-slate-800 dark:hover:bg-indigo-500/20 text-[11px] font-medium text-slate-700 dark:text-slate-200"
                  >
                    {qp.label}
                  </button>
                ))}
              </div>
              <div className="flex gap-2">
                <input
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing && !streaming && selectedWafer) {
                      e.preventDefault();
                      setShowDirectionBox(false);
                      runSseAnalysis();
                    }
                  }}
                  className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-slate-100"
                  placeholder="输入想让 FDC Agent 重点排查的问题..."
                />
                <button
                  type="button"
                  onClick={() => {
                    setShowDirectionBox(false);
                    runSseAnalysis();
                  }}
                  disabled={streaming || !selectedWafer}
                  className="px-3.5 py-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 disabled:opacity-50 text-slate-800 dark:text-slate-100 text-xs font-semibold shrink-0 transition"
                >
                  {streaming ? "推理中..." : "按此方向排查"}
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

          {analysisResult ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 sm:p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[11px] font-bold text-indigo-700 dark:text-indigo-300">
                    核心排障结论
                  </span>
                  <span className="text-sm font-bold text-slate-900 dark:text-slate-100">
                    晶圆 {analysisResult.wafer_id || selectedWafer}
                  </span>
                  {analysisResult.mode && (
                    <span className="text-[10px] px-2 py-0.5 rounded bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300 font-medium">
                      {MODE_ZH[analysisResult.mode] || analysisResult.mode}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={handleEscalateCurrentFdc}
                    className="px-2.5 py-1 rounded-lg bg-indigo-50 dark:bg-indigo-500/15 hover:bg-indigo-100 dark:hover:bg-indigo-500/25 border border-indigo-300 dark:border-indigo-500/40 text-xs text-indigo-700 dark:text-indigo-200 flex items-center gap-1 font-semibold transition"
                  >
                    <span>送入总控仲裁排程</span>
                    <ArrowUpRight className="w-3.5 h-3.5" />
                  </button>
                  {analysisId && (
                    <a
                      href={fdcApiUrl(`api/analyses/${analysisId}/export?format=md`)}
                      target="_blank"
                      rel="noreferrer"
                      className="px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-xs text-slate-800 dark:text-slate-200 flex items-center gap-1 font-medium"
                    >
                      <Download className="w-3.5 h-3.5" />
                      导出报告
                    </a>
                  )}
                </div>
              </div>

              {(() => {
                const brief = buildFdcExecutiveBrief({ detail, analysisResult });
                const hasStructured = Boolean(
                  diag &&
                    ((Array.isArray(diag.possible_causes) && diag.possible_causes.length > 0) ||
                      (Array.isArray(diag.recommended_checks) && diag.recommended_checks.length > 0) ||
                      (Array.isArray(diag.observations) && diag.observations.length > 0))
                );
                const limitations = Array.isArray(diag?.limitations)
                  ? diag.limitations.map((x) => String(x || "").trim()).filter(Boolean)
                  : [];
                const tagStyles = {
                  amber: "bg-amber-100 text-amber-900 dark:bg-amber-500/25 dark:text-amber-200",
                  sky: "bg-sky-100 text-sky-900 dark:bg-sky-500/25 dark:text-sky-200",
                  indigo: "bg-indigo-100 text-indigo-900 dark:bg-indigo-500/25 dark:text-indigo-200",
                  emerald: "bg-emerald-100 text-emerald-900 dark:bg-emerald-500/25 dark:text-emerald-200",
                };
                const briefBoxTone =
                  brief?.tone === "amber"
                    ? "bg-amber-50/80 dark:bg-amber-950/30 border-amber-300 dark:border-amber-500/45"
                    : brief?.tone === "emerald"
                    ? "bg-emerald-50/75 dark:bg-emerald-950/25 border-emerald-200 dark:border-emerald-500/40"
                    : "bg-indigo-50/55 dark:bg-indigo-950/25 border-indigo-200/80 dark:border-indigo-500/35";
                const causesList = Array.isArray(diag?.possible_causes) ? diag.possible_causes : [];
                const checksList = Array.isArray(diag?.recommended_checks) ? diag.recommended_checks : [];
                const obsList = Array.isArray(diag?.observations) ? diag.observations : [];

                return (
                  <div className="space-y-2.5 text-xs">
                    {brief && (
                      <div className={`rounded-xl border p-3 space-y-1.5 ${briefBoxTone}`}>
                        {brief.steps.map((st) => (
                          <div key={st.key} className="flex items-start gap-2 text-slate-800 dark:text-slate-100">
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
                    )}

                    {checksList.length > 0 && (
                      <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3 space-y-1.5">
                        <div className="font-semibold text-slate-800 dark:text-slate-200">建议排查与维护步骤</div>
                        {checksList.map((chk, i) => (
                          <div key={i} className="flex flex-wrap items-start justify-between gap-2 text-slate-700 dark:text-slate-300">
                            <span className="leading-relaxed">• {sanitizeEngineeringTerms(typeof chk === "string" ? chk : chk.text)}</span>
                            {Array.isArray(chk.evidence_ids) && chk.evidence_ids.length > 0 && (
                              <div className="flex flex-wrap gap-1 shrink-0">
                                {chk.evidence_ids.map((eid) => (
                                  <span key={eid} className="px-1.5 py-0.5 rounded bg-slate-200/80 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-mono text-[10px]">
                                    {eid}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {hasStructured && (causesList.length > 0 || obsList.length > 0 || limitations.length > 0) && (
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
                              技术佐证明细（{causesList.length} 项根因假设 · {obsList.length} 项异常观测与边界说明）
                            </span>
                          </span>
                          <span className="text-indigo-600 dark:text-indigo-400 shrink-0">
                            {showTechDetails ? "收起明细" : "展开查看"}
                          </span>
                        </button>
                        {showTechDetails && (
                          <div className="space-y-2 pt-1 border-t border-slate-200/80 dark:border-slate-800">
                            {causesList.length > 0 && (
                              <div className="space-y-1.5">
                                {causesList.map((c, i) => (
                                  <div key={i} className="bg-amber-50/70 dark:bg-amber-950/25 border border-amber-200 dark:border-amber-500/35 rounded-lg p-2.5">
                                    <div className="flex flex-wrap items-start justify-between gap-2">
                                      <span className="font-medium text-slate-900 dark:text-slate-100 leading-relaxed">
                                        #{i + 1} {sanitizeEngineeringTerms(typeof c === "string" ? c : c.text)}
                                      </span>
                                      <div className="flex flex-wrap gap-1 shrink-0">
                                        {(c.evidence_ids || []).map((eid) => (
                                          <span key={eid} className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-800 dark:bg-indigo-500/20 dark:text-indigo-300 font-mono text-[10px]">
                                            {eid}
                                          </span>
                                        ))}
                                      </div>
                                    </div>
                                  </div>
                                ))}
                              </div>
                            )}
                            {obsList.length > 0 && (
                              <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-lg p-2.5">
                                <div className="font-semibold text-slate-700 dark:text-slate-300 mb-1">支撑异常观测</div>
                                <ul className="list-disc list-inside space-y-1 text-slate-600 dark:text-slate-400 leading-relaxed">
                                  {obsList.map((obs, i) => (
                                    <li key={i}>{sanitizeEngineeringTerms(typeof obs === "string" ? obs : obs.text || "异常信号偏移")}</li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {limitations.length > 0 && (
                              <div className="bg-white/80 dark:bg-slate-900/70 border border-slate-200/80 dark:border-slate-800 rounded-lg p-2 text-[11px] text-slate-600 dark:text-slate-400 leading-relaxed">
                                <span className="font-semibold text-slate-700 dark:text-slate-300">边界说明：</span>
                                {sanitizeEngineeringTerms(limitations.join("；"))}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    )}

                    {!brief && !hasStructured && (
                      <div className="text-xs text-slate-800 dark:text-slate-200 leading-relaxed bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5 whitespace-pre-wrap">
                        {sanitizeEngineeringTerms(fallbackDiagSummary)}
                      </div>
                    )}
                  </div>
                );
              })()}

              {/* Collapsible Evidence Chunks & Latency/Token Telemetry (Parity with YMS) */}
              {(() => {
                const evList = Array.isArray(analysisResult?.evidence) ? analysisResult.evidence : [];
                const latencyMs = analysisResult?.latency_ms;
                const usage = analysisResult?.token_usage || {};
                const totalTok =
                  usage.total_tokens ??
                  (usage.input_tokens != null || usage.output_tokens != null
                    ? Number(usage.input_tokens || 0) + Number(usage.output_tokens || 0)
                    : null);
                if (evList.length === 0 && latencyMs == null && totalTok == null) return null;
                return (
                  <div className="pt-2.5 border-t border-slate-200 dark:border-slate-800 space-y-2">
                    <button
                      type="button"
                      onClick={() => setShowEvidenceMeta((v) => !v)}
                      aria-expanded={showEvidenceMeta}
                      className="w-full flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-600 dark:text-slate-400 hover:text-indigo-600 dark:hover:text-indigo-300 transition"
                    >
                      <span className="inline-flex items-center gap-1.5">
                        {showEvidenceMeta ? <ChevronDown className="w-3.5 h-3.5" /> : <ChevronRight className="w-3.5 h-3.5" />}
                        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
                        <span>
                          已校验 {evList.length} 条手册/案例证据引用
                          {latencyMs != null ? ` · 总耗时 ${Number(latencyMs).toFixed(1)} ms` : ""}
                          {totalTok != null ? ` · ${totalTok} Tok` : ""}
                        </span>
                      </span>
                      <span className="font-medium text-indigo-600 dark:text-indigo-400">
                        {showEvidenceMeta ? "收起明细" : "展开引用与算力明细"}
                      </span>
                    </button>
                    {showEvidenceMeta && (
                      <div className="space-y-1.5 max-h-56 overflow-y-auto pr-1">
                        {evList.length === 0 ? (
                          <div className="p-2 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-[11px] text-slate-500 dark:text-slate-400">
                            本次检测未触达默认 5.5σ 告警线，未触发手册 RAG 检索。
                          </div>
                        ) : (
                          evList.map((ev, idx) => (
                            <div
                              key={ev.chunk_id || idx}
                              className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-[11px] space-y-1"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-1.5">
                                <span className="font-mono font-bold text-indigo-700 dark:text-indigo-300">
                                  [{ev.chunk_id || `EV-${idx + 1}`}] {ev.title || ""}
                                </span>
                                {ev.score != null && (
                                  <span className="text-[10px] font-mono text-slate-400">
                                    相关度 {Number(ev.score).toFixed(2)}
                                  </span>
                                )}
                              </div>
                              {(ev.content || ev.text || ev.snippet) && (
                                <p className="text-slate-600 dark:text-slate-300 leading-relaxed whitespace-pre-wrap line-clamp-3">
                                  {ev.content || ev.text || ev.snippet}
                                </p>
                              )}
                            </div>
                          ))
                        )}
                      </div>
                    )}
                  </div>
                );
              })()}

              {analysisId && (
                <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="text-xs font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1">
                    <MessageSquare className="w-3.5 h-3.5 text-indigo-500" />
                    继续追问 FDC 排障专家
                  </div>
                  {followups.map((f, i) => (
                    <div key={i} className="text-xs bg-slate-50 dark:bg-slate-950 rounded-lg p-2.5 border border-slate-200 dark:border-slate-800 space-y-1">
                      <div className="font-semibold text-indigo-700 dark:text-indigo-300">问：{f.q}</div>
                      <div className="text-slate-700 dark:text-slate-300 whitespace-pre-wrap">
                        <InlineBoldText text={f.a} />
                      </div>
                    </div>
                  ))}
                  <div className="flex gap-2">
                    <input
                      value={followupInput}
                      onChange={(e) => setFollowupInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing && !followupBusy) {
                          e.preventDefault();
                          handleFollowup();
                        }
                      }}
                      placeholder="例如：更换部件后需要跑几片控片？"
                      className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs"
                    />
                    <button
                      type="button"
                      onClick={handleFollowup}
                      disabled={followupBusy || !followupInput.trim()}
                      className="px-3 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 disabled:opacity-50 text-slate-800 dark:text-slate-100 text-xs font-medium transition"
                    >
                      {followupBusy ? "追问中..." : "追问"}
                    </button>
                  </div>
                </div>
              )}

              {/* Step 3: Dedicated EE Review & Case Memory Promotion Panel */}
              {analysisId && (
                <div
                  id="fdc-review-panel"
                  ref={reviewPanelRef}
                  className={`rounded-xl p-3.5 border space-y-2.5 transition-all ${
                    isFdcPendingReview
                      ? "bg-emerald-50/70 dark:bg-emerald-950/25 border-emerald-200 dark:border-emerald-500/40"
                      : reviewStatus === "rejected"
                      ? "bg-rose-50/70 dark:bg-rose-950/25 border-rose-300 dark:border-rose-500/45"
                      : "bg-slate-50 dark:bg-slate-950/70 border-slate-200 dark:border-slate-800"
                  } ${reviewPulse ? "ring-2 ring-emerald-500 ring-offset-2 dark:ring-offset-slate-900" : ""}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex items-center gap-2">
                      <span
                        className={`w-5 h-5 rounded-full text-white text-[11px] font-bold inline-flex items-center justify-center shrink-0 ${
                          reviewStatus === "rejected" ? "bg-rose-600" : "bg-emerald-600"
                        }`}
                      >
                        3
                      </span>
                      <span className="font-bold text-slate-900 dark:text-slate-100">EE 复核与案例记忆沉淀</span>
                      {activeContext?.matchesIncident && activeContext?.hitlStatus === "approved" && (
                        <span className="px-2 py-0.5 rounded-full bg-emerald-100 dark:bg-emerald-500/20 border border-emerald-300 dark:border-emerald-500/40 text-emerald-800 dark:text-emerald-200 text-[10px] font-bold">
                          已随总控签发闭环（无需重复审批）
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => onOpenKnowledge?.("fdc")}
                      className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline"
                    >
                      在知识与案例中心管理 ↗
                    </button>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={reviewNote}
                      onChange={(e) => setReviewNote(e.target.value)}
                      className="flex-1 min-w-[180px] bg-white dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs"
                      placeholder="EE 复核依据..."
                    />
                    <button
                      type="button"
                      disabled={reviewBusy}
                      onClick={() => handleReview("confirmed")}
                      className={`px-3 py-1 rounded-lg disabled:opacity-50 text-xs font-semibold flex items-center gap-1 transition ${
                        isFdcPendingReview
                          ? "bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm"
                          : "bg-white dark:bg-slate-800 hover:bg-emerald-50 dark:hover:bg-emerald-950/40 border border-emerald-300 dark:border-emerald-500/40 text-emerald-700 dark:text-emerald-300"
                      }`}
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      确认复核
                    </button>
                    <button
                      type="button"
                      disabled={reviewBusy}
                      onClick={() => handleReview("rejected")}
                      className="px-2.5 py-1 rounded-lg bg-white dark:bg-slate-800 hover:bg-red-50 dark:hover:bg-red-900/60 disabled:opacity-50 border border-slate-300 dark:border-slate-700 text-xs flex items-center gap-1"
                    >
                      <XCircle className="w-3.5 h-3.5" />
                      驳回
                    </button>
                    <button
                      type="button"
                      onClick={handlePromoteCase}
                      disabled={promoteBusy}
                      className={`px-2.5 py-1 rounded-lg disabled:opacity-50 text-xs font-semibold flex items-center gap-1 transition ${
                        reviewStatus === "confirmed"
                          ? "bg-emerald-600 hover:bg-emerald-500 text-white shadow-sm"
                          : "bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-slate-700 dark:text-slate-200"
                      }`}
                    >
                      <Pin className="w-3.5 h-3.5" />
                      {promoteBusy ? "沉淀中..." : "沉淀案例"}
                    </button>
                  </div>
                  {reviewMsg && (
                    <div
                      role={reviewMsgTone === "error" ? "alert" : "status"}
                      className={`text-xs font-medium ${
                        reviewMsgTone === "error"
                          ? "text-rose-600 dark:text-rose-300"
                          : reviewMsgTone === "warning"
                          ? "text-amber-700 dark:text-amber-300"
                          : reviewMsgTone === "info"
                          ? "text-indigo-700 dark:text-indigo-300"
                          : "text-emerald-700 dark:text-emerald-300"
                      }`}
                    >
                      {reviewMsg}
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : !streaming ? (
            <div className="bg-white dark:bg-slate-900/70 border border-dashed border-slate-300 dark:border-slate-800 rounded-xl p-6 space-y-4 shadow-sm">
              <div className="space-y-1">
                <div className="text-sm font-bold text-slate-900 dark:text-slate-100">
                  3 步完成 72 维多模态波形排障与总控联动
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-400 leading-relaxed">
                  左侧已给出当前晶圆的确定性物理根因与主异常波形；点击上方「开始 FDC 排障」、上传自有 CSV，或点下方典型快测立即推理：
                </p>
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">① 看波形定根因</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">自动识别上游子系统，点击任意传感器置顶对照 ±2σ 基线</div>
                </div>
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">② 手册求证排障</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">5 工具 Agent 结合维修手册与因果拓扑输出可执行排障步骤</div>
                </div>
                <div className="rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 p-3">
                  <div className="font-bold text-indigo-700 dark:text-indigo-300 mb-1">③ 复核或送总控</div>
                  <div className="text-[11px] text-slate-600 dark:text-slate-400">EE 确认沉淀案例记忆，或一键送总控算爆炸半径与重排</div>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                {FDC_PRESETS.map((p) => (
                  <button
                    type="button"
                    key={`empty-${p.waferId}`}
                    onClick={() => {
                      setSelectedWafer(p.waferId);
                      setQuestion(p.q);
                      onContextChange?.({ fdcWaferId: p.waferId });
                      runSseAnalysis(p.waferId, p.q);
                    }}
                    disabled={streaming}
                    className={`px-3 py-1.5 rounded-lg border text-xs font-semibold disabled:opacity-50 ${p.cls}`}
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </div>
          ) : null}

        </section>
      </main>
    </div>
  );
}
