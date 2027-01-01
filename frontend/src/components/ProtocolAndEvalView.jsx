import React, { useEffect, useMemo, useRef, useState } from "react";
import { apiUrl, buildApproverHeaders } from "../utils/apiBase.js";
import { readHttpError } from "../utils/httpError.js";
import { formatA2AMeshStatusSummary, formatRejectCategoryLabel } from "../utils/labels.js";
import {
  Activity,
  ArrowRight,
  Award,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Copy,
  Download,
  FileJson,
  Gauge,
  Network,
  PlayCircle,
  RefreshCw,
  Send,
  ShieldCheck,
  Terminal,
  Zap,
} from "lucide-react";

const MCP_RPC_PRESETS = [
  {
    id: "tools_list",
    label: "① tools/list (枚举工具契约)",
    payload: {
      jsonrpc: "2.0",
      id: 101,
      method: "tools/list",
      params: {},
    },
  },
  {
    id: "blast_radius",
    label: "② tools/call · calc_blast_radius",
    payload: {
      jsonrpc: "2.0",
      id: 102,
      method: "tools/call",
      params: {
        name: "calc_blast_radius",
        arguments: {
          step_id: "ETCH_MAIN",
          tool_id: "ETCH-03",
          chamber_id: "CH-B",
          detection_source: "auto",
          lot_id: "LOT-202612-01",
        },
      },
    },
  },
  {
    id: "ocap_sop",
    label: "③ tools/call · search_ocap_sop",
    payload: {
      jsonrpc: "2.0",
      id: 103,
      method: "tools/call",
      params: {
        name: "search_ocap_sop",
        arguments: {
          query: "ETCH RF reflected power Edge-Ring OCAP Qual Wafer",
          top_k: 3,
        },
      },
    },
  },
  {
    id: "solve_cpsat",
    label: "④ tools/call · solve_etch_dispatch_cpsat",
    payload: {
      jsonrpc: "2.0",
      id: 104,
      method: "tools/call",
      params: {
        name: "solve_etch_dispatch_cpsat",
        arguments: {
          quarantined_chamber: "ETCH-03:CH-B",
          down_duration_min: 360,
        },
      },
    },
  },
  {
    id: "write_gate_guard",
    label: "⑤ tools/call · commit_disposition_order (无Token护栏验证)",
    adversarial: true,
    payload: {
      jsonrpc: "2.0",
      id: 105,
      method: "tools/call",
      params: {
        name: "commit_disposition_order",
        arguments: {
          incident_id: "INC-TEST-001",
          approval_token: "INVALID_UNAPPROVED_TOKEN",
          expected_version: 1,
        },
      },
    },
  },
  {
    id: "initialize",
    label: "⑥ initialize (MCP 握手)",
    payload: {
      jsonrpc: "2.0",
      id: 100,
      method: "initialize",
      params: {
        protocolVersion: "2024-11-05",
        clientInfo: {
          name: "fab-supervisor-workbench",
          version: "1.0.0",
        },
      },
    },
  },
];

const EVAL_LEVEL_DEFS = [
  {
    level: "L1",
    name: "OCAP 混合检索消融 (BM25 + Dense RRF + Gate)",
    script: "scripts/eval_ocap_rag.py",
    dataset: "35 条查询 (25 规程 + 10 域外硬负例)",
    targetSla: "Hit@1 >= 88%, Recall@3 >= 95%, OOD 拒检 100%, P50 < 15 ms",
    keys: ["L1", "l1", "l1_ocap_rag", "ocap_rag", "rag"],
  },
  {
    level: "L2",
    name: "Multi-Agent 冲突仲裁架构消融 (YMS vs Static vs Full A2A)",
    script: "scripts/eval_multi_agent_ablation.py",
    dataset: "24 个高难场景 (覆盖冲突 A/B/C、快路径与弃权)",
    targetSla: "真凶 Top-1 >= 90%, 误停好腔室率下降 >= 60%, 引用零幻觉 100%",
    keys: ["L2", "l2", "l2_multi_agent_ablation", "l2_ablation", "multi_agent_ablation", "ablation"],
  },
  {
    level: "L3",
    name: "OR-Tools 运筹排程收益与红线硬拦截评测 (vs Greedy EDD)",
    script: "scripts/eval_dispatch_ortools.py",
    dataset: "17 个排程与追改场景 (12 合法三档负载 + 5 越权红线)",
    targetSla: "CP-SAT P95 < 150 ms, 较 Greedy EDD 热批延误降低 >= 20%, Q-Time 零额外报废, 违规硬拦截 100% (5/5)",
    keys: ["L3", "l3", "l3_ortools_dispatch", "l3_dispatch_ortools", "l3_ortools", "dispatch_ortools", "ortools"],
  },
  {
    level: "L4",
    name: "子服务宕机混沌降级 & 12 并发内存压测",
    script: "scripts/load_and_chaos_test.py",
    dataset: "FDC(:8001) 断连混沌注入 + 12 并发 60 请求压测",
    targetSla: "宕机 0 崩溃 (100% 保守降级), 并发错误率 0.0%, 稳态 RSS <= 128 MB (容器硬限 256 MB)",
    keys: ["L4", "l4", "l4_chaos_and_load", "l4_load_and_chaos", "l4_chaos", "load_and_chaos", "chaos"],
  },
];

function formatMetricVal(k, v) {
  if (v == null) return null;
  if (typeof v === "boolean") return v ? "PASS" : "FAIL";
  if (typeof v === "number") {
    const lk = k.toLowerCase();
    if (lk.includes("pct") || lk.includes("percent")) {
      return `${v.toFixed(1)}%`;
    }
    if (
      (lk.includes("rate") || lk.includes("hit") || lk.includes("recall") || lk.includes("acc") || lk.includes("precision")) &&
      v <= 1.0001
    ) {
      return `${(v * 100).toFixed(1)}%`;
    }
    if (lk.includes("ms")) return `${v.toFixed(1)} ms`;
    if (lk.includes("mb")) return `${v.toFixed(1)} MB`;
    return Number.isInteger(v) ? String(v) : v.toFixed(2);
  }
  if (typeof v === "string") return v;
  return null;
}

