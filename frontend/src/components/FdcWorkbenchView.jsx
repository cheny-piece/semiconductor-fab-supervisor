import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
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
import { fdcApiUrl } from "../utils/apiBase.js";
import { InlineBoldText } from "../utils/formatText.jsx";
import { readHttpError } from "../utils/httpError.js";

const SUBSYSTEM_ZH = {
  vacuum_pressure: "真空压力子系统",
  bottom_rf: "底部射频子系统",
  top_rf: "顶部射频子系统",
  tcp_rf: "顶部射频子系统",
  gas_mfc: "气体流量子系统",
  helium_chuck: "氦气背冷卡盘",
  optical_oes: "光学终点/OES",
  rf_match: "射频匹配器",
  temperature: "腔室控温子系统",
};

const SHAPE_ZH = {
  transient_spike: "瞬态尖峰",
  step_shift: "台阶突变",
  linear_ramp: "线性爬坡",
  normal_flat: "平稳正常",
  oscillation: "高频振荡",
};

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
  { label: "压力闭环 l2918", waferId: "l2918", q: "分析腔室压力闭环与节流阀异常根因", cls: "border-indigo-300 bg-indigo-50 text-indigo-800 hover:bg-indigo-100 dark:border-indigo-500/40 dark:bg-indigo-500/15 dark:text-indigo-200" },
  { label: "RF 异常 l3118", waferId: "l3118", q: "分析 RF 功率/匹配器与 RFM/OES 异常根因", cls: "border-purple-300 bg-purple-50 text-purple-800 hover:bg-purple-100 dark:border-purple-500/40 dark:bg-purple-500/15 dark:text-purple-200" },
  { label: "正常参考 l2901", waferId: "l2901", q: "确认该片晶圆是否健康正常", cls: "border-emerald-300 bg-emerald-50 text-emerald-800 hover:bg-emerald-100 dark:border-emerald-500/40 dark:bg-emerald-500/15 dark:text-emerald-200" },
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

