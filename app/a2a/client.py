from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.a2a.protocol import (
    A2ATaskRequest,
    make_fdc_normal_artifact,
    make_fdc_unreachable_artifact,
    make_yms_unreachable_artifact,
    parse_sse_events,
)
from app.config import Settings, get_settings


def _build_seed_fallback_fixtures() -> Dict[str, Dict[str, Any]]:
    """Built-in deterministic fallback scenarios used ONLY when snapshot JSONL file does not exist yet."""
    fixtures: Dict[str, Dict[str, Any]] = {
        "SCEN-01": {
            "scenario_id": "SCEN-01",
            "featured": True,
            "category": "normal_fast_pass",
            "title": "常规高良率批次 0-Token 快路径放行",
            "description": "WM-811K 晶圆图 ONNX 初筛无异常图案（良率 97.8%），无活跃刻蚀 FDC 告警。",
            "lot_id": "LOT-202612-01",
            "wafer_id": "W-LOT01-01",
            "fdc_wafer_map": {"ETCH-01:CH-A": "l29_norm_01"},
            "ground_truth_roots": [],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "normal",
                "lot_id": "LOT-202612-01",
                "wafer_id": "W-LOT01-01",
                "yield_pct": 97.8,
                "defect_pattern": "none",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_fast_pass",
                "suspects": [],
                "evidence_items": [
                    {
                        "evidence_id": "YMS:ONNX-01",
                        "kind": "vision",
                        "summary": "ONNX classified none (conf=0.98, yield=97.8%), fast-pass eligible.",
                    }
                ],
                "wafer_snapshot": {"rows": 16, "cols": 16, "data": ["0" * 16] * 16},
                "summary": "Wafer yield normal (97.8%), no spatial defect pattern detected.",
                "latency_ms": 4.2,
            },
            "fdc_round1": {
                "ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A", 5.5),
            },
            "yms_round2": None,
            "fdc_round2": {},
            "source_sha256": "fallback_seed_scen01",
        },
        "SCEN-05": {
            "scenario_id": "SCEN-05",
            "featured": True,
            "category": "aligned_single_root",
            "title": "射频反射功率爬坡引发 Edge-Ring 良率骤降（多源一致）",
            "description": "YMS 锁定 ETCH-03/CH-B 共性显著，FDC 首轮物理探针同步检出 RF 反射功率 Z=7.82 异常。",
            "lot_id": "LOT-202612-05",
            "wafer_id": "W-LOT05-01",
            "fdc_wafer_map": {"ETCH-03:CH-B": "l29_fault_01"},
            "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
            "should_quarantine_etch_chamber": "ETCH-03:CH-B",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-05",
                "wafer_id": "W-LOT05-01",
                "yield_pct": 74.2,
                "defect_pattern": "Edge-Ring",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-B",
                        "p_value_fdr": 0.0012,
                        "yield_delta": -18.4,
                        "abn_coverage": 0.91,
                        "confidence": 0.89,
                        "evidence_id": "YMS:STAT-01",
                        "wat_pm_note": "RF hours=182h, edge CD shift +4.2nm",
                        "wat_evidence_id": "YMS:SQL-01",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:ONNX-01", "kind": "vision", "summary": "ONNX classified Edge-Ring (conf=0.94, yield=74.2%)"},
                    {"evidence_id": "YMS:STAT-01", "kind": "stat", "summary": "Fisher BH-FDR q=0.0012 on ETCH_MAIN/ETCH-03/CH-B"},
                    {"evidence_id": "YMS:SQL-01", "kind": "sql", "summary": "WAT edge_cd_nm elevated +4.2nm on ETCH-03/CH-B"},
                ],
                "wafer_snapshot": {"rows": 16, "cols": 16, "data": ["1" * 16] * 16},
                "summary": "Edge-Ring yield drop localized to ETCH_MAIN / ETCH-03 / CH-B.",
                "latency_ms": 22.0,
            },
            "fdc_round1": {
                "ETCH-03:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-B",
                    "wafer_id": "l29_fault_01",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 7.82,
                    "rms_z": 3.41,
                    "health_index": 42.5,
                    "pca": {"t2": 28.4, "spe": 14.2, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "causal_roots": ["rf_power"],
                    "top_sensors": [
                        {
                            "variable": "RF Btm Rfl Pwr",
                            "subsystem": "rf_power",
                            "z_score": 7.82,
                            "shape": "ramp_up",
                            "shape_label": "线性爬坡",
                            "slope_r2": 0.84,
                            "role": "root",
                        }
                    ],
                    "manual_hits": [
                        {
                            "evidence_id": "FDC:kb-rf-01",
                            "title": "RF Match & Focus Ring Drift",
                            "snippet": "Check lower electrode RF reflected power and focus ring erosion.",
                        }
                    ],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-01", "kind": "sensor", "summary": "RF Btm Rfl Pwr max|Z|=7.82, PCA elevated"},
                        {"evidence_id": "FDC:kb-rf-01", "kind": "manual", "summary": "Manual kb-rf-01: inspect RF match network"},
                    ],
                    "sparklines": [],
                    "summary": "Physical RF power drift confirmed on ETCH-03/CH-B (max|Z|=7.82).",
                    "latency_ms": 28.1,
                }
            },
            "yms_round2": None,
            "fdc_round2": {},
            "source_sha256": "fallback_seed_scen05",
        },
        "SCEN-10": {
            "scenario_id": "SCEN-10",
            "featured": True,
            "category": "conflict_a_confounder",
            "title": "Conflict-A：路由统计混杂假阳性证伪（免误停好刻蚀腔室）",
            "description": "YMS 首轮将混杂共线性的 ETCH-02/CH-A 排为第 1，FDC 证实其物理完全正常（Z=1.52），二轮排除后锁定 CMP-01/PLATEN-2。",
            "lot_id": "LOT-202612-10",
            "wafer_id": "W-LOT10-01",
            "fdc_wafer_map": {"ETCH-02:CH-A": "l29_norm_02", "ETCH-02:CH-B": "l29_norm_03"},
            "ground_truth_roots": [{"step_id": "CMP_PLANAR", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"}],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-10",
                "wafer_id": "W-LOT10-01",
                "yield_pct": 78.5,
                "defect_pattern": "Scratch",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-02",
                        "chamber_id": "CH-A",
                        "p_value_fdr": 0.0045,
                        "yield_delta": -14.8,
                        "abn_coverage": 0.85,
                        "confidence": 0.84,
                        "evidence_id": "YMS:STAT-10A",
                        "wat_pm_note": "Confounded batch routing through ETCH-02/CH-A",
                        "wat_evidence_id": None,
                    },
                    {
                        "rank": 2,
                        "step_id": "CMP_PLANAR",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-2",
                        "p_value_fdr": 0.0068,
                        "yield_delta": -14.1,
                        "abn_coverage": 0.88,
                        "confidence": 0.81,
                        "evidence_id": "YMS:STAT-10B",
                        "wat_pm_note": "CMP pad life=485 wafers (>450 limit), oxide thickness non-uniformity +6.1%",
                        "wat_evidence_id": "YMS:SQL-10B",
                    },
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:ONNX-10", "kind": "vision", "summary": "ONNX classified Scratch (conf=0.91, yield=78.5%)"},
                    {"evidence_id": "YMS:STAT-10A", "kind": "stat", "summary": "Round-1 Fisher Top-1 on ETCH-02/CH-A (q=0.0045)"},
                    {"evidence_id": "YMS:STAT-10B", "kind": "stat", "summary": "Fisher q=0.0068 on CMP_PLANAR/CMP-01/PLATEN-2"},
                    {"evidence_id": "YMS:SQL-10B", "kind": "sql", "summary": "WAT & PM table confirms CMP-01/PLATEN-2 pad life overdue"},
                ],
                "wafer_snapshot": None,
                "summary": "Initial statistical Top-1 points to ETCH-02/CH-A due to batch routing overlap.",
                "latency_ms": 25.4,
            },
            "fdc_round1": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
                "ETCH-02:CH-B": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-B", 5.5),
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-10",
                "wafer_id": "W-LOT10-01",
                "yield_pct": 78.5,
                "defect_pattern": "Scratch",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "CMP_PLANAR",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-2",
                        "p_value_fdr": 0.0019,
                        "yield_delta": -15.6,
                        "abn_coverage": 0.92,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-10B",
                        "wat_pm_note": "CMP pad life=485 wafers (>450 limit), oxide thickness non-uniformity +6.1%",
                        "wat_evidence_id": "YMS:SQL-10B",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-10B", "kind": "stat", "summary": "After excluding confounder ETCH-02/CH-A, CMP-01/PLATEN-2 q=0.0019"},
                    {"evidence_id": "YMS:SQL-10B", "kind": "sql", "summary": "DuckDB WAT/PM confirms CMP-01/PLATEN-2 pad overdue & slurry particle spike"},
                ],
                "wafer_snapshot": None,
                "summary": "Excluding falsified ETCH-02/CH-A isolates CMP_PLANAR / CMP-01 / PLATEN-2.",
                "latency_ms": 19.8,
            },
            "fdc_round2": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 3.5),
                "ETCH-02:CH-B": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-B", 3.5),
            },
            "source_sha256": "fallback_seed_scen10",
        },
        "SCEN-15": {
            "scenario_id": "SCEN-15",
            "featured": True,
            "category": "conflict_b_subthreshold",
            "title": "Conflict-B：亚阈值早期渐变漂移（二轮无状态降阈 Z=3.5 捕获）",
            "description": "FDC 默认 Z=5.5 漏检早期背冷氦气微漏（max|Z|=4.18），Supervisor 发起二轮降阈复核确认物理根因。",
            "lot_id": "LOT-202612-15",
            "wafer_id": "W-LOT15-01",
            "fdc_wafer_map": {"ETCH-01:CH-B": "l29_sub_15"},
            "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-B"}],
            "should_quarantine_etch_chamber": "ETCH-01:CH-B",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-15",
                "wafer_id": "W-LOT15-01",
                "yield_pct": 81.4,
                "defect_pattern": "Center",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_only",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-01",
                        "chamber_id": "CH-B",
                        "p_value_fdr": 0.0024,
                        "yield_delta": -13.2,
                        "abn_coverage": 0.87,
                        "confidence": 0.86,
                        "evidence_id": "YMS:STAT-15",
                        "wat_pm_note": "Center etch rate +3.8% drift, ESC He flow warning",
                        "wat_evidence_id": "YMS:SQL-15",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:ONNX-15", "kind": "vision", "summary": "ONNX classified Center defect (conf=0.92, yield=81.4%)"},
                    {"evidence_id": "YMS:STAT-15", "kind": "stat", "summary": "Fisher BH-FDR q=0.0024 on ETCH_MAIN/ETCH-01/CH-B"},
                    {"evidence_id": "YMS:SQL-15", "kind": "sql", "summary": "WAT center CD bias elevated on ETCH-01/CH-B"},
                ],
                "wafer_snapshot": None,
                "summary": "Center yield loss points to ETCH-01/CH-B.",
                "latency_ms": 21.3,
            },
            "fdc_round1": {
                "ETCH-01:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "normal",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-01",
                    "chamber_id": "CH-B",
                    "wafer_id": "l29_sub_15",
                    "experiment": "l29",
                    "is_anomaly": False,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 4.18,
                    "rms_z": 2.15,
                    "health_index": 71.0,
                    "pca": {"t2": 15.8, "spe": 7.9, "is_mv_anomaly": True},
                    "primary_subsystem": "esc_cooling",
                    "causal_roots": ["esc_cooling"],
                    "top_sensors": [
                        {
                            "variable": "He Press",
                            "subsystem": "esc_cooling",
                            "z_score": 4.18,
                            "shape": "ramp_up",
                            "shape_label": "单调爬坡",
                            "slope_r2": 0.79,
                            "role": "root",
                        }
                    ],
                    "manual_hits": [],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-15R1", "kind": "sensor", "summary": "Default Z=5.5 no hard alarm, but He Press max|Z|=4.18"}
                    ],
                    "sparklines": [],
                    "summary": "Below Z=5.5 default threshold (max|Z|=4.18), latent drift suspected.",
                    "latency_ms": 24.0,
                }
            },
            "yms_round2": None,
            "fdc_round2": {
                "ETCH-01:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "subthreshold_drift",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-01",
                    "chamber_id": "CH-B",
                    "wafer_id": "l29_sub_15",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 3.5,
                    "max_abs_z": 4.18,
                    "rms_z": 2.15,
                    "health_index": 64.2,
                    "pca": {"t2": 15.8, "spe": 7.9, "is_mv_anomaly": True},
                    "primary_subsystem": "esc_cooling",
                    "causal_roots": ["esc_cooling"],
                    "top_sensors": [
                        {
                            "variable": "He Press",
                            "subsystem": "esc_cooling",
                            "z_score": 4.18,
                            "shape": "ramp_up",
                            "shape_label": "单调爬坡",
                            "slope_r2": 0.79,
                            "role": "root",
                        }
                    ],
                    "manual_hits": [
                        {"evidence_id": "FDC:kb-esc-01", "title": "ESC Helium Backside Cooling Leak", "snippet": "Inspect ESC seal and helium backside pressure controller."}
                    ],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-15R2", "kind": "sensor", "summary": "At z_threshold_override=3.5, He Press max|Z|=4.18 confirmed ramp drift"},
                        {"evidence_id": "FDC:kb-esc-01", "kind": "manual", "summary": "Manual kb-esc-01: ESC backside helium leak check"},
                    ],
                    "sparklines": [],
                    "summary": "Sub-threshold ESC helium cooling drift confirmed at Z>=3.5 (max|Z|=4.18).",
                    "latency_ms": 26.5,
                }
            },
            "source_sha256": "fallback_seed_scen15",
        },
        "SCEN-19": {
            "scenario_id": "SCEN-19",
            "featured": True,
            "category": "conflict_c_composite",
            "title": "Conflict-C：复合缺陷跨工序叠加（Edge-Ring + Scratch 双根因拆分）",
            "description": "晶圆同时叠加等离子体边缘环与机械划伤，拆分为 ETCH-03/CH-A 射频漂移与 CMP-01/PLATEN-1 划伤联合围堵。",
            "lot_id": "LOT-202612-19",
            "wafer_id": "W-LOT19-01",
            "fdc_wafer_map": {"ETCH-03:CH-A": "l29_comp_19"},
            "ground_truth_roots": [
                {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-A"},
                {"step_id": "CMP_PLANAR", "tool_id": "CMP-01", "chamber_id": "PLATEN-1"},
            ],
            "should_quarantine_etch_chamber": "ETCH-03:CH-A",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-19",
                "wafer_id": "W-LOT19-01",
                "yield_pct": 66.8,
                "defect_pattern": "Edge-Ring+Scratch",
                "secondary_pattern": "Scratch",
                "is_composite": True,
                "vision_route": "onnx_plus_vlm",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-A",
                        "p_value_fdr": 0.0015,
                        "yield_delta": -21.0,
                        "abn_coverage": 0.89,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-19A",
                        "wat_pm_note": "Edge-Ring RF hours=195h",
                        "wat_evidence_id": "YMS:SQL-19A",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:VLM-19", "kind": "vision", "summary": "Composite pattern Edge-Ring + radial Scratch detected"},
                    {"evidence_id": "YMS:STAT-19A", "kind": "stat", "summary": "ETCH-03/CH-A accounts for Edge-Ring component (q=0.0015)"},
                    {"evidence_id": "YMS:SQL-19A", "kind": "sql", "summary": "WAT edge ring resistance elevated on ETCH-03/CH-A"},
                ],
                "wafer_snapshot": None,
                "summary": "Composite Edge-Ring + Scratch pattern detected; single-step attribution incomplete.",
                "latency_ms": 33.1,
            },
            "fdc_round1": {
                "ETCH-03:CH-A": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-A",
                    "wafer_id": "l29_comp_19",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 6.94,
                    "rms_z": 3.12,
                    "health_index": 47.0,
                    "pca": {"t2": 24.5, "spe": 12.1, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "causal_roots": ["rf_power"],
                    "top_sensors": [],
                    "manual_hits": [{"evidence_id": "FDC:kb-rf-02", "title": "Focus Ring Edge Plasma Drift", "snippet": "RF impedance drift causes Edge-Ring; cannot cause mechanical scratch."}],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-19", "kind": "sensor", "summary": "ETCH-03/CH-A RF Tune Position max|Z|=6.94"},
                        {"evidence_id": "FDC:kb-rf-02", "kind": "manual", "summary": "RF drift explains plasma Edge-Ring only"},
                    ],
                    "sparklines": [],
                    "summary": "RF drift confirmed on ETCH-03/CH-A (explains Edge-Ring component only).",
                    "latency_ms": 27.4,
                }
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-19",
                "wafer_id": "W-LOT19-01",
                "yield_pct": 66.8,
                "defect_pattern": "Edge-Ring+Scratch",
                "secondary_pattern": "Scratch",
                "is_composite": True,
                "vision_route": "onnx_plus_vlm",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-03",
                        "chamber_id": "CH-A",
                        "p_value_fdr": 0.0015,
                        "yield_delta": -21.0,
                        "abn_coverage": 0.89,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-19A",
                        "wat_pm_note": "Edge-Ring RF hours=195h",
                        "wat_evidence_id": "YMS:SQL-19A",
                    },
                    {
                        "rank": 2,
                        "step_id": "CMP_PLANAR",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-1",
                        "p_value_fdr": 0.0038,
                        "yield_delta": -11.5,
                        "abn_coverage": 0.79,
                        "confidence": 0.82,
                        "evidence_id": "YMS:STAT-19B",
                        "wat_pm_note": "CMP slurry filter differential pressure high, scratch excursion",
                        "wat_evidence_id": "YMS:SQL-19B",
                    },
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:VLM-19", "kind": "vision", "summary": "Composite Edge-Ring + Scratch decomposed"},
                    {"evidence_id": "YMS:STAT-19A", "kind": "stat", "summary": "Component 1 (Edge-Ring): ETCH-03/CH-A (q=0.0015)"},
                    {"evidence_id": "YMS:STAT-19B", "kind": "stat", "summary": "Component 2 (Scratch): CMP-01/PLATEN-1 (q=0.0038)"},
                    {"evidence_id": "YMS:SQL-19B", "kind": "sql", "summary": "CMP-01/PLATEN-1 slurry filter delta-P spike confirmed"},
                ],
                "wafer_snapshot": None,
                "summary": "Decomposed composite defect into ETCH-03/CH-A (Edge-Ring) + CMP-01/PLATEN-1 (Scratch).",
                "latency_ms": 23.5,
            },
            "fdc_round2": {
                "ETCH-03:CH-A": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-A",
                    "wafer_id": "l29_comp_19",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 3.5,
                    "max_abs_z": 6.94,
                    "rms_z": 3.12,
                    "health_index": 47.0,
                    "pca": {"t2": 24.5, "spe": 12.1, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "causal_roots": ["rf_power"],
                    "top_sensors": [],
                    "manual_hits": [{"evidence_id": "FDC:kb-rf-02", "title": "Focus Ring Edge Plasma Drift", "snippet": "RF impedance drift causes Edge-Ring."}],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-19", "kind": "sensor", "summary": "ETCH-03/CH-A RF Tune Position max|Z|=6.94"},
                        {"evidence_id": "FDC:kb-rf-02", "kind": "manual", "summary": "RF drift explains plasma Edge-Ring only"},
                    ],
                    "sparklines": [],
                    "summary": "RF drift confirmed on ETCH-03/CH-A.",
                    "latency_ms": 20.1,
                }
            },
            "source_sha256": "fallback_seed_scen19",
        },
        "SCEN-23": {
            "scenario_id": "SCEN-23",
            "featured": True,
            "category": "unresolved_abstain",
            "title": "随机散点微弱波动（联合置信度 < 0.65 诚实弃权）",
            "description": "证据微弱且刻蚀探针无异常，系统拒绝强行指认唯一根因，转人工专家会诊。",
            "lot_id": "LOT-202612-23",
            "wafer_id": "W-LOT23-01",
            "fdc_wafer_map": {"ETCH-01:CH-A": "l29_norm_23"},
            "ground_truth_roots": [],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-23",
                "wafer_id": "W-LOT23-01",
                "yield_pct": 89.2,
                "defect_pattern": "Random",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_plus_vlm",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "ETCH_MAIN",
                        "tool_id": "ETCH-01",
                        "chamber_id": "CH-A",
                        "p_value_fdr": 0.14,
                        "yield_delta": -4.2,
                        "abn_coverage": 0.41,
                        "confidence": 0.46,
                        "evidence_id": "YMS:STAT-23",
                        "wat_pm_note": "within spec, no significant WAT shift",
                        "wat_evidence_id": None,
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:ONNX-23", "kind": "vision", "summary": "Random low-density particles (yield=89.2%)"},
                    {"evidence_id": "YMS:STAT-23", "kind": "stat", "summary": "Weak non-significant Fisher q=0.14"},
                ],
                "wafer_snapshot": None,
                "summary": "Inconclusive random defect distribution without significant tool commonality.",
                "latency_ms": 20.4,
            },
            "fdc_round1": {
                "ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A", 5.5),
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-202612-23",
                "wafer_id": "W-LOT23-01",
                "yield_pct": 89.2,
                "defect_pattern": "Random",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_plus_vlm",
                "suspects": [
                    {
                        "rank": 1,
                        "step_id": "CLEAN_WET",
                        "tool_id": "CLN-01",
                        "chamber_id": "BATH-1",
                        "p_value_fdr": 0.18,
                        "yield_delta": -3.1,
                        "abn_coverage": 0.35,
                        "confidence": 0.42,
                        "evidence_id": "YMS:STAT-23B",
                        "wat_pm_note": "within spec, normal particle count",
                        "wat_evidence_id": None,
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-23B", "kind": "stat", "summary": "Secondary drill-down weak q=0.18 on CLN-01/BATH-1"},
                ],
                "wafer_snapshot": None,
                "summary": "No statistically or physically significant single root cause found.",
                "latency_ms": 18.0,
            },
            "fdc_round2": {
                "ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A", 3.5),
            },
            "source_sha256": "fallback_seed_scen23",
        },
    }
    # Alias SCEN-02..SCEN-12 in fallback seed so load test SCEN-01..SCEN-12 works even before snapshot recorder runs
    seed_cycle = ["SCEN-01", "SCEN-05", "SCEN-10", "SCEN-15", "SCEN-19", "SCEN-23"]
    for idx in range(1, 25):
        sid = f"SCEN-{idx:02d}"
        if sid not in fixtures:
            template = copy.deepcopy(fixtures[seed_cycle[(idx - 1) % len(seed_cycle)]])
            template["scenario_id"] = sid
            template["featured"] = idx in (1, 5, 10, 15, 19, 23)
            fixtures[sid] = template
    return fixtures


