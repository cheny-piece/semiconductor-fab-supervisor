/**
 * Plain-language 3-step causal narrative builder for cross-agent conflicts,
 * degraded states, and human-council escalations.
 *
 * Design principles:
 * - Only render when there is a real conflict (A/B/C) or escalation/degradation;
 *   return null for normal fast-pass and clean round-1 consensus cases.
 * - Structure every narrative as:
 *     ① 冲突在哪 (or 异常在哪) -> ② 为何反查 (or 为何停手) -> ③ 凭何确认 (or 当前处置)
 * - Use everyday causal language with concise numeric anchors (e.g. 3.86σ, 86%);
 *   never leak internal enum codes or backend parameter names.
 */

import { formatDefectPatternLabel, formatSubsystemLabel } from "./labels.js";

const LOCK_THRESHOLD_PCT = 65;

const DEFECT_PLAIN_MAP = {
  none: "正常无缺陷",
  unknown: "未识别缺陷",
  "edge-ring": "边缘环状",
  "edge-loc": "边缘局部",
  scratch: "机械划伤",
  center: "中心圆斑",
  donut: "环形圆斑",
  loc: "局部聚集",
  random: "随机散点",
  "near-full": "整片失效",
  "edge-ring+scratch": "边缘环状 + 机械划伤",
};

function stripParenEnglish(label) {
  return String(label || "")
    .replace(/\s*\([A-Za-z0-9_/\-\s]+\)\s*/g, "")
    .trim();
}

export function formatDefectPlain(raw) {
  const key = String(raw || "").trim();
  if (!key) return "晶圆空间缺陷";
  const lower = key.toLowerCase();
  if (DEFECT_PLAIN_MAP[lower]) return DEFECT_PLAIN_MAP[lower];
  if (key.includes("+")) {
    const parts = key
      .split("+")
      .map((p) => p.trim())
      .filter(Boolean)
      .map((p) => DEFECT_PLAIN_MAP[p.toLowerCase()] || formatDefectPlain(p));
    if (parts.length > 0) return parts.join(" + ");
  }
  const labeled = formatDefectPatternLabel(key);
  const zhInside = labeled.match(/\(([\u4e00-\u9fff][^)]*)\)/);
  if (zhInside) return zhInside[1].trim();
  return stripParenEnglish(labeled) || "晶圆空间缺陷";
}

export function formatSubsystemPlain(raw) {
  const key = String(raw || "").trim();
  if (!key) return "";
  const norm = key.toLowerCase();
  if (norm === "none" || norm === "non_etch_process" || norm.includes("unreachable")) {
    return "";
  }
  const labeled = formatSubsystemLabel(key, "");
  return stripParenEnglish(labeled);
}

export function formatChamberShort(entity) {
  if (!entity) return "";
  if (typeof entity === "string") return entity.trim();
  const tool = String(entity.tool_id || "").trim();
  const ch = String(entity.chamber_id || "").trim();
  if (tool && ch) return `${tool}:${ch}`;
  if (tool) return tool;
  if (entity.entity) return String(entity.entity).trim();
  return String(entity.step_id || "").trim();
}

export function formatWatPmPlain(rawNote) {
  const s = String(rawNote || "").trim();
  if (!s) return { runHours: "", pmReason: "", watNote: "" };
  const hoursMatch = s.match(/(?:rf\/run|rf|run)\s*hours\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*h/i);
  const runHours = hoursMatch ? `${Math.round(Number(hoursMatch[1]))}h` : "";

  const lower = s.toLowerCase();
  let pmReason = "";
  if (lower.includes("pad conditioning overdue")) pmReason = "抛光垫修整超期";
  else if (lower.includes("pad life")) pmReason = "抛光垫寿命超限";
  else if (lower.includes("slurry filter")) pmReason = "研磨液滤芯压差偏高";
  else if (lower.includes("focus ring wear")) pmReason = "聚焦环耗损";
  else if (lower.includes("showerhead")) pmReason = "喷淋头沉积/堵塞异常";
  else if (lower.includes("chuck") || lower.includes("focus drift") || lower.includes("stage"))
    pmReason = "卡盘/焦深偏移异常";
  else if (lower.includes("esc he") || lower.includes("helium")) pmReason = "背冷氦气流量异常";
  else if (lower.includes("scratch excursion")) pmReason = "机械划伤异常波动";

  const watParts = [];
  const resMatch = s.match(/contact_res\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*ohm/i);
  if (resMatch) watParts.push(`接触电阻 ${resMatch[1]}Ω`);
  const cdMatch = s.match(/edge_cd\s*shift\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*nm/i);
  if (cdMatch) watParts.push(`边缘线宽 ${cdMatch[1]}nm`);

  return { runHours, pmReason, watNote: watParts.join("、") };
}