function summarizeMeasuredMetrics(sectionObj, level = "") {
  if (!sectionObj || typeof sectionObj !== "object") return null;

  const modesObj = sectionObj.modes && typeof sectionObj.modes === "object" ? sectionObj.modes : null;

  if (level === "L1" && modesObj?.hybrid) {
    const m = modesObj.hybrid;
    const pills = [];
    if (m.hit_at_1_pct != null) pills.push(`Hit@1 ${Number(m.hit_at_1_pct).toFixed(1)}%`);
    if (m.recall_at_3_pct != null) pills.push(`Recall@3 ${Number(m.recall_at_3_pct).toFixed(1)}%`);
    if (m.mrr_at_5 != null) pills.push(`MRR@5 ${Number(m.mrr_at_5).toFixed(2)}`);
    if (m.hard_negative_reject != null) {
      pills.push(`OOD拒检 ${m.hard_negative_reject} (${Number(m.hard_negative_reject_pct ?? 100).toFixed(0)}%)`);
    }
    if (m.p50_latency_ms != null) pills.push(`P50 ${Number(m.p50_latency_ms).toFixed(2)} ms`);
    const passed =
      Number(m.hit_at_1_pct ?? 0) >= 88 &&
      Number(m.recall_at_3_pct ?? 0) >= 95 &&
      Number(m.hard_negative_reject_pct ?? 0) >= 100;
    return { metricsList: pills, passed };
  }

  if (level === "L2" && modesObj?.full_a2a_arbitration) {
    const m = modesObj.full_a2a_arbitration;
    const pills = [];
    if (m.top1_accuracy != null) {
      pills.push(`Top-1 ${m.top1_accuracy} (${Number(m.top1_accuracy_pct ?? 0).toFixed(1)}%)`);
    }
    if (m.false_quarantine_count != null) {
      pills.push(`误停好腔 ${m.false_quarantine_count} (${Number(m.false_quarantine_rate_pct ?? 0).toFixed(1)}%)`);
    }
    if (sectionObj.false_quarantine_reduction_vs_static_pct != null) {
      pills.push(`误停降幅 -${Number(sectionObj.false_quarantine_reduction_vs_static_pct).toFixed(1)}%`);
    }
    if (m.citation_faithfulness != null) {
      pills.push(`零幻觉引用 ${m.citation_faithfulness} (${Number(m.citation_faithfulness_pct ?? 100).toFixed(0)}%)`);
    }
    if (m.p95_latency_ms != null) pills.push(`P95 ${Number(m.p95_latency_ms).toFixed(1)} ms`);
    const passed =
      Number(m.top1_accuracy_pct ?? 0) >= 90 &&
      Number(m.citation_faithfulness_pct ?? 0) >= 100 &&
      Number(m.false_quarantine_count ?? 1) === 0;
    return { metricsList: pills, passed };
  }

  if (level === "L3" && (sectionObj.feasible_or_optimal != null || sectionObj.hot_lot_delay_reduction_pct != null)) {
    const pills = [];
    if (sectionObj.feasible_or_optimal != null) pills.push(`最优求解 ${sectionObj.feasible_or_optimal}`);
    if (sectionObj.hot_lot_delay_reduction_pct != null) {
      pills.push(`Hot Lot 延误 -${Number(sectionObj.hot_lot_delay_reduction_pct).toFixed(2)}% (vs EDD)`);
    }
    if (sectionObj.total_q_time_rescued_lots != null) {
      pills.push(`Q-Time 抢救 ${Number(sectionObj.total_q_time_rescued_lots)} 批`);
    }
    if (sectionObj.total_setup_saved != null) {
      pills.push(`洗腔减少 ${Number(sectionObj.total_setup_saved)} 次`);
    }
    if (sectionObj.adversarial_intercept_rate != null) {
      pills.push(`红线硬拦截 ${sectionObj.adversarial_intercept_rate} (${Number(sectionObj.adversarial_intercept_pct ?? 100).toFixed(0)}%)`);
    }
    if (sectionObj.p95_solve_ms != null) pills.push(`P95 ${Number(sectionObj.p95_solve_ms).toFixed(2)} ms`);
    const passed =
      Number(sectionObj.adversarial_intercept_pct ?? 0) >= 100 &&
      Number(sectionObj.hot_lot_delay_reduction_pct ?? 0) >= 20 &&
      Number(sectionObj.p95_solve_ms ?? 999) < 150;
    return { metricsList: pills, passed };
  }

  if (level === "L4" && (sectionObj.chaos_outage_cases != null || sectionObj.peak_rss_mb != null)) {
    const pills = [];
    if (sectionObj.chaos_outage_cases != null) {
      pills.push(`断连降级 ${sectionObj.chaos_outage_cases} (${Number(sectionObj.chaos_safe_degrade_pct ?? 100).toFixed(0)}%)`);
    }
    if (sectionObj.error_rate_pct != null) pills.push(`并发错误率 ${Number(sectionObj.error_rate_pct).toFixed(1)}%`);
    if (sectionObj.qps != null) pills.push(`QPS ${Number(sectionObj.qps).toFixed(2)}`);
    if (sectionObj.bff_cpsat_mixed_load?.p95_latency_ms != null) {
      pills.push(`BFF+CP-SAT P95 ${Number(sectionObj.bff_cpsat_mixed_load.p95_latency_ms).toFixed(1)} ms`);
    }
    if (sectionObj.peak_rss_mb != null) pills.push(`压测 RSS ${Number(sectionObj.peak_rss_mb).toFixed(2)} MB`);
    if (sectionObj.rss_budget_mb != null) pills.push(`水位红线 <= ${Number(sectionObj.rss_budget_mb).toFixed(0)} MB`);
    const mixedOk = sectionObj.bff_cpsat_mixed_load
      ? Number(sectionObj.bff_cpsat_mixed_load.error_rate_pct ?? 1) === 0
      : true;
    const passed =
      Number(sectionObj.chaos_safe_degrade_pct ?? 0) >= 100 &&
      Number(sectionObj.error_rate_pct ?? 1) === 0 &&
      mixedOk &&
      sectionObj.rss_within_budget !== false;
    return { metricsList: pills, passed };
  }

  // Generic fallback: support nested mode objects like modes.hybrid / modes.full_a2a_arbitration
  const primarySub =
    modesObj?.hybrid ||
    modesObj?.full_a2a_arbitration ||
    sectionObj.hybrid ||
    sectionObj.hybrid_rrf ||
    sectionObj.full_a2a ||
    sectionObj.full_arbitration ||
    sectionObj.metrics ||
    sectionObj.summary ||
    null;

  const flatEntries = [];
  const collect = (obj, prefix = "") => {
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return;
    Object.entries(obj).forEach(([k, val]) => {
      if (["passed", "pass", "ok", "status", "name", "title", "script", "details", "cases", "rows", "adversarial_details", "modes", "per_category"].includes(k)) {
        return;
      }
      const formatted = formatMetricVal(k, val);
      if (formatted != null) {
        flatEntries.push(`${prefix}${k}: ${formatted}`);
      }
    });
  };

  if (primarySub && typeof primarySub === "object") {
    collect(primarySub);
  }
  collect(sectionObj);

  const unique = Array.from(new Set(flatEntries)).slice(0, 6);
  const passed =
    sectionObj.passed ??
    sectionObj.pass ??
    sectionObj.ok ??
    (sectionObj.status ? String(sectionObj.status).toLowerCase() === "pass" || String(sectionObj.status).toLowerCase() === "passed" : null);

  return {
    metricsList: unique,
    passed,
  };
}

const TELEMETRY_KEY_LABELS = {
  awaiting_hitl: "待人工签批",
  resolved: "仲裁锁定",
  approved: "已批准签发",
  rejected: "已驳回登记",
  fast_pass_normal: "0-Token 快路径",
  escalated_human_council: "弃权升级会诊",
  CONFLICT_A_CONFOUNDER: "冲突A·混杂证伪",
  CONFLICT_B_SUBTHRESHOLD: "冲突B·亚阈值漂移",
  CONFLICT_C_COMPOSITE: "冲突C·复合双源",
  NONE_OR_ALIGNED: "无冲突直通",
  none: "无冲突直通",
};

function formatTelemetryKey(k) {
  return TELEMETRY_KEY_LABELS[k] || k;
}

function formatShortIso(ts) {
  if (!ts) return "";
  return String(ts).replace("T", " ").replace("Z", " UTC").slice(0, 19);
}