_FIXTURE_CACHE_LOCK = threading.RLock()
_FIXTURE_CACHE: Dict[str, Tuple[int, Dict[str, Dict[str, Any]]]] = {}


def load_recorded_fixtures(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Load recorded A2A JSONL fixtures with mtime-aware caching; falls back to seed fixtures if file not yet generated."""
    target = Path(path or get_settings().snapshot_fixtures_path)
    if not target.is_file():
        return _build_seed_fallback_fixtures()

    key = str(target.resolve())
    stat = target.stat()
    mtime_ns = int(stat.st_mtime_ns)
    with _FIXTURE_CACHE_LOCK:
        cached = _FIXTURE_CACHE.get(key)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]

        loaded: Dict[str, Dict[str, Any]] = {}
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            item = json.loads(line)
            sid = str(item.get("scenario_id") or "").strip()
            if sid:
                loaded[sid] = item
        if not loaded:
            loaded = _build_seed_fallback_fixtures()
        _FIXTURE_CACHE[key] = (mtime_ns, loaded)
        return loaded


class A2ATransport:
    """Abstract dual-transport interface for A2A sub-agent invocation."""

    mode: str = "snapshot"

    def list_scenarios(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def get_scenario(self, scenario_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    async def get_agent_card(self, agent_id: str, trace_id: str = "") -> Dict[str, Any]:
        raise NotImplementedError

    async def run_yms_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        raise NotImplementedError

    async def run_fdc_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        raise NotImplementedError


class SnapshotReplayTransport(A2ATransport):
    """Deterministic recorded-snapshot A2A transport supporting disk JSONL and custom in-memory unit-test fixtures."""

    mode = "snapshot"

    def __init__(
        self,
        fixtures_path: Optional[Path] = None,
        fixtures: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> None:
        self._fixtures_path = fixtures_path
        self._custom_fixtures = copy.deepcopy(fixtures) if fixtures is not None else None

    def _all_fixtures(self) -> Dict[str, Dict[str, Any]]:
        if self._custom_fixtures is not None:
            return self._custom_fixtures
        return load_recorded_fixtures(self._fixtures_path)

    def list_scenarios(self) -> List[Dict[str, Any]]:
        items = list(self._all_fixtures().values())
        items.sort(key=lambda x: str(x.get("scenario_id") or ""))
        summaries: List[Dict[str, Any]] = []
        for sc in items:
            summaries.append(
                {
                    "scenario_id": sc.get("scenario_id"),
                    "featured": bool(sc.get("featured", False)),
                    "category": sc.get("category"),
                    "title": sc.get("title"),
                    "description": sc.get("description"),
                    "lot_id": sc.get("lot_id"),
                    "wafer_id": sc.get("wafer_id"),
                    "fdc_wafer_map": dict(sc.get("fdc_wafer_map") or {}),
                    "should_quarantine_etch_chamber": sc.get("should_quarantine_etch_chamber"),
                    "source_sha256": sc.get("source_sha256", ""),
                }
            )
        return summaries

    def get_scenario(self, scenario_id: str) -> Optional[Dict[str, Any]]:
        item = self._all_fixtures().get(scenario_id)
        return copy.deepcopy(item) if item is not None else None

    async def get_agent_card(self, agent_id: str, trace_id: str = "") -> Dict[str, Any]:
        if agent_id == "fdc-agent":
            return {
                "agent_id": "fdc-agent",
                "name": "Semiconductor Etch FDC Agent (LAM 9600)",
                "protocol_version": "a2a-fab-lite-1.0",
                "stage": "in_process_fdc",
                "status": "ready_snapshot",
                "capabilities": [
                    "sensor_zscore_72d",
                    "pca_t2_spe",
                    "causal_pruning",
                    "stateless_threshold_override",
                    "hybrid_manual_rag",
                ],
                "endpoints": {"agent_card": "/.well-known/agent.json", "task_stream": "/a2a/tasks/stream"},
                "sla_timeout_ms": 15000,
            }
        return {
            "agent_id": "yms-agent",
            "name": "Semiconductor Wafer YMS Root-Cause Agent",
            "protocol_version": "a2a-fab-lite-1.0",
            "stage": "post_process_yms",
            "status": "ready_snapshot",
            "capabilities": [
                "wafer_onnx_vlm",
                "fisher_bh_fdr",
                "confounder_exclusion_drilldown",
                "composite_defect_split",
                "readonly_sqlglot_duckdb",
            ],
            "endpoints": {"agent_card": "/.well-known/agent.json", "task_stream": "/a2a/tasks/stream"},
            "sla_timeout_ms": 15000,
        }

    async def run_yms_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        sc = self.get_scenario(scenario_id or "")
        if sc is None:
            raise KeyError(f"Scenario '{scenario_id}' not found in snapshot fixtures.")

        if request.round >= 2 and sc.get("yms_round2"):
            artifact = copy.deepcopy(sc["yms_round2"])
        else:
            artifact = copy.deepcopy(sc["yms_round1"])
            if request.round >= 2:
                excl_chambers = {str(c).upper() for c in (request.parameters.get("exclude_chambers") or [])}
                excl_tools = {str(t).upper() for t in (request.parameters.get("exclude_tools") or [])}
                if excl_chambers or excl_tools:
                    filtered = [
                        s
                        for s in (artifact.get("suspects") or [])
                        if f"{s.get('tool_id', '')}:{s.get('chamber_id', '')}".upper() not in excl_chambers
                        and str(s.get("tool_id", "")).upper() not in excl_tools
                    ]
                    for idx, item in enumerate(filtered, start=1):
                        item["rank"] = idx
                    artifact["suspects"] = filtered

        working = [
            {
                "event": "working",
                "task_id": request.task_id,
                "session_id": request.session_id,
                "agent_id": "yms-agent",
                "round": request.round,
                "step": "wafer_attribution",
                "message": f"YMS executing round-{request.round} wafer attribution on {artifact.get('lot_id')}",
            }
        ]
        return working, artifact

    async def run_fdc_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        sc = self.get_scenario(scenario_id or "")
        if sc is None:
            raise KeyError(f"Scenario '{scenario_id}' not found in snapshot fixtures.")

        step_id = str(request.parameters.get("step_id") or "ETCH_MAIN")
        tool_id = str(request.parameters.get("tool_id") or "ETCH-01").upper()
        chamber_id = str(request.parameters.get("chamber_id") or "CH-A").upper()
        ch_key = f"{tool_id}:{chamber_id}"
        z_override = request.parameters.get("z_threshold_override")
        use_round2 = request.round >= 2 or (z_override is not None and float(z_override) < 5.0)

        fdc_r1 = sc.get("fdc_round1") or {}
        fdc_r2 = sc.get("fdc_round2") or {}

        # Case-insensitive key lookup
        r1_norm = {str(k).upper(): v for k, v in fdc_r1.items()}
        r2_norm = {str(k).upper(): v for k, v in fdc_r2.items()}

        chosen: Optional[Dict[str, Any]] = None
        if use_round2 and ch_key in r2_norm:
            chosen = copy.deepcopy(r2_norm[ch_key])
        elif ch_key in r1_norm:
            chosen = copy.deepcopy(r1_norm[ch_key])
        elif ch_key in r2_norm:
            chosen = copy.deepcopy(r2_norm[ch_key])

        if chosen is None:
            z_used = float(z_override) if z_override is not None else 5.5
            chosen = make_fdc_normal_artifact(step_id, tool_id, chamber_id, z_threshold=z_used)

        working = [
            {
                "event": "working",
                "task_id": request.task_id,
                "session_id": request.session_id,
                "agent_id": "fdc-agent",
                "round": request.round,
                "step": "sensor_72d_probe",
                "message": f"FDC probing {ch_key} (round={request.round}, z_override={z_override})",
            }
        ]
        return working, chosen


_LOOP_CLIENTS_LOCK = threading.RLock()
_LOOP_HTTP_CLIENTS: Dict[Tuple[int, bool], httpx.AsyncClient] = {}


def get_shared_http_client(timeout_sec: float = 5.0, *, trust_env: bool = False) -> httpx.AsyncClient:
    """Return a shared Keep-Alive httpx.AsyncClient bound safely to the active asyncio event loop.

    Local A2A loopback calls default to ``trust_env=False`` so host HTTP_PROXY/ALL_PROXY cannot
    hijack ``127.0.0.1:8001/:8002`` traffic; external LLM callers opt into ``trust_env=True`` on a
    separate client pool.
    """
    loop = asyncio.get_running_loop()
    pool_key = (id(loop), bool(trust_env))
    with _LOOP_CLIENTS_LOCK:
        client = _LOOP_HTTP_CLIENTS.get(pool_key)
        if client is None or client.is_closed:
            # Prune stale closed entries to avoid leaking descriptors across test loops
            if len(_LOOP_HTTP_CLIENTS) > 16:
                _LOOP_HTTP_CLIENTS.clear()
            client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                timeout=httpx.Timeout(connect=1.2, read=max(1.5, float(timeout_sec)), write=3.0, pool=2.0),
                trust_env=bool(trust_env),
            )
            _LOOP_HTTP_CLIENTS[pool_key] = client
        return client


async def close_shared_http_clients() -> None:
    with _LOOP_CLIENTS_LOCK:
        clients = list(_LOOP_HTTP_CLIENTS.values())
        _LOOP_HTTP_CLIENTS.clear()
    for c in clients:
        if not c.is_closed:
            try:
                await c.aclose()
            except Exception:
                pass


class LiveHttpTransport(A2ATransport):
    """Live HTTP A2A transport pooling Keep-Alive requests to :8001 (FDC) & :8002 (YMS) with chaos degradation."""

    mode = "live"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        snapshot_catalog: Optional[SnapshotReplayTransport] = None,
        allow_offline_yms_fallback: bool = False,
    ) -> None:
        self._settings = settings
        self._injected_client = http_client
        self._catalog = snapshot_catalog or SnapshotReplayTransport()
        self._allow_offline_yms_fallback = bool(allow_offline_yms_fallback)

    def _cfg(self) -> Settings:
        return self._settings or get_settings()

    def _client(self) -> httpx.AsyncClient:
        if self._injected_client is not None:
            return self._injected_client
        return get_shared_http_client(timeout_sec=self._cfg().a2a_timeout_sec, trust_env=False)

    def list_scenarios(self) -> List[Dict[str, Any]]:
        return self._catalog.list_scenarios()

    def get_scenario(self, scenario_id: str) -> Optional[Dict[str, Any]]:
        return self._catalog.get_scenario(scenario_id)

    async def get_agent_card(self, agent_id: str, trace_id: str = "") -> Dict[str, Any]:
        cfg = self._cfg()
        base_url = cfg.fdc_base_url if agent_id == "fdc-agent" else cfg.yms_base_url
        headers = {"X-Trace-ID": trace_id} if trace_id else {}
        try:
            resp = await self._client().get(f"{base_url}/.well-known/agent.json", headers=headers, timeout=1.5)
            if resp.status_code == 200:
                card = resp.json()
                card["status"] = "online"
                return card
            return {"agent_id": agent_id, "status": "unreachable", "http_status": resp.status_code}
        except Exception as exc:
            return {"agent_id": agent_id, "status": "unreachable", "error": type(exc).__name__}

    async def _post_a2a_stream(
        self,
        base_url: str,
        request: A2ATaskRequest,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], Optional[str]]:
        headers = {"Accept": "text/event-stream, application/json"}
        if trace_id:
            headers["X-Trace-ID"] = trace_id
        url = f"{base_url}/a2a/tasks/stream"
        req_timeout = httpx.Timeout(
            connect=1.2,
            read=max(1.5, float(self._cfg().a2a_timeout_sec)),
            write=3.0,
            pool=2.0,
        )
        try:
            resp = await self._client().post(url, json=request.model_dump(), headers=headers, timeout=req_timeout)
            if resp.status_code >= 400:
                return [], None, f"http_{resp.status_code}"

            ctype = (resp.headers.get("content-type") or "").lower()
            working: List[Dict[str, Any]] = []
            completed_artifact: Optional[Dict[str, Any]] = None

            if "application/json" in ctype and not resp.text.lstrip().startswith("data:"):
                body = resp.json()
                if isinstance(body, dict):
                    completed_artifact = body.get("artifact") or body
            else:
                for ev in parse_sse_events(resp.text):
                    if ev.get("event") == "working":
                        working.append(ev)
                    elif ev.get("event") == "completed" and isinstance(ev.get("artifact"), dict):
                        completed_artifact = ev["artifact"]

            if completed_artifact is None:
                return working, None, "empty_a2a_artifact"
            return working, completed_artifact, None
        except httpx.TimeoutException:
            return [], None, "timeout"
        except httpx.HTTPError as exc:
            return [], None, type(exc).__name__
        except Exception as exc:
            return [], None, f"transport_error:{type(exc).__name__}"

    async def run_yms_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        cfg = self._cfg()
        working, artifact, err = await self._post_a2a_stream(cfg.yms_base_url, request, trace_id=trace_id)
        if artifact is not None:
            return working, artifact

        # Only opt-in offline chaos harnesses may replay recorded YMS snapshots when :8002 is absent;
        # production Live mode must ALWAYS surface honest yms_unreachable degradation instead of stale snapshots.
        if (
            self._allow_offline_yms_fallback
            and self._injected_client is None
            and scenario_id
            and self.get_scenario(scenario_id) is not None
        ):
            snap_w, snap_art = await self._catalog.run_yms_task(request, scenario_id=scenario_id, trace_id=trace_id)
            snap_art["transport_fallback"] = f"yms_live_offline_fallback ({err})"
            return snap_w, snap_art

        lot_id = str(request.parameters.get("lot_id") or "")
        wafer_id = str(request.parameters.get("wafer_id") or "")
        return working, make_yms_unreachable_artifact(lot_id, wafer_id, reason=err or "unreachable")

    async def run_fdc_task(
        self,
        request: A2ATaskRequest,
        scenario_id: Optional[str] = None,
        trace_id: str = "",
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        cfg = self._cfg()
        step_id = str(request.parameters.get("step_id") or "ETCH_MAIN")
        tool_id = str(request.parameters.get("tool_id") or "ETCH-UNKNOWN")
        chamber_id = str(request.parameters.get("chamber_id") or "CH-UNKNOWN")

        working, artifact, err = await self._post_a2a_stream(cfg.fdc_base_url, request, trace_id=trace_id)
        if artifact is not None:
            return working, artifact

        # Graceful chaos resilience: NEVER crash or guess normal when FDC is down!
        degraded = make_fdc_unreachable_artifact(
            step_id=step_id,
            tool_id=tool_id,
            chamber_id=chamber_id,
            reason=err or "fdc_connection_failed",
        )
        return working, degraded