export function extractSuspectEvidence(cardEvents, targetKey) {
  const normTarget = String(targetKey || "").trim().toUpperCase();
  if (!normTarget) return null;
  const events = Array.isArray(cardEvents) ? cardEvents : [];
  const ymsCards = events.filter((e) => e?.event === "agent_report" && e?.agent_id === "yms-agent");
  for (let i = ymsCards.length - 1; i >= 0; i--) {
    const suspects = Array.isArray(ymsCards[i]?.artifact?.suspects) ? ymsCards[i].artifact.suspects : [];
    const hit = suspects.find((s) => formatChamberShort(s).toUpperCase() === normTarget);
    if (hit) {
      const cov = hit.abn_coverage != null && !Number.isNaN(Number(hit.abn_coverage))
        ? `${Math.round(Number(hit.abn_coverage) * 100)}%`
        : "";
      const yDelta = hit.yield_delta != null && !Number.isNaN(Number(hit.yield_delta))
        ? `${Number(hit.yield_delta).toFixed(1)}%`
        : "";
      const pm = formatWatPmPlain(hit.wat_pm_note);
      return {
        chamber: formatChamberShort(hit),
        stepId: String(hit.step_id || "").toUpperCase(),
        coveragePct: cov,
        yieldDeltaPct: yDelta,
        ...pm,
      };
    }
  }
  return null;
}

function isEtchChamber(entity) {
  if (!entity || typeof entity !== "object") return false;
  const s = String(entity.step_id || "").toUpperCase();
  const t = String(entity.tool_id || "").toUpperCase();
  return s.startsWith("ETCH") || t.startsWith("ETCH");
}

function fmtSigma(val) {
  if (val == null || Number.isNaN(Number(val))) return "";
  return `${Number(val).toFixed(2)}σ`;
}

function fmtPct(val) {
  if (val == null || Number.isNaN(Number(val))) return "";
  const num = Number(val);
  const pct = num <= 1 ? Math.round(num * 100) : Math.round(num);
  return `${Math.max(0, Math.min(100, pct))}%`;
}

function p(text, opts = {}) {
  return { text: String(text || ""), strong: Boolean(opts.strong), mono: Boolean(opts.mono) };
}

function extractEvidenceContext(cardEvents, decision) {
  const events = Array.isArray(cardEvents) ? cardEvents : [];
  const ymsCards = events.filter((e) => e?.event === "agent_report" && e?.agent_id === "yms-agent");
  const fdcCards = events.filter((e) => e?.event === "agent_report" && e?.agent_id === "fdc-agent");

  const ymsR1 = ymsCards.length > 0 ? ymsCards[0]?.artifact || null : null;
  const ymsLatest = ymsCards.length > 0 ? ymsCards[ymsCards.length - 1]?.artifact || null : null;

  const fdcR1ByKey = {};
  const fdcLatestByKey = {};
  for (const card of fdcCards) {
    const art = card?.artifact;
    if (!art || typeof art !== "object") continue;
    const key = String(card.target || formatChamberShort(art)).toUpperCase();
    if (!key) continue;
    if (!fdcR1ByKey[key]) fdcR1ByKey[key] = art;
    fdcLatestByKey[key] = art;
  }

  const r1Suspects = Array.isArray(ymsR1?.suspects) ? ymsR1.suspects : [];
  const r1TopSuspect = r1Suspects[0] || null;
  const r1TopKey = formatChamberShort(r1TopSuspect).toUpperCase();

  const primaryRoot = decision?.primary_root || null;
  const primaryKey = formatChamberShort(primaryRoot);
  const secondaryRoots = Array.isArray(decision?.secondary_roots) ? decision.secondary_roots : [];
  const secondaryKeys = secondaryRoots.map((s) => formatChamberShort(s)).filter(Boolean);
  const falsified = Array.isArray(decision?.falsified_suspects) ? decision.falsified_suspects : [];
  const falsifiedKeys = falsified.map((f) => formatChamberShort(f)).filter(Boolean);

  const primaryFdc =
    (primaryKey && fdcLatestByKey[primaryKey.toUpperCase()]) ||
    (r1TopKey && fdcLatestByKey[r1TopKey]) ||
    Object.values(fdcLatestByKey).find((a) => Boolean(a?.is_anomaly)) ||
    Object.values(fdcLatestByKey)[0] ||
    null;

  const r1TopFdc = (r1TopKey && fdcR1ByKey[r1TopKey]) || null;

  return {
    ymsR1,
    ymsLatest,
    r1TopSuspect,
    r1TopKey,
    r1TopFdc,
    fdcR1ByKey,
    fdcLatestByKey,
    primaryRoot,
    primaryKey,
    secondaryKeys,
    falsifiedKeys,
    primaryFdc,
  };
}

function buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict }) {
  const ymsDown = Boolean(decision?.yms_degraded);
  const fdcDown = Boolean(decision?.fdc_degraded);
  const blockedAuto = decision?.allow_auto_quarantine === false;
  const confPct = fmtPct(decision?.joint_confidence);

  if (ymsDown && fdcDown) {
    return {
      key: "verdict",
      tag: "③ 当前处置",
      tagTone: "amber",
      parts: [
        p("良率侧（YMS）与设备侧（FDC）同时断连，系统绝不盲猜或复用旧快照，已安全降级并"),
        p("转交人工专家会诊", { strong: true }),
        p("。"),
      ],
    };
  }
  if (ymsDown) {
    return {
      key: "verdict",
      tag: "③ 当前处置",
      tagTone: "amber",
      parts: [
        p("良率侧（YMS）离线导致无法核对晶圆缺陷与批次共性，系统已安全降级并"),
        p("转交人工专家会诊", { strong: true }),
        p("，待恢复后再定案。"),
      ],
    };
  }
  if (fdcDown || blockedAuto) {
    const target = ctx.primaryKey || ctx.r1TopKey || "候选刻蚀腔室";
    return {
      key: "verdict",
      tag: "③ 当前处置",
      tagTone: "amber",
      parts: [
        p("由于关键候选腔室（"),
        p(target, { strong: true, mono: true }),
        p("）的设备传感器探针失联，无法核实物理侧是否真的异常，系统"),
        p("暂缓自动停腔", { strong: true }),
        p("，请工程师现场核对机台曲线后再签批。"),
      ],
    };
  }

  return {
    key: "verdict",
    tag: "③ 为何停手",
    tagTone: "amber",
    parts: [
      p(hadConflict ? "复核后各方证据仍未能充分交叉印证，" : "当前各方证据交叉印证不足，"),
      p("综合可信度仅 "),
      p(confPct || "偏低", { strong: true, mono: true }),
      p(`（低于 ${LOCK_THRESHOLD_PCT}% 锁定线）；为避免误停正常机台，系统选择`),
      p("诚实弃权并转交人工专家会诊", { strong: true }),
      p("。"),
    ],
  };
}

function appendPartialDegradedNote(parts, decision) {
  if (!decision?.partial_fdc_degraded || decision?.fdc_degraded || decision?.status !== "resolved") {
    return parts;
  }
  const chs = Array.isArray(decision.degraded_chambers) ? decision.degraded_chambers.filter(Boolean) : [];
  const chText = chs.length > 0 ? `（${chs.join("、")}）` : "";
  return [
    ...parts,
    p(` 另有非核心腔室${chText}探针瞬断，但不影响已确证主根因的停腔保护。`),
  ];
}

function serializePlainText(story) {
  const stepLines = story.steps.map(
    (st) => `${st.tag}：${st.parts.map((seg) => seg.text).join("")}`
  );
  return `${story.title}（${story.badge}）\n${stepLines.join("\n")}`;
}