function buildAgentCardDisplayList(supervisorCard, mesh) {
  const cards = [];
  if (supervisorCard) {
    cards.push({
      key: "supervisor",
      portLabel: ":8003 (总控网关)",
      online: true,
      statusLabel: "实时在线",
      rawStatus: "online",
      card: supervisorCard,
    });
  } else {
    cards.push({
      key: "supervisor",
      portLabel: ":8003 (总控网关)",
      online: true,
      statusLabel: "实时在线",
      rawStatus: "online",
      card: {
        agent_id: "fab-supervisor",
        name: "Semiconductor Fab Multi-Agent Supervisor",
        protocol_version: "a2a-fab-lite-1.0",
        stage: "arbitration_and_dispatch",
        capabilities: [
          "deterministic_conflict_detection",
          "bounded_round2_reverify",
          "physical_weighted_arbitration",
          "ortools_cpsat_dispatch",
          "hitl_optimistic_lock",
        ],
        endpoints: {
          agent_card: "/.well-known/agent.json",
          incidents_stream: "/api/supervisor/incidents/stream",
          mcp_rpc: "/api/mcp/rpc",
        },
        sla_timeout_ms: 25000,
      },
    });
  }

  const meshAgents = Array.isArray(mesh?.agents) ? mesh.agents : [];
  meshAgents.forEach((ag, i) => {
    const rawCard = ag.agent_card || ag.card || {
      agent_id: ag.agent_id || ag.id || `agent-${i + 1}`,
      name: ag.name || ag.title || "Downstream Fab Agent",
      protocol_version: ag.protocol_version || "a2a-fab-lite-1.0",
      stage: ag.stage || ag.role || "diagnostics",
      capabilities: ag.capabilities || [],
      endpoints: ag.endpoints || {
        agent_card: "/.well-known/agent.json",
        task_stream: "/a2a/tasks/stream",
      },
      sla_timeout_ms: ag.sla_timeout_ms || 15000,
    };
    const idStr = String(rawCard.agent_id || "").toLowerCase();
    if (idStr.includes("supervisor") && cards.length > 0) return;

    const rawStatus = String(ag.status || ag.live_status || "").toLowerCase();
    const online =
      ag.online === true ||
      ag.healthy === true ||
      ag.reachable === true ||
      ["online", "online_inprocess", "ok", "healthy", "ready", "live"].includes(rawStatus);
    const statusLabel =
      rawStatus === "online_inprocess"
        ? "进程内在线"
        : online
        ? "实时在线"
        : rawStatus === "ready_snapshot"
        ? "快照就绪"
        : "离线不可达";

    cards.push({
      key: rawCard.agent_id || `mesh-${i}`,
      portLabel: ag.base_url || ag.url || ag.default_base_url || (idStr.includes("fdc") ? ":8001" : idStr.includes("yms") ? ":8002" : "A2A Node"),
      online,
      statusLabel,
      rawStatus,
      card: rawCard,
    });
  });

  // Fallback placeholders if mesh hasn't returned downstream cards yet
  if (cards.length === 1) {
    cards.push(
      {
        key: "fdc-agent",
        portLabel: "http://127.0.0.1:8001",
        online: false,
        card: {
          agent_id: "fdc-agent",
          name: "Semiconductor Etch FDC Agent (LAM 9600)",
          protocol_version: "a2a-fab-lite-1.0",
          stage: "in_process_fdc",
          capabilities: [
            "sensor_zscore_72d",
            "pca_t2_spe",
            "causal_pruning",
            "stateless_threshold_override",
            "hybrid_manual_rag",
          ],
          endpoints: {
            agent_card: "/.well-known/agent.json",
            task_stream: "/a2a/tasks/stream",
          },
          sla_timeout_ms: 15000,
        },
      },
      {
        key: "yms-agent",
        portLabel: "http://127.0.0.1:8002",
        online: false,
        card: {
          agent_id: "yms-agent",
          name: "Semiconductor Wafer YMS Root-Cause Agent (WM-811K)",
          protocol_version: "a2a-fab-lite-1.0",
          stage: "post_process_yms",
          capabilities: [
            "onnx_wafer_vision",
            "vlm_composite_review",
            "fisher_bh_fdr_commonality",
            "exclude_confounder_drilldown",
            "sqlglot_readonly_duckdb",
          ],
          endpoints: {
            agent_card: "/.well-known/agent.json",
            task_stream: "/a2a/tasks/stream",
          },
          sla_timeout_ms: 15000,
        },
      }
    );
  }

  return cards;
}