function WaveformCard({ name, points, isDark, highlight }) {
  if (!points || points.length < 2) return null;
  const sorted = [...points].sort((a, b) => Number(a.time || 0) - Number(b.time || 0));
  const W = 420;
  const H = 135;
  const pad = { l: 42, r: 10, t: 10, b: 20 };

  const vals = [];
  sorted.forEach((p) => {
    vals.push(p.value, p.ref + 2 * (p.ref_std || 0), p.ref - 2 * (p.ref_std || 0));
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
  const valPath = sorted.map((p, i) => `${i === 0 ? "M" : "L"} ${sx(i).toFixed(1)},${sy(p.value).toFixed(1)}`).join(" ");

  return (
    <div
      className={`bg-white dark:bg-slate-900 rounded-xl p-3 shadow-sm border transition ${
        highlight ? "border-indigo-500 ring-2 ring-indigo-500/20" : "border-slate-200 dark:border-slate-800"
      }`}
    >
      <div className="flex items-center justify-between mb-1.5">
        <span className="text-xs font-bold font-mono text-slate-800 dark:text-slate-100">{name}</span>
        <span className="text-[10px] text-slate-500 dark:text-slate-400">红=当前 · 绿虚=基线 (±2σ)</span>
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
        <path d={valPath} fill="none" stroke="#ef4444" strokeWidth="1.8" />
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
  const [reviewBusy, setReviewBusy] = useState(false);
  const [promoteBusy, setPromoteBusy] = useState(false);

  const fileInputRef = useRef(null);
  const alarmsAbortRef = useRef(null);
  const abortRef = useRef(null);
  const channelAbortRef = useRef(null);
  const uploadDetailAbortRef = useRef(null);
  const lastSyncedFdcRef = useRef("");

  const loadAlarms = ({ reloadDetail = false } = {}) => {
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
        const ctxW = String(activeContext?.fdcWaferId || "").trim();
        if (selectedWafer) {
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
      }
      if (channelAbortRef.current) {
        channelAbortRef.current.abort();
        channelAbortRef.current = null;
      }
      if (uploadDetailAbortRef.current) {
        uploadDetailAbortRef.current.abort();
        uploadDetailAbortRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (active && !initialized) {
      setInitialized(true);
      loadAlarms();
    }
  }, [active, initialized]);

  // Sync inbound global context waferId whenever Supervisor/YMS updates focus
  useEffect(() => {
    const ctxW = String(activeContext?.fdcWaferId || "").trim();
    if (!ctxW) return;
    const key = `${ctxW}|${activeContext?.syncToken || 0}`;
    if (key === lastSyncedFdcRef.current) return;
    lastSyncedFdcRef.current = key;
    setSelectedWafer(ctxW);
  }, [activeContext?.fdcWaferId, activeContext?.syncToken]);

  useEffect(() => {
    if (!selectedWafer) return;
    if (channelAbortRef.current) {
      channelAbortRef.current.abort();
      channelAbortRef.current = null;
    }
    if (uploadDetailAbortRef.current) {
      uploadDetailAbortRef.current.abort();
      uploadDetailAbortRef.current = null;
    }
    const controller = new AbortController();
    setExtraChannel(null);
    setSelectedChannelVar("");
    setAnalysisResult(null);
    setToolTrace([]);
    setFollowups([]);
    setReviewMsg("");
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
    setStreaming(false);
    setStageMsg("");
    setErr("已手动中止 FDC 排障请求。");
  };

  const runSseAnalysis = async (waferIdOverride, questionOverride) => {
    const wid = waferIdOverride || selectedWafer;
    const q = questionOverride || question;
    if (!wid) return;
    if (abortRef.current) abortRef.current.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    const timeoutId = setTimeout(() => controller.abort(), 38000);

    setStreaming(true);
    setErr("");
    setToolTrace([]);
    setAnalysisResult(null);
    setFollowups([]);
    setReviewMsg("");
    setStageMsg("正在连接 FDC SSE 推理流...");

    try {
      const resp = await fetch(fdcApiUrl("api/analyses/stream"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ wafer_id: wid, question: q }),
        signal: controller.signal,
      });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done || abortRef.current !== controller) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n\n");
        buf = parts.pop() || "";
        for (const p of parts) {
          if (abortRef.current !== controller) break;
          const line = p.split("\n").find((l) => l.startsWith("data:"));
          if (!line) continue;
          try {
            const evt = JSON.parse(line.slice(5).trim());
            if (evt.stage === "detect") {
              setStageMsg(`确定性 FDC 检测完成：健康度 ${evt.health_index} · Top1 ${evt.top1}`);
            } else if (evt.stage === "retrieve") {
              setStageMsg(`混合 RAG 检索命中 ${evt.evidence_count} 条维修手册/案例证据...`);
            } else if (evt.stage === "generate") {
              setStageMsg("FDC 5 工具 Agent 正在自主求证与生成排障报告...");
            } else if (evt.stage === "tool_call") {
              setToolTrace((prev) => [...prev, evt]);
            } else if (evt.stage === "done") {
              setAnalysisResult(evt.result);
              setStageMsg("");
            } else if (evt.stage === "error") {
              setErr(evt.message || "FDC 流式分析失败");
              setStageMsg("");
            }
          } catch {
            // ignore
          }
        }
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
      const controller = new AbortController();
      abortRef.current = controller;
      const timeoutId = setTimeout(() => controller.abort(), 45000);

      setStreaming(true);
      setToolTrace([]);
      setAnalysisResult(null);
      setFollowups([]);
      setReviewMsg("");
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
        const streamReader = resp.body.getReader();
        const decoder = new TextDecoder("utf-8");
        let buf = "";
        while (true) {
          const { done, value } = await streamReader.read();
          if (done || abortRef.current !== controller) break;
          buf += decoder.decode(value, { stream: true });
          const parts = buf.split("\n\n");
          buf = parts.pop() || "";
          for (const p of parts) {
            if (abortRef.current !== controller) break;
            const line = p.split("\n").find((l) => l.startsWith("data:"));
            if (!line) continue;
            try {
              const evt = JSON.parse(line.slice(5).trim());
              if (evt.stage === "detect") {
                setStageMsg(`上传检测完成：健康度 ${evt.health_index} · Top1 ${evt.top1}`);
              } else if (evt.stage === "retrieve") {
                setStageMsg(`混合 RAG 检索命中 ${evt.evidence_count} 条维修手册/案例证据...`);
              } else if (evt.stage === "generate") {
                setStageMsg("FDC 5 工具 Agent 正在自主求证与生成排障报告...");
              } else if (evt.stage === "tool_call") {
                setToolTrace((prev) => [...prev, evt]);
              } else if (evt.stage === "done") {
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
                setErr(evt.message || "上传流式分析失败");
                setStageMsg("");
              }
            } catch {
              // ignore
            }
          }
        }
      } catch (ex) {
        if (abortRef.current !== controller) return;
        setErr(ex.name === "AbortError" ? "上传分析超时或已中止。" : `CSV 上传分析失败: ${ex.message}`);
        setStageMsg("");
      } finally {
        clearTimeout(timeoutId);
        if (abortRef.current === controller) {
          abortRef.current = null;
          setStreaming(false);
        }
      }
    };
    reader.readAsText(file);
    e.target.value = "";
  };

  const handleFollowup = async () => {
    const aid = analysisResult?.id || analysisResult?.analysis_id;
    const q = followupInput.trim();
    if (followupBusy || !aid || !q) return;
    setFollowupBusy(true);
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${aid}/followup`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const msg = typeof data?.detail === "string" ? data.detail : data?.detail?.message || data?.error || `HTTP ${resp.status}`;
        throw new Error(msg);
      }
      const answer = data.answer || data.reply;
      if (!answer) throw new Error("FDC 服务未返回有效追问内容");
      setFollowups((prev) => [...prev, { q, a: answer }]);
      setFollowupInput("");
    } catch (e) {
      setErr(`追问失败: ${e.message}`);
    } finally {
      setFollowupBusy(false);
    }
  };

  const handleReview = async (decision) => {
    const aid = analysisResult?.id || analysisResult?.analysis_id;
    if (reviewBusy || !aid) return;
    setReviewBusy(true);
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${aid}/review`), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, note: reviewNote || "EE 复核确认" }),
      });
      setReviewMsg(resp.ok ? (decision === "confirmed" ? "已提交 EE 确认复核" : "已提交驳回标注") : `复核失败: HTTP ${resp.status}`);
    } catch (e) {
      setReviewMsg(`复核请求异常：${e.message}`);
    } finally {
      setReviewBusy(false);
    }
  };

  const handlePromoteCase = async () => {
    const aid = analysisResult?.id || analysisResult?.analysis_id;
    if (!aid) return;
    setPromoteBusy(true);
    setReviewMsg("正在写入 FDC Case Memory 并热更新索引...");
    try {
      const resp = await fetch(fdcApiUrl(`api/analyses/${aid}/promote-case`), { method: "POST" });
      const data = await resp.json().catch(() => ({}));
      if (resp.ok) {
        setReviewMsg(`已成功沉淀至 FDC Case Memory（${data.chunk_id || data.title || "OK"}），可在「知识与案例」中心管理。`);
      } else {
        const msg = data?.detail?.message || data?.detail || `HTTP ${resp.status}`;
        setReviewMsg(`沉淀未通过：${msg}`);
      }
    } catch (e) {
      setReviewMsg(`沉淀请求异常：${e.message}`);
    } finally {
      setPromoteBusy(false);
    }
  };

  const det = detail?.detection || {};
  const mv = detail?.multivariate || {};
  const mod = detail?.modality_breakdown || {};
  const mm = detail?.multimodal || {};
  const causal = detail?.causal_analysis || {};
  const plotEntries = Object.entries(detail?.plot_series || {});
  const analysisId = analysisResult?.id || analysisResult?.analysis_id;
  const diag = analysisResult?.diagnosis || analysisResult?.report || analysisResult;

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
              setSelectedWafer(e.target.value);
              onContextChange?.({ fdcWaferId: e.target.value });
            }}
            className="max-w-[230px] sm:max-w-[290px] bg-white dark:bg-slate-900 border border-slate-300 dark:border-slate-700 rounded-lg px-2 py-1 text-xs text-slate-900 dark:text-slate-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          >
            {alarms.map((a) => (
              <option key={a.wafer_id} value={a.wafer_id}>
                {a.wafer_id} ({a.experiment}) · 健康度 {a.health_index} · {a.top_variable} [{SUBSYSTEM_ZH[a.subsystem] || a.subsystem}]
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
            className="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs font-semibold flex items-center gap-1.5 shadow-sm"
          >
            <Play className="w-3.5 h-3.5" />
            开始 FDC 排障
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
          disabled={loading}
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
          <button
            type="button"
            onClick={() =>
              onEscalateToSupervisor?.({
                fdcWaferId: selectedWafer,
                chamber: activeContext?.chamber,
                from: "fdc",
              })
            }
            className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold inline-flex items-center gap-1 shadow-sm transition"
          >
            <span>联动总控算爆炸半径与重排</span>
            <ArrowUpRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {err && (
        <div
          role="alert"
          className="mx-4 mt-3 p-3 rounded-xl bg-red-50 dark:bg-red-950/50 border border-red-300 dark:border-red-500/40 text-xs text-red-700 dark:text-red-200 flex flex-wrap items-center justify-between gap-2"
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

      <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4 max-w-[1680px] w-full mx-auto">
        <section className="lg:col-span-6 flex flex-col gap-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500">健康指数</div>
              <div className="text-xl font-bold text-red-600 dark:text-red-400 mt-0.5">
                {det.health_index != null ? Number(det.health_index).toFixed(1) : "--"}
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500">最大 |Z|</div>
              <div className="text-xl font-bold text-amber-600 dark:text-amber-400 mt-0.5">
                {det.max_abs_z != null ? `${Number(det.max_abs_z).toFixed(2)}σ` : "--"}
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500">PCA T²</div>
              <div className="text-xl font-bold text-sky-600 dark:text-sky-400 mt-0.5">
                {mv.t2 != null ? Number(mv.t2).toFixed(1) : "--"}
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3 shadow-sm">
              <div className="text-[11px] text-slate-500">PCA SPE</div>
              <div className="text-xl font-bold text-purple-600 dark:text-purple-400 mt-0.5">
                {mv.spe != null ? Number(mv.spe).toFixed(1) : "--"}
              </div>
            </div>
          </div>

          {mod.machine_pct != null && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-slate-800 dark:text-slate-100">三模态融合监测（SVID · RFM · OES）</span>
                  {mm.co_elevated && (
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-100 text-amber-800 border border-amber-300 dark:bg-amber-500/20 dark:text-amber-300">
                      多模态同步抬升
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-3 font-mono text-[11px]">
                  <span className="text-sky-600 dark:text-sky-400">SVID {mod.machine_pct}%</span>
                  <span className="text-purple-600 dark:text-purple-400">RFM {mod.rfm_pct}%</span>
                  <span className="text-emerald-600 dark:text-emerald-400">OES {mod.oes_pct}%</span>
                </div>
              </div>
              <div className="w-full h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden flex">
                <div className="bg-sky-500 h-full" style={{ width: `${mod.machine_pct}%` }} />
                <div className="bg-purple-500 h-full" style={{ width: `${mod.rfm_pct}%` }} />
                <div className="bg-emerald-500 h-full" style={{ width: `${mod.oes_pct}%` }} />
              </div>

              {(mm.rfm || mm.oes) && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5 pt-1">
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

          <div>
            <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
              <h3 className="text-xs font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1.5">
                <Waves className="w-3.5 h-3.5 text-indigo-500" />
                SVID 机台状态波形（18 通道 · ±2σ 基线）
              </h3>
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

            {extraChannel?.series && (
              <div className="mb-3">
                <WaveformCard
                  name={`${extraChannel.variable} (${SUBSYSTEM_ZH[extraChannel.subsystem] || extraChannel.subsystem} · ${Number(extraChannel.z_score).toFixed(2)}σ)`}
                  points={extraChannel.series}
                  isDark={isDark}
                  highlight
                />
              </div>
            )}

            <div className={`grid grid-cols-1 ${plotEntries.length === 3 ? "md:grid-cols-1" : "md:grid-cols-2"} gap-3`}>
              {plotEntries.slice(0, 4).map(([name, pts]) => (
                <WaveformCard key={name} name={name} points={pts} isDark={isDark} />
              ))}
            </div>
          </div>

          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-2.5">
            <h3 className="text-xs font-semibold text-slate-800 dark:text-slate-200 flex items-center gap-1.5">
              <Layers className="w-3.5 h-3.5 text-amber-500" />
              物理因果拓扑 & Top 贡献传感器（点击传感器看波形）
            </h3>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-slate-500">上游根因：</span>
              {(causal.likely_upstream_roots || []).map((r) => (
                <span key={r} className="px-2 py-0.5 rounded-full bg-red-100 text-red-800 border border-red-300 dark:bg-red-500/20 dark:text-red-300 font-semibold">
                  {SUBSYSTEM_ZH[r] || r}
                </span>
              ))}
              {(causal.likely_downstream_symptoms || []).length > 0 && (
                <>
                  <span className="text-slate-500 ml-2">下游伴随：</span>
                  {causal.likely_downstream_symptoms.map((s, i) => {
                    const sub = typeof s === "string" ? s : s.subsystem;
                    return (
                      <span key={i} className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                        {SUBSYSTEM_ZH[sub] || sub}
                      </span>
                    );
                  })}
                </>
              )}
            </div>
            <div className="flex flex-wrap gap-1.5">
              {(detail?.top_contributors || []).map((c, idx) => (
                <button
                  type="button"
                  key={idx}
                  onClick={() => inspectChannel(c.variable)}
                  className="px-2 py-1 rounded-lg bg-slate-50 hover:bg-indigo-50 dark:bg-slate-950 dark:hover:bg-indigo-500/15 border border-slate-200 dark:border-slate-800 text-xs font-mono flex items-center gap-1.5"
                >
                  <span className="font-bold text-slate-900 dark:text-slate-100">{c.variable}</span>
                  <span className="text-red-600 dark:text-red-400">{Number(c.z_score).toFixed(1)}σ</span>
                  {(c.shape_label || c.shape) && (
                    <span className="text-[10px] text-indigo-600 dark:text-indigo-300 font-sans">
                      {c.shape_label || SHAPE_ZH[c.shape] || c.shape}
                    </span>
                  )}
                </button>
              ))}
            </div>
          </div>
        </section>

        <section className="lg:col-span-6 flex flex-col gap-4">
          <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-1.5">
                {QUESTION_PRESETS.map((qp) => (
                  <button
                    type="button"
                    key={qp.label}
                    onClick={() => setQuestion(qp.text)}
                    className="px-2.5 py-1 rounded-full bg-slate-100 hover:bg-indigo-100 dark:bg-slate-800 dark:hover:bg-indigo-500/20 text-xs font-medium text-slate-700 dark:text-slate-200"
                  >
                    {qp.label}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => onOpenKnowledge?.("fdc")}
                className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline"
              >
                机台手册与阈值配置 ↗
              </button>
            </div>
            <div className="flex gap-2">
              <input
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing && !streaming && selectedWafer) {
                    e.preventDefault();
                    runSseAnalysis();
                  }
                }}
                className="flex-1 bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-900 dark:text-slate-100"
                placeholder="输入想让 FDC Agent 重点排查的问题..."
              />
              <button
                type="button"
                onClick={() => runSseAnalysis()}
                disabled={streaming || !selectedWafer}
                className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs font-semibold shrink-0"
              >
                {streaming ? "推理中..." : "发送排查"}
              </button>
            </div>
          </div>

          {stageMsg && (
            <div className="bg-indigo-50 dark:bg-indigo-950/50 border border-indigo-300 dark:border-indigo-500/40 rounded-xl p-3 text-xs text-indigo-800 dark:text-indigo-200 flex items-center gap-2 animate-pulse font-medium">
              <Sparkles className="w-4 h-4 shrink-0" />
              {stageMsg}
            </div>
          )}

          {analysisResult ? (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-5 shadow-sm space-y-4">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold text-slate-900 dark:text-slate-100">
                    FDC 排障结论（{analysisResult.wafer_id || selectedWafer}）
                  </span>
                  {analysisResult.mode && (
                    <span className="text-[10px] px-2 py-0.5 rounded bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300 font-medium">
                      {MODE_ZH[analysisResult.mode] || analysisResult.mode}
                    </span>
                  )}
                </div>
                {analysisId && (
                  <a
                    href={fdcApiUrl(`api/analyses/${analysisId}/export?format=md`)}
                    target="_blank"
                    rel="noreferrer"
                    className="px-2.5 py-1 rounded-lg bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 border border-slate-300 dark:border-slate-700 text-xs text-slate-800 dark:text-slate-200 flex items-center gap-1 font-medium"
                  >
                    <Download className="w-3.5 h-3.5" />
                    导出 .md
                  </a>
                )}
              </div>

              {diag && (diag.observations || diag.possible_causes || diag.recommended_checks) ? (
                <div className="space-y-3 text-xs">
                  {Array.isArray(diag.observations) && diag.observations.length > 0 && (
                    <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3">
                      <div className="font-semibold text-slate-800 dark:text-slate-200 mb-1.5">核心异常观测</div>
                      <ul className="list-disc list-inside space-y-1 text-slate-700 dark:text-slate-300">
                        {diag.observations.map((obs, i) => (
                          <li key={i}>{typeof obs === "string" ? obs : obs.text || JSON.stringify(obs)}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {Array.isArray(diag.possible_causes) && diag.possible_causes.length > 0 && (
                    <div className="space-y-2">
                      <div className="font-semibold text-slate-700 dark:text-slate-300">根因假设与证据链</div>
                      {diag.possible_causes.map((c, i) => (
                        <div key={i} className="bg-amber-50/60 dark:bg-amber-950/20 border border-amber-200 dark:border-amber-500/30 rounded-lg p-3">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <span className="font-medium text-slate-900 dark:text-slate-100 leading-relaxed">
                              #{i + 1} {typeof c === "string" ? c : c.text}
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

                  {Array.isArray(diag.recommended_checks) && diag.recommended_checks.length > 0 && (
                    <div className="bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3 space-y-1.5">
                      <div className="font-semibold text-slate-800 dark:text-slate-200">建议排查与维护步骤</div>
                      {diag.recommended_checks.map((chk, i) => (
                        <div key={i} className="flex flex-wrap items-start justify-between gap-2 text-slate-700 dark:text-slate-300">
                          <span>• {typeof chk === "string" ? chk : chk.text}</span>
                          <div className="flex flex-wrap gap-1 shrink-0">
                            {(chk.evidence_ids || []).map((eid) => (
                              <span key={eid} className="px-1.5 py-0.5 rounded bg-slate-200 dark:bg-slate-800 text-slate-700 dark:text-slate-300 font-mono text-[10px]">
                                {eid}
                              </span>
                            ))}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="text-xs text-slate-800 dark:text-slate-200 leading-relaxed bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 rounded-lg p-3.5 whitespace-pre-wrap">
                  {diag?.summary || diag?.root_cause_summary || diag?.conclusion || JSON.stringify(diag, null, 2)}
                </div>
              )}

              {analysisId && (
                <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="text-xs font-semibold text-slate-700 dark:text-slate-300 flex items-center gap-1">
                    <MessageSquare className="w-3.5 h-3.5 text-indigo-500" />
                    继续追问 FDC Agent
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
                      className="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 disabled:opacity-50 text-white text-xs font-medium"
                    >
                      {followupBusy ? "追问中..." : "追问"}
                    </button>
                  </div>
                </div>
              )}

              {analysisId && (
                <div className="pt-3 border-t border-slate-200 dark:border-slate-800 space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={reviewNote}
                      onChange={(e) => setReviewNote(e.target.value)}
                      className="flex-1 min-w-[180px] bg-slate-50 dark:bg-slate-950 border border-slate-300 dark:border-slate-700 rounded-lg px-2.5 py-1 text-xs"
                      placeholder="EE 复核依据..."
                    />
                    <button
                      type="button"
                      disabled={reviewBusy}
                      onClick={() => handleReview("confirmed")}
                      className="px-2.5 py-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white text-xs font-semibold flex items-center gap-1"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      确认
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
                      className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs font-semibold flex items-center gap-1"
                    >
                      <Pin className="w-3.5 h-3.5" />
                      {promoteBusy ? "沉淀中..." : "沉淀案例"}
                    </button>
                  </div>
                  {reviewMsg && <div className="text-xs text-emerald-600 dark:text-emerald-400">{reviewMsg}</div>}
                </div>
              )}
            </div>
          ) : !streaming ? (
            <div className="bg-white dark:bg-slate-900/60 border border-dashed border-slate-300 dark:border-slate-800 rounded-xl p-10 text-center text-sm text-slate-600 dark:text-slate-400">
              左侧已实时加载 72 维多模态波形、PCA 统计量与物理因果拓扑；点击上方 <span className="font-semibold text-indigo-600 dark:text-indigo-300">「开始 FDC 排障」</span> 或快捷案例即可流式运行 5 工具排障 Agent。
            </div>
          ) : null}

          {toolTrace.length > 0 && (
            <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-4 shadow-sm">
              <h3 className="text-xs font-semibold text-slate-800 dark:text-slate-200 mb-2 flex items-center gap-1.5">
                <FileCode2 className="w-3.5 h-3.5 text-indigo-500" />
                FDC 5 工具实时调用轨迹（{toolTrace.length} 次）
              </h3>
              <div className="space-y-2 max-h-60 overflow-y-auto pr-1">
                {toolTrace.map((t, i) => (
                  <details key={i} className="p-2.5 rounded-lg bg-slate-50 dark:bg-slate-950 border border-slate-200 dark:border-slate-800 text-xs">
                    <summary className="cursor-pointer font-mono font-semibold text-sky-700 dark:text-sky-300 flex items-center justify-between gap-2">
                      <span>#{i + 1} · {t.tool || t.name || "tool_call"}</span>
                      <span className="text-[10px] font-sans font-normal text-slate-500">
                        {t.elapsed_ms != null ? `${t.elapsed_ms}ms · ` : ""}展开详情
                      </span>
                    </summary>
                    <pre className="mt-1.5 pt-1.5 border-t border-slate-200 dark:border-slate-800 text-[11px] font-mono text-slate-600 dark:text-slate-400 whitespace-pre-wrap break-all max-h-40 overflow-y-auto">
                      {JSON.stringify(t.result || t.args || t, null, 2)}
                    </pre>
                  </details>
                ))}
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