export function buildConflictStory({ conflictEvent = null, decision = null, cardEvents = [] } = {}) {
  if (!decision && !conflictEvent) return null;
  if (decision?.status === "fast_pass_normal") return null;

  const hasConflict = Boolean(conflictEvent);
  const isEscalated = decision?.status === "escalated_human_council";
  const ymsDown = Boolean(decision?.yms_degraded);
  const fdcDown = Boolean(decision?.fdc_degraded);
  const partialFdcDown = Boolean(decision?.partial_fdc_degraded);
  const blockedAuto = decision?.status === "resolved" && decision?.allow_auto_quarantine === false;
  const isDegradedOrEscalated = isEscalated || ymsDown || fdcDown || blockedAuto;

  // Hide card for clean Round-1 consensus with no conflict, no escalation, and no degradation
  if (!hasConflict && !isDegradedOrEscalated && !partialFdcDown) {
    return null;
  }

  const ctx = extractEvidenceContext(cardEvents, decision);
  const confPct = fmtPct(decision?.joint_confidence);
  const cType = String(conflictEvent?.conflict_type || "").toUpperCase();

  // Case 0: Pure degradation or escalation without a Round-1 conflict
  if (!hasConflict) {
    if (partialFdcDown && !isDegradedOrEscalated) {
      const rootLabel = ctx.primaryKey || "主根因机台";
      const chs = Array.isArray(decision?.degraded_chambers)
        ? decision.degraded_chambers.filter(Boolean).join("、")
        : "部分非核心腔室";
      const story = {
        tone: "amber",
        title: "核验说明：局部探针瞬断，主根因已确证",
        badge: "主因已锁定",
        steps: [
          {
            key: "conflict",
            tag: "① 现场情况",
            tagTone: "amber",
            parts: [
              p("排查过程中非核心腔室（"),
              p(chs || "部分腔室", { strong: true, mono: true }),
              p("）的设备探针短暂失联，但核心嫌疑机台 "),
              p(rootLabel, { strong: true, mono: true }),
              p(" 的双侧证据完整。"),
            ],
          },
          {
            key: "reason",
            tag: "② 为何不阻塞",
            tagTone: "sky",
            parts: [
              p("失联腔室在良率统计上竞争力弱，不会推翻主嫌疑结论；因此无需为了无关探针而放弃停腔保护。"),
            ],
          },
          {
            key: "verdict",
            tag: "③ 凭何确认",
            tagTone: "indigo",
            parts: [
              p("核心机台 "),
              p(rootLabel, { strong: true, mono: true }),
              p(" 良率与物理数据交叉印证达标（综合可信度 "),
              p(confPct || "达标", { strong: true, mono: true }),
              p("），正常执行锁定与围堵。"),
            ],
          },
        ],
      };
      story.plainText = serializePlainText(story);
      return story;
    }

    const defectLabel = formatDefectPlain(ctx.ymsLatest?.defect_pattern || ctx.ymsR1?.defect_pattern);
    const target = ctx.primaryKey || ctx.r1TopKey;
    const isOffline = ymsDown || fdcDown || blockedAuto;
    const story = {
      tone: "amber",
      title: isOffline ? "安全降级说明：关键证据缺失，暂缓自动停腔" : "人工会诊说明：证据把握不足，系统诚实弃权",
      badge: isOffline ? "安全降级" : "人工会诊",
      steps: [
        {
          key: "conflict",
          tag: "① 异常在哪",
          tagTone: "amber",
          parts: ymsDown
            ? [p("良率诊断服务（YMS）当前不可达，未能获取晶圆缺陷图案与批次统计线索。")]
            : fdcDown || blockedAuto
            ? [
                p("良率侧根据「"),
                p(defectLabel, { strong: true }),
                p("」指向 "),
                p(target || "刻蚀嫌疑腔室", { strong: true, mono: true }),
                p("，但对应设备探针（FDC）离线，缺少物理传感器核验。"),
              ]
            : [
                p("良率侧虽检出「"),
                p(defectLabel, { strong: true }),
                p("」异常，但各候选机台的跨系统证据偏弱或互相抵消。"),
              ],
        },
        {
          key: "reason",
          tag: "② 为何停手",
          tagTone: "sky",
          parts: [
            p(
              isOffline
                ? "在缺少独立交叉验证的情况下贸然停腔风险极高，系统按安全红线禁止单边拍板。"
                : `系统规定只有综合可信度达到 ${LOCK_THRESHOLD_PCT}% 以上才允许自动锁定停腔，避免冤枉正常机台。`
            ),
          ],
        },
        buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict: false }),
      ],
    };
    story.plainText = serializePlainText(story);
    return story;
  }

  // Case 1: CONFLICT_B_SUBTHRESHOLD (Sub-threshold physical drift missed by default 5.5σ)
  if (cType === "CONFLICT_B_SUBTHRESHOLD") {
    const suspectKey = ctx.r1TopKey || ctx.primaryKey || "候选刻蚀腔室";
    const defectLabel = formatDefectPlain(ctx.ymsR1?.defect_pattern || ctx.ymsLatest?.defect_pattern);
    const r1Z = fmtSigma(ctx.r1TopFdc?.max_abs_z ?? ctx.primaryFdc?.max_abs_z);
    const r2Fdc = ctx.fdcLatestByKey[suspectKey.toUpperCase()] || ctx.primaryFdc;
    const r2Z = fmtSigma(r2Fdc?.max_abs_z) || r1Z;
    const subLabel = formatSubsystemPlain(r2Fdc?.primary_subsystem || decision?.primary_root?.primary_subsystem);
    const rootLabel = ctx.primaryKey || suspectKey;

    const verdictStep = isDegradedOrEscalated
      ? buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict: true })
      : {
          key: "verdict",
          tag: "③ 凭何确认",
          tagTone: "indigo",
          parts: appendPartialDegradedNote(
            [
              p("放宽细查不是强行凑数，而是证实设备侧确实存在真实异常"),
              ...(r2Z ? [p("（"), p(`${r2Z} ≥ 3.5σ`, { strong: true, mono: true })] : []),
              ...(subLabel
                ? [p(r2Z ? "，命中 " : "（命中 "), p(subLabel, { strong: true }), p("）")]
                : r2Z
                ? [p("）")]
                : []),
              p("，与晶圆「"),
              p(defectLabel, { strong: true }),
              p("」形成跨系统交叉印证；综合可信度达 "),
              p(confPct || "达标", { strong: true, mono: true }),
              p(`（≥ ${LOCK_THRESHOLD_PCT}% 锁定线），确认真凶为 `),
              p(rootLabel, { strong: true, mono: true }),
              p("。"),
            ],
            decision
          ),
        };

    const story = {
      tone: "amber",
      title: "冲突破案脉络：潜伏漂移被高门槛漏检",
      badge: isDegradedOrEscalated ? "复核后暂缓" : "已翻案锁定",
      steps: [
        {
          key: "conflict",
          tag: "① 冲突在哪",
          tagTone: "amber",
          parts: [
            p("良率侧根据「"),
            p(defectLabel, { strong: true }),
            p("」缺陷指向 "),
            p(suspectKey, { strong: true, mono: true }),
            p("，但设备侧按平时防误报的高门槛（"),
            p("5.5σ", { strong: true, mono: true }),
            p("）并未报硬告警。"),
          ],
        },
        {
          key: "reason",
          tag: "② 为何反查",
          tagTone: "sky",
          parts: [
            p("复看设备曲线发现该腔并非风平浪静，已出现 "),
            p(r1Z || "明显", { strong: true, mono: Boolean(r1Z) }),
            p(" 的早期偏移；怀疑是慢漂移卡在高门槛下方，因此"),
            p("仅针对本次临时放宽门槛至 3.5σ 细查波形与多变量特征", { strong: true }),
            p("（不改全厂常规标准）。"),
          ],
        },
        verdictStep,
      ],
    };
    story.plainText = serializePlainText(story);
    return story;
  }

  // Case 2: CONFLICT_A_CONFOUNDER (Routing confounder false positive on healthy etch chamber)
  if (cType === "CONFLICT_A_CONFOUNDER") {
    const falsifiedKey = ctx.falsifiedKeys[0] || ctx.r1TopKey || "首轮嫌疑刻蚀腔";
    const r1Fdc = ctx.fdcR1ByKey[falsifiedKey.toUpperCase()] || ctx.r1TopFdc;
    const r1Z = fmtSigma(r1Fdc?.max_abs_z);
    const rootLabel = ctx.primaryKey || "次优真实根因";
    const isNonEtchRoot = Boolean(ctx.primaryRoot) && !isEtchChamber(ctx.primaryRoot);
    const rootFdc = (ctx.primaryKey && ctx.fdcLatestByKey[ctx.primaryKey.toUpperCase()]) || null;
    const rootFdcZ = fmtSigma(rootFdc?.max_abs_z);
    const rootSubLabel = formatSubsystemPlain(
      rootFdc?.primary_subsystem || decision?.primary_root?.primary_subsystem
    );
    const defectLabel = formatDefectPlain(ctx.ymsLatest?.defect_pattern || ctx.ymsR1?.defect_pattern);

    const verdictStep = isDegradedOrEscalated
      ? buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict: true })
      : {
          key: "verdict",
          tag: "③ 凭何确认",
          tagTone: "indigo",
          parts: appendPartialDegradedNote(
            isNonEtchRoot
              ? [
                  p("系统先给运行平稳的 "),
                  p(falsifiedKey, { strong: true, mono: true }),
                  p(" 施加物理证伪扣分使其出局（"),
                  p("免停好腔", { strong: true }),
                  p("）；顺着同批晶圆跨工序重查后，同批「"),
                  p(defectLabel, { strong: true }),
                  p("」缺陷共性与电性/保养异常记录双双指向 "),
                  p(rootLabel, { strong: true, mono: true }),
                  p("，确认问题不在刻蚀而在前/后道工序（综合可信度 "),
                  p(confPct || "达标", { strong: true, mono: true }),
                  p(` ≥ ${LOCK_THRESHOLD_PCT}% 锁定线），由此锁定真凶。`),
                ]
              : [
                  p("系统先给运行平稳的 "),
                  p(falsifiedKey, { strong: true, mono: true }),
                  p(" 施加物理证伪扣分使其出局（"),
                  p("免停好腔", { strong: true }),
                  p("）；顺着同批晶圆重查后，发现真正异常的是 "),
                  p(rootLabel, { strong: true, mono: true }),
                  ...(rootFdcZ
                    ? [
                        p("——设备传感器实测飙至 "),
                        p(rootFdcZ, { strong: true, mono: true }),
                        ...(rootSubLabel
                          ? [p("（命中 "), p(rootSubLabel, { strong: true }), p("，右图红线明显越过异常门槛）")]
                          : [p("（右图红线明显越过异常门槛）")]),
                      ]
                    : [p("，其设备物理波形与良率统计均指向异常")]),
                  p("，且同批「"),
                  p(defectLabel, { strong: true }),
                  p("」缺陷共性也指向该腔，综合可信度达 "),
                  p(confPct || "达标", { strong: true, mono: true }),
                  p(`（≥ ${LOCK_THRESHOLD_PCT}% 锁定线），由此锁定真凶。`),
                ],
            decision
          ),
        };

    const story = {
      tone: "amber",
      title: "冲突破案脉络：路线重合导致统计误伤",
      badge: isDegradedOrEscalated ? "复核后暂缓" : "已免停好腔",
      steps: [
        {
          key: "conflict",
          tag: "① 冲突在哪",
          tagTone: "amber",
          parts: [
            p("良率侧首轮统计怀疑刻蚀腔 "),
            p(falsifiedKey, { strong: true, mono: true }),
            p("，但设备侧传感器全程平稳"),
            ...(r1Z ? [p("（仅 "), p(r1Z, { strong: true, mono: true }), p("）")] : []),
            p("，设备运行数据完全不支持。"),
          ],
        },
        {
          key: "reason",
          tag: "② 为何反查",
          tagTone: "sky",
          parts: [
            p("设备平稳说明很可能是批次路线重合造成的“统计冤案”，贸然停腔会误伤好机台；因此"),
            p("排除该腔并追问 YMS 改查同批其他工序与电性记录", { strong: true }),
            p("（同步核查邻腔防漏）。"),
          ],
        },
        verdictStep,
      ],
    };
    story.plainText = serializePlainText(story);
    return story;
  }

  // Case 3: CONFLICT_C_COMPOSITE (Multi-mechanism superimposed defects)
  if (cType === "CONFLICT_C_COMPOSITE") {
    const pat1 = formatDefectPlain(ctx.ymsR1?.defect_pattern || ctx.ymsLatest?.defect_pattern);
    const secPatRaw = ctx.ymsR1?.secondary_pattern || ctx.ymsLatest?.secondary_pattern;
    const pat2 = secPatRaw ? formatDefectPlain(secPatRaw) : "";
    const comboPat = pat2 && !pat1.includes(pat2) ? `${pat1} + ${pat2}` : pat1;
    const rootLabel = ctx.primaryKey || "主根因机台";
    const secLabel = ctx.secondaryKeys.join("、");
    const rootFdcZ = fmtSigma(ctx.primaryFdc?.max_abs_z);
    const secEv = ctx.secondaryKeys[0] ? extractSuspectEvidence(cardEvents, ctx.secondaryKeys[0]) : null;
    const secDetailParts = [];
    if (secEv?.coveragePct) secDetailParts.push(`${secEv.coveragePct} 异常片流经`);
    if (secEv?.yieldDeltaPct) secDetailParts.push(`良率骤降 ${secEv.yieldDeltaPct}`);
    if (secEv?.pmReason) {
      secDetailParts.push(secEv.runHours ? `运行 ${secEv.runHours} 触发${secEv.pmReason}` : secEv.pmReason);
    } else if (secEv?.runHours) {
      secDetailParts.push(`连续运行 ${secEv.runHours}`);
    }
    const secDetailText = secDetailParts.length > 0 ? `（${secDetailParts.join("、")}）` : "";

    const verdictStep = isDegradedOrEscalated
      ? buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict: true })
      : {
          key: "verdict",
          tag: "③ 凭何确认",
          tagTone: "indigo",
          parts: appendPartialDegradedNote(
            [
              p("拆开核验后两路各自拿到独立实锤：设备侧证实主根因 "),
              p(rootLabel, { strong: true, mono: true }),
              ...(rootFdcZ ? [p("（"), p(rootFdcZ, { strong: true, mono: true }), p("）")] : []),
              ...(secLabel
                ? [
                    p("，跨工序侧同时锁定次生来源 "),
                    p(secLabel, { strong: true, mono: true }),
                    ...(secDetailText ? [p(secDetailText)] : []),
                  ]
                : [p("，并同步剥离出跨工序叠加分量")]),
              p("；联合可信度达 "),
              p(confPct || "达标", { strong: true, mono: true }),
              p("，确认属于双源并发故障。"),
            ],
            decision
          ),
        };

    const story = {
      tone: "amber",
      title: "冲突破案脉络：两种缺陷叠加，单一机台无法解释",
      badge: isDegradedOrEscalated ? "复核后暂缓" : "双源联合锁定",
      steps: [
        {
          key: "conflict",
          tag: "① 冲突在哪",
          tagTone: "amber",
          parts: [
            p("晶圆同时出现「"),
            p(comboPat, { strong: true }),
            p("」复合缺陷形态，单靠刻蚀工序无法解释全部异常。"),
          ],
        },
        {
          key: "reason",
          tag: "② 为何反查",
          tagTone: "sky",
          parts: [
            p("必须把混在一起的两套线索拆开求证："),
            p("一路让 FDC 放宽门槛至 3.5σ 细查刻蚀腔，另一路让 YMS 剥离并追踪跨工序次生来源", { strong: true }),
            p("。"),
          ],
        },
        verdictStep,
      ],
    };
    story.plainText = serializePlainText(story);
    return story;
  }

  // Fallback for any future/unknown conflict type
  const rootLabel = ctx.primaryKey || "目标机台";
  const story = {
    tone: "amber",
    title: "冲突破案脉络：跨系统证据不一致，已二轮复核",
    badge: isDegradedOrEscalated ? "复核后暂缓" : "已复核锁定",
    steps: [
      {
        key: "conflict",
        tag: "① 冲突在哪",
        tagTone: "amber",
        parts: [p("良率侧（YMS）与设备侧（FDC）的首轮判断存在分歧，无法直接单边定案。")],
      },
      {
        key: "reason",
        tag: "② 为何反查",
        tagTone: "sky",
        parts: [p("总控发起有界 1 轮定向复核，把两方线索带回对方系统重新交叉取证。")],
      },
      isDegradedOrEscalated
        ? buildDegradedOrEscalatedStep3(decision, ctx, { hadConflict: true })
        : {
            key: "verdict",
            tag: "③ 凭何确认",
            tagTone: "indigo",
            parts: [
              p("跨系统证据交叉印证后，综合可信度达 "),
              p(confPct || "达标", { strong: true, mono: true }),
              p("，锁定真凶为 "),
              p(rootLabel, { strong: true, mono: true }),
              p("。"),
            ],
          },
    ],
  };
  story.plainText = serializePlainText(story);
  return story;
}
