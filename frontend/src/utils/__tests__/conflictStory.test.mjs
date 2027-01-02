import test from "node:test";
import assert from "node:assert/strict";
import { buildConflictStory } from "../conflictStory.js";

const FORBIDDEN_LEAKS = [
  /z_threshold_override/i,
  /CONFLICT_[ABC]_[A-Z]+/,
  /is_anomaly/i,
  /escalated_human_council/i,
  /fdc_unreachable/i,
  /yms_unreachable/i,
  /\bundefined\b/,
  /\bNaN\b/,
  /\[object Object\]/,
];

function assertCleanStory(story) {
  assert.ok(story, "expected non-null story");
  assert.equal(story.steps.length, 3, "expected exactly 3 causal steps");
  for (const step of story.steps) {
    assert.ok(step.tag && step.tag.length >= 4, `invalid step tag: ${step.tag}`);
    const joined = step.parts.map((p) => p.text).join("");
    assert.ok(joined.trim().length > 10, `step text too short: ${joined}`);
  }
  for (const pat of FORBIDDEN_LEAKS) {
    assert.doesNotMatch(story.plainText, pat, `forbidden leak matched ${pat} in:\n${story.plainText}`);
  }
}

test("returns null for fast_pass_normal and clean Round-1 consensus", () => {
  assert.equal(
    buildConflictStory({
      conflictEvent: null,
      decision: { status: "fast_pass_normal", joint_confidence: 1.0 },
      cardEvents: [],
    }),
    null
  );
  assert.equal(
    buildConflictStory({
      conflictEvent: null,
      decision: {
        status: "resolved",
        joint_confidence: 0.91,
        primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-A" },
        yms_degraded: false,
        fdc_degraded: false,
        partial_fdc_degraded: false,
        allow_auto_quarantine: true,
      },
      cardEvents: [],
    }),
    null
  );
});