export default function ProtocolAndEvalView({
  supervisorCard,
  mesh,
  observability,
  health,
  onRefreshAll,
  refreshing,
  onNavigateTab,
  onOpenKnowledge,
}) {
  const agentCards = useMemo(
    () => buildAgentCardDisplayList(supervisorCard, mesh),
    [supervisorCard, mesh]
  );
  const [selectedCardKey, setSelectedCardKey] = useState("supervisor");
  const [copiedKey, setCopiedKey] = useState("");
  const [showProtocolDebugger, setShowProtocolDebugger] = useState(false);

  // M2 Flywheel Sandbox Self-Check State
  const [flywheelVerifyBusy, setFlywheelVerifyBusy] = useState(false);
  const [localReplayCheck, setLocalReplayCheck] = useState(null);
  const [flywheelVerifyErr, setFlywheelVerifyErr] = useState("");

  // MCP JSON-RPC 2.0 Debugger State
  const [activePresetId, setActivePresetId] = useState("tools_list");
  const [rpcInput, setRpcInput] = useState(() =>
    JSON.stringify(MCP_RPC_PRESETS[0].payload, null, 2)
  );
  const [rpcResponse, setRpcResponse] = useState(null);
  const [rpcMeta, setRpcMeta] = useState(null);
  const [rpcBusy, setRpcBusy] = useState(false);

  // Lifecycle, AbortController & sequence guards (FAB-29)
  const mountedRef = useRef(true);
  const flywheelAbortRef = useRef(null);
  const flywheelSeqRef = useRef(0);
  const rpcAbortRef = useRef(null);
  const rpcSeqRef = useRef(0);
  const copyTimerRef = useRef(null);

  const [copyErrorKey, setCopyErrorKey] = useState("");

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (flywheelAbortRef.current) {
        flywheelAbortRef.current.abort();
        flywheelAbortRef.current = null;
      }
      if (rpcAbortRef.current) {
        rpcAbortRef.current.abort();
        rpcAbortRef.current = null;
      }
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!showProtocolDebugger && rpcAbortRef.current) {
      rpcAbortRef.current.abort();
      rpcAbortRef.current = null;
      rpcSeqRef.current += 1;
      setRpcBusy(false);
    }
  }, [showProtocolDebugger]);

  const currentCardEntry =
    agentCards.find((c) => c.key === selectedCardKey) || agentCards[0];

  const handleRunFlywheelVerify = async () => {
    if (flywheelAbortRef.current) {
      flywheelAbortRef.current.abort();
    }
    const controller = new AbortController();
    flywheelAbortRef.current = controller;
    const seq = ++flywheelSeqRef.current;

    setFlywheelVerifyBusy(true);
    setFlywheelVerifyErr("");
    try {
      const resp = await fetch(apiUrl("/api/evals/flywheel-verify"), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        signal: controller.signal,
      });
      if (controller.signal.aborted || !mountedRef.current || seq !== flywheelSeqRef.current) return;
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const data = await resp.json();
      if (controller.signal.aborted || !mountedRef.current || seq !== flywheelSeqRef.current) return;
      setLocalReplayCheck(data);
    } catch (err) {
      if (err?.name === "AbortError" || controller.signal.aborted || !mountedRef.current || seq !== flywheelSeqRef.current) {
        return;
      }
      setFlywheelVerifyErr(`飞轮自检失败：${err?.message || "网络异常"}`);
    } finally {
      if (mountedRef.current && seq === flywheelSeqRef.current) {
        if (flywheelAbortRef.current === controller) {
          flywheelAbortRef.current = null;
        }
        setFlywheelVerifyBusy(false);
      }
    }
  };

  const handleCopyJson = async (text, key) => {
    let copied = false;
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (!copied && typeof document !== "undefined") {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        copied = document.execCommand("copy");
        document.body.removeChild(ta);
      } catch {
        copied = false;
      }
    }
    if (!mountedRef.current) return;
    if (copyTimerRef.current) {
      clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    if (copied) {
      setCopyErrorKey("");
      setCopiedKey(key);
      copyTimerRef.current = setTimeout(() => {
        if (mountedRef.current) setCopiedKey("");
        copyTimerRef.current = null;
      }, 1600);
    } else {
      setCopiedKey("");
      setCopyErrorKey(key);
      copyTimerRef.current = setTimeout(() => {
        if (mountedRef.current) setCopyErrorKey("");
        copyTimerRef.current = null;
      }, 2200);
    }
  };

  const executeRpcPayload = async (rawJsonText) => {
    if (rpcAbortRef.current) {
      rpcAbortRef.current.abort();
    }
    const controller = new AbortController();
    rpcAbortRef.current = controller;
    const seq = ++rpcSeqRef.current;

    setRpcBusy(true);
    const t0 = performance.now();
    try {
      const parsed = JSON.parse(rawJsonText);
      const resp = await fetch(apiUrl("/api/mcp/rpc"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed),
        signal: controller.signal,
      });
      if (controller.signal.aborted || !mountedRef.current || seq !== rpcSeqRef.current) return;
      const rawText = await resp.text();
      if (controller.signal.aborted || !mountedRef.current || seq !== rpcSeqRef.current) return;
      const elapsed = Math.round(performance.now() - t0);
      let body;
      if (!rawText.trim()) {
        body = { raw_text: "" };
      } else {
        try {
          body = JSON.parse(rawText);
        } catch {
          body = { raw_text: rawText.slice(0, 4000) };
        }
      }
      setRpcMeta({ status: resp.status, ok: resp.ok, latencyMs: elapsed });
      setRpcResponse(body);
    } catch (err) {
      if (err?.name === "AbortError" || controller.signal.aborted || !mountedRef.current || seq !== rpcSeqRef.current) {
        return;
      }
      const elapsed = Math.round(performance.now() - t0);
      setRpcMeta({ status: 400, ok: false, latencyMs: elapsed });
      setRpcResponse({
        error: "JSON 解析失败或网络请求异常",
        detail: String(err.message || err),
      });
    } finally {
      if (mountedRef.current && seq === rpcSeqRef.current) {
        if (rpcAbortRef.current === controller) {
          rpcAbortRef.current = null;
        }
        setRpcBusy(false);
      }
    }
  };

  const handleSelectPresetAndSend = (preset) => {
    setActivePresetId(preset.id);
    const formatted = JSON.stringify(preset.payload, null, 2);
    setRpcInput(formatted);
    executeRpcPayload(formatted);
  };

  // Normalize Observability Fields
  const obs = observability || {};
  const memTelemetry = obs.memory || health?.memory || {};
  const rssMb = Number(
    obs.rss_mb ?? memTelemetry.rss_mb ?? health?.rss_mb ?? 0
  );
  const cgroupCurrentMb =
    memTelemetry.cgroup_current_mb != null
      ? Number(memTelemetry.cgroup_current_mb)
      : obs.cgroup_current_mb != null
      ? Number(obs.cgroup_current_mb)
      : health?.cgroup_current_mb != null
      ? Number(health.cgroup_current_mb)
      : null;
  const effectiveMemMb =
    memTelemetry.effective_mb != null
      ? Number(memTelemetry.effective_mb)
      : cgroupCurrentMb != null
      ? cgroupCurrentMb
      : rssMb;
  const rssTargetMb = Number(
    obs.rss_budget_mb ?? obs.rss_target_mb ?? memTelemetry.rss_budget_mb ?? obs.rss_limit_mb ?? 128
  );
  const containerLimitMb = Number(
    obs.container_mem_limit_mb ?? memTelemetry.container_mem_limit_mb ?? 256
  );
  const rssPct = effectiveMemMb > 0 ? Math.min(100, Math.round((effectiveMemMb / rssTargetMb) * 100)) : 0;
  const containerPct =
    effectiveMemMb > 0 ? Math.min(100, Math.round((effectiveMemMb / containerLimitMb) * 100)) : 0;
  const memDetailHint = [
    cgroupCurrentMb != null ? `cgroup 实占 ${cgroupCurrentMb.toFixed(1)} MB` : null,
    rssMb > 0 ? `进程 VmRSS ${rssMb.toFixed(1)} MB` : null,
    memTelemetry.rss_anon_mb != null ? `私有堆 ${Number(memTelemetry.rss_anon_mb).toFixed(1)} MB` : null,
    memTelemetry.rss_file_mb != null ? `共享库映射 ${Number(memTelemetry.rss_file_mb).toFixed(1)} MB` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const quotaObj = obs.quota || obs.llm_quota || {};
  const dailyLimit = Number(
    quotaObj.daily_limit ??
      quotaObj.limit ??
      obs.daily_llm_quota ??
      obs.daily_quota_limit ??
      300
  );
  const usedToday = Number(
    quotaObj.used_calls ??
      quotaObj.used ??
      quotaObj.used_today ??
      obs.llm_calls_today ??
      obs.quota_used_today ??
      0
  );
  const remainingQuota = Number(
    quotaObj.remaining_calls ??
      quotaObj.remaining ??
      obs.quota_remaining ??
      Math.max(0, dailyLimit - usedToday)
  );
  const remainingPct =
    dailyLimit > 0 ? Math.max(0, Math.min(100, Math.round((remainingQuota / dailyLimit) * 100))) : 100;
  const circuitOpen = Boolean(
    quotaObj.circuit_open ?? quotaObj.fallback_active ?? obs.circuit_breaker_open ?? remainingQuota <= 0
  );

  const benchRoot =
    obs.benchmark_summary ||
    obs.benchmarks ||
    obs.eval_summary ||
    obs.evals ||
    null;
  const benchMeta = obs.benchmark_meta || null;
  const benchmarkSourceLabel =
    benchMeta?.source || obs.benchmark_source || "logs/benchmark_summary.json";
  const benchmarkGeneratedAt =
    benchMeta?.generated_at || benchRoot?.generated_at || benchRoot?.timestamp || "最新实测";
  const benchmarkFileUpdatedAt = benchMeta?.file_updated_at
    ? formatShortIso(benchMeta.file_updated_at)
    : "";

  const routingBreakdown = obs.routing_breakdown || obs.status_counts || {};
  const conflictStats = obs.conflict_stats || obs.conflict_counts || {};
  const memoryFlywheel = obs.memory_flywheel || {};
  const storageStats = obs.storage || null;
  const storageTables = storageStats?.tables || {};
  const storageTotalMb =
    storageStats?.total_size_mb != null ? Number(storageStats.total_size_mb) : null;
  const storageTooltip = storageStats
    ? `SQLite 存储水位：主库 ${Number(storageStats.db_size_mb ?? 0).toFixed(2)} MB + WAL ${Number(storageStats.wal_size_mb ?? 0).toFixed(2)} MB（预算 <= ${Number(storageStats.storage_budget_mb ?? 64).toFixed(0)} MB）· 工单 ${Number(storageTables.incidents ?? 0)} / 事件 ${Number(storageTables.incident_events ?? 0)} / 审计 ${Number(storageTables.audit_events ?? 0)}`
    : "";
  const activeReplayCheck = localReplayCheck || obs.last_replay_check || null;
  const rejectCatEntries = Object.entries(memoryFlywheel.reject_category_breakdown || {});
  const totalIncidents =
    obs.total_incidents ??
    obs.incident_count ??
    Object.values(routingBreakdown).reduce((acc, v) => acc + (Number(v) || 0), 0);
  const simulatedIncidentsCount = Number(memoryFlywheel.simulated_incidents_count ?? 0);
  const allIncidentsCount = totalIncidents + simulatedIncidentsCount;
  const avgLatencyMs =
    obs.avg_latency_ms ??
    obs.latency_summary?.avg_latency_ms ??
    obs.latency_trends?.avg_ms ??
    null;
  const llmRuntime = obs.llm_runtime || {};
  const quotaDateUtc = llmRuntime.quota_date_utc || quotaObj.quota_date || "";
  const todayTokens = Number(
    llmRuntime.today_tokens ??
      quotaObj.total_tokens ??
      obs.total_tokens ??
      obs.token_trends?.total_tokens ??
      0
  );
  const allTimeTokens = Number(
    llmRuntime.all_time_tokens ??
      quotaObj.all_time_tokens ??
      obs.all_time_tokens ??
      todayTokens
  );
  const llmInvokedIncidents = Number(
    llmRuntime.llm_invoked_incidents ?? quotaObj.llm_invoked_incidents ?? 0
  );
  const deterministicIncidents = Number(
    llmRuntime.deterministic_incidents ??
      quotaObj.deterministic_incidents ??
      Math.max(0, totalIncidents - llmInvokedIncidents)
  );
  const llmMode =
    llmRuntime.mode ||
    (llmRuntime.llm_configured === true
      ? "llm_hybrid"
      : llmRuntime.llm_configured === false
      ? "deterministic_only"
      : usedToday > 0 || allTimeTokens > 0
      ? "llm_hybrid"
      : "deterministic_only");
  const llmModeLabel =
    llmRuntime.mode_label ||
    (llmMode === "llm_hybrid" ? "DeepSeek + 确定性双轨" : "确定性引擎（未配 LLM Key）");
  const llmModeDetailLine =
    llmMode === "deterministic_only"
      ? `推理引擎：${llmModeLabel} · 历史 ${totalIncidents} 单均走确定性零幻觉闭环（0 Token）`
      : llmInvokedIncidents > 0
      ? `推理引擎：${llmModeLabel}${llmRuntime.model ? ` (${llmRuntime.model})` : ""} · 历史 LLM ${llmInvokedIncidents} 单 / 确定性 ${deterministicIncidents} 单`
      : `推理引擎：${llmModeLabel}${llmRuntime.model ? ` (${llmRuntime.model})` : ""} · 今日尚无 LLM 调用，历史 ${deterministicIncidents} 单由确定性引擎闭环`;
  const tokenSummaryLabel =
    allTimeTokens > 0 && todayTokens !== allTimeTokens
      ? `今日 Token ${todayTokens} / 累计 ${allTimeTokens}`
      : allTimeTokens > 0
      ? `累计 Token ${allTimeTokens}`
      : "今日/累计 Token 0 (确定性)";
  const tokenSummaryTooltip = `配额日期 ${quotaDateUtc || "UTC 今日"}：今日 LLM 调用 ${usedToday} 次、消耗 ${todayTokens} Token；全历史累计消耗 ${allTimeTokens} Token（历史生产工单 ${totalIncidents} 单中，LLM 参与 ${llmInvokedIncidents} 单、确定性/0-Token 快路径 ${deterministicIncidents} 单）。`;

  const evalRows = useMemo(() => {
    return EVAL_LEVEL_DEFS.map((row) => {
      let matchedSection = null;
      if (benchRoot && typeof benchRoot === "object") {
        if (Array.isArray(benchRoot.levels)) {
          matchedSection = benchRoot.levels.find(
            (x) => String(x.level || x.id || "").toUpperCase() === row.level
          );
        } else {
          for (const k of row.keys) {
            if (benchRoot[k] && typeof benchRoot[k] === "object") {
              matchedSection = benchRoot[k];
              break;
            }
          }
        }
      }
      const parsed = summarizeMeasuredMetrics(matchedSection, row.level);
      return { row, parsed };
    });
  }, [benchRoot]);

  const passedLevelsCount =
    benchMeta?.passed_count ??
    evalRows.filter((e) => e.parsed && e.parsed.metricsList.length > 0 && e.parsed.passed !== false).length;
  const a2aMeshStatusSummary = formatA2AMeshStatusSummary(agentCards);

  return (
    <div className="p-3 sm:p-4 space-y-4 max-w-[1600px] mx-auto">
      {/* 1. Plain-Chinese Purpose Guide & Cross-Page Next-Action Header (Single Primary CTA) */}
      <div className="flex flex-wrap items-center justify-between gap-3 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl px-4 py-3 shadow-sm">
        <div className="min-w-0 space-y-0.5">
          <div className="flex items-center gap-2">
            <Award className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
            <h2 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100">
              评测证据链与系统健康看板
            </h2>
          </div>
          <p className="text-[11px] text-slate-600 dark:text-slate-400">
            一屏核验 L1–L4 离线量化门禁、M2 坏案例避坑回放飞轮与 2GB 服务器内存/配额水位，底层 A2A/MCP 调试台按需展开。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {onOpenKnowledge && (
            <button
              type="button"
              onClick={onOpenKnowledge}
              className="px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700 text-xs font-medium text-slate-700 dark:text-slate-200 inline-flex items-center gap-1 transition"
            >
              <BookOpen className="w-3.5 h-3.5" />
              <span>管理知识与避坑库</span>
            </button>
          )}
          {onNavigateTab && (
            <button
              type="button"
              onClick={() => onNavigateTab("workbench")}
              className="px-2.5 py-1 rounded-lg border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700 text-xs font-medium text-slate-700 dark:text-slate-200 inline-flex items-center gap-1 transition"
            >
              <span>返回总控仲裁</span>
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
          )}
          <button
            type="button"
            onClick={onRefreshAll}
            disabled={refreshing}
            className="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs font-semibold inline-flex items-center gap-1.5 shadow-sm transition"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${refreshing ? "animate-spin" : ""}`} />
            <span>刷新评测与水位</span>
          </button>
        </div>
      </div>

      {/* 2. Conclusion-First 3-Card Health & Flywheel Strip */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {/* Card A: L1~L4 Benchmark Gate & Provenance */}
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
              <Award className="w-4 h-4 text-indigo-500" />
              L1–L4 离线评测总览
            </span>
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                passedLevelsCount === EVAL_LEVEL_DEFS.length
                  ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
                  : "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
              }`}
            >
              {passedLevelsCount}/{EVAL_LEVEL_DEFS.length} 项过线
            </span>
          </div>

          <div className="grid grid-cols-4 gap-1.5 text-center">
            {evalRows.map(({ row, parsed }) => {
              const ok = Boolean(parsed && parsed.metricsList.length > 0 && parsed.passed !== false);
              return (
                <div
                  key={row.level}
                  className={`py-1.5 rounded-lg border text-[11px] font-mono font-bold ${
                    ok
                      ? "bg-emerald-50/70 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-500/30 text-emerald-700 dark:text-emerald-300"
                      : "bg-slate-50 dark:bg-slate-950 border-slate-200 dark:border-slate-800 text-slate-500"
                  }`}
                >
                  {row.level} {ok ? "✓" : "·"}
                </div>
              );
            })}
          </div>

          <div className="text-[11px] text-slate-500 dark:text-slate-400 space-y-0.5 pt-0.5">
            <div className="truncate font-mono" title={benchmarkSourceLabel}>
              基线来源：{benchmarkSourceLabel}
            </div>
            <div>
              实测日期：{benchmarkGeneratedAt}
              {benchmarkFileUpdatedAt ? ` · 文件更新 ${benchmarkFileUpdatedAt}` : ""}
            </div>
          </div>
        </div>

        {/* Card B: M2 Bad-Case Replay Flywheel Observability */}
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
              <ShieldCheck className="w-4 h-4 text-emerald-500" />
              M2 坏案例回放飞轮
            </span>
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                memoryFlywheel.zero_verified_pollution === false
                  ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-300"
                  : "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
              }`}
            >
              {memoryFlywheel.zero_verified_pollution === false ? "隔离异常" : "零污染隔离"}
            </span>
          </div>

          <div className="grid grid-cols-3 gap-1.5 text-center font-mono">
            <div className="p-1.5 rounded bg-emerald-50/60 dark:bg-emerald-950/25 border border-emerald-200/70 dark:border-emerald-500/25">
              <div className="text-[10px] font-sans text-slate-500">已验案例</div>
              <div className="text-sm font-extrabold text-emerald-700 dark:text-emerald-300">
                {Number(memoryFlywheel.verified_cases_count ?? 0)}
              </div>
            </div>
            <div className="p-1.5 rounded bg-amber-50/60 dark:bg-amber-950/25 border border-amber-200/70 dark:border-amber-500/25">
              <div className="text-[10px] font-sans text-slate-500">避坑条目</div>
              <div className="text-sm font-extrabold text-amber-700 dark:text-amber-300">
                {Number(memoryFlywheel.pitfall_cases_count ?? 0)}
              </div>
            </div>
            <div className="p-1.5 rounded bg-indigo-50/60 dark:bg-indigo-950/25 border border-indigo-200/70 dark:border-indigo-500/25">
              <div className="text-[10px] font-sans text-slate-500">避坑命中</div>
              <div className="text-sm font-extrabold text-indigo-700 dark:text-indigo-300">
                {Number(memoryFlywheel.total_pitfall_hits ?? 0)}
              </div>
            </div>
          </div>

          {rejectCatEntries.length > 0 && (
            <div className="flex flex-wrap gap-1 text-[10px]">
              {rejectCatEntries.slice(0, 3).map(([cat, cnt]) => (
                <span
                  key={cat}
                  className="px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-500/10 border border-amber-200/80 dark:border-amber-500/30 text-amber-800 dark:text-amber-200"
                >
                  {formatRejectCategoryLabel(cat, "其他驳回")}：{cnt}
                </span>
              ))}
            </div>
          )}

          <div className="flex flex-wrap items-center justify-between gap-1.5 pt-1 border-t border-slate-100 dark:border-slate-800">
            <button
              type="button"
              disabled={flywheelVerifyBusy}
              onClick={handleRunFlywheelVerify}
              className="px-2 py-1 rounded-md border border-indigo-300 dark:border-indigo-500/40 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-500/15 dark:hover:bg-indigo-500/30 text-indigo-700 dark:text-indigo-200 text-[11px] font-semibold inline-flex items-center gap-1 disabled:opacity-50"
            >
              <PlayCircle className="w-3.5 h-3.5" />
              <span>{flywheelVerifyBusy ? "沙箱校验中..." : "沙箱回放自检"}</span>
            </button>
            <a
              href={apiUrl("/api/evals/bad-cases.jsonl")}
              target="_blank"
              rel="noreferrer"
              className="px-2 py-1 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 hover:bg-slate-100 dark:bg-slate-800 dark:hover:bg-slate-700 text-[11px] text-slate-700 dark:text-slate-200 inline-flex items-center gap-1"
            >
              <Download className="w-3 h-3" />
              <span>导出避坑集</span>
            </a>
          </div>

          {activeReplayCheck && (
            <div
              className={`text-[10px] font-medium ${
                activeReplayCheck.ok
                  ? "text-emerald-700 dark:text-emerald-300"
                  : "text-rose-600 dark:text-rose-300"
              }`}
            >
              {activeReplayCheck.ok
                ? `最近沙箱回放 4/4 通过（${activeReplayCheck.duration_ms} ms · ${formatShortIso(activeReplayCheck.checked_at)}）`
                : "最近一次沙箱回放校验异常"}
            </div>
          )}
          {flywheelVerifyErr && (
            <div className="text-[10px] text-rose-600 dark:text-rose-300">{flywheelVerifyErr}</div>
          )}
        </div>

        {/* Card C: 2GB Runtime Watermark, Quota & Routing Summary */}
        <div className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 shadow-sm space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-bold text-slate-800 dark:text-slate-100 flex items-center gap-1.5">
              <Gauge className="w-4 h-4 text-sky-500" />
              2GB 运行水位与配额熔断
            </span>
            <span
              className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                circuitOpen
                  ? "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
                  : effectiveMemMb <= rssTargetMb
                  ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
                  : "bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-200"
              }`}
            >
              {circuitOpen ? "配额已降级" : effectiveMemMb <= rssTargetMb ? "健康充裕" : "偏高关注"}
            </span>
          </div>

          <div className="space-y-1.5 text-[11px]">
            <div className="flex items-center justify-between font-mono" title={memDetailHint || undefined}>
              <span className="text-slate-600 dark:text-slate-300">
                {cgroupCurrentMb != null ? "服务常驻 (cgroup)" : "Supervisor 内存"}
              </span>
              <span className="font-bold text-slate-900 dark:text-slate-100">
                {effectiveMemMb > 0 ? `${effectiveMemMb.toFixed(1)} MB` : "-- MB"}{" "}
                <span className="font-normal text-slate-400">/ {rssTargetMb} MB 安全 ({containerLimitMb} MB 硬限)</span>
              </span>
            </div>
            {cgroupCurrentMb != null && (
              <div className="flex items-center justify-between font-mono text-[10px] text-slate-500 dark:text-slate-400">
                <span>进程映射 VmRSS：{rssMb.toFixed(1)} MB</span>
                <span>
                  {memTelemetry.rss_anon_mb != null && memTelemetry.rss_file_mb != null
                    ? `堆 ${Number(memTelemetry.rss_anon_mb).toFixed(1)} + 共享 ${Number(memTelemetry.rss_file_mb).toFixed(1)} MB`
                    : `与 cgroup 差值 ${Number(memTelemetry.delta_vs_cgroup_mb ?? rssMb - cgroupCurrentMb).toFixed(1)} MB`}
                </span>
              </div>
            )}
            <div className="h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
              <div
                className={`h-full rounded-full transition-all ${
                  effectiveMemMb <= rssTargetMb
                    ? "bg-sky-500"
                    : effectiveMemMb <= containerLimitMb
                    ? "bg-amber-500"
                    : "bg-rose-500"
                }`}
                style={{ width: `${containerPct}%` }}
              />
            </div>

            <div
              className="flex items-center justify-between font-mono pt-1"
              title={
                quotaDateUtc
                  ? `按 UTC 自然日（${quotaDateUtc}）每日零点重置，仅计入当日实时 LLM 调用`
                  : "按 UTC 自然日重置，仅计入当日实时 LLM 调用"
              }
            >
              <span className="text-slate-600 dark:text-slate-300 flex items-center gap-1">
                <Zap className="w-3 h-3 text-amber-500" />
                今日 LLM 配额 (UTC)
              </span>
              <span className="font-bold text-slate-900 dark:text-slate-100">
                剩余 {remainingQuota}/{dailyLimit} 次 ({remainingPct}%)
              </span>
            </div>
            <div className="h-2 rounded-full bg-slate-200 dark:bg-slate-800 overflow-hidden">
              <div
                className={`h-full rounded-full transition-all ${
                  remainingPct > 20 ? "bg-emerald-500" : "bg-amber-500"
                }`}
                style={{ width: `${remainingPct}%` }}
              />
            </div>
            <div
              className="text-[10px] text-slate-500 dark:text-slate-400 truncate"
              title={llmModeDetailLine}
            >
              {llmModeDetailLine}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-1 pt-1 border-t border-slate-100 dark:border-slate-800 text-[10px] text-slate-500 dark:text-slate-400 font-mono">
            <span
              title={
                simulatedIncidentsCount > 0
                  ? `历史累计生产主库 ${totalIncidents} 单 + 隔离实测沙箱 ${simulatedIncidentsCount} 单 = 台账总计 ${allIncidentsCount} 单（飞轮与路由统计默认排除仿真沙箱）`
                  : `历史累计生产主库工单 ${totalIncidents} 单`
              }
            >
              {simulatedIncidentsCount > 0
                ? `累计生产工单 ${totalIncidents} (+${simulatedIncidentsCount} 实测)`
                : `累计生产工单 ${totalIncidents}`}
            </span>
            <span>均耗 {avgLatencyMs != null && Number(avgLatencyMs) > 0 ? `${Number(avgLatencyMs).toFixed(1)} ms` : "--"}</span>
            <span>审计 {Number(memoryFlywheel.audit_events_count ?? 0)} 条</span>
            {storageTotalMb != null && (
              <span title={storageTooltip}>
                SQLite {storageTotalMb.toFixed(2)} MB
              </span>
            )}
            <span title={tokenSummaryTooltip}>{tokenSummaryLabel}</span>
          </div>
          {Object.keys({ ...routingBreakdown, ...conflictStats }).length > 0 && (
            <div className="flex flex-wrap gap-1 text-[10px]">
              {Object.entries({ ...routingBreakdown, ...conflictStats })
                .slice(0, 4)
                .map(([k, v]) => (
                  <span
                    key={k}
                    className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
                  >
                    {formatTelemetryKey(k)}：<strong className="font-mono">{String(v)}</strong>
                  </span>
                ))}
            </div>
          )}
        </div>
      </div>

      {/* 3. L1 ~ L4 Four-Dimensional Evaluation Benchmark Table (Above the Fold) */}
      <section className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm overflow-hidden">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Activity className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
            <h3 className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100">
              L1 ~ L4 四维量化评测实测指标表
            </h3>
            <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-slate-800 font-mono text-[10px] text-slate-600 dark:text-slate-300">
              {benchmarkSourceLabel}
            </span>
          </div>
          <span className="text-[11px] font-mono text-slate-500 dark:text-slate-400">
            {benchRoot
              ? `实测快照: ${benchmarkGeneratedAt}${benchmarkFileUpdatedAt ? ` · 更新于 ${benchmarkFileUpdatedAt}` : ""}`
              : "独立隔离 SQLite 评测体系"}
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-xs text-left">
            <thead className="bg-slate-50 dark:bg-slate-950 text-slate-600 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
              <tr>
                <th className="py-2.5 px-3 w-16">层级</th>
                <th className="py-2.5 px-3">评测维度与脚本</th>
                <th className="py-2.5 px-3">样本规模</th>
                <th className="py-2.5 px-3">验收门禁 (Target SLA)</th>
                <th className="py-2.5 px-3">实测核心指标</th>
                <th className="py-2.5 px-3 w-24 text-center">门禁状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200/80 dark:divide-slate-800">
              {evalRows.map(({ row, parsed }) => (
                <tr key={row.level} className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30">
                  <td className="py-2.5 px-3 font-mono font-extrabold text-indigo-700 dark:text-indigo-300">
                    {row.level}
                  </td>
                  <td className="py-2.5 px-3">
                    <div className="font-bold text-slate-900 dark:text-slate-100">{row.name}</div>
                    <div className="font-mono text-[10px] text-slate-500 mt-0.5">{row.script}</div>
                  </td>
                  <td className="py-2.5 px-3 text-[11px] text-slate-600 dark:text-slate-300">
                    {row.dataset}
                  </td>
                  <td className="py-2.5 px-3 font-mono text-[11px] text-slate-700 dark:text-slate-300">
                    {row.targetSla}
                  </td>
                  <td className="py-2.5 px-3">
                    {parsed && parsed.metricsList.length > 0 ? (
                      <div className="flex flex-wrap gap-1">
                        {parsed.metricsList.map((m) => (
                          <span
                            key={m}
                            className="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-500/15 border border-indigo-200 dark:border-indigo-500/30 font-mono text-[10px] font-semibold text-indigo-900 dark:text-indigo-200"
                          >
                            {m}
                          </span>
                        ))}
                      </div>
                    ) : (
                      <span className="text-[11px] text-slate-400 dark:text-slate-500 font-mono">
                        待运行评测脚本生成 benchmark_summary.json
                      </span>
                    )}
                  </td>
                  <td className="py-2.5 px-3 text-center">
                    {parsed && parsed.metricsList.length > 0 ? (
                      <span
                        className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-bold ${
                          parsed.passed === false
                            ? "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-300"
                            : "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
                        }`}
                      >
                        <CheckCircle2 className="w-3 h-3" />
                        {parsed.passed === false ? "需复核" : "PASS"}
                      </span>
                    ) : (
                      <span className="inline-block px-2 py-0.5 rounded-full text-[10px] font-mono bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-400">
                        READY
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* 4. Progressive Disclosure: Collapsible A2A AgentCard & FastMCP JSON-RPC 2.0 Debugger */}
      <section className="bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-800 rounded-xl shadow-sm overflow-hidden">
        <button
          type="button"
          onClick={() => setShowProtocolDebugger((v) => !v)}
          className="w-full px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-left hover:bg-slate-50 dark:hover:bg-slate-800/40 transition"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Network className="w-4 h-4 text-slate-500 dark:text-slate-400" />
            <span className="text-xs sm:text-sm font-bold text-slate-900 dark:text-slate-100">
              底层协议契约与 MCP 实时调试台
            </span>
            <span className="text-[11px] text-slate-500 dark:text-slate-400">
              {a2aMeshStatusSummary} · {MCP_RPC_PRESETS.length} 个 FastMCP JSON-RPC 2.0 预设工具
            </span>
          </div>
          <span className="inline-flex items-center gap-1 text-xs font-semibold text-indigo-600 dark:text-indigo-400">
            <span>{showProtocolDebugger ? "收起工程调试台" : "展开工程调试台"}</span>
            {showProtocolDebugger ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
          </span>
        </button>

        {showProtocolDebugger && (
          <div className="p-3.5 border-t border-slate-200 dark:border-slate-800 grid grid-cols-1 lg:grid-cols-12 gap-4">
            {/* 4.1 Standard A2A AgentCard Inspector */}
            <div className="lg:col-span-5 bg-slate-50/70 dark:bg-slate-950/40 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 flex flex-col space-y-3 min-w-0">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-bold text-slate-900 dark:text-slate-100">
                  <FileJson className="w-4 h-4 text-indigo-600 dark:text-indigo-400" />
                  <span>标准 A2A AgentCard 协议契约 (/.well-known/agent.json)</span>
                </div>
                <span className="px-1.5 py-0.5 rounded font-mono text-[10px] bg-indigo-50 text-indigo-700 dark:bg-indigo-500/15 dark:text-indigo-300">
                  a2a-fab-lite-1.0
                </span>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-1.5">
                {agentCards.map((entry) => {
                  const active = entry.key === currentCardEntry?.key;
                  return (
                    <button
                      key={entry.key}
                      type="button"
                      onClick={() => setSelectedCardKey(entry.key)}
                      className={`p-2 rounded-lg border text-left transition min-w-0 ${
                        active
                          ? "bg-indigo-50 dark:bg-indigo-500/15 border-indigo-500 dark:border-indigo-400 shadow-sm"
                          : "bg-white dark:bg-slate-900 border-slate-200 dark:border-slate-800 hover:bg-slate-100 dark:hover:bg-slate-800/70"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-1">
                        <span className="font-mono text-[11px] font-bold text-slate-900 dark:text-slate-100 truncate">
                          {entry.card.agent_id}
                        </span>
                        <span
                          title={entry.statusLabel || (entry.online ? "在线" : "快照就绪")}
                          className={`w-2 h-2 rounded-full shrink-0 ${
                            entry.online
                              ? "bg-emerald-500"
                              : entry.rawStatus === "unreachable"
                              ? "bg-amber-500"
                              : "bg-sky-500"
                          }`}
                        />
                      </div>
                      <div className="flex items-center justify-between gap-1 text-[10px] font-mono text-slate-500 dark:text-slate-400 mt-0.5">
                        <span className="truncate">{entry.portLabel}</span>
                        {entry.statusLabel && (
                          <span className="shrink-0 text-[9px] font-sans">{entry.statusLabel}</span>
                        )}
                      </div>
                    </button>
                  );
                })}
              </div>

              {currentCardEntry && (
                <div className="flex-1 flex flex-col space-y-2 min-w-0">
                  <div className="flex flex-wrap gap-1">
                    {(currentCardEntry.card.capabilities || []).map((cap) => (
                      <span
                        key={cap}
                        className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 font-mono text-[10px] text-slate-700 dark:text-slate-300"
                      >
                        {cap}
                      </span>
                    ))}
                  </div>

                  <div className="relative flex-1">
                    <button
                      type="button"
                      onClick={() =>
                        handleCopyJson(
                          JSON.stringify(currentCardEntry.card, null, 2),
                          currentCardEntry.key
                        )
                      }
                      className="absolute top-2 right-2 px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-100 text-[10px] font-mono inline-flex items-center gap-1"
                    >
                      {copiedKey === currentCardEntry.key ? (
                        <>
                          <Check className="w-3 h-3 text-emerald-400" />
                          已复制
                        </>
                      ) : copyErrorKey === currentCardEntry.key ? (
                        <>
                          <Copy className="w-3 h-3 text-amber-400" />
                          请手动复制
                        </>
                      ) : (
                        <>
                          <Copy className="w-3 h-3" />
                          复制 JSON
                        </>
                      )}
                    </button>
                    <pre className="p-3 rounded-lg bg-slate-950 text-emerald-300 border border-slate-800 font-mono text-[11px] leading-relaxed overflow-auto max-h-72">
                      {JSON.stringify(currentCardEntry.card, null, 2)}
                    </pre>
                  </div>
                </div>
              )}
            </div>

            {/* 4.2 Interactive FastMCP JSON-RPC 2.0 Debugger */}
            <div className="lg:col-span-7 bg-slate-50/70 dark:bg-slate-950/40 border border-slate-200 dark:border-slate-800 rounded-xl p-3.5 flex flex-col space-y-3 min-w-0">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-xs font-bold text-slate-900 dark:text-slate-100">
                  <Terminal className="w-4 h-4 text-emerald-600 dark:text-emerald-400" />
                  <span>交互式 FastMCP JSON-RPC 2.0 调试器 (POST /api/mcp/rpc)</span>
                </div>
                <span className="text-[10px] font-mono text-slate-500 dark:text-slate-400">
                  点击预设气泡一键发送 RPC 请求
                </span>
              </div>

              <div className="flex flex-wrap gap-1.5">
                {MCP_RPC_PRESETS.map((preset) => {
                  const active = activePresetId === preset.id;
                  return (
                    <button
                      key={preset.id}
                      type="button"
                      onClick={() => handleSelectPresetAndSend(preset)}
                      className={`px-2 py-1 rounded-md border text-[11px] font-mono font-medium transition ${
                        preset.adversarial
                          ? active
                            ? "bg-rose-600 text-white border-rose-600"
                            : "bg-rose-50 text-rose-800 border-rose-300 hover:bg-rose-100 dark:bg-rose-950/40 dark:hover:bg-rose-900/60 dark:text-rose-200 dark:border-rose-500/50"
                          : active
                          ? "bg-indigo-600 text-white border-indigo-600"
                          : "bg-white text-slate-700 border-slate-200 hover:bg-slate-100 dark:bg-slate-800/80 dark:hover:bg-slate-700 dark:text-slate-200 dark:border-slate-700"
                      }`}
                    >
                      {preset.label}
                    </button>
                  );
                })}
              </div>

              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 flex-1 min-w-0">
                <div className="flex flex-col space-y-1.5 min-w-0">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-slate-600 dark:text-slate-300">
                      JSON-RPC 2.0 请求载荷
                    </span>
                    <button
                      type="button"
                      disabled={rpcBusy}
                      onClick={() => executeRpcPayload(rpcInput)}
                      className="px-2.5 py-0.5 rounded bg-emerald-600 hover:bg-emerald-500 disabled:opacity-50 text-white font-semibold inline-flex items-center gap-1"
                    >
                      <Send className="w-3 h-3" />
                      <span>{rpcBusy ? "发送中..." : "发送请求"}</span>
                    </button>
                  </div>
                  <textarea
                    value={rpcInput}
                    onChange={(e) => setRpcInput(e.target.value)}
                    rows={11}
                    spellCheck={false}
                    aria-label="MCP JSON-RPC 2.0 请求体"
                    className="w-full flex-1 p-2.5 rounded-lg bg-slate-950 text-sky-300 border border-slate-800 font-mono text-[11px] leading-relaxed resize-y"
                  />
                </div>

                <div className="flex flex-col space-y-1.5 min-w-0">
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-slate-600 dark:text-slate-300">
                      原始 JSON-RPC 2.0 响应
                    </span>
                    {rpcMeta && (
                      <span
                        className={`px-1.5 py-0.5 rounded font-mono text-[10px] font-bold ${
                          rpcMeta.ok
                            ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300"
                            : "bg-rose-100 text-rose-800 dark:bg-rose-500/20 dark:text-rose-300"
                        }`}
                      >
                        HTTP {rpcMeta.status} · {rpcMeta.latencyMs} ms
                      </span>
                    )}
                  </div>
                  <pre className="w-full flex-1 p-2.5 rounded-lg bg-slate-950 text-amber-200 border border-slate-800 font-mono text-[11px] leading-relaxed overflow-auto max-h-64 md:max-h-72">
                    {rpcResponse
                      ? JSON.stringify(rpcResponse, null, 2)
                      : '// 点击上方任一预设按钮或「发送请求」即可实时调用 POST /api/mcp/rpc'}
                  </pre>
                </div>
              </div>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
