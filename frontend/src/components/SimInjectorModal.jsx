import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Cpu,
  Dices,
  Download,
  ExternalLink,
  FlaskConical,
  Lock,
  RefreshCw,
  ShieldCheck,
  Trash2,
  Waves,
  X,
} from "lucide-react";
import {
  AUTH_KEYS_CHANGED_EVENT,
  apiUrl,
  buildApproverHeaders,
  readApproverApiKey,
  writeApproverApiKey,
} from "../utils/apiBase.js";
import { readHttpError } from "../utils/httpError.js";

const DEFAULT_CHAMBERS = [
  "ETCH-01:CH-A",
  "ETCH-01:CH-B",
  "ETCH-02:CH-A",
  "ETCH-02:CH-B",
  "ETCH-03:CH-A",
  "ETCH-03:CH-B",
];

export default function SimInjectorModal({
  open,
  onClose,
  approverKeyRequired = false,
  activeSimCount = 0,
  onInjected,
  onResetDone,
  onLaunchLiveConsultation,
  onJumpToYms,
  onJumpToFdc,
}) {
  const [templates, setTemplates] = useState([]);
  const [chambers, setChambers] = useState(DEFAULT_CHAMBERS);
  const [references, setReferences] = useState([]);
  const [loadingTpl, setLoadingTpl] = useState(false);

  const [injectMode, setInjectMode] = useState("random_blind");
  const [sealCustom, setSealCustom] = useState(true);
  const [templateId, setTemplateId] = useState("conflict_b_subthreshold");
  const [targetChamber, setTargetChamber] = useState("ETCH-01:CH-B");
  const [confounderChamber, setConfounderChamber] = useState("ETCH-02:CH-A");
  const [alpha, setAlpha] = useState(0.48);
  const [affectedLots, setAffectedLots] = useState(4);
  const [seed, setSeed] = useState(() => Math.floor(100000 + Math.random() * 899999));

  const [showRefs, setShowRefs] = useState(false);
  const [busy, setBusy] = useState(false);
  const [resetBusy, setResetBusy] = useState(false);
  const [tplErr, setTplErr] = useState("");
  const [errMsg, setErrMsg] = useState("");
  const [result, setResult] = useState(null);
  const [resetInfo, setResetInfo] = useState("");
  const [approverKeyInput, setApproverKeyInput] = useState(() => readApproverApiKey());

  useEffect(() => {
    const syncKey = () => setApproverKeyInput(readApproverApiKey());
    window.addEventListener(AUTH_KEYS_CHANGED_EVENT, syncKey);
    return () => window.removeEventListener(AUTH_KEYS_CHANGED_EVENT, syncKey);
  }, []);

  const tplAbortRef = useRef(null);
  const injectAbortRef = useRef(null);
  const resetAbortRef = useRef(null);

  const loadTemplates = useCallback(async () => {
    if (tplAbortRef.current) tplAbortRef.current.abort();
    const ctrl = new AbortController();
    tplAbortRef.current = ctrl;
    setLoadingTpl(true);
    setTplErr("");
    try {
      const resp = await fetch(apiUrl("/api/sim/templates"), { signal: ctrl.signal });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const data = await resp.json();
      if (tplAbortRef.current !== ctrl) return;
      const list = Array.isArray(data?.templates) ? data.templates : [];
      setTemplates(list);
      if (Array.isArray(data?.etch_chambers) && data.etch_chambers.length > 0) {
        setChambers(data.etch_chambers);
      }
      if (Array.isArray(data?.references)) setReferences(data.references);
      const def = list.find((t) => t.template_id === "conflict_b_subthreshold") || list[0];
      if (def) {
        setTemplateId(def.template_id);
        if (def.allow_chamber_pick && def.default_chamber) setTargetChamber(def.default_chamber);
        if (def.default_confounder) setConfounderChamber(def.default_confounder);
        setAlpha(Number(def.default_alpha ?? 0.9));
      } else {
        setTplErr("未获取到可用物理故障模板，请稍后重试。");
      }
    } catch (err) {
      if (err?.name === "AbortError" || tplAbortRef.current !== ctrl) return;
      setTplErr(`加载故障机理模板失败：${err?.message || "网络异常"}`);
    } finally {
      if (tplAbortRef.current === ctrl) {
        tplAbortRef.current = null;
        setLoadingTpl(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      if (tplAbortRef.current) {
        tplAbortRef.current.abort();
        tplAbortRef.current = null;
      }
      if (injectAbortRef.current) {
        injectAbortRef.current.abort();
        injectAbortRef.current = null;
      }
      if (resetAbortRef.current) {
        resetAbortRef.current.abort();
        resetAbortRef.current = null;
      }
      setLoadingTpl(false);
      setBusy(false);
      setResetBusy(false);
      return;
    }
    setErrMsg("");
    setResetInfo("");
    setApproverKeyInput(readApproverApiKey());
    if (templates.length > 0) return;
    loadTemplates();
  }, [open, templates.length, loadTemplates]);

  useEffect(() => {
    return () => {
      if (tplAbortRef.current) tplAbortRef.current.abort();
      if (injectAbortRef.current) injectAbortRef.current.abort();
      if (resetAbortRef.current) resetAbortRef.current.abort();
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKey = (e) => {
      if (e.key === "Escape") onClose?.();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const activeTpl = templates.find((t) => t.template_id === templateId) || null;

  const handleSelectTemplate = (tpl) => {
    setTemplateId(tpl.template_id);
    if (tpl.allow_chamber_pick && tpl.default_chamber) {
      setTargetChamber(tpl.default_chamber);
    }
    if (tpl.default_confounder) {
      setConfounderChamber(tpl.default_confounder);
    }
    setAlpha(Number(tpl.default_alpha ?? 0));
    setResult(null);
    setErrMsg("");
  };

  const handleInject = async () => {
    if (busy || resetBusy) return;
    if (injectAbortRef.current) injectAbortRef.current.abort();
    const ctrl = new AbortController();
    injectAbortRef.current = ctrl;
    setBusy(true);
    setErrMsg("");
    setResetInfo("");
    try {
      const isRandom = injectMode === "random_blind";
      const payload = isRandom
        ? {
            template_id: "random_blind",
            blind_mode: true,
            affected_lot_count: Number(affectedLots),
          }
        : {
            template_id: templateId,
            target_chamber: activeTpl?.allow_chamber_pick ? targetChamber : undefined,
            confounder_chamber: activeTpl?.allow_confounder_pick ? confounderChamber : undefined,
            alpha: activeTpl && activeTpl.alpha_max > 0 ? Number(alpha) : 0,
            affected_lot_count: Number(affectedLots),
            seed: Number(seed),
            blind_mode: Boolean(sealCustom),
          };
      const resp = await fetch(apiUrl("/api/sim/inject"), {
        method: "POST",
        headers: buildApproverHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(payload),
        signal: ctrl.signal,
      });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const data = await resp.json();
      if (injectAbortRef.current !== ctrl) return;
      setResult(data);
      onInjected?.(data);
    } catch (err) {
      if (err?.name === "AbortError" || injectAbortRef.current !== ctrl) return;
      setErrMsg(`注入失败：${err?.message || "网络异常"}`);
    } finally {
      if (injectAbortRef.current === ctrl) {
        injectAbortRef.current = null;
        setBusy(false);
      }
    }
  };

  const handleResetAll = async () => {
    if (busy || resetBusy) return;
    if (resetAbortRef.current) resetAbortRef.current.abort();
    const ctrl = new AbortController();
    resetAbortRef.current = ctrl;
    setResetBusy(true);
    setErrMsg("");
    try {
      const resp = await fetch(apiUrl("/api/sim/reset"), {
        method: "DELETE",
        headers: buildApproverHeaders(),
        signal: ctrl.signal,
      });
      if (!resp.ok) throw new Error(await readHttpError(resp));
      const data = await resp.json();
      if (resetAbortRef.current !== ctrl) return;
      setResult(null);
      const warnList = Array.isArray(data.warnings) ? data.warnings.filter(Boolean) : [];
      const warnSuffix = warnList.length > 0 ? `（部分节点提示：${warnList.join("；")}）` : "";
      setResetInfo(
        `已清空三端沙箱：总控 ${data.supervisor_removed_scenarios || 0} 个场景、YMS ${data.yms_removed_lots || 0} 批、FDC ${data.fdc_removed_wafers || 0} 片。${warnSuffix}`
      );
      onResetDone?.(data);
    } catch (err) {
      if (err?.name === "AbortError" || resetAbortRef.current !== ctrl) return;
      setErrMsg(`清空沙箱失败：${err?.message || "网络异常"}`);
    } finally {
      if (resetAbortRef.current === ctrl) {
        resetAbortRef.current = null;
        setResetBusy(false);
      }
    }
  };

  const fdcProvEntries = Object.entries(result?.provenance?.fdc_provenance || {});
  const ymsProv = result?.provenance?.yms_provenance || {};

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="可控故障注入实验台"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 backdrop-blur-sm p-3 sm:p-4"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
    >
      <div className="w-full max-w-2xl max-h-[90vh] flex flex-col rounded-2xl border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 shadow-2xl overflow-hidden">
        {/* Header */}
        <div className="px-4 py-3 border-b border-slate-200 dark:border-slate-800 flex items-start justify-between gap-3 bg-slate-50/80 dark:bg-slate-950/60">
          <div className="space-y-0.5 min-w-0">
            <div className="flex items-center gap-2">
              <FlaskConical className="w-4 h-4 text-indigo-600 dark:text-indigo-400 shrink-0" />
              <h2 className="text-sm font-bold text-slate-900 dark:text-slate-100">
                可控故障注入实验台（三系统真实联调）
              </h2>
            </div>
            <p className="text-[11px] text-slate-600 dark:text-slate-400">
              基于 4 份公开工业基准向 YMS、FDC 与总控独立沙箱同步注入全新批次（零真值标签透传、强制 Live 盲破案、支持下载原始 CSV 独立验算）。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭实验台"
            className="p-1 rounded-lg hover:bg-slate-200 dark:hover:bg-slate-800 text-slate-500"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Body */}
        <div className="p-4 overflow-y-auto space-y-4 text-xs">
          {/* 0. Blind-Box vs Custom Exam Mode Switcher */}
          {approverKeyRequired && (
            <div className="p-2.5 rounded-xl border border-amber-300 dark:border-amber-500/40 bg-amber-50/85 dark:bg-amber-950/30 flex flex-wrap items-center gap-2 text-[11px]">
              <span className="font-semibold text-amber-900 dark:text-amber-200 shrink-0">
                受控审批密钥 (X-API-Key):
              </span>
              <input
                type="password"
                autoComplete="off"
                value={approverKeyInput}
                onChange={(e) => {
                  setApproverKeyInput(e.target.value);
                  writeApproverApiKey(e.target.value);
                }}
                placeholder="输入当前会话审批密钥（仅存 sessionStorage）"
                className="flex-1 min-w-[180px] px-2 py-1 rounded border border-amber-300 dark:border-amber-500/40 bg-white dark:bg-slate-900 text-[11px] text-slate-900 dark:text-slate-100"
              />
            </div>
          )}
          <div className="grid grid-cols-2 gap-2">
            <button
              type="button"
              onClick={() => {
                setInjectMode("random_blind");
                setResult(null);
                setErrMsg("");
              }}
              className={`p-2.5 rounded-xl border text-left transition space-y-0.5 ${
                injectMode === "random_blind"
                  ? "bg-indigo-50 dark:bg-indigo-500/15 border-indigo-500 ring-1 ring-indigo-500/40"
                  : "bg-slate-50/70 dark:bg-slate-950/50 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700"
              }`}
            >
              <div className="flex items-center gap-1.5 font-bold text-slate-900 dark:text-slate-100 text-xs">
                <Dices className="w-3.5 h-3.5 text-indigo-600 dark:text-indigo-400" />
                <span>随机盲盒注入（推荐）</span>
              </div>
              <p className="text-[10px] text-slate-600 dark:text-slate-400">
                随机抽故障剧本与腔室并封口，连你自己也不知道答案，仲裁后拆封对账。
              </p>
            </button>
            <button
              type="button"
              onClick={() => {
                setInjectMode("custom");
                setResult(null);
                setErrMsg("");
              }}
              className={`p-2.5 rounded-xl border text-left transition space-y-0.5 ${
                injectMode === "custom"
                  ? "bg-indigo-50 dark:bg-indigo-500/15 border-indigo-500 ring-1 ring-indigo-500/40"
                  : "bg-slate-50/70 dark:bg-slate-950/50 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700"
              }`}
            >
              <div className="flex items-center gap-1.5 font-bold text-slate-900 dark:text-slate-100 text-xs">
                <FlaskConical className="w-3.5 h-3.5 text-slate-600 dark:text-slate-300" />
                <span>自定义出题（指定剧本）</span>
              </div>
              <p className="text-[10px] text-slate-600 dark:text-slate-400">
                手动挑选 6 类物理故障机理、指定腔室、α 强度与种子，专项压测。
              </p>
            </button>
          </div>

          {injectMode === "random_blind" ? (
            <div className="p-3.5 rounded-xl border border-indigo-200/90 dark:border-indigo-500/30 bg-indigo-50/50 dark:bg-indigo-950/20 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <span className="font-bold text-indigo-900 dark:text-indigo-200 inline-flex items-center gap-1.5">
                  <Lock className="w-3.5 h-3.5" />
                  <span>真盲测模式：故障类型、真凶腔室与冲突标签全程加密封存</span>
                </span>
                <span className="text-[10px] text-slate-500 shrink-0">当前沙箱：{activeSimCount}/5 批</span>
              </div>
              <p className="text-[11px] text-slate-600 dark:text-slate-300 leading-relaxed">
                系统将从 6 类公开工业基准机理（单根因射频/真空、混杂假阳性陷阱、亚阈值漂移、双源复合叠印、弱噪弃权）中随机抽取一题并随机分配刻蚀腔室，同步向 YMS（25 片晶圆图与工艺路由）、FDC（19 维 LAM 9600 波形）和总控 MES 写入真实数据。
              </p>
              <label className="space-y-1 block max-w-sm">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="font-semibold text-slate-700 dark:text-slate-300">
                    过去账波及批次数（SMT2020 MES）
                  </span>
                  <span className="font-mono font-bold text-slate-800 dark:text-slate-100">
                    {affectedLots} 批 ({affectedLots * 25} 片)
                  </span>
                </div>
                <input
                  type="range"
                  min={2}
                  max={8}
                  step={1}
                  value={affectedLots}
                  onChange={(e) => setAffectedLots(Number(e.target.value))}
                  className="w-full accent-indigo-600"
                />
              </label>
            </div>
          ) : (
            <>
              {/* 1. Physical Fault Templates */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="font-bold text-slate-800 dark:text-slate-100">
                    ① 选择物理自洽故障考题（禁止违背工艺常识的组合）
                  </span>
                  <span className="text-[10px] text-slate-500">当前沙箱：{activeSimCount}/5 批</span>
                </div>
                {loadingTpl ? (
                  <div className="p-4 text-center text-slate-500 animate-pulse">加载故障机理模板...</div>
                ) : tplErr ? (
                  <div className="p-3 rounded-xl border border-rose-200 dark:border-rose-500/35 bg-rose-50/90 dark:bg-rose-950/35 text-rose-700 dark:text-rose-300 flex flex-wrap items-center justify-between gap-2">
                    <span>{tplErr}</span>
                    <button
                      type="button"
                      onClick={loadTemplates}
                      className="px-2.5 py-1 rounded-lg border border-rose-300 dark:border-rose-500/40 bg-white dark:bg-slate-900 hover:bg-rose-100 dark:hover:bg-rose-900/40 text-rose-700 dark:text-rose-200 text-[11px] font-semibold inline-flex items-center gap-1"
                    >
                      <RefreshCw className="w-3 h-3" />
                      <span>重试加载模板</span>
                    </button>
                  </div>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    {templates.map((tpl) => {
                      const selected = tpl.template_id === templateId;
                      return (
                        <button
                          key={tpl.template_id}
                          type="button"
                          onClick={() => handleSelectTemplate(tpl)}
                          className={`p-2.5 rounded-xl border text-left transition space-y-1 ${
                            selected
                              ? "bg-indigo-50/90 dark:bg-indigo-500/15 border-indigo-500 ring-1 ring-indigo-500/40"
                              : "bg-slate-50/70 dark:bg-slate-950/50 border-slate-200 dark:border-slate-800 hover:border-slate-300 dark:hover:border-slate-700"
                          }`}
                        >
                          <div className="font-bold text-slate-900 dark:text-slate-100 text-[11px]">
                            {tpl.label}
                          </div>
                          <p className="text-[10px] text-slate-600 dark:text-slate-400 leading-relaxed">
                            {tpl.plain_desc}
                          </p>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>

              {/* 2. Controllable Parameters */}
              {activeTpl && (
                <div className="p-3 rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-950/40 grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {activeTpl.allow_chamber_pick && (
                    <label className="space-y-1 block">
                      <span className="text-[11px] font-semibold text-slate-700 dark:text-slate-300">
                        {activeTpl.template_id === "abstain_weak_noise" ? "探测对照刻蚀腔室" : "指定真凶刻蚀腔室"}
                      </span>
                      <select
                        value={targetChamber}
                        onChange={(e) => setTargetChamber(e.target.value)}
                        className="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 font-mono text-xs"
                      >
                        {chambers.map((ch) => (
                          <option key={ch} value={ch}>
                            {ch}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}

                  {activeTpl.allow_confounder_pick && (
                    <label className="space-y-1 block">
                      <span className="text-[11px] font-semibold text-slate-700 dark:text-slate-300">
                        指定无辜「冤大头」刻蚀腔（真凶固定 CMP-01:PLATEN-2）
                      </span>
                      <select
                        value={confounderChamber}
                        onChange={(e) => setConfounderChamber(e.target.value)}
                        className="w-full px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 font-mono text-xs"
                      >
                        {chambers.map((ch) => (
                          <option key={ch} value={ch}>
                            {ch}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}

                  {activeTpl.alpha_max > 0 && (
                    <label className="space-y-1 block">
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="font-semibold text-slate-700 dark:text-slate-300">
                          LAM 9600 故障波形混合系数 (α)
                        </span>
                        <span className="font-mono font-bold text-indigo-600 dark:text-indigo-400">
                          α = {Number(alpha).toFixed(2)}
                        </span>
                      </div>
                      <input
                        type="range"
                        min={activeTpl.alpha_min}
                        max={activeTpl.alpha_max}
                        step={0.02}
                        value={alpha}
                        onChange={(e) => setAlpha(Number(e.target.value))}
                        className="w-full accent-indigo-600"
                      />
                      <div className="text-[10px] text-slate-500">
                        {activeTpl.template_id === "conflict_b_subthreshold"
                          ? "自动标定至 3.7σ~4.8σ 亚阈值带（低于 5.5σ 默认报警线）"
                          : "越大表示故障波形幅值越强（保留真实步序形态）"}
                      </div>
                    </label>
                  )}

                  <label className="space-y-1 block">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="font-semibold text-slate-700 dark:text-slate-300">
                        过去账波及批次数（SMT2020 MES）
                      </span>
                      <span className="font-mono font-bold text-slate-800 dark:text-slate-100">
                        {affectedLots} 批 ({affectedLots * 25} 片)
                      </span>
                    </div>
                    <input
                      type="range"
                      min={2}
                      max={8}
                      step={1}
                      value={affectedLots}
                      onChange={(e) => setAffectedLots(Number(e.target.value))}
                      className="w-full accent-indigo-600"
                    />
                  </label>

                  <label className="space-y-1 block">
                    <span className="text-[11px] font-semibold text-slate-700 dark:text-slate-300">
                      可复现随机种子 (Seed)
                    </span>
                    <div className="flex gap-1.5">
                      <input
                        type="number"
                        value={seed}
                        onChange={(e) => setSeed(Number(e.target.value) || 20261228)}
                        className="flex-1 px-2.5 py-1 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-900 font-mono text-xs"
                      />
                      <button
                        type="button"
                        onClick={() => setSeed(Math.floor(100000 + Math.random() * 899999))}
                        className="px-2 py-1 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 text-[11px] inline-flex items-center gap-1"
                      >
                        <RefreshCw className="w-3 h-3" />
                        换种子
                      </button>
                    </div>
                  </label>

                  <label className="sm:col-span-2 flex items-center gap-2 text-[11px] text-slate-700 dark:text-slate-300 cursor-pointer pt-1">
                    <input
                      type="checkbox"
                      checked={sealCustom}
                      onChange={(e) => setSealCustom(e.target.checked)}
                      className="rounded border-slate-300 text-indigo-600"
                    />
                    <span>工单池封口隐藏题型与真凶剧透（待仲裁结束后拆封核验）</span>
                  </label>
                </div>
              )}
            </>
          )}

          {/* 3. Expandable 4-Layer Public Benchmark Provenance References */}
          <div className="rounded-xl border border-slate-200 dark:border-slate-800 overflow-hidden">
            <button
              type="button"
              onClick={() => setShowRefs((v) => !v)}
              className="w-full px-3 py-2 bg-slate-50 dark:bg-slate-950/50 flex items-center justify-between text-[11px] font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800/50"
            >
              <span className="inline-flex items-center gap-1.5">
                <ShieldCheck className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400" />
                查看 4 层公开数据来源与论文出处（WM-811K · MixedWM38 · LAM 9600 · SMT2020 · IBM arXiv）
              </span>
              {showRefs ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
            </button>
            {showRefs && (
              <div className="p-3 space-y-2 border-t border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900">
                {references.map((ref) => (
                  <div key={ref.layer} className="text-[11px] space-y-0.5">
                    <div className="flex flex-wrap items-center justify-between gap-1">
                      <span className="font-bold text-slate-800 dark:text-slate-100">{ref.layer}</span>
                      <div className="flex items-center gap-2">
                        <a
                          href={ref.url}
                          target="_blank"
                          rel="noreferrer"
                          className="text-indigo-600 dark:text-indigo-400 hover:underline inline-flex items-center gap-0.5 font-mono text-[10px]"
                        >
                          <span>原始出处</span>
                          <ExternalLink className="w-2.5 h-2.5" />
                        </a>
                        {ref.secondary_url && (
                          <a
                            href={ref.secondary_url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-indigo-600 dark:text-indigo-400 hover:underline inline-flex items-center gap-0.5 font-mono text-[10px]"
                          >
                            <span>开源基准</span>
                            <ExternalLink className="w-2.5 h-2.5" />
                          </a>
                        )}
                      </div>
                    </div>
                    <div className="text-[10px] text-slate-600 dark:text-slate-400">
                      {ref.name} — {ref.method}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          {errMsg && (
            <div className="p-2.5 rounded-lg bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-300 text-xs">
              {errMsg}
            </div>
          )}

          {resetInfo && (
            <div className="p-2.5 rounded-lg bg-emerald-50 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-500/30 text-emerald-800 dark:text-emerald-200 text-xs">
              {resetInfo}
            </div>
          )}

          {/* 4. Injection Success Handoff Panel (3-Stage Entry Points + Raw CSV Bundle) */}
          {result && (
            <div className="p-3.5 rounded-xl border-2 border-emerald-300 dark:border-emerald-500/50 bg-emerald-50/70 dark:bg-emerald-950/25 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-bold text-emerald-900 dark:text-emerald-200">
                  <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
                  <span>
                    已同步落盘至三套服务沙箱：{result.sim_id}（{result.lot_id}）
                  </span>
                </div>
                {result.blind_sealed ? (
                  <span className="px-2 py-1 rounded-md border border-indigo-200 dark:border-indigo-500/40 bg-indigo-50/90 dark:bg-indigo-950/40 text-indigo-800 dark:text-indigo-200 text-[11px] font-semibold inline-flex items-center gap-1">
                    <Lock className="w-3 h-3" />
                    <span>仲裁后自动解锁 CSV 验算包</span>
                  </span>
                ) : (
                  <a
                    href={apiUrl(result.bundle_url)}
                    target="_blank"
                    rel="noreferrer"
                    className="px-2 py-1 rounded-md border border-emerald-300 dark:border-emerald-500/40 bg-white dark:bg-slate-900 text-emerald-800 dark:text-emerald-200 text-[11px] font-semibold inline-flex items-center gap-1 hover:bg-emerald-50 dark:hover:bg-emerald-950/60"
                  >
                    <Download className="w-3 h-3" />
                    <span>下载原始 CSV 验算包 (.zip)</span>
                  </a>
                )}
              </div>

              {result.blind_sealed ? (
                <div className="p-2.5 rounded-lg bg-white/90 dark:bg-slate-900/80 border border-emerald-200/80 dark:border-emerald-500/30 space-y-1 text-[11px]">
                  <div className="font-bold text-indigo-800 dark:text-indigo-200 inline-flex items-center gap-1.5">
                    <Lock className="w-3.5 h-3.5" />
                    <span>真值与来源已加密封存（仲裁前零剧透）</span>
                  </div>
                  <div className="text-slate-600 dark:text-slate-300">
                    批次 <span className="font-mono font-semibold">{result.lot_id}</span> 已同步写入 YMS（25 片晶圆，均值{" "}
                    <span className="font-mono font-semibold">{result.avg_yield_pct ?? "-"}%</span>，异常{" "}
                    <span className="font-mono font-semibold">{result.abnormal_wafers ?? "-"}</span> 片）、FDC 实时波形{" "}
                    <span className="font-mono font-semibold">{result.fdc_wafer_id || "-"}</span> 与 MES 过站流水。
                  </div>
                  <div className="text-[10px] text-slate-500 dark:text-slate-400">
                    点击下方「直接启动总控 Live 盲破案」，等系统完全靠真实数据推理完结论后，将自动拆封揭晓本次埋入的故障类型与真凶。
                  </div>
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-[11px]">
                  <div className="p-2 rounded-lg bg-white/90 dark:bg-slate-900/80 border border-emerald-200/80 dark:border-emerald-500/30 space-y-0.5">
                    <div className="font-semibold text-slate-700 dark:text-slate-200">YMS 良率台数据源</div>
                    <div className="font-mono text-[10px] text-slate-600 dark:text-slate-400">
                      批次 {result.lot_id} · 晶圆 {result.wafer_id}
                    </div>
                    <div className="text-[10px] text-slate-500">
                      {ymsProv.wm811k_sample_idx != null
                        ? `WM-811K 真实样本 #${ymsProv.wm811k_sample_idx}${ymsProv.superposition ? " + MixedWM38 叠加" : ""}`
                        : ymsProv.dataset || "WM-811K 抽样池"}
                    </div>
                  </div>
                  <div className="p-2 rounded-lg bg-white/90 dark:bg-slate-900/80 border border-emerald-200/80 dark:border-emerald-500/30 space-y-0.5">
                    <div className="font-semibold text-slate-700 dark:text-slate-200">FDC 波形台数据源</div>
                    {fdcProvEntries.map(([ch, p]) => (
                      <div key={ch} className="text-[10px] font-mono text-slate-600 dark:text-slate-400">
                        {ch} → {result.fdc_wafer_map?.[ch]}（正常 {p.source_normal_wafer}
                        {p.source_fault_wafer ? ` + 故障 ${p.source_fault_wafer} α=${p.alpha}` : ""} · max|Z|={p.measured_max_abs_z}σ）
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button
                  type="button"
                  onClick={() => {
                    onClose?.();
                    onLaunchLiveConsultation?.(result.sim_id);
                  }}
                  className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold inline-flex items-center gap-1.5 shadow-sm"
                >
                  <span>直接启动总控 Live 盲破案</span>
                  <ArrowRight className="w-3.5 h-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onClose?.();
                    onJumpToYms?.({ lotId: result.lot_id, waferId: result.wafer_id });
                  }}
                  className="px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-[11px] font-semibold inline-flex items-center gap-1"
                >
                  <Cpu className="w-3.5 h-3.5 text-indigo-500" />
                  <span>先去 YMS 良率台看新晶圆</span>
                </button>
                {result.fdc_wafer_id && (
                  <button
                    type="button"
                    onClick={() => {
                      onClose?.();
                      onJumpToFdc?.({
                        waferId: result.fdc_wafer_id,
                        chamber: result.fdc_chamber,
                        lotId: result.lot_id,
                      });
                    }}
                    className="px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 bg-white dark:bg-slate-800 hover:bg-slate-100 dark:hover:bg-slate-700 text-slate-800 dark:text-slate-100 text-[11px] font-semibold inline-flex items-center gap-1"
                  >
                    <Waves className="w-3.5 h-3.5 text-sky-500" />
                    <span>先去 FDC 波形台看新波形</span>
                  </button>
                )}
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-slate-200 dark:border-slate-800 bg-slate-50/80 dark:bg-slate-950/60 flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            disabled={busy || resetBusy}
            onClick={handleResetAll}
            className="px-2.5 py-1.5 rounded-lg border border-rose-300 dark:border-rose-500/40 bg-rose-50 hover:bg-rose-100 dark:bg-rose-950/30 dark:hover:bg-rose-900/50 text-rose-700 dark:text-rose-300 text-xs font-semibold inline-flex items-center gap-1 disabled:opacity-50"
          >
            <Trash2 className="w-3.5 h-3.5" />
            <span>{resetBusy ? "清空中..." : "一键清空三端仿真数据"}</span>
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="px-3 py-1.5 rounded-lg border border-slate-300 dark:border-slate-700 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800"
            >
              关闭
            </button>
            <button
              type="button"
              disabled={busy || resetBusy || (injectMode === "custom" && !activeTpl)}
              onClick={handleInject}
              className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center gap-1.5 shadow-sm"
            >
              {injectMode === "random_blind" ? (
                <Dices className="w-3.5 h-3.5" />
              ) : (
                <FlaskConical className="w-3.5 h-3.5" />
              )}
              <span>
                {busy
                  ? "正在注入三系统..."
                  : injectMode === "random_blind"
                    ? "一键生成随机盲盒单"
                    : "一键注入三系统沙箱"}
              </span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