test("CONFLICT_B_SUBTHRESHOLD explains conflict, why threshold was relaxed, and why cross-evidence confirms root", () => {
  const story = buildConflictStory({
    conflictEvent: {
      conflict_type: "CONFLICT_B_SUBTHRESHOLD",
      summary: "raw backend summary with z_threshold_override=3.5",
      followup_actions: ["携带晶圆缺陷模式追问 FDC (z_threshold_override=3.5)"],
    },
    decision: {
      status: "resolved",
      joint_confidence: 0.86,
      allow_auto_quarantine: true,
      primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-B" },
      secondary_roots: [],
      falsified_suspects: [],
    },
    cardEvents: [
      {
        event: "agent_report",
        agent_id: "yms-agent",
        artifact: {
          defect_pattern: "Edge-Ring",
          suspects: [{ step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-B" }],
        },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-01:CH-B",
        artifact: {
          tool_id: "ETCH-01",
          chamber_id: "CH-B",
          is_anomaly: false,
          max_abs_z: 3.86,
          primary_subsystem: "rf_power",
        },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-01:CH-B",
        artifact: {
          tool_id: "ETCH-01",
          chamber_id: "CH-B",
          is_anomaly: true,
          max_abs_z: 3.86,
          primary_subsystem: "rf_power",
        },
      },
    ],
  });

  assertCleanStory(story);
  assert.equal(story.steps[0].tag, "① 冲突在哪");
  assert.equal(story.steps[1].tag, "② 为何反查");
  assert.equal(story.steps[2].tag, "③ 凭何确认");
  assert.match(story.plainText, /ETCH-01:CH-B/);
  assert.match(story.plainText, /边缘环状/);
  assert.match(story.plainText, /3\.86σ/);
  assert.match(story.plainText, /3\.5σ/);
  assert.match(story.plainText, /射频功率子系统/);
  assert.match(story.plainText, /86%/);
});

test("CONFLICT_A_CONFOUNDER explains falsification of healthy chamber and locking true non-etch root", () => {
  const story = buildConflictStory({
    conflictEvent: { conflict_type: "CONFLICT_A_CONFOUNDER" },
    decision: {
      status: "resolved",
      joint_confidence: 0.84,
      allow_auto_quarantine: true,
      primary_root: { step_id: "LITHO_SCAN", tool_id: "LITHO-02", chamber_id: "CH-A" },
      falsified_suspects: [{ step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-A" }],
    },
    cardEvents: [
      {
        event: "agent_report",
        agent_id: "yms-agent",
        artifact: {
          defect_pattern: "Edge-Loc",
          suspects: [{ step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-A" }],
        },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-01:CH-A",
        artifact: { tool_id: "ETCH-01", chamber_id: "CH-A", is_anomaly: false, max_abs_z: 1.2 },
      },
    ],
  });

  assertCleanStory(story);
  assert.match(story.plainText, /ETCH-01:CH-A/);
  assert.match(story.plainText, /1\.20σ/);
  assert.match(story.plainText, /免停好腔/);
  assert.match(story.plainText, /边缘局部/);
  assert.match(story.plainText, /LITHO-02:CH-A/);
  assert.match(story.plainText, /84%/);
});

test("CONFLICT_A_CONFOUNDER locking another etch chamber cites concrete sigma, subsystem, and defect pattern", () => {
  const story = buildConflictStory({
    conflictEvent: { conflict_type: "CONFLICT_A_CONFOUNDER" },
    decision: {
      status: "resolved",
      joint_confidence: 0.966,
      allow_auto_quarantine: true,
      primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-03", chamber_id: "CH-B" },
      falsified_suspects: [{ step_id: "ETCH_BARC", tool_id: "ETCH-02", chamber_id: "CH-A" }],
    },
    cardEvents: [
      {
        event: "agent_report",
        agent_id: "yms-agent",
        artifact: {
          defect_pattern: "Edge-Ring",
          suspects: [{ step_id: "ETCH_BARC", tool_id: "ETCH-02", chamber_id: "CH-A" }],
        },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-02:CH-A",
        artifact: { tool_id: "ETCH-02", chamber_id: "CH-A", is_anomaly: false, max_abs_z: 1.64 },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-03:CH-B",
        artifact: {
          tool_id: "ETCH-03",
          chamber_id: "CH-B",
          is_anomaly: true,
          max_abs_z: 6.61,
          primary_subsystem: "vacuum_pressure",
        },
      },
    ],
  });

  assertCleanStory(story);
  assert.match(story.plainText, /ETCH-02:CH-A/);
  assert.match(story.plainText, /1\.64σ/);
  assert.match(story.plainText, /ETCH-03:CH-B/);
  assert.match(story.plainText, /6\.61σ/);
  assert.match(story.plainText, /真空压力子系统/);
  assert.match(story.plainText, /边缘环状/);
  assert.match(story.plainText, /97%/);
});

test("CONFLICT_C_COMPOSITE explains dual-source split and combined verdict", () => {
  const story = buildConflictStory({
    conflictEvent: { conflict_type: "CONFLICT_C_COMPOSITE" },
    decision: {
      status: "resolved",
      joint_confidence: 0.88,
      allow_auto_quarantine: true,
      primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-B" },
      secondary_roots: [{ step_id: "CMP_POLISH", tool_id: "CMP-01", chamber_id: "PLATEN-1" }],
    },
    cardEvents: [
      {
        event: "agent_report",
        agent_id: "yms-agent",
        artifact: {
          defect_pattern: "Edge-Ring+Scratch",
          secondary_pattern: "Scratch",
          is_composite: true,
          suspects: [
            {
              step_id: "CMP_POLISH",
              tool_id: "CMP-01",
              chamber_id: "PLATEN-1",
              abn_coverage: 0.9167,
              yield_delta: -20.15,
              wat_pm_note: "RF/run hours=290.0h (Pad Conditioning Overdue), contact_res +6.7ohm",
            },
          ],
        },
      },
      {
        event: "agent_report",
        agent_id: "fdc-agent",
        target: "ETCH-01:CH-B",
        artifact: { tool_id: "ETCH-01", chamber_id: "CH-B", is_anomaly: true, max_abs_z: 4.12 },
      },
    ],
  });

  assertCleanStory(story);
  assert.match(story.plainText, /边缘环状 \+ 机械划伤/);
  assert.match(story.plainText, /ETCH-01:CH-B/);
  assert.match(story.plainText, /CMP-01:PLATEN-1/);
  assert.match(story.plainText, /92%/);
  assert.match(story.plainText, /-20\.[12]%/);
  assert.match(story.plainText, /抛光垫修整超期/);
  assert.match(story.plainText, /88%/);
});

test("handles all degradation, escalation, partial-degraded, and sparse edge states safely", () => {
  const edgeCases = [
    // Low confidence abstain without conflict
    {
      name: "low_confidence_abstain",
      input: {
        conflictEvent: null,
        decision: { status: "escalated_human_council", joint_confidence: 0.54 },
        cardEvents: [],
      },
      mustMatch: [/54%/, /诚实弃权/],
    },
    // YMS unreachable
    {
      name: "yms_offline",
      input: {
        conflictEvent: null,
        decision: { status: "escalated_human_council", yms_degraded: true, joint_confidence: 0.0 },
        cardEvents: [],
      },
      mustMatch: [/YMS/, /人工专家会诊/],
    },
    // Both offline
    {
      name: "dual_offline",
      input: {
        conflictEvent: null,
        decision: { status: "escalated_human_council", yms_degraded: true, fdc_degraded: true, joint_confidence: 0.0 },
        cardEvents: [],
      },
      mustMatch: [/同时断连/, /人工专家会诊/],
    },
    // Blocking FDC degraded (resolved but allow_auto_quarantine=false)
    {
      name: "blocking_fdc_degraded",
      input: {
        conflictEvent: null,
        decision: {
          status: "resolved",
          fdc_degraded: true,
          allow_auto_quarantine: false,
          primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-02", chamber_id: "CH-B" },
        },
        cardEvents: [],
      },
      mustMatch: [/ETCH-02:CH-B/, /暂缓自动停腔/],
    },
    // Partial non-blocking FDC degraded
    {
      name: "partial_fdc_degraded",
      input: {
        conflictEvent: null,
        decision: {
          status: "resolved",
          partial_fdc_degraded: true,
          fdc_degraded: false,
          degraded_chambers: ["ETCH-03:CH-A"],
          allow_auto_quarantine: true,
          joint_confidence: 0.89,
          primary_root: { step_id: "ETCH_MAIN", tool_id: "ETCH-01", chamber_id: "CH-B" },
        },
        cardEvents: [],
      },
      mustMatch: [/ETCH-03:CH-A/, /ETCH-01:CH-B/, /89%/],
    },
    // Conflict followed by escalation
    {
      name: "conflict_then_escalate",
      input: {
        conflictEvent: { conflict_type: "CONFLICT_B_SUBTHRESHOLD" },
        decision: { status: "escalated_human_council", joint_confidence: 0.58 },
        cardEvents: [],
      },
      mustMatch: [/58%/, /诚实弃权/],
    },
    // Sparse unknown conflict payload
    {
      name: "sparse_unknown_conflict",
      input: {
        conflictEvent: {},
        decision: {},
        cardEvents: [],
      },
      mustMatch: [/跨系统证据不一致/],
    },
  ];

  for (const tc of edgeCases) {
    const story = buildConflictStory(tc.input);
    assertCleanStory(story);
    for (const pat of tc.mustMatch) {
      assert.match(story.plainText, pat, `case ${tc.name} failed to match ${pat}:\n${story.plainText}`);
    }
  }
});
