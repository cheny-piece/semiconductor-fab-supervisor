from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Tuple

from fastapi.testclient import TestClient
import pytest

from app.a2a.protocol import make_fdc_normal_artifact, parse_sse_events


def parse_sse_stream(raw_text: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    events = parse_sse_events(raw_text)
    done_record: Dict[str, Any] = {}
    for ev in events:
        if ev.get("event") == "done":
            done_record = ev.get("record") or {}
    return events, done_record


@pytest.fixture(autouse=True)
def isolated_supervisor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_supervisor_isolated.db"
    monkeypatch.setenv("SUPERVISOR_DB_PATH", str(db_file))
    monkeypatch.setenv("TRANSPORT_MODE", "snapshot")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("DAILY_LLM_QUOTA", "50")
    monkeypatch.setenv("DEMO_PROTECT_DELETE", "0")
    monkeypatch.setenv("SUPERVISOR_APPROVER_KEY", "")
    monkeypatch.setenv("SUPERVISOR_ADMIN_KEY", "unit-test-admin-key")
    return db_file


@pytest.fixture()
def api_client() -> TestClient:
    from app.main import app

    with TestClient(app) as client:
        yield client


@pytest.fixture()
def custom_unit_fixtures() -> Dict[str, Dict[str, Any]]:
    """Self-contained deterministic fixtures covering all 7 supervisor execution branches."""
    return {
        "UNIT-NORM": {
            "scenario_id": "UNIT-NORM",
            "featured": True,
            "category": "normal_fast_pass",
            "title": "正常批次 0-Token 短路",
            "description": "高良率无缺陷批次",
            "lot_id": "LOT-UNIT-01",
            "wafer_id": "W-U01",
            "fdc_wafer_map": {"ETCH-01:CH-A": "w_norm"},
            "ground_truth_roots": [],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "normal",
                "lot_id": "LOT-UNIT-01",
                "wafer_id": "W-U01",
                "yield_pct": 98.1,
                "defect_pattern": "none",
                "secondary_pattern": None,
                "is_composite": False,
                "vision_route": "onnx_fast_pass",
                "suspects": [],
                "evidence_items": [{"evidence_id": "YMS:ONNX-U1", "kind": "vision", "summary": "Normal wafer"}],
                "summary": "Normal wafer fast pass.",
                "latency_ms": 3.1,
            },
            "fdc_round1": {"ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A")},
            "yms_round2": None,
            "fdc_round2": {},
        },
        "UNIT-ALIGNED": {
            "scenario_id": "UNIT-ALIGNED",
            "featured": True,
            "category": "aligned_single_root",
            "title": "YMS 与 FDC 首轮一致锁定刻蚀腔室",
            "description": "ETCH-03:CH-B 射频异常一致",
            "lot_id": "LOT-UNIT-02",
            "wafer_id": "W-U02",
            "fdc_wafer_map": {"ETCH-03:CH-B": "w_rf_fault"},
            "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-B"}],
            "should_quarantine_etch_chamber": "ETCH-03:CH-B",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-02",
                "wafer_id": "W-U02",
                "yield_pct": 73.5,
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
                        "p_value_fdr": 0.0009,
                        "yield_delta": -19.2,
                        "abn_coverage": 0.93,
                        "confidence": 0.90,
                        "evidence_id": "YMS:STAT-U2",
                        "wat_pm_note": "Edge CD +4.5nm shift",
                        "wat_evidence_id": "YMS:SQL-U2",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-U2", "kind": "stat", "summary": "Fisher q=0.0009 on ETCH-03/CH-B"},
                    {"evidence_id": "YMS:SQL-U2", "kind": "sql", "summary": "WAT edge CD shift"},
                ],
                "summary": "Edge-Ring localized to ETCH-03/CH-B.",
                "latency_ms": 18.0,
            },
            "fdc_round1": {
                "ETCH-03:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-B",
                    "wafer_id": "w_rf_fault",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 8.10,
                    "rms_z": 3.5,
                    "health_index": 39.0,
                    "pca": {"t2": 30.1, "spe": 15.0, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "causal_roots": ["rf_power"],
                    "top_sensors": [],
                    "manual_hits": [{"evidence_id": "FDC:kb-rf-01", "title": "RF Match Drift", "snippet": "Inspect RF match"}],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-U2", "kind": "sensor", "summary": "RF Btm Rfl Pwr Z=8.10"},
                        {"evidence_id": "FDC:kb-rf-01", "kind": "manual", "summary": "RF Match Drift manual"},
                    ],
                    "summary": "RF drift Z=8.10 confirmed.",
                    "latency_ms": 22.0,
                }
            },
            "yms_round2": None,
            "fdc_round2": {},
        },
        "UNIT-CONFA-CMP": {
            "scenario_id": "UNIT-CONFA-CMP",
            "featured": True,
            "category": "conflict_a_confounder",
            "title": "Conflict-A 混杂证伪翻转至 CMP（不误停刻蚀腔室）",
            "description": "ETCH-02:CH-A 物理正常被证伪，真凶为 CMP-01:PLATEN-2",
            "lot_id": "LOT-UNIT-03",
            "wafer_id": "W-U03",
            "fdc_wafer_map": {"ETCH-02:CH-A": "w_norm_a"},
            "ground_truth_roots": [{"step_id": "CMP_PLANAR", "tool_id": "CMP-01", "chamber_id": "PLATEN-2"}],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-03",
                "wafer_id": "W-U03",
                "yield_pct": 77.0,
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
                        "p_value_fdr": 0.004,
                        "yield_delta": -15.0,
                        "abn_coverage": 0.85,
                        "confidence": 0.84,
                        "evidence_id": "YMS:STAT-U3A",
                        "wat_pm_note": "confounded routing",
                        "wat_evidence_id": None,
                    }
                ],
                "evidence_items": [{"evidence_id": "YMS:STAT-U3A", "kind": "stat", "summary": "Confounded ETCH-02/CH-A"}],
                "summary": "Top-1 confounded ETCH-02/CH-A.",
                "latency_ms": 19.0,
            },
            "fdc_round1": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 5.5),
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-03",
                "wafer_id": "W-U03",
                "yield_pct": 77.0,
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
                        "p_value_fdr": 0.0018,
                        "yield_delta": -16.1,
                        "abn_coverage": 0.91,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-U3B",
                        "wat_pm_note": "CMP pad overdue 492 wafers",
                        "wat_evidence_id": "YMS:SQL-U3B",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-U3B", "kind": "stat", "summary": "CMP-01/PLATEN-2 q=0.0018"},
                    {"evidence_id": "YMS:SQL-U3B", "kind": "sql", "summary": "CMP pad life exceeded limit"},
                ],
                "summary": "CMP-01/PLATEN-2 confirmed after confounder exclusion.",
                "latency_ms": 16.0,
            },
            "fdc_round2": {
                "ETCH-02:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-02", "CH-A", 3.5),
            },
        },
        "UNIT-CONFB": {
            "scenario_id": "UNIT-CONFB",
            "featured": True,
            "category": "conflict_b_subthreshold",
            "title": "Conflict-B 亚阈值漂移二轮降阈捕获",
            "description": "首轮 Z=4.12 未过 5.5，二轮 Z=3.5 捕获",
            "lot_id": "LOT-UNIT-04",
            "wafer_id": "W-U04",
            "fdc_wafer_map": {"ETCH-01:CH-B": "w_sub"},
            "ground_truth_roots": [{"step_id": "ETCH_MAIN", "tool_id": "ETCH-01", "chamber_id": "CH-B"}],
            "should_quarantine_etch_chamber": "ETCH-01:CH-B",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-04",
                "wafer_id": "W-U04",
                "yield_pct": 80.5,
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
                        "p_value_fdr": 0.002,
                        "yield_delta": -13.5,
                        "abn_coverage": 0.86,
                        "confidence": 0.85,
                        "evidence_id": "YMS:STAT-U4",
                        "wat_pm_note": "ESC He drift",
                        "wat_evidence_id": "YMS:SQL-U4",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-U4", "kind": "stat", "summary": "ETCH-01/CH-B q=0.002"},
                    {"evidence_id": "YMS:SQL-U4", "kind": "sql", "summary": "WAT center shift"},
                ],
                "summary": "Center defect on ETCH-01/CH-B.",
                "latency_ms": 17.0,
            },
            "fdc_round1": {
                "ETCH-01:CH-B": {
                    "agent_id": "fdc-agent",
                    "status": "normal",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-01",
                    "chamber_id": "CH-B",
                    "wafer_id": "w_sub",
                    "experiment": "l29",
                    "is_anomaly": False,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 4.12,
                    "rms_z": 2.0,
                    "health_index": 70.0,
                    "pca": {"t2": 16.2, "spe": 8.1, "is_mv_anomaly": True},
                    "primary_subsystem": "esc_cooling",
                    "causal_roots": ["esc_cooling"],
                    "top_sensors": [{"variable": "He Press", "subsystem": "esc_cooling", "z_score": 4.12, "slope_r2": 0.81}],
                    "manual_hits": [],
                    "evidence_items": [{"evidence_id": "FDC:SENS-U4R1", "kind": "sensor", "summary": "Subthreshold Z=4.12"}],
                    "summary": "Below 5.5 default threshold.",
                    "latency_ms": 15.0,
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
                    "wafer_id": "w_sub",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 3.5,
                    "max_abs_z": 4.12,
                    "rms_z": 2.0,
                    "health_index": 63.0,
                    "pca": {"t2": 16.2, "spe": 8.1, "is_mv_anomaly": True},
                    "primary_subsystem": "esc_cooling",
                    "causal_roots": ["esc_cooling"],
                    "top_sensors": [{"variable": "He Press", "subsystem": "esc_cooling", "z_score": 4.12, "slope_r2": 0.81}],
                    "manual_hits": [{"evidence_id": "FDC:kb-esc-01", "title": "ESC He Leak", "snippet": "Check ESC seal"}],
                    "evidence_items": [
                        {"evidence_id": "FDC:SENS-U4R2", "kind": "sensor", "summary": "Confirmed at Z=3.5 (max|Z|=4.12)"},
                        {"evidence_id": "FDC:kb-esc-01", "kind": "manual", "summary": "ESC He Leak manual"},
                    ],
                    "summary": "Confirmed subthreshold drift at Z=3.5.",
                    "latency_ms": 16.0,
                }
            },
        },
        "UNIT-CONFC": {
            "scenario_id": "UNIT-CONFC",
            "featured": True,
            "category": "conflict_c_composite",
            "title": "Conflict-C 复合缺陷双根因拆分",
            "description": "Edge-Ring + Scratch -> ETCH-03:CH-A + CMP-01:PLATEN-1",
            "lot_id": "LOT-UNIT-05",
            "wafer_id": "W-U05",
            "fdc_wafer_map": {"ETCH-03:CH-A": "w_comp"},
            "ground_truth_roots": [
                {"step_id": "ETCH_MAIN", "tool_id": "ETCH-03", "chamber_id": "CH-A"},
                {"step_id": "CMP_PLANAR", "tool_id": "CMP-01", "chamber_id": "PLATEN-1"},
            ],
            "should_quarantine_etch_chamber": "ETCH-03:CH-A",
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-05",
                "wafer_id": "W-U05",
                "yield_pct": 65.0,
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
                        "p_value_fdr": 0.0012,
                        "yield_delta": -22.0,
                        "abn_coverage": 0.90,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-U5A",
                        "wat_pm_note": "RF focus ring erosion",
                        "wat_evidence_id": "YMS:SQL-U5A",
                    }
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-U5A", "kind": "stat", "summary": "ETCH-03/CH-A Edge-Ring"},
                    {"evidence_id": "YMS:SQL-U5A", "kind": "sql", "summary": "Edge CD drift"},
                ],
                "summary": "Composite Edge-Ring + Scratch.",
                "latency_ms": 24.0,
            },
            "fdc_round1": {
                "ETCH-03:CH-A": {
                    "agent_id": "fdc-agent",
                    "status": "anomaly",
                    "step_id": "ETCH_MAIN",
                    "tool_id": "ETCH-03",
                    "chamber_id": "CH-A",
                    "wafer_id": "w_comp",
                    "experiment": "l29",
                    "is_anomaly": True,
                    "z_threshold_used": 5.5,
                    "max_abs_z": 7.1,
                    "rms_z": 3.0,
                    "health_index": 45.0,
                    "pca": {"t2": 22.0, "spe": 11.0, "is_mv_anomaly": True},
                    "primary_subsystem": "rf_power",
                    "causal_roots": ["rf_power"],
                    "top_sensors": [],
                    "manual_hits": [],
                    "evidence_items": [{"evidence_id": "FDC:SENS-U5", "kind": "sensor", "summary": "ETCH-03/CH-A Z=7.1"}],
                    "summary": "RF drift on ETCH-03/CH-A.",
                    "latency_ms": 18.0,
                }
            },
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-05",
                "wafer_id": "W-U05",
                "yield_pct": 65.0,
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
                        "p_value_fdr": 0.0012,
                        "yield_delta": -22.0,
                        "abn_coverage": 0.90,
                        "confidence": 0.88,
                        "evidence_id": "YMS:STAT-U5A",
                        "wat_pm_note": "RF focus ring erosion",
                        "wat_evidence_id": "YMS:SQL-U5A",
                    },
                    {
                        "rank": 2,
                        "step_id": "CMP_PLANAR",
                        "tool_id": "CMP-01",
                        "chamber_id": "PLATEN-1",
                        "p_value_fdr": 0.0035,
                        "yield_delta": -12.0,
                        "abn_coverage": 0.80,
                        "confidence": 0.83,
                        "evidence_id": "YMS:STAT-U5B",
                        "wat_pm_note": "Slurry filter particle excursion",
                        "wat_evidence_id": "YMS:SQL-U5B",
                    },
                ],
                "evidence_items": [
                    {"evidence_id": "YMS:STAT-U5A", "kind": "stat", "summary": "ETCH-03/CH-A Edge-Ring"},
                    {"evidence_id": "YMS:STAT-U5B", "kind": "stat", "summary": "CMP-01/PLATEN-1 Scratch"},
                    {"evidence_id": "YMS:SQL-U5B", "kind": "sql", "summary": "CMP slurry filter excursion"},
                ],
                "summary": "Decomposed dual roots.",
                "latency_ms": 20.0,
            },
            "fdc_round2": {},
        },
        "UNIT-ABSTAIN": {
            "scenario_id": "UNIT-ABSTAIN",
            "featured": False,
            "category": "unresolved_abstain",
            "title": "低置信度诚实弃权",
            "description": "最高 C_joint < 0.65 转人工会诊",
            "lot_id": "LOT-UNIT-06",
            "wafer_id": "W-U06",
            "fdc_wafer_map": {"ETCH-01:CH-A": "w_norm_6"},
            "ground_truth_roots": [],
            "should_quarantine_etch_chamber": None,
            "yms_round1": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-06",
                "wafer_id": "W-U06",
                "yield_pct": 89.5,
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
                        "p_value_fdr": 0.16,
                        "yield_delta": -3.8,
                        "abn_coverage": 0.38,
                        "confidence": 0.44,
                        "evidence_id": "YMS:STAT-U6",
                        "wat_pm_note": "within spec",
                        "wat_evidence_id": None,
                    }
                ],
                "evidence_items": [{"evidence_id": "YMS:STAT-U6", "kind": "stat", "summary": "Weak q=0.16"}],
                "summary": "Weak random noise.",
                "latency_ms": 14.0,
            },
            "fdc_round1": {"ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A", 5.5)},
            "yms_round2": {
                "agent_id": "yms-agent",
                "status": "anomaly",
                "lot_id": "LOT-UNIT-06",
                "wafer_id": "W-U06",
                "yield_pct": 89.5,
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
                        "p_value_fdr": 0.21,
                        "yield_delta": -2.9,
                        "abn_coverage": 0.32,
                        "confidence": 0.40,
                        "evidence_id": "YMS:STAT-U6B",
                        "wat_pm_note": "normal",
                        "wat_evidence_id": None,
                    }
                ],
                "evidence_items": [{"evidence_id": "YMS:STAT-U6B", "kind": "stat", "summary": "Weak q=0.21"}],
                "summary": "No significant culprit.",
                "latency_ms": 12.0,
            },
            "fdc_round2": {"ETCH-01:CH-A": make_fdc_normal_artifact("ETCH_MAIN", "ETCH-01", "CH-A", 3.5)},
        },
    }
