import test from "node:test";
import assert from "node:assert/strict";
import {
  buildFdcExecutiveBrief,
  buildYmsExecutiveBrief,
  formatToolActionName,
  sanitizeEngineeringTerms,
} from "../specialistBrief.js";

test("formatToolActionName translates FDC and YMS tool names to formal Chinese", () => {
  assert.equal(formatToolActionName("get_lot_trend", "fdc"), "批次健康趋势查询");
  assert.equal(formatToolActionName("search_manual", "fdc"), "机台维修手册检索");
  assert.equal(formatToolActionName("search_past_cases", "fdc"), "历史相似案例检索");
  assert.equal(formatToolActionName("run_fisher_commonality", "yms"), "MES 批次共性归因检验");
});

test("sanitizeEngineeringTerms replaces raw code identifiers with formal engineering Chinese", () => {
  const out = sanitizeEngineeringTerms("bottom_rf 伴随偏移，p_fdr=6.1e-05 且 wafer_visited=true");
  assert.match(out, /底部射频子系统/);
  assert.match(out, /显著性校正 q=6\.1e-05/);
  assert.match(out, /确认经该腔室加工/);
  assert.doesNotMatch(out, /\bbottom_rf\b/);
  assert.doesNotMatch(out, /\bwafer_visited\b/);
});

test("buildYmsExecutiveBrief generates formal 3-step structure for abnormal and normal wafers", () => {
  const abn = buildYmsExecutiveBrief({
    report: {
      defect_pattern: "Donut",
      severity: "high",
      is_composite: false,
      root_cause_hypotheses: [{ step_id: "ETCH_MAIN", tool_id: "ETCH-02", chamber_id: "CH-B" }],
      d3_containment: ["立即暂停 ETCH-02:CH-B 投片并隔离在制批次"],
      d5_corrective: ["检修 APC 节流阀与真空压力控制回路"],
    },
    waferMap: { yield_pct: 88.66 },
    commonality: [{ yield_delta: -5.34 }],
  });
  assert.equal(abn.steps.length, 3);
  assert.equal(abn.steps[0].tag, "① 异常表征");
  assert.equal(abn.steps[1].tag, "② 归因依据");
  assert.equal(abn.steps[2].tag, "③ 处置建议");
  const full = abn.steps.map((s) => s.parts.map((x) => x.text).join("")).join("\n");
  assert.match(full, /88\.7%/);
  assert.match(full, /ETCH-02:CH-B/);
  assert.match(full, /5\.3%/);

  const norm = buildYmsExecutiveBrief({
    report: { defect_pattern: "none", severity: "normal" },
    waferMap: { yield_pct: 98.4 },
    reviewStatus: "fast_pass",
  });
  assert.equal(norm.tone, "emerald");
  assert.equal(norm.steps.length, 3);
});

test("buildFdcExecutiveBrief handles hard anomaly, sub-threshold drift, and calm states formally", () => {
  const hard = buildFdcExecutiveBrief({
    detail: {
      detection: { max_abs_z: 18.9, health_index: 0.0, is_anomaly: true },
      top_contributors: [{ sensor: "Pressure" }],
      causal_topology: { upstream_roots: ["vacuum_pressure"], downstream_effects: ["bottom_rf"] },
    },
    analysisResult: {
      report: {
        possible_causes: [{ text: "电容薄膜规零点漂移诱发节流阀代偿" }],
        recommended_checks: [{ text: "核查薄膜规零点漂移与节流阀响应滞后" }],
      },
    },
  });
  assert.equal(hard.steps[0].tag, "① 异常监测");
  assert.equal(hard.steps[1].tag, "② 根因定位");
  assert.equal(hard.steps[2].tag, "③ 检修建议");
  const hardText = hard.steps.map((s) => s.parts.map((x) => x.text).join("")).join("\n");
  assert.match(hardText, /18\.90σ/);
  assert.match(hardText, /真空压力子系统/);
  assert.match(hardText, /底部射频子系统/);

  const sub = buildFdcExecutiveBrief({
    detail: {
      detection: { max_abs_z: 4.39, health_index: 69.4, is_anomaly: false },
      causal_topology: { upstream_roots: ["vacuum_pressure"] },
    },
    analysisResult: { report: { status: "insufficient_evidence", possible_causes: [], recommended_checks: [] } },
  });
  assert.equal(sub.tone, "amber");
  assert.match(sub.steps[0].parts.map((x) => x.text).join(""), /3\.5σ ~ 5\.5σ/);

  const calm = buildFdcExecutiveBrief({
    detail: { detection: { max_abs_z: 1.63, health_index: 99.4, is_anomaly: false } },
    analysisResult: { report: { status: "insufficient_evidence", possible_causes: [], recommended_checks: [] } },
  });
  assert.equal(calm.tone, "emerald");
});
